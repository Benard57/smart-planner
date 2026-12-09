"""Client local Ollama pour SmartPlanner (sorties JSON structurées + détection santé).

Utilise l'API HTTP locale d'Ollama (`/api/chat` et `/api/tags`) via `requests`,
sans aucune dépendance tierce supplémentaire :
- Supporte la contrainte `format` par JSON Schema natif d'Ollama.
- Valide strictement chaque réponse contre le modèle Pydantic attendu.
- Gère proprement les indisponibilités (service arrêté), timeouts, modèles absents
  et réponses mal formées pour permettre un repli déterministe fiable.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, Callable

import requests
from pydantic import ValidationError

from src.services.gemini_service import GeminiResponseError, GeminiServiceError

logger = logging.getLogger("smartplanner.ollama")

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 20.0
OLLAMA_HEALTH_TIMEOUT_SECONDS = 2.5

RECOMMENDED_OLLAMA_MODELS: tuple[str, ...] = (
    "qwen2.5:7b",
    "qwen2.5:14b",
    "llama3.1:8b",
    "mistral-nemo:12b",
    "gemma2:9b",
)


class OllamaServiceError(GeminiServiceError):
    """Erreur de base du provider local Ollama (compatible avec le repli scheduler)."""


class OllamaUnavailableError(OllamaServiceError):
    """Levée lorsque le serveur local Ollama est inaccessible ou arrêté."""


class OllamaTimeoutError(OllamaServiceError):
    """Levée lorsque l'inférence locale Ollama dépasse le budget temps configuré."""


class OllamaResponseError(OllamaServiceError, GeminiResponseError):
    """Levée lorsque la réponse Ollama est vide, non JSON ou non conforme au schéma Pydantic."""


def normalize_ollama_base_url(raw_url: str | None) -> str:
    """Normalise l'URL locale Ollama (sans slash final, défaut `http://127.0.0.1:11434`)."""
    cleaned = str(raw_url or "").strip().rstrip("/")
    if not cleaned:
        return DEFAULT_OLLAMA_BASE_URL
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"http://{cleaned}"
    return cleaned


def _strip_json_fences(raw_text: str) -> str:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_first_json_object(raw_text: str) -> str:
    """Nettoie les éventuelles balises Markdown ou texte parasite autour d'un objet JSON."""
    cleaned = _strip_json_fences(raw_text)
    if not cleaned:
        return ""
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1].strip()
    return cleaned


def _model_matches(installed_name: str, requested_model: str) -> bool:
    inst = installed_name.strip().lower()
    req = requested_model.strip().lower()
    if not inst or not req:
        return False
    if inst == req:
        return True
    # Ollama expose souvent `llama3.1:latest` quand l'utilisateur saisit `llama3.1`
    if ":" not in req and inst == f"{req}:latest":
        return True
    return False


