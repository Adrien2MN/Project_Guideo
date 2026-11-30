"""Prédiction de disponibilité à l'instant le plus récent de la base du collecteur.

Usage : python predict.py ..\\..\\data\\velib.sqlite out [station_id ...]
Affiche, pour chaque station, la probabilité d'avoir un vélo (tous types, mécanique,
électrique) et une place dans 15, 30, 60 et 120 min. Sans identifiant : les 10 stations
les plus incertaines à 30 min.

Passe par le même service que le routeur (guideo.velib.prediction) : il ne lit que la
dernière heure du collecteur et répond en quelques secondes.
"""
import sys
import time
from datetime import datetime, timedelta

import pandas as pd

from guideo.velib.prediction import BESOINS, PredicteurVelib

if __name__ == "__main__":
    db, mdir = sys.argv[1:3]
    t0 = time.perf_counter()
    pred = PredicteurVelib(db, mdir)
    pred.rafraichir(force=True)
    print(f"{pred.etat}  [{time.perf_counter() - t0:.1f} s]")
    if pred._obs_t is None:
        sys.exit(1)
    ids = [int(s) for s in sys.argv[3:]]
    if not ids:   # stations les plus incertaines pour un vélo à 30 min
        p30 = pd.Series({s: pred(s, datetime.fromtimestamp(pred._obs_t) + timedelta(minutes=30), "velo")
                         for s in pred._index})
        ids = (p30 - 0.5).abs().sort_values().index[:10].tolist()
    base = datetime.fromtimestamp(pred._obs_t)
    lignes = []
    for s in ids:
        for delai in (15, 30, 60, 120):
            quand = base + timedelta(minutes=delai)
            lignes.append({"station": s, "dans": f"{delai} min", "heure": f"{quand:%H:%M}",
                           **{b: pred(s, quand, b) for b in BESOINS}})
    pd.set_option("display.width", 200)
    print(pd.DataFrame(lignes).round(3).to_string(index=False))
