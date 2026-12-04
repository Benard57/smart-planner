"""Tests unitaires : règles de vie réelles, horizon 14j, équilibre week-end, soirées, report 1-clic et retry 503."""

from __future__ import annotations

import json
import re
from datetime import datetime, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.core.scheduler import (
    add_impromptu_event_and_reschedule,
    generate_schedule_proposal,
    is_errand_or_shop_task,
    postpone_proposed_event,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintsConfig,
    EventSource,
    FreeSlot,
    TaskItem,
    TransportConfig,
    ValidatedProposedEvent,
)
from src.services import gemini_service as gemini_module
from src.services.gemini_service import (
    GeminiResponseError,
    GeminiSchedulerService,
    sanitize_natural_text,
)
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def test_sunday_closed_shops_rule_blocks_sunday_and_enforces_opening_hours() -> None:
    """Les tâches d'achats/cadeaux/poste/banque sont interdites le dimanche et placées lun–sam 09h30–19h00."""
    assert is_errand_or_shop_task("Acheter des cadeaux d'anniversaire") is True
    assert is_errand_or_shop_task("Passer à la poste déposer un colis") is True
    assert is_errand_or_shop_task("Faire les courses au supermarché") is True
    assert is_errand_or_shop_task("Réviser les probabilités") is False

    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="productive",
    )

    # Dimanche 6 déc 2026 à 09h00 : même si Gemini propose dimanche 14h00–15h00, le guardrail déplace au lundi >= 09h30
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Acheter cadeaux de Noël",
                        "description": "En centre-ville.",
                        "start_iso": "2026-12-06T14:00:00+01:00",
                        "end_iso": "2026-12-06T15:00:00+01:00",
                        "slot_id": "S2",
                        "original_task": "Acheter cadeaux de Noël",
                        "rationale": "Placé dimanche après-midi (créneau S2).",
                        "category": "courses",
                    }
                ],
                "unscheduled_tasks": [],
                "assistant_summary": "Courses planifiées sur S2.",
            },
            ensure_ascii=False,
        )
    )
    gemini = GeminiSchedulerService(api_key="AIza-test", client=fake_client)
    res_ai = generate_schedule_proposal(
        tasks=[TaskItem(title="Acheter cadeaux de Noël", duration_minutes=60)],
        events=[],
        config=cfg,
        gemini_service=gemini,
        now=_dt(2026, 12, 6, 9, 0),  # Dimanche 6 déc
        horizon_days=4,
    )
    assert len(res_ai.proposed_events) == 1
    ev_ai = res_ai.proposed_events[0]
    assert ev_ai.start.weekday() != 6  # jamais le dimanche !
    assert ev_ai.start.time() >= time(9, 30)
    assert ev_ai.end.time() <= time(19, 0)

    # Même règle en mode local déterministe (dimanche exclu -> lundi 09:30+)
    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED")
    res_local = generate_schedule_proposal(
        tasks=[TaskItem(title="Passer à la banque", duration_minutes=30)],
        events=[],
        config=cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 6, 9, 0),  # Dimanche 6 déc
        horizon_days=4,
    )
    assert len(res_local.proposed_events) == 1
    ev_loc = res_local.proposed_events[0]
    assert ev_loc.start.weekday() != 6
    assert ev_loc.start.time() >= time(9, 30)
    assert ev_loc.end.time() <= time(19, 0)


