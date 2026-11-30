"""Entraîne et évalue le prédicteur Vélib (découpage temporel strict).

Usage : python train.py grid.parquet velib.sqlite out_dir [--final | --final-only] [--weather=weather.csv]
                [--test-start=AAAA-MM-JJ] [--val-start=AAAA-MM-JJ]
  --final : après évaluation, réentraîne sur toutes les données et sauvegarde les modèles.
  --final-only : réentraîne directement, avec les itérations du eval.json déjà dans out_dir.

v1 : - pour la régression, L1 et L2 sont entraînées et la meilleure est choisie
       sur la période de validation (jamais sur le test) ;
     - l'entraînement utilise un instant sur deux (10 min) : les instants voisins
       sont très corrélés, on divise le temps de calcul par deux sans perte notable ;
     - tranche d'évaluation dédiée à la pointe du matin en semaine.
"""
import json, sys, sqlite3, time
import numpy as np
import pandas as pd
import lightgbm as lgb
from sklearn.metrics import roc_auc_score
from guideo.velib import meteo as Wx
from guideo.velib import variables as F

# Sortie en UTF-8 même quand Windows redirige vers un fichier (cp1252)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except AttributeError:
    pass

grid_path, db_path, out_dir = sys.argv[1:4]
FINAL = "--final" in sys.argv
FINAL_ONLY = "--final-only" in sys.argv   # saute l'évaluation, réutilise out_dir/eval.json
FINAL = FINAL or FINAL_ONLY

TEST_DAYS, VAL_DAYS = 7, 2   # test = 7 derniers jours, validation = 2 jours avant


def arg(name):
    return next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{name}=")), None)


t0 = time.time()
grid = pd.read_parquet(grid_path)
# Dates calculées à partir des données (à minuit, heure de Paris) ;
# forçables avec --test-start="2026-11-20" --val-start="2026-11-18"
last = pd.Timestamp(grid.t.max(), unit="s", tz="UTC").tz_convert(F.TZ).normalize()
TEST_START = pd.Timestamp(arg("test-start"), tz=F.TZ) if arg("test-start") else last - pd.Timedelta(days=TEST_DAYS)
VAL_START = pd.Timestamp(arg("val-start"), tz=F.TZ) if arg("val-start") else TEST_START - pd.Timedelta(days=VAL_DAYS)
print(f"entrainement -> {VAL_START:%d/%m %H:%M}, validation -> {TEST_START:%d/%m %H:%M}, test -> fin", flush=True)
TEST_START, VAL_START = TEST_START.timestamp(), VAL_START.timestamp()
info = pd.read_sql("SELECT station_id, lat, lon FROM station_info", sqlite3.connect(db_path))
WEATHER = Wx.load(arg("weather")) if arg("weather") else None
print("météo :", "non" if WEATHER is None else f"{len(WEATHER)} heures", flush=True)
df = F.build(grid, info, WEATHER, keep_step=600)   # pas de 10 min
del grid
df[["lat", "lon"]] = df[["lat", "lon"]].astype(np.float32)
df = F.add_profiles(df, (df.t < VAL_START).to_numpy())
f64 = df.select_dtypes("float64").columns
df[f64] = df[f64].astype(np.float32)
print(f"features: {df.shape}, {df.memory_usage().sum()/1e9:.1f} Go, {time.time()-t0:.0f}s", flush=True)

split = np.where(df.t < VAL_START, "train", np.where(df.t < TEST_START, "val", "test"))
thin = np.ones(len(df), bool)                # déjà au pas de 10 min (build)
# v3 : taux d'apprentissage doublé et 500 itérations max (au lieu de 0,05 / 2 000) :
# entraînement ~4 fois plus court, modèles beaucoup plus petits.
PARAMS = dict(learning_rate=0.1, num_leaves=63, min_data_in_leaf=500, feature_fraction=0.8,
              bagging_fraction=0.7, bagging_freq=1, lambda_l2=1.0, verbose=-1, num_threads=2)
MAX_ROUNDS, PATIENCE = 500, 30
results, importance, best = [], {}, {}


def fit(X, y, Xv, yv, objective):
    return lgb.train(dict(PARAMS, objective=objective), lgb.Dataset(X, y), MAX_ROUNDS,
                     valid_sets=[lgb.Dataset(Xv, yv)],
                     callbacks=[lgb.early_stopping(PATIENCE, verbose=False)])


def slices(sub_df, cur):
    hb = pd.cut(sub_df.hour, [-0.1, 6, 10, 16, 20, 24],
                labels=["0-6h", "6-10h", "10-16h", "16-20h", "20-24h"])
    out = [("tout", np.ones(len(sub_df), bool)), ("stock <=3", (cur <= 3).to_numpy()),
           ("semaine 7-10h", ((sub_df.day_off == 0) & sub_df.hour.between(7, 10)).to_numpy()),
           ("week-end/férié", (sub_df.day_off == 1).to_numpy())]
    return out + [(f"heure {b}", (hb == b).to_numpy()) for b in hb.cat.categories]


if FINAL_ONLY:
    best = json.load(open(f"{out_dir}/eval.json", encoding="utf-8"))["best"]
    print("évaluation sautée, itérations reprises de eval.json", flush=True)
