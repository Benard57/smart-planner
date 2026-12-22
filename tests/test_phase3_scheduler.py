"""Tests unitaires de la Phase 3 : moteur hybride `src/core/scheduler.py`."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.core.scheduler import (
    SmartScheduler,
    build_constraint_blocks,
    build_dynamic_rule_events,
    compute_free_slots,
    extract_party_context_notes,
    format_french_week_label,
    generate_schedule_proposal,
    get_calendar_week_bounds,
    merge_events,
    round_up_15_minutes,
    validate_and_repair_proposal,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintKind,
    ConstraintsConfig,
    CourseType,
    DynamicAnchorMode,
    DynamicRecurringRule,
    EventSource,
    FreeSlot,
    PartyBufferConfig,
    ProposedEvent,
    ScheduleProposal,
    TransportConfig,
    UnscheduledTask,
)
from src.services.gemini_service import GeminiSchedulerService
from src.services.ics_service import ICSFetchResult

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=PARIS)


# ---------------------------------------------------------------------------
# 1. Arrondi aux 15 minutes supérieures & Fusion / Déduplication
# ---------------------------------------------------------------------------


def test_round_up_15_minutes() -> None:
    assert round_up_15_minutes(_dt(2026, 12, 4, 10, 0, 0)) == _dt(2026, 12, 4, 10, 0, 0)
    assert round_up_15_minutes(_dt(2026, 12, 4, 10, 0, 1)) == _dt(2026, 12, 4, 10, 15, 0)
    assert round_up_15_minutes(_dt(2026, 12, 4, 10, 7, 0)) == _dt(2026, 12, 4, 10, 15, 0)
    assert round_up_15_minutes(_dt(2026, 12, 4, 10, 15, 0)) == _dt(2026, 12, 4, 10, 15, 0)
    assert round_up_15_minutes(_dt(2026, 12, 4, 10, 46, 30)) == _dt(2026, 12, 4, 11, 0, 0)
    assert round_up_15_minutes(_dt(2026, 12, 4, 23, 50, 0)) == _dt(2026, 12, 5, 0, 0, 0)


def test_calendar_week_bounds_monday_to_sunday_and_offsets() -> None:
    # Vendredi 4 décembre 2026 -> Semaine courante : Lundi 30 nov. 2026 au Dimanche 6 déc. 2026
    friday = _dt(2026, 12, 4, 14, 30)
    w0_start, w0_end = get_calendar_week_bounds(friday, week_offset=0, tz=PARIS)
    assert w0_start == _dt(2026, 11, 30, 0, 0)
    assert w0_end == _dt(2026, 12, 7, 0, 0)
    assert w0_start.weekday() == 0  # Lundi
    assert format_french_week_label(w0_start.date()) == "Semaine du 30 nov. au 6 déc. 2026"

    # Semaine précédente (-1) : Lundi 23 nov. -> Lundi 30 nov.
    wm1_start, wm1_end = get_calendar_week_bounds(friday, week_offset=-1, tz=PARIS)
    assert wm1_start == _dt(2026, 11, 23, 0, 0)
    assert wm1_end == _dt(2026, 11, 30, 0, 0)
    assert format_french_week_label(wm1_start.date()) == "Semaine du 23 au 29 nov. 2026"

    # Semaine suivante (+1) : Lundi 7 déc. -> Lundi 14 déc.
    wp1_start, wp1_end = get_calendar_week_bounds(friday, week_offset=1, tz=PARIS)
    assert wp1_start == _dt(2026, 12, 7, 0, 0)
    assert wp1_end == _dt(2026, 12, 14, 0, 0)
    assert format_french_week_label(wp1_start.date()) == "Semaine du 7 au 13 déc. 2026"


def test_merge_events_deduplicates_ics_and_google_timetable_and_preserves_holidays() -> None:
    ics_course = CalendarEvent(
        id="ics-cm-1",
        title="SYNTHESE LOGIQUE",
        start=_dt(2026, 12, 4, 8, 30),
        end=_dt(2026, 12, 4, 10, 30),
        source=EventSource.ICS_TIMETABLE,
        campus="Claudin Le Jeune 2",
        location="CLAUDIN LE JEUNE 2 - AMPHI",
        course_type=CourseType.CM,
    )
    google_dup_course = CalendarEvent(
        id="gcal-edt-1",
        title="CM : Synthèse Logique",
        start=_dt(2026, 12, 4, 8, 30),
        end=_dt(2026, 12, 4, 10, 30),
        source=EventSource.GOOGLE_TIMETABLE,
    )
    holiday = CalendarEvent(
        id="ics-hol-1",
        title="Pause pédagogique",
        start=_dt(2026, 12, 6, 8, 0),
        end=_dt(2026, 12, 6, 19, 0),
        source=EventSource.ICS_TIMETABLE,
        is_holiday=True,
    )
    personal = CalendarEvent(
        id="gcal-perso-1",
        title="Rendez-vous dentiste",
        start=_dt(2026, 12, 4, 17, 0),
        end=_dt(2026, 12, 4, 18, 0),
        source=EventSource.GOOGLE_PERSONAL,
    )

    merged = merge_events([ics_course, holiday], [google_dup_course, personal], tz=PARIS)

    # Le doublon Google EDT du cours .ics a été éliminé en conservant l'entrée riche (.ics)
    assert len(merged) == 3
    course = next(e for e in merged if e.is_course)
    assert course.id == "ics-cm-1"
    assert course.campus == "Claudin Le Jeune 2"
    assert course.course_type == CourseType.CM

    # La pause pédagogique reste bien is_holiday=True et is_course=False
    hol = next(e for e in merged if e.is_holiday)
    assert hol.is_course is False


# ---------------------------------------------------------------------------
# 2. Trajets domicile <-> campus & Pause pédagogique sans trajet
# ---------------------------------------------------------------------------


def test_commute_only_before_first_and_after_last_course_with_t1_or_fallback() -> None:
    cfg = AppConfig(
        course_start_grace_minutes=0,
        constraints=ConstraintsConfig(commute_minutes=25),
        transport=TransportConfig(enabled=False),
    )
    courses = [
        CalendarEvent(
            title="ALGORITHMIQUE",
            start=_dt(2026, 12, 4, 8, 30),
            end=_dt(2026, 12, 4, 10, 30),
            source=EventSource.ICS_TIMETABLE,
            campus="Claudin Le Jeune 1",
            location="CLJ1-TP6",
            course_type=CourseType.TP,
        ),
        CalendarEvent(
            title="MATHS",
            start=_dt(2026, 12, 4, 10, 45),
            end=_dt(2026, 12, 4, 12, 0),
            source=EventSource.ICS_TIMETABLE,
            campus="Abel de Pujol 1",
            course_type=CourseType.TD,
        ),
        CalendarEvent(
            title="ANGLAIS",
            start=_dt(2026, 12, 4, 14, 0),
            end=_dt(2026, 12, 4, 16, 0),
            source=EventSource.ICS_TIMETABLE,
            campus="Carpeaux",
            location="CARPEAUX - SALLE 201",
            course_type=CourseType.TD,
        ),
    ]

    blocks = build_constraint_blocks(
        events=courses,
        window_start=_dt(2026, 12, 4, 0, 0),
        window_end=_dt(2026, 12, 5, 0, 0),
        config=cfg,
    )
    commutes = [b for b in blocks if b.constraint_kind == ConstraintKind.COMMUTE]
    assert len(commutes) == 2

    aller, retour = commutes[0], commutes[1]
    assert aller.title == "Trajet aller"
    assert aller.start == _dt(2026, 12, 4, 8, 5)  # 08:30 - 25 min
    assert aller.end == _dt(2026, 12, 4, 8, 30)

    assert retour.title == "Trajet retour"
    assert retour.start == _dt(2026, 12, 4, 16, 0)
    assert retour.end == _dt(2026, 12, 4, 16, 25)  # 16:00 + 25 min


def test_holiday_day_has_no_commute_and_remains_free_for_revisions() -> None:
    cfg = AppConfig()
    holiday = CalendarEvent(
        title="Pause pédagogique",
        start=_dt(2026, 12, 6, 8, 0),
        end=_dt(2026, 12, 6, 19, 0),
        source=EventSource.ICS_TIMETABLE,
        is_holiday=True,
    )

    w_start = _dt(2026, 12, 6, 0, 0)
    w_end = _dt(2026, 12, 7, 0, 0)
    blocks = build_constraint_blocks([holiday], w_start, w_end, cfg)

    commutes = [b for b in blocks if b.constraint_kind == ConstraintKind.COMMUTE]
    assert commutes == []

    free_slots = compute_free_slots([holiday], blocks, w_start, w_end, tz=PARIS, round_start=False)
    # Matin (07:30-12:00), après-midi (13:30-19:30), soirée (20:30-23:30) tous disponibles !
    assert [(s.start.strftime("%H:%M"), s.end.strftime("%H:%M")) for s in free_slots] == [
        ("07:30", "12:00"),
        ("13:30", "19:30"),
        ("20:30", "23:30"),
    ]


# ---------------------------------------------------------------------------
# 3. Tampon « Lendemain de soirée » (horaire 00h30-06h00 & mots-clés)
# ---------------------------------------------------------------------------


def test_party_buffer_late_night_event_blocks_morning_until_11h() -> None:
    cfg = AppConfig()
    # Événement sans mot-clé festif mais finissant à 02h00 (entre 00h30 et 06h00)
    late_event = CalendarEvent(
        title="Concert au Phénix",
        start=_dt(2026, 12, 4, 21, 0),
        end=_dt(2026, 12, 5, 2, 0),
        source=EventSource.GOOGLE_PERSONAL,
    )

    w_start = _dt(2026, 12, 5, 0, 0)
    w_end = _dt(2026, 12, 6, 0, 0)
    blocks = build_constraint_blocks([late_event], w_start, w_end, cfg)
    notes = extract_party_context_notes([late_event], w_start, w_end, cfg)

    party_blocks = [b for b in blocks if b.constraint_kind == ConstraintKind.PARTY_BUFFER]
    assert len(party_blocks) == 1
    assert party_blocks[0].start == _dt(2026, 12, 5, 7, 30)
    assert party_blocks[0].end == _dt(2026, 12, 5, 11, 0)

    # Aucun créneau libre avant 11h00 le 5 décembre
    slots = compute_free_slots([late_event], blocks, w_start, w_end, tz=PARIS, round_start=False)
    assert slots[0].start == _dt(2026, 12, 5, 11, 0)

    # Indication présente pour Gemini afin d'éviter les tâches lourdes au réveil
    assert len(notes) == 1
    assert "11:00" in notes[0]
    assert "tâches intellectuelles lourdes" in notes[0].lower()


def test_party_buffer_keyword_match_and_no_false_positive_on_bareme() -> None:
    cfg = AppConfig(
        constraints=ConstraintsConfig(
            party_buffer=PartyBufferConfig(next_day_start_time="11:30"),
        )
    )
    events = [
        # Ne doit PAS déclencher "bar" (faux positif "barème")
        CalendarEvent(
            title="Vérifier le barème du partiel",
            start=_dt(2026, 12, 4, 18, 0),
            end=_dt(2026, 12, 4, 19, 0),
            source=EventSource.GOOGLE_PERSONAL,
        ),
        # Événement journée entière ne doit PAS déclencher le tampon
        CalendarEvent(
            title="Anniversaire Maman",
            start=_dt(2026, 12, 4, 0, 0),
            end=_dt(2026, 12, 5, 0, 0),
            source=EventSource.GOOGLE_PERSONAL,
            is_all_day=True,
        ),
        # Doit déclencher le lendemain (6 déc) grâce au mot-clé "gala" même en finissant à 23h45
        CalendarEvent(
            title="Gala UPHF",
            start=_dt(2026, 12, 5, 20, 0),
            end=_dt(2026, 12, 5, 23, 45),
            source=EventSource.GOOGLE_PERSONAL,
        ),
    ]

    w_start = _dt(2026, 12, 4, 0, 0)
    w_end = _dt(2026, 12, 7, 0, 0)
    blocks = build_constraint_blocks(events, w_start, w_end, cfg)
    party_blocks = [b for b in blocks if b.constraint_kind == ConstraintKind.PARTY_BUFFER]

    assert len(party_blocks) == 1
    assert party_blocks[0].start.date().day == 6
    assert party_blocks[0].end == _dt(2026, 12, 6, 11, 30)


# ---------------------------------------------------------------------------
# 4. Repas adaptatifs autour des cours
# ---------------------------------------------------------------------------


def test_adaptive_lunch_when_course_ends_at_12h30() -> None:
    cfg = AppConfig(
        constraints=ConstraintsConfig(commute_minutes=0),
        transport=TransportConfig(enabled=False),
    )
    course = CalendarEvent(
        title="CHIMIE ORGANIQUE",
        start=_dt(2026, 12, 4, 10, 30),
        end=_dt(2026, 12, 4, 12, 30),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.TD,
    )

    blocks = build_constraint_blocks(
        events=[course],
        window_start=_dt(2026, 12, 4, 0, 0),
        window_end=_dt(2026, 12, 5, 0, 0),
        config=cfg,
    )
    lunches = [b for b in blocks if b.constraint_kind == ConstraintKind.LUNCH]
    assert len(lunches) == 1
    # Le cours finit à 12h30 : le déjeuner s'adapte proprement sur 12h30-13h30 (60 min, sans chevauchement)
    assert lunches[0].start == _dt(2026, 12, 4, 12, 30)
    assert lunches[0].end == _dt(2026, 12, 4, 13, 30)


def test_adaptive_lunch_shifts_after_course_ending_at_13h00() -> None:
    cfg = AppConfig(
        constraints=ConstraintsConfig(commute_minutes=0, lunch_min_duration_min=45),
        transport=TransportConfig(enabled=False),
    )
    courses = [
        CalendarEvent(
            title="TP PHYSIQUE",
            start=_dt(2026, 12, 4, 11, 0),
            end=_dt(2026, 12, 4, 13, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TP,
        ),
        CalendarEvent(
            title="TD MATHS",
            start=_dt(2026, 12, 4, 14, 0),
            end=_dt(2026, 12, 4, 16, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TD,
        ),
    ]

    blocks = build_constraint_blocks(
        events=courses,
        window_start=_dt(2026, 12, 4, 0, 0),
        window_end=_dt(2026, 12, 5, 0, 0),
        config=cfg,
    )
    lunches = [b for b in blocks if b.constraint_kind == ConstraintKind.LUNCH]
    assert len(lunches) == 1
    # 13:00-13:30 ne faisait que 30 min (< 45 min) -> décalé en 13:00-13:45 pour garantir 45 min
    assert lunches[0].start == _dt(2026, 12, 4, 13, 0)
    assert lunches[0].end == _dt(2026, 12, 4, 13, 45)


# ---------------------------------------------------------------------------
# 5. Calcul mathématique des `FreeSlot` (arrondi 15 min + filtrage micro-trous)
# ---------------------------------------------------------------------------


def test_compute_free_slots_rounds_start_and_ignores_micro_gaps() -> None:
    events = [
        CalendarEvent(
            title="Cours 1",
            start=_dt(2026, 12, 4, 9, 15),
            end=_dt(2026, 12, 4, 10, 30),
            source=EventSource.ICS_TIMETABLE,
        ),
        # Micro-trou de 10 min (10:30 -> 10:40) à ignorer (< 15 min)
        CalendarEvent(
            title="Cours 2",
            start=_dt(2026, 12, 4, 10, 40),
            end=_dt(2026, 12, 4, 12, 0),
            source=EventSource.ICS_TIMETABLE,
        ),
    ]
    # Départ à 09:07 -> arrondi aux 15 min supérieures = 09:15 (donc pas de micro-trou avant Cours 1)
    slots = compute_free_slots(
        events=events,
        constraint_blocks=[],
        window_start=_dt(2026, 12, 4, 9, 7),
        window_end=_dt(2026, 12, 4, 14, 0),
        tz=PARIS,
        min_slot_minutes=15,
        round_start=True,
    )
    assert len(slots) == 1
    assert slots[0].slot_id == "S1"
    assert slots[0].start == _dt(2026, 12, 4, 12, 0)
    assert slots[0].end == _dt(2026, 12, 4, 14, 0)
    assert slots[0].duration_minutes == 120


# ---------------------------------------------------------------------------
# 6. Guardrails déterministes anti-chevauchement & Orchestration Gemini
# ---------------------------------------------------------------------------


def test_guardrail_auto_realigns_shifted_and_overlapping_ai_proposals() -> None:
    free_slots = [
        FreeSlot(
            slot_id="S1",
            start=_dt(2026, 12, 4, 14, 0),
            end=_dt(2026, 12, 4, 18, 0),
            day_label="Vendredi 4 décembre",
        ),
    ]
    raw_proposal = ScheduleProposal(
        proposed_events=[
            # Légèrement décalé avant le début de S1 (13:45-15:45 alors que S1 commence à 14:00)
            ProposedEvent(
                title="Ficher la chimie",
                start_iso="2026-12-04T13:45:00+01:00",
                end_iso="2026-12-04T15:45:00+01:00",
                slot_id="S1",
                original_task="Ficher la chimie 2h",
                rationale="Après-midi libre.",
            ),
            # Chevauche la 1re proposition (15:00-16:30 chevauche 14:00-16:00)
            ProposedEvent(
                title="Exercices d'algèbre",
                start_iso="2026-12-04T15:00:00+01:00",
                end_iso="2026-12-04T16:30:00+01:00",
                slot_id="S1",
                original_task="Exercices d'algèbre 1h30",
                rationale="Enchaînement l'après-midi.",
            ),
            # Tâche trop longue (3h) pour le temps restant -> bascule en UnscheduledTask
            ProposedEvent(
                title="Grand projet 3h",
                start_iso="2026-12-04T16:00:00+01:00",
                end_iso="2026-12-04T19:00:00+01:00",
                slot_id="S1",
                original_task="Avancer le grand projet 3h",
                rationale="Fin de journée.",
            ),
        ],
        assistant_summary="Voici une proposition de planning.",
    )

    validated, unscheduled, notes = validate_and_repair_proposal(
        raw_proposal,
        free_slots,
        tz=PARIS,
        break_minutes=15,
    )

    # 1. Les 2 premières tâches sont recalées proprement dans S1 sans AUCUN chevauchement
    assert len(validated) == 2
    ev1, ev2 = validated[0], validated[1]
    assert ev1.title == "Ficher la chimie"
    assert ev1.start == _dt(2026, 12, 4, 14, 0)
    assert ev1.end == _dt(2026, 12, 4, 16, 0)
    assert ev1.warning is not None

    assert ev2.title == "Exercices d'algèbre"
    assert ev2.start == _dt(2026, 12, 4, 16, 15)  # recalé après ev1 + pause 15 min !
    assert ev2.end == _dt(2026, 12, 4, 17, 45)
    assert ev2.warning is not None
    assert ev1.end <= ev2.start

    # 2. La 3e tâche (impossible à caser dans S1) est basculée proprement en UnscheduledTask
    assert len(unscheduled) == 1
    assert unscheduled[0].task == "Avancer le grand projet 3h"
    assert "conflit" in unscheduled[0].reason.lower()
    assert len(notes) == 3


def test_guardrail_rejects_invalid_iso_and_absurd_duration() -> None:
    free_slots = [
        FreeSlot(
            slot_id="S1",
            start=_dt(2026, 12, 4, 14, 0),
            end=_dt(2026, 12, 4, 18, 0),
        )
    ]
    raw_proposal = ScheduleProposal(
        proposed_events=[
            ProposedEvent(
                title="ISO cassé",
                start_iso="not-a-date",
                end_iso="2026-12-04T15:00:00+01:00",
                slot_id="S1",
                original_task="Tâche 1",
                rationale="Test",
            ),
            ProposedEvent(
                title="Micro tâche 5 min",
                start_iso="2026-12-04T14:00:00+01:00",
                end_iso="2026-12-04T14:05:00+01:00",
                slot_id="S1",
                original_task="Tâche 2",
                rationale="Test",
            ),
        ]
    )

    validated, unscheduled, _ = validate_and_repair_proposal(raw_proposal, free_slots, tz=PARIS)
    assert validated == []
    assert len(unscheduled) == 2


def test_generate_schedule_proposal_end_to_end_passes_party_notes_to_gemini() -> None:
    cfg = AppConfig()
    events = [
        CalendarEvent(
            title="Soirée Tonus",
            start=_dt(2026, 12, 4, 22, 0),
            end=_dt(2026, 12, 5, 2, 0),
            source=EventSource.GOOGLE_PERSONAL,
        ),
        CalendarEvent(
            title="SYNTHESE LOGIQUE",
            start=_dt(2026, 12, 4, 10, 0),
            end=_dt(2026, 12, 4, 12, 0),
            source=EventSource.ICS_TIMETABLE,
            campus="Claudin Le Jeune 2",
            course_type=CourseType.CM,
        ),
    ]

    fake_payload = {
        "proposed_events": [
            {
                "title": "Ficher la chimie",
                "description": "Chapitres 1 et 2",
                "start_iso": "2026-12-05T14:00:00+01:00",
                "end_iso": "2026-12-05T16:00:00+01:00",
                "slot_id": "S2",
                "original_task": "Ficher la chimie 2h ce week-end",
                "rationale": "Placé samedi après-midi pour te laisser récupérer de ta soirée.",
                "category": "revisions",
            }
        ],
        "unscheduled_tasks": [],
        "assistant_summary": "Tes fiches de chimie sont placées samedi après-midi après ta matinée de repos.",
    }
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(fake_payload, ensure_ascii=False)
    )
    gemini_service = GeminiSchedulerService(api_key="AIza-test", client=fake_client)

    result = generate_schedule_proposal(
        tasks=["Ficher la chimie 2h ce week-end"],
        events=events,
        config=cfg,
        gemini_service=gemini_service,
        now=_dt(2026, 12, 4, 13, 5),
        horizon_days=2,
    )

    # Heure actuelle arrondie à 13:15
    assert result.window_start == _dt(2026, 12, 4, 13, 15)
    assert len(result.party_context_notes) == 1
    assert len(result.proposed_events) == 1
    assert result.proposed_events[0].start == _dt(2026, 12, 5, 14, 0)
    assert result.proposed_events[0].warning is None

    # Vérifier que la note lendemain de soirée a bien été transmise dans le prompt Gemini
    sent_prompt = fake_client.interactions.create.call_args.kwargs["input"]
    assert "Lendemain de soirée" in sent_prompt
    assert "tâches intellectuelles lourdes" in sent_prompt.lower()


def test_smart_scheduler_facade_collects_and_merges(tmp_path: Path) -> None:
    cfg = AppConfig(
        ics_url="https://vtmob.uphf.fr/esup-vtclient-up4/test.ics",
        google_timetable_calendar_ids=["edt@group.calendar.google.com"],
    )

    fake_ics = MagicMock()
    fake_ics.cache_path = tmp_path / "timetable.ics"
    fake_ics.fetch_events.return_value = ICSFetchResult(
        events=[
            CalendarEvent(
                id="ics-1",
                title="CHIMIE",
                start=_dt(2026, 12, 4, 9, 0),
                end=_dt(2026, 12, 4, 11, 0),
                source=EventSource.ICS_TIMETABLE,
                campus="Claudin Le Jeune 1",
                course_type=CourseType.TD,
            )
        ]
    )

    fake_google = MagicMock()
    fake_google.is_authenticated.return_value = True
    fake_google.fetch_events.return_value = [
        # Doublon du cours .ics présent dans le sous-calendrier Google EDT
        CalendarEvent(
            id="gcal-edt-dup",
            title="TD : Chimie",
            start=_dt(2026, 12, 4, 9, 0),
            end=_dt(2026, 12, 4, 11, 0),
            source=EventSource.GOOGLE_TIMETABLE,
        ),
        CalendarEvent(
            id="gcal-perso",
            title="Dîner famille",
            start=_dt(2026, 12, 4, 19, 30),
            end=_dt(2026, 12, 4, 21, 30),
            source=EventSource.GOOGLE_PERSONAL,
        ),
    ]

    scheduler = SmartScheduler(cfg, ics_service=fake_ics, google_service=fake_google)
    merged, warnings = scheduler.collect_week_events(now=_dt(2026, 12, 4, 8, 0))

    assert warnings == []
    assert len(merged) == 2
    assert merged[0].id == "ics-1"
    assert merged[1].id == "gcal-perso"


# ---------------------------------------------------------------------------
# 7. Nouvelles règles métier : marge 5 min, Ligne T1 Transvilles, règles dynamiques
# ---------------------------------------------------------------------------


def test_course_start_grace_minutes_default_5min_shifts_aller_to_08h05() -> None:
    # Cours à 08:00 avec trajet 35 min : avec marge 5 min (défaut), le trajet aller
    # se termine à 08:05 et démarre à 07:30 (sans empiéter sur le sommeil 23:30-07:30)
    cfg = AppConfig(
        constraints=ConstraintsConfig(commute_minutes=35),
        transport=TransportConfig(enabled=False),
    )
    assert cfg.course_start_grace_minutes == 5

    course = CalendarEvent(
        title="MATHS MATIN",
        start=_dt(2026, 12, 4, 8, 0),
        end=_dt(2026, 12, 4, 10, 0),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.CM,
    )
    blocks = build_constraint_blocks(
        events=[course],
        window_start=_dt(2026, 12, 4, 0, 0),
        window_end=_dt(2026, 12, 5, 0, 0),
        config=cfg,
    )
    commutes = [b for b in blocks if b.constraint_kind == ConstraintKind.COMMUTE]
    assert len(commutes) == 2

    aller = commutes[0]
    assert aller.start == _dt(2026, 12, 4, 7, 30)
    assert aller.end == _dt(2026, 12, 4, 8, 5)
    assert "08:00" not in aller.description  # format description propre


def test_tram_t1_official_timetable_commute_blocks_weekday() -> None:
    cfg = AppConfig()  # Ligne T1 active avec pack campus Valenciennes + arrêt Nungesser
    cfg.transport.home_city = "Valenciennes"
    cfg.transport.nearest_tram_stop = "Nungesser"

    # Vendredi 4 déc 2026 : 1er cours 08:00 à AB2-014 (Moriamez Recherche) -> dernier cours finit à 16:00 à CLJ1
    c_start = CalendarEvent(
        title="ALGO",
        start=_dt(2026, 12, 4, 8, 0),
        end=_dt(2026, 12, 4, 10, 0),
        source=EventSource.ICS_TIMETABLE,
        campus="Abel de Pujol 2",
        location="AB2-014 E (ABEL DE PUJOL2)",
        course_type=CourseType.CM,
    )
    c_end = CalendarEvent(
        title="TP RESEAUX",
        start=_dt(2026, 12, 4, 14, 0),
        end=_dt(2026, 12, 4, 16, 0),
        source=EventSource.ICS_TIMETABLE,
        campus="Claudin Le Jeune 1",
        location="CLJ1-TP6",
        course_type=CourseType.TP,
    )
    blocks = build_constraint_blocks(
        events=[c_start, c_end],
        window_start=_dt(2026, 12, 4, 0, 0),
        window_end=_dt(2026, 12, 5, 0, 0),
        config=cfg,
    )
    commutes = [b for b in blocks if b.constraint_kind == ConstraintKind.COMMUTE]
    assert len(commutes) == 2

    # Aller pour 08:00 à AB2 (Moriamez Recherche, 11 min de rame) :
    # renfort Tram T2 07:49 Nungesser -> 08:00 Moriamez Recherche, départ domicile 07:44 (5 min marche), arrivée 08:05 (5 min marche)
    aller, retour = commutes[0], commutes[1]
    assert aller.start == _dt(2026, 12, 4, 7, 44)
    assert aller.end == _dt(2026, 12, 4, 8, 5)
    assert "Tram T2 (07:49 Nungesser → 08:00 Moriamez Recherche)" in aller.title
    assert "Tram T2 (07:49 Nungesser → 08:00 Moriamez Recherche)" in (aller.description or "")

    # Retour après 16:00 depuis CLJ1 (Moriamez Recherche) : à l'arrêt 16:05 -> tram T1 16:10 -> Nungesser 16:21 -> domicile 16:26
    assert retour.start == _dt(2026, 12, 4, 16, 0)
    assert retour.end == _dt(2026, 12, 4, 16, 26)
    assert "Tram T1 (16:10 Moriamez Recherche → 16:21 Nungesser)" in retour.title


def test_dynamic_recurring_rules_follow_last_course_and_block_free_slots() -> None:
    cfg = AppConfig(
        course_start_grace_minutes=0,
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        dynamic_rules=[
            DynamicRecurringRule(
                id="tutoring",
                title="Cours particulier",
                days_of_week=[0, 1, 2, 3, 4],  # Lun-Ven uniquement
                duration_minutes=60,
                anchor_mode=DynamicAnchorMode.AFTER_LAST_COURSE,
                offset_minutes=30,
                fallback_start_time="17:30",
            )
        ],
    )

    events = [
        # Vendredi 4 déc 2026 : dernier cours finit à 17:00 -> Cours particulier à 17:30-18:30
        CalendarEvent(
            id="fri-course",
            title="TD ALGO",
            start=_dt(2026, 12, 4, 15, 0),
            end=_dt(2026, 12, 4, 17, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TD,
        ),
        # Lundi 7 déc 2026 : dernier cours finit à 18:30 -> Cours particulier à 19:00-20:00
        CalendarEvent(
            id="mon-course",
            title="TP RESEAUX",
            start=_dt(2026, 12, 7, 16, 30),
            end=_dt(2026, 12, 7, 18, 30),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TP,
        ),
        # Mardi 8 déc 2026 : aucun cours -> repli à 17:30-18:30
    ]

    w_start = _dt(2026, 12, 4, 8, 0)
    w_end = _dt(2026, 12, 9, 0, 0)
    dyn_events = build_dynamic_rule_events(events, w_start, w_end, cfg)

    # Ven 4, Lun 7, Mar 8 (Sam 5 et Dim 6 exclus car days_of_week = Lun-Ven)
    assert len(dyn_events) == 3
    assert dyn_events[0].start == _dt(2026, 12, 4, 17, 30)
    assert dyn_events[0].end == _dt(2026, 12, 4, 18, 30)
    assert dyn_events[1].start == _dt(2026, 12, 7, 19, 0)
    assert dyn_events[1].end == _dt(2026, 12, 7, 20, 0)
    assert dyn_events[2].start == _dt(2026, 12, 8, 17, 30)
    assert dyn_events[2].end == _dt(2026, 12, 8, 18, 30)

    # Vérifier que Gemini ne peut pas placer une tâche sur 17:30-18:30 le vendredi
    fake_payload = {
        "proposed_events": [
            {
                "title": "Révisions maths",
                "start_iso": "2026-12-04T17:30:00+01:00",
                "end_iso": "2026-12-04T18:30:00+01:00",
                "slot_id": "S1",
                "original_task": "Réviser maths 1h",
                "rationale": "En fin d'après-midi.",
                "category": "revisions",
            }
        ],
        "unscheduled_tasks": [],
        "assistant_summary": "Révisions planifiées.",
    }
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(fake_payload, ensure_ascii=False)
    )
    gemini_service = GeminiSchedulerService(api_key="AIza-test", client=fake_client)

    result = generate_schedule_proposal(
        tasks=["Réviser maths 1h"],
        events=events,
        config=cfg,
        gemini_service=gemini_service,
        now=_dt(2026, 12, 4, 17, 0),
        horizon_days=1,
    )
    # Le créneau 17:30-18:30 est déjà occupé par Cours particulier : guardrail décale en soirée
    assert len(result.dynamic_events) == 1
    assert result.proposed_events[0].start >= _dt(2026, 12, 4, 18, 30)
    sent_prompt = fake_client.interactions.create.call_args.kwargs["input"]
    assert "Cours particulier" in sent_prompt
    assert "[Récurrent]" in sent_prompt


def test_generate_schedule_proposal_deterministic_fallback_on_402_payment_required() -> None:
    """Vérifie le repli local déterministe si Gemini renvoie 402 payment_required ou 429 RESOURCE_EXHAUSTED."""
    from src.models import TaskInput
    from src.services.gemini_service import GeminiResponseError

    cfg = AppConfig()
    events = [
        # Vendredi 4 déc 2026 : journée de cours 08h30–16h00 (+ trajets Transvilles T1/T2)
        CalendarEvent(
            id="course-fri",
            title="CM ALGORITHMIQUE",
            start=_dt(2026, 12, 4, 8, 30),
            end=_dt(2026, 12, 4, 16, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.CM,
            campus="Campus Mont Houy",
        ),
        # Samedi 5 déc 2026 : événement perso 15h00–16h00 (pour tester buffer_before_next_event_min)
        CalendarEvent(
            id="perso-sat",
            title="Café amis",
            start=_dt(2026, 12, 5, 15, 0),
            end=_dt(2026, 12, 5, 16, 0),
            source=EventSource.GOOGLE_PERSONAL,
        ),
    ]

    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError(
        "Erreur lors de l'appel à l'API Gemini : 402 payment_required"
    )

    tasks = [
        TaskInput(
            raw_text="Travailler devoirs",
            duration_minutes=180,
            max_session_minutes=60,
            cognitive_load="medium",
        ),
        TaskInput(
            raw_text="Réviser partiel chimie",
            duration_minutes=90,
            cognitive_load="heavy",
            avoid_after_courses=True,
            free_days_only=True,
            buffer_before_next_event_min=30,
        ),
    ]

    result = generate_schedule_proposal(
        tasks=tasks,
        events=events,
        config=cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 4, 8, 0),
        horizon_days=5,
    )

    # 3 sessions de 1h pour "Travailler devoirs" + 1 session de 1h30 pour "Réviser partiel chimie"
    assert len(result.proposed_events) == 4
    assert result.unscheduled_tasks == []
    assert "local" in result.assistant_summary.lower()
    assert any("moteur local" in note.lower() for note in result.guardrail_notes)

    devoirs_events = [ev for ev in result.proposed_events if "Travailler devoirs" in ev.title]
    assert len(devoirs_events) == 3
    assert all(int((ev.end - ev.start).total_seconds() // 60) == 60 for ev in devoirs_events)
    assert len({ev.start.date() for ev in devoirs_events}) == 3  # réparti sur 3 jours distincts

    chimie_events = [ev for ev in result.proposed_events if "chimie" in ev.title.lower()]
    assert len(chimie_events) == 1
    chimie = chimie_events[0]
    assert int((chimie.end - chimie.start).total_seconds() // 60) == 90
    # Jamais placé le vendredi 4 déc (jour de cours)
    assert chimie.start.date() != _dt(2026, 12, 4, 0, 0).date()
    # Si placé avant "Café amis" (15h00 samedi), doit laisser au moins 30 min de marge
    if chimie.start.date() == _dt(2026, 12, 5, 0, 0).date() and chimie.end <= _dt(2026, 12, 5, 15, 0):
        assert chimie.end <= _dt(2026, 12, 5, 14, 30)

    # Aucun chevauchement entre les événements proposés
    sorted_ev = sorted(result.proposed_events, key=lambda e: (e.start, e.end))
    for prev_ev, next_ev in zip(sorted_ev, sorted_ev[1:]):
        assert prev_ev.end <= next_ev.start
