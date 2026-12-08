"""Tests complets pour le placement dans un trou, la réversibilité et le report sans doublon."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from src.core.scheduler import postpone_proposed_event
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintsConfig,
    LocalConfirmedEvent,
    TaskInput,
    TransportConfig,
    ValidatedProposedEvent,
)
from src.ui.bridge import SmartPlannerBridge

TZ = ZoneInfo("Europe/Paris")


def _dt(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


def _make_bridge(tmp_path: Path) -> SmartPlannerBridge:
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0, sleep_enabled=False, lunch_enabled=False, dinner_enabled=False),
    )
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    bridge._config = cfg
    bridge._config_manager.save(bridge._config)
    return bridge


def test_fixed_event_title_creates_exact_event_not_todo_task(tmp_path: Path) -> None:
    """Un titre avec jour/heure ou plage ('valrob 13h30-17h', 'jeudi à 18h45') crée un ÉVÉNEMENT exact."""
    bridge = _make_bridge(tmp_path)

    res1 = bridge.create_task_or_fixed_event({"raw_text": "valrob 13h30-17h", "importance": "normal"})
    assert res1["ok"] is True
    d1 = res1["data"]
    assert d1["created_as"] == "event"
    ev1 = d1["event"]
    start1 = datetime.fromisoformat(ev1["start_iso"])
    end1 = datetime.fromisoformat(ev1["end_iso"])
    assert (start1.hour, start1.minute) == (13, 30)
    assert (end1.hour, end1.minute) == (17, 0)
    assert int((end1 - start1).total_seconds() // 60) == 210
    assert len(bridge._config.todo_tasks) == 0

    res2 = bridge.create_task_or_fixed_event({"raw_text": "jeudi à 18h45", "importance": "normal"})
    assert res2["ok"] is True
    d2 = res2["data"]
    assert d2["created_as"] == "event"
    start2 = datetime.fromisoformat(d2["event"]["start_iso"])
    assert start2.weekday() == 3  # jeudi
    assert (start2.hour, start2.minute) == (18, 45)
    assert len(bridge._config.todo_tasks) == 0

    # Une tâche normale sans horaire va bien dans todo_tasks
    res3 = bridge.create_task_or_fixed_event({"raw_text": "Réviser l'examen d'algèbre", "duration_minutes": 60})
    assert res3["ok"] is True
    assert res3["data"]["created_as"] == "task"
    assert len(bridge._config.todo_tasks) == 1
    assert bridge._config.todo_tasks[0].status == "pending"


def test_partial_placement_keeps_remaining_minutes_and_undo_restores_full_task(tmp_path: Path) -> None:
    """Placer une tâche de 90 min dans un trou de 45 min place 45 min, garde 45 min restantes, et Annuler restaure tout."""
    bridge = _make_bridge(tmp_path)
    task = TaskInput(
        id="task-partial-1",
        raw_text="Rédiger le rapport de stage",
        duration_minutes=90,
        due_date="2026-12-18",
        importance="high",
        status="pending",
    )
    bridge._config.todo_tasks = [task]
    bridge._config_manager.save(bridge._config)

    gap_start = _dt(2026, 12, 10, 14, 0)
    gap_end = _dt(2026, 12, 10, 14, 45)

    res = bridge.assign_task_to_free_slot(
        task.model_dump(mode="json"),
        gap_start.isoformat(),
        gap_end.isoformat(),
        45,
    )
    assert res["ok"] is True
    data = res["data"]
    assert data["placed_minutes"] == 45
    assert data["remaining_minutes"] == 45
    assert "Placé " in data["toast_label"]
    assert "14:00–14:45" in data["toast_label"]

    # Le placement est créé avec lien task_id et métadonnées d'origine
    assert len(bridge._config.local_confirmed_events) == 1
    placed = bridge._config.local_confirmed_events[0]
    assert placed.task_id == "task-partial-1"
    assert placed.placed_minutes == 45
    assert placed.original_duration_minutes == 90
    assert placed.original_due_date == "2026-12-18"

    # La tâche reste dans la liste avec 45 min restantes
    assert len(bridge._config.todo_tasks) == 1
    assert bridge._config.todo_tasks[0].remaining_minutes == 45
    assert bridge._config.todo_tasks[0].status == "pending"

    # Annuler ("Remettre dans la liste") supprime le placement et restaure les 90 min complètes
    undo_res = bridge.return_placed_task_to_list(placed.id)
    assert undo_res["ok"] is True
    assert len(bridge._config.local_confirmed_events) == 0
    assert len(bridge._config.todo_tasks) == 1
    restored = bridge._config.todo_tasks[0]
    assert restored.id == "task-partial-1"
    assert restored.raw_text == "Rédiger le rapport de stage"
    assert restored.duration_minutes == 90
    assert restored.remaining_minutes is None
    assert restored.due_date == "2026-12-18"
    assert restored.status == "pending"


def test_reversibility_return_complete_delete_edit_and_reject_proposal(tmp_path: Path) -> None:
    """Vérifie Remettre dans la liste, Terminé, Supprimer, Modifier l'heure, et Refuser une proposition IA."""
    bridge = _make_bridge(tmp_path)
    task = TaskInput(
        id="task-rev-1",
        raw_text="Préparer la soutenance",
        duration_minutes=60,
        due_date="2026-12-20",
        importance="high",
    )
    bridge._config.todo_tasks = [task]
    bridge._config_manager.save(bridge._config)

    # 1. Placement complet -> tâche retirée de todo_tasks
    res = bridge.assign_task_to_free_slot(
        task.model_dump(mode="json"),
        _dt(2026, 12, 11, 10, 0).isoformat(),
        _dt(2026, 12, 11, 12, 0).isoformat(),
        60,
    )
    assert res["ok"] is True
    assert len(bridge._config.todo_tasks) == 0
    ev_id = res["data"]["placed_event"]["id"]

    # 2. Modifier l'heure
    edit_res = bridge.edit_placed_event_time(
        ev_id,
        _dt(2026, 12, 11, 11, 0).isoformat(),
        _dt(2026, 12, 11, 12, 0).isoformat(),
    )
    assert edit_res["ok"] is True
    assert datetime.fromisoformat(bridge._config.local_confirmed_events[0].start_iso) == _dt(2026, 12, 11, 11, 0)

    # 3. Remettre dans la liste -> restaure texte, durée, deadline
    ret_res = bridge.return_placed_task_to_list(ev_id)
    assert ret_res["ok"] is True
    assert len(bridge._config.local_confirmed_events) == 0
    assert len(bridge._config.todo_tasks) == 1
    assert bridge._config.todo_tasks[0].raw_text == "Préparer la soutenance"
    assert bridge._config.todo_tasks[0].duration_minutes == 60
    assert bridge._config.todo_tasks[0].due_date == "2026-12-20"

    # 4. Replacer puis marquer Terminé -> ne revient pas dans la liste
    res2 = bridge.assign_task_to_free_slot(
        bridge._config.todo_tasks[0].model_dump(mode="json"),
        _dt(2026, 12, 11, 14, 0).isoformat(),
        _dt(2026, 12, 11, 15, 30).isoformat(),
        60,
    )
    ev2_id = res2["data"]["placed_event"]["id"]
    done_res = bridge.complete_placed_task(ev2_id)
    assert done_res["ok"] is True
    assert len(bridge._config.todo_tasks) == 0
    assert len(bridge._config.local_confirmed_events) == 0

    # 5. Refuser une proposition IA -> la supprime et remet la tâche en attente
    prop = ValidatedProposedEvent(
        id="prop-ai-1",
        title="Relire les notes",
        start=_dt(2026, 12, 12, 10, 0),
        end=_dt(2026, 12, 12, 10, 45),
        slot_id="slot-1",
        original_task="Relire les notes",
        task_id="task-ai-1",
        rationale="Créneau calme.",
    )
    bridge._proposals = [prop]
    rej_res = bridge.reject_proposal("prop-ai-1")
    assert rej_res["ok"] is True
    assert len(bridge._proposals) == 0
    assert any(t.id == "task-ai-1" and t.raw_text == "Relire les notes" for t in bridge._config.todo_tasks)


