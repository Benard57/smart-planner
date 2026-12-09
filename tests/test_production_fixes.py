"""Tests unitaires couvrant les 7 retours utilisateurs de production :

1. Icône Windows barre des tâches (`SetCurrentProcessExplicitAppUserModelID` + `WM_SETICON`).
2. Respect exact de la durée réelle des événements Google Calendar (`Valrob` 13:30–17:00 = 210 min).
3. Règle domicile (`requires_home`) interdite entre deux cours sur le campus + marge obligatoire 20 min avant cours.
4. Plafond horaire strict à `21:30` et tâches bruyantes/bricolage limitées à `09:00–20:00`.
5. Équilibrage Samedi / Dimanche (`max ~55%` par journée quand les deux jours sont libres).
6. Masquage/annulation persistante d'un cours ENT (`.ics`) qui libère le créneau et décale la règle dynamique du lundi (Louanne).
7. Accès rapide visible pour les cours/tâches permanents (« Cours Complétude avec Louanne »).
"""

from __future__ import annotations

import json
from datetime import datetime, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.core.scheduler import (
    build_constraint_blocks,
    compute_free_slots,
    compute_ics_dismissal_key,
    generate_schedule_proposal,
    is_home_required_task,
    is_noisy_task,
    validate_and_repair_proposal,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintsConfig,
    DynamicRecurringRule,
    EventSource,
    FreeSlot,
    ProposedEvent,
    ScheduleProposal,
    TaskItem,
    TransportConfig,
)
from src.services.gemini_service import GeminiResponseError, GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=PARIS)


def test_windows_app_user_model_id_and_window_icon(tmp_path: Path) -> None:
    """Appelle SetCurrentProcessExplicitAppUserModelID('smartplanner.desktop.app') et applique WM_SETICON."""
    from src.main import APP_USER_MODEL_ID, set_windows_app_user_model_id
    from src.ui.app import _apply_windows_window_icon

    mock_shell32 = MagicMock()
    mock_ctypes = SimpleNamespace(windll=SimpleNamespace(shell32=mock_shell32))
    with patch("src.main.sys.platform", "win32"), patch.dict("sys.modules", {"ctypes": mock_ctypes}):
        applied = set_windows_app_user_model_id()

    assert applied is True
    assert APP_USER_MODEL_ID == "smartplanner.desktop.app"
    mock_shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with("smartplanner.desktop.app")

    # Vérifier WM_SETICON (ICON_SMALL=0 & ICON_BIG=1) via mock user32
    fake_ico = tmp_path / "smartplanner.ico"
    fake_ico.write_bytes(b"\x00\x00\x01\x00")
    mock_user32 = MagicMock()
    mock_user32.FindWindowW.return_value = 12345
    mock_user32.LoadImageW.return_value = 99999
    mock_ctypes_ui = SimpleNamespace(windll=SimpleNamespace(user32=mock_user32))
    with patch("src.ui.app.sys.platform", "win32"), patch("src.ui.app.ctypes", mock_ctypes_ui):
        ok = _apply_windows_window_icon(fake_ico)

    assert ok is True
    send_calls = mock_user32.SendMessageW.call_args_list
    assert len(send_calls) == 2
    # WM_SETICON = 0x0080, ICON_SMALL = 0, ICON_BIG = 1
    assert send_calls[0].args == (12345, 0x0080, 0, 99999)
    assert send_calls[1].args == (12345, 0x0080, 1, 99999)


