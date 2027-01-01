"""SSRF defense for dynamic sources, agentic web fetching, and user-supplied URLs."""

import ipaddress
import socket
import threading
import time
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

DEFAULT_ALLOWED_TYPES = (
    "text/html",
    "application/xml",
    "text/xml",
    "application/rss+xml",
    "application/atom+xml",
    "application/pdf",
    "image/",
)

_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
}

_BLOCKED_SUFFIXES = (
    ".local",
    ".localhost",
    ".internal",
    ".lan",
    ".home",
    ".arpa",
    ".localdomain",
)

_pace_lock = threading.Lock()
_last_host_hit: dict[str, float] = {}


class UnsafeURL(ValueError):
    """Raised when a URL fails HTTPS, host, IP, redirect, content-type, or size checks."""


def _is_public_ip(raw_ip: str) -> bool:
    cleaned = raw_ip.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def resolve_host_ips(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeURL(f"Could not resolve host: {host}") from exc
    ips = []
    for info in infos:
        addr = info[4][0]
        if addr not in ips:
            ips.append(addr)
    if not ips:
        raise UnsafeURL(f"No IP addresses resolved for host: {host}")
    return ips


def _validate_host_syntax(host: str) -> bool:
    """Validate hostname rules and IP literal checks. Returns True if host is an IP literal."""
    if not host:
        raise UnsafeURL("URL must include a hostname.")
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise UnsafeURL(f"Blocked internal hostname: {host}")
    try:
        ipaddress.ip_address(host)
        is_literal = True
    except ValueError:
        is_literal = False

    if is_literal:
        if not _is_public_ip(host):
            raise UnsafeURL(f"Blocked non-public IP literal: {host}")
    elif "." not in host:
        raise UnsafeURL(f"Blocked single-label hostname: {host}")
    return is_literal


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    if not isinstance(url, str):
        raise UnsafeURL("URL must be a string.")
    cleaned = url.strip()
    if not cleaned or len(cleaned) > 2048:
        raise UnsafeURL("URL is empty or too long.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise UnsafeURL("URL contains invalid whitespace or control characters.")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() != "https":
        raise UnsafeURL("Only HTTPS URLs are allowed.")
    if parts.username is not None or parts.password is not None:
        raise UnsafeURL("Embedded URL credentials are not allowed.")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeURL("Invalid port in URL.") from exc
    if port not in (None, 443):
        raise UnsafeURL("Only default HTTPS port 443 is allowed.")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    _validate_host_syntax(host)

    if resolve_dns:
        for resolved in resolve_host_ips(host):
            if not _is_public_ip(resolved):
                raise UnsafeURL(f"Blocked non-public resolved IP for {host}.")

    return cleaned


class PinnedPublicBackend(httpcore.SyncBackend):
    """Single-resolution TCP connector that validates every IP and dials the pinned IP directly.

    Eliminates DNS rebinding TOCTOU while httpcore preserves the original hostname for TLS SNI
    and certificate verification.
    """

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ):
        if port != 443:
            raise UnsafeURL("Only default HTTPS port 443 is allowed.")
        clean_host = (host or "").strip().lower().rstrip(".")
        _validate_host_syntax(clean_host)
        ips = resolve_host_ips(clean_host)
        for addr in ips:
            if not _is_public_ip(addr):
                raise UnsafeURL(f"Blocked non-public resolved IP for {clean_host}.")
        last_exc: Exception | None = None
        for addr in ips:
            try:
                return super().connect_tcp(
                    addr,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_exc = exc
        raise last_exc or UnsafeURL(f"Could not connect to {clean_host}.")


class PinnedHTTPTransport(httpx.HTTPTransport):
    """HTTPX transport with ambient proxy env disabled and pinned public-IP TCP dialing."""

    def __init__(self, **kwargs):
        kwargs["trust_env"] = False
        kwargs.pop("proxy", None)
        super().__init__(**kwargs)
        self._pool._network_backend = PinnedPublicBackend()


def new_safe_client(
    *,
    timeout: float = 15.0,
    user_agent: str = "JobWatchBD/0.2 (public job discovery)",
) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        trust_env=False,
        transport=PinnedHTTPTransport(),
        headers={"User-Agent": user_agent},
    )


def _content_type_allowed(ctype: str, allowed_types: tuple[str, ...]) -> bool:
    if not allowed_types:
        return True
    if not ctype:
        return False
    for allowed in allowed_types:
        if allowed.endswith("/"):
            if ctype.startswith(allowed):
                return True
        elif ctype == allowed:
            return True
    return False


def _pace_host(host: str, spacing: float) -> None:
    if spacing <= 0:
        return
    with _pace_lock:
        now_t = time.monotonic()
        prev = _last_host_hit.get(host, 0.0)
        wait = spacing - (now_t - prev)
        if wait > 0:
            time.sleep(wait)
        _last_host_hit[host] = time.monotonic()


def sanitize_http_header_value(raw: str | None) -> str | None:
    """Allow only printable ASCII (0x20..0x7E) HTTP header values up to 256 chars."""
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or len(val) > 256:
        return None
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in val):
        return None
    return val