def test_postpone_confirmed_event_moves_in_place_without_duplicate_and_respects_deadline(tmp_path: Path) -> None:
    """Reporter un bloc confirmé le DÉPLACE sur place (0 doublon, reste confirmé), respecte la deadline et le libellé futur/passé."""
    bridge = _make_bridge(tmp_path)
    # Fixe une date future pour éviter que le créneau soit considéré comme passé
    future_day = (datetime.now(TZ) + timedelta(days=2)).date()
    orig_start = datetime(future_day.year, future_day.month, future_day.day, 13, 30, tzinfo=TZ)
    orig_end = orig_start + timedelta(minutes=60)

    ev = LocalConfirmedEvent(
        id="local-move-1",
        title="Travailler le projet",
        start_iso=orig_start.isoformat(),
        end_iso=orig_end.isoformat(),
        task_id="task-move-1",
        original_task_text="Travailler le projet",
        original_duration_minutes=60,
        original_due_date=(future_day + timedelta(days=2)).isoformat(),
    )
    bridge._config.local_confirmed_events = [ev]
    bridge._config_manager.save(bridge._config)

    # 1. Report automatique (Prochain créneau compatible) : déplace le même bloc, 0 doublon, 0 proposition IA
    res = bridge.postpone_task("local-move-1", "local_confirmed")
    assert res["ok"] is True
    d = res["data"]
    assert d["moved_id"] == "local-move-1"
    assert d["moved_kind"] == "event"
    assert len(bridge._config.local_confirmed_events) == 1
    assert len(bridge._proposals) == 0
    moved = bridge._config.local_confirmed_events[0]
    assert moved.id == "local-move-1"
    assert datetime.fromisoformat(moved.start_iso) >= orig_end
    # Créneau futur -> PAS "créneau manqué", mais "Reporté depuis ..."
    assert "créneau manqué" not in moved.description.lower()
    assert "reporté depuis" in moved.description.lower()

    # 2. Report manuel ("Choisir…") vers un créneau précis
    chosen_start = orig_start + timedelta(hours=3)
    res_choose = bridge.postpone_task("local-move-1", "local_confirmed", None, chosen_start.isoformat())
    assert res_choose["ok"] is True
    assert len(bridge._config.local_confirmed_events) == 1
    assert datetime.fromisoformat(bridge._config.local_confirmed_events[0].start_iso) == chosen_start

    # 3. Respect strict de l'échéance : si la deadline est dépassée, refuse sans déplacer
    tight_ev = LocalConfirmedEvent(
        id="local-tight-1",
        title="Rendre le devoir",
        start_iso=orig_start.isoformat(),
        end_iso=orig_end.isoformat(),
        original_due_date=future_day.isoformat(),
    )
    # Bloque tout le reste de la journée après orig_end
    blocker = CalendarEvent(
        id="blk-1",
        title="Cours bloquant",
        start=orig_end,
        end=datetime(future_day.year, future_day.month, future_day.day, 23, 0, tzinfo=TZ),
        source="ics_timetable",
    )
    bridge._events = [blocker]
    bridge._config.local_confirmed_events = [tight_ev]
    bridge._config_manager.save(bridge._config)

    res_fail = bridge.postpone_task("local-tight-1", "local_confirmed")
    assert res_fail["ok"] is False
    assert "échéance" in res_fail["error"].lower()
    # L'événement n'a pas été déplacé
    assert datetime.fromisoformat(bridge._config.local_confirmed_events[0].start_iso) == orig_start


