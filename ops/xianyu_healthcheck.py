#!/usr/bin/env python3
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Union

PROJECT = Path('/Users/ziqiliang/Projects/XianyuAutoAgent')
sys.path.insert(0, str(PROJECT))
from ops.xianyu_db_client import XianyuDbClient  # noqa: E402

LOG_DIR = PROJECT / 'logs'
STATE_FILE = PROJECT / 'data' / 'xianyu_healthcheck_state.json'
MAINTENANCE_STATE_FILE = PROJECT / 'data' / 'xianyu_maintenance_state.json'
REPORT_FILE = LOG_DIR / 'xianyu_healthcheck.last.txt'
EVENT_LOG_FILE = LOG_DIR / 'health_events.jsonl'
DB = XianyuDbClient(PROJECT)
CONTAINER = 'xianyuautoagent'
KEEPALIVE_LABEL = 'com.ziqiliang.xianyuautoagent.keepalive'
CK_LABEL = 'com.ziqiliang.xianyuautoagent.ck-guardian'
MAINTENANCE_LABEL = 'com.ziqiliang.xianyuautoagent.maintenance'
DEFAULT_PATH = '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'
FULL_REPORT_INTERVAL_SECONDS = 6 * 3600

NETWORK_WARNING_PATTERNS = [
    'Token API请求异常',
    'Token刷新失败',
    '无法获取有效token',
    'FAIL_SYS_TOKEN',
    'NameResolutionError',
    'Read timed out',
]
AUTH_PATTERNS = [
    'RGV587_ERROR',
    'FAIL_SYS_USER_VALIDATE',
    'FAIL_SYS_SESSION_EXPIRED',
    'FAIL_SYS_TOKEN_EMPTY',
    '触发风控',
    'TOKEN_UNAVAILABLE',
    'AUTH_LOGIN_REQUIRED',
    'Cookie 登录态失效',
]
DATABASE_PATTERNS = [
    'database disk image is malformed',
    'disk I/O error',
    'sqlite3.DatabaseError',
]
RUNTIME_PATTERNS = [
    'Traceback',
]
HEALTH_PATTERNS = [
    '心跳包已发送',
    '收到心跳响应',
    'Token获取成功',
    'Token刷新成功',
    '连接注册完成',
    '意图识别完成',
    'Telegram人工回复已发送给客户',
    '检测到系统消息',
]
TOKEN_RECOVERY_PATTERNS = [
    'Token获取成功',
    'Token刷新成功',
    '连接注册完成',
]


def now_ts() -> int:
    return int(time.time())


def fmt_ts(ts: Optional[Union[float, int]]) -> str:
    if not ts:
        return '-'
    return datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M:%S')


def run(cmd, timeout=20):
    try:
        env = os.environ.copy()
        env['PATH'] = DEFAULT_PATH + ':' + env.get('PATH', '')
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            env=env,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return 999, '', str(exc)


def docker_available():
    code, out, err = run(['docker', 'info'], timeout=15)
    return code == 0, err or out


def container_status():
    code, out, err = run(['docker', 'inspect', CONTAINER, '--format', '{{json .State}}'], timeout=15)
    if code != 0:
        return None, err or out
    try:
        return json.loads(out), ''
    except Exception as exc:
        return None, str(exc)


def docker_logs_since(minutes=20):
    # Keep the log read bounded. On this Mac/Colima, an unbounded relative
    # docker logs read has returned empty output while --tail still contains
    # current heartbeat and message-processing lines.
    code, out, err = run(['docker', 'logs', '--since', f'{minutes}m', '--tail', '2000', CONTAINER], timeout=30)
    logs = out + ('\n' + err if err else '')
    if logs.strip():
        return logs
    since_epoch = str(max(0, now_ts() - minutes * 60))
    code, out, err = run(['docker', 'logs', '--since', since_epoch, '--tail', '2000', CONTAINER], timeout=30)
    return out + ('\n' + err if err else '')


