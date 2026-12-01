"""Connexion à l'API Google Agenda (OAuth « application de bureau »).

Fichiers, tous dans data/google/ (jamais versionnés) :
- credentials.json : l'identifiant OAuth téléchargé depuis Google Cloud Console ;
- token.json       : l'accord donné au premier lancement (renouvelé automatiquement).

Au premier lancement, une page Google s'ouvre dans le navigateur pour donner l'accord.
"""

from __future__ import annotations

from pathlib import Path

# Le strict nécessaire : gérer l'agenda que Guideo crée, et LIRE les autres (sans pouvoir les modifier).
SCOPES = [
    "https://www.googleapis.com/auth/calendar.app.created",
    "https://www.googleapis.com/auth/calendar.events.readonly",
]


def service_google(dossier: Path, interactif: bool = True):
    """Le client de l'API Google Agenda, connecté au compte de l'utilisateur.

    `interactif=False` (tâche planifiée) : si l'accord doit être redonné, on s'arrête avec un message
    au lieu d'ouvrir une page que personne ne verra.
    """
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    identifiant, jeton = dossier / "credentials.json", dossier / "token.json"
    if not identifiant.exists():
        raise FileNotFoundError(
            f"{identifiant} introuvable : télécharge l'identifiant OAuth (application de bureau) "
            "depuis Google Cloud Console et range-le à cet endroit.")

    creds = Credentials.from_authorized_user_file(str(jeton), SCOPES) if jeton.exists() else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            # Typiquement : app en statut « Test », accord expiré au bout de 7 jours
            print("   [accord Google expiré (environ 7 jours en statut « Test ») : il faut le redonner]")
            creds = None
    if not creds or not creds.valid or not set(SCOPES) <= set(creds.scopes or []):
        if not interactif:
            raise PermissionError("accord Google à renouveler : lance « python scripts/agenda.py --synchroniser »")
        flow = InstalledAppFlow.from_client_secrets_file(str(identifiant), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent")
    jeton.write_text(creds.to_json(), encoding="utf-8")
    return build("calendar", "v3", credentials=creds, cache_discovery=False)
