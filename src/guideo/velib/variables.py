"""Variables explicatives et cibles pour la prédiction Vélib à la station."""
import numpy as np
import pandas as pd

STEP = 300
HORIZONS = [15, 30, 60]          # minutes
LAGS = [15, 30, 60]              # minutes
TARGETS = ["mechanical", "ebike", "docks"]
TZ = "Europe/Paris"

# Jours fériés + vacances scolaires zone C (Paris). À compléter au fil de l'année.
HOLIDAYS = {"2026-11-01", "2026-11-11", "2026-12-25", "2027-01-01"}
SCHOOL_HOLIDAYS = [("2026-10-17", "2026-11-01"), ("2026-12-19", "2027-01-03")]
K_NEIGHBORS = 6


def calendar(t_epoch):
    t_epoch = pd.Series(t_epoch)
    u = np.unique(t_epoch.to_numpy())
    ts = pd.DatetimeIndex(pd.to_datetime(u, unit="s", utc=True)).tz_convert(TZ)
    date = np.asarray(ts.strftime("%Y-%m-%d"))
    off = (ts.dayofweek >= 5) | np.isin(date, list(HOLIDAYS))
    school = np.zeros(len(ts), bool)
    for a, b in SCHOOL_HOLIDAYS:
        school |= (date >= a) & (date <= b)
    cal = pd.DataFrame({"date": date, "hour": ts.hour + ts.minute / 60, "dow": ts.dayofweek,
                        "day_off": off.astype(np.int8), "school_hol": school.astype(np.int8)}, index=u)
    return cal.loc[t_epoch.to_numpy()].set_index(t_epoch.index)


def neighbor_matrix(info):
    """Matrice (S×S) de moyenne sur les K plus proches voisins."""
    lat = np.radians(info.lat.to_numpy()); lon = np.radians(info.lon.to_numpy())
    x = np.c_[lon * np.cos(lat.mean()), lat] * 6371.0
    d = np.sqrt(((x[:, None, :] - x[None, :, :]) ** 2).sum(-1))
    np.fill_diagonal(d, np.inf)
    nn = np.argsort(d, axis=1)[:, :K_NEIGHBORS]
    W = np.zeros_like(d)
    W[np.repeat(np.arange(len(x)), K_NEIGHBORS), nn.ravel()] = 1.0 / K_NEIGHBORS
    return W, d[np.arange(len(x))[:, None], nn].mean(1)


def _shift(df, cols, minutes):
    """Valeur de `cols` à t + minutes pour la même station (NaN si non observée).

    Recherche par index sur une clé (station, t) triée : bien plus légère en mémoire
    qu'une fusion de tables sur 10 M de lignes.
    """
    key = df["_key"].to_numpy()
    target = key + minutes * 60
    pos = np.clip(np.searchsorted(key, target), 0, len(key) - 1)
    hit = key[pos] == target
    out = np.full((len(df), len(cols)), np.nan, dtype=np.float32)
    for j, c in enumerate(cols):
        v = df[c].to_numpy()
        out[hit, j] = v[pos[hit]]
    return out


def add_weather(df, weather):
    """Météo horaire (UTC) → variables au pas de 5 min. `weather` : DataFrame indexé
    par l'heure (epoch s, UTC) avec temperature_2m, precipitation, wind_speed_10m.
    Open-Meteo : `precipitation` à l'heure H = cumul (mm) de l'heure qui précède H.
    Sans météo, les colonnes valent NaN (LightGBM sait faire)."""
    cols = {"w_temp": np.nan, "w_rain_now": np.nan, "w_rain_2h": np.nan, "w_wind": np.nan}
    cols.update({f"w_rain_t{h}": np.nan for h in HORIZONS})
    if weather is None or len(weather) == 0:
        return df.assign(**{k: np.float32(v) for k, v in cols.items()})
    w = weather.sort_index()
    hrs = w.index.to_numpy().astype(np.int64)
    t = df["t"].to_numpy().astype(np.int64)

    def at_hour(col, tt):           # valeur de l'heure qui contient tt (fin d'heure)
        hh = (tt + 3599) // 3600 * 3600
        pos = np.clip(np.searchsorted(hrs, hh), 0, len(hrs) - 1)
        v = w[col].to_numpy()[pos].astype(np.float32)
        v[hrs[pos] != hh] = np.nan
        return v

    out = {"w_temp": np.interp(t, hrs, w["temperature_2m"].to_numpy(), left=np.nan, right=np.nan).astype(np.float32),
           "w_rain_now": at_hour("precipitation", t),
           "w_wind": at_hour("wind_speed_10m", t)}
    out["w_rain_2h"] = out["w_rain_now"] + np.nan_to_num(at_hour("precipitation", t - 3600))
    for h in HORIZONS:
        out[f"w_rain_t{h}"] = at_hour("precipitation", t + h * 60)
    return df.assign(**out)


