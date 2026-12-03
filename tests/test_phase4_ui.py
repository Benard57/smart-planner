"""Tests smoke / headless de la Phase 4 : UI CustomTkinter « Midnight Slate »."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.core.scheduler import SchedulingResult, build_constraint_blocks
from src.models import (
    AppConfig,
    CalendarEvent,
    CourseType,
    EventSource,
    GoogleCalendarInfo,
    UnscheduledTask,
    ValidatedProposedEvent,
)
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui import theme
from src.ui.app import SmartPlannerApp
from src.ui.views.tasks_view import QUICK_EXAMPLES

PARIS = ZoneInfo("Europe/Paris")


def test_pillow_assets_exist_and_are_valid() -> None:
    ico_path = theme.get_app_icon_path()
    assert ico_path is not None
    assert Path(ico_path).is_file()
    assert Path(ico_path).stat().st_size > 1000

    for icon_name in (
        "logo.png",
        "sparkles_active.png",
        "sparkles_inactive.png",
        "calendar_active.png",
        "calendar_inactive.png",
        "settings_active.png",
        "settings_inactive.png",
        "refresh.png",
    ):
        assert theme.load_icon(icon_name) is not None


def test_app_headless_smoke_navigation_views_and_settings(tmp_path: Path) -> None:
    data_dir = tmp_path / "appdata"
    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_GEMINI_API_KEY=AIza-default-ui-test\n", encoding="utf-8")

    cfg_manager = ConfigManager(data_dir=data_dir, env_path=env_file)
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    ics_service = ICSService(data_dir=data_dir)

    app = SmartPlannerApp(
        data_dir=data_dir,
        config_manager=cfg_manager,
        ics_service=ics_service,
        google_service=fake_google,
        auto_sync=False,
    )
    try:
        # Garder la fenêtre cachée pendant le test headless
        app.withdraw()
        app.update_idletasks()

        # 1. Navigation fluide entre les 3 vues
        for view_key in ("tasks", "planning", "settings", "tasks"):
            app.navigate(view_key)
            app.update_idletasks()

        # 2. Vue Tâches & IA : nouveaux exemples neutres, bouton sobre -> indigo, prévisualisation
        assert QUICK_EXAMPLES == (
            "Finir le compte-rendu de TP 1h30 avant jeudi",
            "Faire les courses 1h demain en fin d'aprèm",
            "Préparer ma présentation 2h avant vendredi",
        )
        assert app.tasks_view._push_btn.cget("fg_color") == theme.BG_BUTTON_DISABLED

        app.tasks_view._add_task("Finir le compte-rendu de TP 1h30 avant jeudi")
        app.tasks_view._add_task("Faire les courses 1h demain en fin d'aprèm")
        assert len(app.tasks_view._tasks) == 2

        first_id = app.tasks_view._tasks[0].id
        app.tasks_view._commit_edit_task(first_id, "Finir le compte-rendu de TP réseaux 1h30 avant jeudi")
        assert app.tasks_view._tasks[0].raw_text == "Finir le compte-rendu de TP réseaux 1h30 avant jeudi"

        now = datetime(2026, 12, 4, 10, 0, tzinfo=PARIS)
        prop = ValidatedProposedEvent(
            title="Compte-rendu de TP réseaux",
            start=datetime(2026, 12, 4, 14, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 4, 15, 30, tzinfo=PARIS),
            slot_id="S1",
            original_task="Finir le compte-rendu de TP réseaux 1h30 avant jeudi",
            rationale="Créneau calme vendredi après-midi.",
            selected=True,
        )
        result = SchedulingResult(
            window_start=now,
            window_end=now + timedelta(days=7),
            proposed_events=[prop],
            unscheduled_tasks=[
                UnscheduledTask(task="Faire les courses 1h demain en fin d'aprèm", reason="Journée complète.")
            ],
            assistant_summary="J'ai placé ton compte-rendu de TP vendredi après-midi.",
            party_context_notes=["Lendemain de soirée protégé jusqu'à 11:00."],
        )
        app.tasks_view.display_scheduling_result(result)
        app.tasks_view.set_context_info(free_slot_count=8, google_connected=True)
        app.update_idletasks()
        assert len(app.tasks_view.get_current_proposals()) == 1
        assert app.tasks_view._push_btn.cget("fg_color") == theme.ACCENT

        # 3. Vue Planning 7 jours (fonctionne même Google déconnecté avec cours .ics + soirée)
        sample_events = [
            CalendarEvent(
                title="SYNTHESE LOGIQUE",
                start=datetime(2026, 12, 4, 8, 30, tzinfo=PARIS),
                end=datetime(2026, 12, 4, 10, 30, tzinfo=PARIS),
                source=EventSource.ICS_TIMETABLE,
                course_type=CourseType.CM,
                campus="Claudin Le Jeune 2",
                location="CLAUDIN LE JEUNE 2 - AMPHI 150",
            ),
            CalendarEvent(
                title="Soirée Tonus",
                start=datetime(2026, 12, 4, 22, 0, tzinfo=PARIS),
                end=datetime(2026, 12, 5, 2, 0, tzinfo=PARIS),
                source=EventSource.GOOGLE_PERSONAL,
            ),
            CalendarEvent(
                title="Pause pédagogique",
                start=datetime(2026, 12, 6, 8, 0, tzinfo=PARIS),
                end=datetime(2026, 12, 6, 18, 0, tzinfo=PARIS),
                source=EventSource.ICS_TIMETABLE,
                is_holiday=True,
            ),
        ]
        constraints = build_constraint_blocks(
            events=sample_events,
            window_start=datetime(2026, 12, 4, 0, 0, tzinfo=PARIS),
            window_end=datetime(2026, 12, 11, 0, 0, tzinfo=PARIS),
            config=AppConfig(),
        )
        app.planning_view.update_data(
            events=sample_events,
            constraint_blocks=constraints,
            proposals=[prop],
            now=now,
            google_connected=False,
        )
        app.planning_view.on_container_resize(1100)
        app.tasks_view.on_container_resize(1100)
        app.update_idletasks()
        assert len(app.planning_view._grid_scroll.winfo_children()) == 7

        # 4. Vue Réglages : sous-calendriers, trajets par campus, sauvegarde dans config.json
        app.settings_view.set_google_status(
            connected=True,
            email="etudiante@gmail.com",
            calendars=[
                GoogleCalendarInfo(id="etudiante@gmail.com", summary="Principal", primary=True),
                GoogleCalendarInfo(id="edt@group.calendar.google.com", summary="EDT UPHF Android"),
            ],
        )
        app.settings_view._calendar_vars["edt@group.calendar.google.com"].set(True)
        app.settings_view._campus_entries["Tertiales"].delete(0, "end")
        app.settings_view._campus_entries["Tertiales"].insert(0, "15")
        app.settings_view._party_wake_menu.set("11:30")
        app.settings_view._handle_save()
        app.update_idletasks()

        reloaded = cfg_manager.load(force_reload=True)
        assert reloaded.google_timetable_calendar_ids == ["edt@group.calendar.google.com"]
        assert reloaded.constraints.campus_commute_minutes["Tertiales"] == 15
        assert reloaded.constraints.party_buffer.next_day_start_time == "11:30"
        assert reloaded.gemini_api_key == "AIza-default-ui-test"

        # 5. Toast & Sidebar status
        app.sidebar.update_status(
            google_connected=True,
            google_email="etudiante@gmail.com",
            course_count=5,
            personal_count=2,
        )
        app.show_toast("Test notification Midnight Slate", kind="ai")
        app.update_idletasks()
    finally:
        app._on_close()
