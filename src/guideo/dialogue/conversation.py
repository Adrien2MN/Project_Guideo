"""La conversation de Guideo : phrase -> questions -> proposition -> agenda et trajets.

Partagée par la console (scripts/test_interpreteur.py) et le serveur de l'application (guideo.api) :
toutes les questions et tous les messages passent par guideo.dialogue.es.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from guideo.agenda import Agenda, Evenement, Parametres, planifier_jour
from guideo.agenda.planification import photographier, trajets_modifies
from guideo.interpreteur import Analyse, Manque, analyser, appliquer_horaire, completer, expliquer
from guideo.interpreteur import cinema as cine
from guideo.interpreteur import geo
from guideo.interpreteur.comprendre import MODELE, comprendre
from guideo.interpreteur.recherche_lieu import rechercher as rechercher_lieu
from guideo.interpreteur.texte import date_dite
from guideo.memoire import Connaissances, Memoire, normaliser
from guideo.memoire.memoire import JOURS
from guideo.trajets import Point, calculateur_par_defaut

from . import es

NOMS_ACTIVITES = {"soiree": "Soirée", "rendez-vous": "Rendez-vous", "cinema": "Cinéma"}


@dataclass
class Contexte:
    """Tout ce dont la conversation a besoin, créé une fois au démarrage (console ou serveur)."""
    memoire: Memoire
    connaissances: Connaissances
    source: object                       # source des séances de cinéma
    data: Path                           # dossier data/ du projet
    modele: str = MODELE
    comprendre_fn: Optional[Callable] = None
    calc: object = None                  # calculateur de trajets (créé à la première demande)
    google: bool = True                  # synchroniser avec Google Agenda si l'accord existe
    _synchro: object = field(default=None, repr=False)
    _geocodeur: object = field(default=None, repr=False)

    @property
    def agenda_chemin(self) -> Path:
        return self.data / "agenda" / "agenda.json"

    @property
    def ics(self) -> Path:
        return self.data / "agenda" / "guideo.ics"

    @property
    def journal_geo(self) -> Path:
        return self.data / "geocodage_journal.jsonl"

    def comprendre(self, phrase: str):
        return (self.comprendre_fn or (lambda p: comprendre(p, self.modele)))(phrase)

    def calculateur(self):
        """Créé une seule fois : charger les graphes des rues prend quelques secondes."""
        if self.calc is None:
            from guideo.config import load_settings
            es.dire("   [préparation du calcul d'itinéraires...]")
            self.calc = calculateur_par_defaut(load_settings())
        return self.calc

    def synchro_google(self):
        """La synchronisation Google, seulement si tu l'as déjà autorisée (data/google/token.json)."""
        dossier = self.data / "google"
        if self.google and self._synchro is None and (dossier / "token.json").exists():
            try:
                from guideo.google_agenda import Synchro
                from guideo.google_agenda.connexion import service_google
                from guideo.google_agenda.outils import Geocodeur
                self._synchro = Synchro(service_google(dossier, interactif=False), dossier)
                self._geocodeur = Geocodeur(self.memoire, dossier / "lieux.json")
            except Exception as e:
                es.dire(f"   [Google Agenda indisponible : {e}]")
                return None
        return self._synchro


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
        es.dire("   Adresse introuvable.")
        return None
    if len(candidats) == 1 or candidats[0]["score"] > 0.85:
        return candidats[0] if es.oui(f"C'est bien : {candidats[0]['nom']} ?") else None
    i = es.choix("Laquelle ?", [f"{c['nom']} ({c['km']:.1f} km)" for c in candidats[:5]])
    return None if i is None else candidats[i]


def demander_domicile(ctx: Contexte) -> None:
    es.dire("\n   Je ne connais pas encore ton adresse. Elle sert de point de départ et à choisir\n"
            "   le bon lieu parmi les homonymes. Elle reste sur ton ordinateur (data/memoire).")
    adresse = es.texte("Ton adresse (Entrée pour passer)")
    if adresse:
        c = chercher_adresse(adresse, ctx.memoire)
        if c:
            ctx.memoire.definir_domicile(c["nom"], c["lat"], c["lon"], source="reponse")
            es.dire("   [mémoire : domicile enregistré]")