def test_postpone_wording_missed_only_when_slot_is_in_past() -> None:
    """'créneau manqué' n'apparaît que si le créneau est effectivement passé (end <= now)."""
    cfg = AppConfig(
        transport=TransportConfig(enabled=False),
        constraints=ConstraintsConfig(commute_minutes=0, sleep_enabled=False, lunch_enabled=False, dinner_enabled=False),
    )

    # Créneau dans le futur : now = 10:00, créneau = 13:45–14:15
    ev_future, _ = postpone_proposed_event(
        title="Valrob",
        original_task="Valrob",
        duration_minutes=30,
        missed_start=_dt(2026, 12, 10, 13, 45),
        missed_end=_dt(2026, 12, 10, 14, 15),
        existing_events=[],
        other_proposals=[],
        config=cfg,
        now=_dt(2026, 12, 10, 10, 0),
    )
    assert ev_future is not None
    assert "créneau manqué" not in ev_future.description.lower()
    assert "reporté depuis" in ev_future.description.lower()

    # Créneau dans le passé : now = 15:00, créneau = 13:45–14:15
    ev_past, _ = postpone_proposed_event(
        title="Valrob",
        original_task="Valrob",
        duration_minutes=30,
        missed_start=_dt(2026, 12, 10, 13, 45),
        missed_end=_dt(2026, 12, 10, 14, 15),
        existing_events=[],
        other_proposals=[],
        config=cfg,
        now=_dt(2026, 12, 10, 15, 0),
    )
    assert ev_past is not None
    assert "créneau manqué" in ev_past.description.lower()


