#!/usr/bin/env python3
"""Refresh Xianyu COOKIES_STR from this Mac's Chrome profile.

This watcher does not solve or bypass platform challenges. It reuses the
normal logged-in Chrome profile on this Mac, writes a complete Cookie header
into .env when Chrome already has a usable Goofish login, and optionally
restarts the local Docker service so the bot picks it up.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

PROJECT_DIR = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_DIR / ".env"
LOG_PATH = PROJECT_DIR / "logs" / "ck_guardian.log"
DEFAULT_CHROME_ROOT = Path.home() / "Library/Application Support/Google/Chrome"
GOOFISH_URL = "https://www.goofish.com/im"
STATE_PATH = PROJECT_DIR / "data" / "ck_guardian_state.json"
DEFAULT_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
os.environ["PATH"] = DEFAULT_PATH + ":" + os.environ.get("PATH", "")

CORE_COOKIE_NAMES = {
    "t",
    "unb",
    "cookie2",
    "sgcookie",
    "_m_h5_tk",
    "_m_h5_tk_enc",
}

RECOMMENDED_COOKIE_NAMES = {
    "tfstk",
}

PREFERRED_COOKIE_ORDER = [
    "t",
    "xlly_s",
    "tracknick",
    "unb",
    "_samesite_flag_",
    "sgcookie",
    "cookie2",
    "csg",
    "_tb_token_",
    "mtop_partitioned_detect",
    "_m_h5_tk",
    "_m_h5_tk_enc",
    "x5sectag",
    "x5sec",
    "tfstk",
    "arms_uid",
]

PRESERVE_FROM_OLD_ENV = {"x5sec", "x5sectag", "cna"}

# 只有明确的登录验证/登录态失效信号才触发 Chrome CK 恢复。
# DNS 抖动、Token API 暂时失败、限流由主进程退避重试处理，避免反复打开 Chrome 导致验证升级。
RISK_RECOVERY_MARKERS = [
    "RGV587_ERROR",
    "FAIL_SYS_USER_VALIDATE",
    "触发风控",
    "AUTH_LOGIN_REQUIRED",
    "Cookie 登录态失效",
]

TRANSIENT_TOKEN_MARKERS = [
    "NameResolutionError",
    "Temporary failure in name resolution",
    "Token API请求异常",
    "TRANSIENT_NETWORK_ERROR",
    "REMOTE_RATE_LIMIT",
    "Token刷新暂时失败",
    "被挤爆啦",
    "请稍后重试",
    "服务繁忙",
    "限流",
]

ALLOWED_HOST_HINTS = (
    "goofish.com",
    "idlefish.com",
    "taobao.com",
)


def log(message: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {message}"
    print(line)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(cmd: Sequence[str], *, input_bytes: Optional[bytes] = None, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def cua_driver_candidates() -> List[str]:
    configured = os.getenv("CK_GUARDIAN_CUA_DRIVER", "").strip()
    candidates = [
        configured,
        str(Path.home() / ".local" / "bin" / "cua-driver"),
        "/Applications/CuaDriver.app/Contents/MacOS/cua-driver",
        "cua-driver",
    ]
    seen = set()
    result = []
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def select_chrome_refresh_window(windows: List[Dict[str, object]]) -> Optional[Dict[str, object]]:
    chrome_windows = []
    for window in windows:
        if window.get("app_name") != "Google Chrome":
            continue
        bounds = window.get("bounds") if isinstance(window.get("bounds"), dict) else {}
        width = int(bounds.get("width", 0)) if isinstance(bounds, dict) else 0
        height = int(bounds.get("height", 0)) if isinstance(bounds, dict) else 0
        if width <= 10 or height <= 10:
            continue
        chrome_windows.append(window)

    def score(window: Dict[str, object]) -> Tuple[int, int]:
        title = str(window.get("title", "")).lower()
        value = 0
        if "闲鱼" in title or "goofish" in title or "idlefish" in title:
            value += 200
        if window.get("on_current_space"):
            value += 100
        if window.get("is_on_screen"):
            value += 50
        z_raw = window.get("z_index", 0)
        z_index = int(z_raw) if isinstance(z_raw, (int, float, str)) else 0
        return value, z_index

    return max(chrome_windows, key=score) if chrome_windows else None


def run_cua_driver_call(tool: str, payload: Dict[str, object], timeout: int = 10) -> Optional[subprocess.CompletedProcess]:
    last_error = ""
    for executable in cua_driver_candidates():
        try:
            proc = subprocess.run(
                [executable, "call", tool, json.dumps(payload)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError:
            continue
        except Exception as exc:
            last_error = str(exc)
            continue
        if proc.returncode == 0:
            return proc
        last_error = proc.stderr.strip() or proc.stdout.strip() or str(proc.returncode)
    if last_error:
        log(f"cua-driver {tool} failed: {last_error}")
    return None


def refresh_chrome_with_cua_driver() -> bool:
    proc = run_cua_driver_call("list_windows", {}, timeout=10)
    if not proc:
        return False
    try:
        data = json.loads(proc.stdout)
    except Exception as exc:
        log(f"cua-driver list_windows parse failed: {exc}")
        return False
    windows = data.get("windows", [])
    if not isinstance(windows, list):
        return False
    window = select_chrome_refresh_window(windows)
    if not window:
        log("cua-driver refresh skipped: no Chrome window found")
        return False
    try:
        pid_raw = window.get("pid")
        window_id_raw = window.get("window_id")
        if not isinstance(pid_raw, (int, float, str)) or not isinstance(window_id_raw, (int, float, str)):
            raise ValueError("missing pid/window_id")
        payload = {
            "pid": int(pid_raw),
            "window_id": int(window_id_raw),
            "keys": ["cmd", "r"],
        }
    except Exception as exc:
        log(f"cua-driver refresh skipped: invalid Chrome window metadata {exc}")
        return False
    proc = run_cua_driver_call("hotkey", payload, timeout=10)
    if proc and proc.returncode == 0:
        log(f"refreshed Chrome front window via cmd+r: {window.get('title', '')}")
        return True
    return False


def chrome_refresh_script(url: str = GOOFISH_URL) -> str:
    target_url = json.dumps(url)
    return f"""
