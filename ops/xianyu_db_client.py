#!/usr/bin/env python3
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class XianyuDbClientError(RuntimeError):
    pass


class XianyuDbClient:
    def __init__(self, project_root, base_url=None, token_file=None, timeout=20):
        self.project_root = Path(project_root)
        self.base_url = (base_url or os.getenv("XIANYU_ADMIN_API_URL") or "http://127.0.0.1:8765").rstrip("/")
        self.token_file = Path(token_file or os.getenv("XIANYU_DB_RPC_TOKEN_FILE") or self.project_root / "data" / "xianyu_db_rpc_token.txt")
        self.timeout = timeout

    def _token(self):
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except Exception as exc:
            raise XianyuDbClientError(f"database RPC token unavailable: {exc}") from exc
        if not token:
            raise XianyuDbClientError("database RPC token is empty")
        return token

    def _request(self, method, path, payload=None, params=None, internal=False):
        url = self.base_url + path
        if params:
            query = urlencode({key: value for key, value in params.items() if value is not None})
            if query:
                url += "?" + query
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if internal:
            headers["X-Xianyu-DB-Token"] = self._token()
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read().decode("utf-8")
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                message = json.loads(body).get("error") or body
            except Exception:
                message = body
            raise XianyuDbClientError(f"admin API HTTP {exc.code}: {message}") from exc
        except (URLError, OSError) as exc:
            raise XianyuDbClientError(f"admin API unavailable: {exc}") from exc
        try:
            result = json.loads(body)
        except Exception as exc:
            raise XianyuDbClientError("admin API returned invalid JSON") from exc
        if not result.get("ok"):
            raise XianyuDbClientError(str(result.get("error") or "admin API request failed"))
        return result

    def ping(self):
        return self._request("GET", "/internal/ping", internal=True)

    def ensure_schema(self):
        return self._request("POST", "/internal/init", {}, internal=True)

    def query(self, sql, args=()):
        result = self._request(
            "POST",
            "/internal/query",
            {"sql": str(sql), "args": list(args or ())},
            internal=True,
        )
        return result.get("rows") or []

    def scalar(self, sql, args=(), default=None):
        rows = self.query(sql, args)
        if not rows:
            return default
        first = rows[0]
        return next(iter(first.values()), default)

    def execute(self, sql, args=()):
        return self._request(
            "POST",
            "/internal/execute",
            {"sql": str(sql), "args": list(args or ())},
            internal=True,
        )

    def get(self, path, params=None):
        return self._request("GET", path, params=params)

    def post(self, path, payload=None, params=None):
        return self._request("POST", path, payload or {}, params=params)
