"""Interpréteur Guideo en console : phrase -> événement, avec une mémoire qui apprend.

Prérequis (dans le venv du projet, depuis la racine) :
    pip install -e ".[interpreteur]"
Ollama doit tourner, avec le modèle téléchargé.

Utilisation :
    python scripts/test_interpreteur.py --discuter          # dialogue : la mémoire se remplit au fil des réponses
    python scripts/test_interpreteur.py -p "je grimpe ce soir"   # une phrase, mémoire en lecture seule
Options :
    --faux                 séances de cinéma factices (sans Allociné)
    --memoire CHEMIN       autre fichier mémoire (défaut : data/memoire/memoire.json)
    --modele NOM           autre modèle Ollama

Tout ce que Guideo apprend est dans data/memoire/memoire.json (lisible, modifiable),
et chaque modification est tracée dans data/memoire/journal.jsonl.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

try:
    import guideo  # noqa: F401
except ImportError:  # projet pas installé avec pip install -e : on ajoute src/ au chemin
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from guideo.agenda import Agenda, Evenement, Parametres, planifier_jour
from guideo.agenda.planification import photographier, trajets_modifies
from guideo.config import load_settings
from guideo.interpreteur import Analyse, Manque, analyser, appliquer_horaire, completer, expliquer
from guideo.interpreteur import cinema as cine
from guideo.interpreteur import geo
from guideo.interpreteur.comprendre import MODELE, comprendre
from guideo.interpreteur.recherche_lieu import rechercher as rechercher_lieu
from guideo.interpreteur.texte import date_dite
from guideo.memoire import Memoire, charger_connaissances, normaliser
from guideo.memoire.memoire import JOURS
from guideo.trajets import Point, calculateur_par_defaut

DATA = load_settings().data_dir
JOURNAL_GEO = DATA / "geocodage_journal.jsonl"
AGENDA = DATA / "agenda" / "agenda.json"
ICS = DATA / "agenda" / "guideo.ics"
NOMS_ACTIVITES = {"soiree": "Soirée", "rendez-vous": "Rendez-vous", "cinema": "Cinéma"}


# ============================================================================ saisie console
def texte(question: str) -> str:
    return input(f"   {question} > ").strip()


def oui(question: str, defaut: bool = True) -> bool:
    rep = texte(f"{question} [{'O/n' if defaut else 'o/N'}]").lower()
    return defaut if not rep else rep.startswith("o")


def choix(question: str, options: list[str]) -> Optional[int]:
    """Question à choix : renvoie l'index choisi, ou None pour 'aucun'."""
    print(f"\n   ? {question}")
    for i, o in enumerate(options, 1):
        print(f"     {i}. {o}")
    print("     0. aucun (ou Entrée)")
    while True:
        rep = texte("numéro") or "0"
        if rep.isdigit() and 0 <= int(rep) <= len(options):
            return int(rep) - 1 if int(rep) else None
        print("   (tape un numéro)")


# ============================================================================ affichage
def nom_lieu(memoire: Memoire, lieu_id: Optional[str]) -> str:
    if not lieu_id:
        return "lieu inconnu"
    e = memoire.entite(lieu_id)
    if e is None:
        return lieu_id
    return f"chez {e['nom']}" if lieu_id.startswith("contact_") else e["nom"]


def resume(a: Analyse, memoire: Memoire) -> str:
    morceaux = [a.titre or NOMS_ACTIVITES.get(a.activite, a.activite.capitalize()), nom_lieu(memoire, a.lieu_id)]
    if a.date:
        d = date.fromisoformat(a.date)
        morceaux.append(f"{JOURS[d.weekday()]} {d:%d/%m}")
    if a.debut:
        morceaux.append(f"{a.heure_debut} → {a.heure_fin}" if a.heure_fin else f"à {a.heure_debut}")
    return " · ".join(morceaux)


# ============================================================================ géocodage interactif
def reference(memoire: Memoire) -> tuple[float, float]:
    d = memoire.domicile
    return (d["lat"], d["lon"]) if d else geo.PARIS


def chercher_adresse(adresse: str, memoire: Memoire) -> Optional[dict]:
    candidats = geo.classer(geo.candidats_ign(adresse, index=("address",), limite=5), reference(memoire))
    if not candidats:
        print("   Adresse introuvable.")
        return None
    if len(candidats) == 1 or candidats[0]["score"] > 0.85:
        return candidats[0] if oui(f"C'est bien : {candidats[0]['nom']} ?") else None
    i = choix("Laquelle ?", [f"{c['nom']} ({c['km']:.1f} km)" for c in candidats[:5]])
    return None if i is None else candidats[i]


