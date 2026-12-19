"""Read-only, allowlisted web fetch for voyages, served by the berth model gateway.

A ship may declare `voyage.fetch` in its local ship.yaml:

    voyage:
      fetch:
        allow_domains: ["docs.python.org", "*.ietf.org"]   # exact host or "*." subdomain wildcard
        max_fetches: 6                                      # per run, attempts count
        max_bytes: 2000000                                  # per run, body bytes read

The voyage then calls `POST /v1/fetch {"url"}` on its gateway and receives
`{status, final_url, content_type, title, text, bytes, truncated, fetched_at}`.

Default deny: no `voyage.fetch`, no egress. When declared: https only, GET only,
port 443 only, no cookies/auth/credentials in URLs, every hostname (including each
redirect hop) must match the allowlist, and every address it resolves to must be
public (no private, loopback, link-local, multicast, reserved, CGNAT or IPv4-mapped
private). The connection is pinned to the vetted address, so a DNS answer cannot
change between the check and the connect. Fetched text is untrusted data: the
policy is frozen when the gateway starts and nothing a page returns can change it.
"""

from __future__ import annotations

import datetime as _dt
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Mapping

MAX_FETCHES_CAP = 50
MAX_BYTES_CAP = 8 * 1024 * 1024
MAX_BYTES_PER_FETCH = 1024 * 1024
MAX_TEXT_CHARS = 24_000
MAX_REDIRECTS = 5
FETCH_TIMEOUT = 15.0
MAX_URL_CHARS = 2048
USER_AGENT = "Shipyard-Berth-Fetch/0.7 (+https://futr.work; read-only)"
TEXT_TYPES = {
    "text/html", "application/xhtml+xml", "text/plain", "text/markdown",
    "application/json", "text/xml", "application/xml", "text/x-rst",
}
_DOMAIN_RE = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


class FetchRefused(Exception):
    """A fetch the policy refuses (status code + reason for the voyage)."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def validate_fetch(value: Any) -> dict[str, Any]:
    """Validate a `voyage.fetch` block (mirror of shipbroker conformance). Raises ValueError."""
    if not isinstance(value, dict) or set(value) != {"allow_domains", "max_fetches", "max_bytes"}:
        raise ValueError("voyage.fetch requires exactly allow_domains, max_fetches and max_bytes")
    domains = value["allow_domains"]
    if not isinstance(domains, list) or not 1 <= len(domains) <= 32 or any(
        not isinstance(d, str) or not _DOMAIN_RE.fullmatch(d) for d in domains
    ):
        raise ValueError("voyage.fetch.allow_domains must be 1-32 lowercase hostnames (optional leading '*.')")
    for key, cap in (("max_fetches", MAX_FETCHES_CAP), ("max_bytes", MAX_BYTES_CAP)):
        n = value[key]
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= cap:
            raise ValueError(f"voyage.fetch.{key} must be an integer between 1 and {cap}")
    return {"allow_domains": sorted(set(domains)), "max_fetches": value["max_fetches"], "max_bytes": value["max_bytes"]}


def host_allowed(host: str, allow_domains: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for pattern in allow_domains:
        if pattern.startswith("*."):
            base = pattern[2:]
            if host == base or host.endswith("." + base):
                return True
        elif host == pattern:
            return True
    return False


def address_is_public(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_private)


def system_resolve(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a vetted IP with SNI + certificate verification against the hostname."""

    def __init__(self, host: str, ip: str, timeout: float) -> None:
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._pinned_ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]


def pinned_https_connection(host: str, ip: str, timeout: float) -> http.client.HTTPConnection:
    return _PinnedHTTPSConnection(host, ip, timeout)


# Test seam: tests patch these to reach a local stub server; production uses real DNS + pinned TLS.
RESOLVE: Callable[[str], list[str]] = system_resolve
CONNECT: Callable[[str, str, float], http.client.HTTPConnection] = pinned_https_connection


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "object", "canvas"}
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article", "header", "footer",
             "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "dt", "dd", "hr", "main", "nav"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        (self.title if self._in_title else self.parts).append(data)


def html_to_text(html: str) -> tuple[str, str]:
    """Strip markup to readable text. Returns (title, text)."""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # malformed markup is data, not an error
        pass
    title = " ".join("".join(parser.title).split())
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    text = "\n".join(line for line in lines if line)
    return title[:300], text


