#!/usr/bin/env bash
set -euo pipefail
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd /Users/ziqiliang/Projects/XianyuAutoAgent
mkdir -p logs
set +e
python3 ops/chrome_ck_guardian.py >> logs/ck_guardian.launchd.log 2>&1
status=$?
set -e
if [ "$status" -eq 3 ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] ck_guardian soft status: Chrome cookie set incomplete; kept existing COOKIES_STR" >> logs/ck_guardian.launchd.log
  exit 0
fi
exit "$status"