def demander_domicile(memoire: Memoire) -> None:
    print("\n   Je ne connais pas encore ton adresse. Elle sert de point de départ et à choisir")
    print("   le bon lieu parmi les homonymes. Elle reste sur ton ordinateur (data/memoire).")
    adresse = texte("Ton adresse (Entrée pour passer)")
    if adresse:
        c = chercher_adresse(adresse, memoire)
        if c:
            memoire.definir_domicile(c["nom"], c["lat"], c["lon"], source="reponse")
            print("   [mémoire : domicile enregistré]")


def nouveau_lieu(a: Analyse, dit: Optional[str], memoire: Memoire) -> bool:
    recherche = texte(f"Comment s'appelle ce lieu, ou son adresse ?{f' [{dit}]' if dit else ''}") or dit
    if not recherche:
        return False
    # « clinique vet16 près de la Muette » : le nom cherché autour du quartier dit (ou de chez toi),
    # et tous les lieux de la même catégorie autour, au cas où le nom serait mal écrit
    candidats, centre = rechercher_lieu(recherche, memoire, indice=f"{a.activite} {a.titre}")
    if not candidats and any(ch.isdigit() for ch in recherche):  # dernier recours : une adresse précise (avec un numéro)
        candidats = [c for c in geo.classer(geo.candidats_ign(recherche, index=("address",), limite=5),
                                            reference(memoire)) if c["km"] <= geo.DISTANCE_MAX_KM]
        centre = "chez toi"
    candidats = candidats[:8]
    if not candidats:
        print("   Rien trouvé : précise le quartier (« ... près de la Muette ») ou donne l'adresse.")
        return False
    i = choix("Lequel ?", [f"{c['nom']} — {c['adresse'][:60]} ({c['km']:.1f} km de {centre})" for c in candidats])
    geo.journaliser(JOURNAL_GEO, recherche, candidats, None if i is None else candidats[i], par="utilisateur")
    if i is None:
        return False
    c = candidats[i]
    nom = texte(f"Nom à retenir [{c['nom']}]") or c["nom"]
    # Alias : les mots dits pour désigner le lieu, pas une adresse tapée pour le chercher
    alias = list({normaliser(x): x for x in (dit, recherche)
                  if x and normaliser(x) != normaliser(nom) and not any(c.isdigit() for c in x)}.values())
    lieu = memoire.ajouter_lieu(nom, a.activite, c["lat"], c["lon"], adresse=c["adresse"],
                                alias=alias, source="reponse")
    print(f"   [mémoire : nouveau lieu « {nom} » ({a.activite})"
          + (f", aussi appelé {', '.join(repr(x) for x in alias)}" if alias else "") + "]")
    a.fixer("lieu_id", lieu["id"], "réponse")
    return True


def adresse_contact(prenom: str, memoire: Memoire) -> Optional[dict]:
    adresse = texte(f"Où habite {prenom} ? (adresse, ou Entrée pour ne pas la donner)")
    return chercher_adresse(adresse, memoire) if adresse else None


# ============================================================================ questions
def traiter(m: Manque, a: Analyse, memoire: Memoire, maintenant: datetime) -> bool:
    """Pose la question `m` et enregistre la réponse. False si l'utilisateur ne répond pas."""
    if m.champ == "date":
        rep = texte(m.question)
        jour = date_dite(rep, maintenant)
        if jour is None:
            return False
        a.fixer("date", jour.isoformat(), "réponse")
        appliquer_horaire(a, rep)
        return True

    if m.champ == "heure":
        rep = texte(m.question)
        return bool(rep) and appliquer_horaire(a, rep)

    if m.champ in ("film", "zone"):
        rep = texte(m.question)
        if rep:
            a.fixer(m.champ, rep, "réponse")
        return bool(rep)

    if m.champ in ("lieu_choix", "lieu"):
        options = [memoire.entite(i) for i in m.options]
        if options:
            question = m.question if m.champ == "lieu_choix" else f"{m.question} L'un de ceux-là ?"
            i = choix(question, [o["nom"] for o in options] + ["un autre lieu"])
            if i is None:
                return False
            if i < len(options):
                a.fixer("lieu_id", options[i]["id"], "réponse")
                return True
        else:
            print(f"   ? {m.question}")
        return nouveau_lieu(a, m.texte, memoire)

    if m.champ == "contact_choix":
        options = [memoire.entite(i) for i in m.options]
        i = choix(m.question, [f"{o['nom']} ({o.get('adresse') or 'adresse inconnue'})" for o in options])
        if i is None:
            return False
        a.fixer("lieu_id", options[i]["id"], "réponse")
        return True

    if m.champ == "contact":
        print(f"   Je ne connais pas encore {m.texte}.")
        c = adresse_contact(m.texte, memoire)
        contact = memoire.ajouter_contact(m.texte, adresse=c and c["nom"], lat=c and c["lat"], lon=c and c["lon"],
                                          source="reponse")
        print(f"   [mémoire : nouveau contact « {m.texte} »{'' if c else ' (sans adresse : pas de trajet possible)'}]")
        a.fixer("lieu_id", contact["id"], "réponse")
        return True

    if m.champ == "contact_adresse":
        contact = memoire.entite(m.options[0])
        c = adresse_contact(contact["nom"], memoire)
        if not c:
            return False
        memoire.modifier(contact["id"], adresse=c["nom"], lat=c["lat"], lon=c["lon"], source="reponse")
        print(f"   [mémoire : adresse de {contact['nom']} enregistrée]")
        return True

    if m.champ == "domicile":
        demander_domicile(memoire)
        return memoire.domicile is not None

    return False


