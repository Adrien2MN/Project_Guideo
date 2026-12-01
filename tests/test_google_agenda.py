"""Synchronisation Google Agenda, testée avec un faux Google (aucun appel réseau)."""

from datetime import date, datetime

import pytest

from guideo.agenda import Agenda, Evenement, planifier_jour
from guideo.google_agenda import Synchro, importer_externes
from guideo.google_agenda.outils import synchroniser
from guideo.trajets import Calculateur, Point

MAISON = Point("domicile", "chez toi", 48.8641, 2.2719)
ISSY = Point("escalade_arkose_issy", "Arkose Issy", 48.8265, 2.2641)
UGC = Point("cinema_ugc", "UGC Montparnasse", 48.8436, 2.3245)
JOUR = date(2026, 12, 4)
MAINTENANT = datetime(2026, 12, 1, 14, 0)


def h(heure: str) -> datetime:
    return datetime.combine(JOUR, datetime.strptime(heure, "%H:%M").time())


class ErreurHttp(Exception):
    def __init__(self, statut):
        super().__init__(statut)
        self.resp = type("R", (), {"status": statut})()


class Requete:
    def __init__(self, f):
        self.f = f

    def execute(self):
        return self.f()


class FauxGoogle:
    """Juste ce que Guideo utilise de l'API : calendars().get/insert, events().list/insert/update/delete."""

    def __init__(self):
        self.agendas = {"primary": {}}
        self.supprimes: dict[str, set] = {}
        self.appels: list[str] = []

    def calendars(self):
        faux = self

        class C:
            def get(self, calendarId):
                def f():
                    if calendarId not in faux.agendas:
                        raise ErreurHttp(404)
                    return {"id": calendarId}
                return Requete(f)

            def insert(self, body):
                def f():
                    id_ = f"cal{len(faux.agendas)}@group.calendar.google.com"
                    faux.agendas[id_] = {}
                    return {"id": id_, **body}
                return Requete(f)
        return C()

    def events(self):
        faux = self

        class E:
            def list(self, calendarId, timeMin, singleEvents, maxResults, timeMax=None, pageToken=None):
                return Requete(lambda: {"items": list(faux.agendas[calendarId].values())})

            def insert(self, calendarId, body):
                def f():
                    faux.appels.append("insert")
                    if body["id"] in faux.agendas[calendarId] or body["id"] in faux.supprimes.get(calendarId, set()):
                        raise ErreurHttp(409)
                    faux.agendas[calendarId][body["id"]] = dict(body)
                    return body
                return Requete(f)

            def update(self, calendarId, eventId, body):
                def f():
                    faux.appels.append("update")
                    faux.supprimes.get(calendarId, set()).discard(eventId)
                    faux.agendas[calendarId][eventId] = dict(body)
                    return body
                return Requete(f)

            def delete(self, calendarId, eventId):
                def f():
                    faux.appels.append("delete")
                    del faux.agendas[calendarId][eventId]
                    faux.supprimes.setdefault(calendarId, set()).add(eventId)
                return Requete(f)
        return E()


@pytest.fixture
def google():
    return FauxGoogle()


@pytest.fixture
def agenda(tmp_path):
    return Agenda(tmp_path / "agenda.json")


def guideo_cal(google):
    return next(v for k, v in google.agendas.items() if k != "primary")


def test_envoi_cree_puis_ne_renvoie_rien(google, agenda, tmp_path):
    agenda.ajouter(Evenement("Les Misérables", "cinema", h("17:30"), h("20:44"), UGC))
    planifier_jour(agenda, JOUR, Calculateur(), MAISON)
    s = Synchro(google, tmp_path)
    assert s.envoyer(agenda, MAINTENANT) == {"crees": 3, "mis_a_jour": 0, "supprimes": 0, "inchanges": 0}
    resumes = sorted(e["summary"] for e in guideo_cal(google).values())
    assert resumes == ["Les Misérables", "Trajet → UGC Montparnasse", "Trajet → chez toi"]
    # Deuxième envoi, rien n'a changé : aucun appel d'écriture
    google.appels.clear()
    assert Synchro(google, tmp_path).envoyer(agenda, MAINTENANT)["inchanges"] == 3
    assert google.appels == []
    assert len(google.agendas) == 2                     # l'agenda « Guideo » n'est créé qu'une fois


