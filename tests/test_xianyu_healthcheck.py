import json

import ops.xianyu_healthcheck as healthcheck


def test_recovered_token_error_is_not_active():
    logs = "\n".join([
        "Token API调用失败，错误信息: FAIL_SYS_TOKEN_EXOIRED",
        "检测到Set-Cookie，更新cookie",
        "Token获取成功",
        "收到心跳响应",
    ])

    assert healthcheck.has_recovery_after(
        logs,
        healthcheck.NETWORK_WARNING_PATTERNS,
        healthcheck.TOKEN_RECOVERY_PATTERNS,
    ) is True


def test_auth_patterns_cover_session_expired_and_token_empty():
    logs = "\n".join([
        "Token API调用失败: FAIL_SYS_SESSION_EXPIRED::Session过期",
        "Token API调用失败: FAIL_SYS_TOKEN_EMPTY::令牌为空",
    ])

    hits = healthcheck.count_patterns(logs, healthcheck.AUTH_PATTERNS)

    assert hits["FAIL_SYS_SESSION_EXPIRED"] == 1
    assert hits["FAIL_SYS_TOKEN_EMPTY"] == 1


def test_unrecovered_auth_error_is_critical():
    status, message, hits = healthcheck.classify_auth_incident(
        "Token API调用失败: FAIL_SYS_SESSION_EXPIRED::Session过期"
    )
    repeated_status, repeated_message, repeated_hits = healthcheck.classify_auth_incident(
        "\n".join([
            "Token API调用失败: FAIL_SYS_SESSION_EXPIRED::Session过期",
            "Token API调用失败: FAIL_SYS_SESSION_EXPIRED::Session过期",
        ])
    )

    assert status == repeated_status == "CRITICAL"
    assert message == repeated_message
    assert hits == {"FAIL_SYS_SESSION_EXPIRED": 1}
    assert repeated_hits == {"FAIL_SYS_SESSION_EXPIRED": 2}
    assert "未恢复的登录验证/风控错误" in message


def test_recovered_auth_error_is_warn_with_stable_message():
    first_logs = "\n".join([
        "Token API调用失败: FAIL_SYS_TOKEN_EMPTY::令牌为空",
        "Token获取成功",
    ])
    repeated_logs = "\n".join([
        "Token API调用失败: FAIL_SYS_TOKEN_EMPTY::令牌为空",
        "Token API调用失败: FAIL_SYS_TOKEN_EMPTY::令牌为空",
        "Token获取成功",
    ])

    first_status, first_message, first_hits = healthcheck.classify_auth_incident(first_logs)
    repeated_status, repeated_message, repeated_hits = healthcheck.classify_auth_incident(repeated_logs)

    assert first_status == repeated_status == "WARN"
    assert first_message == repeated_message == "最近 20 分钟出现过登录验证/风控错误，随后已恢复"
    assert first_hits == {"FAIL_SYS_TOKEN_EMPTY": 1}
    assert repeated_hits == {"FAIL_SYS_TOKEN_EMPTY": 2}


