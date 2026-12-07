"""Tests de la boîte de réception mobile (tri IA / local + validation vers courses, agenda, tâches, idées)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.services.gemini_service import classify_mobile_capture_local
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _make_bridge(tmp_path: Path) -> SmartPlannerBridge:
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []
    google_mock.create_event.return_value = "gcal-mob-1"
    google_mock.delete_event.return_value = True

    ics_service = ICSService(data_dir=tmp_path)
    return SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ics_service,
    )


def test_classify_mobile_capture_local_all_four_categories() -> None:
    ref = datetime(2026, 12, 7, 10, 0, tzinfo=PARIS)  # Lundi 7 décembre 2026

    grocery = classify_mobile_capture_local("ajouter lait à la liste de courses", now=ref)
    assert grocery.kind == "grocery"
    assert grocery.title.lower() == "lait"
    assert grocery.source_label == "Mobile"

    event = classify_mobile_capture_local("dentiste jeudi 14h", now=ref)
    assert event.kind == "event"
    assert "dentiste" in event.title.lower()
    assert event.date_iso == "2026-12-10"
    assert event.start_time == "14:00"
    assert event.duration_minutes == 60

    task = classify_mobile_capture_local("réviser le TP d'optique avant vendredi", now=ref)
    assert task.kind == "task"
    assert "optique" in task.title.lower()
    assert task.due_date == "2026-12-11"
    assert task.duration_minutes == 90

    idea = classify_mobile_capture_local("idée cadeau anniversaire", now=ref)
    assert idea.kind == "idea"
    assert "cadeau anniversaire" in idea.title.lower()


def test_bridge_ingest_validate_and_dismiss_mobile_captures(tmp_path: Path) -> None:
    bridge = _make_bridge(tmp_path)

    # 1. Ingestion des 4 types de captures brutes
    r_groc = bridge.ingest_mobile_capture("ajouter 2L de lait à la liste de courses")
    assert r_groc["ok"] is True
    groc_id = r_groc["data"]["item"]["id"]
    assert r_groc["data"]["item"]["kind"] == "grocery"

    r_evt = bridge.ingest_mobile_capture("dentiste jeudi 14h")
    assert r_evt["ok"] is True
    evt_id = r_evt["data"]["item"]["id"]
    assert r_evt["data"]["item"]["kind"] == "event"

    r_task = bridge.ingest_mobile_capture("réviser le TP d'optique avant vendredi")
    assert r_task["ok"] is True
    task_id = r_task["data"]["item"]["id"]
    assert r_task["data"]["item"]["kind"] == "task"

    r_idea = bridge.ingest_mobile_capture("idée cadeau anniversaire")
    assert r_idea["ok"] is True
    idea_id = r_idea["data"]["item"]["id"]
    assert r_idea["data"]["item"]["kind"] == "idea"

    r_ignore = bridge.ingest_mobile_capture("idée à ignorer")
    assert r_ignore["ok"] is True
    ignore_id = r_ignore["data"]["item"]["id"]

    # 2. Ignorer une capture
    r_dis = bridge.dismiss_mobile_capture(ignore_id)
    assert r_dis["ok"] is True
    assert all(m["id"] != ignore_id for m in r_dis["data"]["mobile_inbox"])

    # 3. Valider vers Courses, Agenda, Tâches et Idées
    v_groc = bridge.validate_mobile_capture(groc_id)
    assert v_groc["ok"] is True
    assert v_groc["data"]["validated_kind"] == "grocery"
    assert any("lait" in g["name"].lower() for g in v_groc["data"]["grocery_items"])

    v_evt = bridge.validate_mobile_capture(evt_id)
    assert v_evt["ok"] is True
    assert v_evt["data"]["validated_kind"] == "event"
    assert v_evt["data"]["agenda"] is not None

    v_task = bridge.validate_mobile_capture(task_id)
    assert v_task["ok"] is True
    assert v_task["data"]["validated_kind"] == "task"
    assert any("optique" in t["raw_text"].lower() for t in v_task["data"]["todo_tasks"])

    v_idea = bridge.validate_mobile_capture(idea_id)
    assert v_idea["ok"] is True
    assert v_idea["data"]["validated_kind"] == "idea"
    assert any("cadeau anniversaire" in n["text"].lower() for n in v_idea["data"]["idea_notes"])
    assert v_idea["data"]["mobile_inbox"] == []
