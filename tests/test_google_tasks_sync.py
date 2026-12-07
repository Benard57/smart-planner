"""Tests unitaires de la synchronisation Google Tasks (`GoogleTasksSync`) et des assets PWA `mobile/`."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.models import AppConfig, GroceryItemInput, RoutineHabit
from src.services.google_calendar import GoogleCalendarService
from src.services.google_tasks_sync import (
    GROCERIES_LIST_TITLE,
    HABITS_LIST_TITLE,
    INBOX_LIST_TITLE,
    GoogleTasksSync,
)
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


class _FakeExecute:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def execute(self) -> Any:
        return self._payload


class _FakeTasksService:
    """Stub en mémoire fidèle à Google Tasks API v1 (`tasklists` + `tasks`)."""

    def __init__(self) -> None:
        self._lists: list[dict[str, str]] = []
        self._tasks: dict[str, list[dict[str, Any]]] = {}
        self._seq = 1

    def _next_id(self, prefix: str) -> str:
        val = f"{prefix}-{self._seq}"
        self._seq += 1
        return val

    def seed_list(self, title: str, tasks: list[dict[str, Any]] | None = None) -> str:
        lid = self._next_id("list")
        self._lists.append({"id": lid, "title": title})
        self._tasks[lid] = list(tasks or [])
        return lid

    def tasklists(self) -> Any:
        parent = self

        class _TasklistsAPI:
            def list(self, **kwargs: Any) -> _FakeExecute:
                return _FakeExecute({"items": list(parent._lists)})

            def insert(self, body: dict[str, Any]) -> _FakeExecute:
                lid = parent._next_id("list")
                item = {"id": lid, "title": body["title"]}
                parent._lists.append(item)
                parent._tasks[lid] = []
                return _FakeExecute(item)

        return _TasklistsAPI()

    def tasks(self) -> Any:
        parent = self

        class _TasksAPI:
            def list(self, tasklist: str, **kwargs: Any) -> _FakeExecute:
                return _FakeExecute({"items": list(parent._tasks.get(tasklist, []))})

            def insert(self, tasklist: str, body: dict[str, Any]) -> _FakeExecute:
                tid = parent._next_id("task")
                entry = {"id": tid, **body}
                parent._tasks.setdefault(tasklist, []).append(entry)
                return _FakeExecute(entry)

            def patch(self, tasklist: str, task: str, body: dict[str, Any]) -> _FakeExecute:
                for idx, existing in enumerate(parent._tasks.get(tasklist, [])):
                    if existing.get("id") == task:
                        updated = {**existing, **body}
                        parent._tasks[tasklist][idx] = updated
                        return _FakeExecute(updated)
                return _FakeExecute({})

        return _TasksAPI()


def test_google_tasks_sync_creates_lists_and_syncs_inbox_habits_groceries() -> None:
    fake_api = _FakeTasksService()
    ref_now = datetime(2026, 12, 7, 10, 0, tzinfo=PARIS)
    today_iso = ref_now.date().isoformat()

    # Pré-remplir la liste Inbox avec 2 captures mobiles, laisser Habitudes & Courses se créer automatiquement
    inbox_id = fake_api.seed_list(
        INBOX_LIST_TITLE,
        [
            {"id": "mob-t1", "title": "ajouter lait à la liste de courses", "status": "needsAction"},
            {"id": "mob-t2", "title": "dentiste jeudi 14h", "status": "needsAction"},
        ],
    )
    habits_id = fake_api.seed_list(
        HABITS_LIST_TITLE,
        [
            {
                "id": "hab-remote-1",
                "title": "Étirements",
                "status": "completed",
                "notes": json.dumps({"time_slot": "morning", "date": today_iso}),
            },
        ],
    )
    groceries_id = fake_api.seed_list(
        GROCERIES_LIST_TITLE,
        [
            {
                "id": "groc-remote-1",
                "title": "Shampoing doux",
                "status": "completed",
                "notes": json.dumps({"store": "Auchan", "aisle": "Hygiène"}),
            },
        ],
    )

    sync = GoogleTasksSync(service=fake_api)
    cfg = AppConfig(
        routines=[
            RoutineHabit(title="Étirements", time_slot="morning"),
            RoutineHabit(title="Lire 15 min", time_slot="evening"),
        ],
        grocery_items=[
            GroceryItemInput(name="Pâtes complètes", store="E.Leclerc Express", quantity="500 g"),
        ],
    )

    result = sync.sync_all(cfg, now=ref_now)
    assert result["imported_inbox_count"] == 2
    assert len(result["mobile_inbox"]) == 2
    kinds = {m.kind for m in result["mobile_inbox"]}
    assert kinds == {"grocery", "event"}

    # Les 2 captures Inbox ont été marquées completed côté Google Tasks
    assert all(t["status"] == "completed" for t in fake_api._tasks[inbox_id])

    # Habitudes : "Étirements" a récupéré la coche mobile du jour, "Lire 15 min" a été poussé vers Google Tasks
    etirements = next(h for h in result["routines"] if h.title == "Étirements")
    assert etirements.checked_today is True
    assert etirements.completions.get(today_iso) is True
    assert any(t["title"] == "Lire 15 min" for t in fake_api._tasks[habits_id])

    # Courses : "Shampoing doux" importé coché (Hygiène), "Pâtes complètes" poussé vers Google Tasks
    shampoing = next(g for g in result["grocery_items"] if g.name == "Shampoing doux")
    assert shampoing.checked is True
    assert shampoing.aisle == "Hygiène"
    assert any(t["title"] == "Pâtes complètes" for t in fake_api._tasks[groceries_id])


def test_bridge_refresh_runs_google_tasks_sync_automatically(tmp_path: Path) -> None:
    fake_api = _FakeTasksService()
    fake_api.seed_list(
        INBOX_LIST_TITLE,
        [{"id": "mob-bridge-1", "title": "idée cadeau anniversaire", "status": "needsAction"}],
    )

    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg_mgr.save(cfg_mgr.load().model_copy(update={"gemini_api_key": ""}))

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
        tasks_sync=GoogleTasksSync(service=fake_api),
    )

    resp = bridge.refresh_agenda()
    assert resp["ok"] is True
    mobile_inbox = resp["data"]["mobile_inbox"]
    assert len(mobile_inbox) == 1
    assert mobile_inbox[0]["kind"] == "idea"
    assert "cadeau anniversaire" in mobile_inbox[0]["title"].lower()


def test_mobile_pwa_assets_exist_and_have_exact_three_tabs() -> None:
    root = Path(__file__).resolve().parents[1] / "mobile"
    for filename in ("index.html", "app.js", "styles.css", "manifest.json", "sw.js", "icon.svg"):
        assert (root / filename).is_file(), f"Fichier PWA manquant : {filename}"

    html = (root / "index.html").read_text(encoding="utf-8")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert 'data-tab="capture"' in html
    assert 'data-tab="habits"' in html
    assert 'data-tab="groceries"' in html
    assert html.count('role="tab"') == 3
