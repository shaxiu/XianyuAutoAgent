#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

log_dir="logs"
state_dir="data"
mkdir -p "$log_dir" "$state_dir"
log_file="$log_dir/keepalive.log"
state_file="$state_dir/keepalive_state.env"
lock_dir="/tmp/xianyuautoagent-keepalive.lock"

# Colima/Docker recovery tuning. Keep this conservative: only force-stop after
# several consecutive failures, and never delete the VM/data/images.
DOCKER_FAILS_BEFORE_FORCE="${DOCKER_FAILS_BEFORE_FORCE:-3}"
FORCE_RECOVERY_COOLDOWN_SECONDS="${FORCE_RECOVERY_COOLDOWN_SECONDS:-900}"
COLIMA_START_TIMEOUT_SECONDS="${COLIMA_START_TIMEOUT_SECONDS:-120}"
COLIMA_STOP_TIMEOUT_SECONDS="${COLIMA_STOP_TIMEOUT_SECONDS:-45}"
DOCKER_READY_WAIT_SECONDS="${DOCKER_READY_WAIT_SECONDS:-30}"
LOCK_STALE_SECONDS="${LOCK_STALE_SECONDS:-600}"
RECOVERY_ATTEMPT_COOLDOWN_SECONDS="${RECOVERY_ATTEMPT_COOLDOWN_SECONDS:-300}"

ts() { date '+%Y-%m-%d %H:%M:%S'; }
now_epoch() { date '+%s'; }
log() { echo "[$(ts)] $*" >> "$log_file"; }

lock_mtime_epoch() {
  stat -f %m "$lock_dir" 2>/dev/null || echo 0
}

lock_pid_running() {
  local pid
  pid="$(cat "$lock_dir/pid" 2>/dev/null || true)"
  case "$pid" in
    ''|*[!0-9]*) return 1 ;;
  esac
  kill -0 "$pid" 2>/dev/null
}

acquire_lock() {
  local age mtime
  if mkdir "$lock_dir" 2>/dev/null; then
    echo "$$" > "$lock_dir/pid" 2>/dev/null || true
    date '+%Y-%m-%d %H:%M:%S' > "$lock_dir/started_at" 2>/dev/null || true
    return 0
  fi

  mtime="$(lock_mtime_epoch)"
  age=$(( $(now_epoch) - mtime ))
  if [ "$mtime" = "0" ]; then
    age=999999
  fi

  if ! lock_pid_running && [ "$age" -ge "$LOCK_STALE_SECONDS" ]; then
    log "stale keepalive lock detected; removing age=${age}s"
    rm -rf "$lock_dir"
    if mkdir "$lock_dir" 2>/dev/null; then
      echo "$$" > "$lock_dir/pid" 2>/dev/null || true
      date '+%Y-%m-%d %H:%M:%S' > "$lock_dir/started_at" 2>/dev/null || true
      return 0
    fi
  fi

  exit 0
}

acquire_lock
trap 'rm -rf "$lock_dir" 2>/dev/null || true' EXIT

is_uint() {
  case "${1:-}" in
    ''|*[!0-9]*) return 1 ;;
    *) return 0 ;;
  esac
}

docker_fail_count=0
last_force_recovery_at=0
last_docker_success_at=0
last_recovery_attempt_at=0

load_state() {
  docker_fail_count=0
  last_force_recovery_at=0
  last_docker_success_at=0
  last_recovery_attempt_at=0
  [ -f "$state_file" ] || return 0
  while IFS='=' read -r key value; do
    case "$key" in
      docker_fail_count)
        is_uint "$value" && docker_fail_count="$value"
        ;;
      last_force_recovery_at)
        is_uint "$value" && last_force_recovery_at="$value"
        ;;
      last_docker_success_at)
        is_uint "$value" && last_docker_success_at="$value"
        ;;
      last_recovery_attempt_at)
        is_uint "$value" && last_recovery_attempt_at="$value"
        ;;
    esac
  done < "$state_file"
}

save_state() {
  local tmp
  tmp="$state_file.tmp.$$"
  {
    echo "docker_fail_count=$docker_fail_count"
    echo "last_force_recovery_at=$last_force_recovery_at"
    echo "last_docker_success_at=$last_docker_success_at"
    echo "last_recovery_attempt_at=$last_recovery_attempt_at"
  } > "$tmp"
  mv "$tmp" "$state_file"
}

reset_docker_failures() {
  load_state
  if [ "${docker_fail_count:-0}" != "0" ]; then
    log "docker engine healthy again; reset consecutive_failures=$docker_fail_count"
  fi
  docker_fail_count=0
  last_docker_success_at="$(now_epoch)"
  save_state
}

run_with_timeout() {
  local seconds pid waited
  seconds="$1"
  shift
  "$@" &
  pid=$!
  waited=0
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$waited" -ge "$seconds" ]; then
      log "command timed out after ${seconds}s: $*"
      kill "$pid" 2>/dev/null || true
      sleep 2
      kill -9 "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
      return 124
    fi
    sleep 1
    waited=$((waited + 1))
  done
  wait "$pid"
}

wait_for_docker_info() {
  local waited
  waited=0
  while [ "$waited" -lt "$DOCKER_READY_WAIT_SECONDS" ]; do
    if docker info >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
    waited=$((waited + 1))
  done
  docker info >/dev/null 2>&1
}

light_colima_start() {
  if ! command -v colima >/dev/null 2>&1; then
    log "colima command missing; cannot recover docker engine"
    return 1
  fi
  log "docker engine unavailable, starting colima"
  if ! run_with_timeout "$COLIMA_START_TIMEOUT_SECONDS" colima start --runtime docker >> "$log_file" 2>&1; then
    log "colima start failed"
    return 1
  fi
  wait_for_docker_info
}

