"""Tests du parseur déterministe français, des événements à heure fixe, des deadlines strictes et du diagnostic fallback."""

from __future__ import annotations

from datetime import datetime, time
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.core.fr_parser import classify_gemini_fallback_reason, parse_french_datetime
from src.core.scheduler import generate_schedule_proposal
from src.models import AppConfig, CalendarEvent, EventSource, TaskInput
from src.services.gemini_service import GeminiResponseError, GeminiSchedulerService

PARIS = ZoneInfo("Europe/Paris")
REF_MONDAY = datetime(2026, 12, 7, 9, 0, tzinfo=PARIS)  # Lundi 7 décembre 2026


def test_parse_five_canonical_french_phrases() -> None:
    # 1. "rencontre eleve l'afev jeudi à 18h45" -> événement jeudi 18:45–19:45
    p1 = parse_french_datetime("rencontre eleve l'afev jeudi à 18h45", now=REF_MONDAY)
    assert p1.is_fixed_event is True
    assert p1.start == datetime(2026, 12, 10, 18, 45, tzinfo=PARIS)
    assert p1.end == datetime(2026, 12, 10, 19, 45, tzinfo=PARIS)
    assert p1.duration_minutes == 60

    # 2. "tir à l'arc jeudi 17h-18h30" -> événement jeudi 17:00–18:30
    p2 = parse_french_datetime("tir à l'arc jeudi 17h-18h30", now=REF_MONDAY)
    assert p2.is_fixed_event is True
    assert p2.start == datetime(2026, 12, 10, 17, 0, tzinfo=PARIS)
    assert p2.end == datetime(2026, 12, 10, 18, 30, tzinfo=PARIS)
    assert p2.duration_minutes == 90

    # 3. "valrob 13h30-17h" -> événement à 13:30–17:00 (210 min)
    p3 = parse_french_datetime("valrob 13h30-17h", now=REF_MONDAY)
    assert p3.is_fixed_event is True
    assert p3.start is not None and p3.end is not None
    assert p3.start.time() == time(13, 30)
    assert p3.end.time() == time(17, 0)
    assert p3.duration_minutes == 210

    # 4. "finir le cr de tp avant jeudi" -> tâche avec deadline mercredi 21:30
    p4 = parse_french_datetime("finir le cr de tp avant jeudi", now=REF_MONDAY)
    assert p4.is_fixed_event is False
    assert p4.deadline == datetime(2026, 12, 9, 21, 30, tzinfo=PARIS)
    assert p4.deadline_date_iso == "2026-12-09"

    # 5. "soirée repas de Noel vendredi" -> événement vendredi soir (20:00–23:00)
    p5 = parse_french_datetime("soirée repas de Noel vendredi", now=REF_MONDAY)
    assert p5.is_fixed_event is True
    assert p5.start == datetime(2026, 12, 11, 20, 0, tzinfo=PARIS)
    assert p5.end == datetime(2026, 12, 11, 23, 0, tzinfo=PARIS)
    assert p5.is_evening_party is True


def test_scheduler_routes_fixed_events_directly_without_calling_gemini() -> None:
    cfg = AppConfig()
    gemini_mock = MagicMock(spec=GeminiSchedulerService)

    result = generate_schedule_proposal(
        tasks=[
            TaskInput(raw_text="rencontre eleve l'afev jeudi à 18h45"),
            TaskInput(raw_text="tir à l'arc jeudi 17h-18h30"),
            TaskInput(raw_text="valrob 13h30-17h"),
            TaskInput(raw_text="soirée repas de Noel vendredi"),
        ],
        events=[],
        config=cfg,
        gemini_service=gemini_mock,
        now=REF_MONDAY,
    )

    # Aucun appel Gemini nécessaire : 100 % des entrées sont des événements fixes / soirées
    gemini_mock.propose_schedule.assert_not_called()
    assert len(result.proposed_events) == 4

    by_orig = {p.original_task: p for p in result.proposed_events}
    afev = by_orig["rencontre eleve l'afev jeudi à 18h45"]
    assert afev.start == datetime(2026, 12, 10, 18, 45, tzinfo=PARIS)
    assert afev.end == datetime(2026, 12, 10, 19, 45, tzinfo=PARIS)

    tir = by_orig["tir à l'arc jeudi 17h-18h30"]
    assert tir.start == datetime(2026, 12, 10, 17, 0, tzinfo=PARIS)
    assert tir.end == datetime(2026, 12, 10, 18, 30, tzinfo=PARIS)

    valrob = by_orig["valrob 13h30-17h"]
    assert valrob.start.time() == time(13, 30)
    assert valrob.end.time() == time(17, 0)
    assert int((valrob.end - valrob.start).total_seconds() // 60) == 210

    noel = by_orig["soirée repas de Noel vendredi"]
    assert noel.start.weekday() == 4  # Vendredi
    assert noel.start.hour >= 19


def test_strict_deadline_never_schedules_after_thursday_and_reports_fallback_reason() -> None:
    cfg = AppConfig()

    # Bloquer complètement lundi, mardi et mercredi (aucun créneau libre avant jeudi)
    blocked_events = [
        CalendarEvent(
            title=f"Stage continu {d}",
            start=datetime(2026, 12, d, 8, 0, tzinfo=PARIS),
            end=datetime(2026, 12, d, 21, 30, tzinfo=PARIS),
            source=EventSource.GOOGLE_PERSONAL,
        )
        for d in (7, 8, 9)
    ]

    # Simuler un échec Gemini 429 pour vérifier aussi la remontée du diagnostic fallback
    gemini_mock = MagicMock(spec=GeminiSchedulerService)
    gemini_mock.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED quota exceeded")

    res_blocked = generate_schedule_proposal(
        tasks=[TaskInput(raw_text="finir le cr de tp avant jeudi")],
        events=blocked_events,
        config=cfg,
        gemini_service=gemini_mock,
        now=REF_MONDAY,
    )
    assert res_blocked.fallback_used is True
    assert res_blocked.fallback_reason == "Quota dépassé (429)"
    # Ne doit JAMAIS être placé jeudi ou après !
    assert res_blocked.proposed_events == []
    assert len(res_blocked.unscheduled_tasks) == 1

    # Avec des créneaux libres lundi-mercredi, doit être placé STRICTEMENT avant mercredi 21:30
    res_open = generate_schedule_proposal(
        tasks=[TaskInput(raw_text="finir le cr de tp avant jeudi")],
        events=[],
        config=cfg,
        gemini_service=None,
        force_local=True,
        now=REF_MONDAY,
    )
    assert len(res_open.proposed_events) == 1
    assert res_open.proposed_events[0].end <= datetime(2026, 12, 9, 21, 30, tzinfo=PARIS)


def test_classify_gemini_fallback_reason_messages() -> None:
    assert classify_gemini_fallback_reason("MissingApiKeyError: clé API absente") == "Clé API manquante ou invalide"
    assert classify_gemini_fallback_reason("429 RESOURCE_EXHAUSTED") == "Quota dépassé (429)"
    assert classify_gemini_fallback_reason("404 model not found") == "Modèle introuvable"
    assert classify_gemini_fallback_reason("ConnectionError: timed out") == "Erreur réseau"
