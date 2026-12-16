"""Copy originals from the iPhone to the PC, byte for byte, and prove it.

Rules this module guarantees (tests/test_transfer.py checks each one):

* Nothing on the iPhone is changed: the source is only read.
* Files are copied as they are: no conversion, no re-encoding, same name.
* A file gets its final name only after it was written, flushed to disk,
  read back and its SHA-256 matched what came from the iPhone. Until then
  it is NAME.part, and a broken .part is deleted.
* Nothing in the destination is overwritten. A name taken by a different
  file gets a suffix (IMG_0001_1.HEIC); a name taken by the same bytes is
  skipped as a duplicate.
* A pulled cable stops the job as "interrupted"; what was finished stays
  finished and is skipped when the job is resumed.

Speed: while one block is hashed and written, the next one is already being
read from the iPhone; and several files can be copied at once over separate
connections. How many is measured, not guessed: the job starts with one,
tries two and three, and keeps the number that actually moved more bytes per
second on this phone, cable, port and disk.
"""
from __future__ import annotations

import hashlib
import logging
import os
import queue
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .media import Item
from .model import Entry

CHUNK = 4 * 1024 * 1024
MAX_PARALLEL = 3          # connections to the iPhone at most
TUNE_WINDOW = 6.0         # seconds of copying measured for each step
TUNE_GAIN = 1.10          # a step must be at least 10% faster to be kept
log = logging.getLogger("pawtransfer")
SPACE_RESERVE = 300 * 1024 * 1024
_UNSAFE = r'[/\\\x00-\x1f<>:"|?*]'


class NoSpace(Exception):
    def __init__(self, need: int, free: int):
        super().__init__(f"need {need} bytes, {free} free")
        self.need, self.free = need, free


@dataclass
class Options:
    dest: str
    folder: str = ""          # a subfolder to create, e.g. "Venezia"
    layout: str = "day"       # none | day | month
    split: bool = False       # Foto/ and Video/
    live: bool = True
    edits: bool = True


@dataclass
class Result:
    copied: int = 0
    skipped: int = 0
    failed: list = field(default_factory=list)       # (rel, message)
    bytes: int = 0
    seconds: float = 0.0
    status: str = "done"                              # done | cancelled | interrupted
    folder: str = ""


def safe_name(text: str) -> str:
    return re.sub(_UNSAFE, "_", text).strip(" .")[:80]


def target_dir(opts: Options, it: Item) -> Path:
    d = Path(opts.dest)
    if opts.folder and safe_name(opts.folder):
        d /= safe_name(opts.folder)
    lt = time.localtime(it.date)
    if opts.layout == "day":
        d /= f"{lt.tm_year:04d}-{lt.tm_mon:02d}-{lt.tm_mday:02d}"
    elif opts.layout == "month":
        d /= f"{lt.tm_year:04d}-{lt.tm_mon:02d}"
    if opts.split:
        d /= "Video" if it.kind == "video" else "Foto"
    return d


def with_suffix(name: str, n: int) -> str:
    if n == 0:
        return name
    stem, ext = os.path.splitext(name)
    return f"{stem}_{n}{ext}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


class _Gate:
    """How many workers may copy at the same time; the tuner moves the limit."""

    def __init__(self, allowed: int = 1):
        self.allowed, self.active = allowed, 0
        self.cond = threading.Condition()

    def set(self, n: int):
        with self.cond:
            self.allowed = n
            self.cond.notify_all()

    def enter(self, stop: Callable[[], bool]) -> bool:
        with self.cond:
            while self.active >= self.allowed:
                if stop():
                    return False
                self.cond.wait(0.2)
            self.active += 1
            return True

    def leave(self):
        with self.cond:
            self.active -= 1
            self.cond.notify_all()


