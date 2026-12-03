"""Lanceur desktop `pywebview` (Edge WebView2 GPU) pour SmartPlanner."""

from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path

import webview

from src.paths import get_resource_path
from src.ui.bridge import SmartPlannerBridge

logger = logging.getLogger("smartplanner.app")

WINDOW_TITLE = "SmartPlanner — Assistant Planning UPHF"
BG_COLOR = "#0F1117"


def get_web_index_path() -> Path:
    """Résout le chemin vers `src/ui/web/index.html` (compatible `sys._MEIPASS`)."""
    return get_resource_path("src", "ui", "web", "index.html")


def _apply_windows_dark_titlebar() -> None:
    """Active la barre de titre sombre Windows 11 (`DWMWA_USE_IMMERSIVE_DARK_MODE`)."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return
        use_dark = ctypes.c_int(1)
        # 20 = Windows 11 / Win10 20H1+, 19 = anciennes builds Win10
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                hwnd,
                attr,
                ctypes.byref(use_dark),
                ctypes.sizeof(use_dark),
            )
            if res == 0:
                break
    except Exception:
        logger.debug("Barre de titre sombre Windows non appliquée.")


def launch_app(*, debug: bool = False) -> None:
    """Initialise le pont Python/JS et ouvre la fenêtre native Edge WebView2."""
    index_path = get_web_index_path()
    if not index_path.is_file():
        raise FileNotFoundError(f"Interface web introuvable : {index_path}")

    bridge = SmartPlannerBridge()
    window = webview.create_window(
        title=WINDOW_TITLE,
        url=str(index_path),
        js_api=bridge,
        width=1280,
        height=820,
        min_size=(1020, 660),
        background_color=BG_COLOR,
        text_select=True,
    )
    bridge._attach_window(window)

    if window is not None and hasattr(window, "events"):
        window.events.shown += _apply_windows_dark_titlebar

    icon_file = get_resource_path("assets", "icon.ico")
    icon_arg = str(icon_file) if icon_file.is_file() else None

    logger.info("Ouverture de la fenêtre pywebview (%s).", index_path)
    webview.start(
        gui="edgechromium" if sys.platform == "win32" else None,
        icon=icon_arg,
        debug=debug,
        private_mode=True,
    )
