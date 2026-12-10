"""Minimal async FortiManager JSON-RPC client.

Every request is a POST to https://<fmg>/jsonrpc with a body like:

    {"id": 1, "method": "get", "params": [{"url": "/sys/status"}], "session": "..."}

The client records each call (request + response, with secrets redacted) so the
web UI can show exactly which API call produced each result.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import itertools
import json
import time
from typing import Any
from collections.abc import Awaitable, Callable

# A transport takes (body, headers) and returns the decoded JSON response.
Transport = Callable[[dict, dict], Awaitable[dict]]

_recorder: contextvars.ContextVar[list | None] = contextvars.ContextVar("fmg_calls", default=None)

REDACT_KEYS = {"passwd", "password", "session", "adm_pass", "apikey", "api_key"}
MAX_LOGGED_RESPONSE_CHARS = 60_000

# Status codes that usually mean "session expired / not logged in".
SESSION_ERROR_CODES = {-11}


def start_recording() -> list[dict]:
    """Start collecting API calls for the current request; returns the list."""
    calls: list[dict] = []
    _recorder.set(calls)
    return calls


def stop_recording() -> None:
    _recorder.set(None)


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("***" if k in REDACT_KEYS and v else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def _truncate(obj: Any) -> Any:
    text = json.dumps(obj, default=str)
    if len(text) <= MAX_LOGGED_RESPONSE_CHARS:
        return obj
    return {"_truncated": True, "_size": len(text), "preview": text[:MAX_LOGGED_RESPONSE_CHARS]}


class FMGError(Exception):
    def __init__(self, message: str, code: int | None = None, url: str | None = None):
        super().__init__(message)
        self.code = code
        self.url = url


class FMGClient:
    def __init__(
        self,
        transport: Transport,
        api_key: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ):
        self._transport = transport
        self._api_key = api_key
        self._username = username
        self._password = password
        self._session: str | None = None
        self._ids = itertools.count(1)
        self._login_lock = asyncio.Lock()

    # ------------------------------------------------------------------ auth
    @property
    def uses_token(self) -> bool:
        return bool(self._api_key)

    async def login(self) -> None:
        if self.uses_token:
            return
        async with self._login_lock:
            body = {
                "id": next(self._ids),
                "method": "exec",
                "params": [{"url": "/sys/login/user", "data": {"user": self._username, "passwd": self._password}}],
            }
            resp = await self._send(body)
            self._check(resp, "/sys/login/user")
            self._session = resp.get("session")
            if not self._session:
                raise FMGError("Login succeeded but no session token was returned", url="/sys/login/user")

    async def logout(self) -> None:
        if self.uses_token or not self._session:
            return
        try:
            await self.request("exec", "/sys/logout")
        finally:
            self._session = None

    # --------------------------------------------------------------- requests
    async def request(self, method: str, url: str, data: Any = None, **params: Any) -> Any:
        """Send one JSON-RPC request and return result[0].data (or None)."""
        if not self.uses_token and not self._session:
            await self.login()
        try:
            return await self._request_once(method, url, data, params)
        except FMGError as err:
            if err.code in SESSION_ERROR_CODES and not self.uses_token:
                self._session = None
                await self.login()
                return await self._request_once(method, url, data, params)
            raise

    async def get(self, url: str, **params: Any) -> Any:
        params.setdefault("verbose", 1)  # return symbolic values ("up") instead of numbers (1)
        return await self.request("get", url, **params)

    async def add(self, url: str, data: Any) -> Any:
        return await self.request("add", url, data)

    async def set(self, url: str, data: Any) -> Any:
        return await self.request("set", url, data)

    async def update(self, url: str, data: Any) -> Any:
        return await self.request("update", url, data)

    async def delete(self, url: str, data: Any = None) -> Any:
        return await self.request("delete", url, data)

    async def exec(self, url: str, data: Any = None) -> Any:
        return await self.request("exec", url, data)

    async def move(self, url: str, target: str | int, option: str = "before") -> Any:
        return await self.request("move", url, target=str(target), option=option)

    # -------------------------------------------------------------- internals
    async def _request_once(self, method: str, url: str, data: Any, params: dict) -> Any:
        p: dict[str, Any] = {"url": url, **{k: v for k, v in params.items() if v is not None}}
        if data is not None:
            p["data"] = data
        body: dict[str, Any] = {"id": next(self._ids), "method": method, "params": [p]}
        if not self.uses_token:
            body["session"] = self._session
        resp = await self._send(body)
        result = self._check(resp, url)
        return result.get("data")

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def _send(self, body: dict) -> dict:
        started = time.perf_counter()
        error: str | None = None
        resp: dict = {}
        try:
            resp = await self._transport(body, self._headers())
            return resp
        except Exception as exc:  # network / TLS / HTTP errors
            error = f"{type(exc).__name__}: {exc}"
            raise FMGError(f"Could not reach FortiManager: {error}") from exc
        finally:
            calls = _recorder.get()
            if calls is not None:
                p = (body.get("params") or [{}])[0]
                result = (resp.get("result") or [{}]) if isinstance(resp, dict) else [{}]
                if isinstance(result, dict):
                    result = [result]
                status = (result[0] or {}).get("status", {}) if result else {}
                calls.append(
                    {
                        "seq": len(calls) + 1,
                        "method": body.get("method"),
                        "url": p.get("url"),
                        "request": redact(copy.deepcopy(body)),
                        "response": _truncate(redact(resp)) if resp else None,
                        "status": status,
                        "error": error,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "auth": "token" if self.uses_token else "session",
                    }
                )

    @staticmethod
    def _check(resp: dict, url: str) -> dict:
        result = resp.get("result")
        if isinstance(result, list):
            result = result[0] if result else {}
        if not isinstance(result, dict):
            raise FMGError("Unexpected response format", url=url)
        status = result.get("status") or {}
        code = status.get("code", 0)
        if code != 0:
            raise FMGError(status.get("message") or "Request failed", code=code, url=url)
        return result
