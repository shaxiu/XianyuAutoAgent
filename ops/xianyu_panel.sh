#!/usr/bin/env bash
set -euo pipefail
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd /Users/ziqiliang/Projects/XianyuAutoAgent
TOKEN_FILE="data/xianyu_panel_token.txt"
DB_RPC_TOKEN_FILE="data/xianyu_db_rpc_token.txt"
if [ ! -s "$TOKEN_FILE" ]; then
  python3 - <<'PY' > "$TOKEN_FILE"
import secrets
print(secrets.token_urlsafe(24))
PY
fi
chmod 600 "$TOKEN_FILE"
if [ ! -s "$DB_RPC_TOKEN_FILE" ]; then
  python3 - <<'PY' > "$DB_RPC_TOKEN_FILE"
import secrets
print(secrets.token_urlsafe(32))
PY
fi
chmod 600 "$DB_RPC_TOKEN_FILE"
export XIANYU_PANEL_TOKEN="$(cat "$TOKEN_FILE")"
export XIANYU_DB_RPC_TOKEN_FILE="$DB_RPC_TOKEN_FILE"

COMPOSE_PROJECT_NAME=xianyuautoagent docker compose -f docker-compose.yml up -d XianyuAdminAPI >/dev/null
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 http://127.0.0.1:8765/health >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
if ! curl -fsS --max-time 2 http://127.0.0.1:8765/health >/dev/null 2>&1; then
  echo "xianyu admin API did not become ready" >&2
  exit 1
fi

exec python3 ops/xianyu_readonly_panel.py --host 127.0.0.1 --port 8876