def nouveau_lieu(a: Analyse, dit: Optional[str], ctx: Contexte) -> bool:
    memoire = ctx.memoire
    recherche = es.texte(f"Comment s'appelle ce lieu, ou son adresse ?{f' [{dit}]' if dit else ''}") or dit
    if not recherche:
        return False
    # Le nom cherché autour du quartier dit (ou de chez toi), et tous les lieux de la même catégorie
    candidats, centre = rechercher_lieu(recherche, memoire, indice=f"{a.activite} {a.titre}")
    if not candidats and any(ch.isdigit() for ch in recherche):  # dernier recours : une adresse précise
        candidats = [c for c in geo.classer(geo.candidats_ign(recherche, index=("address",), limite=5),
                                            reference(memoire)) if c["km"] <= geo.DISTANCE_MAX_KM]
        centre = "chez toi"
    candidats = candidats[:8]
    if not candidats:
        es.dire("   Rien trouvé : précise le quartier ou donne l'adresse.")
        return False
    i = es.choix("Lequel ?", [f"{c['nom']} — {c['adresse'][:60]} ({c['km']:.1f} km de {centre})" for c in candidats])
    geo.journaliser(ctx.journal_geo, recherche, candidats, None if i is None else candidats[i], par="utilisateur")
    if i is None:
        return False
    c = candidats[i]
    nom = es.texte(f"Nom à retenir [{c['nom']}]") or c["nom"]
    # Alias : les mots dits pour désigner le lieu, pas une adresse tapée pour le chercher
    alias = list({normaliser(x): x for x in (dit, recherche)
                  if x and normaliser(x) != normaliser(nom) and not any(ch.isdigit() for ch in x)}.values())
    lieu = memoire.ajouter_lieu(nom, a.activite, c["lat"], c["lon"], adresse=c["adresse"],
                                alias=alias, source="reponse")
    es.dire(f"   [mémoire : nouveau lieu « {nom} » ({a.activite})"
            + (f", aussi appelé {', '.join(repr(x) for x in alias)}" if alias else "") + "]")
    a.fixer("lieu_id", lieu["id"], "réponse")
    return True


def adresse_contact(prenom: str, memoire: Memoire) -> Optional[dict]:
    adresse = es.texte(f"Où habite {prenom} ? (adresse, ou Entrée pour ne pas la donner)")
    return chercher_adresse(adresse, memoire) if adresse else None


# ============================================================================ questions
def traiter(m: Manque, a: Analyse, ctx: Contexte, maintenant: datetime) -> bool:
    """Pose la question `m` et enregistre la réponse. False si l'utilisateur ne répond pas."""
    memoire = ctx.memoire
    if m.champ == "date":
        rep = es.texte(m.question)
        jour = date_dite(rep, maintenant)
        if jour is None:
            return False
        a.fixer("date", jour.isoformat(), "réponse")
        appliquer_horaire(a, rep)
        return True

    if m.champ == "heure":
        rep = es.texte(m.question)
        return bool(rep) and appliquer_horaire(a, rep)

    if m.champ in ("film", "zone"):
        rep = es.texte(m.question)
        if rep:
            a.fixer(m.champ, rep, "réponse")
        return bool(rep)

    if m.champ in ("lieu_choix", "lieu"):
        options = [memoire.entite(i) for i in m.options]
        if options:
            question = m.question if m.champ == "lieu_choix" else f"{m.question} L'un de ceux-là ?"
            i = es.choix(question, [o["nom"] for o in options] + ["un autre lieu"])
            if i is None:
                return False
            if i < len(options):
                a.fixer("lieu_id", options[i]["id"], "réponse")
                return True
        else:
            es.dire(f"   ? {m.question}")
        return nouveau_lieu(a, m.texte, ctx)

    if m.champ == "contact_choix":
        options = [memoire.entite(i) for i in m.options]
        i = es.choix(m.question, [f"{o['nom']} ({o.get('adresse') or 'adresse inconnue'})" for o in options])
        if i is None:
            return False
        a.fixer("lieu_id", options[i]["id"], "réponse")
        return True

    if m.champ == "contact":
        es.dire(f"   Je ne connais pas encore {m.texte}.")
        c = adresse_contact(m.texte, memoire)
        contact = memoire.ajouter_contact(m.texte, adresse=c and c["nom"], lat=c and c["lat"], lon=c and c["lon"],
                                          source="reponse")
        es.dire(f"   [mémoire : nouveau contact « {m.texte} »{'' if c else ' (sans adresse : pas de trajet possible)'}]")
        a.fixer("lieu_id", contact["id"], "réponse")
        return True

    if m.champ == "contact_adresse":
        contact = memoire.entite(m.options[0])
        c = adresse_contact(contact["nom"], memoire)
        if not c:
            return False
        memoire.modifier(contact["id"], adresse=c["nom"], lat=c["lat"], lon=c["lon"], source="reponse")
        es.dire(f"   [mémoire : adresse de {contact['nom']} enregistrée]")
        return True

    if m.champ == "domicile":
        demander_domicile(ctx)
        return memoire.domicile is not None

    return False


