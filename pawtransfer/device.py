"""Talking to the iPhone over USB with pymobiledevice3 (AFC, read-only).

Adapted from DCIMDock's afc.py (MIT, (c) Philipp Weber,
https://github.com/TechnikWeber/DCIMDock).

Windows needs Apple's driver: the "Apple Devices" app from the Microsoft
Store (or iTunes). It runs the Apple Mobile Device Service on
127.0.0.1:27015, which plays the part of usbmuxd. Nothing on the iPhone is
ever written: only listdir, stat, fopen("r"), fread, fseek and fclose.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import io
import os
import socket
import subprocess
import sys
import threading
import time
from typing import Callable

from .model import Cancelled, Device, DeviceError, Entry, NoPhotos

DCIM = "/DCIM"
TIMEOUT = 30
WINDOWS_MUX = ("127.0.0.1", 27015)
STORE_ID = "9NP83LWLPZ9K"      # "Apple Devices" in the Microsoft Store
STORE_URL = f"ms-windows-store://pdp/?productid={STORE_ID}"
_STORE_PKG = "AppleInc.AppleDevices"
_STORE_LAUNCH = (
    f"$p = Get-AppxPackage {_STORE_PKG} | Select-Object -First 1; if (-not $p) {{ exit 3 }}; "
    "Invoke-CommandInDesktopPackage -PackageFamilyName $p.PackageFamilyName -AppId App "
    "-Command (Join-Path $p.InstallLocation 'AppleMobileDeviceLauncher.exe') -ErrorAction Stop")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _Loop:
    """pymobiledevice3 is asyncio; one loop in its own thread owns every connection."""
    _lock = threading.Lock()
    _loop: asyncio.AbstractEventLoop | None = None

    @classmethod
    def get(cls) -> asyncio.AbstractEventLoop:
        with cls._lock:
            if cls._loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="afc-loop", daemon=True).start()
                cls._loop = loop
            return cls._loop


def _run(coro, timeout: float | None = TIMEOUT):
    fut = asyncio.run_coroutine_threadsafe(coro, _Loop.get())
    try:
        return fut.result(timeout)
    except concurrent.futures.TimeoutError:
        fut.cancel()
        raise TimeoutError(f"no answer after {timeout:.0f} s") from None


def _errors():
    from pymobiledevice3.exceptions import PyMobileDevice3Exception
    return (PyMobileDevice3Exception, ConnectionError, TimeoutError, asyncio.IncompleteReadError, EOFError)


def _io(fn, *args, timeout: float | None = TIMEOUT):
    """Every failure becomes an OSError (cable pulled, iPhone locked)."""
    try:
        return _run(fn(*args), timeout)
    except OSError:
        raise
    except _errors() as exc:
        raise OSError(str(exc) or type(exc).__name__) from exc


def normalize_udid(serial: str) -> str:
    s = serial.strip()
    if len(s) == 24 and "-" not in s:
        return f"{s[:8]}-{s[8:]}".upper()
    return s


# ---------------------------------------------------------------- driver

def mux_reachable() -> bool:
    if sys.platform != "win32":
        return True
    try:
        with socket.create_connection(WINDOWS_MUX, timeout=1):
            return True
    except OSError:
        return False


def _powershell(script: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)


def store_app_installed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return _powershell(f"if (Get-AppxPackage {_STORE_PKG}) {{ exit 0 }} else {{ exit 1 }}").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start_store_driver(wait: float = 20) -> bool:
    """The Store app's driver normally starts at the next sign-in; start it now."""
    if sys.platform != "win32":
        return False
    try:
        if _powershell(_STORE_LAUNCH).returncode != 0:
            return False
    except (OSError, subprocess.SubprocessError):
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if mux_reachable():
            return True
        time.sleep(0.5)
    return False


def driver_state() -> str:
    """ok | starting-failed | missing"""
    if mux_reachable():
        return "ok"
    if store_app_installed():
        return "ok" if start_store_driver() else "starting-failed"
    return "missing"


