"""Origin gate tests, including redirect and CONNECT boundary enforcement."""

import io
from types import SimpleNamespace

import pytest
import requests

from modules.tools import crawl_proxy


@pytest.fixture
def handler(monkeypatch, request):
    captured = []

    class Server:
        server_port = 1234

        def __init__(self, address, handler):
            captured.append(handler)

        def serve_forever(self):
            pass

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(crawl_proxy, "ThreadingHTTPServer", Server)
    with crawl_proxy.origin_proxy("https://site.test", getattr(request, "param", None)) as proxy:
        assert proxy == "http://127.0.0.1:1234"
    instance = object.__new__(captured[0])
    instance.headers = {"Cookie": "session=secret", "Proxy-Authorization": "hidden"}
    instance.wfile = io.BytesIO()
    instance.events = []
    instance.send_error = lambda status: instance.events.append(status)
    instance.send_response = lambda status: instance.events.append(status)
    instance.send_header = lambda key, value: instance.events.append((key, value))
    instance.end_headers = lambda: None
    return instance


def test_rejects_unsupported_upstream():
    with pytest.raises(ValueError):
        with crawl_proxy.origin_proxy("https://site.test", "socks5://localhost:1080"):
            pytest.fail("Unsupported upstream accepted")


@pytest.mark.parametrize("path", ["https://other.test", "http://site.test", "https://site.test:444/"])
def test_http_origin_rejected(handler, path):
    handler.path = path
    handler.do_GET()
    assert handler.events == [403]


@pytest.mark.parametrize("path", ["other.test:443", "site.test:444"])
def test_connect_origin_rejected(handler, path):
    handler.path = path
    handler.do_CONNECT()
    assert handler.events == [403]


def test_http_forwarding_retains_redirect_without_following(handler, monkeypatch):
    handler.path = "https://site.test/profile"
    calls = []

    def get(self, url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(status_code=302, content=b"redirect", headers={
            "Location": "https://other.test", "Content-Encoding": "gzip", "Content-Length": "99"})

    monkeypatch.setattr(requests.Session, "get", get)
    handler.do_GET()
    assert calls[0][1]["allow_redirects"] is False
    assert calls[0][1]["headers"] == {"Cookie": "session=secret"}
    assert handler.events == [302, ("Location", "https://other.test"), ("Content-Length", "8")]
    assert handler.wfile.getvalue() == b"redirect"
    handler.log_message("suppressed")


def test_http_failure(handler, monkeypatch):
    handler.path = "https://site.test/"

    def fail(*args, **kwargs):
        raise requests.ConnectionError()

    monkeypatch.setattr(requests.Session, "get", fail)
    handler.do_GET()
    assert handler.events == [502]


@pytest.mark.parametrize("data,ready", [(b"hello", True), (b"", True), (b"", False)])
def test_connect_tunnel(handler, monkeypatch, data, ready):
    class Peer:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def recv(self, size):
            return data

        def sendall(self, data):
            assert data == b"hello"

    remote = Peer()
    handler.connection = Peer()
    handler.path = "site.test:443"
    monkeypatch.setattr(crawl_proxy.socket, "create_connection", lambda *a, **k: remote)
    selections = iter([([remote] if ready else [], [], []), ([], [], [])])
    monkeypatch.setattr(crawl_proxy.select, "select", lambda *a: next(selections))
    handler.do_CONNECT()
    assert handler.events == [200]


def test_connect_failure(handler, monkeypatch):
    handler.path = "site.test:443"

    def fail(*args, **kwargs):
        raise OSError()

    monkeypatch.setattr(crawl_proxy.socket, "create_connection", fail)
    handler.do_CONNECT()
    assert handler.close_connection


@pytest.mark.parametrize("handler", ["http://proxy.test:8080"], indirect=True)
def test_upstream_connect(handler, monkeypatch):
    calls = []

    class Remote:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class Connection:
        sock = Remote()

        def __init__(self, host, port, timeout):
            calls.append((host, port, timeout))

        def set_tunnel(self, host, port):
            calls.append((host, port))

        def connect(self):
            calls.append("connected")

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(crawl_proxy.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(crawl_proxy.select, "select", lambda *args: ([], [], []))
    handler.path = "site.test:443"
    handler.connection = object()
    handler.do_CONNECT()
    assert calls == [("proxy.test", 8080, 10), ("site.test", 443), "connected", "closed"]
    assert handler.events == [200]


@pytest.mark.parametrize("proxy", ["http://user:pass@proxy.test", "https://proxy.test"])
def test_rejects_incompatible_upstream(proxy):
    with pytest.raises(ValueError):
        with crawl_proxy.origin_proxy("https://site.test", proxy):
            pytest.fail("Incompatible proxy accepted")