def poser_questions(a: Analyse, ctx: Contexte, maintenant: datetime) -> None:
    refusees: set[str] = set()
    for _ in range(10):
        restantes = [m for m in a.manques if m.champ not in refusees]
        if not restantes:
            return
        if not traiter(restantes[0], a, ctx, maintenant):
            refusees.add(restantes[0].champ)
        completer(a, ctx.memoire, ctx.connaissances)


# ============================================================================ apprentissage
def proposer_alias(mot: Optional[str], entite_id: Optional[str], memoire: Memoire) -> None:
    """Le mot dit ne désignait pas encore ce lieu / ce contact : on propose de le retenir."""
    entite = memoire.entite(entite_id) if entite_id else None
    if not mot or entite is None or entite_id == "domicile" or normaliser(mot) in Memoire.textes(entite):
        return
    if es.oui(f"Retenir que « {mot} » = {entite['nom']} ?"):
        memoire.ajouter_alias(entite_id, mot, source="choix")
        es.dire(f"   [mémoire : « {mot} » ajouté pour {entite['nom']}]")


def enregistrer(a: Analyse, ctx: Contexte) -> None:
    memoire = ctx.memoire
    debut = datetime.fromisoformat(a.debut)
    fin = datetime.fromisoformat(a.fin) if a.fin else None
    corrige = "correction" in a.origines.values()
    obs = memoire.observer(a.activite, a.lieu_id, debut, fin, plage=ctx.connaissances.plage_de(a.heure_debut),
                           source="correction" if corrige else "confirmation")
    memoire.marquer_utilise(a.lieu_id)
    duree = f", {obs['duree_min']} min" if obs["duree_min"] else ""
    es.dire(f"   [mémoire : {a.activite} le {obs['jour']} à {obs['debut']}{duree} ({obs['source']})]")
    if a.lieu_id and a.lieu_id.startswith("contact_"):
        proposer_alias(a.chez, a.lieu_id, memoire)
    else:
        proposer_alias(a.zone, a.lieu_id, memoire)
    ajouter_a_l_agenda(a.titre or a.activite.capitalize(), a.activite, debut, fin,
                       point_memoire(memoire, a.lieu_id), ctx)


ACTIONS = ["Valider", "Changer l'horaire", "Changer le lieu", "Annuler"]


