#!/usr/bin/env python3
import argparse
import hmac
import json
import os
import sqlite3
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xianyu_delivery import DeliveryError, DeliveryService
from xianyu_state import UnifiedState

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATE_DB = Path(os.getenv("XIANYU_STATE_DB", str(PROJECT_ROOT / "data" / "xianyu_agent.db")))
BRIDGE_DB = Path(os.getenv("TG_BRIDGE_DB_PATH", str(STATE_DB)))
LICENSE_FILE = PROJECT_ROOT / "data" / "teatime_license_codes.json"
RPC_TOKEN_FILE = Path(os.getenv("XIANYU_DB_RPC_TOKEN_FILE", str(PROJECT_ROOT / "data" / "xianyu_db_rpc_token.txt")))
PRODUCTION_HOST_ROOT = Path("/Users/ziqiliang/Projects/XianyuAutoAgent")


def connect_db():
    conn = sqlite3.connect(str(STATE_DB), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def rpc_token():
    try:
        return RPC_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def validate_rpc_sql(sql, allowed):
    text = str(sql or "").strip()
    if not text or ";" in text.rstrip(";"):
        raise ValueError("exactly one SQL statement is required")
    first = text.split(None, 1)[0].upper()
    if first not in allowed:
        raise ValueError(f"SQL operation not allowed: {first}")
    upper = text.upper()
    if first == "WITH" and any(keyword in upper for keyword in (" INSERT ", " UPDATE ", " DELETE ", " REPLACE ")):
        raise ValueError("writable CTEs are not allowed")
    for keyword in ("ATTACH ", "DETACH ", "VACUUM", "PRAGMA "):
        if keyword in upper:
            raise ValueError(f"SQL keyword not allowed: {keyword.strip()}")
    return text


def svc():
    return DeliveryService(str(BRIDGE_DB), str(STATE_DB))


def read_bool(value):
    return str(value or "").lower() in {"1", "true", "yes", "on"}


class Handler(BaseHTTPRequestHandler):
    server_version = "XianyuAdminAPI/1.0"

    def log_message(self, format, *args):
        return

    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def require_rpc_auth(self):
        expected = rpc_token()
        supplied = self.headers.get("X-Xianyu-DB-Token", "")
        if expected and hmac.compare_digest(expected, supplied):
            return True
        self.send_json({"ok": False, "error": "unauthorized"}, 401)
        return False

    def params(self):
        parsed = urlparse(self.path)
        query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        return parsed.path.strip("/").split("/"), query

    def order_args(self, query, body):
        merged = {**query, **body}
        topic = merged.get("topic") or merged.get("topic_id")
        return {
            "topic_id": int(topic) if topic else None,
            "chat_id": merged.get("chat_id"),
            "user_id": merged.get("user_id") or "",
            "item_id": merged.get("item_id") or "",
        }

    def do_GET(self):
        try:
            parts, query = self.params()
            if parts == ["internal", "ping"]:
                if not self.require_rpc_auth():
                    return
                with connect_db() as conn:
                    quick = conn.execute("PRAGMA quick_check").fetchone()[0]
                    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                    tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
                self.send_json({"ok": quick == "ok", "quick_check": quick, "journal_mode": mode, "tables": tables})
                return
            service = svc()
            if parts == ["health"]:
                self.send_json({"ok": True, "summary": UnifiedState(str(STATE_DB), str(LICENSE_FILE)).summary()})
                return
            if parts == ["inventory"]:
                self.send_json({"ok": True, **service.inventory_summary()})
                return
            if len(parts) == 2 and parts[0] == "topic":
                mapping = service.topic(int(parts[1]))
                if not mapping:
                    self.send_json({"ok": False, "error": "topic not found"}, 404)
                    return
                self.send_json({"ok": True, "mapping": mapping})
                return
            if parts == ["order"]:
                self.send_json({"ok": True, **service.order_payload(**self.order_args(query, {}))})
                return
            self.send_json({"ok": False, "error": "not found"}, 404)
        except DeliveryError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, 500)

    def do_POST(self):
        try:
            parts, query = self.params()
            body = self.read_body()
            if parts == ["internal", "init"]:
                if not self.require_rpc_auth():
                    return
                UnifiedState(str(STATE_DB), str(LICENSE_FILE))
                self.send_json({"ok": True})
                return
            if parts == ["internal", "query"]:
                if not self.require_rpc_auth():
                    return
                sql = validate_rpc_sql(body.get("sql"), {"SELECT", "WITH"})
                args = body.get("args") or []
                with connect_db() as conn:
                    rows = [dict(row) for row in conn.execute(sql, args).fetchall()]
                self.send_json({"ok": True, "rows": rows})
                return
            if parts == ["internal", "execute"]:
                if not self.require_rpc_auth():
                    return
                sql = validate_rpc_sql(body.get("sql"), {"INSERT", "UPDATE", "DELETE"})
                args = body.get("args") or []
                with connect_db() as conn:
                    cursor = conn.execute(sql, args)
                    conn.commit()
                    payload = {"ok": True, "rowcount": cursor.rowcount, "lastrowid": cursor.lastrowid}
                self.send_json(payload)
                return
            args = self.order_args(query, body)
            service = svc()
            if parts == ["deliver"]:
                payload = service.deliver(
                    **args,
                    code=body.get("code") or query.get("code") or "",
                    force=read_bool(body.get("force") or query.get("force")),
                    dry_run=read_bool(body.get("dry_run") or query.get("dry_run")),
                )
                self.send_json({"ok": True, **payload})
                return
            if parts == ["redeliver"]:
                payload = service.redeliver(
                    **args,
                    code=body.get("code") or query.get("code") or "",
                    dry_run=read_bool(body.get("dry_run") or query.get("dry_run")),
                )
                self.send_json({"ok": True, **payload})
                return
            if parts == ["hold"]:
                self.send_json({"ok": True, **service.hold(**args, reason=body.get("reason") or "manual hold")})
                return
            if parts == ["resume"]:
                self.send_json({"ok": True, **service.resume(**args)})
                return
            if parts in (["confirm-paid"], ["confirm_paid"]):
                self.send_json({"ok": True, **service.confirm_paid(**args)})
                return
            self.send_json({"ok": False, "error": "not found"}, 404)
        except DeliveryError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, 500)


def should_monitor_container_service():
    return os.getenv("XIANYU_IN_CONTAINER") != "1" and PROJECT_ROOT == PRODUCTION_HOST_ROOT


def monitor_container_service():
    env = os.environ.copy()
    env["PATH"] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")
    while True:
        try:
            with urlopen("http://127.0.0.1:8765/health", timeout=5):
                pass
        except (URLError, OSError):
            subprocess.run(
                ["docker", "compose", "-f", "docker-compose.yml", "up", "-d", "XianyuAdminAPI"],
                cwd=str(PROJECT_ROOT),
                env={**env, "COMPOSE_PROJECT_NAME": "xianyuautoagent"},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=120,
            )
        time.sleep(30)


def main():
    if should_monitor_container_service():
        monitor_container_service()
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"admin api listening on http://{args.host}:{args.port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
