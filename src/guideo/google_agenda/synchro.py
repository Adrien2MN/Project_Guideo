"""Synchronisation entre l'agenda de Guideo et Google Agenda.

Deux sens :
- ENVOI : les événements de Guideo et TOUS les trajets vont dans un agenda secondaire « Guideo »,
  créé par Guideo. À chaque envoi, on crée ce qui manque, on met à jour ce qui a changé et on
  supprime les trajets devenus inutiles. Google voit le résultat immédiatement.
- LECTURE : les événements de l'agenda principal (rendez-vous pris ailleurs) sont importés comme
  événements « externes », fixes, pour que les trajets en tiennent compte (niveau 2). Ils ne sont
  pas renvoyés dans l'agenda « Guideo » (ils existent déjà), seuls leurs trajets le sont.

Chaque élément envoyé a un identifiant Google stable, dérivé de son identifiant Guideo : renvoyer
deux fois la même chose met à jour, sans doublon. Les éléments de Guideo sont reconnaissables à
leurs propriétés privées `guideo_type` et `guideo_id`, et ce sont les seuls que Guideo supprime.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from guideo.agenda import Agenda, Evenement
from guideo.trajets import Point, Trajet

FUSEAU = "Europe/Paris"
NOM_AGENDA = "Guideo"
PASSE_J = 7              # on ne touche plus aux éléments finis depuis plus d'une semaine
COULEUR_TRAJET = "8"     # graphite dans Google Agenda : les trajets se distinguent des activités


def id_google(type_: str, id_: str) -> str:
    """Identifiant d'événement Google : caractères 0-9 et a-v, au moins 5 ; un hash hexadécimal convient."""
    return hashlib.sha1(f"guideo:{type_}:{id_}".encode()).hexdigest()


def _heure(d: datetime) -> dict:
    return {"dateTime": d.replace(second=0, microsecond=0).isoformat(), "timeZone": FUSEAU}


