"""Pont Python <-> JavaScript (`SmartPlannerBridge`) exposé via `pywebview`.

Toutes les méthodes publiques :
- sont exécutées dans des threads de travail par `pywebview` (zéro freeze WebView2),
- renvoient systématiquement un dictionnaire JSON sérialisable :
  `{"ok": True, "data": ...}` ou `{"ok": False, "error": "..."}`.

Toutes les dépendances internes et attributs privés sont préfixés par `_` afin
que `pywebview` n'expose jamais d'objets Python internes au contexte JavaScript.
"""

from __future__ import annotations

import json
import logging
import threading
import webbrowser
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Sequence

import webview

from src import __version__
from src.config_manager import ConfigManager
from src.updater import UpdateError, UpdaterManager
from src.core.fr_parser import parse_french_datetime
from src.core.scheduler import (
    SchedulingResult,
    SmartScheduler,
    add_impromptu_event_and_reschedule,
    advance_proposed_event,
    build_constraint_blocks,
    build_dynamic_rule_events,
    build_routine_events,
    compute_free_gaps,
    compute_free_gaps_for_day,
    compute_ics_dismissal_key,
    compute_ics_series_key,
    extract_party_context_notes,
    filter_dismissed_ics_events,
    format_french_day_label,
    format_french_week_label,
    generate_schedule_proposal,
    get_calendar_week_bounds,
    is_train_event,
    match_ics_dismissal_key,
    postpone_proposed_event,
    schedule_task_immediately,
)
from src.models import (
    AppConfig,
    AppointmentRequest,
    CalendarEvent,
    ConstraintKind,
    EventSource,
    ExternalAppointmentSlot,
    GoogleCalendarInfo,
    GroceryItemInput,
    IdeaNote,
    LocalConfirmedEvent,
    MealPlanEntry,
    MobileInboxItem,
    PlaceLocation,
    RecurringGroceryItem,
    RoutineHabit,
    STORE_PRESETS,
    THEME_PRESETS,
    TaskInput,
    TaskItem,
    ValidatedProposedEvent,
)
from src.services.appointment_service import AppointmentService
from src.services.booking_automation import (
    BookingAutomationService,
    detect_proactive_appointment_proposals,
)
from src.services.drive_automation import (
    DriveAutomationService,
    collect_drive_cart_items,
    prepare_recurring_cart_reminder,
)
from src.services.location_transport_service import (
    LocationTransportError,
    detect_campus_pack_for_location,
    discover_transport_providers,
    fetch_nearby_stops_overpass,
    is_campus_pack_active,
    list_available_campus_packs,
    normalize_travel_mode,
    resolve_local_transport,
    search_addresses_ban,
    search_places,
    travel_minutes,
)
from src.services.gemini_service import (
    GeminiSchedulerService,
    _norm_grocery_key,
    add_quantities,
    classify_mobile_capture_local,
    merge_grocery_items,
)
from src.paths import (
    discover_profiles,
    get_app_data_dir,
    get_default_ai_proxy_url,
    get_default_tasks_api_token,
    get_last_profile_id,
    get_root_data_dir,
    normalize_profile_id,
    release_logging_handlers_for_dir,
    set_last_profile_id,
)
from src.profiles import (
    ProfileDeletionError,
    cleanup_orphaned_profile_dirs,
    create_profile_on_disk,
    delete_profile_on_disk,
    get_available_profiles,
    get_profile_dir,
    get_profile_ui_metadata,
    rename_profile_on_disk,
)
from src.services.google_calendar import (
    GoogleCalendarService,
    ICS_SYNC_CALENDAR_DESCRIPTION,
    ICS_SYNC_CALENDAR_NAME,
    VOICE_INBOX_CALENDAR_NAME,
)
from src.services.google_tasks_sync import GoogleTasksSync
from src.services.ics_service import ICSService
from src.services.ollama_service import OllamaClient, RECOMMENDED_OLLAMA_MODELS
from src.services.tasks_api_client import TasksApiClient, merge_remote_tasks
from src.services.transvilles_service import TransvillesT1Service

logger = logging.getLogger("smartplanner.bridge")

