"""Vue « Tâches & IA » — écran d'accueil principal de SmartPlanner.

Permet de :
- saisir rapidement une ou plusieurs tâches en langage naturel (touche Entrée ou bouton Ajouter),
- modifier ou supprimer chaque tâche avant génération,
- lancer la génération intelligente (`gemini-4-hydrogen`) sans bloquer l'interface,
- inspecter les propositions IA côte à côte avec les éventuelles tâches non planifiées,
- cocher/décocher individuellement les créneaux avant de les pousser sur Google Calendar.
"""

from __future__ import annotations

from typing import Callable, Sequence

import customtkinter as ctk

from src.core.scheduler import SchedulingResult, format_french_day_label
from src.models import TaskInput, UnscheduledTask, ValidatedProposedEvent
from src.ui import theme

QUICK_EXAMPLES: tuple[str, ...] = (
    "Finir le compte-rendu de TP 1h30 avant jeudi",
    "Faire les courses 1h demain en fin d'aprèm",
    "Préparer ma présentation 2h avant vendredi",
)


def _format_duration_fr(minutes: int) -> str:
    hours, rem = divmod(minutes, 60)
    if hours and rem:
        return f"{hours}h{rem:02d}"
    if hours:
        return f"{hours}h"
    return f"{rem} min"