def test_no_internal_slot_codes_in_rationales_or_summary() -> None:
    """Aucun identifiant interne `S1`, `S2`, `S8`... ne doit fuiter dans `rationale`, `description` ou `summary`."""
    cleaned = sanitize_natural_text("Placé samedi après-midi dans le créneau S8 (S12) pour avancer sereinement.")
    assert not re.search(r"\bS\d+\b", cleaned)
    assert "samedi après-midi" in cleaned

    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Réviser l'optique",
                        "description": "Chapitre 4 dans le créneau S1.",
                        "start_iso": "2026-12-05T10:00:00+01:00",
                        "end_iso": "2026-12-05T11:00:00+01:00",
                        "slot_id": "S1",
                        "original_task": "Réviser l'optique",
                        "rationale": "Placé samedi matin (créneau S1) car c'est calme.",
                        "category": "etudes",
                    }
                ],
                "unscheduled_tasks": [],
                "assistant_summary": "Ta révision est calée sur le créneau S1 samedi matin.",
            },
            ensure_ascii=False,
        )
    )
    service = GeminiSchedulerService(api_key="AIza-test", client=fake_client)
    slot = FreeSlot(
        slot_id="S1",
        start=_dt(2026, 12, 5, 9, 0),
        end=_dt(2026, 12, 5, 12, 0),
        day_label="Samedi 05/12",
    )
    proposal = service.propose_schedule(
        now=_dt(2026, 12, 5, 8, 0),
        tasks=["Réviser l'optique"],
        free_slots=[slot],
    )
    assert not re.search(r"\bS\d+\b", proposal.assistant_summary)
    assert not re.search(r"\bS\d+\b", proposal.proposed_events[0].rationale)
    assert not re.search(r"\bS\d+\b", proposal.proposed_events[0].description)
    # Le slot_id technique reste bien préservé pour le guardrail interne
    assert proposal.proposed_events[0].slot_id == "S1"


def test_balanced_and_relax_modes_preserve_weekend_and_spill_to_week_2() -> None:
    """Horizon par défaut 14 jours : le mode `balanced` plafonne le week-end à 3h et déborde sur la semaine 2 ;
    le mode `relax` laisse le dimanche entièrement libre et limite le samedi à 1h30 le matin."""
    base_cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )
    assert base_cfg.scheduling.horizon_days == 14
    assert base_cfg.work_intensity == "balanced"

    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED")

    # 6 tâches d'1h démarrant le samedi 5 déc 2026 à 09h00
    tasks = [TaskItem(title=f"Réviser chapitre {i}", duration_minutes=60) for i in range(1, 7)]

    # 1. Mode Équilibré (balanced) : max 270 min (4h30) sur le week-end + débordement lundi 7 déc+
    res_bal = generate_schedule_proposal(
        tasks=tasks,
        events=[],
        config=base_cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 5, 9, 0),  # Samedi 5 déc
    )
    assert len(res_bal.proposed_events) == 6
    weekend_bal_min = sum(
        ev.duration_minutes for ev in res_bal.proposed_events if ev.start.date().isoformat() in ("2026-12-05", "2026-12-06")
    )
    week2_bal = [ev for ev in res_bal.proposed_events if ev.start.date().isoformat() >= "2026-12-07"]
    assert weekend_bal_min <= 270
    assert len(week2_bal) >= 2  # le surplus au-delà de 4h30 déborde bien sur la semaine suivante !

    # 2. Mode Relax : dimanche 0 tâche, samedi matin max 90 min (fin <= 13:00), le reste en semaine 2
    relax_cfg = base_cfg.model_copy(update={"work_intensity": "relax"})
    res_rel = generate_schedule_proposal(
        tasks=tasks,
        events=[],
        config=relax_cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 5, 9, 0),
    )
    assert len(res_rel.proposed_events) == 6
    sunday_tasks = [ev for ev in res_rel.proposed_events if ev.start.weekday() == 6]
    saturday_tasks = [ev for ev in res_rel.proposed_events if ev.start.weekday() == 5]
    assert sunday_tasks == []
    assert sum(ev.duration_minutes for ev in saturday_tasks) <= 90
    assert all(ev.end.time() <= time(13, 0) for ev in saturday_tasks)


