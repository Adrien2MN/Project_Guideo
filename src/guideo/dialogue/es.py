"""Entrées / sorties du dialogue : la même conversation sert la console et l'application.

La conversation (conversation.py) ne parle jamais directement à la console : elle appelle
`texte`, `choix`, `oui`, `dire` et `montrer`. Ces fonctions s'adressent à l'interface du fil
d'exécution en cours :
- par défaut, la console (input / print) ;
- pour l'application, une interface « distante » (api/sessions.py) qui transmet chaque question
  au téléphone et attend sa réponse.
"""

from __future__ import annotations

import threading
from typing import Optional, Protocol


class Interface(Protocol):
    def texte(self, question: str) -> str: ...
    def choix(self, question: str, options: list[str], defaut: Optional[int] = None,
              aucun: bool = True) -> Optional[int]: ...
    def oui(self, question: str, defaut: bool = True) -> bool: ...
    def dire(self, message: str) -> None: ...
    def montrer(self, genre: str, donnees: dict) -> None: ...


class Console:
    def texte(self, question: str) -> str:
        return input(f"   {question} > ").strip()

    def choix(self, question: str, options: list[str], defaut: Optional[int] = None,
              aucun: bool = True) -> Optional[int]:
        print(f"\n   ? {question}")
        for i, o in enumerate(options, 1):
            print(f"     {i}. {o}")
        if aucun:
            print("     0. aucun" + ("" if defaut is not None else " (ou Entrée)"))
        if defaut is not None:
            print(f"     (Entrée : {options[defaut]})")
        while True:
            rep = self.texte("numéro")
            if not rep:
                return defaut if defaut is not None else None
            if rep.isdigit() and (aucun and int(rep) == 0):
                return None
            if rep.isdigit() and 1 <= int(rep) <= len(options):
                return int(rep) - 1
            print("   (tape un numéro)")

    def oui(self, question: str, defaut: bool = True) -> bool:
        rep = self.texte(f"{question} [{'O/n' if defaut else 'o/N'}]").lower()
        return defaut if not rep else rep.startswith("o")

    def dire(self, message: str) -> None:
        print(message)

    def montrer(self, genre: str, donnees: dict) -> None:
        pass  # la console a déjà tout affiché en texte


_local = threading.local()
_console = Console()


def utiliser(interface: Optional[Interface]) -> None:
    """Choisit l'interface du fil d'exécution en cours (None : la console)."""
    _local.interface = interface


def courante() -> Interface:
    return getattr(_local, "interface", None) or _console


def texte(question: str) -> str:
    return courante().texte(question)


def choix(question: str, options: list[str], defaut: Optional[int] = None, aucun: bool = True) -> Optional[int]:
    return courante().choix(question, options, defaut, aucun)


def oui(question: str, defaut: bool = True) -> bool:
    return courante().oui(question, defaut)


def dire(message: str) -> None:
    courante().dire(message)


def montrer(genre: str, donnees: dict) -> None:
    courante().montrer(genre, donnees)
