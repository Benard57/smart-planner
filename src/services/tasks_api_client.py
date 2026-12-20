"""Client HTTP léger pour synchroniser les tâches SmartPlanner avec l'API FastAPI + SQLite.

Conçu pour rester totalement non-bloquant :
- Timeout court (2.5 s par défaut)
- Repli silencieux sur `config.json` si le serveur est hors ligne ou le token invalide
- Aucune dépendance externe requise (utilise uniquement `urllib.request`)
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
import urllib.error
import urllib.request
from typing import Any

from src.models import TaskInput

logger = logging.getLogger("smartplanner.tasks_api")

DEFAULT_TASKS_API_URL = ""
DEFAULT_TASKS_API_TIMEOUT = 2.5


def normalize_tasks_api_url(raw: str | None) -> str:
    """Normalise une URL d'API tâches (trim, ajout schéma http:// si absent, retrait slash final)."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    return cleaned.rstrip("/")

_IMPORTANCE_TO_PRIO = {"high": "P1", "normal": "P2", "low": "P3"}
_PRIO_TO_IMPORTANCE = {"P0": "high", "P1": "high", "P2": "normal", "P3": "low"}


def _normalize_text(value: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (value or "").lower())
    no_accents = "".join(c for c in nfkd if not unicodedata.combining(c))
    no_punct = re.sub(r"[^\w\s]+", " ", no_accents)
    return re.sub(r"\s+", " ", no_punct).strip()


def task_to_api_payload(task: TaskInput, *, source: str = "desktop", dedupe: bool = True) -> dict[str, Any]:
    """Convertit un `TaskInput` SmartPlanner vers le payload attendu par l'API REST."""
    data = task.model_dump(mode="json")
    payload: dict[str, Any] = {
        "id": data["id"],
        "raw_text": data["raw_text"],
        "description": data.get("description", ""),
        "project": (data.get("project") or "Smart-Planner").strip() or "Smart-Planner",
        "priority": _IMPORTANCE_TO_PRIO.get(data.get("importance", "normal"), "P2"),
        "importance": data.get("importance", "normal"),
        "due_date": data.get("due_date"),
        "completed": bool(data.get("completed", False)),
        "status": data.get("status", "pending"),
        "duration_minutes": data.get("duration_minutes"),
        "remaining_minutes": data.get("remaining_minutes"),
        "max_session_minutes": data.get("max_session_minutes"),
        "cognitive_load": data.get("cognitive_load", "medium"),
        "avoid_after_courses": bool(data.get("avoid_after_courses", False)),
        "free_days_only": bool(data.get("free_days_only", False)),
        "requires_home": bool(data.get("requires_home", False)),
        "buffer_before_next_event_min": int(data.get("buffer_before_next_event_min", 0) or 0),
        "preferred_weekday": data.get("preferred_weekday"),
        "source": source,
        "dedupe": dedupe,
    }
    return payload


def api_item_to_task(item: dict[str, Any]) -> TaskInput | None:
    """Convertit un dictionnaire JSON retourné par l'API en `TaskInput` valide."""
    if not isinstance(item, dict):
        return None
    raw_text = str(item.get("raw_text") or item.get("title") or item.get("task") or "").strip()
    if not raw_text:
        return None

    prio = str(item.get("priority") or "").strip().upper()
    importance = item.get("importance") or _PRIO_TO_IMPORTANCE.get(prio, "normal")
    completed = bool(item.get("completed", False))
    status = item.get("status") or ("done" if completed else "pending")

    candidate: dict[str, Any] = {
        "id": str(item.get("id") or "").strip() or None,
        "raw_text": raw_text,
        "description": str(item.get("description") or "").strip(),
        "project": str(item.get("project") or "").strip(),
        "importance": importance,
        "due_date": item.get("due_date"),
        "completed": completed,
        "status": status,
        "duration_minutes": item.get("duration_minutes"),
        "remaining_minutes": item.get("remaining_minutes"),
        "max_session_minutes": item.get("max_session_minutes"),
        "cognitive_load": item.get("cognitive_load") or "medium",
        "avoid_after_courses": bool(item.get("avoid_after_courses", False)),
        "free_days_only": bool(item.get("free_days_only", False)),
        "requires_home": bool(item.get("requires_home", False)),
        "buffer_before_next_event_min": item.get("buffer_before_next_event_min") or 0,
        "preferred_weekday": item.get("preferred_weekday"),
    }
    if candidate["id"] is None:
        candidate.pop("id")
    if item.get("created_at"):
        candidate["created_at"] = item["created_at"]

    try:
        return TaskInput.model_validate(candidate)
    except Exception as exc:
        logger.warning("Tâche distante ignorée (validation échouée) : %s", exc)
        return None


