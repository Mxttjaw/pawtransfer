"""The iPhone's Photos library (PhotoData/Photos.sqlite), read-only.

Adapted from DCIMDock's library.py (MIT, (c) Philipp Weber). Extended with the
capture date, video duration and the file name iOS uses for its thumbnails.

DCIM only holds files; what the Photos app knows about them lives here:
"Recently Deleted", hidden, favourites, user albums, capture dates, and the
assets that are only in iCloud ("Optimise iPhone Storage"). Apple changes the
schema between iOS versions, so everything is looked up by column name; when
something does not fit, load() raises LibraryError and the app works from
the files alone.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

DB = "PhotoData/Photos.sqlite"
USER_ALBUM = 2              # ZGENERICALBUM.ZKIND of albums the user made
COREDATA_EPOCH = 978307200  # 2001-01-01 in Unix time

_EDIT_PREFIX = re.compile(r"^([A-Za-z]+_)[EO](\d)")


def group_key(name: str) -> str:
    """IMG_E0042.HEIC, IMG_O0042.AAE, IMG_0042.MOV -> IMG_0042."""
    stem = os.path.splitext(name)[0]
    return _EDIT_PREFIX.sub(r"\1\2", stem).upper()


class LibraryError(Exception):
    pass


@dataclass
class Info:
    trashed: bool = False
    hidden: bool = False
    favorite: bool = False
    albums: frozenset = frozenset()
    date: float | None = None       # capture time, Unix seconds
    duration: float = 0.0
    filename: str = ""              # ZFILENAME, e.g. IMG_0042.HEIC


@dataclass
class Library:
    assets: dict = field(default_factory=dict)       # (folder, group key) -> Info
    albums: list = field(default_factory=list)

    def get(self, folder: str, name: str) -> Info | None:
        return self.assets.get((folder, group_key(name)))

    def cloud_only(self, keys: set) -> int:
        """Assets in the library (not trashed, not hidden) without a file in DCIM."""
        return sum(1 for k, i in self.assets.items() if not i.trashed and not i.hidden and k not in keys)


def _columns(con, table: str) -> set[str]:
    return {r[1].upper() for r in con.execute(f'PRAGMA table_info("{table}")')}


def _tables(con) -> set[str]:
    return {r[0].upper() for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _album_link(con, tables: set[str]):
    for t in sorted(tables):
        if not re.fullmatch(r"Z_\d+ASSETS", t):
            continue
        cols = _columns(con, t)
        alb = [c for c in cols if re.fullmatch(r"Z_\d+ALBUMS", c)]
        ast = [c for c in cols if re.fullmatch(r"Z_\d+ASSETS", c)]
        if alb and ast:
            return t, alb[0], ast[0]
    return None


def load(path: Path) -> Library:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise LibraryError(str(exc)) from exc
    try:
        return _load(con)
    except sqlite3.Error as exc:
        raise LibraryError(str(exc)) from exc
    finally:
        con.close()


def _load(con) -> Library:
    tables = _tables(con)
    table = "ZASSET" if "ZASSET" in tables else "ZGENERICASSET" if "ZGENERICASSET" in tables else ""
    if not table:
        raise LibraryError("no asset table")
    cols = _columns(con, table)
    if not {"Z_PK", "ZDIRECTORY", "ZFILENAME"} <= cols:
        raise LibraryError(f"{table} lacks ZDIRECTORY/ZFILENAME")

    def col(name, default="0"):
        return f"COALESCE({name}, {default})" if name in cols else default

    albums: dict[int, str] = {}
    if "ZGENERICALBUM" in tables and {"Z_PK", "ZTITLE", "ZKIND"} <= _columns(con, "ZGENERICALBUM"):
        acols = _columns(con, "ZGENERICALBUM")
        trash = " AND COALESCE(ZTRASHEDSTATE, 0) = 0" if "ZTRASHEDSTATE" in acols else ""
        for pk, title in con.execute(
                f"SELECT Z_PK, ZTITLE FROM ZGENERICALBUM WHERE ZKIND = ? AND ZTITLE IS NOT NULL{trash}",
                (USER_ALBUM,)):
            albums[pk] = str(title)
    in_album: dict[int, set] = {}
    link = _album_link(con, tables) if albums else None
    if link:
        t, a_col, s_col = link
        for album_pk, asset_pk in con.execute(f'SELECT "{a_col}", "{s_col}" FROM "{t}"'):
            if album_pk in albums:
                in_album.setdefault(asset_pk, set()).add(albums[album_pk])

    lib = Library(albums=sorted(set(albums.values()), key=str.casefold))
    sql = (f'SELECT Z_PK, ZDIRECTORY, ZFILENAME, {col("ZTRASHEDSTATE")}, {col("ZHIDDEN")}, '
           f'{col("ZFAVORITE")}, {col("ZDATECREATED", "NULL")}, {col("ZDURATION")} FROM "{table}"')
    for pk, directory, filename, trashed, hidden, fav, created, duration in con.execute(sql):
        if not directory or not filename:
            continue
        directory = str(directory)
        if not directory.upper().startswith("DCIM/"):
            continue
        folder = directory[5:]
        key = (folder, group_key(str(filename)))
        date = float(created) + COREDATA_EPOCH if isinstance(created, (int, float)) else None
        info = Info(bool(trashed), bool(hidden), bool(fav), frozenset(in_album.get(pk, ())),
                    date, float(duration or 0), str(filename))
        old = lib.assets.get(key)
        if old:
            info = Info(old.trashed and info.trashed, old.hidden and info.hidden,
                        old.favorite or info.favorite, old.albums | info.albums,
                        old.date or info.date, max(old.duration, info.duration), old.filename)
        lib.assets[key] = info
    return lib


def fetch(src, folder: Path) -> Path:
    """Copy Photos.sqlite (+ -wal, -shm) from the device into folder."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "Photos.sqlite"
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(out) + suffix)
        try:
            with src.open_root(DB + suffix) as fi, open(target, "wb") as fo:
                shutil.copyfileobj(fi, fo, 1 << 20)
        except (OSError, AttributeError) as exc:
            target.unlink(missing_ok=True)
            if suffix == "":
                raise LibraryError(f"{DB}: {exc}") from exc
    return out


def read(src, folder: Path) -> Library:
    try:
        return load(fetch(src, folder))
    finally:
        for f in folder.glob("Photos.sqlite*"):
            try:
                os.unlink(f)
            except OSError:
                pass
