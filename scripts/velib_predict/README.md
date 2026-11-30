# Prédicteur Vélib à la station — v3 (branché sur le routeur)

Prévoit, pour chaque station et à 15 / 30 / 60 min :
- le nombre de vélos mécaniques, de vélos électriques et de places libres ;
- la probabilité d'avoir **au moins un** vélo mécanique / électrique / une place (sortie à privilégier pour le routage Guideo).

Le code commun est dans le paquet : `guideo.velib.grille` (journal → grille 5 min),
`guideo.velib.variables` (variables, profils), `guideo.velib.meteo`, et
`guideo.velib.prediction` (le service utilisé par le routeur). Ce dossier contient les
scripts et les modèles (`out\`).

## Dans le routeur

`calculateur_par_defaut` charge le prédicteur automatiquement si `out\profiles.npz` et les
modèles existent et si les dépendances sont installées (`pip install -e ".[prediction]"`).
Pour un départ dans plus de 20 min, chaque station candidate reçoit alors une probabilité
d'avoir un vélo / une place au lieu de « non vérifiable » :

- une fois par minute au plus, le service lit les 75 dernières minutes du collecteur et
  prédit toutes les stations (~1 s) ; ensuite chaque appel est une lecture en mémoire ;
- entre 0 et 60 min, interpolation entre l'état actuel et les prédictions à 15/30/60 min ;
- au-delà, glissement vers la disponibilité habituelle de la station ce type de jour à
  cette heure (poids de la prédiction à 60 min = 60 / délai) ;
- si le collecteur est arrêté depuis plus de 10 min : « inconnu » (None).

Autre dossier de modèles : variable d'environnement `GUIDEO_VELIB_MODELS`.

## Utilisation

Depuis ce dossier (`scripts\velib_predict`) :

```bat
pip install -e "..\..[prediction]"
python prepare.py ..\..\data\velib.sqlite ..\..\data\grid.parquet
python train.py ..\..\data\grid.parquet ..\..\data\velib.sqlite out --final > train.log 2>&1
python predict.py ..\..\data\velib.sqlite out 6245 6293
```

- `prepare.py` : journal du collecteur → grille 5 min (~1 min).
- `train.py --final` : évaluation puis réentraînement sur toutes les données (~50 min) ; écrit aussi `out\profiles.npz` pour le service. `--final-only` saute l'évaluation et réutilise les itérations du `out\eval.json` existant (~30 min).
- Dates automatiques : test = 7 derniers jours, validation = 2 jours d'avant. Forçables : `--test-start=2026-11-20 --val-start=2026-11-18`.
- `predict.py` passe par le même service que le routeur : probabilités dans 15, 30, 60 et 120 min (vélo tous types, mécanique, électrique, place). Sans identifiant : les 10 stations les plus incertaines.

### Météo (optionnelle, désactivée dans les modèles livrés)

```bat
python weather.py ..\..\data\weather.csv
python train.py ... --weather=..\..\data\weather.csv
```

`weather.py` télécharge la météo horaire de Paris (Open-Meteo, sans clé) : 92 derniers jours + 2 jours de prévision, fusionnés avec le fichier existant. **Le relancer régulièrement** (au moins une fois par mois) pour garder tout l'historique. Variables : température, pluie de l'heure, pluie des 2 dernières heures, vent, pluie prévue à l'horizon.

## Fonctionnement

- **Grille** : état de chaque station toutes les 5 min, uniquement aux instants où le collecteur tournait (table `polls`).
- **Variables** : état actuel, variations sur 15/30/60 min, capacité, remplissage, ancienneté du dernier rapport, heure, jour, férié, vacances scolaires, remplissage et tendance des 6 stations voisines, profil historique de la station au moment visé (lissé selon le nombre de jours observés).
- Après calcul des variables sur la grille 5 min, on ne garde qu'un instant sur deux (10 min) : mémoire et calcul divisés par deux, décalages exacts.
- **Modèles** : LightGBM global, un par cible × horizon. Régression L1 ou L2 choisie sur la validation (L1 gagne partout), classifieur binaire pour « ≥ 1 ». Taux d'apprentissage 0,1, 500 itérations max.

## Résultats (test 20/11 → 30/11, gain par rapport à « ce sera comme maintenant »)

Probabilités « ≥ 1 » : score de Brier **-23 à -37 %**, -21 à -39 % sur la pointe du matin en semaine.

Nombre prévu, erreur absolue moyenne :

| | 15 min | 30 min | 60 min |
|---|---|---|---|
| Vélos méca | -11 % | -10 % | -1 % |
| Vélos élec | -5 % | -5 % | -7 % |
| Places | -1 % | -4 % | -9 % |
| Places, semaine 7-10 h | -5 % | -14 % | -23 % |
| Vélos élec, semaine 7-10 h | -2 % | -8 % | -21 % |

**Météo** (même découpage, avec / sans) : aucun gain, écarts de ±1 % (bruit), voire -3 % sur les vélos électriques à 60 min le matin. Avec un mois de données (78 h de pluie), température et vent servent surtout à reconnaître le jour. À réévaluer avec plusieurs mois.

## Limites du service

- « Vélo tous types » = 1 − P(pas de méca) × P(pas d'élec), en supposant les deux indépendants : un peu optimiste. À remplacer par un classifieur dédié au prochain réentraînement.
- Le service ne gère pas encore les modèles entraînés avec la météo.

## Historique

- v0 (05/11) : 5 jours, sans matins de semaine.
- v1 (17/11) : 3 semaines, matins de semaine ; choix L1/L2.
- v2 (27/11) : 1 mois ; dates automatiques ; 2 h 15 d'entraînement.
- v3 (30/11) : entraînement 4× plus court (mêmes performances), mémoire divisée par deux, météo testée.
- 30/11 : code déplacé dans `guideo.velib`, service de prédiction branché sur le routeur.

## Limites connues

- Vélos mécaniques à 60 min et places à 15 min : pas mieux que la persistance.
- Calendrier des fériés / vacances codé en dur dans `guideo/velib/variables.py`, à compléter.
