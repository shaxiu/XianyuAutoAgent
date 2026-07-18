#!/usr/bin/env python3
import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from xianyu_delivery import DeliveryError  # noqa: E402
from ops.xianyu_db_client import XianyuDbClient  # noqa: E402

DB_PATH = PROJECT / "data" / "xianyu_agent.db"
DB = XianyuDbClient(PROJECT)
REPORT_PATH = PROJECT / "logs" / "xianyu_healthcheck.last.txt"
STATIC_DIR = PROJECT / "web" / "panel"
ADMIN_PASSWORD_HASH_PATH = PROJECT / "data" / "xianyu_panel_admin_password.hash"
SESSION_SECRET_PATH = PROJECT / "data" / "xianyu_panel_session_secret.txt"
SESSION_COOKIE = "xianyu_panel_session"
SESSION_TTL_SECONDS = int(os.getenv("XIANYU_PANEL_SESSION_TTL_SECONDS", str(30 * 24 * 60 * 60)))
ENV_PATH = PROJECT / ".env"
NOTIFY_ENV_PATH = PROJECT / ".notify.env"
CONTAINER = "xianyuautoagent"
DEFAULT_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

LABELS = {
    "keepalive": "com.ziqiliang.xianyuautoagent.keepalive",
    "ck_guardian": "com.ziqiliang.xianyuautoagent.ck-guardian",
    "healthcheck": "com.ziqiliang.xianyuautoagent.healthcheck",
    "cloudflared": "com.ziqiliang.xianyuautoagent.cloudflared",
    "panel": "com.ziqiliang.xianyuautoagent.panel",
    "admin_api": "com.ziqiliang.xianyuautoagent.admin-api",
    "maintenance": "com.ziqiliang.xianyuautoagent.maintenance",
}

LOG_SOURCES = {
    "main": {"label": "主程序 Docker 日志", "type": "docker"},
    "health_report": {"label": "最新巡查报告", "type": "file", "path": REPORT_PATH},
    "healthcheck": {"label": "巡查任务日志", "type": "file", "path": PROJECT / "logs" / "healthcheck.launchd.out.log"},
    "healthcheck_err": {"label": "巡查错误日志", "type": "file", "path": PROJECT / "logs" / "healthcheck.launchd.err.log"},
    "health_events": {"label": "结构化故障事件", "type": "file", "path": PROJECT / "logs" / "health_events.jsonl"},
    "ck_guardian": {"label": "Cookie 守护日志", "type": "file", "path": PROJECT / "logs" / "ck_guardian.launchd.log"},
    "keepalive": {"label": "主程序保活日志", "type": "file", "path": PROJECT / "logs" / "keepalive.log"},
    "cloudflared": {"label": "Cloudflare Tunnel 日志", "type": "file", "path": PROJECT / "logs" / "cloudflared.launchd.err.log"},
    "panel": {"label": "控制台日志", "type": "file", "path": PROJECT / "logs" / "panel.launchd.out.log"},
    "panel_err": {"label": "控制台错误日志", "type": "file", "path": PROJECT / "logs" / "panel.launchd.err.log"},
    "maintenance": {"label": "数据库备份与日志维护", "type": "file", "path": PROJECT / "logs" / "maintenance.launchd.out.log"},
    "maintenance_err": {"label": "数据库备份与日志维护错误", "type": "file", "path": PROJECT / "logs" / "maintenance.launchd.err.log"},
}


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    return str(value)


def run(cmd, timeout=10, extra_env=None):
    try:
        env = os.environ.copy()
        env["PATH"] = DEFAULT_PATH + ":" + env.get("PATH", "")
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            env=env,
        )
        return proc.returncode, to_text(proc.stdout).strip(), to_text(proc.stderr).strip()
    except subprocess.TimeoutExpired as exc:
        return 124, to_text(exc.stdout).strip(), f"命令超时：{exc}"
    except Exception as exc:
        return 999, "", str(exc)


def connect():
    raise RuntimeError("production database access must use the container RPC")


def rows(query, args=()):
    return DB.query(query, args)


def one(query, args=(), default=None):
    return DB.scalar(query, args, default)


def execute_db(query, args=()):
    return int(DB.execute(query, args).get("rowcount") or 0)


def service():
    return DB


def init_panel_tables():
    DB.ensure_schema()


def audit(action, target="", detail=None, ok=True, error=""):
    try:
        init_panel_tables()
        payload = detail if isinstance(detail, str) else json.dumps(detail or {}, ensure_ascii=False, default=str)
        execute_db(
            "INSERT INTO panel_audit_log(action, target, detail, ok, error, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (str(action or ""), str(target or ""), payload[:4000], 1 if ok else 0, str(error or "")[:1200], now_text()),
        )
    except Exception:
        pass


def launchctl_target(label):
    return f"gui/{os.getuid()}/{label}"


