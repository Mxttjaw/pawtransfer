"""Sends one real test request through the inbox (uses secrets/relay.json). Run by collega-richieste.ps1."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pawtransfer import __version__, feedback

s = json.loads((Path(__file__).resolve().parents[1] / "secrets" / "relay.json").read_text(encoding="utf-8"))
feedback.config = lambda: (s["inbox"], s["token"], s["pubkey"])
feedback.send({"id": 0, "kind": "other", "at": time.time(),
               "text": "Richieste collegate. Da adesso quello che scrive in PawTransfer arriva qui."},
              {"version": __version__, "device": "prova dal PC"})
print("richiesta di prova inviata: arriva su Telegram entro un minuto")
