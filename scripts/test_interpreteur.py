"""Interpréteur Guideo en console : phrase -> événement, avec une mémoire qui apprend.

La conversation elle-même est dans guideo.dialogue (partagée avec le serveur de l'application) ;
ce script n'en est que la version console.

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
from pathlib import Path

try:
    import guideo  # noqa: F401
except ImportError:  # projet pas installé avec pip install -e : on ajoute src/ au chemin
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from guideo.config import load_settings
from guideo.dialogue import Contexte, traiter_phrase
from guideo.dialogue.conversation import demander_domicile
from guideo.interpreteur import cinema as cine
from guideo.interpreteur.comprendre import MODELE
from guideo.memoire import Memoire, charger_connaissances, normaliser

DATA = load_settings().data_dir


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
    if args.faux:
        source = cine.SourceFactice()
    elif load_settings().api_cinema_key:
        source = cine.SourceApiCinema(load_settings().api_cinema_key, cache_dir=DATA / "cache" / "api_cinema")
    else:
        source = cine.SourceFactice()
        print("Pas de clé API_CINEMA_KEY dans .env : séances factices.")
    print(f"Mémoire : {args.memoire} — {memoire.resume()}")
    ctx = Contexte(memoire, charger_connaissances(), source, DATA, modele=args.modele)

    if args.phrase:
        for phrase in args.phrase:
            print(f"\n>>> {phrase}")
            traiter_phrase(phrase, ctx, apprendre=False)
        return

    if memoire.domicile is None:
        demander_domicile(ctx)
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
        traiter_phrase(phrase, ctx, apprendre=True)
    print(f"\nÀ bientôt. Mémoire : {memoire.resume()}")


if __name__ == "__main__":
    main()
