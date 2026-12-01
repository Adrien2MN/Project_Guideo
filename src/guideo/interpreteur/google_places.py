"""Recherche de lieux avec Google Places (Text Search, nouvelle API) : la couverture de Google Maps.

Clé : GOOGLE_PLACES_API_KEY dans .env (projet Google Cloud de Guideo, API « Places API (New) »).
Coût : on ne demande que l'identifiant, le nom, l'adresse et la position, ce qui relève du SKU
« Text Search Pro » (5 000 requêtes gratuites par mois). Par sécurité, Guideo s'arrête bien avant :
LIMITE_MOIS requêtes par mois, comptées dans data/google/places_compteur.json. Au-delà, il repasse
sur OpenStreetMap sans rien demander à Google.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Callable, Optional

import httpx

URL = "https://places.googleapis.com/v1/places:searchText"
CHAMPS = "places.id,places.displayName,places.formattedAddress,places.location"
LIMITE_MOIS = 1000


class GooglePlaces:
    def __init__(self, cle: str, compteur: Path, limite: int = LIMITE_MOIS):
        self.cle = cle
        self.compteur = Path(compteur)
        self.limite = limite

    def _lire(self) -> dict:
        mois = date.today().strftime("%Y-%m")
        try:
            d = json.loads(self.compteur.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return d if d.get("mois") == mois else {"mois": mois, "requetes": 0}

    def _compter(self, d: dict) -> None:
        d["requetes"] += 1
        self.compteur.parent.mkdir(parents=True, exist_ok=True)
        self.compteur.write_text(json.dumps(d), encoding="utf-8")

    def __call__(self, texte: str, centre: tuple[float, float], rayon_m: float) -> list[dict]:
        etat = self._lire()
        if etat["requetes"] >= self.limite:
            raise ConnectionError(f"Google Places : limite de sécurité atteinte ({self.limite} requêtes ce mois-ci)")
        corps = {"textQuery": texte, "languageCode": "fr", "regionCode": "FR", "pageSize": 10,
                 "locationBias": {"circle": {"center": {"latitude": centre[0], "longitude": centre[1]},
                                             "radius": float(min(rayon_m, 50_000))}}}
        try:
            r = httpx.post(URL, json=corps, timeout=15,
                           headers={"X-Goog-Api-Key": self.cle, "X-Goog-FieldMask": CHAMPS})
        except httpx.HTTPError as e:
            raise ConnectionError(f"Google Places injoignable : {e}") from e
        self._compter(etat)
        if r.status_code != 200:
            message = r.json().get("error", {}).get("message", r.text[:200]) if r.content else r.status_code
            raise ConnectionError(f"Google Places a refusé la requête ({r.status_code}) : {message}")
        return [{"nom": p.get("displayName", {}).get("text", "?"), "adresse": p.get("formattedAddress", ""),
                 "lat": p["location"]["latitude"], "lon": p["location"]["longitude"], "source": "google",
                 "google_id": p.get("id")}
                for p in r.json().get("places", []) if p.get("location")]


def google_places_par_defaut() -> Optional[Callable]:
    """La recherche Google si une clé est configurée, sinon None (OpenStreetMap seul)."""
    from guideo.config import load_settings

    s = load_settings()
    if not s.google_places_key:
        return None
    return GooglePlaces(s.google_places_key, s.data_dir / "google" / "places_compteur.json")