def poser_questions(a: Analyse, memoire: Memoire, connaissances, maintenant: datetime) -> None:
    refusees: set[str] = set()
    for _ in range(10):
        restantes = [m for m in a.manques if m.champ not in refusees]
        if not restantes:
            return
        if not traiter(restantes[0], a, memoire, maintenant):
            refusees.add(restantes[0].champ)
        completer(a, memoire, connaissances)


# ============================================================================ apprentissage
def proposer_alias(mot: Optional[str], entite_id: Optional[str], memoire: Memoire) -> None:
    """Le mot dit ne désignait pas encore ce lieu / ce contact : on propose de le retenir."""
    entite = memoire.entite(entite_id) if entite_id else None
    if not mot or entite is None or entite_id == "domicile" or normaliser(mot) in Memoire.textes(entite):
        return
    if oui(f"Retenir que « {mot} » = {entite['nom']} ?"):
        memoire.ajouter_alias(entite_id, mot, source="choix")
        print(f"   [mémoire : « {mot} » ajouté pour {entite['nom']}]")


def enregistrer(a: Analyse, memoire: Memoire, connaissances) -> None:
    debut = datetime.fromisoformat(a.debut)
    fin = datetime.fromisoformat(a.fin) if a.fin else None
    corrige = "correction" in a.origines.values()
    obs = memoire.observer(a.activite, a.lieu_id, debut, fin, plage=connaissances.plage_de(a.heure_debut),
                           source="correction" if corrige else "confirmation")
    memoire.marquer_utilise(a.lieu_id)
    duree = f", {obs['duree_min']} min" if obs["duree_min"] else ""
    print(f"   [mémoire : {a.activite} le {obs['jour']} à {obs['debut']}{duree} ({obs['source']})]")
    if a.lieu_id and a.lieu_id.startswith("contact_"):
        proposer_alias(a.chez, a.lieu_id, memoire)
    else:
        proposer_alias(a.zone, a.lieu_id, memoire)
    ajouter_a_l_agenda(a.titre or a.activite.capitalize(), a.activite, debut, fin,
                       point_memoire(memoire, a.lieu_id), memoire, connaissances)


def valider(a: Analyse, memoire: Memoire, connaissances, maintenant: datetime) -> None:
    while True:
        if a.debut is None:
            print("   Je n'ai pas de quoi proposer un créneau (jour ou heure manquant).")
            return
        print(f"\n   → {resume(a, memoire)}")
        pourquoi = expliquer(a, memoire)
        if pourquoi:
            print(f"     ({pourquoi})")
        rep = texte("Entrée : valider · h : changer l'horaire · l : changer le lieu · n : annuler").lower()
        if rep in ("", "o", "oui"):
            enregistrer(a, memoire, connaissances)
            return
        if rep == "n":
            print("   Annulé, rien n'est enregistré.")
            return
        if rep == "h":
            heures = texte("Nouvel horaire (ex. 19h30, de 19h à 21h30)")
            if appliquer_horaire(a, heures, origine="correction"):
                completer(a, memoire, connaissances)
        elif rep == "l":
            a.origines.pop("lieu_id", None)
            categorie = [l["id"] for l in memoire.lieux(a.activite)]
            if traiter(Manque("lieu", "Où ça ?", categorie, a.zone), a, memoire, maintenant):
                a.origines["lieu_id"] = "correction"
            completer(a, memoire, connaissances)


