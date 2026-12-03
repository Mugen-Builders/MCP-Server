"""HTTP for local mode: loopback hosts only (by default), no redirects, timeouts and response-size caps.

The allowlist can be widened with CARTESI_MCP_LOCAL_ALLOWED_HOSTS (comma-separated host names, e.g. for
`host.docker.internal` when the server runs in Docker on macOS or Windows).
"""

from __future__ import annotations

import ipaddress
import json
import os
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx

from src.server.tools.cartesi._common import InvalidInput

DEFAULT_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_RESPONSE_BYTES = int(os.environ.get("CARTESI_MCP_LOCAL_MAX_BYTES", str(10 * 1024 * 1024)))
TIMEOUT = httpx.Timeout(float(os.environ.get("CARTESI_MCP_LOCAL_TIMEOUT", "15")), connect=3.0)
# httpx's timeout applies per read; this caps the whole request, so a slow drip cannot hold a tool call.
TOTAL_DEADLINE = float(os.environ.get("CARTESI_MCP_LOCAL_DEADLINE", "30"))

# Tests inject an httpx.MockTransport here.
_TRANSPORT: httpx.AsyncBaseTransport | None = None


def allowed_hosts() -> set[str]:
    extra = os.environ.get("CARTESI_MCP_LOCAL_ALLOWED_HOSTS", "")
    return {*DEFAULT_HOSTS, *(h.strip().lower() for h in extra.split(",") if h.strip())}


def check_local_url(url: str, field: str = "url") -> str:
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError as exc:
        raise InvalidInput(f"{field} is not a valid URL: {exc}") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvalidInput(f"{field} must be an http(s) URL; got {url!r}.")
    host = parts.hostname.lower()
    hosts = allowed_hosts()
    if host not in hosts:
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise ValueError
        except ValueError:
            raise InvalidInput(
                f"{field} host {host!r} is not allowed in local mode (loopback only).",
                next_steps=["Set CARTESI_MCP_LOCAL_ALLOWED_HOSTS to add a host, e.g. host.docker.internal."],
            ) from None
    return url


async def _send(method: str, url: str, *, content: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, bytes, str]:
    check_local_url(url)
    try:
        with anyio.fail_after(TOTAL_DEADLINE):
            return await _send_inner(method, url, content=content, headers=headers)
    except TimeoutError as exc:
        raise InvalidInput(f"{url} did not finish answering within {TOTAL_DEADLINE:g} s.") from exc


async def _send_inner(method: str, url: str, *, content: bytes | None, headers: dict[str, str] | None) -> tuple[int, bytes, str]:
    # identity: the size cap counts real body bytes, and compressed answers are never misread as raw JSON
    headers = {"accept-encoding": "identity", **(headers or {})}
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, transport=_TRANSPORT) as client:
        try:
            async with client.stream(method, url, content=content, headers=headers) as resp:
                if 300 <= resp.status_code < 400:
                    raise InvalidInput(f"{url} answered with a redirect ({resp.status_code}); local mode does not follow redirects.")
                body = bytearray()
                async for chunk in resp.aiter_raw():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise InvalidInput(f"The response from {url} is larger than {MAX_RESPONSE_BYTES} bytes.")
                return resp.status_code, bytes(body), resp.headers.get("content-type", "")
        except httpx.TimeoutException as exc:
            raise InvalidInput(f"{url} did not answer in time ({exc.__class__.__name__}).") from exc
        except httpx.ConnectError as exc:
            raise InvalidInput(f"Could not connect to {url}: is the service running?", next_steps=["Start the devnet with `cartesi run`."]) from exc
        except httpx.HTTPError as exc:
            raise InvalidInput(f"HTTP error talking to {url}: {exc.__class__.__name__}.") from exc


async def get_json(url: str) -> tuple[int, Any]:
    status, body, _ = await _send("GET", url)
    return status, _json(body, url)


async def post_json(url: str, payload: Any) -> tuple[int, Any]:
    status, body, _ = await _send("POST", url, content=json.dumps(payload).encode(), headers={"content-type": "application/json"})
    return status, _json(body, url)


async def post_bytes(url: str, data: bytes) -> tuple[int, Any]:
    status, body, _ = await _send("POST", url, content=data, headers={"content-type": "application/octet-stream"})
    return status, _json(body, url, allow_text=True)


async def get_text_json(url: str) -> tuple[int, Any]:
    status, body, _ = await _send("GET", url)
    return status, _json(body, url, allow_text=True)


def _json(body: bytes, url: str, allow_text: bool = False) -> Any:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        if allow_text:
            return {"raw": body.decode("utf-8", "replace")[:2000]}
        raise InvalidInput(f"{url} did not return JSON.") from exc