def test_main_marks_recovered_auth_error_as_warn(tmp_path, monkeypatch):
    logs = "\n".join([
        "Token API调用失败: FAIL_SYS_TOKEN_EMPTY::令牌为空",
        "Token获取成功",
    ])
    captured = {}
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(healthcheck, "LOG_DIR", log_dir)
    monkeypatch.setattr(healthcheck, "REPORT_FILE", log_dir / "last.txt")
    monkeypatch.setattr(healthcheck, "now_ts", lambda: 10_000)
    monkeypatch.setattr(healthcheck, "docker_available", lambda: (True, ""))
    monkeypatch.setattr(healthcheck, "container_status", lambda: ({
        "Status": "running",
        "ExitCode": 0,
        "StartedAt": "2026-07-14T14:16:44Z",
    }, ""))
    monkeypatch.setattr(healthcheck, "docker_logs_since", lambda minutes=20: logs)
    monkeypatch.setattr(healthcheck, "launchctl_status", lambda label: {
        "ok": True,
        "last_exit": 0,
    })
    monkeypatch.setattr(healthcheck, "read_ck_state", lambda: {
        "last_healthy_at": 10_000,
    })
    monkeypatch.setattr(healthcheck, "db_summary", lambda: {
        "ok": True,
        "text": "quick_check=ok journal_mode=wal",
    })
    monkeypatch.setattr(healthcheck, "maintenance_summary", lambda: {
        "ok": True,
        "severity": "ok",
        "text": "ok",
    })
    monkeypatch.setattr(healthcheck, "unified_business_summary", lambda: {
        "ok": True,
        "stale_reserved": [],
        "stale_queued": [],
        "ready_stale": [],
        "unused": 27,
        "order_counts": [],
        "delivery_counts": [],
        "license_counts": [],
    })
    monkeypatch.setattr(healthcheck, "load_state", lambda: {})
    monkeypatch.setattr(healthcheck, "save_state", lambda current: captured.update(current))
    monkeypatch.setattr(healthcheck, "should_emit_report", lambda current, previous, verbose=False: False)
    monkeypatch.setattr(healthcheck, "append_health_event", lambda current, previous, report: False)

    exit_code = healthcheck.main(["--no-alert"])

    assert exit_code == 1
    assert captured["status"] == "WARN"
    assert captured["failure_classes"] == ["platform_auth"]
    assert captured["warnings"] == ["最近 20 分钟出现过登录验证/风控错误，随后已恢复"]
    assert captured["problems"] == []


def test_maintenance_summary_marks_stale_backup(tmp_path, monkeypatch):
    state_file = tmp_path / "maintenance.json"
    state_file.write_text(json.dumps({
        "last_backup_success_at": 100,
        "last_success_at": 100,
        "last_error": "",
        "disk": {"free_bytes": 20 * 1024 ** 3},
        "last_backup": {"size_bytes": 1234},
    }), encoding="utf-8")
    monkeypatch.setattr(healthcheck, "MAINTENANCE_STATE_FILE", state_file)

    summary = healthcheck.maintenance_summary(now=100 + 25 * 3600)

    assert summary["severity"] == "critical"
    assert "超过 25 小时" in summary["text"]


def test_unchanged_report_is_rate_limited(monkeypatch):
    monkeypatch.setattr(healthcheck, "now_ts", lambda: 10_000)
    current = {
        "status": "OK",
        "problems": [],
        "warnings": [],
        "attentions": [],
        "failure_classes": [],
    }
    first = healthcheck.should_emit_report(current, {}, verbose=False)
    previous = dict(current)

    second = healthcheck.should_emit_report(dict(current), previous, verbose=False)

    assert first is True
    assert second is False


def test_health_event_only_appends_on_state_change(tmp_path, monkeypatch):
    event_log = tmp_path / "events.jsonl"
    monkeypatch.setattr(healthcheck, "EVENT_LOG_FILE", event_log)
    monkeypatch.setattr(healthcheck, "now_ts", lambda: 20_000)
    current = {
        "status": "OK",
        "problems": [],
        "warnings": [],
        "attentions": [],
        "failure_classes": [],
        "report_signature": "same",
    }

    assert healthcheck.append_health_event(current, {}, "report") is True
    assert healthcheck.append_health_event(current, {"report_signature": "same"}, "report") is False

    lines = event_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["status"] == "OK"


def test_continuity_resets_after_non_ok():
    first = healthcheck.continuity_fields("OK", {}, now=100)
    second = healthcheck.continuity_fields(
        "OK",
        {"status": "OK", **first},
        now=160,
    )
    failed = healthcheck.continuity_fields(
        "WARN",
        {"status": "OK", **second},
        now=200,
    )

    assert second["ok_since"] == 100
    assert second["consecutive_ok_checks"] == 2
    assert failed["ok_since"] == 0
    assert failed["consecutive_ok_checks"] == 0
    assert failed["last_non_ok_at"] == 200
