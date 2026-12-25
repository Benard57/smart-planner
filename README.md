# SmartPlanner — Assistant planning

**SmartPlanner** est une application desktop Windows (Python + `pywebview`) dédiée à la gestion du planning, des tâches et des routines au quotidien. Elle synchronise **Google Calendar**, un **emploi du temps `.ics`** et une **liste de tâches locale** (avec synchronisation API distante optionnelle et repli hors-ligne), applique les contraintes de la journée (sommeil, repas, trajets, tampon lendemain de soirée) et place les tâches en langage naturel via **Google Gemini** ou **Ollama local** — toujours avec prévisualisation avant écriture.

---

## Fonctionnalités clés

- **Planning & tâches desktop** : vue d'ensemble, grille semaine 7 jours, liste de tâches avec persistance locale (`config.json`), courses & routines, profils isolés.
- **Synchronisation Google Calendar & `.ics`** : OAuth 2.0 Desktop App, import d'emploi du temps `.ics` (URL ou dossier local `EDT/`) avec cache hors-ligne.
- **Adresse générique & transports à proximité (zéro adresse en dur)** :
  - Saisie de l'adresse du domicile dans **Réglages → Transports** (stockée uniquement en local dans `config.json`, jamais versionnée).
  - Géocodage public via l'**API BAN** (`api-adresse.data.gouv.fr`) en `(lat, lon, ville, code postal)`.
  - Détection des arrêts de transport à proximité (bus, tram, métro, RER, train) via **OpenStreetMap Overpass** et découverte des réseaux locaux via **`transport.data.gouv.fr`**.
- **Pack campus optionnel (Valenciennes)** : les bâtiments spécifiques de l'INSA Hauts-de-France (`data/campus_packs/insa_hdf_valenciennes.json`) ne s'activent automatiquement que si la ville détectée correspond (Valenciennes / Aulnoy-lez-Valenciennes) ou sur sélection explicite dans les Réglages.
- **Moteur déterministe + IA** : calcul déterministe des créneaux libres et placement assisté via Gemini (`google-genai`) ou Ollama local.

---

## Installation & mises à jour (Windows)

### Première installation (Installeur Windows)

1. Téléchargez l'installeur **`SmartPlanner-Setup-<version>.exe`** (ex. `SmartPlanner-Setup-0.6.1-universal.exe`) depuis la page [GitHub Releases](https://github.com/Benard57/smart-planner/releases/latest).
2. Lancez l'installeur (Inno Setup, installation sans droits administrateur dans `%LOCALAPPDATA%\Programs\SmartPlanner`).
3. Au premier lancement, ouvrez **Réglages → Transports** pour renseigner votre adresse locale et détecter vos transports à proximité.

### Mises à jour OTA (automatiques)

- Dans l'application, ouvrez **Réglages → À propos & mises à jour** puis cliquez sur **Vérifier les mises à jour**.
- SmartPlanner interroge le manifeste distant `latest.json` sur GitHub Releases, vérifie strictement l'empreinte **SHA-256** de l'archive téléchargée, crée une sauvegarde du binaire courant et applique la mise à jour automatiquement.
- Un script autonome **`update.bat`** est également installé à côté de `SmartPlanner.exe` pour lancer ou relancer une mise à jour OTA en ligne de commande.
- **Préservation des données** : les mises à jour et désinstallations ne touchent jamais à vos données ni profils utilisateur stockés dans `%LOCALAPPDATA%\SmartPlanner\` (`config.json`, `token.json`, `profiles/`, `cache/`).

---

## Structure du projet

```text
smart-planner/
├── assets/                   # Icônes UI & icône Windows (.ico)
├── data/
│   └── campus_packs/         # Packs campus optionnels (ex. insa_hdf_valenciennes.json)
├── scripts/                  # Scripts de release & génération de latest.json
├── src/
│   ├── core/                 # Moteur de planification & parseur FR
│   ├── services/             # Google Calendar, .ics, BAN/Overpass, Gemini, Ollama, sync tâches
│   ├── ui/                   # Bridge pywebview & interface web modulaire (HTML/CSS/JS)
│   ├── updater.py            # Client OTA (vérification manifeste, SHA-256, remplacement sûr)
│   ├── version.py            # Source de vérité unique APP_VERSION
│   └── main.py               # Point d'entrée de l'application
├── updater/
│   └── update.bat            # Script Windows de mise à jour OTA
├── installer.iss             # Script Inno Setup (Windows)
├── SmartPlanner.spec         # Configuration PyInstaller (onedir)
└── build.py                  # Script de compilation Windows
```

---

## Développement local (Windows)

1. **Créer et activer l'environnement virtuel** :
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configurer Google Calendar OAuth 2.0 (optionnel)** :
   - Créez un identifiant OAuth 2.0 **Application de bureau** dans Google Cloud Console (*Google Calendar API*).
   - Placez le fichier `credentials.json` à la racine du projet *(ignoré par Git)*.

3. **Lancer l'application et les tests** :
   ```powershell
   python -m src.main
   pytest -q
   ```

---

## Compilation & publication d'une release

```powershell
# 1. Compiler le bundle Windows (dist\SmartPlanner\)
.\.venv\Scripts\python.exe build.py

# 2. Générer l'archive OTA (dist\SmartPlanner-win64.zip) et dist\latest.json (SHA-256)
Compress-Archive -Path "dist\SmartPlanner" -DestinationPath "dist\SmartPlanner-win64.zip" -Force
.\.venv\Scripts\python.exe scripts\generate_update_manifest.py dist\SmartPlanner-win64.zip --version 0.6.1-universal --url "https://github.com/Benard57/smart-planner/releases/download/v0.6.1-universal/SmartPlanner-win64.zip" --notes "Notes de version" --output dist\latest.json

# 3. Compiler l'installeur Windows (Inno Setup 6)
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DMyAppVersion=0.6.1-universal installer.iss
```

La publication d'un tag `v*-universal` (ex. `v0.6.1-universal`) déclenche le workflow GitHub Actions `.github/workflows/build-exe.yml` qui exécute `pytest` (tests unitaires, E2E et smoke test binaire), compile l'application et l'installeur Inno Setup, puis publie une **release normale marquée `Latest`** (`prerelease: false`, `make_latest: "true"`) avec `SmartPlanner-Setup-<ver>.exe`, `SmartPlanner-win64.zip`, leurs empreintes `.sha256` et `latest.json`.
