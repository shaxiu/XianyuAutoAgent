import sqlite3
import os
from datetime import datetime
from pathlib import Path


PRODUCTION_HOST_DB = Path("/Users/ziqiliang/Projects/XianyuAutoAgent/data/xianyu_agent.db")


class UnifiedState:
    def __init__(self, db_path="data/xianyu_agent.db", legacy_license_path=""):
        self.db_path = Path(db_path)
        if os.getenv("XIANYU_IN_CONTAINER") != "1" and self.db_path.resolve() == PRODUCTION_HOST_DB:
            raise RuntimeError(
                "production SQLite is container-only; use xianyu-admin-api or docker exec xianyu-admin-api"
            )
        self.legacy_license_path = Path(legacy_license_path) if legacy_license_path else None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def now(self):
        return datetime.now().isoformat(timespec="seconds")

    def init_db(self):
        with self.connect() as conn:
            # Production keeps this database in a Docker named volume. All
            # readers and writers must run inside Colima so WAL locks are shared.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    item_id TEXT NOT NULL DEFAULT '',
                    customer_name TEXT NOT NULL DEFAULT '',
                    payment_status TEXT NOT NULL DEFAULT 'unknown',
                    confirmation_status TEXT NOT NULL DEFAULT 'unknown',
                    delivery_status TEXT NOT NULL DEFAULT 'unknown',
                    license_code TEXT NOT NULL DEFAULT '',
                    platform_echo_seen INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(chat_id, user_id, item_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS order_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id INTEGER,
                    chat_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS license_codes (
                    code TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'unused',
                    reserved_order_id INTEGER,
                    used_order_id INTEGER,
                    chat_id TEXT NOT NULL DEFAULT '',
                    user_id TEXT NOT NULL DEFAULT '',
                    item_id TEXT NOT NULL DEFAULT '',
                    customer_name TEXT NOT NULL DEFAULT '',
                    reserved_at TEXT NOT NULL DEFAULT '',
                    used_at TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id INTEGER,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    item_id TEXT NOT NULL DEFAULT '',
                    license_code TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'deliver',
                    status TEXT NOT NULL DEFAULT 'queued',
                    outbox_id INTEGER,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_topics (
                    topic_id INTEGER PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    item_id TEXT NOT NULL DEFAULT '',
                    customer_name TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tg_topic_mapping (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_name TEXT NOT NULL DEFAULT '',
                    service_name TEXT NOT NULL DEFAULT '',
                    account_path TEXT NOT NULL DEFAULT '',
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
                    account_name TEXT NOT NULL DEFAULT '',
                    service_name TEXT NOT NULL DEFAULT '',
                    account_path TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    text TEXT NOT NULL,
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                    chat_id TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_bargain_counts (
                    chat_id TEXT PRIMARY KEY,
                    count INTEGER DEFAULT 0,
                    last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS items (
                    item_id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    price REAL,
                    description TEXT,
                    last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS delivery_confirmations (
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    delivered_at DATETIME,
                    PRIMARY KEY (chat_id, user_id, item_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS manual_mode_sessions (
                    chat_id TEXT PRIMARY KEY,
                    entered_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS panel_direct_send_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    item_id TEXT NOT NULL DEFAULT '',
                    customer_name TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL,
                    media_type TEXT NOT NULL DEFAULT '',
                    media_url TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_by TEXT NOT NULL DEFAULT 'panel',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS panel_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    ok INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(delivery_status, updated_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_license_status ON license_codes(status, updated_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status, updated_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_id ON messages(chat_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON messages(timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_delivery_confirmations_status ON delivery_confirmations(status, updated_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_mode_sessions_expires ON manual_mode_sessions(expires_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_direct_send_tasks_status ON panel_direct_send_tasks(status, id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_direct_send_tasks_chat ON panel_direct_send_tasks(chat_id, id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_audit_log_created ON panel_audit_log(created_at, id)")
            conn.commit()

    def upsert_topic(self, topic_id, chat_id, user_id="", item_id="", customer_name=""):
        now = self.now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO telegram_topics(topic_id, chat_id, user_id, item_id, customer_name, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(topic_id) DO UPDATE SET
                  chat_id=excluded.chat_id,
                  user_id=excluded.user_id,
                  item_id=excluded.item_id,
                  customer_name=excluded.customer_name,
                  updated_at=excluded.updated_at
                """,
                (int(topic_id), str(chat_id), str(user_id or ""), str(item_id or ""), str(customer_name or ""), now),
            )
            conn.commit()

    def upsert_order(self, chat_id, user_id="", item_id="", customer_name="", **fields):
        now = self.now()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE chat_id=? AND user_id=? AND item_id=?",
                (str(chat_id), str(user_id or ""), str(item_id or "")),
            ).fetchone()
            if row:
                allowed = {"payment_status", "confirmation_status", "delivery_status", "license_code", "platform_echo_seen", "last_error"}
                updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
                updates["customer_name"] = str(customer_name or row["customer_name"] or "")
                updates["updated_at"] = now
                set_sql = ", ".join(f"{k}=?" for k in updates)
                conn.execute(f"UPDATE orders SET {set_sql} WHERE id=?", [*updates.values(), row["id"]])
                order_id = int(row["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO orders
                    (chat_id, user_id, item_id, customer_name, payment_status, confirmation_status, delivery_status,
                     license_code, platform_echo_seen, last_error, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(chat_id), str(user_id or ""), str(item_id or ""), str(customer_name or ""),
                        str(fields.get("payment_status") or "unknown"),
                        str(fields.get("confirmation_status") or "unknown"),
                        str(fields.get("delivery_status") or "unknown"),
                        str(fields.get("license_code") or ""),
                        int(fields.get("platform_echo_seen") or 0),
                        str(fields.get("last_error") or ""),
                        now, now,
                    ),
                )
                if cur.lastrowid is None:
                    raise RuntimeError("failed to create order row")
                order_id = int(cur.lastrowid)
            conn.commit()
            return order_id

    def peek_unused_license(self):
        with self.connect() as conn:
            row = conn.execute("SELECT code FROM license_codes WHERE status='unused' ORDER BY code LIMIT 1").fetchone()
            return row["code"] if row else ""

    def reserve_license(self, chat_id, user_id, item_id, customer_name):
        now = self.now()
        order_id = self.upsert_order(
            chat_id,
            user_id,
            item_id,
            customer_name,
            payment_status="confirmed",
            confirmation_status="confirmed",
            delivery_status="ready_to_deliver",
            last_error="",
        )
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT code FROM license_codes WHERE status='unused' ORDER BY code LIMIT 1").fetchone()
            if not row:
                conn.rollback()
                return ""
            code = row["code"]
            conn.execute(
                """
                UPDATE license_codes
                SET status='reserved', reserved_order_id=?, chat_id=?, user_id=?, item_id=?, customer_name=?, reserved_at=?, updated_at=?
                WHERE code=? AND status='unused'
                """,
                (order_id, str(chat_id), str(user_id or ""), str(item_id or ""), str(customer_name or ""), now, now, code),
            )
            conn.execute("UPDATE orders SET license_code=?, updated_at=? WHERE id=?", (code, now, order_id))
            conn.execute(
                "INSERT INTO order_events(order_id, chat_id, event_type, detail, created_at) VALUES (?, ?, 'license_reserved', ?, ?)",
                (order_id, str(chat_id), code, now),
            )
            conn.commit()
            return code

    def mark_license_used(self, code):
        code = str(code or "").strip()
        if not code:
            return
        now = self.now()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM license_codes WHERE code=?", (code,)).fetchone()
            order_id = row["reserved_order_id"] if row else None
            conn.execute(
                "UPDATE license_codes SET status='used', used_order_id=COALESCE(?, used_order_id), used_at=?, updated_at=? WHERE code=?",
                (order_id, now, now, code),
            )
            if order_id:
                conn.execute(
                    "UPDATE orders SET payment_status='confirmed', confirmation_status='confirmed', delivery_status='delivered', license_code=?, last_error='', updated_at=? WHERE id=?",
                    (code, now, order_id),
                )
            conn.commit()

    def release_license(self, code):
        code = str(code or "").strip()
        if not code:
            return
        now = self.now()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE license_codes
                SET status='unused', reserved_order_id=NULL, chat_id='', user_id='', item_id='', customer_name='', reserved_at='', updated_at=?
                WHERE code=? AND status='reserved'
                """,
                (now, code),
            )
            conn.commit()

    def find_used_license(self, chat_id, user_id="", item_id=""):
        with self.connect() as conn:
            params = [str(chat_id)]
            where = "chat_id=? AND status='used'"
            if user_id:
                where += " AND user_id=?"
                params.append(str(user_id))
            if item_id:
                where += " AND item_id=?"
                params.append(str(item_id))
            row = conn.execute(
                f"SELECT code FROM license_codes WHERE {where} ORDER BY used_at DESC, updated_at DESC LIMIT 1",
                params,
            ).fetchone()
            return row["code"] if row else ""

    def get_order(self, chat_id, user_id="", item_id=""):
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM orders WHERE chat_id=? AND user_id=? AND item_id=? LIMIT 1",
                (str(chat_id), str(user_id or ""), str(item_id or "")),
            ).fetchone()

    def record_delivery(self, chat_id, user_id, item_id, customer_name, license_code, kind, status="queued", outbox_id=None, error=""):
        now = self.now()
        order_fields = {"last_error": error or ""}
        if license_code:
            order_fields["license_code"] = license_code
            order_fields["payment_status"] = "confirmed"
            order_fields["confirmation_status"] = "confirmed" if status == "sent" else "waiting_buyer_confirm"
            order_fields["delivery_status"] = "delivered" if status == "sent" else "ready_to_deliver"
        elif status == "failed":
            order_fields["delivery_status"] = "delivery_failed"
        order_id = self.upsert_order(chat_id, user_id, item_id, customer_name, **order_fields)
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO deliveries(order_id, chat_id, user_id, item_id, license_code, kind, status, outbox_id, error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (order_id, str(chat_id), str(user_id or ""), str(item_id or ""), str(license_code or ""), kind, status, outbox_id, error or "", now, now),
            )
            conn.execute(
                "INSERT INTO order_events(order_id, chat_id, event_type, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (order_id, str(chat_id), f"delivery_{status}", str(license_code or ""), now),
            )
            conn.commit()
            if cur.lastrowid is None:
                raise RuntimeError("failed to create delivery row")
            return int(cur.lastrowid)

    def mark_delivery_outbox_status(self, outbox_id, status, error=""):
        now = self.now()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM deliveries WHERE outbox_id=? ORDER BY id DESC LIMIT 1", (int(outbox_id),)).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE deliveries SET status=?, error=?, updated_at=? WHERE id=?",
                (status, error or "", now, row["id"]),
            )
            license_code = str(row["license_code"] or "")
            order_id = row["order_id"]
            if status == "sent" and license_code:
                conn.execute(
                    "UPDATE license_codes SET status='used', used_order_id=COALESCE(?, used_order_id), used_at=CASE WHEN used_at='' THEN ? ELSE used_at END, updated_at=? WHERE code=?",
                    (order_id, now, now, license_code),
                )
                conn.execute(
                    "UPDATE orders SET payment_status='confirmed', confirmation_status='confirmed', delivery_status='delivered', license_code=?, last_error='', updated_at=? WHERE id=?",
                    (license_code, now, order_id),
                )
            elif status == "failed":
                if license_code:
                    conn.execute(
                        "UPDATE license_codes SET status='unused', reserved_order_id=NULL, chat_id='', user_id='', item_id='', customer_name='', reserved_at='', updated_at=? WHERE code=? AND status='reserved'",
                        (now, license_code),
                    )
                conn.execute(
                    "UPDATE orders SET delivery_status='delivery_failed', last_error=?, updated_at=? WHERE id=?",
                    (error or "outbox send failed", now, order_id),
                )
            conn.execute(
                "INSERT INTO order_events(order_id, chat_id, event_type, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (order_id, row["chat_id"], f"delivery_{status}", error or license_code, now),
            )
            conn.commit()
            return True


    def create_panel_direct_send_task(self, chat_id, user_id="", item_id="", customer_name="", text="", media_type="", media_url="", created_by="panel"):
        now = self.now()
        text = str(text or "").strip()
        media_url = str(media_url or "").strip()
        media_type = str(media_type or "").strip()
        if not str(chat_id or "").strip():
            raise ValueError("missing chat_id")
        if not text and not media_url:
            raise ValueError("missing text or media_url")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO panel_direct_send_tasks
                (chat_id, user_id, item_id, customer_name, text, media_type, media_url, status, created_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    str(chat_id), str(user_id or ""), str(item_id or ""), str(customer_name or ""),
                    text, media_type, media_url, str(created_by or "panel"), now, now,
                ),
            )
            conn.commit()
            if cur.lastrowid is None:
                raise RuntimeError("failed to create panel direct send task")
            return int(cur.lastrowid)

    def claim_panel_direct_send_tasks(self, limit=10):
        now = self.now()
        limit = max(1, min(int(limit or 10), 50))
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT * FROM panel_direct_send_tasks
                WHERE status='pending'
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            if ids:
                placeholders = ",".join(["?"] * len(ids))
                conn.execute(
                    f"UPDATE panel_direct_send_tasks SET status='claimed', updated_at=? WHERE id IN ({placeholders})",
                    [now, *ids],
                )
            conn.commit()
            return rows

    def mark_panel_direct_send_task(self, task_id, status, error=""):
        now = self.now()
        status = str(status or "")
        if status not in {"sent", "failed", "pending", "claimed", "cancelled"}:
            raise ValueError("invalid direct send task status")
        sent_at = now if status == "sent" else ""
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE panel_direct_send_tasks
                SET status=?, error=?, sent_at=CASE WHEN ?!='' THEN ? ELSE sent_at END, updated_at=?
                WHERE id=?
                """,
                (status, str(error or ""), sent_at, sent_at, now, int(task_id)),
            )
            conn.commit()
            return True

    def audit_panel_action(self, action, target="", detail="", ok=False, error=""):
        now = self.now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO panel_audit_log(action, target, detail, ok, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(action or ""), str(target or ""), str(detail or "")[:4000], 1 if ok else 0, str(error or "")[:1200], now),
            )
            conn.commit()

    def summary(self):
        with self.connect() as conn:
            return {
                "orders": [dict(r) for r in conn.execute("SELECT delivery_status AS status, COUNT(*) AS count FROM orders GROUP BY delivery_status")],
                "licenses": [dict(r) for r in conn.execute("SELECT status, COUNT(*) AS count FROM license_codes GROUP BY status")],
                "deliveries": [dict(r) for r in conn.execute("SELECT status, COUNT(*) AS count FROM deliveries GROUP BY status")],
                "stale_reserved": [dict(r) for r in conn.execute("SELECT code, chat_id, item_id, reserved_at FROM license_codes WHERE status='reserved' AND datetime(reserved_at) < datetime('now','-2 minutes') LIMIT 20")],
                "stale_queued": [dict(r) for r in conn.execute("SELECT id, chat_id, item_id, created_at FROM deliveries WHERE status='queued' AND datetime(created_at) < datetime('now','-30 seconds') LIMIT 20")],
                "ready_stale": [dict(r) for r in conn.execute("SELECT id, chat_id, item_id, updated_at FROM orders WHERE delivery_status='ready_to_deliver' AND datetime(replace(updated_at,'T',' ')) < datetime('now','-30 seconds') LIMIT 20")],
            }