def cinema(a: Analyse, source, memoire: Memoire, connaissances, maintenant: datetime, apprendre: bool) -> None:
    choisi = cine.resoudre_cinema(a, source, memoire, connaissances, maintenant, choix, JOURNAL_GEO,
                                  demander_texte=texte if apprendre else None)
    if choisi is None:
        return
    s = choisi.seance
    print(f"\n   → {s.film} ({s.version}) · {s.cinema.nom} · {JOURS[s.debut.weekday()]} {s.debut:%d/%m}"
          f" · {s.debut:%H:%M} → {choisi.fin:%H:%M}")
    if not apprendre or not oui("Valider ?"):
        return
    ref = cine.ref_cinema(source, s.cinema)
    lieu = memoire.lieu_par_ref(ref) or memoire.ajouter_lieu(
        s.cinema.nom, "cinema", s.cinema.lat, s.cinema.lon, adresse=s.cinema.adresse, ref=ref, source="choix")
    nouvelle_zone = not memoire.chercher(choisi.zone, types=("zones",))
    if nouvelle_zone:
        memoire.ajouter_zone(choisi.zone, *choisi.zone_pos, source="confirmation")
    memoire.observer("cinema", lieu["id"], s.debut, choisi.fin, plage=connaissances.plage_de(f"{s.debut:%H:%M}"))
    memoire.marquer_utilise(lieu["id"])
    print(f"   [mémoire : séance à {lieu['nom']} enregistrée"
          + (f" ; zone « {choisi.zone} » retenue" if nouvelle_zone else "") + "]")
    ajouter_a_l_agenda(f"{s.film} ({s.version})", "cinema", s.debut, choisi.fin,
                       point_memoire(memoire, lieu["id"]), memoire, connaissances)


# ============================================================================ agenda et trajets
_calculateur = None


def calculateur():
    """Créé une seule fois : charger les graphes des rues prend quelques secondes."""
    global _calculateur
    if _calculateur is None:
        print("   [préparation du calcul d'itinéraires...]")
        _calculateur = calculateur_par_defaut(load_settings())
    return _calculateur


def point_memoire(memoire: Memoire, lieu_id: Optional[str]) -> Optional[Point]:
    e = memoire.entite(lieu_id) if lieu_id else None
    if e is None or e.get("lat") is None:
        return None
    return Point(lieu_id, nom_lieu(memoire, lieu_id) if lieu_id != "domicile" else "chez toi", e["lat"], e["lon"])


def point_domicile(memoire: Memoire) -> Optional[Point]:
    d = memoire.domicile
    return Point("domicile", "chez toi", d["lat"], d["lon"]) if d else None


_synchro = _geocodeur = None


def synchro_google(memoire: Memoire):
    """La synchronisation Google, seulement si tu l'as déjà autorisée (data/google/token.json)."""
    global _synchro, _geocodeur
    dossier = DATA / "google"
    if _synchro is None and (dossier / "token.json").exists():
        try:
            from guideo.google_agenda import Synchro
            from guideo.google_agenda.connexion import service_google
            from guideo.google_agenda.outils import Geocodeur
            _synchro = Synchro(service_google(dossier), dossier)
            _geocodeur = Geocodeur(memoire, dossier / "lieux.json")
        except Exception as e:
            print(f"   [Google Agenda indisponible : {e}]")
            return None
    return _synchro


def ajouter_a_l_agenda(titre: str, activite: str, debut: datetime, fin: Optional[datetime],
                       lieu: Optional[Point], memoire: Memoire, connaissances) -> None:
    """Ajoute l'événement, recalcule les trajets de la journée et affiche ce qui en découle."""
    agenda = Agenda(AGENDA)
    jour = debut.date()
    synchro = synchro_google(memoire)
    if synchro:  # niveau 2 : les rendez-vous du jour dans ton agenda Google comptent aussi
        try:
            debut_jour = datetime.combine(jour, datetime.min.time())
            from guideo.google_agenda import importer_externes
            importer_externes(agenda, synchro.lire_principal(debut_jour, debut_jour + timedelta(days=1)),
                              debut_jour, debut_jour + timedelta(days=1), _geocodeur)
        except Exception as e:
            print(f"   [lecture de Google Agenda impossible : {e}]")
            synchro = None
    avant = photographier(agenda, jour)
    evt = agenda.ajouter(Evenement(titre, activite, debut, fin, lieu, **connaissances.souplesse(activite)))
    ajustes_avant = {e.id: (e.debut_effectif, e.fin_effective) for e in agenda.du_jour(jour)}
    for message in planifier_jour(agenda, jour, calculateur(), point_domicile(memoire),
                                  Parametres.depuis(connaissances.trajets)):
        print(f"   {message}")
    agenda.sauver()
    agenda.exporter_ics(ICS)

    for sens, t in (("Aller ", evt.aller), ("Retour", evt.retour)):
        if t:
            print(f"   {sens} : {t.ligne()}" + (f"\n            ({t.note})" if t.note else ""))
    if evt.alerte:
        print(f"   /!\\ {evt.alerte}")
    if evt.debut_ajuste:
        print(f"   « {evt.titre} » commencera vers {evt.debut_ajuste:%H:%M} (activité souple)")
    for e in agenda.du_jour(jour):
        if e.id != evt.id and ajustes_avant.get(e.id) != (e.debut_effectif, e.fin_effective):
            print(f"   Changé : « {e.titre} » se fera de {e.debut_effectif:%H:%M} à {e.fin_effective:%H:%M}"
                  f" (prévu {e.debut:%H:%M}–{e.fin_ou_estimee:%H:%M})")
    for e, sens, t in trajets_modifies(avant, agenda, jour):
        if e.id != evt.id:
            print(f"   Changé : {sens} de « {e.titre} » → {t.ligne()}")
    print(f"   [agenda : ajouté ; {ICS} mis à jour]")
    if synchro:
        try:
            st = synchro.envoyer(agenda)
            print(f"   [Google Agenda : {st['crees']} créé(s), {st['mis_a_jour']} mis à jour, {st['supprimes']} supprimé(s)]")
        except Exception as e:
            print(f"   [envoi vers Google Agenda impossible : {e} ; relance plus tard « agenda.py --synchroniser »]")


