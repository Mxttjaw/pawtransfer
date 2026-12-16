"""Files on the iPhone -> what a person sees: one item per photo or video.

A Live Photo (IMG_0042.HEIC + IMG_0042.MOV), its edited copy (IMG_E0042.HEIC)
and the edit steps (IMG_0042.AAE) are one item, so they are never torn apart.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field

from .library import Library, _EDIT_PREFIX, group_key
from .model import Entry

VIDEO_EXT = {".mov", ".mp4", ".m4v", ".3gp"}
IMAGE_EXT = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".dng", ".tif", ".tiff", ".webp", ".avif"}


def kind_of(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    return ""


def is_edit(name: str) -> bool:
    return bool(_EDIT_PREFIX.match(os.path.splitext(name)[0]))


@dataclass
class Item:
    id: str
    folder: str
    key: str
    kind: str                       # photo | video
    main: Entry
    live: Entry | None = None
    edit: Entry | None = None
    extras: list = field(default_factory=list)   # .AAE and anything else in the group
    date: float = 0.0
    dated: bool = False             # date comes from the library or the file's metadata
    duration: float = 0.0
    favorite: bool = False
    albums: frozenset = frozenset()
    thumb_name: str = ""            # file name iOS keeps its thumbnail under

    @property
    def size(self) -> int:
        return self.main.size + (self.live.size if self.live else 0) + (self.edit.size if self.edit else 0)

    def files(self, live: bool = True, edits: bool = True) -> list[Entry]:
        out = [self.main]
        if live and self.live:
            out.append(self.live)
        if edits and self.edit:
            out.append(self.edit)
        return out

    def to_ui(self, done: bool) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.main.name, "date": self.date,
                "size": self.size, "dur": round(self.duration, 1), "fav": self.favorite,
                "live": self.live is not None, "edited": self.edit is not None,
                "albums": sorted(self.albums), "done": done}


def item_id(folder: str, key: str) -> str:
    return hashlib.sha1(f"{folder}/{key}".encode()).hexdigest()[:16]


def build(entries: list[Entry], lib: Library | None = None) -> tuple[list[Item], int]:
    """Items newest first, and how many library assets are only in iCloud."""
    groups: dict[tuple[str, str], list[Entry]] = {}
    for e in entries:
        groups.setdefault((e.folder, group_key(e.name)), []).append(e)

    items: list[Item] = []
    for (folder, key), members in groups.items():
        info = lib.assets.get((folder, key)) if lib else None
        if info and (info.trashed or info.hidden):
            continue
        images = [e for e in members if kind_of(e.name) == "image" and not is_edit(e.name)]
        videos = [e for e in members if kind_of(e.name) == "video" and not is_edit(e.name)]
        edits = [e for e in members if kind_of(e.name) and is_edit(e.name)]
        if images:
            main, kind = images[0], "photo"
            live = videos[0] if videos else None
        elif videos:
            main, kind, live = videos[0], "video", None
        else:
            continue        # only an .AAE or an unknown file: nothing to show
        used = {main, live, edits[0] if edits else None}
        it = Item(item_id(folder, key), folder, key, kind, main, live, edits[0] if edits else None,
                  [e for e in members if e not in used], main.mtime)
        if info:
            it.favorite, it.albums, it.duration = info.favorite, info.albums, info.duration
            it.thumb_name = info.filename
            if info.date:
                it.date, it.dated = info.date, True
        items.append(it)
    items.sort(key=lambda i: (i.date, i.main.name), reverse=True)
    cloud = lib.cloud_only(set(groups)) if lib else 0
    return items, cloud


def add_meta(items: list[Item], src, cancel=lambda: False) -> int:
    """Capture dates from the files themselves, for items the library did not date."""
    from . import meta
    n = 0
    for it in items:
        if cancel():
            break
        if it.dated:
            continue
        try:
            with src.open_file(it.main.rel, it.main.size) as f:
                m = meta.read_file(f, it.main.name, it.main.size)
        except OSError:
            continue
        if m.date:
            it.date, it.dated = m.date, True
            n += 1
    items.sort(key=lambda i: (i.date, i.main.name), reverse=True)
    return n
