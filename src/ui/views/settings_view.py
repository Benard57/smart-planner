"""Vue « Réglages » — configuration complète et accessible de SmartPlanner.

Couvre :
- Connexion / Déconnexion Google Calendar (OAuth 2.0 Desktop) + sélection des
  sous-calendriers Google correspondant à l'EDT Android UPHF.
- Emploi du temps UPHF `.ics` : champ URL, import de fichier `.ics` local via
  l'explorateur Windows (`filedialog`) et raccourci vers le portail ESUP-VTClient.
- Règles de vie & contraintes : sommeil, déjeuner/dîner, trajets par défaut et
  par campus UPHF, heure de réveil lendemain de soirée et mots-clés festifs.
- Clé API Gemini masquée avec afficher/masquer et restauration de la clé par défaut.
"""

from __future__ import annotations

import webbrowser
from tkinter import filedialog
from typing import Callable, Sequence

import customtkinter as ctk

from src.models import AppConfig, GoogleCalendarInfo
from src.ui import theme

UPHF_PORTAL_URL = "https://vtmob.uphf.fr/esup-vtclient-up4/stylesheets/desktop/welcome.xhtml"

CAMPUS_COMMUTE_FIELDS: tuple[str, ...] = (
    "Mont Houy",
    "Tertiales",
    "Claudin Le Jeune 1",
    "Claudin Le Jeune 2",
    "Abel de Pujol 1",
    "Carpeaux",
)

SLEEP_START_CHOICES = ["21:30", "22:00", "22:30", "23:00", "23:30", "00:00", "00:30", "01:00"]
SLEEP_END_CHOICES = ["06:00", "06:30", "07:00", "07:30", "08:00", "08:30", "09:00", "09:30"]
LUNCH_START_CHOICES = ["11:30", "11:45", "12:00", "12:15", "12:30", "13:00"]
LUNCH_END_CHOICES = ["12:45", "13:00", "13:15", "13:30", "13:45", "14:00", "14:30"]
DINNER_START_CHOICES = ["18:30", "19:00", "19:30", "20:00", "20:30"]
DINNER_END_CHOICES = ["19:30", "20:00", "20:30", "21:00", "21:30", "22:00"]
PARTY_WAKE_CHOICES = ["09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00"]


def _choices_with_value(choices: list[str], value: str) -> list[str]:
    return choices if value in choices else [value, *choices]


