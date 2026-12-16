"""Build a simulated iPhone folder (DCIM + PhotoData) for tests and screenshots.

usage: python tools/make_demo.py <photos folder> <output folder> [--small] [--no-library]

The photos folder holds plain JPEGs. The output looks like an iPhone over AFC:
DCIM/100APPLE/IMG_0001.HEIC ... with Live Photos (HEIC + short MOV), real
H.264 videos made with ffmpeg, an edited photo (IMG_E....HEIC + .AAE), and a
PhotoData/Photos.sqlite with capture dates, favourites, one album, one
"Recently Deleted" photo and one asset that is only in iCloud.
"""
from __future__ import annotations

import io
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

EPOCH = 978307200
DAYS = ["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13"]


def exif_bytes(t: float) -> bytes:
    ex = Image.Exif()
    stamp = time.strftime("%Y:%m:%d %H:%M:%S", time.localtime(t))
    ex[0x0132] = stamp
    ex[0x010F] = "Apple"
    ex[0x0110] = "iPhone 15"
    ex.get_ifd(0x8769)[0x9003] = stamp
    return ex.tobytes()


def save_heic(img: Image.Image, path: Path, t: float):
    import pillow_heif
    pillow_heif.register_heif_opener()
    img.save(path, format="HEIF", quality=80, exif=exif_bytes(t))


def make_video(src: Path, out: Path, seconds: float, t: float, small: bool):
    w, h = (640, 360) if small else (1280, 720)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    vf = (f"scale={w*5//4}:{h*5//4}:force_original_aspect_ratio=increase,"
          f"crop={w}:{h}:'(iw-{w})*t/{seconds}':'(ih-{h})/2',format=yuv420p")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(src), "-t", str(seconds),
                    "-r", "30", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                    "-metadata", f"creation_time={stamp}", "-f", "mov", str(out)], check=True)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    small = "--small" in sys.argv
    library = "--no-library" not in sys.argv
    photos = sorted(Path(args[0]).glob("*.jpg"))
    root = Path(args[1])
    if root.exists():
        shutil.rmtree(root)
    dcim = root / "DCIM" / "100APPLE"
    dcim.mkdir(parents=True)
    rows = []   # (directory, filename, date, kind, duration, favorite, trashed)
    n = 0
    for i, p in enumerate(photos):
        n += 1
        day = DAYS[i * len(DAYS) // len(photos)]
        t = time.mktime(time.strptime(day, "%Y-%m-%d")) + 9 * 3600 + i * 1700
        name = f"IMG_{n:04d}"
        img = Image.open(p).convert("RGB")
        if small:
            img.thumbnail((320, 320))
        if i % 5 == 3:          # a video of its own
            out = dcim / f"{name}.MOV"
            make_video(p, out, 3 if small else 6 + i % 4, t, small)
            rows.append((name + ".MOV", t, 1, 6 + i % 4, 0, 0))
        else:
            out = dcim / f"{name}.HEIC"
            save_heic(img, out, t)
            rows.append((name + ".HEIC", t, 0, 0, int(i % 7 == 0), int(i == 9)))
            if i % 4 == 1:      # a Live Photo: the short video next to it
                make_video(p, dcim / f"{name}.MOV", 2, t, True)
                os.utime(dcim / f"{name}.MOV", (t, t))
            if i == 5:          # edited in Photos: IMG_E0006.HEIC and the edit steps
                save_heic(img.transpose(Image.Transpose.FLIP_LEFT_RIGHT), dcim / f"IMG_E{n:04d}.HEIC", t)
                (dcim / f"{name}.AAE").write_text("<plist/>")
        os.utime(out, (t, t))
        if library and i % 3 == 0 and out.suffix == ".HEIC":   # thumbnails iOS made itself
            tdir = root / "PhotoData" / "Thumbnails" / "V2" / "DCIM" / "100APPLE" / out.name
            tdir.mkdir(parents=True, exist_ok=True)
            th = img.copy()
            th.thumbnail((256, 256))
            buf = io.BytesIO()
            th.save(buf, "JPEG")
            (tdir / "5005.JPG").write_bytes(buf.getvalue())
    if library:
        (root / "PhotoData").mkdir(exist_ok=True)
        con = sqlite3.connect(root / "PhotoData" / "Photos.sqlite")
        con.executescript("""
            CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZDIRECTORY TEXT, ZFILENAME TEXT, ZDATECREATED REAL,
              ZKIND INTEGER, ZDURATION REAL, ZFAVORITE INTEGER, ZTRASHEDSTATE INTEGER, ZHIDDEN INTEGER);
            CREATE TABLE ZGENERICALBUM (Z_PK INTEGER PRIMARY KEY, ZTITLE TEXT, ZKIND INTEGER, ZTRASHEDSTATE INTEGER);
            CREATE TABLE Z_30ASSETS (Z_30ALBUMS INTEGER, Z_3ASSETS INTEGER);
            INSERT INTO ZGENERICALBUM VALUES (1, 'Venezia', 2, 0);
            INSERT INTO ZGENERICALBUM VALUES (2, 'Recenti', 1000000201, 0);
        """)
        for pk, (fn, t, kind, dur, fav, trashed) in enumerate(rows, 1):
            con.execute("INSERT INTO ZASSET VALUES (?,?,?,?,?,?,?,?,0)",
                        (pk, "DCIM/100APPLE", fn, t - EPOCH, kind, dur, fav, trashed))
            if pk % 2:
                con.execute("INSERT INTO Z_30ASSETS VALUES (1, ?)", (pk,))
        con.execute("INSERT INTO ZASSET VALUES (?,?,?,?,0,0,0,0,0)",
                    (len(rows) + 1, "DCIM/100APPLE", "IMG_9999.HEIC", time.time() - EPOCH))
        con.commit()
        con.close()
    print(f"{root}: {sum(1 for _ in dcim.iterdir())} files")


if __name__ == "__main__":
    main()
