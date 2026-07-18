import hashlib
import json
import os
import re
import sqlite3
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from xianyu_state import UnifiedState
except Exception:
    UnifiedState = None

try:
    from xianyu_delivery import DeliveryError, DeliveryService
except Exception:
    DeliveryError = RuntimeError
    DeliveryService = None

try:
    import requests
except Exception:
    requests = None

try:
    from loguru import logger
except Exception:
    import logging
    logger = logging.getLogger("xianyu_telegram_bridge")


GENERAL_THREAD_ID = None


def mask_sensitive_text(value: object) -> str:
    text = str(value)
    text = re.sub(r"/bot([0-9]{6,}):[A-Za-z0-9_-]{20,}", r"/bot\1:***MASKED***", text)
    text = re.sub(r"bot([0-9]{6,}):[A-Za-z0-9_-]{20,}", r"bot\1:***MASKED***", text)
    text = re.sub(r"([?&](?:token|api_key|key|password|secret)=)[^&\s]+", r"\1***MASKED***", text, flags=re.I)
    return text


class TelegramClient:
    def __init__(self, bot_token: str, timeout: int = 20):
        self.bot_token = bot_token
        self.timeout = timeout
        self.base_url = f"https://api.telegram.org/bot{bot_token}"
        self.proxy = os.getenv("TG_BRIDGE_PROXY", "")

    def _requests_proxies(self):
        if not self.proxy:
            return None
        return {"http": self.proxy, "https": self.proxy}

    def _urllib_open(self, request):
        if self.proxy:
            proxy_handler = urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
            opener = urllib.request.build_opener(proxy_handler)
            return opener.open(request, timeout=self.timeout)
        return urllib.request.urlopen(request, timeout=self.timeout)

    def _request(self, method: str, payload: Dict[str, Any], files: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        if requests is not None:
            try:
                if files:
                    upload_files = {}
                    opened = []
                    try:
                        for field, file_path in files.items():
                            f = open(file_path, "rb")
                            opened.append(f)
                            upload_files[field] = (Path(file_path).name, f)
                        response = requests.post(f"{self.base_url}/{method}", data={k: v for k, v in payload.items() if v is not None}, files=upload_files, timeout=self.timeout, proxies=self._requests_proxies())
                    finally:
                        for f in opened:
                            f.close()
                else:
                    response = requests.post(f"{self.base_url}/{method}", json=payload, timeout=self.timeout, proxies=self._requests_proxies())
                try:
                    return response.json()
                except Exception:
                    return {"ok": False, "description": response.text}
            except Exception as exc:
                return {"ok": False, "description": str(exc)}

        if files:
            boundary = f"----xianyu-bridge-{int(time.time() * 1000)}"
            body = bytearray()
            merged = dict(payload)
            for key, value in merged.items():
                if value is None:
                    continue
                body.extend(f"--{boundary}\r\n".encode())
                body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
                body.extend(str(value).encode())
                body.extend(b"\r\n")
            for field, file_path in files.items():
                path = Path(file_path)
                body.extend(f"--{boundary}\r\n".encode())
                body.extend(f'Content-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'.encode())
                body.extend(b"Content-Type: application/octet-stream\r\n\r\n")
                body.extend(path.read_bytes())
                body.extend(b"\r\n")
            body.extend(f"--{boundary}--\r\n".encode())
            request = urllib.request.Request(
                f"{self.base_url}/{method}",
                data=bytes(body),
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
        else:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request = urllib.request.Request(
                f"{self.base_url}/{method}",
                data=data,
                headers={"Content-Type": "application/json"},
            )
        try:
            with self._urllib_open(request) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace")
            try:
                return json.loads(text)
            except Exception:
                return {"ok": False, "description": text or str(exc)}
        except Exception as exc:
            return {"ok": False, "description": str(exc)}

    def send_message(self, chat_id: str, text: str, message_thread_id: Optional[int] = None, **kwargs) -> Dict[str, Any]:
        payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        payload.update(kwargs)
        return self._request("sendMessage", payload)

    def edit_message_text(self, chat_id: str, message_id: int, text: str, **kwargs) -> Dict[str, Any]:
        payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "disable_web_page_preview": True}
        payload.update(kwargs)
        return self._request("editMessageText", payload)

    def create_forum_topic(self, chat_id: str, name: str) -> Dict[str, Any]:
        return self._request("createForumTopic", {"chat_id": chat_id, "name": name})

    def edit_forum_topic(self, chat_id: str, message_thread_id: int, name: str) -> Dict[str, Any]:
        return self._request("editForumTopic", {"chat_id": chat_id, "message_thread_id": message_thread_id, "name": name})

    def get_updates(self, offset: Optional[int] = None, timeout: int = 10, allowed_updates: Optional[List[str]] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        return self._request("getUpdates", payload)

    def send_photo(self, chat_id: str, photo: str, caption: str = "", message_thread_id: Optional[int] = None) -> Dict[str, Any]:
        payload = {"chat_id": chat_id, "caption": caption}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        if Path(photo).exists():
            return self._request("sendPhoto", payload, files={"photo": photo})
        payload["photo"] = photo
        return self._request("sendPhoto", payload)

    def send_video(self, chat_id: str, video: str, caption: str = "", message_thread_id: Optional[int] = None) -> Dict[str, Any]:
        payload = {"chat_id": chat_id, "caption": caption}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        if Path(video).exists():
            return self._request("sendVideo", payload, files={"video": video})
        payload["video"] = video
        return self._request("sendVideo", payload)

    def get_file(self, file_id: str) -> Dict[str, Any]:
        return self._request("getFile", {"file_id": file_id})

    def download_file(self, file_path: str, destination: str) -> bool:
        url = f"https://api.telegram.org/file/bot{self.bot_token}/{file_path}"
        destination_path = Path(destination)
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        if requests is not None:
            response = requests.get(url, timeout=self.timeout, proxies=self._requests_proxies())
            if response.status_code >= 400:
                return False
            destination_path.write_bytes(response.content)
            return True
        request = urllib.request.Request(url)
        with self._urllib_open(request) as response:
            destination_path.write_bytes(response.read())
            return True


class TelegramBridge:
    def __init__(
        self,
        enabled: bool,
        bot_token: str,
        chat_id: str,
        db_path: str,
        account_name: str,
        service_name: str,
        account_path: str,
        client: Optional[TelegramClient] = None,
        topic_title_format: str = "{account_name}｜{customer_name}",
        manual_forward_cooldown_seconds: int = 1800,
    ):
        self.enabled = bool(enabled and bot_token and chat_id and db_path)
        self.bot_token = bot_token
        self.chat_id = str(chat_id)
        self.db_path = db_path
        self.account_name = account_name or "闲鱼账号"
        self.service_name = service_name or "xianyuautoagent"
        self.account_path = account_path or os.getcwd()
        self.topic_title_format = topic_title_format or "{account_name}｜{customer_name}"
        self.manual_forward_cooldown_seconds = int(manual_forward_cooldown_seconds or 1800)
        self.client = client or TelegramClient(bot_token, timeout=int(os.getenv("TG_BRIDGE_HTTP_TIMEOUT_SECONDS", "35")))
        self.media_dir = Path(os.getenv("TG_MEDIA_DIR", "data/tg_media"))
        self.public_media_base_url = os.getenv("TG_MEDIA_PUBLIC_BASE_URL", "").rstrip("/")
        if self.enabled:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self.media_dir.mkdir(parents=True, exist_ok=True)
            self.init_db()
        self.state_db_path = os.getenv("XIANYU_STATE_DB", "data/xianyu_agent.db")
        self.legacy_license_path = os.getenv("TEATIME_LICENSE_CODES_FILE", "")

    def unified_state(self):
        if UnifiedState is None:
            return None
        try:
            return UnifiedState(self.state_db_path, self.legacy_license_path)
        except Exception as exc:
            logger.error(f"Unified state unavailable: {exc}")
            return None

    def delivery_service(self):
        if DeliveryService is None:
            return None
        try:
            return DeliveryService(self.db_path, self.state_db_path, self.legacy_license_path)
        except Exception as exc:
            logger.error(f"Delivery service unavailable: {exc}")
            return None

    @classmethod
    def from_env(cls, account_name: Optional[str] = None, service_name: Optional[str] = None, account_path: Optional[str] = None):
        enabled = os.getenv("TG_BRIDGE_ENABLED", "False").lower() == "true"
        bot_token = os.getenv("TG_BOT_TOKEN", "")
        chat_id = os.getenv("TG_BRIDGE_CHAT_ID", "")
        db_path = os.getenv("TG_BRIDGE_DB_PATH") or os.getenv("XIANYU_STATE_DB", "data/xianyu_agent.db")
        return cls(
            enabled=enabled,
            bot_token=bot_token,
            chat_id=chat_id,
            db_path=db_path,
            account_name=account_name or os.getenv("TG_BRIDGE_ACCOUNT_NAME") or os.getenv("ACCOUNT_NAME") or "马车旁的杨桃",
            service_name=service_name or os.getenv("TG_BRIDGE_SERVICE_NAME") or "xianyuautoagent",
            account_path=account_path or os.getenv("TG_BRIDGE_ACCOUNT_PATH") or os.getcwd(),
            topic_title_format=os.getenv("TG_CUSTOMER_TOPIC_TITLE_FORMAT", "{account_name}｜{customer_name}"),
            manual_forward_cooldown_seconds=int(os.getenv("TG_MANUAL_FORWARD_COOLDOWN_SECONDS", "1800")),
        )

    def init_db(self):
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tg_topic_mapping (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_name TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    account_path TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    topic_message_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(account_name, service_name, chat_id, user_id, item_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_name TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    account_path TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    text TEXT NOT NULL,
                    media_type TEXT NOT NULL DEFAULT '',
                    media_file_id TEXT NOT NULL DEFAULT '',
                    media_file_unique_id TEXT NOT NULL DEFAULT '',
                    media_local_path TEXT NOT NULL DEFAULT '',
                    media_public_url TEXT NOT NULL DEFAULT '',
                    media_meta_json TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    tg_ack_message_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bridge_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._ensure_outbox_media_columns(conn)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, created_at)")
            conn.commit()

    def _ensure_outbox_media_columns(self, conn):
        columns = {row[1] for row in conn.execute("PRAGMA table_info(outbox)").fetchall()}
        defaults = {
            "media_type": "TEXT NOT NULL DEFAULT ''",
            "media_file_id": "TEXT NOT NULL DEFAULT ''",
            "media_file_unique_id": "TEXT NOT NULL DEFAULT ''",
            "media_local_path": "TEXT NOT NULL DEFAULT ''",
            "media_public_url": "TEXT NOT NULL DEFAULT ''",
            "media_meta_json": "TEXT NOT NULL DEFAULT ''",
        }
        for name, definition in defaults.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE outbox ADD COLUMN {name} {definition}")

    def connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def now(self) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _safe_call(self, description: str, fn, *args, **kwargs):
        if not self.enabled:
            return None
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict) and not result.get("ok", False):
                if self._is_topic_not_modified(result):
                    logger.debug(f"Telegram {description} skipped: topic not modified")
                elif self._is_thread_not_found(result):
                    # 话题被删除/重建后，后续调用会自动重建映射并重发。
                    # 这里降级为 warning，避免把可自愈场景刷成 ERROR。
                    logger.warning(f"Telegram {description} thread missing; will recreate topic if possible: {mask_sensitive_text(result)}")
                else:
                    logger.error(f"Telegram {description} failed: {mask_sensitive_text(result)}")
            return result
        except Exception as exc:
            logger.error(f"Telegram {description} exception: {mask_sensitive_text(exc)}\n{mask_sensitive_text(traceback.format_exc())}")
            return None

    def _telegram_description(self, result: Optional[Dict[str, Any]]) -> str:
        if not isinstance(result, dict):
            return ""
        return str(result.get("description") or "")

    def _is_thread_not_found(self, result: Optional[Dict[str, Any]]) -> bool:
        return "message thread not found" in self._telegram_description(result).lower()

    def _is_topic_not_modified(self, result: Optional[Dict[str, Any]]) -> bool:
        return "topic_not_modified" in self._telegram_description(result).lower()

    def _is_bad_customer_name(self, value: str) -> bool:
        if not value:
            return True
        normalized = re.sub(r"[\s\[\]【】,，。！!：:]+", "", str(value))
        if not normalized:
            return True
        bad_names = {
            "等待你发货",
            "我已付款等待你发货",
            "已付款待发货",
            "我已拍下待付款",
            "买家已拍下待付款",
            "记得及时发货",
            "交易消息",
            "待发货",
        }
        return normalized in bad_names

    def _display_customer_name(self, customer_name: str, user_id: str = "") -> str:
        customer_name = str(customer_name or "").strip()
        user_id = str(user_id or "").strip()
        if self._is_bad_customer_name(customer_name):
            return f"买家{user_id[-4:]}" if user_id else "买家"
        return customer_name

    def _topic_title(self, customer_name: str, user_id: str = "") -> str:
        display_name = self._display_customer_name(customer_name, user_id)
        title = self.topic_title_format.format(account_name=self.account_name, customer_name=display_name)
        return title[:128]

    def _create_or_replace_customer_topic(self, conn, chat_id: str, user_id: str, item_id: str, customer_name: str, row_id: Optional[int] = None) -> Optional[int]:
        result = self._safe_call("create_forum_topic", self.client.create_forum_topic, self.chat_id, self._topic_title(customer_name, user_id))
        if not result or not result.get("ok"):
            return None
        topic_message_id = int(result.get("result", {}).get("message_thread_id") or result.get("result", {}).get("message_id"))
        now = self.now()
        if row_id is not None:
            conn.execute(
                "UPDATE tg_topic_mapping SET customer_name=?, topic_message_id=?, updated_at=? WHERE id=?",
                (customer_name, topic_message_id, now, int(row_id)),
            )
        else:
            conn.execute(
                """
                INSERT INTO tg_topic_mapping
                (account_name, service_name, account_path, chat_id, user_id, item_id, customer_name, topic_message_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (self.account_name, self.service_name, self.account_path, chat_id, user_id, item_id, customer_name, topic_message_id, now, now),
            )
        conn.commit()
        logger.info(f"Telegram topic ready: chat_id={chat_id}, item_id={item_id}, topic={topic_message_id}")
        return topic_message_id

    def recreate_customer_topic(self, chat_id: str, user_id: str, item_id: str, customer_name: str) -> Optional[int]:
        if not self.enabled:
            return None
        chat_id = str(chat_id or "")
        user_id = str(user_id or "")
        item_id = str(item_id or "")
        customer_name = self._display_customer_name(customer_name or user_id or "客户", user_id)
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM tg_topic_mapping
                WHERE account_name=? AND service_name=? AND chat_id=? AND user_id=? AND item_id=?
                """,
                (self.account_name, self.service_name, chat_id, user_id, item_id),
            ).fetchone()
            logger.warning(f"Telegram topic missing, recreating: chat_id={chat_id}, old_topic={row['topic_message_id'] if row else None}")
            return self._create_or_replace_customer_topic(conn, chat_id, user_id, item_id, customer_name, row["id"] if row else None)

    def ensure_customer_topic(self, chat_id: str, user_id: str, item_id: str, customer_name: str) -> Optional[int]:
        if not self.enabled:
            return None
        chat_id = str(chat_id or "")
        user_id = str(user_id or "")
        item_id = str(item_id or "")
        customer_name = self._display_customer_name(customer_name or user_id or "客户", user_id)
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM tg_topic_mapping
                WHERE account_name=? AND service_name=? AND chat_id=? AND user_id=? AND item_id=?
                """,
                (self.account_name, self.service_name, chat_id, user_id, item_id),
            ).fetchone()
            if row:
                existing_is_fallback = row["customer_name"] == (f"买家{user_id[-4:]}" if user_id else "买家")
                if (
                    (self._is_bad_customer_name(row["customer_name"]) or existing_is_fallback)
                    and not self._is_bad_customer_name(customer_name)
                ):
                    new_title = self._topic_title(customer_name, user_id)
                    result = self._safe_call(
                        "edit_forum_topic",
                        self.client.edit_forum_topic,
                        self.chat_id,
                        int(row["topic_message_id"]),
                        new_title,
                    )
                    if result and result.get("ok"):
                        conn.execute(
                            "UPDATE tg_topic_mapping SET customer_name=?, updated_at=? WHERE id=?",
                            (customer_name, self.now(), row["id"]),
                        )
                        conn.commit()
                    elif self._is_thread_not_found(result):
                        return self._create_or_replace_customer_topic(conn, chat_id, user_id, item_id, customer_name, row["id"])
                return int(row["topic_message_id"])
            return self._create_or_replace_customer_topic(conn, chat_id, user_id, item_id, customer_name)

    def get_mapping_by_topic(self, topic_message_id: int) -> Optional[sqlite3.Row]:
        if not self.enabled:
            return None
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM tg_topic_mapping
                WHERE account_name=? AND service_name=? AND topic_message_id=?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (self.account_name, self.service_name, int(topic_message_id)),
            ).fetchone()

    def _send_to_customer_topic(self, prefix: str, chat_id: str, user_id: str, item_id: str, customer_name: str, text: str) -> Optional[int]:
        thread_id = self.ensure_customer_topic(chat_id, user_id, item_id, customer_name)
        if thread_id is None:
            return None
        message = f"{prefix}：{text}"
        result = self._safe_call("send_message", self.client.send_message, self.chat_id, message, message_thread_id=thread_id)
        if self._is_thread_not_found(result):
            new_thread_id = self.recreate_customer_topic(chat_id, user_id, item_id, customer_name)
            if new_thread_id is None:
                return thread_id
            retry = self._safe_call("send_message_recreated_topic", self.client.send_message, self.chat_id, message, message_thread_id=new_thread_id)
            if retry and retry.get("ok"):
                return new_thread_id
        return thread_id

    def _send_plain_to_customer_topic_with_recovery(self, text: str, chat_id: str, user_id: str, item_id: str, customer_name: str) -> Optional[int]:
        thread_id = self.ensure_customer_topic(chat_id, user_id, item_id, customer_name)
        if thread_id is None:
            return None
        result = self._safe_call("send_message", self.client.send_message, self.chat_id, text, message_thread_id=thread_id)
        if self._is_thread_not_found(result):
            new_thread_id = self.recreate_customer_topic(chat_id, user_id, item_id, customer_name)
            if new_thread_id is None:
                return None
            retry = self._safe_call("send_message_recreated_topic", self.client.send_message, self.chat_id, text, message_thread_id=new_thread_id)
            if retry and retry.get("ok"):
                return new_thread_id
            return None
        return thread_id

    def push_customer_message(self, chat_id: str, user_id: str, item_id: str, customer_name: str, text: str) -> Optional[int]:
        return self._send_to_customer_topic("客户", chat_id, user_id, item_id, customer_name, text)

    def push_ai_reply(self, chat_id: str, user_id: str, item_id: str, customer_name: str, text: str) -> Optional[int]:
        return self._send_to_customer_topic("AI", chat_id, user_id, item_id, customer_name, text)

    def push_auto_delivery(self, chat_id: str, user_id: str, item_id: str, customer_name: str, text: str) -> Optional[int]:
        return self._send_to_customer_topic("自动发货", chat_id, user_id, item_id, customer_name, text)

    def push_group_order_detected(self, chat_id: str, user_id: str, item_id: str, customer_name: str, status: str, order_id: str = "") -> Optional[int]:
        text = f"检测到拼单订单：{status}\n订单：{order_id or '-'}\n商品：{item_id or '-'}\n买家：{user_id or '-'}\n当前只识别记录，未点击直接免拼"
        return self._send_plain_to_customer_topic_with_recovery(text, chat_id, user_id, item_id, customer_name)

    def push_ambiguous_order_alert(self, chat_id: str, user_id: str, item_id: str, customer_name: str, order_id: str = "", status: str = "") -> Optional[int]:
        text = (
            "⚠️ 订单状态待人工确认\n"
            f"状态：{status or '订单更新缺少付款状态'}\n"
            f"订单：{order_id or '-'}\n"
            f"商品：{item_id or '-'}\n"
            f"买家：{customer_name or user_id or '-'}\n"
            "处理：请打开闲鱼确认是否已付款；如果已付款，请手动发送发货确认提示。"
        )
        return self._send_plain_to_customer_topic_with_recovery(text, chat_id, user_id, item_id, customer_name or user_id or "买家")

    def notify_payment_extraction_failed(self, chat_id: str, user_id: str, item_id: str = "", status: str = "", detail: str = ""):
        """付款/待发货信号不完整时只告警，不创建 pending，也不允许买家确认触发发货。"""
        text = (
            "⚠️ 付款状态未能自动确认\n\n"
            f"会话：{chat_id or '-'}\n"
            f"买家：{user_id or '-'}\n"
            f"商品：{item_id or '-'}\n"
            f"状态：{status or '等待卖家发货'}\n"
            f"原因：{detail or '订单包字段不完整，无法确认真实付款归属'}\n"
            "处理：请人工打开闲鱼订单核实。核实已付款后再手动补发；系统不会只凭买家回复“确认发货”自动发货。"
        )
        return self.notify_project(text)

    def should_download_remote_media(self, media_url: str) -> bool:
        if os.getenv("TG_BRIDGE_DOWNLOAD_REMOTE_MEDIA", "true").lower() in {"0", "false", "no", "off"}:
            return False
        try:
            host = urllib.parse.urlparse(str(media_url or "")).hostname or ""
        except Exception:
            host = ""
        host = host.lower()
        if not host:
            return False
        media_hosts = (
            "alicdn.com",
            "taobao.com",
            "goofish.com",
            "xianyu.com",
            "idlefish.com",
        )
        return any(host == domain or host.endswith(f".{domain}") for domain in media_hosts)

    def _remote_media_filename(self, media_url: str, media_type: str) -> str:
        parsed = urllib.parse.urlparse(str(media_url or ""))
        suffix = Path(parsed.path or "").suffix.lower()
        if not suffix or len(suffix) > 8:
            suffix = ".mp4" if self.normalize_media_type(media_type) == "视频" else ".jpg"
        digest = hashlib.sha256(str(media_url or "").encode("utf-8")).hexdigest()[:16]
        return f"{int(time.time())}-{digest}{suffix}"

    def download_remote_media(self, media_url: str, media_type: str) -> str:
        media_url = str(media_url or "").strip()
        if not media_url.startswith(("http://", "https://")):
            return ""
        destination = self.media_dir / self._remote_media_filename(media_url, media_type)
        destination.parent.mkdir(parents=True, exist_ok=True)
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.goofish.com/",
        }
        try:
            if requests is not None:
                response = requests.get(media_url, timeout=self.client.timeout, proxies=self.client._requests_proxies(), headers=headers)
                if response.status_code >= 400:
                    logger.warning(f"闲鱼媒体远程下载失败: status={response.status_code}, host={urllib.parse.urlparse(media_url).hostname or ''}")
                    return ""
                destination.write_bytes(response.content)
            else:
                request = urllib.request.Request(media_url, headers=headers)
                with self.client._urllib_open(request) as response:
                    destination.write_bytes(response.read())
            if destination.stat().st_size <= 0:
                try:
                    destination.unlink()
                except Exception:
                    pass
                return ""
            logger.info(f"闲鱼{self.normalize_media_type(media_type)}远程文件已落地: host={urllib.parse.urlparse(media_url).hostname or ''}, path={destination}")
            return str(destination)
        except Exception as exc:
            logger.warning(f"闲鱼媒体远程下载异常: host={urllib.parse.urlparse(media_url).hostname or ''}, error={mask_sensitive_text(exc)}")
            return ""

    def _telegram_message_id(self, result: Optional[Dict[str, Any]]) -> str:
        if not isinstance(result, dict):
            return ""
        body = result.get("result") or {}
        if isinstance(body, dict):
            return str(body.get("message_id") or "")
        return ""

    def push_customer_media(self, chat_id: str, user_id: str, item_id: str, customer_name: str, media_type: str = "图片", media_url: str = "", local_path: str = "", caption: str = "") -> Optional[int]:
        thread_id = self.ensure_customer_topic(chat_id, user_id, item_id, customer_name)
        if thread_id is None:
            return None
        normalized_type = self.normalize_media_type(media_type)
        caption_text = f"客户：{normalized_type}"
        if caption:
            caption_text += f"\n{caption}"

        media_url = str(media_url or "").strip()
        media_target = str(local_path or "").strip()
        source = "local" if media_target else "url"
        if not media_target and media_url and self.should_download_remote_media(media_url):
            downloaded = self.download_remote_media(media_url, normalized_type)
            if downloaded:
                media_target = downloaded
                source = "downloaded"
        if not media_target:
            media_target = media_url

        def _send_text_fallback(reason: str = ""):
            text = f"{caption_text}\n{media_url}" if media_url else caption_text
            result = self._safe_call("send_message_media_fallback", self.client.send_message, self.chat_id, text, message_thread_id=thread_id)
            if result and result.get("ok"):
                logger.warning(f"Telegram customer {normalized_type} fell back to text: chat_id={chat_id}, topic={thread_id}, reason={reason}")

        if normalized_type == "图片":
            if media_target:
                result = self._safe_call("send_photo", self.client.send_photo, self.chat_id, media_target, caption=caption_text, message_thread_id=thread_id)
                if result and result.get("ok"):
                    logger.info(f"Telegram customer photo sent: chat_id={chat_id}, topic={thread_id}, message_id={self._telegram_message_id(result)}, source={source}")
                    return thread_id
                if media_url and source == "url":
                    downloaded = self.download_remote_media(media_url, normalized_type)
                    if downloaded:
                        result = self._safe_call("send_photo_download_retry", self.client.send_photo, self.chat_id, downloaded, caption=caption_text, message_thread_id=thread_id)
                        if result and result.get("ok"):
                            logger.info(f"Telegram customer photo sent after download retry: chat_id={chat_id}, topic={thread_id}, message_id={self._telegram_message_id(result)}, source=downloaded")
                            return thread_id
                _send_text_fallback("send_photo_failed")
            else:
                _send_text_fallback("no_photo_target")
        elif normalized_type == "视频":
            if media_target:
                result = self._safe_call("send_video", self.client.send_video, self.chat_id, media_target, caption=caption_text, message_thread_id=thread_id)
                if result and result.get("ok"):
                    logger.info(f"Telegram customer video sent: chat_id={chat_id}, topic={thread_id}, message_id={self._telegram_message_id(result)}, source={source}")
                    return thread_id
                if media_url and source == "url":
                    downloaded = self.download_remote_media(media_url, normalized_type)
                    if downloaded:
                        result = self._safe_call("send_video_download_retry", self.client.send_video, self.chat_id, downloaded, caption=caption_text, message_thread_id=thread_id)
                        if result and result.get("ok"):
                            logger.info(f"Telegram customer video sent after download retry: chat_id={chat_id}, topic={thread_id}, message_id={self._telegram_message_id(result)}, source=downloaded")
                            return thread_id
                _send_text_fallback("send_video_failed")
            else:
                _send_text_fallback("no_video_target")
        else:
            suffix = f" {media_url}" if media_url else ""
            result = self._safe_call("send_message_media_notice", self.client.send_message, self.chat_id, f"客户发来{normalized_type}{suffix}", message_thread_id=thread_id)
            if result and result.get("ok"):
                logger.info(f"Telegram customer media notice sent: chat_id={chat_id}, topic={thread_id}, message_id={self._telegram_message_id(result)}, type={normalized_type}")
        return thread_id

    def normalize_media_type(self, media_type: str) -> str:
        value = str(media_type or "").lower()
        if value in {"photo", "image", "img", "picture", "图片"}:
            return "图片"
        if value in {"video", "视频"}:
            return "视频"
        return str(media_type or "媒体")

    def notify_project(self, text: str):
        if not self.enabled:
            return None
        return self._safe_call("send_general", self.client.send_message, self.chat_id, text, message_thread_id=GENERAL_THREAD_ID)

    def build_status_panel_text(
        self,
        status: str = "在线",
        detail: str = "运行正常",
        last_connected_at: str = "",
        last_heartbeat_at: str = "",
        queue_count: Optional[int] = None,
        last_error: str = "无",
    ) -> str:
        queue = self.count_outbox_by_status("pending") if queue_count is None else int(queue_count)
        return (
            "📌 闲鱼运行状态\n\n"
            f"账号：{self.account_name}\n"
            f"自动回复：{status}\n"
            f"当前说明：{detail}\n"
            f"最近连接：{last_connected_at or '-'}\n"
            f"最近心跳：{last_heartbeat_at or '-'}\n"
            f"人工回复队列：{queue}\n"
            f"最近错误：{last_error or '无'}\n"
            f"更新时间：{self.now()}\n"
            f"服务器：{os.getenv('TG_BRIDGE_SERVER_NAME', '本机 Mac Docker')}"
        )

    def update_status_panel(
        self,
        status: str = "在线",
        detail: str = "运行正常",
        last_connected_at: str = "",
        last_heartbeat_at: str = "",
        queue_count: Optional[int] = None,
        last_error: str = "无",
    ):
        if not self.enabled:
            return None
        text = self.build_status_panel_text(status, detail, last_connected_at, last_heartbeat_at, queue_count, last_error)
        visible_signature = f"{status}|{detail}|{last_error or '无'}"
        previous_signature = self.get_state("general_status_visible_signature", "")
        if os.getenv("TG_STATUS_VISIBLE_UPDATES", "true").lower() in {"1", "true", "yes", "on"} and visible_signature != previous_signature:
            visible_text = (
                "✅ 闲鱼状态更新\n\n"
                f"账号：{self.account_name}\n"
                f"状态：{status}\n"
                f"说明：{detail}\n"
                f"最近错误：{last_error or '无'}\n"
                f"时间：{self.now()}"
            )
            visible_result = self._safe_call("send_visible_status_update", self.client.send_message, self.chat_id, visible_text, message_thread_id=GENERAL_THREAD_ID)
            if visible_result and visible_result.get("ok"):
                self.set_state("general_status_visible_signature", visible_signature)
        message_id = self.get_state("general_status_message_id", "")
        if message_id.isdigit():
            result = self._safe_call("edit_status_panel", self.client.edit_message_text, self.chat_id, int(message_id), text)
            if result and result.get("ok"):
                self.set_state("general_status_updated_at", self.now())
                return result
            if result and self._is_topic_not_modified(result):
                self.set_state("general_status_updated_at", self.now())
                return result
            logger.warning(f"Telegram status panel edit failed, will create a new one: {mask_sensitive_text(result)}")
        result = self._safe_call("send_status_panel", self.client.send_message, self.chat_id, text, message_thread_id=GENERAL_THREAD_ID)
        if result and result.get("ok"):
            new_message_id = result.get("result", {}).get("message_id")
            if new_message_id:
                self.set_state("general_status_message_id", str(new_message_id))
                self.set_state("general_status_updated_at", self.now())
        return result

    def notify_account_alert(self, account_name: str, status: str, action: str, server: Optional[str] = None):
        server = server or os.getenv("TG_BRIDGE_SERVER_NAME", "本机 Mac Docker")
        text = f"⚠️ 闲鱼账号告警\n\n账号：{account_name}\n状态：{status}\n处理：{action}\n时间：{self.now()}\n服务器：{server}"
        return self.notify_project(text)

    def notify_status_incident(self, title: str, status: str, reason: str, suggestion: str):
        text = (
            f"⚠️ 闲鱼状态异常\n\n"
            f"标题：{title}\n"
            f"状态：{status}\n"
            f"原因：{reason}\n"
            f"建议：{suggestion}\n"
            f"时间：{self.now()}"
        )
        return self.notify_project(text)

    def notify_account_recovered(self, account_name: str, queue_count: int = 0):
        text = (
            f"✅ 闲鱼账号恢复\n\n"
            f"账号：{account_name}\n"
            f"闲鱼 CK：正常\n"
            f"自动回复：在线\n"
            f"状态：Token 有效，WebSocket 已重新连接，心跳正常\n"
            f"最近刷新：{self.now()}\n"
            f"队列：{queue_count}"
        )
        return self.notify_project(text)

    def notify_ai_failure(self, account_name: str, customer_name: str, reason: str):
        text = f"⚠️ AI 回复失败\n\n账号：{account_name}\n客户：{customer_name}\n状态：已使用兜底回复\n原因：{reason}\n时间：{self.now()}"
        return self.notify_project(text)

    def enqueue_outbox(
        self,
        mapping: sqlite3.Row,
        text: str,
        tg_ack_message_id: Optional[int] = None,
        media_type: str = "",
        media_file_id: str = "",
        media_file_unique_id: str = "",
        media_local_path: str = "",
        media_public_url: str = "",
        media_meta_json: str = "",
    ) -> int:
        now = self.now()
        with self.connect() as conn:
            self._ensure_outbox_media_columns(conn)
            cur = conn.execute(
                """
                INSERT INTO outbox
                (account_name, service_name, account_path, chat_id, user_id, item_id, customer_name, text,
                 media_type, media_file_id, media_file_unique_id, media_local_path, media_public_url, media_meta_json,
                 status, tg_ack_message_id, created_at, updated_at, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, NULL)
                """,
                (
                    mapping["account_name"], mapping["service_name"], mapping["account_path"], mapping["chat_id"],
                    mapping["user_id"], mapping["item_id"], mapping["customer_name"], text,
                    self.normalize_media_type(media_type) if media_type else "",
                    str(media_file_id or ""), str(media_file_unique_id or ""), str(media_local_path or ""), str(media_public_url or ""),
                    str(media_meta_json or ""), tg_ack_message_id, now, now,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def normalize_manual_forward_text(self, text: str, entities: Optional[List[Dict[str, Any]]] = None) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        explicit_prefixes = ("发客户：", "发客户:", "转客户：", "转客户:", "回客户：", "回客户:", "回复客户：", "回复客户:")
        for prefix in explicit_prefixes:
            if text.startswith(prefix):
                return text[len(prefix):].strip()
        if self._looks_like_manual_internal_note(text, entities or []):
            return ""
        return text

    def _looks_like_manual_internal_note(self, text: str, entities: Optional[List[Dict[str, Any]]] = None) -> bool:
        normalized = re.sub(r"\s+", "", text or "")
        if not normalized:
            return True
        internal_markers = (
            "帮我检查",
            "处理一下",
            "内部备注",
            "先别发",
            "不要发",
            "不要转发",
            "不用发",
            "这个客户怎么回事",
            "看一下这个客户",
            "查一下这个客户",
            "发给我看",
            "改一下",
        )
        if any(marker in normalized for marker in internal_markers):
            return True
        if "t.me/c/" in normalized or "telegram.me/c/" in normalized:
            return True
        for entity in entities or []:
            entity_type = str(entity.get("type") or "")
            if entity_type in {"mention", "text_mention"}:
                return True
        return False

    def extract_telegram_media(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        photos = message.get("photo") or []
        if photos:
            photo = photos[-1]
            return {
                "media_type": "图片",
                "file_id": str(photo.get("file_id") or ""),
                "file_unique_id": str(photo.get("file_unique_id") or ""),
                "caption": str(message.get("caption") or ""),
                "width": int(photo.get("width") or 0),
                "height": int(photo.get("height") or 0),
            }
        video = message.get("video") or {}
        if video:
            return {
                "media_type": "视频",
                "file_id": str(video.get("file_id") or ""),
                "file_unique_id": str(video.get("file_unique_id") or ""),
                "caption": str(message.get("caption") or ""),
                "width": int(video.get("width") or 0),
                "height": int(video.get("height") or 0),
                "duration": int(video.get("duration") or 0),
                "file_name": str(video.get("file_name") or ""),
                "mime_type": str(video.get("mime_type") or ""),
            }
        return None

    def _safe_media_filename(self, media: Dict[str, str], telegram_file_path: str) -> str:
        suffix = Path(telegram_file_path or "").suffix
        if not suffix:
            suffix = ".mp4" if self.normalize_media_type(media.get("media_type", "")) == "视频" else ".jpg"
        unique = re.sub(r"[^A-Za-z0-9_.-]+", "_", media.get("file_unique_id") or media.get("file_id") or str(int(time.time() * 1000)))
        return f"{int(time.time())}-{unique}{suffix}"

    def download_telegram_media(self, media: Dict[str, str]) -> str:
        file_id = str(media.get("file_id") or "")
        if not file_id:
            return ""
        result = self._safe_call("get_file", self.client.get_file, file_id)
        if not result or not result.get("ok"):
            return ""
        telegram_file_path = str((result.get("result") or {}).get("file_path") or "")
        if not telegram_file_path:
            return ""
        local_path = self.media_dir / self._safe_media_filename(media, telegram_file_path)
        try:
            if self.client.download_file(telegram_file_path, str(local_path)):
                return str(local_path)
        except Exception as exc:
            logger.error(f"Telegram media download failed: {mask_sensitive_text(exc)}")
        return ""

    def public_url_for_media(self, local_path: str) -> str:
        if not local_path or not self.public_media_base_url:
            return ""
        try:
            path = Path(local_path).resolve()
            media_root = self.media_dir.resolve()
            relative = path.relative_to(media_root)
        except Exception:
            return ""
        return f"{self.public_media_base_url}/{urllib.parse.quote(str(relative).replace(os.sep, '/'))}"

    def build_media_outbox_text(self, media_type: str, caption: str = "", media_public_url: str = "") -> str:
        normalized_type = self.normalize_media_type(media_type)
        parts = [f"【{normalized_type}】"]
        if caption:
            parts.append(caption.strip())
        if media_public_url:
            parts.append(media_public_url)
        else:
            parts.append("（媒体已保存到本机；当前未配置可公开访问的媒体链接，需人工在闲鱼 App 补发原文件）")
        return "\n".join(part for part in parts if part)

    def handle_command(self, text: str, thread_id: int, message: Dict[str, Any]) -> bool:
        command = (text or "").split()[0].lower().replace("_", "-")
        if command not in {"/status", "/order", "/inventory", "/deliver", "/redeliver", "/hold", "/resume", "/confirm-paid"}:
            return False
        svc = self.delivery_service()
        if not svc:
            self._safe_call("send_cmd_no_service", self.client.send_message, self.chat_id, "发货服务不可用", message_thread_id=thread_id)
            return True
        try:
            if command == "/status":
                summary = svc.state.summary()
                reply = (
                    "业务状态\n"
                    f"orders: {summary.get('orders')}\n"
                    f"deliveries: {summary.get('deliveries')}\n"
                    f"licenses: {summary.get('licenses')}\n"
                    f"ready_stale: {len(summary.get('ready_stale') or [])}\n"
                    f"stale_queued: {len(summary.get('stale_queued') or [])}"
                )
            elif command == "/inventory":
                reply = f"库存状态\n{svc.inventory_summary().get('licenses')}"
            elif command == "/order":
                payload = svc.order_payload(topic_id=thread_id)
                mapping = payload["mapping"]
                order = payload.get("order") or {}
                reply = (
                    "订单状态\n"
                    f"会话：{mapping['chat_id']}\n"
                    f"买家：{mapping.get('customer_name') or mapping.get('user_id')}\n"
                    f"商品：{mapping.get('item_id')}\n"
                    f"付款：{order.get('payment_status', 'unknown')}\n"
                    f"确认：{order.get('confirmation_status', 'unknown')}\n"
                    f"发货：{order.get('delivery_status', 'unknown')}\n"
                    f"卡密：{order.get('license_code') or '-'}\n"
                    f"平台回显：{order.get('platform_echo_seen', 0)}\n"
                    f"错误：{order.get('last_error') or '-'}"
                )
            elif command == "/deliver":
                payload = svc.deliver(topic_id=thread_id)
                reply = f"已加入发货队列\noutbox={payload['outbox_id']}\ndelivery={payload['delivery_id']}\n卡密：{payload['code']}"
            elif command == "/redeliver":
                payload = svc.redeliver(topic_id=thread_id)
                reply = f"已加入补发队列\noutbox={payload['outbox_id']}\ndelivery={payload['delivery_id']}\n卡密：{payload['code']}"
            elif command == "/hold":
                svc.hold(topic_id=thread_id, reason="telegram /hold")
                reply = "已挂起该订单，自动发货不会继续推进"
            elif command == "/resume":
                svc.resume(topic_id=thread_id)
                reply = "已恢复该订单为 ready_to_deliver"
            else:
                svc.confirm_paid(topic_id=thread_id)
                reply = "已人工确认付款，订单进入 waiting_buyer_confirm"
        except DeliveryError as exc:
            reply = f"命令失败：{exc}"
        except Exception as exc:
            logger.error(f"Telegram command failed: {mask_sensitive_text(exc)}\n{mask_sensitive_text(traceback.format_exc())}")
            reply = f"命令异常：{exc}"
        self._safe_call("send_topic_command_result", self.client.send_message, self.chat_id, reply, message_thread_id=thread_id)
        return True

    def handle_update(self, update: Dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        message = update.get("message") or update.get("edited_message") or {}
        if not message:
            return False
        chat = message.get("chat") or {}
        if str(chat.get("id")) != str(self.chat_id):
            return False
        if (message.get("from") or {}).get("is_bot"):
            return False
        media = self.extract_telegram_media(message)
        text = (message.get("text") or message.get("caption") or "").strip()
        if not text and not media:
            return False
        thread_id = message.get("message_thread_id")
        if not thread_id:
            return False
        if text.startswith("/") and not media:
            return self.handle_command(text, int(thread_id), message)
        mapping = self.get_mapping_by_topic(int(thread_id))
        if not mapping:
            return False
        forward_text = self.normalize_manual_forward_text(text, message.get("entities") or message.get("caption_entities") or []) if text else ""
        if not forward_text and not media:
            logger.info(f"Telegram topic message treated as internal note, not forwarding: thread={thread_id} text={text[:80]!r}")
            return False
        media_local_path = ""
        media_public_url = ""
        media_meta_json = ""
        if media:
            if text and not forward_text:
                logger.info(f"Telegram media caption treated as internal note, not forwarding: thread={thread_id} text={text[:80]!r}")
                return False
            media_local_path = self.download_telegram_media(media)
            media_public_url = self.public_url_for_media(media_local_path)
            forward_text = self.build_media_outbox_text(media["media_type"], forward_text, media_public_url)
            media_meta_json = json.dumps({key: media.get(key) for key in ("width", "height", "duration", "file_name", "mime_type") if media.get(key)}, ensure_ascii=False)
        ack_text = "已加入发给客户媒体队列" if media else "已加入发给客户队列"
        ack = self._safe_call("send_ack", self.client.send_message, self.chat_id, ack_text, message_thread_id=int(thread_id), reply_to_message_id=message.get("message_id"))
        if (not ack or not ack.get("ok")) and message.get("message_id"):
            ack = self._safe_call("send_ack_fallback", self.client.send_message, self.chat_id, ack_text, message_thread_id=int(thread_id))
        ack_message_id = None
        if ack and ack.get("ok"):
            ack_message_id = ack.get("result", {}).get("message_id")
        self.enqueue_outbox(
            mapping,
            forward_text,
            ack_message_id,
            media_type=media["media_type"] if media else "",
            media_file_id=media["file_id"] if media else "",
            media_file_unique_id=media["file_unique_id"] if media else "",
            media_local_path=media_local_path,
            media_public_url=media_public_url,
            media_meta_json=media_meta_json if media else "",
        )
        return True

    def claim_pending_outbox(self, limit: int = 20) -> List[sqlite3.Row]:
        if not self.enabled:
            return []
        now = self.now()
        with self.connect() as conn:
            self._ensure_outbox_media_columns(conn)
            rows = conn.execute(
                "SELECT * FROM outbox WHERE status='pending' ORDER BY id LIMIT ?",
                (int(limit),),
            ).fetchall()
            ids = [int(row["id"]) for row in rows]
            if ids:
                placeholders = ",".join(["?"] * len(ids))
                conn.execute(f"UPDATE outbox SET status='claimed', updated_at=? WHERE id IN ({placeholders})", [now, *ids])
                conn.commit()
        return rows

    def mark_outbox_sent(self, outbox_id: int, text: str):
        row = None
        now = self.now()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM outbox WHERE id=?", (int(outbox_id),)).fetchone()
            conn.execute("UPDATE outbox SET status='sent', updated_at=?, error=NULL WHERE id=?", (now, int(outbox_id)))
            conn.commit()
        if row and row["tg_ack_message_id"]:
            ack_text = "已发出"
            result = self._safe_call("edit_ack", self.client.edit_message_text, self.chat_id, int(row["tg_ack_message_id"]), ack_text)
            if not result or not result.get("ok"):
                mapping = self.get_mapping(row)
                thread_id = mapping["topic_message_id"] if mapping else None
                self._safe_call("send_sent_fallback", self.client.send_message, self.chat_id, "已发出", message_thread_id=thread_id)

    def mark_outbox_failed(self, outbox_id: int, error: str):
        now = self.now()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM outbox WHERE id=?", (int(outbox_id),)).fetchone()
            conn.execute("UPDATE outbox SET status='failed', updated_at=?, error=? WHERE id=?", (now, error, int(outbox_id)))
            conn.commit()
        if row:
            mapping = self.get_mapping(row)
            thread_id = mapping["topic_message_id"] if mapping else None
            self._safe_call("send_failed", self.client.send_message, self.chat_id, f"发送失败：{error}", message_thread_id=thread_id)

    def get_mapping(self, outbox_row: sqlite3.Row) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM tg_topic_mapping
                WHERE account_name=? AND service_name=? AND chat_id=? AND user_id=? AND item_id=?
                LIMIT 1
                """,
                (outbox_row["account_name"], outbox_row["service_name"], outbox_row["chat_id"], outbox_row["user_id"], outbox_row["item_id"]),
            ).fetchone()

    def count_outbox_by_status(self, status: str = "pending") -> int:
        if not self.enabled:
            return 0
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM outbox WHERE status=?", (status,)).fetchone()[0])

    def get_state(self, key: str, default: str = "") -> str:
        if not self.enabled:
            return default
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM bridge_state WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_state(self, key: str, value: str):
        if not self.enabled:
            return
        now = self.now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO bridge_state(key, value, updated_at) VALUES(?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, str(value), now),
            )
            conn.commit()

    def poll_updates_once(self, timeout: int = 0) -> int:
        if not self.enabled:
            return 0
        offset_text = self.get_state("tg_update_offset", "")
        offset = int(offset_text) if offset_text.isdigit() else None
        result = self._safe_call("get_updates", self.client.get_updates, offset=offset, timeout=timeout, allowed_updates=["message"])
        if not result or not result.get("ok"):
            return 0
        count = 0
        max_update_id = None
        for update in result.get("result", []):
            update_id = update.get("update_id")
            if update_id is not None:
                max_update_id = max(max_update_id or update_id, update_id)
            try:
                if self.handle_update(update):
                    count += 1
            except Exception as exc:
                logger.error(f"Telegram handle update failed: {mask_sensitive_text(exc)}\n{mask_sensitive_text(traceback.format_exc())}")
        if max_update_id is not None:
            self.set_state("tg_update_offset", str(max_update_id + 1))
        return count
