"""Tests de la checklist quotidienne d'habitudes (Matin/Midi/Soir + reset auto) et des rayons courses."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from src.config_manager import ConfigManager
from src.models import GroceryItemInput, RoutineHabit, classify_grocery_aisle
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge


def _make_bridge(tmp_path: Path) -> SmartPlannerBridge:
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    return SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )


def test_habits_time_slots_daily_reset_and_weekly_regularity(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)
    today = date.today()
    yesterday = today - timedelta(days=1)

    # Enregistrer 3 habitudes : Matin, Midi, Soir avec une complétion d'hier
    res = bridge.save_routines(
        [
            {"title": "Étirements", "time_slot": "matin", "completions": {yesterday.isoformat(): True}},
            {"title": "Boire 1L d'eau", "time_slot": "midi", "completions": {}},
            {"title": "Lire 15 min", "time_slot": "soir", "completions": {}},
        ]
    )
    assert res["ok"] is True
    routines = res["data"]["routines"]
    assert [r["time_slot"] for r in routines] == ["morning", "noon", "evening"]
    assert all(r["checked_today"] is False for r in routines)

    # Simuler un ancien last_reset_date d'hier avec checked_today=True -> reset auto au chargement
    cfg_mgr = bridge._config_manager
    old_cfg = cfg_mgr.load()
    stale_routines = [r.model_copy(update={"checked_today": True}) for r in old_cfg.routines]
    cfg_mgr.save(old_cfg.model_copy(update={"routines": stale_routines, "last_reset_date": yesterday.isoformat()}))
    bridge._config = cfg_mgr.load()

    init_resp = bridge.get_initial_state(fast_boot=True)
    assert init_resp["ok"] is True
    assert init_resp["data"]["last_reset_date"] == today.isoformat()
    assert all(r["checked_today"] is False for r in init_resp["data"]["routines"])

    # Cocher en 1 clic sans passer de date -> coche aujourd'hui et met à jour la régularité semaine
    morning_id = init_resp["data"]["routines"][0]["id"]
    toggle_resp = bridge.toggle_routine_completion(morning_id, "")
    assert toggle_resp["ok"] is True
    assert toggle_resp["data"]["completed"] is True
    updated_morning = next(r for r in toggle_resp["data"]["routines"] if r["id"] == morning_id)
    assert updated_morning["checked_today"] is True
    assert updated_morning["week_done"] >= 1
    assert updated_morning["week_target"] == 7


def test_grocery_aisle_classification_and_check_persistence(tmp_path: Path) -> None:
    assert classify_grocery_aisle("Lait demi-écrémé", "E.Leclerc Express") == "Frais"
    assert classify_grocery_aisle("Pâtes complètes", "E.Leclerc Express") == "Épicerie"
    assert classify_grocery_aisle("Dentifrice menthe", "E.Leclerc Express") == "Hygiène"
    assert classify_grocery_aisle("Piles AA", "Auchan") == "Autre"

    bridge = _make_bridge(tmp_path)
    save_resp = bridge.save_grocery_items(
        [
            {"name": "Tomates cerises", "store": "Otera", "quantity": "500 g"},
            {"name": "Riz basmati", "store": "E.Leclerc Express", "quantity": "1 kg"},
            {"name": "Shampoing doux", "store": "Auchan", "quantity": "1 flacon"},
        ]
    )
    assert save_resp["ok"] is True
    items = save_resp["data"]["grocery_items"]
    assert [it["aisle"] for it in items] == ["Frais", "Épicerie", "Hygiène"]
    assert all(it["checked"] is False for it in items)

    chk_resp = bridge.toggle_grocery_item_checked(items[0]["id"])
    assert chk_resp["ok"] is True
    assert chk_resp["data"]["checked"] is True
    assert chk_resp["data"]["grocery_items"][0]["checked"] is True
