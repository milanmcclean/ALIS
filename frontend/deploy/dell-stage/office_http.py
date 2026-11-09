#!/usr/bin/env python3
"""Office-front static + API proxy for isolated HTTPS tests and as a Caddy stand-in.

Serves the hashed SPA from dist/, proxies /api to the loopback BFF, optional TLS.
Not a public internet server. Bind loopback in tests. Production prefers Caddy.
"""
from __future__ import annotations

import argparse
import ssl
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

SECURITY = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
    "Cache-Control": "no-store",
}
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade"}


def make_handler(dist: Path, api: str, hsts: bool):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(dist), **kwargs)

        def log_message(self, fmt, *args):
            return

        def end_headers(self):
            for key, value in SECURITY.items():
                self.send_header(key, value)
            if hsts:
                self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            super().end_headers()

        def do_GET(self):  # noqa: N802
            if self.path.startswith("/api"):
                self._proxy()
                return
            if self.path == "/" or not Path(self.translate_path(self.path)).is_file():
                self.path = "/index.html"
            return SimpleHTTPRequestHandler.do_GET(self)

        def do_HEAD(self):  # noqa: N802
            if self.path.startswith("/api"):
                self._proxy()
                return
            return SimpleHTTPRequestHandler.do_HEAD(self)

        def do_POST(self):  # noqa: N802
            self._proxy()

        def do_PUT(self):  # noqa: N802
            self._proxy()

        def do_DELETE(self):  # noqa: N802
            self._proxy()

        def do_PATCH(self):  # noqa: N802
            self._proxy()

        def _proxy(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP and k.lower() != "host"}
            headers["Host"] = "127.0.0.1"
            req = Request(api.rstrip("/") + self.path, data=body, method=self.command, headers=headers)
            try:
                with urlopen(req, timeout=120) as resp:  # noqa: S310 — loopback BFF only
                    payload = resp.read()
                    self.send_response(resp.status)
                    for key, value in resp.headers.items():
                        if key.lower() not in HOP:
                            self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(payload)
            except HTTPError as err:
                payload = err.read()
                self.send_response(err.code)
                self.end_headers()
                self.wfile.write(payload)
            except URLError:
                self.send_error(502, "The compute node is unavailable.")

    return Handler


def serve(dist: Path, api: str, host: str, port: int, cert: Path | None, key: Path | None) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(dist, api, hsts=bool(cert)))
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert), str(key))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dist", required=True)
    p.add_argument("--api", default="http://127.0.0.1:8250")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--cert")
    p.add_argument("--key")
    args = p.parse_args()
    httpd = serve(Path(args.dist), args.api, args.host, args.port, Path(args.cert) if args.cert else None, Path(args.key) if args.key else None)
    print(f"READY {args.host}:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    main()
