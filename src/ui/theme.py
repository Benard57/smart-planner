"""Design System « Midnight Slate » (inspiré de Linear & Cron) pour SmartPlanner.

Centralise :
- la palette sombre et les badges catégorisés (Cours, Perso, Trajets, IA, Soirée),
- la typographie `Segoe UI` optimisée Windows,
- les rayons d'arrondi et espacements généreux,
- le chargement PyInstaller-safe (`sys._MEIPASS`) des icônes Pillow.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import customtkinter as ctk
from PIL import Image

from src.paths import get_resource_path

# ---------------------------------------------------------------------------
# Palette Midnight Slate
# ---------------------------------------------------------------------------

BG_APP = "#0F1117"
BG_SIDEBAR = "#12161F"
BG_CARD = "#161B22"
BG_CARD_ELEVATED = "#1B212B"
BG_CARD_HOVER = "#1E2531"
BG_BUTTON_DISABLED = "#1E2430"
BG_INPUT = "#0C0F15"

BORDER = "#262C36"
BORDER_STRONG = "#343D4B"

ACCENT = "#7C6AF2"
ACCENT_HOVER = "#6855E0"
ACCENT_SOFT = "#211C42"
ACCENT_TEXT = "#C7BFFF"

TEXT_PRIMARY = "#F0F3F8"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"
TEXT_DISABLED = "#6B7280"

# Couleurs sémantiques principales
COLOR_COURSE = "#3B82F6"      # Cours (bleu)
COLOR_PERSONAL = "#A855F7"    # Perso (violet)
COLOR_COMMUTE = "#F59E0B"     # Trajets (ambre)
COLOR_AI = "#10B981"          # Propositions IA (émeraude)
COLOR_PARTY = "#EC4899"       # Lendemain de soirée (rose)
COLOR_HOLIDAY = "#38BDF8"     # Pause pédagogique / Vacances (bleu ciel)
COLOR_DANGER = "#EF4444"      # Erreur / Suppression (rouge)
COLOR_NEUTRAL = "#64748B"     # Contraintes neutres (sommeil / repas)

# Rayons & Espacements
RADIUS_CARD = 12
RADIUS_CONTROL = 10
RADIUS_BADGE = 8
PAD_PAGE = 24
PAD_CARD = 16
SIDEBAR_WIDTH = 236

FONT_FAMILY = "Segoe UI"


@dataclass(frozen=True)
class BadgeStyle:
    """Style d'un badge ou d'une carte catégorisée."""

    accent: str
    bg: str
    text: str
    border: str


BADGE_STYLES: dict[str, BadgeStyle] = {
    "course": BadgeStyle(accent=COLOR_COURSE, bg="#13233A", text="#93C5FD", border="#1E3A5F"),
    "personal": BadgeStyle(accent=COLOR_PERSONAL, bg="#241536", text="#D8B4FE", border="#3B1D5E"),
    "commute": BadgeStyle(accent=COLOR_COMMUTE, bg="#2B1F0E", text="#FCD34D", border="#4A3412"),
    "ai": BadgeStyle(accent=COLOR_AI, bg="#0F2A22", text="#6EE7B7", border="#17493A"),
    "party": BadgeStyle(accent=COLOR_PARTY, bg="#301325", text="#F9A8D4", border="#541C3E"),
    "holiday": BadgeStyle(accent=COLOR_HOLIDAY, bg="#102533", text="#7DD3FC", border="#193E54"),
    "constraint": BadgeStyle(accent=COLOR_NEUTRAL, bg="#181E28", text="#94A3B8", border="#262C36"),
    "danger": BadgeStyle(accent=COLOR_DANGER, bg="#2E1417", text="#FCA5A5", border="#541F26"),
    "accent": BadgeStyle(accent=ACCENT, bg=ACCENT_SOFT, text=ACCENT_TEXT, border="#3C327A"),
}


def apply_midnight_slate_theme() -> None:
    """Initialise le mode sombre CustomTkinter avant création de la fenêtre principale."""
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")


# ---------------------------------------------------------------------------
# Fabriques de polices `Segoe UI`
# ---------------------------------------------------------------------------


def font_title() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=22, weight="bold")


def font_section() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold")


def font_subtitle() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold")


def font_body() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=13)


def font_body_bold() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold")


def font_small() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=11)


def font_badge() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold")


def font_micro() -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold")


# ---------------------------------------------------------------------------
# Utilitaires icônes & composants de base
# ---------------------------------------------------------------------------


def load_icon(filename: str, size: tuple[int, int] = (18, 18)) -> ctk.CTkImage | None:
    """Charge une icône PNG depuis `assets/icons/` (compatible `sys._MEIPASS`)."""
    icon_path = get_resource_path("assets", "icons", filename)
    if not icon_path.is_file():
        return None
    try:
        pil_img = Image.open(icon_path).convert("RGBA")
        return ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
    except Exception:
        return None


def get_app_icon_path() -> str | None:
    """Retourne le chemin vers `assets/icon.ico` s'il existe."""
    icon_path = get_resource_path("assets", "icon.ico")
    return str(icon_path) if icon_path.is_file() else None


def make_card(parent: Any, **kwargs: Any) -> ctk.CTkFrame:
    """Crée une carte Midnight Slate (fond `#161B22`, bordure 1px `#262C36`, coins 12px)."""
    defaults: dict[str, Any] = {
        "fg_color": BG_CARD,
        "border_color": BORDER,
        "border_width": 1,
        "corner_radius": RADIUS_CARD,
    }
    defaults.update(kwargs)
    return ctk.CTkFrame(parent, **defaults)


def make_badge(parent: Any, text: str, style_key: str = "accent") -> ctk.CTkLabel:
    """Crée un petit badge arrondi catégorisé (Cours, Perso, Trajet, IA, Soirée…)."""
    style = BADGE_STYLES.get(style_key, BADGE_STYLES["accent"])
    return ctk.CTkLabel(
        parent,
        text=f"  {text}  ",
        fg_color=style.bg,
        text_color=style.text,
        corner_radius=RADIUS_BADGE,
        font=font_badge(),
        height=24,
    )