_SHORT_WEEKDAYS = ("Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim")


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _err(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


def _format_duration_fr(minutes: int) -> str:
    hours, rem = divmod(max(0, int(minutes)), 60)
    if hours and rem:
        return f"{hours}h{rem:02d}"
    if hours:
        return f"{hours}h"
    return f"{rem} min"


def _compact_title(title: str, prefix: str) -> str:
    clean = title.strip()
    if clean.isupper() and len(clean) > 4:
        clean = clean.title()
    return f"{prefix} • {clean}" if prefix else clean


def _classify_event(ev: CalendarEvent) -> tuple[str, str, bool]:
    """Retourne `(category, prefix, is_extra_constraint)`."""
    if ev.source == EventSource.AI_PROPOSAL:
        return "ai", "IA", False
    if ev.source == EventSource.DYNAMIC_RULE:
        return "dynamic", "Récurrent", False
    if ev.source == EventSource.ROUTINE:
        return "routine", "Routine", False
    if ev.is_holiday:
        return "holiday", "Pause", False
    if ev.is_course:
        ctype = (
            ev.course_type.value
            if (ev.course_type and ev.course_type.value != "OTHER")
            else ""
        )
        return "course", ctype, False
    if ev.source == EventSource.GOOGLE_PERSONAL:
        if is_train_event(ev):
            return "train", "Train", False
        desc_low = (ev.description or "").lower()
        title_low = ev.title.lower()
        if title_low.startswith("courses") or "tournée courses smartplanner" in desc_low:
            return "courses", "Courses", False
        return "personal", "", False
    if ev.source == EventSource.CONSTRAINT:
        if ev.constraint_kind == ConstraintKind.COMMUTE:
            return "commute", "", False
        if ev.constraint_kind == ConstraintKind.PARTY_BUFFER:
            return "party", "", False
        if ev.constraint_kind in (ConstraintKind.LUNCH, ConstraintKind.DINNER):
            return "meal", "", True
        return "sleep", "", True
    return "accent", "", False


def _serialize_proposal(prop: ValidatedProposedEvent) -> dict[str, Any]:
    return {
        "id": prop.id,
        "title": prop.title,
        "description": prop.description,
        "start_iso": prop.start.isoformat(),
        "end_iso": prop.end.isoformat(),
        "day_label": format_french_day_label(prop.start),
        "time_range": f"{prop.start.strftime('%H:%M')} – {prop.end.strftime('%H:%M')}",
        "duration_minutes": prop.duration_minutes,
        "duration_label": _format_duration_fr(prop.duration_minutes),
        "slot_id": prop.slot_id,
        "original_task": prop.original_task,
        "rationale": prop.rationale,
        "category": prop.category,
        "selected": prop.selected,
        "warning": prop.warning,
    }


class SmartPlannerBridge:
    """API Python exposée à l'interface WebView2 (`window.pywebview.api`)."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        profile: str | None = None,
        prompt_profile_on_launch: bool = False,
        config_manager: ConfigManager | None = None,
        ics_service: ICSService | None = None,
        google_service: GoogleCalendarService | None = None,
        gemini_service: GeminiSchedulerService | None = None,
        transvilles_service: TransvillesT1Service | None = None,
        appointment_service: AppointmentService | None = None,
        booking_automation: BookingAutomationService | None = None,
        drive_automation: DriveAutomationService | None = None,
        tasks_sync: GoogleTasksSync | None = None,
        tasks_api_client: TasksApiClient | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._window: Any | None = None
        self._custom_tasks_api_client = tasks_api_client
        self._tasks_api_status: dict[str, Any] = {
            "available": False,
            "auth_ok": False,
            "base_url": "",
            "tasks_count": 0,
            "error": "",
        }
        self._explicit_data_dir = Path(data_dir) if data_dir is not None else None
        self._root_data_dir = get_root_data_dir(self._explicit_data_dir, create=True)
        self._prompt_profile_on_launch = bool(prompt_profile_on_launch)
        self._has_active_profile = True

        if profile is not None:
            self._profile = normalize_profile_id(profile)
            if self._explicit_data_dir is not None:
                if (
                    config_manager is None
                    and self._profile != "default"
                    and self._explicit_data_dir.parent.name != "profiles"
                ):
                    effective_data_dir: Path | None = self._explicit_data_dir / "profiles" / self._profile
                    effective_data_dir.mkdir(parents=True, exist_ok=True)
                else:
                    effective_data_dir = self._explicit_data_dir
            else:
                effective_data_dir = get_app_data_dir(profile=self._profile)
            create_if_missing = True
        elif config_manager is not None:
            self._profile = config_manager.profile_id
            effective_data_dir = self._explicit_data_dir
            create_if_missing = True
        else:
            discovered = discover_profiles(root_dir=self._root_data_dir)
            if discovered:
                discovered_ids = {str(p["id"]) for p in discovered}
                last_id = get_last_profile_id(root_dir=self._root_data_dir)
                chosen_id = last_id if (last_id and last_id in discovered_ids) else str(discovered[0]["id"])
                self._profile = chosen_id
                effective_data_dir = get_profile_dir(chosen_id, root_dir=self._root_data_dir)
                effective_data_dir.mkdir(parents=True, exist_ok=True)
                create_if_missing = True
            else:
                self._profile = "default"
                self._has_active_profile = False
                effective_data_dir = self._explicit_data_dir if self._explicit_data_dir is not None else self._root_data_dir
                create_if_missing = False

        self._data_dir = effective_data_dir
        self._config_manager = config_manager or ConfigManager(data_dir=effective_data_dir, profile=self._profile)
        self._config: AppConfig = self._config_manager.load(create_if_missing=create_if_missing)

        self._ics_service = ics_service or ICSService(
            data_dir=effective_data_dir,
            timezone=self._config.timezone,
            known_campuses=self._config.known_campuses,
        )
        self._google_service = google_service or GoogleCalendarService(
            data_dir=effective_data_dir,
            timezone=self._config.timezone,
            known_campuses=self._config.known_campuses,
        )
        self._transvilles_service = transvilles_service or TransvillesT1Service(
            data_dir=effective_data_dir,
            timezone=self._config.timezone,
        )
        self._appointment_service = appointment_service or AppointmentService(
            data_dir=effective_data_dir,
            timezone=self._config.timezone,
        )
        self._booking_automation = booking_automation or BookingAutomationService(
            data_dir=effective_data_dir,
            timezone=self._config.timezone,
        )
        self._drive_automation = drive_automation or DriveAutomationService(
            data_dir=effective_data_dir,
        )
        self._tasks_sync = tasks_sync
        self._custom_gemini_service = gemini_service

        self._events: list[CalendarEvent] = []
        self._raw_events: list[CalendarEvent] = []
        self._dynamic_events: list[CalendarEvent] = []
        self._constraints: list[CalendarEvent] = []
        self._proposals: list[ValidatedProposedEvent] = []
        self._google_connected: bool = False
        self._google_email: str | None = None
        self._google_calendars: list[GoogleCalendarInfo] = []
        self._voice_inbox_calendar_id: str | None = None
        self._voice_inbox_tasks: list[dict[str, str]] = []
        self._proposal_inbox_event_ids: dict[str, set[str]] = {}
        self._has_synced_once: bool = False
        self._week_offset: int = 0
        self._last_auto_imported_ics: dict[str, Any] | None = None
        self._cancel_generation_event = threading.Event()
        self._generation_seq: int = 0
        self._updater = UpdaterManager(current_version=__version__)

    def _check_auto_import_ics(self) -> dict[str, Any] | None:
        """Détecte et importe automatiquement tout nouveau `.ics` déposé dans le dossier `EDT/`."""
        try:
            imported = self._ics_service.auto_import_latest_downloaded_ics()
            self._last_auto_imported_ics = imported
            return imported
        except Exception as exc:
            logger.warning("Auto-import .ics depuis EDT/ ignoré (%s).", exc)
            self._last_auto_imported_ics = None
            return None

    def _attach_window(self, window: Any) -> None:
        """Associe la fenêtre `pywebview` pour les dialogues natifs (ex: `create_file_dialog`)."""
        self._window = window

    # ------------------------------------------------------------------
    # Helpers internes (préfixés `_` pour ne pas être exposés à JS)
    # ------------------------------------------------------------------

    def _build_ollama_client(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> OllamaClient:
        ollama_cfg = self._config.ollama
        return OllamaClient(
            base_url=base_url if base_url is not None else ollama_cfg.base_url,
            model=model if model is not None else ollama_cfg.model,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else ollama_cfg.timeout_seconds,
        )

    def _build_tasks_api_client(
        self,
        *,
        base_url: str | None = None,
        api_token: str | None = None,
    ) -> TasksApiClient:
        if self._custom_tasks_api_client is not None and base_url is None and api_token is None:
            return self._custom_tasks_api_client
        effective_token = (
            api_token
            if api_token is not None
            else (self._config.tasks_api_token or get_default_tasks_api_token())
        )
        return TasksApiClient(
            base_url=base_url if base_url is not None else self._config.tasks_api_url,
            api_token=effective_token,
        )

    def _should_auto_sync_tasks_api(self) -> bool:
        if self._custom_tasks_api_client is not None:
            return True
        if not (self._config.tasks_api_url or "").strip():
            return False
        # Évite les appels réseau parasites dans les tests unitaires isolés (tmp_path sans token)
        if self._explicit_data_dir is not None and not (self._config.tasks_api_token or "").strip():
            return False
        return True

    def _sync_tasks_from_api_internal(self) -> dict[str, Any]:
        """Fusionne les tâches distantes dans `self._config.todo_tasks` avec repli silencieux."""
        if not self._should_auto_sync_tasks_api():
            return self._tasks_api_status
        client = self._build_tasks_api_client()
        remote = client.list_tasks()
        if remote is None:
            self._tasks_api_status = {
                "available": False,
                "auth_ok": False,
                "base_url": client.base_url,
                "tasks_count": len(self._config.todo_tasks),
                "error": "API hors ligne ou token invalide (cache local actif).",
            }
            return self._tasks_api_status

        local_before = list(self._config.todo_tasks)
        merged = merge_remote_tasks(local_before, remote)
        catchup = client.push_local_catchup(local_before, remote)
        prev_dump = [t.model_dump(mode="json") for t in self._config.todo_tasks]
        next_dump = [t.model_dump(mode="json") for t in merged]
        if prev_dump != next_dump:
            updated_cfg = self._config.model_copy(update={"todo_tasks": merged})
            self._config = self._config_manager.save(updated_cfg)

        self._tasks_api_status = {
            "available": True,
            "auth_ok": True,
            "base_url": client.base_url,
            "tasks_count": len(remote) + catchup.get("created", 0),
            "error": "",
        }
        return self._tasks_api_status

    def _push_tasks_diff_to_api(self, previous: list[TaskInput], current: list[TaskInput]) -> dict[str, Any]:
        """Pousse le diff local vers l'API sans jamais bloquer ni lever d'erreur."""
        if not self._should_auto_sync_tasks_api():
            return {"synced": False, "created": 0, "updated": 0, "deleted": 0, "errors": 0}
        client = self._build_tasks_api_client()
        res = client.sync_diff(previous, current)
        if res.get("synced"):
            self._tasks_api_status = {
                "available": True,
                "auth_ok": True,
                "base_url": client.base_url,
                "tasks_count": len(current),
                "error": "",
            }
        elif res.get("errors", 0) > 0:
            self._tasks_api_status = {
                "available": False,
                "auth_ok": False,
                "base_url": client.base_url,
                "tasks_count": len(current),
                "error": "API hors ligne : tâches enregistrées localement.",
            }
        return res

    def _build_gemini_service(self) -> GeminiSchedulerService:
        if self._custom_gemini_service is not None:
            return self._custom_gemini_service
        return GeminiSchedulerService(
            api_key=self._config_manager.get_effective_gemini_api_key(self._config),
            model=self._config.gemini_model,
            ai_provider=self._config.ai_provider,
            ollama_client=self._build_ollama_client(),
            ai_proxy_url=self._config.ai_proxy_url or get_default_ai_proxy_url(),
        )

    def _build_scheduler(self) -> SmartScheduler:
        return SmartScheduler(
            config=self._config,
            ics_service=self._ics_service,
            google_service=self._google_service,
            gemini_service=self._build_gemini_service(),
            transvilles_service=self._transvilles_service,
        )

    def _refresh_google_meta(self) -> None:
        connected = self._google_service.is_authenticated()
        email: str | None = None
        calendars: list[GoogleCalendarInfo] = []
        inbox_cal_id: str | None = None
        if connected:
            try:
                calendars = self._google_service.list_calendars()
                email = next((c.id for c in calendars if c.primary), calendars[0].id if calendars else None)
                inbox_target = VOICE_INBOX_CALENDAR_NAME.strip().lower()
                inbox_cal = next(
                    (c for c in calendars if c.summary.strip().lower() == inbox_target),
                    None,
                )
                inbox_cal_id = inbox_cal.id if inbox_cal is not None else None
            except Exception as exc:
                logger.warning("Impossible de charger la liste des calendriers Google : %s", exc)
        self._google_connected = connected
        self._google_email = email
        self._google_calendars = calendars
        self._voice_inbox_calendar_id = inbox_cal_id
        if not connected or not inbox_cal_id:
            self._voice_inbox_tasks = []

    def _build_agenda_payload(
        self,
        *,
        now: datetime | None = None,
        warnings: Sequence[str] = (),
        week_offset: int | None = None,
    ) -> dict[str, Any]:
        tz = self._config.get_zoneinfo()
        current_now = (
            now.astimezone(tz)
            if (now is not None and now.tzinfo is not None)
            else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
        )
        offset_weeks = self._week_offset if week_offset is None else int(week_offset)
        horizon_days = self._config.scheduling.horizon_days
        day_start = current_now.replace(hour=0, minute=0, second=0, microsecond=0)
        horizon_end = day_start + timedelta(days=horizon_days)

        week_start, week_end = get_calendar_week_bounds(current_now, week_offset=offset_weeks, tz=tz)
        horizon_window_end = current_now + timedelta(days=horizon_days)
        calc_start = min(week_start, day_start)
        calc_end = max(week_end, horizon_end, horizon_window_end)

        active_events = filter_dismissed_ics_events(self._events, self._config.dismissed_ics_events, tz=tz)
        dynamic_events = build_dynamic_rule_events(
            events=active_events,
            window_start=calc_start,
            window_end=calc_end,
            config=self._config,
        )
        self._dynamic_events = dynamic_events
        effective_events = list(active_events) + dynamic_events

        constraints = build_constraint_blocks(
            events=effective_events,
            window_start=calc_start,
            window_end=calc_end,
            config=self._config,
            transvilles_service=self._transvilles_service,
        )
        self._constraints = constraints

        routine_events = build_routine_events(
            events=effective_events,
            constraint_blocks=constraints,
            window_start=calc_start,
            window_end=calc_end,
            config=self._config,
        )

        # Source de vérité unique pour tous les créneaux libres (Semaine, Aujourd'hui, sélecteur, compteurs)
        gap_window_start = max(week_start, current_now) if offset_weeks == 0 else current_now
        gap_window_end = max(week_end, horizon_window_end)
        all_free_gaps = compute_free_gaps(
            events=active_events,
            config=self._config,
            window_start=gap_window_start,
            window_end=gap_window_end,
            proposals=self._proposals,
            dynamic_events=dynamic_events,
            constraint_blocks=constraints,
            routine_events=routine_events,
            transvilles_service=self._transvilles_service,
            round_start=True,
        )
        free_slots = [
            fs
            for fs in all_free_gaps
            if fs.end.astimezone(tz) > current_now and fs.start.astimezone(tz) < horizon_window_end
        ]
        week_free_slots = [
            fs
            for fs in all_free_gaps
            if fs.end.astimezone(tz) > week_start and fs.start.astimezone(tz) < week_end
        ]
        party_notes = extract_party_context_notes(
            events=effective_events,
            window_start=calc_start,
            window_end=calc_end,
            config=self._config,
        )

        # Rassembler événements + règles dynamiques + routines auto-planifiées + contraintes + aperçus IA
        all_display: list[CalendarEvent] = list(active_events) + dynamic_events + routine_events
        for prop in self._proposals:
            all_display.append(prop.to_calendar_event())
        all_display.extend(constraints)

        today = current_now.date()
        monday_date = week_start.date()
        days_payload: list[dict[str, Any]] = []

        for day_idx in range(7):
            day = monday_date + timedelta(days=day_idx)
            day_dt = week_start + timedelta(days=day_idx)

            day_events = [ev for ev in all_display if ev.start.astimezone(tz).date() == day]
            day_events.sort(key=lambda e: (e.start, e.end, e.title))

            party_blocks = [
                ev
                for ev in day_events
                if ev.source == EventSource.CONSTRAINT
                and ev.constraint_kind == ConstraintKind.PARTY_BUFFER
            ]
            holidays = [ev for ev in day_events if ev.is_holiday]

            party_alert = None
            if party_blocks:
                pb = party_blocks[0]
                party_alert = {
                    "until": pb.end.astimezone(tz).strftime("%Hh%M"),
                    "message": pb.description or f"Matinée protégée jusqu'à {pb.end.astimezone(tz).strftime('%H:%M')}.",
                }

            serialized_items: list[dict[str, Any]] = []
            for ev in day_events:
                if ev.is_holiday:
                    continue
                if ev.source == EventSource.CONSTRAINT and ev.constraint_kind == ConstraintKind.PARTY_BUFFER:
                    continue

                category, prefix, is_extra = _classify_event(ev)
                ev_start = ev.start.astimezone(tz)
                ev_end = ev.end.astimezone(tz)
                time_label = "Journée" if ev.is_all_day else f"{ev_start.strftime('%H:%M')} - {ev_end.strftime('%H:%M')}"

                subtitle = ""
                if ev.location:
                    subtitle = ev.location
                elif ev.campus:
                    subtitle = ev.campus
                elif ev.source == EventSource.CONSTRAINT and ev.description:
                    subtitle = ev.description
                elif ev.source in (EventSource.AI_PROPOSAL, EventSource.DYNAMIC_RULE) and ev.description:
                    subtitle = ev.description

                can_postpone = (
                    not ev.is_all_day
                    and not ev.is_course
                    and ev.source != EventSource.CONSTRAINT
                )
                can_dismiss = (
                    not ev.is_all_day
                    and not is_train_event(ev)
                    and (
                        ev.is_course
                        or ev.source in (EventSource.ICS_TIMETABLE, EventSource.GOOGLE_TIMETABLE)
                    )
                )
                dismiss_key = compute_ics_dismissal_key(ev, tz=tz) if can_dismiss else ""
                series_key = compute_ics_series_key(ev) if can_dismiss else ""
                local_by_id = {loc.id: loc for loc in self._config.local_confirmed_events}
                prop_by_id = {p.id: p for p in self._proposals}
                loc_meta = local_by_id.get(ev.id)
                prop_meta = prop_by_id.get(ev.id)
                linked_task_id = (
                    loc_meta.task_id
                    if loc_meta is not None
                    else (prop_meta.task_id if prop_meta is not None else None)
                )
                serialized_items.append(
                    {
                        "id": ev.id,
                        "title": ev.title,
                        "display_title": _compact_title(ev.title, prefix),
                        "category": category,
                        "badge": prefix,
                        "time_label": time_label,
                        "start_iso": ev_start.isoformat(),
                        "end_iso": ev_end.isoformat(),
                        "duration_minutes": ev.duration_minutes,
                        "location": ev.location or "",
                        "campus": ev.campus or "",
                        "subtitle": subtitle,
                        "is_extra_constraint": is_extra,
                        "can_postpone": can_postpone,
                        "can_dismiss": can_dismiss,
                        "dismiss_key": dismiss_key,
                        "series_key": series_key,
                        "task_id": linked_task_id or "",
                        "is_local_confirmed": loc_meta is not None,
                        "original_due_date": (loc_meta.original_due_date if loc_meta is not None else None) or "",
                        "item_kind": "proposal" if ev.source == EventSource.AI_PROPOSAL else "event",
                        "status": "proposed" if ev.source == EventSource.AI_PROPOSAL else "confirmed",
                    }
                )

            day_dismissed_items: list[dict[str, Any]] = []
            day_dismissed_windows: list[tuple[datetime, datetime, str]] = []
            dismissed_set = {k.strip() for k in self._config.dismissed_ics_events if k and k.strip()}
            hidden_dismissed_set = {
                k.strip() for k in self._config.hidden_dismissed_ics_events if k and k.strip()
            }
            if dismissed_set:
                seen_dismiss_keys: set[str] = set()
                for raw_ev in self._raw_events:
                    if raw_ev.is_holiday or raw_ev.start.astimezone(tz).date() != day:
                        continue
                    rs = raw_ev.start.astimezone(tz)
                    re_dt = raw_ev.end.astimezone(tz)
                    d_key = compute_ics_dismissal_key(raw_ev, tz=tz)
                    matched_key = match_ics_dismissal_key(raw_ev, dismissed_set, tz=tz)
                    if matched_key and d_key not in seen_dismiss_keys:
                        seen_dismiss_keys.add(d_key)
                        if matched_key in hidden_dismissed_set or d_key in hidden_dismissed_set:
                            continue
                        cat_d, pref_d, _ = _classify_event(raw_ev)
                        day_dismissed_windows.append((rs, re_dt, raw_ev.title))
                        day_dismissed_items.append(
                            {
                                "id": raw_ev.id,
                                "title": raw_ev.title,
                                "display_title": _compact_title(raw_ev.title, pref_d),
                                "category": cat_d,
                                "badge": "Annulé",
                                "time_label": "Journée" if raw_ev.is_all_day else f"{rs.strftime('%H:%M')} - {re_dt.strftime('%H:%M')}",
                                "start_iso": rs.isoformat(),
                                "end_iso": re_dt.isoformat(),
                                "location": raw_ev.location or raw_ev.campus or "",
                                "is_dismissed": True,
                                "status": "cancelled",
                                "dismiss_key": matched_key,
                            }
                        )

            day_free_slots: list[dict[str, Any]] = []
            for fs in week_free_slots:
                fs_s = fs.start.astimezone(tz)
                if fs_s.date() != day:
                    continue
                fs_e = fs.end.astimezone(tz)
                cancelled_titles: list[str] = []
                for d_s, d_e, d_title in day_dismissed_windows:
                    if d_s < fs_e and d_e > fs_s and d_title not in cancelled_titles:
                        cancelled_titles.append(d_title)
                range_en_dash = f"{fs_s.strftime('%H:%M')} – {fs_e.strftime('%H:%M')}"
                dur_text = f"{_format_duration_fr(fs.duration_minutes)} libres"
                if cancelled_titles:
                    cancelled_note = ", ".join(f"{t} annulé" for t in cancelled_titles)
                    slot_label = f"{range_en_dash} · {dur_text} ({cancelled_note})"
                else:
                    slot_label = f"{range_en_dash} · {dur_text}"
                day_free_slots.append(
                    {
                        "slot_id": fs.slot_id,
                        "date_iso": day.isoformat(),
                        "day_label": format_french_day_label(fs_s),
                        "start_iso": fs_s.isoformat(),
                        "end_iso": fs_e.isoformat(),
                        "time_label": f"{fs_s.strftime('%H:%M')} - {fs_e.strftime('%H:%M')}",
                        "duration_minutes": fs.duration_minutes,
                        "duration_label": dur_text,
                        "cancelled_courses": cancelled_titles,
                        "label": slot_label,
                    }
                )

            days_payload.append(
                {
                    "date_iso": day.isoformat(),
                    "short_label": f"{_SHORT_WEEKDAYS[day_dt.weekday()]} {day_dt.day:02d}",
                    "full_label": format_french_day_label(day_dt),
                    "is_today": day == today,
                    "is_holiday": bool(holidays),
                    "holiday_title": holidays[0].title if holidays else None,
                    "party_alert": party_alert,
                    "items": serialized_items,
                    "dismissed_items": day_dismissed_items,
                    "free_slots": day_free_slots,
                }
            )

        week_events = [
            e for e in active_events if week_start <= e.start.astimezone(tz) < week_end
        ]
        course_count = sum(1 for e in week_events if e.is_course)
        personal_count = sum(1 for e in week_events if e.is_personal_google)
        sunday_date = monday_date + timedelta(days=6)

        # Vue d'ensemble : événements chronologiques sur les 14 prochains jours (cours ENT, Transvilles, Louanne, Google)
        horizon_14d_end = current_now + timedelta(days=14)
        dyn_14d = build_dynamic_rule_events(
            events=active_events,
            window_start=current_now.replace(hour=0, minute=0, second=0, microsecond=0),
            window_end=horizon_14d_end,
            config=self._config,
        )
        eff_14d = list(active_events) + dyn_14d
        cons_14d = build_constraint_blocks(
            events=eff_14d,
            window_start=current_now.replace(hour=0, minute=0, second=0, microsecond=0),
            window_end=horizon_14d_end,
            config=self._config,
            transvilles_service=self._transvilles_service,
        )
        rout_14d = build_routine_events(
            events=eff_14d,
            constraint_blocks=cons_14d,
            window_start=current_now.replace(hour=0, minute=0, second=0, microsecond=0),
            window_end=horizon_14d_end,
            config=self._config,
        )
        upcoming_raw = [
            ev
            for ev in (*eff_14d, *cons_14d, *rout_14d, *(p.to_calendar_event() for p in self._proposals))
            if ev.end > current_now
            and ev.start < horizon_14d_end
            and not ev.is_holiday
            and not (
                ev.source == EventSource.CONSTRAINT
                and ev.constraint_kind in (ConstraintKind.SLEEP, ConstraintKind.LUNCH, ConstraintKind.DINNER)
            )
        ]
        upcoming_raw.sort(key=lambda e: (e.start, e.end, e.title))
        upcoming_14d: list[dict[str, Any]] = []
        for ev in upcoming_raw:
            cat, pref, _is_ex = _classify_event(ev)
            ev_s = ev.start.astimezone(tz)
            ev_e = ev.end.astimezone(tz)
            can_dismiss = (
                not ev.is_all_day
                and (
                    ev.is_course
                    or ev.source in (EventSource.ICS_TIMETABLE, EventSource.GOOGLE_TIMETABLE)
                )
            )
            upcoming_14d.append(
                {
                    "id": ev.id,
                    "title": ev.title,
                    "display_title": _compact_title(ev.title, pref),
                    "category": cat,
                    "badge": pref,
                    "day_label": format_french_day_label(ev_s),
                    "time_label": "Journée" if ev.is_all_day else f"{ev_s.strftime('%H:%M')} - {ev_e.strftime('%H:%M')}",
                    "start_iso": ev_s.isoformat(),
                    "end_iso": ev_e.isoformat(),
                    "location": ev.location or ev.campus or "",
                    "subtitle": ev.description or ev.location or ev.campus or "",
                    "can_dismiss": can_dismiss,
                    "dismiss_key": compute_ics_dismissal_key(ev, tz=tz) if can_dismiss else "",
                    "series_key": compute_ics_series_key(ev) if can_dismiss else "",
                    "is_dismissed": False,
                    "item_kind": "proposal" if ev.source == EventSource.AI_PROPOSAL else "event",
                    "status": "proposed" if ev.source == EventSource.AI_PROPOSAL else "confirmed",
                }
            )

        # Inclure les cours annulés en fantôme dans Aujourd'hui (à leur place chronologique),
        # sauf ceux explicitement masqués/retirés par l'utilisateur.
        all_dismissed_windows: list[tuple[datetime, datetime, str]] = []
        dismissed_all_set = {k.strip() for k in self._config.dismissed_ics_events if k and k.strip()}
        hidden_all_set = {k.strip() for k in self._config.hidden_dismissed_ics_events if k and k.strip()}
        if dismissed_all_set:
            seen_upcoming_dismissed: set[str] = set()
            for raw_ev in self._raw_events:
                if raw_ev.is_holiday or raw_ev.end <= current_now or raw_ev.start >= horizon_14d_end:
                    continue
                ev_s = raw_ev.start.astimezone(tz)
                ev_e = raw_ev.end.astimezone(tz)
                d_key = compute_ics_dismissal_key(raw_ev, tz=tz)
                matched_key = match_ics_dismissal_key(raw_ev, dismissed_all_set, tz=tz)
                if matched_key and d_key not in seen_upcoming_dismissed:
                    seen_upcoming_dismissed.add(d_key)
                    if matched_key in hidden_all_set or d_key in hidden_all_set:
                        continue
                    all_dismissed_windows.append((ev_s, ev_e, raw_ev.title))
                    cat_d, pref_d, _ = _classify_event(raw_ev)
                    upcoming_14d.append(
                        {
                            "id": raw_ev.id,
                            "title": raw_ev.title,
                            "display_title": _compact_title(raw_ev.title, pref_d),
                            "category": cat_d,
                            "badge": "Annulé",
                            "day_label": format_french_day_label(ev_s),
                            "time_label": "Journée" if raw_ev.is_all_day else f"{ev_s.strftime('%H:%M')} - {ev_e.strftime('%H:%M')}",
                            "start_iso": ev_s.isoformat(),
                            "end_iso": ev_e.isoformat(),
                            "location": raw_ev.location or raw_ev.campus or "",
                            "subtitle": raw_ev.location or raw_ev.campus or "",
                            "can_dismiss": False,
                            "dismiss_key": matched_key,
                            "is_dismissed": True,
                            "item_kind": "event",
                            "status": "cancelled",
                        }
                    )
            upcoming_14d.sort(key=lambda item: (item["start_iso"], item["end_iso"], item["title"]))

        upcoming_free_slots: list[dict[str, Any]] = []
        for fs in free_slots[:36]:
            fs_s = fs.start.astimezone(tz)
            fs_e = fs.end.astimezone(tz)
            cancelled_titles = []
            for d_s, d_e, d_title in all_dismissed_windows:
                if d_s < fs_e and d_e > fs_s and d_title not in cancelled_titles:
                    cancelled_titles.append(d_title)
            range_en_dash = f"{fs_s.strftime('%H:%M')} – {fs_e.strftime('%H:%M')}"
            dur_text = f"{_format_duration_fr(fs.duration_minutes)} libres"
            slot_label = (
                f"{range_en_dash} · {dur_text} ({', '.join(f'{t} annulé' for t in cancelled_titles)})"
                if cancelled_titles
                else f"{range_en_dash} · {dur_text}"
            )
            upcoming_free_slots.append(
                {
                    "slot_id": fs.slot_id,
                    "day_label": format_french_day_label(fs_s),
                    "start_iso": fs_s.isoformat(),
                    "end_iso": fs_e.isoformat(),
                    "time_label": f"{fs_s.strftime('%H:%M')}–{fs_e.strftime('%H:%M')}",
                    "duration_minutes": fs.duration_minutes,
                    "duration_label": _format_duration_fr(fs.duration_minutes),
                    "cancelled_courses": cancelled_titles,
                    "label": slot_label,
                }
            )

        proactive_appts = detect_proactive_appointment_proposals(
            self._config.appointment_requests,
            events=self._events,
            config=self._config,
            appointment_service=self._appointment_service,
            transvilles_service=self._transvilles_service,
            now=current_now,
        )
        drive_reminder = prepare_recurring_cart_reminder(self._config)

        # Liste détaillée des cours annulés pour Réglages > « Cours annulés (N) »
        dismissed_ics_list: list[dict[str, Any]] = []
        seen_cfg_keys: set[str] = set()
        for raw_key in self._config.dismissed_ics_events:
            clean_key = str(raw_key or "").strip()
            if not clean_key or clean_key in seen_cfg_keys:
                continue
            seen_cfg_keys.add(clean_key)
            matched_ev = self._find_raw_course_by_dismiss_key(clean_key, tz)
            if clean_key.startswith("series:"):
                label_title = matched_ev.title if matched_ev is not None else clean_key[7:].strip().capitalize()
                dismissed_ics_list.append(
                    {
                        "dismiss_key": clean_key,
                        "title": label_title or "Cours",
                        "date_label": "Toutes les séances",
                        "is_series": True,
                    }
                )
            elif matched_ev is not None:
                m_s = matched_ev.start.astimezone(tz)
                m_e = matched_ev.end.astimezone(tz)
                dismissed_ics_list.append(
                    {
                        "dismiss_key": clean_key,
                        "title": matched_ev.title,
                        "date_label": f"{format_french_day_label(m_s)} · {m_s.strftime('%H:%M')}–{m_e.strftime('%H:%M')}",
                        "is_series": False,
                    }
                )
            else:
                parts = clean_key.split("|", 1)
                date_part = parts[1][:10] if len(parts) > 1 else ""
                date_lbl = date_part
                try:
                    if date_part:
                        d_obj = datetime.fromisoformat(date_part)
                        date_lbl = format_french_day_label(d_obj.replace(tzinfo=tz))
                except ValueError:
                    pass
                fallback_title = parts[0].removeprefix("uid:") or "Cours ENT"
                dismissed_ics_list.append(
                    {
                        "dismiss_key": clean_key,
                        "title": fallback_title,
                        "date_label": date_lbl or "Date inconnue",
                        "is_series": False,
                    }
                )

        return {
            "now_iso": current_now.isoformat(),
            "week_offset": offset_weeks,
            "week_start_iso": monday_date.isoformat(),
            "week_end_iso": sunday_date.isoformat(),
            "range_label": format_french_week_label(monday_date),
            "google_connected": self._google_connected,
            "google_email": self._google_email,
            "calendars": [c.model_dump(mode="json") for c in self._google_calendars],
            "course_count": course_count,
            "personal_count": personal_count,
            "free_slot_count": len(free_slots),
            "ics_cache_active": self._ics_service.cache_path.is_file(),
            "dismissed_ics_count": len(self._config.dismissed_ics_events),
            "dismissed_ics_list": dismissed_ics_list,
            "show_dismissed_courses": bool(self._config.show_dismissed_courses),
            "profile_id": self._config.profile_id,
            "voice_inbox_exists": bool(self._voice_inbox_calendar_id),
            "voice_inbox_calendar_id": self._voice_inbox_calendar_id,
            "voice_inbox_calendar_name": VOICE_INBOX_CALENDAR_NAME,
            "voice_inbox_tasks": list(self._voice_inbox_tasks),
            "transvilles_status": self._transvilles_service.get_schedule_status(),
            "routines": self._serialize_routines(today),
            "last_reset_date": self._config.last_reset_date,
            "grocery_items": [g.model_dump(mode="json") for g in self._config.grocery_items],
            "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
            "idea_notes": [n.model_dump(mode="json") for n in self._config.idea_notes],
            "mobile_inbox": [m.model_dump(mode="json") for m in self._config.mobile_inbox],
            "upcoming_14d_events": upcoming_14d,
            "upcoming_free_slots": upcoming_free_slots,
            "next_free_slot": upcoming_free_slots[0] if upcoming_free_slots else None,
            "proactive_appointment_proposals": proactive_appts,
            "drive_reminder": drive_reminder,
            "party_context_notes": party_notes,
            "warnings": list(warnings),
            "dynamic_occurrences": [
                {
                    "id": ev.id,
                    "title": ev.title,
                    "start_iso": ev.start.astimezone(tz).isoformat(),
                    "end_iso": ev.end.astimezone(tz).isoformat(),
                    "day_label": format_french_day_label(ev.start.astimezone(tz)),
                    "time_range": f"{ev.start.astimezone(tz).strftime('%H:%M')} – {ev.end.astimezone(tz).strftime('%H:%M')}",
                    "duration_minutes": ev.duration_minutes,
                    "location": ev.location or "",
                    "description": ev.description or "",
                }
                for ev in dynamic_events
                if ev.end > current_now
            ],
            "days": days_payload,
        }

    def _merge_local_confirmed_events(
        self,
        base_events: Sequence[CalendarEvent],
        tz: Any,
    ) -> list[CalendarEvent]:
        """Fusionne les créneaux confirmés localement avec les événements ICS / Google sans doublon."""
        merged = list(base_events)
        seen_ids = {ev.id for ev in merged if ev.id}
        seen_keys = {
            (
                ev.title.strip().lower(),
                ev.start.astimezone(tz).strftime("%Y-%m-%dT%H:%M"),
                ev.end.astimezone(tz).strftime("%Y-%m-%dT%H:%M"),
            )
            for ev in merged
        }
        seen_train_spans = {
            (
                ev.start.astimezone(tz).strftime("%Y-%m-%dT%H:%M"),
                ev.end.astimezone(tz).strftime("%Y-%m-%dT%H:%M"),
            )
            for ev in merged
            if is_train_event(ev)
        }
        for loc in self._config.local_confirmed_events:
            if loc.google_event_id and loc.google_event_id in seen_ids:
                continue
            try:
                cal_ev = loc.to_calendar_event(tz)
            except Exception:
                continue
            s_key = cal_ev.start.astimezone(tz).strftime("%Y-%m-%dT%H:%M")
            e_key = cal_ev.end.astimezone(tz).strftime("%Y-%m-%dT%H:%M")
            key = (cal_ev.title.strip().lower(), s_key, e_key)
            if key in seen_keys:
                continue
            if is_train_event(cal_ev):
                if (s_key, e_key) in seen_train_spans:
                    continue
                seen_train_spans.add((s_key, e_key))
            seen_keys.add(key)
            if cal_ev.id:
                seen_ids.add(cal_ev.id)
            merged.append(cal_ev)
        return merged

    def _load_cached_events_internal(
        self,
        *,
        now: datetime | None = None,
        week_offset: int | None = None,
    ) -> dict[str, Any]:
        """Charge immédiatement l'état local en cache (.ics local + statut token Google) sans appel réseau."""
        offset_weeks = self._week_offset if week_offset is None else int(week_offset)
        tz = self._config.get_zoneinfo()
        current_now = (
            now.astimezone(tz)
            if (now is not None and now.tzinfo is not None)
            else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
        )
        days = self._config.scheduling.horizon_days
        week_start, week_end = get_calendar_week_bounds(current_now, week_offset=offset_weeks, tz=tz)
        anchor_start = min(week_start, current_now) if offset_weeks == 0 else week_start
        fetch_start = anchor_start - timedelta(hours=12)
        fetch_end = max(week_end, current_now + timedelta(days=days)) if offset_weeks == 0 else week_end

        # Statut local du jeton Google (aucun appel réseau calendarList/events)
        try:
            self._google_connected = self._google_service.is_authenticated()
        except Exception:
            self._google_connected = False

        warnings: list[str] = []
        cached_events: list[CalendarEvent] = []
        if self._ics_service.cache_path.is_file():
            try:
                ics_res = self._ics_service.fetch_events(
                    fetch_start,
                    fetch_end,
                    ics_url="",
                    allow_cache_fallback=True,
                )
                cached_events = ics_res.events
                warnings.extend(ics_res.warnings)
            except Exception as exc:
                logger.warning("Lecture cache .ics impossible au démarrage rapide : %s", exc)

        self._raw_events = list(cached_events)
        self._events = self._merge_local_confirmed_events(
            filter_dismissed_ics_events(
                cached_events,
                self._config.dismissed_ics_events,
                tz=tz,
            ),
            tz,
        )
        payload = self._build_agenda_payload(now=current_now, warnings=warnings, week_offset=offset_weeks)
        payload["sync_pending"] = True
        return payload

    def _sync_events_internal(
        self,
        *,
        now: datetime | None = None,
        week_offset: int | None = None,
    ) -> dict[str, Any]:
        offset_weeks = self._week_offset if week_offset is None else int(week_offset)
        self._refresh_google_meta()
        scheduler = self._build_scheduler()
        raw_events, warnings = scheduler.collect_week_events(
            now=now,
            week_offset=offset_weeks,
            include_dismissed=True,
        )
        tz_sync = self._config.get_zoneinfo()
        self._raw_events = list(raw_events)
        filtered_sync = filter_dismissed_ics_events(
            raw_events,
            self._config.dismissed_ics_events,
            tz=tz_sync,
        )
        self._events = self._merge_local_confirmed_events(filtered_sync, tz_sync)

        # Lecture automatique des tâches vocales Android dans SmartPlanner Inbox
        if self._google_connected and self._voice_inbox_calendar_id:
            try:
                self._voice_inbox_tasks = self._google_service.fetch_inbox_tasks(
                    self._voice_inbox_calendar_id
                )
            except Exception as exc:
                logger.warning("Impossible de lire SmartPlanner Inbox : %s", exc)
                warnings = list(warnings) + [f"Boîte vocale SmartPlanner Inbox inaccessible : {exc}"]
                self._voice_inbox_tasks = []
        else:
            self._voice_inbox_tasks = []

        # Synchronisation automatique des cours .ics actifs vers Google Calendar (pour iPhone / Calendrier Apple)
        if self._google_connected and self._config.auto_sync_ics_to_google:
            self._auto_sync_ics_courses_best_effort(now=now)

        # Synchronisation automatique des 3 listes Google Tasks (compagnon mobile PWA)
        self._sync_google_tasks_internal(now=now)

        self._has_synced_once = True
        payload = self._build_agenda_payload(now=now, warnings=warnings, week_offset=offset_weeks)
        payload["sync_pending"] = False
        return payload

    def _sync_google_tasks_internal(self, *, now: datetime | None = None) -> bool:
        """Synchronise les 3 listes Google Tasks (`Inbox`, `Habitudes`, `Courses`) si disponibles."""
        sync_client = self._tasks_sync
        if sync_client is None and self._google_connected:
            try:
                creds = self._google_service.load_saved_credentials()
                if creds is not None:
                    sync_client = GoogleTasksSync(credentials=creds)
            except Exception:
                sync_client = None

        if sync_client is None:
            return False

        tz = self._config.get_zoneinfo()
        ref_now = now or datetime.now(tz)

        def _triage(raw_text: str, task_id: str | None) -> MobileInboxItem:
            try:
                gemini = self._build_gemini_service()
                return gemini.ingest_mobile_capture(
                    raw_text,
                    now=ref_now,
                    source_label="Mobile",
                    inbox_event_id=task_id,
                )
            except Exception:
                return classify_mobile_capture_local(
                    raw_text,
                    now=ref_now,
                    source_label="Mobile",
                    inbox_event_id=task_id,
                )

        try:
            synced = sync_client.sync_all(self._config, triage_fn=_triage, now=ref_now)
            updated_cfg = self._config.model_copy(
                update={
                    "mobile_inbox": synced["mobile_inbox"],
                    "routines": synced["routines"],
                    "grocery_items": synced["grocery_items"],
                    "last_reset_date": synced["last_reset_date"],
                }
            )
            self._config = self._config_manager.save(updated_cfg)
            return True
        except Exception as exc:
            logger.warning("Synchronisation Google Tasks ignorée : %s", exc)
            return False

    # ------------------------------------------------------------------
    # API publique exposée à JavaScript (`window.pywebview.api.*`)
    # ------------------------------------------------------------------

    def get_initial_state(self, fast_boot: bool = False) -> dict[str, Any]:
        """Retourne AppConfig, état Google Calendar, nombre de cours et sous-calendriers.

        Avec `fast_boot=True`, renvoie immédiatement les données locales en cache (< 100 ms)
        sans bloquer sur le réseau Google Calendar ; l'UI lance ensuite `refresh_agenda()` en arrière-plan.
        """
        try:
            with self._lock:
                self._config = self._config_manager.load(create_if_missing=self._has_active_profile)
                if not self._config.tasks_api_token and self._explicit_data_dir is None:
                    default_tasks_token = get_default_tasks_api_token()
                    if default_tasks_token:
                        self._config = self._config.model_copy(update={"tasks_api_token": default_tasks_token})
                if not fast_boot:
                    self._sync_tasks_from_api_internal()
                auto_imported = self._check_auto_import_ics()
                agenda = (
                    self._load_cached_events_internal()
                    if fast_boot
                    else self._sync_events_internal()
                )
                agenda["auto_imported_ics"] = auto_imported
                available_profiles = get_available_profiles(root_dir=self._root_data_dir)
                has_profiles = len(available_profiles) > 0
                needs_onboarding = (not has_profiles) or (
                    not bool(
                        self._config.onboarding_completed
                        or self._config.profile_label
                        or self._config.user_identity.first_name
                    )
                )
                return _ok(
                    {
                        "version": __version__,
                        "profile_id": self._config.profile_id if self._has_active_profile else "",
                        "profile_ui": get_profile_ui_metadata(
                            self._config.profile_id,
                            config=self._config,
                        ),
                        "available_profiles": available_profiles,
                        "prompt_profile_on_launch": bool(self._prompt_profile_on_launch and has_profiles),
                        "needs_onboarding": needs_onboarding,
                        "config": self._config.model_dump(mode="json"),
                        "estimated_drive_minutes": self._estimate_drive_preview_minutes(self._config),
                        "theme_presets": THEME_PRESETS,
                        "store_presets": [s.model_dump(mode="json") for s in STORE_PRESETS],
                        "has_embedded_api_key": self._config_manager.has_embedded_default_api_key(),
                        "ai_configured": bool(
                            self._config.ai_proxy_url
                            or get_default_ai_proxy_url()
                            or self._config_manager.get_effective_gemini_api_key(self._config)
                        ),
                        "google_connected": self._google_connected,
                        "google_email": self._google_email,
                        "calendars": [c.model_dump(mode="json") for c in self._google_calendars],
                        "course_count": agenda["course_count"],
                        "personal_count": agenda["personal_count"],
                        "free_slot_count": agenda["free_slot_count"],
                        "ics_cache_active": agenda["ics_cache_active"],
                        "auto_imported_ics": auto_imported,
                        "sync_pending": bool(agenda.get("sync_pending", False)),
                        "voice_inbox_exists": agenda["voice_inbox_exists"],
                        "voice_inbox_calendar_id": agenda["voice_inbox_calendar_id"],
                        "voice_inbox_calendar_name": VOICE_INBOX_CALENDAR_NAME,
                        "voice_inbox_tasks": agenda["voice_inbox_tasks"],
                        "mobile_inbox": agenda["mobile_inbox"],
                        "transvilles_status": agenda["transvilles_status"],
                        "campus_packs": list_available_campus_packs(),
                        "campus_pack_active": is_campus_pack_active(self._config.transport),
                        "routines": agenda["routines"],
                        "last_reset_date": agenda["last_reset_date"],
                        "grocery_items": agenda["grocery_items"],
                        "tasks_api_status": dict(self._tasks_api_status),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de get_initial_state")
            return _err(f"Impossible de charger l'état initial : {exc}")

    def _bind_profile_context(self, profile_id: str, target_dir: Path, *, active: bool = True) -> None:
        """Réinitialise tous les services du bridge sur le dossier du profil donné."""
        self._profile = profile_id
        self._data_dir = target_dir
        self._has_active_profile = active
        self._prompt_profile_on_launch = False
        self._config_manager = ConfigManager(data_dir=target_dir, profile=profile_id)
        self._config = self._config_manager.load(create_if_missing=active)

        self._ics_service = ICSService(
            data_dir=target_dir,
            timezone=self._config.timezone,
            known_campuses=self._config.known_campuses,
        )
        self._google_service = GoogleCalendarService(
            data_dir=target_dir,
            timezone=self._config.timezone,
            known_campuses=self._config.known_campuses,
        )
        self._transvilles_service = TransvillesT1Service(
            data_dir=target_dir,
            timezone=self._config.timezone,
        )
        self._appointment_service = AppointmentService(
            data_dir=target_dir,
            timezone=self._config.timezone,
        )
        self._booking_automation = BookingAutomationService(
            data_dir=target_dir,
            timezone=self._config.timezone,
        )
        self._drive_automation = DriveAutomationService(
            data_dir=target_dir,
        )
        self._tasks_sync = None

        self._events = []
        self._raw_events = []
        self._dynamic_events = []
        self._constraints = []
        self._proposals = []
        self._google_connected = False
        self._google_email = None
        self._google_calendars = []
        self._voice_inbox_calendar_id = None
        self._voice_inbox_tasks = []
        self._proposal_inbox_event_ids = {}
        self._has_synced_once = False
        self._week_offset = 0
        self._last_auto_imported_ics = None

    def list_profiles(self) -> dict[str, Any]:
        """Liste dynamiquement les profils locaux détectés dans `%LOCALAPPDATA%\\SmartPlanner\\profiles\\`."""
        try:
            with self._lock:
                profiles = get_available_profiles(root_dir=self._root_data_dir)
                return _ok(
                    {
                        "profiles": profiles,
                        "active_profile_id": self._config.profile_id if self._has_active_profile else "",
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de list_profiles")
            return _err(f"Impossible de lister les profils : {exc}")

    @staticmethod
    def _extract_place_from_payload(
        raw_places: dict[str, Any],
        key: str,
        *,
        fallback_address: str = "",
        fallback_city: str = "",
        fallback_postcode: str = "",
        fallback_lat: Any = None,
        fallback_lon: Any = None,
    ) -> PlaceLocation:
        raw_item = raw_places.get(key)
        data: dict[str, Any] = {}
        if isinstance(raw_item, dict):
            data = dict(raw_item)
        elif isinstance(raw_item, str):
            data = {"address": raw_item.strip()}

        if not str(data.get("address") or "").strip() and fallback_address:
            data["address"] = fallback_address
        if not str(data.get("city") or "").strip() and fallback_city:
            data["city"] = fallback_city
        if not str(data.get("postcode") or "").strip() and fallback_postcode:
            data["postcode"] = fallback_postcode

        raw_lat = data.get("lat") if data.get("lat") is not None else fallback_lat
        raw_lon = data.get("lon") if data.get("lon") is not None else fallback_lon
        if raw_lat is not None and raw_lon is not None and str(data.get("status") or "").lower() != "manual":
            try:
                data["lat"] = round(float(raw_lat), 6)
                data["lon"] = round(float(raw_lon), 6)
            except (TypeError, ValueError):
                data["lat"] = None
                data["lon"] = None
        else:
            data["lat"] = None
            data["lon"] = None

        return PlaceLocation.model_validate(data)

    def create_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Crée un nouveau profil local isolé dans `profiles/<slug>/` et bascule dessus.

        Aucun lieu n'est rattaché silencieusement : les coordonnées ne sont enregistrées que si
        l'utilisateur a explicitement choisi une proposition vérifiée.
        """
        try:
            if not isinstance(payload, dict):
                return _err("Données de création de profil invalides.")
            with self._lock:
                name = str(payload.get("name") or payload.get("first_name") or "").strip()
                if not name:
                    return _err("Renseigne un nom pour créer ton profil.")

                raw_places = payload.get("places") if isinstance(payload.get("places"), dict) else {}
                address = str(payload.get("address") or "").strip()
                city = str(payload.get("city") or "").strip()
                postcode = str(payload.get("postcode") or "").strip()
                school = str(payload.get("school_or_workplace") or "").strip()
                gym_address = str(payload.get("gym_address") or "").strip()

                home_place = self._extract_place_from_payload(
                    raw_places,
                    "home",
                    fallback_address=address,
                    fallback_city=city,
                    fallback_postcode=postcode,
                    fallback_lat=payload.get("lat"),
                    fallback_lon=payload.get("lon"),
                )
                work_place = self._extract_place_from_payload(
                    raw_places,
                    "work_or_school",
                    fallback_address=school,
                )
                gym_place = self._extract_place_from_payload(
                    raw_places,
                    "gym",
                    fallback_address=gym_address,
                )

                commute_mode = str(payload.get("commute_mode") or "transit").strip().lower()
                bedtime_target = str(payload.get("bedtime_target") or payload.get("sleep_start") or "23:30").strip()
                wake_target = str(payload.get("wake_target") or payload.get("sleep_end") or "07:30").strip()
                try:
                    morning_prep_minutes = max(0, min(180, int(payload.get("morning_prep_minutes", 30))))
                except (TypeError, ValueError):
                    morning_prep_minutes = 30
                campus_pack = str(payload.get("campus_pack") or "auto").strip().lower()
                if payload.get("enable_campus_pack") is True:
                    campus_pack = "insa_hdf_valenciennes"

                home_lat = home_place.lat
                home_lon = home_place.lon
                nearby_stops: list[dict[str, Any]] = []
                nearest_stop = ""
                walk_to_stop: int | None = None
                provider_label = ""

                # Détecte les arrêts proches uniquement si le domicile a été explicitement vérifié (lat/lon)
                if home_lat is not None and home_lon is not None and normalize_travel_mode(commute_mode) != "drive":
                    try:
                        stops = fetch_nearby_stops_overpass(home_lat, home_lon, radius_m=800)
                        if stops:
                            nearby_stops = [s.model_dump(mode="json") for s in stops]
                            nearest_stop = stops[0].name
                            walk_to_stop = max(1, min(60, stops[0].walk_minutes))
                        if home_place.city:
                            providers = discover_transport_providers(home_place.city)
                            if providers:
                                provider_label = providers[0].title
                    except Exception:
                        pass

                slug, profile_dir, _cfg = create_profile_on_disk(
                    name,
                    root_dir=self._root_data_dir,
                    city=home_place.city,
                    address=home_place.address,
                    postcode=home_place.postcode,
                    school_or_workplace=work_place.display,
                    gym_address=gym_place.display,
                    home_place=home_place,
                    work_or_school_place=work_place,
                    gym_place=gym_place,
                    commute_mode=commute_mode,
                    sleep_start=bedtime_target,
                    sleep_end=wake_target,
                    bedtime_target=bedtime_target,
                    wake_target=wake_target,
                    morning_prep_minutes=morning_prep_minutes,
                    home_lat=home_lat,
                    home_lon=home_lon,
                    nearby_stops=nearby_stops,
                    nearest_tram_stop=nearest_stop,
                    walk_to_tram_minutes=walk_to_stop,
                    transport_provider=provider_label,
                    campus_pack=campus_pack,
                )
                set_last_profile_id(slug, root_dir=self._root_data_dir)
                self._bind_profile_context(slug, profile_dir, active=True)
                logger.info("Nouveau profil créé et activé : '%s' (%s).", slug, profile_dir)
                init_resp = self.get_initial_state(fast_boot=True)
                if init_resp.get("ok") and isinstance(init_resp.get("data"), dict):
                    init_resp["data"]["created_profile_id"] = slug
                return init_resp
        except Exception as exc:
            logger.exception("Erreur lors de create_profile")
            return _err(f"Impossible de créer le profil : {exc}")

    def rename_profile(self, profile_id: str, new_name: str) -> dict[str, Any]:
        """Renomme un profil local existant sans perdre ses données."""
        try:
            with self._lock:
                norm = normalize_profile_id(profile_id)
                updated = rename_profile_on_disk(norm, new_name, root_dir=self._root_data_dir)
                if norm == self._profile:
                    self._config = self._config_manager.load(force_reload=True)
                available = get_available_profiles(root_dir=self._root_data_dir)
                return _ok(
                    {
                        "profile_id": norm,
                        "new_name": updated.profile_label,
                        "config": self._config.model_dump(mode="json"),
                        "profile_ui": get_profile_ui_metadata(self._config.profile_id, config=self._config),
                        "available_profiles": available,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de rename_profile")
            return _err(f"Impossible de renommer le profil : {exc}")

    def delete_profile(self, profile_id: str) -> dict[str, Any]:
        """Supprime un profil local isolé (même s'il est actif) et bascule proprement sans erreur Windows."""
        try:
            with self._lock:
                norm = normalize_profile_id(profile_id)
                deleting_active = self._has_active_profile and norm == self._profile
                previous_profile = self._profile
                previous_dir = self._data_dir
                previous_active = self._has_active_profile

                target_dir = get_profile_dir(norm, root_dir=self._root_data_dir)
                available_before = get_available_profiles(root_dir=self._root_data_dir)
                remaining_candidates = [p for p in available_before if str(p.get("id")) != norm]

                # Libère les handlers de logs et détache le contexte actif AVANT la suppression disque
                if norm != "default":
                    release_logging_handlers_for_dir(target_dir, fallback_data_dir=self._root_data_dir)

                if deleting_active:
                    if remaining_candidates:
                        next_id = str(remaining_candidates[0]["id"])
                        next_dir = get_profile_dir(next_id, root_dir=self._root_data_dir)
                        next_dir.mkdir(parents=True, exist_ok=True)
                        self._bind_profile_context(next_id, next_dir, active=True)
                    else:
                        self._bind_profile_context("default", self._root_data_dir, active=False)

                try:
                    deleted = delete_profile_on_disk(norm, root_dir=self._root_data_dir)
                except ProfileDeletionError as exc:
                    if deleting_active and previous_dir is not None:
                        self._bind_profile_context(previous_profile, previous_dir, active=previous_active)
                    return _err(str(exc))
                except OSError as exc:
                    logger.warning("Erreur système lors de la suppression du profil %s : %s", norm, exc)
                    if deleting_active and previous_dir is not None:
                        self._bind_profile_context(previous_profile, previous_dir, active=previous_active)
                    return _err(
                        "Impossible de supprimer ce profil pour le moment : un fichier est encore ouvert par un autre programme. "
                        "Ferme les fenêtres qui l'utilisent puis réessaie."
                    )

                if not deleted:
                    if deleting_active and previous_dir is not None:
                        self._bind_profile_context(previous_profile, previous_dir, active=previous_active)
                    return _err("Profil introuvable ou déjà supprimé.")

                cleanup_orphaned_profile_dirs(root_dir=self._root_data_dir)
                remaining = get_available_profiles(root_dir=self._root_data_dir)

                if deleting_active:
                    if remaining:
                        next_id = str(remaining[0]["id"])
                        next_label = str(remaining[0].get("label") or next_id)
                        switched = self.switch_profile(next_id)
                        if switched.get("ok") and isinstance(switched.get("data"), dict):
                            switched["data"]["deleted_profile_id"] = norm
                            switched["data"]["switched_to_profile_label"] = next_label
                        return switched
                    set_last_profile_id(None, root_dir=self._root_data_dir)
                    self._bind_profile_context("default", self._root_data_dir, active=False)
                    init_resp = self.get_initial_state(fast_boot=True)
                    if init_resp.get("ok") and isinstance(init_resp.get("data"), dict):
                        init_resp["data"]["deleted_profile_id"] = norm
                    return init_resp

                return _ok(
                    {
                        "deleted_profile_id": norm,
                        "available_profiles": remaining,
                        "active_profile_id": self._config.profile_id if self._has_active_profile else "",
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de delete_profile")
            return _err(f"Impossible de supprimer le profil : {exc}")

    def switch_profile(self, profile_id: str) -> dict[str, Any]:
        """Bascule à chaud vers un profil local isolé avec ses propres données."""
        try:
            norm = normalize_profile_id(profile_id)
            with self._lock:
                target_dir = get_profile_dir(norm, root_dir=self._root_data_dir)
                target_dir.mkdir(parents=True, exist_ok=True)
                set_last_profile_id(norm, root_dir=self._root_data_dir)
                self._bind_profile_context(norm, target_dir, active=True)
                logger.info("Changement de profil vers '%s' (%s).", norm, target_dir)
                return self.get_initial_state(fast_boot=True)
        except Exception as exc:
            logger.exception("Erreur lors de switch_profile")
            return _err(f"Impossible de changer de profil : {exc}")

    def refresh_agenda(self, week_offset: int | None = None) -> dict[str, Any]:
        """Recharge le `.ics` (auto-import `EDT/` + URL/cache) + Google Calendar et retourne le planning."""
        try:
            with self._lock:
                if week_offset is not None:
                    self._week_offset = max(-12, min(24, int(week_offset)))
                auto_imported = self._check_auto_import_ics()
                agenda = self._sync_events_internal(week_offset=self._week_offset)
                agenda["auto_imported_ics"] = auto_imported
                return _ok(agenda)
        except Exception as exc:
            logger.exception("Erreur lors de refresh_agenda")
            return _err(f"Erreur lors de l'actualisation de l'agenda : {exc}")

    def set_week_offset(self, week_offset: int = 0) -> dict[str, Any]:
        """Navigue vers une autre semaine calendaire (`-1` précédente, `0` courante, `+1` suivante)."""
        try:
            clamped = max(-12, min(24, int(week_offset)))
            with self._lock:
                self._week_offset = clamped
                agenda = self._sync_events_internal(week_offset=clamped)
                return _ok(agenda)
        except Exception as exc:
            logger.exception("Erreur lors de set_week_offset")
            return _err(f"Impossible de charger la semaine demandée : {exc}")

    def _ensure_daily_habits_reset(self, reference_date: Any | None = None) -> bool:
        """Remet à zéro `checked_today` des habitudes à chaque changement de jour (`last_reset_date`)."""
        if not self._has_active_profile:
            return False
        tz = self._config.get_zoneinfo()
        today = reference_date or datetime.now(tz).date()
        today_iso = today.isoformat()
        if self._config.last_reset_date == today_iso:
            return False

        reset_routines = [
            habit.model_copy(
                update={"checked_today": bool(habit.completions.get(today_iso, False))}
            )
            for habit in self._config.routines
        ]
        updated_cfg = self._config.model_copy(
            update={
                "routines": reset_routines,
                "last_reset_date": today_iso,
            }
        )
        self._config = self._config_manager.save(updated_cfg)
        return True

    def _serialize_routines(self, reference_date: Any | None = None) -> list[dict[str, Any]]:
        tz = self._config.get_zoneinfo()
        ref = reference_date or datetime.now(tz).date()
        self._ensure_daily_habits_reset(ref)
        ref_iso = ref.isoformat()
        serialized: list[dict[str, Any]] = []
        for habit in self._config.routines:
            d = habit.model_dump(mode="json")
            done_today = bool(habit.completions.get(ref_iso, False))
            week_done, week_target = habit.compute_week_regularity(ref)
            d["streak"] = habit.compute_streak(ref)
            d["completed_today"] = done_today
            d["checked_today"] = done_today
            d["week_done"] = week_done
            d["week_target"] = week_target
            d["week_regularity_label"] = f"{week_done}/{week_target}"
            serialized.append(d)
        return serialized

    def save_routines(self, routines_list: list[Any]) -> dict[str, Any]:
        """Enregistre la liste des routines quotidiennes et met à jour les micro-créneaux du planning."""
        try:
            if not isinstance(routines_list, list):
                return _err("Liste de routines invalide.")
            validated = [RoutineHabit.model_validate(item) for item in routines_list]
            with self._lock:
                today_iso = datetime.now(self._config.get_zoneinfo()).date().isoformat()
                synced = [
                    h.model_copy(update={"checked_today": bool(h.completions.get(today_iso, False))})
                    for h in validated
                ]
                updated_cfg = self._config.model_copy(
                    update={"routines": synced, "last_reset_date": today_iso}
                )
                self._config = self._config_manager.save(updated_cfg)
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "routines": agenda["routines"],
                        "last_reset_date": self._config.last_reset_date,
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de save_routines")
            return _err(f"Impossible d'enregistrer les routines : {exc}")

    def toggle_routine_completion(
        self,
        habit_id: str,
        date_iso: str = "",
        completed: bool | None = None,
    ) -> dict[str, Any]:
        """Coche ou décoche une routine pour une date `YYYY-MM-DD` (défaut: aujourd'hui) et recalcule le streak."""
        try:
            hid = str(habit_id or "").strip()
            today = datetime.now(self._config.get_zoneinfo()).date()
            today_iso = today.isoformat()
            d_iso = str(date_iso or "").strip() or today_iso
            if not hid:
                return _err("Identifiant de routine manquant.")

            with self._lock:
                self._ensure_daily_habits_reset(today)
                found = False
                new_routines: list[RoutineHabit] = []
                new_state = False
                new_streak = 0

                for habit in self._config.routines:
                    if habit.id == hid:
                        found = True
                        comp = dict(habit.completions)
                        current = bool(comp.get(d_iso, False))
                        target_val = (not current) if completed is None else bool(completed)
                        if target_val:
                            comp[d_iso] = True
                        else:
                            comp.pop(d_iso, None)
                        updated_habit = habit.model_copy(
                            update={
                                "completions": comp,
                                "checked_today": bool(comp.get(today_iso, False)),
                            }
                        )
                        new_state = target_val
                        new_streak = updated_habit.compute_streak(today)
                        new_routines.append(updated_habit)
                    else:
                        new_routines.append(habit)

                if not found:
                    return _err(f"Routine introuvable : {hid}")

                updated_cfg = self._config.model_copy(
                    update={"routines": new_routines, "last_reset_date": today_iso}
                )
                self._config = self._config_manager.save(updated_cfg)
                routines_payload = self._serialize_routines(today)
                return _ok(
                    {
                        "habit_id": hid,
                        "date_iso": d_iso,
                        "completed": new_state,
                        "streak": new_streak,
                        "last_reset_date": self._config.last_reset_date,
                        "routines": routines_payload,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de toggle_routine_completion")
            return _err(f"Impossible de mettre à jour la routine : {exc}")

    def save_grocery_items(self, items_list: list[Any]) -> dict[str, Any]:
        """Persiste la liste de courses avec classement automatique par rayon et état coché."""
        try:
            if not isinstance(items_list, list):
                return _err("Liste d'articles invalide.")
            validated = [GroceryItemInput.model_validate(item) for item in items_list]
            with self._lock:
                updated_cfg = self._config.model_copy(update={"grocery_items": validated})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "grocery_items": [g.model_dump(mode="json") for g in self._config.grocery_items],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de save_grocery_items")
            return _err(f"Impossible d'enregistrer la liste de courses : {exc}")

    def toggle_grocery_item_checked(
        self,
        item_id: str,
        checked: bool | None = None,
    ) -> dict[str, Any]:
        """Coche ou décoche un article en magasin et persiste la liste de courses."""
        try:
            target = str(item_id or "").strip()
            if not target:
                return _err("Identifiant d'article manquant.")
            with self._lock:
                found = False
                updated_items: list[GroceryItemInput] = []
                new_checked = False
                for item in self._config.grocery_items:
                    if item.id == target:
                        found = True
                        new_checked = (not item.checked) if checked is None else bool(checked)
                        updated_items.append(item.model_copy(update={"checked": new_checked}))
                    else:
                        updated_items.append(item)
                if not found:
                    return _err(f"Article introuvable : {target}")
                updated_cfg = self._config.model_copy(update={"grocery_items": updated_items})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "item_id": target,
                        "checked": new_checked,
                        "grocery_items": [g.model_dump(mode="json") for g in self._config.grocery_items],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de toggle_grocery_item_checked")
            return _err(f"Impossible de cocher cet article : {exc}")

    def _parse_tasks_payload(self, tasks_list: list[Any]) -> tuple[list[TaskItem], dict[str, set[str]]]:
        cleaned_tasks: list[TaskItem] = []
        inbox_links_by_text: dict[str, set[str]] = {}
        for item in tasks_list:
            if isinstance(item, dict):
                raw = str(item.get("raw_text") or item.get("title") or "").strip()
                inbox_eid = str(item.get("inbox_event_id") or item.get("event_id") or "").strip()
                if not raw:
                    continue
                dur_raw = item.get("duration_minutes")
                max_raw = item.get("max_session_minutes")
                buf_raw = item.get("buffer_before_next_event_min")
                wd_raw = item.get("preferred_weekday")
                pref_wd = (
                    int(wd_raw)
                    if wd_raw not in (None, "", "auto") and str(wd_raw).strip().isdigit()
                    else None
                )
                task_id = str(item.get("id") or "").strip()
                task_kwargs: dict[str, Any] = {
                    "raw_text": raw,
                    "description": str(item.get("description") or ""),
                    "importance": str(item.get("importance") or "normal"),
                    "due_date": item.get("due_date") or None,
                    "completed": bool(item.get("completed", False)),
                    "status": str(item.get("status") or ("done" if item.get("completed") else "pending")),
                    "duration_minutes": int(dur_raw) if dur_raw not in (None, "", 0) else None,
                    "remaining_minutes": (
                        int(item["remaining_minutes"])
                        if item.get("remaining_minutes") not in (None, "")
                        else None
                    ),
                    "max_session_minutes": int(max_raw) if max_raw not in (None, "", 0) else None,
                    "cognitive_load": str(item.get("cognitive_load") or "medium"),
                    "avoid_after_courses": bool(item.get("avoid_after_courses", False)),
                    "free_days_only": bool(item.get("free_days_only", False)),
                    "requires_home": bool(item.get("requires_home", False)),
                    "buffer_before_next_event_min": max(0, int(buf_raw)) if buf_raw not in (None, "") else 0,
                    "preferred_weekday": pref_wd,
                }
                if task_id:
                    task_kwargs["id"] = task_id
                task_obj = TaskItem(**task_kwargs)
            else:
                raw = str(item).strip()
                inbox_eid = ""
                if not raw:
                    continue
                task_obj = TaskItem(raw_text=raw)
            cleaned_tasks.append(task_obj)
            if inbox_eid:
                inbox_links_by_text.setdefault(raw.lower(), set()).add(inbox_eid)
        return cleaned_tasks, inbox_links_by_text

    def cancel_generation(self) -> dict[str, Any]:
        """Interrompt immédiatement la planification IA en cours pour basculer sur le mode rapide local."""
        self._cancel_generation_event.set()
        return _ok({"cancelled": True})

    def generate_proposal_local(self, tasks_list: list[Any]) -> dict[str, Any]:
        """Génère instantanément le planning via le moteur local déterministe (sans appel IA)."""
        return self.generate_proposal(tasks_list, force_local=True)

    def generate_proposal(self, tasks_list: list[Any], force_local: bool = False) -> dict[str, Any]:
        """Appelle le moteur hybride + Gemini (ou mode instantané local) et renvoie propositions, alertes et notes."""
        try:
            if not isinstance(tasks_list, list):
                return _err("La liste des tâches est invalide.")

            cleaned_tasks, inbox_links_by_text = self._parse_tasks_payload(tasks_list)
            if not cleaned_tasks:
                return _err("Ajoute au moins une tâche avant de lancer la planification.")

            cancel_evt = threading.Event()
            with self._lock:
                self._generation_seq += 1
                my_seq = self._generation_seq
                self._cancel_generation_event = cancel_evt
                if not self._has_synced_once:
                    self._sync_events_internal()

                for inbox_item in self._voice_inbox_tasks:
                    raw_txt = str(inbox_item.get("raw_text", "")).strip().lower()
                    eid = str(inbox_item.get("event_id", "")).strip()
                    if raw_txt and eid:
                        inbox_links_by_text.setdefault(raw_txt, set()).add(eid)

                events_snapshot = list(self._events)
                config_snapshot = self._config
                gemini = None if force_local else self._build_gemini_service()

            # Appel hors verrou pour que `cancel_generation()` / `generate_proposal_local()` répondent instantanément
            result: SchedulingResult = generate_schedule_proposal(
                tasks=cleaned_tasks,
                events=events_snapshot,
                config=config_snapshot,
                gemini_service=gemini,
                transvilles_service=self._transvilles_service,
                force_local=force_local,
                cancel_event=cancel_evt,
            )

            with self._lock:
                if my_seq == self._generation_seq or force_local:
                    self._proposals = list(result.proposed_events)
                    self._proposal_inbox_event_ids = {}
                    for prop in self._proposals:
                        orig_norm = prop.original_task.strip().lower()
                        matched_ids: set[str] = set(inbox_links_by_text.get(orig_norm, ()))
                        if not matched_ids and orig_norm:
                            for key_txt, eids in inbox_links_by_text.items():
                                if orig_norm in key_txt or key_txt in orig_norm:
                                    matched_ids.update(eids)
                        if matched_ids:
                            self._proposal_inbox_event_ids[prop.id] = matched_ids

                agenda = self._build_agenda_payload()

                return _ok(
                    {
                        "proposed_events": [_serialize_proposal(p) for p in result.proposed_events],
                        "unscheduled_tasks": [u.model_dump(mode="json") for u in result.unscheduled_tasks],
                        "assistant_summary": result.assistant_summary,
                        "fallback_used": bool(result.fallback_used),
                        "fallback_reason": result.fallback_reason or "",
                        "party_context_notes": list(result.party_context_notes),
                        "guardrail_notes": list(result.guardrail_notes),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de generate_proposal")
            return _err(str(exc))

    def confirm_proposals(self, selected_ids: list[str]) -> dict[str, Any]:
        """Confirme immédiatement les créneaux sélectionnés dans le planning local, et synchronise Google Calendar si connecté."""
        try:
            if not isinstance(selected_ids, list) or not selected_ids:
                return _err("Aucun créneau sélectionné à ajouter.")

            id_set = {str(pid) for pid in selected_ids}
            with self._lock:
                to_push = [
                    p.model_copy(update={"selected": True})
                    for p in self._proposals
                    if p.id in id_set
                ]
                if not to_push:
                    return _err("Les créneaux sélectionnés ne sont plus disponibles. Relance une génération.")

                tz = self._config.get_zoneinfo()
                synced_google = False
                created: list[Any] = []
                if self._google_service.is_authenticated():
                    try:
                        created = self._google_service.create_events_batch(
                            to_push,
                            calendar_id=self._config.google_target_calendar_id,
                            only_selected=True,
                        )
                        synced_google = True
                    except Exception as exc:
                        logger.warning("Synchro Google Calendar indisponible lors de confirm_proposals (%s) — confirmation locale conservée.", exc)

                pushed_ids = {p.id for p in to_push}

                # Persistance locale autonome (status = "confirmed")
                existing_local = list(self._config.local_confirmed_events)
                existing_keys = {
                    (e.title.strip().lower(), e.start_iso[:16], e.end_iso[:16])
                    for e in existing_local
                }
                confirmed_orig_norms = set()
                for idx_prop, prop in enumerate(to_push):
                    s_iso = prop.start.astimezone(tz).isoformat()
                    e_iso = prop.end.astimezone(tz).isoformat()
                    key = (prop.title.strip().lower(), s_iso[:16], e_iso[:16])
                    gcal_id: str | None = None
                    if synced_google and idx_prop < len(created) and isinstance(created[idx_prop], dict):
                        raw_gid = str(created[idx_prop].get("id") or "").strip()
                        gcal_id = raw_gid or None
                    if key not in existing_keys:
                        existing_keys.add(key)
                        matched_todo_for_prop = next(
                            (
                                t
                                for t in self._config.todo_tasks
                                if (prop.task_id and t.id == prop.task_id)
                                or (prop.original_task and t.raw_text.strip().lower() == prop.original_task.strip().lower())
                            ),
                            None,
                        )
                        existing_local.append(
                            LocalConfirmedEvent(
                                title=prop.title,
                                start_iso=s_iso,
                                end_iso=e_iso,
                                description=prop.description or prop.rationale or "",
                                category=prop.category or "personnel",
                                status="confirmed",
                                synced_google=synced_google,
                                google_event_id=gcal_id,
                                google_calendar_id=self._config.google_target_calendar_id if synced_google else None,
                                task_id=prop.task_id or (matched_todo_for_prop.id if matched_todo_for_prop else None),
                                original_task_text=prop.original_task or prop.title,
                                original_duration_minutes=(
                                    matched_todo_for_prop.duration_minutes
                                    if matched_todo_for_prop and matched_todo_for_prop.duration_minutes
                                    else prop.duration_minutes
                                ),
                                original_due_date=(
                                    matched_todo_for_prop.due_date if matched_todo_for_prop else None
                                ),
                                original_importance=(
                                    matched_todo_for_prop.importance if matched_todo_for_prop else "normal"
                                ),
                                placed_minutes=prop.duration_minutes,
                            )
                        )
                    if prop.original_task:
                        confirmed_orig_norms.add(prop.original_task.strip().lower())

                remaining_todo = [
                    t
                    for t in self._config.todo_tasks
                    if t.raw_text.strip().lower() not in confirmed_orig_norms
                ]
                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "local_confirmed_events": existing_local,
                            "todo_tasks": remaining_todo,
                        }
                    )
                )

                # Nettoyage automatique des tâches vocales validées dans SmartPlanner Inbox
                inbox_ids_to_delete: set[str] = set()
                for prop in to_push:
                    inbox_ids_to_delete.update(self._proposal_inbox_event_ids.pop(prop.id, set()))
                    orig_norm = prop.original_task.strip().lower()
                    for inbox_item in self._voice_inbox_tasks:
                        raw_txt = str(inbox_item.get("raw_text", "")).strip().lower()
                        eid = str(inbox_item.get("event_id", "")).strip()
                        if eid and orig_norm and (orig_norm == raw_txt or orig_norm in raw_txt or raw_txt in orig_norm):
                            inbox_ids_to_delete.add(eid)

                cleaned_inbox_ids: list[str] = []
                if synced_google and self._voice_inbox_calendar_id and inbox_ids_to_delete:
                    for eid in sorted(inbox_ids_to_delete):
                        try:
                            if self._google_service.delete_event(self._voice_inbox_calendar_id, eid):
                                cleaned_inbox_ids.append(eid)
                        except Exception as exc:
                            logger.warning("Impossible de nettoyer l'événement vocal %s : %s", eid, exc)

                self._proposals = [p for p in self._proposals if p.id not in pushed_ids]
                if synced_google:
                    agenda = self._sync_events_internal()
                else:
                    self._events = self._merge_local_confirmed_events(self._events, tz)
                    agenda = self._build_agenda_payload()

                return _ok(
                    {
                        "pushed_count": len(created) if synced_google else len(to_push),
                        "confirmed_count": len(to_push),
                        "synced_google": synced_google,
                        "status": "confirmed",
                        "cleaned_inbox_count": len(cleaned_inbox_ids),
                        "cleaned_inbox_event_ids": cleaned_inbox_ids,
                        "remaining_proposals": [_serialize_proposal(p) for p in self._proposals],
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de confirm_proposals")
            return _err(f"Erreur lors de la validation du créneau : {exc}")

    def get_free_gaps(self, date_iso: str = "") -> dict[str, Any]:
        """Retourne les créneaux libres (>= 20 min) via la source de vérité unique `compute_free_gaps`."""
        try:
            with self._lock:
                tz = self._config.get_zoneinfo()
                now_local = datetime.now(tz)
                clean_date = str(date_iso or "").strip()
                if clean_date:
                    target_day = datetime.fromisoformat(clean_date[:10]).date()
                    gaps = compute_free_gaps_for_day(
                        target_day,
                        events=self._events,
                        config=self._config,
                        proposals=self._proposals,
                        now=now_local,
                        transvilles_service=self._transvilles_service,
                        round_start=True,
                    )
                else:
                    gaps = compute_free_gaps(
                        events=self._events,
                        config=self._config,
                        window_start=now_local,
                        window_end=now_local + timedelta(days=self._config.scheduling.horizon_days),
                        proposals=self._proposals,
                        transvilles_service=self._transvilles_service,
                        round_start=True,
                    )
                return _ok(
                    {
                        "free_gaps": [
                            {
                                "slot_id": g.slot_id,
                                "date_iso": g.start.astimezone(tz).date().isoformat(),
                                "day_label": format_french_day_label(g.start.astimezone(tz)),
                                "start_iso": g.start.astimezone(tz).isoformat(),
                                "end_iso": g.end.astimezone(tz).isoformat(),
                                "time_label": f"{g.start.astimezone(tz).strftime('%H:%M')} - {g.end.astimezone(tz).strftime('%H:%M')}",
                                "duration_minutes": g.duration_minutes,
                                "duration_label": f"{_format_duration_fr(g.duration_minutes)} libres",
                            }
                            for g in gaps
                        ]
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de get_free_gaps")
            return _err(f"Impossible de calculer les créneaux libres : {exc}")

    def create_task_or_fixed_event(self, task_payload: dict[str, Any]) -> dict[str, Any]:
        """Crée soit un événement confirmé (si titre avec jour + heure/plage ex. 'valrob 13h30-17h', 'jeudi à 18h45'),
        soit une tâche normale dans `todo_tasks`.
        """
        try:
            if not isinstance(task_payload, dict):
                return _err("Saisie invalide.")
            raw_text = str(task_payload.get("raw_text") or task_payload.get("title") or "").strip()
            if not raw_text:
                return _err("Le titre est vide.")

            with self._lock:
                tz = self._config.get_zoneinfo()
                now_local = datetime.now(tz)
                parsed = parse_french_datetime(raw_text, now=now_local, profile_id=self._config.profile_id)

                if parsed.is_fixed_event and parsed.start is not None and parsed.end is not None:
                    start_dt = parsed.start.astimezone(tz)
                    end_dt = parsed.end.astimezone(tz)
                    synced_google = False
                    google_event_id: str | None = None
                    if self._google_service.is_authenticated():
                        try:
                            ev_for_gcal = ValidatedProposedEvent(
                                title=parsed.title,
                                description="Événement créé automatiquement depuis la saisie.",
                                start=start_dt,
                                end=end_dt,
                                slot_id="FIXED_EVENT",
                                original_task=raw_text,
                                rationale="Horaire exact détecté dans la saisie.",
                                category="personnel",
                                selected=True,
                            )
                            created_fixed = self._google_service.create_events_batch(
                                [ev_for_gcal],
                                calendar_id=self._config.google_target_calendar_id,
                                only_selected=True,
                            )
                            synced_google = True
                            if created_fixed and isinstance(created_fixed[0], dict):
                                google_event_id = str(created_fixed[0].get("id") or "").strip() or None
                        except Exception as exc:
                            logger.warning("Synchro Google ignorée lors de create_task_or_fixed_event : %s", exc)

                    loc_ev = LocalConfirmedEvent(
                        title=parsed.title,
                        start_iso=start_dt.isoformat(),
                        end_iso=end_dt.isoformat(),
                        description="Événement à horaire fixe.",
                        category="personnel",
                        status="confirmed",
                        synced_google=synced_google,
                        google_event_id=google_event_id,
                        google_calendar_id=self._config.google_target_calendar_id if synced_google else None,
                        task_id=None,
                        original_task_text=raw_text,
                        placed_minutes=parsed.duration_minutes or int((end_dt - start_dt).total_seconds() // 60),
                    )
                    updated_local = [*list(self._config.local_confirmed_events), loc_ev]
                    self._config = self._config_manager.save(
                        self._config.model_copy(update={"local_confirmed_events": updated_local})
                    )
                    if synced_google:
                        agenda = self._sync_events_internal()
                    else:
                        self._events = self._merge_local_confirmed_events(self._events, tz)
                        agenda = self._build_agenda_payload()

                    day_lbl = format_french_day_label(start_dt).lower()
                    return _ok(
                        {
                            "created_as": "event",
                            "event": loc_ev.model_dump(mode="json"),
                            "message": f"Événement « {parsed.title} » ajouté {day_lbl} ({start_dt.strftime('%H:%M')}–{end_dt.strftime('%H:%M')}).",
                            "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                            "agenda": agenda,
                        }
                    )

                # Sinon : créer une tâche normale (avec échéance auto si détectée)
                task_data = dict(task_payload)
                if parsed.deadline_date_iso and not task_data.get("due_date"):
                    task_data["due_date"] = parsed.deadline_date_iso
                cleaned_tasks, _ = self._parse_tasks_payload([task_data])
                if not cleaned_tasks:
                    return _err("Tâche invalide.")
                new_task = cleaned_tasks[0]
                updated_todos = [*list(self._config.todo_tasks), new_task]
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"todo_tasks": updated_todos})
                )
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "created_as": "task",
                        "task": new_task.model_dump(mode="json"),
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de create_task_or_fixed_event")
            return _err(f"Impossible d'enregistrer cette saisie : {exc}")

    def assign_task_to_free_slot(
        self,
        task_payload: Any,
        slot_start_iso: str,
        slot_end_iso: str = "",
        duration_minutes: int | None = None,
        allow_overflow: bool = False,
    ) -> dict[str, Any]:
        """Place directement une tâche dans un créneau libre (complet ou partiel avec durée restante conservée)."""
        try:
            raw_start = str(slot_start_iso or "").strip()
            if not raw_start:
                return _err("Créneau libre invalide.")

            with self._lock:
                tz = self._config.get_zoneinfo()
                start_dt = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
                start_dt = start_dt.replace(tzinfo=tz) if start_dt.tzinfo is None else start_dt.astimezone(tz)

                slot_end_dt: datetime | None = None
                if slot_end_iso and str(slot_end_iso).strip():
                    e_tmp = datetime.fromisoformat(str(slot_end_iso).strip().replace("Z", "+00:00"))
                    slot_end_dt = e_tmp.replace(tzinfo=tz) if e_tmp.tzinfo is None else e_tmp.astimezone(tz)

                task_id = ""
                title = ""
                task_description = ""
                task_total_dur = 30
                has_explicit_task_dur = False
                orig_due_date: str | None = None
                orig_importance: str = "normal"
                if isinstance(task_payload, dict):
                    task_id = str(task_payload.get("id") or "").strip()
                    title = str(task_payload.get("raw_text") or task_payload.get("title") or "").strip()
                    task_description = str(task_payload.get("description") or "").strip()
                    rem_val = task_payload.get("remaining_minutes")
                    if rem_val not in (None, "", 0):
                        task_total_dur = max(10, min(1440, int(rem_val)))
                        has_explicit_task_dur = True
                    elif task_payload.get("duration_minutes"):
                        task_total_dur = max(10, min(1440, int(task_payload["duration_minutes"])))
                        has_explicit_task_dur = True
                    orig_due_date = task_payload.get("due_date") or None
                    orig_importance = str(task_payload.get("importance") or "normal")
                else:
                    task_id = str(task_payload or "").strip()

                matched_todo = next(
                    (
                        t
                        for t in self._config.todo_tasks
                        if (task_id and t.id == task_id) or (title and t.raw_text.strip().lower() == title.lower())
                    ),
                    None,
                )
                if matched_todo is not None:
                    if not title:
                        title = matched_todo.raw_text
                    if not task_description and matched_todo.description:
                        task_description = matched_todo.description
                    if matched_todo.remaining_minutes and matched_todo.remaining_minutes > 0:
                        task_total_dur = matched_todo.remaining_minutes
                        has_explicit_task_dur = True
                    elif matched_todo.duration_minutes:
                        task_total_dur = matched_todo.duration_minutes
                        has_explicit_task_dur = True
                    task_id = matched_todo.id
                    orig_due_date = matched_todo.due_date or orig_due_date
                    orig_importance = matched_todo.importance

                if not title:
                    return _err("Tâche introuvable.")

                # Validation via la source de vérité unique `compute_free_gaps_for_day`
                requested_dur = (
                    max(10, min(480, int(duration_minutes)))
                    if duration_minutes not in (None, "", 0)
                    else task_total_dur
                )
                if allow_overflow:
                    # Placement libre demandé explicitement par l'utilisateur : pas de découpage forcé
                    placed_dur = requested_dur
                else:
                    day_gaps = compute_free_gaps_for_day(
                        start_dt.date(),
                        events=self._events,
                        config=self._config,
                        proposals=self._proposals,
                        now=None,
                        transvilles_service=self._transvilles_service,
                        round_start=False,
                    )
                    containing_gap = next(
                        (g for g in day_gaps if g.start.astimezone(tz) <= start_dt < g.end.astimezone(tz)),
                        None,
                    )
                    if containing_gap is None:
                        return _err("Ce créneau n'est plus libre.")

                    effective_slot_end = containing_gap.end.astimezone(tz)
                    if slot_end_dt is not None and slot_end_dt > start_dt:
                        effective_slot_end = min(effective_slot_end, slot_end_dt)

                    max_avail = int((effective_slot_end - start_dt).total_seconds() // 60)
                    if max_avail < 10:
                        return _err("Ce créneau est trop court pour placer une tâche.")

                    placed_dur = min(requested_dur, max_avail)
                end_dt = start_dt + timedelta(minutes=placed_dur)
                remaining_after = max(0, task_total_dur - placed_dur)

                event_location = ""
                event_desc = task_description or (
                    f"Session partielle ({placed_dur} min — reste {remaining_after} min)."
                    if remaining_after > 0
                    else "Placé dans un créneau libre."
                )

                synced_google = False
                google_event_id: str | None = None
                if self._google_service.is_authenticated():
                    try:
                        prop_for_gcal = ValidatedProposedEvent(
                            title=title,
                            description=event_desc,
                            start=start_dt,
                            end=end_dt,
                            slot_id="DIRECT_FREE_SLOT",
                            original_task=title,
                            task_id=task_id or None,
                            rationale=event_desc,
                            category="personnel",
                            selected=True,
                        )
                        created_slot = self._google_service.create_events_batch(
                            [prop_for_gcal],
                            calendar_id=self._config.google_target_calendar_id,
                            only_selected=True,
                        )
                        synced_google = True
                        if created_slot and isinstance(created_slot[0], dict):
                            google_event_id = str(created_slot[0].get("id") or "").strip() or None
                    except Exception as exc:
                        logger.warning("Synchro Google ignorée lors de assign_task_to_free_slot : %s", exc)

                loc_ev = LocalConfirmedEvent(
                    title=title,
                    start_iso=start_dt.isoformat(),
                    end_iso=end_dt.isoformat(),
                    description=event_desc,
                    location=event_location,
                    category="personnel",
                    status="confirmed",
                    synced_google=synced_google,
                    google_event_id=google_event_id,
                    google_calendar_id=self._config.google_target_calendar_id if synced_google else None,
                    task_id=task_id or None,
                    original_task_text=title,
                    original_duration_minutes=(
                        matched_todo.duration_minutes
                        if matched_todo and matched_todo.duration_minutes
                        else task_total_dur
                    ),
                    original_due_date=orig_due_date,
                    original_importance=orig_importance if orig_importance in ("high", "normal", "low") else "normal",
                    placed_minutes=placed_dur,
                )
                updated_local = list(self._config.local_confirmed_events)
                existing_loc_keys = {
                    (e.title.strip().lower(), e.start_iso[:16], e.end_iso[:16])
                    for e in updated_local
                }
                for cand_loc in (loc_ev,):
                    ck = (cand_loc.title.strip().lower(), cand_loc.start_iso[:16], cand_loc.end_iso[:16])
                    if ck not in existing_loc_keys:
                        existing_loc_keys.add(ck)
                        updated_local.append(cand_loc)

                # Si placement partiel : garder la tâche dans la liste avec la durée restante !
                if remaining_after > 0:
                    updated_todos: list[TaskItem] = []
                    found_in_todos = False
                    for t in self._config.todo_tasks:
                        if (task_id and t.id == task_id) or t.raw_text.strip().lower() == title.lower():
                            found_in_todos = True
                            updated_todos.append(
                                t.model_copy(
                                    update={
                                        "remaining_minutes": remaining_after,
                                        "status": "pending",
                                        "completed": False,
                                    }
                                )
                            )
                        else:
                            updated_todos.append(t)
                    if not found_in_todos:
                        updated_todos.append(
                            TaskItem(
                                id=task_id or TaskItem(raw_text=title).id,
                                raw_text=title,
                                duration_minutes=task_total_dur,
                                remaining_minutes=remaining_after,
                                due_date=orig_due_date,
                                importance=orig_importance if orig_importance in ("high", "normal", "low") else "normal",
                                status="pending",
                                completed=False,
                            )
                        )
                    remaining_todo = updated_todos
                else:
                    remaining_todo = [
                        t
                        for t in self._config.todo_tasks
                        if not ((task_id and t.id == task_id) or t.raw_text.strip().lower() == title.lower())
                    ]

                self._proposals = [
                    p for p in self._proposals if p.original_task.strip().lower() != title.lower()
                ]
                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "local_confirmed_events": updated_local,
                            "todo_tasks": remaining_todo,
                        }
                    )
                )

                if synced_google:
                    agenda = self._sync_events_internal()
                else:
                    self._events = self._merge_local_confirmed_events(self._events, tz)
                    agenda = self._build_agenda_payload()

                day_name = format_french_day_label(start_dt).split()[0].lower()
                toast_label = f"Placé {day_name} {start_dt.strftime('%H:%M')}–{end_dt.strftime('%H:%M')}"
                return _ok(
                    {
                        "placed_event": loc_ev.model_dump(mode="json"),
                        "placed_minutes": placed_dur,
                        "remaining_minutes": remaining_after,
                        "toast_label": toast_label,
                        "synced_google": synced_google,
                        "status": "confirmed",
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "remaining_proposals": [_serialize_proposal(p) for p in self._proposals],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de assign_task_to_free_slot")
            return _err(f"Impossible de placer la tâche sur ce créneau libre : {exc}")

    def _remove_placed_event_internal(
        self,
        clean_id: str,
        *,
        delete_on_google: bool = True,
    ) -> tuple[LocalConfirmedEvent | None, CalendarEvent | None, list[LocalConfirmedEvent]]:
        """Supprime un événement local/Google dans `local_confirmed_events`, `self._events` et Google Calendar."""
        loc_target = next(
            (
                e
                for e in self._config.local_confirmed_events
                if e.id == clean_id or (e.google_event_id and e.google_event_id == clean_id)
            ),
            None,
        )
        ev_target = next((e for e in self._events if e.id == clean_id), None)
        if ev_target is None and loc_target is not None and loc_target.google_event_id:
            ev_target = next((e for e in self._events if e.id == loc_target.google_event_id), None)

        ids_to_remove: set[str] = {clean_id}
        google_deletes: list[tuple[str, str]] = []
        seen_gcal: set[tuple[str, str]] = set()

        def _queue_gcal_delete(cal_id: str | None, gcal_id: str | None) -> None:
            gid = str(gcal_id or "").strip()
            if not gid:
                return
            cid = str(cal_id or self._config.google_target_calendar_id or "primary").strip()
            key = (cid, gid)
            if key not in seen_gcal:
                seen_gcal.add(key)
                google_deletes.append(key)

        if loc_target is not None:
            ids_to_remove.add(loc_target.id)
            if loc_target.google_event_id:
                ids_to_remove.add(loc_target.google_event_id)
                _queue_gcal_delete(loc_target.google_calendar_id, loc_target.google_event_id)
        if ev_target is not None:
            ids_to_remove.add(ev_target.id)
            if loc_target is None and ev_target.source in (EventSource.GOOGLE_PERSONAL, EventSource.CONSTRAINT):
                if ev_target.calendar_id and not ev_target.id.startswith("constraint-"):
                    _queue_gcal_delete(ev_target.calendar_id, ev_target.id)

        if delete_on_google and google_deletes and self._google_service.is_authenticated():
            for cal_id, gid in google_deletes:
                try:
                    self._google_service.delete_event(cal_id, gid)
                except Exception as exc:
                    logger.warning("Suppression Google ignorée pour %s : %s", gid, exc)

        updated_local = [
            e
            for e in self._config.local_confirmed_events
            if e.id not in ids_to_remove and (not e.google_event_id or e.google_event_id not in ids_to_remove)
        ]
        self._events = [e for e in self._events if e.id not in ids_to_remove]
        self._raw_events = [e for e in self._raw_events if e.id not in ids_to_remove]
        return loc_target, ev_target, updated_local

    def return_placed_task_to_list(self, event_id: str) -> dict[str, Any]:
        """Supprime un placement confirmé, libère son créneau et remet la tâche d'origine en attente dans la liste."""
        try:
            clean_id = str(event_id or "").strip()
            if not clean_id:
                return _err("Placement introuvable.")

            with self._lock:
                loc_target, ev_target, updated_local = self._remove_placed_event_internal(
                    clean_id,
                    delete_on_google=True,
                )
                if loc_target is None and ev_target is None:
                    return _err("Placement introuvable dans le planning.")

                orig_title = (
                    (loc_target.original_task_text or loc_target.title)
                    if loc_target is not None
                    else ev_target.title  # type: ignore[union-attr]
                )
                placed_dur = (
                    loc_target.placed_minutes
                    if (loc_target is not None and loc_target.placed_minutes)
                    else (ev_target.duration_minutes if ev_target is not None else 30)
                )
                orig_dur = (
                    loc_target.original_duration_minutes
                    if (loc_target is not None and loc_target.original_duration_minutes)
                    else placed_dur
                )
                orig_due = loc_target.original_due_date if loc_target is not None else None
                orig_imp = loc_target.original_importance if loc_target is not None else "normal"
                linked_tid = loc_target.task_id if loc_target is not None else None

                # Restaurer dans todo_tasks (en ajoutant placed_dur si la tâche était encore partiellement en liste)
                updated_todos = list(self._config.todo_tasks)
                matched_idx = next(
                    (
                        idx
                        for idx, t in enumerate(updated_todos)
                        if (linked_tid and t.id == linked_tid)
                        or t.raw_text.strip().lower() == orig_title.strip().lower()
                    ),
                    None,
                )
                if matched_idx is not None:
                    existing_t = updated_todos[matched_idx]
                    prev_rem = existing_t.remaining_minutes if existing_t.remaining_minutes is not None else (existing_t.duration_minutes or 0)
                    restored_rem = prev_rem + placed_dur
                    base_dur = existing_t.duration_minutes or orig_dur or restored_rem
                    updated_todos[matched_idx] = existing_t.model_copy(
                        update={
                            "raw_text": orig_title,
                            "duration_minutes": max(base_dur, restored_rem),
                            "remaining_minutes": None if restored_rem >= base_dur else restored_rem,
                            "due_date": orig_due or existing_t.due_date,
                            "status": "pending",
                            "completed": False,
                        }
                    )
                else:
                    task_kwargs: dict[str, Any] = {
                        "raw_text": orig_title,
                        "duration_minutes": max(10, int(orig_dur or 30)),
                        "remaining_minutes": None,
                        "due_date": orig_due,
                        "importance": orig_imp,
                        "status": "pending",
                        "completed": False,
                    }
                    if linked_tid:
                        task_kwargs["id"] = linked_tid
                    updated_todos.append(TaskItem(**task_kwargs))

                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "local_confirmed_events": updated_local,
                            "todo_tasks": updated_todos,
                        }
                    )
                )
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "returned_title": orig_title,
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de return_placed_task_to_list")
            return _err(f"Impossible de remettre la tâche dans la liste : {exc}")

    def complete_placed_task(self, event_id: str) -> dict[str, Any]:
        """Marque une tâche placée comme terminée (`done`) sans la replanifier."""
        try:
            clean_id = str(event_id or "").strip()
            if not clean_id:
                return _err("Placement introuvable.")

            with self._lock:
                loc_target, ev_target, updated_local = self._remove_placed_event_internal(
                    clean_id,
                    delete_on_google=False,
                )
                if loc_target is None and ev_target is None:
                    return _err("Placement introuvable.")

                title = loc_target.title if loc_target is not None else ev_target.title  # type: ignore[union-attr]
                linked_tid = loc_target.task_id if loc_target is not None else None
                prev_todos = list(self._config.todo_tasks)
                updated_todos = [
                    t.model_copy(update={"completed": True, "status": "done", "remaining_minutes": 0})
                    if ((linked_tid and t.id == linked_tid) or t.raw_text.strip().lower() == title.strip().lower())
                    else t
                    for t in prev_todos
                ]
                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "local_confirmed_events": updated_local,
                            "todo_tasks": updated_todos,
                        }
                    )
                )
                self._push_tasks_diff_to_api(prev_todos, list(self._config.todo_tasks))
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "completed_title": title,
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de complete_placed_task")
            return _err(f"Impossible de marquer la tâche comme terminée : {exc}")

    def delete_placed_event(self, event_id: str) -> dict[str, Any]:
        """Supprime définitivement un placement confirmé et libère son créneau sans remettre la tâche en liste."""
        try:
            clean_id = str(event_id or "").strip()
            if not clean_id:
                return _err("Événement introuvable.")

            with self._lock:
                _loc_del, _ev_del, updated_local = self._remove_placed_event_internal(
                    clean_id,
                    delete_on_google=True,
                )
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"local_confirmed_events": updated_local})
                )
                agenda = self._build_agenda_payload()
                return _ok({"deleted_id": clean_id, "agenda": agenda})
        except Exception as exc:
            logger.exception("Erreur lors de delete_placed_event")
            return _err(f"Impossible de supprimer ce bloc : {exc}")

    def edit_placed_event_time(
        self,
        event_id: str,
        new_start_iso: str,
        new_end_iso: str = "",
    ) -> dict[str, Any]:
        """Modifie l'horaire d'un placement confirmé sur place (sans duplication)."""
        try:
            clean_id = str(event_id or "").strip()
            raw_start = str(new_start_iso or "").strip()
            if not clean_id or not raw_start:
                return _err("Horaire invalide.")

            with self._lock:
                tz = self._config.get_zoneinfo()
                loc_target = next((e for e in self._config.local_confirmed_events if e.id == clean_id), None)
                ev_target = next((e for e in self._events if e.id == clean_id), None)
                if loc_target is None and ev_target is None:
                    return _err("Placement introuvable.")

                prev_start_iso = loc_target.start_iso if loc_target is not None else ev_target.start.astimezone(tz).isoformat()  # type: ignore[union-attr]
                prev_end_iso = loc_target.end_iso if loc_target is not None else ev_target.end.astimezone(tz).isoformat()  # type: ignore[union-attr]
                prev_s = datetime.fromisoformat(prev_start_iso.replace("Z", "+00:00"))
                prev_e = datetime.fromisoformat(prev_end_iso.replace("Z", "+00:00"))
                prev_dur = max(10, int((prev_e - prev_s).total_seconds() // 60))

                new_s = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
                new_s = new_s.replace(tzinfo=tz) if new_s.tzinfo is None else new_s.astimezone(tz)
                if new_end_iso and str(new_end_iso).strip():
                    new_e = datetime.fromisoformat(str(new_end_iso).strip().replace("Z", "+00:00"))
                    new_e = new_e.replace(tzinfo=tz) if new_e.tzinfo is None else new_e.astimezone(tz)
                else:
                    new_e = new_s + timedelta(minutes=prev_dur)
                if new_e <= new_s:
                    return _err("L'heure de fin doit être postérieure à l'heure de début.")

                new_dur = int((new_e - new_s).total_seconds() // 60)
                if loc_target is not None and loc_target.google_event_id and self._google_service.is_authenticated():
                    try:
                        self._google_service.update_event(
                            loc_target.google_calendar_id or self._config.google_target_calendar_id,
                            loc_target.google_event_id,
                            start=new_s,
                            end=new_e,
                            title=loc_target.title,
                            description=loc_target.description,
                        )
                    except Exception as exc:
                        logger.warning("Mise à jour Google ignorée lors de edit_placed_event_time : %s", exc)
                if loc_target is not None:
                    updated_loc = loc_target.model_copy(
                        update={
                            "start_iso": new_s.isoformat(),
                            "end_iso": new_e.isoformat(),
                            "placed_minutes": new_dur,
                        }
                    )
                    updated_locals = [
                        updated_loc if e.id == clean_id else e
                        for e in self._config.local_confirmed_events
                    ]
                else:
                    updated_loc = LocalConfirmedEvent(
                        id=clean_id,
                        title=ev_target.title,  # type: ignore[union-attr]
                        start_iso=new_s.isoformat(),
                        end_iso=new_e.isoformat(),
                        description=ev_target.description or "",  # type: ignore[union-attr]
                        status="confirmed",
                        placed_minutes=new_dur,
                    )
                    updated_locals = [*list(self._config.local_confirmed_events), updated_loc]

                self._events = [e for e in self._events if e.id != clean_id]
                self._raw_events = [e for e in self._raw_events if e.id != clean_id]
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"local_confirmed_events": updated_locals})
                )
                self._events = self._merge_local_confirmed_events(self._events, tz)
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "event_id": clean_id,
                        "previous_start_iso": prev_start_iso,
                        "previous_end_iso": prev_end_iso,
                        "start_iso": new_s.isoformat(),
                        "end_iso": new_e.isoformat(),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de edit_placed_event_time")
            return _err(f"Impossible de modifier l'horaire : {exc}")

    def reject_proposal(self, proposal_id: str) -> dict[str, Any]:
        """Refuse une proposition IA : libère le créneau et remet la tâche d'origine dans la liste."""
        try:
            clean_id = str(proposal_id or "").strip()
            if not clean_id:
                return _err("Proposition introuvable.")

            with self._lock:
                target_prop = next((p for p in self._proposals if p.id == clean_id), None)
                if target_prop is None:
                    return _err("Proposition introuvable.")

                self._proposals = [p for p in self._proposals if p.id != clean_id]
                orig_title = (target_prop.original_task or target_prop.title).strip()
                updated_todos = list(self._config.todo_tasks)
                already_in_list = any(
                    (target_prop.task_id and t.id == target_prop.task_id)
                    or t.raw_text.strip().lower() == orig_title.lower()
                    for t in updated_todos
                    if not t.completed
                )
                if not already_in_list and orig_title:
                    t_kwargs: dict[str, Any] = {
                        "raw_text": orig_title,
                        "duration_minutes": max(10, target_prop.duration_minutes),
                        "status": "pending",
                        "completed": False,
                    }
                    if target_prop.task_id:
                        t_kwargs["id"] = target_prop.task_id
                    updated_todos.append(TaskItem(**t_kwargs))
                    self._config = self._config_manager.save(
                        self._config.model_copy(update={"todo_tasks": updated_todos})
                    )

                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "rejected_title": orig_title,
                        "remaining_proposals": [_serialize_proposal(p) for p in self._proposals],
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de reject_proposal")
            return _err(f"Impossible de refuser cette proposition : {exc}")

    def set_work_intensity(self, intensity: str) -> dict[str, Any]:
        """Enregistre le rythme hebdomadaire (`relax`, `balanced`, `productive`) dans `config.json`."""
        try:
            with self._lock:
                updated = AppConfig.model_validate(
                    {**self._config.model_dump(mode="python"), "work_intensity": intensity}
                )
                self._config = self._config_manager.save(updated)
                return _ok(
                    {
                        "work_intensity": self._config.work_intensity,
                        "config": self._config.model_dump(mode="json"),
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de set_work_intensity")
            return _err(f"Impossible de modifier le rythme hebdomadaire : {exc}")

    def postpone_task(
        self,
        item_id: str,
        item_kind: str = "proposal",
        payload: dict[str, Any] | None = None,
        target_slot_start_iso: str = "",
        target_duration_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Déplace (sans jamais dupliquer) un placement vers le prochain créneau compatible ou un trou choisi.

        - Un report déclenché sur un bloc confirmé déplace ce même bloc en statut confirmé (jamais de doublon en proposition).
        - Respecte la deadline : jamais après l'échéance ; renvoie une erreur claire si aucun créneau n'existe avant.
        - Le libellé « créneau manqué » n'est utilisé que si la fin du créneau est réellement passée.
        """
        try:
            clean_id = str(item_id or "").strip()
            kind = str(item_kind or "proposal").strip().lower()
            extra = payload if isinstance(payload, dict) else {}
            chosen_start_raw = str(target_slot_start_iso or extra.get("target_slot_start_iso") or "").strip()

            with self._lock:
                tz = self._config.get_zoneinfo()
                now_local = datetime.now(tz)
                if not self._has_synced_once:
                    self._sync_events_internal()

                title = ""
                original_task = ""
                duration_minutes = 60
                missed_start: datetime | None = None
                missed_end: datetime | None = None
                category = "personnel"
                linked_task_id: str | None = None
                deadline_dt: datetime | None = None
                other_proposals = list(self._proposals)
                loc_target: LocalConfirmedEvent | None = None
                target_prop: ValidatedProposedEvent | None = None

                if kind == "proposal":
                    target_prop = next((p for p in self._proposals if p.id == clean_id), None)
                    if target_prop is None:
                        return _err("Ce créneau proposé est introuvable.")
                    title = target_prop.title
                    original_task = target_prop.original_task or target_prop.title
                    duration_minutes = target_prop.duration_minutes
                    missed_start = target_prop.start.astimezone(tz)
                    missed_end = target_prop.end.astimezone(tz)
                    category = target_prop.category
                    linked_task_id = target_prop.task_id
                    other_proposals = [p for p in self._proposals if p.id != clean_id]
                else:
                    loc_target = next((e for e in self._config.local_confirmed_events if e.id == clean_id), None)
                    target_ev = next((e for e in self._events if e.id == clean_id), None)
                    if loc_target is not None:
                        title = loc_target.title
                        original_task = loc_target.original_task_text or loc_target.title
                        linked_task_id = loc_target.task_id
                        category = loc_target.category
                        missed_start = datetime.fromisoformat(loc_target.start_iso.replace("Z", "+00:00"))
                        missed_start = missed_start.replace(tzinfo=tz) if missed_start.tzinfo is None else missed_start.astimezone(tz)
                        missed_end = datetime.fromisoformat(loc_target.end_iso.replace("Z", "+00:00"))
                        missed_end = missed_end.replace(tzinfo=tz) if missed_end.tzinfo is None else missed_end.astimezone(tz)
                        duration_minutes = max(10, int((missed_end - missed_start).total_seconds() // 60))
                        if loc_target.original_due_date:
                            try:
                                d_due = datetime.fromisoformat(loc_target.original_due_date[:10]).date()
                                deadline_dt = datetime.combine(d_due, time(21, 30), tzinfo=tz)
                            except ValueError:
                                deadline_dt = None
                    elif target_ev is not None:
                        title = target_ev.title
                        original_task = target_ev.title
                        duration_minutes = target_ev.duration_minutes
                        missed_start = target_ev.start.astimezone(tz)
                        missed_end = target_ev.end.astimezone(tz)
                    elif extra.get("title") and extra.get("start_iso") and extra.get("end_iso"):
                        title = str(extra["title"]).strip()
                        original_task = title
                        missed_start = datetime.fromisoformat(str(extra["start_iso"]).replace("Z", "+00:00"))
                        missed_start = missed_start.replace(tzinfo=tz) if missed_start.tzinfo is None else missed_start.astimezone(tz)
                        missed_end = datetime.fromisoformat(str(extra["end_iso"]).replace("Z", "+00:00"))
                        missed_end = missed_end.replace(tzinfo=tz) if missed_end.tzinfo is None else missed_end.astimezone(tz)
                        duration_minutes = max(10, int((missed_end - missed_start).total_seconds() // 60))
                    else:
                        return _err("Événement à reporter introuvable dans le planning.")

                # Résoudre la deadline depuis todo_tasks ou le texte si non déjà définie
                if deadline_dt is None:
                    matched_todo = next(
                        (
                            t
                            for t in self._config.todo_tasks
                            if (linked_task_id and t.id == linked_task_id)
                            or t.raw_text.strip().lower() == original_task.strip().lower()
                        ),
                        None,
                    )
                    if matched_todo is not None and matched_todo.due_date:
                        try:
                            d_due = datetime.fromisoformat(matched_todo.due_date[:10]).date()
                            deadline_dt = datetime.combine(d_due, time(21, 30), tzinfo=tz)
                        except ValueError:
                            deadline_dt = None
                    if deadline_dt is None:
                        parsed_dl = parse_french_datetime(original_task or title, now=now_local)
                        if parsed_dl.deadline is not None:
                            deadline_dt = parsed_dl.deadline.astimezone(tz)

                prev_start_iso = missed_start.isoformat()
                prev_end_iso = missed_end.isoformat()
                is_truly_missed = missed_end <= now_local
                origin_label = format_french_day_label(missed_start).lower()
                origin_desc = (
                    f"Reporté après le créneau manqué du {origin_label} ({missed_start.strftime('%H:%M')}–{missed_end.strftime('%H:%M')})."
                    if is_truly_missed
                    else f"Reporté depuis {origin_label} {missed_start.strftime('%H:%M')}."
                )

                # Exclure le placement lui-même des événements existants pour calculer sa nouvelle position
                events_without_self = [e for e in self._events if e.id != clean_id]

                eff_dur = duration_minutes
                if chosen_start_raw:
                    # Mode « Choisir… » : placement direct dans le créneau libre choisi (ajusté si le trou est plus court)
                    new_s = datetime.fromisoformat(chosen_start_raw.replace("Z", "+00:00"))
                    new_s = new_s.replace(tzinfo=tz) if new_s.tzinfo is None else new_s.astimezone(tz)
                    explicit_dur = (
                        max(10, min(480, int(target_duration_minutes)))
                        if target_duration_minutes not in (None, "", 0)
                        else None
                    )
                    day_gaps = compute_free_gaps_for_day(
                        new_s.date(),
                        events=events_without_self,
                        config=self._config,
                        proposals=other_proposals,
                        now=None,
                        transvilles_service=self._transvilles_service,
                        round_start=False,
                    )
                    containing_gap = next(
                        (g for g in day_gaps if g.start.astimezone(tz) <= new_s < g.end.astimezone(tz)),
                        None,
                    )
                    if containing_gap is not None:
                        avail_min = int((containing_gap.end.astimezone(tz) - new_s).total_seconds() // 60)
                        if explicit_dur is not None:
                            eff_dur = explicit_dur
                        elif duration_minutes <= avail_min:
                            eff_dur = duration_minutes
                        else:
                            eff_dur = max(10, avail_min)
                        new_slot_id = containing_gap.slot_id
                    elif explicit_dur is not None:
                        eff_dur = explicit_dur
                        new_slot_id = "MANUAL_MOVE"
                    else:
                        return _err("Le créneau choisi n'est pas libre.")

                    new_e = new_s + timedelta(minutes=eff_dur)
                    if deadline_dt is not None and new_e > deadline_dt:
                        return _err(
                            f"Ce créneau dépasse l'échéance ({deadline_dt.strftime('%d/%m %H:%M')}) pour « {title} »."
                        )
                else:
                    # Mode « Prochain créneau compatible »
                    rescheduled, message = postpone_proposed_event(
                        title=title,
                        original_task=original_task,
                        duration_minutes=duration_minutes,
                        missed_start=missed_start,
                        missed_end=missed_end,
                        existing_events=events_without_self,
                        other_proposals=other_proposals,
                        config=self._config,
                        category=category,
                        task_id=linked_task_id,
                        deadline=deadline_dt,
                        transvilles_service=self._transvilles_service,
                        now=now_local,
                    )
                    if rescheduled is None:
                        return _err(message)
                    new_s = rescheduled.start.astimezone(tz)
                    new_e = rescheduled.end.astimezone(tz)
                    new_slot_id = rescheduled.slot_id

                new_day_lbl = format_french_day_label(new_s).lower()
                short_day = new_day_lbl.split()[0]
                toast_label = f"Reporté à {short_day} {new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}"

                if kind == "proposal":
                    moved_prop = target_prop.model_copy(  # type: ignore[union-attr]
                        update={
                            "start": new_s,
                            "end": new_e,
                            "slot_id": new_slot_id,
                            "description": origin_desc,
                            "rationale": f"Reporté au {new_day_lbl} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}).",
                        }
                    )
                    self._proposals = sorted(
                        other_proposals + [moved_prop],
                        key=lambda p: (p.start, p.end, p.title),
                    )
                    agenda = self._build_agenda_payload()
                    return _ok(
                        {
                            "postponed_event": _serialize_proposal(moved_prop),
                            "moved_id": moved_prop.id,
                            "moved_kind": "proposal",
                            "status": "proposed",
                            "previous_start_iso": prev_start_iso,
                            "previous_end_iso": prev_end_iso,
                            "toast_label": toast_label,
                            "proposed_events": [_serialize_proposal(p) for p in self._proposals],
                            "message": f"{toast_label} ({origin_desc})",
                            "agenda": agenda,
                        }
                    )

                # Placement confirmé : DÉPLACER sur place (jamais de doublon, statut reste "confirmed")
                if loc_target is not None and loc_target.google_event_id and self._google_service.is_authenticated():
                    try:
                        self._google_service.update_event(
                            loc_target.google_calendar_id or self._config.google_target_calendar_id,
                            loc_target.google_event_id,
                            start=new_s,
                            end=new_e,
                            title=loc_target.title,
                            description=origin_desc,
                        )
                    except Exception as exc:
                        logger.warning("Mise à jour Google ignorée lors de postpone_task : %s", exc)
                if loc_target is not None:
                    moved_loc = loc_target.model_copy(
                        update={
                            "start_iso": new_s.isoformat(),
                            "end_iso": new_e.isoformat(),
                            "description": origin_desc,
                            "placed_minutes": eff_dur,
                        }
                    )
                    updated_locals = [
                        moved_loc if e.id == clean_id else e
                        for e in self._config.local_confirmed_events
                    ]
                else:
                    moved_loc = LocalConfirmedEvent(
                        id=clean_id,
                        title=title,
                        start_iso=new_s.isoformat(),
                        end_iso=new_e.isoformat(),
                        description=origin_desc,
                        category=category,
                        status="confirmed",
                        task_id=linked_task_id,
                        original_task_text=original_task,
                        placed_minutes=duration_minutes,
                    )
                    updated_locals = [*list(self._config.local_confirmed_events), moved_loc]

                self._events = [e for e in self._events if e.id != clean_id]
                self._raw_events = [e for e in self._raw_events if e.id != clean_id]
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"local_confirmed_events": updated_locals})
                )
                self._events = self._merge_local_confirmed_events(self._events, tz)
                agenda = self._build_agenda_payload()

                return _ok(
                    {
                        "postponed_event": moved_loc.model_dump(mode="json"),
                        "moved_id": moved_loc.id,
                        "moved_kind": "event",
                        "status": "confirmed",
                        "previous_start_iso": prev_start_iso,
                        "previous_end_iso": prev_end_iso,
                        "toast_label": toast_label,
                        "proposed_events": [_serialize_proposal(p) for p in self._proposals],
                        "message": f"{toast_label} ({origin_desc})",
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de postpone_task")
            return _err(f"Erreur lors du report : {exc}")

    def advance_task(
        self,
        item_id: str,
        *,
        now_iso: str = "",
    ) -> dict[str, Any]:
        """Avance un créneau proposé vers le créneau libre compatible le plus tôt possible avant sa date actuelle."""
        try:
            clean_id = str(item_id or "").strip()
            with self._lock:
                if not self._has_synced_once:
                    self._sync_events_internal()

                target_prop = next((p for p in self._proposals if p.id == clean_id), None)
                if target_prop is None:
                    return _err("Ce créneau proposé est introuvable.")

                other_proposals = [p for p in self._proposals if p.id != clean_id]
                now_dt = (
                    datetime.fromisoformat(now_iso.strip().replace("Z", "+00:00"))
                    if now_iso and now_iso.strip()
                    else None
                )

                advanced, updated_others, message = advance_proposed_event(
                    title=target_prop.title,
                    original_task=target_prop.original_task or target_prop.title,
                    duration_minutes=target_prop.duration_minutes,
                    current_start=target_prop.start,
                    current_end=target_prop.end,
                    existing_events=self._events,
                    other_proposals=other_proposals,
                    config=self._config,
                    category=target_prop.category,
                    transvilles_service=self._transvilles_service,
                    now=now_dt,
                )
                if advanced is None:
                    return _err(message)

                next_proposals = sorted(
                    list(updated_others) + [advanced],
                    key=lambda p: (p.start, p.end, p.title),
                )
                self._proposals = next_proposals
                agenda = self._build_agenda_payload()

                return _ok(
                    {
                        "advanced_event": _serialize_proposal(advanced),
                        "proposed_events": [_serialize_proposal(p) for p in self._proposals],
                        "message": message,
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de advance_task")
            return _err(f"Erreur lors de l'avancement automatique : {exc}")

    def reschedule_proposal_manual(
        self,
        proposal_id: str,
        new_start_iso: str,
        duration_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Modifie manuellement la date et l'heure de début d'un créneau proposé."""
        try:
            clean_id = str(proposal_id or "").strip()
            raw_iso = str(new_start_iso or "").strip()
            if not raw_iso:
                return _err("Indique une date et une heure valides.")

            with self._lock:
                target_prop = next((p for p in self._proposals if p.id == clean_id), None)
                if target_prop is None:
                    return _err("Ce créneau proposé est introuvable.")

                tz = self._config.get_zoneinfo()
                new_start = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
                if new_start.tzinfo is None:
                    new_start = new_start.replace(tzinfo=tz)
                else:
                    new_start = new_start.astimezone(tz)

                dur_min = (
                    max(10, min(480, int(duration_minutes)))
                    if duration_minutes is not None
                    else target_prop.duration_minutes
                )
                new_end = new_start + timedelta(minutes=dur_min)

                # Détecter un éventuel conflit visuel sans bloquer le choix explicite de l'utilisatrice
                conflict_titles: list[str] = []
                for ev in self._events:
                    if ev.is_all_day or ev.is_holiday:
                        continue
                    e_s = ev.start.astimezone(tz)
                    e_e = ev.end.astimezone(tz)
                    if not (new_end <= e_s or new_start >= e_e):
                        conflict_titles.append(ev.title)
                for other in self._proposals:
                    if other.id == clean_id:
                        continue
                    if not (new_end <= other.start.astimezone(tz) or new_start >= other.end.astimezone(tz)):
                        conflict_titles.append(other.title)

                day_lbl = format_french_day_label(new_start).lower()
                warning_msg = (
                    f"Chevauchement détecté avec {', '.join(conflict_titles[:2])}."
                    if conflict_titles
                    else None
                )
                updated_prop = target_prop.model_copy(
                    update={
                        "start": new_start,
                        "end": new_end,
                        "rationale": f"Horaire ajusté manuellement au {day_lbl} ({new_start.strftime('%H:%M')}–{new_end.strftime('%H:%M')}).",
                        "warning": warning_msg,
                    }
                )
                self._proposals = sorted(
                    [updated_prop if p.id == clean_id else p for p in self._proposals],
                    key=lambda p: (p.start, p.end, p.title),
                )
                agenda = self._build_agenda_payload()

                return _ok(
                    {
                        "updated_event": _serialize_proposal(updated_prop),
                        "proposed_events": [_serialize_proposal(p) for p in self._proposals],
                        "message": f"« {updated_prop.title} » déplacé au {day_lbl} ({new_start.strftime('%H:%M')}–{new_end.strftime('%H:%M')}).",
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de reschedule_proposal_manual")
            return _err(f"Impossible de modifier l'horaire : {exc}")

    def add_impromptu_event(
        self,
        title: str,
        start_iso: str = "",
        end_iso: str = "",
        is_party: bool | None = None,
    ) -> dict[str, Any]:
        """Ajoute une soirée ou un imprévu en priorité absolue et décale automatiquement les tâches IA en conflit."""
        try:
            clean_title = str(title or "").strip()
            if not clean_title:
                return _err("Indique un titre pour la soirée ou l'imprévu.")

            with self._lock:
                if not self._has_synced_once:
                    self._sync_events_internal()

                tz = self._config.get_zoneinfo()
                start_dt = (
                    datetime.fromisoformat(start_iso.strip().replace("Z", "+00:00"))
                    if start_iso and start_iso.strip()
                    else None
                )
                end_dt = (
                    datetime.fromisoformat(end_iso.strip().replace("Z", "+00:00"))
                    if end_iso and end_iso.strip()
                    else None
                )
                if start_dt is not None and start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=tz)
                if end_dt is not None and end_dt.tzinfo is None:
                    end_dt = end_dt.replace(tzinfo=tz)
                if start_dt is not None and end_dt is not None and end_dt <= start_dt:
                    end_dt = end_dt + timedelta(days=1)

                new_event, updated_proposals, notices, unscheduled = add_impromptu_event_and_reschedule(
                    title=clean_title,
                    start=start_dt,
                    end=end_dt,
                    is_party=is_party,
                    existing_events=self._events,
                    existing_proposals=self._proposals,
                    config=self._config,
                    transvilles_service=self._transvilles_service,
                )

                synced_google = False
                google_event_id: str | None = None
                if self._google_service.is_authenticated():
                    try:
                        imp_for_gcal = ValidatedProposedEvent(
                            title=new_event.title,
                            description=new_event.description or "",
                            start=new_event.start.astimezone(tz),
                            end=new_event.end.astimezone(tz),
                            slot_id="IMPROMPTU",
                            original_task=new_event.title,
                            rationale="Ajouté depuis SmartPlanner.",
                            category="soiree" if is_party else "personnel",
                            selected=True,
                        )
                        created_imp = self._google_service.create_event(
                            imp_for_gcal,
                            calendar_id=self._config.google_target_calendar_id,
                            location=new_event.location,
                        )
                        synced_google = True
                        if isinstance(created_imp, dict):
                            google_event_id = str(created_imp.get("id") or "").strip() or None
                    except Exception as exc:
                        logger.warning("Synchro Google ignorée lors de add_impromptu_event : %s", exc)

                loc_imp = LocalConfirmedEvent(
                    title=new_event.title,
                    start_iso=new_event.start.astimezone(tz).isoformat(),
                    end_iso=new_event.end.astimezone(tz).isoformat(),
                    description=new_event.description or "",
                    location=new_event.location or "",
                    category="soiree" if is_party else "personnel",
                    status="confirmed",
                    synced_google=synced_google,
                    google_event_id=google_event_id,
                    google_calendar_id=self._config.google_target_calendar_id if synced_google else None,
                )
                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "local_confirmed_events": [*list(self._config.local_confirmed_events), loc_imp],
                        }
                    )
                )
                self._events = sorted(
                    list(self._events) + [new_event],
                    key=lambda e: (e.start, e.end, e.title),
                )
                self._proposals = list(updated_proposals)
                agenda = self._sync_events_internal() if synced_google else self._build_agenda_payload()

                return _ok(
                    {
                        "event": {
                            "id": new_event.id,
                            "title": new_event.title,
                            "start_iso": new_event.start.astimezone(tz).isoformat(),
                            "end_iso": new_event.end.astimezone(tz).isoformat(),
                            "synced_google": synced_google,
                            "google_event_id": google_event_id,
                        },
                        "synced_google": synced_google,
                        "proposed_events": [_serialize_proposal(p) for p in self._proposals],
                        "rescheduled_notices": notices,
                        "unscheduled_tasks": [u.model_dump(mode="json") for u in unscheduled],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de add_impromptu_event")
            return _err(f"Erreur lors de l'ajout de l'imprévu : {exc}")

    def sync_dynamic_rules(self, occurrence_ids: list[str] | None = None) -> dict[str, Any]:
        """Valide et synchronise les occurrences des tâches récurrentes dynamiques sur Google Calendar."""
        try:
            with self._lock:
                if not self._google_service.is_authenticated():
                    return _err("Connecte d'abord ton compte Google Calendar dans Réglages.")

                if not self._has_synced_once:
                    self._sync_events_internal()

                tz = self._config.get_zoneinfo()
                now_local = datetime.now(tz)
                id_filter = {str(oid) for oid in occurrence_ids} if occurrence_ids else None

                candidates = [
                    ev
                    for ev in self._dynamic_events
                    if ev.end > now_local and (id_filter is None or ev.id in id_filter)
                ]
                if not candidates:
                    return _err("Aucun créneau dynamique à synchroniser sur Google Calendar.")

                to_push = [
                    ValidatedProposedEvent(
                        id=ev.id,
                        title=ev.title,
                        description=ev.description or "",
                        start=ev.start,
                        end=ev.end,
                        slot_id="DYNAMIC",
                        original_task=ev.title,
                        rationale=ev.description or "Tâche récurrente dynamique SmartPlanner",
                        category="dynamic",
                        selected=True,
                    )
                    for ev in candidates
                ]

                created = self._google_service.create_events_batch(
                    to_push,
                    calendar_id=self._config.google_target_calendar_id,
                    only_selected=True,
                )
                agenda = self._sync_events_internal()

                return _ok(
                    {
                        "pushed_count": len(created),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de sync_dynamic_rules")
            return _err(f"Erreur lors de la synchronisation des tâches dynamiques : {exc}")

    def _campus_coords(self, _campus_or_loc: str | None) -> tuple[float, float] | None:
        if (
            self._config.transport.home_lat is not None
            and self._config.transport.home_lon is not None
        ):
            return (self._config.transport.home_lat, self._config.transport.home_lon)
        return None

    def optimize_groceries(
        self,
        items_list: list[Any],
        departure_mode: str = "auto",
    ) -> dict[str, Any]:
        """Trie la liste de courses par rayon et calcule la tournée multi-magasins optimale via IA."""
        try:
            if not isinstance(items_list, list):
                return _err("Liste d'articles invalide.")

            cleaned_items: list[GroceryItemInput] = []
            for raw in items_list:
                if not isinstance(raw, dict):
                    continue
                name = str(raw.get("name", "")).strip()
                store = str(raw.get("store", "")).strip()
                qty = str(raw.get("quantity", "")).strip()
                if name and store:
                    item_id = str(raw.get("id", "")).strip()
                    cleaned_items.append(
                        GroceryItemInput(
                            id=item_id or GroceryItemInput(name=name, store=store).id,
                            name=name,
                            store=store,
                            quantity=qty,
                        )
                    )

            if not cleaned_items:
                return _err("Ajoute au moins un article avec son magasin avant d'optimiser.")

            with self._lock:
                # Persister la liste de courses actuelle dans config.json
                updated_cfg = self._config.model_copy(update={"grocery_items": cleaned_items})
                self._config = self._config_manager.save(updated_cfg)

                if not self._has_synced_once:
                    self._sync_events_internal()

                tz = self._config.get_zoneinfo()
                now_local = datetime.now(tz)
                day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                horizon_end = day_start + timedelta(days=self._config.scheduling.horizon_days)

                free_slots = compute_free_gaps(
                    events=self._events,
                    config=self._config,
                    window_start=now_local,
                    window_end=now_local + timedelta(days=self._config.scheduling.horizon_days),
                    proposals=self._proposals,
                    transvilles_service=self._transvilles_service,
                    round_start=True,
                )

                home_addr = self._config.transport.home_address or "Domicile"
                if (
                    self._config.transport.home_lat is not None
                    and self._config.transport.home_lon is not None
                ):
                    home_coords: tuple[float, float] | None = (
                        self._config.transport.home_lat,
                        self._config.transport.home_lon,
                    )
                else:
                    home_coords = None
                dep_label = home_addr
                dep_coords = home_coords

                if departure_mode in ("auto", "campus"):
                    today_courses = [
                        ev
                        for ev in self._events
                        if ev.is_course and not ev.is_holiday and ev.start.astimezone(tz).date() == now_local.date()
                    ]
                    if today_courses:
                        last_course = max(today_courses, key=lambda c: (c.end, c.start))
                        campus_name = last_course.campus or last_course.location
                        if campus_name:
                            dep_label = f"Fin de cours ({campus_name})"
                            dep_coords = self._campus_coords(campus_name)

                gemini = self._build_gemini_service()
                proposal = gemini.optimize_groceries(
                    now=now_local,
                    items=cleaned_items,
                    stores=self._config.favorite_stores,
                    free_slots=free_slots,
                    departure_label=dep_label,
                    departure_coords=dep_coords,
                    home_address=home_addr,
                    home_coords=home_coords,
                )
                return _ok(proposal.model_dump(mode="json"))
        except Exception as exc:
            logger.exception("Erreur lors de optimize_groceries")
            return _err(str(exc))

    def suggest_weekly_meals(self, servings: int = 2) -> dict[str, Any]:
        """Génère des suggestions de plats hebdomadaires via Gemini."""
        try:
            with self._lock:
                gemini = self._build_gemini_service()
                proposal = gemini.suggest_weekly_meals(servings=max(1, min(12, int(servings))))
                return _ok(proposal.model_dump(mode="json"))
        except Exception as exc:
            logger.exception("Erreur lors de suggest_weekly_meals")
            return _err(f"Impossible de générer un menu hebdomadaire : {exc}")

    def generate_groceries_from_meals(
        self,
        meals_list: list[Any],
        current_grocery_items: list[Any] | None = None,
    ) -> dict[str, Any]:
        """Convertit le menu de la semaine en aperçu d'ingrédients par magasin avant fusion."""
        try:
            if not isinstance(meals_list, list):
                return _err("Liste de plats invalide.")

            cleaned_meals: list[MealPlanEntry] = []
            for raw in meals_list:
                if isinstance(raw, dict):
                    dish = str(raw.get("dish_name") or raw.get("name") or "").strip()
                    if not dish:
                        continue
                    cleaned_meals.append(
                        MealPlanEntry(
                            id=str(raw.get("id") or "").strip() or MealPlanEntry(dish_name=dish).id,
                            dish_name=dish,
                            meal_type="lunch" if str(raw.get("meal_type", "")).lower() == "lunch" else "dinner",
                            day_label=str(raw.get("day_label", "")).strip(),
                            servings=max(1, min(12, int(raw.get("servings") or 2))),
                        )
                    )
                else:
                    dish = str(raw).strip()
                    if dish:
                        cleaned_meals.append(MealPlanEntry(dish_name=dish))

            if not cleaned_meals:
                return _err("Ajoute au moins un plat au menu de la semaine.")

            with self._lock:
                updated_cfg = self._config.model_copy(update={"meal_plan": cleaned_meals})
                self._config = self._config_manager.save(updated_cfg)

                default_store_name = (
                    self._config.favorite_stores[0].name
                    if self._config.favorite_stores
                    else "Supermarché"
                )
                existing_items: list[GroceryItemInput] = list(self._config.grocery_items)
                if isinstance(current_grocery_items, list):
                    existing_items = []
                    for it in current_grocery_items:
                        if isinstance(it, dict) and str(it.get("name", "")).strip():
                            existing_items.append(
                                GroceryItemInput(
                                    id=str(it.get("id") or "").strip() or GroceryItemInput(name="x", store=default_store_name).id,
                                    name=str(it["name"]).strip(),
                                    store=str(it.get("store") or default_store_name).strip(),
                                    quantity=str(it.get("quantity") or "").strip(),
                                )
                            )

                existing_by_key = {_norm_grocery_key(it.name): it for it in existing_items}

                gemini = self._build_gemini_service()
                proposal = gemini.meals_to_groceries(
                    meals=cleaned_meals,
                    available_stores=self._config.favorite_stores,
                )

                preview_items: list[dict[str, Any]] = []
                for idx, ing in enumerate(proposal.ingredients):
                    k = _norm_grocery_key(ing.name)
                    existing_match = existing_by_key.get(k)
                    merged_qty = (
                        add_quantities(existing_match.quantity, ing.quantity)
                        if existing_match is not None
                        else ing.quantity
                    )
                    preview_items.append(
                        {
                            "id": f"mi-{idx + 1}",
                            "name": ing.name,
                            "quantity": ing.quantity,
                            "store": existing_match.store if existing_match is not None else ing.store,
                            "aisle": ing.aisle,
                            "from_meals": list(ing.from_meals),
                            "will_merge": existing_match is not None,
                            "existing_quantity": existing_match.quantity if existing_match is not None else "",
                            "merged_quantity": merged_qty,
                            "selected": True,
                        }
                    )

                return _ok(
                    {
                        "meals": [m.model_dump(mode="json") for m in cleaned_meals],
                        "ingredients": preview_items,
                        "summary": proposal.summary,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de generate_groceries_from_meals")
            return _err(str(exc))

    def apply_meal_groceries(
        self,
        selected_ingredients: list[Any],
        current_grocery_items: list[Any] | None = None,
    ) -> dict[str, Any]:
        """Fusionne les ingrédients confirmés dans la liste de courses et persiste `config.json`."""
        try:
            if not isinstance(selected_ingredients, list):
                return _err("Liste d'ingrédients invalide.")

            default_store_name = (
                self._config.favorite_stores[0].name
                if self._config.favorite_stores
                else "Otera"
            )
            incoming: list[GroceryItemInput] = []
            for raw in selected_ingredients:
                if not isinstance(raw, dict):
                    continue
                if raw.get("selected") is False:
                    continue
                name = str(raw.get("name", "")).strip()
                store = str(raw.get("store", "")).strip() or default_store_name
                qty = str(raw.get("quantity", "")).strip()
                if name:
                    incoming.append(GroceryItemInput(name=name, store=store, quantity=qty))

            if not incoming:
                return _err("Sélectionne au moins un ingrédient à ajouter.")

            with self._lock:
                base_items: list[GroceryItemInput] = list(self._config.grocery_items)
                if isinstance(current_grocery_items, list):
                    base_items = []
                    for it in current_grocery_items:
                        if isinstance(it, dict) and str(it.get("name", "")).strip():
                            base_items.append(
                                GroceryItemInput(
                                    id=str(it.get("id") or "").strip() or GroceryItemInput(name="x", store=default_store_name).id,
                                    name=str(it["name"]).strip(),
                                    store=str(it.get("store") or default_store_name).strip(),
                                    quantity=str(it.get("quantity") or "").strip(),
                                )
                            )

                merged, added_count, merged_count = merge_grocery_items(base_items, incoming)
                updated_cfg = self._config.model_copy(update={"grocery_items": merged})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "grocery_items": [g.model_dump(mode="json") for g in merged],
                        "added_count": added_count,
                        "merged_count": merged_count,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de apply_meal_groceries")
            return _err(str(exc))

    def confirm_grocery_slot(self, slot_data: dict[str, Any]) -> dict[str, Any]:
        """Ajoute le créneau de tournée de courses choisi à Google Calendar."""
        try:
            if not isinstance(slot_data, dict):
                return _err("Données du créneau de courses invalides.")

            with self._lock:
                if not self._google_service.is_authenticated():
                    return _err("Connecte d'abord ton compte Google Calendar dans Réglages.")

                tz = self._config.get_zoneinfo()
                start_raw = str(slot_data.get("start_iso", "")).strip()
                end_raw = str(slot_data.get("end_iso", "")).strip()
                start_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
                end_dt = datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=tz)
                if end_dt.tzinfo is None:
                    end_dt = end_dt.replace(tzinfo=tz)

                title = str(slot_data.get("title") or "Courses").strip()
                description = str(slot_data.get("description") or "Tournée courses SmartPlanner").strip()
                if "tournée courses smartplanner" not in description.lower():
                    description = f"{description}\n\nTournée courses SmartPlanner".strip()

                ev = ValidatedProposedEvent(
                    title=title,
                    description=description,
                    start=start_dt,
                    end=end_dt,
                    slot_id=str(slot_data.get("slot_id") or "GROCERIES"),
                    original_task=title,
                    rationale=str(slot_data.get("rationale") or "Tournée de courses optimisée").strip(),
                    category="courses",
                    selected=True,
                )
                self._google_service.create_event(
                    ev,
                    calendar_id=self._config.google_target_calendar_id,
                )
                agenda = self._sync_events_internal()
                return _ok({"agenda": agenda})
        except Exception as exc:
            logger.exception("Erreur lors de confirm_grocery_slot")
            return _err(f"Impossible d'ajouter la tournée de courses : {exc}")

    def update_transvilles_schedule(self) -> dict[str, Any]:
        """Met à jour les horaires officiels Transvilles T1 / T2 (GTFS transport.data.gouv.fr) et rafraîchit."""
        try:
            with self._lock:
                self._transvilles_service.update_schedule_from_gtfs()
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "transvilles_status": self._transvilles_service.get_schedule_status(),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de update_transvilles_schedule")
            return _err(f"Impossible de mettre à jour les horaires Transvilles T1 / T2 : {exc}")

    def _estimate_drive_preview_minutes(self, config: AppConfig) -> int | None:
        """Estime le temps de trajet voiture domicile -> école/travail (proxy Maps + cache 20 min)."""
        if normalize_travel_mode(config.transport.commute_mode) != "drive":
            return None
        origin: Any = config.places.home
        if not origin.display and origin.lat is None:
            home_addr = str(config.transport.home_address or config.transport.home_city or "").strip()
            if home_addr or (config.transport.home_lat is not None and config.transport.home_lon is not None):
                origin = {
                    "address": home_addr,
                    "lat": config.transport.home_lat,
                    "lon": config.transport.home_lon,
                }
            else:
                return None

        dest: Any = config.places.work_or_school
        if not dest.display and dest.lat is None:
            dest_text = str(config.school_or_workplace or "").strip()
            if not dest_text:
                return None
            dest = dest_text

        try:
            return travel_minutes(
                origin,
                dest,
                mode="drive",
                fallback_minutes=config.constraints.commute_minutes,
                config=config,
                data_dir=self._data_dir,
            )
        except Exception as exc:
            logger.debug("Estimation aperçu voiture ignorée : %s", exc)
            return None

    def geocode_and_discover_transport(
        self,
        address: str,
        commute_mode: str | None = None,
    ) -> dict[str, Any]:
        """Géocode l'adresse locale (API BAN) et détecte les arrêts/réseaux (ou estime le trajet voiture)."""
        try:
            with self._lock:
                cleaned = str(address or "").strip()
                if not cleaned:
                    return _err("Saisis une adresse avant de lancer la localisation.")

                effective_mode = str(commute_mode or self._config.transport.commute_mode or "transit").strip().lower()
                is_car_mode = normalize_travel_mode(effective_mode) == "drive"

                result = resolve_local_transport(
                    cleaned,
                    campus_pack_pref=self._config.transport.campus_pack,
                    data_dir=self._data_dir,
                    commute_mode=effective_mode,
                )
                geo = result["geocoded"]
                nearest = result.get("nearest_stop")

                t_updates: dict[str, Any] = {
                    "home_address": geo["label"],
                    "home_city": geo["city"],
                    "home_postcode": geo["postcode"],
                    "home_lat": geo["lat"],
                    "home_lon": geo["lon"],
                }
                if is_car_mode:
                    t_updates["commute_mode"] = "car"
                    t_updates["nearby_stops"] = []
                    t_updates["transport_provider"] = ""
                else:
                    t_updates["nearby_stops"] = result["nearby_stops"]
                    t_updates["transport_provider"] = result["provider_label"]
                    if nearest and nearest.get("name"):
                        t_updates["nearest_tram_stop"] = str(nearest["name"])
                        t_updates["walk_to_tram_minutes"] = max(1, min(60, int(nearest.get("walk_minutes") or 5)))

                new_transport = self._config.transport.model_copy(update=t_updates)
                new_home_place = self._config.places.home.model_copy(
                    update={
                        "address": geo["label"],
                        "city": geo["city"],
                        "postcode": geo["postcode"],
                        "lat": geo["lat"],
                        "lon": geo["lon"],
                        "status": "verified",
                        "source": "ban",
                    }
                )
                new_places = self._config.places.model_copy(update={"home": new_home_place})
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"transport": new_transport, "places": new_places})
                )
                estimated_drive_min = self._estimate_drive_preview_minutes(self._config)
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "config": self._config.model_dump(mode="json"),
                        "geocoded": geo,
                        "nearby_stops": result["nearby_stops"],
                        "stops_from_cache": result.get("stops_from_cache", False),
                        "overpass_error": result.get("overpass_error", ""),
                        "providers": result["providers"],
                        "provider_label": result["provider_label"],
                        "active_campus_pack": result["active_campus_pack"],
                        "campus_pack_active": result["campus_pack_active"],
                        "estimated_drive_minutes": estimated_drive_min,
                        "agenda": agenda,
                    }
                )
        except LocationTransportError as exc:
            return _err(str(exc))
        except Exception as exc:
            logger.exception("Erreur lors de geocode_and_discover_transport")
            return _err(f"Impossible de localiser cette adresse : {exc}")

    def autocomplete_address_ban(self, query: str) -> dict[str, Any]:
        """Retourne jusqu'à 5 suggestions d'adresses via l'API publique BAN."""
        try:
            suggestions = search_addresses_ban(query, limit=5)
            return _ok({"suggestions": [s.model_dump(mode="json") for s in suggestions]})
        except Exception as exc:
            logger.warning("Auto-complétion BAN ignorée : %s", exc)
            return _ok({"suggestions": []})

    def search_places(
        self,
        query: str,
        kind: str = "any",
        near_lat: float | None = None,
        near_lon: float | None = None,
    ) -> dict[str, Any]:
        """Recherche guidée de lieux (adresses BAN + établissements OSM Photon/Nominatim) sans rattachement silencieux."""
        try:
            clean_kind = str(kind or "any").strip().lower()
            if clean_kind not in ("home", "work_or_school", "gym", "any"):
                clean_kind = "any"
            lat_f: float | None = None
            lon_f: float | None = None
            if near_lat is not None and near_lon is not None:
                try:
                    lat_f = float(near_lat)
                    lon_f = float(near_lon)
                except (TypeError, ValueError):
                    lat_f = None
                    lon_f = None
            res = search_places(
                query,
                kind=clean_kind,  # type: ignore[arg-type]
                near_lat=lat_f,
                near_lon=lon_f,
                limit=6,
            )
            return _ok(res)
        except Exception as exc:
            logger.warning("Recherche de lieux ignorée : %s", exc)
            return _ok(
                {
                    "query": str(query or "").strip(),
                    "kind": str(kind or "any"),
                    "suggestions": [],
                    "offline": True,
                    "ambiguous": False,
                    "error": "Recherche en ligne indisponible. Tu peux saisir l'adresse à la main.",
                }
            )

    def complete_onboarding(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Crée le premier profil (si aucun n'existe) ou met à jour le profil actif dans `config.json`."""
        try:
            if not isinstance(payload, dict):
                return _err("Données d'onboarding invalides.")
            with self._lock:
                if not self._has_active_profile:
                    return self.create_profile(payload)

                first_name = str(payload.get("name") or payload.get("first_name") or "").strip()
                if not first_name:
                    return _err("Renseigne un nom pour créer ton profil.")

                raw_places = payload.get("places") if isinstance(payload.get("places"), dict) else {}
                address = str(payload.get("address") or "").strip()
                school = str(payload.get("school_or_workplace") or "").strip()
                gym_provided = "gym_address" in payload or "gym" in raw_places
                gym_address = str(payload.get("gym_address") or "").strip()
                commute_mode = str(payload.get("commute_mode") or "transit").strip().lower()
                if commute_mode == "drive":
                    commute_mode = "car"
                if commute_mode not in ("transit", "walk", "bike", "car", "tram", "auto"):
                    commute_mode = "transit"
                enable_campus_pack = bool(payload.get("enable_campus_pack", False))
                bedtime_target = str(payload.get("bedtime_target") or payload.get("sleep_start") or "").strip()
                wake_target = str(payload.get("wake_target") or payload.get("sleep_end") or "").strip()
                raw_prep = payload.get("morning_prep_minutes")

                lat = payload.get("lat")
                lon = payload.get("lon")
                city = str(payload.get("city") or "").strip()
                postcode = str(payload.get("postcode") or "").strip()

                home_place = self._extract_place_from_payload(
                    raw_places,
                    "home",
                    fallback_address=address,
                    fallback_city=city,
                    fallback_postcode=postcode,
                    fallback_lat=lat,
                    fallback_lon=lon,
                )
                work_place = self._extract_place_from_payload(
                    raw_places,
                    "work_or_school",
                    fallback_address=school,
                )
                gym_place = (
                    self._extract_place_from_payload(raw_places, "gym", fallback_address=gym_address)
                    if gym_provided
                    else self._config.places.gym
                )

                t_updates: dict[str, Any] = {
                    "commute_mode": commute_mode,
                    "campus_pack": "insa_hdf_valenciennes" if enable_campus_pack else self._config.transport.campus_pack,
                    "home_address": home_place.address,
                    "home_city": home_place.city,
                    "home_postcode": home_place.postcode,
                    "home_lat": home_place.lat,
                    "home_lon": home_place.lon,
                }
                if home_place.lat is not None and home_place.lon is not None and normalize_travel_mode(commute_mode) != "drive":
                    try:
                        stops = fetch_nearby_stops_overpass(home_place.lat, home_place.lon, radius_m=800)
                        if stops:
                            t_updates["nearby_stops"] = [s.model_dump(mode="json") for s in stops]
                            t_updates["nearest_tram_stop"] = stops[0].name
                            t_updates["walk_to_tram_minutes"] = max(1, min(60, stops[0].walk_minutes))
                        if home_place.city:
                            providers = discover_transport_providers(home_place.city)
                            if providers:
                                t_updates["transport_provider"] = providers[0].title
                    except Exception:
                        pass

                new_identity = self._config.user_identity.model_copy(update={"first_name": first_name})
                new_transport = self._config.transport.model_copy(update=t_updates)
                new_constraints = self._config.constraints
                c_updates: dict[str, Any] = {}
                if bedtime_target:
                    c_updates["bedtime_target"] = bedtime_target
                    c_updates["sleep_start"] = bedtime_target
                if wake_target:
                    c_updates["wake_target"] = wake_target
                    c_updates["sleep_end"] = wake_target
                if raw_prep is not None and str(raw_prep).strip() != "":
                    try:
                        c_updates["morning_prep_minutes"] = max(0, min(180, int(raw_prep)))
                    except (TypeError, ValueError):
                        pass
                if c_updates:
                    new_constraints = new_constraints.model_copy(update=c_updates)

                new_places = self._config.places.model_copy(
                    update={
                        "home": home_place,
                        "work_or_school": work_place,
                        "gym": gym_place,
                    }
                )

                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "profile_label": first_name,
                            "school_or_workplace": work_place.display,
                            "places": new_places,
                            "onboarding_completed": True,
                            "user_identity": new_identity,
                            "transport": new_transport,
                            "constraints": new_constraints,
                        }
                    )
                )

                self._prompt_profile_on_launch = False
                set_last_profile_id(self._config.profile_id, root_dir=self._root_data_dir)
                agenda = self._sync_events_internal()
                profile_ui = dict(get_profile_ui_metadata(self._config.profile_id, config=self._config))
                return _ok(
                    {
                        "config": self._config.model_dump(mode="json"),
                        "profile_ui": profile_ui,
                        "available_profiles": get_available_profiles(root_dir=self._root_data_dir),
                        "onboarding_completed": True,
                        "campus_pack_active": is_campus_pack_active(self._config.transport),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de complete_onboarding")
            return _err(f"Impossible d'enregistrer ton profil : {exc}")

    def create_voice_inbox_calendar(self) -> dict[str, Any]:
        """Crée le sous-calendrier Google `SmartPlanner Inbox` pour les commandes vocales Android."""
        try:
            with self._lock:
                if not self._google_service.is_authenticated():
                    return _err("Connecte d'abord ton compte Google Calendar dans Réglages.")

                already_exists = bool(self._voice_inbox_calendar_id)
                cal_info = self._google_service.create_secondary_calendar(VOICE_INBOX_CALENDAR_NAME)
                self._voice_inbox_calendar_id = cal_info.id
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "created": not already_exists,
                        "calendar": cal_info.model_dump(mode="json"),
                        "voice_inbox_exists": True,
                        "voice_inbox_calendar_id": cal_info.id,
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de create_voice_inbox_calendar")
            return _err(str(exc))

    def connect_google(self) -> dict[str, Any]:
        """Lance le flux OAuth 2.0 Desktop App et retourne l'état + planning actualisés."""
        try:
            self._google_service.authenticate(open_browser=True)
            with self._lock:
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "google_connected": self._google_connected,
                        "google_email": self._google_email,
                        "calendars": [c.model_dump(mode="json") for c in self._google_calendars],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de connect_google")
            return _err(str(exc))

    def disconnect_google(self) -> dict[str, Any]:
        """Supprime `token.json` et renvoie le nouvel état."""
        try:
            with self._lock:
                self._google_service.disconnect()
                self._google_connected = False
                self._google_email = None
                self._google_calendars = []
                self._voice_inbox_calendar_id = None
                self._voice_inbox_tasks = []
                self._proposal_inbox_event_ids = {}
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "google_connected": False,
                        "google_email": None,
                        "calendars": [],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de disconnect_google")
            return _err(f"Erreur lors de la déconnexion Google : {exc}")

    def import_local_ics(self) -> dict[str, Any]:
        """Ouvre la boîte de dialogue native Windows `.ics`, importe dans le cache et rafraîchit."""
        try:
            if self._window is None:
                return _err("Fenêtre non prête pour ouvrir l'explorateur de fichiers.")

            dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", None)
            if dialog_type is None:
                dialog_type = getattr(webview, "OPEN_DIALOG", 10)

            selection = self._window.create_file_dialog(
                dialog_type,
                file_types=("Fichiers iCalendar (*.ics)", "Tous les fichiers (*.*)"),
            )
            if not selection:
                return _ok({"cancelled": True})

            chosen_path = selection[0] if isinstance(selection, (list, tuple)) else str(selection)
            if not chosen_path:
                return _ok({"cancelled": True})

            with self._lock:
                tz = self._config.get_zoneinfo()
                now = datetime.now(tz)
                res = self._ics_service.import_local_ics_file(
                    chosen_path,
                    start=now - timedelta(hours=12),
                    end=now + timedelta(days=self._config.scheduling.horizon_days),
                )
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "cancelled": False,
                        "file_name": Path(chosen_path).name,
                        "imported_count": len(res.events),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de import_local_ics")
            return _err(f"Impossible d'importer ce fichier .ics : {exc}")

    def dismiss_ics_event(self, event_key: str) -> dict[str, Any]:
        """Annule un cours ENT (`.ics`) de l'emploi du temps, libère le créneau et recalcule les règles dynamiques."""
        try:
            key = str(event_key or "").strip()
            if not key:
                return _err("Clé de cours invalide.")

            with self._lock:
                tz = self._config.get_zoneinfo()
                # Mémoriser tout événement actif pas encore présent dans _raw_events pour pouvoir l'afficher / le rétablir
                raw_ids = {ev.id for ev in self._raw_events}
                for ev in self._events:
                    if ev.id not in raw_ids:
                        self._raw_events.append(ev)
                        raw_ids.add(ev.id)

                existing = list(self._config.dismissed_ics_events)
                if key not in existing:
                    existing.append(key)
                updated_cfg = self._config.model_copy(update={"dismissed_ics_events": existing})
                self._config = self._config_manager.save(updated_cfg)
                self._events = filter_dismissed_ics_events(self._events, self._config.dismissed_ics_events, tz=tz)
                if self._google_connected and self._config.auto_sync_ics_to_google:
                    self._auto_sync_ics_courses_best_effort()
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "dismissed_key": key,
                        "dismissed_count": len(self._config.dismissed_ics_events),
                        "config": self._config.model_dump(mode="json"),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de dismiss_ics_event")
            return _err(f"Impossible d'annuler ce cours : {exc}")

    def hide_dismissed_ics_event(self, event_key: str) -> dict[str, Any]:
        """Masque/retire complètement un cours annulé de la vue fantôme (reste rétablissable dans Réglages)."""
        try:
            key = str(event_key or "").strip()
            if not key:
                return _err("Clé de cours invalide.")
            with self._lock:
                dismissed = list(self._config.dismissed_ics_events)
                if key not in dismissed:
                    dismissed.append(key)
                hidden = list(self._config.hidden_dismissed_ics_events)
                if key not in hidden:
                    hidden.append(key)
                updated_cfg = self._config.model_copy(
                    update={
                        "dismissed_ics_events": dismissed,
                        "hidden_dismissed_ics_events": hidden,
                    }
                )
                self._config = self._config_manager.save(updated_cfg)
                tz = self._config.get_zoneinfo()
                self._events = filter_dismissed_ics_events(self._events, self._config.dismissed_ics_events, tz=tz)
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "hidden_key": key,
                        "dismissed_count": len(self._config.dismissed_ics_events),
                        "config": self._config.model_dump(mode="json"),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de hide_dismissed_ics_event")
            return _err(f"Impossible de masquer ce cours annulé : {exc}")

    def set_show_dismissed_courses(self, show: bool) -> dict[str, Any]:
        """Enregistre la préférence d'affichage des cours annulés (en fantôme ou masqués)."""
        try:
            with self._lock:
                updated_cfg = self._config.model_copy(update={"show_dismissed_courses": bool(show)})
                self._config = self._config_manager.save(updated_cfg)
                agenda = self._build_agenda_payload()
                return _ok(
                    {
                        "show_dismissed_courses": self._config.show_dismissed_courses,
                        "config": self._config.model_dump(mode="json"),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de set_show_dismissed_courses")
            return _err(f"Impossible d'enregistrer l'affichage des cours annulés : {exc}")

    def _auto_sync_ics_courses_best_effort(self, *, now: datetime | None = None) -> dict[str, Any] | None:
        """Synchronise les cours `.ics` actifs vers Google Calendar en best-effort (sans bloquer en cas d'erreur)."""
        try:
            if not self._google_service.is_authenticated():
                return None
            if not (self._config.ics_url or self._ics_service.cache_path.is_file()):
                return None
            tz = self._config.get_zoneinfo()
            ref_now = (
                now.astimezone(tz)
                if (now is not None and now.tzinfo is not None)
                else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
            )
            week_start, week_end = get_calendar_week_bounds(ref_now, week_offset=self._week_offset, tz=tz)
            sync_start = min(week_start, ref_now.replace(hour=0, minute=0, second=0, microsecond=0))
            sync_end = max(week_end, ref_now + timedelta(days=max(14, self._config.scheduling.horizon_days)))
            ics_res = self._ics_service.fetch_events(
                sync_start,
                sync_end,
                ics_url=self._config.ics_url,
                allow_cache_fallback=True,
            )
            active_courses = filter_dismissed_ics_events(
                ics_res.events,
                self._config.dismissed_ics_events,
                tz=tz,
            )
            target_cal = (
                self._config.google_ics_sync_calendar_id
                or self._config.google_target_calendar_id
                or "primary"
            )
            return self._google_service.sync_ics_courses(
                active_courses,
                calendar_id=target_cal,
                window_start=sync_start,
                window_end=sync_end,
                remove_stale=True,
            )
        except Exception as exc:
            logger.warning("Synchro auto des cours .ics vers Google Calendar ignorée : %s", exc)
            return None

    def sync_ics_courses_to_google(self, calendar_id: str = "") -> dict[str, Any]:
        """Pousse et synchronise les cours `.ics` (INSA / UPHF) vers Google Calendar (et donc Calendrier Apple)."""
        try:
            with self._lock:
                if not self._google_service.is_authenticated():
                    return _err("Connecte d'abord ton compte Google Calendar dans Réglages.")

                tz = self._config.get_zoneinfo()
                ref_now = datetime.now(tz)
                week_start, week_end = get_calendar_week_bounds(ref_now, week_offset=self._week_offset, tz=tz)
                sync_start = min(week_start, ref_now.replace(hour=0, minute=0, second=0, microsecond=0))
                sync_end = max(week_end, ref_now + timedelta(days=max(14, self._config.scheduling.horizon_days)))

                ics_res = self._ics_service.fetch_events(
                    sync_start,
                    sync_end,
                    ics_url=self._config.ics_url,
                    allow_cache_fallback=True,
                )
                active_courses = filter_dismissed_ics_events(
                    ics_res.events,
                    self._config.dismissed_ics_events,
                    tz=tz,
                )
                target_cal = (
                    str(calendar_id or "").strip()
                    or self._config.google_ics_sync_calendar_id
                    or self._config.google_target_calendar_id
                    or "primary"
                )
                stats = self._google_service.sync_ics_courses(
                    active_courses,
                    calendar_id=target_cal,
                    window_start=sync_start,
                    window_end=sync_end,
                    remove_stale=True,
                )
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        **stats,
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de sync_ics_courses_to_google")
            return _err(f"Impossible de synchroniser les cours .ics vers Google Calendar : {exc}")

    def create_ics_sync_calendar(self) -> dict[str, Any]:
        """Crée un sous-calendrier Google dédié `EDT INSA / UPHF (SmartPlanner)` pour synchroniser les cours `.ics`."""
        try:
            with self._lock:
                if not self._google_service.is_authenticated():
                    return _err("Connecte d'abord ton compte Google Calendar dans Réglages.")
                cal_info = self._google_service.create_secondary_calendar(
                    ICS_SYNC_CALENDAR_NAME,
                    description=ICS_SYNC_CALENDAR_DESCRIPTION,
                )
                updated_cfg = self._config.model_copy(
                    update={"google_ics_sync_calendar_id": cal_info.id}
                )
                self._config = self._config_manager.save(updated_cfg)
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "calendar": cal_info.model_dump(mode="json"),
                        "config": self._config.model_dump(mode="json"),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de create_ics_sync_calendar")
            return _err(f"Impossible de créer le calendrier dédié EDT : {exc}")

    def sync_all_to_google(self) -> dict[str, Any]:
        """Pousse tout ce qui est local non synchronisé (tâches placées, événements, récurrents, cours `.ics`) vers Google."""
        try:
            with self._lock:
                if not self._google_service.is_authenticated():
                    return _err("Connecte d'abord ton compte Google Calendar dans Réglages.")

                tz = self._config.get_zoneinfo()
                pushed_local = 0
                updated_locals: list[LocalConfirmedEvent] = []
                for loc in self._config.local_confirmed_events:
                    if loc.synced_google:
                        updated_locals.append(loc)
                        continue
                    try:
                        cal_ev = loc.to_calendar_event(tz)
                        prop = ValidatedProposedEvent(
                            title=loc.title,
                            description=loc.description or "",
                            start=cal_ev.start,
                            end=cal_ev.end,
                            slot_id="LOCAL_SYNC",
                            original_task=loc.original_task_text or loc.title,
                            rationale="Synchronisé depuis SmartPlanner.",
                            category=loc.category or "personnel",
                            selected=True,
                        )
                        created = self._google_service.create_event(
                            prop,
                            calendar_id=self._config.google_target_calendar_id,
                            location=loc.location or None,
                        )
                        gid = str(created.get("id") or "").strip() if isinstance(created, dict) else None
                        updated_locals.append(
                            loc.model_copy(
                                update={
                                    "synced_google": True,
                                    "google_event_id": gid or None,
                                    "google_calendar_id": self._config.google_target_calendar_id,
                                }
                            )
                        )
                        pushed_local += 1
                    except Exception as exc:
                        logger.warning("Synchro événement local '%s' ignorée : %s", loc.title, exc)
                        updated_locals.append(loc)

                if pushed_local > 0:
                    self._config = self._config_manager.save(
                        self._config.model_copy(update={"local_confirmed_events": updated_locals})
                    )

                # Synchroniser aussi les occurrences récurrentes dynamiques à venir
                now_local = datetime.now(tz)
                dyn_pushed = 0
                dyn_candidates = [ev for ev in self._dynamic_events if ev.end > now_local]
                if dyn_candidates:
                    to_push = [
                        ValidatedProposedEvent(
                            id=ev.id,
                            title=ev.title,
                            description=ev.description or "",
                            start=ev.start,
                            end=ev.end,
                            slot_id="DYNAMIC",
                            original_task=ev.title,
                            rationale=ev.description or "Récurrent SmartPlanner",
                            category="dynamic",
                            selected=True,
                        )
                        for ev in dyn_candidates
                    ]
                    created_dyn = self._google_service.create_events_batch(
                        to_push,
                        calendar_id=self._config.google_target_calendar_id,
                        only_selected=True,
                    )
                    dyn_pushed = len(created_dyn)

                ics_stats = self._auto_sync_ics_courses_best_effort() if self._config.auto_sync_ics_to_google else None
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "pushed_local": pushed_local,
                        "pushed_dynamic": dyn_pushed,
                        "ics_sync": ics_stats,
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de sync_all_to_google")
            return _err(f"Erreur lors de la synchronisation complète Google Calendar : {exc}")

    def _find_raw_course_by_dismiss_key(self, key: str, tz: Any) -> CalendarEvent | None:
        """Retrouve l'événement brut correspondant à une clé d'annulation (occurrence ou série) dans `_raw_events`."""
        clean = str(key or "").strip()
        if not clean:
            return None
        key_set = {clean}
        for raw_ev in self._raw_events:
            if raw_ev.is_holiday:
                continue
            if match_ics_dismissal_key(raw_ev, key_set, tz=tz):
                return raw_ev
        return None

    def restore_single_dismissed_ics_event(
        self,
        event_key: str,
        conflict_resolution: str = "",
    ) -> dict[str, Any]:
        """Rétablit un cours ENT annulé, vérifie les tâches placées sur le créneau libéré et recalcule tout.

        `conflict_resolution` :
        - `""` (défaut) : s'il existe une tâche placée (confirmée ou proposée) qui chevauche le créneau,
          renvoie `needs_confirmation=True` + `conflicts` sans rien supprimer en silence.
        - `"return_to_list"` : remet la/les tâche(s) en conflit dans `todo_tasks`, retire leur placement
          et rétablit le cours.
        - `"keep_both"` : garde la/les tâche(s) placée(s) et rétablit le cours en parallèle.
        """
        try:
            key = str(event_key or "").strip()
            resolution = str(conflict_resolution or "").strip().lower()
            if not key:
                return _err("Clé de cours invalide.")

            with self._lock:
                tz = self._config.get_zoneinfo()
                if not self._raw_events:
                    self._sync_events_internal()

                target_course = self._find_raw_course_by_dismiss_key(key, tz)
                conflicting_locals: list[tuple[LocalConfirmedEvent, CalendarEvent]] = []
                conflicting_props: list[ValidatedProposedEvent] = []

                if target_course is not None:
                    c_start = target_course.start.astimezone(tz)
                    c_end = target_course.end.astimezone(tz)
                    for loc in self._config.local_confirmed_events:
                        try:
                            loc_ev = loc.to_calendar_event(tz)
                        except Exception:
                            continue
                        if loc_ev.start.astimezone(tz) < c_end and loc_ev.end.astimezone(tz) > c_start:
                            conflicting_locals.append((loc, loc_ev))
                    for prop in self._proposals:
                        p_s = prop.start.astimezone(tz)
                        p_e = prop.end.astimezone(tz)
                        if p_s < c_end and p_e > c_start:
                            conflicting_props.append(prop)

                conflicts_payload: list[dict[str, Any]] = [
                    {
                        "id": loc.id,
                        "kind": "local_confirmed",
                        "title": loc.title,
                        "start_iso": loc_ev.start.astimezone(tz).isoformat(),
                        "end_iso": loc_ev.end.astimezone(tz).isoformat(),
                        "duration_minutes": loc_ev.duration_minutes,
                    }
                    for loc, loc_ev in conflicting_locals
                ] + [
                    {
                        "id": prop.id,
                        "kind": "proposal",
                        "title": prop.title,
                        "start_iso": prop.start.astimezone(tz).isoformat(),
                        "end_iso": prop.end.astimezone(tz).isoformat(),
                        "duration_minutes": prop.duration_minutes,
                    }
                    for prop in conflicting_props
                ]

                if conflicts_payload and resolution not in ("return_to_list", "keep_both"):
                    return _ok(
                        {
                            "needs_confirmation": True,
                            "restored_key": key,
                            "course_title": target_course.title if target_course is not None else "",
                            "conflicts": conflicts_payload,
                        }
                    )

                updated_local_events = list(self._config.local_confirmed_events)
                updated_todos = list(self._config.todo_tasks)
                returned_titles: list[str] = []

                if resolution == "return_to_list" and conflicts_payload:
                    conflict_local_ids = {loc.id for loc, _ in conflicting_locals}
                    conflict_local_cal_ids = {loc_ev.id for _, loc_ev in conflicting_locals}
                    conflict_prop_ids = {prop.id for prop in conflicting_props}

                    updated_local_events = [
                        loc for loc in updated_local_events if loc.id not in conflict_local_ids
                    ]
                    self._raw_events = [
                        ev for ev in self._raw_events if ev.id not in conflict_local_cal_ids
                    ]
                    self._proposals = [
                        p for p in self._proposals if p.id not in conflict_prop_ids
                    ]

                    existing_todo_norms = {t.raw_text.strip().lower() for t in updated_todos if not t.completed}
                    for item in conflicts_payload:
                        t_title = str(item["title"]).strip()
                        if t_title and t_title.lower() not in existing_todo_norms:
                            updated_todos.append(
                                TaskItem(
                                    raw_text=t_title,
                                    duration_minutes=max(10, int(item.get("duration_minutes") or 30)),
                                    completed=False,
                                )
                            )
                            existing_todo_norms.add(t_title.lower())
                            returned_titles.append(t_title)

                keys_to_remove = {key}
                if target_course is not None:
                    ev_s = target_course.start.astimezone(tz)
                    keys_to_remove.add(compute_ics_dismissal_key(target_course, tz=tz))
                    keys_to_remove.add(f"{(target_course.title or '').strip()}|{ev_s.isoformat()}")
                    keys_to_remove.add(f"{(target_course.id or '').strip()}|{target_course.start.isoformat()}")

                remaining_keys = [k for k in self._config.dismissed_ics_events if k not in keys_to_remove]
                remaining_hidden = [k for k in self._config.hidden_dismissed_ics_events if k not in keys_to_remove]
                updated_cfg = self._config.model_copy(
                    update={
                        "dismissed_ics_events": remaining_keys,
                        "hidden_dismissed_ics_events": remaining_hidden,
                        "local_confirmed_events": updated_local_events,
                        "todo_tasks": updated_todos,
                    }
                )
                self._config = self._config_manager.save(updated_cfg)
                if self._google_connected and self._config.auto_sync_ics_to_google:
                    self._auto_sync_ics_courses_best_effort()

                if self._raw_events:
                    base_restored = filter_dismissed_ics_events(self._raw_events, remaining_keys, tz=tz)
                    self._events = self._merge_local_confirmed_events(base_restored, tz)
                    agenda = self._build_agenda_payload()
                else:
                    agenda = self._sync_events_internal()

                return _ok(
                    {
                        "needs_confirmation": False,
                        "restored_key": key,
                        "dismissed_count": len(self._config.dismissed_ics_events),
                        "returned_tasks": returned_titles,
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "proposed_events": [_serialize_proposal(p) for p in self._proposals],
                        "config": self._config.model_dump(mode="json"),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de restore_single_dismissed_ics_event")
            return _err(f"Impossible de rétablir ce cours : {exc}")

    def restore_dismissed_ics_events(self) -> dict[str, Any]:
        """Rétablit tous les cours ENT (`.ics`) annulés et recharge l'emploi du temps."""
        try:
            with self._lock:
                prev_count = len(self._config.dismissed_ics_events)
                updated_cfg = self._config.model_copy(
                    update={"dismissed_ics_events": [], "hidden_dismissed_ics_events": []}
                )
                self._config = self._config_manager.save(updated_cfg)
                agenda = self._sync_events_internal()
                return _ok(
                    {
                        "restored_count": prev_count,
                        "dismissed_count": 0,
                        "config": self._config.model_dump(mode="json"),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de restore_dismissed_ics_events")
            return _err(f"Impossible de rétablir les cours annulés : {exc}")

    def save_settings(self, config_dict: dict[str, Any]) -> dict[str, Any]:
        """Valide et sauvegarde `AppConfig` dans `%LOCALAPPDATA%\\SmartPlanner\\config.json`."""
        try:
            if not isinstance(config_dict, dict):
                return _err("Paramètres invalides.")

            with self._lock:
                previous_key = self._config.gemini_api_key
                merged_data = self._config.model_dump(mode="python")

                # Fusion récursive propre des sous-objets constraints / party_buffer / scheduling / places
                for key, val in config_dict.items():
                    if key == "constraints" and isinstance(val, dict):
                        c_data = dict(merged_data.get("constraints", {}))
                        for ck, cv in val.items():
                            if ck == "party_buffer" and isinstance(cv, dict):
                                pb_data = dict(c_data.get("party_buffer", {}))
                                pb_data.update(cv)
                                c_data["party_buffer"] = pb_data
                            else:
                                c_data[ck] = cv
                        # Synchronisation bidirectionnelle bedtime_target <-> sleep_start et wake_target <-> sleep_end
                        if "bedtime_target" in val and "sleep_start" not in val:
                            c_data["sleep_start"] = val["bedtime_target"]
                        elif "sleep_start" in val and "bedtime_target" not in val:
                            c_data["bedtime_target"] = val["sleep_start"]
                        if "wake_target" in val and "sleep_end" not in val:
                            c_data["sleep_end"] = val["wake_target"]
                        elif "sleep_end" in val and "wake_target" not in val:
                            c_data["wake_target"] = val["sleep_end"]
                        merged_data["constraints"] = c_data
                    elif key == "places" and isinstance(val, dict):
                        p_data = dict(merged_data.get("places", {}))
                        for pk in ("home", "work_or_school", "gym"):
                            if pk in val:
                                pv = val[pk]
                                sub = dict(p_data.get(pk, {}) or {})
                                prev_addr = str(sub.get("address") or "").strip()
                                if isinstance(pv, str):
                                    new_addr = pv.strip()
                                    sub["address"] = new_addr
                                    if new_addr != prev_addr:
                                        sub["lat"] = None
                                        sub["lon"] = None
                                        sub["status"] = "unverified" if new_addr else "empty"
                                        sub["source"] = ""
                                elif isinstance(pv, dict):
                                    sub.update(pv)
                                    # Si l'adresse a changé sans fournir de nouvelles coordonnées explicites, invalider les anciennes
                                    new_addr = str(sub.get("address") or "").strip()
                                    if "address" in pv and new_addr != prev_addr and "lat" not in pv and "lon" not in pv:
                                        sub["lat"] = None
                                        sub["lon"] = None
                                        if "status" not in pv:
                                            sub["status"] = "unverified" if new_addr else "empty"
                                        sub["source"] = ""
                                p_data[pk] = sub
                        merged_data["places"] = p_data
                        # Synchronise vers transport / school_or_workplace si non explicitement fournis à côté
                        t_in = config_dict.get("transport") if isinstance(config_dict.get("transport"), dict) else {}
                        if "home" in val:
                            t_data = dict(merged_data.get("transport", {}))
                            home_sub = p_data.get("home", {})
                            if "home_address" not in t_in and "address" in home_sub:
                                t_data["home_address"] = home_sub["address"]
                            if "home_city" not in t_in and "city" in home_sub:
                                t_data["home_city"] = home_sub["city"]
                            if "home_postcode" not in t_in and "postcode" in home_sub:
                                t_data["home_postcode"] = home_sub["postcode"]
                            if "home_lat" not in t_in:
                                t_data["home_lat"] = home_sub.get("lat")
                            if "home_lon" not in t_in:
                                t_data["home_lon"] = home_sub.get("lon")
                            merged_data["transport"] = t_data
                        if "work_or_school" in val and "school_or_workplace" not in config_dict:
                            ws = p_data.get("work_or_school", {})
                            merged_data["school_or_workplace"] = ws.get("address") or ws.get("city") or ws.get("label") or ""
                    elif key == "transport" and isinstance(val, dict):
                        t_data = dict(merged_data.get("transport", {}))
                        for tk, tv in val.items():
                            if tk in ("destination_modes", "walk_minutes_by_destination") and isinstance(tv, dict):
                                sub_map = dict(t_data.get(tk, {}) or {})
                                sub_map.update(tv)
                                t_data[tk] = sub_map
                            else:
                                t_data[tk] = tv
                        merged_data["transport"] = t_data
                        # Synchronise vers places.home si places.home n'est pas fourni
                        p_in = config_dict.get("places") if isinstance(config_dict.get("places"), dict) else {}
                        if "home" not in p_in and ("home_address" in val or "home_city" in val):
                            p_data = dict(merged_data.get("places", {}))
                            home_sub = dict(p_data.get("home", {}) or {})
                            if "home_address" in val:
                                home_sub["address"] = val["home_address"]
                            if "home_city" in val:
                                home_sub["city"] = val["home_city"]
                            p_data["home"] = home_sub
                            merged_data["places"] = p_data
                    elif key == "school_or_workplace":
                        merged_data["school_or_workplace"] = val
                        p_in = config_dict.get("places") if isinstance(config_dict.get("places"), dict) else {}
                        if "work_or_school" not in p_in:
                            p_data = dict(merged_data.get("places", {}))
                            ws_sub = dict(p_data.get("work_or_school", {}) or {})
                            ws_sub["address"] = str(val or "").strip()
                            p_data["work_or_school"] = ws_sub
                            merged_data["places"] = p_data
                    elif key == "scheduling" and isinstance(val, dict):
                        s_data = dict(merged_data.get("scheduling", {}))
                        s_data.update(val)
                        merged_data["scheduling"] = s_data
                    elif key == "category_colors" and isinstance(val, dict):
                        cc_data = dict(merged_data.get("category_colors", {}))
                        cc_data.update(val)
                        merged_data["category_colors"] = cc_data
                    elif key == "user_identity" and isinstance(val, dict):
                        id_data = dict(merged_data.get("user_identity", {}))
                        id_data.update(val)
                        merged_data["user_identity"] = id_data
                    elif key == "ollama" and isinstance(val, dict):
                        ol_data = dict(merged_data.get("ollama", {}))
                        ol_data.update(val)
                        merged_data["ollama"] = ol_data
                    elif key == "ui_theme":
                        merged_data["ui_theme"] = val
                        if "theme_preset" not in config_dict:
                            merged_data["theme_preset"] = val
                    elif key == "theme_preset":
                        merged_data["theme_preset"] = val
                        if "ui_theme" not in config_dict:
                            merged_data["ui_theme"] = val
                    else:
                        merged_data[key] = val

                validated = AppConfig.model_validate(merged_data)
                saved = self._config_manager.save(validated)

                # Si la clé API Gemini a été modifiée par l'utilisatrice, marquer la surcharge proprement
                if "gemini_api_key" in config_dict and validated.gemini_api_key != previous_key:
                    saved = self._config_manager.set_gemini_api_key(validated.gemini_api_key)

                self._config = saved
                agenda = self._sync_events_internal()

                return _ok(
                    {
                        "config": saved.model_dump(mode="json"),
                        "estimated_drive_minutes": self._estimate_drive_preview_minutes(saved),
                        "profile_ui": get_profile_ui_metadata(saved.profile_id, config=saved),
                        "available_profiles": get_available_profiles(root_dir=self._root_data_dir),
                        "campus_pack_active": is_campus_pack_active(saved.transport),
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de save_settings")
            return _err(f"Vérifie les valeurs saisies : {exc}")

    def check_ollama_status(
        self,
        base_url: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Vérifie la disponibilité du serveur local Ollama et des modèles installés."""
        try:
            with self._lock:
                client = self._build_ollama_client(
                    base_url=base_url if base_url else None,
                    model=model if model else None,
                )
            health = client.check_health()
            health["recommended_models"] = list(RECOMMENDED_OLLAMA_MODELS)
            return _ok(health)
        except Exception as exc:
            logger.exception("Erreur lors de check_ollama_status")
            return _err(f"Impossible de vérifier Ollama : {exc}")

    def check_tasks_api_status(
        self,
        base_url: str | None = None,
        api_token: str | None = None,
    ) -> dict[str, Any]:
        """Vérifie la connexion à l'API centralisée des tâches et synchronise si joignable."""
        try:
            with self._lock:
                client = self._build_tasks_api_client(
                    base_url=base_url if base_url is not None else None,
                    api_token=api_token if api_token is not None else None,
                )
            health = client.check_health()
            if health.get("available") and health.get("auth_ok"):
                remote = client.list_tasks()
                if remote is not None:
                    with self._lock:
                        local_before = list(self._config.todo_tasks)
                        merged = merge_remote_tasks(local_before, remote)
                        catchup = client.push_local_catchup(local_before, remote)
                        prev_dump = [t.model_dump(mode="json") for t in self._config.todo_tasks]
                        next_dump = [t.model_dump(mode="json") for t in merged]
                        if prev_dump != next_dump:
                            updated_cfg = self._config.model_copy(update={"todo_tasks": merged})
                            self._config = self._config_manager.save(updated_cfg)
                        health["tasks_count"] = len(remote) + catchup.get("created", 0)
                        health["todo_tasks"] = [t.model_dump(mode="json") for t in self._config.todo_tasks]
            with self._lock:
                self._tasks_api_status = {
                    "available": bool(health.get("available")),
                    "auth_ok": bool(health.get("auth_ok")),
                    "base_url": str(health.get("base_url") or ""),
                    "tasks_count": int(health.get("tasks_count", 0) or 0),
                    "error": str(health.get("error") or ""),
                }
            return _ok(health)
        except Exception as exc:
            logger.exception("Erreur lors de check_tasks_api_status")
            return _err(f"Impossible de vérifier l'API des tâches : {exc}")

    def restore_default_gemini_key(self) -> dict[str, Any]:
        """Restaure la clé API Gemini embarquée par défaut."""
        try:
            with self._lock:
                restored = self._config_manager.restore_default_gemini_api_key()
                self._config = restored
                return _ok(
                    {
                        "gemini_api_key": restored.gemini_api_key,
                        "has_embedded_api_key": self._config_manager.has_embedded_default_api_key(),
                        "ai_configured": bool(
                            self._config.ai_proxy_url
                            or get_default_ai_proxy_url()
                            or self._config_manager.get_effective_gemini_api_key(self._config)
                        ),
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de restore_default_gemini_key")
            return _err(f"Impossible de restaurer la clé par défaut : {exc}")

    # ------------------------------------------------------------------
    # Prise de rendez-vous externe intelligente (Playwright + EDT)
    # ------------------------------------------------------------------

    def save_appointment_requests(self, requests_list: list[Any]) -> dict[str, Any]:
        """Persiste les demandes de rendez-vous externes dans `config.json`."""
        try:
            if not isinstance(requests_list, list):
                return _err("Liste de demandes de RDV invalide.")
            validated = [AppointmentRequest.model_validate(item) for item in requests_list]
            with self._lock:
                updated_cfg = self._config.model_copy(update={"appointment_requests": validated})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "appointment_requests": [r.model_dump(mode="json") for r in self._config.appointment_requests],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de save_appointment_requests")
            return _err(f"Impossible d'enregistrer les demandes de rendez-vous : {exc}")

    def search_appointment_slots(
        self,
        request_id: str,
        pasted_slots_text: str = "",
    ) -> dict[str, Any]:
        """Récupère les créneaux disponibles et retourne les meilleurs créneaux compatibles avec l'EDT."""
        try:
            rid = str(request_id or "").strip()
            with self._lock:
                req = next((r for r in self._config.appointment_requests if r.id == rid), None)
                if req is None:
                    return _err(f"Demande de rendez-vous introuvable : {rid}")

                tz = self._config.get_zoneinfo()
                now_local = datetime.now(tz)

                # Collecter tous les événements sur la fenêtre cible du RDV
                scheduler = self._build_scheduler()
                events, _warnings = scheduler.collect_week_events(
                    now=now_local,
                    horizon_days=req.target_window_days + 1,
                )

                raw_slots, source = self._appointment_service.fetch_available_slots(
                    req,
                    pasted_slots_text=pasted_slots_text,
                    now=now_local,
                )
                matches = self._appointment_service.match_best_slots(
                    req,
                    raw_slots,
                    events=events,
                    config=self._config,
                    transvilles_service=self._transvilles_service,
                    now=now_local,
                )
                serialized_matches = [m.model_dump(mode="json") for m in matches]
                return _ok(
                    {
                        "request_id": req.id,
                        "source": source,
                        "raw_slot_count": len(raw_slots),
                        "matches": serialized_matches,
                        "best_match": serialized_matches[0] if serialized_matches else None,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de search_appointment_slots")
            return _err(f"Erreur lors de la recherche de créneaux : {exc}")

    def confirm_and_book_appointment(
        self,
        request_id: str,
        slot_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Réserve le créneau via Playwright et ajoute immédiatement le RDV dans Google Calendar."""
        try:
            rid = str(request_id or "").strip()
            if not isinstance(slot_data, dict):
                return _err("Données du créneau de rendez-vous invalides.")

            with self._lock:
                req = next((r for r in self._config.appointment_requests if r.id == rid), None)
                if req is None:
                    return _err(f"Demande de rendez-vous introuvable : {rid}")

                tz = self._config.get_zoneinfo()
                start_raw = str(slot_data.get("start") or slot_data.get("start_iso") or "").strip()
                end_raw = str(slot_data.get("end") or slot_data.get("end_iso") or "").strip()
                start_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
                end_dt = (
                    datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
                    if end_raw
                    else start_dt + timedelta(minutes=req.duration_minutes)
                )
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=tz)
                if end_dt.tzinfo is None:
                    end_dt = end_dt.replace(tzinfo=tz)

                slot = ExternalAppointmentSlot(
                    slot_id=str(slot_data.get("slot_id") or "").strip() or "slot",
                    start=start_dt,
                    end=end_dt,
                    provider_name=str(slot_data.get("provider_name") or req.provider_name),
                    booking_url=str(slot_data.get("booking_url") or req.booking_url),
                )

                booking = self._appointment_service.book_slot(
                    req,
                    slot,
                    user_identity=self._config.user_identity,
                )

                calendar_event_id: str | None = None
                if self._google_service.is_authenticated() and booking.status in (
                    "booked",
                    "paused_verification",
                    "fallback_manual",
                ):
                    desc_parts = [f"Prestataire : {req.provider_name or 'Externe'}"]
                    if req.booking_url:
                        desc_parts.append(f"Lien : {req.booking_url}")
                    if booking.status == "paused_verification":
                        desc_parts.append("Note : Vérification SMS/paiement à finaliser sur le site.")
                    cal_ev = ValidatedProposedEvent(
                        title=req.title,
                        description="\n".join(desc_parts),
                        start=slot.start,
                        end=slot.end,
                        slot_id=slot.slot_id,
                        original_task=req.title,
                        rationale=booking.message,
                        category="perso",
                        selected=True,
                    )
                    created = self._google_service.create_event(
                        cal_ev,
                        calendar_id=self._config.google_target_calendar_id,
                    )
                    calendar_event_id = str(created.get("id", "")) if isinstance(created, dict) else None
                    booking = booking.model_copy(update={"calendar_event_id": calendar_event_id})

                new_status = (
                    "booked"
                    if booking.status == "booked"
                    else ("paused_verification" if booking.status == "paused_verification" else req.status)
                )
                updated_reqs = [
                    r.model_copy(update={"status": new_status}) if r.id == req.id else r
                    for r in self._config.appointment_requests
                ]
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"appointment_requests": updated_reqs})
                )
                agenda = self._sync_events_internal()

                return _ok(
                    {
                        "booking": booking.model_dump(mode="json"),
                        "calendar_event_id": calendar_event_id,
                        "appointment_requests": [r.model_dump(mode="json") for r in self._config.appointment_requests],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de confirm_and_book_appointment")
            return _err(f"Impossible de confirmer le rendez-vous : {exc}")

    # ------------------------------------------------------------------
    # V2 : Vue d'ensemble (À faire, Faire maintenant), RDV proactif, Panier Drive
    # ------------------------------------------------------------------

    def save_todo_tasks(self, tasks_list: list[Any]) -> dict[str, Any]:
        """Persiste les tâches (avec description, importance, échéance) dans `config.json`."""
        try:
            if not isinstance(tasks_list, list):
                return _err("Liste de tâches invalide.")
            parsed_tasks, _ = self._parse_tasks_payload(tasks_list)
            with self._lock:
                previous_tasks = list(self._config.todo_tasks)
                updated_cfg = self._config.model_copy(update={"todo_tasks": parsed_tasks})
                self._config = self._config_manager.save(updated_cfg)
                api_sync = self._push_tasks_diff_to_api(previous_tasks, list(self._config.todo_tasks))
                return _ok(
                    {
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "tasks_api_sync": api_sync,
                        "tasks_api_status": dict(self._tasks_api_status),
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de save_todo_tasks")
            return _err(f"Impossible d'enregistrer les tâches : {exc}")

    def add_idea_note(self, text: str) -> dict[str, Any]:
        """Ajoute une idée en vrac dans la planche d'idées persistée."""
        try:
            cleaned = str(text or "").strip()
            if not cleaned:
                return _err("Indique un texte pour l'idée.")
            note = IdeaNote(text=cleaned)
            with self._lock:
                updated_notes = [note, *list(self._config.idea_notes)]
                updated_cfg = self._config.model_copy(update={"idea_notes": updated_notes})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "idea": note.model_dump(mode="json"),
                        "idea_notes": [n.model_dump(mode="json") for n in self._config.idea_notes],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de add_idea_note")
            return _err(f"Impossible d'enregistrer l'idée : {exc}")

    def delete_idea_note(self, idea_id: str) -> dict[str, Any]:
        """Supprime une idée de la planche d'idées."""
        try:
            target = str(idea_id or "").strip()
            with self._lock:
                remaining = [n for n in self._config.idea_notes if n.id != target]
                updated_cfg = self._config.model_copy(update={"idea_notes": remaining})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "idea_notes": [n.model_dump(mode="json") for n in self._config.idea_notes],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de delete_idea_note")
            return _err(f"Impossible de supprimer l'idée : {exc}")

    def promote_idea_to_task(self, idea_id: str) -> dict[str, Any]:
        """Transforme une idée en vrac en tâche à planifier."""
        try:
            target = str(idea_id or "").strip()
            with self._lock:
                match = next((n for n in self._config.idea_notes if n.id == target), None)
                if match is None:
                    return _err("Idée introuvable.")
                new_task = TaskInput(raw_text=match.text)
                remaining_ideas = [n for n in self._config.idea_notes if n.id != target]
                prev_tasks = list(self._config.todo_tasks)
                updated_tasks = [*prev_tasks, new_task]
                updated_cfg = self._config.model_copy(
                    update={"idea_notes": remaining_ideas, "todo_tasks": updated_tasks}
                )
                self._config = self._config_manager.save(updated_cfg)
                self._push_tasks_diff_to_api(prev_tasks, list(self._config.todo_tasks))
                return _ok(
                    {
                        "task": new_task.model_dump(mode="json"),
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "idea_notes": [n.model_dump(mode="json") for n in self._config.idea_notes],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de promote_idea_to_task")
            return _err(f"Impossible de transformer l'idée en tâche : {exc}")

    # ------------------------------------------------------------------
    # Boîte de réception mobile (Inbox IA -> Carte unifiée « À valider »)
    # ------------------------------------------------------------------

    def ingest_mobile_capture(
        self,
        raw_text: str,
        source_label: str = "Mobile",
        inbox_event_id: str | None = None,
    ) -> dict[str, Any]:
        """Trie une phrase libre capturée sur mobile (`grocery`, `event`, `task`, `idea`)
        et l'ajoute à la file « À valider » persistée dans `config.json`.
        """
        try:
            cleaned = str(raw_text or "").strip()
            if not cleaned:
                return _err("La phrase capturée ne peut pas être vide.")

            tz = self._config.get_zoneinfo()
            now_dt = datetime.now(tz)
            try:
                gemini = self._build_gemini_service()
                triaged = gemini.ingest_mobile_capture(
                    cleaned,
                    now=now_dt,
                    source_label=(source_label or "Mobile").strip() or "Mobile",
                    inbox_event_id=inbox_event_id,
                )
            except Exception as exc:
                logger.warning("Repli local pour ingest_mobile_capture (%s)", exc)
                triaged = classify_mobile_capture_local(
                    cleaned,
                    now=now_dt,
                    source_label=(source_label or "Mobile").strip() or "Mobile",
                    inbox_event_id=inbox_event_id,
                )

            with self._lock:
                existing = list(self._config.mobile_inbox)
                if inbox_event_id and any(m.inbox_event_id == inbox_event_id for m in existing):
                    return _ok(
                        {
                            "item": next(m for m in existing if m.inbox_event_id == inbox_event_id).model_dump(mode="json"),
                            "mobile_inbox": [m.model_dump(mode="json") for m in existing],
                        }
                    )
                updated_inbox = [triaged, *existing]
                updated_cfg = self._config.model_copy(update={"mobile_inbox": updated_inbox})
                self._config = self._config_manager.save(updated_cfg)
                return _ok(
                    {
                        "item": triaged.model_dump(mode="json"),
                        "mobile_inbox": [m.model_dump(mode="json") for m in self._config.mobile_inbox],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de ingest_mobile_capture")
            return _err(f"Impossible de trier la capture mobile : {exc}")

    def validate_mobile_capture(
        self,
        item_id: str,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Valide une capture mobile triée et l'insère dans la bonne destination
        (`grocery` -> courses, `event` -> agenda, `task` -> tâches, `idea` -> idées).
        """
        try:
            target = str(item_id or "").strip()
            edits = overrides if isinstance(overrides, dict) else {}

            with self._lock:
                match = next((m for m in self._config.mobile_inbox if m.id == target), None)
                if match is None:
                    return _err("Capture mobile introuvable.")

                kind = str(edits.get("kind") or match.kind).strip().lower()
                if kind not in ("grocery", "event", "task", "idea"):
                    kind = match.kind
                title = str(edits.get("title") or match.title).strip() or match.title
                date_iso = str(edits.get("date_iso") if "date_iso" in edits else (match.date_iso or "")).strip() or None
                start_time = str(edits.get("start_time") if "start_time" in edits else (match.start_time or "")).strip() or None
                due_date = str(edits.get("due_date") if "due_date" in edits else (match.due_date or "")).strip() or None
                raw_dur = edits.get("duration_minutes") if "duration_minutes" in edits else match.duration_minutes
                try:
                    duration_minutes = int(raw_dur) if raw_dur not in (None, "") else None
                except (TypeError, ValueError):
                    duration_minutes = match.duration_minutes
                quantity = str(edits.get("quantity") if "quantity" in edits else match.quantity).strip()
                store = str(edits.get("store") if "store" in edits else match.store).strip() or "Supermarché"

                remaining_inbox = [m for m in self._config.mobile_inbox if m.id != target]
                updated_fields: dict[str, Any] = {"mobile_inbox": remaining_inbox}
                created_payload: dict[str, Any] = {}
                agenda_payload: dict[str, Any] | None = None

                if kind == "grocery":
                    incoming = [GroceryItemInput(name=title, quantity=quantity, store=store)]
                    merged_groceries, _, _ = merge_grocery_items(self._config.grocery_items, incoming)
                    updated_fields["grocery_items"] = merged_groceries
                    created_payload = incoming[0].model_dump(mode="json")
                elif kind == "idea":
                    note = IdeaNote(text=title)
                    updated_fields["idea_notes"] = [note, *list(self._config.idea_notes)]
                    created_payload = note.model_dump(mode="json")
                elif kind == "task":
                    new_task = TaskInput(
                        raw_text=title,
                        duration_minutes=duration_minutes,
                        due_date=due_date or date_iso,
                    )
                    updated_fields["todo_tasks"] = [*list(self._config.todo_tasks), new_task]
                    created_payload = new_task.model_dump(mode="json")

                updated_cfg = self._config.model_copy(update=updated_fields)
                self._config = self._config_manager.save(updated_cfg)

                if match.inbox_event_id and self._google_service.is_authenticated() and self._voice_inbox_calendar_id:
                    try:
                        self._google_service.delete_event(self._voice_inbox_calendar_id, match.inbox_event_id)
                        self._voice_inbox_tasks = [
                            t for t in self._voice_inbox_tasks if t.get("event_id") != match.inbox_event_id
                        ]
                    except Exception:
                        pass

            # Pour un événement, créer directement dans l'agenda via add_impromptu_event (hors verrou)
            if kind == "event":
                tz = self._config.get_zoneinfo()
                now_dt = datetime.now(tz)
                ev_date = date_iso or now_dt.strftime("%Y-%m-%d")
                ev_start = start_time or "14:00"
                ev_dur = max(15, min(480, duration_minutes or 60))
                try:
                    start_dt = datetime.strptime(f"{ev_date} {ev_start}", "%Y-%m-%d %H:%M")
                except ValueError:
                    start_dt = now_dt.replace(tzinfo=None, second=0, microsecond=0)
                end_dt = start_dt + timedelta(minutes=ev_dur)
                ev_resp = self.add_impromptu_event(
                    title=title,
                    start_iso=start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    end_iso=end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    is_party=False,
                )
                if ev_resp.get("ok") and isinstance(ev_resp.get("data"), dict):
                    created_payload = ev_resp["data"].get("event") or {}
                    agenda_payload = ev_resp["data"].get("agenda")

            with self._lock:
                return _ok(
                    {
                        "validated_kind": kind,
                        "created": created_payload,
                        "mobile_inbox": [m.model_dump(mode="json") for m in self._config.mobile_inbox],
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "idea_notes": [n.model_dump(mode="json") for n in self._config.idea_notes],
                        "grocery_items": [g.model_dump(mode="json") for g in self._config.grocery_items],
                        "agenda": agenda_payload,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de validate_mobile_capture")
            return _err(f"Impossible de valider la capture mobile : {exc}")

    def dismiss_mobile_capture(self, item_id: str) -> dict[str, Any]:
        """Ignore et retire une capture mobile de la carte « À valider »."""
        try:
            target = str(item_id or "").strip()
            with self._lock:
                match = next((m for m in self._config.mobile_inbox if m.id == target), None)
                remaining = [m for m in self._config.mobile_inbox if m.id != target]
                updated_cfg = self._config.model_copy(update={"mobile_inbox": remaining})
                self._config = self._config_manager.save(updated_cfg)
                if match and match.inbox_event_id and self._google_service.is_authenticated() and self._voice_inbox_calendar_id:
                    try:
                        self._google_service.delete_event(self._voice_inbox_calendar_id, match.inbox_event_id)
                        self._voice_inbox_tasks = [
                            t for t in self._voice_inbox_tasks if t.get("event_id") != match.inbox_event_id
                        ]
                    except Exception:
                        pass
                return _ok(
                    {
                        "mobile_inbox": [m.model_dump(mode="json") for m in self._config.mobile_inbox],
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de dismiss_mobile_capture")
            return _err(f"Impossible d'ignorer la capture mobile : {exc}")

    def schedule_task_now(self, task_payload: dict[str, Any]) -> dict[str, Any]:
        """Insère immédiatement une tâche sur le créneau libre en cours (« Faire maintenant »)
        et met à jour l'EDT + Google Calendar (si connecté).
        """
        try:
            if not isinstance(task_payload, dict):
                return _err("Tâche invalide.")
            parsed, _ = self._parse_tasks_payload([task_payload])
            if not parsed:
                return _err("Le titre de la tâche est vide.")
            task = parsed[0]

            with self._lock:
                if not self._has_synced_once:
                    self._sync_events_internal()

                proposed, msg = schedule_task_immediately(
                    task=task,
                    events=self._events,
                    config=self._config,
                    existing_proposals=self._proposals,
                    transvilles_service=self._transvilles_service,
                )
                if proposed is None:
                    return _err(msg)

                tz = self._config.get_zoneinfo()
                pushed_to_google = False
                google_event_id: str | None = None
                if self._google_service.is_authenticated():
                    created = self._google_service.create_event(
                        proposed,
                        calendar_id=self._config.google_target_calendar_id,
                    )
                    pushed_to_google = True
                    if isinstance(created, dict):
                        google_event_id = str(created.get("id") or "").strip() or None

                # Persister dans local_confirmed_events (en ligne ET hors-ligne) pour survivre au redémarrage
                loc_now = LocalConfirmedEvent(
                    title=proposed.title,
                    start_iso=proposed.start.astimezone(tz).isoformat(),
                    end_iso=proposed.end.astimezone(tz).isoformat(),
                    description=proposed.description or proposed.rationale or "",
                    category=proposed.category or "personnel",
                    status="confirmed",
                    synced_google=pushed_to_google,
                    google_event_id=google_event_id,
                    google_calendar_id=self._config.google_target_calendar_id if pushed_to_google else None,
                    task_id=task.id,
                    original_task_text=task.raw_text,
                    original_duration_minutes=task.duration_minutes or proposed.duration_minutes,
                    original_due_date=task.due_date,
                    original_importance=task.importance,
                    placed_minutes=proposed.duration_minutes,
                )
                updated_locals = [*list(self._config.local_confirmed_events), loc_now]

                # Marquer la tâche comme terminée dans `todo_tasks` si elle y figure
                updated_todos = [
                    t.model_copy(update={"completed": True})
                    if (t.id == task.id or t.raw_text.strip().lower() == task.raw_text.strip().lower())
                    else t
                    for t in self._config.todo_tasks
                ]
                self._config = self._config_manager.save(
                    self._config.model_copy(
                        update={
                            "local_confirmed_events": updated_locals,
                            "todo_tasks": updated_todos,
                        }
                    )
                )
                if pushed_to_google:
                    agenda = self._sync_events_internal()
                else:
                    self._events = self._merge_local_confirmed_events(self._events, tz)
                    agenda = self._build_agenda_payload()

                return _ok(
                    {
                        "scheduled_event": _serialize_proposal(proposed),
                        "pushed_to_google": pushed_to_google,
                        "message": msg,
                        "todo_tasks": [t.model_dump(mode="json") for t in self._config.todo_tasks],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de schedule_task_now")
            return _err(f"Impossible de planifier immédiatement : {exc}")

    def assist_book_appointment(
        self,
        request_id: str,
        slot_payload: dict[str, Any],
        *,
        headless: bool = False,
    ) -> dict[str, Any]:
        """Lance l'automatisation Playwright (`BookingAutomationService`) jusqu'à l'écran final
        et ajoute simultanément le RDV dans Google Calendar.
        """
        try:
            if not isinstance(slot_payload, dict):
                return _err("Créneau de rendez-vous invalide.")

            with self._lock:
                req = next((r for r in self._config.appointment_requests if r.id == request_id), None)
                if req is None:
                    return _err("Demande de rendez-vous introuvable.")

                tz = self._config.get_zoneinfo()
                s_raw = str(slot_payload.get("start") or slot_payload.get("start_iso") or "").strip()
                e_raw = str(slot_payload.get("end") or slot_payload.get("end_iso") or "").strip()
                s_dt = datetime.fromisoformat(s_raw.replace("Z", "+00:00"))
                e_dt = datetime.fromisoformat(e_raw.replace("Z", "+00:00"))
                if s_dt.tzinfo is None:
                    s_dt = s_dt.replace(tzinfo=tz)
                if e_dt.tzinfo is None:
                    e_dt = e_dt.replace(tzinfo=tz)

                slot = ExternalAppointmentSlot(
                    slot_id=str(slot_payload.get("slot_id") or "proactive"),
                    start=s_dt.astimezone(tz),
                    end=e_dt.astimezone(tz),
                    provider_name=str(slot_payload.get("provider_name") or req.provider_name),
                    booking_url=str(slot_payload.get("booking_url") or req.booking_url),
                    raw_label=str(slot_payload.get("raw_label") or ""),
                )

                booking = self._booking_automation.assist_booking(
                    req,
                    slot,
                    user_identity=self._config.user_identity,
                    headless=headless,
                )

                calendar_event_id: str | None = None
                if self._google_service.is_authenticated():
                    cal_ev = ValidatedProposedEvent(
                        title=req.title,
                        description=f"Prestataire : {req.provider_name or 'Institut'}\n{req.booking_url}".strip(),
                        start=slot.start,
                        end=slot.end,
                        slot_id=slot.slot_id,
                        original_task=req.title,
                        rationale=booking.message,
                        category="perso",
                        selected=True,
                    )
                    created = self._google_service.create_event(
                        cal_ev,
                        calendar_id=self._config.google_target_calendar_id,
                    )
                    calendar_event_id = str(created.get("id", "")) if isinstance(created, dict) else None
                    booking = booking.model_copy(update={"calendar_event_id": calendar_event_id})

                new_status = "booked" if booking.status == "booked" else "paused_verification"
                updated_reqs = [
                    r.model_copy(update={"status": new_status}) if r.id == req.id else r
                    for r in self._config.appointment_requests
                ]
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"appointment_requests": updated_reqs})
                )
                agenda = self._sync_events_internal()

                return _ok(
                    {
                        "booking": booking.model_dump(mode="json"),
                        "calendar_event_id": calendar_event_id,
                        "appointment_requests": [r.model_dump(mode="json") for r in self._config.appointment_requests],
                        "agenda": agenda,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de assist_book_appointment")
            return _err(f"Impossible de lancer la réservation assistée : {exc}")

    def save_recurring_groceries(
        self,
        items_list: list[Any],
        reminder_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Enregistre la liste des articles récurrents (Drive / supermarché)."""
        try:
            if not isinstance(items_list, list):
                return _err("Liste d'articles récurrents invalide.")
            validated = [RecurringGroceryItem.model_validate(item) for item in items_list]
            with self._lock:
                updates: dict[str, Any] = {"recurring_groceries": validated}
                if reminder_enabled is not None:
                    updates["recurring_grocery_reminder_enabled"] = bool(reminder_enabled)
                self._config = self._config_manager.save(self._config.model_copy(update=updates))
                reminder = prepare_recurring_cart_reminder(self._config)
                return _ok(
                    {
                        "recurring_groceries": [r.model_dump(mode="json") for r in self._config.recurring_groceries],
                        "drive_reminder": reminder,
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de save_recurring_groceries")
            return _err(f"Impossible d'enregistrer les courses récurrentes : {exc}")

    def launch_drive_cart_automation(
        self,
        provider: str = "Mon drive (supermarché)",
        extra_items: list[Any] | None = None,
        include_weekly_groceries: bool = True,
        headless: bool = False,
    ) -> dict[str, Any]:
        """Prépare la liste finale (récurrents + menu/liste + ajouts de dernière minute)
        et lance le remplissage automatique du panier Drive via Playwright.
        """
        try:
            with self._lock:
                self._config = self._config_manager.save(
                    self._config.model_copy(update={"last_drive_provider": provider})
                )
                items_to_fill = collect_drive_cart_items(
                    self._config,
                    provider=provider,
                    include_weekly_groceries=include_weekly_groceries,
                    extra_items=extra_items or (),
                )
                result = self._drive_automation.fill_drive_cart(
                    provider=provider,
                    items=items_to_fill,
                    headless=headless,
                )
                return _ok(
                    {
                        "result": result.model_dump(mode="json"),
                        "items_count": len(items_to_fill),
                    }
                )
        except Exception as exc:
            logger.exception("Erreur lors de launch_drive_cart_automation")
            return _err(f"Erreur lors du remplissage du panier Drive : {exc}")

    # ------------------------------------------------------------------
    # Mises à jour OTA légères (Windows)
    # ------------------------------------------------------------------

    def check_for_updates(self, manifest_url: str = "") -> dict[str, Any]:
        """Vérifie le manifeste distant (`latest.json`) et retourne l'état de mise à jour."""
        try:
            url = (manifest_url or "").strip() or (self._config.update_manifest_url or "").strip() or None
            status = self._updater.check(manifest_url=url)
            return _ok(status)
        except Exception as exc:
            logger.exception("Erreur lors de check_for_updates")
            return _err(f"Impossible de vérifier les mises à jour : {exc}")

    def start_update_download(self) -> dict[str, Any]:
        """Démarre en arrière-plan le téléchargement de la mise à jour vérifiée."""
        try:
            status = self._updater.start_download()
            return _ok(status)
        except UpdateError as exc:
            return _err(str(exc))
        except Exception as exc:
            logger.exception("Erreur lors de start_update_download")
            return _err(f"Impossible de démarrer le téléchargement : {exc}")

    def get_update_status(self) -> dict[str, Any]:
        """Retourne l'état courant et la progression du téléchargement OTA."""
        try:
            return _ok(self._updater.get_status())
        except Exception as exc:
            logger.exception("Erreur lors de get_update_status")
            return _err(f"Impossible de lire l'état de la mise à jour : {exc}")

    def apply_pending_update(self) -> dict[str, Any]:
        """Sauvegarde le binaire, lance le script de remplacement différé et ferme l'application."""
        try:
            result = self._updater.apply_update()
            win = self._window
            if win is not None and hasattr(win, "destroy"):
                def _close_later() -> None:
                    try:
                        win.destroy()
                    except Exception:
                        pass

                timer = threading.Timer(0.4, _close_later)
                timer.daemon = True
                timer.start()
            return _ok(result)
        except UpdateError as exc:
            return _err(str(exc))
        except Exception as exc:
            logger.exception("Erreur lors de apply_pending_update")
            return _err(f"Impossible d'appliquer la mise à jour : {exc}")