def test_google_calendar_event_preserves_exact_210_min_duration_and_blocks_free_slots() -> None:
    """Un événement Google Calendar 13:30–17:00 (ex. Valrob) conserve exactement 210 min et bloque tout l'intervalle."""
    svc = GoogleCalendarService(timezone="Europe/Paris")
    raw_items = [
        {
            "id": "evt-valrob-1",
            "summary": "Valrob",
            "start": {"dateTime": "2026-12-09T13:30:00+01:00", "timeZone": "Europe/Paris"},
            "end": {"dateTime": "2026-12-09T17:00:00+01:00", "timeZone": "Europe/Paris"},
        },
        {
            "id": "evt-valrob-naive",
            "summary": "Valrob Naif",
            "start": {"dateTime": "2026-12-10T13:30:00", "timeZone": "Europe/Paris"},
            "end": {"dateTime": "2026-12-10T17:00:00", "timeZone": "Europe/Paris"},
        },
    ]

    fake_service = MagicMock()
    fake_service.events.return_value.list.return_value.execute.return_value = {"items": raw_items}
    parsed = svc._fetch_single_calendar_events(
        fake_service,
        calendar_id="primary",
        calendar_name="Principal",
        source=EventSource.GOOGLE_PERSONAL,
        start_local=_dt(2026, 12, 9, 0, 0),
        end_local=_dt(2026, 12, 11, 0, 0),
    )
    assert len(parsed) == 2
    ev1, ev2 = parsed[0], parsed[1]

    assert ev1.start == _dt(2026, 12, 9, 13, 30)
    assert ev1.end == _dt(2026, 12, 9, 17, 0)
    assert ev1.duration_minutes == 210

    assert ev2.start == _dt(2026, 12, 10, 13, 30)
    assert ev2.end == _dt(2026, 12, 10, 17, 0)
    assert ev2.duration_minutes == 210

    # Aucun FreeSlot ne doit chevaucher 13:30–17:00 le 9 décembre
    slots = compute_free_slots(
        events=[ev1],
        constraint_blocks=[],
        window_start=_dt(2026, 12, 9, 8, 0),
        window_end=_dt(2026, 12, 9, 21, 0),
        tz=PARIS,
        round_start=False,
    )
    for slot in slots:
        assert slot.end <= _dt(2026, 12, 9, 13, 30) or slot.start >= _dt(2026, 12, 9, 17, 0)


def test_home_required_tasks_forbidden_between_campus_classes() -> None:
    """Les tâches nécessitant d'être à domicile ne sont jamais placées dans un trou entre deux cours sur le campus."""
    assert is_home_required_task("Faire mes comptes sur PC") is True
    assert is_home_required_task("Scier des lattes en bois") is True
    assert is_home_required_task("Lire un chapitre en amphi") is False
    assert is_home_required_task("Lire mes notes", task=TaskItem(title="Lire mes notes", requires_home=True)) is True

    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="balanced",
    )
    # Lundi 7 déc : deux cours sur le campus (08:30–10:30 et 13:30–15:30), donc trou 10:30–13:30 sur place !
    courses = [
        CalendarEvent(
            id="c1",
            title="CM Mathématiques",
            start=_dt(2026, 12, 7, 8, 30),
            end=_dt(2026, 12, 7, 10, 30),
            source=EventSource.ICS_TIMETABLE,
            campus="Mont Houy",
        ),
        CalendarEvent(
            id="c2",
            title="TD Physique",
            start=_dt(2026, 12, 7, 13, 30),
            end=_dt(2026, 12, 7, 15, 30),
            source=EventSource.ICS_TIMETABLE,
            campus="Mont Houy",
        ),
    ]
    tasks = [
        TaskItem(title="Faire mes comptes bancaires sur PC", duration_minutes=60),
        TaskItem(title="Scier les lattes du sommier", duration_minutes=45),
        TaskItem(title="Mettre à jour mes dossiers", duration_minutes=45, requires_home=True),
    ]
    res = generate_schedule_proposal(
        tasks=tasks,
        events=courses,
        config=cfg,
        force_local=True,
        now=_dt(2026, 12, 7, 8, 30),
        horizon_days=3,
    )
    assert len(res.proposed_events) == 3
    for ev in res.proposed_events:
        if ev.start.date() == _dt(2026, 12, 7, 0, 0).date():
            # Strictement interdit dans l'intervalle [08:30, 15:30] entre le 1er et le dernier cours
            assert ev.end <= _dt(2026, 12, 7, 8, 30) or ev.start >= _dt(2026, 12, 7, 15, 30)


