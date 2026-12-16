"""The window and everything behind it."""
from __future__ import annotations

import base64
import json
import logging
import logging.handlers
import os
import platform
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

from . import __version__, feedback, media, store, thumbs, transfer, updater
from .library import LibraryError
from .library import read as read_library
from .model import Cancelled, DeviceError, NoPhotos

log = logging.getLogger("pawtransfer")


def _backend():
    if os.environ.get("PAWTRANSFER_DEMO"):
        from . import demo
        return demo
    from . import device
    return device


def web_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "web"
    return Path(__file__).resolve().parent.parent / "web"


def _setup_logging():
    h = logging.handlers.RotatingFileHandler(store.log_dir() / "pawtransfer.log", maxBytes=1_000_000,
                                             backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(h)
    root.setLevel(logging.INFO)
    logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)


class Core:
    """State shared by the device watcher, the transfer and the window."""

    def __init__(self, emit=lambda name, data: None):
        self.emit = emit
        self.dev = _backend()
        self.settings = store.Settings()
        self.store = store.Store()
        self.thumbs = thumbs.Thumbs(store.cache_dir())
        self.lock = threading.RLock()
        self.state = {"phase": "starting", "device": None}
        self.source = None
        self.udid = ""
        self.items: dict[str, media.Item] = {}
        self.order: list[str] = []
        self.albums: list[str] = []
        self.cloud_only = 0
        self.engine: transfer.Engine | None = None
        self.update: dict | None = None
        self._stop = threading.Event()
        self._rescan = threading.Event()

    # ------------------------------------------------------------ device watcher

    def start(self):
        threading.Thread(target=self._watch, name="device-watch", daemon=True).start()
        threading.Thread(target=self._background, name="background", daemon=True).start()

    def set_state(self, phase: str, **extra):
        with self.lock:
            self.state = {"phase": phase, "device": self.state.get("device"), **extra}
            if phase in ("waiting", "nodriver"):
                self.state["device"] = None
        self.emit("state", self.state)

    def _watch(self):
        driver_checked = False
        while not self._stop.is_set():
            try:
                if not driver_checked or self.state["phase"] == "nodriver":
                    ds = self.dev.driver_state()
                    driver_checked = True
                    if ds != "ok":
                        self.set_state("nodriver", reason=ds)
                        self._stop.wait(3)
                        continue
                devs = self.dev.list_devices()
                if not devs and not self.udid:
                    driver_checked = False      # nothing plugged in: is the Apple service still there?
                if self.udid and self.udid not in devs:
                    log.info("device %s gone", self.udid)
                    self._drop_source()
                    self.set_state("waiting")
                elif not self.udid and devs:
                    self._connect(devs[0])
                elif not self.udid and self.state["phase"] != "waiting":
                    self.set_state("waiting")
                elif self.udid and self._rescan.is_set():
                    self._rescan.clear()
                    self._load()
            except Exception:   # noqa: BLE001 - the watcher must never die
                log.error("watcher: %s", traceback.format_exc())
            self._stop.wait(1.5)

    def _drop_source(self):
        with self.lock:
            src, self.source, self.udid = self.source, None, ""
            self.items, self.order = {}, []
        if src and not (self.engine and not self.engine.cancel.is_set()):
            try:
                src.close()
            except Exception:   # noqa: BLE001
                pass

    def _connect(self, udid: str):
        info = self.dev.info(udid)
        self.state["device"] = {"name": info.name or "iPhone", "product": info.product, "ios": info.ios}
        log.info("device %s %s iOS %s", udid, info.product, info.ios)
        last = None
        while not self._stop.is_set():
            if udid not in self.dev.list_devices():
                self.set_state("waiting")
                return
            st, msg = self.dev.pair(udid)
            if st == "trust":
                # one request stays open until she taps; asking again would restart the dialog
                self.set_state("trust", message=msg)
                log.info("pair: waiting for Trust on the iPhone")
                st, msg = self.dev.pair(udid, wait=120)
            if (st, msg) != last:
                log.info("pair: %s %s", st, msg)
                last = (st, msg)
            if st == "ready":
                try:
                    src = self.dev.open_source(udid)
                except NoPhotos:
                    self.set_state("locked")
                    self._stop.wait(1.5)
                    continue
                except DeviceError as exc:
                    log.warning("open: %s", exc)
                    self.set_state("error", message=str(exc))
                    self._stop.wait(3)
                    continue
                with self.lock:
                    self.source, self.udid = src, udid
                self._load()
                return
            if st == "gone":
                self.set_state("waiting")
                return
            self.set_state(st, message=msg)    # trust | locked | denied | error
            self._stop.wait(1.5)

    def _load(self):
        src, udid = self.source, self.udid
        if not src:
            return
        self.set_state("loading")
        t0 = time.monotonic()
        try:
            entries = src.scan()
        except (OSError, Cancelled) as exc:
            log.warning("scan: %s", exc)
            self.set_state("error", message=str(exc))
            return
        lib = None
        try:
            lib = read_library(src, store.cache_dir() / "library")
        except LibraryError as exc:
            log.info("no Photos library: %s", exc)
        items, cloud = media.build(entries, lib)
        with self.lock:
            self.items = {i.id: i for i in items}
            self.order = [i.id for i in items]
            self.albums = lib.albums if lib else []
            self.cloud_only = cloud
        log.info("scan: %d files, %d items, %d only in iCloud, library=%s, %.1fs",
                 len(entries), len(items), cloud, bool(lib), time.monotonic() - t0)
        self.set_state("ready")
        if any(not i.dated for i in items):
            threading.Thread(target=self._dates, args=(src, items), name="dates", daemon=True).start()

    def _dates(self, src, items):
        if media.add_meta(items, src, cancel=lambda: src is not self.source):
            with self.lock:
                self.order = [i.id for i in items]
            self.emit("items_changed", {})

    def rescan(self):
        self._rescan.set()

    def lookup(self, iid: str):
        with self.lock:
            return self.source, self.udid, self.items.get(iid)

    # ------------------------------------------------------------ background jobs

    def _background(self):
        """Updates every hour (the window checks at every opening, and there is the button), unsent requests
        every 5 minutes."""
        last_update = time.time()
        while not self._stop.is_set():
            if self.settings["check_updates"] and time.time() - last_update > 3600:
                last_update = time.time()
                self.check_update()
            self.flush_requests()
            self._stop.wait(300)

    def check_update(self) -> dict | None:
        rel = updater.latest()
        self.update = rel if rel and updater.newer(rel["version"]) else None
        if self.update:
            self.emit("update", self.update)
        return self.update

    # ------------------------------------------------------------ the gallery

    def items_ui(self) -> dict:
        with self.lock:
            udid = self.udid
            items = [self.items[i] for i in self.order if i in self.items]
            albums, cloud = list(self.albums), self.cloud_only
        copied = self.store.copied_rels(udid) if udid else {}
        out = []
        for it in items:
            rec = copied.get(it.main.rel)
            out.append(it.to_ui(bool(rec and rec[0] == it.main.size)))
        return {"items": out, "albums": albums, "cloudOnly": cloud}

    # ------------------------------------------------------------ transfer

    def options(self, o: dict) -> transfer.Options:
        s = self.settings
        return transfer.Options(dest=o.get("dest") or s["destination"], folder=o.get("folder", ""),
                                layout=o.get("layout", s["layout"]), split=o.get("split", s["split"]),
                                live=o.get("live", s["live"]), edits=o.get("edits", s["edits"]))

    def estimate(self, ids: list[str], o: dict) -> dict:
        opts = self.options(o)
        with self.lock:
            items = [self.items[i] for i in ids if i in self.items]
            udid = self.udid
        files = [e for it in items for e in it.files(opts.live, opts.edits)]
        new = [e for e in files if not self.store.known(udid, e.rel, e.size, e.mtime)]
        probe = Path(opts.dest)
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            free = None
        sample = items[0] if items else None
        return {"files": len(files), "bytes": sum(e.size for e in new), "already": len(files) - len(new),
                "free": free, "example": str(transfer.target_dir(opts, sample)) if sample else opts.dest}

    def start_transfer(self, ids: list[str], o: dict, resume_of: int | None = None) -> dict:
        with self.lock:
            if self.engine and not self.engine.cancel.is_set() and getattr(self.engine, "running", False):
                return {"error": "busy"}
            src, udid = self.source, self.udid
            items = [self.items[i] for i in ids if i in self.items]
        if not src or not items:
            return {"error": "nodevice"}
        opts = self.options(o)
        files = [e for it in items for e in it.files(opts.live, opts.edits)]
        dev = (self.state.get("device") or {}).get("name", "iPhone")
        where = str(Path(opts.dest) / transfer.safe_name(opts.folder)) if transfer.safe_name(opts.folder) else opts.dest
        job = self.store.new_job(dev, udid, where, len(items), len(files), sum(e.size for e in files),
                                 o, [it.id for it in items])
        engine = transfer.Engine(src, udid, self.store, progress=lambda p: self.emit("progress", {**p, "job": job}),
                                 present=lambda: udid in self.dev.list_devices())
        engine.running = True
        self.engine = engine
        threading.Thread(target=self._transfer, args=(engine, job, items, opts), name="transfer",
                         daemon=True).start()
        return {"job": job}

    def _transfer(self, engine, job, items, opts):
        log.info("job %d: %d items to %s", job, len(items), opts.dest)
        try:
            res = engine.run(items, opts)
        except transfer.NoSpace as exc:
            self.store.end_job(job, "failed", 0, 0, 0, [("", "spazio insufficiente")])
            self.emit("transfer_done", {"job": job, "status": "nospace", "need": exc.need, "free": exc.free})
            engine.running = False
            return
        except Exception as exc:   # noqa: BLE001
            log.error("job %d: %s", job, traceback.format_exc())
            self.store.end_job(job, "failed", 0, 0, 0, [("", str(exc))])
            self.emit("transfer_done", {"job": job, "status": "failed", "message": str(exc)})
            engine.running = False
            return
        engine.running = False
        status = res.status if not (res.status == "done" and res.failed) else "partial"
        self.store.end_job(job, status, res.copied, res.skipped, len(res.failed), res.failed)
        log.info("job %d: %s copied=%d skipped=%d failed=%d", job, status, res.copied, res.skipped, len(res.failed))
        self.emit("transfer_done", {"job": job, "status": status, "copied": res.copied, "skipped": res.skipped,
                                    "failed": len(res.failed), "bytes": res.bytes, "folder": res.folder,
                                    "errors": res.failed[:20]})

    def cancel_transfer(self):
        if self.engine:
            self.engine.cancel.set()

    def resume(self, job_id: int) -> dict:
        j = self.store.job(job_id)
        if not j:
            return {"error": "nojob"}
        if j["udid"] != self.udid:
            return {"error": "nodevice"}
        return self.start_transfer(json.loads(j["item_ids"]), json.loads(j["options"]))

    # ------------------------------------------------------------ requests

    def about(self) -> dict:
        d = self.state.get("device") or {}
        dev = f"{d.get('product', '')} · iOS {d.get('ios', '')}".strip(" ·") if d else "nessun iPhone collegato"
        return {"version": __version__, "windows": platform.version(), "device": dev}

    def send_request(self, kind: str, text: str, diag: bool) -> dict:
        rid = self.store.add_request(kind, text.strip(), diag)
        log.info("request %d (%s)", rid, kind)
        threading.Thread(target=self.flush_requests, name="requests", daemon=True).start()
        return {"id": rid}

    def flush_requests(self):
        if not feedback.configured():
            return
        for r in self.store.unsent():
            try:
                att = store.log_dir() / "pawtransfer.log" if r["diag"] else None
                feedback.send(r, self.about(), att)
                self.store.mark_request(r["id"], True)
            except OSError as exc:
                log.warning("request %d not sent: %s", r["id"], exc)
                self.store.mark_request(r["id"], False, str(exc))
                break
        self.emit("requests_changed", {})