def valider(a: Analyse, ctx: Contexte, maintenant: datetime) -> None:
    memoire = ctx.memoire
    while True:
        if a.debut is None:
            es.dire("   Je n'ai pas de quoi proposer un créneau (jour ou heure manquant).")
            return
        pourquoi = expliquer(a, memoire)
        es.dire(f"\n   → {resume(a, memoire)}" + (f"\n     ({pourquoi})" if pourquoi else ""))
        es.montrer("proposition", {"titre": a.titre, "activite": a.activite, "lieu": nom_lieu(memoire, a.lieu_id),
                                   "debut": a.debut, "fin": a.fin, "explication": pourquoi})
        action = es.choix("Je l'ajoute à ton agenda ?", ACTIONS, defaut=0, aucun=False)
        if action in (None, 0):
            enregistrer(a, ctx)
            return
        if action == 3:
            es.dire("   Annulé, rien n'est enregistré.")
            return
        if action == 1:
            heures = es.texte("Nouvel horaire (ex. 19h30, de 19h à 21h30)")
            if appliquer_horaire(a, heures, origine="correction"):
                completer(a, memoire, ctx.connaissances)
        elif action == 2:
            a.origines.pop("lieu_id", None)
            categorie = [l["id"] for l in memoire.lieux(a.activite)]
            if traiter(Manque("lieu", "Où ça ?", categorie, a.zone), a, ctx, maintenant):
                a.origines["lieu_id"] = "correction"
            completer(a, memoire, ctx.connaissances)


def cinema(a: Analyse, ctx: Contexte, maintenant: datetime, apprendre: bool) -> None:
    memoire, source = ctx.memoire, ctx.source
    choisi = cine.resoudre_cinema(a, source, memoire, ctx.connaissances, maintenant, es.choix, ctx.journal_geo,
                                  demander_texte=es.texte if apprendre else None)
    if choisi is None:
        return
    s = choisi.seance
    es.dire(f"\n   → {s.film} ({s.version}) · {s.cinema.nom} · {JOURS[s.debut.weekday()]} {s.debut:%d/%m}"
            f" · {s.debut:%H:%M} → {choisi.fin:%H:%M}")
    es.montrer("proposition", {"titre": f"{s.film} ({s.version})", "activite": "cinema", "lieu": s.cinema.nom,
                               "debut": s.debut.isoformat(timespec="minutes"),
                               "fin": choisi.fin.isoformat(timespec="minutes"), "explication": None})
    if not apprendre or not es.oui("Valider ?"):
        return
    ref = cine.ref_cinema(source, s.cinema)
    lieu = memoire.lieu_par_ref(ref) or memoire.ajouter_lieu(
        s.cinema.nom, "cinema", s.cinema.lat, s.cinema.lon, adresse=s.cinema.adresse, ref=ref, source="choix")
    nouvelle_zone = not memoire.chercher(choisi.zone, types=("zones",))
    if nouvelle_zone:
        memoire.ajouter_zone(choisi.zone, *choisi.zone_pos, source="confirmation")
    memoire.observer("cinema", lieu["id"], s.debut, choisi.fin, plage=ctx.connaissances.plage_de(f"{s.debut:%H:%M}"))
    memoire.marquer_utilise(lieu["id"])
    es.dire(f"   [mémoire : séance à {lieu['nom']} enregistrée"
            + (f" ; zone « {choisi.zone} » retenue" if nouvelle_zone else "") + "]")
    ajouter_a_l_agenda(f"{s.film} ({s.version})", "cinema", s.debut, choisi.fin, point_memoire(memoire, lieu["id"]), ctx)


# ============================================================================ agenda et trajets
def point_memoire(memoire: Memoire, lieu_id: Optional[str]) -> Optional[Point]:
    e = memoire.entite(lieu_id) if lieu_id else None
    if e is None or e.get("lat") is None:
        return None
    return Point(lieu_id, nom_lieu(memoire, lieu_id) if lieu_id != "domicile" else "chez toi", e["lat"], e["lon"])


def point_domicile(memoire: Memoire) -> Optional[Point]:
    d = memoire.domicile
    return Point("domicile", "chez toi", d["lat"], d["lon"]) if d else None


