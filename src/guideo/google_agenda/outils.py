"""Ce qui relie la synchronisation Google au reste de Guideo : lieux des rendez-vous externes, orchestration."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable, Optional

from guideo.agenda import Agenda
from guideo.trajets import Point

from .synchro import Synchro, importer_externes

LECTURE_J = 14   # on lit l'agenda principal sur les deux semaines à venir


class Geocodeur:
    """Lieu d'un rendez-vous externe (texte libre de Google Agenda) -> Point.

    D'abord la mémoire (« Arkose Issy », « chez Nico »...), sinon le géocodage IGN, le résultat le
    plus probable près de chez soi. Les réponses sont gardées en cache (data/google/lieux.json).
    Le texte du lieu est envoyé à l'IGN (service public) : jamais le titre ni la description.
    """

    def __init__(self, memoire, cache: Path):
        self.memoire = memoire
        self.cache = Path(cache)
        self._connus: dict = json.loads(self.cache.read_text(encoding="utf-8")) if self.cache.exists() else {}

    def __call__(self, texte: str) -> Optional[Point]:
        if texte in self._connus:
            d = self._connus[texte]
            return Point(**d) if d else None
        point = self._depuis_memoire(texte) or self._depuis_ign(texte)
        self._connus[texte] = point.en_dict() if point else None
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(json.dumps(self._connus, ensure_ascii=False, indent=1), encoding="utf-8")
        return point

    def _depuis_memoire(self, texte: str) -> Optional[Point]:
        for e in self.memoire.chercher(texte, types=("lieux", "contacts", "zones")):
            if e.get("lat") is not None:
                return Point(e["id"], e["nom"], e["lat"], e["lon"])
        return None

    def _depuis_ign(self, texte: str) -> Optional[Point]:
        from guideo.interpreteur import geo
        d = self.memoire.domicile
        candidats = geo.classer(geo.candidats_ign(texte, limite=5), (d["lat"], d["lon"]) if d else geo.PARIS)
        if not candidats or candidats[0]["km"] > geo.DISTANCE_MAX_KM:
            print(f"   [lieu « {texte} » introuvable : pas de trajet pour ce rendez-vous]")
            return None
        c = candidats[0]
        return Point(f"externe_{hashlib.sha1(texte.encode()).hexdigest()[:10]}", texte, c["lat"], c["lon"])


def synchroniser(agenda: Agenda, service, dossier: Path, geocoder: Callable[[str], Optional[Point]],
                 replanifier: Callable[[date], None], maintenant: Optional[datetime] = None,
                 debut: Optional[datetime] = None, fin: Optional[datetime] = None) -> dict:
    """Lecture de l'agenda principal -> replanification des jours touchés -> envoi vers l'agenda « Guideo ».

    L'appelant enregistre ensuite l'agenda local (agenda.sauver()) et le .ics.
    """
    maintenant = maintenant or datetime.now()
    debut = debut or datetime.combine(maintenant.date(), time())
    fin = fin or debut + timedelta(days=LECTURE_J)
    s = Synchro(service, dossier)
    jours = importer_externes(agenda, s.lire_principal(debut, fin), debut, fin, geocoder)
    for jour in sorted(jours):
        replanifier(jour)
    stats = s.envoyer(agenda, maintenant)
    stats["jours_replanifies"] = len(jours)
    return stats