def test_party_event_blocks_evening_and_auto_reschedules_conflicting_proposals() -> None:
    """L'ajout d'une soirée samedi décale automatiquement les tâches IA en conflit (samedi soir ET dimanche matin)."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="productive",
    )

    existing_proposals = [
        ValidatedProposedEvent(
            title="Réviser algèbre",
            start=_dt(2026, 12, 5, 20, 30),  # Samedi soir -> en conflit direct avec la soirée
            end=_dt(2026, 12, 5, 21, 30),
            slot_id="S1",
            original_task="Réviser algèbre",
            rationale="Samedi soir.",
        ),
        ValidatedProposedEvent(
            title="Exercices physique",
            start=_dt(2026, 12, 6, 9, 0),  # Dimanche matin -> en conflit avec le repos lendemain de soirée (jusqu'à 11h)
            end=_dt(2026, 12, 6, 10, 0),
            slot_id="S2",
            original_task="Exercices physique",
            rationale="Dimanche matin.",
        ),
        ValidatedProposedEvent(
            title="Lecture calme",
            start=_dt(2026, 12, 5, 14, 0),  # Samedi après-midi -> aucun conflit, doit rester intacte
            end=_dt(2026, 12, 5, 15, 0),
            slot_id="S0",
            original_task="Lecture calme",
            rationale="Samedi après-midi.",
        ),
    ]

    party_ev, updated_props, notices, unscheduled = add_impromptu_event_and_reschedule(
        title="Soirée anniversaire samedi",
        existing_events=[],
        existing_proposals=existing_proposals,
        config=cfg,
        now=_dt(2026, 12, 5, 10, 0),
    )

    assert unscheduled == []
    assert party_ev.start == _dt(2026, 12, 5, 20, 0)
    assert party_ev.end == _dt(2026, 12, 6, 2, 0)  # Samedi soir bloqué jusqu'à 02:00 !
    assert len(notices) == 2
    assert len(updated_props) == 3

    by_title = {p.title: p for p in updated_props}
    # La tâche sans conflit n'a pas bougé
    assert by_title["Lecture calme"].start == _dt(2026, 12, 5, 14, 0)
    # Aucune tâche ne chevauche la soirée (sam 20h -> dim 02h) ni le repos lendemain matin (dim 02h -> 11h)
    protected_start = _dt(2026, 12, 5, 20, 0)
    protected_end = _dt(2026, 12, 6, 11, 0)
    for prop in updated_props:
        assert prop.end <= protected_start or prop.start >= protected_end
    # La tâche initialement prévue dimanche matin (09h) a bien été décalée après 11h00
    assert by_title["Exercices physique"].start >= protected_end
    assert not any(re.search(r"\bS\d+\b", p.rationale) for p in updated_props)


def test_postpone_task_excludes_missed_slot_and_reschedules_in_one_click(tmp_path: Path) -> None:
    """L'action `postpone_task()` (bouton « Reporter ») exclut le créneau manqué et replace la tâche ensuite."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
    )

    # 1. Test unitaire direct de postpone_proposed_event (ex. Séance lumière pulsée manquée samedi 10h00–10h45)
    rescheduled, msg = postpone_proposed_event(
        title="Séance lumière pulsée",
        original_task="Séance lumière pulsée",
        duration_minutes=45,
        missed_start=_dt(2026, 12, 5, 10, 0),
        missed_end=_dt(2026, 12, 5, 10, 45),
        existing_events=[],
        other_proposals=[],
        config=cfg,
        now=_dt(2026, 12, 5, 10, 15),
    )
    assert rescheduled is not None
    assert rescheduled.start >= _dt(2026, 12, 5, 10, 45)
    assert rescheduled.duration_minutes == 45
    assert "lumière pulsée" in msg.lower()
    assert not re.search(r"\bS\d+\b", rescheduled.rationale)

    # 2. Test via SmartPlannerBridge.postpone_task() + set_work_intensity()
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
    )
    bridge._has_synced_once = True  # noqa: SLF001

    wi_resp = bridge.set_work_intensity("relax")
    assert wi_resp["ok"] is True
    assert wi_resp["data"]["work_intensity"] == "relax"
    assert cfg_manager.load(force_reload=True).work_intensity == "relax"

    missed_prop = ValidatedProposedEvent(
        id="prop-lumiere",
        title="Séance lumière pulsée",
        start=_dt(2026, 12, 5, 10, 0),
        end=_dt(2026, 12, 5, 10, 45),
        slot_id="S1",
        original_task="Séance lumière pulsée",
        rationale="Samedi matin.",
    )
    bridge._proposals = [missed_prop]  # noqa: SLF001

    resp = bridge.postpone_task("prop-lumiere", "proposal")
    assert resp["ok"] is True
    postponed = resp["data"]["postponed_event"]
    assert postponed["title"] == "Séance lumière pulsée"
    assert postponed["duration_minutes"] == 45
    assert datetime.fromisoformat(postponed["start_iso"]) >= _dt(2026, 12, 5, 10, 45)


