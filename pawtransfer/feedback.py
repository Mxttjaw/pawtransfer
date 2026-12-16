"""Requests from inside the app (ideas, problems) sent to the developer on Telegram.

The bot token and chat id are written into _config.py at build time
(tools/telegram-setup.ps1 -> secrets/telegram.json -> packaging/build.ps1);
they are not in the repository. Without them, requests wait in the local
queue and go out as soon as a build that has them is installed.
"""
from __future__ import annotations

import json
import os
import urllib.request
import uuid
from pathlib import Path

KINDS = {"idea": "Idea", "bug": "Problema", "other": "Messaggio"}


def config() -> tuple[str, str]:
    token = os.environ.get("PAWTRANSFER_TG_TOKEN", "")
    chat = os.environ.get("PAWTRANSFER_TG_CHAT", "")
    if not (token and chat):
        try:
            from . import _config  # type: ignore[attr-defined]
            token, chat = _config.TELEGRAM_TOKEN, _config.TELEGRAM_CHAT
        except (ImportError, AttributeError):
            pass
    return token, chat


def configured() -> bool:
    return all(config())


def _post(url: str, body: bytes, ctype: str, timeout: float = 20) -> dict:
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    if not data.get("ok"):
        raise OSError(data.get("description") or "Telegram refused the message")
    return data


def text_of(req: dict, about: str) -> str:
    kind = KINDS.get(req["kind"], "Messaggio")
    return f"PawTransfer · {kind}\n\n{req['text'].strip()}\n\n{about}"


def send(req: dict, about: str, attachment: Path | None = None) -> None:
    """Raises OSError when it could not be delivered."""
    token, chat = config()
    if not (token and chat):
        raise OSError("not configured")
    base = f"https://api.telegram.org/bot{token}"
    body = json.dumps({"chat_id": chat, "text": text_of(req, about)[:4000]}).encode()
    _post(f"{base}/sendMessage", body, "application/json")
    if attachment and attachment.exists():
        boundary = uuid.uuid4().hex
        data = attachment.read_bytes()[-2_000_000:]
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat}\r\n".encode(),
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; "
             f"filename=\"{attachment.name}\"\r\nContent-Type: text/plain\r\n\r\n").encode(),
            data, f"\r\n--{boundary}--\r\n".encode(),
        ]
        _post(f"{base}/sendDocument", b"".join(parts), f"multipart/form-data; boundary={boundary}")