def build(grid, info, weather=None, keep_step=None):
    """keep_step=600 : une fois tout calculé sur la grille 5 min, ne garde qu'un instant
    sur deux (10 min). Les décalages restent exacts ; mémoire et calcul divisés par deux."""
    df = grid.sort_values(["station_id", "t"]).reset_index(drop=True)
    df["_key"] = df.station_id.astype(np.int64) * 10**10 + df.t.astype(np.int64)
    df["bikes"] = (df.mechanical + df.ebike).astype(np.int16)
    cap = df.capacity.where(df.capacity > 0, df.bikes + df.docks).clip(lower=1)
    df["fill"] = (df.bikes / cap).astype(np.float32)
    df["ok"] = ((df.is_installed == 1) & (df.is_renting == 1) & (df.is_returning == 1)).astype(np.int8)
    cal = calendar(df.t)
    for c in cal:
        df[c] = cal[c].to_numpy()
    df["date"] = pd.Categorical(df["date"])          # texte → codes : ~0,7 Go de moins
    del cal
    df["hour"] = df["hour"].astype(np.float32)
    df["hour_sin"] = np.sin(2 * np.pi * df.hour / 24).astype(np.float32)
    df["hour_cos"] = np.cos(2 * np.pi * df.hour / 24).astype(np.float32)

    base = ["mechanical", "ebike", "docks", "fill"]
    for L in LAGS:
        past = _shift(df, base, -L)
        for j, c in enumerate(base):
            df[f"d{c}_{L}"] = (df[c].to_numpy() - past[:, j]).astype(np.float32)
        del past

    # voisinage : remplissage moyen et tendance des K plus proches stations
    info = info.set_index("station_id").loc[sorted(df.station_id.unique())].reset_index()
    W, nd = neighbor_matrix(info)
    times = np.sort(df.t.unique())
    ri = np.searchsorted(times, df.t.to_numpy())
    ci = pd.Index(info.station_id).get_indexer(df.station_id)
    for c in ["fill", "dfill_15", "ebike"]:
        v = np.zeros((len(times), len(info)), np.float32); m = np.zeros_like(v)
        x = df[c].to_numpy(dtype=np.float32); ok = ~np.isnan(x)
        v[ri[ok], ci[ok]] = x[ok]; m[ri[ok], ci[ok]] = 1
        den = m @ W.T
        agg = (v @ W.T) / np.clip(den, 1e-9, None)
        agg[den == 0] = np.nan
        df[f"nb_{c}"] = agg[ri, ci].astype(np.float32)
        del v, m, agg, den
    df["nb_dist"] = nd[ci].astype(np.float32)
    df = df.drop(columns=["poll_t", "bikes", "is_installed", "is_renting", "is_returning"], errors="ignore")

    df = add_weather(df, weather)

    # cibles
    for h in HORIZONS:
        fut = _shift(df, TARGETS + ["ok"], h)
        for j, c in enumerate(TARGETS):
            df[f"y_{c}_{h}"] = fut[:, j]
        df[f"y_ok_{h}"] = fut[:, len(TARGETS)]
        df[f"hour_t{h}"] = ((df.hour + h / 60) % 24).astype(np.float32)
        del fut
    if keep_step:
        df = df.loc[(df.t % keep_step == 0).to_numpy()].reset_index(drop=True)
    return df