set targetUrl to {target_url}
tell application "Google Chrome"
    if (count of windows) = 0 then
        open location targetUrl
        return "opened_no_window"
    end if
    set currentUrl to URL of active tab of front window
    if currentUrl contains "goofish.com" or currentUrl contains "idlefish.com" or currentUrl contains "taobao.com" then
        reload active tab of front window
        return "reloaded_front_tab"
    end if
    set URL of active tab of front window to targetUrl
    return "navigated_front_tab"
end tell
""".strip()


def refresh_chrome_front_tab(url: str = GOOFISH_URL) -> bool:
    if refresh_chrome_with_cua_driver():
        return True
    try:
        timeout = int(os.getenv("CK_GUARDIAN_CHROME_REFRESH_TIMEOUT_SECONDS", "8"))
        proc = run(["osascript", "-e", chrome_refresh_script(url)], timeout=timeout)
        stdout = proc.stdout.decode(errors="replace").strip()
        stderr = proc.stderr.decode(errors="replace").strip()
        if proc.returncode == 0:
            log(f"refreshed Chrome front tab: {stdout or url}")
            return True
        log(f"Chrome front-tab refresh failed: {stderr or stdout or proc.returncode}")
    except Exception as exc:
        log(f"Chrome front-tab refresh skipped: {exc}")
    return False


def open_chrome_foreground(url: str = GOOFISH_URL) -> None:
    try:
        run(["open", "-a", "Google Chrome", url], timeout=10)
        log(f"opened Chrome in foreground: {url}")
    except Exception as exc:
        log(f"open Chrome skipped: {exc}")


def wake_chrome_for_cookies(url: str = GOOFISH_URL) -> None:
    if refresh_chrome_front_tab(url):
        return
    open_chrome_foreground(url)


def read_env(path: Path = ENV_PATH) -> Tuple[List[str], Dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    values: Dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value
    return lines, values


def load_project_env(path: Path = ENV_PATH) -> None:
    _, values = read_env(path)
    for key, value in values.items():
        os.environ.setdefault(key, value)


def write_env_value(path: Path, key: str, value: str) -> None:
    lines, _ = read_env(path)
    output: List[str] = []
    replaced = False
    for line in lines:
        if line.startswith(f"{key}="):
            output.append(f"{key}={value}")
            replaced = True
        else:
            output.append(line)
    if not replaced:
        output.append(f"{key}={value}")
    backup = path.with_name(f"{path.name}.backup.{time.strftime('%Y%m%d-%H%M%S')}-ck-guardian")
    if path.exists():
        shutil.copy2(path, backup)
        log(f"backed up env: {backup.name}")
    path.write_text("\n".join(output) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def chrome_profiles(root: Path = DEFAULT_CHROME_ROOT) -> List[Path]:
    configured = os.getenv("CK_GUARDIAN_CHROME_PROFILE", "").strip()
    if configured:
        p = Path(configured).expanduser()
        if not p.is_absolute():
            p = root / p
        return [p]
    if not root.exists():
        return []
    candidates = []
    for p in root.iterdir():
        if p.is_dir() and (p / "Cookies").exists() or p.is_dir() and (p / "Network" / "Cookies").exists():
            candidates.append(p)
    def score(path: Path) -> Tuple[int, str]:
        name = path.name
        if name == "Profile 1":
            return (0, name)
        if name == "Default":
            return (1, name)
        return (2, name)
    return sorted(candidates, key=score)


def cookie_db_path(profile: Path) -> Optional[Path]:
    for rel in ("Cookies", "Network/Cookies"):
        p = profile / rel
        if p.exists():
            return p
    return None


def get_chrome_safe_storage() -> bytes:
    proc = run(["security", "find-generic-password", "-w", "-s", "Chrome Safe Storage", "-a", "Chrome"], timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "Chrome Safe Storage not available")
    return proc.stdout.rstrip(b"\n")


def derive_chrome_key(password: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha1", password, b"saltysalt", 1003, 16)


def decrypt_chrome_cookie(host_key: str, encrypted_value: bytes, key: bytes) -> str:
    if not encrypted_value:
        return ""
    data = encrypted_value
    if data.startswith(b"v10") or data.startswith(b"v11"):
        data = data[3:]
    iv = b" " * 16
    proc = run(["openssl", "enc", "-aes-128-cbc", "-d", "-K", key.hex(), "-iv", iv.hex(), "-nopad"], input_bytes=data, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "openssl decrypt failed")
    plain = proc.stdout
    if plain:
        pad = plain[-1]
        if 0 < pad <= 16 and plain.endswith(bytes([pad]) * pad):
            plain = plain[:-pad]
    # Recent Chrome for macOS prefixes decrypted values with SHA256(host_key).
    host_digest = hashlib.sha256(host_key.encode("utf-8")).digest()
    if plain.startswith(host_digest):
        plain = plain[32:]
    return plain.decode("utf-8", errors="replace")


@dataclass
class CookieRow:
    host_key: str
    name: str
    value: str
    expires_utc: int
    last_update_utc: int


def chrome_time_to_unix(chrome_time: int) -> Optional[float]:
    if not chrome_time:
        return None
    return chrome_time / 1_000_000 - 11644473600


def read_profile_cookies(profile: Path) -> List[CookieRow]:
    db = cookie_db_path(profile)
    if not db:
        return []
    password = get_chrome_safe_storage()
    key = derive_chrome_key(password)
    tmpdir = Path(tempfile.mkdtemp(prefix="xianyu-chrome-cookies-"))
    tmpdb = tmpdir / "Cookies"
    shutil.copy2(db, tmpdb)
    rows: List[CookieRow] = []
    try:
        con = sqlite3.connect(tmpdb)
        con.row_factory = sqlite3.Row
        query = """
            SELECT host_key, name, value, encrypted_value, expires_utc, last_update_utc
            FROM cookies
            WHERE host_key LIKE '%goofish%'
               OR host_key LIKE '%idlefish%'
               OR host_key LIKE '%taobao%'
            ORDER BY host_key, name
        """
        now = time.time()
        for row in con.execute(query):
            expires = int(row["expires_utc"] or 0)
            expires_unix = chrome_time_to_unix(expires)
            if expires_unix is not None and expires_unix < now:
                continue
            value = row["value"] or ""
            if not value and row["encrypted_value"]:
                value = decrypt_chrome_cookie(row["host_key"], bytes(row["encrypted_value"]), key)
            if value:
                rows.append(CookieRow(row["host_key"], row["name"], value, expires, int(row["last_update_utc"] or 0)))
        con.close()
        return rows
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def should_include(row: CookieRow) -> bool:
    host = row.host_key.lstrip(".")
    if host in {"goofish.com", "h5api.m.goofish.com", "h5api.m.taobao.com"}:
        return True
    if row.host_key == ".goofish.com":
        return True
    return row.name in {"cna"}


def build_cookie_header(rows: Iterable[CookieRow]) -> Tuple[str, Dict[str, CookieRow]]:
    by_name: Dict[str, CookieRow] = {}
    for row in rows:
        if not should_include(row):
            continue
        previous = by_name.get(row.name)
        if previous is None or row.last_update_utc >= previous.last_update_utc:
            by_name[row.name] = row
    ordered_names = [name for name in PREFERRED_COOKIE_ORDER if name in by_name]
    ordered_names += sorted(name for name in by_name if name not in ordered_names)
    header = "; ".join(f"{name}={by_name[name].value}" for name in ordered_names)
    return header, by_name


def find_best_cookie_header() -> Tuple[Optional[str], Optional[Path], Dict[str, CookieRow], List[str]]:
    errors: List[str] = []
    best: Tuple[int, Optional[str], Optional[Path], Dict[str, CookieRow]] = (-1, None, None, {})
    for profile in chrome_profiles():
        try:
            rows = read_profile_cookies(profile)
            header, by_name = build_cookie_header(rows)
            score_value = len(CORE_COOKIE_NAMES & set(by_name)) * 100 + len(by_name)
            log(f"profile {profile.name}: cookie_names={len(by_name)} core={sorted(CORE_COOKIE_NAMES & set(by_name))}")
            if header and score_value > best[0]:
                best = (score_value, header, profile, by_name)
        except Exception as exc:
            errors.append(f"{profile}: {exc}")
            log(f"profile {profile.name} failed: {exc}")
    return best[1], best[2], best[3], errors


def cookie_mask(header: str) -> str:
    parts = []
    for item in header.split("; "):
        if "=" not in item:
            continue
        name, value = item.split("=", 1)
        if len(value) <= 8:
            masked = "***"
        else:
            masked = value[:4] + "***" + value[-4:]
        parts.append(f"{name}={masked}")
    return "; ".join(parts)


def parse_cookie_header(header: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for part in header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name:
            values[name] = value
    return values


def cookie_fingerprint(header: str) -> str:
    return hashlib.sha256(header.encode("utf-8")).hexdigest()


def read_state_from_json() -> Dict[str, object]:
    try:
        if STATE_PATH.exists():
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception as exc:
        log(f"state json read skipped: {exc}")
    return {}


def write_state_to_json(state: Dict[str, object]) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        log(f"state json write failed: {exc}")


def read_state() -> Dict[str, object]:
    return read_state_from_json()


def write_state(state: Dict[str, object]) -> None:
    write_state_to_json(state)


def state_get_float(state: Dict[str, object], key: str, default: float = 0.0) -> float:
    try:
        value = state.get(key, default)
        return float(value)  # type: ignore[arg-type]
    except Exception:
        return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def healthy_runtime_evidence(recent_logs: str) -> bool:
    last_unhealthy = max(
        [recent_logs.rfind(marker) for marker in RISK_RECOVERY_MARKERS + ["TOKEN_UNAVAILABLE", "无法获取有效token", "风控退避中"]]
        or [-1]
    )
    token_index = max(recent_logs.rfind("Token获取成功"), recent_logs.rfind("Token刷新成功"))
    connected_index = recent_logs.rfind("连接注册完成")
    heartbeat_index = max(recent_logs.rfind("收到心跳响应"), recent_logs.rfind("心跳响应正常"))
    has_token = token_index > last_unhealthy
    has_connected = connected_index > last_unhealthy
    has_heartbeat = heartbeat_index > last_unhealthy
    return (has_token and has_connected and has_heartbeat) or has_heartbeat


def has_risk_recovery_marker(recent_logs: str) -> bool:
    return bool(risk_recovery_marker_matches(recent_logs))


def has_transient_token_marker(recent_logs: str) -> bool:
    return any(marker in recent_logs for marker in TRANSIENT_TOKEN_MARKERS)


def is_transient_token_line(line: str) -> bool:
    return any(marker in line for marker in TRANSIENT_TOKEN_MARKERS)


def risk_recovery_marker_matches(recent_logs: str) -> List[str]:
    matches = []
    for line in recent_logs.splitlines() or [recent_logs]:
        if is_transient_token_line(line):
            continue
        for marker in RISK_RECOVERY_MARKERS:
            if marker in line and marker not in matches:
                matches.append(marker)
    return matches


def recent_docker_logs(since: Optional[str] = None) -> str:
    since = since or os.getenv("CK_GUARDIAN_LOG_SINCE", "15m")
    try:
        proc = subprocess.run(
            ["docker", "logs", "xianyuautoagent", "--since", since],
            cwd=str(PROJECT_DIR), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )
        return proc.stdout or ""
    except Exception as exc:
        log(f"docker logs read failed: {exc}")
        return ""


def restart_allowed(state: Dict[str, object], now: Optional[float] = None) -> bool:
    now = now or time.time()
    cooldown = int(os.getenv("CK_GUARDIAN_RESTART_COOLDOWN_SECONDS", "21600"))
    max_per_hour = int(os.getenv("CK_GUARDIAN_MAX_RESTARTS_PER_HOUR", "1"))
    last = state_get_float(state, "last_restart_at")
    if last and now - last < cooldown:
        log(f"restart skipped: cooldown {int(cooldown - (now - last))}s remaining")
        return False
    raw_history = state.get("restart_history", [])
    if not isinstance(raw_history, list):
        raw_history = []
    history = []
    for item in raw_history:
        try:
            history.append(float(item))
        except Exception:
            pass
    history = [t for t in history if now - t < 3600]
    if len(history) >= max_per_hour:
        log(f"restart skipped: hourly limit reached {len(history)}/{max_per_hour}")
        return False
    state["restart_history"] = history
    return True


def merge_preserved_cookies(new_header: str, old_header: str) -> str:
    new_values = parse_cookie_header(new_header)
    old_values = parse_cookie_header(old_header)
    for name in PRESERVE_FROM_OLD_ENV:
        if name not in new_values and old_values.get(name):
            new_values[name] = old_values[name]
            log(f"preserved old cookie field: {name}")
    ordered_names = [name for name in PREFERRED_COOKIE_ORDER if name in new_values]
    ordered_names += sorted(name for name in new_values if name not in ordered_names)
    return "; ".join(f"{name}={new_values[name]}" for name in ordered_names)


def docker_needs_recovery(recent: Optional[str] = None) -> bool:
    inspect = subprocess.run(
        ["docker", "inspect", "xianyuautoagent", "--format", "{{.State.Status}}"],
        cwd=str(PROJECT_DIR), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30,
    )
    if inspect.returncode != 0:
        log("docker recovery needed: container missing")
        return True
    if inspect.stdout.strip() != "running":
        log(f"docker recovery needed: container state={inspect.stdout.strip()}")
        return True
    recent = recent if recent is not None else recent_docker_logs()
    matched = risk_recovery_marker_matches(recent)
    if healthy_runtime_evidence(recent):
        log("docker recovery skipped: healthy runtime evidence present")
        return False
    if matched:
        log("docker recovery needed: recent risk markers=" + ",".join(matched))
        return True
    if has_transient_token_marker(recent):
        log("docker recovery skipped: transient token/network marker only")
        return False
    return False


def docker_restart(state: Optional[Dict[str, object]] = None) -> bool:
    if state is not None and not restart_allowed(state):
        write_state(state)
        return False
    cmd = ["docker", "compose", "-f", "docker-compose.yml", "up", "-d", "--force-recreate"]
    env = os.environ.copy()
    env["COMPOSE_PROJECT_NAME"] = env.get("COMPOSE_PROJECT_NAME", "xianyuautoagent")
    proc = subprocess.run(cmd, cwd=str(PROJECT_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
    if proc.returncode == 0:
        log("docker compose up -d completed")
        if state is not None:
            now = time.time()
            history = state.get("restart_history", [])
            if not isinstance(history, list):
                history = []
            history = [float(t) for t in history if isinstance(t, (int, float)) and now - float(t) < 3600]
            history.append(now)
            state["restart_history"] = history
            state["last_restart_at"] = now
            write_state(state)
        return True
    log(f"docker compose restart failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return False


def main() -> int:
    load_project_env()
    parser = argparse.ArgumentParser(description="Refresh Xianyu COOKIES_STR from Chrome")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--force-open", action="store_true")
    parser.add_argument("--no-restart", action="store_true")
    parser.add_argument("--print-mask", action="store_true")
    args = parser.parse_args()

    if os.getenv("CK_GUARDIAN_ENABLED", "true").lower() not in {"1", "true", "yes", "on"}:
        log("CK guardian disabled")
        return 0

    state = read_state()
    recent = recent_docker_logs()
    recovery_needed = docker_needs_recovery(recent)
    if healthy_runtime_evidence(recent):
        state["last_healthy_at"] = time.time()
        write_state(state)

    open_mode = os.getenv("CK_GUARDIAN_OPEN_CHROME", "risk").lower()
    open_on_recovery = os.getenv("CK_GUARDIAN_OPEN_CHROME_ON_RECOVERY", "false").lower() == "true"
    open_for_risk = recovery_needed and has_risk_recovery_marker(recent)
    should_open = args.force_open or open_mode == "always" or (open_for_risk and (open_mode in {"risk", "recovery"} or open_on_recovery))
    if not args.no_open and should_open:
        wake_chrome_for_cookies(os.getenv("CK_GUARDIAN_URL", GOOFISH_URL))
        time.sleep(float(os.getenv("CK_GUARDIAN_POST_OPEN_SLEEP", "6")))

    header, profile, by_name, errors = find_best_cookie_header()
    if not header or not profile:
        log("no usable Chrome Xianyu cookie found")
        if errors:
            log("errors: " + " | ".join(errors))
        return 2

    missing = sorted(CORE_COOKIE_NAMES - set(by_name))
    if missing:
        log(f"missing core cookies: {missing}")
        now = time.time()
        previous_missing = state.get("last_missing_core") if isinstance(state.get("last_missing_core"), list) else []
        missing_count = int(state_get_float(state, "consecutive_missing_core_count"))
        missing_count = missing_count + 1 if previous_missing == missing else 1
        state["last_missing_core_at"] = now
        state["last_missing_core"] = missing
        state["consecutive_missing_core_count"] = missing_count
        write_state(state)

        open_after = int(os.getenv("CK_GUARDIAN_MISSING_CORE_OPEN_AFTER", "2"))
        if not args.no_open and missing_count >= open_after:
            log(f"missing core cookies persisted {missing_count} times, opening Chrome to refresh Goofish cookies")
            wake_chrome_for_cookies(os.getenv("CK_GUARDIAN_URL", GOOFISH_URL))
            time.sleep(float(os.getenv("CK_GUARDIAN_POST_OPEN_SLEEP", "8")))
            header, profile, by_name, errors = find_best_cookie_header()
            if not header or not profile:
                log("no usable Chrome Xianyu cookie found after refresh")
                if errors:
                    log("errors: " + " | ".join(errors))
                return 2
            missing = sorted(CORE_COOKIE_NAMES - set(by_name))
            if missing:
                log(f"still missing core cookies after refresh: {missing}; keeping existing COOKIES_STR")
                return 3
            log("core cookies recovered after Chrome refresh")
            state["consecutive_missing_core_count"] = 0
            state["last_missing_core"] = []
            write_state(state)
        else:
            log("keeping existing COOKIES_STR because Chrome cookie set is incomplete")
            return 3
    else:
        if state.get("consecutive_missing_core_count") or state.get("last_missing_core"):
            state["consecutive_missing_core_count"] = 0
            state["last_missing_core"] = []
            write_state(state)
    recommended_missing = sorted(RECOMMENDED_COOKIE_NAMES - set(by_name))
    if recommended_missing:
        log(f"missing recommended cookies: {recommended_missing}")

    _, env_values = read_env(ENV_PATH)
    old = env_values.get("COOKIES_STR", "")
    header = merge_preserved_cookies(header, old)
    changed = old != header
    fingerprint = cookie_fingerprint(header)
    state["last_cookie_fingerprint"] = fingerprint
    state["last_cookie_profile"] = profile.name
    state["last_cookie_count"] = len(by_name)
    log(f"selected_profile={profile.name} cookie_count={len(by_name)} changed={changed} recovery_needed={recovery_needed}")
    if args.print_mask:
        log("cookie_mask=" + cookie_mask(header))

    if args.dry_run:
        return 0

    restart_enabled = env_bool("CK_GUARDIAN_RESTART_ON_RISK", True)
    restart_on_change = env_bool("CK_GUARDIAN_RESTART_ON_CHANGE", False)
    force_restart_on_change = env_bool("CK_GUARDIAN_FORCE_RESTART_ON_CHANGE", False)
    min_write_interval = int(os.getenv("CK_GUARDIAN_MIN_WRITE_INTERVAL_SECONDS", "21600"))
    last_write = state_get_float(state, "last_env_write_at")
    write_allowed = recovery_needed or force_restart_on_change or not last_write or (time.time() - last_write >= min_write_interval)

    if changed and write_allowed:
        write_env_value(ENV_PATH, "COOKIES_STR", header)
        state["last_env_write_at"] = time.time()
        write_state(state)
        log("COOKIES_STR refreshed from Chrome")
        if not args.no_restart:
            if force_restart_on_change or restart_on_change:
                docker_restart(state)
            elif restart_enabled and recovery_needed:
                docker_restart(state)
    elif changed:
        log(f"COOKIES_STR changed in Chrome but write skipped until min interval or recovery, last_write={int(time.time() - last_write) if last_write else 'never'}s ago")
        write_state(state)
    else:
        log("COOKIES_STR unchanged")
        write_state(state)
        if restart_enabled and not args.no_restart and docker_needs_recovery(recent):
            docker_restart(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
