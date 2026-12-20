"""Tests unitaires pour `TasksApiClient` et la synchro tâches dans `SmartPlannerBridge`."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from src.models import TaskInput
from src.services.tasks_api_client import TasksApiClient, merge_remote_tasks
from src.ui.bridge import SmartPlannerBridge


class _FakeTasksState:
    def __init__(self, expected_token: str = "secret-token") -> None:
        self.expected_token = expected_token
        self.tasks: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []


def _start_mock_api(state: _FakeTasksState) -> tuple[HTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not state.expected_token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {state.expected_token}":
                self._send_json(401, {"detail": "Unauthorized"})
                return False
            return True

        def _read_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            state.requests.append(("GET", self.path))
            if self.path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "tasks_count": len(state.tasks),
                        "auth_enabled": bool(state.expected_token),
                    },
                )
                return
            if self.path == "/tasks":
                if not self._check_auth():
                    return
                self._send_json(200, list(state.tasks.values()))
                return
            self._send_json(404, {"detail": "Not found"})

        def do_POST(self) -> None:
            state.requests.append(("POST", self.path))
            if self.path == "/tasks":
                if not self._check_auth():
                    return
                body = self._read_body()
                tid = body.get("id") or f"srv{len(state.tasks) + 1}"
                item = {
                    "id": tid,
                    "raw_text": body.get("raw_text") or body.get("title") or body.get("task"),
                    "title": body.get("raw_text") or body.get("title") or body.get("task"),
                    "description": body.get("description", ""),
                    "project": body.get("project", "Smart-Planner"),
                    "priority": body.get("priority", "P2"),
                    "importance": body.get("importance", "normal"),
                    "due_date": body.get("due_date"),
                    "completed": bool(body.get("completed", False)),
                    "status": body.get("status", "pending"),
                    "skipped": False,
                }
                state.tasks[tid] = item
                self._send_json(201, item)
                return
            self._send_json(404, {"detail": "Not found"})

        def do_PATCH(self) -> None:
            state.requests.append(("PATCH", self.path))
            if self.path.startswith("/tasks/"):
                if not self._check_auth():
                    return
                tid = self.path.split("/tasks/", 1)[1]
                if tid not in state.tasks:
                    self._send_json(404, {"detail": "Not found"})
                    return
                body = self._read_body()
                state.tasks[tid].update(body)
                self._send_json(200, state.tasks[tid])
                return
            self._send_json(404, {"detail": "Not found"})

        def do_DELETE(self) -> None:
            state.requests.append(("DELETE", self.path))
            if self.path.startswith("/tasks/"):
                if not self._check_auth():
                    return
                tid = self.path.split("/tasks/", 1)[1]
                state.tasks.pop(tid, None)
                self._send_json(200, {"ok": True, "deleted": tid})
                return
            self._send_json(404, {"detail": "Not found"})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_tasks_api_client_auth_and_crud() -> None:
    state = _FakeTasksState(expected_token="tok-123")
    server, url = _start_mock_api(state)
    try:
        bad_client = TasksApiClient(base_url=url, api_token="wrong-token", timeout=2.0)
        bad_health = bad_client.check_health()
        assert bad_health["available"] is True
        assert bad_health["auth_ok"] is False
        assert bad_client.list_tasks() is None

        client = TasksApiClient(base_url=url, api_token="tok-123", timeout=2.0)
        ok_health = client.check_health()
        assert ok_health["available"] is True
        assert ok_health["auth_ok"] is True

        t1 = TaskInput(id="aaa111", raw_text="Corriger DSP VoxRip", project="VoxRip", importance="high")
        sync1 = client.sync_diff([], [t1])
        assert sync1["synced"] is True
        assert sync1["created"] == 1
        assert "aaa111" in state.tasks

        t1_done = t1.model_copy(update={"completed": True, "status": "done"})
        sync2 = client.sync_diff([t1], [t1_done])
        assert sync2["synced"] is True
        assert sync2["updated"] == 1
        assert state.tasks["aaa111"]["completed"] is True

        sync3 = client.sync_diff([t1_done], [])
        assert sync3["synced"] is True
        assert sync3["deleted"] == 1
        assert "aaa111" not in state.tasks
    finally:
        server.shutdown()


def test_merge_remote_tasks_preserves_local_and_dedupes() -> None:
    local = [
        TaskInput(id="loc1", raw_text="Réviser le cours de signal", importance="normal"),
        TaskInput(id="loc2", raw_text="Tâche purement locale hors ligne", importance="low"),
    ]
    remote = [
        {"id": "srv1", "raw_text": "Reviser le cours de signal!", "priority": "P1", "project": "AssistantIA & École"},
        {"id": "srv2", "raw_text": "Nouvelle dictée iPhone", "priority": "P0", "project": "Smart-Planner"},
    ]
    merged = merge_remote_tasks(local, remote)
    texts = [t.raw_text for t in merged]
    assert len(merged) == 3
    assert "Tâche purement locale hors ligne" in texts
    assert "Nouvelle dictée iPhone" in texts
    # Le match normalisé remplace l'entrée locale par la version distante mise à jour
    matched = next(t for t in merged if t.id == "srv1")
    assert matched.importance == "high"
    assert matched.project == "AssistantIA & École"


def test_bridge_sync_with_mock_api_and_offline_fallback(tmp_path: Path) -> None:
    state = _FakeTasksState(expected_token="tok-xyz")
    state.tasks["iphone01"] = {
        "id": "iphone01",
        "raw_text": "Dictée iPhone arrivée via n8n",
        "project": "TubeRipper",
        "priority": "P1",
        "importance": "high",
        "completed": False,
        "status": "pending",
    }
    server, url = _start_mock_api(state)
    try:
        client = TasksApiClient(base_url=url, api_token="tok-xyz", timeout=2.0)
        bridge = SmartPlannerBridge(data_dir=tmp_path, tasks_api_client=client)

        init_res = bridge.get_initial_state(fast_boot=False)
        assert init_res["ok"] is True
        assert init_res["data"]["tasks_api_status"]["available"] is True
        todo_texts = [t["raw_text"] for t in init_res["data"]["config"]["todo_tasks"]]
        assert "Dictée iPhone arrivée via n8n" in todo_texts

        # Ajout d'une nouvelle tâche côté desktop -> poussée en POST vers l'API
        save_res = bridge.save_todo_tasks(
            [
                *init_res["data"]["config"]["todo_tasks"],
                {"id": "desk01", "raw_text": "Tâche créée sur desktop", "importance": "normal"},
            ]
        )
        assert save_res["ok"] is True
        assert save_res["data"]["tasks_api_sync"]["created"] == 1
        assert "desk01" in state.tasks
    finally:
        server.shutdown()

    # Test offline : le serveur est arrêté -> sauvegarde locale réussit sans crash
    offline_client = TasksApiClient(base_url="http://127.0.0.1:1", api_token="tok-xyz", timeout=0.5)
    offline_bridge = SmartPlannerBridge(data_dir=tmp_path / "offline", tasks_api_client=offline_client)

    init_off = offline_bridge.get_initial_state(fast_boot=False)
    assert init_off["ok"] is True
    assert init_off["data"]["tasks_api_status"]["available"] is False

    save_off = offline_bridge.save_todo_tasks([{"id": "off1", "raw_text": "Tâche hors ligne"}])
    assert save_off["ok"] is True
    assert len(save_off["data"]["todo_tasks"]) == 1
    assert save_off["data"]["todo_tasks"][0]["raw_text"] == "Tâche hors ligne"