def _decode(body: bytes, content_type_header: str) -> str:
    match = re.search(r"charset=([A-Za-z0-9._-]+)", content_type_header or "")
    try:
        return body.decode(match.group(1) if match else "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class Fetcher:
    """Per-run fetch capability with a frozen policy and budget."""

    policy: Mapping[str, Any]
    records: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._allow = list(self.policy["allow_domains"])
        self._max_fetches = int(self.policy["max_fetches"])
        self._max_bytes = int(self.policy["max_bytes"])
        self._lock = threading.Lock()
        self._attempts = 0
        self._bytes = 0

    @property
    def bytes_used(self) -> int:
        return self._bytes

    def _check_url(self, url: str) -> urllib.parse.SplitResult:
        if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARS or any(c in url for c in "\r\n\t "):
            raise FetchRefused(400, "url must be a single https URL")
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https":
            raise FetchRefused(403, "only https URLs may be fetched")
        if parts.username or parts.password or "@" in parts.netloc:
            raise FetchRefused(403, "credentials in URLs are refused")
        try:
            port = parts.port
        except ValueError:
            raise FetchRefused(400, "invalid port") from None
        if port not in (None, 443):
            raise FetchRefused(403, "only port 443 may be fetched")
        host = (parts.hostname or "").lower()
        if not host:
            raise FetchRefused(400, "url has no host")
        try:
            ipaddress.ip_address(host)
            raise FetchRefused(403, "IP-literal hosts are refused")
        except ValueError:
            pass
        if not host_allowed(host, self._allow):
            raise FetchRefused(403, f"host not in voyage.fetch.allow_domains: {host}")
        return parts

    def _vet_address(self, host: str) -> str:
        try:
            addrs = RESOLVE(host)
        except OSError as exc:
            raise FetchRefused(502, f"cannot resolve {host}: {exc}") from None
        if not addrs:
            raise FetchRefused(502, f"cannot resolve {host}")
        blocked = [a for a in addrs if not address_is_public(a)]
        if blocked:
            raise FetchRefused(403, f"{host} resolves to a non-public address")
        return addrs[0]

    def fetch(self, url: Any) -> tuple[int, dict[str, Any]]:
        """Fetch one URL under the policy. Returns (gateway HTTP code, payload)."""
        record: dict[str, Any] = {"url": str(url)[:MAX_URL_CHARS], "status": None, "bytes": 0}
        with self._lock:
            if self._attempts >= self._max_fetches:
                return 429, {"error": "voyage.fetch.max_fetches exhausted"}
            if self._bytes >= self._max_bytes:
                return 429, {"error": "voyage.fetch.max_bytes exhausted"}
            self._attempts += 1
        try:
            payload = self._fetch(url, record)
        except FetchRefused as exc:
            record["error"] = exc.reason
            self._log(record)
            return exc.code, {"error": exc.reason}
        self._log(record)
        return 200, payload

    def _log(self, record: dict[str, Any]) -> None:
        with self._lock:
            self.records.append(record)

    def _fetch(self, url: Any, record: dict[str, Any]) -> dict[str, Any]:
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            parts = self._check_url(current)
            host = parts.hostname.lower()  # type: ignore[union-attr]
            ip = self._vet_address(host)
            path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
            conn = CONNECT(host, ip, FETCH_TIMEOUT)
            try:
                conn.request("GET", path, headers={
                    "Host": host, "User-Agent": USER_AGENT, "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.1",
                    "Accept-Encoding": "identity", "Connection": "close",
                })
                resp = conn.getresponse()
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.getheader("Location") or ""
                    resp.close()
                    if not location:
                        raise FetchRefused(502, "redirect without Location")
                    current = urllib.parse.urljoin(current, location)
                    continue
                with self._lock:
                    room = max(0, self._max_bytes - self._bytes)
                cap = min(MAX_BYTES_PER_FETCH, room)
                body = resp.read(cap + 1)
                truncated = len(body) > cap
                body = body[:cap]
                with self._lock:
                    self._bytes += len(body)
                ctype_header = resp.getheader("Content-Type") or ""
                status = resp.status
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                raise FetchRefused(502, f"fetch failed: {type(exc).__name__}: {str(exc)[:200]}") from None
            finally:
                conn.close()
            ctype = ctype_header.split(";", 1)[0].strip().lower()
            record.update({"final_url": current, "status": status, "bytes": len(body), "content_type": ctype})
            fetched_at = _now()
            record["fetched_at"] = fetched_at
            if ctype not in TEXT_TYPES:
                raise FetchRefused(415, f"content type not readable as text: {ctype or 'unknown'}")
            raw = _decode(body, ctype_header)
            if ctype in ("text/html", "application/xhtml+xml"):
                title, text = html_to_text(raw)
            else:
                title, text = "", raw.strip()
            if len(text) > MAX_TEXT_CHARS:
                text, truncated = text[:MAX_TEXT_CHARS], True
            return {
                "status": status, "final_url": current, "content_type": ctype, "title": title,
                "text": text, "bytes": len(body), "truncated": truncated, "fetched_at": fetched_at,
            }
        raise FetchRefused(508, f"more than {MAX_REDIRECTS} redirects")
