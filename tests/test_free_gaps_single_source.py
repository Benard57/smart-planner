"""Tests unitaires du Point 1 : source de vérité unique `compute_free_gaps`."""

from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.core.scheduler import (
    compute_free_gaps,
    compute_free_gaps_for_day,
    compute_ics_dismissal_key,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintsConfig,
    EventSource,
    TransportConfig,
    ValidatedProposedEvent,
)
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=PARIS)


def test_compute_free_gaps_subtracts_courses_commute_margin_meals_sleep_evening_cap_and_proposals() -> None:
    """Vérifie toutes les soustractions de la source unique + exclusion des trous < 20 min."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(
            sleep_start="23:30",
            sleep_end="07:30",
            lunch_start="12:00",
            lunch_end="13:00",
            dinner_start="19:30",
            dinner_end="20:30",
            commute_minutes=30,
        ),
        course_start_grace_minutes=0,
    )
    day = date(2026, 12, 10)  # Jeudi
    course = CalendarEvent(
        id="c-thu-1",
        title="CM Automatique",
        start=_dt(2026, 12, 10, 10, 0),
        end=_dt(2026, 12, 10, 12, 0),
        source=EventSource.ICS_TIMETABLE,
        campus="Mont Houy",
    )
    # Événement confirmé 14:00–15:00 + proposition IA 15:15–16:00 (trou 15:00–15:15 = 15 min < 20 min -> ignoré)
    confirmed = CalendarEvent(
        id="ev-conf-1",
        title="Réunion projet",
        start=_dt(2026, 12, 10, 14, 0),
        end=_dt(2026, 12, 10, 15, 0),
        source=EventSource.GOOGLE_PERSONAL,
    )
    proposal = ValidatedProposedEvent(
        id="prop-1",
        title="Réviser optique",
        start=_dt(2026, 12, 10, 15, 15),
        end=_dt(2026, 12, 10, 16, 0),
        slot_id="S1",
        original_task="Réviser optique",
        rationale="Proposition IA.",
    )

    gaps = compute_free_gaps_for_day(
        day,
        events=[course, confirmed],
        config=cfg,
        proposals=[proposal],
        round_start=False,
    )
    pairs = [(g.start.strftime("%H:%M"), g.end.strftime("%H:%M")) for g in gaps]

    # Matin : sommeil fin 07:30, trajet aller 09:30–10:00 + marge 20 min (09:10–09:30) -> libre 07:30–09:10
    assert ("07:30", "09:10") in pairs
    # Midi : cours 10:00–12:00, trajet retour 12:00–12:30, déjeuner adaptatif 12:30–13:15 -> libre 13:15–14:00 (45 min)
    assert ("13:15", "14:00") in pairs
    # Trou 15:00–15:15 = 15 min (< 20 min) doit être ignoré !
    assert all(g.duration_minutes >= 20 for g in gaps)
    # La proposition IA 15:15–16:00 est soustraite -> prochain trou à partir de 16:00 jusqu'au dîner 19:30
    assert ("16:00", "19:30") in pairs
    # Soir : dîner 19:30–20:30, plafond 21:30 (jamais jusqu'à 23:30) -> libre 20:30–21:30
    assert ("20:30", "21:30") in pairs
    assert all(g.end.time() <= time(21, 30) for g in gaps)


def test_dismissed_course_frees_its_gap_in_compute_free_gaps() -> None:
    """Un cours annulé libère immédiatement son créneau et ses trajets dans compute_free_gaps."""
    day = date(2026, 12, 11)
    course = CalendarEvent(
        id="c-fri-1",
        title="TD Chimie",
        start=_dt(2026, 12, 11, 14, 0),
        end=_dt(2026, 12, 11, 16, 0),
        source=EventSource.ICS_TIMETABLE,
        campus="Mont Houy",
    )
    base_cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )

    gaps_before = compute_free_gaps_for_day(day, events=[course], config=base_cfg, round_start=False)
    assert all(g.end <= _dt(2026, 12, 11, 14, 0) or g.start >= _dt(2026, 12, 11, 16, 0) for g in gaps_before)

    dismiss_key = compute_ics_dismissal_key(course, tz=PARIS)
    cfg_dismissed = base_cfg.model_copy(update={"dismissed_ics_events": [dismiss_key]})
    gaps_after = compute_free_gaps_for_day(day, events=[course], config=cfg_dismissed, round_start=False)
    # Après annulation, la plage 14:00–16:00 est entièrement incluse dans un trou libre
    assert any(g.start <= _dt(2026, 12, 11, 14, 0) and g.end >= _dt(2026, 12, 11, 16, 0) for g in gaps_after)


def test_bridge_agenda_and_direct_placement_share_single_free_gaps_source(tmp_path: Path) -> None:
    """Une proposition IA non validée disparaît des free_slots du bridge et empêche un placement qui chevauche."""
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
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

    gen_resp = bridge.generate_proposal_local([{"raw_text": "Réviser mécanique 60 min"}])
    assert gen_resp["ok"] is True
    prop = gen_resp["data"]["proposed_events"][0]
    prop_start = datetime.fromisoformat(prop["start_iso"])
    prop_end = datetime.fromisoformat(prop["end_iso"])

    # Aucun trou de l'agenda (ni Semaine ni upcoming_free_slots) ne doit chevaucher la proposition IA
    agenda = gen_resp["data"]["agenda"]
    all_day_slots = [s for d in agenda["days"] for s in d.get("free_slots", [])]
    for slot in [*all_day_slots, *agenda["upcoming_free_slots"]]:
        s_dt = datetime.fromisoformat(slot["start_iso"])
        e_dt = datetime.fromisoformat(slot["end_iso"])
        assert e_dt <= prop_start or s_dt >= prop_end
        assert slot["duration_minutes"] >= 20
        assert e_dt.time() <= time(21, 30)

    # Tenter un placement direct sur le créneau déjà pris par la proposition échoue proprement
    bad_assign = bridge.assign_task_to_free_slot(
        {"raw_text": "Autre tâche", "duration_minutes": 30},
        prop["start_iso"],
        prop["end_iso"],
    )
    assert bad_assign["ok"] is False


def test_week_free_gaps_labels_include_time_range_and_empty_days_show_free_day(tmp_path: Path) -> None:
    """Point 2 : chaque trou porte sa plage 'HH:MM – HH:MM · X libres' et les jours sans événement affichent leur journée libre."""
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(
        update={
            "gemini_api_key": "",
            "transport": TransportConfig(enabled=False),
            "constraints": ConstraintsConfig(
                sleep_start="23:30",
                sleep_end="07:30",
                lunch_start="12:00",
                lunch_end="13:00",
                dinner_start="19:30",
                dinner_end="20:30",
                commute_minutes=0,
            ),
        }
    )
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

    # Lundi 7 déc 2026 07:30 : 2 événements encadrant un trou 13:00–13:45 (45 min) ; Mardi 8 déc : aucun événement
    mon_now = _dt(2026, 12, 7, 7, 30)
    ev1 = CalendarEvent(
        id="ev-mon-1",
        title="Atelier matin",
        start=_dt(2026, 12, 7, 10, 0),
        end=_dt(2026, 12, 7, 12, 0),
        source=EventSource.GOOGLE_PERSONAL,
    )
    ev2 = CalendarEvent(
        id="ev-mon-2",
        title="Réunion aprèm",
        start=_dt(2026, 12, 7, 13, 45),
        end=_dt(2026, 12, 7, 15, 0),
        source=EventSource.GOOGLE_PERSONAL,
    )
    bridge._events = [ev1, ev2]
    bridge._raw_events = [ev1, ev2]

    agenda = bridge._build_agenda_payload(now=mon_now, week_offset=0)
    mon_day = agenda["days"][0]
    tue_day = agenda["days"][1]

    # Lundi : trou 13:00 – 13:45 · 45 min libres présent et trié chronologiquement entre ev1 et ev2
    mon_labels = [fs["label"] for fs in mon_day["free_slots"]]
    assert "13:00 – 13:45 · 45 min libres" in mon_labels
    for fs in mon_day["free_slots"]:
        assert "–" in fs["label"]
        assert "libres" in fs["label"]

    # Mardi (sans événement) : affiche normalement ses plages libres de la journée (matin, aprèm, soir <= 21:30)
    tue_labels = [fs["label"] for fs in tue_day["free_slots"]]
    assert tue_labels == [
        "07:30 – 12:00 · 4h30 libres",
        "13:00 – 19:30 · 6h30 libres",
        "20:30 – 21:30 · 1h libres",
    ]

    # Vérifier le style pointillé cliquable dans styles.css et le formateur dans app.js
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    css = (web_dir / "styles.css").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))
    assert "border: 1px dashed var(--border-strong);" in css
    assert "function formatFreeGapLabel(" in js