def launch_status(label):
    code, out, err = run(["launchctl", "list", label], timeout=8)
    if code != 0:
        return {"loaded": False, "label": label, "pid": None, "last_exit": None, "error": err or out or "未加载"}
    try:
        data = json.loads(out)
        return {
            "loaded": True,
            "label": label,
            "pid": data.get("PID"),
            "last_exit": data.get("LastExitStatus"),
            "disabled": False,
        }
    except Exception:
        pid = None
        last_exit = None
        for line in out.splitlines():
            stripped = line.strip().strip(";")
            if stripped.startswith('"PID"') and "=" in stripped:
                value = stripped.split("=", 1)[1].strip()
                try:
                    pid = int(value)
                except Exception:
                    pid = value
            if stripped.startswith('"LastExitStatus"') and "=" in stripped:
                value = stripped.split("=", 1)[1].strip()
                try:
                    last_exit = int(value)
                except Exception:
                    last_exit = value
        return {"loaded": True, "label": label, "pid": pid, "last_exit": last_exit}


def docker_state():
    code, out, err = run(["docker", "inspect", CONTAINER, "--format", "{{json .State}}"], timeout=12)
    if code != 0:
        return {"ok": False, "exists": False, "status": "missing", "error": err or out}
    try:
        state = json.loads(out)
        return {
            "ok": state.get("Status") == "running",
            "exists": True,
            "status": state.get("Status"),
            "running": bool(state.get("Running")),
            "started_at": state.get("StartedAt"),
            "finished_at": state.get("FinishedAt"),
            "exit_code": state.get("ExitCode"),
            "error": state.get("Error"),
        }
    except Exception as exc:
        return {"ok": False, "exists": True, "status": "unknown", "error": str(exc)}


