import hashlib
import json
import os
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from pawtransfer import demo, feedback, media, store, transfer, updater
from pawtransfer.library import read as read_library
from pawtransfer.thumbs import Thumbs


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(phone):
    src = demo.open_source(demo.UDID)
    lib = read_library(src, phone.parent / "libtmp")
    items, cloud = media.build(src.scan(), lib)
    return src, lib, items, cloud


# ------------------------------------------------------------------ the gallery

def test_items_group_live_photos_edits_and_hide_deleted(phone):
    src, lib, items, cloud = load(phone)
    by_name = {i.main.name: i for i in items}
    live = by_name["IMG_0002.HEIC"]
    assert live.kind == "photo" and live.live and live.live.name == "IMG_0002.MOV"
    assert by_name["IMG_0004.MOV"].kind == "video" and by_name["IMG_0004.MOV"].live is None
    edited = by_name["IMG_0006.HEIC"]
    assert edited.edit.name == "IMG_E0006.HEIC" and [e.name for e in edited.extras] == ["IMG_0006.AAE"]
    assert "IMG_0010.HEIC" not in by_name            # in "Recently Deleted"
    assert cloud == 1                                # IMG_9999 is only in iCloud
    assert lib.albums == ["Venezia"]
    assert all(i.dated for i in items)
    assert [i.date for i in items] == sorted((i.date for i in items), reverse=True)


def test_items_without_library_get_dates_from_the_files(phone):
    import shutil
    shutil.rmtree(phone / "PhotoData")
    src = demo.open_source(demo.UDID)
    items, cloud = media.build(src.scan(), None)
    for e in (phone / "DCIM" / "100APPLE").iterdir():
        os.utime(e, (0, 0))          # file dates useless: only EXIF / movie header is left
    items, _ = media.build(src.scan(), None)
    assert media.add_meta(items, src) == len(items)
    assert all(time.localtime(i.date).tm_year == 2026 for i in items)


# ------------------------------------------------------------------ transfer

def run(phone, items, tmp, **kw):
    st = store.Store(tmp / "db.sqlite")
    eng = transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st,
                          present=lambda: demo.UDID in demo.list_devices())
    opts = transfer.Options(dest=str(tmp / "out"), **kw)
    return eng.run(items, opts), st, Path(opts.dest)


def test_copies_are_byte_identical_and_named_like_the_original(phone, tmp_path):
    _, _, items, _ = load(phone)
    res, st, out = run(phone, items, tmp_path, folder="Venezia", layout="day")
    assert res.status == "done" and not res.failed
    copied = {p.name: p for p in out.rglob("*") if p.is_file()}
    assert not [n for n in copied if n.endswith(".part")]
    for it in items:
        for e in it.files():
            dst = copied[e.name]
            assert sha(dst) == sha(phone / "DCIM" / e.rel), e.name
            assert dst.parent.parent.name == "Venezia"
            assert dst.parent.name == time.strftime("%Y-%m-%d", time.localtime(it.date))
    assert res.copied == sum(len(i.files()) for i in items)
    assert "IMG_0006.AAE" not in copied                     # edit steps are not media


def test_source_is_never_modified(phone, tmp_path):
    before = {p: (sha(p), p.stat().st_mtime) for p in phone.rglob("*") if p.is_file()}
    _, _, items, _ = load(phone)
    run(phone, items, tmp_path)
    after = {p: (sha(p), p.stat().st_mtime) for p in phone.rglob("*") if p.is_file()}
    assert before == after


def test_second_run_skips_everything(phone, tmp_path):
    _, _, items, _ = load(phone)
    res1, st, out = run(phone, items, tmp_path)
    eng = transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st)
    res2 = eng.run(items, transfer.Options(dest=str(out)))
    assert res2.copied == 0 and res2.skipped == res1.copied


def test_existing_files_are_never_overwritten(phone, tmp_path):
    _, _, items, _ = load(phone)
    it = next(i for i in items if i.live)
    day = transfer.target_dir(transfer.Options(dest=str(tmp_path / "out")), it)
    day.mkdir(parents=True)
    (day / it.main.name).write_bytes(b"someone else's file")        # same name, other content
    res, _, _ = run(phone, [it], tmp_path)
    assert (day / it.main.name).read_bytes() == b"someone else's file"
    assert (day / transfer.with_suffix(it.main.name, 1)).exists()
    assert (day / transfer.with_suffix(it.live.name, 1)).exists()   # the pair keeps matching names


