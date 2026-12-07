"""Tests de la validation locale autonome (sans Google Calendar) et du placement direct en créneau libre."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from src.config_manager import ConfigManager
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge


def _make_disconnected_bridge(tmp_path: Path) -> tuple[SmartPlannerBridge, MagicMock]:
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
    return bridge, google_mock


def test_local_proposal_validation_without_google_calendar_and_proposed_status(tmp_path: Path) -> None:
    bridge, google_mock = _make_disconnected_bridge(tmp_path)

    # 1. Générer une proposition en local (Google non connecté)
    gen_resp = bridge.generate_proposal_local([{"raw_text": "Réviser l'automatique 45 min"}])
    assert gen_resp["ok"] is True
    props = gen_resp["data"]["proposed_events"]
    assert len(props) == 1
    prop_id = props[0]["id"]

    # Tant qu'elle n'est pas validée, elle apparaît avec status="proposed" dans l'agenda
    upcoming_before = gen_resp["data"]["agenda"]["upcoming_14d_events"]
    prop_in_agenda = next((e for e in upcoming_before if "automatique" in e["title"].lower()), None)
    assert prop_in_agenda is not None
    assert prop_in_agenda["status"] == "proposed"

    # 2. Valider localement SANS Google Calendar -> doit réussir immédiatement en status="confirmed"
    conf_resp = bridge.confirm_proposals([prop_id])
    assert conf_resp["ok"] is True
    assert conf_resp["data"]["synced_google"] is False
    assert conf_resp["data"]["status"] == "confirmed"
    assert conf_resp["data"]["confirmed_count"] == 1
    assert conf_resp["data"]["remaining_proposals"] == []
    google_mock.create_events_batch.assert_not_called()

    # Le créneau figure désormais dans le planning local en statut "confirmed"
    upcoming_after = conf_resp["data"]["agenda"]["upcoming_14d_events"]
    confirmed_in_agenda = next((e for e in upcoming_after if "automatique" in e["title"].lower()), None)
    assert confirmed_in_agenda is not None
    assert confirmed_in_agenda["status"] == "confirmed"

    # 3. Persistance vérifiée après rechargement complet depuis config.json
    reloaded_bridge, _ = _make_disconnected_bridge(tmp_path)
    init_resp = reloaded_bridge.get_initial_state(fast_boot=True)
    assert init_resp["ok"] is True
    reloaded_upcoming = init_resp["data"]["agenda"]["upcoming_14d_events"]
    assert any("automatique" in e["title"].lower() and e["status"] == "confirmed" for e in reloaded_upcoming)


def test_assign_task_directly_to_clickable_free_slot(tmp_path: Path) -> None:
    bridge, google_mock = _make_disconnected_bridge(tmp_path)

    # Enregistrer 2 tâches dont une de 30 min par défaut
    save_resp = bridge.save_todo_tasks(
        [
            {"raw_text": "Fiche synthèse optique"},
            {"raw_text": "Projet long robotique", "duration_minutes": 180},
        ]
    )
    assert save_resp["ok"] is True
    short_task = save_resp["data"]["todo_tasks"][0]

    # Vérifier que le payload agenda expose bien `next_free_slot` et `free_slots` sur les jours de la semaine
    init_resp = bridge.get_initial_state(fast_boot=True)
    assert init_resp["ok"] is True
    agenda = init_resp["data"]["agenda"]
    next_slot = agenda["next_free_slot"]
    assert next_slot is not None
    assert next_slot["duration_minutes"] >= 20
    assert any(len(day.get("free_slots", [])) > 0 for day in agenda["days"])

    # Placer la tâche en 1 clic sur ce créneau libre
    assign_resp = bridge.assign_task_to_free_slot(
        short_task,
        next_slot["start_iso"],
        next_slot["end_iso"],
    )
    assert assign_resp["ok"] is True
    assert assign_resp["data"]["status"] == "confirmed"
    assert assign_resp["data"]["synced_google"] is False
    google_mock.create_events_batch.assert_not_called()

    # La tâche placée est retirée de todo_tasks et présente en statut confirmé dans l'agenda
    remaining_titles = [t["raw_text"] for t in assign_resp["data"]["todo_tasks"]]
    assert "Fiche synthèse optique" not in remaining_titles
    assert "Projet long robotique" in remaining_titles

    placed_in_agenda = next(
        (e for e in assign_resp["data"]["agenda"]["upcoming_14d_events"] if "optique" in e["title"].lower()),
        None,
    )
    assert placed_in_agenda is not None
    assert placed_in_agenda["status"] == "confirmed"
