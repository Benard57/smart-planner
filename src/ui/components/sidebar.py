"""Barre latérale gauche compacte de SmartPlanner (Navigation + Statut en direct)."""

from __future__ import annotations

from typing import Callable

import customtkinter as ctk

from src.ui import theme


class Sidebar(ctk.CTkFrame):
    """Navigation latérale compacte inspirée de Linear & Cron."""

    NAV_ITEMS: tuple[tuple[str, str, str, str], ...] = (
        ("tasks", "Tâches & IA", "sparkles_active.png", "sparkles_inactive.png"),
        ("planning", "Planning 7 jours", "calendar_active.png", "calendar_inactive.png"),
        ("settings", "Réglages", "settings_active.png", "settings_inactive.png"),
    )

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        on_navigate: Callable[[str], None],
        on_refresh: Callable[[], None],
    ) -> None:
        super().__init__(
            master,
            width=theme.SIDEBAR_WIDTH,
            fg_color=theme.BG_SIDEBAR,
            corner_radius=0,
        )
        self.grid_propagate(False)
        self._on_navigate = on_navigate
        self._on_refresh = on_refresh
        self._active_key = "tasks"
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._icons_active: dict[str, ctk.CTkImage | None] = {}
        self._icons_inactive: dict[str, ctk.CTkImage | None] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # 1. En-tête Logo & Marque
        brand_frame = ctk.CTkFrame(self, fg_color="transparent")
        brand_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(20, 18))
        brand_frame.grid_columnconfigure(1, weight=1)

        self._logo_img = theme.load_icon("logo.png", size=(32, 32))
        if self._logo_img is not None:
            ctk.CTkLabel(brand_frame, text="", image=self._logo_img).grid(
                row=0, column=0, rowspan=2, padx=(0, 10), sticky="w"
            )

        ctk.CTkLabel(
            brand_frame,
            text="SmartPlanner",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=16, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")

        ctk.CTkLabel(
            brand_frame,
            text="Assistant planning UPHF",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        ).grid(row=1, column=1, sticky="ew")

        # 2. Navigation
        ctk.CTkLabel(
            self,
            text="NAVIGATION",
            font=theme.font_micro(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=20, pady=(4, 6))

        nav_container = ctk.CTkFrame(self, fg_color="transparent")
        nav_container.grid(row=2, column=0, sticky="ew", padx=12)
        nav_container.grid_columnconfigure(0, weight=1)

        for idx, (key, label, active_icon, inactive_icon) in enumerate(self.NAV_ITEMS):
            self._icons_active[key] = theme.load_icon(active_icon, size=(18, 18))
            self._icons_inactive[key] = theme.load_icon(inactive_icon, size=(18, 18))

            btn = ctk.CTkButton(
                nav_container,
                text=f"  {label}",
                image=self._icons_inactive[key],
                compound="left",
                anchor="w",
                height=40,
                corner_radius=theme.RADIUS_CONTROL,
                font=theme.font_body_bold(),
                fg_color="transparent",
                hover_color=theme.BG_CARD_HOVER,
                text_color=theme.TEXT_SECONDARY,
                command=lambda k=key: self._on_navigate(k),
            )
            btn.grid(row=idx, column=0, sticky="ew", pady=3)
            self._nav_buttons[key] = btn

        # Espace extensible au milieu
        ctk.CTkFrame(self, fg_color="transparent").grid(row=3, column=0, sticky="nsew")

        # 3. Bouton rapide Actualiser l'agenda
        self._refresh_icon = theme.load_icon("refresh.png", size=(16, 16))
        self._refresh_btn = ctk.CTkButton(
            self,
            text="  Actualiser l'agenda",
            image=self._refresh_icon,
            compound="left",
            height=38,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.BG_CARD,
            hover_color=theme.BG_CARD_HOVER,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT_PRIMARY,
            command=self._on_refresh,
        )
        self._refresh_btn.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Barre de chargement fine (visible uniquement pendant la synchro)
        self._sync_progress = ctk.CTkProgressBar(
            self,
            mode="indeterminate",
            height=3,
            corner_radius=2,
            fg_color=theme.BG_CARD,
            progress_color=theme.ACCENT,
        )
        self._sync_progress.grid(row=5, column=0, sticky="ew", padx=16, pady=(0, 10))
        self._sync_progress.grid_remove()

        # 4. Carte de statut en direct (Google Calendar + Cours chargés)
        status_card = theme.make_card(self, corner_radius=theme.RADIUS_CARD)
        status_card.grid(row=6, column=0, sticky="ew", padx=14, pady=(0, 16))
        status_card.grid_columnconfigure(1, weight=1)

        self._google_dot = ctk.CTkLabel(
            status_card,
            text="●",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            text_color=theme.COLOR_COMMUTE,
            width=14,
        )
        self._google_dot.grid(row=0, column=0, padx=(12, 6), pady=(10, 2), sticky="w")

        self._google_status_label = ctk.CTkLabel(
            status_card,
            text="Google non connecté",
            font=theme.font_badge(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        )
        self._google_status_label.grid(row=0, column=1, padx=(0, 10), pady=(10, 2), sticky="ew")

        self._google_email_label = ctk.CTkLabel(
            status_card,
            text="Connecter dans Réglages",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        )
        self._google_email_label.grid(row=1, column=0, columnspan=2, padx=12, pady=(0, 6), sticky="ew")

        # Séparateur discret
        ctk.CTkFrame(status_card, height=1, fg_color=theme.BORDER).grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=4
        )

        self._courses_label = ctk.CTkLabel(
            status_card,
            text="0 cours chargés (7j)",
            font=theme.font_small(),
            text_color=theme.BADGE_STYLES["course"].text,
            anchor="w",
        )
        self._courses_label.grid(row=3, column=0, columnspan=2, padx=12, pady=(2, 10), sticky="ew")

        self.set_active("tasks")

    def set_active(self, key: str) -> None:
        """Met en surbrillance l'onglet actif."""
        self._active_key = key
        for item_key, btn in self._nav_buttons.items():
            if item_key == key:
                btn.configure(
                    fg_color=theme.ACCENT_SOFT,
                    hover_color=theme.ACCENT_SOFT,
                    text_color=theme.TEXT_PRIMARY,
                    image=self._icons_active[item_key],
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    hover_color=theme.BG_CARD_HOVER,
                    text_color=theme.TEXT_SECONDARY,
                    image=self._icons_inactive[item_key],
                )

    def set_syncing(self, syncing: bool) -> None:
        """Affiche ou masque l'indicateur de synchronisation en arrière-plan."""
        if syncing:
            self._refresh_btn.configure(state="disabled", text="  Synchronisation…")
            self._sync_progress.grid()
            self._sync_progress.start()
        else:
            self._sync_progress.stop()
            self._sync_progress.grid_remove()
            self._refresh_btn.configure(state="normal", text="  Actualiser l'agenda")

    def update_status(
        self,
        *,
        google_connected: bool,
        google_email: str | None = None,
        course_count: int = 0,
        personal_count: int = 0,
    ) -> None:
        """Met à jour en direct le badge de connexion Google Calendar et le compteur de cours."""
        if google_connected:
            self._google_dot.configure(text_color=theme.COLOR_AI)
            self._google_status_label.configure(text="Google connecté")
            email_display = google_email or "Compte synchronisé"
            if len(email_display) > 26:
                email_display = email_display[:23] + "…"
            self._google_email_label.configure(text=email_display, text_color=theme.TEXT_SECONDARY)
        else:
            self._google_dot.configure(text_color=theme.COLOR_COMMUTE)
            self._google_status_label.configure(text="Google non connecté")
            self._google_email_label.configure(text="Connecter dans Réglages", text_color=theme.TEXT_MUTED)

        course_word = "cours chargé" if course_count <= 1 else "cours chargés"
        if personal_count > 0:
            perso_word = "perso"
            summary = f"{course_count} {course_word} · {personal_count} {perso_word}"
        else:
            summary = f"{course_count} {course_word} (7j)"
        self._courses_label.configure(text=summary)
