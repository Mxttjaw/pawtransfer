import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def demo_master(tmp_path_factory):
    """A small simulated iPhone, built once per test run."""
    out = tmp_path_factory.mktemp("iphone") / "phone"
    src = ROOT / "demo_src"
    if not any(src.glob("*.jpg")):
        from PIL import Image
        src = tmp_path_factory.mktemp("photos")
        for i in range(12):
            Image.new("RGB", (400, 300), (200 + i, 120, 160)).save(src / f"{i:02d}.jpg")
    subprocess.run([sys.executable, str(ROOT / "tools" / "make_demo.py"), str(src), str(out), "--small"],
                   check=True, capture_output=True)
    return out


@pytest.fixture
def phone(demo_master, tmp_path, monkeypatch):
    """A fresh copy of the simulated iPhone, plus app data in a temp folder."""
    p = tmp_path / "phone"
    shutil.copytree(demo_master, p)
    monkeypatch.setenv("PAWTRANSFER_DEMO", str(p))
    monkeypatch.setenv("PAWTRANSFER_HOME", str(tmp_path / "appdata"))
    from pawtransfer import demo
    demo._Reader.budget = None
    return p
