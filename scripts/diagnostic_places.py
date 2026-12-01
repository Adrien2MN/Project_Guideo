"""Diagnostic Google Places : envoie UNE requête et affiche la réponse brute (une requête comptée).

Utilisation (racine du projet, venv activé) :
    python scripts/diagnostic_places.py "clinique vet 16 près de la muette"
"""

import json
import sys

import httpx

from guideo.config import load_settings
from guideo.interpreteur.google_places import CHAMPS, URL

cle = load_settings().google_places_key
if not cle:
    sys.exit("GOOGLE_PLACES_API_KEY absente du fichier .env (ou .env pas à la racine du projet)")
print(f"Clé lue : {cle[:6]}…{cle[-4:]}")
texte = sys.argv[1] if len(sys.argv) > 1 else "clinique vet 16 près de la muette"
corps = {"textQuery": texte, "languageCode": "fr", "regionCode": "FR", "pageSize": 5,
         "locationBias": {"circle": {"center": {"latitude": 48.858, "longitude": 2.274}, "radius": 3000.0}}}
r = httpx.post(URL, json=corps, timeout=15, headers={"X-Goog-Api-Key": cle, "X-Goog-FieldMask": CHAMPS})
print(f"Code HTTP : {r.status_code}")
print(json.dumps(r.json(), ensure_ascii=False, indent=1)[:2000])