def launchctl_status(label):
    code, out, err = run(['launchctl', 'list', label], timeout=10)
    if code != 0:
        return {'ok': False, 'text': err or out or 'not loaded'}
    try:
        data = json.loads(out)
        return {
            'ok': True,
            'pid': data.get('PID'),
            'last_exit': data.get('LastExitStatus'),
            'text': out,
        }
    except Exception:
        pid = '-'
        last = '-'
        for line in out.splitlines():
            if '"PID"' in line:
                pid = line.split('=')[-1].strip(' ;')
            if '"LastExitStatus"' in line:
                last = line.split('=')[-1].strip(' ;')
        return {'ok': True, 'pid': pid, 'last_exit': last, 'text': out}


def read_ck_state_from_db():
    return {}


def read_ck_state_from_json():
    path = PROJECT / 'data' / 'ck_guardian_state.json'
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def read_ck_state():
    return read_ck_state_from_json()


def db_summary():
    try:
        result = DB.ping()
        return {
            'ok': result.get('quick_check') == 'ok',
            'tables': int(result.get('tables') or 0),
            'text': f"quick_check={result.get('quick_check')} journal_mode={result.get('journal_mode')}",
        }
    except Exception as exc:
        return {'ok': False, 'text': str(exc)}


def count_patterns(text, patterns):
    return {p: len(re.findall(re.escape(p), text)) for p in patterns if p in text}


def latest_pattern_index(text, patterns):
    return max((text.rfind(pattern) for pattern in patterns), default=-1)


def has_recovery_after(text, incident_patterns, recovery_patterns):
    incident_index = latest_pattern_index(text, incident_patterns)
    if incident_index < 0:
        return False
    return latest_pattern_index(text, recovery_patterns) > incident_index


def classify_auth_incident(logs):
    hits = count_patterns(logs, AUTH_PATTERNS)
    if not hits:
        return 'OK', '', hits
    if has_recovery_after(logs, AUTH_PATTERNS, TOKEN_RECOVERY_PATTERNS):
        return 'WARN', '最近 20 分钟出现过登录验证/风控错误，随后已恢复', hits
    detail = ', '.join(sorted(hits))
    return 'CRITICAL', f'最近 20 分钟发现未恢复的登录验证/风控错误: {detail}', hits


def load_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def maintenance_summary(now=None):
    now = int(now or now_ts())
    state = load_json(MAINTENANCE_STATE_FILE)
    if not state:
        return {'ok': False, 'severity': 'warning', 'text': '尚无维护任务状态'}

    last_success = int(state.get('last_backup_success_at') or 0)
    age = now - last_success if last_success else None
    disk = state.get('disk') or {}
    free_bytes = int(disk.get('free_bytes') or 0)
    last_error = str(state.get('last_error') or '')
    last_failure = int(state.get('last_failure_at') or 0)
    maintenance_success = int(state.get('last_success_at') or 0)

    severity = 'ok'
    problems = []
    if not last_success:
        severity = 'warning'
        problems.append('尚无成功数据库备份')
    elif age is not None and age > 24 * 3600:
        severity = 'critical'
        problems.append(f'数据库备份已超过 {age // 3600} 小时')
    elif age is not None and age > 12 * 3600:
        severity = 'warning'
        problems.append(f'数据库备份已超过 {age // 3600} 小时')

    if last_error and last_failure >= maintenance_success:
        severity = 'critical' if severity == 'critical' else 'warning'
        problems.append(f'最近维护失败: {last_error[:160]}')
    if free_bytes and free_bytes < 5 * 1024 ** 3:
        severity = 'critical'
        problems.append(f'磁盘剩余仅 {free_bytes / (1024 ** 3):.1f} GiB')
    elif free_bytes and free_bytes < 10 * 1024 ** 3:
        severity = 'warning' if severity == 'ok' else severity
        problems.append(f'磁盘剩余 {free_bytes / (1024 ** 3):.1f} GiB')

    backup = state.get('last_backup') or {}
    text = (
        f"last_backup={fmt_ts(last_success)} age={age // 3600 if age is not None else '-'}h "
        f"size={int(backup.get('size_bytes') or 0)} free_gb={free_bytes / (1024 ** 3):.1f}"
    )
    if problems:
        text += ' ' + '; '.join(problems)
    return {
        'ok': severity == 'ok',
        'severity': severity,
        'text': text,
        'age_seconds': age,
        'state': state,
    }


