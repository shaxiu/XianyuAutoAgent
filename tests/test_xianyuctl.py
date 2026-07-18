import json
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_redeliver_reuses_used_code_without_consuming_inventory(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    work = tmp_path / "project"
    (work / "ops").mkdir(parents=True)
    (work / "data").mkdir()

    script = project_root / "ops" / "xianyuctl.py"
    target_script = work / "ops" / "xianyuctl.py"
    target_script.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
    (work / "xianyu_state.py").write_text((project_root / "xianyu_state.py").read_text(encoding="utf-8"), encoding="utf-8")
    (work / "xianyu_delivery.py").write_text((project_root / "xianyu_delivery.py").read_text(encoding="utf-8"), encoding="utf-8")

    subprocess.run(
        [sys.executable, "-c", "from xianyu_state import UnifiedState; UnifiedState('data/xianyu_agent.db')"],
        cwd=work,
        check=True,
    )
    state_db = work / "data" / "xianyu_agent.db"
    with sqlite3.connect(state_db) as conn:
        conn.execute(
            """
            INSERT INTO tg_topic_mapping
            (account_name, service_name, account_path, chat_id, user_id, item_id, customer_name, topic_message_id, created_at, updated_at)
            VALUES ('acct', 'svc', '/app', 'chat-1', 'user-1', 'item-1', 'buyer', 6337, 'now', 'now')
            """
        )
        conn.execute(
            """
            INSERT INTO license_codes(code,status,chat_id,user_id,item_id,customer_name,used_at,updated_at)
            VALUES('TEATIME-OLD','used','chat-1','user-1','item-1','buyer','2026-01-01T00:00:00','2026-01-01T00:00:00')
            """
        )
        conn.execute(
            """
            INSERT INTO license_codes(code,status,updated_at)
            VALUES('TEATIME-NEW','unused','2026-01-01T00:00:00')
            """
        )
        conn.commit()

    result = subprocess.run(
        [sys.executable, "ops/xianyuctl.py", "redeliver", "--topic", "6337"],
        cwd=work,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(result.stdout)
    assert payload["queued"] is True
    assert payload["kind"] == "redeliver"
    assert payload["code"] == "TEATIME-OLD"

    with sqlite3.connect(state_db) as conn:
        outbox = conn.execute("SELECT text, status FROM outbox").fetchone()
        unused = conn.execute("SELECT status FROM license_codes WHERE code='TEATIME-NEW'").fetchone()
        delivery = conn.execute("SELECT license_code, kind, status FROM deliveries").fetchone()
        order = conn.execute("SELECT delivery_status, license_code FROM orders").fetchone()
    assert outbox[1] == "pending"
    assert "TEATIME-OLD" in outbox[0]
    assert unused == ("unused",)
    assert delivery == ("TEATIME-OLD", "redeliver", "queued")
    assert order == ("ready_to_deliver", "TEATIME-OLD")

    subprocess.run(
        [sys.executable, "-c", "from xianyu_state import UnifiedState; s=UnifiedState('data/xianyu_agent.db'); s.mark_delivery_outbox_status(1, 'sent')"],
        cwd=work,
        check=True,
    )
    with sqlite3.connect(state_db) as conn:
        delivery = conn.execute("SELECT status FROM deliveries").fetchone()
        order = conn.execute("SELECT delivery_status, license_code FROM orders").fetchone()
    assert delivery == ("sent",)
    assert order == ("delivered", "TEATIME-OLD")
