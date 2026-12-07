"""Tests du menu global « + Ajouter » (8 entrées + touche N), de l'annulation réversible d'un cours et des règles récurrentes autonomes."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.models import CalendarEvent, DynamicRecurringRule, EventSource
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def test_single_course_cancel_exposes_dismissed_item_and_restores_louanne_locally(tmp_path: Path) -> None:
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    louanne = DynamicRecurringRule(
        id="louanne-mon",
        title="Cours Complétude avec Louanne",
        enabled=True,
        days_of_week=[0],  # Lundi
        duration_minutes=60,
        anchor_mode="after_last_course",
        offset_minutes=30,
        fallback_start_time="17:30",
    )
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": "", "dynamic_rules": [louanne]})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )

    # Trouver le lundi de la semaine courante du bridge
    now_paris = datetime.now(PARIS)
    monday_date = (now_paris - timedelta(days=now_paris.weekday())).date()
    c_morning = CalendarEvent(
        id="ics-mon-1",
        title="CM Maths",
        start=datetime(monday_date.year, monday_date.month, monday_date.day, 8, 30, tzinfo=PARIS),
        end=datetime(monday_date.year, monday_date.month, monday_date.day, 10, 30, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
    )
    c_afternoon = CalendarEvent(
        id="ics-mon-2",
        title="TD Optique",
        start=datetime(monday_date.year, monday_date.month, monday_date.day, 14, 0, tzinfo=PARIS),
        end=datetime(monday_date.year, monday_date.month, monday_date.day, 16, 0, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
    )
    bridge._events = [c_morning, c_afternoon]

    # 1. En pur local (sans Google Calendar), Louanne est calculée à 16:30 (après TD Optique 16:00 + 30m)
    agenda_initial = bridge._build_agenda_payload(now=datetime(monday_date.year, monday_date.month, monday_date.day, 8, 0, tzinfo=PARIS))
    mon_day = agenda_initial["days"][0]
    louanne_item = next(it for it in mon_day["items"] if "louanne" in it["title"].lower())
    assert "16:30" in louanne_item["time_label"]
    optique_item = next(it for it in mon_day["items"] if "optique" in it["title"].lower())
    dismiss_key = optique_item["dismiss_key"]
    assert dismiss_key

    # 2. Annuler TD Optique -> apparaît dans dismissed_items ET Louanne remonte à 11:00 (10:30 + 30m)
    dis_resp = bridge.dismiss_ics_event(dismiss_key)
    assert dis_resp["ok"] is True
    mon_after_cancel = dis_resp["data"]["agenda"]["days"][0]
    assert all("optique" not in it["title"].lower() for it in mon_after_cancel["items"])
    assert any("optique" in d["title"].lower() and d["is_dismissed"] is True for d in mon_after_cancel["dismissed_items"])
    louanne_shifted = next(it for it in mon_after_cancel["items"] if "louanne" in it["title"].lower())
    assert "11:00" in louanne_shifted["time_label"]

    # 3. Rétablir uniquement ce cours (Undo / bouton Rétablir) -> TD Optique revient et Louanne repasse à 16:30
    rest_resp = bridge.restore_single_dismissed_ics_event(dismiss_key)
    assert rest_resp["ok"] is True
    mon_restored = rest_resp["data"]["agenda"]["days"][0]
    assert any("optique" in it["title"].lower() for it in mon_restored["items"])
    assert mon_restored["dismissed_items"] == []
    louanne_restored = next(it for it in mon_restored["items"] if "louanne" in it["title"].lower())
    assert "16:30" in louanne_restored["time_label"]


def test_global_quick_add_has_eight_entries_and_unified_cancel_vocabulary() -> None:
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    js = (web_dir / "app.js").read_text(encoding="utf-8")

    # Bouton + Ajouter visible en .btn-primary + 8 entrées dans #global-quick-menu
    assert "+ Ajouter" in html
    for action in ("task", "idea", "impromptu", "event", "dismiss-course", "appointment", "grocery", "recurring"):
        assert f'data-quick-action="{action}"' in html

    # Toggle Semaine « Afficher les cours annulés » + vocabulaire unifié « Annuler ce cours »
    assert 'id="toggle-show-dismissed-courses"' in html
    assert "Afficher les cours annulés" in html
    assert "Annuler ce cours" in js
    assert "restore_single_dismissed_ics_event" in js