def test_same_bytes_already_there_is_a_duplicate(phone, tmp_path):
    _, _, items, _ = load(phone)
    it = items[0]
    day = transfer.target_dir(transfer.Options(dest=str(tmp_path / "out")), it)
    day.mkdir(parents=True)
    (day / it.main.name).write_bytes((phone / "DCIM" / it.main.rel).read_bytes())
    res, _, _ = run(phone, [it], tmp_path, live=False, edits=False)
    assert res.skipped == 1 and res.copied == 0
    assert not (day / transfer.with_suffix(it.main.name, 1)).exists()


def test_pulled_cable_interrupts_and_resume_finishes(phone, tmp_path):
    _, _, items, _ = load(phone)
    (phone / "cut-after").write_text("40000")      # the cable "goes" after ~40 KB
    real_present = demo.list_devices

    def unplug_on_failure():
        (phone / "unplugged").write_text("")
        return False

    st = store.Store(tmp_path / "db.sqlite")
    eng = transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st, present=unplug_on_failure)
    opts = transfer.Options(dest=str(tmp_path / "out"))
    res = eng.run(items, opts)
    assert res.status == "interrupted"
    out = Path(opts.dest)
    assert not list(out.rglob("*.part"))
    for p in out.rglob("*.*"):                                   # whatever is there is complete
        rel = next(e.rel for i in items for e in i.files() if e.name == p.name)
        assert sha(p) == sha(phone / "DCIM" / rel)
    # plug it back in and resume
    (phone / "unplugged").unlink()
    (phone / "cut-after").unlink()
    demo._Reader.budget = None
    eng2 = transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st, present=lambda: True)
    res2 = eng2.run(items, opts)
    assert res2.status == "done" and not res2.failed
    assert res.copied + res2.copied == sum(len(i.files()) for i in items)
    assert real_present() == [demo.UDID]


def test_cancel_stops_cleanly(phone, tmp_path):
    _, _, items, _ = load(phone)
    st = store.Store(tmp_path / "db.sqlite")
    eng = transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st)
    eng.progress = lambda p: eng.cancel.set() if p["files"] >= 3 else None
    res = eng.run(items, transfer.Options(dest=str(tmp_path / "out")))
    assert res.status == "cancelled"
    assert not list((tmp_path / "out").rglob("*.part"))


def test_not_enough_space_is_refused_before_copying(phone, tmp_path, monkeypatch):
    _, _, items, _ = load(phone)
    monkeypatch.setattr(transfer.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    with pytest.raises(transfer.NoSpace):
        run(phone, items, tmp_path)
    assert not [p for p in (tmp_path / "out").rglob("*") if p.is_file()]


def test_layout_options():
    it = media.Item("x", "100APPLE", "IMG_1", "video", None, date=time.mktime((2026, 12, 11, 10, 0, 0, 0, 0, -1)))
    o = transfer.Options(dest="D:/V", folder='Venezia: "estate"', layout="month", split=True)
    assert transfer.target_dir(o, it) == Path('D:/V/Venezia_ _estate_/2026-12/Video')
    assert transfer.target_dir(transfer.Options(dest="D:/V", layout="none"), it) == Path("D:/V")


# ------------------------------------------------------------------ previews

def test_thumbnails_ios_first_then_decode_and_none_for_video(phone, tmp_path):
    src, lib, items, _ = load(phone)
    th = Thumbs(tmp_path / "cache")
    with_ios = next(i for i in items if (phone / "PhotoData/Thumbnails/V2/DCIM/100APPLE" / i.main.name).exists())
    without = next(i for i in items if i.kind == "photo" and not
                   (phone / "PhotoData/Thumbnails/V2/DCIM/100APPLE" / i.main.name).exists())
    video = next(i for i in items if i.kind == "video")
    for it in (with_ios, without):
        data = th.get(src, demo.UDID, it)
        assert data[:2] == b"\xff\xd8"
    assert th.get(src, demo.UDID, video) is None
    th.save_frame(demo.UDID, video, b"\xff\xd8frame")
    assert th.get(src, demo.UDID, video) == b"\xff\xd8frame"
    big, ctype = th.preview(src, demo.UDID, without)
    assert ctype == "image/jpeg" and big[:2] == b"\xff\xd8"


def test_media_server_serves_ranges(phone, tmp_path):
    from pawtransfer.server import MediaServer
    src, lib, items, _ = load(phone)
    video = next(i for i in items if i.kind == "video")

    class C:
        thumbs = Thumbs(tmp_path / "c")

        def lookup(self, iid):
            return src, demo.UDID, {i.id: i for i in items}.get(iid)

    s = MediaServer(C())
    req = urllib.request.Request(f"{s.base}/media/{video.id}", headers={"Range": "bytes=100-199"})
    with urllib.request.urlopen(req) as r:
        assert r.status == 206 and r.read() == (phone / "DCIM" / video.main.rel).read_bytes()[100:200]
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"http://127.0.0.1:{s.port}/wrongtoken/media/{video.id}")
    s.close()


