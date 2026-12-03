"""Point d'entrée principal de SmartPlanner (pywebview Edge WebView2 + PyInstaller)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Permet l'exécution directe via `python src/main.py` en plus de `python -m src.main` et PyInstaller
if not getattr(sys, "frozen", False):
    _project_root = str(Path(__file__).resolve().parent.parent)
    if _project_root not in sys.path:
        sys.path.insert(0, _project_root)

from src.paths import setup_logging
from src.ui.app import launch_app


def main() -> None:
    """Initialise les journaux et lance l'interface desktop SmartPlanner."""
    logger = setup_logging(level=logging.INFO)
    logger.info("Démarrage de SmartPlanner (pywebview).")
    launch_app()


if __name__ == "__main__":
    main()
