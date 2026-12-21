"""Suite QA automatisée couvrant le client API tâches, le repli hors-ligne et la configuration AppConfig."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.models import AppConfig, LocalConfirmedEvent, TaskInput
from src.paths import get_log_file_path, setup_logging
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.services.tasks_api_client import TasksApiClient, merge_remote_tasks, normalize_tasks_api_url
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


class _MockServerState:
    def __init__(self, expected_token: str = "qa-secret-tok") -> None:
        self.expected_token = expected_token
        self.tasks: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.delay_seconds: float = 0.0
        self.force_status: int | None = None
        self.return_invalid_json: bool = False
        self.delete_404: bool = False
        self.flaky_mode: bool = False
        self._req_idx = 0


def _start_threaded_mock_api(state: _MockServerState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_raw(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

        def _send_json(self, code: int, payload: Any) -> None:
            self._send_raw(code, json.dumps(payload).encode("utf-8"))

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _pre_handle(self, method: str) -> dict[str, Any] | None:
            body = self._read_json() if method in ("POST", "PATCH") else None
            auth = self.headers.get("Authorization", "")
            state.calls.append({"method": method, "path": self.path, "auth": auth, "body": body})
            state._req_idx += 1

            if state.delay_seconds > 0:
                time.sleep(state.delay_seconds)

            if state.return_invalid_json:
                self._send_raw(200, b"{invalid-json-payload")
                return None

            if state.flaky_mode:
                mode = state._req_idx % 3
                if mode == 1:
                    self._send_json(500, {"detail": "Simulated 500"})
                    return None
                if mode == 2:
                    self._send_raw(200, b"{corrupted-json")
                    return None

            if state.force_status is not None:
                self._send_json(state.force_status, {"detail": f"Forced {state.force_status}"})
                return None

            return body if body is not None else {}

        def _check_auth(self) -> bool:
            if not state.expected_token:
                return True
            if self.headers.get("Authorization", "") != f"Bearer {state.expected_token}":
                self._send_json(401, {"detail": "Invalid Bearer token"})
                return False
            return True

        def do_GET(self) -> None:
            if self._pre_handle("GET") is None:
                return
            if self.path == "/health":
                self._send_json(
                    200,
                    {"status": "ok", "tasks_count": len(state.tasks), "auth_enabled": bool(state.expected_token)},
                )
                return
            if self.path == "/tasks":
                if not self._check_auth():
                    return
                self._send_json(200, list(state.tasks.values()))
                return
            self._send_json(404, {"detail": "Not found"})

        def do_POST(self) -> None:
            body = self._pre_handle("POST")
            if body is None:
                return
            if self.path == "/tasks":
                if not self._check_auth():
                    return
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
            body = self._pre_handle("PATCH")
            if body is None:
                return
            if self.path.startswith("/tasks/"):
                if not self._check_auth():
                    return
                tid = self.path.split("/tasks/", 1)[1]
                if tid not in state.tasks:
                    self._send_json(404, {"detail": "Not found"})
                    return
                state.tasks[tid].update(body)
                self._send_json(200, state.tasks[tid])
                return
            self._send_json(404, {"detail": "Not found"})

        def do_DELETE(self) -> None:
            if self._pre_handle("DELETE") is None:
                return
            if self.path.startswith("/tasks/"):
                if not self._check_auth():
                    return
                tid = self.path.split("/tasks/", 1)[1]
                if state.delete_404 or tid not in state.tasks:
                    self._send_json(404, {"detail": "Not found"})
                    return
                state.tasks.pop(tid, None)
                self._send_json(200, {"ok": True, "deleted": tid})
                return
            self._send_json(404, {"detail": "Not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _make_isolated_bridge(tmp_path: Path, client: TasksApiClient | None = None) -> SmartPlannerBridge:
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []
    return SmartPlannerBridge(
        data_dir=tmp_path,
        config_manager=ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env"),
        ics_service=ICSService(data_dir=tmp_path),
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
        tasks_api_client=client,
    )


def test_t36_check_health_ok_slow_and_invalid_dns() -> None:
    state = _MockServerState(expected_token="tok36")
    server, url = _start_threaded_mock_api(state)
    try:
        client = TasksApiClient(base_url=url, api_token="tok36")  # default timeout 2.5s
        res_ok = client.check_health()
        assert res_ok["available"] is True
        assert res_ok["auth_ok"] is True

        # Slow server (3s > 2.5s timeout)
        state.delay_seconds = 3.2
        t0 = time.monotonic()
        res_slow = client.check_health()
        elapsed = time.monotonic() - t0
        assert res_slow["available"] is False
        assert elapsed < 3.1

        # Invalid DNS
        bad_dns = TasksApiClient(base_url="http://nonexistent-qa-host.invalid:8090", api_token="tok36")
        t1 = time.monotonic()
        res_dns = bad_dns.check_health()
        elapsed_dns = time.monotonic() - t1
        assert res_dns["available"] is False
        assert elapsed_dns < 3.5
    finally:
        server.shutdown()


def test_t37_crud_headers_json_and_timeout() -> None:
    state = _MockServerState(expected_token="tok37")
    server, url = _start_threaded_mock_api(state)
    try:
        client = TasksApiClient(base_url=url, api_token="tok37")
        t = TaskInput(id="t37id", raw_text="QA_t37 task", project="__qa__", importance="high")

        created = client.create_task(t)
        assert created is not None and created["id"] == "t37id"
        listed = client.list_tasks()
        assert listed is not None and len(listed) == 1
        patched = client.patch_task("t37id", {"completed": True, "status": "done"})
        assert patched is not None and patched["completed"] is True
        deleted = client.delete_task("t37id")
        assert deleted is True

        assert len(state.calls) == 4
        for c in state.calls:
            assert c["auth"] == "Bearer tok37"

        # Timeout respected on list_tasks
        state.delay_seconds = 3.2
        t0 = time.monotonic()
        assert client.list_tasks() is None
        assert (time.monotonic() - t0) < 3.1
    finally:
        server.shutdown()


def test_t38_check_tasks_api_status_401_vs_offline(tmp_path: Path) -> None:
    state = _MockServerState(expected_token="right-tok")
    server, url = _start_threaded_mock_api(state)
    try:
        bridge = _make_isolated_bridge(tmp_path)
        res_401 = bridge.check_tasks_api_status(base_url=url, api_token="wrong-tok")
        assert res_401["ok"] is True
        assert res_401["data"]["available"] is True
        assert res_401["data"]["auth_ok"] is False
        assert "401" in res_401["data"]["error"] or "invalide" in res_401["data"]["error"].lower()

        res_off = bridge.check_tasks_api_status(base_url="http://127.0.0.1:1", api_token="right-tok")
        assert res_off["ok"] is True
        assert res_off["data"]["available"] is False
        assert res_off["data"]["auth_ok"] is False
    finally:
        server.shutdown()


def test_t39_offline_boot_loads_local_cache_non_blocking(tmp_path: Path) -> None:
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load()
    cfg = cfg.model_copy(
        update={"todo_tasks": [TaskInput(id="loc39", raw_text="QA_t39 tâche locale")]}
    )
    cfg_mgr.save(cfg)

    offline_client = TasksApiClient(base_url="http://127.0.0.1:1", api_token="tok", timeout=0.6)
    bridge = _make_isolated_bridge(tmp_path, client=offline_client)
    t0 = time.monotonic()
    res = bridge.get_initial_state(fast_boot=False)
    elapsed = time.monotonic() - t0
    assert res["ok"] is True
    assert elapsed < 3.0
    assert res["data"]["tasks_api_status"]["available"] is False
    texts = [t["raw_text"] for t in res["data"]["config"]["todo_tasks"]]
    assert "QA_t39 tâche locale" in texts


def test_t40_and_t41_merge_remote_and_push_local_only(tmp_path: Path) -> None:
    state = _MockServerState(expected_token="tok40")
    state.tasks = {
        "srv_new": {"id": "srv_new", "raw_text": "QA_t40 nouvelle distante", "project": "__qa__", "priority": "P1", "completed": False, "status": "pending"},
        "shared1": {"id": "shared1", "raw_text": "QA_t40 modifiée serveur", "project": "__qa__", "priority": "P1", "completed": False, "status": "pending"},
        "srv_norm": {"id": "srv_norm", "raw_text": "Réviser l'audio numérique !", "project": "__qa__", "priority": "P2", "completed": False, "status": "pending"},
    }
    server, url = _start_threaded_mock_api(state)
    try:
        cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
        cfg = cfg_mgr.load().model_copy(
            update={
                "todo_tasks": [
                    TaskInput(id="loc_only", raw_text="QA_t40 locale seule"),
                    TaskInput(id="shared1", raw_text="QA_t40 ancienne locale"),
                    TaskInput(id="loc_noid", raw_text="reviser l audio numerique"),
                ]
            }
        )
        cfg_mgr.save(cfg)

        client = TasksApiClient(base_url=url, api_token="tok40")
        bridge = _make_isolated_bridge(tmp_path, client=client)
        res = bridge.get_initial_state(fast_boot=False)
        assert res["ok"] is True
        todos = res["data"]["config"]["todo_tasks"]
        by_id = {t["id"]: t for t in todos}

        # T40: nouvelle distante ajoutée, locale seule conservée ET poussée, conflit résolu sans doublon
        assert "srv_new" in by_id
        assert "loc_only" in by_id
        assert "loc_only" in state.tasks  # poussée sur le serveur !
        assert by_id["shared1"]["raw_text"] == "QA_t40 modifiée serveur"

        # T41: même titre normalisé fusionné en une seule entrée
        norm_matches = [t for t in todos if "audio" in t["raw_text"].lower()]
        assert len(norm_matches) == 1
        assert norm_matches[0]["id"] == "srv_norm"
    finally:
        server.shutdown()


def test_t42_sync_diff_exact_call_counts() -> None:
    state = _MockServerState(expected_token="tok42")
    server, url = _start_threaded_mock_api(state)
    try:
        client = TasksApiClient(base_url=url, api_token="tok42")
        t1 = TaskInput(id="id1", raw_text="Tâche 1")
        t2 = TaskInput(id="id2", raw_text="Tâche 2")
        state.tasks["id1"] = {"id": "id1", "raw_text": "Tâche 1"}
        state.tasks["id2"] = {"id": "id2", "raw_text": "Tâche 2"}

        # Sans modification -> 0 appel
        state.calls.clear()
        r0 = client.sync_diff([t1, t2], [t1, t2])
        assert r0["synced"] is True
        assert len(state.calls) == 0

        # 1 ajout (t3), 1 modif (t1), 1 suppression (t2)
        t1_mod = t1.model_copy(update={"raw_text": "Tâche 1 modifiée"})
        t3 = TaskInput(id="id3", raw_text="Tâche 3")
        r1 = client.sync_diff([t1, t2], [t1_mod, t3])
        assert r1 == {"synced": True, "created": 1, "updated": 1, "deleted": 1, "errors": 0}
        methods = [c["method"] for c in state.calls]
        assert methods.count("POST") == 1
        assert methods.count("PATCH") == 1
        assert methods.count("DELETE") == 1
    finally:
        server.shutdown()


def test_t43_save_todo_tasks_online_offline_and_catchup(tmp_path: Path) -> None:
    state = _MockServerState(expected_token="tok43")
    server, url = _start_threaded_mock_api(state)
    try:
        client = TasksApiClient(base_url=url, api_token="tok43")
        bridge = _make_isolated_bridge(tmp_path, client=client)

        # Ajout
        r_add = bridge.save_todo_tasks([{"id": "a1", "raw_text": "QA_t43 A1"}])
        assert r_add["ok"] is True and "a1" in state.tasks
        # Modif
        r_mod = bridge.save_todo_tasks([{"id": "a1", "raw_text": "QA_t43 A1 mod"}])
        assert r_mod["ok"] is True and state.tasks["a1"]["raw_text"] == "QA_t43 A1 mod"
        # Suppression
        r_del = bridge.save_todo_tasks([])
        assert r_del["ok"] is True and "a1" not in state.tasks
    finally:
        server.shutdown()

    # Coupure réseau -> sauvegarde locale réussit sans exception
    bridge_off = _make_isolated_bridge(tmp_path, client=TasksApiClient(base_url="http://127.0.0.1:1", api_token="tok43", timeout=0.5))
    r_off = bridge_off.save_todo_tasks([{"id": "off43", "raw_text": "QA_t43 hors ligne"}])
    assert r_off["ok"] is True
    saved_cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert any(t["id"] == "off43" for t in saved_cfg["todo_tasks"])

    # Rattrapage au démarrage suivant
    state2 = _MockServerState(expected_token="tok43")
    server2, url2 = _start_threaded_mock_api(state2)
    try:
        bridge_re = _make_isolated_bridge(tmp_path, client=TasksApiClient(base_url=url2, api_token="tok43"))
        r_boot = bridge_re.get_initial_state(fast_boot=False)
        assert r_boot["ok"] is True
        assert "off43" in state2.tasks
    finally:
        server2.shutdown()


def test_t44_complete_placed_task_online_and_offline_catchup(tmp_path: Path) -> None:
    state = _MockServerState(expected_token="tok44")
    state.tasks["t_on"] = {"id": "t_on", "raw_text": "QA_t44 online", "completed": False, "status": "pending"}
    state.tasks["t_off"] = {"id": "t_off", "raw_text": "QA_t44 offline", "completed": False, "status": "pending"}
    server, url = _start_threaded_mock_api(state)
    try:
        now = datetime.now(PARIS).replace(minute=0, second=0, microsecond=0)
        cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
        cfg = cfg_mgr.load().model_copy(
            update={
                "todo_tasks": [
                    TaskInput(id="t_on", raw_text="QA_t44 online"),
                    TaskInput(id="t_off", raw_text="QA_t44 offline"),
                ],
                "local_confirmed_events": [
                    LocalConfirmedEvent(
                        id="ev_on",
                        task_id="t_on",
                        title="QA_t44 online",
                        start_iso=(now + timedelta(hours=1)).isoformat(),
                        end_iso=(now + timedelta(hours=2)).isoformat(),
                    ),
                    LocalConfirmedEvent(
                        id="ev_off",
                        task_id="t_off",
                        title="QA_t44 offline",
                        start_iso=(now + timedelta(hours=3)).isoformat(),
                        end_iso=(now + timedelta(hours=4)).isoformat(),
                    ),
                ],
            }
        )
        cfg_mgr.save(cfg)

        # 1. Online
        bridge_on = _make_isolated_bridge(tmp_path, client=TasksApiClient(base_url=url, api_token="tok44"))
        res_on = bridge_on.complete_placed_task("ev_on")
        assert res_on["ok"] is True
        assert state.tasks["t_on"]["completed"] is True

        # 2. Offline
        bridge_off = _make_isolated_bridge(tmp_path, client=TasksApiClient(base_url="http://127.0.0.1:1", api_token="tok44", timeout=0.5))
        res_off = bridge_off.complete_placed_task("ev_off")
        assert res_off["ok"] is True
        assert state.tasks["t_off"]["completed"] is False  # pas encore sync

        # 3. Reconnect -> rattrapage PATCH completed=true
        bridge_re = _make_isolated_bridge(tmp_path, client=TasksApiClient(base_url=url, api_token="tok44"))
        r_boot = bridge_re.get_initial_state(fast_boot=False)
        assert r_boot["ok"] is True
        assert state.tasks["t_off"]["completed"] is True
        re_t_off = next(t for t in r_boot["data"]["config"]["todo_tasks"] if t["id"] == "t_off")
        assert re_t_off["completed"] is True
    finally:
        server.shutdown()


def test_t45_promote_idea_to_task_single_post_same_id(tmp_path: Path) -> None:
    state = _MockServerState(expected_token="tok45")
    server, url = _start_threaded_mock_api(state)
    try:
        bridge = _make_isolated_bridge(tmp_path, client=TasksApiClient(base_url=url, api_token="tok45"))
        idea_res = bridge.add_idea_note("QA_t45 idée à promouvoir")
        assert idea_res["ok"] is True
        idea_id = idea_res["data"]["idea"]["id"]

        state.calls.clear()
        prom = bridge.promote_idea_to_task(idea_id)
        assert prom["ok"] is True
        task = prom["data"]["task"]
        posts = [c for c in state.calls if c["method"] == "POST"]
        assert len(posts) == 1
        assert task["id"] in state.tasks
        assert state.tasks[task["id"]]["raw_text"] == "QA_t45 idée à promouvoir"
    finally:
        server.shutdown()


def test_t46_flaky_server_resilience_atomic_config_and_delete_404(tmp_path: Path) -> None:
    state = _MockServerState(expected_token="tok46")
    state.flaky_mode = True
    server, url = _start_threaded_mock_api(state)
    try:
        client = TasksApiClient(base_url=url, api_token="tok46", timeout=1.0)
        bridge = _make_isolated_bridge(tmp_path, client=client)

        for i in range(6):
            res = bridge.save_todo_tasks([{"id": f"flaky{i}", "raw_text": f"QA_t46 #{i}"}])
            assert res["ok"] is True
            # config.json toujours un JSON valide
            parsed = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
            assert isinstance(parsed, dict)

        # Invalid JSON explicit
        state.flaky_mode = False
        state.return_invalid_json = True
        assert client.list_tasks() is None

        # DELETE returning 404 treated as success
        state.return_invalid_json = False
        state.delete_404 = True
        assert client.delete_task("missing_id") is True
    finally:
        server.shutdown()


def test_t50_no_markdown_backticks_around_api_token_in_index_html() -> None:
    html = Path("src/ui/web/index.html").read_text(encoding="utf-8")
    assert "`API_TOKEN`" not in html
    assert "API_TOKEN" in html


def test_t51_url_normalization_persistence_and_no_token_in_logs(tmp_path: Path) -> None:
    secret_tok = "QA_SUPER_SECRET_TOKEN_NEVER_LOG_51"
    assert normalize_tasks_api_url("  http://host:8090/  ") == "http://host:8090"
    assert normalize_tasks_api_url("  host:8090///  ") == "http://host:8090"
    assert normalize_tasks_api_url("   ") == ""

    logger = setup_logging(level=logging.DEBUG, data_dir=tmp_path)
    bridge1 = _make_isolated_bridge(tmp_path)
    res1 = bridge1.save_settings({"tasks_api_url": "  host:8090/  ", "tasks_api_token": secret_tok})
    assert res1["ok"] is True
    assert res1["data"]["config"]["tasks_api_url"] == "http://host:8090"

    # Redémarrage simulé
    bridge2 = _make_isolated_bridge(tmp_path)
    cfg2 = bridge2._config_manager.load(force_reload=True)
    assert cfg2.tasks_api_url == "http://host:8090"
    assert cfg2.tasks_api_token == secret_tok

    # Aucun token dans les logs
    for h in logger.handlers:
        h.flush()
    log_path = get_log_file_path(tmp_path)
    if log_path.is_file():
        assert secret_tok not in log_path.read_text(encoding="utf-8", errors="replace")


def test_t57_appconfig_defaults_empty() -> None:
    cfg = AppConfig()
    assert cfg.tasks_api_url == ""
    assert cfg.tasks_api_token == ""