def test_gemini_503_unavailable_switches_immediately_without_blocking_retry() -> None:
    """Une erreur 503 UNAVAILABLE sur le 1er modèle passe immédiatement au 2e modèle sans attendre 2.5s."""
    import time as _time

    fake_payload = {
        "proposed_events": [
            {
                "title": "Ficher le cours",
                "description": "Synthèse rapide.",
                "start_iso": "2026-12-05T10:00:00+01:00",
                "end_iso": "2026-12-05T11:00:00+01:00",
                "slot_id": "S1",
                "original_task": "Ficher le cours",
                "rationale": "Samedi matin au calme.",
                "category": "etudes",
            }
        ],
        "unscheduled_tasks": [],
        "assistant_summary": "Fiches placées samedi matin.",
    }

    calls: list[str] = []

    class Flaky503Models:
        def generate_content(self, *, model: str, contents: str, config: dict):
            calls.append(model)
            if model == "gemini-3.5-flash-lite":
                raise RuntimeError("503 UNAVAILABLE: The model is overloaded.")
            return SimpleNamespace(text=json.dumps(fake_payload, ensure_ascii=False))

    service = GeminiSchedulerService(
        api_key="AIza-test",
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=Flaky503Models()),
    )
    slot = FreeSlot(
        slot_id="S1",
        start=_dt(2026, 12, 5, 9, 0),
        end=_dt(2026, 12, 5, 12, 0),
        day_label="Samedi 05/12",
    )
    t0 = _time.monotonic()
    proposal = service.propose_schedule(
        now=_dt(2026, 12, 5, 8, 0),
        tasks=["Ficher le cours"],
        free_slots=[slot],
    )
    assert (_time.monotonic() - t0) < 1.0
    assert calls == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert len(proposal.proposed_events) == 1


def test_advance_task_moves_tuesday_slot_to_weekend_before_monday_and_manual_edit(tmp_path: Path) -> None:
    """Vérifie `SmartPlannerBridge.advance_task()` (mardi -> week-end avant lundi, avec assouplissement week-end)
    ainsi que l'édition manuelle `reschedule_proposal_manual()`."""
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    cfg = cfg_manager.load()
    cfg = cfg.model_copy(
        update={
            "transport": TransportConfig(enabled=False),
            "constraints": ConstraintsConfig(commute_minutes=0),
            "work_intensity": "balanced",
        }
    )
    cfg_manager.save(cfg)

    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
    )
    bridge._has_synced_once = True  # noqa: SLF001

    # Le week-end a déjà 3h de tâches (plafond balanced atteint), et un rattrapage a débordé au mardi 8 déc 14h00
    sat_existing = ValidatedProposedEvent(
        id="prop-sat-full",
        title="Réviser mathématiques",
        start=_dt(2026, 12, 5, 9, 0),
        end=_dt(2026, 12, 5, 12, 0),
        slot_id="S1",
        original_task="Réviser mathématiques",
        rationale="Samedi matin.",
    )
    tue_rattrapage = ValidatedProposedEvent(
        id="prop-tue-cours",
        title="Rattraper cours d'électromagnétisme",
        start=_dt(2026, 12, 8, 14, 0),  # Mardi 8 déc
        end=_dt(2026, 12, 8, 15, 30),
        slot_id="S9",
        original_task="Rattraper cours d'électromagnétisme",
        rationale="Mardi après-midi.",
    )
    bridge._proposals = [sat_existing, tue_rattrapage]  # noqa: SLF001

    # Clic sur « Avancer » le samedi 5 déc à 08h00 : doit déplacer le créneau de mardi vers le week-end avant lundi 08h00
    adv_resp = bridge.advance_task("prop-tue-cours", now_iso="2026-12-05T08:00:00+01:00")
    assert adv_resp["ok"] is True
    advanced = adv_resp["data"]["advanced_event"]
    new_start = datetime.fromisoformat(advanced["start_iso"])
    assert new_start < _dt(2026, 12, 7, 8, 0)  # bien avancé dans le week-end avant lundi 08:00 !
    assert advanced["duration_minutes"] == 90
    assert not re.search(r"\bS\d+\b", advanced["rationale"])

    # Édition manuelle (« Modifier l'heure ») -> dimanche 6 déc à 10h30
    man_resp = bridge.reschedule_proposal_manual(advanced["id"], "2026-12-06T10:30:00")
    assert man_resp["ok"] is True
    manual_ev = man_resp["data"]["updated_event"]
    assert datetime.fromisoformat(manual_ev["start_iso"]) == _dt(2026, 12, 6, 10, 30)
    assert datetime.fromisoformat(manual_ev["end_iso"]) == _dt(2026, 12, 6, 12, 0)


