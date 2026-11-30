"""Journal du collecteur Vélib → série régulière par station (grille de 5 min).

Principe : une valeur à l'instant t n'est valide que si le collecteur tournait à t
(table `polls`). L'état d'une station = dernier événement enregistré <= dernier poll <= t.

`load` lit tout l'historique (entraînement) ; `load_recent` ne lit que les dernières
minutes (prédiction en service : quelques centaines de lignes au lieu de millions).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

STEP = 300          # pas de la grille (s)
MAX_POLL_AGE = 90   # le dernier poll doit dater de moins de 90 s pour que t soit "observé"

_EV_COLS = ("station_id, observed_at, last_reported, mechanical, ebike, docks, "
            "is_installed, is_renting, is_returning")


def _info(con) -> pd.DataFrame:
    return pd.read_sql("SELECT station_id, name, lat, lon, capacity FROM station_info", con)


def load(db_path):
    """Tout l'historique : (polls, événements, stations)."""
    con = sqlite3.connect(db_path)
    polls = pd.read_sql("SELECT observed_at FROM polls ORDER BY observed_at", con)
    ev = pd.read_sql(f"SELECT {_EV_COLS} FROM status_events", con)
    info = _info(con)
    con.close()
    return polls, ev, info


def load_recent(db_path, minutes: int = 75):
    """Les `minutes` dernières minutes du collecteur, plus l'état de chaque station juste
    avant cette fenêtre (dernier événement connu). Même format que `load`."""
    # lecture seule (le collecteur écrit en même temps) ; as_uri() gère espaces et lecteurs Windows
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        last = con.execute("SELECT MAX(observed_at) FROM polls").fetchone()[0]
        if last is None:
            return None
        t0 = int(last) - minutes * 60
        polls = pd.read_sql("SELECT observed_at FROM polls WHERE observed_at >= ? ORDER BY observed_at",
                            con, params=(t0,))
        window = pd.read_sql(f"SELECT {_EV_COLS} FROM status_events WHERE observed_at >= ?", con, params=(t0,))
        before = pd.read_sql(
            f"""SELECT {', '.join('e.' + c.strip() for c in _EV_COLS.split(','))}
                FROM status_events e
                JOIN (SELECT station_id, MAX(observed_at) AS t FROM status_events
                      WHERE observed_at < ? GROUP BY station_id) l
                  ON e.station_id = l.station_id AND e.observed_at = l.t""", con, params=(t0,))
        info = _info(con)
    finally:
        con.close()
    return polls, pd.concat([before, window], ignore_index=True), info


def build_grid(polls, ev, info, step=STEP):
    p = polls.observed_at.to_numpy()
    t0 = (p[0] // step + 1) * step
    grid = np.arange(t0, p[-1] + 1, step)
    # dernier poll <= t
    idx = np.searchsorted(p, grid, side="right") - 1
    ok = (idx >= 0) & (grid - p[idx] <= MAX_POLL_AGE)
    g = pd.DataFrame({"t": grid[ok], "poll_t": p[idx[ok]]})

    stations = info.station_id.to_numpy()
    full = pd.DataFrame({
        "t": np.repeat(g.t.to_numpy(), len(stations)),
        "poll_t": np.repeat(g.poll_t.to_numpy(), len(stations)),
        "station_id": np.tile(stations, len(g)),
    }).sort_values("poll_t", kind="stable")

    ev = ev.sort_values("observed_at")
    out = pd.merge_asof(full, ev, left_on="poll_t", right_on="observed_at",
                        by="station_id", direction="backward")
    out = out.dropna(subset=["mechanical"])
    for c in ["mechanical", "ebike", "docks", "is_installed", "is_renting", "is_returning"]:
        out[c] = out[c].astype(np.int16)
    out["staleness"] = (out.poll_t - out.last_reported).clip(lower=0).astype(np.float32)
    out = out.drop(columns=["observed_at", "last_reported"])
    out = out.merge(info[["station_id", "lat", "lon", "capacity"]], on="station_id", how="left")
    return out.sort_values(["station_id", "t"]).reset_index(drop=True)