def _fetch_core(
    client,
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    max_bytes: int = 4 * 1024 * 1024,
    max_redirects: int = 3,
    allowed_types: tuple[str, ...] = DEFAULT_ALLOWED_TYPES,
    timeout: float = 15.0,
    host_spacing: float = 0.0,
) -> tuple[str, bytes, str, str | None, str | None]:
    """Fetch a public HTTPS URL with SSRF validation on every hop and optional HTTP 304 support."""
    own_client = client is None
    if own_client:
        client = new_safe_client(timeout=timeout)
    uses_pinned = isinstance(getattr(client, "_transport", None), PinnedHTTPTransport)
    clean_etag = sanitize_http_header_value(etag)
    clean_lm = sanitize_http_header_value(last_modified)
    req_headers: dict[str, str] = {}
    if clean_etag:
        req_headers["If-None-Match"] = clean_etag
    if clean_lm:
        req_headers["If-Modified-Since"] = clean_lm
    current = url
    try:
        for hop in range(max_redirects + 1):
            # When PinnedHTTPTransport is active, DNS is resolved & pinned once inside connect_tcp (no TOCTOU).
            current = validate_public_url(current, resolve_dns=not uses_pinned)
            host = (urlsplit(current).hostname or "").lower()
            _pace_host(host, host_spacing)
            stream_kwargs: dict = {
                "follow_redirects": False,
                "timeout": timeout,
            }
            if req_headers:
                stream_kwargs["headers"] = req_headers
            with client.stream("GET", current, **stream_kwargs) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        raise UnsafeURL("Redirect response missing Location header.")
                    if hop >= max_redirects:
                        raise UnsafeURL("Too many redirects.")
                    current = urljoin(current, loc)
                    continue

                if resp.status_code == 304:
                    resp_etag = sanitize_http_header_value(resp.headers.get("etag")) or clean_etag
                    resp_lm = (
                        sanitize_http_header_value(resp.headers.get("last-modified"))
                        or clean_lm
                    )
                    return current, b"", "304", resp_etag, resp_lm

                resp.raise_for_status()

                ctype = (
                    (resp.headers.get("content-type") or "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if not _content_type_allowed(ctype, allowed_types):
                    raise UnsafeURL(
                        f"Disallowed content type: {ctype or 'unknown'}"
                    )

                cl_header = resp.headers.get("content-length")
                if cl_header:
                    try:
                        if int(cl_header) > max_bytes:
                            raise UnsafeURL("Response exceeds byte limit.")
                    except ValueError:
                        pass

                buf = bytearray()
                for chunk in resp.iter_bytes(65536):
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise UnsafeURL("Response exceeds byte limit.")
                resp_etag = sanitize_http_header_value(resp.headers.get("etag"))
                resp_lm = sanitize_http_header_value(resp.headers.get("last-modified"))
                return current, bytes(buf), ctype, resp_etag, resp_lm
        raise UnsafeURL("Too many redirects.")
    finally:
        if own_client:
            client.close()


def safe_fetch(
    client,
    url: str,
    *,
    max_bytes: int = 4 * 1024 * 1024,
    max_redirects: int = 3,
    allowed_types: tuple[str, ...] = DEFAULT_ALLOWED_TYPES,
    timeout: float = 15.0,
    host_spacing: float = 0.0,
) -> tuple[str, bytes, str]:
    """Fetch a public HTTPS URL validating DNS/IP on initial request and every redirect hop."""
    final_url, body, ctype, _etag, _lm = _fetch_core(
        client,
        url,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
        allowed_types=allowed_types,
        timeout=timeout,
        host_spacing=host_spacing,
    )
    return final_url, body, ctype


_DEFAULT_SAFE_FETCH = safe_fetch


def safe_fetch_conditional(
    client,
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    max_bytes: int = 4 * 1024 * 1024,
    max_redirects: int = 3,
    allowed_types: tuple[str, ...] = DEFAULT_ALLOWED_TYPES,
    timeout: float = 15.0,
    host_spacing: float = 0.0,
) -> tuple[str, bytes, str, str | None, str | None]:
    """Conditional SSRF-guarded fetch supporting ETag / If-Modified-Since and HTTP 304."""
    if safe_fetch is not _DEFAULT_SAFE_FETCH:
        final_url, body, ctype = safe_fetch(
            client,
            url,
            max_bytes=max_bytes,
            max_redirects=max_redirects,
            allowed_types=allowed_types,
            timeout=timeout,
            host_spacing=host_spacing,
        )
        return final_url, body, ctype, etag, last_modified
    return _fetch_core(
        client,
        url,
        etag=etag,
        last_modified=last_modified,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
        allowed_types=allowed_types,
        timeout=timeout,
        host_spacing=host_spacing,
    )