def test_coursework_before_monday_priority_beats_non_urgent_tasks_on_weekend() -> None:
    """Les rattrapages de cours / révisions / TP sont prioritaires avant lundi 08h00 et repoussent CV/ménage/cadeaux à lundi+."""
    from src.core.scheduler import is_coursework_priority_task

    assert is_coursework_priority_task("Rattraper le cours d'analyse") is True
    assert is_coursework_priority_task("Préparer le TP d'optique") is True
    assert is_coursework_priority_task("Réviser le partiel") is True
    assert is_coursework_priority_task("Faire les courses") is False  # pas de faux positif sur "courses" !
    assert is_coursework_priority_task("Mettre à jour mon CV") is False

    # 1. Prompt Gemini : mentionne explicitement l'échéance avant lundi 08:00 sur le rattrapage uniquement
    svc = GeminiSchedulerService(api_key="AIza-test", client=MagicMock())
    prompt = svc.build_prompt(
        now=_dt(2026, 12, 5, 9, 0),
        tasks=[
            TaskItem(title="Mettre à jour mon CV", duration_minutes=60),
            TaskItem(title="Rattraper cours de physique", duration_minutes=120),
        ],
        free_slots=[
            FreeSlot(slot_id="S1", start=_dt(2026, 12, 5, 9, 0), end=_dt(2026, 12, 5, 12, 0))
        ],
    )
    assert "avant le prochain lundi 08:00" in prompt

    # 2. En mode local (balanced = 4h30 max le week-end), même si les tâches ménagères sont listées EN PREMIER,
    #    les rattrapages de cours (2h) + TP (1h) + présentation (1h30) = 4h30 passent en priorité avant lundi 08h00
    #    et repoussent les tâches sans échéance (rangement, tri papiers) en semaine 2 !
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="balanced",
    )
    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED")

    tasks = [
        TaskItem(title="Ranger l'appartement", duration_minutes=60),
        TaskItem(title="Trier mes anciens dossiers", duration_minutes=60),
        TaskItem(title="Rattraper cours de physique", duration_minutes=120),
        TaskItem(title="Préparer TP d'optique", duration_minutes=60),
        TaskItem(title="Préparer présentation d'anglais", duration_minutes=90),
    ]
    res = generate_schedule_proposal(
        tasks=tasks,
        events=[],
        config=cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 5, 9, 0),  # Samedi 5 déc
    )
    by_title = {ev.title: ev for ev in res.proposed_events}
    monday_8am = _dt(2026, 12, 7, 8, 0)

    # Les 3 tâches scolaires (2h + 1h + 1h30 = 4h30) sont placées sur le week-end AVANT lundi 08h00
    assert by_title["Rattraper cours de physique"].end <= monday_8am
    assert by_title["Préparer TP d'optique"].end <= monday_8am
    assert by_title["Préparer présentation d'anglais"].end <= monday_8am
    # Les tâches sans échéance débordent naturellement à partir du lundi 7 déc !
    assert by_title["Ranger l'appartement"].start.date() >= monday_8am.date()
    assert by_title["Trier mes anciens dossiers"].start.date() >= monday_8am.date()


