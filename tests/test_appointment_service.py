"""Tests unitaires : Recherche et réservation intelligente de RDV externes (`appointment_service.py`)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.models import (
    AppConfig,
    AppointmentRequest,
    CalendarEvent,
    ConstraintsConfig,
    CourseType,
    EventSource,
    ExternalAppointmentSlot,
    TransportConfig,
    UserIdentity,
)
from src.services.appointment_service import AppointmentService, parse_pasted_slots
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def test_parse_pasted_slots_supports_iso_french_dates_and_json() -> None:
    ref = _dt(2026, 12, 4, 9, 0)
    raw = """
    2026-12-08 14:30
    09/12/2026 14h30
    Mercredi 9 déc. 16:00
    """
    slots = parse_pasted_slots(raw, duration_minutes=45, tz=PARIS, reference_dt=ref)
    assert len(slots) == 3
    assert slots[0].start == _dt(2026, 12, 8, 14, 30)
    assert slots[0].end == _dt(2026, 12, 8, 15, 15)
    assert slots[1].start == _dt(2026, 12, 9, 14, 30)
    assert slots[2].start == _dt(2026, 12, 9, 16, 0)


def test_match_best_slots_enforces_no_courses_same_day_and_min_gap_and_time_range() -> None:
    """Vérifie le filtrage strict selon :
    - `no_courses_same_day=True` (écarte tout jour contenant un cours),
    - `min_gap_before_next_event_minutes=60` (écarte tout créneau avec < 60 min libres ensuite),
    - `preferred_time_range=("09:30", "18:30")`.
    """
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )
    now = _dt(2026, 12, 4, 9, 0)

    # Mardi 8 déc : journée de cours (09:00-11:00)
    # Mercredi 9 déc : journée SANS cours, avec un RDV perso à 17:15
    events = [
        CalendarEvent(
            id="course-tue",
            title="TD MATHÉMATIQUES",
            start=_dt(2026, 12, 8, 9, 0),
            end=_dt(2026, 12, 8, 11, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TD,
        ),
        CalendarEvent(
            id="perso-wed",
            title="Dîner famille",
            start=_dt(2026, 12, 9, 17, 15),
            end=_dt(2026, 12, 9, 19, 0),
            source=EventSource.GOOGLE_PERSONAL,
        ),
    ]

    req = AppointmentRequest(
        id="epil-1",
        title="RDV Épilation",
        provider_name="Institut Valenciennes",
        booking_url="https://www.planity.com/institut-valenciennes",
        duration_minutes=45,
        target_window_days=14,
        no_courses_same_day=True,
        min_gap_before_next_event_minutes=60,
        preferred_time_range=("09:30", "18:30"),
    )

    candidate_slots = [
        # 1. Mardi 8 déc 14:30 -> REJETÉ (jour avec cours !)
        ExternalAppointmentSlot(start=_dt(2026, 12, 8, 14, 30), end=_dt(2026, 12, 8, 15, 15)),
        # 2. Mercredi 9 déc 08:30 -> REJETÉ (hors plage 09:30–18:30)
        ExternalAppointmentSlot(start=_dt(2026, 12, 9, 8, 30), end=_dt(2026, 12, 9, 9, 15)),
        # 3. Mercredi 9 déc 16:00-16:45 -> REJETÉ (seulement 30 min avant le RDV de 17:15 < 60 min !)
        ExternalAppointmentSlot(start=_dt(2026, 12, 9, 16, 0), end=_dt(2026, 12, 9, 16, 45)),
        # 4. Mercredi 9 déc 14:30-15:15 -> OPTIMAL (jour sans cours + 2h libres avant 17:15 !)
        ExternalAppointmentSlot(start=_dt(2026, 12, 9, 14, 30), end=_dt(2026, 12, 9, 15, 15)),
    ]

    service = AppointmentService(timezone="Europe/Paris")
    matches = service.match_best_slots(req, candidate_slots, events=events, config=cfg, now=now)

    assert len(matches) == 1
    best = matches[0]
    assert best.slot.start == _dt(2026, 12, 9, 14, 30)
    assert best.is_course_free_day is True
    assert best.free_after_minutes == 120
    assert "Créneau optimal trouvé pour RDV Épilation" in best.headline
    assert "Mercredi 9 déc." in best.headline
    assert "14h30" in best.headline
    assert "journée sans cours" in best.headline
    assert "2h libres ensuite" in best.headline


def test_book_slot_playwright_success_and_sms_pause_and_bridge_google_calendar_confirmation(
    tmp_path: Path,
) -> None:
    """Vérifie :
    1) Réservation Playwright mockée réussie + ajout immédiat Google Calendar via `confirm_and_book_appointment`.
    2) Pause automatique avec capture si le site demande un code SMS ou paiement bancaire.
    3) Repli propre si Playwright n'est pas disponible.
    """
    req = AppointmentRequest(
        id="epil-1",
        title="RDV Épilation",
        provider_name="Institut Valenciennes",
        service_label="Épilation jambes complètes",
        booking_url="https://www.planity.com/institut-valenciennes",
        duration_minutes=45,
        user_identity=UserIdentity(
            first_name="Alice",
            last_name="Martin",
            phone="0612345678",
            email="alice@exemple.fr",
        ),
    )
    slot = ExternalAppointmentSlot(
        slot_id="slot-wed-1430",
        start=_dt(2026, 12, 9, 14, 30),
        end=_dt(2026, 12, 9, 15, 15),
        provider_name="Institut Valenciennes",
        booking_url=req.booking_url,
    )

    def _make_fake_playwright(body_text: str):
        fake_page = MagicMock()
        fake_page.inner_text.return_value = body_text
        fake_page.locator.return_value.first.count.return_value = 1
        fake_page.get_by_role.return_value.first.count.return_value = 1

        def _fake_screenshot(path: str):
            Path(path).write_bytes(b"PNG-MOCK")

        fake_page.screenshot.side_effect = _fake_screenshot

        fake_browser = MagicMock()
        fake_browser.new_page.return_value = fake_page

        fake_pw = MagicMock()
        fake_pw.chromium.launch.return_value = fake_browser

        ctx = MagicMock()
        ctx.__enter__.return_value = fake_pw
        ctx.__exit__.return_value = None
        return ctx

    # 1. Pause + capture si vérification SMS requise
    sms_service = AppointmentService(
        data_dir=tmp_path / "sms_cache",
        playwright_factory=lambda: _make_fake_playwright("Veuillez saisir votre code SMS de vérification"),
    )
    sms_res = sms_service.book_slot(req, slot)
    assert sms_res.status == "paused_verification"
    assert sms_res.screenshot_path is not None
    assert Path(sms_res.screenshot_path).is_file()

    # 2. Repli propre si Playwright indisponible
    fallback_service = AppointmentService(
        data_dir=tmp_path / "fallback",
        playwright_factory=lambda: None,
    )
    fb_res = fallback_service.book_slot(req, slot)
    assert fb_res.status == "fallback_manual"

    # 3. Flux complet Bridge : save_appointment_requests -> search -> confirm_and_book_appointment -> Google Calendar
    data_dir = tmp_path / "bridge_appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []
    fake_google.create_event.return_value = {"id": "gcal-appt-99"}

    ok_service = AppointmentService(
        data_dir=data_dir,
        playwright_factory=lambda: _make_fake_playwright("Merci ! Votre rendez-vous est confirmé."),
    )
    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
        appointment_service=ok_service,
    )

    save_resp = bridge.save_appointment_requests([req.model_dump(mode="json")])
    assert save_resp["ok"] is True

    # Créneau dans 2 jours à 14h30 (toujours futur dans la fenêtre de 14j)
    future_day = (datetime.now(PARIS) + timedelta(days=2)).date()
    pasted = f"{future_day.isoformat()} 14:30"
    search_resp = bridge.search_appointment_slots(req.id, pasted_slots_text=pasted)
    assert search_resp["ok"] is True
    assert search_resp["data"]["best_match"] is not None

    best_slot = search_resp["data"]["best_match"]["slot"]
    book_resp = bridge.confirm_and_book_appointment(req.id, best_slot)
    assert book_resp["ok"] is True
    assert book_resp["data"]["booking"]["status"] == "booked"
    assert book_resp["data"]["calendar_event_id"] == "gcal-appt-99"
    fake_google.create_event.assert_called_once()

    reloaded = cfg_manager.load(force_reload=True)
    assert reloaded.appointment_requests[0].status == "booked"
