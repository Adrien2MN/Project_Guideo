"""Transforme le journal de changements Vélib (SQLite) en grille 5 min pour l'entraînement.

Usage : python prepare.py ..\\..\\data\\velib.sqlite ..\\..\\data\\grid.parquet
(le code est dans guideo.velib.grille)
"""
import sys

from guideo.velib.grille import build_grid, load

if __name__ == "__main__":
    db = sys.argv[1] if len(sys.argv) > 1 else "velib.sqlite"
    out = sys.argv[2] if len(sys.argv) > 2 else "grid.parquet"
    polls, ev, info = load(db)
    grid = build_grid(polls, ev, info)
    grid.to_parquet(out, index=False)
    print(f"{len(grid):,} lignes, {grid.station_id.nunique()} stations, "
          f"{grid.t.nunique()} instants observés")