class Api:
    """What the window's JavaScript can call (window.pywebview.api.*)."""

    def __init__(self, core: Core, server, window_ref):
        self._core = core
        self._server = server
        self._window = window_ref

    def init(self):
        c = self._core
        seen = c.settings["seen_version"]
        news = ""
        if seen and updater.newer(__version__, seen):
            news = updater.notes_for(__version__)
        if seen != __version__:
            c.settings.update({"seen_version": __version__})
        return {"version": __version__, "settings": c.settings.values, "state": c.state,
                "base": self._server.base, "update": c.update, "news": news,
                "frozen": bool(getattr(sys, "frozen", False))}

    def state(self):
        return self._core.state

    def items(self):
        return self._core.items_ui()

    def set_settings(self, changes):
        return self._core.settings.update(changes)

    def choose_folder(self, start=""):
        import webview
        w = self._window[0]
        res = w.create_file_dialog(webview.FileDialog.FOLDER, directory=start or self._core.settings["destination"])
        return res[0] if res else None

    def estimate(self, ids, opts):
        return self._core.estimate(ids, opts)

    def start_transfer(self, ids, opts):
        return self._core.start_transfer(ids, opts)

    def cancel_transfer(self):
        self._core.cancel_transfer()

    def history(self):
        return self._core.store.jobs()

    def resume(self, job_id):
        return self._core.resume(int(job_id))

    def open_folder(self, path):
        p = Path(path)
        while not p.exists() and p.parent != p:
            p = p.parent
        transfer.open_folder(str(p))

    def rescan(self):
        self._core.rescan()

    def open_store(self):
        os.startfile("ms-windows-store://pdp/?productid=9NP83LWLPZ9K")  # noqa: S606

    def save_frame(self, iid, data_url):
        src, udid, it = self._core.lookup(iid)
        if it and data_url.startswith("data:image/jpeg;base64,"):
            self._core.thumbs.save_frame(udid, it, base64.b64decode(data_url.split(",", 1)[1]))

    def send_request(self, kind, text, diag):
        if not text or not text.strip():
            return {"error": "empty"}
        return self._core.send_request(kind, text, bool(diag))

    def requests(self):
        return {"items": self._core.store.requests(), "configured": feedback.configured()}

    def check_update(self):
        return self._core.check_update()

    def install_update(self):
        c = self._core
        if not c.update:
            return {"error": "none"}
        if not updater.install_dir():
            return {"error": "dev"}
        if c.engine and getattr(c.engine, "running", False):
            return {"error": "busy"}
        try:
            root = updater.download(c.update, lambda d, t: c.emit("update_progress", {"done": d, "total": t}))
            updater.apply(root)
        except OSError as exc:
            log.warning("update: %s", exc)
            return {"error": str(exc)}
        threading.Timer(0.3, lambda: self._window[0].destroy()).start()
        return {"ok": True}

    def open_logs(self):
        transfer.open_folder(str(store.log_dir()))


