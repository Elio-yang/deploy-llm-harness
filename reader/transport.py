"""Bounded HTTPS transport for approved search results and fixed search APIs.

Call only from a disposable, time-limited worker. The worker deadline covers
system DNS and a slow peer that continually sends small amounts of data.
"""

import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

HTML_LIMIT = 3 * 1024 * 1024
PDF_LIMIT = 12 * 1024 * 1024
PROVIDER_LIMIT = 2 * 1024 * 1024
MAX_REDIRECTS = 5
_REDIRECTS = {301, 302, 303, 307, 308}
_HTML = {"text/html", "application/xhtml+xml"}
_PDF = {"application/pdf", "application/x-pdf", "application/octet-stream"}
_DOMAINS = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_PRIVATE = {"localhost", "local", "internal", "invalid", "test", "example", "lan",
            "home", "onion", "arpa", "corp", "localdomain"}
_V6_UNICAST = ipaddress.ip_network("2000::/3")
# Include special-purpose and transition prefixes older Python versions classify
# as globally reachable. No mapped, tunneled or scoped IPv6 is accepted.
_SPECIAL = tuple(map(ipaddress.ip_network, (
    "192.0.0.0/24", "192.88.99.0/24", "2001::/23", "2002::/16", "3fff::/20"
)))


class FetchProblem(Exception):
    """Safe fixed status for the caller. Never return exception details or URLs."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _domain(host):
    if (not isinstance(host, str) or len(host) > 253 or not _DOMAINS.fullmatch(host)
            or host.rsplit(".", 1)[1] in _PRIVATE
            or re.search(r"(?:^|\.)scholar\.google\.", host)):
        raise FetchProblem("blocked")
    return host


def _unsafe(raw):
    return (not isinstance(raw, str) or not raw or len(raw) > 4096
            or any(c in '\\<>"' or not c.isprintable() or c.isspace() for c in raw)
            or re.search(r"%(?![a-fA-F0-9]{2})|%(?:00|0a|0d|5c)", raw, re.I))


def validate_url(url: str, sites: list[str]) -> str:
    """Pure syntax and scope check. DNS policy is enforced during every connect."""
    if _unsafe(url) or not isinstance(sites, list) or len(sites) > 12:
        raise FetchProblem("blocked")
    try:
        parts = urlsplit(url)
        authority = parts.netloc.lower()
        if parts.scheme != "https" or not parts.netloc.isascii() or parts.path.startswith("//"):
            raise FetchProblem("blocked")
        host = _domain(authority.removesuffix(":443"))
        # Validate the entire list, including entries after a valid match.
        allowed = [_domain(site) for site in sites]
        if allowed and not any(host == name or host.endswith("." + name) for name in allowed):
            raise FetchProblem("blocked")
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = quote(parts.query, safe="?/%:@!$&'()*+,;=-._~")
        canonical = urlunsplit(("https", host, path, query, ""))
        if len(canonical) > 4096:
            raise FetchProblem("blocked")
        return canonical
    except (ValueError, UnicodeError):
        raise FetchProblem("blocked") from None


def _destinations(host):
    # Resolve the absolute hostname once, before making any connection. Reject
    # the whole answer if it includes even one non-public address.
    found = []
    for family, _, _, _, addr in socket.getaddrinfo(
            host + ".", 443, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP):
        if family not in (socket.AF_INET, socket.AF_INET6) or "%" in addr[0]:
            raise FetchProblem("blocked")
        ip = ipaddress.ip_address(addr[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                or ip.is_link_local or ip.is_unspecified or any(ip in net for net in _SPECIAL)
                or (family == socket.AF_INET) != (ip.version == 4)
                or (ip.version == 6 and (ip not in _V6_UNICAST or addr[3] != 0))):
            raise FetchProblem("blocked")
        pair = (family, str(ip))
        if pair not in found:
            found.append(pair)
    if not found:
        raise FetchProblem("unavailable")
    return found


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchProblem("timeout")
    return min(left, 8.0)


class _PinnedHTTPS(http.client.HTTPConnection):
    default_port = 443

    def __init__(self, host, deadline):
        super().__init__(host, timeout=_remaining(deadline))
        self.deadline = deadline

    def connect(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        failure = "unavailable"
        for family, address in _destinations(self.host):
            # socket.connect sees only a canonical numeric IP. The original
            # name is still used for TLS verification, SNI and the Host header.
            raw = socket.socket(family, socket.SOCK_STREAM)
            try:
                raw.settimeout(min(3.0, _remaining(self.deadline)))
                raw.connect((address, 443))
                raw.settimeout(_remaining(self.deadline))
                self.sock = context.wrap_socket(raw, server_hostname=self.host)
                return
            except ssl.SSLCertVerificationError:
                raise FetchProblem("blocked") from None
            except TimeoutError:
                failure = "timeout"
            except OSError:
                continue
            finally:
                raw.close()
        raise FetchProblem(failure)


def _read(response, limit):
    encodings = response.headers.get_all("Content-Encoding", [])
    lengths = response.headers.get_all("Content-Length", [])
    transfer = response.headers.get_all("Transfer-Encoding", [])
    if encodings and [x.strip().lower() for x in encodings] != ["identity"]:
        raise FetchProblem("unsupported")
    if transfer and ([x.strip().lower() for x in transfer] != ["chunked"] or lengths):
        raise FetchProblem("unsupported")
    if lengths:
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,19}", lengths[0].strip()):
            raise FetchProblem("unsupported")
        if int(lengths[0]) > limit:
            raise FetchProblem("too_large")
    raw = response.read(limit + 1)
    if len(raw) > limit:
        raise FetchProblem("too_large")
    if lengths and len(raw) != int(lengths[0]):
        raise FetchProblem("unavailable")
    return raw


def _exchange(url, deadline, provider=False, payload=None):
    parts = urlsplit(url)
    conn = _PinnedHTTPS(parts.netloc, deadline)
    headers = {
        "Accept-Encoding": "identity",
        "Connection": "close",
        "User-Agent": "QwenResearchReader/1.0 (interactive public research)",
        "Accept": "application/json, text/event-stream" if provider else
                  "text/html, application/xhtml+xml, application/pdf",
    }
    try:
        body = None
        if payload is not None:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            if len(body) > 8192:
                raise FetchProblem("too_large")
            headers["Content-Type"] = "application/json"
        target = parts.path + ("?" + parts.query if parts.query else "")
        conn.request("GET" if body is None else "POST", target, body=body, headers=headers)
        conn.sock.settimeout(_remaining(deadline))
        with conn.getresponse() as response:
            status = response.status
            mime = response.headers.get_content_type()
            if status in _REDIRECTS:
                locs = response.headers.get_all("Location", [])
                if provider or len(locs) != 1 or _unsafe(locs[0]) or locs[0].startswith("///"):
                    raise FetchProblem("blocked")
                return status, mime, b"", urljoin(url, locs[0])
            if status != 200:
                return status, mime, b"", None
            if provider:
                limit = PROVIDER_LIMIT
            elif mime in _HTML:
                limit = HTML_LIMIT
            elif mime in _PDF:
                limit = PDF_LIMIT
            else:
                raise FetchProblem("unsupported")
            data = _read(response, limit)
            _remaining(deadline)
            return status, mime, data, None
    except TimeoutError:
        raise FetchProblem("timeout") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise FetchProblem("unavailable") from None
    finally:
        conn.close()


def get_document(url: str, sites: list[str]) -> tuple[str, str, bytes]:
    """Bounded GET of an approved result. Each hop must remain within scope."""
    deadline = time.monotonic() + 15
    visited = set()
    for _ in range(MAX_REDIRECTS + 1):
        url = validate_url(url, sites)
        if url in visited:
            raise FetchProblem("blocked")
        visited.add(url)
        status, mime, data, target = _exchange(url, deadline)
        if target:
            url = target
            continue
        if status in (401, 402, 403, 451):
            raise FetchProblem("paywall" if status == 402 else "blocked")
        if status != 200:
            raise FetchProblem("unavailable")
        if mime in _PDF:
            if not data.startswith(b"%PDF-"):
                raise FetchProblem("unsupported")
            return url, "pdf", data
        if not data or b"\0" in data[:1024]:
            raise FetchProblem("unsupported")
        return url, "html", data
    raise FetchProblem("blocked")


def provider_fetch(url: str, payload: dict | None = None) -> tuple[int, str, bytes]:
    """Only search APIs accept requests here, with no redirects."""
    url = validate_url(url, [])
    parts = urlsplit(url)
    if parts.netloc == "mcp.exa.ai":
        if (parts.path != "/mcp" or parts.query not in ("", "tools=web_search_advanced_exa")
                or not isinstance(payload, dict) or payload.get("method") != "tools/call"
                or not isinstance(payload.get("params"), dict)
                or payload["params"].get("name") not in {"web_search_exa", "web_search_advanced_exa"}):
            raise FetchProblem("blocked")
    elif parts.netloc in ("api.crossref.org", "api.openalex.org"):
        if payload is not None or not (parts.path == "/works" or parts.path.startswith("/works/")):
            raise FetchProblem("blocked")
    else:
        raise FetchProblem("blocked")
    status, mime, data, _ = _exchange(url, time.monotonic() + 12, provider=True, payload=payload)
    return status, mime, data
