import sqlite3
from datetime import datetime
from pathlib import Path

from xianyu_state import UnifiedState


DELIVERY_URL = "https://teatime-license.dahucn.top/"


class DeliveryError(RuntimeError):
    pass


class DeliveryService:
    def __init__(
        self,
        bridge_db_path="data/xianyu_agent.db",
        state_db_path="data/xianyu_agent.db",
        legacy_license_path="",
    ):
        self.bridge_db_path = Path(bridge_db_path)
        self.state = UnifiedState(state_db_path, legacy_license_path)

    def connect_bridge(self):
        conn = sqlite3.connect(str(self.bridge_db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def now(self):
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def format_delivery_text(self, code):
        return (
            "脚本授权码\n"
            f"{code}\n\n"
            "授权领取页\n"
            f"{DELIVERY_URL}\n\n"
            "安装方式\n"
            "手机：用 Via 浏览器打开领取页，输入授权码，生成并安装授权脚本\n"
            "电脑：用 Chrome 或 Edge，先安装 Tampermonkey，再打开领取页安装\n\n"
            "验证方式\n"
            "安装后打开 https://pingzishuo.com\n"
            "页面右侧出现按钮，就代表安装成功\n\n"
            "售后处理\n"
            "授权异常、设备数满或换设备，把截图或日志发我"
        )

    def topic(self, topic_id):
        with self.connect_bridge() as conn:
            row = conn.execute(
                "SELECT * FROM tg_topic_mapping WHERE topic_message_id=? ORDER BY updated_at DESC LIMIT 1",
                (int(topic_id),),
            ).fetchone()
        return dict(row) if row else None

    def require_mapping(self, topic_id=None, chat_id=None, user_id="", item_id=""):
        mapping = self.topic(topic_id) if topic_id else None
        if mapping:
            self.state.upsert_topic(mapping["topic_message_id"], mapping["chat_id"], mapping["user_id"], mapping["item_id"], mapping["customer_name"])
            self.state.upsert_order(mapping["chat_id"], mapping["user_id"], mapping["item_id"], mapping["customer_name"])
            return mapping
        if not chat_id:
            raise DeliveryError("topic or chat_id is required")
        return {
            "account_name": "",
            "service_name": "",
            "account_path": "",
            "chat_id": str(chat_id),
            "user_id": str(user_id or ""),
            "item_id": str(item_id or ""),
            "customer_name": "",
            "topic_message_id": int(topic_id or 0),
        }

    def enqueue_outbox(self, mapping, text):
        now = self.now()
        with self.connect_bridge() as conn:
            cur = conn.execute(
                """
                INSERT INTO outbox
                (account_name, service_name, account_path, chat_id, user_id, item_id, customer_name, text, status, tg_ack_message_id, created_at, updated_at, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?, NULL)
                """,
                (
                    mapping.get("account_name") or "",
                    mapping.get("service_name") or "",
                    mapping.get("account_path") or "",
                    mapping["chat_id"],
                    mapping.get("user_id") or "",
                    mapping.get("item_id") or "",
                    mapping.get("customer_name") or "",
                    text,
                    now,
                    now,
                ),
            )
            conn.commit()
            if cur.lastrowid is None:
                raise DeliveryError("failed to create outbox row")
            return int(cur.lastrowid)

    def order_status(self, mapping):
        row = self.state.get_order(mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "")
        return dict(row) if row else None

    def order_payload(self, topic_id=None, chat_id=None, user_id="", item_id=""):
        mapping = self.require_mapping(topic_id, chat_id, user_id, item_id)
        return {"mapping": mapping, "order": self.order_status(mapping), "summary": self.state.summary()}

    def inventory_summary(self):
        summary = self.state.summary()
        return {"licenses": summary.get("licenses", [])}

    def hold(self, topic_id=None, chat_id=None, user_id="", item_id="", reason="manual hold"):
        mapping = self.require_mapping(topic_id, chat_id, user_id, item_id)
        self.state.upsert_order(
            mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "", mapping.get("customer_name") or "",
            delivery_status="manual_hold", last_error=reason,
        )
        return self.order_payload(topic_id, chat_id, user_id, item_id)

    def resume(self, topic_id=None, chat_id=None, user_id="", item_id=""):
        mapping = self.require_mapping(topic_id, chat_id, user_id, item_id)
        self.state.upsert_order(
            mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "", mapping.get("customer_name") or "",
            delivery_status="ready_to_deliver", last_error="",
        )
        return self.order_payload(topic_id, chat_id, user_id, item_id)

    def confirm_paid(self, topic_id=None, chat_id=None, user_id="", item_id=""):
        mapping = self.require_mapping(topic_id, chat_id, user_id, item_id)
        self.state.upsert_order(
            mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "", mapping.get("customer_name") or "",
            payment_status="confirmed", confirmation_status="waiting_buyer_confirm", delivery_status="waiting_buyer_confirm", last_error="",
        )
        return self.order_payload(topic_id, chat_id, user_id, item_id)

    def deliver(self, topic_id=None, chat_id=None, user_id="", item_id="", code="", force=False, dry_run=False):
        mapping = self.require_mapping(topic_id, chat_id, user_id, item_id)
        order = self.order_status(mapping)
        used_code = self.state.find_used_license(mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "")
        if order and order.get("delivery_status") == "delivered" and not force:
            raise DeliveryError("order is already delivered; use redeliver or force deliver")
        if used_code and not force and not code:
            raise DeliveryError("order already has a used license; use redeliver or force deliver")
        license_code = str(code or "").strip()
        if not license_code:
            if dry_run:
                license_code = self.state.peek_unused_license() or ""
            else:
                license_code = self.state.reserve_license(mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "", mapping.get("customer_name") or "")
        if not license_code:
            raise DeliveryError("no unused license code available")
        return self._queue(mapping, license_code, "deliver", dry_run)

    def redeliver(self, topic_id=None, chat_id=None, user_id="", item_id="", code="", dry_run=False):
        mapping = self.require_mapping(topic_id, chat_id, user_id, item_id)
        license_code = str(code or "").strip() or self.state.find_used_license(mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "")
        if not license_code:
            raise DeliveryError("no used license code found for this order")
        return self._queue(mapping, license_code, "redeliver", dry_run)

    def _queue(self, mapping, code, kind, dry_run):
        text = self.format_delivery_text(code)
        outbox_id = None
        delivery_id = None
        if not dry_run:
            outbox_id = self.enqueue_outbox(mapping, text)
            delivery_id = self.state.record_delivery(
                mapping["chat_id"], mapping.get("user_id") or "", mapping.get("item_id") or "", mapping.get("customer_name") or "",
                code, kind, status="queued", outbox_id=outbox_id,
            )
        return {
            "queued": not dry_run,
            "dry_run": bool(dry_run),
            "kind": kind,
            "outbox_id": outbox_id,
            "delivery_id": delivery_id,
            "chat_id": mapping["chat_id"],
            "user_id": mapping.get("user_id") or "",
            "item_id": mapping.get("item_id") or "",
            "customer_name": mapping.get("customer_name") or "",
            "code": code,
            "text_preview": text[:120],
        }
