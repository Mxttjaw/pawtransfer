"""Where the app keeps its things, its settings and its small database."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

APP = "PawTransfer"


def data_dir() -> Path:
    base = os.environ.get("PAWTRANSFER_HOME") or os.path.join(os.environ.get("APPDATA") or Path.home(), APP)
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def cache_dir() -> Path:
    p = data_dir() / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def log_dir() -> Path:
    p = data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_destination() -> str:
    return str(Path.home() / "Pictures" / "iPhone")


DEFAULTS = {
    "theme": "sakura",
    "destination": "",
    "layout": "day",            # none | day | month
    "split": False,             # Foto/ and Video/ in separate folders
    "live": True,               # also copy the short video of a Live Photo
    "edits": True,              # also copy the edited version (IMG_E...)
    "thumb_size": 1,            # 0 small, 1 medium, 2 large
    "seen_version": "",
    "check_updates": True,
    "install_id": "",
}


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "settings.json"
        self._lock = threading.Lock()
        self.values = dict(DEFAULTS)
        try:
            saved = json.loads(self.path.read_text("utf-8"))
            self.values.update({k: v for k, v in saved.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass
        if not self.values["destination"]:
            self.values["destination"] = default_destination()

    def __getitem__(self, k):
        return self.values[k]

    def update(self, changes: dict) -> dict:
        with self._lock:
            for k, v in changes.items():
                if k in DEFAULTS and type(v) is type(DEFAULTS[k]):
                    self.values[k] = v
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.values, indent=1), "utf-8")
            os.replace(tmp, self.path)
            return dict(self.values)


SCHEMA = """
CREATE TABLE IF NOT EXISTS copied (
  udid TEXT, rel TEXT, size INTEGER, mtime REAL, dest TEXT, sha256 TEXT, at REAL,
  PRIMARY KEY (udid, rel));
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL, finished REAL, device TEXT, udid TEXT,
  dest TEXT, items INTEGER, files INTEGER, bytes INTEGER, copied INTEGER DEFAULT 0,
  skipped INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, status TEXT, options TEXT, item_ids TEXT);
CREATE TABLE IF NOT EXISTS job_errors (job INTEGER, rel TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, kind TEXT, text TEXT, diag INTEGER,
  sent REAL, error TEXT);
"""


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "pawtransfer.db"
        self._lock = threading.Lock()
        self.con = sqlite3.connect(str(self.path), check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        try:   # photos attached to a request (1.0.4)
            self.con.execute("ALTER TABLE requests ADD COLUMN images TEXT")
        except sqlite3.OperationalError:
            pass
        # a job still "running" here means the app was closed or crashed mid-copy
        self.con.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")
        self.con.commit()

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self.con.execute(sql, args)
            rows = cur.fetchall()
            self.con.commit()
            self.lastrowid = cur.lastrowid
            return rows

    # ---- what was copied already
    def copied_rels(self, udid: str) -> dict[str, tuple[int, float, str]]:
        return {r["rel"]: (r["size"], r["mtime"], r["dest"])
                for r in self._q("SELECT rel, size, mtime, dest FROM copied WHERE udid=?", (udid,))}

    def known(self, udid: str, rel: str, size: int, mtime: float) -> str | None:
        """The destination of an earlier copy of this exact file, if it is still there."""
        rows = self._q("SELECT size, mtime, dest FROM copied WHERE udid=? AND rel=?", (udid, rel))
        if not rows or rows[0]["size"] != size or abs(rows[0]["mtime"] - mtime) > 2:
            return None
        dest = rows[0]["dest"]
        try:
            return dest if os.path.getsize(dest) == size else None
        except OSError:
            return None

    def add_copied(self, udid, rel, size, mtime, dest, sha):
        self._q("INSERT OR REPLACE INTO copied VALUES (?,?,?,?,?,?,?)",
                (udid, rel, size, mtime, dest, sha, time.time()))

    # ---- transfers
    def new_job(self, device, udid, dest, items, files, nbytes, options, item_ids) -> int:
        self._q("INSERT INTO jobs (started, device, udid, dest, items, files, bytes, status, options, item_ids) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (time.time(), device, udid, dest, items, files, nbytes, "running",
                 json.dumps(options), json.dumps(item_ids)))
        return self.lastrowid

    def end_job(self, job, status, copied, skipped, failed, errors):
        self._q("UPDATE jobs SET finished=?, status=?, copied=?, skipped=?, failed=? WHERE id=?",
                (time.time(), status, copied, skipped, failed, job))
        for rel, err in errors:
            self._q("INSERT INTO job_errors VALUES (?,?,?)", (job, rel, err))

    def jobs(self, limit=50) -> list[dict]:
        out = []
        for r in self._q("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)):
            d = dict(r)
            d["errors"] = [dict(e) for e in self._q("SELECT rel, error FROM job_errors WHERE job=?", (r["id"],))]
            d.pop("item_ids", None)
            out.append(d)
        return out

    def job(self, job_id: int) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        return dict(rows[0]) if rows else None

    # ---- requests to the developer
    def add_request(self, kind, text, diag, images: list[str] | None = None) -> int:
        self._q("INSERT INTO requests (at, kind, text, diag, images) VALUES (?,?,?,?,?)",
                (time.time(), kind, text, int(diag), json.dumps(images or [])))
        return self.lastrowid

    def requests(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM requests ORDER BY id DESC LIMIT 100")]

    def unsent(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM requests WHERE sent IS NULL ORDER BY id")]

    def mark_request(self, rid, sent: bool, error: str = ""):
        self._q("UPDATE requests SET sent=?, error=? WHERE id=?", (time.time() if sent else None, error, rid))