class TasksView(ctk.CTkFrame):
    """Écran principal de saisie de tâches naturelles et de prévisualisation IA."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        on_generate: Callable[[list[TaskInput]], None],
        on_push_to_google: Callable[[list[ValidatedProposedEvent]], None],
        on_open_settings: Callable[[], None],
    ) -> None:
        super().__init__(master, fg_color=theme.BG_APP, corner_radius=0)
        self._on_generate = on_generate
        self._on_push_to_google = on_push_to_google
        self._on_open_settings = on_open_settings

        self._tasks: list[TaskInput] = []
        self._editing_task_id: str | None = None
        self._proposals: list[ValidatedProposedEvent] = []
        self._unscheduled: list[UnscheduledTask] = []
        self._party_notes: list[str] = []
        self._assistant_summary: str = ""
        self._proposal_vars: dict[str, ctk.BooleanVar] = {}
        self._google_connected: bool = False
        self._is_busy: bool = False

        self._build_ui()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # 1. En-tête de page
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(22, 12))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Tâches & Planification IA",
            font=theme.font_title(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text="Décris ce que tu dois faire en français naturel — SmartPlanner trouve tes meilleurs créneaux libres.",
            font=theme.font_body(),
            text_color=theme.TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        self._free_slots_badge = theme.make_badge(header, "Analyse en cours…", "accent")
        self._free_slots_badge.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        # 2. Carte de saisie en langage naturel + bouton Générer
        composer_card = theme.make_card(self)
        composer_card.grid(row=1, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(0, 16))
        composer_card.grid_columnconfigure(0, weight=1)

        input_row = ctk.CTkFrame(composer_card, fg_color="transparent")
        input_row.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        input_row.grid_columnconfigure(0, weight=1)

        self._task_entry = ctk.CTkEntry(
            input_row,
            height=44,
            corner_radius=theme.RADIUS_CONTROL,
            fg_color=theme.BG_INPUT,
            border_color=theme.BORDER_STRONG,
            border_width=1,
            text_color=theme.TEXT_PRIMARY,
            placeholder_text="Ex : Finir le compte-rendu de TP 1h30 avant jeudi et faire les courses 1h demain",
            placeholder_text_color=theme.TEXT_MUTED,
            font=theme.font_body(),
        )
        self._task_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self._task_entry.bind("<Return>", lambda _ev: self._add_task_from_entry())

        self._add_btn = ctk.CTkButton(
            input_row,
            text="Ajouter",
            width=110,
            height=44,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.BG_CARD_ELEVATED,
            hover_color=theme.BG_CARD_HOVER,
            border_width=1,
            border_color=theme.BORDER_STRONG,
            text_color=theme.TEXT_PRIMARY,
            command=self._add_task_from_entry,
        )
        self._add_btn.grid(row=0, column=1)

        # Chips d'exemples + Bouton principal Générer
        actions_row = ctk.CTkFrame(composer_card, fg_color="transparent")
        actions_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        actions_row.grid_columnconfigure(0, weight=1)

        examples_wrap = ctk.CTkFrame(actions_row, fg_color="transparent")
        examples_wrap.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            examples_wrap,
            text="Exemples :",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
        ).pack(side="left", padx=(0, 6))

        for example_text in QUICK_EXAMPLES:
            ctk.CTkButton(
                examples_wrap,
                text=f"+ {example_text}",
                height=26,
                corner_radius=8,
                font=theme.font_small(),
                fg_color=theme.BG_INPUT,
                hover_color=theme.BG_CARD_HOVER,
                border_width=1,
                border_color=theme.BORDER,
                text_color=theme.TEXT_SECONDARY,
                command=lambda txt=example_text: self._add_task(txt),
            ).pack(side="left", padx=(0, 6))

        self._generate_btn = ctk.CTkButton(
            actions_row,
            text="Générer mon planning avec l'IA",
            height=40,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            text_color="#FFFFFF",
            command=self._handle_generate_click,
        )
        self._generate_btn.grid(row=0, column=1, sticky="e", padx=(12, 0))

        self._loading_bar = ctk.CTkProgressBar(
            composer_card,
            mode="indeterminate",
            height=3,
            corner_radius=2,
            fg_color=theme.BG_INPUT,
            progress_color=theme.ACCENT,
        )
        self._loading_bar.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))
        self._loading_bar.grid_remove()

        # 3. Zone de prévisualisation Split (Gauche : Tâches + Alertes | Droite : Créneaux IA)
        split_frame = ctk.CTkFrame(self, fg_color="transparent")
        split_frame.grid(row=2, column=0, sticky="nsew", padx=theme.PAD_PAGE, pady=(0, 12))
        split_frame.grid_columnconfigure(0, weight=5, uniform="split")
        split_frame.grid_columnconfigure(1, weight=7, uniform="split")
        split_frame.grid_rowconfigure(0, weight=1)

        # --- Colonne gauche ---
        left_card = theme.make_card(split_frame)
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(1, weight=1)

        left_header = ctk.CTkFrame(left_card, fg_color="transparent")
        left_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        left_header.grid_columnconfigure(0, weight=1)

        self._tasks_count_label = ctk.CTkLabel(
            left_header,
            text="Tâches à planifier (0)",
            font=theme.font_section(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        )
        self._tasks_count_label.grid(row=0, column=0, sticky="w")

        self._clear_tasks_btn = ctk.CTkButton(
            left_header,
            text="Tout vider",
            width=82,
            height=26,
            corner_radius=8,
            font=theme.font_small(),
            fg_color="transparent",
            hover_color=theme.BG_CARD_HOVER,
            text_color=theme.TEXT_MUTED,
            command=self._clear_tasks,
        )
        self._clear_tasks_btn.grid(row=0, column=1, sticky="e")

        self._tasks_scroll = ctk.CTkScrollableFrame(
            left_card,
            fg_color="transparent",
            scrollbar_button_color=theme.BORDER_STRONG,
            scrollbar_button_hover_color=theme.ACCENT,
        )
        self._tasks_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 10))
        self._tasks_scroll.grid_columnconfigure(0, weight=1)

        # --- Colonne droite ---
        right_card = theme.make_card(split_frame)
        right_card.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(2, weight=1)

        right_header = ctk.CTkFrame(right_card, fg_color="transparent")
        right_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        right_header.grid_columnconfigure(0, weight=1)

        self._proposals_title = ctk.CTkLabel(
            right_header,
            text="Prévisualisation des créneaux IA",
            font=theme.font_section(),
            text_color=theme.TEXT_PRIMARY,
            anchor="w",
        )
        self._proposals_title.grid(row=0, column=0, sticky="w")

        self._toggle_all_btn = ctk.CTkButton(
            right_header,
            text="Tout cocher",
            width=96,
            height=26,
            corner_radius=8,
            font=theme.font_small(),
            fg_color="transparent",
            hover_color=theme.BG_CARD_HOVER,
            text_color=theme.TEXT_SECONDARY,
            command=self._toggle_all_proposals,
        )
        self._toggle_all_btn.grid(row=0, column=1, sticky="e")

        self._summary_banner = ctk.CTkLabel(
            right_card,
            text="",
            font=theme.font_body(),
            text_color=theme.BADGE_STYLES["ai"].text,
            fg_color=theme.BADGE_STYLES["ai"].bg,
            corner_radius=theme.RADIUS_CONTROL,
            anchor="w",
            justify="left",
            wraplength=480,
            padx=12,
            pady=8,
        )
        self._summary_banner.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 8))
        self._summary_banner.grid_remove()

        self._proposals_scroll = ctk.CTkScrollableFrame(
            right_card,
            fg_color="transparent",
            scrollbar_button_color=theme.BORDER_STRONG,
            scrollbar_button_hover_color=theme.COLOR_AI,
        )
        self._proposals_scroll.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 10))
        self._proposals_scroll.grid_columnconfigure(0, weight=1)

        # 4. Barre d'action finale en bas à droite
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=theme.PAD_PAGE, pady=(0, 18))
        footer.grid_columnconfigure(0, weight=1)

        self._footer_hint = ctk.CTkLabel(
            footer,
            text="Aucun événement n'est ajouté à Google Calendar avant ta validation.",
            font=theme.font_small(),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        )
        self._footer_hint.grid(row=0, column=0, sticky="w")

        self._push_btn = ctk.CTkButton(
            footer,
            text="Valider et ajouter à mon Google Agenda",
            height=42,
            corner_radius=theme.RADIUS_CONTROL,
            font=theme.font_body_bold(),
            fg_color=theme.BG_BUTTON_DISABLED,
            hover_color=theme.BG_BUTTON_DISABLED,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT_DISABLED,
            text_color_disabled=theme.TEXT_DISABLED,
            state="disabled",
            command=self._handle_push_click,
        )
        self._push_btn.grid(row=0, column=1, sticky="e")

        self._render_tasks_list()
        self._render_proposals_list()

    # ------------------------------------------------------------------
    # Gestion de la liste des tâches (Ajout / Modification / Suppression)
    # ------------------------------------------------------------------

    def _add_task_from_entry(self) -> None:
        text = self._task_entry.get().strip()
        if not text:
            return
        self._task_entry.delete(0, "end")
        self._add_task(text)

    def _add_task(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        self._tasks.append(TaskInput(raw_text=cleaned))
        self._render_tasks_list()

    def _remove_task(self, task_id: str) -> None:
        self._tasks = [t for t in self._tasks if t.id != task_id]
        if self._editing_task_id == task_id:
            self._editing_task_id = None
        self._render_tasks_list()

    def _start_edit_task(self, task_id: str) -> None:
        self._editing_task_id = task_id
        self._render_tasks_list()

    def _commit_edit_task(self, task_id: str, new_text: str) -> None:
        cleaned = new_text.strip()
        if cleaned:
            self._tasks = [
                t.model_copy(update={"raw_text": cleaned}) if t.id == task_id else t
                for t in self._tasks
            ]
        self._editing_task_id = None
        self._render_tasks_list()

    def _clear_tasks(self) -> None:
        self._tasks.clear()
        self._editing_task_id = None
        self._render_tasks_list()

    def _render_tasks_list(self) -> None:
        for child in self._tasks_scroll.winfo_children():
            child.destroy()

        self._tasks_count_label.configure(text=f"Tâches à planifier ({len(self._tasks)})")
        row_idx = 0

        if not self._tasks:
            empty = ctk.CTkLabel(
                self._tasks_scroll,
                text="Aucune tâche ajoutée pour l'instant.\nÉcris tes objectifs ci-dessus ou clique sur un exemple.",
                font=theme.font_body(),
                text_color=theme.TEXT_MUTED,
                justify="center",
            )
            empty.grid(row=row_idx, column=0, pady=32, padx=16, sticky="ew")
            row_idx += 1
        else:
            for idx, task in enumerate(self._tasks, start=1):
                item_card = ctk.CTkFrame(
                    self._tasks_scroll,
                    fg_color=theme.BG_CARD_ELEVATED,
                    border_width=0,
                    corner_radius=theme.RADIUS_CONTROL,
                )
                item_card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=4)
                item_card.grid_columnconfigure(1, weight=1)

                ctk.CTkLabel(
                    item_card,
                    text=f"{idx}",
                    width=24,
                    height=24,
                    corner_radius=12,
                    fg_color=theme.ACCENT_SOFT,
                    text_color=theme.ACCENT_TEXT,
                    font=theme.font_badge(),
                ).grid(row=0, column=0, padx=(10, 8), pady=10, sticky="n")

                if self._editing_task_id == task.id:
                    edit_entry = ctk.CTkEntry(
                        item_card,
                        height=32,
                        fg_color=theme.BG_INPUT,
                        border_color=theme.ACCENT,
                        text_color=theme.TEXT_PRIMARY,
                        font=theme.font_body(),
                    )
                    edit_entry.insert(0, task.raw_text)
                    edit_entry.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=8)
                    edit_entry.bind(
                        "<Return>",
                        lambda _ev, tid=task.id, ent=edit_entry: self._commit_edit_task(tid, ent.get()),
                    )

                    ctk.CTkButton(
                        item_card,
                        text="OK",
                        width=44,
                        height=30,
                        corner_radius=8,
                        fg_color=theme.ACCENT,
                        hover_color=theme.ACCENT_HOVER,
                        font=theme.font_badge(),
                        command=lambda tid=task.id, ent=edit_entry: self._commit_edit_task(tid, ent.get()),
                    ).grid(row=0, column=2, padx=(0, 8), pady=8)
                else:
                    ctk.CTkLabel(
                        item_card,
                        text=task.raw_text,
                        font=theme.font_body(),
                        text_color=theme.TEXT_PRIMARY,
                        anchor="w",
                        justify="left",
                        wraplength=250,
                    ).grid(row=0, column=1, sticky="ew", pady=10)

                    btns = ctk.CTkFrame(item_card, fg_color="transparent")
                    btns.grid(row=0, column=2, padx=(4, 8), pady=6, sticky="ne")

                    ctk.CTkButton(
                        btns,
                        text="Modifier",
                        width=60,
                        height=26,
                        corner_radius=6,
                        font=theme.font_small(),
                        fg_color="transparent",
                        hover_color=theme.BG_CARD_HOVER,
                        text_color=theme.TEXT_SECONDARY,
                        command=lambda tid=task.id: self._start_edit_task(tid),
                    ).pack(side="left", padx=(0, 2))

                    ctk.CTkButton(
                        btns,
                        text="✕",
                        width=26,
                        height=26,
                        corner_radius=6,
                        font=theme.font_small(),
                        fg_color="transparent",
                        hover_color=theme.BADGE_STYLES["danger"].bg,
                        text_color=theme.TEXT_MUTED,
                        command=lambda tid=task.id: self._remove_task(tid),
                    ).pack(side="left")

                row_idx += 1

        # Alertes tâches non planifiées (`UnscheduledTask`)
        if self._unscheduled:
            alert_style = theme.BADGE_STYLES["danger"]
            alert_card = ctk.CTkFrame(
                self._tasks_scroll,
                fg_color=alert_style.bg,
                border_color=alert_style.border,
                border_width=1,
                corner_radius=theme.RADIUS_CONTROL,
            )
            alert_card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(12, 4))
            alert_card.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                alert_card,
                text=f"Tâches non placées ({len(self._unscheduled)})",
                font=theme.font_subtitle(),
                text_color=alert_style.text,
                anchor="w",
            ).grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))

            for u_idx, item in enumerate(self._unscheduled, start=1):
                ctk.CTkLabel(
                    alert_card,
                    text=f"• {item.task}\n  {item.reason}",
                    font=theme.font_small(),
                    text_color=theme.TEXT_PRIMARY,
                    anchor="w",
                    justify="left",
                    wraplength=310,
                ).grid(row=u_idx, column=0, sticky="ew", padx=12, pady=(2, 8))
            row_idx += 1

        # Indication Lendemain de soirée protégé
        if self._party_notes:
            party_style = theme.BADGE_STYLES["party"]
            party_card = ctk.CTkFrame(
                self._tasks_scroll,
                fg_color=party_style.bg,
                border_color=party_style.border,
                border_width=1,
                corner_radius=theme.RADIUS_CONTROL,
            )
            party_card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(10, 4))
            party_card.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                party_card,
                text="Tampon lendemain de soirée actif",
                font=theme.font_badge(),
                text_color=party_style.text,
                anchor="w",
            ).grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 2))

            for p_idx, note in enumerate(self._party_notes, start=1):
                ctk.CTkLabel(
                    party_card,
                    text=note,
                    font=theme.font_small(),
                    text_color=theme.TEXT_PRIMARY,
                    anchor="w",
                    justify="left",
                    wraplength=310,
                ).grid(row=p_idx, column=0, sticky="ew", padx=12, pady=(0, 8))

    # ------------------------------------------------------------------
    # Rendu des propositions IA & Validation avant push
    # ------------------------------------------------------------------

    def _render_proposals_list(self) -> None:
        for child in self._proposals_scroll.winfo_children():
            child.destroy()
        self._proposal_vars.clear()

        if self._assistant_summary:
            self._summary_banner.configure(text=self._assistant_summary)
            self._summary_banner.grid()
        else:
            self._summary_banner.grid_remove()

        if not self._proposals:
            empty = ctk.CTkLabel(
                self._proposals_scroll,
                text=(
                    "Les créneaux proposés par l'IA apparaîtront ici.\n\n"
                    "Tu pourras vérifier chaque horaire, décocher ce qui ne te convient pas,\n"
                    "puis tout ajouter en un clic à ton Google Agenda."
                ),
                font=theme.font_body(),
                text_color=theme.TEXT_MUTED,
                justify="center",
            )
            empty.grid(row=0, column=0, pady=48, padx=20, sticky="ew")
            self._update_push_button()
            return

        ai_style = theme.BADGE_STYLES["ai"]
        for row_idx, prop in enumerate(self._proposals):
            card = ctk.CTkFrame(
                self._proposals_scroll,
                fg_color=theme.BG_CARD_ELEVATED,
                border_color=ai_style.border,
                border_width=1,
                corner_radius=theme.RADIUS_CARD,
            )
            card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=6)
            card.grid_columnconfigure(1, weight=1)

            # Barre verticale émeraude à gauche
            ctk.CTkFrame(
                card,
                width=4,
                fg_color=theme.COLOR_AI,
                corner_radius=2,
            ).grid(row=0, column=0, rowspan=4, sticky="ns", padx=(10, 10), pady=12)

            # Ligne 1 : Case à cocher + Titre + Durée
            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=(10, 4))
            top_row.grid_columnconfigure(1, weight=1)

            var = ctk.BooleanVar(value=prop.selected)
            self._proposal_vars[prop.id] = var

            chk = ctk.CTkCheckBox(
                top_row,
                text="",
                variable=var,
                width=22,
                checkbox_width=18,
                checkbox_height=18,
                corner_radius=5,
                fg_color=theme.COLOR_AI,
                hover_color="#059669",
                border_color=theme.BORDER_STRONG,
                command=lambda pid=prop.id, v=var: self._on_proposal_toggle(pid, v.get()),
            )
            chk.grid(row=0, column=0, padx=(0, 6))

            ctk.CTkLabel(
                top_row,
                text=prop.title,
                font=theme.font_section(),
                text_color=theme.TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=1, sticky="ew")

            theme.make_badge(top_row, _format_duration_fr(prop.duration_minutes), "ai").grid(
                row=0, column=2, padx=(8, 0)
            )

            # Ligne 2 : Date & Horaire exact Europe/Paris
            day_label = format_french_day_label(prop.start)
            time_range = f"{day_label} · {prop.start.strftime('%H:%M')} – {prop.end.strftime('%H:%M')}"
            ctk.CTkLabel(
                card,
                text=time_range,
                font=theme.font_body_bold(),
                text_color=ai_style.text,
                anchor="w",
            ).grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=(0, 4))

            # Ligne 3 : Justification IA
            ctk.CTkLabel(
                card,
                text=prop.rationale,
                font=theme.font_small(),
                text_color=theme.TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=450,
            ).grid(row=2, column=1, sticky="ew", padx=(0, 12), pady=(0, 10))

            # Ligne 4 optionnelle : avertissement guardrail
            if prop.warning:
                warn_style = theme.BADGE_STYLES["commute"]
                ctk.CTkLabel(
                    card,
                    text=f"Ajustement auto : {prop.warning}",
                    font=theme.font_small(),
                    text_color=warn_style.text,
                    fg_color=warn_style.bg,
                    corner_radius=6,
                    anchor="w",
                    justify="left",
                    wraplength=440,
                    padx=8,
                    pady=4,
                ).grid(row=3, column=1, sticky="ew", padx=(0, 12), pady=(0, 10))

        self._update_push_button()

    def _on_proposal_toggle(self, proposal_id: str, selected: bool) -> None:
        self._proposals = [
            p.model_copy(update={"selected": selected}) if p.id == proposal_id else p
            for p in self._proposals
        ]
        self._update_push_button()

    def _toggle_all_proposals(self) -> None:
        if not self._proposals:
            return
        all_selected = all(p.selected for p in self._proposals)
        target = not all_selected
        self._proposals = [p.model_copy(update={"selected": target}) for p in self._proposals]
        for pid, var in self._proposal_vars.items():
            var.set(target)
        self._update_push_button()

    def _update_push_button(self) -> None:
        selected_count = sum(1 for p in self._proposals if p.selected)
        if selected_count > 0:
            self._toggle_all_btn.configure(
                text="Tout décocher" if selected_count == len(self._proposals) else "Tout cocher"
            )

        if self._is_busy or selected_count == 0:
            self._push_btn.configure(
                state="disabled",
                text="Valider et ajouter à mon Google Agenda",
                fg_color=theme.BG_BUTTON_DISABLED,
                hover_color=theme.BG_BUTTON_DISABLED,
                border_width=1,
                border_color=theme.BORDER,
                text_color=theme.TEXT_DISABLED,
                text_color_disabled=theme.TEXT_DISABLED,
            )
            return

        if not self._google_connected:
            self._push_btn.configure(
                state="normal",
                text=f"Connecter Google pour ajouter ({selected_count})",
                fg_color=theme.ACCENT,
                hover_color=theme.ACCENT_HOVER,
                border_width=0,
                text_color="#FFFFFF",
            )
            self._footer_hint.configure(
                text="Connecte ton compte Google Calendar dans Réglages pour enregistrer ces créneaux."
            )
        else:
            self._push_btn.configure(
                state="normal",
                text=f"Valider et ajouter à mon Google Agenda ({selected_count})",
                fg_color=theme.ACCENT,
                hover_color=theme.ACCENT_HOVER,
                border_width=0,
                text_color="#FFFFFF",
            )
            self._footer_hint.configure(
                text=f"{selected_count} créneau(x) prêt(s) à être ajouté(s) dans ton Google Agenda."
            )

    def on_container_resize(self, content_width: int) -> None:
        """Ajuste en douceur la largeur du bandeau résumé IA (appelé après debounce 80 ms)."""
        right_col_width = max(280, int(content_width * 0.54) - 60)
        try:
            self._summary_banner.configure(wraplength=right_col_width)
        except Exception:
            pass

    def _handle_generate_click(self) -> None:
        # Si l'utilisatrice a tapé une tâche sans cliquer sur Ajouter, on l'ajoute automatiquement !
        pending_text = self._task_entry.get().strip()
        if pending_text:
            self._task_entry.delete(0, "end")
            self._add_task(pending_text)

        if not self._tasks:
            self._footer_hint.configure(
                text="Ajoute au moins une tâche ci-dessus avant de lancer l'IA.",
                text_color=theme.COLOR_COMMUTE,
            )
            return

        self._footer_hint.configure(text_color=theme.TEXT_MUTED)
        self._on_generate(list(self._tasks))

    def _handle_push_click(self) -> None:
        if not self._google_connected:
            self._on_open_settings()
            return
        selected = [p for p in self._proposals if p.selected]
        if selected:
            self._on_push_to_google(selected)

    # ------------------------------------------------------------------
    # API publique appelée par `SmartPlannerApp`
    # ------------------------------------------------------------------

    def set_context_info(self, *, free_slot_count: int, google_connected: bool) -> None:
        self._google_connected = google_connected
        label = f"{free_slot_count} créneau libre" if free_slot_count <= 1 else f"{free_slot_count} créneaux libres"
        self._free_slots_badge.configure(text=f"  {label} (7j)  ")
        self._update_push_button()

    def set_loading(self, loading: bool, message: str = "") -> None:
        self._is_busy = loading
        if loading:
            self._generate_btn.configure(state="disabled", text=message or "Réflexion IA en cours…")
            self._add_btn.configure(state="disabled")
            self._loading_bar.grid()
            self._loading_bar.start()
        else:
            self._loading_bar.stop()
            self._loading_bar.grid_remove()
            self._generate_btn.configure(state="normal", text="Générer mon planning avec l'IA")
            self._add_btn.configure(state="normal")
        self._update_push_button()

    def display_scheduling_result(self, result: SchedulingResult) -> None:
        self._proposals = list(result.proposed_events)
        self._unscheduled = list(result.unscheduled_tasks)
        self._party_notes = list(result.party_context_notes)
        self._assistant_summary = result.assistant_summary
        self._render_tasks_list()
        self._render_proposals_list()

    def mark_push_completed(self, pushed_count: int) -> None:
        """Nettoie les créneaux validés après leur ajout réussi dans Google Calendar."""
        self._proposals = [p for p in self._proposals if not p.selected]
        self._assistant_summary = (
            f"{pushed_count} créneau(x) ajouté(s) avec succès à ton Google Agenda !"
        )
        self._render_proposals_list()

    def get_current_proposals(self) -> Sequence[ValidatedProposedEvent]:
        return list(self._proposals)