def test_pre_course_20_min_margin_enforced_in_local_and_guardrails() -> None:
    """Une tâche ne peut jamais se terminer moins de 20 min avant le début du cours suivant."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0, lunch_start="12:00", lunch_end="12:45"),
    )
    course = CalendarEvent(
        id="c-14h",
        title="TP Électronique",
        start=_dt(2026, 12, 8, 14, 0),
        end=_dt(2026, 12, 8, 16, 0),
        source=EventSource.ICS_TIMETABLE,
        campus="Mont Houy",
    )

    # 1. En mode local : tâche 45 min avec créneau libre 12:45–14:00 -> doit finir <= 13:40 (jamais 13:50)
    res = generate_schedule_proposal(
        tasks=[TaskItem(title="Relire fiche de TP", duration_minutes=45)],
        events=[course],
        config=cfg,
        force_local=True,
        now=_dt(2026, 12, 8, 12, 45),
        horizon_days=2,
    )
    assert len(res.proposed_events) == 1
    ev = res.proposed_events[0]
    if ev.start.date() == _dt(2026, 12, 8, 0, 0).date() and ev.end <= _dt(2026, 12, 8, 14, 0):
        assert ev.end <= _dt(2026, 12, 8, 13, 40)

    # 2. En mode guardrail sur une proposition Gemini qui colle à 10 min du cours (13:05–13:50) -> recalée !
    free_slots = [
        FreeSlot(slot_id="S1", start=_dt(2026, 12, 8, 12, 45), end=_dt(2026, 12, 8, 14, 0)),
        FreeSlot(slot_id="S2", start=_dt(2026, 12, 8, 16, 0), end=_dt(2026, 12, 8, 19, 0)),
    ]
    proposal = ScheduleProposal(
        proposed_events=[
            ProposedEvent(
                title="Relire fiche de TP",
                start_iso="2026-12-08T13:05:00+01:00",
                end_iso="2026-12-08T13:50:00+01:00",
                slot_id="S1",
                original_task="Relire fiche de TP",
                rationale="Avant le TP.",
            )
        ],
        assistant_summary="Planifié.",
    )
    validated, _unsched, _notes = validate_and_repair_proposal(
        proposal=proposal,
        free_slots=free_slots,
        tz=PARIS,
        tasks=[TaskItem(title="Relire fiche de TP", duration_minutes=45)],
        existing_events=[course],
    )
    assert len(validated) == 1
    assert validated[0].end <= _dt(2026, 12, 8, 13, 40) or validated[0].start >= _dt(2026, 12, 8, 16, 0)


def test_strict_2130_cap_and_noisy_tasks_0900_to_2000() -> None:
    """Aucune tâche régulière après 21h30, et tâches bruyantes/bricolage strictement entre 09h00 et 20h00."""
    assert is_noisy_task("Scier des lattes pour le lit") is True
    assert is_noisy_task("Passer l'aspirateur") is True
    assert is_noisy_task("Réviser les maths") is False

    free_slots = [
        FreeSlot(slot_id="S1", start=_dt(2026, 12, 9, 7, 30), end=_dt(2026, 12, 9, 12, 0)),
        FreeSlot(slot_id="S2", start=_dt(2026, 12, 9, 14, 0), end=_dt(2026, 12, 9, 23, 30)),
    ]
    proposal = ScheduleProposal(
        proposed_events=[
            ProposedEvent(
                title="Réviser algèbre",
                start_iso="2026-12-09T22:00:00+01:00",
                end_iso="2026-12-09T23:30:00+01:00",
                slot_id="S2",
                original_task="Réviser algèbre",
                rationale="En fin de soirée.",
            ),
            ProposedEvent(
                title="Scier des lattes en bois",
                start_iso="2026-12-09T20:15:00+01:00",
                end_iso="2026-12-09T21:00:00+01:00",
                slot_id="S2",
                original_task="Scier des lattes en bois",
                rationale="En soirée.",
            ),
            ProposedEvent(
                title="Passer l'aspirateur",
                start_iso="2026-12-09T07:45:00+01:00",
                end_iso="2026-12-09T08:15:00+01:00",
                slot_id="S1",
                original_task="Passer l'aspirateur",
                rationale="Tôt le matin.",
            ),
        ],
        assistant_summary="Planifié.",
    )
    validated, unsched, _notes = validate_and_repair_proposal(
        proposal=proposal,
        free_slots=free_slots,
        tz=PARIS,
    )
    assert len(unsched) == 0
    by_title = {ev.title: ev for ev in validated}

    assert by_title["Réviser algèbre"].end.time() <= time(21, 30)
    assert by_title["Scier des lattes en bois"].start.time() >= time(9, 0)
    assert by_title["Scier des lattes en bois"].end.time() <= time(20, 0)
    assert by_title["Passer l'aspirateur"].start.time() >= time(9, 0)
    assert by_title["Passer l'aspirateur"].end.time() <= time(20, 0)


def test_weekend_saturday_sunday_balanced_max_55_percent() -> None:
    """Quand samedi et dimanche sont libres, les tâches sont équilibrées sans tout tasser sur dimanche."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="balanced",
    )
    tasks = [
        TaskItem(title="Rattraper cours d'analyse", duration_minutes=60),
        TaskItem(title="Réviser TD chimie", duration_minutes=60),
        TaskItem(title="Scier des lattes et ranger le garage", duration_minutes=60),
        TaskItem(title="Préparer TP d'optique", duration_minutes=60),
    ]
    res = generate_schedule_proposal(
        tasks=tasks,
        events=[],
        config=cfg,
        force_local=True,
        now=_dt(2026, 12, 5, 9, 0),  # Samedi 5 déc
        horizon_days=7,
    )
    sat_min = sum(ev.duration_minutes for ev in res.proposed_events if ev.start.date() == _dt(2026, 12, 5, 0).date())
    sun_min = sum(ev.duration_minutes for ev in res.proposed_events if ev.start.date() == _dt(2026, 12, 6, 0).date())

    assert sat_min + sun_min == 240
    # Samedi et Dimanche reçoivent chacun <= 150 min (~55% du plafond 270 min) et aucun jour n'est vide !
    assert sat_min >= 60
    assert sun_min >= 60
    assert sat_min <= 150
    assert sun_min <= 150


