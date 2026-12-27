"""Bounded, direct feed requests. Resolve and validate each hop before connecting."""

from __future__ import annotations

from ipaddress import ip_address
import socket
from time import monotonic
from urllib.parse import urljoin, urlsplit

import urllib3

DEFAULT_FEED_TIMEOUT_SECONDS = 8


class FeedError(ValueError):
    """Safe to report without revealing query parameters, headers or response bodies."""


def public_address(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii")
        if parts.scheme not in ("http", "https") or not host or "\\" in parts.netloc or "%" in host:
            raise FeedError("source url must be an absolute http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise FeedError("source url must not contain credentials")
        if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            raise FeedError("source url host is not allowed")
        if parts.port == 0:
            raise FeedError("invalid source port")
        try:
            ips = [ip_address(host)]
        except ValueError:
            ips = [ip_address(row[4][0]) for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]
        if not ips:
            raise FeedError("source url host DNS resolution failed")
        if any(not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
               or ip.is_private or getattr(ip, "ipv4_mapped", None) for ip in ips):
            raise FeedError("source url must not target private or local network addresses")
        return str(min(ips, key=lambda ip: ip.version))
    except FeedError:
        raise
    except (ValueError, OSError, UnicodeError):
        raise FeedError("invalid source URL or DNS failure") from None


def _get(url: str, *, address: str, timeout: float, headers: dict):
    """Pin the connection to a checked IP, keeping the original Host, SNI and certificate name."""
    parts = urlsplit(url)
    host = parts.hostname.encode("idna").decode("ascii")
    authority = f"[{host}]" if ":" in host else host
    if parts.port:
        authority += f":{parts.port}"
    if parts.scheme == "https":
        pool = urllib3.HTTPSConnectionPool(address, port=parts.port, server_hostname=host,
                                           assert_hostname=host, cert_reqs="CERT_REQUIRED")
    else:
        pool = urllib3.HTTPConnectionPool(address, port=parts.port)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return pool.urlopen("GET", path, headers={**headers, "Host": authority, "Accept-Encoding": "identity"},
                        timeout=timeout, retries=False, redirect=False, preload_content=False)


def fetch_bytes(url: str, *, timeout: float = DEFAULT_FEED_TIMEOUT_SECONDS, headers: dict | None = None,
                max_bytes: int = 2 * 1024 * 1024, redirects: int = 5) -> bytes:
    """No automatic retries, netrc, environment proxies or cross-origin header forwarding."""
    default = {"User-Agent": "daily-stock-analysis-intel/1.0", "Accept": "*/*", "Connection": "close"}
    request_headers = {**default, **{k: v for k, v in (headers or {}).items()
                                     if k.lower() not in {"host", "accept-encoding"}}}
    end = monotonic() + timeout
    try:
        for hop in range(redirects + 1):
            address = public_address(url)
            remaining = end - monotonic()
            if remaining <= 0:
                raise FeedError("feed timed out")
            response = _get(url, address=address, timeout=remaining, headers=request_headers)
            try:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location or hop == redirects:
                        raise FeedError("feed redirect missing or not permitted")
                    dest = urljoin(url, location)
                    if urlsplit(url).scheme == "https" and urlsplit(dest).scheme != "https":
                        raise FeedError("insecure redirect")
                    if urlsplit(url)[:2] != urlsplit(dest)[:2]:
                        request_headers = default
                    url = dest
                    continue
                if not 200 <= response.status < 300:
                    raise FeedError(f"HTTP {response.status}")
                content = bytearray()
                for chunk in response.stream(8192, decode_content=True):
                    if monotonic() > end:
                        raise FeedError("feed timed out")
                    if len(content) + len(chunk) > max_bytes:
                        raise FeedError("feed response is too large")
                    content.extend(chunk)
                return bytes(content)
            finally:
                response.close()
    except FeedError:
        raise
    except (OSError, ValueError, urllib3.exceptions.HTTPError):
        raise FeedError("upstream request failed") from None
    raise FeedError("invalid redirect limit")
