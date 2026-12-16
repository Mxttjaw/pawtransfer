"""Small pictures for the gallery and large ones for the preview, cached on disk.

Order of attempts for a thumbnail:
1. the one iOS already made (PhotoData/Thumbnails/V2/...), a few KB over USB;
2. for a photo: decode the original (HEIC via pillow-heif) at reduced size;
3. for a video: the window grabs a frame with its own video decoder and
   hands it back (save_frame). If that fails too, the gallery shows a plain tile.
Thumbnails are only ever made from copies in memory; the originals are not touched.
"""
from __future__ import annotations

import io
import threading
from pathlib import Path

from .media import Item

SIZE = 480
PREVIEW = 2560
MAX_PHOTO = 80 * 1024 * 1024
_decode = threading.Semaphore(3)
_heif_ready = False


def _image():
    global _heif_ready
    from PIL import Image
    if not _heif_ready:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        _heif_ready = True
    return Image


class Thumbs:
    def __init__(self, cache: Path):
        self.cache = cache

    def _dir(self, udid: str, kind: str) -> Path:
        d = self.cache / kind / udid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def path(self, udid: str, it: Item) -> Path:
        return self._dir(udid, "thumbs") / f"{it.id}-{it.main.size}.jpg"

    def get(self, src, udid: str, it: Item) -> bytes | None:
        p = self.path(udid, it)
        if p.exists():
            return p.read_bytes()
        with _decode:
            if p.exists():
                return p.read_bytes()
            data = self._from_ios(src, it) or (self._from_photo(src, it) if it.kind == "photo" else None)
        if data:
            p.write_bytes(data)
        return data

    def save_frame(self, udid: str, it: Item, jpeg: bytes):
        if jpeg[:2] == b"\xff\xd8":
            self.path(udid, it).write_bytes(jpeg)

    def _shrink(self, raw: bytes, size: int) -> bytes:
        from PIL import ImageOps
        Image = _image()
        with Image.open(io.BytesIO(raw)) as im:
            im.draft("RGB", (size, size))
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size))
            out = io.BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=84)
            return out.getvalue()

    def _from_ios(self, src, it: Item) -> bytes | None:
        name = it.thumb_name or it.main.name
        rel = f"PhotoData/Thumbnails/V2/DCIM/{it.folder}/{name}/5005.JPG"
        try:
            with src.open_root(rel) as f:
                raw = f.read(4 * 1024 * 1024)
        except (OSError, AttributeError):
            return None
        if raw[:2] != b"\xff\xd8":
            return None
        try:
            return self._shrink(raw, SIZE)
        except Exception:   # noqa: BLE001 - a broken thumbnail is just no thumbnail
            return None

    def _from_photo(self, src, it: Item) -> bytes | None:
        if it.main.size > MAX_PHOTO:
            return None
        try:
            with src.open_file(it.main.rel, it.main.size) as f:
                raw = f.read()
            return self._shrink(raw, SIZE)
        except Exception:   # noqa: BLE001 - unknown format, damaged file, cable pulled
            return None

    def preview(self, src, udid: str, it: Item) -> tuple[bytes, str] | None:
        """A large JPEG for HEIC/other photos; None means: stream the original."""
        if it.kind != "photo":
            return None
        ext = it.main.name.rsplit(".", 1)[-1].lower()
        if ext in ("jpg", "jpeg", "png", "gif", "webp"):
            return None
        p = self._dir(udid, "preview") / f"{it.id}-{it.main.size}.jpg"
        if p.exists():
            return p.read_bytes(), "image/jpeg"
        try:
            with src.open_file(it.main.rel, it.main.size) as f:
                raw = f.read()
            with _decode:
                data = self._shrink(raw, PREVIEW)
        except Exception:   # noqa: BLE001
            return None
        p.write_bytes(data)
        return data, "image/jpeg"