# ---------------------------------------------------------------- devices

def list_devices() -> list[str]:
    from pymobiledevice3 import usbmux
    try:
        devs = _run(usbmux.list_devices(), 8)
    except Exception:   # noqa: BLE001 - no service, no device
        return []
    out: list[str] = []
    for d in devs:
        udid = normalize_udid(d.serial)
        if d.is_usb and udid not in out:
            out.append(udid)
    return out


async def _lockdown(udid: str, autopair: bool = False, wait: float = 0):
    from pymobiledevice3.lockdown import create_using_usbmux
    # wait=0: send the pairing request and return at once if the iPhone is asking "Trust?".
    # wait>0: keep THE SAME request pending until she taps. A new request carries new
    # certificates, so asking again every few seconds makes the iPhone ask forever.
    return await create_using_usbmux(serial=udid, autopair=autopair, pair_timeout=wait,
                                     connection_type="USB", label="PawTransfer")


async def _info(udid: str) -> Device:
    ld = await _lockdown(udid)
    try:
        v = ld.all_values
        return Device(udid, v.get("DeviceName") or "", v.get("ProductType") or "", v.get("ProductVersion") or "")
    finally:
        await ld.close()


def info(udid: str) -> Device:
    try:
        return _run(_info(udid), 10)
    except Exception:   # noqa: BLE001 - a name is nice to have
        return Device(udid)


def classify(exc: BaseException) -> str:
    from pymobiledevice3 import exceptions as ex
    if isinstance(exc, ex.UserDeniedPairingError):
        return "denied"
    if isinstance(exc, ex.PairingDialogResponsePendingError):
        return "trust"
    if isinstance(exc, ex.PasswordRequiredError):
        return "locked"
    if isinstance(exc, (ex.NoDeviceConnectedError, ex.DeviceNotFoundError, ex.ConnectionTerminatedError)):
        return "gone"
    return "error"


async def _pair(udid: str, forget: bool = False, wait: float = 0) -> None:
    if forget:
        ld = await _lockdown(udid)
        try:
            await ld.unpair()
        except Exception:   # noqa: BLE001
            pass
        finally:
            await ld.close()
    ld = await _lockdown(udid, autopair=True, wait=wait)
    await ld.close()


def pair(udid: str, forget: bool = False, wait: float = 0) -> tuple[str, str]:
    """ready | locked | trust | denied | gone | error, plus a message.
    wait: seconds to keep one pairing request open while the iPhone shows "Trust?"."""
    try:
        _run(_pair(udid, forget, wait), 20 + wait)
    except Exception as exc:   # noqa: BLE001 - sorted into states
        return classify(exc), str(exc) or type(exc).__name__
    return "ready", ""


# ---------------------------------------------------------------- files

class AfcFile(io.RawIOBase):
    """A file on the iPhone as a read-only, seekable Python file."""

    def __init__(self, afc, path: str, size: int | None = None):
        super().__init__()
        self._afc, self._path = afc, path
        self._handle = _io(afc.fopen, path, "r")
        self._pos = 0
        self._at = 0
        self._size = size

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            pos = offset
        elif whence == os.SEEK_CUR:
            pos = self._pos + offset
        else:
            if self._size is None:
                self._size = int(_io(self._afc.stat, self._path)["st_size"])
            pos = self._size + offset
        if pos < 0:
            raise OSError("negative seek position")
        self._pos = pos
        return pos

    def readinto(self, b) -> int:
        if self.closed:
            raise ValueError("read from a closed file")
        if self._at != self._pos:
            _io(self._afc.fseek, self._handle, self._pos)
            self._at = self._pos
        data = _io(self._afc.fread, self._handle, len(b))
        n = len(data)
        b[:n] = data
        self._pos += n
        self._at += n
        return n

    def close(self):
        if not self.closed:
            try:
                _io(self._afc.fclose, self._handle, timeout=5)
            except OSError:
                pass
        super().close()