# ============================================================================ programme
def traiter_phrase(phrase: str, memoire: Memoire, connaissances, source, modele: str, apprendre: bool) -> None:
    maintenant = datetime.now()
    a = analyser(phrase, maintenant, memoire, connaissances, lambda p: comprendre(p, modele))
    compris = {k: v for k, v in a.en_dict().items()
               if v not in (None, [], {}, "") and k in ("activite", "zone", "chez", "avec", "film", "date", "plage", "lieu_id")}
    print(f"   compris : {compris}")
    if not apprendre:
        print(f"   → {resume(a, memoire)}" + (f"\n   ? {a.question}" if a.question else ""))
        if a.activite == "cinema" and not a.manques:
            cinema(a, source, memoire, connaissances, maintenant, apprendre=False)
        return
    poser_questions(a, memoire, connaissances, maintenant)
    if a.activite == "cinema":
        cinema(a, source, memoire, connaissances, maintenant, apprendre=True)
    else:
        valider(a, memoire, connaissances, maintenant)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--discuter", action="store_true", help="dialogue : questions, réponses, mémoire qui apprend")
    parser.add_argument("-p", "--phrase", action="append", help="phrase à analyser (répétable), sans rien enregistrer")
    parser.add_argument("--faux", action="store_true", help="séances de cinéma factices au lieu d'Allociné")
    parser.add_argument("--memoire", type=Path, help="fichier mémoire (défaut : data/memoire/memoire.json ; "
                                                      "avec --faux : data/memoire/memoire_test.json)")
    parser.add_argument("--modele", default=MODELE)
    args = parser.parse_args()
    if not args.discuter and not args.phrase:
        parser.error("indique --discuter ou -p \"une phrase\"")

    if args.memoire is None:  # les séances factices ne doivent pas polluer la vraie mémoire
        args.memoire = DATA / "memoire" / ("memoire_test.json" if args.faux else "memoire.json")
    memoire = Memoire(args.memoire, lecture_seule=not args.discuter)
    connaissances = charger_connaissances()
    if args.faux:
        source = cine.SourceFactice()
    elif load_settings().api_cinema_key:
        source = cine.SourceApiCinema(load_settings().api_cinema_key, cache_dir=DATA / "cache" / "api_cinema")
    else:
        source = cine.SourceFactice()
        print("Pas de clé API_CINEMA_KEY dans .env : séances factices.")
    print(f"Mémoire : {args.memoire} — {memoire.resume()}")

    if args.phrase:
        for phrase in args.phrase:
            print(f"\n>>> {phrase}")
            traiter_phrase(phrase, memoire, connaissances, source, args.modele, apprendre=False)
        return

    if memoire.domicile is None:
        demander_domicile(memoire)
    print("\nDis-moi ce que tu vas faire (Entrée pour quitter, « mémoire » pour voir ce que je sais).")
    while True:
        try:
            phrase = input("\nToi > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not phrase:
            break
        if normaliser(phrase) == "memoire":
            print(f"   {memoire.resume()} — détail dans {args.memoire}")
            continue
        traiter_phrase(phrase, memoire, connaissances, source, args.modele, apprendre=True)
    print(f"\nÀ bientôt. Mémoire : {memoire.resume()}")


if __name__ == "__main__":
    main()