def _avec_empreinte(corps: dict, type_: str, id_: str) -> dict:
    """Ajoute les marqueurs Guideo et une empreinte du contenu, pour ne renvoyer que ce qui a changé."""
    empreinte = hashlib.sha1(json.dumps(corps, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    corps["extendedProperties"] = {"private": {"guideo_type": type_, "guideo_id": id_, "guideo_empreinte": empreinte}}
    corps["id"] = id_google(type_, id_)
    return corps


def corps_evenement(e: Evenement) -> dict:
    description = [f"Activité {'souple' if e.souple else 'fixe'} (Guideo)"]
    if e.debut_ajuste or e.fin_ajustee:
        description.append(f"Prévu {e.debut:%H:%M}–{e.fin_ou_estimee:%H:%M}, ajusté aux trajets")
    if e.alerte:
        description.append(f"Attention : {e.alerte}")
    corps = {"summary": e.titre, "start": _heure(e.debut_effectif), "end": _heure(e.fin_effective),
             "description": "\n".join(description)}
    if e.lieu:
        corps["location"] = e.lieu.nom
    return _avec_empreinte(corps, "evenement", e.id)


def corps_trajet(t: Trajet) -> dict:
    description = t.ligne(alternatives=False) + (f"\n{t.note}" if t.note else "")
    corps = {"summary": f"Trajet → {t.destination.nom}", "start": _heure(t.depart), "end": _heure(t.arrivee),
             "location": t.origine.nom, "description": description, "colorId": COULEUR_TRAJET}
    return _avec_empreinte(corps, "trajet", t.id)


def _statut(exc: Exception) -> Optional[int]:
    return getattr(getattr(exc, "resp", None), "status", None)


def _local(texte: str) -> datetime:
    """Date Google (avec décalage horaire) -> heure de Paris, sans fuseau (comme le reste de Guideo)."""
    return datetime.fromisoformat(texte).astimezone(ZoneInfo(FUSEAU)).replace(tzinfo=None)


def _iso_utc(d: datetime) -> str:
    return d.replace(tzinfo=ZoneInfo(FUSEAU)).isoformat()


class Synchro:
    def __init__(self, service, dossier: Path):
        self.service = service
        self.etat_fichier = Path(dossier) / "etat.json"
        self._agenda_id: Optional[str] = None

    # ------------------------------------------------------------------ agenda « Guideo »
    def _etat(self) -> dict:
        return json.loads(self.etat_fichier.read_text(encoding="utf-8")) if self.etat_fichier.exists() else {}

    def agenda_id(self) -> str:
        if self._agenda_id:
            return self._agenda_id
        etat = self._etat()
        if etat.get("agenda_id"):
            try:
                self.service.calendars().get(calendarId=etat["agenda_id"]).execute()
                self._agenda_id = etat["agenda_id"]
                return self._agenda_id
            except Exception as e:
                if _statut(e) not in (403, 404):
                    raise
                print("   [l'agenda « Guideo » a disparu de Google : je le recrée]")
        cree = self.service.calendars().insert(body={"summary": NOM_AGENDA, "timeZone": FUSEAU,
                                                     "description": "Activités et trajets planifiés par Guideo"}).execute()
        self._agenda_id = cree["id"]
        self.etat_fichier.parent.mkdir(parents=True, exist_ok=True)
        self.etat_fichier.write_text(json.dumps({**etat, "agenda_id": self._agenda_id}), encoding="utf-8")
        print(f"   [agenda « {NOM_AGENDA} » créé dans ton compte Google]")
        return self._agenda_id

    def _lister(self, calendar_id: str, debut: datetime, fin: Optional[datetime] = None) -> list[dict]:
        elements, page = [], None
        while True:
            params = {"calendarId": calendar_id, "timeMin": _iso_utc(debut), "singleEvents": True,
                      "maxResults": 250, "pageToken": page}
            if fin:
                params["timeMax"] = _iso_utc(fin)
            reponse = self.service.events().list(**{k: v for k, v in params.items() if v is not None}).execute()
            elements += reponse.get("items", [])
            page = reponse.get("nextPageToken")
            if not page:
                return elements

    # ------------------------------------------------------------------ envoi
    def souhaites(self, agenda: Agenda, maintenant: datetime) -> dict[str, dict]:
        limite = maintenant - timedelta(days=PASSE_J)
        corps: dict[str, dict] = {}
        for e in agenda.evenements:
            if e.fin_effective < limite:
                continue
            if not e.externe:
                c = corps_evenement(e)
                corps[c["id"]] = c
            for t in (e.aller, e.retour):
                if t is not None:
                    c = corps_trajet(t)
                    corps[c["id"]] = c   # un trajet direct partagé par deux événements n'est envoyé qu'une fois
        return corps

    def envoyer(self, agenda: Agenda, maintenant: Optional[datetime] = None) -> dict[str, int]:
        maintenant = maintenant or datetime.now()
        cal = self.agenda_id()
        souhaites = self.souhaites(agenda, maintenant)
        existants = {e["id"]: e for e in self._lister(cal, maintenant - timedelta(days=PASSE_J))
                     if e.get("status") != "cancelled"}
        stats = {"crees": 0, "mis_a_jour": 0, "supprimes": 0, "inchanges": 0}
        evenements = self.service.events()

        for gid, corps in souhaites.items():
            avant = existants.get(gid)
            if avant is not None:
                prive = avant.get("extendedProperties", {}).get("private", {})
                if prive.get("guideo_empreinte") == corps["extendedProperties"]["private"]["guideo_empreinte"]:
                    stats["inchanges"] += 1
                    continue
                evenements.update(calendarId=cal, eventId=gid, body=corps).execute()
                stats["mis_a_jour"] += 1
                continue
            try:
                evenements.insert(calendarId=cal, body=corps).execute()
            except Exception as e:
                if _statut(e) != 409:
                    raise
                # Identifiant déjà utilisé par un élément supprimé autrefois : on le fait revivre
                evenements.update(calendarId=cal, eventId=gid, body={**corps, "status": "confirmed"}).execute()
            stats["crees"] += 1

        for gid, avant in existants.items():
            prive = avant.get("extendedProperties", {}).get("private", {})
            if gid not in souhaites and prive.get("guideo_type"):
                evenements.delete(calendarId=cal, eventId=gid).execute()
                stats["supprimes"] += 1
        return stats

    # ------------------------------------------------------------------ lecture
    def lire_principal(self, debut: datetime, fin: datetime) -> list[dict]:
        """Rendez-vous de l'agenda principal : avec une heure, confirmés, marqués « occupé »."""
        garder = []
        for e in self._lister("primary", debut, fin):
            if e.get("status") == "cancelled" or "dateTime" not in e.get("start", {}):
                continue  # annulé, ou événement « toute la journée » (anniversaire, congé...)
            if e.get("transparency") == "transparent":
                continue  # marqué « disponible » : ne bloque rien
            if e.get("extendedProperties", {}).get("private", {}).get("guideo_type"):
                continue  # par sécurité : jamais nos propres éléments
            garder.append(e)
        return garder


def importer_externes(agenda: Agenda, elements: list[dict], debut: datetime, fin: datetime,
                      geocoder: Callable[[str], Optional[Point]],
                      deviner: Optional[Callable[[str], Optional[Point]]] = None) -> set:
    """Remplace les événements externes de la période par ceux lus dans Google.

    Renvoie les jours dont le contenu a changé (à replanifier).
    """
    def signature(e: Evenement):
        return (e.ref_externe, e.titre, e.debut, e.fin, e.lieu.id if e.lieu else None, e.lieu_google)

    anciens = {e.ref_externe: e for e in agenda.evenements if e.externe and debut <= e.debut < fin}
    jours = set()
    vus = set()
    for item in elements:
        ref = item["id"]
        vus.add(ref)
        lieu_texte = (item.get("location") or "").strip()
        titre = item.get("summary") or "(sans titre)"
        lieu = geocoder(lieu_texte) if lieu_texte else None
        if lieu is None and deviner:
            lieu = deviner(titre)  # pas de lieu (ou lieu inconnu) : un lieu connu cité dans le titre ?
        nouvel = Evenement(titre=titre, activite="externe", debut=_local(item["start"]["dateTime"]),
                           fin=_local(item["end"]["dateTime"]), lieu=lieu, externe=True, ref_externe=ref)
        nouvel.lieu_google = lieu_texte
        ancien = anciens.get(ref)
        if ancien is not None:
            if signature(ancien) == signature(nouvel):
                continue
            jours |= {ancien.debut.date(), nouvel.debut.date()}
            ancien.titre, ancien.debut, ancien.fin, ancien.lieu = nouvel.titre, nouvel.debut, nouvel.fin, nouvel.lieu
            ancien.lieu_google = nouvel.lieu_google
        else:
            agenda.ajouter(nouvel)
            jours.add(nouvel.debut.date())
    for ref, ancien in anciens.items():
        if ref not in vus:  # supprimé (ou déplacé hors de la période) dans Google
            agenda.evenements.remove(ancien)
            jours.add(ancien.debut.date())
    return jours