else:
    for h in F.HORIZONS:
        cols = F.feature_cols(h, WEATHER is not None)
        valid = ((df.ok == 1) & (df[f"y_ok_{h}"] == 1) & df[f"y_mechanical_{h}"].notna()).to_numpy()
        tr = valid & (split == "train") & thin; va = valid & (split == "val"); te = valid & (split == "test")
        Xtr, Xva, Xte = df.loc[tr, cols], df.loc[va, cols], df.loc[te, cols]
        meta = df.loc[te, ["hour", "day_off"]]
        for tgt in F.TARGETS:
            y = df[f"y_{tgt}_{h}"]; dy = y - df[tgt]
            # --- régression : L1 vs L2, choix sur la validation
            cand = {}
            for obj in ["regression_l1", "regression"]:
                m = fit(Xtr, dy[tr], Xva, dy[va], obj)
                pv = df.loc[va, tgt] + m.predict(Xva, num_iteration=m.best_iteration)
                cand[obj] = (float(np.abs(pv.clip(lower=0) - y[va]).mean()), m)
            obj = min(cand, key=lambda k: cand[k][0]); m = cand[obj][1]
            best[f"reg_{tgt}_{h}"] = dict(objective=obj, iters=m.best_iteration,
                                          val_mae={k: v[0] for k, v in cand.items()})
            pred = (df.loc[te, tgt] + m.predict(Xte, num_iteration=m.best_iteration)).clip(lower=0)
            yt, cur, prof = y[te], df.loc[te, tgt], df.loc[te, f"prof_{tgt}_{h}"]
            for name, sub in slices(meta, cur):
                if sub.sum() < 500: continue
                results.append(dict(kind="reg", horizon=h, target=tgt, slice=name, n=int(sub.sum()),
                                    mae_model=float(np.abs(pred[sub] - yt[sub]).mean()),
                                    mae_persist=float(np.abs(cur[sub] - yt[sub]).mean()),
                                    mae_profile=float(np.abs(prof[sub] - yt[sub]).mean())))
            importance[f"reg_{tgt}_{h}"] = dict(zip(cols, m.feature_importance("gain").round(0).tolist()))
            # --- classification : au moins 1 disponible
            yb = (y >= 1).astype(int)
            c = fit(Xtr, yb[tr], Xva, yb[va], "binary")
            best[f"clf_{tgt}_{h}"] = dict(objective="binary", iters=c.best_iteration)
            pp = c.predict(Xte, num_iteration=c.best_iteration)
            ybt = yb[te].to_numpy(); pers = (cur >= 1).astype(float).to_numpy()
            for name, sub in slices(meta, cur):
                if sub.sum() < 500 or not (0 < ybt[sub].mean() < 1): continue
                bins = np.clip((pp[sub] * 10).astype(int), 0, 9)
                calib = [dict(bin=int(b), pred=float(pp[sub][bins == b].mean()),
                              obs=float(ybt[sub][bins == b].mean()), n=int((bins == b).sum()))
                         for b in range(10) if (bins == b).sum() > 0]
                results.append(dict(kind="clf", horizon=h, target=tgt, slice=name, n=int(sub.sum()),
                                    base_rate=float(ybt[sub].mean()),
                                    brier_model=float(((pp[sub] - ybt[sub]) ** 2).mean()),
                                    brier_persist=float(((pers[sub] - ybt[sub]) ** 2).mean()),
                                    auc_model=float(roc_auc_score(ybt[sub], pp[sub])),
                                    calibration=calib))
            print(f"h={h:>2} {tgt:<10} reg={obj:<14} it={m.best_iteration:<4} "
                  f"clf it={c.best_iteration:<4} ({time.time()-t0:.0f}s)", flush=True)
        del Xtr, Xva, Xte

    json.dump(dict(results=results, importance=importance, best=best,
                   split=dict(val_start=VAL_START, test_start=TEST_START),
                   counts={s: int((split == s).sum()) for s in ["train", "val", "test"]}),
              open(f"{out_dir}/eval.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

if FINAL:
    # Profils et modèles réappris sur toutes les données pour la mise en service
    df = F.add_profiles(df.drop(columns=[c for c in df if c.startswith("prof_")]), np.ones(len(df), bool))
    for h in F.HORIZONS:
        cols = F.feature_cols(h, WEATHER is not None)
        valid = ((df.ok == 1) & (df[f"y_ok_{h}"] == 1) & df[f"y_mechanical_{h}"].notna()).to_numpy() & thin
        X = df.loc[valid, cols]
        for tgt in F.TARGETS:
            y = df.loc[valid, f"y_{tgt}_{h}"]
            for kind, yy in [("reg", y - df.loc[valid, tgt]), ("clf", (y >= 1).astype(int))]:
                b = best[f"{kind}_{tgt}_{h}"]
                n = max(50, int(b["iters"] * 1.15))
                lgb.train(dict(PARAMS, objective=b["objective"]), lgb.Dataset(X, yy), n) \
                   .save_model(f"{out_dir}/{kind}_{tgt}_{h}.txt")
        print(f"h={h} modèles finaux sauvegardés ({time.time()-t0:.0f}s)", flush=True)
    # Profils et climatologie pour la prédiction en service (guideo.velib.prediction)
    np.savez_compressed(f"{out_dir}/profiles.npz", **F.profile_table(df))
    print("profils sauvegardés (profiles.npz)", flush=True)
print(f"terminé en {time.time()-t0:.0f}s")
