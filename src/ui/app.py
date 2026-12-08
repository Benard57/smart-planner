"""Lanceur desktop `pywebview` (Edge WebView2 GPU) pour SmartPlanner."""

from __future__ import annotations

import ctypes
import inspect
import logging
import sys
from pathlib import Path

import webview

from src.models import DEFAULT_UI_THEME, THEME_PRESETS
from src.paths import get_resource_path
from src.ui.bridge import SmartPlannerBridge

logger = logging.getLogger("smartplanner.app")

WINDOW_TITLE = "SmartPlanner — Assistant planning"
BG_COLOR = "#0F0406"


def get_web_index_path() -> Path:
    """Résout le chemin vers `src/ui/web/index.html` (compatible `sys._MEIPASS`)."""
    return get_resource_path("src", "ui", "web", "index.html")


def build_window_start_url(index_path: Path) -> str:
    """Retourne un chemin de fichier local résolu propre (sans query string `?` ré-encodée en `%3F` par WebView2)."""
    return str(index_path.resolve())


def get_app_icon_path() -> Path:
    """Résout l'icône Windows officielle (`src/ui/web/assets/smartplanner.ico`, repli `assets/icon.ico`)."""
    official = get_resource_path("src", "ui", "web", "assets", "smartplanner.ico")
    if official.is_file():
        return official
    return get_resource_path("assets", "icon.ico")


def get_theme_window_appearance(theme_key: str | None) -> tuple[str, str, bool]:
    """Retourne `(theme_key_valide, bg_hex, is_dark)` depuis `THEME_PRESETS` pour éviter tout flash au démarrage."""
    key = (theme_key or "").strip() or DEFAULT_UI_THEME
    if key not in THEME_PRESETS:
        key = DEFAULT_UI_THEME
    preset = THEME_PRESETS[key]
    swatches = preset.get("swatches")
    bg_hex = str(swatches[0]) if isinstance(swatches, list) and swatches else BG_COLOR
    is_dark = str(preset.get("mode", "dark")).lower() != "light"
    return key, bg_hex, is_dark


def _apply_windows_window_icon(icon_path: Path | None) -> bool:
    """Applique explicitement l'icône `.ico` via Win32 `WM_SETICON` (`ICON_SMALL` & `ICON_BIG`) sur le HWND."""
    if sys.platform != "win32" or icon_path is None or not icon_path.is_file():
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False

        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        icon_str = str(icon_path.resolve())
        hicon_small = user32.LoadImageW(None, icon_str, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        hicon_big = user32.LoadImageW(None, icon_str, IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
        return bool(hicon_small or hicon_big)
    except Exception:
        logger.debug("Application Win32 WM_SETICON ignorée.")
        return False


def _apply_windows_titlebar_theme(is_dark: bool = True) -> None:
    """Aligne la barre de titre Windows 11 (`DWMWA_USE_IMMERSIVE_DARK_MODE`) sur le thème choisi."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return
        use_dark = ctypes.c_int(1 if is_dark else 0)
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
        logger.debug("Style de barre de titre Windows non appliqué.")


def launch_app(
    *,
    debug: bool = False,
    data_dir: Path | None = None,
    profile: str | None = None,
    prompt_profile_on_launch: bool = False,
) -> None:
    """Initialise le pont Python/JS et ouvre la fenêtre native Edge WebView2 sans flash de thème."""
    index_path = get_web_index_path()
    if not index_path.is_file():
        raise FileNotFoundError(f"Interface web introuvable : {index_path}")

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile=profile,
        prompt_profile_on_launch=prompt_profile_on_launch,
    )
    theme_key, bg_color, is_dark = get_theme_window_appearance(
        getattr(bridge._config, "ui_theme", DEFAULT_UI_THEME)
    )
    start_url = build_window_start_url(index_path)

    icon_file = get_app_icon_path()
    icon_arg = str(icon_file) if icon_file.is_file() else None

    window_kwargs: dict[str, object] = {
        "title": WINDOW_TITLE,
        "url": start_url,
        "js_api": bridge,
        "width": 1280,
        "height": 820,
        "min_size": (1020, 660),
        "background_color": bg_color,
        "text_select": True,
    }
    if icon_arg and "icon" in inspect.signature(webview.create_window).parameters:
        window_kwargs["icon"] = icon_arg

    window = webview.create_window(**window_kwargs)
    bridge._attach_window(window)

    if window is not None and hasattr(window, "events"):
        def _on_window_shown() -> None:
            _apply_windows_titlebar_theme(is_dark=is_dark)
            _apply_windows_window_icon(icon_file)

        window.events.shown += _on_window_shown

    logger.info("Ouverture de la fenêtre pywebview (%s, thème=%s, fond=%s).", index_path, theme_key, bg_color)
    webview.start(
        gui="edgechromium" if sys.platform == "win32" else None,
        icon=icon_arg,
        debug=debug,
        private_mode=False,
    )