def test_weekend_smart_allocation_shops_saturday_self_care_evening_study_sunday_and_clean_rationale() -> None:
    """Vérifie la répartition réaliste du week-end :
    - courses/cadeaux samedi après-midi (13:30–19:00),
    - épilation/soins le week-end en soirée (18:30–22:00) hors plafond de travail,
    - rattrapages de cours et présentations le dimanche au calme avant lundi,
    - aucun texte technique `Ajustement auto: Créneau déplacé` dans `rationale`."""
    from src.core.scheduler import is_self_care_task

    assert is_self_care_task("Séance épilation lumière pulsée") is True
    assert is_self_care_task("Faire un masque détente") is True
    assert is_self_care_task("Réviser la chimie") is False

    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="balanced",
    )
    failing_gemini = MagicMock(spec=GeminiSchedulerService)
    failing_gemini.propose_schedule.side_effect = GeminiResponseError("429 RESOURCE_EXHAUSTED")

    # Mix réaliste sur un week-end (début samedi 5 déc 09h00) :
    # - Cadeaux/courses (1h30) -> samedi après-midi 13:30–19:00
    # - Rattraper cours (1h30) + Préparer présentation (1h30) -> dimanche au calme (total travail+courses = 4h30)
    # - Épilation lumière pulsée (45 min) -> week-end en soirée (18:30–22:00), HORS plafond 4h30 !
    tasks = [
        TaskItem(title="Acheter cadeaux et faire les courses", duration_minutes=90),
        TaskItem(title="Séance épilation lumière pulsée", duration_minutes=45),
        TaskItem(title="Rattraper cours d'électromagnétisme", duration_minutes=90),
        TaskItem(title="Préparer présentation de projet", duration_minutes=90),
    ]
    res = generate_schedule_proposal(
        tasks=tasks,
        events=[],
        config=cfg,
        gemini_service=failing_gemini,
        now=_dt(2026, 12, 5, 9, 0),  # Samedi 5 déc
    )
    by_title = {ev.title: ev for ev in res.proposed_events}
    monday_8am = _dt(2026, 12, 7, 8, 0)

    # 1. Courses / cadeaux : samedi après-midi pendant les horaires d'ouverture (13:30–19:00)
    shops = by_title["Acheter cadeaux et faire les courses"]
    assert shops.start.weekday() == 5
    assert shops.start.time() >= time(13, 30)
    assert shops.end.time() <= time(19, 0)

    # 2. Soin personnel : week-end en soirée (18:30–22:30) sans bloquer les cours du dimanche
    care = by_title["Séance épilation lumière pulsée"]
    assert care.start.weekday() in (5, 6)
    assert care.start.time() >= time(18, 30)
    assert care.end.time() <= time(22, 30)

    # 3. Rattrapage de cours & présentation : placés le dimanche avant lundi matin
    rattrapage = by_title["Rattraper cours d'électromagnétisme"]
    pres = by_title["Préparer présentation de projet"]
    assert rattrapage.start.weekday() == 6 and rattrapage.end <= monday_8am
    assert pres.start.weekday() == 6 and pres.end <= monday_8am

    # 4. Vérifier que le guardrail sur une proposition Gemini déplacée produit un motif propre
    #    sans `Ajustement auto` ni `Créneau déplacé` ni code `S\d+`
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Acheter cadeaux de Noël",
                        "description": "Magasins du centre.",
                        "start_iso": "2026-12-06T14:00:00+01:00",  # Dimanche -> interdit, déplacé samedi aprèm
                        "end_iso": "2026-12-06T15:00:00+01:00",
                        "slot_id": "S4",
                        "original_task": "Acheter cadeaux de Noël",
                        "rationale": "Placé dimanche après-midi (S4).",
                        "category": "courses",
                    }
                ],
                "unscheduled_tasks": [],
                "assistant_summary": "Courses planifiées.",
            },
            ensure_ascii=False,
        )
    )
    gemini = GeminiSchedulerService(api_key="AIza-test", client=fake_client)
    res_moved = generate_schedule_proposal(
        tasks=[TaskItem(title="Acheter cadeaux de Noël", duration_minutes=60)],
        events=[],
        config=cfg,
        gemini_service=gemini,
        now=_dt(2026, 12, 5, 9, 0),  # Samedi 5 déc
    )
    assert len(res_moved.proposed_events) == 1
    moved_ev = res_moved.proposed_events[0]
    assert moved_ev.start.weekday() == 5  # déplacé samedi après-midi
    assert moved_ev.start.time() >= time(13, 30)
    assert moved_ev.warning is None  # pas de bandeau technique contradictoire
    assert "ajustement auto" not in moved_ev.rationale.lower()
    assert "créneau déplacé" not in moved_ev.rationale.lower()
    assert "samedi" in moved_ev.rationale.lower()
    assert not re.search(r"\bS\d+\b", moved_ev.rationale)