def unified_business_summary():
    try:
        payload = DB.get('/health')
        summary = payload.get('summary') or {}
        license_counts = summary.get('licenses') or []
        delivery_counts = summary.get('deliveries') or []
        order_counts = summary.get('orders') or []
        stale_reserved = summary.get('stale_reserved') or []
        stale_queued = summary.get('stale_queued') or []
        ready_stale = summary.get('ready_stale') or []
        unused = 0
        for row in license_counts:
            if row.get('status') == 'unused':
                unused = int(row.get('count') or 0)
        return {
            'ok': True,
            'license_counts': license_counts,
            'delivery_counts': delivery_counts,
            'order_counts': order_counts,
            'stale_reserved': stale_reserved,
            'stale_queued': stale_queued,
            'ready_stale': ready_stale,
            'unused': unused,
        }
    except Exception as exc:
        return {'ok': False, 'text': str(exc)}


def latest_line_with(text, patterns):
    for line in reversed(text.splitlines()):
        if any(p in line for p in patterns):
            return line.strip()
    return ''


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n')


def load_notify_env():
    values = {}
    for path in (PROJECT / '.notify.env', PROJECT / '.env'):
        if not path.exists():
            continue
        for line in path.read_text(errors='ignore').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            values.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return values


def send_telegram_alert(text):
    env = load_notify_env()
    token = env.get('TG_BOT_TOKEN') or os.getenv('TG_BOT_TOKEN')
    chat_id = env.get('TG_BRIDGE_CHAT_ID') or os.getenv('TG_BRIDGE_CHAT_ID')
    if not token or not chat_id:
        return False
    payload = json.dumps({'chat_id': chat_id, 'text': text, 'disable_web_page_preview': True}).encode('utf-8')
    req = urllib.request.Request(
        f'https://api.telegram.org/bot{token}/sendMessage',
        data=payload,
        headers={'Content-Type': 'application/json'},
    )
    proxy = env.get('TG_BRIDGE_PROXY') or os.getenv('TG_BRIDGE_PROXY')
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy})) if proxy else urllib.request.build_opener()
        with opener.open(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return bool(data.get('ok'))
    except Exception:
        return False


def maybe_send_business_alert(current, previous, lines, *, enabled=True):
    signature = json.dumps({'status': current.get('status'), 'problems': current.get('problems'), 'warnings': current.get('warnings')}, ensure_ascii=False, sort_keys=True)
    previous_signature = previous.get('last_alert_signature') or ''
    current['last_alert_signature'] = previous_signature
    if not enabled:
        return
    if current.get('status') in {'WARN', 'CRITICAL'}:
        if signature == previous_signature:
            return
        text = '闲鱼业务监控告警\n' + '\n'.join(lines[:12])
        if send_telegram_alert(text[:3500]):
            current['last_alert_signature'] = signature
        return
    if previous.get('status') in {'WARN', 'CRITICAL'} and previous_signature:
        if send_telegram_alert('闲鱼业务监控恢复\n当前状态：OK\n数据库、容器、连接与备份检查均通过'):
            current['last_alert_signature'] = ''


def should_emit_report(current, previous, *, verbose=False):
    signature = json.dumps(
        {
            'status': current.get('status'),
            'problems': current.get('problems'),
            'warnings': current.get('warnings'),
            'attentions': current.get('attentions'),
            'failure_classes': current.get('failure_classes'),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    current['report_signature'] = signature
    last_log_at = int(previous.get('last_report_log_at') or 0)
    changed = signature != previous.get('report_signature')
    due = now_ts() - last_log_at >= FULL_REPORT_INTERVAL_SECONDS
    if verbose or changed or due:
        current['last_report_log_at'] = now_ts()
        return True
    current['last_report_log_at'] = last_log_at
    return False


def append_health_event(current, previous, report):
    signature = current.get('report_signature') or ''
    if EVENT_LOG_FILE.exists() and signature == previous.get('report_signature'):
        return False
    EVENT_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    recorded_at = now_ts()
    event = {
        'recorded_at': recorded_at,
        'recorded_at_text': fmt_ts(recorded_at),
        'status': current.get('status'),
        'failure_classes': current.get('failure_classes') or [],
        'problems': current.get('problems') or [],
        'warnings': current.get('warnings') or [],
        'attentions': current.get('attentions') or [],
        'report': report,
    }
    with EVENT_LOG_FILE.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + '\n')
    return True


def continuity_fields(status, previous, now=None):
    now = int(now or now_ts())
    observation_started_at = int(previous.get('observation_started_at') or now)
    if status == 'OK':
        previous_ok = previous.get('status') == 'OK'
        ok_since = int(previous.get('ok_since') or now) if previous_ok else now
        consecutive_ok_checks = int(previous.get('consecutive_ok_checks') or 0) + 1 if previous_ok else 1
        last_non_ok_at = int(previous.get('last_non_ok_at') or 0)
    else:
        ok_since = 0
        consecutive_ok_checks = 0
        last_non_ok_at = now
    return {
        'observation_started_at': observation_started_at,
        'ok_since': ok_since,
        'consecutive_ok_checks': consecutive_ok_checks,
        'last_non_ok_at': last_non_ok_at,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='Xianyu runtime and business health check')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--no-alert', action='store_true')
    args = parser.parse_args(argv)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    status = 'OK'
    problems = []
    warnings = []
    attentions = []
    failure_classes = []

    docker_ok, docker_msg = docker_available()
    if not docker_ok:
        status = 'CRITICAL'
        problems.append(f'Docker 不可用: {docker_msg}')
        failure_classes.append('infrastructure')
        logs = ''
        cstate = None
    else:
        cstate, cmsg = container_status()
        if not cstate:
            status = 'CRITICAL'
            problems.append(f'容器 {CONTAINER} 不存在/不可查: {cmsg}')
            failure_classes.append('infrastructure')
        elif cstate.get('Status') != 'running':
            status = 'CRITICAL'
            problems.append(f'容器状态异常: {cstate.get("Status")}, exit={cstate.get("ExitCode")}')
            failure_classes.append('infrastructure')
        logs = docker_logs_since(20) if cstate else ''

    keepalive = launchctl_status(KEEPALIVE_LABEL)
    ck_launch = launchctl_status(CK_LABEL)
    maintenance_launch = launchctl_status(MAINTENANCE_LABEL)
    if not keepalive.get('ok'):
        status = 'CRITICAL'
        problems.append(f'keepalive launchd 未加载: {keepalive.get("text")}')
        failure_classes.append('infrastructure')
    elif str(keepalive.get('last_exit')) not in ('0', 'None', '-'):
        warnings.append(f'keepalive 最近退出码: {keepalive.get("last_exit")}')

    ck_exit = str(ck_launch.get('last_exit'))
    if not ck_launch.get('ok'):
        warnings.append(f'ck-guardian launchd 未加载: {ck_launch.get("text")}')
    if not maintenance_launch.get('ok'):
        warnings.append(f'maintenance launchd 未加载: {maintenance_launch.get("text")}')

    health_hits = count_patterns(logs, HEALTH_PATTERNS)
    if ck_launch.get('ok') and ck_exit not in ('0', 'None', '-'):
        if not (ck_exit == '768' and health_hits):
            warnings.append(f'ck-guardian 最近退出码: {ck_launch.get("last_exit")}')
    network_hits = count_patterns(logs, NETWORK_WARNING_PATTERNS)
    auth_status, auth_message, auth_hits = classify_auth_incident(logs)
    database_hits = count_patterns(logs, DATABASE_PATTERNS)
    runtime_hits = count_patterns(logs, RUNTIME_PATTERNS)
    latest_health = latest_line_with(logs, HEALTH_PATTERNS)
    network_recovered = has_recovery_after(logs, NETWORK_WARNING_PATTERNS, TOKEN_RECOVERY_PATTERNS)
    runtime_recovered = has_recovery_after(logs, RUNTIME_PATTERNS, HEALTH_PATTERNS)
    active_incident_patterns = []

    if docker_ok and cstate and not health_hits:
        status = 'CRITICAL'
        problems.append('最近 20 分钟容器日志没有心跳/连接/消息处理健康信号')
        failure_classes.append('connection')
    if database_hits:
        status = 'CRITICAL'
        problems.append('最近 20 分钟发现数据库错误: ' + ', '.join(f'{k}={v}' for k, v in database_hits.items()))
        failure_classes.append('database')
        active_incident_patterns.extend(DATABASE_PATTERNS)
    if auth_hits:
        failure_classes.append('platform_auth')
        active_incident_patterns.extend(AUTH_PATTERNS)
        if auth_status == 'CRITICAL':
            status = 'CRITICAL'
            problems.append(auth_message)
        else:
            warnings.append(auth_message)
    if runtime_hits and not runtime_recovered:
        status = 'CRITICAL'
        problems.append('最近 20 分钟发现未恢复的运行异常: ' + ', '.join(f'{k}={v}' for k, v in runtime_hits.items()))
        failure_classes.append('runtime')
        active_incident_patterns.extend(RUNTIME_PATTERNS)
    if network_hits and not network_recovered and not health_hits and not auth_hits:
        warnings.append('最近 20 分钟有未恢复的 Token/网络告警: ' + ', '.join(f'{k}={v}' for k, v in network_hits.items()))
        failure_classes.append('network')
        active_incident_patterns.extend(NETWORK_WARNING_PATTERNS)

    ck = read_ck_state()
    missing_core = ck.get('last_missing_core') or []
    missing_age = now_ts() - int(ck.get('last_missing_core_at') or 0) if ck.get('last_missing_core_at') else None
    healthy_age = now_ts() - int(ck.get('last_healthy_at') or 0) if ck.get('last_healthy_at') else None
    if missing_core and missing_age is not None and missing_age < 3 * 3600 and not health_hits:
        warnings.append(f'Chrome Cookie 最近缺核心字段: {missing_core}, {missing_age // 60} 分钟前')
    if healthy_age is not None and healthy_age > 2 * 3600:
        warnings.append(f'ck-guardian 健康证据偏旧: {healthy_age // 60} 分钟前')

    bridge = db_summary()
    if not bridge.get('ok'):
        status = 'CRITICAL'
        problems.append(f'统一数据库异常: {bridge.get("text")}')
        failure_classes.append('database')

    maintenance = maintenance_summary()
    if maintenance.get('severity') == 'critical':
        status = 'CRITICAL'
        problems.append(f'维护/备份异常: {maintenance.get("text")}')
        failure_classes.append('maintenance')
    elif maintenance.get('severity') == 'warning':
        warnings.append(f'维护/备份提醒: {maintenance.get("text")}')
        failure_classes.append('maintenance')

    business = unified_business_summary()
    if not business.get('ok'):
        warnings.append(f'统一业务状态库异常: {business.get("text")}')
    else:
        if business.get('stale_reserved'):
            status = 'CRITICAL'
            problems.append(f'卡密 reserved 超过 2 分钟未完成: {len(business.get("stale_reserved") or [])} 条')
        if business.get('stale_queued'):
            status = 'CRITICAL'
            problems.append(f'发货队列 queued 超过 30 秒未完成: {len(business.get("stale_queued") or [])} 条')
        if business.get('ready_stale'):
            attentions.append(f'历史订单 ready_to_deliver 待人工确认: {len(business.get("ready_stale") or [])} 条')
        if int(business.get('unused') or 0) < 3:
            warnings.append(f'卡密库存偏低: unused={business.get("unused")}')

    if status == 'OK' and warnings:
        status = 'WARN'

    previous = load_state()
    checked_at = now_ts()
    current = {
        'status': status,
        'checked_at': checked_at,
        'problems': problems,
        'warnings': warnings,
        'attentions': attentions,
        'failure_classes': sorted(set(failure_classes)),
    }
    current.update(continuity_fields(status, previous, checked_at))

    lines = []
    lines.append(f'闲鱼自动回复巡查：{status}')
    lines.append(f'时间：{fmt_ts(current["checked_at"])}')
    if status == 'OK' and current.get('ok_since'):
        healthy_seconds = current['checked_at'] - current['ok_since']
        lines.append(
            f'连续健康：{healthy_seconds // 3600}小时{(healthy_seconds % 3600) // 60}分钟，'
            f'连续检查 {current.get("consecutive_ok_checks", 0)} 次'
        )
    if cstate:
        started = cstate.get('StartedAt')
        lines.append(f'容器：{CONTAINER} {cstate.get("Status")}，started={started}')
    lines.append(
        f'launchd：keepalive exit={keepalive.get("last_exit", "-")}；'
        f'ck-guardian exit={ck_launch.get("last_exit", "-")}；'
        f'maintenance exit={maintenance_launch.get("last_exit", "-")}'
    )
    lines.append(f'健康信号：{sum(health_hits.values())} 条 / 20 分钟')
    if latest_health:
        lines.append(f'最近健康：{latest_health[:220]}')
    if missing_core:
        lines.append(f'Cookie：最近缺失 {missing_core}，last_healthy={fmt_ts(ck.get("last_healthy_at"))}')
    else:
        lines.append(f'Cookie：last_healthy={fmt_ts(ck.get("last_healthy_at"))}')
    lines.append(f'统一 DB：{"OK" if bridge.get("ok") else "CRITICAL"} {bridge.get("text", "")}')
    lines.append(f'备份维护：{"OK" if maintenance.get("ok") else maintenance.get("severity", "WARN").upper()} {maintenance.get("text", "")}')
    if 'business' in locals() and business.get('ok'):
        lines.append(f'业务状态：orders={business.get("order_counts")} deliveries={business.get("delivery_counts")} licenses={business.get("license_counts")}')
    if problems:
        lines.append('问题：')
        lines.extend(f'- {p}' for p in problems)
    if warnings:
        lines.append('提醒：')
        lines.extend(f'- {w}' for w in warnings)
    if attentions:
        lines.append('业务关注：')
        lines.extend(f'- {item}' for item in attentions)
    if current['failure_classes']:
        lines.append('故障分类：' + ', '.join(current['failure_classes']))
    if active_incident_patterns:
        latest_incident = latest_line_with(logs, active_incident_patterns)
        if latest_incident:
            lines.append(f'当前故障线索：{latest_incident[:220]}')

    report = '\n'.join(lines) + '\n'
    maybe_send_business_alert(current, previous, lines, enabled=not args.no_alert)
    emit_report = should_emit_report(current, previous, verbose=args.verbose)
    append_health_event(current, previous, report)
    save_state(current)
    REPORT_FILE.write_text(report)
    if emit_report:
        print(report, end='')

    if status == 'CRITICAL':
        return 2
    if status == 'WARN':
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
