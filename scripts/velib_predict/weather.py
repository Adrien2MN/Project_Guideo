"""Télécharge / met à jour la météo horaire de Paris (Open-Meteo, sans clé).

Usage : python weather.py ..\\..\\data\\weather.csv
À relancer au moins une fois par mois : Open-Meteo ne fournit que les 92 derniers jours.
(le code est dans guideo.velib.meteo)
"""
import sys

import pandas as pd

from guideo.velib.meteo import update

if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "weather.csv"
    w = update(path)
    t = pd.to_datetime(w.index, unit="s", utc=True).tz_convert("Europe/Paris")
    print(f"{len(w)} heures, du {t.min():%d/%m/%Y %H:%M} au {t.max():%d/%m/%Y %H:%M} -> {path}")
    print(f"pluie totale {w.precipitation.sum():.1f} mm, température {w.temperature_2m.min():.1f} à "
          f"{w.temperature_2m.max():.1f} °C")
