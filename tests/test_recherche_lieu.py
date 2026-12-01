import pytest

from guideo.interpreteur import geo
from guideo.interpreteur.recherche_lieu import categories, decouper, rechercher, variantes
from guideo.memoire import Memoire

MUETTE = (48.8580, 2.2740)


@pytest.mark.parametrize("texte, attendu", [
    ("clinique vet16 près de la muette", ("clinique vet16", "la muette")),
    ("le dentiste à côté de chez moi", ("le dentiste", "chez moi")),
    ("pharmacie vers Montparnasse", ("pharmacie", "Montparnasse")),
    ("Dr Martin rue de Passy", ("Dr Martin", "rue de Passy")),
    ("cabinet médical 12 avenue Mozart", ("cabinet médical", "12 avenue Mozart")),
    ("Studio Zen", ("Studio Zen", None)),
])
def test_decouper(texte, attendu):
    assert decouper(texte) == attendu


def test_categories_et_variantes():
    assert categories("clinique vet16") == ['"amenity"="veterinary"']           # « vet » collé au chiffre
    assert categories("rendez-vous", "Veto Détartrage") == ['"amenity"="veterinary"']
    assert categories("Studio Zen") == []
    assert "clinique vet 16" in variantes("clinique vet16")
    assert "vet16" in variantes("clinique vet16")


def test_rechercher_par_categorie_autour_du_point(tmp_path, monkeypatch):
    memoire = Memoire(tmp_path / "m.json")
    memoire.definir_domicile("chez moi", 48.8641, 2.2719)
    monkeypatch.setattr(geo, "candidats_ign", lambda texte, **k: [
        {"nom": "La Muette 75016 Paris", "adresse": "", "lat": MUETTE[0], "lon": MUETTE[1], "score": 0.9},
        {"nom": "Impasse de la Clinique 31600 Muret", "adresse": "", "lat": 43.46, "lon": 1.32, "score": 0.9}])
    appels = []

    def par_nom(texte, centre, rayon):
        appels.append((texte, centre))
        return []                                                               # le nom exact est inconnu d'OSM

    def par_categorie(etiquettes, centre, rayon):
        assert etiquettes == ['"amenity"="veterinary"'] and centre == MUETTE
        return [{"nom": "Clinique Vétérinaire Vet 16", "adresse": "8 rue X, 75016", "lat": 48.8585, "lon": 2.2745,
                 "source": "osm-categorie"},
                {"nom": "Cabinet vétérinaire du Ranelagh", "adresse": "", "lat": 48.8570, "lon": 2.2700,
                 "source": "osm-categorie"},
                {"nom": "Vétérinaire de Marseille", "adresse": "", "lat": 43.3, "lon": 5.4, "source": "osm-categorie"}]

    candidats, centre = rechercher("clinique vet16 près de la muette", memoire, "Veto Détartrage", par_nom, par_categorie, None)
    assert centre == "La Muette 75016 Paris" and appels[0] == ("clinique vet16", MUETTE)
    assert [c["nom"] for c in candidats] == ["Clinique Vétérinaire Vet 16", "Cabinet vétérinaire du Ranelagh"]


def test_overpass_indisponible_la_categorie_passe_par_nominatim(tmp_path, monkeypatch):
    memoire = Memoire(tmp_path / "m.json")
    memoire.definir_domicile("chez moi", 48.8641, 2.2719)
    monkeypatch.setattr(geo, "candidats_ign", lambda texte, **k: [
        {"nom": "La Muette 75016 Paris", "adresse": "", "lat": MUETTE[0], "lon": MUETTE[1], "score": 0.9}])

    def par_nom(texte, centre, rayon):
        if texte == "vétérinaire":                                             # recherche par catégorie, en secours
            return [{"nom": "Clinique Vétérinaire Vet 16", "adresse": "8 rue X", "lat": 48.8585, "lon": 2.2745,
                     "source": "osm"}]
        return []

    def par_categorie(etiquettes, centre, rayon):
        raise ConnectionError("recherche par catégorie impossible (HTTP Error 502: Bad Gateway)")

    candidats, _ = rechercher("clinique vet16 près de la muette", memoire, "Veto Détartrage", par_nom, par_categorie, None)
    assert [c["nom"] for c in candidats] == ["Clinique Vétérinaire Vet 16"]


def test_google_d_abord_puis_openstreetmap_en_secours(tmp_path, monkeypatch):
    memoire = Memoire(tmp_path / "m.json")
    memoire.definir_domicile("chez moi", 48.8641, 2.2719)
    monkeypatch.setattr(geo, "candidats_ign", lambda texte, **k: [
        {"nom": "La Muette 75016 Paris", "adresse": "", "lat": MUETTE[0], "lon": MUETTE[1], "score": 0.9}])
    osm = [{"nom": "Cabinet vétérinaire du Ranelagh", "adresse": "", "lat": 48.857, "lon": 2.27, "source": "osm"}]

    def google(texte, centre, rayon):
        assert texte == "clinique vet16 près de la muette" and centre == MUETTE
        return [{"nom": "Clinique Vétérinaire VET'16-Paris 16ème", "adresse": "Paris 16e", "lat": 48.856,
                 "lon": 2.271, "source": "google"},
                {"nom": "VET 16 Lyon", "adresse": "Lyon", "lat": 45.76, "lon": 4.83, "source": "google"}]

    candidats, _ = rechercher("clinique vet16 près de la muette", memoire, "", lambda *a: osm, lambda *a: [], google)
    assert [c["nom"] for c in candidats] == ["Clinique Vétérinaire VET'16-Paris 16ème"]   # Lyon écarté

    def google_en_panne(texte, centre, rayon):
        raise ConnectionError("Google Places a refusé la requête (403) : billing")

    candidats, _ = rechercher("clinique vet16 près de la muette", memoire, "", lambda *a: osm, lambda *a: [],
                              google_en_panne)
    assert [c["nom"] for c in candidats] == ["Cabinet vétérinaire du Ranelagh"]


def test_compteur_google_places(tmp_path, monkeypatch):
    from guideo.interpreteur import google_places as gp

    class Rep:
        status_code, content = 200, b"x"

        def json(self):
            return {"places": [{"id": "abc", "displayName": {"text": "VET'16"}, "formattedAddress": "Paris",
                                "location": {"latitude": 48.856, "longitude": 2.271}}]}

    envois = []
    monkeypatch.setattr(gp.httpx, "post", lambda url, json, timeout, headers: envois.append(headers) or Rep())
    g = gp.GooglePlaces("cle-test", tmp_path / "compteur.json", limite=2)
    assert g("vet16", MUETTE, 2000)[0]["nom"] == "VET'16"
    assert envois[0]["X-Goog-FieldMask"] == "places.id,places.displayName,places.formattedAddress,places.location"
    g("vet16", MUETTE, 2000)
    with pytest.raises(ConnectionError, match="limite de sécurité"):
        g("vet16", MUETTE, 2000)                                              # 3e requête du mois : refusée
    assert len(envois) == 2


def test_homonyme_lointain_mieux_note_passe_derriere():
    maison = (48.8641, 2.2719)
    candidats = geo.classer([
        {"nom": "La Muette 78920 Ecquevilly", "lat": 48.9483, "lon": 1.9379, "score": 0.95},
        {"nom": "La Muette 75016 Paris", "lat": MUETTE[0], "lon": MUETTE[1], "score": 0.70},
    ], maison)
    assert candidats[0]["nom"] == "La Muette 75016 Paris"
