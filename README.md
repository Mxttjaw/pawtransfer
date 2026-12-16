# PawTransfer

Foto e video dall'iPhone al PC Windows con il cavo, così come sono sul telefono.

![PawTransfer](docs/collega.png)

## Installazione

Apri **PowerShell** e incolla:

```powershell
irm https://raw.githubusercontent.com/Mxttjaw/pawtransfer/main/install.ps1 | iex
```

L'app finisce sul desktop e nel menu Start. Se manca, viene installata anche **Apple Devices** dal Microsoft Store: è il driver gratuito di Apple che fa vedere l'iPhone a Windows. Gli aggiornamenti arrivano dall'app stessa.

Per disinstallare: Impostazioni › App › App installate › PawTransfer.

## Come funziona

1. Collega l'iPhone con il cavo e sbloccalo.
2. La prima volta tocca «Autorizza» sul telefono.
3. Scegli le foto e i video (un giorno intero, un album, i preferiti) e premi «Copia sul PC».

- I file arrivano **originali**: HEIC resta HEIC, MOV resta MOV, nessuna conversione o compressione.
- Ogni file viene riletto dal disco e confrontato con l'originale (SHA-256) prima di essere considerato copiato.
- Sull'iPhone non viene mai scritto né cancellato nulla.
- Se il cavo si stacca, i file già copiati restano e la copia riprende da dove si era fermata.
- Le Live Photo arrivano con il loro video, le foto ritoccate con l'originale.
- Gli elementi che sono solo su iCloud vengono segnalati: per copiarli, sull'iPhone scegli Impostazioni › Foto › «Scarica e mantieni originali».

Niente cloud e niente statistiche. L'app si collega a internet solo per cercare aggiornamenti su GitHub e per inviare le richieste scritte nella sezione «Richieste».

## Sviluppo

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -r packaging\requirements.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pawtransfer
```

Senza iPhone: `python tools\make_demo.py <cartella di jpg> demo_iphone` crea un iPhone simulato, e `PAWTRANSFER_DEMO=demo_iphone` lo usa al posto del telefono.

- `packaging\build.ps1`: crea `dist\PawTransfer-win64.zip`
- `tools\release.ps1 1.1.0 "note"`: pubblica una nuova versione
- `tools\collega-richieste.ps1`: collega la sezione Richieste (una volta sola)
- `tools\relay\`: il relay sul server che apre le richieste cifrate e le manda su Telegram

## Licenze

PawTransfer è software libero, GPL-3.0. Il collegamento con l'iPhone usa [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0); parti del codice vengono da [DCIMDock](https://github.com/TechnikWeber/DCIMDock) (MIT). Carattere [Nunito](https://fonts.google.com/specimen/Nunito) (OFL), icone [Phosphor](https://phosphoricons.com) (MIT).
