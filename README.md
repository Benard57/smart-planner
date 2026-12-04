# SmartPlanner — Assistant planning

**SmartPlanner** (*Assistant planning*) est une application desktop Windows en Python conçue pour une utilisatrice finale non-technique. Elle synchronise **Google Calendar** et un **emploi du temps scolaire (`.ics`)**, applique automatiquement les contraintes du quotidien (sommeil, repas, trajets officiels en tram T1 avant/après les cours, tampon « lendemain de soirée ») et place intelligemment des tâches saisies en langage naturel grâce à **Google Gemini (`google-genai`)** — avec prévisualisation visuelle avant toute écriture dans Google Calendar.

---

## Fonctionnalités clés

- **Interface moderne « Midnight Slate »** (`pywebview` / Edge WebView2 accéléré GPU, thème sombre inspiré de Linear & Cron) avec navigation latérale compacte (*Tâches & IA*, *Planning 7 jours*, *Réglages*) et indicateur de connexion Google Calendar.
- **Synchronisation bidirectionnelle Google Calendar** (OAuth 2.0 Desktop App, jeton stocké dans `%LOCALAPPDATA%\SmartPlanner\token.json`).
- **Import d'emploi du temps scolaire `.ics`** via URL avec gestion complète des événements récurrents (`icalendar` + `recurring-ical-events`) et cache local hors-ligne.
- **Moteur de planification intelligent (`scheduler.py`)** :
  - Calcul déterministe des créneaux libres sur 7 jours tenant compte du sommeil, des repas, des trajets autour du 1er/dernier cours et du tampon *lendemain de soirée*.
  - Placement IA via `google-genai` en sortie JSON structurée (`Pydantic`) à partir de phrases naturelles (*ex. « Ficher la chimie 2h avant jeudi »*).
  - Validation anti-chevauchement et prévisualisation visuelle avant envoi vers Google Calendar.
- **Prêt pour Windows (`.exe`)** : résolution des ressources compatible `sys._MEIPASS` et stockage persistant dans `%LOCALAPPDATA%\SmartPlanner\`.

---

## Structure du projet

```text
smart-planner/
├── assets/
│   ├── icons/          # Icônes UI & icône de l'application (.ico)
│   └── themes/         # Thème CustomTkinter Midnight Slate
├── src/
│   ├── core/           # Moteur de planification (scheduler.py)
│   ├── services/       # Google Calendar, import .ics, client google-genai
│   ├── ui/             # Vues & composants CustomTkinter
│   └── main.py         # Point d'entrée de l'application
├── requirements.txt
└── .gitignore
```

---

## Installation locale (Développement Windows)

1. **Créer et activer l'environnement virtuel** :
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configurer Google Calendar OAuth 2.0** :
   - Créez un identifiant OAuth 2.0 de type **Application de bureau** dans Google Cloud Console (API *Google Calendar API* activée).
   - Téléchargez le fichier et placez-le à la racine du projet sous le nom `credentials.json` *(exclu de Git via `.gitignore`)*.

3. **Lancer l'application** :
   ```powershell
   python -m src.main
   ```

---

## Compilation en exécutable Windows (`.exe`)

Avec `credentials.json` et `.env` (`DEFAULT_GEMINI_API_KEY=...`) présents à la racine du projet :

```powershell
.\venv\Scripts\python.exe build.py
```

Le script injecte temporairement la clé API par défaut dans `src/_embedded_secrets.py` (ignoré par Git et supprimé en fin de compilation), embarque `assets/` et `credentials.json` via `SmartPlanner.spec`, et produit l'exécutable autonome `dist\SmartPlanner.exe` (`--onefile --windowed`).

Les réglages et le jeton OAuth de l'utilisatrice sont conservés dans `%LOCALAPPDATA%\SmartPlanner\` (`config.json`, `token.json`).
