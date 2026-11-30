"""Prédiction de disponibilité Vélib en service : probabilité d'avoir un vélo ou une place
à une station, à une heure donnée.

Se branche sur `StationsVelib(predicteur=...)` : l'objet s'appelle comme une fonction,
`predicteur(station_id, quand, besoin)`, et renvoie une probabilité (ou None si on ne
sait pas). Le routeur ne l'utilise qu'au-delà de 20 min ; avant, l'état en temps réel
suffit.

Fonctionnement :
- une fois par minute au plus, on lit les 75 dernières minutes du collecteur
  (`grille.load_recent`), on calcule les variables pour toutes les stations à l'instant
  le plus récent, et les classifieurs « ≥ 1 » donnent les probabilités à 15, 30 et
  60 min. Chaque appel ensuite n'est qu'une lecture en mémoire ;
- entre 0 et 60 min, on interpole entre l'état actuel (0 ou 1) et ces trois horizons ;
- au-delà de 60 min, on glisse vers la « climatologie » : la part du temps où la station
  avait un vélo (une place) ce type de jour à cette heure, apprise sur l'historique
  (poids de la prédiction à 60 min = 60 / délai) ;
- si le collecteur ne tourne plus (dernier relevé de plus de 10 min), on renvoie None :
  le coût traite alors la station comme non vérifiable, au lieu d'inventer.

Les modèles et la table de profils (`profiles.npz`) sont produits par
`scripts/velib_predict/train.py --final`.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np

HORIZONS = (15, 30, 60)
FENETRE_MIN = 75            # historique lu à chaque rafraîchissement (lags jusqu'à 60 min)
RAFRAICHIR_S = 60           # le collecteur relève chaque minute
AGE_MAX_S = 600             # au-delà, l'état du collecteur est trop vieux : on ne sait pas

# besoin → (cibles des classifieurs, nom dans la climatologie)
BESOINS = {
    "velo": (("mechanical", "ebike"), "bikes"),       # n'importe quel vélo
    "mecanique": (("mechanical",), "mechanical"),
    "electrique": (("ebike",), "ebike"),
    "place": (("docks",), "docks"),
}


def combiner(p0: float, p_h: dict[int, float], clim: float, delai_min: float) -> float:
    """Probabilité à `delai_min` minutes à partir de l'état actuel `p0` (0 ou 1), des
    prédictions `p_h` aux horizons 15/30/60 min et de la climatologie `clim`."""
    if delai_min <= 0:
        return float(p0)
    if delai_min <= HORIZONS[-1]:
        xs = (0,) + HORIZONS
        ys = (p0,) + tuple(p_h[h] for h in HORIZONS)
        return float(np.interp(delai_min, xs, ys))
    p60 = p_h[HORIZONS[-1]]
    if clim is None or np.isnan(clim):
        return float(p60)
    w = HORIZONS[-1] / delai_min
    return float(w * p60 + (1 - w) * clim)


def _au_moins_un(probas: list[np.ndarray]) -> np.ndarray:
    """P(au moins un parmi plusieurs types), en supposant les types indépendants.
    Approximation (un peu optimiste si méca et élec manquent en même temps) ; à remplacer
    par un classifieur « ≥ 1 vélo, tous types » au prochain réentraînement."""
    manque = np.ones_like(probas[0])
    for p in probas:
        manque = manque * (1 - p)
    return 1 - manque


class PredicteurVelib:
    def __init__(self, db_path: Path, models_dir: Path, horloge: Callable[[], float] = time.time):
        import lightgbm as lgb          # dépendances lourdes chargées seulement ici

        self.db_path = Path(db_path)
        self.models_dir = Path(models_dir)
        self.horloge = horloge
        self.table = dict(np.load(self.models_dir / "profiles.npz"))
        self.modeles = {(tgt, h): lgb.Booster(model_file=str(self.models_dir / f"clf_{tgt}_{h}.txt"))
                        for tgt in ("mechanical", "ebike", "docks") for h in HORIZONS}
        if any(c.startswith("w_") for m in self.modeles.values() for c in m.feature_name()):
            raise ValueError("ces modèles utilisent la météo : non pris en charge en service pour l'instant")
        self._calcul_t = 0.0            # horloge du dernier rafraîchissement
        self._obs_t: Optional[int] = None   # instant (epoch) de l'état utilisé
        self._dernier_poll: Optional[int] = None
        self._index: dict[int, int] = {}
        self._p: dict = {}              # (cible, h) → probabilités par station
        self._p0: dict = {}             # cible → état actuel (≥ 1) par station

    # ------------------------------------------------------------------ construction
    @classmethod
    def depuis_reglages(cls, settings) -> Optional["PredicteurVelib"]:
        """Le prédicteur si la base, les modèles et les bibliothèques sont là, sinon None."""
        modeles = settings.velib_models_dir
        if not settings.velib_db_path.exists() or not (modeles / "profiles.npz").exists():
            return None
        try:
            return cls(settings.velib_db_path, modeles)
        except ImportError as e:
            print(f"   [prédicteur Vélib désactivé : {e.name} manquant (pip install -e \".[prediction]\")]")
        except Exception as e:
            print(f"   [prédicteur Vélib désactivé : {e}]")
        return None

    # ------------------------------------------------------------------ calcul
    def rafraichir(self, force: bool = False) -> None:
        """Recalcule les probabilités de toutes les stations (au plus une fois par minute)."""
        if not force and self.horloge() - self._calcul_t < RAFRAICHIR_S:
            return
        from guideo.velib import grille, variables as F

        self._calcul_t = self.horloge()
        self._obs_t, self._index, self._p, self._p0 = None, {}, {}, {}
        lu = grille.load_recent(self.db_path, FENETRE_MIN)
        if lu is None or lu[0].empty:
            return
        polls, ev, info = lu
        self._dernier_poll = int(polls.observed_at.max())
        if self.horloge() - self._dernier_poll > AGE_MAX_S:
            return                       # collecteur arrêté : on ne sait pas
        grid = grille.build_grid(polls, ev, info)
        if grid.empty:
            return
        df = F.build(grid, info[["station_id", "lat", "lon"]])
        t = int(df.t.max())
        now = df.loc[(df.t == t).to_numpy() & (df.ok == 1).to_numpy()].reset_index(drop=True)
        if now.empty:
            return
        F.apply_profile_table(now, self.table)
        for (tgt, h), m in self.modeles.items():
            self._p[(tgt, h)] = m.predict(now[m.feature_name()])
        for tgt in ("mechanical", "ebike", "docks"):
            self._p0[tgt] = (now[tgt].to_numpy() >= 1).astype(float)
        self._index = {int(s): i for i, s in enumerate(now.station_id.to_numpy())}
        self._obs_t = t

    def __call__(self, station_id: int, quand: datetime, besoin: str) -> Optional[float]:
        """Probabilité d'avoir ce dont on a `besoin` (velo, mecanique, electrique, place)
        à la station `station_id` à `quand` (datetime locale, comme dans le routeur)."""
        if besoin not in BESOINS:
            raise ValueError(f"besoin inconnu : {besoin!r} ({', '.join(BESOINS)})")
        self.rafraichir()
        i = self._index.get(int(station_id))
        if self._obs_t is None or i is None:
            return None
        cibles, nom_clim = BESOINS[besoin]
        p0 = float(_au_moins_un([self._p0[c][i:i + 1] for c in cibles])[0])
        p_h = {h: float(_au_moins_un([self._p[(c, h)][i:i + 1] for c in cibles])[0]) for h in HORIZONS}
        cible_epoch = quand.timestamp()
        delai = (cible_epoch - self._obs_t) / 60
        clim = float("nan")
        if delai > HORIZONS[-1]:
            from guideo.velib.variables import calendar
            cal = calendar(np.array([int(cible_epoch)]))
            minutes = int(round(float(cal.hour.iloc[0]) * 60))
            clim = float(climatologie(self.table, station_id, int(cal.day_off.iloc[0]), minutes, nom_clim))
        return combiner(p0, p_h, clim, delai)

    @property
    def etat(self) -> str:
        """Résumé lisible (pour les scripts d'essai)."""
        if self._obs_t is None:
            if self._dernier_poll is None:
                return "aucune donnée du collecteur"
            return f"collecteur arrêté depuis {(self.horloge() - self._dernier_poll) / 60:.0f} min"
        return (f"{len(self._index)} stations, état de "
                f"{datetime.fromtimestamp(self._obs_t):%d/%m %H:%M}")


def climatologie(table, station_id, day_off, minutes, nom) -> float:
    from guideo.velib.variables import climatology
    return float(climatology(table, [station_id], [day_off], [minutes], nom)[0])
