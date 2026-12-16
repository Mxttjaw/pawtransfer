"""Open the interface in a normal browser, for screenshots and design checks.

usage: PAWTRANSFER_DEMO=<simulated iPhone> python tools/devserver.py [port]
then open http://127.0.0.1:<port>/index.html?dev=1
The window's calls go to /api/<name>, its events come from /events.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pawtransfer.app import Api, Core, web_dir  # noqa: E402
from pawtransfer.server import MediaServer  # noqa: E402

log: list = []
cond = threading.Condition()


def push(n, d):
    with cond:
        log.append((n, d))
        cond.notify_all()


core = Core(push)
api = Api(core, MediaServer(core), [None])
api.choose_folder = lambda start="": None
api.pick_images = lambda: []
core.start()


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(web_dir()), **k)

    def log_message(self, *a):
        pass

    def _json(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/events"):
            after = int(self.path.partition("after=")[2] or len(log))
            with cond:
                cond.wait_for(lambda: len(log) > after, timeout=20)
                return self._json({"next": len(log), "events": log[after:]})
        return super().do_GET()

    def do_POST(self):
        name = self.path.rsplit("/", 1)[-1]
        args = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"[]")
        fn = getattr(api, name, None)
        if name.startswith("_") or not callable(fn):
            self.send_error(404)
            return
        self._json(fn(*args))


port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
print(f"http://127.0.0.1:{port}/index.html?dev=1", flush=True)
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
