"""Tests unitaires et d'intégration du provider / fallback IA local Ollama."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import requests

from src.config_manager import ConfigManager
from src.core.fr_parser import classify_gemini_fallback_reason
from src.core.scheduler import generate_schedule_proposal
from src.models import (
    AppConfig,
    CalendarEvent,
    EventSource,
    OllamaConfig,
    ScheduleProposal,
    TaskInput,
)
from src.profiles import build_profile_config
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.services.ollama_service import (
    OllamaClient,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    normalize_ollama_base_url,
)
from src.ui.app import get_web_index_path
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


class _FakeHttpResponse:
    def __init__(self, status_code: int = 200, payload: object = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _valid_schedule_json(start_iso: str, end_iso: str, slot_id: str = "S1") -> str:
    return json.dumps(
        {
            "proposed_events": [
                {
                    "title": "Réviser l'examen d'algorithmes",
                    "description": "Session ciblée d'exercices.",
                    "start_iso": start_iso,
                    "end_iso": end_iso,
                    "slot_id": slot_id,
                    "original_task": "Réviser l'examen d'algorithmes 1h",
                    "rationale": "Placé sur un créneau calme de l'après-midi.",
                    "category": "etudes",
                }
            ],
            "unscheduled_tasks": [],
            "assistant_summary": "Ta révision est calée cet après-midi.",
        },
        ensure_ascii=False,
    )


def test_ollama_health_check_available_missing_model_and_errors() -> None:
    assert normalize_ollama_base_url("127.0.0.1:11434/") == "http://127.0.0.1:11434"

    # 1. Serveur actif + modèle installé
    client_ok = OllamaClient(
        base_url="http://127.0.0.1:11434/",
        model="qwen2.5:7b",
        get_fn=lambda url, timeout: _FakeHttpResponse(
            200, {"models": [{"name": "qwen2.5:7b"}, {"name": "llama3.1:8b"}]}
        ),
    )
    h_ok = client_ok.check_health()
    assert h_ok["available"] is True
    assert h_ok["model_installed"] is True
    assert h_ok["error"] is None
    assert "qwen2.5:7b" in h_ok["models"]

    # 2. Serveur actif mais modèle demandé absent
    client_missing = OllamaClient(
        model="qwen2.5:14b",
        get_fn=lambda url, timeout: _FakeHttpResponse(200, {"models": [{"name": "qwen2.5:7b"}]}),
    )
    h_miss = client_missing.check_health()
    assert h_miss["available"] is True
    assert h_miss["model_installed"] is False
    assert "ollama pull qwen2.5:14b" in (h_miss["error"] or "")

    # 3. Serveur arrêté (ConnectionError)
    def _raise_conn(*_a: object, **_kw: object) -> None:
        raise requests.ConnectionError("Connection refused")

    h_down = OllamaClient(get_fn=_raise_conn).check_health()
    assert h_down["available"] is False
    assert h_down["model_installed"] is False

    # 4. Timeout réseau
    def _raise_timeout(*_a: object, **_kw: object) -> None:
        raise requests.Timeout("Read timed out")

    h_to = OllamaClient(get_fn=_raise_timeout).check_health()
    assert h_to["available"] is False


def test_ollama_structured_json_validation_fences_timeout_and_malformed() -> None:
    good_json = _valid_schedule_json("2026-12-10T14:00:00+01:00", "2026-12-10T15:00:00+01:00")
    captured_payload: dict[str, object] = {}

    def _post_fenced(url: str, json: dict[str, object], timeout: object) -> _FakeHttpResponse:
        captured_payload["url"] = url
        captured_payload["body"] = json
        captured_payload["timeout"] = timeout
        return _FakeHttpResponse(200, {"message": {"role": "assistant", "content": f"```json\n{good_json}\n```"}})

    client = OllamaClient(model="qwen2.5:7b", timeout_seconds=15.0, post_fn=_post_fenced)
    out = client.generate_structured_json(
        system_instruction="sys",
        prompt="usr",
        schema_cls=ScheduleProposal,
    )
    assert ScheduleProposal.model_validate_json(out).proposed_events[0].slot_id == "S1"
    assert captured_payload["url"] == "http://127.0.0.1:11434/api/chat"
    assert captured_payload["body"]["stream"] is False  # type: ignore[index]
    assert isinstance(captured_payload["body"]["format"], dict)  # type: ignore[index]

    # Réponse non-JSON
    bad_text_client = OllamaClient(
        post_fn=lambda *_a, **_kw: _FakeHttpResponse(200, {"message": {"content": "Je propose demain à 14h !"}})
    )
    with pytest.raises(OllamaResponseError):
        bad_text_client.generate_structured_json(
            system_instruction="sys", prompt="usr", schema_cls=ScheduleProposal
        )

    # JSON syntaxiquement valide mais violant le schéma Pydantic (champs requis manquants / type invalide)
    bad_schema_json = json.dumps({"proposed_events": [{"title": ""}], "unscheduled_tasks": "invalid"})
    bad_schema_client = OllamaClient(
        post_fn=lambda *_a, **_kw: _FakeHttpResponse(200, {"message": {"content": bad_schema_json}})
    )
    with pytest.raises(OllamaResponseError):
        bad_schema_client.generate_structured_json(
            system_instruction="sys", prompt="usr", schema_cls=ScheduleProposal
        )

    # Timeout
    def _post_timeout(*_a: object, **_kw: object) -> None:
        raise requests.Timeout("timed out")

    with pytest.raises(OllamaTimeoutError):
        OllamaClient(post_fn=_post_timeout).generate_structured_json(
            system_instruction="sys", prompt="usr", schema_cls=ScheduleProposal
        )

    # Serveur indisponible
    def _post_down(*_a: object, **_kw: object) -> None:
        raise requests.ConnectionError("refused")

    with pytest.raises(OllamaUnavailableError):
        OllamaClient(post_fn=_post_down).generate_structured_json(
            system_instruction="sys", prompt="usr", schema_cls=ScheduleProposal
        )

    # Annulation immédiate avant appel HTTP
    called = {"count": 0}

    def _never_called(*_a: object, **_kw: object) -> _FakeHttpResponse:
        called["count"] += 1
        return _FakeHttpResponse(200, {})

    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(OllamaResponseError):
        OllamaClient(post_fn=_never_called).generate_structured_json(
            system_instruction="sys",
            prompt="usr",
            schema_cls=ScheduleProposal,
            cancel_event=cancel_ev,
        )
    assert called["count"] == 0


def test_scheduler_with_ollama_keeps_deterministic_guardrails_master_and_fallbacks_cleanly() -> None:
    """Le moteur déterministe reste 100 % maître des créneaux libres et contraintes (y compris profil Mattéo),
    même quand Ollama propose un horaire en collision ou échoue (timeout / JSON invalide / arrêté)."""
    now = datetime(2026, 12, 9, 9, 0, tzinfo=PARIS)
    matteo_cfg = build_profile_config("matteo").model_copy(
        update={
            "ai_provider": "ollama",
            "ollama": OllamaConfig(model="qwen2.5:7b", timeout_seconds=10.0),
        }
    )
    course = CalendarEvent(
        id="ics-carpeaux-1",
        title="TD Réseaux",
        start=datetime(2026, 12, 9, 10, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 9, 12, 0, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
        location="CARPEAUX-102",
        campus="Mont Houy",
    )
    task = TaskInput(raw_text="Réviser l'examen d'algorithmes 1h", duration_minutes=60)

    # 1. Ollama tente de placer PENDANT le cours (10:30–11:30) : le guardrail déterministe répare !
    colliding_json = _valid_schedule_json("2026-12-09T10:30:00+01:00", "2026-12-09T11:30:00+01:00", slot_id="S1")
    ollama_colliding = OllamaClient(
        model="qwen2.5:7b",
        post_fn=lambda *_a, **_kw: _FakeHttpResponse(200, {"message": {"content": colliding_json}}),
    )
    svc_colliding = GeminiSchedulerService(
        api_key="",
        ai_provider="ollama",
        ollama_client=ollama_colliding,
    )
    res_repaired = generate_schedule_proposal(
        tasks=[task],
        events=[course],
        config=matteo_cfg,
        gemini_service=svc_colliding,
        now=now,
    )
    assert res_repaired.fallback_used is False
    assert len(res_repaired.proposed_events) == 1
    ev = res_repaired.proposed_events[0]
    # Jamais de chevauchement avec le cours 10:00–12:00 ni avec ses trajets Carpeaux 8 min
    assert ev.end <= datetime(2026, 12, 9, 9, 52, tzinfo=PARIS) or ev.start >= datetime(2026, 12, 9, 12, 8, tzinfo=PARIS)

    # 2. Ollama timeout -> bascule automatique déterministe propre + diagnostic clair
    def _timeout(*_a: object, **_kw: object) -> None:
        raise requests.Timeout("timed out")

    svc_timeout = GeminiSchedulerService(
        api_key="",
        ai_provider="ollama",
        ollama_client=OllamaClient(post_fn=_timeout),
    )
    res_to = generate_schedule_proposal(
        tasks=[task],
        events=[course],
        config=matteo_cfg,
        gemini_service=svc_timeout,
        now=now,
    )
    assert res_to.fallback_used is True
    assert "timeout" in res_to.fallback_reason.lower()
    assert len(res_to.proposed_events) == 1

    # 3. Ollama renvoie du texte mal formé -> bascule automatique déterministe propre
    svc_bad = GeminiSchedulerService(
        api_key="",
        ai_provider="ollama",
        ollama_client=OllamaClient(
            post_fn=lambda *_a, **_kw: _FakeHttpResponse(200, {"message": {"content": "{broken json"}})
        ),
    )
    res_bad = generate_schedule_proposal(
        tasks=[task],
        events=[course],
        config=matteo_cfg,
        gemini_service=svc_bad,
        now=now,
    )
    assert res_bad.fallback_used is True
    assert "invalide" in res_bad.fallback_reason.lower()
    assert len(res_bad.proposed_events) == 1

    # 4. Classification dédiée des messages d'erreur Ollama
    assert "arrêté" in classify_gemini_fallback_reason("Ollama indisponible sur http://127.0.0.1:11434")
    assert "ollama pull" in classify_gemini_fallback_reason("Modèle Ollama 'qwen2.5:14b' introuvable (404)")


def test_provider_cascades_gemini_then_ollama_and_ollama_then_gemini() -> None:
    now = datetime(2026, 12, 9, 9, 0, tzinfo=PARIS)
    cfg = AppConfig(ai_provider="gemini_then_ollama")
    task = TaskInput(raw_text="Réviser l'examen d'algorithmes 1h", duration_minutes=60)
    good_json = _valid_schedule_json("2026-12-09T14:00:00+01:00", "2026-12-09T15:00:00+01:00", slot_id="S1")

    # Cascade 1 : Gemini 429 -> repli automatique sur Ollama local
    failing_gemini = MagicMock()
    failing_gemini.models.generate_content.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")
    failing_gemini.interactions.create.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")
    ollama_called = {"count": 0}

    def _ollama_ok(*_a: object, **_kw: object) -> _FakeHttpResponse:
        ollama_called["count"] += 1
        return _FakeHttpResponse(200, {"message": {"content": good_json}})

    svc_g_then_o = GeminiSchedulerService(
        api_key="AIza-test",
        client=failing_gemini,
        ai_provider="gemini_then_ollama",
        ollama_client=OllamaClient(post_fn=_ollama_ok),
    )
    res1 = generate_schedule_proposal(tasks=[task], events=[], config=cfg, gemini_service=svc_g_then_o, now=now)
    assert ollama_called["count"] == 1
    assert res1.fallback_used is False
    assert len(res1.proposed_events) == 1

    # Cascade 2 : Ollama arrêté -> repli automatique sur Gemini Cloud
    working_gemini = MagicMock()
    working_gemini.models.generate_content.return_value = SimpleNamespace(text=good_json)

    def _ollama_down(*_a: object, **_kw: object) -> None:
        raise requests.ConnectionError("refused")

    svc_o_then_g = GeminiSchedulerService(
        api_key="AIza-test",
        client=working_gemini,
        ai_provider="ollama_then_gemini",
        ollama_client=OllamaClient(post_fn=_ollama_down),
    )
    res2 = generate_schedule_proposal(
        tasks=[task],
        events=[],
        config=AppConfig(ai_provider="ollama_then_gemini"),
        gemini_service=svc_o_then_g,
        now=now,
    )
    assert res2.fallback_used is False
    assert len(res2.proposed_events) == 1
    working_gemini.models.generate_content.assert_called()


def test_bridge_ollama_settings_persistence_health_and_ui_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "appdata"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        config_manager=cfg_mgr,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
    )

    save_resp = bridge.save_settings(
        {
            "ai_provider": "ollama_then_gemini",
            "ollama": {
                "base_url": "http://127.0.0.1:11434/",
                "model": "qwen2.5:14b",
                "timeout_seconds": 25,
            },
        }
    )
    assert save_resp["ok"] is True
    reloaded = cfg_mgr.load(force_reload=True)
    assert reloaded.ai_provider == "ollama_then_gemini"
    assert reloaded.ollama.base_url == "http://127.0.0.1:11434"
    assert reloaded.ollama.model == "qwen2.5:14b"
    assert reloaded.ollama.timeout_seconds == 25.0

    # Vérifier que _build_gemini_service construit bien le service avec Ollama configuré
    built_svc = bridge._build_gemini_service()
    assert built_svc.ai_provider == "ollama_then_gemini"
    assert built_svc._ollama_client is not None
    assert built_svc._ollama_client.model == "qwen2.5:14b"

    # Vérifier check_ollama_status() via mock HTTP
    monkeypatch.setattr(
        "src.services.ollama_service.requests.get",
        lambda url, timeout: _FakeHttpResponse(200, {"models": [{"name": "qwen2.5:14b"}]}),
    )
    health_resp = bridge.check_ollama_status()
    assert health_resp["ok"] is True
    json.dumps(health_resp)
    assert health_resp["data"]["available"] is True
    assert health_resp["data"]["model_installed"] is True
    assert "qwen2.5:7b" in health_resp["data"]["recommended_models"]

    # Vérifier les contrôles UI dans index.html et settings.js
    web_dir = get_web_index_path().parent
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    settings_js = (web_dir / "js" / "views" / "settings.js").read_text(encoding="utf-8")
    for elem_id in (
        "card-ai-provider",
        "sel-ai-provider",
        "input-ollama-url",
        "input-ollama-model",
        "input-ollama-timeout",
        "btn-test-ollama",
        "settings-ollama-badge",
        "settings-ollama-status",
    ):
        assert f'id="{elem_id}"' in html
    assert "check_ollama_status" in settings_js
