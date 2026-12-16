"""Requests from inside the app (ideas, problems) delivered to the developer.

The app never holds a Telegram token. It encrypts the request with the
developer's public key and leaves it as an issue in a private "inbox"
repository on GitHub; a relay on the developer's server (tools/relay) opens
it and sends it on Telegram. The inbox token can only touch that inbox's
issues, and what is there can only be read with the relay's private key.
Inbox, token and public key are written into _config.py at build time
(secrets/relay.json -> packaging/build.ps1); they are not in the repository.
Without them, requests wait in the local queue.
"""
from __future__ import annotations

import base64
import gzip
import json
import os
import urllib.request
from pathlib import Path

from . import HTTPS

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

API = os.environ.get("PAWTRANSFER_INBOX_API", "https://api.github.com")
BODY_MAX = 60_000   # GitHub keeps issue and comment bodies up to 65536 characters
MAX_IMAGES = 4
IMAGE_SIDE = 1600


def prepare_image(data: bytes) -> bytes:
    """Any picture (HEIC, PNG, a pasted screenshot...) as a JPEG of at most 1600 px: enough to read it,
    small enough to travel."""
    import io

    from PIL import Image, ImageOps
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    if im.mode not in ("RGB", "L"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.convert("RGBA").split()[-1])
        im = bg
    im.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue()


def config() -> tuple[str, str, str]:
    """(inbox repository, token, public key PEM); empty strings when this build has none."""
    try:
        from . import _config  # type: ignore[attr-defined]
        return _config.INBOX_REPO, _config.INBOX_TOKEN, _config.RELAY_PUBKEY
    except (ImportError, AttributeError):
        return "", "", ""


def configured() -> bool:
    return all(config())


def seal(payload: dict, pem: str) -> bytes:
    """RSA-OAEP wraps a fresh AES-256-GCM key; only the relay's private key opens it."""
    pub = serialization.load_pem_public_key(pem.encode())
    key, nonce = AESGCM.generate_key(256), os.urandom(12)
    body = AESGCM(key).encrypt(nonce, gzip.compress(json.dumps(payload).encode()), None)
    wrapped = pub.encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return b"PT1" + len(wrapped).to_bytes(2, "big") + wrapped + nonce + body


def _gh(method: str, path: str, token: str, body: dict | None = None) -> dict:
    r = urllib.request.Request(f"{API}{path}", data=json.dumps(body).encode() if body is not None else None,
                               method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "Content-Type": "application/json", "User-Agent": "PawTransfer"})
    try:
        with urllib.request.urlopen(r, timeout=60, context=HTTPS) as resp:
            if resp.status not in (200, 201):
                raise OSError(f"inbox answered {resp.status}")
            return json.loads(resp.read() or b"{}")
    except OSError:
        raise
    except Exception as exc:  # noqa: BLE001 - any network failure keeps the request queued
        raise OSError(str(exc)) from exc


def send(req: dict, about: dict, attachment: Path | None = None, images: list[Path] | None = None) -> None:
    """Raises OSError when it could not be delivered.

    A request that does not fit in one issue (photos) goes in pieces: the issue says "pending", the
    pieces follow as comments, and only then the issue says how many there are; the relay waits for that."""
    repo, token, pem = config()
    if not (repo and token and pem):
        raise OSError("not configured")
    payload = {"app": "PawTransfer", "id": req["id"], "kind": req["kind"], "text": req["text"].strip(),
               "at": req.get("at"), **about}
    pics = [base64.b64encode(p.read_bytes()).decode() for p in (images or []) if p.exists()][:MAX_IMAGES]
    if pics:
        payload["images"] = pics
    log = attachment.read_bytes() if attachment and attachment.exists() else b""
    tails = (200_000, 60_000, 15_000, 0) if not pics else (200_000,)   # with photos it goes in pieces anyway
    for tail in tails:   # without photos the log shrinks until the request fits in one issue
        if tail and log:
            payload["log"] = log[-tail:].decode("utf-8", "replace")
        else:
            payload.pop("log", None)
        body = base64.b64encode(seal(payload, pem)).decode()
        if len(body) <= BODY_MAX:
            break
    if len(body) <= BODY_MAX:
        _gh("POST", f"/repos/{repo}/issues", token, {"title": "r", "body": body})
        return
    parts = [body[i:i + BODY_MAX] for i in range(0, len(body), BODY_MAX)]
    n = _gh("POST", f"/repos/{repo}/issues", token, {"title": "r", "body": "pending"})["number"]
    for part in parts:
        _gh("POST", f"/repos/{repo}/issues/{n}/comments", token, {"body": part})
    _gh("PATCH", f"/repos/{repo}/issues/{n}", token, {"body": f"parts {len(parts)}"})
