"""Voir et gérer l'agenda de Guideo (événements + trajets aller/retour).

Utilisation (racine du projet, venv activé) :
    python scripts/agenda.py                          # les 7 prochains jours
    python scripts/agenda.py --jour 2026-11-20        # une journée
    python scripts/agenda.py --supprimer ID           # retire un événement et recalcule sa journée
    python scripts/agenda.py --replanifier 2026-11-20 # recalcule les trajets d'une journée (ex. après un changement de domicile)
    python scripts/agenda.py --souple ID              # la durée de l'événement peut s'ajuster aux trajets
    python scripts/agenda.py --fixe ID                # on arrive avant, on repart à la fin
    python scripts/agenda.py --synchroniser           # Google Agenda : lit l'agenda principal, envoie vers « Guideo »
    python scripts/agenda.py --lieux                  # apprendre les lieux des rendez-vous qui n'en ont pas

À chaque modification, data/agenda/guideo.ics est réécrit : importe-le (ou abonne-toi) dans ton agenda.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

try:
    import guideo  # noqa: F401
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from guideo.agenda import Agenda, Parametres, planifier_jour
from guideo.config import load_settings
from guideo.memoire import Memoire, charger_connaissances
from guideo.memoire.memoire import JOURS
from guideo.trajets import Point, calculateur_par_defaut

DATA = load_settings().data_dir
AGENDA, ICS, MEMOIRE = DATA / "agenda" / "agenda.json", DATA / "agenda" / "guideo.ics", DATA / "memoire" / "memoire.json"


def afficher_jour(agenda: Agenda, jour: date) -> None:
    evts = agenda.du_jour(jour)
    if not evts:
        return
    print(f"\n{JOURS[jour.weekday()].capitalize()} {jour:%d/%m}")
    for e in evts:
        if e.aller:
            print(f"   {e.aller.depart:%H:%M}  ↳ trajet depuis {e.aller.origine.nom} ({e.aller.duree_min} min, {e.aller.resume})"
                  + (f" — {e.aller.note}" if e.aller.note else ""))
        fin = f"–{e.fin_effective:%H:%M}" if e.fin or e.fin_ajustee else ""
        ajuste = (f" (prévu {e.debut:%H:%M}–{e.fin_ou_estimee:%H:%M})" if e.debut_ajuste or e.fin_ajustee else "")
        genre = "Google" if e.externe else ("souple" if e.souple else "fixe")
        print(f"   {e.debut_effectif:%H:%M}{fin}  {e.titre} · {e.lieu.nom if e.lieu else 'lieu inconnu'}"
              f" · {genre}{ajuste}   [{e.id}]")
        if e.alerte:
            print(f"          /!\\ {e.alerte}")
        if e.retour and (e.retour.destination.id == "domicile"):
            print(f"   {e.retour.depart:%H:%M}  ↳ retour chez toi, arrivée {e.retour.arrivee:%H:%M} ({e.retour.resume})")


_calc = None


def replanifier(agenda: Agenda, jour: date) -> None:
    global _calc
    _calc = _calc or calculateur_par_defaut(load_settings())   # un seul chargement des graphes
    memoire = Memoire(MEMOIRE, lecture_seule=True)
    d = memoire.domicile
    domicile = Point("domicile", "chez toi", d["lat"], d["lon"]) if d else None
    for message in planifier_jour(agenda, jour, _calc, domicile, Parametres.depuis(charger_connaissances().trajets)):
        print(f"   {message}")


def synchroniser_google(agenda: Agenda, interactif: bool = True) -> None:
    from guideo.google_agenda.connexion import service_google
    from guideo.google_agenda.outils import Geocodeur, synchroniser

    dossier = DATA / "google"
    memoire = Memoire(MEMOIRE, lecture_seule=True)
    try:
        service = service_google(dossier, interactif)
    except (FileNotFoundError, PermissionError) as e:
        sys.exit(str(e))
    geocodeur = Geocodeur(memoire, dossier / "lieux.json")
    stats = synchroniser(agenda, service, dossier, geocodeur, lambda jour: replanifier(agenda, jour),
                         deviner=geocodeur.depuis_titre)
    print(f"{datetime.now():%d/%m %H:%M} Google Agenda : {stats['crees']} créé(s), {stats['mis_a_jour']} mis à jour, "
          f"{stats['supprimes']} supprimé(s), {stats['inchanges']} inchangé(s) ; "
          f"{stats['jours_replanifies']} jour(s) replanifié(s) après lecture de ton agenda principal")


def apprendre_lieux(agenda: Agenda) -> bool:
    """Demande où ont lieu les rendez-vous à venir sans lieu, et l'enregistre dans la mémoire.

    Le texte du champ « Lieu » de Google (ou, à défaut, le titre) devient un alias du lieu :
    les prochaines fois, ce rendez-vous (ou un autre au même titre) sera placé tout seul.
    """
    from guideo.interpreteur import geo
    from guideo.interpreteur.recherche_lieu import rechercher as rechercher_lieu
    from guideo.memoire import normaliser

    memoire = Memoire(MEMOIRE)
    d = memoire.domicile
    reference = (d["lat"], d["lon"]) if d else geo.PARIS
    maintenant = datetime.now()
    sans_lieu = sorted((e for e in agenda.evenements if e.lieu is None
                        and maintenant <= e.debut <= maintenant + timedelta(days=14)), key=lambda e: e.debut)
    if not sans_lieu:
        print("Tous les événements des deux prochaines semaines ont un lieu.")
        return False
    appris = passes = 0
    vus = set()
    try:
        for e in sans_lieu:
            texte = e.lieu_google or e.titre
            if normaliser(texte) in vus:
                continue
            vus.add(normaliser(texte))
            origine = f"lieu dans Google : « {e.lieu_google} »" if e.lieu_google else "pas de lieu dans Google"
            print(f"\n« {e.titre} » — {JOURS[e.debut.weekday()]} {e.debut:%d/%m %H:%M} ({origine})")
            entite = _demander_lieu(e, memoire, reference, geo, rechercher_lieu)
            if entite is None:
                print("   → passé")
                passes += 1
                continue
            memoire.ajouter_alias(entite["id"], texte, source="reponse")
            print(f"   [mémoire : « {texte} » = {entite['nom']}]")
            appris += 1
    except (KeyboardInterrupt, EOFError):
        print("\n   [arrêté : ce qui a été appris est gardé]")
    print(f"\n{appris} lieu(x) appris, {passes} rendez-vous passé(s).")
    return appris > 0


def _demander_lieu(e, memoire, reference, geo, rechercher_lieu) -> Optional[dict]:
    """Demande le lieu jusqu'à le trouver. Entrée (réponse vide) passe ce rendez-vous : renvoie None."""
    from guideo.interpreteur.recherche_lieu import decouper

    while True:
        rep = input("   Où ? (ex. « clinique vet16 près de la Muette », un lieu connu, une adresse ;"
                    " Entrée pour passer) > ").strip()
        if not rep:
            return None
        connus = [x for x in memoire.chercher(rep, types=("lieux", "contacts", "zones")) if x.get("lat") is not None]
        if connus:
            return connus[0]
        candidats, centre = rechercher_lieu(rep, memoire, indice=e.titre)
        if not candidats and any(ch.isdigit() for ch in rep):  # dernier recours : une adresse précise
            candidats = [c for c in geo.classer(geo.candidats_ign(rep, index=("address",), limite=5), reference)
                         if c["km"] <= geo.DISTANCE_MAX_KM]
            centre = "chez toi"
        candidats = candidats[:8]
        if not candidats:
            print("   Rien trouvé : précise le quartier (« ... près de la Muette ») ou donne l'adresse.")
            continue
        for i, c in enumerate(candidats, 1):
            print(f"     {i}. {c['nom']} — {c['adresse'][:60]} ({c['km']:.1f} km de {centre})")
        choix = input("   numéro (Entrée : aucun, pour réessayer autrement) > ").strip()
        if not choix.isdigit() or not 1 <= int(choix) <= len(candidats):
            continue
        c = candidats[int(choix) - 1]
        nom = input(f"   Nom à retenir [{c['nom']}] > ").strip() or c["nom"]
        lieu = memoire.ajouter_lieu(nom, "autre", c["lat"], c["lon"], adresse=c["adresse"], source="reponse")
        quoi = decouper(rep)[0]  # « clinique vet16 » : servira aussi quand tu le diras à l'oral
        if quoi:
            memoire.ajouter_alias(lieu["id"], quoi, source="reponse")
        return lieu


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jour", type=date.fromisoformat)
    parser.add_argument("--supprimer", metavar="ID")
    parser.add_argument("--replanifier", type=date.fromisoformat, metavar="JOUR")
    parser.add_argument("--souple", metavar="ID")
    parser.add_argument("--fixe", metavar="ID")
    parser.add_argument("--synchroniser", action="store_true", help="synchronise avec Google Agenda")
    parser.add_argument("--silencieux", action="store_true", help="n'affiche pas l'agenda (tâche planifiée)")
    parser.add_argument("--lieux", action="store_true", help="apprendre les lieux des rendez-vous qui n'en ont pas")
    args = parser.parse_args()
    agenda = Agenda(AGENDA)

    if args.supprimer:
        evt = agenda.supprimer(args.supprimer)
        print(f"Supprimé : {evt.titre} ({evt.debut:%d/%m %H:%M})")
        replanifier(agenda, evt.debut.date())
        args.jour = evt.debut.date()
    for id_, souple in ((args.souple, True), (args.fixe, False)):
        if id_:
            evt = agenda.trouver(id_)
            limites = charger_connaissances().souplesse(evt.activite)
            evt.souple = souple
            evt.prolonger_max_min = (limites["prolonger_max_min"] or 30) if souple else 0
            evt.ecourter_max_min = (limites["ecourter_max_min"] or 30) if souple else 0
            print(f"{evt.titre} : {'souple' if souple else 'fixe'}")
            args.replanifier = evt.debut.date()
    if args.replanifier:
        replanifier(agenda, args.replanifier)
        args.jour = args.replanifier
    if args.supprimer or args.replanifier:
        agenda.sauver()
        agenda.exporter_ics(ICS)
        print(f"[{ICS} mis à jour]")
    if args.lieux and apprendre_lieux(agenda):
        args.synchroniser = True   # replace les rendez-vous avec les lieux appris, puis recalcule
    if args.synchroniser or ((args.supprimer or args.replanifier) and (DATA / "google" / "token.json").exists()):
        synchroniser_google(agenda, interactif=not args.silencieux)
        agenda.sauver()
        agenda.exporter_ics(ICS)
    if args.silencieux:
        return

    jours = [args.jour] if args.jour else [date.today() + timedelta(days=i) for i in range(7)]
    for jour in jours:
        afficher_jour(agenda, jour)
    if not any(agenda.du_jour(j) for j in jours):
        print("Rien de prévu." if args.jour else "Rien de prévu dans les 7 prochains jours.")


if __name__ == "__main__":
    main()
