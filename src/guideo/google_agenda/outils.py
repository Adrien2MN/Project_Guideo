"""Ce qui relie la synchronisation Google au reste de Guideo : lieux des rendez-vous externes, orchestration."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable, Optional

from guideo.agenda import Agenda
from guideo.trajets import Point

from .synchro import Synchro, importer_externes

LECTURE_J = 14   # on lit l'agenda principal sur les deux semaines à venir


class Geocodeur:
    """Lieu d'un rendez-vous externe -> Point.

    Avec le champ « Lieu » de Google Agenda : d'abord la mémoire (nom ou alias connu, toujours
    prioritaire, pour qu'un lieu appris serve tout de suite), sinon le géocodage IGN près de chez
    soi, gardé en cache (data/google/lieux.json). Sans lieu, on cherche dans le TITRE un lieu ou
    un « chez quelqu'un » connus de la mémoire (« Escalade Arkose Issy », « Dîner chez Nico »).
    Seul le texte du champ « Lieu » est envoyé à l'IGN, jamais le titre ni la description.
    Un échec n'est pas mis en cache : le lieu sera retrouvé dès que tu l'auras appris à Guideo.
    """

    def __init__(self, memoire, cache: Path):
        self.memoire = memoire
        self.cache = Path(cache)
        self._connus: dict = json.loads(self.cache.read_text(encoding="utf-8")) if self.cache.exists() else {}
        self._connus = {k: v for k, v in self._connus.items() if v}  # anciens échecs : on réessaiera

    def __call__(self, texte: str) -> Optional[Point]:
        point = self._depuis_memoire(texte)
        if point:
            return point
        if texte in self._connus:
            return Point(**self._connus[texte])
        point = self._depuis_ign(texte)
        if point:
            self._connus[texte] = point.en_dict()
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            self.cache.write_text(json.dumps(self._connus, ensure_ascii=False, indent=1), encoding="utf-8")
        return point

    @staticmethod
    def _point(e: dict) -> Optional[Point]:
        return Point(e["id"], e["nom"], e["lat"], e["lon"]) if e.get("lat") is not None else None

    def _depuis_memoire(self, texte: str) -> Optional[Point]:
        for e in self.memoire.chercher(texte, types=("lieux", "contacts", "zones")):
            if self._point(e):
                return self._point(e)
        return None

    def depuis_titre(self, titre: str) -> Optional[Point]:
        """Un lieu connu nommé dans le titre, ou « chez <contact connu> » ; sinon None (on ne devine pas)."""
        point = self._depuis_memoire(titre)  # titre déjà appris tel quel (« Cours de yoga »)
        if point:
            return point
        m = re.search(r"\bchez\s+(.+)$", titre, flags=re.I)
        if m:
            mots = m.group(1).split()
            for n in range(len(mots), 0, -1):  # « chez Nico et Léa » : essaie « Nico et Léa », puis « Nico et », « Nico »
                for e in self.memoire.chercher(" ".join(mots[:n]), types=("contacts",)):
                    if self._point(e):
                        return self._point(e)
        trouves = [e for e in self.memoire.trouver_dans_phrase(titre, types=("lieux", "zones")) if self._point(e)]
        return self._point(trouves[0]) if len(trouves) == 1 else None

    def _depuis_ign(self, texte: str) -> Optional[Point]:
        from guideo.interpreteur import geo
        d = self.memoire.domicile
        candidats = geo.classer(geo.candidats_ign(texte, limite=5), (d["lat"], d["lon"]) if d else geo.PARIS)
        if not candidats or candidats[0]["km"] > geo.DISTANCE_MAX_KM:
            return None
        c = candidats[0]
        return Point(f"externe_{hashlib.sha1(texte.encode()).hexdigest()[:10]}", texte, c["lat"], c["lon"])


def synchroniser(agenda: Agenda, service, dossier: Path, geocoder: Callable[[str], Optional[Point]],
                 replanifier: Callable[[date], None], maintenant: Optional[datetime] = None,
                 debut: Optional[datetime] = None, fin: Optional[datetime] = None,
                 deviner: Optional[Callable[[str], Optional[Point]]] = None) -> dict:
    """Lecture de l'agenda principal -> replanification des jours touchés -> envoi vers l'agenda « Guideo ».

    L'appelant enregistre ensuite l'agenda local (agenda.sauver()) et le .ics.
    """
    maintenant = maintenant or datetime.now()
    debut = debut or datetime.combine(maintenant.date(), time())
    fin = fin or debut + timedelta(days=LECTURE_J)
    s = Synchro(service, dossier)
    jours = importer_externes(agenda, s.lire_principal(debut, fin), debut, fin, geocoder, deviner)
    for jour in sorted(jours):
        replanifier(jour)
    stats = s.envoyer(agenda, maintenant)
    stats["jours_replanifies"] = len(jours)
    return stats
