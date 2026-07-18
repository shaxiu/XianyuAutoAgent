# XianyuAutoAgent project instructions

- The production SQLite database lives in Docker volume `xianyuautoagent-state` at `/app/state/xianyu_agent.db`.
- Never open or write the production database from macOS. Colima and macOS file locks are not coherent and concurrent access can corrupt SQLite.
- The main container and `xianyu-admin-api` are the only production database processes. Host tools must use the local admin API or run through `docker exec xianyu-admin-api`.
- Validated online backups are written every 6 hours to `data/db_backups/` by `ops/xianyu_maintenance.py`; backups are not automatically deleted.
- The noisy historical healthcheck log is gzip-archived under `logs/archive/`; current status changes are recorded in `logs/health_events.jsonl`. Docker logs use 20 MiB files with three-file rotation.
- Continuous stability evidence is stored in `data/xianyu_healthcheck_state.json` as `ok_since` and `consecutive_ok_checks`; real WARN/CRITICAL states reset the streak.
- `data/xianyu_agent.db` is not the production database after the volume migration. Do not restore or edit it unless performing an explicit, offline migration.
- Before database maintenance, stop both Compose services and disable the keepalive LaunchAgent. Take a SQLite backup from inside a container before replacing data.
- Use `docker compose config`, `python3 -m pytest -q`, `python3 ops/xianyu_healthcheck.py --verbose --no-alert`, and both host/API database health checks after runtime changes.
- Keep `.env`, cookies, API keys, Telegram tokens, panel secrets, and license codes out of logs and responses.