def test_preferred_weekday_forces_exact_day_and_cancel_generation_switches_to_fast_local(tmp_path: Path) -> None:
    """Vérifie le placement prioritaire sur `preferred_weekday` (Mercredi / Dimanche) et l'interruption via `cancel_generation()`."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0),
        work_intensity="relax",  # Même en mode Relax, un dimanche explicitement choisi est respecté !
    )

    # 1. Placement forcé sur Mercredi (2) et Dimanche (6) en priorité devant une tâche Auto
    tasks = [
        TaskItem(title="Ranger mes notes", duration_minutes=60),  # Auto
        TaskItem(title="Réviser optique", duration_minutes=90, preferred_weekday=2),  # Mercredi
        TaskItem(title="Rattraper cours d'analyse", duration_minutes=90, preferred_weekday=6),  # Dimanche
    ]
    res = generate_schedule_proposal(
        tasks=tasks,
        events=[],
        config=cfg,
        force_local=True,
        now=_dt(2026, 12, 5, 9, 0),  # Samedi 5 déc
    )
    by_title = {ev.title: ev for ev in res.proposed_events}
    assert by_title["Réviser optique"].start.weekday() == 2  # Mercredi
    assert by_title["Rattraper cours d'analyse"].start.weekday() == 6  # Dimanche (choix explicite respecté même en Relax !)
    assert "instantané" in res.assistant_summary.lower()

    # 2. Vérifier que le prompt Gemini annote bien le jour souhaité impératif
    svc = GeminiSchedulerService(api_key="AIza-test", client=MagicMock())
    prompt = svc.build_prompt(
        now=_dt(2026, 12, 5, 9, 0),
        tasks=[TaskItem(title="Réviser optique", duration_minutes=60, preferred_weekday=2)],
        free_slots=[FreeSlot(slot_id="S1", start=_dt(2026, 12, 9, 10, 0), end=_dt(2026, 12, 9, 12, 0))],
    )
    assert "JOUR SOUHAITÉ IMPÉRATIF : Mercredi" in prompt

    # 3. Interruption via SmartPlannerBridge.cancel_generation() + generate_proposal_local()
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
    )
    bridge._has_synced_once = True  # noqa: SLF001

    cancel_resp = bridge.cancel_generation()
    assert cancel_resp["ok"] is True
    assert cancel_resp["data"]["cancelled"] is True
    assert bridge._cancel_generation_event.is_set() is True  # noqa: SLF001

    local_resp = bridge.generate_proposal_local(
        [{"raw_text": "Réviser optique", "duration_minutes": 60, "preferred_weekday": 2}]
    )
    assert local_resp["ok"] is True
    props = local_resp["data"]["proposed_events"]
    assert len(props) == 1
    assert datetime.fromisoformat(props[0]["start_iso"]).weekday() == 2
