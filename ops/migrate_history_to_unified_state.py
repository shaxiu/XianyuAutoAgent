#!/usr/bin/env python3
import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from xianyu_state import UnifiedState

CHAT_DB = PROJECT_ROOT / "data" / "chat_history.db"
BRIDGE_DB = PROJECT_ROOT / "telegram-bridge-data" / "bridge.db"
LICENSE_FILE = PROJECT_ROOT / "data" / "teatime_license_codes.json"
STATE_DB = PROJECT_ROOT / "data" / "xianyu_agent.db"


def connect(path):
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def load_topic_mappings():
    if not BRIDGE_DB.exists():
        return []
    with connect(BRIDGE_DB) as conn:
        if not table_exists(conn, "tg_topic_mapping"):
            return []
        return [dict(row) for row in conn.execute("SELECT * FROM tg_topic_mapping")]


def load_delivery_confirmations():
    if not CHAT_DB.exists():
        return []
    with connect(CHAT_DB) as conn:
        if not table_exists(conn, "delivery_confirmations"):
            return []
        return [dict(row) for row in conn.execute("SELECT * FROM delivery_confirmations")]


def load_recent_messages_by_chat():
    if not CHAT_DB.exists():
        return {}
    with connect(CHAT_DB) as conn:
        if not table_exists(conn, "messages"):
            return {}
        rows = [dict(row) for row in conn.execute(
            """
            SELECT chat_id, user_id, item_id, role, content, timestamp
            FROM messages
            WHERE chat_id IS NOT NULL AND chat_id!=''
            ORDER BY id DESC
            """
        )]
    by_chat = {}
    for row in rows:
        by_chat.setdefault(str(row.get("chat_id") or ""), []).append(row)
    return by_chat


def load_license_records():
    if not LICENSE_FILE.exists():
        return []
    data = json.loads(LICENSE_FILE.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


def derive_platform_echo_seen(messages):
    for row in messages:
        content = str(row.get("content") or "")
        if "[你已发货]" in content or content.strip() == "你已发货":
            return 1
    return 0


def derive_license_code(messages, license_records, chat_id, user_id, item_id):
    candidates = []
    for entry in license_records:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("chat_id") or "") != str(chat_id):
            continue
        if user_id and str(entry.get("user_id") or "") != str(user_id):
            continue
        if item_id and str(entry.get("item_id") or "") != str(item_id):
            continue
        code = str(entry.get("code") or "").strip()
        if code:
            candidates.append((str(entry.get("used_at") or entry.get("reserved_at") or ""), code))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]
    for row in messages:
        content = str(row.get("content") or "")
        marker = "TEATIME-"
        if marker not in content:
            continue
        tail = content.split(marker, 1)[1]
        code = marker + tail.split()[0].strip()
        return code.strip("，。,.!！")
    return ""


def latest_customer_name(mapping_by_key, chat_id, user_id, item_id):
    key = (str(chat_id), str(user_id), str(item_id))
    mapping = mapping_by_key.get(key)
    return str((mapping or {}).get("customer_name") or "")


def migrate(dry_run=False):
    state = UnifiedState(str(STATE_DB), str(LICENSE_FILE))
    topics = load_topic_mappings()
    confirmations = load_delivery_confirmations()
    messages_by_chat = load_recent_messages_by_chat()
    license_records = load_license_records()
    mapping_by_key = {}

    counters = Counter()
    planned_orders = []

    for row in topics:
        key = (str(row.get("chat_id") or ""), str(row.get("user_id") or ""), str(row.get("item_id") or ""))
        mapping_by_key[key] = row
        counters["topics_seen"] += 1
        if not dry_run:
            state.upsert_topic(row["topic_message_id"], row["chat_id"], row["user_id"], row["item_id"], row["customer_name"])
            counters["topics_written"] += 1

    for row in confirmations:
        chat_id = str(row.get("chat_id") or "")
        user_id = str(row.get("user_id") or "")
        item_id = str(row.get("item_id") or "")
        if not chat_id:
            continue
        status = str(row.get("status") or "unknown")
        delivery_status = "delivered" if status == "delivered" else "ready_to_deliver" if status == "pending" else status
        confirmation_status = "confirmed" if status == "delivered" else "pending" if status == "pending" else "unknown"
        customer_name = latest_customer_name(mapping_by_key, chat_id, user_id, item_id)
        chat_messages = messages_by_chat.get(chat_id, [])
        platform_echo_seen = derive_platform_echo_seen(chat_messages)
        license_code = derive_license_code(chat_messages, license_records, chat_id, user_id, item_id)
        planned_orders.append({
            "chat_id": chat_id,
            "user_id": user_id,
            "item_id": item_id,
            "customer_name": customer_name,
            "payment_status": "confirmed" if status in {"pending", "delivered"} else "unknown",
            "confirmation_status": confirmation_status,
            "delivery_status": delivery_status,
            "license_code": license_code,
            "platform_echo_seen": platform_echo_seen,
        })

    for order in planned_orders:
        counters["orders_seen"] += 1
        if not dry_run:
            state.upsert_order(**order)
            counters["orders_written"] += 1

    return {
        "dry_run": dry_run,
        "counts": dict(counters),
        "state_db": str(STATE_DB),
        "sample_orders": planned_orders[:5],
        "summary": state.summary(),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(migrate(dry_run=args.dry_run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
