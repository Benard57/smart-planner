"""Synchronisation bidirectionnelle légère via Google Tasks API v1 (sans serveur tiers).

Synchronise 3 listes dédiées partagées avec la PWA compagnon (`mobile/`) :
- `SmartPlanner Inbox` : captures libres envoyées depuis le téléphone -> triées vers « À valider »
- `SmartPlanner Habitudes` : checklist Matin / Midi / Soir + coche du jour
- `SmartPlanner Courses` : liste de courses regroupée par rayon + coche en magasin
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import Any, Callable, Sequence

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from src.models import (
    AppConfig,
    GroceryItemInput,
    MobileInboxItem,
    RoutineHabit,
    classify_grocery_aisle,
)
from src.services.gemini_service import classify_mobile_capture_local

logger = logging.getLogger("smartplanner.google_tasks_sync")

INBOX_LIST_TITLE = "SmartPlanner Inbox"
HABITS_LIST_TITLE = "SmartPlanner Habitudes"
GROCERIES_LIST_TITLE = "SmartPlanner Courses"

TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"


def _norm_key(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _parse_notes_meta(raw_notes: str | None) -> dict[str, Any]:
    text = str(raw_notes or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    meta: dict[str, Any] = {}
    for part in text.replace("\n", ";").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            meta[k.strip().lower()] = v.strip()
    return meta


def _is_completed_today(remote_task: dict[str, Any], today_iso: str, meta: dict[str, Any]) -> bool:
    if remote_task.get("status") != "completed":
        return False
    meta_date = str(meta.get("date") or meta.get("checked_date") or "").strip()
    if meta_date:
        return meta_date == today_iso
    completed_ts = str(remote_task.get("completed") or "").strip()
    if completed_ts:
        return completed_ts[:10] == today_iso
    return True


class GoogleTasksSync:
    """Client de synchronisation Google Tasks v1 pour les 3 listes SmartPlanner."""

    def __init__(
        self,
        credentials: Credentials | None = None,
        *,
        service: Any | None = None,
        service_builder: Callable[[Credentials], Any] | None = None,
    ) -> None:
        self._credentials = credentials
        self._service = service
        self._service_builder = service_builder
        self._list_ids: dict[str, str] = {}

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service
        if self._credentials is None:
            raise RuntimeError("Identifiants Google requis pour GoogleTasksSync.")
        if self._service_builder is not None:
            self._service = self._service_builder(self._credentials)
        else:
            self._service = build("tasks", "v1", credentials=self._credentials, cache_discovery=False)
        return self._service

    def ensure_lists(self) -> dict[str, str]:
        """Retrouve ou crée les 3 listes Google Tasks dédiées et retourne leurs identifiants."""
        if len(self._list_ids) == 3:
            return dict(self._list_ids)

        svc = self._get_service()
        resp = svc.tasklists().list(maxResults=100).execute() or {}
        existing = resp.get("items") or []
        by_norm: dict[str, str] = {
            _norm_key(item.get("title", "")): str(item["id"])
            for item in existing
            if item.get("id") and item.get("title")
        }

        targets = {
            "inbox": INBOX_LIST_TITLE,
            "habits": HABITS_LIST_TITLE,
            "groceries": GROCERIES_LIST_TITLE,
        }
        resolved: dict[str, str] = {}
        for key, title in targets.items():
            norm = _norm_key(title)
            if norm in by_norm:
                resolved[key] = by_norm[norm]
            else:
                created = svc.tasklists().insert(body={"title": title}).execute() or {}
                resolved[key] = str(created.get("id", ""))

        self._list_ids = resolved
        return dict(resolved)

    def pull_inbox_captures(self) -> list[dict[str, str]]:
        """Récupère les captures brutes non traitées depuis la liste `SmartPlanner Inbox`."""
        lists = self.ensure_lists()
        inbox_id = lists.get("inbox")
        if not inbox_id:
            return []
        svc = self._get_service()
        resp = (
            svc.tasks()
            .list(tasklist=inbox_id, showCompleted=False, showHidden=False, maxResults=100)
            .execute()
            or {}
        )
        captures: list[dict[str, str]] = []
        for item in resp.get("items") or []:
            tid = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            if tid and title and item.get("status") != "completed":
                captures.append(
                    {
                        "task_id": tid,
                        "raw_text": title,
                        "notes": str(item.get("notes") or "").strip(),
                    }
                )
        return captures

    def mark_inbox_processed(self, task_id: str) -> bool:
        """Marque une capture Inbox comme traitée (`completed`) dans Google Tasks."""
        lists = self.ensure_lists()
        inbox_id = lists.get("inbox")
        if not inbox_id or not task_id:
            return False
        svc = self._get_service()
        svc.tasks().patch(
            tasklist=inbox_id,
            task=task_id,
            body={"status": "completed"},
        ).execute()
        return True

    def sync_habits(
        self,
        local_habits: Sequence[RoutineHabit],
        *,
        today: date | None = None,
    ) -> list[RoutineHabit]:
        """Synchronise bidirectionnellement `SmartPlanner Habitudes` (Matin / Midi / Soir)."""
        lists = self.ensure_lists()
        habits_list_id = lists.get("habits")
        if not habits_list_id:
            return list(local_habits)

        ref_day = today or date.today()
        today_iso = ref_day.isoformat()
        svc = self._get_service()
        resp = (
            svc.tasks()
            .list(tasklist=habits_list_id, showCompleted=True, showHidden=True, maxResults=100)
            .execute()
            or {}
        )
        remote_items = resp.get("items") or []

        merged: list[RoutineHabit] = [h.model_copy(deep=True) for h in local_habits]
        by_id: dict[str, int] = {h.id: i for i, h in enumerate(merged)}
        by_title: dict[str, int] = {_norm_key(h.title): i for i, h in enumerate(merged)}
        remote_by_local_id: dict[str, dict[str, Any]] = {}
        remote_by_title: dict[str, dict[str, Any]] = {}

        for rtask in remote_items:
            r_title = str(rtask.get("title") or "").strip()
            if not r_title:
                continue
            meta = _parse_notes_meta(rtask.get("notes"))
            meta_id = str(meta.get("id") or "").strip()
            if meta_id:
                remote_by_local_id[meta_id] = rtask
            remote_by_title[_norm_key(r_title)] = rtask

            idx = by_id.get(meta_id) if meta_id in by_id else by_title.get(_norm_key(r_title))
            done_today_remote = _is_completed_today(rtask, today_iso, meta)
            if idx is not None:
                habit = merged[idx]
                comp = dict(habit.completions)
                if done_today_remote:
                    comp[today_iso] = True
                slot_val = meta.get("time_slot") or meta.get("slot") or habit.time_slot
                merged[idx] = habit.model_copy(
                    update={
                        "time_slot": slot_val,
                        "completions": comp,
                        "checked_today": bool(comp.get(today_iso, False)),
                    }
                )
            else:
                slot_val = meta.get("time_slot") or meta.get("slot") or "morning"
                comp = {today_iso: True} if done_today_remote else {}
                new_habit = RoutineHabit(
                    title=r_title,
                    time_slot=slot_val,
                    completions=comp,
                    checked_today=done_today_remote,
                )
                by_id[new_habit.id] = len(merged)
                by_title[_norm_key(new_habit.title)] = len(merged)
                merged.append(new_habit)

        # Pousser les habitudes locales vers Google Tasks (création ou mise à jour du statut du jour)
        for habit in merged:
            done_today = bool(habit.completions.get(today_iso, False))
            desired_status = "completed" if done_today else "needsAction"
            notes_json = json.dumps(
                {
                    "id": habit.id,
                    "time_slot": habit.time_slot,
                    "duration_minutes": habit.duration_minutes,
                    "date": today_iso,
                },
                ensure_ascii=False,
            )
            rtask = remote_by_local_id.get(habit.id) or remote_by_title.get(_norm_key(habit.title))
            if rtask is None:
                svc.tasks().insert(
                    tasklist=habits_list_id,
                    body={
                        "title": habit.title,
                        "notes": notes_json,
                        "status": desired_status,
                    },
                ).execute()
            else:
                rtask_id = str(rtask.get("id") or "")
                remote_meta = _parse_notes_meta(rtask.get("notes"))
                remote_done_today = _is_completed_today(rtask, today_iso, remote_meta)
                if rtask_id and (
                    remote_done_today != done_today
                    or remote_meta.get("date") != today_iso
                    or remote_meta.get("time_slot") != habit.time_slot
                ):
                    svc.tasks().patch(
                        tasklist=habits_list_id,
                        task=rtask_id,
                        body={
                            "title": habit.title,
                            "notes": notes_json,
                            "status": desired_status,
                        },
                    ).execute()

        return merged

    def sync_groceries(
        self,
        local_items: Sequence[GroceryItemInput],
    ) -> list[GroceryItemInput]:
        """Synchronise bidirectionnellement `SmartPlanner Courses` (avec rayon et état coché)."""
        lists = self.ensure_lists()
        groc_list_id = lists.get("groceries")
        if not groc_list_id:
            return list(local_items)

        svc = self._get_service()
        resp = (
            svc.tasks()
            .list(tasklist=groc_list_id, showCompleted=True, showHidden=True, maxResults=100)
            .execute()
            or {}
        )
        remote_items = resp.get("items") or []

        merged: list[GroceryItemInput] = [g.model_copy(deep=True) for g in local_items]
        by_id: dict[str, int] = {g.id: i for i, g in enumerate(merged)}
        by_name: dict[str, int] = {_norm_key(g.name): i for i, g in enumerate(merged)}
        remote_by_local_id: dict[str, dict[str, Any]] = {}
        remote_by_name: dict[str, dict[str, Any]] = {}

        for rtask in remote_items:
            r_title = str(rtask.get("title") or "").strip()
            if not r_title:
                continue
            meta = _parse_notes_meta(rtask.get("notes"))
            meta_id = str(meta.get("id") or "").strip()
            if meta_id:
                remote_by_local_id[meta_id] = rtask
            remote_by_name[_norm_key(r_title)] = rtask

            remote_checked = rtask.get("status") == "completed"
            idx = by_id.get(meta_id) if meta_id in by_id else by_name.get(_norm_key(r_title))
            if idx is not None:
                prev = merged[idx]
                merged[idx] = prev.model_copy(
                    update={
                        "checked": prev.checked or remote_checked,
                    }
                )
            else:
                store = str(meta.get("store") or "E.Leclerc Express").strip() or "E.Leclerc Express"
                qty = str(meta.get("quantity") or "").strip()
                aisle = str(meta.get("aisle") or "").strip() or classify_grocery_aisle(r_title, store)
                new_item = GroceryItemInput(
                    name=r_title,
                    store=store,
                    quantity=qty,
                    aisle=aisle,
                    checked=remote_checked,
                )
                by_id[new_item.id] = len(merged)
                by_name[_norm_key(new_item.name)] = len(merged)
                merged.append(new_item)

        # Pousser les articles locaux manquants ou mis à jour vers Google Tasks
        for item in merged:
            desired_status = "completed" if item.checked else "needsAction"
            notes_json = json.dumps(
                {
                    "id": item.id,
                    "store": item.store,
                    "quantity": item.quantity,
                    "aisle": item.aisle,
                },
                ensure_ascii=False,
            )
            rtask = remote_by_local_id.get(item.id) or remote_by_name.get(_norm_key(item.name))
            if rtask is None:
                svc.tasks().insert(
                    tasklist=groc_list_id,
                    body={
                        "title": item.name,
                        "notes": notes_json,
                        "status": desired_status,
                    },
                ).execute()
            else:
                rtask_id = str(rtask.get("id") or "")
                remote_checked = rtask.get("status") == "completed"
                if rtask_id and remote_checked != item.checked:
                    svc.tasks().patch(
                        tasklist=groc_list_id,
                        task=rtask_id,
                        body={
                            "title": item.name,
                            "notes": notes_json,
                            "status": desired_status,
                        },
                    ).execute()

        return merged

    def sync_all(
        self,
        config: AppConfig,
        *,
        triage_fn: Callable[[str, str | None], MobileInboxItem] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Exécute la synchro complète des 3 listes (`Inbox`, `Habitudes`, `Courses`)."""
        ref_now = now or datetime.now(config.get_zoneinfo())
        ref_today = ref_now.date()

        # 1. Pull Inbox mobile -> trier chaque capture brute
        existing_inbox = list(config.mobile_inbox)
        known_ids = {m.inbox_event_id for m in existing_inbox if m.inbox_event_id}
        imported_count = 0
        for cap in self.pull_inbox_captures():
            tid = cap["task_id"]
            if tid in known_ids:
                continue
            if triage_fn is not None:
                triaged = triage_fn(cap["raw_text"], tid)
            else:
                triaged = classify_mobile_capture_local(
                    cap["raw_text"],
                    now=ref_now,
                    source_label="Mobile",
                    inbox_event_id=tid,
                )
            existing_inbox.insert(0, triaged)
            known_ids.add(tid)
            imported_count += 1
            try:
                self.mark_inbox_processed(tid)
            except Exception as exc:
                logger.warning("Impossible de marquer la tâche Inbox %s comme traitée : %s", tid, exc)

        # 2. Synchro Habitudes (Matin/Midi/Soir)
        synced_habits = self.sync_habits(config.routines, today=ref_today)

        # 3. Synchro Courses (avec rayons & coches)
        synced_groceries = self.sync_groceries(config.grocery_items)

        return {
            "mobile_inbox": existing_inbox,
            "routines": synced_habits,
            "grocery_items": synced_groceries,
            "imported_inbox_count": imported_count,
            "last_reset_date": ref_today.isoformat(),
        }
