import sqlite3
from pathlib import Path

import pytest

from xianyu_state import UnifiedState
import ops.xianyu_readonly_panel as panel


def test_panel_direct_send_task_lifecycle(tmp_path):
    db = tmp_path / "state.db"
    state = UnifiedState(str(db))
    task_id = state.create_panel_direct_send_task(
        "chat1", "user1", "item1", "客户", "你好", "图片", "https://example.com/a.jpg"
    )
    assert task_id > 0

    claimed = state.claim_panel_direct_send_tasks(limit=5)
    assert len(claimed) == 1
    assert claimed[0]["id"] == task_id
    assert claimed[0]["chat_id"] == "chat1"

    assert state.claim_panel_direct_send_tasks(limit=5) == []
    state.mark_panel_direct_send_task(task_id, "sent")
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT status, sent_at, error FROM panel_direct_send_tasks WHERE id=?", (task_id,)).fetchone()
    assert row["status"] == "sent"
    assert row["sent_at"]
    assert row["error"] == ""


def test_cookie_summary_masks_to_counts_only():
    summary = panel.cookie_summary("unb=123; cookie2=abc; _m_h5_tk=tok_1; foo=bar")
    assert summary["count"] == 4
    assert "unb" in summary["core_present"]
    assert "_m_h5_tk_enc" in summary["core_missing"]
    assert len(summary["fingerprint"]) == 12
    assert "123" not in str(summary)
    assert "abc" not in str(summary)


def test_write_env_payload_creates_backup(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    notify = tmp_path / ".notify.env"
    env.write_text("MODEL_NAME=old\nCOOKIES_STR=secret\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr(panel, "NOTIFY_ENV_PATH", notify)
    monkeypatch.setattr(panel, "audit", lambda *a, **k: None)

    result = panel.write_env_payload({"name": ".env", "text": "MODEL_NAME=new\n", "restart": False})
    assert result["ok"] is True
    assert env.read_text(encoding="utf-8") == "MODEL_NAME=new\n"
    backups = list(tmp_path.glob(".env.backup.*-panel-edit"))
    assert len(backups) == 1
    assert "COOKIES_STR=secret" in backups[0].read_text(encoding="utf-8")
