"""Trouver un lieu décrit en langage courant : « clinique vet16 près de la Muette », « le dentiste
rue de Passy », « la pharmacie à côté de chez moi », sans avoir à chercher l'adresse exacte.

1. On sépare le QUOI du OÙ : « clinique vet16 » / « la Muette » (près de, à côté de, vers, rue...).
2. Le OÙ devient un point : la mémoire d'abord (« chez moi », un lieu ou une zone connus), sinon
   l'IGN, le résultat le plus probable près de chez soi. Sans OÙ : autour de chez soi.
3. On cherche le QUOI autour de ce point seulement (quelques km) :
   - par son nom, dans OpenStreetMap (Nominatim), en essayant quelques variantes
     (« vet16 » -> « vet 16 », « véto » -> « vétérinaire ») ;
   - par sa catégorie (vétérinaire, dentiste, pharmacie...), dans OpenStreetMap (Overpass) :
     même si le nom est mal écrit ou incomplet, tous les vétérinaires du coin sont proposés.
4. Les candidats sont classés par ressemblance du nom, puis par distance au point.
Le titre de l'événement sert d'indice de catégorie (« Véto détartrage » -> vétérinaire).
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from typing import Callable, Optional

from rapidfuzz import fuzz

from guideo.memoire.memoire import normaliser

from . import geo

RAYON_M = 2000            # autour du point dit ; 3 km autour de chez soi quand aucun point n'est dit
RAYON_DOMICILE_M = 3000

# Mots qui introduisent le OÙ (l'ordre compte : les plus longs d'abord)
SEPARATEURS = r"(?:pr[eè]s de|à c[oô]t[eé] de|a cote de|du c[oô]t[eé] de|au niveau de|vers|en face de|dans le quartier de|quartier|à|a|au|aux|sur)"
MOI = {"moi", "chez moi", "la maison", "maison", "domicile"}

# Catégories reconnues -> étiquettes OpenStreetMap (et mots qui les désignent)
CATEGORIES = [
    (("veterinaire", "veto", "vet", "clinique veterinaire"), ('"amenity"="veterinary"',)),
    (("dentiste", "orthodontiste"), ('"amenity"="dentist"', '"healthcare"="dentist"')),
    (("medecin", "docteur", "generaliste", "cabinet medical"), ('"amenity"="doctors"', '"healthcare"="doctor"')),
    (("kine", "kinesitherapeute", "osteo", "osteopathe"), ('"healthcare"="physiotherapist"', '"healthcare"="osteopath"')),
    (("pharmacie",), ('"amenity"="pharmacy"',)),
    (("hopital", "urgences"), ('"amenity"="hospital"',)),
    (("laboratoire", "prise de sang", "analyses"), ('"healthcare"="laboratory"',)),
    (("ophtalmo", "ophtalmologue", "opticien"), ('"healthcare:speciality"="ophthalmology"', '"shop"="optician"')),
    (("coiffeur", "barbier"), ('"shop"="hairdresser"',)),
    (("banque",), ('"amenity"="bank"',)),
    (("poste", "la poste"), ('"amenity"="post_office"',)),
    (("mairie",), ('"amenity"="townhall"',)),
    (("salle de sport", "fitness"), ('"leisure"="fitness_centre"',)),
    (("piscine",), ('"leisure"="sports_centre"]["sport"="swimming"', '"leisure"="swimming_pool"]["access"!="private"')),
    (("escalade", "bloc", "grimpe"), ('"sport"="climbing"',)),
    (("restaurant", "resto"), ('"amenity"="restaurant"',)),
    (("bar",), ('"amenity"="bar"',)),
    (("cafe",), ('"amenity"="cafe"',)),
    (("boulangerie",), ('"shop"="bakery"',)),
    (("supermarche", "courses"), ('"shop"="supermarket"',)),
    (("cinema", "cine"), ('"amenity"="cinema"',)),
    (("theatre",), ('"amenity"="theatre"',)),
    (("bibliotheque", "mediatheque"), ('"amenity"="library"',)),
    (("garage", "mecanicien"), ('"shop"="car_repair"',)),
]
# Nom de la catégorie pour Nominatim (« vétérinaire » y désigne amenity=veterinary) : secours si Overpass est indisponible
LIBELLES = {
    '"amenity"="veterinary"': "vétérinaire", '"amenity"="dentist"': "dentiste", '"amenity"="doctors"': "médecin",
    '"healthcare"="physiotherapist"': "kinésithérapeute", '"amenity"="pharmacy"': "pharmacie",
    '"amenity"="hospital"': "hôpital", '"healthcare"="laboratory"': "laboratoire d'analyses",
    '"shop"="optician"': "opticien", '"shop"="hairdresser"': "coiffeur", '"amenity"="bank"': "banque",
    '"amenity"="post_office"': "bureau de poste", '"amenity"="townhall"': "mairie",
    '"leisure"="fitness_centre"': "salle de sport", '"sport"="climbing"': "escalade",
    '"amenity"="restaurant"': "restaurant", '"amenity"="bar"': "bar", '"amenity"="cafe"': "café",
    '"shop"="bakery"': "boulangerie", '"shop"="supermarket"': "supermarché", '"amenity"="cinema"': "cinéma",
    '"amenity"="theatre"': "théâtre", '"amenity"="library"': "bibliothèque", '"shop"="car_repair"': "garage",
}
# Serveurs Overpass : le principal est parfois saturé (erreurs 502/504), on essaie les suivants
SERVEURS_OVERPASS = ["https://overpass-api.de/api/interpreter",
                     "https://overpass.kumi.systems/api/interpreter",
                     "https://overpass.private.coffee/api/interpreter"]
ABREVIATIONS = {"veto": "vétérinaire", "vet": "vétérinaire", "kine": "kinésithérapeute", "resto": "restaurant",
                "ophtalmo": "ophtalmologue", "osteo": "ostéopathe", "doc": "docteur", "ciné": "cinéma"}
MOTS_VIDES = {"le", "la", "les", "l", "un", "une", "du", "de", "des", "mon", "ma", "mes", "chez"}


def decouper(texte: str) -> tuple[str, Optional[str]]:
    """« clinique vet16 près de la muette » -> (« clinique vet16 », « la muette »)."""
    t = texte.strip()
    m = re.search(rf"\s+{SEPARATEURS}\s+(.+)$", t, flags=re.I)
    if m and m.start() > 0:
        quoi, ou = t[:m.start()].strip(), m.group(1).strip()
        # « rue de Passy », « avenue Mozart » : le séparateur n'a pas été dit, mais c'est une rue
        return quoi, ou
    m = re.search(r"\s+((?:\d+\s*(?:bis|ter)?\s*,?\s*)?(?:rue|avenue|av\.?|boulevard|bd|place|quai|square|allée|impasse)\b.+)$",
                  t, flags=re.I)
    if m:
        return t[:m.start()].strip(), m.group(1).strip()
    return t, None


def categories(*textes: str) -> list[str]:
    """Étiquettes OpenStreetMap évoquées par les textes (réponse, titre de l'événement)."""
    n = " " + " ".join(normaliser(x) for x in textes if x) + " "
    trouvees = []
    for mots, etiquettes in CATEGORIES:
        if any(f" {m} " in n or re.search(rf" {m}\d", n) for m in mots):  # « vet16 » contient « vet »
            trouvees += [e for e in etiquettes if e not in trouvees]
    return trouvees


def variantes(nom: str) -> list[str]:
    """Quelques formes du nom pour la recherche OpenStreetMap (secours quand Google ne répond pas).

    Pas de liste d'orthographes au cas par cas : seulement ce qu'une transcription orale fait varier
    en général (lettres et chiffres collés ou séparés, abréviations, mots génériques en trop).
    La comparaison des noms trouvés, elle, ignore espaces, accents et ponctuation.
    """
    v = [nom]
    separe = re.sub(r"(?<=[A-Za-zÀ-ÿ])(?=\d)|(?<=\d)(?=[A-Za-zÀ-ÿ])", " ", nom)
    v.append(separe)
    mots = [ABREVIATIONS.get(normaliser(m), m) for m in separe.split()]
    v.append(" ".join(mots))
    for base in (nom, separe):  # sans les mots génériques : « clinique vet16 » -> « vet16 », « vet 16 »
        reste = [m for m in base.split() if normaliser(m) not in MOTS_VIDES | {"clinique", "cabinet"}]
        if reste:
            v.append(" ".join(reste))
    return list(dict.fromkeys(x for x in v if x.strip()))


# ---------------------------------------------------------------------------- sources
def _boite(lat: float, lon: float, rayon_m: float) -> str:
    dlat, dlon = rayon_m / 111_000, rayon_m / (111_000 * 0.66)  # 0.66 ~ cos(48.8°)
    return f"{lon - dlon},{lat + dlat},{lon + dlon},{lat - dlat}"


def nominatim_autour(texte: str, centre: tuple[float, float], rayon_m: float) -> list[dict]:
    attente = 1.0 - (time.monotonic() - geo._dernier_appel_nominatim)
    if attente > 0:
        time.sleep(attente)
    params = urllib.parse.urlencode({"q": texte, "format": "jsonv2", "limit": 10, "countrycodes": "fr",
                                     "viewbox": _boite(*centre, rayon_m), "bounded": 1})
    try:
        donnees = geo._get_json(f"https://nominatim.openstreetmap.org/search?{params}", {"User-Agent": geo.USER_AGENT})
    except Exception as e:
        raise ConnectionError(f"recherche OpenStreetMap impossible : {e}") from e
    finally:
        geo._dernier_appel_nominatim = time.monotonic()
    return [{"nom": d.get("name") or d["display_name"].split(",")[0], "adresse": d["display_name"],
             "lat": float(d["lat"]), "lon": float(d["lon"]), "source": "osm"} for d in donnees]


def overpass_autour(etiquettes: list[str], centre: tuple[float, float], rayon_m: float) -> list[dict]:
    if not etiquettes:
        return []
    lat, lon = centre
    corps = "".join(f'nwr[{e}](around:{int(rayon_m)},{lat},{lon});' for e in etiquettes)
    requete = f"[out:json][timeout:20];({corps});out center 60;"
    donnees, erreur = None, None
    for serveur in SERVEURS_OVERPASS:
        req = urllib.request.Request(serveur, data=urllib.parse.urlencode({"data": requete}).encode(),
                                     headers={"User-Agent": geo.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                donnees = json.load(r)
            break
        except Exception as e:  # serveur saturé ou injoignable : le suivant
            erreur = e
    if donnees is None:
        raise ConnectionError(f"recherche par catégorie impossible ({erreur})")
    resultats = []
    for el in donnees.get("elements", []):
        tags = el.get("tags", {})
        la, lo = el.get("lat", el.get("center", {}).get("lat")), el.get("lon", el.get("center", {}).get("lon"))
        if la is None or not tags.get("name"):
            continue
        rue = " ".join(x for x in (tags.get("addr:housenumber"), tags.get("addr:street")) if x)
        adresse = ", ".join(x for x in (rue, tags.get("addr:postcode"), tags.get("addr:city")) if x)
        resultats.append({"nom": tags["name"], "adresse": adresse or "adresse non renseignée",
                          "lat": la, "lon": lo, "source": "osm-categorie"})
    return resultats


# ---------------------------------------------------------------------------- recherche
def localiser_ou(ou: Optional[str], memoire, domicile: tuple[float, float]) -> tuple[tuple[float, float], str, float]:
    """(point, comment on l'a trouvé, rayon de recherche)."""
    if not ou or normaliser(ou) in MOI:
        return domicile, "chez toi", RAYON_DOMICILE_M if not ou else RAYON_M
    for e in memoire.chercher(ou, types=("zones", "lieux", "contacts")):
        if e.get("lat") is not None:
            return (e["lat"], e["lon"]), e["nom"], RAYON_M
    candidats = geo.classer(geo.candidats_ign(ou, limite=10), domicile)
    if candidats and candidats[0]["km"] <= geo.DISTANCE_MAX_KM:
        c = candidats[0]
        return (c["lat"], c["lon"]), c["nom"], RAYON_M
    print(f"   [« {ou} » introuvable : je cherche autour de chez toi]")
    return domicile, "chez toi", RAYON_DOMICILE_M


def rechercher(texte: str, memoire, indice: str = "",
               par_nom: Callable = nominatim_autour, par_categorie: Callable = overpass_autour,
               par_google="auto") -> tuple[list[dict], str]:
    """Candidats pour « texte » (le plus probable en premier), et le nom du point autour duquel on a cherché.

    Avec une clé Google Places (.env), Google est interrogé d'abord avec la phrase entière, orientée
    autour du point ; OpenStreetMap ne sert alors que si Google ne trouve rien ou ne répond pas.
    """
    d = memoire.domicile
    domicile = (d["lat"], d["lon"]) if d else geo.PARIS
    quoi, ou = decouper(texte)
    centre, nom_centre, rayon = localiser_ou(ou, memoire, domicile)

    if par_google == "auto":
        from .google_places import google_places_par_defaut
        par_google = google_places_par_defaut()
    if par_google is not None:
        try:
            trouves = par_google(texte, centre, rayon)
        except ConnectionError as e:
            print(f"   [{e} : je cherche dans OpenStreetMap]")
            trouves = []
        for c in trouves:
            c["km"] = geo.distance_km(*centre, c["lat"], c["lon"])
        # Google peut répondre loin du point (ou le point peut être mal situé) : on garde ce qui est
        # proche du point dit OU proche de chez toi
        proches = [c for c in trouves if c["km"] <= max(rayon / 1000 * 3, 5)
                   or geo.distance_km(*domicile, c["lat"], c["lon"]) <= 10]
        loin = [f"{c['nom']} ({c['km']:.0f} km)" for c in trouves if c not in proches]
        print(f"   [Google Places : {len(trouves)} résultat(s) autour de {nom_centre} ({centre[0]:.4f}, {centre[1]:.4f})"
              + (f" ; écartés car trop loin : {', '.join(loin[:3])}" if loin else "") + "]")
        if proches:
            return proches, nom_centre  # Google les classe déjà par pertinence

    candidats = []
    try:
        for v in variantes(quoi):
            candidats += par_nom(v, centre, rayon)
            if len(candidats) >= 5:
                break
    except ConnectionError as e:
        print(f"   [{e}]")
    # Catégorie : celle de la réponse ; à défaut, la première évoquée par le titre de l'événement
    etiquettes = categories(quoi) or categories(indice)[:1]
    par_cat = []
    try:
        par_cat = par_categorie(etiquettes, centre, rayon)
    except ConnectionError as e:
        print(f"   [{e} : je cherche la catégorie autrement]")
    if not par_cat:  # Overpass indisponible ou muet : la catégorie par son nom, dans Nominatim
        try:
            for libelle in dict.fromkeys(LIBELLES[e] for e in etiquettes if e in LIBELLES):
                par_cat += par_nom(libelle, centre, rayon)
        except ConnectionError as e:
            print(f"   [{e}]")
    candidats += par_cat

    cible = normaliser(quoi)
    vus, uniques = set(), []
    for c in candidats:
        cle = (normaliser(c["nom"]), round(c["lat"], 4), round(c["lon"], 4))
        if cle in vus:
            continue
        vus.add(cle)
        c["km"] = geo.distance_km(*centre, c["lat"], c["lon"])
        nom = normaliser(c["nom"])
        # Ressemblance du nom, chiffres collés ou non (« vet16 » / « Vet 16 »)
        c["ressemblance"] = max(fuzz.WRatio(cible, nom), fuzz.WRatio(cible.replace(" ", ""), nom.replace(" ", "")))
        uniques.append(c)
    uniques = [c for c in uniques if c["km"] <= rayon / 1000 * 1.5]
    uniques.sort(key=lambda c: (-round(c["ressemblance"] / 10), c["km"]))
    return uniques, nom_centre
