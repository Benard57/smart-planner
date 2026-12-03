"""Vue « Planning 7 jours » — vue chronologique claire jour par jour.

Regroupe sur les 7 prochains jours :
- les cours universitaires (`.ics` ou sous-calendrier Google EDT) avec badge `CM`/`TD`/`TP`/`AUTO` et salle/campus,
- les événements personnels Google Calendar,
- les trajets aller/retour calculés automatiquement,
- les alertes « Lendemain de soirée »,
- les propositions IA en cours de prévisualisation,
- et (en option via un interrupteur) les blocs Sommeil et Repas adaptatifs.

Fonctionne même si Google Calendar n'est pas encore connecté (affiche déjà les cours `.ics` locaux).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Sequence

import customtkinter as ctk

from src.core.scheduler import format_french_day_label
from src.models import CalendarEvent, ConstraintKind, EventSource, ValidatedProposedEvent
from src.ui import theme


class PlanningView(ctk.CTkFrame):
    """Vue Planning chronologique 7 jours style Linear/Cron."""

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

        self._build_ui()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # 1. En-tête + interrupteur sommeil/repas
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(22, 10))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Planning des 7 prochains jours",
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

        toggle = ctk.CTkSwitch(
            header,
            text="Afficher sommeil & repas",
            variable=self._show_sleep_and_meals,
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            progress_color=theme.ACCENT,
            button_color=theme.TEXT_PRIMARY,
            fg_color=theme.BORDER_STRONG,
            command=self._render_days,
        )
        toggle.grid(row=0, column=1, rowspan=2, sticky="e")

        # 2. Légende des catégories
        legend = ctk.CTkFrame(self, fg_color="transparent")
        legend.grid(row=1, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(0, 10))

        for label, style_key in (
            ("Cours UPHF", "course"),
            ("Perso Google", "personal"),
            ("Trajets", "commute"),
            ("Propositions IA", "ai"),
            ("Lendemain de soirée", "party"),
            ("Pause pédagogique", "holiday"),
        ):
            theme.make_badge(legend, label, style_key).pack(side="left", padx=(0, 8))

        # 3. Bandeau discret si Google Calendar non connecté
        self._offline_banner = ctk.CTkFrame(
            self,
            fg_color=theme.BG_CARD,
            border_color=theme.BORDER,
            border_width=1,
            corner_radius=theme.RADIUS_CONTROL,
        )
        self._offline_banner.grid(row=2, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(0, 10))
        self._offline_banner.grid_columnconfigure(0, weight=1)

        self._offline_label = ctk.CTkLabel(
            self._offline_banner,
            text="Google Calendar n'est pas encore connecté — tes cours importés (.ics) s'affichent déjà ci-dessous.",
            font=theme.font_small(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        )
        self._offline_label.grid(row=0, column=0, padx=14, pady=10, sticky="ew")

        ctk.CTkButton(
            self._offline_banner,
            text="Configurer",
            width=96,
            height=28,
            corner_radius=8,
            font=theme.font_badge(),
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            command=self._on_open_settings,
        ).grid(row=0, column=1, padx=(8, 12), pady=8)
        self._offline_banner.grid_remove()

        # 4. Liste scrollable des 7 journées
        self._days_scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color=theme.BORDER_STRONG,
            scrollbar_button_hover_color=theme.ACCENT,
        )
        self._days_scroll.grid(row=3, column=0, sticky="nsew", padx=theme.PAD_PAGE - 8, pady=(0, 16))
        self._days_scroll.grid_columnconfigure(0, weight=1)

    def update_data(
        self,
        *,
        events: Sequence[CalendarEvent],
        constraint_blocks: Sequence[CalendarEvent],
        proposals: Sequence[ValidatedProposedEvent] = (),
        now: datetime | None = None,
        google_connected: bool = False,
    ) -> None:
        """Met à jour les données et redessine la vue 7 jours."""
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

        self._render_days()

    def _classify_event(self, ev: CalendarEvent) -> tuple[str, str]:
        """Retourne `(style_key, badge_text)` selon le type d'événement."""
        if ev.source == EventSource.AI_PROPOSAL:
            return "ai", "Proposition IA"
        if ev.is_holiday:
            return "holiday", "Pause pédagogique"
        if ev.is_course:
            ctype = ev.course_type.value if ev.course_type else "Cours"
            return "course", ctype
        if ev.source == EventSource.GOOGLE_PERSONAL:
            return "personal", "Perso"
        if ev.source == EventSource.CONSTRAINT:
            if ev.constraint_kind == ConstraintKind.COMMUTE:
                return "commute", "Trajet"
            if ev.constraint_kind == ConstraintKind.PARTY_BUFFER:
                return "party", "Lendemain de soirée"
            if ev.constraint_kind == ConstraintKind.LUNCH:
                return "constraint", "Déjeuner"
            if ev.constraint_kind == ConstraintKind.DINNER:
                return "constraint", "Dîner"
            return "constraint", "Sommeil"
        return "accent", "Agenda"

    def _render_days(self) -> None:
        for child in self._days_scroll.winfo_children():
            child.destroy()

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

        for offset in range(7):
            day = today + timedelta(days=offset)
            day_dt = self._reference_now + timedelta(days=offset)

            day_items = [
                ev
                for ev in display_items
                if ev.start.date() == day
            ]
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

            day_card = theme.make_card(self._days_scroll)
            day_card.grid(row=offset, column=0, sticky="ew", padx=8, pady=6)
            day_card.grid_columnconfigure(0, weight=1)

            # En-tête du jour
            day_header = ctk.CTkFrame(day_card, fg_color="transparent")
            day_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
            day_header.grid_columnconfigure(0, weight=1)

            prefix = "Aujourd'hui · " if offset == 0 else ("Demain · " if offset == 1 else "")
            ctk.CTkLabel(
                day_header,
                text=f"{prefix}{format_french_day_label(day_dt)}",
                font=theme.font_section(),
                text_color=theme.TEXT_PRIMARY if offset == 0 else theme.TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=0, sticky="w")

            badges_right = ctk.CTkFrame(day_header, fg_color="transparent")
            badges_right.grid(row=0, column=1, sticky="e")

            if holidays:
                theme.make_badge(badges_right, holidays[0].title, "holiday").pack(side="right", padx=(6, 0))

            course_cnt = sum(1 for e in regular_items if e.is_course)
            if course_cnt > 0:
                theme.make_badge(
                    badges_right,
                    f"{course_cnt} cours",
                    "course",
                ).pack(side="right", padx=(6, 0))

            row_idx = 1

            # Alerte visuelle rose si lendemain de soirée
            for party in party_alerts:
                p_style = theme.BADGE_STYLES["party"]
                alert_box = ctk.CTkFrame(
                    day_card,
                    fg_color=p_style.bg,
                    border_color=p_style.border,
                    border_width=1,
                    corner_radius=theme.RADIUS_CONTROL,
                )
                alert_box.grid(row=row_idx, column=0, sticky="ew", padx=14, pady=(0, 8))
                alert_box.grid_columnconfigure(1, weight=1)

                theme.make_badge(alert_box, "Lendemain de soirée", "party").grid(
                    row=0, column=0, padx=(10, 10), pady=8
                )
                ctk.CTkLabel(
                    alert_box,
                    text=f"Matinée protégée jusqu'à {party.end.strftime('%H:%M')} — tâches lourdes évitées au réveil.",
                    font=theme.font_small(),
                    text_color=theme.TEXT_PRIMARY,
                    anchor="w",
                ).grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=8)
                row_idx += 1

            # Lignes d'événements chronologiques
            if not regular_items:
                empty_msg = (
                    "Pause pédagogique — journée libre pour tes révisions (aucun trajet campus)."
                    if holidays
                    else "Aucun événement prévu — journée disponible."
                )
                ctk.CTkLabel(
                    day_card,
                    text=empty_msg,
                    font=theme.font_small(),
                    text_color=theme.TEXT_MUTED,
                    anchor="w",
                ).grid(row=row_idx, column=0, sticky="ew", padx=16, pady=(0, 12))
            else:
                for ev in regular_items:
                    self._render_event_row(day_card, row_idx, ev)
                    row_idx += 1
                # Petit espacement bas de carte
                ctk.CTkFrame(day_card, height=6, fg_color="transparent").grid(row=row_idx, column=0)

    def _render_event_row(self, parent: ctk.CTkFrame, row_idx: int, ev: CalendarEvent) -> None:
        style_key, badge_text = self._classify_event(ev)
        style = theme.BADGE_STYLES[style_key]

        row_frame = ctk.CTkFrame(
            parent,
            fg_color=theme.BG_CARD_ELEVATED,
            border_color=theme.BORDER,
            border_width=1,
            corner_radius=theme.RADIUS_CONTROL,
        )
        row_frame.grid(row=row_idx, column=0, sticky="ew", padx=14, pady=3)
        row_frame.grid_columnconfigure(3, weight=1)

        # Barre de couleur verticale 4px
        ctk.CTkFrame(
            row_frame,
            width=4,
            fg_color=style.accent,
            corner_radius=2,
        ).grid(row=0, column=0, rowspan=2, sticky="ns", padx=(8, 10), pady=8)

        # Horaire
        time_text = "Journée" if ev.is_all_day else f"{ev.start.strftime('%H:%M')} – {ev.end.strftime('%H:%M')}"
        ctk.CTkLabel(
            row_frame,
            text=time_text,
            width=100,
            font=theme.font_body_bold(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=1, rowspan=2, padx=(0, 8), pady=8, sticky="w")

        # Badge catégorisé
        theme.make_badge(row_frame, badge_text, style_key).grid(
            row=0, column=2, rowspan=2, padx=(0, 10), pady=8, sticky="w"
        )

        # Titre + Sous-texte (salle / campus / description trajet)
        ctk.CTkLabel(
            row_frame,
            text=ev.title,
            font=theme.font_body_bold(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=3, sticky="ew", padx=(0, 12), pady=(8, 0))

        details_parts: list[str] = []
        if ev.campus and ev.location and ev.campus.lower() not in ev.location.lower():
            details_parts.append(f"{ev.campus} · {ev.location}")
        elif ev.location:
            details_parts.append(ev.location)
        elif ev.campus:
            details_parts.append(ev.campus)
        elif ev.source == EventSource.CONSTRAINT and ev.description:
            details_parts.append(ev.description)
        elif ev.source == EventSource.AI_PROPOSAL and ev.description:
            details_parts.append(ev.description)

        detail_text = " · ".join(details_parts)
        if detail_text:
            ctk.CTkLabel(
                row_frame,
                text=detail_text,
                font=theme.font_small(),
                text_color=theme.TEXT_SECONDARY,
                anchor="w",
            ).grid(row=1, column=3, sticky="ew", padx=(0, 12), pady=(0, 8))
        else:
            ctk.CTkFrame(row_frame, height=6, fg_color="transparent").grid(row=1, column=3)