def add_profiles(df, train_mask):
    """Profil historique station × (jour ouvré / off) × heure, appris sur le train.

    Sur les lignes d'entraînement, le profil exclut le jour même (leave-one-day-out)
    pour que le modèle n'apprenne pas à trop s'y fier.
    Lissé vers la moyenne de la station (k jours fictifs) selon le nombre de jours observés.
    Calcul par comptage sur des tableaux (np.bincount) : léger en mémoire.
    """
    K = 2.0
    train_mask = np.asarray(train_mask, bool)
    st_codes, ci = np.unique(df.station_id.to_numpy(), return_inverse=True)
    if isinstance(df.date.dtype, pd.CategoricalDtype):
        dc = df.date.cat.codes.to_numpy().astype(np.int64); ND = len(df.date.cat.categories)
    else:
        d_codes, dc = np.unique(df.date.to_numpy(), return_inverse=True); ND = len(d_codes)
    S = len(st_codes)
    off = df.day_off.to_numpy().astype(np.int64)
    mins = np.rint(df.hour.to_numpy().astype(np.float64) * 60).astype(np.int64)   # minutes entières
    hb0 = mins // 60
    cell = (ci * 2 + off) * 24 + hb0                       # (station, off, heure) des lignes
    tr = train_mask
    out = {}
    for c in TARGETS:
        y = df[c].to_numpy().astype(np.float64)
        s_all = np.bincount(cell[tr], y[tr], minlength=S * 48)
        n_all = np.bincount(cell[tr], minlength=S * 48).astype(np.float64)
        s_day = np.bincount(cell[tr] * ND + dc[tr], y[tr], minlength=S * 48 * ND)
        n_day = np.bincount(cell[tr] * ND + dc[tr], minlength=S * 48 * ND).astype(np.float64)
        has_day = (n_day > 0).astype(np.float64)                 # jour observé dans la case
        days_all = has_day.reshape(S * 48, ND).sum(1)
        st_mean = np.bincount(ci[tr], y[tr], minlength=S) / np.maximum(np.bincount(ci[tr], minlength=S), 1)
        st_mean[np.bincount(ci[tr], minlength=S) == 0] = np.nan
        for h in HORIZONS:
            hb = ((mins + h) % 1440) // 60
            q = (ci * 2 + off) * 24 + hb
            s = s_all[q] - s_day[q * ND + dc] * tr
            n = n_all[q] - n_day[q * ND + dc] * tr
            nd = days_all[q] - has_day[q * ND + dc] * tr   # nombre de jours d'observation
            mean = np.where(n > 0, s / np.where(n > 0, n, 1), 0.0)
            prof = (mean * nd + st_mean[ci] * K) / (nd + K)
            out[f"prof_{c}_{h}"] = prof.astype(np.float32)
            out[f"prof_n_{h}"] = nd.astype(np.float32)
    for k, v in out.items():
        df[k] = v
    return df


# ---------------------------------------------------------------------------------------
# Profils précalculés pour la prédiction en service
#
# `add_profiles` a besoin de tout l'historique (des millions de lignes). En service, on
# calcule une fois les sommes par case (station × jour ouvré/off × heure) à l'entraînement,
# on les sauvegarde (`out/profiles.npz`), et `apply_profile_table` les applique aux
# quelques lignes à prédire. Même résultat que `add_profiles` hors entraînement.
# La table contient aussi la « climatologie » : la part du temps où chaque station avait
# au moins un vélo / une place dans chaque case, utilisée au-delà de 60 min.
# ---------------------------------------------------------------------------------------
CLIM = {"mechanical": ("mechanical",), "ebike": ("ebike",), "docks": ("docks",),
        "bikes": ("mechanical", "ebike")}


def _cells(df, station_ids):
    """Index de station dans `station_ids` (-1 si inconnue), jour off, minutes de la journée."""
    pos = np.searchsorted(station_ids, df.station_id.to_numpy())
    pos = np.clip(pos, 0, len(station_ids) - 1)
    ci = np.where(station_ids[pos] == df.station_id.to_numpy(), pos, -1).astype(np.int64)
    off = df.day_off.to_numpy().astype(np.int64)
    mins = np.rint(df.hour.to_numpy().astype(np.float64) * 60).astype(np.int64)
    return ci, off, mins