def ajouter_a_l_agenda(titre: str, activite: str, debut: datetime, fin: Optional[datetime],
                       lieu: Optional[Point], ctx: Contexte) -> None:
    """Ajoute l'événement, recalcule les trajets de la journée et affiche ce qui en découle."""
    memoire, connaissances = ctx.memoire, ctx.connaissances
    agenda = Agenda(ctx.agenda_chemin)
    jour = debut.date()
    synchro = ctx.synchro_google()
    if synchro:  # niveau 2 : les rendez-vous du jour dans ton agenda Google comptent aussi
        try:
            debut_jour = datetime.combine(jour, datetime.min.time())
            from guideo.google_agenda import importer_externes
            importer_externes(agenda, synchro.lire_principal(debut_jour, debut_jour + timedelta(days=1)),
                              debut_jour, debut_jour + timedelta(days=1), ctx._geocodeur, ctx._geocodeur.depuis_titre)
        except Exception as e:
            es.dire(f"   [lecture de Google Agenda impossible : {e}]")
            synchro = None
    avant = photographier(agenda, jour)
    evt = agenda.ajouter(Evenement(titre, activite, debut, fin, lieu, **connaissances.souplesse(activite)))
    ajustes_avant = {e.id: (e.debut_effectif, e.fin_effective) for e in agenda.du_jour(jour)}
    for message in planifier_jour(agenda, jour, ctx.calculateur(), point_domicile(memoire),
                                  Parametres.depuis(connaissances.trajets)):
        es.dire(f"   {message}")
    agenda.sauver()
    agenda.exporter_ics(ctx.ics)

    for sens, t in (("Aller ", evt.aller), ("Retour", evt.retour)):
        if t:
            es.dire(f"   {sens} : {t.ligne()}" + (f"\n            ({t.note})" if t.note else ""))
    if evt.alerte:
        es.dire(f"   /!\\ {evt.alerte}")
    if evt.debut_ajuste:
        es.dire(f"   « {evt.titre} » commencera vers {evt.debut_ajuste:%H:%M} (activité souple)")
    for e in agenda.du_jour(jour):
        if e.id != evt.id and ajustes_avant.get(e.id) != (e.debut_effectif, e.fin_effective):
            es.dire(f"   Changé : « {e.titre} » se fera de {e.debut_effectif:%H:%M} à {e.fin_effective:%H:%M}"
                    f" (prévu {e.debut:%H:%M}–{e.fin_ou_estimee:%H:%M})")
    for e, sens, t in trajets_modifies(avant, agenda, jour):
        if e.id != evt.id:
            es.dire(f"   Changé : {sens} de « {e.titre} » → {t.ligne()}")
    es.montrer("evenement", evt.en_dict())
    es.dire(f"   [agenda : ajouté ; {ctx.ics} mis à jour]")
    if synchro:
        try:
            st = synchro.envoyer(agenda)
            es.dire(f"   [Google Agenda : {st['crees']} créé(s), {st['mis_a_jour']} mis à jour, "
                    f"{st['supprimes']} supprimé(s)]")
        except Exception as e:
            es.dire(f"   [envoi vers Google Agenda impossible : {e} ; relance plus tard « agenda.py --synchroniser »]")


# ============================================================================ une phrase
def traiter_phrase(phrase: str, ctx: Contexte, apprendre: bool = True, maintenant: Optional[datetime] = None) -> None:
    maintenant = maintenant or datetime.now()
    a = analyser(phrase, maintenant, ctx.memoire, ctx.connaissances, ctx.comprendre)
    compris = {k: v for k, v in a.en_dict().items()
               if v not in (None, [], {}, "") and k in ("activite", "zone", "chez", "avec", "film", "date", "plage", "lieu_id")}
    es.dire(f"   compris : {compris}")
    if not apprendre:
        es.dire(f"   → {resume(a, ctx.memoire)}" + (f"\n   ? {a.question}" if a.question else ""))
        if a.activite == "cinema" and not a.manques:
            cinema(a, ctx, maintenant, apprendre=False)
        return
    poser_questions(a, ctx, maintenant)
    if a.activite == "cinema":
        cinema(a, ctx, maintenant, apprendre=True)
    else:
        valider(a, ctx, maintenant)
