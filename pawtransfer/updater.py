"""Updates from the GitHub releases of this repository.

One anonymous request to the GitHub API; nothing about the PC or the photos is
sent. Installing: download the zip of the new release, check its SHA-256
against the .sha256 file next to it, unpack it to a temporary folder, then a
small PowerShell script waits for the app to close, swaps the program folder
and starts the new version. Settings and history live in %APPDATA% and stay.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from . import HTTPS, REPO, __version__

ASSET = "PawTransfer-win64.zip"
API = os.environ.get("PAWTRANSFER_API", "https://api.github.com") + f"/repos/{REPO}/releases"
HEADERS = {"User-Agent": f"PawTransfer/{__version__}", "Accept": "application/vnd.github+json"}


def parse(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v.split("-")[0])
    return tuple(int(n) for n in nums[:3]) if nums else ()


def newer(remote: str, local: str = __version__) -> bool:
    return bool(parse(remote)) and parse(remote) > parse(local)


def _get(url: str, timeout: float = 10) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout, context=HTTPS) as r:
        return r.read()


def latest() -> dict | None:
    """{'version', 'notes', 'zip', 'sha'} of the newest release, or None."""
    try:
        data = json.loads(_get(f"{API}/latest"))
    except (OSError, ValueError):
        return None
    assets = {a["name"]: a["browser_download_url"] for a in data.get("assets", [])}
    if ASSET not in assets:
        return None
    return {"version": str(data.get("tag_name", "")).lstrip("v"), "notes": data.get("body") or "",
            "zip": assets[ASSET], "sha": assets.get(ASSET + ".sha256", "")}


def notes_for(version: str) -> str:
    try:
        return json.loads(_get(f"{API}/tags/v{version}")).get("body") or ""
    except (OSError, ValueError):
        return ""


def install_dir() -> Path | None:
    """The program folder, when running as the installed .exe."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).parent


def download(rel: dict, progress=lambda done, total: None) -> Path:
    """The unpacked new version in a temporary folder. Raises OSError."""
    tmp = Path(tempfile.mkdtemp(prefix="pawtransfer-update-"))
    zpath = tmp / ASSET
    h = hashlib.sha256()
    req = urllib.request.Request(rel["zip"], headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30, context=HTTPS) as r, open(zpath, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            progress(done, total)
    if rel.get("sha"):
        want = _get(rel["sha"]).decode().split()[0].lower()
        if want != h.hexdigest():
            raise OSError("the download is damaged (checksum mismatch)")
    out = tmp / "new"
    with zipfile.ZipFile(zpath) as z:
        z.extractall(out)
    root = out / "PawTransfer" if (out / "PawTransfer").is_dir() else out
    if not (root / "PawTransfer.exe").exists():
        raise OSError("PawTransfer.exe missing from the release")
    return root


SWAP = r"""
param([int]$AppPid, [string]$New, [string]$Dest)
$ErrorActionPreference = 'SilentlyContinue'
Wait-Process -Id $AppPid -Timeout 60
Start-Sleep -Milliseconds 500
$old = "$Dest.old"
if (Test-Path $old) { Remove-Item -Recurse -Force $old }
Rename-Item -Path $Dest -NewName (Split-Path $old -Leaf)
if (-not $?) { robocopy $New $Dest /MIR /NFL /NDL /NJH /NJS | Out-Null }
else { Move-Item -Path $New -Destination $Dest }
if (-not (Test-Path "$Dest\PawTransfer.exe")) { Rename-Item $old (Split-Path $Dest -Leaf) }
Start-Process "$Dest\PawTransfer.exe"
Start-Sleep -Seconds 3
Remove-Item -Recurse -Force $old
"""


def apply(new_root: Path) -> None:
    """Start the swap script; the caller must quit the app right after."""
    dest = install_dir()
    if dest is None:
        raise OSError("not running as the installed program")
    script = new_root.parent / "swap.ps1"
    script.write_text(SWAP, "utf-8")
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
            "-File", str(script), "-AppPid", str(os.getpid()), "-New", str(new_root), "-Dest", str(dest)]
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:    # out of the app's job object, so closing the app does not end the swap too
        subprocess.Popen(args, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except OSError:
        subprocess.Popen(args, creationflags=flags, close_fds=True)