force_colima_recovery() {
  local stop_rc start_rc
  if ! command -v colima >/dev/null 2>&1; then
    log "colima command missing; cannot force recover docker engine"
    return 1
  fi

  log "force recovery: colima stop --force"
  stop_rc=0
  run_with_timeout "$COLIMA_STOP_TIMEOUT_SECONDS" colima stop --force >> "$log_file" 2>&1 || stop_rc=$?
  if [ "$stop_rc" != "0" ]; then
    log "force recovery: colima stop --force failed rc=$stop_rc"
  fi

  if command -v limactl >/dev/null 2>&1; then
    log "force recovery: limactl stop -f colima"
    run_with_timeout 25 limactl stop -f colima >> "$log_file" 2>&1 || log "force recovery: limactl stop -f colima failed or no instance"
  fi

  sleep 3
  log "force recovery: colima start --runtime docker"
  start_rc=0
  run_with_timeout "$COLIMA_START_TIMEOUT_SECONDS" colima start --runtime docker >> "$log_file" 2>&1 || start_rc=$?
  if [ "$start_rc" != "0" ]; then
    log "force recovery: colima start failed rc=$start_rc"
    return 1
  fi
  wait_for_docker_info
}

recover_docker_engine_if_needed() {
  local now cooldown_left

  if docker info >/dev/null 2>&1; then
    reset_docker_failures
    return 0
  fi

  load_state
  docker_fail_count=$((docker_fail_count + 1))
  save_state
  log "docker engine unavailable; consecutive_failures=$docker_fail_count"

  now="$(now_epoch)"
  if [ "$last_recovery_attempt_at" != "0" ] && [ $((now - last_recovery_attempt_at)) -lt "$RECOVERY_ATTEMPT_COOLDOWN_SECONDS" ]; then
    cooldown_left=$((RECOVERY_ATTEMPT_COOLDOWN_SECONDS - (now - last_recovery_attempt_at)))
    log "docker recovery cooldown ${cooldown_left}s remaining; skip repeated colima start"
    return 2
  fi
  last_recovery_attempt_at="$now"
  save_state

  if light_colima_start; then
    reset_docker_failures
    log "docker engine recovered after colima start"
    return 0
  fi

  if docker info >/dev/null 2>&1; then
    reset_docker_failures
    log "docker engine recovered after light start retry"
    return 0
  fi

  now="$(now_epoch)"
  if [ "$docker_fail_count" -ge "$DOCKER_FAILS_BEFORE_FORCE" ]; then
    if [ "$last_force_recovery_at" = "0" ] || [ $((now - last_force_recovery_at)) -ge "$FORCE_RECOVERY_COOLDOWN_SECONDS" ]; then
      last_force_recovery_at="$now"
      save_state
      log "docker engine still unavailable after ${docker_fail_count} failures; escalating to force colima recovery"
      if force_colima_recovery; then
        reset_docker_failures
        log "docker engine recovered after force colima recovery"
        return 0
      fi
    else
      cooldown_left=$((FORCE_RECOVERY_COOLDOWN_SECONDS - (now - last_force_recovery_at)))
      log "docker engine still unavailable; force recovery cooldown ${cooldown_left}s remaining"
    fi
  else
    log "docker engine still unavailable; force recovery threshold not reached (${docker_fail_count}/${DOCKER_FAILS_BEFORE_FORCE})"
  fi

  if docker info >/dev/null 2>&1; then
    reset_docker_failures
    return 0
  fi

  log "docker engine still unavailable"
  return 1
}

if ! command -v docker >/dev/null 2>&1; then
  log "docker command missing"
  exit 1
fi

recovery_rc=0
recover_docker_engine_if_needed || recovery_rc=$?
if [ "$recovery_rc" -eq 2 ]; then
  exit 0
fi
if [ "$recovery_rc" -ne 0 ]; then
  exit 1
fi

if [ ! -f .env ]; then
  log "missing .env"
  exit 1
fi

api_key="$(grep -E '^API_KEY=' .env | head -1 | cut -d= -f2- || true)"
cookies="$(grep -E '^COOKIES_STR=' .env | head -1 | cut -d= -f2- || true)"
if [ -z "$api_key" ] || [ "$api_key" = "默认使用通义千问,apikey通过百炼模型平台获取" ] || [ -z "$cookies" ] || [ "$cookies" = "your_cookies_here" ]; then
  log "env placeholders present; not starting container"
  exit 0
fi

if ! docker ps --format '{{.Names}} {{.Status}}' | grep -q '^xianyuautoagent '; then
  last_exit="$(docker inspect xianyuautoagent --format '{{.State.ExitCode}}' 2>/dev/null || true)"
  if [ "$last_exit" = "1" ] && docker logs xianyuautoagent --since 20m 2>&1 | grep -Eq 'RGV587_ERROR|FAIL_SYS_USER_VALIDATE|触发风控|TOKEN_UNAVAILABLE'; then
    log "container stopped after token risk/unavailable; skip keepalive restart"
    exit 0
  fi
  log "container not running, starting compose"
  if ! COMPOSE_PROJECT_NAME=xianyuautoagent docker compose -f docker-compose.yml up -d >> "$log_file" 2>&1; then
    log "compose up failed"
    exit 1
  fi
fi

if ! docker inspect xianyuautoagent --format '{{.State.Status}}' 2>/dev/null | grep -q '^running$'; then
  log "container failed to reach running state"
  exit 1
fi
