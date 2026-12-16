"""A request with photos, from the app to Telegram, through a fake GitHub inbox."""
import importlib.util
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image

from pawtransfer import feedback


def load_relay():
    spec = importlib.util.spec_from_file_location("relay", Path(__file__).parents[1] / "tools" / "relay" / "relay.py")
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)
    return relay


class Inbox(BaseHTTPRequestHandler):
    """Just enough of the GitHub issues API."""
    issues: dict = {}
    comments: dict = {}
    next_id = [1]

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):
        parts = self.path.split("/")
        b = self._body()
        if self.path.endswith("/issues"):
            n = len(self.issues) + 1
            self.issues[n] = {"number": n, "body": b["body"], "state": "open", "created_at": "2026-12-16T12:00:00Z"}
            return self._json(self.issues[n], 201)
        n = int(parts[-2])
        cid = self.next_id[0]
        self.next_id[0] += 1
        self.comments.setdefault(n, []).append({"id": cid, "body": b["body"]})
        self._json({"id": cid}, 201)

    def do_PATCH(self):
        n = int(self.path.split("/")[-1])
        self.issues[n].update(self._body())
        self._json(self.issues[n])

    def do_GET(self):
        if "/comments" in self.path:
            n = int(self.path.split("/issues/")[1].split("/")[0])
            page = int(self.path.split("page=")[-1]) if "page=" in self.path else 1
            return self._json(self.comments.get(n, [])[(page - 1) * 100: page * 100])
        self._json([i for i in self.issues.values() if i["state"] == "open"])

    def do_DELETE(self):
        cid = int(self.path.split("/")[-1])
        for lst in self.comments.values():
            lst[:] = [c for c in lst if c["id"] != cid]
        self.send_response(204)
        self.end_headers()


def photo(color, size=(2400, 1800)) -> bytes:
    import os
    im = Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3))   # noise: does not compress
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def test_request_with_photos_reaches_telegram(tmp_path, monkeypatch):
    Inbox.issues, Inbox.comments = {}, {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{srv.server_address[1]}"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    monkeypatch.setattr(feedback, "config", lambda: ("me/inbox", "tok", pem))
    monkeypatch.setattr(feedback, "API", api)

    pics = []
    for i, c in enumerate([(200, 80, 120), (40, 90, 200)]):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(feedback.prepare_image(photo(c)))
        assert max(Image.open(p).size) == feedback.IMAGE_SIDE
        pics.append(p)
    feedback.send({"id": 3, "kind": "bug", "text": "Guarda qui", "at": 1797420941},
                  {"version": "1.0.4", "device": "iPhone15,4 · iOS 27.2.1", "sender": "Sara Rossi", "pc": "SARA-PC"},
                  None, pics)
    issue = Inbox.issues[1]
    assert issue["body"].startswith("parts ")                       # too big for one issue: in pieces
    assert len(Inbox.comments[1]) == int(issue["body"].split()[1]) >= 2

    relay = load_relay()
    relay.GH, relay.HOME = api, tmp_path
    relay.CFG.update({"inbox": "me/inbox", "token": "tok"})
    sent = []
    monkeypatch.setattr(relay, "_call", lambda method, fields, files=None: sent.append((method, fields, files)))
    monkeypatch.setattr(relay, "card", lambda p: b"png")
    assert relay.poll_once(key, {"sent_at": []}) == 1
    methods = [m for m, _, _ in sent]
    assert methods == ["sendPhoto", "sendMediaGroup"]
    cap = sent[0][1]["caption"]
    assert "Sara Rossi" in cap and "SARA-PC" in cap and "iPhone 15 · iOS 27.2.1" in cap and "Guarda qui" in cap
    album = sent[1][2]
    assert [f[1] for f in album.values()] == [p.read_bytes() for p in pics]   # the photos, byte for byte
    assert Inbox.issues[1]["state"] == "closed" and not Inbox.comments[1]    # closed, pieces deleted
    kept = json.loads(next((tmp_path / "requests").glob("*.json")).read_text(encoding="utf-8"))
    assert kept["sender"] == "Sara Rossi" and "images" not in kept
    assert len(list((tmp_path / "requests").glob("*-foto*.jpg"))) == 2
    srv.shutdown()


def test_pending_request_waits_for_its_pieces(tmp_path, monkeypatch):
    Inbox.issues, Inbox.comments = {}, {}
    Inbox.issues[1] = {"number": 1, "body": "pending", "state": "open", "created_at": "2099-01-01T00:00:00Z"}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    relay = load_relay()
    relay.GH, relay.HOME = f"http://127.0.0.1:{srv.server_address[1]}", tmp_path
    relay.CFG.update({"inbox": "me/inbox", "token": "tok"})
    monkeypatch.setattr(relay, "_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("sent too early")))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert relay.poll_once(key, {"sent_at": []}) == 0
    assert Inbox.issues[1]["state"] == "open"
    srv.shutdown()
