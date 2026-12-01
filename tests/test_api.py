"""Serveur de l'application : la conversation pilotée par des requêtes HTTP (sans LLM, sans réseau)."""

import json

import pytest
from fastapi.testclient import TestClient

from guideo.api import creer_app
from guideo.dialogue import Contexte
from guideo.interpreteur.cinema import SourceFactice
from guideo.interpreteur.comprendre import Comprehension
from guideo.memoire import Memoire, charger_connaissances
from guideo.trajets import Calculateur

PHRASES = {
    "je grimpe à Issy vendredi de 14h à 16h45": {"activite": "escalade", "zone": "Issy"},
    "soirée chez Nico samedi": {"activite": "soiree", "chez": "Nico"},
}


def faux_llm(phrase):
    d = {"raisonnement": "r", "titre": PHRASES[phrase]["activite"].capitalize(), "zone": None, "chez": None,
         "avec": [], "film": None, **PHRASES[phrase]}
    return Comprehension.model_validate_json(json.dumps(d))


@pytest.fixture
def client(tmp_path):
    memoire = Memoire(tmp_path / "memoire" / "memoire.json")
    memoire.definir_domicile("chez moi", 48.8641, 2.2719)
    memoire.ajouter_lieu("Arkose Issy", "escalade", 48.8265, 2.2641, alias=["Issy"])

    def contexte():
        return Contexte(memoire, charger_connaissances(), SourceFactice(), tmp_path, comprendre_fn=faux_llm,
                        calc=Calculateur(), google=False)

    with TestClient(creer_app(contexte, jeton="secret")) as c:
        c.headers["Authorization"] = "Bearer secret"
        c.tmp = tmp_path
        yield c


def test_jeton_obligatoire(client):
    assert client.get("/sante").status_code == 200
    assert client.get("/sante", headers={"Authorization": "Bearer faux"}).status_code == 401


def test_dialogue_jusqu_a_l_agenda(client):
    e = client.post("/dialogue", json={"phrase": "je grimpe à Issy vendredi de 14h à 16h45"}).json()
    assert e["question"]["type"] == "choix" and e["question"]["options"][0] == "Valider"
    proposition = next(c for c in e["cartes"] if c["genre"] == "proposition")
    assert proposition["lieu"] == "Arkose Issy" and proposition["debut"].endswith("T14:00")
    assert any("compris" in m for m in e["messages"])

    fin = client.post(f"/dialogue/{e['session']}/reponse", json={"choix": 0}).json()
    assert fin["termine"] and fin["erreur"] is None
    evenement = next(c for c in fin["cartes"] if c["genre"] == "evenement")
    assert evenement["lieu"]["nom"] == "Arkose Issy" and evenement["aller"]["origine"]["nom"] == "chez toi"
    assert any(m.startswith("Aller") for m in fin["messages"])
    agenda = client.get("/agenda", params={"jours": 31}).json()["evenements"]
    assert [x["titre"] for x in agenda] == ["Escalade"]


def test_question_ouverte_puis_nouvelle_phrase_abandonne(client):
    e = client.post("/dialogue", json={"phrase": "soirée chez Nico samedi"}).json()
    assert e["question"] == {"type": "texte", "texte": "Où habite Nico ? (adresse, ou Entrée pour ne pas la donner)"}
    autre = client.post("/dialogue", json={"phrase": "je grimpe à Issy vendredi de 14h à 16h45"}).json()
    assert autre["question"]["type"] == "choix"
    assert client.post(f"/dialogue/{e['session']}/reponse", json={"texte": "x"}).status_code == 404
    # sans adresse : le contact est créé quand même, la soirée proposée sans trajet possible
    client.delete(f"/dialogue/{autre['session']}")


def test_reponse_hors_choix_refusee(client):
    e = client.post("/dialogue", json={"phrase": "je grimpe à Issy vendredi de 14h à 16h45"}).json()
    assert client.post(f"/dialogue/{e['session']}/reponse", json={"choix": 9}).status_code == 422
    annule = client.post(f"/dialogue/{e['session']}/reponse", json={"choix": 3}).json()
    assert annule["termine"] and any("Annulé" in m for m in annule["messages"])
