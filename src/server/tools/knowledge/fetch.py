"""fetch_resource_content: allowlisted, size- and time-bounded HTTPS fetch of knowledge URLs."""

from __future__ import annotations

import asyncio
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

import httpx

from src.server.server import mcp
from src.server.tools._envelope import READ_ONLY_OPEN_WORLD, error_result, success

_FETCH_ALLOWED_HOSTS = frozenset({
    "docs.cartesi.io",
    "cartesi.io",
    "blog.cartesi.io",
    "github.com",
    "raw.githubusercontent.com",
})
_FETCH_MAX_BYTES = 2 * 1024 * 1024
_FETCH_MAX_REDIRECTS = 3
_FETCH_TOTAL_SECONDS = 20
_FETCH_MAX_CHARS = 20000
_CACHE_TTL_SECONDS = 300
_CACHE_MAX_ENTRIES = 8
# Tests swap in an httpx.MockTransport; production uses the default network transport.
_TRANSPORT: httpx.AsyncBaseTransport | None = None

_TEXT_TYPES = ("application/json", "application/xml", "application/xhtml+xml", "application/javascript")


@dataclass(frozen=True)
class _Page:
    final_url: str
    body: str
    truncated: bool
    content_type: str


_cache: OrderedDict[str, tuple[float, _Page]] = OrderedDict()


