"""A tiny threaded HTTP server for serving the fixture site during tests.

It serves static files from ``site/`` and deliberately returns 404 for a couple
of seeded paths so the agent has real network/link failures to detect.
"""
from __future__ import annotations

import contextlib
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

SITE_DIR = os.path.join(os.path.dirname(__file__), "site")

# Paths that intentionally 404 (broken link + missing asset).
_NOT_FOUND = {"/missing", "/does-not-exist.js"}


class FixtureHandler(SimpleHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] in _NOT_FOUND:
            self.send_error(404, "Not Found (seeded)")
            return
        super().do_GET()

    def log_message(self, *args):  # silence test noise
        pass


@contextlib.contextmanager
def serve(directory: str = SITE_DIR) -> Iterator[str]:
    handler = partial(FixtureHandler, directory=directory)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
