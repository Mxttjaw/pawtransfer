#!/usr/bin/env python3
"""PawTransfer relay: requests from the app -> the developer's Telegram bot.

Runs on the developer's server. Reads the open issues of the private inbox
repository (relay.json: inbox, token, env_file), opens each request
with the private key (only this machine has it), draws a card and sends it
through the bot whose credentials are in env_file (TELEGRAM_BOT_TOKEN,
TELEGRAM_ALLOWED_USER_ID). Send-only: it never calls getUpdates.

    relay.py            run forever
    relay.py --once     one poll, then exit
    relay.py --keygen   create private.pem and print the public key
    relay.py --merge    add the JSON read from stdin to relay.json
"""
from __future__ import annotations

import base64
import gzip
import html
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("RELAY_HOME", Path(__file__).resolve().parent))
GH = os.environ.get("RELAY_GH", "https://api.github.com")
TG = os.environ.get("RELAY_TG", "https://api.telegram.org")
KINDS = {"idea": "Idea", "bug": "Problema", "other": "Altro"}
MONTHS = "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre".split()
PER_HOUR = 30


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---- crypto
def keygen():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    p = HOME / "private.pem"
    if not p.exists():
        k = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        p.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
        p.chmod(0o600)
    k = serialization.load_pem_private_key(p.read_bytes(), None)
    print(k.public_key().public_bytes(serialization.Encoding.PEM,
                                      serialization.PublicFormat.SubjectPublicKeyInfo).decode(), end="")


def open_sealed(blob: bytes, key) -> dict:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if blob[:3] != b"PT1":
        raise ValueError("not a PawTransfer request")
    n = int.from_bytes(blob[3:5], "big")
    wrapped, nonce, body = blob[5:5 + n], blob[5 + n:17 + n], blob[17 + n:]
    aes = key.decrypt(wrapped, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return json.loads(gzip.decompress(AESGCM(aes).decrypt(nonce, body, None)))


# ---- the card
def _font(size, bold=False):
    from PIL import ImageFont
    for f in (["Lato-Bold.ttf", "Lato-Semibold.ttf"] if bold else ["Lato-Regular.ttf", "Lato-Medium.ttf"]):
        for d in ("/usr/share/fonts/truetype/lato", str(HOME)):
            try:
                return ImageFont.truetype(f"{d}/{f}", size)
            except OSError:
                pass
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)


def _wrap(draw, text, font, width, max_lines):
    lines = []
    for para in text.splitlines() or [""]:
        line = ""
        for word in para.split(" "):
            t = f"{line} {word}".strip()
            if draw.textlength(t, font=font) <= width:
                line = t
            else:
                if line:
                    lines.append(line)
                while draw.textlength(word, font=font) > width:   # one very long word
                    cut = len(word)
                    while cut > 1 and draw.textlength(word[:cut], font=font) > width:
                        cut -= 1
                    lines.append(word[:cut])
                    word = word[cut:]
                line = word
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and draw.textlength(last + " …", font=font) > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + " …"
    return lines


def when(ts) -> str:
    d = datetime.fromtimestamp(ts or time.time())
    return f"{d.day} {MONTHS[d.month - 1]} · {d:%H:%M}"


def card(p: dict) -> bytes:
    """Atlas look: black glass, warm ink; the app keeps its pink only in its own mark."""
    import io
    from PIL import Image, ImageDraw
    W, M = 1200, 64
    INK, DIM, PINK = (237, 235, 230), (237, 235, 230, 120), (232, 86, 140)
    f_body = _font(44)
    lines = _wrap(ImageDraw.Draw(Image.new("RGB", (1, 1))), p.get("text", "").strip() or "(vuoto)", f_body,
                  W - 2 * M - 16, 9)
    H = max(480, M + 120 + len(lines) * 60 + 150)
    img = Image.new("RGBA", (W, H), (5, 5, 7, 255))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for i in range(18):   # soft light behind the glass, top right
        r = 520 - i * 24
        gd.ellipse((W - 260 - r, -200 - r, W - 260 + r, -200 + r), fill=(255, 255, 255, 3))
    img = Image.alpha_composite(img, glow)
    glass = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(glass)
    g.rounded_rectangle((32, 32, W - 32, H - 32), 36, fill=(255, 255, 255, 12), outline=(255, 255, 255, 34), width=2)
    g.line((72, 33, W - 72, 33), fill=(255, 255, 255, 90), width=1)   # the rim catching the light
    img = Image.alpha_composite(img, glass)
    d = ImageDraw.Draw(img)

    x, y = M + 8, M + 8
    sym = HOME / "atlas-symbol.png"
    if sym.exists():
        s = Image.open(sym).convert("RGBA").resize((52, 52), Image.LANCZOS)
        img.alpha_composite(s, (x, y))
        x += 68
    d.text((x, y + 6), "Atlas", font=_font(34, True), fill=INK)
    kind = KINDS.get(p.get("kind"), "Altro")
    f_kind = _font(26, True)
    label = f"PawTransfer · {kind}"
    lw = d.textlength(label, font=f_kind)
    logo = HOME / "pawtransfer.png"
    lx = W - M - 8 - lw
    d.text((lx, y + 12), label, font=f_kind, fill=PINK)
    if logo.exists():
        lg = Image.open(logo).convert("RGBA").resize((52, 52), Image.LANCZOS)
        img.alpha_composite(lg, (int(lx - 66), y))

    y = M + 120
    for ln in lines:
        d.text((M + 8, y), ln, font=f_body, fill=INK)
        y += 60

    foot = [when(p.get("at")), f"v{p.get('version', '?')}", p.get("device", "")]
    if p.get("log"):
        foot.append("log allegato")
    d.text((M + 8, H - M - 44), "   ·   ".join(x for x in foot if x), font=_font(24), fill=DIM)
    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def caption(p: dict) -> tuple[str, str]:
    """(caption, rest): the caption carries the whole text when it fits, else the rest follows as a message."""
    kind = KINDS.get(p.get("kind"), "Altro")
    head = f"<b>PawTransfer</b> · {kind}\n"
    foot = f"\n<i>{html.escape(when(p.get('at')))} · v{html.escape(str(p.get('version', '?')))} · " \
           f"{html.escape(p.get('device', ''))}</i>"
    text = p.get("text", "").strip()
    q = lambda t: f"<blockquote expandable>{html.escape(t)}</blockquote>"
    if len(head) + len(q(text)) + len(foot) <= 1000:
        return head + q(text) + foot, ""
    return head + "Testo completo qui sotto." + foot, q(text)


