"""Point d'entrée principal de SmartPlanner (pywebview Edge WebView2 + PyInstaller)."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

APP_USER_MODEL_ID = "smartplanner.desktop.app"


def set_windows_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Assigne un AppUserModelID explicite avant pywebview pour afficher l'icône dans la barre des tâches Windows."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return True
    except Exception:
        return False


def unblock_windows_runtime_dlls(base_dir: Path | None = None) -> int:
    """Supprime le flux NTFS Zone.Identifier (Mark of the Web) sur les DLLs .NET/WebView2 embarquées.

    Sans cela, .NET Framework (clr_loader / pythonnet) refuse de charger Python.Runtime.dll
    lorsque SmartPlanner-win64.zip a été téléchargé via un navigateur puis extrait avec Explorer.
    """
    if sys.platform != "win32":
        return 0
    if base_dir is None:
        if not getattr(sys, "frozen", False):
            return 0
        meipass = getattr(sys, "_MEIPASS", None)
        base_dir = Path(meipass) if meipass else Path(sys.executable).resolve().parent

    removed = 0
    for subdir in ("pythonnet", "clr_loader", "webview"):
        target_dir = base_dir / subdir
        if not target_dir.is_dir():
            continue
        for dll_path in target_dir.rglob("*.dll"):
            ads_path = f"{dll_path}:Zone.Identifier"
            try:
                os.remove(ads_path)
                removed += 1
            except OSError:
                pass
    return removed


# Doit être exécuté avant tout import/création de fenêtre pywebview (clr / pythonnet)
set_windows_app_user_model_id()
unblock_windows_runtime_dlls()

# Permet l'exécution directe via `python src/main.py` en plus de `python -m src.main` et PyInstaller
if not getattr(sys, "frozen", False):
    _project_root = str(Path(__file__).resolve().parent.parent)
    if _project_root not in sys.path:
        sys.path.insert(0, _project_root)

from src.paths import (
    get_app_data_dir,
    get_root_data_dir,
    normalize_profile_id,
    resolve_local_profile_id,
    setup_logging,
)
from src.ui.app import launch_app


def _parse_cli_profile(argv: list[str] | None = None) -> str | None:
    args = list(sys.argv[1:] if argv is None else argv)
    for idx, token in enumerate(args):
        if token == "--profile" and idx + 1 < len(args):
            return normalize_profile_id(args[idx + 1])
        if token.startswith("--profile="):
            return normalize_profile_id(token.split("=", 1)[1])
    return None


def main() -> None:
    """Initialise les journaux et lance l'interface desktop SmartPlanner."""
    cli_profile = _parse_cli_profile()
    profile_id = cli_profile or resolve_local_profile_id()
    # Journaux centralisés à la racine (`%LOCALAPPDATA%\SmartPlanner\logs`) afin de ne jamais
    # verrouiller le dossier d'un profil actif lors de sa suppression sous Windows (`WinError 32`).
    log_data_dir = get_root_data_dir()
    logger = setup_logging(level=logging.INFO, data_dir=log_data_dir)
    logger.info(
        "Démarrage de SmartPlanner (pywebview, profil=%s, logs=%s).",
        profile_id or "<aucun>",
        log_data_dir,
    )
    launch_app(
        data_dir=None,
        profile=profile_id,
        prompt_profile_on_launch=(cli_profile is None),
    )


if __name__ == "__main__":
    main()
