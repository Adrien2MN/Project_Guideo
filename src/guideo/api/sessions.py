"""Sessions de dialogue pour l'application : la conversation tourne dans un fil d'exécution à part.

Quand la conversation pose une question, le fil s'arrête et attend ; le serveur renvoie la question
au téléphone. La réponse du téléphone relance le fil jusqu'à la question suivante, ou la fin.
Ainsi la même conversation (guideo.dialogue) sert la console et l'application, sans réécriture.

Tout ce qui est affiché pendant ce temps (es.dire, et les print des modules en dessous) est
rassemblé dans `messages` ; les fiches structurées (proposition, événement) dans `cartes`.
"""

from __future__ import annotations

import io
import queue
import sys
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

from guideo.dialogue import es

ATTENTE_REPONSE_S = 15 * 60     # au-delà, la session est abandonnée
ATTENTE_ETAPE_S = 180           # le LLM et les recherches peuvent prendre du temps


class Abandon(Exception):
    """La session a été abandonnée (nouvelle phrase, délai dépassé, annulation)."""


_FIN = object()
_ABANDON = object()


# ---------------------------------------------------------------------------- sortie standard par fil
class _Aiguillage(io.TextIOBase):
    """Remplace sys.stdout : ce qu'un fil de session écrit va dans sa session, le reste à l'écran."""

    def __init__(self, vraie):
        self.vraie = vraie
        self.local = threading.local()

    def write(self, texte: str) -> int:
        cible = getattr(self.local, "session", None)
        if cible is None:
            return self.vraie.write(texte)
        cible._ecrire(texte)
        return len(texte)

    def flush(self) -> None:
        self.vraie.flush()


_aiguillage: Optional[_Aiguillage] = None


def installer_aiguillage() -> _Aiguillage:
    global _aiguillage
    if _aiguillage is None:
        _aiguillage = _Aiguillage(sys.stdout)
        sys.stdout = _aiguillage
    return _aiguillage


# ---------------------------------------------------------------------------- session
@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    messages: list[str] = field(default_factory=list)
    cartes: list[dict] = field(default_factory=list)
    question: Optional[dict] = None
    termine: bool = False
    erreur: Optional[str] = None

    def __post_init__(self):
        self._etapes: queue.Queue = queue.Queue()     # le fil signale : question posée, ou fin
        self._reponses: queue.Queue = queue.Queue()   # le serveur transmet la réponse
        self._tampon = ""
        self._verrou = threading.Lock()

    # ----- ce que voit la conversation (interface es) -----------------------------------------
    def _demander(self, question: dict):
        with self._verrou:
            self.question = question
        self._etapes.put(question)
        try:
            reponse = self._reponses.get(timeout=ATTENTE_REPONSE_S)
        except queue.Empty:
            raise Abandon("délai de réponse dépassé")
        if reponse is _ABANDON:
            raise Abandon("session abandonnée")
        with self._verrou:
            self.question = None
        return reponse

    def texte(self, question: str) -> str:
        return str(self._demander({"type": "texte", "texte": question}) or "").strip()

    def choix(self, question: str, options: list[str], defaut: Optional[int] = None,
              aucun: bool = True) -> Optional[int]:
        rep = self._demander({"type": "choix", "texte": question, "options": options,
                              "defaut": defaut, "aucun": aucun})
        if rep is None:
            return defaut if not aucun else None
        return rep

    def oui(self, question: str, defaut: bool = True) -> bool:
        rep = self._demander({"type": "oui_non", "texte": question, "defaut": defaut})
        return defaut if rep is None else bool(rep)

    def dire(self, message: str) -> None:
        self._ecrire(message + "\n")

    def montrer(self, genre: str, donnees: dict) -> None:
        with self._verrou:
            self.cartes.append({"genre": genre, **donnees})

    def _ecrire(self, texte: str) -> None:
        with self._verrou:
            self._tampon += texte
            *lignes, self._tampon = self._tampon.split("\n")
            self.messages += [l.strip() for l in lignes if l.strip()]

    # ----- ce que voit le serveur -------------------------------------------------------------
    def demarrer(self, travail: Callable[[], None]) -> None:
        def fil():
            aiguillage = installer_aiguillage()
            aiguillage.local.session = self
            es.utiliser(self)
            try:
                travail()
            except Abandon:
                pass
            except Exception as e:  # l'erreur est rapportée à l'application plutôt que perdue
                self.erreur = f"{type(e).__name__}: {e}"
            finally:
                self._ecrire("\n")
                self.termine = True
                self._etapes.put(_FIN)

        threading.Thread(target=fil, daemon=True, name=f"guideo-{self.id}").start()

    def attendre_etape(self) -> dict:
        """Attend la prochaine question (ou la fin) et renvoie l'état à transmettre au téléphone."""
        try:
            self._etapes.get(timeout=ATTENTE_ETAPE_S)
        except queue.Empty:
            pass  # toujours en calcul : le téléphone pourra redemander l'état
        return self.etat()

    def repondre(self, reponse) -> dict:
        if self.termine or self.question is None:
            raise ValueError("aucune question en attente")
        while not self._etapes.empty():  # signal d'une étape déjà transmise (via etat()) : on l'oublie
            self._etapes.get_nowait()
        self._reponses.put(reponse)
        return self.attendre_etape()

    def abandonner(self) -> None:
        if not self.termine:
            self._reponses.put(_ABANDON)

    def etat(self) -> dict:
        with self._verrou:
            etat = {"session": self.id, "messages": self.messages, "cartes": self.cartes,
                    "question": None if self.termine else self.question, "termine": self.termine,
                    "erreur": self.erreur}
            self.messages, self.cartes = [], []   # chaque message n'est envoyé qu'une fois
        return etat
