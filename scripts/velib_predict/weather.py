"""Météo horaire de Paris (Open-Meteo, gratuit, sans clé) pour le prédicteur Vélib.

Usage : python weather.py ../../../data/weather.csv
  Télécharge les 92 derniers jours + 2 jours de prévision et les fusionne avec le
  fichier existant (les heures déjà connues sont mises à jour, l'historique plus
  ancien est conservé). À relancer avant chaque entraînement.

Colonnes : time (epoch UTC, début d'heure), temperature_2m (°C),
precipitation (mm cumulés sur l'heure précédente), wind_speed_10m (km/h).
"""
import json
import os
import sys
import urllib.request

import pandas as pd

LAT, LON = 48.8566, 2.3522
VARS = "temperature_2m,precipitation,wind_speed_10m"
URL = (f"https://api.open-meteo.com/v1/forecast?latitude={LAT}&longitude={LON}"
       f"&hourly={VARS}&past_days=92&forecast_days=2&timezone=UTC&timeformat=unixtime")


def fetch():
    with urllib.request.urlopen(URL, timeout=30) as r:
        data = json.load(r)["hourly"]
    return pd.DataFrame(data).set_index("time")


def load(path):
    """Lit le cache météo (DataFrame indexé par l'heure, epoch UTC) ; None s'il n'existe pas."""
    if not os.path.exists(path):
        return None
    return pd.read_csv(path, index_col="time")


def update(path):
    new = fetch()
    old = load(path)
    w = new if old is None else new.combine_first(old)
    w = w.sort_index()
    w.to_csv(path)
    return w


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "weather.csv"
    w = update(path)
    t = pd.to_datetime(w.index, unit="s", utc=True).tz_convert("Europe/Paris")
    print(f"{len(w)} heures, du {t.min():%d/%m/%Y %H:%M} au {t.max():%d/%m/%Y %H:%M} -> {path}")
    print(f"pluie totale {w.precipitation.sum():.1f} mm, température {w.temperature_2m.min():.1f} à "
          f"{w.temperature_2m.max():.1f} °C")
