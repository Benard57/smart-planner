"""Tests unitaires V2 : cours dynamique du lundi, description/importance/échéance, vue d'ensemble, RDV proactif et panier Drive."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.core.scheduler import (
    build_dynamic_rule_events,
    compute_free_slots,
    generate_schedule_proposal,
)
from src.models import (
    AppConfig,
    AppointmentRequest,
    CalendarEvent,
    CourseType,
    DynamicRecurringRule,
    EventSource,
    ExternalAppointmentSlot,
    RecurringGroceryItem,
    TaskItem,
    TransportConfig,
    UserIdentity,
)
from src.services.booking_automation import (
    BookingAutomationService,
    detect_proactive_appointment_proposals,
)
from src.services.drive_automation import (
    DriveAutomationService,
    collect_drive_cart_items,
    prepare_recurring_cart_reminder,
)
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def _mock_persistent_playwright(*, page_text: str = "Récapitulatif", has_search: bool = True):
    page = MagicMock()
    page.inner_text.return_value = page_text

    def locator_side_effect(selector: str):
        loc = MagicMock()
        if "search" in selector.lower() or "recherch" in selector.lower():
            loc.first.count.return_value = 1 if has_search else 0
        else:
            loc.first.count.return_value = 1
        return loc

    page.locator.side_effect = locator_side_effect
    page.get_by_text.return_value.first = MagicMock()
    page.get_by_role.return_value.first = MagicMock()
    page.get_by_role.return_value.first.count.return_value = 1

    context = MagicMock()
    context.pages = [page]
    context.new_page.return_value = page

    pw = MagicMock()
    pw.chromium.launch_persistent_context.return_value = context

    cm = MagicMock()
    cm.__enter__.return_value = pw
    cm.__exit__.return_value = False
    return cm, context, page


# ---------------------------------------------------------------------------
# 1. Cours particulier récurrent dynamique (« Cours avec Louanne » le lundi)
# ---------------------------------------------------------------------------


def test_monday_dynamic_tutoring_louanne_after_last_ent_course_and_in_prompt() -> None:
    rule = DynamicRecurringRule(
        title="Cours particulier avec Louanne",
        weekday=0,  # Lundi
        anchor="after_last_class",
        buffer_minutes=30,
        duration_minutes=60,
        enabled=True,
    )
    assert rule.days_of_week == [0]
    assert rule.offset_minutes == 30

    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        recurring_dynamic_events=[rule],
    )

    # Lundi 7 déc 2026 : dernier cours ENT finit à 17h30 -> Louanne automatiquement 18h00-19h00
    # Lundi 14 déc 2026 : dernier cours ENT finit à 16h15 -> Louanne automatiquement 16h45-17h45
    events = [
        CalendarEvent(
            id="ent-mon1",
            title="TD ALGEBRE",
            start=_dt(2026, 12, 7, 15, 30),
            end=_dt(2026, 12, 7, 17, 30),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TD,
        ),
        CalendarEvent(
            id="ent-mon2",
            title="CM RESEAUX",
            start=_dt(2026, 12, 14, 14, 15),
            end=_dt(2026, 12, 14, 16, 15),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.CM,
        ),
    ]

    dyn = build_dynamic_rule_events(events, _dt(2026, 12, 7, 0, 0), _dt(2026, 12, 15, 0, 0), cfg)
    assert len(dyn) == 2
    assert dyn[0].title == "Cours particulier avec Louanne"
    assert dyn[0].start == _dt(2026, 12, 7, 18, 0)
    assert dyn[0].end == _dt(2026, 12, 7, 19, 0)
    assert dyn[1].start == _dt(2026, 12, 14, 16, 45)
    assert dyn[1].end == _dt(2026, 12, 14, 17, 45)

    # Vérifier que le créneau 18h00-19h00 est bien bloqué dans compute_free_slots et transmis à build_prompt()
    slots = compute_free_slots(
        events=events + dyn,
        constraint_blocks=[],
        window_start=_dt(2026, 12, 7, 17, 30),
        window_end=_dt(2026, 12, 7, 21, 0),
        tz=PARIS,
        round_start=False,
    )
    assert all(not (s.start < _dt(2026, 12, 7, 19, 0) and s.end > _dt(2026, 12, 7, 18, 0)) for s in slots)

    gem = GeminiSchedulerService(api_key="test")
    prompt = gem.build_prompt(
        now=_dt(2026, 12, 7, 8, 0),
        tasks=[TaskItem(raw_text="Réviser", duration_minutes=60)],
        free_slots=slots,
        existing_events=events + dyn,
    )
    assert "Cours particulier avec Louanne" in prompt
    assert "[Récurrent]" in prompt


# ---------------------------------------------------------------------------
# 2. TaskItem.description, importance, échéance & « Faire maintenant »
# ---------------------------------------------------------------------------


def test_task_description_delay_and_multisession_heuristics_and_prompt() -> None:
    cfg = AppConfig(transport=TransportConfig(enabled=False))
    shaving_event = CalendarEvent(
        id="ev-rasage",
        title="Rasage jambes",
        start=_dt(2026, 12, 7, 19, 0),
        end=_dt(2026, 12, 7, 19, 30),
        source=EventSource.GOOGLE_PERSONAL,
    )

    task_epil = TaskItem(
        raw_text="Séance lumière pulsée",
        description="Doit être fait 2-3 jours après rasage",
        importance="high",
        due_date="2026-12-11",
        duration_minutes=45,
    )
    task_split = TaskItem(
        raw_text="Rédiger mémoire",
        description="Peut se découper en 2 sessions",
        importance="normal",
        duration_minutes=120,
    )

    gem = GeminiSchedulerService(api_key="test")
    prompt = gem.build_prompt(
        now=_dt(2026, 12, 7, 9, 0),
        tasks=[task_epil, task_split],
        free_slots=[],
        existing_events=[shaving_event],
    )
    assert "Doit être fait 2-3 jours après rasage" in prompt
    assert "importance : haute" in prompt
    assert "échéance au plus tard le 2026-12-11" in prompt

    # Mode local déterministe : respecte le délai >= 2 jours après le 7 déc (donc >= 9 déc) et découpe en 2 sessions
    res = generate_schedule_proposal(
        tasks=[task_epil, task_split],
        events=[shaving_event],
        config=cfg,
        now=_dt(2026, 12, 7, 9, 0),
        horizon_days=6,
        force_local=True,
    )
    epil_props = [p for p in res.proposed_events if "lumière pulsée" in p.title.lower()]
    split_props = [p for p in res.proposed_events if "mémoire" in p.title.lower()]
    assert len(epil_props) == 1
    assert epil_props[0].start.date() >= _dt(2026, 12, 9, 0, 0).date()
    assert len(split_props) == 2
    assert {p.start.date() for p in split_props} and len({p.start.date() for p in split_props}) == 2


def test_overview_schedule_task_now_inserts_into_current_gap_and_updates_calendar(tmp_path: Path) -> None:
    data_dir = tmp_path / "appdata"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []
    fake_google.create_event.return_value = {"id": "gcal-now-1"}

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        config_manager=cfg_mgr,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )

    todo_payload = [
        {
            "id": "todo-1",
            "raw_text": "Relire notes de cours",
            "description": "Avant le prochain TD",
            "importance": "high",
            "due_date": (datetime.now(PARIS) + timedelta(days=2)).date().isoformat(),
            "duration_minutes": 30,
        }
    ]
    save_resp = bridge.save_todo_tasks(todo_payload)
    assert save_resp["ok"] is True
    assert len(cfg_mgr.load(force_reload=True).todo_tasks) == 1

    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert "upcoming_14d_events" in init_resp["data"]["agenda"]
    assert len(init_resp["data"]["agenda"]["todo_tasks"]) == 1

    now_resp = bridge.schedule_task_now(todo_payload[0])
    assert now_resp["ok"] is True
    assert now_resp["data"]["pushed_to_google"] is True
    assert now_resp["data"]["scheduled_event"]["title"] == "Relire notes de cours"
    fake_google.create_event.assert_called_once()
    assert cfg_mgr.load(force_reload=True).todo_tasks[0].completed is True


# ---------------------------------------------------------------------------
# 3. Proposition proactive RDV esthéticienne & réservation assistée Playwright
# ---------------------------------------------------------------------------


def test_proactive_beautician_proposal_and_playwright_assist_booking(tmp_path: Path) -> None:
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        user_identity=UserIdentity(
            first_name="Chloé",
            last_name="Test",
            phone="0612345678",
            email="chloe@example.fr",
        ),
    )
    req = AppointmentRequest(
        id="appt-esthe",
        title="RDV Esthéticienne",
        provider_name="Institut Valenciennes",
        service_label="Épilation",
        booking_url="https://www.planity.com/institut-test",
        duration_minutes=45,
        target_window_days=7,
        no_courses_same_day=True,
        min_gap_before_next_event_minutes=60,
        is_recurring=True,
    )
    # Lundi 7 déc 2026 et Mardi 8 déc ont des cours ; Mercredi 9 déc 2026 est sans cours
    events = [
        CalendarEvent(
            title="CM LOGIQUE",
            start=_dt(2026, 12, 7, 9, 0),
            end=_dt(2026, 12, 7, 12, 0),
            source=EventSource.ICS_TIMETABLE,
        ),
        CalendarEvent(
            title="TD STATS",
            start=_dt(2026, 12, 8, 10, 0),
            end=_dt(2026, 12, 8, 12, 0),
            source=EventSource.ICS_TIMETABLE,
        ),
    ]

    proactive = detect_proactive_appointment_proposals(
        [req],
        events=events,
        config=cfg,
        now=_dt(2026, 12, 7, 8, 0),
    )
    assert len(proactive) == 1
    assert "Créneau idéal trouvé" in proactive[0]["headline"]
    chosen_slot = ExternalAppointmentSlot.model_validate(proactive[0]["slot"])
    assert chosen_slot.start.date() == _dt(2026, 12, 9, 0, 0).date()

    cm, ctx, page = _mock_persistent_playwright(page_text="Confirmation finale - Code SMS")
    auto = BookingAutomationService(data_dir=tmp_path, playwright_factory=lambda: cm)
    res = auto.assist_booking(req, chosen_slot, user_identity=cfg.user_identity, headless=True)
    assert res.status == "paused_verification"
    assert res.screenshot_path is not None
    page.goto.assert_called_once()
    ctx.close.assert_called_once()


# ---------------------------------------------------------------------------
# 4. Courses récurrentes Picnic / E.Leclerc Drive & automatisation du panier
# ---------------------------------------------------------------------------


def test_recurring_drive_reminder_and_playwright_cart_fill(tmp_path: Path) -> None:
    data_dir = tmp_path / "appdata"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    cm, ctx, page = _mock_persistent_playwright(page_text="Mon panier Picnic", has_search=True)
    drive_svc = DriveAutomationService(data_dir=data_dir, playwright_factory=lambda: cm)

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        config_manager=cfg_mgr,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
        drive_automation=drive_svc,
    )

    rec_items = [
        RecurringGroceryItem(name="Lait demi-écrémé", quantity="6 L", store="Picnic", frequency="weekly").model_dump(mode="json"),
        RecurringGroceryItem(name="Pain de mie", quantity="1 paquet", store="Picnic", frequency="weekly").model_dump(mode="json"),
    ]
    save_rec = bridge.save_recurring_groceries(rec_items)
    assert save_rec["ok"] is True
    assert save_rec["data"]["drive_reminder"]["ready"] is True
    assert "Picnic" in save_rec["data"]["drive_reminder"]["message"]

    cfg_reloaded = cfg_mgr.load(force_reload=True)
    reminder = prepare_recurring_cart_reminder(cfg_reloaded)
    assert reminder["count"] == 2

    merged_items = collect_drive_cart_items(
        cfg_reloaded,
        provider="Picnic",
        extra_items=["Yaourts vanille"],
    )
    assert [it["name"] for it in merged_items] == ["Lait demi-écrémé", "Pain de mie", "Yaourts vanille"]

    launch_resp = bridge.launch_drive_cart_automation(
        provider="Picnic",
        extra_items=["Yaourts vanille"],
        include_weekly_groceries=False,
        headless=True,
    )
    assert launch_resp["ok"] is True
    fill_res = launch_resp["data"]["result"]
    assert fill_res["status"] == "ready_for_checkout"
    assert fill_res["provider"] == "Picnic"
    assert len(fill_res["added_items"]) == 3
    assert "browser_profile" in fill_res["profile_dir"]
    ctx.close.assert_called_once()
