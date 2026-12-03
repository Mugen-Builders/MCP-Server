"""fetch_resource_content against a mock transport: allowlist, redirects, size cap, paging, errors."""

from __future__ import annotations

import json

import httpx
import pytest

from src.server.tools.knowledge import fetch as F

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _fresh_cache():
    F._cache.clear()
    yield
    F._cache.clear()


def _resp(status: int, body: str | bytes = b"", headers: dict | None = None) -> httpx.Response:
    """A streamed response, like the network delivers (httpx refuses aiter_raw on pre-read bodies)."""
    data = body.encode() if isinstance(body, str) else body
    return httpx.Response(status, stream=httpx.ByteStream(data), headers=headers or {})


def _install(monkeypatch: pytest.MonkeyPatch, handler) -> list[str]:
    seen: list[str] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return handler(request)

    monkeypatch.setattr(F, "_TRANSPORT", httpx.MockTransport(wrapped))
    return seen


async def _call(offline_client, **args) -> tuple[bool, dict]:
    r = await offline_client.call_tool("fetch_resource_content", args)
    return bool(r.is_error), json.loads(r.content[0].text)


@pytest.mark.parametrize(
    "url, reason",
    [
        ("http://docs.cartesi.io/", "only https"),
        ("https://example.com/", "not in the allowed list"),
        ("https://user:pw@docs.cartesi.io/", "credentials"),
        ("https://docs.cartesi.io:8443/", "non-default ports"),
        ("https://[::1", "malformed"),
        ("https://docs.cartesi.io.evil.example/", "not in the allowed list"),
        ("file:///etc/passwd", "only https"),
        ("https://dev.cartesi.io/", "not in the allowed list"),
    ],
)
async def test_rejects_urls_before_any_request(monkeypatch, offline_client, url, reason) -> None:
    seen = _install(monkeypatch, lambda req: _resp(200, "should not be fetched"))
    is_error, body = await _call(offline_client, url=url)
    assert body["status"] == "error"
    assert reason in body["summary"]
    assert seen == []
    assert is_error is True


async def test_fetches_and_pages(monkeypatch, offline_client) -> None:
    page = "abcdefghij" * 10
    _install(monkeypatch, lambda req: _resp(200, page, headers={"content-type": "text/plain; charset=utf-8"}))
    _, first = await _call(offline_client, url="https://docs.cartesi.io/x", max_chars=30)
    assert first["status"] == "success"
    assert first["data"]["content"] == page[:30]
    assert first["data"]["has_more"] is True
    assert first["data"]["next_offset"] == 30
    assert first["data"]["content_length"] == 100
    _, last = await _call(offline_client, url="https://docs.cartesi.io/x", offset=90, max_chars=30)
    assert last["data"]["content"] == page[90:]
    assert last["data"]["has_more"] is False
    assert last["data"]["next_offset"] is None


async def test_max_chars_is_clamped(monkeypatch, offline_client) -> None:
    _install(monkeypatch, lambda req: _resp(200, "x" * 50_000))
    _, body = await _call(offline_client, url="https://docs.cartesi.io/x", max_chars=10**9)
    assert len(body["data"]["content"]) == F._FETCH_MAX_CHARS


async def test_follows_allowed_redirects(monkeypatch, offline_client) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://cartesi.io/new"})
        return _resp(200, "moved here")

    seen = _install(monkeypatch, handler)
    _, body = await _call(offline_client, url="https://docs.cartesi.io/old")
    assert body["data"]["content"] == "moved here"
    assert body["data"]["final_url"] == "https://cartesi.io/new"
    assert seen == ["https://docs.cartesi.io/old", "https://cartesi.io/new"]


async def test_refuses_redirect_off_the_allowlist(monkeypatch, offline_client) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://169.254.169.254/latest/meta-data"})

    seen = _install(monkeypatch, handler)
    is_error, body = await _call(offline_client, url="https://github.com/cartesi")
    assert is_error is True
    assert "redirect to a URL that is not allowed" in body["summary"]
    assert seen == ["https://github.com/cartesi"]


async def test_refuses_redirect_to_http(monkeypatch, offline_client) -> None:
    _install(monkeypatch, lambda req: httpx.Response(307, headers={"location": "http://docs.cartesi.io/plain"}))
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/x")
    assert is_error is True
    assert "only https" in body["summary"]


async def test_stops_after_three_redirects(monkeypatch, offline_client) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        n = int(req.url.path.strip("/") or 0)
        return httpx.Response(302, headers={"location": f"/{n + 1}"})

    seen = _install(monkeypatch, handler)
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/0")
    assert is_error is True
    assert "more than 3 redirects" in body["summary"]
    assert len(seen) == 4


async def test_redirect_without_location(monkeypatch, offline_client) -> None:
    _install(monkeypatch, lambda req: httpx.Response(302))
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/x")
    # httpx only treats a 3xx with a Location header as a redirect; without one it is an error status.
    assert is_error is True
    assert body["status"] == "error"


async def test_caps_body_at_two_mib(monkeypatch, offline_client) -> None:
    big = b"a" * (F._FETCH_MAX_BYTES + 12345)
    _install(monkeypatch, lambda req: _resp(200, big))
    _, body = await _call(offline_client, url="https://raw.githubusercontent.com/x", max_chars=10)
    assert body["data"]["content_length"] == F._FETCH_MAX_BYTES
    assert body["data"]["truncated_at_bytes"] == F._FETCH_MAX_BYTES
    assert body["warnings"]


async def test_http_error_status(monkeypatch, offline_client) -> None:
    _install(monkeypatch, lambda req: _resp(404, "nope"))
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/missing")
    assert is_error is True
    assert "404" in body["summary"]


