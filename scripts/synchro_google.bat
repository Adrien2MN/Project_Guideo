@echo off
rem Synchronisation Guideo <-> Google Agenda, pour le Planificateur de taches Windows.
rem Se place a la racine du projet (dossier parent de scripts\), puis lance la synchro avec le Python du venv.
cd /d "%~dp0.."
if not exist data\logs mkdir data\logs
".venv\Scripts\python.exe" scripts\agenda.py --synchroniser --silencieux >> data\logs\synchro_google.log 2>&1