def profile_table(df) -> dict:
    """Sommes par case sur toutes les lignes de `df` (à sauver avec np.savez_compressed)."""
    station_ids = np.unique(df.station_id.to_numpy())
    ci, off, mins = _cells(df, station_ids)
    S = len(station_ids)
    cell = (ci * 2 + off) * 24 + mins // 60
    if isinstance(df.date.dtype, pd.CategoricalDtype):
        dc = df.date.cat.codes.to_numpy().astype(np.int64); ND = len(df.date.cat.categories)
    else:
        _, dc = np.unique(df.date.to_numpy(), return_inverse=True); ND = int(dc.max()) + 1
    n_all = np.bincount(cell, minlength=S * 48).astype(np.float64)
    n_st = np.bincount(ci, minlength=S).astype(np.float64)
    days_all = (np.bincount(cell * ND + dc, minlength=S * 48 * ND) > 0).reshape(S * 48, ND).sum(1)
    t = {"station_ids": station_ids, "n_all": n_all.astype(np.float32),
         "days_all": days_all.astype(np.float32)}
    for c in TARGETS:
        y = df[c].to_numpy().astype(np.float64)
        t[f"s_{c}"] = np.bincount(cell, y, minlength=S * 48)
        st = np.bincount(ci, y, minlength=S) / np.maximum(n_st, 1)
        st[n_st == 0] = np.nan
        t[f"st_{c}"] = st
    for name, cols in CLIM.items():
        ok = sum(df[c].to_numpy().astype(np.int64) for c in cols) >= 1
        p = np.bincount(cell, ok.astype(np.float64), minlength=S * 48) / np.maximum(n_all, 1)
        p[n_all == 0] = np.nan
        t[f"clim_{name}"] = p.astype(np.float32)
    return t


def apply_profile_table(df, table: dict):
    """Ajoute les colonnes prof_* à `df` à partir d'une table de `profile_table`."""
    K = 2.0
    station_ids = table["station_ids"]
    ci, off, mins = _cells(df, station_ids)
    known = ci >= 0
    cis = np.where(known, ci, 0)
    for h in HORIZONS:
        q = (cis * 2 + off) * 24 + ((mins + h) % 1440) // 60
        n = table["n_all"][q].astype(np.float64)
        nd = table["days_all"][q].astype(np.float64)
        for c in TARGETS:
            mean = np.where(n > 0, table[f"s_{c}"][q] / np.where(n > 0, n, 1), 0.0)
            prof = (mean * nd + table[f"st_{c}"][cis] * K) / (nd + K)
            df[f"prof_{c}_{h}"] = np.where(known, prof, np.nan).astype(np.float32)
        df[f"prof_n_{h}"] = np.where(known, nd, np.nan).astype(np.float32)
    return df


def climatology(table: dict, station_ids, day_off, hour_min, name: str):
    """Part du temps où la station avait ≥ 1 `name` (bikes, mechanical, ebike, docks)
    dans la case (jour off, heure). NaN si jamais observée."""
    sids = table["station_ids"]
    station_ids = np.atleast_1d(np.asarray(station_ids))
    pos = np.clip(np.searchsorted(sids, station_ids), 0, len(sids) - 1)
    known = sids[pos] == station_ids
    q = (pos * 2 + np.asarray(day_off, np.int64)) * 24 + (np.asarray(hour_min, np.int64) % 1440) // 60
    return np.where(known, table[f"clim_{name}"][q], np.nan)


def feature_cols(h, weather=True):
    cols = ["mechanical", "ebike", "docks", "fill", "capacity", "staleness",
            "hour_sin", "hour_cos", "dow", "day_off", "school_hol", "lat", "lon",
            "nb_fill", "nb_dfill_15", "nb_ebike", "nb_dist", f"hour_t{h}",
            f"prof_mechanical_{h}", f"prof_ebike_{h}", f"prof_docks_{h}", f"prof_n_{h}"]
    cols += [f"d{c}_{L}" for L in LAGS for c in ["mechanical", "ebike", "docks", "fill"]]
    if weather:
        cols += ["w_temp", "w_rain_now", "w_rain_2h", "w_wind", f"w_rain_t{h}"]
    return cols