def ck_state():
    try:
        value = json.loads((PROJECT / "data" / "ck_guardian_state.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def report_text(limit=5000):
    try:
        return REPORT_PATH.read_text(encoding="utf-8", errors="ignore")[-limit:]
    except Exception:
        return ""


def count_by(table, field):
    try:
        return rows(f"SELECT {field} AS status, COUNT(*) AS count FROM {table} GROUP BY {field} ORDER BY count DESC")
    except Exception:
        return []


def recent_orders(limit=20, query="", status=""):
    where = []
    args = []
    if status:
        where.append("delivery_status = ?")
        args.append(status)
    if query:
        like = f"%{query}%"
        where.append("(chat_id LIKE ? OR user_id LIKE ? OR item_id LIKE ? OR customer_name LIKE ? OR license_code LIKE ? OR last_error LIKE ?)")
        args.extend([like, like, like, like, like, like])
    sql = """
        SELECT id, chat_id, user_id, item_id, customer_name, payment_status,
               confirmation_status, delivery_status, license_code, platform_echo_seen,
               last_error, created_at, updated_at
        FROM orders
    """
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY datetime(replace(updated_at,'T',' ')) DESC, id DESC LIMIT ?"
    args.append(max(1, min(int(limit or 20), 200)))
    return rows(sql, args)


def recent_outbox(limit=20, query="", status=""):
    where = []
    args = []
    if status:
        where.append("status = ?")
        args.append(status)
    if query:
        like = f"%{query}%"
        where.append("(chat_id LIKE ? OR user_id LIKE ? OR item_id LIKE ? OR customer_name LIKE ? OR text LIKE ? OR error LIKE ?)")
        args.extend([like, like, like, like, like, like])
    sql = """
        SELECT id, chat_id, user_id, item_id, customer_name, status,
               substr(text,1,220) AS text, error, created_at, updated_at
        FROM outbox
    """
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY datetime(replace(updated_at,'T',' ')) DESC, id DESC LIMIT ?"
    args.append(max(1, min(int(limit or 20), 200)))
    return rows(sql, args)


def recent_topics(limit=30):
    return rows(
        """
        SELECT topic_message_id, chat_id, user_id, item_id, customer_name, account_name, service_name, updated_at
        FROM tg_topic_mapping
        ORDER BY datetime(replace(updated_at,'T',' ')) DESC, id DESC
        LIMIT ?
        """,
        (max(1, min(int(limit or 30), 200)),),
    )


def manual_sessions(limit=30):
    return rows(
        """
        SELECT chat_id, entered_at, expires_at, updated_at
        FROM manual_mode_sessions
        ORDER BY expires_at DESC
        LIMIT ?
        """,
        (max(1, min(int(limit or 30), 200)),),
    )


def safe_config_summary():
    keys = []
    for path in (ENV_PATH, NOTIFY_ENV_PATH):
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#") or "=" not in raw:
                continue
            key, value = raw.split("=", 1)
            key = key.strip()
            upper = key.upper()
            sensitive = any(word in upper for word in ["TOKEN", "KEY", "SECRET", "COOKIE", "PASSWORD", "AUTH"])
            visible = "已设置" if value.strip() else "空"
            if not sensitive:
                visible = value.strip()[:80]
            keys.append({"file": path.name, "key": key, "value": visible, "sensitive": sensitive})
    return keys


def validate_env_name(name):
    name = str(name or ".env").strip()
    if name not in {".env", ".notify.env"}:
        raise ValueError("只允许编辑 .env 或 .notify.env")
    return name


def env_path_for(name):
    return ENV_PATH if validate_env_name(name) == ".env" else NOTIFY_ENV_PATH


def read_env_payload(name=".env"):
    path = env_path_for(name)
    text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
    return {"ok": True, "name": validate_env_name(name), "text": text, "exists": path.exists(), "updated_at": path.stat().st_mtime if path.exists() else None}


def backup_file(path, suffix):
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.backup.{timestamp}-{suffix}")
    if path.exists():
        shutil.copy2(path, backup)
    return backup


def write_env_payload(body):
    name = validate_env_name(body.get("name") or ".env")
    text = body.get("text")
    if not isinstance(text, str):
        raise ValueError("缺少配置文本")
    if "\x00" in text:
        raise ValueError("配置文本包含非法字符")
    if not text.endswith("\n"):
        text += "\n"
    path = env_path_for(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = backup_file(path, "panel-edit")
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)
    audit("env_save", name, {"backup": backup.name, "bytes": len(text.encode("utf-8"))}, True)
    detail = {"name": name, "backup": backup.name, "bytes": len(text.encode("utf-8"))}
    if body.get("restart"):
        detail["restart"] = control_main("restart")
    return operation_result(True, f"{name} 已保存", detail)


def parse_env_text(text):
    values = {}
    for line in str(text or "").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def read_env_values(path=ENV_PATH):
    try:
        return parse_env_text(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return {}


def set_env_value_text(text, key, value):
    lines = str(text or "").splitlines()
    out = []
    found = False
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line and line.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        if out and out[-1].strip():
            out.append("")
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n"


def cookie_summary(cookie_text):
    names = []
    for part in str(cookie_text or "").split(";"):
        if "=" in part:
            name = part.split("=", 1)[0].strip()
            if name:
                names.append(name)
    core = {"unb", "cookie2", "_m_h5_tk", "_m_h5_tk_enc"}
    return {
        "count": len(set(names)),
        "core_present": sorted(core & set(names)),
        "core_missing": sorted(core - set(names)),
        "fingerprint": hashlib.sha256(str(cookie_text or "").encode("utf-8")).hexdigest()[:12] if cookie_text else "",
    }


def ck_status_payload():
    env = read_env_values(ENV_PATH)
    ck = ck_state()
    summary = cookie_summary(env.get("COOKIES_STR", ""))
    return {"ok": True, "cookie": summary, "guardian": ck, "report": report_text(2500)}


def paste_ck_payload(body):
    cookie = str(body.get("cookies_str") or "").strip()
    if not cookie:
        raise ValueError("缺少 COOKIES_STR")
    summary = cookie_summary(cookie)
    if "unb" not in summary["core_present"]:
        raise ValueError("CK 缺少核心字段 unb，拒绝写入")
    path = ENV_PATH
    current = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
    backup = backup_file(path, "panel-cookie")
    new_text = set_env_value_text(current, "COOKIES_STR", cookie)
    path.write_text(new_text, encoding="utf-8")
    os.chmod(path, 0o600)
    audit("ck_paste", "COOKIES_STR", {"backup": backup.name, "summary": summary}, True)
    detail = {"backup": backup.name, "cookie": summary}
    if body.get("restart"):
        detail["restart"] = control_main("restart")
    return operation_result(True, "COOKIES_STR 已写入 .env", detail)


def run_ck_guardian(action="dry_run"):
    if action == "dry_run":
        cmd = ["python3", "ops/chrome_ck_guardian.py", "--dry-run", "--no-open", "--no-restart", "--print-mask"]
        timeout = 90
    elif action == "refresh":
        cmd = ["python3", "ops/chrome_ck_guardian.py", "--no-restart", "--print-mask"]
        timeout = 150
    elif action == "force_open":
        cmd = ["python3", "ops/chrome_ck_guardian.py", "--force-open", "--no-restart", "--print-mask"]
        timeout = 180
    else:
        raise ValueError("不支持的 CK 操作")
    code, out, err = run(cmd, timeout=timeout)
    ok = code == 0
    audit("ck_guardian", action, {"code": code}, ok, err if not ok else "")
    return operation_result(ok, "CK 操作已执行" if ok else "CK 操作失败", {"action": action}, code, out, err)


def token_probe_payload():
    script = """
import json, os
from utils.xianyu_utils import trans_cookies, generate_device_id
from XianyuApis import XianyuApis
ck=os.getenv('COOKIES_STR','')
api=XianyuApis()
cookies=trans_cookies(ck)
api.session.cookies.update(cookies)
myid=cookies.get('unb','')
result={'has_unb': bool(myid)}
if myid:
    token=api.get_token(generate_device_id(myid), 0)
    data=token.get('data') if isinstance(token, dict) else {}
    access=data.get('accessToken') if isinstance(data, dict) else ''
    result.update({'token_ok': bool(token and not token.get('error') and access), 'error': token.get('error','') if isinstance(token, dict) else '', 'message': token.get('message','') if isinstance(token, dict) else ''})
print(json.dumps(result, ensure_ascii=False))
""".strip()
    code, out, err = run(
        ["docker", "exec", "-e", "DISABLE_INTERACTIVE_COOKIE_PROMPT=1", CONTAINER, "python", "-c", script],
        timeout=45,
    )
    parsed = {}
    try:
        parsed = json.loads(out.splitlines()[-1]) if out.strip() else {}
    except Exception:
        parsed = {"raw": out[-1000:]}
    ok = code == 0 and bool(parsed.get("token_ok"))
    audit("ck_token_probe", "COOKIES_STR", parsed, ok, err if not ok else "")
    return operation_result(ok, "Token 验证通过" if ok else "Token 验证失败", parsed, code, "", err)


def recovery_payload(body=None):
    steps = []
    first = run_healthcheck_now()
    steps.append({"step": "healthcheck_before", "result": first})
    status = status_payload()
    need_recover = status.get("warnings") or not status.get("docker", {}).get("ok")
    if need_recover:
        ck = run_ck_guardian("refresh")
        steps.append({"step": "ck_guardian_refresh", "result": ck})
        if not status.get("docker", {}).get("ok") or (body or {}).get("restart"):
            restart = control_main("restart")
            steps.append({"step": "restart_main", "result": restart})
    second = run_healthcheck_now()
    steps.append({"step": "healthcheck_after", "result": second})
    final_status = status_payload()
    ok = not final_status.get("warnings") and bool(final_status.get("docker", {}).get("ok"))
    audit("one_click_recovery", "system", {"steps": len(steps), "warnings": final_status.get("warnings")}, ok)
    return operation_result(ok, "一键恢复完成" if ok else "一键恢复已执行，但仍有警告", {"steps": steps, "final_status": final_status})


def conversations_payload(limit=80, query=""):
    init_panel_tables()
    limit = max(1, min(int(limit or 80), 300))
    like = f"%{query}%"
    args = []
    where = ""
    if query:
        where = "WHERE COALESCE(t.chat_id, o.chat_id, m.chat_id) LIKE ? OR COALESCE(t.user_id, o.user_id, '') LIKE ? OR COALESCE(t.item_id, o.item_id, '') LIKE ? OR COALESCE(t.customer_name, o.customer_name, '') LIKE ?"
        args = [like, like, like, like]
    sql = f"""
        WITH latest_msg AS (
          SELECT chat_id, MAX(id) AS last_message_id, COUNT(*) AS message_count
          FROM messages WHERE chat_id IS NOT NULL AND chat_id!='' GROUP BY chat_id
        )
        SELECT
          COALESCE(t.chat_id, o.chat_id, m.chat_id) AS chat_id,
          COALESCE(NULLIF(t.user_id,''), NULLIF(o.user_id,''), '') AS user_id,
          COALESCE(NULLIF(t.item_id,''), NULLIF(o.item_id,''), '') AS item_id,
          COALESCE(NULLIF(t.customer_name,''), NULLIF(o.customer_name,''), '') AS customer_name,
          t.topic_message_id,
          o.payment_status, o.confirmation_status, o.delivery_status, o.last_error,
          m.message_count,
          msg.content AS last_message,
          msg.timestamp AS last_message_at,
          mm.expires_at AS manual_expires_at
        FROM latest_msg m
        LEFT JOIN messages msg ON msg.id=m.last_message_id
        LEFT JOIN tg_topic_mapping t ON t.chat_id=m.chat_id
        LEFT JOIN orders o ON o.chat_id=m.chat_id AND (t.user_id='' OR o.user_id=t.user_id) AND (t.item_id='' OR o.item_id=t.item_id)
        LEFT JOIN manual_mode_sessions mm ON mm.chat_id=m.chat_id
        {where}
        GROUP BY COALESCE(t.chat_id, o.chat_id, m.chat_id)
        ORDER BY datetime(msg.timestamp) DESC, m.last_message_id DESC
        LIMIT ?
    """
    return {"ok": True, "conversations": rows(sql, [*args, limit])}


def conversation_detail_payload(chat_id, limit=120):
    init_panel_tables()
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        raise ValueError("缺少 chat_id")
    limit = max(1, min(int(limit or 120), 500))
    messages = rows(
        "SELECT id, chat_id, user_id, item_id, role, content, timestamp FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?",
        (chat_id, limit),
    )
    messages.reverse()
    return {
        "ok": True,
        "chat_id": chat_id,
        "messages": messages,
        "orders": rows("SELECT * FROM orders WHERE chat_id=? ORDER BY id DESC LIMIT 20", (chat_id,)),
        "topics": rows("SELECT * FROM tg_topic_mapping WHERE chat_id=? ORDER BY id DESC LIMIT 20", (chat_id,)),
        "manual": rows("SELECT * FROM manual_mode_sessions WHERE chat_id=? LIMIT 1", (chat_id,)),
        "direct_tasks": rows("SELECT * FROM panel_direct_send_tasks WHERE chat_id=? ORDER BY id DESC LIMIT 50", (chat_id,)),
    }


def direct_send_payload(body):
    init_panel_tables()
    chat_id = str(body.get("chat_id") or "").strip()
    user_id = str(body.get("user_id") or "").strip()
    item_id = str(body.get("item_id") or "").strip()
    customer_name = str(body.get("customer_name") or "").strip()
    text = str(body.get("text") or "").strip()
    media_type = str(body.get("media_type") or "").strip()
    media_url = str(body.get("media_url") or "").strip()
    if not chat_id:
        raise ValueError("缺少 chat_id")
    if not user_id:
        row = rows("SELECT user_id, item_id, customer_name FROM tg_topic_mapping WHERE chat_id=? ORDER BY updated_at DESC LIMIT 1", (chat_id,))
        if row:
            user_id = user_id or row[0].get("user_id") or ""
            item_id = item_id or row[0].get("item_id") or ""
            customer_name = customer_name or row[0].get("customer_name") or ""
    if not user_id:
        row = rows("SELECT user_id, item_id, customer_name FROM orders WHERE chat_id=? ORDER BY updated_at DESC LIMIT 1", (chat_id,))
        if row:
            user_id = user_id or row[0].get("user_id") or ""
            item_id = item_id or row[0].get("item_id") or ""
            customer_name = customer_name or row[0].get("customer_name") or ""
    if not user_id:
        raise ValueError("缺少 user_id，无法确定闲鱼接收方")
    if not text and not media_url:
        raise ValueError("缺少发送内容")
    result = DB.execute(
        """
        INSERT INTO panel_direct_send_tasks
        (chat_id, user_id, item_id, customer_name, text, media_type, media_url, status, created_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'panel', ?, ?)
        """,
        (chat_id, user_id, item_id, customer_name, text, media_type, media_url, now_text(), now_text()),
    )
    task_id = int(result.get("lastrowid") or 0)
    audit("direct_send_create", chat_id, {"task_id": task_id, "user_id": user_id, "item_id": item_id, "has_media": bool(media_url)}, True)
    return operation_result(True, "已创建面板直发任务，主程序在线后会直接发给闲鱼客户", {"task_id": task_id, "chat_id": chat_id, "user_id": user_id, "item_id": item_id})


def direct_tasks_payload(limit=80, status=""):
    init_panel_tables()
    args = []
    where = ""
    if status:
        where = "WHERE status=?"
        args.append(status)
    args.append(max(1, min(int(limit or 80), 300)))
    return {"ok": True, "tasks": rows(f"SELECT * FROM panel_direct_send_tasks {where} ORDER BY id DESC LIMIT ?", args)}


def audit_payload(limit=120):
    init_panel_tables()
    return {"ok": True, "audit": rows("SELECT * FROM panel_audit_log ORDER BY id DESC LIMIT ?", (max(1, min(int(limit or 120), 500)),))}


def status_payload():
    report = report_text()
    docker = docker_state()
    licenses = count_by("license_codes", "status")
    orders = count_by("orders", "delivery_status")
    deliveries = count_by("deliveries", "status")
    outbox = count_by("outbox", "status")
    warnings = []
    if not docker.get("ok"):
        warnings.append("主程序容器未运行")
    if "闲鱼自动回复巡查：OK" not in report:
        warnings.append("最新巡查报告不是 OK")
    unused = next((int(item.get("count") or 0) for item in licenses if item.get("status") == "unused"), 0)
    if unused < 3:
        warnings.append(f"卡密库存偏低：未使用={unused}")
    return {
        "ok": True,
        "panel": "闲鱼项目控制台",
        "status": "正常" if not warnings else "警告",
        "checked_at": int(time.time()),
        "checked_at_text": now_text(),
        "warnings": warnings,
        "docker": docker,
        "launchd": {name: launch_status(label) for name, label in LABELS.items()},
        "ck": ck_state(),
        "counts": {
            "orders": orders,
            "licenses": licenses,
            "deliveries": deliveries,
            "outbox": outbox,
            "topics": one("SELECT COUNT(*) FROM tg_topic_mapping", default=0),
            "messages": one("SELECT COUNT(*) FROM messages", default=0),
            "manual_sessions": one("SELECT COUNT(*) FROM manual_mode_sessions", default=0),
            "direct_tasks": count_by("panel_direct_send_tasks", "status"),
        },
        "recent_orders": recent_orders(20),
        "recent_outbox": recent_outbox(20),
        "recent_topics": recent_topics(20),
        "manual_sessions": manual_sessions(20),
        "logs": {key: value["label"] for key, value in LOG_SOURCES.items()},
        "config": safe_config_summary(),
        "report": report,
    }


def configured_token():
    return os.getenv("XIANYU_PANEL_TOKEN", "").strip()


def password_record(password):
    salt = os.urandom(16)
    iterations = 260000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}\n".format(
        iterations,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def save_admin_password(password):
    ADMIN_PASSWORD_HASH_PATH.parent.mkdir(parents=True, exist_ok=True)
    ADMIN_PASSWORD_HASH_PATH.write_text(password_record(password), encoding="utf-8")
    os.chmod(ADMIN_PASSWORD_HASH_PATH, 0o600)


def admin_password_hash():
    try:
        return ADMIN_PASSWORD_HASH_PATH.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def verify_admin_password(password):
    stored = admin_password_hash()
    if not stored or not password:
        return False
    try:
        method, iterations, salt_b64, digest_b64 = stored.split("$", 3)
        if method != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_b64.encode("ascii"))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def session_secret():
    env_secret = os.getenv("XIANYU_PANEL_SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    token = configured_token()
    if token:
        return token.encode("utf-8")
    try:
        if not SESSION_SECRET_PATH.exists():
            SESSION_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
            SESSION_SECRET_PATH.write_text(secrets.token_urlsafe(32) + "\n", encoding="utf-8")
            os.chmod(SESSION_SECRET_PATH, 0o600)
        return SESSION_SECRET_PATH.read_text(encoding="utf-8").strip().encode("utf-8")
    except Exception:
        return b"xianyu-panel-fallback-session-secret"


def make_session_value(now=None):
    now = int(now or time.time())
    expires = now + SESSION_TTL_SECONDS
    msg = f"v1:{expires}".encode("utf-8")
    sig = hmac.new(session_secret(), msg, hashlib.sha256).hexdigest()
    return f"v1.{expires}.{sig}"


def session_is_valid(cookie_header):
    if not cookie_header:
        return False
    try:
        jar = cookies.SimpleCookie()
        jar.load(cookie_header)
        morsel = jar.get(SESSION_COOKIE)
        if not morsel:
            return False
        version, expires_raw, sig = morsel.value.split(".", 2)
        if version != "v1":
            return False
        expires = int(expires_raw)
        if expires < int(time.time()):
            return False
        msg = f"v1:{expires}".encode("utf-8")
        expected = hmac.new(session_secret(), msg, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)
    except Exception:
        return False


def session_cookie_header(value=None, max_age=None):
    if value is None:
        value = make_session_value()
    if max_age is None:
        max_age = SESSION_TTL_SECONDS
    return f"{SESSION_COOKIE}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax"


def operation_result(ok, message, detail=None, code=0, stdout="", stderr=""):
    return {
        "ok": bool(ok),
        "message": message,
        "detail": detail or {},
        "command_code": code,
        "stdout": stdout[-4000:] if stdout else "",
        "stderr": stderr[-4000:] if stderr else "",
        "checked_at_text": now_text(),
    }


def control_main(action):
    if action == "start":
        run(["launchctl", "enable", launchctl_target(LABELS["keepalive"])], timeout=8)
        code, out, err = run(
            ["docker", "compose", "-f", "docker-compose.yml", "up", "-d"],
            timeout=120,
            extra_env={"COMPOSE_PROJECT_NAME": "xianyuautoagent"},
        )
        return operation_result(code == 0, "主程序启动命令已执行" if code == 0 else "主程序启动失败", code=code, stdout=out, stderr=err)
    if action == "stop":
        run(["launchctl", "disable", launchctl_target(LABELS["keepalive"])], timeout=8)
        code, out, err = run(["docker", "stop", CONTAINER], timeout=60)
        return operation_result(code == 0, "主程序已停止，保活任务已暂停" if code == 0 else "主程序停止失败", code=code, stdout=out, stderr=err)
    if action == "restart":
        run(["launchctl", "enable", launchctl_target(LABELS["keepalive"])], timeout=8)
        state = docker_state()
        if state.get("exists"):
            code, out, err = run(["docker", "restart", CONTAINER], timeout=90)
        else:
            code, out, err = run(
                ["docker", "compose", "-f", "docker-compose.yml", "up", "-d"],
                timeout=120,
                extra_env={"COMPOSE_PROJECT_NAME": "xianyuautoagent"},
            )
        return operation_result(code == 0, "主程序重启命令已执行" if code == 0 else "主程序重启失败", code=code, stdout=out, stderr=err)
    if action == "logs":
        return get_log_payload("main", 200)
    raise ValueError("不支持的主程序操作")


def control_launchd(target, action):
    if target not in LABELS:
        raise ValueError("未知任务")
    label = LABELS[target]
    if target == "cloudflared" and action == "stop":
        raise ValueError("不允许从网页停止 Cloudflare Tunnel，否则你会立刻失去远程控制台访问。可以使用“重启 Tunnel”。")
    if target == "panel" and action in {"stop", "restart"}:
        raise ValueError("不允许从网页停止当前控制台。")
    if action == "restart":
        code, out, err = run(["launchctl", "kickstart", "-k", launchctl_target(label)], timeout=30)
        return operation_result(code == 0, "任务重启命令已执行" if code == 0 else "任务重启失败", {"target": target}, code, out, err)
    if action == "run":
        code, out, err = run(["launchctl", "kickstart", "-k", launchctl_target(label)], timeout=30)
        return operation_result(code == 0, "任务已手动触发" if code == 0 else "任务触发失败", {"target": target}, code, out, err)
    if action == "enable":
        code, out, err = run(["launchctl", "enable", launchctl_target(label)], timeout=15)
        return operation_result(code == 0, "任务已启用" if code == 0 else "任务启用失败", {"target": target}, code, out, err)
    if action == "disable":
        code, out, err = run(["launchctl", "disable", launchctl_target(label)], timeout=15)
        return operation_result(code == 0, "任务已停用" if code == 0 else "任务停用失败", {"target": target}, code, out, err)
    raise ValueError("不支持的任务操作")


def run_healthcheck_now():
    code, out, err = run(["python3", "ops/xianyu_healthcheck.py"], timeout=90)
    return operation_result(code == 0, "巡查已执行" if code == 0 else "巡查执行失败", code=code, stdout=out, stderr=err)


def find_order_identity(body):
    order_id = str(body.get("order_id") or "").strip()
    if order_id:
        found = rows("SELECT * FROM orders WHERE id=? LIMIT 1", (order_id,))
        if not found:
            raise ValueError(f"找不到订单 ID：{order_id}")
        row = found[0]
        return {
            "chat_id": row.get("chat_id") or "",
            "user_id": row.get("user_id") or "",
            "item_id": row.get("item_id") or "",
            "order_id": int(row.get("id")),
        }
    chat_id = str(body.get("chat_id") or "").strip()
    if not chat_id:
        raise ValueError("缺少订单 ID 或 chat_id")
    return {
        "chat_id": chat_id,
        "user_id": str(body.get("user_id") or ""),
        "item_id": str(body.get("item_id") or ""),
        "order_id": None,
    }


def order_action(body):
    action = str(body.get("action") or "").strip()
    ident = find_order_identity(body)
    kwargs = {"chat_id": ident["chat_id"], "user_id": ident["user_id"], "item_id": ident["item_id"]}
    if action == "hold":
        payload = DB.post("/hold", {**kwargs, "reason": str(body.get("reason") or "人工挂起")})
        return operation_result(True, "订单已挂起", payload)
    if action == "resume":
        payload = DB.post("/resume", kwargs)
        return operation_result(True, "订单已恢复为可发货", payload)
    if action == "confirm_paid":
        payload = DB.post("/confirm-paid", kwargs)
        return operation_result(True, "订单已确认付款", payload)
    if action == "deliver":
        payload = DB.post("/deliver", {
            **kwargs,
            "code": str(body.get("code") or ""),
            "force": bool(body.get("force")),
            "dry_run": bool(body.get("dry_run")),
        })
        return operation_result(True, "已加入发货队列" if not body.get("dry_run") else "发货预演成功", payload)
    if action == "redeliver":
        payload = DB.post("/redeliver", {
            **kwargs,
            "code": str(body.get("code") or ""),
            "dry_run": bool(body.get("dry_run")),
        })
        return operation_result(True, "已加入重发队列" if not body.get("dry_run") else "重发预演成功", payload)
    raise ValueError("不支持的订单操作")


def outbox_action(body):
    action = str(body.get("action") or "").strip()
    outbox_id = str(body.get("outbox_id") or "").strip()
    if not outbox_id:
        raise ValueError("缺少 outbox_id")
    now = now_text()
    if action == "retry":
        count = execute_db("UPDATE outbox SET status='pending', error=NULL, updated_at=? WHERE id=?", (now, outbox_id))
        return operation_result(count > 0, "发件记录已重新放回待发送队列", {"updated": count})
    if action == "cancel":
        count = execute_db("UPDATE outbox SET status='cancelled', error='管理员取消', updated_at=? WHERE id=?", (now, outbox_id))
        return operation_result(count > 0, "发件记录已取消", {"updated": count})
    if action == "fail":
        reason = str(body.get("reason") or "管理员标记失败")
        count = execute_db("UPDATE outbox SET status='failed', error=?, updated_at=? WHERE id=?", (reason, now, outbox_id))
        return operation_result(count > 0, "发件记录已标记失败", {"updated": count})
    raise ValueError("不支持的发件操作")


def manual_session_action(body):
    action = str(body.get("action") or "").strip()
    chat_id = str(body.get("chat_id") or "").strip()
    if not chat_id:
        raise ValueError("缺少 chat_id")
    now_epoch = time.time()
    ttl = max(60, min(int(body.get("ttl_seconds") or 3600), 30 * 24 * 3600))
    if action == "enter":
        execute_db(
            """
            INSERT INTO manual_mode_sessions(chat_id, entered_at, expires_at, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id) DO UPDATE SET
              entered_at=excluded.entered_at,
              expires_at=excluded.expires_at,
              updated_at=CURRENT_TIMESTAMP
            """,
            (chat_id, now_epoch, now_epoch + ttl),
        )
        return operation_result(True, "已进入人工接管模式", {"chat_id": chat_id, "ttl_seconds": ttl})
    if action == "exit":
        count = execute_db("DELETE FROM manual_mode_sessions WHERE chat_id=?", (chat_id,))
        return operation_result(True, "已退出人工接管模式", {"chat_id": chat_id, "deleted": count})
    raise ValueError("不支持的人工接管操作")


def get_log_payload(name, lines=160):
    source = LOG_SOURCES.get(name)
    if not source:
        raise ValueError("未知日志")
    lines = max(20, min(int(lines or 160), 1000))
    if source["type"] == "docker":
        code, out, err = run(["docker", "logs", "--tail", str(lines), CONTAINER], timeout=30)
        text = out + ("\n" + err if err else "")
        return {"ok": code == 0, "name": name, "label": source["label"], "text": text[-60000:], "command_code": code, "error": err if code != 0 else ""}
    path = source["path"]
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
        tail = "\n".join(text.splitlines()[-lines:])
        return {"ok": True, "name": name, "label": source["label"], "text": tail, "path": str(path)}
    except Exception as exc:
        return {"ok": False, "name": name, "label": source["label"], "text": "", "error": str(exc), "path": str(path)}


class Handler(BaseHTTPRequestHandler):
    server_version = "XianyuControlPanel/1.0"

    def log_message(self, format, *args):
        return

    def send_bytes(self, body, content_type="application/octet-stream", status=200, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, payload, status=200, headers=None):
        self.send_bytes(
            json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"),
            "application/json; charset=utf-8",
            status,
            headers=headers,
        )

    def read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="ignore")
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def authorized(self):
        token = configured_token()
        if token:
            auth = self.headers.get("Authorization", "")
            if auth == f"Bearer {token}":
                return True
            query = parse_qs(urlparse(self.path).query)
            if query.get("token", [""])[-1] == token:
                return True
        if session_is_valid(self.headers.get("Cookie", "")):
            return True
        return not token and not admin_password_hash()

    def require_auth(self):
        if self.authorized():
            return True
        self.send_json({"ok": False, "error": "请先输入管理员密码登录"}, 401)
        return False

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/status":
            if not self.require_auth():
                return
            try:
                self.send_json(status_payload())
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return
        if parsed.path == "/api/orders":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            self.send_json({"ok": True, "orders": recent_orders(query.get("limit", [50])[-1], query.get("q", [""])[-1], query.get("status", [""])[-1])})
            return
        if parsed.path == "/api/outbox":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            self.send_json({"ok": True, "outbox": recent_outbox(query.get("limit", [50])[-1], query.get("q", [""])[-1], query.get("status", [""])[-1])})
            return
        if parsed.path == "/api/logs":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            try:
                self.send_json(get_log_payload(query.get("name", ["main"])[-1], query.get("lines", [160])[-1]))
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return
        if parsed.path == "/api/config":
            if not self.require_auth():
                return
            self.send_json({"ok": True, "config": safe_config_summary()})
            return
        if parsed.path == "/api/env":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            try:
                self.send_json(read_env_payload(query.get("name", [".env"])[-1]))
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return
        if parsed.path == "/api/ck/status":
            if not self.require_auth():
                return
            self.send_json(ck_status_payload())
            return
        if parsed.path == "/api/conversations":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            try:
                self.send_json(conversations_payload(query.get("limit", [80])[-1], query.get("q", [""])[-1]))
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return
        if parsed.path == "/api/conversation":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            try:
                self.send_json(conversation_detail_payload(query.get("chat_id", [""])[-1], query.get("limit", [120])[-1]))
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return
        if parsed.path == "/api/direct/tasks":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            try:
                self.send_json(direct_tasks_payload(query.get("limit", [80])[-1], query.get("status", [""])[-1]))
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return
        if parsed.path == "/api/audit":
            if not self.require_auth():
                return
            query = parse_qs(parsed.query)
            try:
                self.send_json(audit_payload(query.get("limit", [120])[-1]))
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return

        target = STATIC_DIR / "index.html" if parsed.path in ("/", "/index.html") else STATIC_DIR / parsed.path.lstrip("/")
        try:
            resolved = target.resolve()
            static_root = STATIC_DIR.resolve()
        except Exception:
            self.send_json({"ok": False, "error": "not found"}, 404)
            return
        if not resolved.exists() or not resolved.is_file() or static_root not in resolved.parents:
            self.send_json({"ok": False, "error": "not found"}, 404)
            return
        content_type = "text/html; charset=utf-8" if resolved.suffix == ".html" else "text/plain; charset=utf-8"
        self.send_bytes(resolved.read_bytes(), content_type)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/login":
            body = self.read_json_body()
            password = str(body.get("password") or "")
            if verify_admin_password(password):
                self.send_json({"ok": True}, headers={"Set-Cookie": session_cookie_header()})
                return
            self.send_json({"ok": False, "error": "管理员密码错误"}, 401)
            return
        if parsed.path == "/api/logout":
            self.send_json({"ok": True}, headers={"Set-Cookie": session_cookie_header("deleted", 0)})
            return
        if not self.require_auth():
            return
        body = self.read_json_body()
        try:
            if parsed.path == "/api/control":
                target = str(body.get("target") or "").strip()
                action = str(body.get("action") or "").strip()
                if target == "main":
                    self.send_json(control_main(action))
                    return
                if target == "healthcheck" and action == "run_now":
                    self.send_json(run_healthcheck_now())
                    return
                self.send_json(control_launchd(target, action))
                return
            if parsed.path == "/api/order/action":
                self.send_json(order_action(body))
                return
            if parsed.path == "/api/outbox/action":
                self.send_json(outbox_action(body))
                return
            if parsed.path == "/api/manual/action":
                self.send_json(manual_session_action(body))
                return
            if parsed.path == "/api/password":
                new_password = str(body.get("new_password") or "")
                if len(new_password) < 10:
                    self.send_json({"ok": False, "error": "新密码至少 10 位"}, 400)
                    return
                save_admin_password(new_password)
                audit("password_change", "panel", {}, True)
                self.send_json({"ok": True, "message": "管理员密码已修改，旧登录会话仍可用，退出后请用新密码登录"})
                return
            if parsed.path == "/api/env":
                self.send_json(write_env_payload(body))
                return
            if parsed.path == "/api/ck/paste":
                self.send_json(paste_ck_payload(body))
                return
            if parsed.path == "/api/ck/action":
                self.send_json(run_ck_guardian(str(body.get("action") or "dry_run")))
                return
            if parsed.path == "/api/ck/probe":
                self.send_json(token_probe_payload())
                return
            if parsed.path == "/api/recovery/run":
                self.send_json(recovery_payload(body))
                return
            if parsed.path == "/api/direct/send":
                self.send_json(direct_send_payload(body))
                return
            self.send_json({"ok": False, "error": "not found"}, 404)
        except DeliveryError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)


def main():
    parser = argparse.ArgumentParser(description="Xianyu project control panel")
    parser.add_argument("--host", default=os.getenv("XIANYU_PANEL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("XIANYU_PANEL_PORT", "8876")))
    args = parser.parse_args()
    DB.ensure_schema()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"闲鱼项目控制台已启动：http://{args.host}:{args.port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