def test_dismiss_ics_course_frees_slot_and_shifts_monday_louanne_rule(tmp_path: Path) -> None:
    """Masquer un cours ENT (.ics) le retire durablement, libère le créneau et décale Louanne le lundi."""
    cfg_mgr = ConfigManager(data_dir=tmp_path)
    louanne_rule = DynamicRecurringRule(
        id="rule-louanne",
        title="Cours Complétude avec Louanne",
        enabled=True,
        days_of_week=[0],  # Lundi
        duration_minutes=60,
        anchor_mode="after_last_course",
        offset_minutes=30,
        fallback_start_time="17:30",
    )
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        dynamic_rules=[louanne_rule],
    )
    cfg_mgr.save(cfg)

    ics_content = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//UPHF//Test//FR\n"
        "BEGIN:VEVENT\n"
        "UID:uphf-mon-math-1\n"
        "SUMMARY:CM Mathématiques\n"
        "LOCATION:Mont Houy - Amphi A\n"
        "DTSTART:20261207T073000Z\n"
        "DTEND:20261207T093000Z\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:uphf-mon-phys-2\n"
        "SUMMARY:TD Physique\n"
        "LOCATION:Mont Houy - Salle 102\n"
        "DTSTART:20261207T130000Z\n"
        "DTEND:20261207T150000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    ics_svc = ICSService(data_dir=tmp_path, timezone="Europe/Paris")
    ics_svc.cache_path.parent.mkdir(parents=True, exist_ok=True)
    ics_svc.cache_path.write_text(ics_content, encoding="utf-8")

    google_svc = MagicMock(spec=GoogleCalendarService)
    google_svc.is_authenticated.return_value = False

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        ics_service=ics_svc,
        google_service=google_svc,
    )

    fixed_now = _dt(2026, 12, 7, 7, 30)  # Lundi 7 déc 07:30
    with (
        patch("src.ui.bridge.datetime") as mock_dt_bridge,
        patch("src.core.scheduler.datetime") as mock_dt_sched,
    ):
        for m in (mock_dt_bridge, mock_dt_sched):
            m.now.return_value = fixed_now
            m.fromisoformat.side_effect = datetime.fromisoformat
            m.combine.side_effect = datetime.combine

        agenda_before = bridge._sync_events_internal(now=fixed_now, week_offset=0)
        monday_items_before = agenda_before["days"][0]["items"]
        phys_item = next(it for it in monday_items_before if "Physique" in it["title"])
        assert phys_item["can_dismiss"] is True
        assert phys_item["dismiss_key"]

        # Avant masquage : dernier cours = Physique 16:00 -> Louanne à 16:30
        louanne_before = next(it for it in monday_items_before if "Louanne" in it["title"])
        assert louanne_before["time_label"] == "16:30 - 17:30"

        # Masquer le cours de TD Physique (14:00–16:00)
        res_dismiss = bridge.dismiss_ics_event(phys_item["dismiss_key"])
        assert res_dismiss["ok"] is True
        assert res_dismiss["data"]["dismissed_count"] == 1

        # Persistance vérifiée dans config.json
        reloaded_cfg = cfg_mgr.load()
        assert phys_item["dismiss_key"] in reloaded_cfg.dismissed_ics_events

        # Après masquage : TD Physique a disparu ET Louanne s'est décalé à 11:00 (10:30 + 30 min) !
        monday_items_after = res_dismiss["data"]["agenda"]["days"][0]["items"]
        assert all("Physique" not in it["title"] for it in monday_items_after)
        louanne_after = next(it for it in monday_items_after if "Louanne" in it["title"])
        assert louanne_after["time_label"] == "11:00 - 12:00"

        # Le créneau 14:00–16:00 est libre pour la planification IA
        plan = generate_schedule_proposal(
            tasks=[TaskItem(title="Réviser optique", duration_minutes=60)],
            events=bridge._events,
            config=reloaded_cfg,
            force_local=True,
            now=_dt(2026, 12, 7, 13, 30),
            horizon_days=2,
        )
        assert any(
            ev.start >= _dt(2026, 12, 7, 13, 30) and ev.end <= _dt(2026, 12, 7, 16, 0)
            for ev in plan.proposed_events
        )

        # Restaurer les cours masqués -> TD Physique revient et Louanne repasse à 16:30
        res_restore = bridge.restore_dismissed_ics_events()
        assert res_restore["ok"] is True
        assert res_restore["data"]["restored_count"] == 1
        assert cfg_mgr.load().dismissed_ics_events == []
        monday_items_restored = res_restore["data"]["agenda"]["days"][0]["items"]
        assert any("Physique" in it["title"] for it in monday_items_restored)
        louanne_restored = next(it for it in monday_items_restored if "Louanne" in it["title"])
        assert louanne_restored["time_label"] == "16:30 - 17:30"


def test_ui_permanent_rules_and_dismiss_controls_present() -> None:
    """Vérifie la présence des contrôles UI visibles pour Louanne, le masquage de cours et `À domicile`."""
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))

    assert 'id="btn-planning-permanent-rules"' in html
    assert 'id="btn-settings-quick-louanne"' in html
    assert 'id="btn-restore-dismissed-ics"' in html
    assert 'id="task-requires-home"' in html
    assert "Cours Complétude avec Louanne" in html
    assert "dismiss_ics_event" in js
    assert "restore_dismissed_ics_events" in js
