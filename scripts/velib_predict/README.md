# Prédicteur Vélib à la station — v3

Prévoit, pour chaque station et à 15 / 30 / 60 min :
- le nombre de vélos mécaniques, de vélos électriques et de places libres ;
- la probabilité d'avoir **au moins un** vélo mécanique / électrique / une place (sortie à privilégier pour le routage Guideo).

## Utilisation

Depuis ce dossier (`scripts\velib_predict_v0\velib_predict`) :

```bat
pip install lightgbm pandas pyarrow scikit-learn
python prepare.py ..\..\..\data\velib.sqlite ..\..\..\data\grid.parquet
python train.py ..\..\..\data\grid.parquet ..\..\..\data\velib.sqlite out --final > train.log 2>&1
python predict.py ..\..\..\data\velib.sqlite out 6245 6293
```

- `prepare.py` : journal du collecteur → grille 5 min (~1 min).
- `train.py --final` : évaluation puis réentraînement sur toutes les données (~50 min). `--final-only` saute l'évaluation et réutilise les itérations du `out\eval.json` existant (~30 min).
- Dates automatiques : test = 7 derniers jours, validation = 2 jours d'avant. Forçables : `--test-start=2026-11-20 --val-start=2026-11-18`.
- `predict.py` lit directement la base du collecteur. Sans identifiant de station, il prédit toutes les stations.

### Météo (optionnelle, désactivée dans les modèles livrés)

```bat
python weather.py ..\..\..\data\weather.csv
python train.py ... --weather=..\..\..\data\weather.csv
python predict.py ... --weather=..\..\..\data\weather.csv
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

## Historique

- v0 (05/11) : 5 jours, sans matins de semaine.
- v1 (17/11) : 3 semaines, matins de semaine ; choix L1/L2.
- v2 (27/11) : 1 mois ; dates automatiques ; 2 h 15 d'entraînement.
- v3 (30/11) : entraînement 4× plus court (mêmes performances), mémoire divisée par deux, météo testée.

## Limites connues

- Vélos mécaniques à 60 min et places à 15 min : pas mieux que la persistance.
- Calendrier des fériés / vacances codé en dur dans `features.py`, à compléter.
