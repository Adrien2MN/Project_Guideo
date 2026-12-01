"""Serveur de Guideo pour l'application mobile (FastAPI).

Lancement (racine du projet, venv activé) :
    python scripts/serveur.py
Puis http://localhost:8000/docs pour essayer chaque point d'entrée dans le navigateur.

Points d'entrée :
    GET    /sante                         le serveur répond ; état de la mémoire
    POST   /dialogue  {"phrase": "..."}   démarre une conversation (une seule à la fois)
    POST   /dialogue/{id}/reponse         répond à la question en attente
    DELETE /dialogue/{id}                 abandonne la conversation
    GET    /agenda?jours=7                les événements à venir et leurs trajets

Sécurité : le serveur peut modifier ta mémoire et ton agenda. Mets GUIDEO_JETON=<un secret> dans
.env : chaque requête devra alors porter l'en-tête « Authorization: Bearer <le secret> ».
"""

from __future__ import annotations

import os
import secrets
from datetime import date, timedelta
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from guideo.agenda import Agenda
from guideo.dialogue import Contexte, traiter_phrase

from .sessions import Session, installer_aiguillage


class Phrase(BaseModel):
    phrase: str


class Reponse(BaseModel):
    """Selon la question : `texte` (question ouverte), `choix` (index, null = aucun), `oui` (oui/non)."""
    texte: Optional[str] = None
    choix: Optional[int] = None
    oui: Optional[bool] = None


def creer_app(fabrique_contexte, jeton: Optional[str] = None) -> FastAPI:
    """`fabrique_contexte()` renvoie le Contexte de conversation (appelée une fois, au premier besoin)."""
    app = FastAPI(title="Guideo", version="0.1")
    installer_aiguillage()
    etat = {"ctx": None, "session": None}

    def contexte() -> Contexte:
        if etat["ctx"] is None:
            etat["ctx"] = fabrique_contexte()
        return etat["ctx"]

    def verifier(authorization: Optional[str] = Header(default=None)):
        if jeton and not (authorization and secrets.compare_digest(authorization, f"Bearer {jeton}")):
            raise HTTPException(401, "jeton manquant ou invalide")

    def session(id_: str) -> Session:
        s = etat["session"]
        if s is None or s.id != id_:
            raise HTTPException(404, "conversation inconnue ou remplacée par une plus récente")
        return s

    @app.get("/sante", dependencies=[Depends(verifier)])
    def sante():
        return {"ok": True, "memoire": contexte().memoire.resume()}

    @app.post("/dialogue", dependencies=[Depends(verifier)])
    def dialogue(p: Phrase):
        ctx = contexte()
        if etat["session"] is not None:
            etat["session"].abandonner()  # une seule conversation à la fois
        s = Session()
        etat["session"] = s
        s.demarrer(lambda: traiter_phrase(p.phrase, ctx, apprendre=True))
        return s.attendre_etape()

    @app.get("/dialogue/{id_}", dependencies=[Depends(verifier)])
    def etat_dialogue(id_: str):
        return session(id_).etat()

    @app.post("/dialogue/{id_}/reponse", dependencies=[Depends(verifier)])
    def repondre(id_: str, r: Reponse):
        s = session(id_)
        q = s.question
        if q is None:
            raise HTTPException(409, "aucune question en attente")
        if q["type"] == "texte":
            valeur = r.texte or ""
        elif q["type"] == "choix":
            valeur = r.choix
            if valeur is not None and not 0 <= valeur < len(q["options"]):
                raise HTTPException(422, f"choix entre 0 et {len(q['options']) - 1}, ou null")
        else:
            valeur = r.oui
        return s.repondre(valeur)

    @app.delete("/dialogue/{id_}", dependencies=[Depends(verifier)])
    def abandonner(id_: str):
        session(id_).abandonner()
        return {"ok": True}

    @app.get("/agenda", dependencies=[Depends(verifier)])
    def agenda(jours: int = 7):
        ag = Agenda(contexte().agenda_chemin, lecture_seule=True)
        aujourd_hui = date.today()
        return {"evenements": [e.en_dict() for i in range(max(1, min(jours, 31)))
                               for e in ag.du_jour(aujourd_hui + timedelta(days=i))]}

    return app


def contexte_par_defaut() -> Contexte:
    """Le contexte réel : ta mémoire, les connaissances générales, les séances (API Cinéma si clé)."""
    from guideo.config import load_settings
    from guideo.interpreteur import cinema as cine
    from guideo.memoire import Memoire, charger_connaissances

    s = load_settings()
    source = (cine.SourceApiCinema(s.api_cinema_key, cache_dir=s.data_dir / "cache" / "api_cinema")
              if s.api_cinema_key else cine.SourceFactice())
    return Contexte(Memoire(s.data_dir / "memoire" / "memoire.json"), charger_connaissances(), source, s.data_dir)


def app_par_defaut() -> FastAPI:
    from guideo.config import load_settings
    load_settings()  # charge .env
    return creer_app(contexte_par_defaut, jeton=os.getenv("GUIDEO_JETON") or None)