class Engine:
    def __init__(self, source, udid: str, store, progress: Callable[[dict], None] = lambda p: None,
                 present: Callable[[], bool] = lambda: True, more_source: Callable[[], object] | None = None,
                 max_parallel: int = MAX_PARALLEL, tune_window: float = TUNE_WINDOW):
        self.src, self.udid, self.store = source, udid, store
        self.progress, self.present = progress, present
        self.more_source = more_source      # opens one more connection to the same iPhone
        self.max_parallel = max_parallel if more_source else 1
        self.tune_window = tune_window
        self.cancel = threading.Event()
        self.parallel = 1                    # what the tuner settled on, for the log
        self.speeds: dict[int, float] = {}   # bytes per second measured at each level

    def plan(self, items: list[Item], opts: Options) -> list[tuple[Item, list[Entry]]]:
        return [(it, it.files(opts.live, opts.edits)) for it in items]

    def run(self, items: list[Item], opts: Options) -> Result:
        plan = self.plan(items, opts)
        todo = [(it, e) for it, files in plan for e in files]
        res = Result(folder=str(Path(opts.dest) / safe_name(opts.folder)) if opts.folder else opts.dest)
        need = sum(e.size for it, e in todo if not self.store.known(self.udid, e.rel, e.size, e.mtime))
        Path(opts.dest).mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(opts.dest).free
        if need + SPACE_RESERVE > free:
            raise NoSpace(need, free)

        total = sum(e.size for _, e in todo)
        lock = threading.Lock()
        done = [0]                     # bytes of finished files (copied or skipped)
        inflight: dict[int, int] = {}  # worker -> bytes of its current file
        reserved: set[Path] = set()    # final names being written right now
        groups = iter(plan)
        stop = threading.Event()       # the iPhone went away
        finished = threading.Event()
        started = time.monotonic()
        last = [0.0]

        def moved() -> int:
            with lock:
                return done[0] + sum(inflight.values())

        def tick(current: str, force: bool = False):
            now = time.monotonic()
            if not force and now - last[0] < 0.15:
                return
            last[0] = now
            m = moved()
            speed = m / max(now - started, 0.001)
            with lock:
                n = res.copied + res.skipped + len(res.failed)
            self.progress({"bytes": m, "total": total, "files": n, "count": len(todo), "current": current,
                           "speed": speed, "eta": (total - m) / speed if speed > 0 else None})

        def halted() -> bool:
            return self.cancel.is_set() or stop.is_set()

        gate = _Gate(1)

        def worker(wid: int, src):
            try:
                while not halted():
                    if not gate.enter(halted):
                        return
                    try:
                        with lock:
                            g = next(groups, None)
                        if g is None:
                            return
                        self._group(wid, src, g, opts, res, lock, done, inflight, reserved, tick, halted, stop)
                    finally:
                        gate.leave()
            finally:
                if src is not self.src:
                    try:
                        src.close()
                    except Exception:   # noqa: BLE001
                        pass

        threads: list[threading.Thread] = []

        def spawn(src):
            t = threading.Thread(target=worker, args=(len(threads), src), name=f"copy-{len(threads)}", daemon=True)
            threads.append(t)
            t.start()

        def tuner():
            """1, then 2, then 3 at once, while each step is clearly faster; then stay on the best."""
            level, best = 1, 1
            while not finished.is_set() and not halted():
                before, t0 = moved(), time.monotonic()
                if finished.wait(self.tune_window):
                    return
                rate = (moved() - before) / (time.monotonic() - t0)
                self.speeds[level] = rate
                if level > 1 and rate < self.speeds[best] * TUNE_GAIN:
                    gate.set(best)
                    self.parallel = best
                    return
                best = level
                self.parallel = level
                if level >= self.max_parallel:
                    return
                try:
                    src = self.more_source()
                except Exception as exc:   # noqa: BLE001 - one connection is always enough
                    log.info("transfer: no extra connection (%s)", exc)
                    return
                level += 1
                spawn(src)
                gate.set(level)

        spawn(self.src)
        if self.max_parallel > 1:
            threading.Thread(target=tuner, name="copy-tuner", daemon=True).start()
        while True:   # workers can be added while we wait
            alive = [t for t in threads if t.is_alive()]
            if not alive:
                break
            alive[0].join(0.2)
        finished.set()

        if stop.is_set():
            res.status = "interrupted"
        elif self.cancel.is_set():
            res.status = "cancelled"
        tick("", force=True)
        res.seconds = time.monotonic() - started
        return res

    def _group(self, wid, src, g, opts, res, lock, done, inflight, reserved, tick, halted, stop):
        """One item (a photo, its Live video, its edited version) by one worker."""
        it, files = g
        folder = target_dir(opts, it)
        with lock:
            suffix = self._free_suffix(folder, files, reserved)
            mine = {folder / with_suffix(e.name, suffix) for e in files}
            reserved |= mine
        try:
            for e in files:
                if halted():
                    return
                tick(e.name, force=True)
                if self.store.known(self.udid, e.rel, e.size, e.mtime):
                    with lock:
                        res.skipped += 1
                        done[0] += e.size
                    continue

                def moved(n, wid=wid):
                    with lock:
                        inflight[wid] = n
                    tick(e.name)

                try:
                    copied = self._copy(src, e, folder, suffix, it, moved, halted)
                except OSError as exc:
                    with lock:
                        inflight.pop(wid, None)
                    if halted():
                        return
                    if not self.present():
                        stop.set()
                        with lock:
                            res.failed.append((e.rel, "iPhone scollegato"))
                        return
                    with lock:
                        res.failed.append((e.rel, str(exc) or type(exc).__name__))
                    continue
                with lock:
                    inflight.pop(wid, None)
                    if copied:
                        res.copied += 1
                        res.bytes += e.size
                    else:
                        res.skipped += 1
                    done[0] += e.size
        finally:
            with lock:
                reserved -= mine

    def _free_suffix(self, folder: Path, files: list[Entry], reserved: set[Path] = frozenset()) -> int:
        """One suffix for the whole group, so a Live Photo's HEIC and MOV keep matching names."""
        n = 0
        while True:
            clash = False
            for e in files:
                p = folder / with_suffix(e.name, n)
                if p in reserved or (p.exists() and p.stat().st_size != e.size):
                    clash = True
                    break
            if not clash:
                return n
            n += 1

    @staticmethod
    def _blocks(fi, halted: Callable[[], bool]):
        """The file's blocks, read one step ahead in a thread: the next block travels over USB
        while this one is hashed and written."""
        q: queue.Queue = queue.Queue(maxsize=2)
        gone = threading.Event()

        def reader():
            try:
                while not gone.is_set():
                    b = fi.read(CHUNK)
                    while not gone.is_set():
                        try:
                            q.put(b, timeout=0.2)
                            break
                        except queue.Full:
                            pass
                    if not b:
                        return
            except BaseException as exc:   # noqa: BLE001 - handed to the writer
                q.put(exc)

        t = threading.Thread(target=reader, name="copy-read", daemon=True)
        t.start()
        try:
            while True:
                if halted():
                    raise OSError("cancelled")
                try:
                    b = q.get(timeout=0.2)
                except queue.Empty:
                    if not t.is_alive() and q.empty():
                        raise OSError("reader stopped") from None
                    continue
                if isinstance(b, BaseException):
                    raise OSError(str(b) or type(b).__name__) from b
                if not b:
                    return
                yield b
        finally:
            gone.set()
            t.join(5)

    def _copy(self, src, e: Entry, folder: Path, suffix: int, it: Item, moved: Callable[[int], None],
              halted: Callable[[], bool] = lambda: False) -> bool:
        """True if copied, False if the same file was already there. Raises OSError."""
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / with_suffix(e.name, suffix)
        part = final.with_name(final.name + ".part")
        h = hashlib.sha256()
        n = 0
        try:
            with src.open_file(e.rel, e.size) as fi, open(part, "wb") as fo:
                for block in self._blocks(fi, halted):
                    h.update(block)
                    fo.write(block)
                    n += len(block)
                    moved(n)
                fo.flush()
                os.fsync(fo.fileno())
            if n != e.size:
                raise OSError(f"read {n} of {e.size} bytes")
            digest = h.hexdigest()
            if sha256_file(part) != digest:
                raise OSError("the copy on disk does not match the original")
            if final.exists():
                if final.stat().st_size == e.size and sha256_file(final) == digest:
                    part.unlink()
                    self.store.add_copied(self.udid, e.rel, e.size, e.mtime, str(final), digest)
                    return False
                raise OSError(f"{final.name} appeared meanwhile")
            t = it.date if it.dated else e.mtime
            os.utime(part, (t, t))
            os.replace(part, final)
        except BaseException:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        self.store.add_copied(self.udid, e.rel, e.size, e.mtime, str(final), digest)
        return True


def open_folder(path: str):
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