# ------------------------------------------------------------------ settings, requests, updates

def test_settings_persist_and_reject_wrong_types(tmp_path):
    s = store.Settings(tmp_path / "s.json")
    assert s["theme"] == "sakura"
    s.update({"theme": "night", "layout": 3, "nonsense": 1})
    s2 = store.Settings(tmp_path / "s.json")
    assert s2["theme"] == "night" and s2["layout"] == "day" and "nonsense" not in s2.values


def test_requests_queue_until_sent(tmp_path, monkeypatch):
    import base64, importlib.util
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    spec = importlib.util.spec_from_file_location("relay", Path(__file__).parents[1] / "tools" / "relay" / "relay.py")
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setattr(feedback, "config", lambda: ("me/inbox", "tok", pem.decode()))
    st = store.Store(tmp_path / "db.sqlite")
    rid = st.add_request("bug", "Il video 12 non si copia", True)
    assert [r["id"] for r in st.unsent()] == [rid]
    sent = []

    class Resp:
        status = 201
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"number": 7}'

    monkeypatch.setattr(feedback.urllib.request, "urlopen", lambda r, timeout=0, context=None: sent.append(r) or Resp())
    log = tmp_path / "pawtransfer.log"
    log.write_text("log line")
    feedback.send(st.unsent()[0], {"version": "1.0.0", "device": "iPhone"}, log)
    st.mark_request(rid, True)
    assert not st.unsent()
    assert sent[0].full_url.endswith("/repos/me/inbox/issues") and b"Il video" not in sent[0].data   # sealed
    p = relay.open_sealed(base64.b64decode(json.loads(sent[0].data)["body"]), key)
    assert p["kind"] == "bug" and p["text"] == "Il video 12 non si copia" and p["log"] == "log line"
    cap, rest = relay.caption({**p, "text": "<b>x</b>"})
    assert "&lt;b&gt;" in cap and not rest


def test_feedback_not_configured_raises(monkeypatch):
    monkeypatch.setattr(feedback, "config", lambda: ("", "", ""))
    with pytest.raises(OSError):
        feedback.send({"id": 1, "kind": "idea", "text": "x"}, {})


def test_update_versions_and_checksum(tmp_path, monkeypatch):
    assert updater.newer("1.0.1", "1.0.0") and updater.newer("v1.2.0", "1.1.9")
    assert not updater.newer("1.0.0", "1.0.0") and not updater.newer("garbage", "1.0.0")
    import zipfile
    z = tmp_path / "PawTransfer-win64.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("PawTransfer/PawTransfer.exe", b"MZ")
    good = tmp_path / "good.sha256"
    good.write_text(hashlib.sha256(z.read_bytes()).hexdigest() + "  PawTransfer-win64.zip\n")
    bad = tmp_path / "bad.sha256"
    bad.write_text("0" * 64)
    root = updater.download({"zip": z.as_uri(), "sha": good.as_uri()})
    assert (root / "PawTransfer.exe").read_bytes() == b"MZ"
    with pytest.raises(OSError):
        updater.download({"zip": z.as_uri(), "sha": bad.as_uri()})


# ------------------------------------------------------------------ the whole app core, end to end

def test_core_connects_through_trust_and_copies(phone, tmp_path):
    from pawtransfer.app import Core
    (phone / "trust").write_text("")
    events = []
    core = Core(lambda n, d: events.append((n, d)))
    core.start()
    deadline = time.time() + 20
    while core.state["phase"] != "ready" and time.time() < deadline:
        time.sleep(0.1)
    phases = [d["phase"] for n, d in events if n == "state"]
    assert "trust" in phases and phases[-1] == "ready"
    ui = core.items_ui()
    assert ui["cloudOnly"] == 1 and ui["albums"] == ["Venezia"] and not any(i["done"] for i in ui["items"])
    ids = [i["id"] for i in ui["items"][:5]]
    est = core.estimate(ids, {"dest": str(tmp_path / "pc"), "folder": "Venezia"})
    assert est["files"] >= 5 and est["bytes"] > 0
    core.start_transfer(ids, {"dest": str(tmp_path / "pc"), "folder": "Venezia"})
    while not any(n == "transfer_done" for n, _ in events) and time.time() < deadline + 20:
        time.sleep(0.1)
    done = next(d for n, d in events if n == "transfer_done")
    assert done["status"] == "done" and done["copied"] == est["files"]
    assert sum(i["done"] for i in core.items_ui()["items"]) == 5
    assert core.store.jobs()[0]["status"] == "done"
    (phone / "unplugged").write_text("")
    while core.state["phase"] != "waiting" and time.time() < deadline + 30:
        time.sleep(0.1)
    assert core.state["phase"] == "waiting"
    core._stop.set()