def main():
    import webview
    _setup_logging()
    log.info("PawTransfer %s starting (%s)", __version__, platform.platform())
    if "--selfcheck" in sys.argv:
        print(_backend().selfcheck())
        return
    if "--update-now" in sys.argv:          # headless update, for tests and support
        rel = updater.latest()
        log.info("update-now: %s", rel and rel["version"])
        if rel and updater.newer(rel["version"]):
            updater.apply(updater.download(rel))
        return
    window_ref: list = []

    def emit(name, data):
        if window_ref:
            try:
                window_ref[0].evaluate_js(f"window.app && app.on({json.dumps(name)}, {json.dumps(data)})")
            except Exception:   # noqa: BLE001 - window closing
                pass

    core = Core(emit)
    from .server import MediaServer
    server = MediaServer(core)
    api = Api(core, server, window_ref)
    bg = {"night": "#1d1720"}.get(core.settings["theme"], "#fbeef3")
    w = webview.create_window("PawTransfer", url=str(web_dir() / "index.html"), js_api=api,
                              width=1240, height=800, min_size=(920, 620), background_color=bg)
    window_ref.append(w)
    w.events.loaded += lambda: core.start() if core.state["phase"] == "starting" else None
    webview.start(debug=bool(os.environ.get("PAWTRANSFER_DEBUG")), private_mode=False,
                  storage_path=str(store.data_dir() / "webview"))
    core._stop.set()
