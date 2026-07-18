#!/usr/bin/env python3
import argparse
import fcntl
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


PROJECT = Path("/Users/ziqiliang/Projects/XianyuAutoAgent")
DATA_DIR = PROJECT / "data"
LOG_DIR = PROJECT / "logs"
BACKUP_DIR = DATA_DIR / "db_backups"
ARCHIVE_DIR = LOG_DIR / "archive"
STATE_FILE = DATA_DIR / "xianyu_maintenance_state.json"
LOCK_FILE = DATA_DIR / "xianyu_maintenance.lock"
DATABASE_CONTAINERS = ("xianyu-admin-api", "xianyuautoagent")
DEFAULT_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LOG_ARCHIVE_THRESHOLD = int(os.getenv("XIANYU_LOG_ARCHIVE_BYTES", str(5 * 1024 * 1024)))

LOG_FILES = (
    "healthcheck.launchd.out.log",
)


def now_ts():
    return int(time.time())


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def atomic_write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def load_state():
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(cmd, *, timeout=60, input_text=None):
    env = os.environ.copy()
    env["PATH"] = DEFAULT_PATH + ":" + env.get("PATH", "")
    return subprocess.run(
        cmd,
        cwd=str(PROJECT),
        env=env,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def wait_for_database(timeout=180):
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        for container in DATABASE_CONTAINERS:
            result = run(
                ["docker", "exec", container, "python", "-c", "import sqlite3; c=sqlite3.connect('/app/state/xianyu_agent.db'); print(c.execute('PRAGMA quick_check').fetchone()[0]); c.close()"],
                timeout=20,
            )
            if result.returncode == 0 and result.stdout.strip().splitlines()[-1:] == ["ok"]:
                return container
            last_error = (result.stderr or result.stdout or "database container unavailable").strip()
        time.sleep(10)
    raise RuntimeError(last_error or "database container did not become ready")


def backup_database(container):
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    filename = f"xianyu_agent-{stamp}.db"
    container_path = f"/app/data/db_backups/{filename}"
    temporary_path = f"/app/data/db_backups/.{filename}.tmp"
    script = f"""
import json
import os
import sqlite3

source_path = "/app/state/xianyu_agent.db"
target_path = {container_path!r}
temporary_path = {temporary_path!r}
os.makedirs(os.path.dirname(target_path), exist_ok=True)
if os.path.exists(temporary_path):
    os.remove(temporary_path)

source = sqlite3.connect(f"file:{{source_path}}?mode=ro", uri=True, timeout=30)
target = sqlite3.connect(temporary_path, timeout=30)
try:
    source.backup(target, pages=256, sleep=0.05)
    mode = target.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    quick = target.execute("PRAGMA quick_check").fetchone()[0]
    integrity = target.execute("PRAGMA integrity_check").fetchone()[0]
    counts = target.execute(
        "SELECT (SELECT COUNT(*) FROM orders),"
        "(SELECT COUNT(*) FROM messages),"
        "(SELECT COUNT(*) FROM tg_topic_mapping),"
        "(SELECT COUNT(*) FROM license_codes)"
    ).fetchone()
    target.commit()
finally:
    source.close()
    target.close()

if quick != "ok" or integrity != "ok":
    if os.path.exists(temporary_path):
        os.remove(temporary_path)
    raise SystemExit(f"backup validation failed: quick={{quick}} integrity={{integrity}}")
os.replace(temporary_path, target_path)
print(json.dumps({{
    "path": target_path,
    "journal_mode": mode,
    "quick_check": quick,
    "integrity_check": integrity,
    "counts": {{
        "orders": counts[0],
        "messages": counts[1],
        "topics": counts[2],
        "licenses": counts[3],
    }},
}}, ensure_ascii=False))
"""
    result = run(["docker", "exec", "-i", container, "python", "-"], timeout=180, input_text=script)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "database backup failed").strip())
    try:
        payload = json.loads(result.stdout.strip().splitlines()[-1])
    except Exception as exc:
        raise RuntimeError(f"invalid backup response: {result.stdout[-1000:]}") from exc

    host_path = BACKUP_DIR / filename
    if not host_path.is_file():
        raise RuntimeError(f"backup file missing after container backup: {host_path}")
    os.chmod(host_path, 0o600)
    payload.update({
        "host_path": str(host_path),
        "size_bytes": host_path.stat().st_size,
        "sha256": sha256_file(host_path),
        "created_at": now_ts(),
        "created_at_text": now_text(),
        "container": container,
    })
    return payload


def archive_log(path, archive_dir=ARCHIVE_DIR, threshold=LOG_ARCHIVE_THRESHOLD, force=False):
    path = Path(path)
    if not path.is_file():
        return None
    size = path.stat().st_size
    if not force and size < threshold:
        return None
    if size == 0:
        return None

    archive_dir = Path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = archive_dir / f"{path.name}.{stamp}.gz"
    temporary = destination.with_name(f".{destination.name}.tmp.{os.getpid()}")
    with path.open("rb") as source, gzip.open(temporary, "wb", compresslevel=6) as target:
        shutil.copyfileobj(source, target, length=1024 * 1024)
    os.replace(temporary, destination)
    with path.open("r+b") as handle:
        handle.truncate(0)
    return {
        "source": str(path),
        "archive": str(destination),
        "source_bytes": size,
        "archive_bytes": destination.stat().st_size,
    }


def archive_logs(force=False):
    archived = []
    for name in LOG_FILES:
        result = archive_log(LOG_DIR / name, force=force)
        if result:
            archived.append(result)
    return archived


def disk_summary():
    usage = shutil.disk_usage(PROJECT)
    return {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }


def main():
    parser = argparse.ArgumentParser(description="Xianyu database backup and log maintenance")
    parser.add_argument("--backup-only", action="store_true")
    parser.add_argument("--logs-only", action="store_true")
    parser.add_argument("--force-log-archive", action="store_true")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock_handle = LOCK_FILE.open("a+")
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("maintenance already running")
        return 0

    state = load_state()
    started_at = now_ts()
    state.update({
        "last_run_started_at": started_at,
        "last_run_started_at_text": now_text(),
        "last_error": "",
    })
    try:
        if not args.logs_only:
            container = wait_for_database()
            state["last_backup"] = backup_database(container)
            state["last_backup_success_at"] = now_ts()
        if not args.backup_only:
            state["last_log_archives"] = archive_logs(force=args.force_log_archive)
            state["last_log_archive_at"] = now_ts()
        state["disk"] = disk_summary()
        state["last_success_at"] = now_ts()
        state["last_success_at_text"] = now_text()
        state["last_duration_seconds"] = max(0, now_ts() - started_at)
        atomic_write_json(STATE_FILE, state)
        backup = state.get("last_backup") or {}
        print(
            f"maintenance ok backup={backup.get('host_path', '-')} "
            f"archives={len(state.get('last_log_archives') or [])} "
            f"free_gb={state['disk']['free_bytes'] / (1024 ** 3):.1f}"
        )
        return 0
    except Exception as exc:
        state["last_error"] = str(exc)[:2000]
        state["last_failure_at"] = now_ts()
        state["last_failure_at_text"] = now_text()
        state["last_duration_seconds"] = max(0, now_ts() - started_at)
        state["disk"] = disk_summary()
        atomic_write_json(STATE_FILE, state)
        print(f"maintenance failed: {exc}", file=sys.stderr)
        return 1
    finally:
        lock_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
