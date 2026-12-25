# GEMINI.md — SmartPlanner (Projet)

Ce fichier complète le `GEMINI.md` global avec les règles spécifiques au dépôt `smart-planner`.
La source de vérité transverse reste `MonCoffre/ECOSYSTEME.md` (ne jamais y écrire de clés API ou tokens).

## 1. Périmètre & Git
- Branche de travail par défaut : `universal`.
- Ne jamais modifier `main` / `v0.3.0`, `bde-planner` *(ex `smart-planner-bde`)* ou `PC-server-linux` sans demande explicite.
- Jamais de `git push`, création/déplacement de tag ni publication de release sans validation explicite.
- Garder l'isolation du canal `-universal` alignée entre `src/version.py`, `installer.iss`, l'UI et les tests.

## 2. Architecture & Cartographie (`places_map.js`)
- Application desktop `pywebview` + Edge WebView2 (`src/ui/web/`).
- Sur la mini-carte : pas de chargement de tuiles tierces par défaut sans clé/URL dédiée ; conserver le repli schématique hors ligne propre (`.is-offline`, pas de PNG d'erreur/watermark injecté) et l'anti-chevauchement des pins.

## 3. Tests, Build & CI
- Environnement local : privilégier `venv\Scripts\python.exe` (ex. `venv\Scripts\python.exe -m pytest -q` et `-m e2e` sur les zones impactées).
- Avant release (PowerShell) : `venv\Scripts\python.exe build.py`, puis `$env:SMARTPLANNER_REQUIRE_BINARY="1"; venv\Scripts\python.exe -m pytest -v -m e2e_binary`.
- Vérifier `.github/workflows/build-exe.yml` pour que les releases `v*-universal` publient `SmartPlanner-Setup-<ver>.exe` (Inno Setup) + `.sha256` / zip portable / `latest.json` en release normale marquée `Latest` (`prerelease: false`, `make_latest: "true"`).
- Ne jamais commiter `.env`, `credentials.json` ni `src/_embedded_secrets.py` (en canal `-universal`, `build.py` n'embarque aucun secret par défaut).

## 4. QA Live CDP (Garde-fou strict)
- Pour toute modif UI / front / bridge / carte importante (avant commit important ou release) :
  - Rebuilder `dist\SmartPlanner\SmartPlanner.exe` via `python build.py` si le binaire packagé est concerné.
  - Lancer l'EXE en sandbox `LOCALAPPDATA` isolé avec `.\scripts\qa_launch_cdp.ps1 -Detach` (fermer d'abord toute instance `msedgewebview2.exe` / `SmartPlanner.exe` bloquant le port `9222`).
  - Piloter/inspecter le vrai DOM via CDP (`http://127.0.0.1:9222`, Playwright ou `agent-browser`) : vérifier `0` erreur console JS, `0` exception Python dans les logs, et inspecter des captures d'écran des zones touchées.
  - Fermer proprement l'instance QA et nettoyer le sandbox temporaire après le check.
- Interdiction absolue d'activer `--remote-debugging-port` dans `src/`, `main.py`, `build.py`, `SmartPlanner.spec` ou la CI — uniquement via `scripts/qa_launch_cdp.ps1` en QA locale.

## 5. Hygiène du dépôt
- Centraliser les skills partagés dans le dossier global (éviter les doublons `.agents/skills/` / `skills-lock.json` dans le repo).
- Toujours vérifier `git status` et les diffs atomiques avant commit.