class SettingsView(ctk.CTkFrame):
    """Écran Réglages organisé en cartes Midnight Slate."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        config: AppConfig,
        has_embedded_api_key: bool,
        on_save_config: Callable[[AppConfig, bool], None],
        on_connect_google: Callable[[], None],
        on_disconnect_google: Callable[[], None],
        on_refresh_calendars: Callable[[], None],
        on_import_local_ics: Callable[[str], None],
        on_restore_default_api_key: Callable[[], str],
    ) -> None:
        super().__init__(master, fg_color=theme.BG_APP, corner_radius=0)
        self._config = config.model_copy(deep=True)
        self._has_embedded_api_key = has_embedded_api_key
        self._on_save_config = on_save_config
        self._on_connect_google = on_connect_google
        self._on_disconnect_google = on_disconnect_google
        self._on_refresh_calendars = on_refresh_calendars
        self._on_import_local_ics = on_import_local_ics
        self._on_restore_default_api_key = on_restore_default_api_key

        self._api_key_visible = False
        self._api_key_touched = False
        self._calendar_vars: dict[str, ctk.BooleanVar] = {}
        self._campus_entries: dict[str, ctk.CTkEntry] = {}

        self._build_ui()
        self.load_from_config(self._config)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # En-tête
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(22, 10))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Réglages & Préférences",
            font=theme.font_title(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text="Configure ton compte Google, ton emploi du temps UPHF et ton rythme de vie.",
            font=theme.font_body(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        # Contenu scrollable
        self._scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color=theme.BORDER_STRONG,
            scrollbar_button_hover_color=theme.ACCENT,
        )
        self._scroll.grid(row=1, column=0, sticky="nsew", padx=theme.PAD_PAGE - 8, pady=(0, 10))
        self._scroll.grid_columnconfigure(0, weight=1)

        self._build_google_section(row=0)
        self._build_ics_section(row=1)
        self._build_constraints_section(row=2)
        self._build_gemini_section(row=3)

        # Pied de page fixe avec bouton Enregistrer
        footer = ctk.CTkFrame(self, fg_color=theme.BG_SIDEBAR, corner_radius=0, height=62)
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_columnconfigure(0, weight=1)

        self._save_feedback = ctk.CTkLabel(
            footer,
            text="Les réglages sont enregistrés localement dans %LOCALAPPDATA%\\SmartPlanner\\config.json",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        )
        self._save_feedback.grid(row=0, column=0, padx=theme.PAD_PAGE, pady=16, sticky="w")

        self._save_btn = ctk.CTkButton(
            footer,
            text="Enregistrer les préférences",
            height=40,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            text_color="#FFFFFF",
            command=self._handle_save,
        )
        self._save_btn.grid(row=0, column=1, padx=theme.PAD_PAGE, pady=12, sticky="e")

    # ------------------------------------------------------------------
    # Section 1 : Compte Google Calendar & Sous-calendriers EDT Android
    # ------------------------------------------------------------------

    def _build_google_section(self, row: int) -> None:
        card = theme.make_card(self._scroll)
        card.grid(row=row, column=0, sticky="ew", padx=8, pady=8)
        card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 8))
        top.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            top,
            text="Compte Google Calendar",
            font=theme.font_section(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._google_badge = theme.make_badge(top, "Non connecté", "commute")
        self._google_badge.grid(row=0, column=1, sticky="e")

        self._google_desc = ctk.CTkLabel(
            card,
            text="Connecte ton compte Google pour lire ton agenda et y ajouter automatiquement les créneaux validés.",
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        )
        self._google_desc.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 12))

        self._connect_google_btn = ctk.CTkButton(
            btn_row,
            text="Connecter mon Google Calendar",
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            command=self._on_connect_google,
        )
        self._connect_google_btn.pack(side="left", padx=(0, 10))

        self._disconnect_google_btn = ctk.CTkButton(
            btn_row,
            text="Déconnecter",
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.BADGE_STYLES["danger"].bg,
            hover_color="#451A1F",
            text_color=theme.BADGE_STYLES["danger"].text,
            command=self._on_disconnect_google,
        )
        self._disconnect_google_btn.pack(side="left", padx=(0, 10))
        self._disconnect_google_btn.pack_forget()

        self._refresh_cals_btn = ctk.CTkButton(
            btn_row,
            text="Charger mes sous-calendriers",
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_small(),
            fg_color=theme.BG_CARD_ELEVATED,
            hover_color=theme.BG_CARD_HOVER,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT_PRIMARY,
            command=self._on_refresh_calendars,
        )
        self._refresh_cals_btn.pack(side="left")

        # Liste à cocher des sous-calendriers (EDT Android)
        ctk.CTkLabel(
            card,
            text="Sous-calendriers Google contenant ton emploi du temps UPHF (synchro Android) :",
            font=theme.font_subtitle(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=3, column=0, sticky="ew", padx=18, pady=(6, 6))

        self._subcalendars_frame = ctk.CTkFrame(
            card,
            fg_color=theme.BG_INPUT,
            border_color=theme.BORDER,
            border_width=1,
            corner_radius=theme.RADIUS_CONTROL,
        )
        self._subcalendars_frame.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 16))
        self._subcalendars_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self._subcalendars_frame,
            text="Connecte ton compte Google pour sélectionner tes sous-calendriers d'emploi du temps.",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        ).grid(row=0, column=0, padx=12, pady=10, sticky="w")

    # ------------------------------------------------------------------
    # Section 2 : Emploi du temps UPHF (.ics)
    # ------------------------------------------------------------------

    def _build_ics_section(self, row: int) -> None:
        card = theme.make_card(self._scroll)
        card.grid(row=row, column=0, sticky="ew", padx=8, pady=8)
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card,
            text="Emploi du temps UPHF (.ics)",
            font=theme.font_section(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 4))

        ctk.CTkLabel(
            card,
            text="Colle un lien .ics ou importe directement le fichier téléchargé depuis le portail ESUP-VTClient de l'UPHF.",
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))

        self._ics_url_entry = ctk.CTkEntry(
            card,
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            fg_color=theme.BG_INPUT,
            border_color=theme.BORDER_STRONG,
            text_color=theme.TEXT_PRIMARY,
            placeholder_text="https://vtmob.uphf.fr/esup-vtclient-up4/...",
            placeholder_text_color=theme.TEXT_MUTED,
            font=theme.font_body(),
        )
        self._ics_url_entry.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 10))

        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 10))

        ctk.CTkButton(
            actions,
            text="Importer un fichier .ics local",
            height=36,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.BG_CARD_ELEVATED,
            hover_color=theme.BG_CARD_HOVER,
            border_width=1,
            border_color=theme.BORDER_STRONG,
            text_color=theme.TEXT_PRIMARY,
            command=self._browse_local_ics,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            actions,
            text="Ouvrir mon EDT UPHF",
            height=36,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.BADGE_STYLES["course"].bg,
            hover_color="#1A3354",
            border_width=1,
            border_color=theme.BADGE_STYLES["course"].border,
            text_color=theme.BADGE_STYLES["course"].text,
            command=lambda: webbrowser.open(UPHF_PORTAL_URL),
        ).pack(side="left")

        self._ics_status_label = ctk.CTkLabel(
            card,
            text="",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        )
        self._ics_status_label.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 14))

    # ------------------------------------------------------------------
    # Section 3 : Règles de vie & Contraintes
    # ------------------------------------------------------------------

    def _build_constraints_section(self, row: int) -> None:
        card = theme.make_card(self._scroll)
        card.grid(row=row, column=0, sticky="ew", padx=8, pady=8)
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card,
            text="Règles de vie & Contraintes",
            font=theme.font_section(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 12))

        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 12))
        for col in range(4):
            grid.grid_columnconfigure(col, weight=1)

        def _make_menu(parent: ctk.CTkBaseClass, values: list[str]) -> ctk.CTkOptionMenu:
            return ctk.CTkOptionMenu(
                parent,
                values=values,
                height=34,
                corner_radius=8,
                fg_color=theme.BG_INPUT,
                button_color=theme.BG_CARD_ELEVATED,
                button_hover_color=theme.ACCENT,
                dropdown_fg_color=theme.BG_CARD,
                dropdown_hover_color=theme.ACCENT_SOFT,
                text_color=theme.TEXT_PRIMARY,
                font=theme.font_body(),
            )

        # Sommeil
        ctk.CTkLabel(grid, text="Sommeil — Coucher", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=0, column=0, sticky="w", padx=4)
        self._sleep_start_menu = _make_menu(grid, SLEEP_START_CHOICES)
        self._sleep_start_menu.grid(row=1, column=0, sticky="ew", padx=4, pady=(2, 12))

        ctk.CTkLabel(grid, text="Sommeil — Réveil", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=0, column=1, sticky="w", padx=4)
        self._sleep_end_menu = _make_menu(grid, SLEEP_END_CHOICES)
        self._sleep_end_menu.grid(row=1, column=1, sticky="ew", padx=4, pady=(2, 12))

        # Déjeuner
        ctk.CTkLabel(grid, text="Déjeuner — Début", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=0, column=2, sticky="w", padx=4)
        self._lunch_start_menu = _make_menu(grid, LUNCH_START_CHOICES)
        self._lunch_start_menu.grid(row=1, column=2, sticky="ew", padx=4, pady=(2, 12))

        ctk.CTkLabel(grid, text="Déjeuner — Fin", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=0, column=3, sticky="w", padx=4)
        self._lunch_end_menu = _make_menu(grid, LUNCH_END_CHOICES)
        self._lunch_end_menu.grid(row=1, column=3, sticky="ew", padx=4, pady=(2, 12))

        # Dîner + Trajet par défaut
        ctk.CTkLabel(grid, text="Dîner — Début", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=2, column=0, sticky="w", padx=4)
        self._dinner_start_menu = _make_menu(grid, DINNER_START_CHOICES)
        self._dinner_start_menu.grid(row=3, column=0, sticky="ew", padx=4, pady=(2, 12))

        ctk.CTkLabel(grid, text="Dîner — Fin", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=2, column=1, sticky="w", padx=4)
        self._dinner_end_menu = _make_menu(grid, DINNER_END_CHOICES)
        self._dinner_end_menu.grid(row=3, column=1, sticky="ew", padx=4, pady=(2, 12))

        ctk.CTkLabel(grid, text="Trajet par défaut (min)", font=theme.font_small(), text_color=theme.TEXT_SECONDARY, anchor="w").grid(row=2, column=2, sticky="w", padx=4)
        self._default_commute_entry = ctk.CTkEntry(
            grid,
            height=34,
            corner_radius=8,
            fg_color=theme.BG_INPUT,
            border_color=theme.BORDER_STRONG,
            text_color=theme.TEXT_PRIMARY,
            font=theme.font_body(),
        )
        self._default_commute_entry.grid(row=3, column=2, sticky="ew", padx=4, pady=(2, 12))

        ctk.CTkLabel(grid, text="Réveil lendemain de soirée", font=theme.font_small(), text_color=theme.BADGE_STYLES["party"].text, anchor="w").grid(row=2, column=3, sticky="w", padx=4)
        self._party_wake_menu = _make_menu(grid, PARTY_WAKE_CHOICES)
        self._party_wake_menu.grid(row=3, column=3, sticky="ew", padx=4, pady=(2, 12))

        # Temps de trajet personnalisés par campus UPHF
        ctk.CTkLabel(
            card,
            text="Temps de trajet personnalisés par campus UPHF (en minutes — laisser vide pour la valeur par défaut) :",
            font=theme.font_subtitle(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=2, column=0, sticky="ew", padx=18, pady=(4, 6))

        campus_grid = ctk.CTkFrame(card, fg_color="transparent")
        campus_grid.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 12))
        for col in range(3):
            campus_grid.grid_columnconfigure(col, weight=1)

        for idx, campus_name in enumerate(CAMPUS_COMMUTE_FIELDS):
            r, c = divmod(idx, 3)
            cell = ctk.CTkFrame(campus_grid, fg_color="transparent")
            cell.grid(row=r, column=c, sticky="ew", padx=4, pady=4)
            cell.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                cell,
                text=campus_name,
                font=theme.font_small(),
                text_color=theme.TEXT_SECONDARY,
                anchor="w",
            ).grid(row=0, column=0, sticky="w")

            ent = ctk.CTkEntry(
                cell,
                height=32,
                corner_radius=8,
                fg_color=theme.BG_INPUT,
                border_color=theme.BORDER,
                text_color=theme.TEXT_PRIMARY,
                placeholder_text="Défaut",
                placeholder_text_color=theme.TEXT_MUTED,
                font=theme.font_body(),
            )
            ent.grid(row=1, column=0, sticky="ew", pady=(2, 0))
            self._campus_entries[campus_name] = ent

        # Tampon Lendemain de soirée (switch + mots-clés)
        party_row = ctk.CTkFrame(card, fg_color="transparent")
        party_row.grid(row=4, column=0, sticky="ew", padx=18, pady=(4, 16))
        party_row.grid_columnconfigure(1, weight=1)

        self._party_enabled_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            party_row,
            text="Tampon lendemain de soirée",
            variable=self._party_enabled_var,
            font=theme.font_body_bold(),
            text_color=theme.BADGE_STYLES["party"].text,
            progress_color=theme.COLOR_PARTY,
            fg_color=theme.BORDER_STRONG,
        ).grid(row=0, column=0, padx=(0, 16), sticky="w")

        self._party_keywords_entry = ctk.CTkEntry(
            party_row,
            height=34,
            corner_radius=8,
            fg_color=theme.BG_INPUT,
            border_color=theme.BORDER_STRONG,
            text_color=theme.TEXT_PRIMARY,
            placeholder_text="soirée, bar, boîte, anniv, fête, gala, tonus",
            font=theme.font_body(),
        )
        self._party_keywords_entry.grid(row=0, column=1, sticky="ew")

    # ------------------------------------------------------------------
    # Section 4 : Assistant IA Gemini
    # ------------------------------------------------------------------

    def _build_gemini_section(self, row: int) -> None:
        card = theme.make_card(self._scroll)
        card.grid(row=row, column=0, sticky="ew", padx=8, pady=(8, 16))
        card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 4))
        top.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            top,
            text="Assistant IA Gemini",
            font=theme.font_section(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._model_badge = theme.make_badge(top, self._config.gemini_model, "accent")
        self._model_badge.grid(row=0, column=1, sticky="e")

        ctk.CTkLabel(
            card,
            text="Clé API Gemini (pré-configurée automatiquement si embarquée dans l'application, modifiable à tout moment).",
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))

        key_row = ctk.CTkFrame(card, fg_color="transparent")
        key_row.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 16))
        key_row.grid_columnconfigure(0, weight=1)

        self._api_key_entry = ctk.CTkEntry(
            key_row,
            height=38,
            show="•",
            corner_radius=theme.RADIUS_CONTROL,
            fg_color=theme.BG_INPUT,
            border_color=theme.BORDER_STRONG,
            text_color=theme.TEXT_PRIMARY,
            placeholder_text="Clé API Google Gemini (AIza...)",
            placeholder_text_color=theme.TEXT_MUTED,
            font=theme.font_body(),
        )
        self._api_key_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._api_key_entry.bind("<KeyRelease>", lambda _ev: setattr(self, "_api_key_touched", True))

        self._toggle_key_btn = ctk.CTkButton(
            key_row,
            text="Afficher",
            width=86,
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_small(),
            fg_color=theme.BG_CARD_ELEVATED,
            hover_color=theme.BG_CARD_HOVER,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT_PRIMARY,
            command=self._toggle_api_key_visibility,
        )
        self._toggle_key_btn.grid(row=0, column=1, padx=(0, 8))

        self._restore_key_btn = ctk.CTkButton(
            key_row,
            text="Restaurer la clé par défaut",
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_small(),
            fg_color=theme.BG_CARD_ELEVATED,
            hover_color=theme.BG_CARD_HOVER,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT_SECONDARY,
            command=self._handle_restore_default_key,
        )
        self._restore_key_btn.grid(row=0, column=2)

    # ------------------------------------------------------------------
    # Actions & Synchronisation des contrôles avec AppConfig
    # ------------------------------------------------------------------

    def load_from_config(self, config: AppConfig) -> None:
        """Remplit tous les champs depuis `AppConfig`."""
        self._config = config.model_copy(deep=True)
        self._api_key_touched = False

        self._ics_url_entry.delete(0, "end")
        if config.ics_url:
            self._ics_url_entry.insert(0, config.ics_url)

        c = config.constraints
        self._sleep_start_menu.configure(values=_choices_with_value(SLEEP_START_CHOICES, c.sleep_start))
        self._sleep_start_menu.set(c.sleep_start)
        self._sleep_end_menu.configure(values=_choices_with_value(SLEEP_END_CHOICES, c.sleep_end))
        self._sleep_end_menu.set(c.sleep_end)

        self._lunch_start_menu.configure(values=_choices_with_value(LUNCH_START_CHOICES, c.lunch_start))
        self._lunch_start_menu.set(c.lunch_start)
        self._lunch_end_menu.configure(values=_choices_with_value(LUNCH_END_CHOICES, c.lunch_end))
        self._lunch_end_menu.set(c.lunch_end)

        self._dinner_start_menu.configure(values=_choices_with_value(DINNER_START_CHOICES, c.dinner_start))
        self._dinner_start_menu.set(c.dinner_start)
        self._dinner_end_menu.configure(values=_choices_with_value(DINNER_END_CHOICES, c.dinner_end))
        self._dinner_end_menu.set(c.dinner_end)

        self._default_commute_entry.delete(0, "end")
        self._default_commute_entry.insert(0, str(c.commute_minutes))

        self._party_enabled_var.set(c.party_buffer.enabled)
        self._party_wake_menu.configure(
            values=_choices_with_value(PARTY_WAKE_CHOICES, c.party_buffer.next_day_start_time)
        )
        self._party_wake_menu.set(c.party_buffer.next_day_start_time)

        self._party_keywords_entry.delete(0, "end")
        self._party_keywords_entry.insert(0, ", ".join(c.party_buffer.keywords))

        for campus_name, entry in self._campus_entries.items():
            entry.delete(0, "end")
            if campus_name in c.campus_commute_minutes:
                entry.insert(0, str(c.campus_commute_minutes[campus_name]))

        self._api_key_entry.delete(0, "end")
        if config.gemini_api_key:
            self._api_key_entry.insert(0, config.gemini_api_key)
        self._model_badge.configure(text=f"  {config.gemini_model}  ")

    def set_google_status(
        self,
        *,
        connected: bool,
        email: str | None = None,
        calendars: Sequence[GoogleCalendarInfo] = (),
    ) -> None:
        if connected:
            style = theme.BADGE_STYLES["ai"]
            self._google_badge.configure(text=f"  Connecté ({email or 'Google'})  ", fg_color=style.bg, text_color=style.text)
            self._connect_google_btn.pack_forget()
            self._disconnect_google_btn.pack(side="left", padx=(0, 10), before=self._refresh_cals_btn)
        else:
            style = theme.BADGE_STYLES["commute"]
            self._google_badge.configure(text="  Non connecté  ", fg_color=style.bg, text_color=style.text)
            self._disconnect_google_btn.pack_forget()
            self._connect_google_btn.pack(side="left", padx=(0, 10), before=self._refresh_cals_btn)

        self._render_subcalendars(calendars, connected=connected)

    def _render_subcalendars(self, calendars: Sequence[GoogleCalendarInfo], *, connected: bool) -> None:
        for child in self._subcalendars_frame.winfo_children():
            child.destroy()
        self._calendar_vars.clear()

        if not connected:
            ctk.CTkLabel(
                self._subcalendars_frame,
                text="Connecte ton compte Google pour lister et sélectionner tes sous-calendriers EDT Android.",
                font=theme.font_small(),
                text_color=theme.TEXT_MUTED,
                anchor="w",
            ).grid(row=0, column=0, padx=12, pady=10, sticky="w")
            return

        if not calendars:
            ctk.CTkLabel(
                self._subcalendars_frame,
                text="Aucun calendrier chargé — clique sur « Charger mes sous-calendriers ».",
                font=theme.font_small(),
                text_color=theme.TEXT_MUTED,
                anchor="w",
            ).grid(row=0, column=0, padx=12, pady=10, sticky="w")
            return

        selected_ids = set(self._config.google_timetable_calendar_ids)
        for idx, cal in enumerate(calendars):
            var = ctk.BooleanVar(value=cal.id in selected_ids)
            self._calendar_vars[cal.id] = var
            label = f"{cal.summary} (Principal)" if cal.primary else cal.summary
            ctk.CTkCheckBox(
                self._subcalendars_frame,
                text=label,
                variable=var,
                font=theme.font_body(),
                text_color=theme.TEXT_PRIMARY,
                fg_color=theme.COLOR_COURSE,
                hover_color="#2563EB",
                border_color=theme.BORDER_STRONG,
            ).grid(row=idx, column=0, sticky="w", padx=12, pady=6)

    def set_ics_cache_status(self, text: str) -> None:
        self._ics_status_label.configure(text=text)

    def _browse_local_ics(self) -> None:
        selected_path = filedialog.askopenfilename(
            title="Importer un emploi du temps UPHF (.ics)",
            filetypes=[("Fichiers iCalendar", "*.ics"), ("Tous les fichiers", "*.*")],
        )
        if selected_path:
            self._on_import_local_ics(selected_path)

    def _toggle_api_key_visibility(self) -> None:
        self._api_key_visible = not self._api_key_visible
        self._api_key_entry.configure(show="" if self._api_key_visible else "•")
        self._toggle_key_btn.configure(text="Masquer" if self._api_key_visible else "Afficher")

    def _handle_restore_default_key(self) -> None:
        restored = self._on_restore_default_api_key()
        self._api_key_entry.delete(0, "end")
        if restored:
            self._api_key_entry.insert(0, restored)
            self._save_feedback.configure(
                text="Clé API Gemini par défaut restaurée.",
                text_color=theme.COLOR_AI,
            )
        else:
            self._save_feedback.configure(
                text="Aucune clé API par défaut n'est embarquée dans cet environnement.",
                text_color=theme.COLOR_COMMUTE,
            )
        self._api_key_touched = False

    def _handle_save(self) -> None:
        try:
            default_commute = int(self._default_commute_entry.get().strip() or "30")
            campus_commutes: dict[str, int] = dict(self._config.constraints.campus_commute_minutes)
            for campus_name, entry in self._campus_entries.items():
                raw = entry.get().strip()
                if raw:
                    campus_commutes[campus_name] = int(raw)
                else:
                    campus_commutes.pop(campus_name, None)

            keywords = [
                kw.strip()
                for kw in self._party_keywords_entry.get().split(",")
                if kw.strip()
            ]

            timetable_ids = (
                [cid for cid, var in self._calendar_vars.items() if var.get()]
                if self._calendar_vars
                else list(self._config.google_timetable_calendar_ids)
            )

            updated_party = self._config.constraints.party_buffer.model_copy(
                update={
                    "enabled": bool(self._party_enabled_var.get()),
                    "next_day_start_time": self._party_wake_menu.get(),
                    "keywords": keywords or self._config.constraints.party_buffer.keywords,
                }
            )
            updated_constraints = self._config.constraints.model_copy(
                update={
                    "sleep_start": self._sleep_start_menu.get(),
                    "sleep_end": self._sleep_end_menu.get(),
                    "lunch_start": self._lunch_start_menu.get(),
                    "lunch_end": self._lunch_end_menu.get(),
                    "dinner_start": self._dinner_start_menu.get(),
                    "dinner_end": self._dinner_end_menu.get(),
                    "commute_minutes": default_commute,
                    "campus_commute_minutes": campus_commutes,
                    "party_buffer": updated_party,
                }
            )
            new_api_key = self._api_key_entry.get().strip()
            updated_cfg = self._config.model_copy(
                update={
                    "ics_url": self._ics_url_entry.get().strip(),
                    "google_timetable_calendar_ids": timetable_ids,
                    "gemini_api_key": new_api_key,
                    "constraints": updated_constraints,
                }
            )
            # Valider strictement via Pydantic avant d'appeler le callback
            validated = AppConfig.model_validate(updated_cfg.model_dump(mode="python"))
        except Exception as exc:
            self._save_feedback.configure(
                text=f"Vérifie les valeurs saisies : {exc}",
                text_color=theme.COLOR_DANGER,
            )
            return

        self._config = validated
        self._save_feedback.configure(
            text="Préférences enregistrées avec succès !",
            text_color=theme.COLOR_AI,
        )
        self._on_save_config(validated, self._api_key_touched)
        self._api_key_touched = False
