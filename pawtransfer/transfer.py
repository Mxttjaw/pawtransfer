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
"""
from __future__ import annotations

import hashlib
import os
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


class Engine:
    def __init__(self, source, udid: str, store, progress: Callable[[dict], None] = lambda p: None,
                 present: Callable[[], bool] = lambda: True):
        self.src, self.udid, self.store = source, udid, store
        self.progress, self.present = progress, present
        self.cancel = threading.Event()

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
        done_bytes = 0
        started = time.monotonic()
        last = 0.0

        def tick(current: str, extra: int = 0, force: bool = False):
            nonlocal last
            now = time.monotonic()
            if not force and now - last < 0.15:
                return
            last = now
            moved = done_bytes + extra
            secs = max(now - started, 0.001)
            speed = moved / secs
            self.progress({"bytes": moved, "total": total, "files": res.copied + res.skipped + len(res.failed),
                           "count": len(todo), "current": current, "speed": speed,
                           "eta": (total - moved) / speed if speed > 0 else None})

        for it, files in plan:
            if self.cancel.is_set():
                res.status = "cancelled"
                break
            folder = target_dir(opts, it)
            suffix = self._free_suffix(folder, files)
            for e in files:
                if self.cancel.is_set():
                    break
                tick(e.name, force=True)
                if self.store.known(self.udid, e.rel, e.size, e.mtime):
                    res.skipped += 1
                    done_bytes += e.size
                    continue
                try:
                    copied = self._copy(e, folder, suffix, it, lambda n: tick(e.name, n))
                except OSError as exc:
                    if self.cancel.is_set():
                        break
                    if not self.present():
                        res.status = "interrupted"
                        res.failed.append((e.rel, "iPhone scollegato"))
                        break
                    res.failed.append((e.rel, str(exc) or type(exc).__name__))
                    continue
                if copied:
                    res.copied += 1
                    res.bytes += e.size
                else:
                    res.skipped += 1
                done_bytes += e.size
            if res.status == "interrupted":
                break
        if self.cancel.is_set() and res.status == "done":
            res.status = "cancelled"
        tick("", force=True)
        return res

    def _free_suffix(self, folder: Path, files: list[Entry]) -> int:
        """One suffix for the whole group, so a Live Photo's HEIC and MOV keep matching names."""
        n = 0
        while True:
            clash = False
            for e in files:
                p = folder / with_suffix(e.name, n)
                if p.exists() and p.stat().st_size != e.size:
                    clash = True
                    break
            if not clash:
                return n
            n += 1

    def _copy(self, e: Entry, folder: Path, suffix: int, it: Item, moved: Callable[[int], None]) -> bool:
        """True if copied, False if the same file was already there. Raises OSError."""
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / with_suffix(e.name, suffix)
        part = final.with_name(final.name + ".part")
        h = hashlib.sha256()
        n = 0
        try:
            with self.src.open_file(e.rel, e.size) as fi, open(part, "wb") as fo:
                while True:
                    if self.cancel.is_set():
                        raise OSError("cancelled")
                    block = fi.read(CHUNK)
                    if not block:
                        break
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
