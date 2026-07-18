#!/usr/bin/env python3
import argparse
import sqlite3
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xianyu_state import UnifiedState

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATE_DB = PROJECT_ROOT / "data" / "xianyu_agent.db"
LEGACY_CHAT_DB = PROJECT_ROOT / "data" / "chat_history.db"
LEGACY_BRIDGE_DB = PROJECT_ROOT / "telegram-bridge-data" / "bridge.db"


def connect(path):
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def table_exists(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def count_rows(conn, table):
    if not table_exists(conn, table):
        return 0
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def migrate_chat(conn, dry_run=False):
    if not LEGACY_CHAT_DB.exists():
        return {"messages": 0, "delivery_confirmations": 0, "chat_bargain_counts": 0, "items": 0, "manual_mode_sessions": 0}
    totals = {}
    with connect(LEGACY_CHAT_DB) as src:
        for table in ["messages", "delivery_confirmations", "chat_bargain_counts", "items", "manual_mode_sessions"]:
            totals[table] = count_rows(src, table)
        if dry_run:
            return totals
        if table_exists(src, "messages"):
            for row in src.execute("SELECT user_id,item_id,role,content,timestamp,chat_id FROM messages ORDER BY id"):
                conn.execute(
                    """
                    INSERT INTO messages(user_id,item_id,role,content,timestamp,chat_id)
                    SELECT ?,?,?,?,?,?
                    WHERE NOT EXISTS (
                      SELECT 1 FROM messages WHERE user_id=? AND item_id=? AND role=? AND content=? AND timestamp=? AND chat_id IS ?
                    )
                    """,
                    (row["user_id"], row["item_id"], row["role"], row["content"], row["timestamp"], row["chat_id"], row["user_id"], row["item_id"], row["role"], row["content"], row["timestamp"], row["chat_id"]),
                )
        if table_exists(src, "delivery_confirmations"):
            for row in src.execute("SELECT chat_id,user_id,item_id,status,created_at,updated_at,delivered_at FROM delivery_confirmations"):
                conn.execute(
                    """
                    INSERT INTO delivery_confirmations(chat_id,user_id,item_id,status,created_at,updated_at,delivered_at)
                    VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(chat_id,user_id,item_id) DO UPDATE SET
                      status=excluded.status,
                      updated_at=excluded.updated_at,
                      delivered_at=excluded.delivered_at
                    """,
                    (row["chat_id"], row["user_id"], row["item_id"], row["status"], row["created_at"], row["updated_at"], row["delivered_at"]),
                )
        if table_exists(src, "chat_bargain_counts"):
            for row in src.execute("SELECT chat_id,count,last_updated FROM chat_bargain_counts"):
                conn.execute(
                    """
                    INSERT INTO chat_bargain_counts(chat_id,count,last_updated) VALUES(?,?,?)
                    ON CONFLICT(chat_id) DO UPDATE SET count=MAX(count, excluded.count), last_updated=excluded.last_updated
                    """,
                    (row["chat_id"], row["count"], row["last_updated"]),
                )
        if table_exists(src, "items"):
            for row in src.execute("SELECT item_id,data,price,description,last_updated FROM items"):
                conn.execute(
                    """
                    INSERT INTO items(item_id,data,price,description,last_updated) VALUES(?,?,?,?,?)
                    ON CONFLICT(item_id) DO UPDATE SET data=excluded.data, price=excluded.price, description=excluded.description, last_updated=excluded.last_updated
                    """,
                    (row["item_id"], row["data"], row["price"], row["description"], row["last_updated"]),
                )
        if table_exists(src, "manual_mode_sessions"):
            for row in src.execute("SELECT chat_id,entered_at,expires_at,updated_at FROM manual_mode_sessions"):
                conn.execute(
                    """
                    INSERT INTO manual_mode_sessions(chat_id,entered_at,expires_at,updated_at) VALUES(?,?,?,?)
                    ON CONFLICT(chat_id) DO UPDATE SET entered_at=excluded.entered_at, expires_at=excluded.expires_at, updated_at=excluded.updated_at
                    """,
                    (row["chat_id"], row["entered_at"], row["expires_at"], row["updated_at"]),
                )
    return totals


def migrate_bridge(conn, dry_run=False):
    if not LEGACY_BRIDGE_DB.exists():
        return {"tg_topic_mapping": 0, "outbox": 0, "bridge_state": 0}
    totals = {}
    with connect(LEGACY_BRIDGE_DB) as src:
        for table in ["tg_topic_mapping", "outbox", "bridge_state"]:
            totals[table] = count_rows(src, table)
        if dry_run:
            return totals
        if table_exists(src, "tg_topic_mapping"):
            for row in src.execute("SELECT account_name,service_name,account_path,chat_id,user_id,item_id,customer_name,topic_message_id,created_at,updated_at FROM tg_topic_mapping"):
                conn.execute(
                    """
                    INSERT INTO tg_topic_mapping(account_name,service_name,account_path,chat_id,user_id,item_id,customer_name,topic_message_id,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(account_name,service_name,chat_id,user_id,item_id) DO UPDATE SET
                      account_path=excluded.account_path,
                      customer_name=excluded.customer_name,
                      topic_message_id=excluded.topic_message_id,
                      updated_at=excluded.updated_at
                    """,
                    tuple(row),
                )
                conn.execute(
                    """
                    INSERT INTO telegram_topics(topic_id,chat_id,user_id,item_id,customer_name,updated_at)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(topic_id) DO UPDATE SET chat_id=excluded.chat_id,user_id=excluded.user_id,item_id=excluded.item_id,customer_name=excluded.customer_name,updated_at=excluded.updated_at
                    """,
                    (row["topic_message_id"], row["chat_id"], row["user_id"], row["item_id"], row["customer_name"], row["updated_at"]),
                )
        if table_exists(src, "outbox"):
            for row in src.execute("SELECT account_name,service_name,account_path,chat_id,user_id,item_id,customer_name,text,status,tg_ack_message_id,created_at,updated_at,error FROM outbox ORDER BY id"):
                conn.execute(
                    """
                    INSERT INTO outbox(account_name,service_name,account_path,chat_id,user_id,item_id,customer_name,text,status,tg_ack_message_id,created_at,updated_at,error)
                    SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?
                    WHERE NOT EXISTS (
                      SELECT 1 FROM outbox WHERE chat_id=? AND user_id=? AND item_id=? AND text=? AND created_at=?
                    )
                    """,
                    (*tuple(row), row["chat_id"], row["user_id"], row["item_id"], row["text"], row["created_at"]),
                )
        if table_exists(src, "bridge_state"):
            for row in src.execute("SELECT key,value,updated_at FROM bridge_state"):
                conn.execute(
                    """
                    INSERT INTO bridge_state(key,value,updated_at) VALUES(?,?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (row["key"], row["value"], row["updated_at"]),
                )
    return totals


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    UnifiedState(str(STATE_DB))
    with connect(STATE_DB) as conn:
        chat = migrate_chat(conn, args.dry_run)
        bridge = migrate_bridge(conn, args.dry_run)
        if not args.dry_run:
            conn.commit()
        print({"dry_run": args.dry_run, "chat": chat, "bridge": bridge})


if __name__ == "__main__":
    main()