def merge_remote_tasks(local: list[TaskInput], remote_items: list[dict[str, Any]]) -> list[TaskInput]:
    """Fusionne les tâches distantes dans la liste locale sans perte.

    - Match prioritaire par `id`, puis par texte normalisé (`raw_text`).
    - Les tâches distantes nouvelles (ex. dictées iPhone / n8n) sont ajoutées.
    - Les tâches locales absentes côté serveur sont conservées (cache hors ligne).
    """
    merged: list[TaskInput] = [t.model_copy(deep=True) for t in local]
    by_id: dict[str, int] = {t.id: idx for idx, t in enumerate(merged)}
    by_norm: dict[str, int] = {_normalize_text(t.raw_text): idx for idx, t in enumerate(merged)}

    for item in remote_items:
        remote_task = api_item_to_task(item)
        if remote_task is None:
            continue

        norm = _normalize_text(remote_task.raw_text)
        if remote_task.id in by_id:
            idx = by_id[remote_task.id]
            local_task = merged[idx]
            if local_task.completed and not remote_task.completed:
                remote_task = remote_task.model_copy(
                    update={"completed": True, "status": "done", "remaining_minutes": 0}
                )
            merged[idx] = remote_task
            by_norm[norm] = idx
        elif norm and norm in by_norm:
            idx = by_norm[norm]
            local_task = merged[idx]
            if local_task.completed and not remote_task.completed:
                remote_task = remote_task.model_copy(
                    update={"completed": True, "status": "done", "remaining_minutes": 0}
                )
            merged[idx] = remote_task
            by_id[remote_task.id] = idx
        else:
            by_id[remote_task.id] = len(merged)
            if norm:
                by_norm[norm] = len(merged)
            merged.append(remote_task)

    return merged


