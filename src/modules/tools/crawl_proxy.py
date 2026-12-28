"""Origin gate for crawlers whose redirect handling cannot enforce credential scope."""

import http.client
import select
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import requests


def _origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


@contextmanager
def origin_proxy(target: str, upstream: str | None):
    """Permit only the credential origin, including CONNECT and redirected requests.

    TLS tunnels cannot enforce path boundaries, so callers must require origin-wide credentials.
    """
    allowed = _origin(target)
    if upstream:
        parsed_proxy = urlsplit(upstream)
        if parsed_proxy.scheme != "http" or parsed_proxy.username or parsed_proxy.password:
            raise ValueError("Crawler origin gate requires an unauthenticated HTTP upstream proxy")

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args):
            pass

        def do_CONNECT(self):
            if _origin(f"https://{self.path}") != allowed:
                self.send_error(403)
                return
            connection = None
            try:
                if upstream:
                    parsed = urlsplit(upstream)
                    connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=10)
                    connection.set_tunnel(allowed[1], allowed[2])
                    connection.connect()
                    remote = connection.sock
                else:
                    remote = socket.create_connection((allowed[1], allowed[2]), timeout=10)
                with remote:
                    self.send_response(200)
                    self.end_headers()
                    peers = [self.connection, remote]
                    while True:
                        ready, _, _ = select.select(peers, [], [], 10)
                        if not ready:
                            return
                        for source in ready:
                            data = source.recv(65536)
                            if not data:
                                return
                            peers[1 - peers.index(source)].sendall(data)
            except OSError:
                self.close_connection = True
            finally:
                if connection:
                    connection.close()

        def do_GET(self):
            if _origin(self.path) != allowed:
                self.send_error(403)
                return
            try:
                with requests.Session() as session:
                    session.trust_env = False
                    response = session.get(
                        self.path, headers={k: v for k, v in self.headers.items()
                                            if k.lower() not in {"proxy-authorization", "proxy-connection", "host"}},
                        proxies={"http": upstream} if upstream else {}, allow_redirects=False, timeout=10,
                    )
                self.send_response(response.status_code)
                for key, value in response.headers.items():
                    if key.lower() not in {"transfer-encoding", "content-encoding", "content-length", "connection"}:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(response.content)))
                self.end_headers()
                self.wfile.write(response.content)
            except requests.RequestException:
                self.send_error(502)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
