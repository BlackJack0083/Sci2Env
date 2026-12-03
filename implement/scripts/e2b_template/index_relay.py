"""Plain-HTTP relay to a package index server, for the containers on this machine's Docker bridge.

usage: index_relay.py <https://index.example> <listen address> <port>

The server is reached from here with normal certificate verification: this machine trusts the site's
own certificate authority, the images being built do not have it. GET and HEAD only. Paths are passed
on unchanged (an index at https://index.example/repository/pypi/simple is at
http://<listen address>:<port>/repository/pypi/simple), and where a page names the server, it names
this relay instead."""

import http.server
import shutil
import sys
import urllib.error
import urllib.request

UPSTREAM = sys.argv[1].rstrip("/")


class Relay(http.server.BaseHTTPRequestHandler):
    def _answer(self, body: bool) -> None:
        ask = urllib.request.Request(UPSTREAM + self.path, method=self.command, headers={
            "User-Agent": self.headers.get("User-Agent", "index-relay"), "Accept": self.headers.get("Accept", "*/*")})
        try:
            with urllib.request.urlopen(ask, timeout=120) as reply:
                kind = reply.headers.get("Content-Type", "")
                page = None
                if "html" in kind or "json" in kind:  # an index page: its links to the index become links to here
                    page = reply.read().replace(UPSTREAM.encode(), b"http://" + self.headers.get("Host", "").encode())
                self.send_response(reply.status)
                for name in ("Content-Type", "ETag", "Last-Modified"):
                    if reply.headers.get(name):
                        self.send_header(name, reply.headers[name])
                length = str(len(page)) if page is not None else reply.headers.get("Content-Length")
                if length:
                    self.send_header("Content-Length", length)
                self.end_headers()
                if body and page is not None:
                    self.wfile.write(page)
                elif body:
                    shutil.copyfileobj(reply, self.wfile)
        except urllib.error.HTTPError as exc:
            self.send_error(exc.code)
        except OSError as exc:
            self.send_error(502, str(exc)[:120])

    def do_GET(self) -> None:  # noqa: N802
        self._answer(True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._answer(False)

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer((sys.argv[2], int(sys.argv[3])), Relay).serve_forever()