# ---- Telegram (send-only)
def _env(path) -> dict:
    out = {}
    for line in Path(path).expanduser().read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _call(method, fields: dict, files: dict | None = None):
    env = _env(CFG["env_file"])
    url = f"{TG}/bot{env['TELEGRAM_BOT_TOKEN']}/{method}"
    fields = {"chat_id": env["TELEGRAM_ALLOWED_USER_ID"], **fields}
    if files:
        b = uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            parts.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
        for k, (name, data, ctype) in files.items():
            parts += [f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{name}\"\r\n"
                      f"Content-Type: {ctype}\r\n\r\n".encode(), data, b"\r\n"]
        parts.append(f"--{b}--\r\n".encode())
        req = urllib.request.Request(url, data=b"".join(parts), headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    else:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode())
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.load(r)
    if not body.get("ok"):
        raise OSError(body.get("description", "telegram refused"))


def keep(p: dict) -> None:
    """A copy of every request stays on the server (owner only), for whoever works on them."""
    d = HOME / "requests"
    d.mkdir(mode=0o700, exist_ok=True)
    f = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{p.get('id', 0)}.json"
    f.write_text(json.dumps({k: v for k, v in p.items() if k != "log"}, ensure_ascii=False, indent=1), encoding="utf-8")
    f.chmod(0o600)


def deliver(p: dict):
    keep(p)
    cap, rest = caption(p)
    _call("sendPhoto", {"caption": cap, "parse_mode": "HTML"}, {"photo": ("richiesta.png", card(p), "image/png")})
    if rest:
        _call("sendMessage", {"text": rest[:4000], "parse_mode": "HTML", "disable_web_page_preview": "true"})
    if p.get("log"):   # a copy stays on the server too, for whoever fixes the bug
        d = HOME / "logs"
        d.mkdir(mode=0o700, exist_ok=True)
        f = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{p.get('id', 0)}.log"
        f.write_text(p["log"], encoding="utf-8")
        f.chmod(0o600)
        _call("sendDocument", {"caption": "Log di PawTransfer"},
              {"document": (f"pawtransfer-{p.get('id', 'log')}.log", p["log"].encode(), "text/plain")})


# ---- the loop
def _gh(method, path, body=None):
    req = urllib.request.Request(f"{GH}{path}", method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {CFG['token']}", "User-Agent": "pawtransfer-relay",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def poll_once(key, state: dict) -> int:
    done = 0
    for issue in _gh("GET", f"/repos/{CFG['inbox']}/issues?state=open&per_page=30&direction=asc"):
        try:
            p = open_sealed(base64.b64decode(issue.get("body") or ""), key)
            if p.get("app") != "PawTransfer":
                raise ValueError("unknown app")
        except Exception as exc:   # noqa: BLE001 - noise in the inbox is closed, never forwarded
            log("dropped", issue["number"], type(exc).__name__)
        else:
            hour = [t for t in state["sent_at"] if t > time.time() - 3600]
            if len(hour) >= PER_HOUR:
                log("rate limit, waiting", issue["number"])
                break
            deliver(p)   # a Telegram failure stops here: the issue stays open and is tried again
            state["sent_at"] = hour + [time.time()]
            save(state)
            done += 1
            log("delivered", issue["number"], p.get("kind"))
        _gh("PATCH", f"/repos/{CFG['inbox']}/issues/{issue['number']}", {"state": "closed", "body": "consegnata"})
    return done


def load() -> dict:
    try:
        return json.loads((HOME / "state.json").read_text())
    except (OSError, ValueError):
        return {"sent_at": []}


def save(state):
    tmp = HOME / "state.json.tmp"
    tmp.write_text(json.dumps(state))
    tmp.replace(HOME / "state.json")


def main():
    if "--keygen" in sys.argv:
        return keygen()
    if "--merge" in sys.argv:
        p = HOME / "relay.json"
        p.write_text(json.dumps({**CFG, **json.loads(sys.stdin.read())}))
        return p.chmod(0o600)
    if not CFG.get("token"):
        log("relay.json has no inbox token yet")
        time.sleep(300)
        return
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key((HOME / "private.pem").read_bytes(), None)
    state = load()
    if "--once" in sys.argv:
        return poll_once(key, state)
    log("relay up, inbox", CFG["inbox"])
    while True:
        try:
            poll_once(key, state)
        except Exception as exc:   # noqa: BLE001 - network hiccups: wait and retry
            log("poll failed:", type(exc).__name__, str(exc)[:200])
            time.sleep(60)
        time.sleep(20)   # 180 calls an hour, far under GitHub's 5000


CFG = json.loads((HOME / "relay.json").read_text()) if (HOME / "relay.json").exists() else {}

if __name__ == "__main__":
    main()
