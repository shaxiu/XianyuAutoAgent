#!/usr/bin/env python3
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


PRODUCTION_ROOT = Path("/Users/ziqiliang/Projects/XianyuAutoAgent")


def reexec_in_container_if_needed():
    script_root = Path(__file__).resolve().parents[1]
    if script_root != PRODUCTION_ROOT or os.getenv("XIANYU_IN_CONTAINER") == "1":
        return
    command = [
        "docker", "exec", "-i", "xianyu-admin-api",
        "python", "/app/ops/xianyuctl.py", *sys.argv[1:],
    ]
    raise SystemExit(subprocess.run(command).returncode)


reexec_in_container_if_needed()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xianyu_delivery import DeliveryError, DeliveryService
from xianyu_state import UnifiedState

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATE_DB = Path(os.getenv("XIANYU_STATE_DB", str(PROJECT_ROOT / "data" / "xianyu_agent.db")))
BRIDGE_DB = Path(os.getenv("TG_BRIDGE_DB_PATH", str(STATE_DB)))
LEGACY_CHAT_DB = PROJECT_ROOT / "data" / "chat_history.db"
LICENSE_FILE = PROJECT_ROOT / "data" / "teatime_license_codes.json"


def state():
    return UnifiedState(str(STATE_DB))


def service():
    return DeliveryService(str(BRIDGE_DB), str(STATE_DB))


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def row_to_dict(row):
    return dict(row) if row else None


def find_topic(topic_id):
    return service().topic(topic_id)


def legacy_order_context(chat_id):
    result = {"recent_messages": [], "outbox": []}
    if STATE_DB.exists():
        with connect(STATE_DB) as conn:
            result["recent_messages"] = [dict(row) for row in conn.execute(
                "SELECT id, chat_id, user_id, item_id, role, timestamp, substr(content,1,240) AS content "
                "FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 8",
                (chat_id,),
            ).fetchall()]
    if BRIDGE_DB.exists():
        with connect(BRIDGE_DB) as conn:
            result["outbox"] = [dict(row) for row in conn.execute(
                "SELECT id, chat_id, user_id, item_id, customer_name, status, created_at, updated_at, error, substr(text,1,240) AS text "
                "FROM outbox WHERE chat_id=? ORDER BY id DESC LIMIT 8",
                (chat_id,),
            ).fetchall()]
    return result


def cmd_health(_args):
    payload: dict = {"unified": state().summary()}
    if BRIDGE_DB.exists():
        with connect(BRIDGE_DB) as conn:
            payload["topics"] = conn.execute("SELECT COUNT(*) FROM tg_topic_mapping").fetchone()[0]
            payload["outbox"] = [dict(row) for row in conn.execute("SELECT status, COUNT(*) AS count FROM outbox GROUP BY status").fetchall()]
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_topic(args):
    mapping = service().topic(args.topic)
    if not mapping:
        raise SystemExit(f"topic not found: {args.topic}")
    print(json.dumps(mapping, ensure_ascii=False, indent=2))


def cmd_order(args):
    svc = service()
    payload = svc.order_payload(args.topic, args.chat_id, args.user_id, args.item_id)
    chat_id = payload["mapping"]["chat_id"]
    payload.update(legacy_order_context(chat_id))
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def cmd_inventory(_args):
    print(json.dumps(service().inventory_summary(), ensure_ascii=False, indent=2))


def cmd_deliver(args):
    payload = service().deliver(args.topic, args.chat_id, args.user_id, args.item_id, args.code or "", args.force, args.dry_run)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_redeliver(args):
    payload = service().redeliver(args.topic, args.chat_id, args.user_id, args.item_id, args.code or "", args.dry_run)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_hold(args):
    payload = service().hold(args.topic, args.chat_id, args.user_id, args.item_id, args.reason)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def cmd_resume(args):
    payload = service().resume(args.topic, args.chat_id, args.user_id, args.item_id)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def cmd_confirm_paid(args):
    payload = service().confirm_paid(args.topic, args.chat_id, args.user_id, args.item_id)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def add_order_args(parser):
    parser.add_argument("--topic", type=int)
    parser.add_argument("--chat-id")
    parser.add_argument("--user-id", default="")
    parser.add_argument("--item-id", default="")


def main():
    parser = argparse.ArgumentParser(prog="xianyuctl")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health").set_defaults(func=cmd_health)
    sub.add_parser("inventory").set_defaults(func=cmd_inventory)

    p = sub.add_parser("topic")
    p.add_argument("topic", type=int)
    p.set_defaults(func=cmd_topic)

    p = sub.add_parser("order")
    add_order_args(p)
    p.set_defaults(func=cmd_order)

    p = sub.add_parser("deliver")
    add_order_args(p)
    p.add_argument("--code")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_deliver)

    p = sub.add_parser("redeliver")
    add_order_args(p)
    p.add_argument("--code")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_redeliver)

    p = sub.add_parser("hold")
    add_order_args(p)
    p.add_argument("--reason", default="manual hold")
    p.set_defaults(func=cmd_hold)

    p = sub.add_parser("resume")
    add_order_args(p)
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("confirm-paid")
    add_order_args(p)
    p.set_defaults(func=cmd_confirm_paid)

    args = parser.parse_args()
    try:
        args.func(args)
    except DeliveryError as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
