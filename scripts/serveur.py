"""Lance le serveur de Guideo (pour l'application mobile).

    python scripts/serveur.py              # écoute sur le réseau local, port 8000
    python scripts/serveur.py --local      # seulement depuis ce PC (essais dans le navigateur)

Ouvre http://localhost:8000/docs pour essayer. Depuis le téléphone (même Wi-Fi) :
http://<adresse IP du PC>:8000 — l'adresse s'obtient avec « ipconfig » (Adresse IPv4).
Sur le réseau local, mets GUIDEO_JETON=<un secret> dans .env : sans lui, n'importe quel
appareil du Wi-Fi pourrait écrire dans ta mémoire et ton agenda.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

try:
    import guideo  # noqa: F401
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import uvicorn

from guideo.api import app_par_defaut
from guideo.config import load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local", action="store_true", help="n'accepter que les connexions de ce PC")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    load_settings()
    if not args.local and not os.getenv("GUIDEO_JETON"):
        sys.exit("Pour écouter sur le réseau, ajoute GUIDEO_JETON=<un secret> dans .env (ou lance avec --local).")
    uvicorn.run(app_par_defaut(), host="127.0.0.1" if args.local else "0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()