def test_nouvel_evenement_remplace_les_trajets(google, agenda, tmp_path):
    agenda.ajouter(Evenement("Les Misérables", "cinema", h("17:30"), h("20:44"), UGC))
    planifier_jour(agenda, JOUR, Calculateur(), MAISON)
    Synchro(google, tmp_path).envoyer(agenda, MAINTENANT)
    agenda.ajouter(Evenement("Escalade", "escalade", h("14:00"), h("16:45"), ISSY,
                             souple=True, prolonger_max_min=60, ecourter_max_min=45))
    planifier_jour(agenda, JOUR, Calculateur(), MAISON)
    stats = Synchro(google, tmp_path).envoyer(agenda, MAINTENANT)
    assert stats["supprimes"] == 1                      # l'ancien aller depuis chez toi
    trajets = sorted(e["summary"] for e in guideo_cal(google).values() if e["summary"].startswith("Trajet"))
    assert trajets == ["Trajet → Arkose Issy", "Trajet → UGC Montparnasse", "Trajet → chez toi"]
    # créés : l'escalade, l'aller vers Issy, le direct Issy → UGC ; inchangés : le film et son retour
    assert (stats["crees"], stats["inchanges"]) == (3, 2)


def test_identifiant_deja_utilise_puis_supprime(google, agenda, tmp_path):
    e = agenda.ajouter(Evenement("Rendez-vous", "rendez-vous", h("10:00"), h("11:00"), UGC))
    planifier_jour(agenda, JOUR, Calculateur(), MAISON)
    Synchro(google, tmp_path).envoyer(agenda, MAINTENANT)
    agenda.supprimer(e.id)
    Synchro(google, tmp_path).envoyer(agenda, MAINTENANT)
    assert guideo_cal(google) == {}
    agenda.ajouter(e)                                   # remis : Google refuse l'identifiant (409)
    planifier_jour(agenda, JOUR, Calculateur(), MAISON)
    Synchro(google, tmp_path).envoyer(agenda, MAINTENANT)
    assert any(v["summary"] == "Rendez-vous" for v in guideo_cal(google).values())


def test_ne_supprime_que_ce_que_guideo_a_cree(google, agenda, tmp_path):
    s = Synchro(google, tmp_path)
    cal = s.agenda_id()
    google.agendas[cal]["perso"] = {"id": "perso", "summary": "Ajouté à la main", "start": {}, "end": {}}
    s.envoyer(agenda, MAINTENANT)
    assert "perso" in google.agendas[cal]


def externe(id_, titre, debut, fin, lieu=None, **autres):
    e = {"id": id_, "summary": titre, "start": {"dateTime": f"{JOUR}T{debut}:00+01:00"},
         "end": {"dateTime": f"{JOUR}T{fin}:00+01:00"}, "status": "confirmed", **autres}
    if lieu:
        e["location"] = lieu
    return e


