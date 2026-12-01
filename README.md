# Guideo

Planificateur d'itinéraires multimodal et personnalisé pour Paris (Vélib, transports IDFM via PRIM), avec intégration à l'agenda.

> Projet portfolio en cours. Phase actuelle : **0 — collecte des données**.

## Installation (Windows / Anaconda)

Dans **Anaconda Prompt**, depuis le dossier du projet :

```bat
conda create -n guideo python=3.12 -y
conda activate guideo
pip install -e ".[dev,analysis]"
copy .env.example .env
```

Ouvre ensuite `.env` et colle ta clé PRIM après `PRIM_API_KEY=`.

## Vérifier que tout marche

```bat
pytest
python scripts\check_prim.py
```

`check_prim.py` demande un itinéraire La Défense → Châtelet. Si tu vois une liste de trajets avec leurs étapes, ta clé fonctionne.

## Lancer le collecteur Vélib

```bat
python -m guideo.velib.collector
```

Il interroge le flux Vélib chaque minute et enregistre dans `data\velib.sqlite` uniquement les stations dont l'état a changé (vélos mécaniques, électriques, places libres). Laisse la fenêtre ouverte ; `Ctrl+C` pour l'arrêter. Tu peux le relancer à tout moment : il reprend là où il en était.

Pour voir ce qui a été collecté :

```bat
python scripts\velib_stats.py
```