def test_postpone_to_shorter_following_free_slot_frees_old_slot_without_missed_wording(tmp_path: Path) -> None:
    """Cas Chloé : déplacer '16:00–18:00 · faire cv' vers '18:00–19:30' (1h30) ou '20:30–21:30' (1h) fonctionne sur place."""
    bridge = _make_bridge(tmp_path)
    future_day = (datetime.now(TZ) + timedelta(days=2)).date()
    orig_start = datetime(future_day.year, future_day.month, future_day.day, 16, 0, tzinfo=TZ)
    orig_end = datetime(future_day.year, future_day.month, future_day.day, 18, 0, tzinfo=TZ)

    # Dîner ou événement bloquant 19:30–20:30 pour reproduire exactement les trous 18:00–19:30 (1h30) et 20:30–21:30 (1h)
    dinner_blocker = CalendarEvent(
        id="dinner-blk",
        title="Dîner",
        start=datetime(future_day.year, future_day.month, future_day.day, 19, 30, tzinfo=TZ),
        end=datetime(future_day.year, future_day.month, future_day.day, 20, 30, tzinfo=TZ),
        source="google_personal",
    )
    ev = LocalConfirmedEvent(
        id="local-cv-1",
        title="faire cv",
        start_iso=orig_start.isoformat(),
        end_iso=orig_end.isoformat(),
        task_id="task-cv-1",
        original_task_text="faire cv",
        original_duration_minutes=120,
        placed_minutes=120,
    )
    bridge._has_synced_once = True
    bridge._events = [dinner_blocker]
    bridge._config.local_confirmed_events = [ev]
    bridge._config_manager.save(bridge._config)

    # 1. Déplacement vers 18:00–19:30 (1h30) : s'ajuste proprement à 90 min, 0 doublon, pas de faux "créneau manqué"
    slot_1800 = datetime(future_day.year, future_day.month, future_day.day, 18, 0, tzinfo=TZ)
    res1 = bridge.postpone_task("local-cv-1", "local_confirmed", None, slot_1800.isoformat())
    assert res1["ok"] is True
    assert len(bridge._config.local_confirmed_events) == 1
    moved1 = bridge._config.local_confirmed_events[0]
    assert moved1.id == "local-cv-1"
    assert datetime.fromisoformat(moved1.start_iso) == slot_1800
    assert datetime.fromisoformat(moved1.end_iso) == datetime(future_day.year, future_day.month, future_day.day, 19, 30, tzinfo=TZ)
    assert "créneau manqué" not in moved1.description.lower()
    assert "reporté depuis" in moved1.description.lower()

    # L'ancien créneau 16:00–18:00 est bien redevenu libre dans l'agenda recalculé
    agenda_gaps = res1["data"]["agenda"]["upcoming_free_slots"]
    assert any(
        datetime.fromisoformat(g["start_iso"]) <= orig_start and datetime.fromisoformat(g["end_iso"]) >= orig_end
        for g in agenda_gaps
    )

    # 2. Déplacement vers 20:30–21:30 (1h)
    slot_2030 = datetime(future_day.year, future_day.month, future_day.day, 20, 30, tzinfo=TZ)
    res2 = bridge.postpone_task("local-cv-1", "local_confirmed", None, slot_2030.isoformat())
    assert res2["ok"] is True
    assert len(bridge._config.local_confirmed_events) == 1
    moved2 = bridge._config.local_confirmed_events[0]
    assert datetime.fromisoformat(moved2.start_iso) == slot_2030
    assert datetime.fromisoformat(moved2.end_iso) == datetime(future_day.year, future_day.month, future_day.day, 21, 30, tzinfo=TZ)