class TasksApiClient:
    """Client REST pour l'API centralisée des tâches SmartPlanner."""

    def __init__(
        self,
        base_url: str | None = None,
        api_token: str | None = None,
        timeout: float = DEFAULT_TASKS_API_TIMEOUT,
    ) -> None:
        env_url = os.environ.get("SMARTPLANNER_TASKS_API_URL", "").strip()
        env_token = os.environ.get("SMARTPLANNER_TASKS_API_TOKEN", "").strip()

        raw_url = (base_url if base_url is not None else env_url) or ""
        self.base_url = normalize_tasks_api_url(raw_url)
        self.api_token = (api_token if api_token is not None else env_token).strip()
        self.timeout = max(0.5, float(timeout))

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _headers(self, *, has_body: bool = False) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if has_body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        if not self.base_url:
            raise RuntimeError("URL de l'API non configurée.")
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers=self._headers(has_body=payload is not None),
            method=method.upper(),
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return status, (json.loads(raw) if raw else None)

    def check_health(self) -> dict[str, Any]:
        """Vérifie la disponibilité de l'API (`/health`) et la validité du token (`/tasks`)."""
        if not self.base_url:
            return {
                "available": False,
                "auth_ok": False,
                "base_url": "",
                "tasks_count": 0,
                "error": "URL de l'API non configurée.",
            }
        try:
            _, health_data = self._request("GET", "/health")
            health_dict = health_data if isinstance(health_data, dict) else {}
            tasks_count = int(health_dict.get("tasks_count", 0) or 0)
            auth_enabled = bool(health_dict.get("auth_enabled", False))
        except Exception as exc:
            return {
                "available": False,
                "auth_ok": False,
                "base_url": self.base_url,
                "tasks_count": 0,
                "error": f"Serveur inaccessible : {exc}",
            }

        # Vérifie l'authentification Bearer si activée sur le serveur
        if auth_enabled:
            try:
                self._request("GET", "/tasks")
                return {
                    "available": True,
                    "auth_ok": True,
                    "base_url": self.base_url,
                    "tasks_count": tasks_count,
                    "error": "",
                }
            except urllib.error.HTTPError as exc:
                msg = "Token API manquant ou invalide (HTTP 401)." if exc.code == 401 else f"Erreur HTTP {exc.code}"
                return {
                    "available": True,
                    "auth_ok": False,
                    "base_url": self.base_url,
                    "tasks_count": tasks_count,
                    "error": msg,
                }
            except Exception as exc:
                return {
                    "available": False,
                    "auth_ok": False,
                    "base_url": self.base_url,
                    "tasks_count": tasks_count,
                    "error": str(exc),
                }

        return {
            "available": True,
            "auth_ok": True,
            "base_url": self.base_url,
            "tasks_count": tasks_count,
            "error": "",
        }

    def list_tasks(self) -> list[dict[str, Any]] | None:
        """Retourne la liste des tâches distantes, ou `None` en cas d'erreur / hors ligne."""
        if not self.base_url:
            return None
        try:
            _, data = self._request("GET", "/tasks")
            return data if isinstance(data, list) else None
        except Exception as exc:
            logger.debug("TasksApiClient.list_tasks hors ligne (%s) : %s", self.base_url, exc)
            return None

    def create_task(self, task: TaskInput, *, source: str = "desktop", dedupe: bool = True) -> dict[str, Any] | None:
        if not self.base_url:
            return None
        try:
            _, data = self._request("POST", "/tasks", task_to_api_payload(task, source=source, dedupe=dedupe))
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.debug("TasksApiClient.create_task échec (%s) : %s", task.id, exc)
            return None

    def patch_task(self, task_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if not self.base_url or not task_id:
            return None
        try:
            _, data = self._request("PATCH", f"/tasks/{task_id}", updates)
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.debug("TasksApiClient.patch_task échec (%s) : %s", task_id, exc)
            return None

    def delete_task(self, task_id: str) -> bool:
        if not self.base_url or not task_id:
            return False
        try:
            self._request("DELETE", f"/tasks/{task_id}")
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return True
            logger.debug("TasksApiClient.delete_task HTTP %s (%s)", exc.code, task_id)
            return False
        except Exception as exc:
            logger.debug("TasksApiClient.delete_task échec (%s) : %s", task_id, exc)
            return False

    def sync_diff(self, previous: list[TaskInput], current: list[TaskInput]) -> dict[str, Any]:
        """Pousse le diff (ajouts, modifications, suppressions) vers l'API sans jamais lever d'exception."""
        result = {"synced": False, "created": 0, "updated": 0, "deleted": 0, "errors": 0}
        if not self.base_url:
            return result

        prev_map = {t.id: t for t in previous}
        curr_map = {t.id: t for t in current}

        # 1. Ajouts & modifications
        for tid, task in curr_map.items():
            if tid not in prev_map:
                res = self.create_task(task)
                if res is not None:
                    result["created"] += 1
                else:
                    result["errors"] += 1
            else:
                prev_dump = prev_map[tid].model_dump(mode="json", exclude={"created_at"})
                curr_dump = task.model_dump(mode="json", exclude={"created_at"})
                if prev_dump != curr_dump:
                    patch_payload = task_to_api_payload(task, dedupe=False)
                    patch_payload.pop("id", None)
                    patch_payload.pop("dedupe", None)
                    res = self.patch_task(tid, patch_payload)
                    if res is None:
                        # Si absente côté serveur (404), tentative de création
                        res = self.create_task(task)
                    if res is not None:
                        result["updated"] += 1
                    else:
                        result["errors"] += 1

        # 2. Suppressions
        for tid in prev_map:
            if tid not in curr_map:
                if self.delete_task(tid):
                    result["deleted"] += 1
                else:
                    result["errors"] += 1

        result["synced"] = result["errors"] == 0
        return result

    def push_local_catchup(
        self,
        local_tasks: list[TaskInput],
        remote_items: list[dict[str, Any]],
    ) -> dict[str, int]:
        """Rattrape vers l'API les tâches créées ou terminées hors ligne."""
        stats = {"created": 0, "updated": 0, "errors": 0}
        if not self.base_url:
            return stats

        remote_by_id: dict[str, dict[str, Any]] = {}
        remote_by_norm: dict[str, dict[str, Any]] = {}
        for item in remote_items:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id") or "").strip()
            rtext = str(item.get("raw_text") or item.get("title") or item.get("task") or "").strip()
            rnorm = _normalize_text(rtext)
            if rid:
                remote_by_id[rid] = item
            if rnorm:
                remote_by_norm[rnorm] = item

        for task in local_tasks:
            tnorm = _normalize_text(task.raw_text)
            matched = remote_by_id.get(task.id) or (remote_by_norm.get(tnorm) if tnorm else None)
            if matched is None:
                res = self.create_task(task)
                if res is not None:
                    stats["created"] += 1
                else:
                    stats["errors"] += 1
            elif task.completed and not bool(matched.get("completed", False)):
                target_id = str(matched.get("id") or task.id).strip()
                res = self.patch_task(
                    target_id,
                    {"completed": True, "status": "done", "remaining_minutes": 0},
                )
                if res is not None:
                    stats["updated"] += 1
                else:
                    stats["errors"] += 1

        return stats
