"""Fenêtre principale `SmartPlannerApp` (CustomTkinter — Midnight Slate).

Orchestre :
- la barre latérale compacte et la commutation instantanée entre les 3 vues
  (Tâches & IA, Planning 7 jours, Réglages),
- tous les appels réseau (`GoogleCalendarService`, `ICSService`, `GeminiSchedulerService`,
  `SmartScheduler`) dans des threads d'arrière-plan (`threading.Thread`) avec
  retour thread-safe via `.after(0, ...)`,
- les notifications toast discrètes en bas à droite.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import customtkinter as ctk

from src.config_manager import ConfigManager
from src.core.scheduler import (
    SchedulingResult,
    SmartScheduler,
    build_constraint_blocks,
    compute_free_slots,
    generate_schedule_proposal,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    GoogleCalendarInfo,
    TaskInput,
    ValidatedProposedEvent,
)
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui import theme
from src.ui.components.sidebar import Sidebar
from src.ui.views.planning_view import PlanningView
from src.ui.views.settings_view import SettingsView
from src.ui.views.tasks_view import TasksView

logger = logging.getLogger("smartplanner.ui")


class SmartPlannerApp(ctk.CTk):
    """Application desktop Windows principale SmartPlanner."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        config_manager: ConfigManager | None = None,
        ics_service: ICSService | None = None,
        google_service: GoogleCalendarService | None = None,
        gemini_service: GeminiSchedulerService | None = None,
        auto_sync: bool = True,
    ) -> None:
        theme.apply_midnight_slate_theme()
        super().__init__(fg_color=theme.BG_APP)

        self.title("SmartPlanner — Assistant Planning UPHF")
        self.geometry("1240x780")
        self.minsize(1020, 660)

        icon_path = theme.get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                logger.debug("Impossible d'appliquer icon.ico (%s).", icon_path)

        self._data_dir = data_dir
        self._config_manager = config_manager or ConfigManager(data_dir=data_dir)
        self._config: AppConfig = self._config_manager.load()

        self._ics_service = ics_service or ICSService(
            data_dir=data_dir,
            timezone=self._config.timezone,
            known_campuses=self._config.known_campuses,
        )
        self._google_service = google_service or GoogleCalendarService(
            data_dir=data_dir,
            timezone=self._config.timezone,
            known_campuses=self._config.known_campuses,
        )
        self._custom_gemini_service = gemini_service

        # État partagé en mémoire
        self._events: list[CalendarEvent] = []
        self._constraints: list[CalendarEvent] = []
        self._proposals: list[ValidatedProposedEvent] = []
        self._google_connected: bool = False
        self._google_email: str | None = None
        self._google_calendars: list[GoogleCalendarInfo] = []
        self._toast_after_id: str | None = None
        self._resize_after_id: str | None = None
        self._last_size: tuple[int, int] = (0, 0)
        self._current_view_key: str | None = None
        self._closing: bool = False

        # Fond Tk natif uniforme pour supprimer tout flash blanc/gris au changement d'onglet
        try:
            self.tk.call(self._w, "configure", "-bg", theme.BG_APP)
        except Exception:
            pass

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Configure>", self._on_window_configure)

        self._build_layout()
        self._update_ics_cache_label()
        self.navigate("tasks")

        if auto_sync:
            self.after(150, self.refresh_agenda_async)

    # ------------------------------------------------------------------
    # Construction du layout global
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=0)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = Sidebar(
            self,
            on_navigate=self.navigate,
            on_refresh=self.refresh_agenda_async,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")

        # Ligne de séparation fine 1px entre sidebar et contenu
        ctk.CTkFrame(self, width=1, fg_color=theme.BORDER, corner_radius=0).grid(
            row=0, column=1, sticky="ns"
        )

        self._content_container = ctk.CTkFrame(self, fg_color=theme.BG_APP, corner_radius=0)
        self._content_container.grid(row=0, column=2, sticky="nsew")
        self._content_container.grid_columnconfigure(0, weight=1)
        self._content_container.grid_rowconfigure(0, weight=1)

        self.tasks_view = TasksView(
            self._content_container,
            on_generate=self.generate_plan_async,
            on_push_to_google=self.push_proposals_async,
            on_open_settings=lambda: self.navigate("settings"),
        )
        self.planning_view = PlanningView(
            self._content_container,
            on_open_settings=lambda: self.navigate("settings"),
        )
        self.settings_view = SettingsView(
            self._content_container,
            config=self._config,
            has_embedded_api_key=self._config_manager.has_embedded_default_api_key(),
            on_save_config=self._handle_save_config,
            on_connect_google=self.connect_google_async,
            on_disconnect_google=self.disconnect_google,
            on_refresh_calendars=self.refresh_calendars_async,
            on_import_local_ics=self.import_local_ics_async,
            on_restore_default_api_key=self._handle_restore_default_api_key,
        )

        self._views: dict[str, ctk.CTkFrame] = {
            "tasks": self.tasks_view,
            "planning": self.planning_view,
            "settings": self.settings_view,
        }
        for view in self._views.values():
            view.grid(row=0, column=0, sticky="nsew")

        # Toast flottant non-bloquant
        self._toast_frame = ctk.CTkFrame(
            self,
            fg_color=theme.BG_CARD_ELEVATED,
            border_color=theme.ACCENT,
            border_width=1,
            corner_radius=theme.RADIUS_CONTROL,
        )
        self._toast_label = ctk.CTkLabel(
            self._toast_frame,
            text="",
            font=theme.font_body_bold(),
            text_color=theme.TEXT_PRIMARY,
            padx=16,
            pady=10,
        )
        self._toast_label.pack()

    def navigate(self, key: str) -> None:
        """Affiche instantanément la vue pré-instanciée (`tasks`, `planning` ou `settings`)."""
        if key not in self._views or key == self._current_view_key:
            return
        self._current_view_key = key
        self.sidebar.set_active(key)
        self._views[key].tkraise()
        # Garder le toast au premier plan s'il est visible
        if self._toast_frame.winfo_ismapped():
            self._toast_frame.lift()

    def _on_window_configure(self, event: Any) -> None:
        """Debounce de 80 ms sur le redimensionnement pour éviter le lag de redessin."""
        if self._closing or event.widget is not self:
            return
        new_size = (int(event.width), int(event.height))
        if new_size == self._last_size:
            return
        self._last_size = new_size
        if self._resize_after_id is not None:
            try:
                self.after_cancel(self._resize_after_id)
            except Exception:
                pass
        self._resize_after_id = self.after(80, lambda sz=new_size: self._apply_debounced_resize(*sz))

    def _apply_debounced_resize(self, width: int, height: int) -> None:
        self._resize_after_id = None
        if self._closing:
            return
        content_width = max(480, width - theme.SIDEBAR_WIDTH - 2)
        if hasattr(self.planning_view, "on_container_resize"):
            self.planning_view.on_container_resize(content_width)
        if hasattr(self.tasks_view, "on_container_resize"):
            self.tasks_view.on_container_resize(content_width)

    # ------------------------------------------------------------------
    # Utilitaires Threading & Toast thread-safe
    # ------------------------------------------------------------------

    def _safe_after(self, callback: Callable[[], None]) -> None:
        if self._closing:
            return
        try:
            if self.winfo_exists():
                self.after(0, callback)
        except Exception:
            pass

    def _run_in_background(
        self,
        work_fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        def _worker() -> None:
            try:
                result = work_fn()
            except Exception as exc:
                logger.exception("Erreur dans un thread de fond SmartPlanner")
                self._safe_after(lambda e=exc: on_error(e))
            else:
                self._safe_after(lambda r=result: on_success(r))

        threading.Thread(target=_worker, daemon=True).start()

    def show_toast(self, message: str, kind: str = "accent", duration_ms: int = 4500) -> None:
        """Affiche une notification discrète en bas à droite de la fenêtre."""
        if self._closing:
            return
        style = theme.BADGE_STYLES.get(kind, theme.BADGE_STYLES["accent"])
        self._toast_frame.configure(fg_color=style.bg, border_color=style.accent)
        self._toast_label.configure(text=message, text_color=style.text)
        self._toast_frame.place(relx=0.98, rely=0.96, anchor="se")
        self._toast_frame.lift()

        if self._toast_after_id is not None:
            try:
                self.after_cancel(self._toast_after_id)
            except Exception:
                pass
        self._toast_after_id = self.after(duration_ms, self._hide_toast)

    def _hide_toast(self) -> None:
        self._toast_after_id = None
        try:
            self._toast_frame.place_forget()
        except Exception:
            pass

    def _on_close(self) -> None:
        self._closing = True
        self.destroy()

    # ------------------------------------------------------------------
    # Construction dynamique des services & rafraîchissement des vues
    # ------------------------------------------------------------------

    def _build_gemini_service(self) -> GeminiSchedulerService:
        if self._custom_gemini_service is not None:
            return self._custom_gemini_service
        return GeminiSchedulerService(
            api_key=self._config_manager.get_effective_gemini_api_key(self._config),
            model=self._config.gemini_model,
        )

    def _build_scheduler(self) -> SmartScheduler:
        return SmartScheduler(
            config=self._config,
            ics_service=self._ics_service,
            google_service=self._google_service,
            gemini_service=self._build_gemini_service(),
        )

    def _recompute_and_refresh_views(self) -> None:
        tz = self._config.get_zoneinfo()
        now = datetime.now(tz)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        horizon_end = day_start + timedelta(days=self._config.scheduling.horizon_days)

        self._constraints = build_constraint_blocks(
            events=self._events,
            window_start=day_start,
            window_end=horizon_end,
            config=self._config,
        )
        free_slots = compute_free_slots(
            events=self._events,
            constraint_blocks=self._constraints,
            window_start=now,
            window_end=now + timedelta(days=self._config.scheduling.horizon_days),
            tz=tz,
            min_slot_minutes=self._config.scheduling.min_free_slot_minutes,
            round_start=True,
        )

        course_count = sum(1 for e in self._events if e.is_course and e.end > now)
        personal_count = sum(1 for e in self._events if e.is_personal_google and e.end > now)

        self.sidebar.update_status(
            google_connected=self._google_connected,
            google_email=self._google_email,
            course_count=course_count,
            personal_count=personal_count,
        )
        self.tasks_view.set_context_info(
            free_slot_count=len(free_slots),
            google_connected=self._google_connected,
        )
        self.planning_view.update_data(
            events=self._events,
            constraint_blocks=self._constraints,
            proposals=self._proposals,
            now=now,
            google_connected=self._google_connected,
        )

    def _update_ics_cache_label(self) -> None:
        if self._ics_service.cache_path.is_file():
            self.settings_view.set_ics_cache_status(
                f"Copie locale active : {self._ics_service.cache_path.name} (disponible hors-ligne)"
            )
        else:
            self.settings_view.set_ics_cache_status(
                "Aucun fichier .ics importé pour le moment."
            )

    # ------------------------------------------------------------------
    # Workflows asynchrones (Threads d'arrière-plan)
    # ------------------------------------------------------------------

    def refresh_agenda_async(self) -> None:
        """Synchronise Google Calendar + EDT `.ics` en arrière-plan sans bloquer l'UI."""
        self.sidebar.set_syncing(True)

        def _work() -> dict[str, Any]:
            connected = self._google_service.is_authenticated()
            email: str | None = None
            calendars: list[GoogleCalendarInfo] = []
            if connected:
                try:
                    calendars = self._google_service.list_calendars()
                    for cal in calendars:
                        if cal.primary:
                            email = cal.id
                            break
                except Exception as exc:
                    logger.warning("Lecture liste calendriers Google impossible : %s", exc)

            scheduler = self._build_scheduler()
            events, warnings = scheduler.collect_week_events()
            return {
                "connected": connected,
                "email": email,
                "calendars": calendars,
                "events": events,
                "warnings": warnings,
            }

        def _on_ok(payload: dict[str, Any]) -> None:
            self.sidebar.set_syncing(False)
            self._google_connected = payload["connected"]
            self._google_email = payload["email"]
            self._google_calendars = payload["calendars"]
            self._events = payload["events"]
            self.settings_view.set_google_status(
                connected=self._google_connected,
                email=self._google_email,
                calendars=self._google_calendars,
            )
            self._recompute_and_refresh_views()
            self._update_ics_cache_label()

            if payload["warnings"]:
                self.show_toast(payload["warnings"][0], kind="commute")

        def _on_err(exc: Exception) -> None:
            self.sidebar.set_syncing(False)
            self.show_toast(f"Erreur de synchronisation : {exc}", kind="danger")

        self._run_in_background(_work, on_success=_on_ok, on_error=_on_err)

    def generate_plan_async(self, tasks: list[TaskInput]) -> None:
        """Appelle Gemini (`gemini-4-hydrogen`) + guardrails en arrière-plan."""
        self.tasks_view.set_loading(True, "Planification IA en cours…")

        def _work() -> SchedulingResult:
            gemini = self._build_gemini_service()
            return generate_schedule_proposal(
                tasks=tasks,
                events=self._events,
                config=self._config,
                gemini_service=gemini,
            )

        def _on_ok(result: SchedulingResult) -> None:
            self.tasks_view.set_loading(False)
            self._proposals = list(result.proposed_events)
            self.tasks_view.display_scheduling_result(result)
            self._recompute_and_refresh_views()
            if result.proposed_events:
                self.show_toast(
                    f"{len(result.proposed_events)} créneau(x) proposé(s) — vérifie puis valide !",
                    kind="ai",
                )
            elif result.unscheduled_tasks:
                self.show_toast(
                    "Aucune tâche n'a pu être placée sur les créneaux disponibles.",
                    kind="commute",
                )

        def _on_err(exc: Exception) -> None:
            self.tasks_view.set_loading(False)
            self.show_toast(str(exc), kind="danger", duration_ms=6000)

        self._run_in_background(_work, on_success=_on_ok, on_error=_on_err)

    def push_proposals_async(self, selected_proposals: list[ValidatedProposedEvent]) -> None:
        """Pousse uniquement les créneaux cochés sur Google Calendar en arrière-plan."""
        self.tasks_view.set_loading(True, "Ajout à Google Agenda…")

        def _work() -> int:
            created = self._google_service.create_events_batch(
                selected_proposals,
                calendar_id=self._config.google_target_calendar_id,
                only_selected=True,
            )
            return len(created)

        def _on_ok(count: int) -> None:
            self.tasks_view.set_loading(False)
            self.tasks_view.mark_push_completed(count)
            self._proposals = list(self.tasks_view.get_current_proposals())
            self.show_toast(f"{count} créneau(x) ajouté(s) à ton Google Agenda !", kind="ai")
            self.refresh_agenda_async()

        def _on_err(exc: Exception) -> None:
            self.tasks_view.set_loading(False)
            self.show_toast(f"Erreur Google Calendar : {exc}", kind="danger", duration_ms=6000)

        self._run_in_background(_work, on_success=_on_ok, on_error=_on_err)

    def connect_google_async(self) -> None:
        """Déclenche le flux OAuth 2.0 Desktop App dans un thread séparé."""
        self.show_toast("Ouverture du navigateur pour la connexion Google…", kind="accent")

        def _work() -> bool:
            self._google_service.authenticate(open_browser=True)
            return True

        def _on_ok(_: bool) -> None:
            self.show_toast("Compte Google Calendar connecté !", kind="ai")
            self.refresh_agenda_async()

        def _on_err(exc: Exception) -> None:
            self.show_toast(str(exc), kind="danger", duration_ms=6500)

        self._run_in_background(_work, on_success=_on_ok, on_error=_on_err)

    def disconnect_google(self) -> None:
        self._google_service.disconnect()
        self._google_connected = False
        self._google_email = None
        self._google_calendars = []
        self.settings_view.set_google_status(connected=False, email=None, calendars=[])
        self.show_toast("Compte Google Calendar déconnecté.", kind="commute")
        self.refresh_agenda_async()

    def refresh_calendars_async(self) -> None:
        if not self._google_service.is_authenticated():
            self.show_toast("Connecte d'abord ton compte Google Calendar.", kind="commute")
            return

        def _work() -> tuple[str | None, list[GoogleCalendarInfo]]:
            cals = self._google_service.list_calendars()
            email = next((c.id for c in cals if c.primary), None)
            return email, cals

        def _on_ok(res: tuple[str | None, list[GoogleCalendarInfo]]) -> None:
            email, cals = res
            self._google_email = email
            self._google_calendars = cals
            self.settings_view.set_google_status(connected=True, email=email, calendars=cals)
            self.show_toast(f"{len(cals)} agenda(s) Google chargé(s).", kind="ai")

        def _on_err(exc: Exception) -> None:
            self.show_toast(f"Erreur lors du chargement des agendas : {exc}", kind="danger")

        self._run_in_background(_work, on_success=_on_ok, on_error=_on_err)

    def import_local_ics_async(self, file_path: str) -> None:
        """Importe un fichier `.ics` UPHF local dans le cache et rafraîchit immédiatement l'UI."""
        self.sidebar.set_syncing(True)

        def _work() -> int:
            tz = self._config.get_zoneinfo()
            now = datetime.now(tz)
            res = self._ics_service.import_local_ics_file(
                file_path,
                start=now - timedelta(hours=12),
                end=now + timedelta(days=self._config.scheduling.horizon_days),
            )
            return len(res.events)

        def _on_ok(count: int) -> None:
            self._update_ics_cache_label()
            self.show_toast(
                f"Emploi du temps importé ({count} séance(s) sur les 7 prochains jours) !",
                kind="course",
            )
            self.refresh_agenda_async()

        def _on_err(exc: Exception) -> None:
            self.sidebar.set_syncing(False)
            self.show_toast(f"Import .ics échoué : {exc}", kind="danger", duration_ms=6000)

        self._run_in_background(_work, on_success=_on_ok, on_error=_on_err)

    def _handle_save_config(self, updated: AppConfig, api_key_touched: bool) -> None:
        saved = self._config_manager.save(updated)
        if api_key_touched:
            saved = self._config_manager.set_gemini_api_key(updated.gemini_api_key)
        self._config = saved
        self.settings_view.load_from_config(saved)
        self.show_toast("Préférences enregistrées dans %LOCALAPPDATA%\\SmartPlanner\\config.json", kind="ai")
        self.refresh_agenda_async()

    def _handle_restore_default_api_key(self) -> str:
        restored = self._config_manager.restore_default_gemini_api_key()
        self._config = restored
        return restored.gemini_api_key
