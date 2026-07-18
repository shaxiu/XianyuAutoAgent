import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from ops.xianyu_db_client import XianyuDbClient


def test_admin_api_health_and_redeliver_dry_run(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    work = tmp_path / "project"
    (work / "ops").mkdir(parents=True)
    (work / "data").mkdir()
    for name in ["xianyu_admin_api.py", "xianyuctl.py"]:
        (work / "ops" / name).write_text((project_root / "ops" / name).read_text(encoding="utf-8"), encoding="utf-8")
    for name in ["xianyu_state.py", "xianyu_delivery.py"]:
        (work / name).write_text((project_root / name).read_text(encoding="utf-8"), encoding="utf-8")

    subprocess.run(
        [sys.executable, "-c", "from xianyu_state import UnifiedState; UnifiedState('data/xianyu_agent.db')"],
        cwd=work,
        check=True,
    )
    with sqlite3.connect(work / "data" / "xianyu_agent.db") as conn:
        conn.execute("""
            INSERT INTO tg_topic_mapping
            (account_name, service_name, account_path, chat_id, user_id, item_id, customer_name, topic_message_id, created_at, updated_at)
            VALUES ('acct', 'svc', '/app', 'chat-1', 'user-1', 'item-1', 'buyer', 6337, 'now', 'now')
        """)
        conn.execute("""
            INSERT INTO license_codes(code,status,chat_id,user_id,item_id,customer_name,used_at,updated_at)
            VALUES('TEATIME-USED','used','chat-1','user-1','item-1','buyer','2026-01-01T00:00:00','2026-01-01T00:00:00')
        """)
        conn.commit()

    rpc_token = work / "data" / "xianyu_db_rpc_token.txt"
    rpc_token.write_text("test-token\n", encoding="utf-8")

    proc = subprocess.Popen(
        [sys.executable, "ops/xianyu_admin_api.py", "--host", "127.0.0.1", "--port", "18765"],
        cwd=work,
        env={**os.environ, "XIANYU_DB_RPC_TOKEN_FILE": str(rpc_token)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:18765/health", timeout=0.5) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError("admin api did not start")
        assert health["ok"] is True
        try:
            urllib.request.urlopen("http://127.0.0.1:18765/internal/ping", timeout=2)
            raise AssertionError("internal endpoint accepted a missing token")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        internal = urllib.request.Request(
            "http://127.0.0.1:18765/internal/query",
            data=json.dumps({"sql": "SELECT COUNT(*) AS count FROM orders", "args": []}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Xianyu-DB-Token": "test-token"},
            method="POST",
        )
        with urllib.request.urlopen(internal, timeout=2) as resp:
            internal_payload = json.loads(resp.read().decode("utf-8"))
        assert internal_payload == {"ok": True, "rows": [{"count": 0}]}
        client = XianyuDbClient(work, base_url="http://127.0.0.1:18765", token_file=rpc_token)
        assert client.scalar("SELECT COUNT(*) AS count FROM orders") == 0
        req = urllib.request.Request(
            "http://127.0.0.1:18765/redeliver?topic=6337&dry_run=1",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
        assert payload["dry_run"] is True
        assert payload["code"] == "TEATIME-USED"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
