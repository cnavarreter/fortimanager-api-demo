"""HTTP transport for a real FortiManager (uses httpx)."""

from __future__ import annotations

import httpx


class HttpTransport:
    def __init__(self, host: str, verify_ssl: bool = False, timeout: float = 30.0):
        base = host if host.startswith(("http://", "https://")) else f"https://{host}"
        self.url = base.rstrip("/") + "/jsonrpc"
        self._client = httpx.AsyncClient(verify=verify_ssl, timeout=timeout)

    async def __call__(self, body: dict, headers: dict) -> dict:
        response = await self._client.post(self.url, json=body, headers=headers)
        response.raise_for_status()
        return response.json()

    async def aclose(self) -> None:
        await self._client.aclose()
