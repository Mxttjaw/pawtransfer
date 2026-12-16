"""A tiny HTTP server on 127.0.0.1 for the window: thumbnails, previews, videos.

Videos are streamed straight from the iPhone with Range requests, so the
preview starts at once and nothing is copied. Every URL carries a random
token, so other programs on the PC cannot read through it.
"""
from __future__ import annotations

import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TYPES = {"mov": "video/mp4", "mp4": "video/mp4", "m4v": "video/mp4", "jpg": "image/jpeg", "jpeg": "image/jpeg",
         "png": "image/png", "gif": "image/gif", "webp": "image/webp"}


class MediaServer:
    def __init__(self, core):
        self.core = core
        self.token = secrets.token_urlsafe(16)
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                server.handle(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, name="media-server", daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.token}"

    def handle(self, h: BaseHTTPRequestHandler):
        m = re.fullmatch(rf"/{re.escape(self.token)}/(thumb|preview|media)/([0-9a-f]+)(\?.*)?", h.path)
        if not m:
            h.send_error(404)
            return
        what, iid = m.group(1), m.group(2)
        src, udid, it = self.core.lookup(iid)
        if it is None:
            h.send_error(404)
            return
        try:
            if what == "thumb":
                data = self.core.thumbs.get(src, udid, it)
                if not data:
                    h.send_response(204)
                    h.end_headers()
                    return
                self._bytes(h, data, "image/jpeg")
            elif what == "preview" and (p := self.core.thumbs.preview(src, udid, it)):
                self._bytes(h, *p)
            else:
                self._stream(h, src, it)
        except (ConnectionError, OSError):
            try:
                h.send_error(503)
            except OSError:
                pass

    def _bytes(self, h, data: bytes, ctype: str):
        h.send_response(200)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", "max-age=3600")
        h.send_header("Access-Control-Allow-Origin", "*")
        h.end_headers()
        h.wfile.write(data)

    def _stream(self, h, src, it):
        e = it.main
        size = e.size
        ctype = TYPES.get(e.name.rsplit(".", 1)[-1].lower(), "application/octet-stream")
        start, end = 0, size - 1
        rng = re.match(r"bytes=(\d*)-(\d*)", h.headers.get("Range", ""))
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                start = int(rng.group(1))
                end = int(rng.group(2)) if rng.group(2) else size - 1
            else:
                start = max(0, size - int(rng.group(2)))
            end = min(end, size - 1)
            end = min(end, start + 8 * 1024 * 1024 - 1)    # answer in pieces of 8 MB
            h.send_response(206)
            h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            h.send_response(200)
        h.send_header("Content-Type", ctype)
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("Access-Control-Allow-Origin", "*")
        h.send_header("Content-Length", str(end - start + 1))
        h.end_headers()
        with src.open_file(e.rel, size) as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                block = f.read(min(1 << 20, left))
                if not block:
                    break
                h.wfile.write(block)
                left -= len(block)

    def close(self):
        self.httpd.shutdown()
