"""Offline request boundaries. Exercise real urllib3 pools, connections and stream decoding."""

from gzip import compress
from io import BytesIO
import socket

import pytest
import urllib3

from src.intelligence import http


URL = "https://feeds.example.org:8443/news?id=1#ignored"


def response(body=b"ok", status=200, **headers):
    return urllib3.HTTPResponse(body=BytesIO(body), status=status, headers=headers, preload_content=False)


@pytest.fixture
def wire(monkeypatch):
    calls, replies = [], []
    dns = {"feeds.example.org": ["93.184.216.34"], "cdn.example.org": ["93.184.216.35"]}

    def resolve(host, *args, **kwargs):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
                for ip in dns[host]]

    def request(pool, conn, method, url, *args, **kwargs):
        assert method == "GET" and not kwargs["preload_content"]
        calls.append((conn, url, kwargs["headers"]))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(urllib3.HTTPConnectionPool, "_make_request", request)
    return dns, calls, replies


def test_public_ip_pinned_without_proxy_and_original_authority_used_for_tls(wire, monkeypatch):
    _, calls, replies = wire
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy.example.org")
    replies.append(response())
    assert http.fetch_bytes(URL, headers={"host": "wrong.example.org", "ACCEPT-ENCODING": "gzip"}) == b"ok"
    (conn, path, headers), = calls
    assert (conn.host, conn.port, conn.proxy) == ("93.184.216.34", 8443, None)
    assert conn.server_hostname == conn.assert_hostname == "feeds.example.org"
    assert conn.cert_reqs == "CERT_REQUIRED" and headers["Host"] == "feeds.example.org:8443"
    assert "host" not in headers and "ACCEPT-ENCODING" not in headers
    assert headers["Accept-Encoding"] == "identity" and path == "/news?id=1"


@pytest.mark.parametrize("blocked", ["127.0.0.1", "10.0.0.2", "100.64.0.1", "169.254.1.1", "::1", "fe80::1"])
def test_revalidate_mixed_dns_answers_before_redirect(wire, blocked):
    dns, calls, replies = wire
    dns["cdn.example.org"].append(blocked)
    redirect = response(status=302, Location="//cdn.example.org/latest")
    replies.append(redirect)
    with pytest.raises(http.FeedError, match="private"):
        http.fetch_bytes(URL)
    assert len(calls) == 1 and redirect.closed


@pytest.mark.parametrize("origin,dest", [
    (URL, "https://cdn.example.org/atom"),
    (URL, "https://feeds.example.org/atom"),
    ("http://feeds.example.org/news", "https://feeds.example.org/atom"),
])
def test_only_same_origin_redirects_retain_custom_headers(wire, origin, dest):
    _, calls, replies = wire
    replies.extend((response(status=301, Location="/next"), response(status=307, Location=dest), response()))
    assert http.fetch_bytes(origin, headers={"Authorization": "private", "Cookie": "private"}) == b"ok"
    assert calls[1][2]["Authorization"] == "private" and calls[1][1] == "/next"
    assert not {"Authorization", "Cookie"}.intersection(calls[2][2]) and calls[2][1] == "/atom"


@pytest.mark.parametrize("target,limit", [("http://feeds.example.org/plain", 5), ("/again", 0)])
def test_no_downgrade_or_redirect_over_budget(wire, target, limit):
    _, calls, replies = wire
    replies.append(response(status=308, Location=target))
    with pytest.raises(http.FeedError, match="redirect"):
        http.fetch_bytes(URL, redirects=limit)
    assert len(calls) == 1


def test_reject_credentials_before_dns_without_disclosing_them(wire):
    _, calls, _ = wire
    with pytest.raises(http.FeedError, match="credentials") as exc:
        http.fetch_bytes("https://user:private@unknown.example.org/article")
    assert not calls and "private" not in str(exc.value)


def test_limits_apply_to_decoded_body_and_elapsed_time(wire, monkeypatch):
    _, _, replies = wire
    replies.extend([response(compress(b"x" * 8193), **{"Content-Encoding": "gzip"}), response()])
    with pytest.raises(http.FeedError, match="too large"):
        http.fetch_bytes(URL, max_bytes=8192)
    monkeypatch.setattr(http, "monotonic", iter([0, 1, 4]).__next__)
    with pytest.raises(http.FeedError, match="timed out"):
        http.fetch_bytes(URL, timeout=3)


@pytest.mark.parametrize("reply", [OSError("private"), response(b"private", 429)])
def test_no_automatic_retry_or_private_error_details(wire, reply):
    _, calls, replies = wire
    replies.append(reply)
    with pytest.raises(http.FeedError) as exc:
        http.fetch_bytes("https://feeds.example.org/?token=private")
    assert len(calls) == 1
    assert "private" not in str(exc.value) and "token=" not in str(exc.value)
