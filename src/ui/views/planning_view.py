"""Vue « Planning 7 jours » — grille hebdomadaire 7 colonnes inspirée de Cron & Google Calendar.

Affiche les 7 prochains jours côte à côte dans un unique `CTkScrollableFrame` vertical fluide :
- En-tête compact par colonne (`Jeu 03`, `Ven 04`…) avec surbrillance indigo sur Aujourd'hui
  et micro-badges rose/bleu pour « Lendemain de soirée » ou « Pause pédagogique ».
- Événements rendus sous forme de cartes/pilules compactes sans bordures imbriquées lourdes
  (barre latérale colorée 3px, horaire en gras, titre court préfixé `CM • …`, salle en petit).
- Fonctionne même si Google Calendar n'est pas connecté (affiche déjà les cours `.ics` locaux).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable, Sequence

import customtkinter as ctk

from src.core.scheduler import format_french_day_label
from src.models import CalendarEvent, ConstraintKind, EventSource, ValidatedProposedEvent
from src.ui import theme

_SHORT_WEEKDAYS = ("Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim")


class PlanningView(ctk.CTkFrame):
    """Grille hebdomadaire 7 colonnes fluide et réactive (Midnight Slate)."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        on_open_settings: Callable[[], None],
    ) -> None:
        super().__init__(master, fg_color=theme.BG_APP, corner_radius=0)
        self._on_open_settings = on_open_settings

        self._events: list[CalendarEvent] = []
        self._constraints: list[CalendarEvent] = []
        self._proposals: list[ValidatedProposedEvent] = []
        self._reference_now: datetime = datetime.now().astimezone()
        self._google_connected: bool = False
        self._show_sleep_and_meals = ctk.BooleanVar(value=False)

        self._col_wraplength: int = 118
        self._wrappable_labels: list[ctk.CTkLabel] = []

        self._build_ui()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # 1. En-tête + interrupteur sommeil/repas
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(20, 8))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Planning 7 jours",
            font=theme.font_title(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._range_subtitle = ctk.CTkLabel(
            header,
            text="Synchronisation en cours…",
            font=theme.font_body(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        )
        self._range_subtitle.grid(row=1, column=0, sticky="w", pady=(2, 0))

        ctk.CTkSwitch(
            header,
            text="Afficher sommeil & repas",
            variable=self._show_sleep_and_meals,
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            progress_color=theme.ACCENT,
            button_color=theme.TEXT_PRIMARY,
            fg_color=theme.BORDER_STRONG,
            command=self._render_grid,
        ).grid(row=0, column=1, rowspan=2, sticky="e")

        # 2. Légende compacte des catégories
        legend = ctk.CTkFrame(self, fg_color="transparent")
        legend.grid(row=1, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(0, 8))

        for label, style_key in (
            ("Cours UPHF", "course"),
            ("Perso Google", "personal"),
            ("Trajets", "commute"),
            ("Propositions IA", "ai"),
            ("Lendemain de soirée", "party"),
            ("Pause pédagogique", "holiday"),
        ):
            theme.make_badge(legend, label, style_key).pack(side="left", padx=(0, 6))

        # 3. Bandeau discret si Google Calendar non connecté
        self._offline_banner = ctk.CTkFrame(
            self,
            fg_color=theme.BG_CARD,
            corner_radius=theme.RADIUS_CONTROL,
            border_width=0,
        )
        self._offline_banner.grid(row=2, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(0, 8))
        self._offline_banner.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self._offline_banner,
            text="Google Calendar n'est pas encore connecté — tes cours importés (.ics) s'affichent déjà dans la grille.",
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=0, column=0, padx=14, pady=8, sticky="ew")

        ctk.CTkButton(
            self._offline_banner,
            text="Configurer",
            width=92,
            height=26,
            corner_radius=8,
            font=theme.font_badge(),
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            command=self._on_open_settings,
        ).grid(row=0, column=1, padx=(8, 10), pady=6)
        self._offline_banner.grid_remove()

        # 4. Unique conteneur scrollable contenant la grille 7 colonnes côte à côte
        self._grid_scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=theme.BG_APP,
            scrollbar_button_color=theme.BORDER_STRONG,
            scrollbar_button_hover_color=theme.ACCENT,
        )
        self._grid_scroll.grid(row=3, column=0, sticky="nsew", padx=theme.PAD_PAGE - 8, pady=(0, 14))
        for col in range(7):
            self._grid_scroll.grid_columnconfigure(col, weight=1, uniform="weekday")

    def on_container_resize(self, content_width: int) -> None:
        """Ajuste en douceur la largeur de retour à la ligne des pilules (appelé après debounce 80 ms)."""
        new_wrap = max(84, int((content_width - 76) / 7) - 24)
        if abs(new_wrap - self._col_wraplength) < 6:
            return
        self._col_wraplength = new_wrap
        for lbl in self._wrappable_labels:
            try:
                if lbl.winfo_exists():
                    lbl.configure(wraplength=new_wrap)
            except Exception:
                pass

    def update_data(
        self,
        *,
        events: Sequence[CalendarEvent],
        constraint_blocks: Sequence[CalendarEvent],
        proposals: Sequence[ValidatedProposedEvent] = (),
        now: datetime | None = None,
        google_connected: bool = False,
    ) -> None:
        """Met à jour les données et redessine la grille hebdomadaire 7 colonnes."""
        self._events = list(events)
        self._constraints = list(constraint_blocks)
        self._proposals = list(proposals)
        self._reference_now = now or datetime.now().astimezone()
        self._google_connected = google_connected

        end_dt = self._reference_now + timedelta(days=6)
        self._range_subtitle.configure(
            text=f"{format_french_day_label(self._reference_now)}  →  {format_french_day_label(end_dt)}"
        )

        if not google_connected:
            self._offline_banner.grid()
        else:
            self._offline_banner.grid_remove()

        self._render_grid()

    def _classify_event(self, ev: CalendarEvent) -> tuple[str, str]:
        """Retourne `(style_key, préfixe_court)` pour la pilule compacte."""
        if ev.source == EventSource.AI_PROPOSAL:
            return "ai", "IA"
        if ev.is_holiday:
            return "holiday", "Pause"
        if ev.is_course:
            ctype = ev.course_type.value if ev.course_type else "Cours"
            return "course", ctype
        if ev.source == EventSource.GOOGLE_PERSONAL:
            return "personal", ""
        if ev.source == EventSource.CONSTRAINT:
            if ev.constraint_kind == ConstraintKind.COMMUTE:
                return "commute", ""
            if ev.constraint_kind == ConstraintKind.PARTY_BUFFER:
                return "party", ""
            return "constraint", ""
        return "accent", ""

    def _compact_title(self, title: str, prefix: str) -> str:
        clean = title.strip()
        # Mise en casse lisible si tout en majuscules (ex: "SYNTHESE LOGIQUE" -> "Synthèse Logique")
        if clean.isupper() and len(clean) > 4:
            clean = clean.title()
        if prefix:
            return f"{prefix} • {clean}"
        return clean

    def _render_grid(self) -> None:
        for child in self._grid_scroll.winfo_children():
            child.destroy()
        self._wrappable_labels.clear()

        today = self._reference_now.date()
        show_extra = self._show_sleep_and_meals.get()

        # Rassembler tous les éléments affichables
        display_items: list[CalendarEvent] = list(self._events)
        for prop in self._proposals:
            display_items.append(prop.to_calendar_event())

        for block in self._constraints:
            if block.constraint_kind in (ConstraintKind.COMMUTE, ConstraintKind.PARTY_BUFFER):
                display_items.append(block)
            elif show_extra:
                display_items.append(block)

        for col_idx in range(7):
            day = today + timedelta(days=col_idx)
            day_dt = self._reference_now + timedelta(days=col_idx)
            is_today = col_idx == 0

            day_items = [ev for ev in display_items if ev.start.date() == day]
            day_items.sort(key=lambda e: (e.start, e.end, e.title))

            party_alerts = [
                ev
                for ev in day_items
                if ev.source == EventSource.CONSTRAINT
                and ev.constraint_kind == ConstraintKind.PARTY_BUFFER
            ]
            holidays = [ev for ev in day_items if ev.is_holiday]
            regular_items = [
                ev
                for ev in day_items
                if not ev.is_holiday
                and not (
                    ev.source == EventSource.CONSTRAINT
                    and ev.constraint_kind == ConstraintKind.PARTY_BUFFER
                )
            ]

            # Colonne légère : bordure indigo uniquement sur Aujourd'hui pour limiter les redraws
            col_frame = ctk.CTkFrame(
                self._grid_scroll,
                fg_color=theme.BG_CARD,
                corner_radius=theme.RADIUS_CONTROL,
                border_width=1 if is_today else 0,
                border_color=theme.ACCENT if is_today else theme.BG_CARD,
            )
            col_frame.grid(row=0, column=col_idx, sticky="new", padx=4, pady=4)
            col_frame.grid_columnconfigure(0, weight=1)

            # En-tête compact du jour (`Jeu 03`, `Ven 04`...)
            header_bg = theme.ACCENT if is_today else theme.BG_CARD_ELEVATED
            header_fg = "#FFFFFF" if is_today else theme.TEXT_PRIMARY
            short_day = f"{_SHORT_WEEKDAYS[day_dt.weekday()]} {day_dt.day:02d}"

            day_header = ctk.CTkFrame(
                col_frame,
                fg_color=header_bg,
                corner_radius=8,
                border_width=0,
            )
            day_header.grid(row=0, column=0, sticky="ew", padx=6, pady=(6, 6))
            day_header.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                day_header,
                text=short_day,
                font=theme.font_body_bold(),
                text_color=header_fg,
                anchor="center",
            ).grid(row=0, column=0, sticky="ew", padx=4, pady=(5, 2 if is_today else 5))

            if is_today:
                ctk.CTkLabel(
                    day_header,
                    text="Aujourd'hui",
                    font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
                    text_color="#E9E5FF",
                    anchor="center",
                ).grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 4))

            row_idx = 1

            # Micro-badge Lendemain de soirée (rose)
            if party_alerts:
                p_style = theme.BADGE_STYLES["party"]
                ctk.CTkLabel(
                    col_frame,
                    text=f"Soirée · ≥ {party_alerts[0].end.strftime('%Hh%M')}",
                    fg_color=p_style.bg,
                    text_color=p_style.text,
                    corner_radius=6,
                    font=theme.font_micro(),
                    height=22,
                ).grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(0, 4))
                row_idx += 1

            # Micro-badge Pause pédagogique (bleu ciel)
            if holidays:
                h_style = theme.BADGE_STYLES["holiday"]
                ctk.CTkLabel(
                    col_frame,
                    text="Pause péda",
                    fg_color=h_style.bg,
                    text_color=h_style.text,
                    corner_radius=6,
                    font=theme.font_micro(),
                    height=22,
                ).grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(0, 4))
                row_idx += 1

            # Pilules d'événements empilées sans espaces vides géants
            if not regular_items:
                ctk.CTkLabel(
                    col_frame,
                    text="Libre",
                    font=theme.font_small(),
                    text_color=theme.TEXT_MUTED,
                    anchor="center",
                ).grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(10, 14))
            else:
                for ev in regular_items:
                    self._render_event_pill(col_frame, row_idx, ev)
                    row_idx += 1
                ctk.CTkFrame(col_frame, height=4, fg_color="transparent").grid(row=row_idx, column=0)

    def _render_event_pill(self, parent: ctk.CTkFrame, row_idx: int, ev: CalendarEvent) -> None:
        style_key, prefix = self._classify_event(ev)
        style = theme.BADGE_STYLES[style_key]

        pill = ctk.CTkFrame(
            parent,
            fg_color=style.bg,
            corner_radius=8,
            border_width=0,
        )
        pill.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=3)
        pill.grid_columnconfigure(1, weight=1)

        # Barre latérale colorée 3px
        ctk.CTkFrame(
            pill,
            width=3,
            fg_color=style.accent,
            corner_radius=2,
        ).grid(row=0, column=0, rowspan=3, sticky="ns", padx=(5, 6), pady=6)

        # Horaire en gras
        time_text = "Journée" if ev.is_all_day else f"{ev.start.strftime('%H:%M')} - {ev.end.strftime('%H:%M')}"
        ctk.CTkLabel(
            pill,
            text=time_text,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            text_color=style.text,
            anchor="w",
        ).grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=(5, 1))

        # Titre court (ex: CM • Synthèse Logique)
        title_lbl = ctk.CTkLabel(
            pill,
            text=self._compact_title(ev.title, prefix),
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
            justify="left",
            wraplength=self._col_wraplength,
        )
        title_lbl.grid(row=1, column=1, sticky="ew", padx=(0, 6), pady=(0, 2))
        self._wrappable_labels.append(title_lbl)

        # Salle / lieu en petit dessous
        sub_text = ""
        if ev.location:
            sub_text = ev.location
        elif ev.campus:
            sub_text = ev.campus
        elif ev.source == EventSource.CONSTRAINT and ev.constraint_kind == ConstraintKind.COMMUTE and ev.description:
            sub_text = ev.description

        if sub_text:
            loc_lbl = ctk.CTkLabel(
                pill,
                text=sub_text,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10),
                text_color=theme.TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=self._col_wraplength,
            )
            loc_lbl.grid(row=2, column=1, sticky="ew", padx=(0, 6), pady=(0, 5))
            self._wrappable_labels.append(loc_lbl)
        else:
            ctk.CTkFrame(pill, height=3, fg_color="transparent").grid(row=2, column=1)