def test_lecture_de_l_agenda_principal(google, agenda, tmp_path):
    google.agendas["primary"] = {
        "a": externe("a", "Dentiste", "15:00", "16:30", "Issy"),
        "b": {"id": "b", "summary": "Anniversaire", "start": {"date": str(JOUR)}, "end": {"date": str(JOUR)}},
        "c": externe("c", "Rappel", "09:00", "09:15", transparency="transparent"),
    }
    lieux = {"Issy": ISSY}
    agenda.ajouter(Evenement("Les Misérables", "cinema", h("17:30"), h("20:44"), UGC))

    def replanifier(jour):
        planifier_jour(agenda, jour, Calculateur(), MAISON)

    stats = synchroniser(agenda, google, tmp_path, lieux.get, replanifier, MAINTENANT)
    dentiste = next(e for e in agenda.evenements if e.externe)
    assert [e.titre for e in agenda.evenements if e.externe] == ["Dentiste"]   # ni toute la journée, ni « disponible »
    assert dentiste.debut == h("15:00") and dentiste.lieu == ISSY and not dentiste.souple
    cine = next(e for e in agenda.evenements if e.titre == "Les Misérables")
    assert cine.aller.origine == ISSY                    # niveau 2 : on part de chez le dentiste
    resumes = [e["summary"] for e in guideo_cal(google).values()]
    assert "Dentiste" not in resumes and "Trajet → Arkose Issy" in resumes   # ses trajets, pas lui
    assert stats["jours_replanifies"] == 1

    # Le rendez-vous est supprimé dans Google : il disparaît de Guideo, le trajet du film repart de chez toi
    del google.agendas["primary"]["a"]
    synchroniser(agenda, google, tmp_path, lieux.get, replanifier, MAINTENANT)
    assert not any(e.externe for e in agenda.evenements)
    assert cine.aller.origine == MAISON


def test_importer_externes_ignore_ce_qui_n_a_pas_change(agenda):
    items = [externe("a", "Dentiste", "15:00", "16:30")]
    debut, fin = datetime(2026, 12, 1), datetime(2026, 12, 15)
    assert importer_externes(agenda, items, debut, fin, lambda t: None) == {JOUR}
    assert importer_externes(agenda, items, debut, fin, lambda t: None) == set()


def test_lieux_appris_et_titres(tmp_path, monkeypatch, agenda):
    from guideo.google_agenda.outils import Geocodeur
    from guideo.interpreteur import geo
    from guideo.memoire import Memoire

    monkeypatch.setattr(geo, "candidats_ign", lambda *a, **k: [])        # l'IGN ne connaît pas « Studio Zen »
    memoire = Memoire(tmp_path / "memoire.json")
    memoire.ajouter_lieu("Arkose Issy", "escalade", ISSY.lat, ISSY.lon, alias=["Issy"])
    memoire.ajouter_contact("Nico", lat=UGC.lat, lon=UGC.lon)
    g = Geocodeur(memoire, tmp_path / "lieux.json")

    assert g.depuis_titre("Grimpe Arkose Issy avec Tom").nom == "Arkose Issy"
    assert g.depuis_titre("Dîner chez Nico").nom == "Nico"
    assert g.depuis_titre("Appel avec Nico") is None                       # « avec » n'est pas « chez »
    assert g.depuis_titre("Réunion") is None                               # on ne devine pas

    assert g("Studio Zen") is None                                         # inconnu partout...
    lieu = memoire.ajouter_lieu("Studio Zen Paris 15", "autre", 48.84, 2.29)
    memoire.ajouter_alias(lieu["id"], "Studio Zen")
    assert g("Studio Zen").nom == "Studio Zen Paris 15"                    # ...trouvé dès qu'il est appris

    # Un rendez-vous au même titre, sans lieu, est placé grâce à l'alias appris sur son titre
    memoire.ajouter_alias(lieu["id"], "Cours de yoga")
    items = [externe("y", "Cours de yoga", "18:00", "19:00")]
    importer_externes(agenda, items, datetime(2026, 12, 1), datetime(2026, 12, 15), g, g.depuis_titre)
    assert agenda.evenements[0].lieu.nom == "Studio Zen Paris 15"


def test_l_agenda_ne_montre_pas_les_alternatives(tmp_path):
    from guideo.google_agenda.synchro import corps_trajet
    from guideo.trajets import Trajet

    t = Trajet(MAISON, UGC, h("16:58"), h("17:25"), "velo", "Vélib 21 min", "rues", ["transports 34 min"])
    assert "autres" in t.ligne()                                    # la console les garde
    assert "autres" not in corps_trajet(t)["description"]           # pas l'agenda Google
    agenda = Agenda(tmp_path / "a.json")
    agenda.ajouter(Evenement("Film", "cinema", h("17:30"), h("19:30"), UGC, aller=t))
    assert "autres" not in agenda.exporter_ics(tmp_path / "g.ics").read_bytes().decode()