def test_free_placement_allows_user_duration_without_forced_split(tmp_path: Path) -> None:
    """Avec allow_overflow=True, la durée choisie librement par Chloé est placée sans découpage imposé."""
    bridge = _make_bridge(tmp_path)
    task = TaskInput(
        id="task-free-1",
        raw_text="faire cv",
        duration_minutes=120,
        status="pending",
    )
    bridge._config.todo_tasks = [task]
    bridge._config_manager.save(bridge._config)

    res = bridge.assign_task_to_free_slot(
        task.model_dump(mode="json"),
        _dt(2026, 12, 10, 18, 0).isoformat(),
        _dt(2026, 12, 10, 19, 30).isoformat(),
        120,
        True,
    )
    assert res["ok"] is True
    assert res["data"]["placed_minutes"] == 120
    assert res["data"]["remaining_minutes"] == 0
    assert len(bridge._config.todo_tasks) == 0
    assert len(bridge._config.local_confirmed_events) == 1
    placed = bridge._config.local_confirmed_events[0]
    assert datetime.fromisoformat(placed.start_iso) == _dt(2026, 12, 10, 18, 0)
    assert datetime.fromisoformat(placed.end_iso) == _dt(2026, 12, 10, 20, 0)


def test_groceries_and_appointments_accept_free_store_actions_and_unrestricted_text(tmp_path: Path) -> None:
    """Courses & RDV acceptent un magasin libre, une action libre, et des notes/durées sans restriction artificielle."""
    bridge = _make_bridge(tmp_path)

    g_res = bridge.save_grocery_items(
        [
            {"name": "Récupérer colis Vinted + piles AAA", "store": "Action", "quantity": "rayon caisse"},
            {"name": "Déposer ordonnance", "store": "Pharmacie du centre", "quantity": ""},
        ]
    )
    assert g_res["ok"] is True
    saved_items = g_res["data"]["grocery_items"]
    assert len(saved_items) == 2
    assert saved_items[0]["store"] == "Action"
    assert saved_items[0]["name"] == "Récupérer colis Vinted + piles AAA"
    assert saved_items[1]["store"] == "Pharmacie du centre"

    appt_res = bridge.save_appointment_requests(
        [
            {
                "title": "Retrait lunettes",
                "provider_name": "Opticien centre",
                "booking_url": "appeler le 03 27 00 00 00",
                "duration_minutes": 10,
            }
        ]
    )
    assert appt_res["ok"] is True
    assert appt_res["data"]["appointment_requests"][0]["duration_minutes"] == 10
    assert appt_res["data"]["appointment_requests"][0]["booking_url"] == "appeler le 03 27 00 00 00"
