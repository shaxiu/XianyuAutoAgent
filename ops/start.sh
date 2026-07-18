#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

missing=0
if [ ! -f .env ]; then
  echo "缺少 .env，请先复制 .env.example 并填写 API_KEY 和 COOKIES_STR" >&2
  exit 1
fi

api_key="$(grep -E '^API_KEY=' .env | head -1 | cut -d= -f2- || true)"
cookies="$(grep -E '^COOKIES_STR=' .env | head -1 | cut -d= -f2- || true)"

if [ -z "$api_key" ] || [ "$api_key" = "默认使用通义千问,apikey通过百炼模型平台获取" ]; then
  echo "请先在 $(pwd)/.env 填写 API_KEY" >&2
  missing=1
fi
if [ -z "$cookies" ] || [ "$cookies" = "your_cookies_here" ]; then
  echo "请先在 $(pwd)/.env 填写 COOKIES_STR" >&2
  missing=1
fi
if [ "$missing" -ne 0 ]; then
  exit 2
fi

COMPOSE_PROJECT_NAME=xianyuautoagent docker compose -f docker-compose.yml up -d
COMPOSE_PROJECT_NAME=xianyuautoagent docker compose -f docker-compose.yml ps