def _fetch_url_rejection(url: str) -> str | None:
    """Return why a URL may not be fetched, or None when it is allowed."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return "malformed URL"
    if parsed.scheme != "https":
        return "only https URLs are fetched"
    if parsed.username or parsed.password:
        return "URLs with credentials are not fetched"
    if port not in (None, 443):
        return "non-default ports are not fetched"
    host = (parsed.hostname or "").lower()
    if host not in _FETCH_ALLOWED_HOSTS:
        return f"host '{host}' is not in the allowed list"
    return None


def _is_text(content_type: str) -> bool:
    media = content_type.split(";", 1)[0].strip().lower()
    return (
        not media
        or media.startswith("text/")
        or media in _TEXT_TYPES
        or media.endswith("+json")
        or media.endswith("+xml")
    )


def _decode(body: bytes, charset: str | None) -> str:
    """Decode with the declared charset, falling back to UTF-8 when it is missing or unknown."""
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


async def _read_capped(response: httpx.Response) -> tuple[bytes, bool]:
    """Read at most _FETCH_MAX_BYTES of decoded body.

    Raw bytes are read and inflated here with a bounded zlib stream, so a small compressed body
    cannot expand in memory before the cap applies (httpx would inflate each chunk in full).
    """
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding in ("", "identity"):
        inflater = None
    elif encoding in ("gzip", "x-gzip", "deflate"):
        inflater = zlib.decompressobj(zlib.MAX_WBITS | 32)  # auto-detects gzip and zlib headers
    else:
        raise ValueError(f"unsupported content encoding '{encoding}'")
    body = bytearray()
    async for chunk in response.aiter_raw():
        pending = chunk
        while pending:
            room = _FETCH_MAX_BYTES - len(body)
            if room <= 0:
                return bytes(body), True
            if inflater is None:
                body.extend(pending[:room])
                if len(pending) > room:
                    return bytes(body), True
                break
            body.extend(inflater.decompress(pending, room))
            pending = inflater.unconsumed_tail
    return bytes(body), False


async def _fetch_page(url: str) -> _Page:
    """GET an allowlisted URL. Redirects are followed by hand (each hop re-checked, at most
    _FETCH_MAX_REDIRECTS) and the decoded body is capped at _FETCH_MAX_BYTES."""
    timeout = httpx.Timeout(10.0, connect=5.0)
    headers = {"accept-encoding": "identity", "user-agent": "cartesi-knowledge-mcp (+https://docs.cartesi.io)"}
    async with asyncio.timeout(_FETCH_TOTAL_SECONDS):
        async with httpx.AsyncClient(
            follow_redirects=False, timeout=timeout, transport=_TRANSPORT, headers=headers
        ) as client:
            current = url
            for _ in range(_FETCH_MAX_REDIRECTS + 1):
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise ValueError("redirect without a Location header")
                        target = str(response.url.join(location))
                        reason = _fetch_url_rejection(target)
                        if reason:
                            raise ValueError(f"redirect to a URL that is not allowed ({reason})")
                        current = target
                        continue
                    response.raise_for_status()
                    content_type = response.headers.get("content-type", "")
                    if not _is_text(content_type):
                        raise ValueError(f"content type '{content_type}' is not text")
                    body, truncated = await _read_capped(response)
                    return _Page(current, _decode(body, response.charset_encoding), truncated, content_type)
            raise ValueError(f"more than {_FETCH_MAX_REDIRECTS} redirects")


async def _cached_page(url: str) -> _Page:
    """Pages are kept briefly so offset paging reads one consistent copy without re-downloading."""
    now = time.monotonic()
    hit = _cache.get(url)
    if hit and now - hit[0] < _CACHE_TTL_SECONDS:
        _cache.move_to_end(url)
        return hit[1]
    page = await _fetch_page(url)
    _cache[url] = (now, page)
    _cache.move_to_end(url)
    while len(_cache) > _CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)
    return page


class _TextExtractor(HTMLParser):
    """Readable text from HTML: drops scripts, styles and the head; keeps block structure as newlines."""

    _SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head"})
    _BLOCK = frozenset({
        "p", "div", "section", "article", "main", "header", "footer", "nav", "aside", "br", "hr", "li", "ul", "ol",
        "table", "tr", "pre", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "figcaption",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "title":
            self._in_title = True
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self._parts.append("\n")
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and not self._skip_depth:
            self._parts.append("#" * int(tag[1]) + " ")
        elif tag == "li" and not self._skip_depth:
            self._parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in self._SKIP:
            self._skip_depth = max(self._skip_depth - 1, 0)
        elif tag in self._BLOCK:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if not self._skip_depth:
            self._parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._parts).splitlines())
        out: list[str] = []
        for line in lines:
            if line or (out and out[-1]):
                out.append(line)
        return "\n".join(out).strip()


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, readable text) for an HTML document."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return " ".join(parser.title.split()), parser.text()


@mcp.tool(
    name="fetch_resource_content",
    description=(
        "Fetch the contents of a Cartesi knowledge resource URL (a canonical_url or route url from the search tools). "
        "HTML pages are returned as readable text by default (format='raw' returns the markup); text, Markdown and "
        "JSON are returned as-is. Returns up to max_chars characters; page with offset/next_offset. "
        "Only https URLs on docs.cartesi.io, cartesi.io, blog.cartesi.io, github.com and raw.githubusercontent.com "
        "are fetched; redirects are re-checked and bodies are capped at 2 MiB."
    ),
    annotations=READ_ONLY_OPEN_WORLD,
)
async def fetch_resource_content(
    url: str,
    offset: int = 0,
    max_chars: int = 4000,
    format: Literal["text", "raw"] = "text",
) -> dict:
    """Fetch external URL content, restricted to the Cartesi knowledge domains."""
    reason = _fetch_url_rejection(url)
    if reason:
        return error_result(
            f"URL not fetched: {reason}.",
            data={"allowed_domains": sorted(_FETCH_ALLOWED_HOSTS)},
            warnings=["Only https URLs from known Cartesi knowledge domains can be fetched via this tool."],
            next_steps=["Use your own web-fetch capability for other URLs."],
        )
    offset = max(offset, 0)
    max_chars = min(max(max_chars, 1), _FETCH_MAX_CHARS)

    try:
        page = await _cached_page(url)
    except (httpx.HTTPError, ValueError, TimeoutError) as exc:
        return error_result(
            f"Failed to fetch URL: {type(exc).__name__}: {exc}".rstrip(": "),
            data={"url": url},
            next_steps=["Verify the URL is accessible and try again, or fetch it with your own web capability."],
        )

    title = None
    full_text = page.body
    is_html = page.content_type.split(";", 1)[0].strip().lower() in ("text/html", "application/xhtml+xml")
    if is_html and format == "text":
        title, full_text = html_to_text(page.body)

    content = full_text[offset : offset + max_chars]
    has_more = len(full_text) > offset + max_chars
    warnings = ["The page exceeded 2 MiB; only the first 2 MiB were read."] if page.truncated else []
    return success(
        f"Fetched {len(content)} characters from {page.final_url}.",
        {
            "url": url,
            "final_url": page.final_url,
            "content_type": page.content_type or None,
            "format": "text" if is_html and format == "text" else "raw",
            "title": title or None,
            "content": content,
            "offset": offset,
            "has_more": has_more,
            "next_offset": offset + max_chars if has_more else None,
            "content_length": len(full_text),
            "truncated_at_bytes": _FETCH_MAX_BYTES if page.truncated else None,
        },
        warnings,
        ["If has_more is true, call fetch_resource_content again with offset=next_offset to read the next chunk."],
    )
