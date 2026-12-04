"""Tests unitaires : tâches avancées (durée, découpage multi-jours, charge/contraintes) et tracker de routines."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.core.scheduler import (
    build_constraint_blocks,
    build_routine_events,
    generate_schedule_proposal,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintsConfig,
    CourseType,
    EventSource,
    RoutineHabit,
    TaskItem,
    TransportConfig,
)
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def test_task_3h_splits_into_three_1h_sessions_across_multiple_days() -> None:
    """Une tâche de 3h (`duration_minutes=180`, `max_session_minutes=60`) est découpée
    automatiquement en 3 sessions de 1h réparties sur 3 jours différents."""
    task = TaskItem(
        title="Travailler devoirs",
        duration_minutes=180,
        max_session_minutes=60,
        cognitive_load="medium",
    )
    assert task.split_session_durations() == [60, 60, 60]

    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )
    now = _dt(2026, 12, 4, 9, 0)

    # Même si Gemini renvoie un seul bloc géant de 3h (14:00-17:00), le guardrail le découpe en 3 x 1h
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Travailler devoirs",
                        "description": "Session de travail.",
                        "start_iso": _dt(2026, 12, 4, 14, 0).isoformat(),
                        "end_iso": _dt(2026, 12, 4, 17, 0).isoformat(),
                        "slot_id": "S1",
                        "original_task": "Travailler devoirs",
                        "rationale": "Bloc continu.",
                        "category": "etudes",
                    }
                ],
                "unscheduled_tasks": [],
                "assistant_summary": "Devoirs planifiés.",
            },
            ensure_ascii=False,
        )
    )
    gemini = GeminiSchedulerService(api_key="AIza-test", client=fake_client)

    # Vérifier aussi que le prompt mentionne bien le découpage 3 sessions de 60 min
    prompt = gemini.build_prompt(now=now, tasks=[task], free_slots=[])
    assert "180 min" in prompt
    assert "3 sessions" in prompt
    assert "max 60 min/bloc" in prompt

    result = generate_schedule_proposal(
        tasks=[task],
        events=[],
        config=cfg,
        gemini_service=gemini,
        now=now,
        horizon_days=5,
    )

    assert len(result.proposed_events) == 3
    assert [ev.duration_minutes for ev in result.proposed_events] == [60, 60, 60]
    # Les 3 sessions de 1h doivent être étalées sur 3 jours distincts
    distinct_days = {ev.start.date() for ev in result.proposed_events}
    assert len(distinct_days) == 3
    assert "(1/3)" in result.proposed_events[0].title
    assert "(2/3)" in result.proposed_events[1].title
    assert "(3/3)" in result.proposed_events[2].title


def test_heavy_task_avoid_after_courses_and_free_days_only_and_buffer() -> None:
    """Vérifie :
    1) Une tâche 'heavy' avec `avoid_after_courses=True` n'est JAMAIS placée après une journée de cours.
    2) Une tâche avec `buffer_before_next_event_min=30` laisse strictement >= 30 min avant l'événement suivant.
    """
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )
    now = _dt(2026, 12, 4, 8, 0)

    # Vendredi 4 déc : cours de 08:30 à 16:00 ; Samedi 5 déc : jour sans cours avec RDV perso à 15:00
    events = [
        CalendarEvent(
            id="course-fri",
            title="CM ALGORITHMIQUE",
            start=_dt(2026, 12, 4, 8, 30),
            end=_dt(2026, 12, 4, 16, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.CM,
        ),
        CalendarEvent(
            id="rdv-sat",
            title="Rendez-vous dentiste",
            start=_dt(2026, 12, 5, 15, 0),
            end=_dt(2026, 12, 5, 16, 0),
            source=EventSource.GOOGLE_PERSONAL,
        ),
    ]

    heavy_task = TaskItem(
        title="Réviser examen maths",
        duration_minutes=90,
        cognitive_load="heavy",
        avoid_after_courses=True,
    )
    buffered_task = TaskItem(
        title="Relire notes",
        duration_minutes=60,
        cognitive_load="light",
        free_days_only=True,
        buffer_before_next_event_min=30,
    )

    # Gemini tente (à tort) de placer la tâche lourde vendredi 17:00 (après les cours)
    # et la tâche avec marge 30 min samedi 13:45-14:45 (seulement 15 min avant le dentiste à 15:00)
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Réviser examen maths",
                        "description": "Révision intense.",
                        "start_iso": _dt(2026, 12, 4, 17, 0).isoformat(),
                        "end_iso": _dt(2026, 12, 4, 18, 30).isoformat(),
                        "slot_id": "S1",
                        "original_task": "Réviser examen maths",
                        "rationale": "Fin de journée.",
                        "category": "etudes",
                    },
                    {
                        "title": "Relire notes",
                        "description": "Relecture rapide.",
                        "start_iso": _dt(2026, 12, 5, 13, 45).isoformat(),
                        "end_iso": _dt(2026, 12, 5, 14, 45).isoformat(),
                        "slot_id": "S2",
                        "original_task": "Relire notes",
                        "rationale": "Avant dentiste.",
                        "category": "etudes",
                    },
                ],
                "unscheduled_tasks": [],
                "assistant_summary": "Propositions générées.",
            },
            ensure_ascii=False,
        )
    )
    gemini = GeminiSchedulerService(api_key="AIza-test", client=fake_client)

    result = generate_schedule_proposal(
        tasks=[heavy_task, buffered_task],
        events=events,
        config=cfg,
        gemini_service=gemini,
        now=now,
        horizon_days=3,
    )

    assert len(result.proposed_events) == 2
    by_title = {ev.title: ev for ev in result.proposed_events}

    # La tâche lourde a été déplacée hors du vendredi après-cours -> sur samedi ou dimanche sans cours !
    heavy_ev = by_title["Réviser examen maths"]
    assert heavy_ev.start.date() != date(2026, 12, 4)

    # La tâche avec marge 30 min est sur un jour sans cours et termine au moins 30 min avant tout événement suivant
    buf_ev = by_title["Relire notes"]
    assert buf_ev.start.date() != date(2026, 12, 4)
    if buf_ev.start.date() == date(2026, 12, 5) and buf_ev.end <= _dt(2026, 12, 5, 15, 0):
        assert (_dt(2026, 12, 5, 15, 0) - buf_ev.end) >= timedelta(minutes=30)

    # Cas limite : si le seul jour de l'horizon est un jour de cours (aucun créneau avant cours),
    # la tâche lourde `avoid_after_courses=True` est basculée en non planifiée plutôt que placée après les cours
    strict_res = generate_schedule_proposal(
        tasks=[heavy_task],
        events=[events[0]],
        config=cfg,
        gemini_service=GeminiSchedulerService(
            api_key="AIza-test",
            client=MagicMock(
                interactions=MagicMock(
                    create=MagicMock(
                        return_value=SimpleNamespace(
                            output_text=json.dumps(
                                {
                                    "proposed_events": [
                                        {
                                            "title": "Réviser examen maths",
                                            "description": "",
                                            "start_iso": _dt(2026, 12, 4, 17, 0).isoformat(),
                                            "end_iso": _dt(2026, 12, 4, 18, 30).isoformat(),
                                            "slot_id": "S1",
                                            "original_task": "Réviser examen maths",
                                            "rationale": "",
                                            "category": "etudes",
                                        }
                                    ],
                                    "unscheduled_tasks": [],
                                    "assistant_summary": "",
                                }
                            )
                        )
                    )
                )
            ),
        ),
        now=_dt(2026, 12, 4, 8, 30),
        horizon_days=1,
    )
    assert strict_res.proposed_events == []
    assert len(strict_res.unscheduled_tasks) == 1
    assert "après les cours" in strict_res.unscheduled_tasks[0].reason


def test_daily_routine_tracker_streak_auto_schedule_and_bridge_toggle(tmp_path: Path) -> None:
    """Vérifie la validation quotidienne d'une routine, le calcul de streak, l'auto-planification
    de micro-créneaux et les endpoints bridge `save_routines` / `toggle_routine_completion`."""
    # 1. Calcul du streak sur un modèle RoutineHabit (Lun-Ven : le week-end ne casse pas la série)
    habit = RoutineHabit(
        id="planche-1",
        title="5 min de planche",
        duration_minutes=5,
        target_days=[0, 1, 2, 3, 4],  # Lun-Ven
        completions={
            "2026-12-03": True,  # Jeudi
            "2026-12-04": True,  # Vendredi
            "2026-12-07": True,  # Lundi suivant
        },
        auto_schedule=True,
        preferred_time="08:30",
    )
    assert habit.compute_streak(date(2026, 12, 7)) == 3
    # Mardi 8 déc pas encore coché -> la série reste à 3 tant que la journée n'est pas passée
    assert habit.compute_streak(date(2026, 12, 8)) == 3
    # Mercredi 9 déc sans mardi coché -> série retombe à 0
    assert habit.compute_streak(date(2026, 12, 9)) == 0

    # 2. Auto-planification de micro-créneaux dans `build_routine_events`
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        routines=[habit],
    )
    w_start = _dt(2026, 12, 4, 0, 0)
    w_end = _dt(2026, 12, 8, 0, 0)  # Ven 4, Sam 5, Dim 6, Lun 7
    constraints = build_constraint_blocks([], w_start, w_end, cfg)
    routine_events = build_routine_events([], constraints, w_start, w_end, cfg)
    # Uniquement vendredi 4 et lundi 7 (target_days = Lun-Ven)
    assert [ev.start.date() for ev in routine_events] == [date(2026, 12, 4), date(2026, 12, 7)]
    assert all(ev.duration_minutes == 5 for ev in routine_events)
    assert all(ev.source == EventSource.ROUTINE for ev in routine_events)

    # 3. Persistance & endpoints Bridge (`save_routines` + `toggle_routine_completion`)
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []
    fake_gemini = MagicMock(spec=GeminiSchedulerService)

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=fake_gemini,
    )

    save_resp = bridge.save_routines(
        [
            {
                "id": "planche-1",
                "title": "5 min de planche",
                "duration_minutes": 5,
                "target_days": [0, 1, 2, 3, 4, 5, 6],
                "completions": {},
                "auto_schedule": True,
                "preferred_time": "08:30",
            }
        ]
    )
    assert save_resp["ok"] is True
    assert len(save_resp["data"]["routines"]) == 1
    # Le micro-créneau auto-planifié apparaît dans l'agenda avec category="routine"
    assert any(
        item["category"] == "routine" and "planche" in item["title"].lower()
        for day in save_resp["data"]["agenda"]["days"]
        for item in day["items"]
    )

    today_iso = datetime.now(PARIS).date().isoformat()
    yesterday_iso = (datetime.now(PARIS).date() - timedelta(days=1)).isoformat()

    t1 = bridge.toggle_routine_completion("planche-1", yesterday_iso, True)
    assert t1["ok"] is True
    assert t1["data"]["streak"] == 1

    t2 = bridge.toggle_routine_completion("planche-1", today_iso, True)
    assert t2["ok"] is True
    assert t2["data"]["completed"] is True
    assert t2["data"]["streak"] == 2

    # Décocher aujourd'hui ramène le streak à 1 (hier reste validé) et persiste sur disque
    t3 = bridge.toggle_routine_completion("planche-1", today_iso)
    assert t3["ok"] is True
    assert t3["data"]["completed"] is False
    assert t3["data"]["streak"] == 1

    reloaded = cfg_manager.load(force_reload=True)
    assert len(reloaded.routines) == 1
    assert reloaded.routines[0].completions == {yesterday_iso: True}


def test_auto_duration_heuristics_dishwasher_planned_on_15_min_in_local_mode() -> None:
    """En mode Auto (`duration_minutes=None`), « vider le lave vaisselle » est planifié sur 15 min (et non 60)."""
    from src.core.scheduler import _estimate_auto_duration
    from src.services.gemini_service import GeminiResponseError

    # Heuristiques par mots-clés (y compris fautes d'orthographe courantes)
    assert _estimate_auto_duration("vider le lave vaisselle") == 15
    assert _estimate_auto_duration("vider le lave vaiselle") == 15
    assert _estimate_auto_duration("lave-vaiselle") == 15
    assert _estimate_auto_duration("Sortir la poubelle") == 15
    assert _estimate_auto_duration("Sortir la poubele") == 15
    assert _estimate_auto_duration("Passer l'aspirateur") == 30
    assert _estimate_auto_duration("Passer l'aspriateur") == 30
    assert _estimate_auto_duration("Faire les courses") == 45
    assert _estimate_auto_duration("Réviser Canaux de Propagation") == 60
    assert _estimate_auto_duration("Truc sans mot-clé") == 60
    # Une durée écrite dans le titre reste prioritaire
    assert _estimate_auto_duration("Vaisselle 30 min") == 30

    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )
    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED")

    task = TaskItem(title="vider le lave vaisselle")
    assert task.duration_minutes is None

    result = generate_schedule_proposal(
        tasks=[task],
        events=[],
        config=cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 4, 14, 0),
        horizon_days=2,
    )

    assert len(result.proposed_events) == 1
    ev = result.proposed_events[0]
    assert int((ev.end - ev.start).total_seconds() // 60) == 15
    assert "local" in result.assistant_summary.lower()


def test_manual_duration_override_45m_is_strictly_honored_and_prompt_distinguishes_auto_vs_manual() -> None:
    """En mode manuel (`duration_minutes=45`), la durée choisie est strictement respectée, et le prompt Gemini
    distingue explicitement mode Auto (estimation réaliste) et durée manuelle imposée."""
    from src.models import FreeSlot
    from src.services.gemini_service import GeminiResponseError

    # 1. Vérifier que le prompt Gemini porte bien les consignes Auto vs Manuel
    svc = GeminiSchedulerService(api_key="AIza-test", client=MagicMock())
    prompt = svc.build_prompt(
        now=_dt(2026, 12, 4, 14, 0),
        tasks=[
            TaskItem(title="vider le lave vaisselle"),  # mode Auto
            TaskItem(title="vider le lave vaisselle", duration_minutes=45),  # override manuel 45 min
        ],
        free_slots=[
            FreeSlot(
                slot_id="S1",
                start=_dt(2026, 12, 4, 14, 0),
                end=_dt(2026, 12, 4, 18, 0),
                day_label="Vendredi 04/12",
            )
        ],
    )
    assert "durée Auto" in prompt
    assert "10 à 15 min" in prompt
    assert "durée explicite 45 min (respect strict)" in prompt

    # 2. Vérifier en repli local qu'un override manuel de 45 min sur « vider le lave vaisselle » reste bien à 45 min
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )
    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED")

    manual_task = TaskItem(title="vider le lave vaisselle", duration_minutes=45)
    result = generate_schedule_proposal(
        tasks=[manual_task],
        events=[],
        config=cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 4, 14, 0),
        horizon_days=2,
    )
    assert len(result.proposed_events) == 1
    ev = result.proposed_events[0]
    assert int((ev.end - ev.start).total_seconds() // 60) == 45