Les journaux sont dans `data\logs\`.

### Le lancer automatiquement à l'ouverture de session (optionnel)

1. Crée un fichier `start_collector.bat` contenant :
   ```bat
   call %USERPROFILE%\anaconda3\Scripts\activate.bat guideo
   cd /d C:\chemin\vers\guideo
   python -m guideo.velib.collector
   ```
2. Ouvre le **Planificateur de tâches** Windows → *Créer une tâche de base* → déclencheur *À l'ouverture de session* → action *Démarrer un programme* → ce fichier `.bat`.

Pense aussi à empêcher la mise en veille si tu veux des données continues.

## Réseau des rues et relief

Guideo calcule lui-même les trajets à pied et à vélo, car l'API Navitia de PRIM ne gère pas le vélo. Le temps de chaque tronçon de rue dépend de sa pente, dans chaque sens, et du type de vélo (`src/guideo/streets/speed.py`).

À faire une fois (quelques minutes) :

```bat
pip install -e ".[streets]"
python scripts\build_street_graph.py --check
python scripts\build_street_graph.py
```

Le premier appel vérifie seulement l'API altimétrique de l'IGN. Le second télécharge les rues depuis OpenStreetMap, ajoute l'altitude de chaque intersection et enregistre les graphes dans `data\streets\`.

Puis, pour voir l'effet du relief sur tes trajets :

```bat
python scripts\compare_bike.py
```

## Interpréteur d'activités et mémoire personnelle

Une phrase comme « je grimpe à Issy lundi soir » devient un événement d'agenda (lieu + créneau), qui servira ensuite au calcul du trajet.

```bat
pip install -e ".[interpreteur]"
ollama pull ministral-3:8b-instruct-2512-q4_K_M
python scripts\test_interpreteur.py --discuter
```

- **Le LLM (local, via Ollama) comprend le sens** : quelle activité, quels mots désignent le lieu, la personne, le film. Il ne voit jamais la mémoire personnelle, donc aucune adresse.
- **Le code fait le reste** : il lit le jour et l'heure dans la phrase, retrouve le lieu ou le contact dans la mémoire, complète les horaires et pose une question quand il manque quelque chose.
- **La mémoire commence vide** (`data\memoire\memoire.json`, hors git) et se remplit avec tes réponses, tes choix et tes corrections. Les habitudes y sont stockées comme des observations (une par activité validée), dont on tire l'heure et la durée habituelles. Chaque modification est tracée dans `data\memoire\journal.jsonl`.
- **Les connaissances générales** (une soirée commence vers 20h, un déjeuner vers midi...) sont dans `src\guideo\memoire\connaissances_generales.toml`. Elles ne servent que tant qu'aucune habitude personnelle n'existe.

Évaluation, avec une mémoire de test fixe (`tests\eval\memoire_eval.json`) pour que les scores soient comparables :

```bat
python scripts\eval_interpreteur.py -v
```

**Données personnelles.** La mémoire contient des adresses de tiers (tes contacts) : elle reste sur la machine et n'est jamais envoyée au LLM. Tout est lisible et modifiable dans le fichier, et `Memoire.supprimer()` efface une entité avec ses observations.

Les séances de cinéma viennent d'une bibliothèque non officielle qui lit le site d'Allociné : usage personnel uniquement.

## Agenda et trajets autour des événements

Quand un événement est validé dans `test_interpreteur.py --discuter`, il entre dans l'agenda (`data\agenda\agenda.json`) avec un trajet aller et un trajet retour, et `data\agenda\guideo.ics` est réécrit (à importer ou à abonner dans ton agenda : les trajets y bloquent le temps de déplacement).

- **Niveau 1** : sans autre événement autour, départ de chez toi et retour chez toi.
- **Niveau 2** : si un événement finit peu avant (moins de 6 h), on part de là-bas. Si l'écart laisse au moins 30 min à la maison, Guideo te fait repasser chez toi, sinon il calcule le trajet direct. Si même le trajet direct arrive après le début, l'événement porte une alerte. Toute la journée est recalculée à chaque ajout : le trajet retour de l'événement précédent change en conséquence.
- **Activités souples ou fixes.** Une activité souple (escalade, sport, repas, soirée, visite) peut se prolonger pour partir juste à temps au lieu d'attendre, s'écourter un peu pour ne pas être en retard, ou commencer un peu plus tard si l'on arrive en retard, dans des limites propres à chaque activité. Une activité fixe (cinéma, spectacle, rendez-vous) ne bouge pas : on arrive avant, on repart dès la fin. Le réglage par défaut est dans `connaissances_generales.toml` ; `scripts\agenda.py --souple ID` ou `--fixe ID` le change pour un événement.
- **Les trajets ne sont pas des événements** : ils sont rattachés à un événement et recalculés en entier à chaque ajout, donc jamais figés et jamais considérés comme un conflit. Dans le `.ics`, ils sont marqués `X-GUIDEO-TYPE:trajet` (catégorie « Trajet »). Pour qu'un trajet devenu inutile disparaisse aussi de ton agenda, abonne-toi au fichier plutôt que de l'importer une fois.
- **Calcul des trajets** (`src\guideo\trajets`) : PRIM pour les transports en commun (clé `PRIM_API_KEY`), les **trajets hybrides** Vélib + transports, les graphes des rues pour le vélo et la marche s'ils sont construits, sinon une estimation à vol d'oiseau, signalée comme telle. Le meilleur selon la fonction de coût est retenu (voir ci-dessous), les autres sont cités.
- Les réglages (marge d'arrivée, temps minimal à la maison, fenêtre de 6 h) sont dans `connaissances_generales.toml`, section `[trajets]`.

```bat
python scripts\agenda.py                       :: les 7 prochains jours
python scripts\agenda.py --supprimer ID        :: retire un événement et recalcule la journée
python scripts\agenda.py --replanifier 2026-11-20
```

## Trajets hybrides : Vélib + transports

C'est la plus-value de Guideo : éviter les « petits changements » en rejoignant ou en quittant les transports à vélo. Exemple : de Henri-Martin à Issy, Vélib en descente jusqu'à Javel puis RER C direct, au lieu du RER C avec changement de sens à Champ de Mars.

- **Comment** (`trajets/hybride.py`) : Navitia renvoie, pour chaque tronçon, tous ses arrêts et leurs horaires. Guideo essaie de rejoindre en Vélib n'importe quel arrêt d'un tronçon pour monter dans le même train (premier kilomètre), ou de descendre à n'importe quel arrêt pour finir en Vélib (dernier kilomètre). Aucun appel PRIM de plus : on réutilise les horaires déjà reçus.
- **Le Vélib** compte la marche jusqu'à la station la plus proche, la prise et la dépose du vélo, le trajet sur le graphe avec relief, la marche jusqu'au quai et l'accès au quai. Les stations viennent de la base du collecteur ; pour un départ dans les 20 min, leur état en temps réel écarte les stations vides ou pleines.
- **La fonction de coût** (`trajets/cout.py`) départage les options en minutes équivalentes : 5 min par correspondance, 2 min si les stations ne sont pas vérifiables, le risque de station vide ou pleine, et l'effort au-delà de 10 min de pédalage. Les horaires affichés restent les vrais.
- Pour l'essayer en vrai sur les trajets de référence :

```bat
python scripts\essai_hybride.py                 :: arriver dans 45 min
python scripts\essai_hybride.py --partir        :: partir maintenant
```

## Calibrer la vitesse à vélo selon la pente

`notebooks\calibration_vitesse_pente.ipynb` ajuste les vitesses du routeur sur tes propres traces (`data\traces\all_segments.csv`, produit par `analyze_trace.py`). Il fournit le nettoyage, les graphiques, une validation qui exclut une trace entière à chaque fois et deux modèles de référence ; les cellules **À TOI** sont les modèles à écrire (forme actuelle réajustée, modèle physique de puissance, contexte). Une cellule non faite est ignorée : le notebook tourne toujours de bout en bout.

```bat
pip install -e ".[notebook]"
```

Ouvre ensuite le notebook dans VS Code et choisis l'environnement `.venv` comme noyau.

## Synchronisation avec Google Agenda

Guideo écrit dans un agenda secondaire **« Guideo »** qu'il crée dans ton compte Google : tes activités et tous les trajets. Il lit aussi ton agenda principal, sans pouvoir le modifier, pour que les trajets tiennent compte de tes autres rendez-vous (niveau 2). Les mises à jour sont immédiates, contrairement à un abonnement `.ics` que Google ne relit que toutes les quelques heures.

**Mise en place (une fois)**
1. Google Cloud Console : crée un projet, active **Google Calendar API**.
2. Écran de consentement OAuth : type « Externe », statut « Test », ajoute ton adresse comme **utilisateur test**. Niveaux d'accès : `calendar.app.created` (gérer l'agenda « Guideo ») et `calendar.events.readonly` (lire les autres), rien d'autre.
3. Identifiant OAuth de type **Application de bureau** : télécharge le JSON dans `data\google\credentials.json`.
4. `pip install -e ".[google]"` puis `python scripts\agenda.py --synchroniser` : une page Google s'ouvre pour donner l'accord (jeton gardé dans `data\google\token.json`). En statut « Test », Google redemande cet accord environ tous les 7 jours.

**Ensuite**
- Chaque événement validé dans `test_interpreteur.py --discuter` est envoyé tout de suite (après lecture des rendez-vous Google du même jour).
- `python scripts\agenda.py --synchroniser` relit ton agenda principal sur 14 jours, replanifie les jours qui ont changé et renvoie tout.
- Pour que ça se fasse tout seul : Planificateur de tâches Windows → « Créer une tâche de base » → toutes les 15 minutes (ou toutes les heures) → programme `scripts\synchro_google.bat`. Le journal est dans `data\logs\synchro_google.log`.

**Lieux des rendez-vous Google.** Guideo place un rendez-vous grâce à son champ « Lieu » (un lieu qu'il connaît, sinon une adresse géocodée) ; sans lieu, il cherche dans le titre un lieu connu ou un « chez <contact> ». Sinon, pas de trajet. `python scripts\agenda.py --lieux` te demande où ont lieu les rendez-vous à venir restés sans lieu (en langage courant : « clinique vet16 près de la Muette » ; Guideo cherche le nom autour du quartier dit, ou de chez toi, et propose aussi tous les lieux de la même catégorie alentour) et l'apprend (le lieu Google, ou le titre, devient un alias) : les suivants au même lieu ou au même titre seront placés tout seuls.

Guideo ne supprime dans Google que ce qu'il y a lui-même créé (repéré par ses propriétés privées). Les rendez-vous de ton agenda principal ne sont jamais recopiés dans « Guideo » : seuls leurs trajets le sont. Le texte du lieu d'un rendez-vous (et lui seul) est envoyé au géocodage de l'IGN pour le situer, avec un cache dans `data\google\lieux.json`.

## Serveur pour l'application mobile

La conversation (questions, proposition, agenda, trajets) est dans `src\guideo\dialogue`, commune à la console et au serveur. Le serveur FastAPI (`src\guideo\api`) la pilote par requêtes HTTP : quand Guideo pose une question, il la renvoie au téléphone et attend la réponse.

```bat
pip install -e ".[serveur]"
python scripts\serveur.py --local      :: essais depuis ce PC : http://localhost:8000/docs
python scripts\serveur.py              :: réseau local (téléphone sur le même Wi-Fi) ; exige GUIDEO_JETON dans .env
```

- `POST /dialogue {"phrase": "..."}` démarre une conversation ; la réponse contient les `messages`, des `cartes` (proposition, événement ajouté avec ses trajets) et la `question` en attente (`texte`, `choix` avec ses `options`, ou `oui_non`).
- `POST /dialogue/{id}/reponse` avec `{"texte": ...}`, `{"choix": 0}` ou `{"oui": true}` selon la question.
- `GET /agenda?jours=7` : les événements à venir et leurs trajets.
- Une seule conversation à la fois : une nouvelle phrase abandonne la précédente.

## Le modèle de données

| Table | Contenu |
|---|---|
| `station_info` | Nom, position, capacité de chaque station (rafraîchi chaque jour) |
| `status_events` | Un enregistrement par changement d'état d'une station |
| `polls` | Chaque interrogation réussie du flux |

**Important pour la modélisation :** une station sans événement pendant une période *et* couverte par des `polls` n'a pas changé. Une période sans `polls` est une donnée manquante (PC éteint, coupure réseau), pas une station stable.

## Structure

```
src/guideo/
  config.py           paramètres (.env)
  velib/client.py     lecture du flux GBFS Vélib
  velib/storage.py    stockage SQLite en journal d'événements
  velib/collector.py  boucle de collecte
  prim/client.py      client de l'API Navitia de PRIM
  memoire/            mémoire personnelle + connaissances générales
  interpreteur/       phrase -> événement (LLM, lecture du texte, cinéma, géocodage)
  trajets/            trajet entre deux points (PRIM, hybrides Vélib + transports, rues, estimation), fonction de coût
  velib/stations.py   stations Vélib proches d'un point, disponibilité
  agenda/             agenda local, trajets aller/retour, planification de la journée, export .ics
  google_agenda/      synchronisation avec Google Agenda (agenda « Guideo » + lecture de l'agenda principal)
  dialogue/           la conversation (console et application), via des entrées/sorties interchangeables
  api/                serveur FastAPI pour l'application mobile
scripts/              vérifications et statistiques rapides
tests/
```

## Sources de données

- [Vélib Métropole – disponibilité temps réel](https://transport.data.gouv.fr/datasets/velib-velos-et-bornes-disponibilite-temps-reel) (licence ODbL)
- [PRIM – Île-de-France Mobilités](https://prim.iledefrance-mobilites.fr) (licence Mobilités)
