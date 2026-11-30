"""Prédiction pour l'instant le plus récent de la base du collecteur.

Usage : python predict.py velib.sqlite models_dir [station_id ...] [--weather=weather.csv]
  --weather : met à jour le fichier météo (Open-Meteo, prévisions comprises) puis
              l'utilise. Indispensable si les modèles ont été entraînés avec la météo.
Sortie : pour chaque station et horizon, nb prévu de vélos méca / élec / places
         et probabilité d'en avoir au moins un.
"""
import sys
import numpy as np
import pandas as pd
import lightgbm as lgb
import features as F
import weather as Wx
from prepare import load, build_grid


def predict(db_path, models_dir, stations=None, weather_path=None):
    polls, ev, info = load(db_path)
    grid = build_grid(polls, ev, info)
    weather = None
    if weather_path:
        try:
            weather = Wx.update(weather_path)
        except Exception as e:                       # pas de réseau : on garde le cache
            print(f"météo non mise à jour ({e}), utilisation du cache", file=sys.stderr)
            weather = Wx.load(weather_path)
    df = F.build(grid, info[["station_id", "lat", "lon"]], weather)
    del grid
    last_t = df.t.max()
    # historique au pas de 10 min pour le profil (même résultat, moitié moins de mémoire)
    df = df.loc[((df.t % 600 == 0) | (df.t == last_t)).to_numpy()].reset_index(drop=True)
    df = F.add_profiles(df, (df.t < last_t).to_numpy())   # profil = tout l'historique
    now = df[df.t == last_t]
    if stations:
        now = now[now.station_id.isin(stations)]
    out = now[["station_id", "mechanical", "ebike", "docks", "ok"]].merge(
        info[["station_id", "name"]], on="station_id")
    rows = []
    for h in F.HORIZONS:
        r = out.copy(); r["horizon_min"] = h
        for tgt in F.TARGETS:
            reg = lgb.Booster(model_file=f"{models_dir}/reg_{tgt}_{h}.txt")
            clf = lgb.Booster(model_file=f"{models_dir}/clf_{tgt}_{h}.txt")
            X = now[reg.feature_name()]                 # colonnes attendues par le modèle
            if any(c.startswith("w_") for c in X) and weather is None:
                raise SystemExit("Ces modèles utilisent la météo : ajoute --weather=chemin/weather.csv")
            r[f"pred_{tgt}"] = np.clip(now[tgt].to_numpy() + reg.predict(X), 0, None).round(1)
            r[f"p_{tgt}_ge1"] = clf.predict(now[clf.feature_name()]).round(3)
        rows.append(r)
    res = pd.concat(rows, ignore_index=True)
    res["as_of"] = pd.to_datetime(last_t, unit="s", utc=True).tz_convert(F.TZ)
    return res


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    wpath = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--weather=")), None)
    db, mdir = args[:2]
    st = [int(s) for s in args[2:]] or None
    pd.set_option("display.width", 200)
    print(predict(db, mdir, st, wpath).to_string(index=False))