class OllamaClient:
    """Adapter HTTP léger et testable vers un serveur Ollama local."""

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        model: str = DEFAULT_OLLAMA_MODEL,
        *,
        timeout_seconds: float = DEFAULT_OLLAMA_TIMEOUT_SECONDS,
        post_fn: Callable[..., Any] | None = None,
        get_fn: Callable[..., Any] | None = None,
    ) -> None:
        self._base_url = normalize_ollama_base_url(base_url)
        self._model = str(model or "").strip() or DEFAULT_OLLAMA_MODEL
        self._timeout_seconds = max(2.0, min(120.0, float(timeout_seconds or DEFAULT_OLLAMA_TIMEOUT_SECONDS)))
        self._post = post_fn or requests.post
        self._get = get_fn or requests.get

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def model(self) -> str:
        return self._model

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    def check_health(self, *, timeout_seconds: float = OLLAMA_HEALTH_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Interroge `GET /api/tags` pour vérifier si Ollama tourne et si le modèle est installé."""
        url = f"{self._base_url}/api/tags"
        try:
            resp = self._get(url, timeout=timeout_seconds)
        except requests.Timeout:
            return {
                "available": False,
                "base_url": self._base_url,
                "configured_model": self._model,
                "model_installed": False,
                "models": [],
                "error": f"Ollama ne répond pas à temps sur {self._base_url}.",
            }
        except requests.RequestException as exc:
            return {
                "available": False,
                "base_url": self._base_url,
                "configured_model": self._model,
                "model_installed": False,
                "models": [],
                "error": f"Serveur Ollama inaccessible sur {self._base_url} ({exc.__class__.__name__}).",
            }

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code != 200:
            return {
                "available": False,
                "base_url": self._base_url,
                "configured_model": self._model,
                "model_installed": False,
                "models": [],
                "error": f"Ollama a répondu avec le statut HTTP {status_code}.",
            }

        try:
            data = resp.json()
        except Exception:
            return {
                "available": False,
                "base_url": self._base_url,
                "configured_model": self._model,
                "model_installed": False,
                "models": [],
                "error": "Réponse /api/tags Ollama non lisible (JSON invalide).",
            }

        raw_models = data.get("models") if isinstance(data, dict) else None
        models: list[str] = []
        if isinstance(raw_models, list):
            for entry in raw_models:
                if isinstance(entry, dict):
                    name = str(entry.get("name") or entry.get("model") or "").strip()
                    if name and name not in models:
                        models.append(name)

        installed = any(_model_matches(m, self._model) for m in models)
        return {
            "available": True,
            "base_url": self._base_url,
            "configured_model": self._model,
            "model_installed": installed,
            "models": models,
            "error": None if installed else f"Modèle « {self._model} » non installé (lance : ollama pull {self._model}).",
        }

    def generate_structured_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        schema_cls: type[Any],
        temperature: float = 0.1,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Appelle `POST /api/chat` avec contrainte JSON Schema et validation Pydantic stricte."""
        if cancel_event is not None and cancel_event.is_set():
            raise OllamaResponseError("Planification IA annulée par l'utilisatrice (mode rapide).")

        url = f"{self._base_url}/api/chat"
        schema_dict = schema_cls.model_json_schema()
        payload = {
            "model": self._model,
            "stream": False,
            "format": schema_dict,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt},
            ],
            "options": {
                "temperature": temperature,
            },
        }

        connect_timeout = min(3.0, self._timeout_seconds)
        try:
            resp = self._post(
                url,
                json=payload,
                timeout=(connect_timeout, self._timeout_seconds),
            )
        except requests.Timeout as exc:
            logger.warning("Timeout Ollama (%ss) sur %s (%s).", self._timeout_seconds, self._model, self._base_url)
            raise OllamaTimeoutError(
                f"Ollama timeout ({self._timeout_seconds:.0f}s) sur le modèle {self._model}."
            ) from exc
        except requests.RequestException as exc:
            logger.warning("Serveur Ollama inaccessible sur %s : %s", self._base_url, exc)
            raise OllamaUnavailableError(
                f"Ollama indisponible sur {self._base_url} : {exc}"
            ) from exc

        if cancel_event is not None and cancel_event.is_set():
            raise OllamaResponseError("Planification IA annulée par l'utilisatrice (mode rapide).")

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code == 404:
            detail = ""
            try:
                body = resp.json()
                detail = str(body.get("error") or "") if isinstance(body, dict) else ""
            except Exception:
                detail = str(getattr(resp, "text", "") or "")[:120]
            raise OllamaResponseError(
                f"Modèle Ollama '{self._model}' introuvable (404){f' : {detail}' if detail else ''}."
            )
        if status_code >= 500:
            raise OllamaUnavailableError(f"Erreur serveur Ollama (HTTP {status_code}).")
        if status_code != 200:
            raise OllamaResponseError(f"Erreur HTTP {status_code} renvoyée par Ollama.")

        try:
            data = resp.json()
        except Exception as exc:
            raise OllamaResponseError("Ollama a renvoyé un corps HTTP non-JSON.") from exc

        if not isinstance(data, dict):
            raise OllamaResponseError("Structure de réponse Ollama inattendue.")

        if data.get("error"):
            err_msg = str(data["error"]).strip()
            if "not found" in err_msg.lower():
                raise OllamaResponseError(f"Modèle Ollama '{self._model}' introuvable : {err_msg}")
            raise OllamaResponseError(f"Erreur Ollama : {err_msg}")

        message = data.get("message")
        raw_content = ""
        if isinstance(message, dict):
            raw_content = str(message.get("content") or "").strip()
        elif "response" in data:
            raw_content = str(data.get("response") or "").strip()

        cleaned_json = _extract_first_json_object(raw_content)
        if not cleaned_json:
            raise OllamaResponseError("Ollama a renvoyé une réponse vide.")

        # Validation JSON syntaxique puis Pydantic stricte dès la sortie du provider
        try:
            json.loads(cleaned_json)
        except json.JSONDecodeError as exc:
            logger.warning("Réponse Ollama non JSON (%s) : %s", self._model, cleaned_json[:240])
            raise OllamaResponseError(f"Réponse Ollama mal formée (JSON invalide) : {exc}") from exc

        try:
            schema_cls.model_validate_json(cleaned_json)
        except ValidationError as exc:
            logger.warning("Réponse Ollama non conforme au schéma %s : %s", schema_cls.__name__, cleaned_json[:240])
            raise OllamaResponseError(
                f"Réponse Ollama non conforme au schéma {schema_cls.__name__} : {exc}"
            ) from exc

        logger.info("Réponse structurée Ollama validée (%s -> %s).", self._model, schema_cls.__name__)
        return cleaned_json