class AfcSource:
    """The iPhone's media storage: DCIM plus PhotoData next to it."""

    def __init__(self, udid: str, lockdown, afc):
        self.udid, self._lockdown, self._afc = udid, lockdown, afc

    def scan(self, cancel: Callable[[], bool] = lambda: False) -> list[Entry]:
        try:
            return _run(self._scan(cancel), None)
        except (Cancelled, OSError):
            raise
        except _errors() as exc:
            raise OSError(str(exc) or type(exc).__name__) from exc

    async def _scan(self, cancel) -> list[Entry]:
        from pymobiledevice3.exceptions import AfcException
        afc = self._afc
        out: list[Entry] = []

        async def stat(path):
            try:
                return await asyncio.wait_for(afc.stat(path), TIMEOUT)
            except AfcException:
                return None

        async def walk(rel: str):
            if cancel():
                raise Cancelled
            folder = f"{DCIM}/{rel}" if rel else DCIM
            names = sorted(n for n in await asyncio.wait_for(afc.listdir(folder), TIMEOUT)
                           if not n.startswith("."))
            stats = await asyncio.gather(*(stat(f"{folder}/{n}") for n in names))
            subdirs = []
            for name, st in zip(names, stats):
                if st is None:
                    continue
                r = f"{rel}/{name}" if rel else name
                if st.get("st_ifmt") == "S_IFDIR":
                    subdirs.append(r)
                elif st.get("st_ifmt") == "S_IFREG":
                    out.append(Entry(r, int(st["st_size"]), st["st_mtime"].timestamp()))
            for r in subdirs:
                await walk(r)

        await walk("")
        return out

    def open_file(self, rel: str, size: int | None = None) -> io.BufferedReader:
        return io.BufferedReader(AfcFile(self._afc, f"{DCIM}/{rel}", size), buffer_size=4 * 1024 * 1024)

    def open_root(self, rel: str) -> io.BufferedReader:
        """A file next to DCIM, e.g. PhotoData/Photos.sqlite."""
        return io.BufferedReader(AfcFile(self._afc, f"/{rel}"), buffer_size=1024 * 1024)

    async def _aclose(self):
        for c in (self._afc.aclose, self._lockdown.close):
            try:
                await asyncio.wait_for(c(), 5)
            except Exception:   # noqa: BLE001
                pass

    def close(self):
        try:
            _run(self._aclose(), 12)
        except Exception:   # noqa: BLE001
            pass


async def _open(udid: str) -> AfcSource:
    from pymobiledevice3 import exceptions as ex
    from pymobiledevice3.services.afc import AfcService
    ld = await _lockdown(udid)
    try:
        if not ld.paired:
            raise NoPhotos("not paired")
        afc = AfcService(ld)
        await afc.__aenter__()
    except ex.PasswordRequiredError as exc:
        await ld.close()
        raise NoPhotos(str(exc) or "locked") from exc
    except BaseException:
        await ld.close()
        raise
    src = AfcSource(udid, ld, afc)
    try:
        ok = (await afc.stat(DCIM)).get("st_ifmt") == "S_IFDIR"
    except ex.AfcException:
        ok = False
    if not ok:
        await src._aclose()
        raise NoPhotos("DCIM not visible")
    return src


def open_source(udid: str) -> AfcSource:
    try:
        return _run(_open(udid), 30)
    except DeviceError:
        raise
    except _errors() as exc:
        raise DeviceError(str(exc) or type(exc).__name__) from exc


def selfcheck() -> str:
    """Import everything a real connection needs (a frozen .exe may miss modules)."""
    import pymobiledevice3.exceptions  # noqa: F401
    import pymobiledevice3.lockdown  # noqa: F401
    import pymobiledevice3.services.afc  # noqa: F401
    import pymobiledevice3.usbmux  # noqa: F401
    return "afc ok"
