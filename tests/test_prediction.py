"""Prédicteur Vélib en service (guideo.velib.prediction).

Les tests de bout en bout fabriquent une petite base de collecteur (8 stations, 3 h de
relevés) et des modèles LightGBM minuscules : ils vérifient la mécanique (lecture de la
dernière heure, variables, profils, interpolation, cas où l'on ne sait pas), pas la
qualité des prédictions. Ils sont sautés si les dépendances de prédiction manquent
(pip install -e ".[prediction]").
"""

from datetime import datetime, timedelta

import numpy as np
import pytest

from guideo.velib.prediction import combiner


# ---------------------------------------------------------------- combinaison (sans dépendances)
P_H = {15: 0.8, 30: 0.6, 60: 0.4}


def test_combiner_etat_actuel_a_zero_minute():
    assert combiner(1.0, P_H, 0.9, 0) == 1.0


def test_combiner_interpole_entre_les_horizons():
    assert combiner(1.0, P_H, 0.9, 15) == pytest.approx(0.8)
    assert combiner(1.0, P_H, 0.9, 45) == pytest.approx(0.5)
    assert combiner(0.0, P_H, 0.9, 7.5) == pytest.approx(0.4)


def test_combiner_glisse_vers_la_climatologie_au_dela_de_60_min():
    assert combiner(1.0, P_H, 0.9, 60) == pytest.approx(0.4)
    assert combiner(1.0, P_H, 0.9, 120) == pytest.approx(0.65)     # moitié / moitié
    assert combiner(1.0, P_H, 0.9, 6000) == pytest.approx(0.9, abs=0.01)


def test_combiner_sans_climatologie_garde_la_prediction_a_60_min():
    assert combiner(1.0, P_H, float("nan"), 120) == pytest.approx(0.4)


def test_stations_utilisent_le_predicteur_au_dela_de_20_min():
    from guideo.velib.stations import Station, StationsVelib
    maintenant = datetime(2026, 12, 1, 8, 0)
    appels = []

    def predicteur(station_id, quand, besoin):
        appels.append((station_id, quand, besoin))
        return 0.7

    st = Station(1, "Test", 48.85, 2.35, 20)
    stations = StationsVelib([st], statut=lambda: {1: (0, 0, 5)}, predicteur=predicteur,
                             maintenant=lambda: maintenant)
    assert stations.disponible(st, maintenant + timedelta(minutes=10), "velo") == 0.0   # temps réel
    assert appels == []
    assert stations.disponible(st, maintenant + timedelta(minutes=40), "place") == 0.7
    assert appels == [(1, maintenant + timedelta(minutes=40), "place")]


# ---------------------------------------------------------------- de bout en bout
T0 =1795000000 // 300 * 300        # un instant aligné sur 5 min (novembre 2026)
N_MIN = 180


@pytest.fixture(scope="module")
def installation(tmp_path_factory):
    lgb = pytest.importorskip("lightgbm")
    pytest.importorskip("pandas")
    from guideo.velib import grille, variables as F
    from guideo.velib.client import StationInfo, StationStatus
    from guideo.velib.storage import VelibStore

    d = tmp_path_factory.mktemp("velib")
    db = d / "velib.sqlite"
    store = VelibStore(db)
    infos = [StationInfo(100 + i, str(i), f"Station {i}", 48.85 + 0.003 * i, 2.30 + 0.002 * i, 20)
             for i in range(8)]
    store.save_info(infos, T0)
    rng = np.random.default_rng(0)
    velos = rng.integers(0, 10, size=8)
    for m in range(N_MIN):
        velos = np.clip(velos + rng.integers(-1, 2, size=8), 0, 20)
        statuts = [StationStatus(s.station_id, int(v // 2), int(v - v // 2), int(20 - v), True, True, True, T0 + 60 * m)
                   for s, v in zip(infos, velos)]
        store.save_poll(T0 + 60 * m, None, statuts)
    store.close()

    # modèles minuscules sur les vraies variables
    polls, ev, info = grille.load(db)
    df = F.build(grille.build_grid(polls, ev, info), info[["station_id", "lat", "lon"]])
    F.add_profiles(df, np.ones(len(df), bool))
    modeles = d / "out"
    modeles.mkdir()
    for h in F.HORIZONS:
        cols = F.feature_cols(h, False)
        for tgt in F.TARGETS:
            y = rng.integers(0, 2, size=len(df))         # étiquettes aléatoires : on teste la plomberie
            lgb.train({"objective": "binary", "verbose": -1, "min_data_in_leaf": 5},
                      lgb.Dataset(df[cols], y), 3).save_model(str(modeles / f"clf_{tgt}_{h}.txt"))
    np.savez_compressed(modeles / "profiles.npz", **F.profile_table(df))
    return db, modeles


def _predicteur(installation, decalage_s=30):
    from guideo.velib.prediction import PredicteurVelib
    db, modeles = installation
    dernier = T0 + 60 * (N_MIN - 1)
    return PredicteurVelib(db, modeles, horloge=lambda: dernier + decalage_s)


def test_probabilites_pour_une_station_connue(installation):
    p = _predicteur(installation)
    p.rafraichir(force=True)
    assert p._obs_t is not None and len(p._index) == 8
    base = datetime.fromtimestamp(p._obs_t)
    for delai in (10, 30, 60, 150):
        for besoin in ("velo", "mecanique", "electrique", "place"):
            proba = p(103, base + timedelta(minutes=delai), besoin)
            assert proba is not None and 0.0 <= proba <= 1.0


def test_inconnu_si_station_absente(installation):
    p = _predicteur(installation)
    assert p(999, datetime.fromtimestamp(T0) + timedelta(hours=4), "velo") is None


def test_inconnu_si_le_collecteur_est_arrete(installation):
    p = _predicteur(installation, decalage_s=3600)     # dernier relevé il y a une heure
    assert p(103, datetime.fromtimestamp(T0) + timedelta(hours=4), "velo") is None
    assert "arrêté" in p.etat


def test_besoin_inconnu_refuse(installation):
    p = _predicteur(installation)
    with pytest.raises(ValueError):
        p(103, datetime.fromtimestamp(T0), "trottinette")


def test_lecture_recente_egale_lecture_complete(installation):
    """La fenêtre récente doit donner, à l'instant le plus récent, le même état que tout l'historique."""
    from guideo.velib import grille
    db, _ = installation
    complet = grille.build_grid(*grille.load(db))
    recent = grille.build_grid(*grille.load_recent(db, 75))
    t = complet.t.max()
    cols = ["station_id", "mechanical", "ebike", "docks"]
    a = complet[complet.t == t][cols].reset_index(drop=True)
    b = recent[recent.t == t][cols].reset_index(drop=True)
    assert a.equals(b)


def test_table_de_profils_egale_profils_complets(installation):
    """apply_profile_table (service) = add_profiles (entraînement) hors lignes d'entraînement."""
    from guideo.velib import grille, variables as F
    db, _ = installation
    polls, ev, info = grille.load(db)
    df = F.build(grille.build_grid(polls, ev, info), info[["station_id", "lat", "lon"]])
    train = (df.t < df.t.quantile(0.6)).to_numpy()
    a = F.add_profiles(df.copy(), train).loc[~train].reset_index(drop=True)
    table = F.profile_table(df.loc[train].reset_index(drop=True))
    b = F.apply_profile_table(df.loc[~train].reset_index(drop=True), table)
    for c in [c for c in a if c.startswith("prof_")]:
        np.testing.assert_allclose(a[c].to_numpy(float), b[c].to_numpy(float), rtol=1e-5, equal_nan=True)