async def test_unknown_charset_falls_back_to_utf8(monkeypatch, offline_client) -> None:
    _install(
        monkeypatch,
        lambda req: _resp(200, "héllo".encode(), headers={"content-type": "text/html; charset=no-such-codec"}),
    )
    _, body = await _call(offline_client, url="https://docs.cartesi.io/x")
    assert body["data"]["content"] == "héllo"


async def test_network_error_is_reported(monkeypatch, offline_client) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=req)

    _install(monkeypatch, handler)
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/x")
    assert is_error is True
    assert "ConnectError" in body["summary"]


async def test_blog_redirect_is_followed(monkeypatch, offline_client) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "cartesi.io":
            return httpx.Response(301, headers={"location": "https://blog.cartesi.io/grokking-cartesi-nodes/"})
        return _resp(200, "post", headers={"content-type": "text/plain"})

    _install(monkeypatch, handler)
    is_error, body = await _call(offline_client, url="https://cartesi.io/blog/grokking-cartesi-nodes/")
    assert is_error is False
    assert body["data"]["final_url"] == "https://blog.cartesi.io/grokking-cartesi-nodes/"


async def test_html_is_returned_as_readable_text(monkeypatch, offline_client) -> None:
    html = (
        "<!doctype html><html><head><title>Inputs | Cartesi</title><script>var x=1;</script>"
        "<style>body{}</style></head><body><nav><a href='/'>Home</a></nav>"
        "<h1>Send inputs</h1><p>Use <code>cartesi send</code> &amp; wait.</p><ul><li>one</li><li>two</li></ul>"
        "</body></html>"
    )
    _install(monkeypatch, lambda req: _resp(200, html, headers={"content-type": "text/html; charset=utf-8"}))
    _, body = await _call(offline_client, url="https://docs.cartesi.io/inputs")
    text = body["data"]["content"]
    assert body["data"]["format"] == "text"
    assert body["data"]["title"] == "Inputs | Cartesi"
    assert "# Send inputs" in text
    assert "Use cartesi send & wait." in text
    assert "- one" in text and "- two" in text
    assert "var x" not in text and "body{}" not in text and "<" not in text


async def test_raw_format_returns_markup(monkeypatch, offline_client) -> None:
    html = "<html><body><p>hi</p></body></html>"
    _install(monkeypatch, lambda req: _resp(200, html, headers={"content-type": "text/html"}))
    _, body = await _call(offline_client, url="https://docs.cartesi.io/x", format="raw")
    assert body["data"]["content"] == html
    assert body["data"]["format"] == "raw"


async def test_rejects_binary_content(monkeypatch, offline_client) -> None:
    _install(monkeypatch, lambda req: _resp(200, b"%PDF-1.7", headers={"content-type": "application/pdf"}))
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/whitepaper.pdf")
    assert is_error is True
    assert "is not text" in body["summary"]


async def test_pages_are_cached_for_paging(monkeypatch, offline_client) -> None:
    seen = _install(monkeypatch, lambda req: _resp(200, "z" * 100, headers={"content-type": "text/plain"}))
    await _call(offline_client, url="https://docs.cartesi.io/c", max_chars=40)
    await _call(offline_client, url="https://docs.cartesi.io/c", offset=40, max_chars=40)
    assert seen == ["https://docs.cartesi.io/c"]


async def test_asks_for_identity_encoding(monkeypatch, offline_client) -> None:
    headers: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        headers.append(req.headers.get("accept-encoding", ""))
        return _resp(200, "ok", headers={"content-type": "text/plain"})

    _install(monkeypatch, handler)
    await _call(offline_client, url="https://docs.cartesi.io/e")
    assert headers == ["identity"]


async def test_gzip_body_is_inflated_within_the_cap(monkeypatch, offline_client) -> None:
    import gzip
    import tracemalloc

    bomb = gzip.compress(b"\0" * (200 * 1024 * 1024), compresslevel=9)
    assert len(bomb) < 300 * 1024

    def handler(req: httpx.Request) -> httpx.Response:
        stream = httpx.ByteStream(bomb)
        return httpx.Response(200, stream=stream, headers={"content-type": "text/plain", "content-encoding": "gzip"})

    _install(monkeypatch, handler)
    tracemalloc.start()
    try:
        _, body = await _call(offline_client, url="https://raw.githubusercontent.com/bomb", max_chars=10)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert body["data"]["truncated_at_bytes"] == F._FETCH_MAX_BYTES
    assert body["data"]["content_length"] == F._FETCH_MAX_BYTES
    assert peak < 40 * 1024 * 1024, f"peak traced memory {peak / 2**20:.1f} MiB"


async def test_small_gzip_body_round_trips(monkeypatch, offline_client) -> None:
    import gzip

    _install(
        monkeypatch,
        lambda req: _resp(
            200, gzip.compress("héllo".encode()), headers={"content-type": "text/plain; charset=utf-8", "content-encoding": "gzip"}
        ),
    )
    _, body = await _call(offline_client, url="https://docs.cartesi.io/g")
    assert body["data"]["content"] == "héllo"
    assert body["data"]["truncated_at_bytes"] is None


async def test_unsupported_encoding_is_refused(monkeypatch, offline_client) -> None:
    _install(monkeypatch, lambda req: _resp(200, b"x", headers={"content-type": "text/plain", "content-encoding": "br"}))
    is_error, body = await _call(offline_client, url="https://docs.cartesi.io/b")
    assert is_error is True
    assert "unsupported content encoding" in body["summary"]
