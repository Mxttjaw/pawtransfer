"""A simulated iPhone for tests and screenshots: a folder laid out like one.

Started with PAWTRANSFER_DEMO=<folder>, where <folder> holds DCIM/100APPLE/...
and optionally PhotoData/Photos.sqlite. Control files in that folder:

* unplugged   - the iPhone is not connected
* trust       - the next pair() asks for "Trust" (the file is removed by it)
* locked      - pair() says the iPhone is locked
* cut-after   - reads fail once this many bytes were read (cable pulled)
* slow        - each read sleeps this many milliseconds
"""
from __future__ import annotations

import io
import os
import time
from pathlib import Path
from typing import Callable

from .model import Cancelled, Device, Entry, NoPhotos

UDID = "00008110-000A1B2C3D4E5F60"


def _root() -> Path:
    return Path(os.environ["PAWTRANSFER_DEMO"])


def _flag(name: str) -> str | None:
    p = _root() / name
    try:
        return p.read_text().strip() if p.exists() else None
    except OSError:
        return None


def driver_state() -> str:
    return _flag("nodriver") or "ok"


def list_devices() -> list[str]:
    return [] if _flag("unplugged") is not None else [UDID]


def info(udid: str) -> Device:
    return Device(udid, "iPhone", "iPhone16,1", "18.2")


def pair(udid: str, forget: bool = False, wait: float = 0) -> tuple[str, str]:
    if _flag("unplugged") is not None:
        return "gone", ""
    if _flag("locked") is not None:
        return "locked", ""
    left = _flag("trust")
    if left is not None:            # the number in the file: how many times to ask
        if left.isdigit() and int(left) > 1:
            (_root() / "trust").write_text(str(int(left) - 1))
        else:
            (_root() / "trust").unlink(missing_ok=True)
        return "trust", ""
    return "ready", ""


class _Reader(io.RawIOBase):
    """A local file that can 'lose the cable' after cut-after bytes in total."""
    budget: list[int] | None = None

    def __init__(self, path: Path):
        super().__init__()
        self._f = open(path, "rb")

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, off, whence=0):
        return self._f.seek(off, whence)

    def tell(self):
        return self._f.tell()

    def readinto(self, b):
        slow = _flag("slow")
        if slow:
            time.sleep(int(slow) / 1000)
        cut = _flag("cut-after")
        if cut is not None:
            if _Reader.budget is None:
                _Reader.budget = [int(cut)]
            if _Reader.budget[0] <= 0 or _flag("unplugged") is not None:
                raise OSError("device disconnected")
        data = self._f.read(len(b))
        if cut is not None:
            _Reader.budget[0] -= len(data)
        b[:len(data)] = data
        return len(data)

    def close(self):
        self._f.close()
        super().close()


class DemoSource:
    def __init__(self, root: Path):
        self.udid = UDID
        self.root = root
        self.dcim = root / "DCIM"

    def scan(self, cancel: Callable[[], bool] = lambda: False) -> list[Entry]:
        out = []
        for top, dirs, files in os.walk(self.dcim):
            if cancel():
                raise Cancelled
            dirs.sort()
            for f in sorted(files):
                if f.startswith("."):
                    continue
                p = Path(top, f)
                st = p.stat()
                out.append(Entry(p.relative_to(self.dcim).as_posix(), st.st_size, st.st_mtime))
        return out

    def open_file(self, rel: str, size: int | None = None):
        if _flag("unplugged") is not None:
            raise OSError("device disconnected")
        return io.BufferedReader(_Reader(self.dcim / rel), buffer_size=1 << 20)

    def open_root(self, rel: str):
        return open(self.root / rel, "rb")

    def close(self):
        pass


def open_source(udid: str) -> DemoSource:
    if _flag("unplugged") is not None or not (_root() / "DCIM").is_dir():
        raise NoPhotos("DCIM not visible")
    return DemoSource(_root())


def selfcheck() -> str:
    return "demo"
