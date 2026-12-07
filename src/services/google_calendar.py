"""Service Google Calendar API (OAuth 2.0 Desktop App + Multi-calendriers).

Fonctionnalités :
- Authentification OAuth 2.0 compatible `sys._MEIPASS` (`credentials.json`) avec
  sauvegarde atomique du jeton dans `%LOCALAPPDATA%\\SmartPlanner\\token.json`.
- Découverte de tous les calendriers (`calendarList().list()`) afin de permettre
  le repli sur des sous-calendriers synchronisés via Android (ex: EDT UPHF).
- Lecture des événements sur 7 jours en distinguant agendas personnels
  (`EventSource.GOOGLE_PERSONAL`) et sous-calendriers EDT (`EventSource.GOOGLE_TIMETABLE`,
  marqués `is_course=True` sauf pauses pédagogiques).
- Insertion des créneaux validés par l'utilisatrice avec métadonnées SmartPlanner.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence
from zoneinfo import ZoneInfo

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from src.models import (
    CalendarEvent,
    DEFAULT_UPHF_CAMPUSES,
    EventSource,
    GoogleCalendarInfo,
    ValidatedProposedEvent,
)
from src.paths import get_credentials_path, get_token_path
from src.services.ics_service import parse_uphf_event_metadata

logger = logging.getLogger("smartplanner.google_calendar")

# Scopes Google Calendar + Google Tasks (synchro compagnon mobile PWA : Inbox, Habitudes, Courses)
SCOPES: list[str] = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/tasks",
]

VOICE_INBOX_CALENDAR_NAME = "SmartPlanner Inbox"
VOICE_INBOX_CALENDAR_DESCRIPTION = (
    "Boîte de réception vocale Android pour SmartPlanner. "
    "Dictez vos tâches sur Android dans cet agenda : SmartPlanner les planifiera automatiquement."
)

OAUTH_SUCCESS_MESSAGE = (
    "Connexion Google Calendar réussie ! "
    "Tu peux fermer cet onglet et revenir sur SmartPlanner."
)


class GoogleCalendarError(Exception):
    """Erreur générale liée à Google Calendar."""


class MissingCredentialsError(GoogleCalendarError):
    """Levée lorsque `credentials.json` est introuvable."""


class AuthenticationRequiredError(GoogleCalendarError):
    """Levée lorsque l'utilisatrice doit se connecter à son compte Google."""


class GoogleCalendarService:
    """Client Google Calendar v3 thread-friendly avec gestion OAuth 2.0 et multi-calendriers."""

    def __init__(
        self,
        data_dir: Path | None = None,
        timezone: str = "Europe/Paris",
        known_campuses: Sequence[str] | None = None,
        *,
        credentials: Credentials | None = None,
        service_builder: Callable[[Credentials], Any] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._timezone_name = timezone
        self._tz = ZoneInfo(timezone)
        self._known_campuses = list(known_campuses) if known_campuses is not None else list(DEFAULT_UPHF_CAMPUSES)
        self._credentials: Credentials | None = credentials
        self._service_builder = service_builder
        self._service: Any | None = None

    @property
    def token_path(self) -> Path:
        """Chemin vers `%LOCALAPPDATA%\\SmartPlanner\\token.json`."""
        return get_token_path(self._data_dir)

    def _save_token_atomic(self, creds: Credentials) -> Path:
        path = self.token_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(creds.to_json())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        return path

    def load_saved_credentials(self) -> Credentials | None:
        """Charge et rafraîchit si besoin les identifiants depuis `token.json`."""
        if self._credentials is not None and self._credentials.valid:
            return self._credentials

        token_file = self.token_path
        if not token_file.is_file():
            return None

        try:
            creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
        except Exception as exc:
            logger.warning("Impossible de charger %s (%s). Suppression du jeton.", token_file, exc)
            self._remove_token_file()
            return None

        if creds.valid:
            self._credentials = creds
            return creds

        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                self._save_token_atomic(creds)
                self._credentials = creds
                logger.info("Jeton OAuth Google Calendar rafraîchi avec succès.")
                return creds
            except RefreshError as exc:
                logger.warning("Jeton Google expiré ou révoqué (%s). Reconnexion nécessaire.", exc)
                self._remove_token_file()
                self._credentials = None
                self._service = None
                return None

        return None

    def _remove_token_file(self) -> None:
        try:
            if self.token_path.is_file():
                self.token_path.unlink()
        except OSError as exc:
            logger.warning("Impossible de supprimer %s : %s", self.token_path, exc)

    def is_authenticated(self) -> bool:
        """Indique si une session Google Calendar valide existe (sans ouvrir le navigateur)."""
        return self.load_saved_credentials() is not None

    def authenticate(self, *, open_browser: bool = True, port: int = 0) -> Credentials:
        """Lance le flux OAuth 2.0 Desktop App et enregistre `token.json`."""
        existing = self.load_saved_credentials()
        if existing is not None:
            return existing

        creds_path = get_credentials_path(self._data_dir)
        if creds_path is None:
            raise MissingCredentialsError(
                "Fichier credentials.json introuvable. Placez vos identifiants Google OAuth "
                "(Application de bureau) à la racine du projet ou dans %LOCALAPPDATA%\\SmartPlanner."
            )

        logger.info("Lancement de l'authentification OAuth 2.0 depuis %s", creds_path)
        flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
        creds = flow.run_local_server(
            port=port,
            open_browser=open_browser,
            success_message=OAUTH_SUCCESS_MESSAGE,
        )
        self._save_token_atomic(creds)
        self._credentials = creds
        self._service = None
        logger.info("Authentification Google Calendar réussie ; jeton sauvegardé.")
        return creds

    def disconnect(self) -> None:
        """Déconnecte le compte Google et supprime `token.json`."""
        self._credentials = None
        self._service = None
        self._remove_token_file()
        logger.info("Compte Google Calendar déconnecté.")

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        creds = self.load_saved_credentials()
        if creds is None:
            raise AuthenticationRequiredError(
                "Veuillez connecter votre compte Google Calendar depuis la barre latérale ou les Réglages."
            )

        if self._service_builder is not None:
            self._service = self._service_builder(creds)
        else:
            self._service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def list_calendars(self) -> list[GoogleCalendarInfo]:
        """Retourne tous les calendriers et sous-calendriers du compte Google connecté."""
        service = self._get_service()
        calendars: list[GoogleCalendarInfo] = []
        page_token: str | None = None

        try:
            while True:
                response = (
                    service.calendarList()
                    .list(pageToken=page_token, showHidden=False)
                    .execute()
                )
                for item in response.get("items", []):
                    cal_id = item.get("id")
                    if not cal_id:
                        continue
                    calendars.append(
                        GoogleCalendarInfo(
                            id=cal_id,
                            summary=item.get("summaryOverride") or item.get("summary") or cal_id,
                            primary=bool(item.get("primary", False)),
                            background_color=item.get("backgroundColor"),
                            access_role=item.get("accessRole"),
                        )
                    )
                page_token = response.get("nextPageToken")
                if not page_token:
                    break
        except HttpError as exc:
            raise GoogleCalendarError(f"Impossible de lister vos calendriers Google : {exc}") from exc

        calendars.sort(key=lambda c: (not c.primary, c.summary.lower()))
        return calendars

    def get_account_email(self) -> str | None:
        """Retourne l'adresse e-mail du calendrier principal connecté (pour le badge UI)."""
        try:
            calendars = self.list_calendars()
        except GoogleCalendarError:
            return None
        for cal in calendars:
            if cal.primary:
                return cal.id
        return calendars[0].id if calendars else None

    def _parse_google_datetime(self, raw_bound: dict[str, Any]) -> tuple[datetime, bool]:
        """Parse un bloc `start`/`end` Google Calendar (`dateTime` ou `date`) en `Europe/Paris` sans jamais tronquer."""
        if "dateTime" in raw_bound:
            iso_str = str(raw_bound["dateTime"]).strip()
            if iso_str.endswith("Z"):
                iso_str = iso_str[:-1] + "+00:00"
            parsed = datetime.fromisoformat(iso_str)
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raw_tz_name = str(raw_bound.get("timeZone") or "").strip()
                if raw_tz_name:
                    try:
                        source_tz = ZoneInfo(raw_tz_name)
                        return parsed.replace(tzinfo=source_tz).astimezone(self._tz), False
                    except Exception:
                        pass
                return parsed.replace(tzinfo=self._tz), False
            return parsed.astimezone(self._tz), False

        if "date" in raw_bound:
            day = date.fromisoformat(str(raw_bound["date"]).strip())
            return datetime.combine(day, time(0, 0), tzinfo=self._tz), True

        raise ValueError("Format de date Google Calendar inconnu.")

    def _fetch_single_calendar_events(
        self,
        service: Any,
        calendar_id: str,
        calendar_name: str,
        source: EventSource,
        start_local: datetime,
        end_local: datetime,
    ) -> list[CalendarEvent]:
        events: list[CalendarEvent] = []
        page_token: str | None = None

        while True:
            response = (
                service.events()
                .list(
                    calendarId=calendar_id,
                    timeMin=start_local.isoformat(),
                    timeMax=end_local.isoformat(),
                    singleEvents=True,
                    orderBy="startTime",
                    pageToken=page_token,
                )
                .execute()
            )

            for item in response.get("items", []):
                if item.get("status") == "cancelled":
                    continue

                raw_start = item.get("start")
                raw_end = item.get("end")
                if not raw_start or not raw_end:
                    continue

                try:
                    ev_start, start_all_day = self._parse_google_datetime(raw_start)
                    ev_end, end_all_day = self._parse_google_datetime(raw_end)
                except ValueError:
                    continue

                if ev_end <= ev_start:
                    continue

                raw_summary = (item.get("summary") or "").strip() or "Événement sans titre"
                raw_location = (item.get("location") or "").strip() or None
                raw_description = (item.get("description") or "").strip() or None
                private_props = item.get("extendedProperties", {}).get("private", {})
                is_sp_created = str(private_props.get("smartplanner", "")).lower() == "true"

                title = raw_summary
                course_type = None
                campus = None
                location = raw_location
                is_holiday = False

                # Si ce sous-calendrier correspond à un EDT UPHF synchronisé (Android),
                # on applique le même nettoyage métier (CM/TD/TP/AUTO, RES, bâtiments UPHF).
                if source == EventSource.GOOGLE_TIMETABLE:
                    meta = parse_uphf_event_metadata(
                        summary=raw_summary,
                        location=raw_location,
                        description=raw_description,
                        known_campuses=self._known_campuses,
                    )
                    title = meta.title
                    course_type = meta.course_type
                    campus = meta.campus
                    location = meta.location
                    is_holiday = meta.is_holiday

                events.append(
                    CalendarEvent(
                        id=str(item.get("id") or f"gcal-{calendar_id}-{int(ev_start.timestamp())}"),
                        title=title,
                        start=ev_start,
                        end=ev_end,
                        source=source,
                        calendar_id=calendar_id,
                        calendar_name=calendar_name,
                        location=location,
                        campus=campus,
                        course_type=course_type,
                        description=raw_description,
                        is_all_day=start_all_day and end_all_day,
                        is_holiday=is_holiday,
                        is_smartplanner_created=is_sp_created,
                    )
                )

            page_token = response.get("nextPageToken")
            if not page_token:
                break

        return events

    def fetch_events(
        self,
        start: datetime,
        end: datetime,
        *,
        personal_calendar_ids: Sequence[str] = ("primary",),
        timetable_calendar_ids: Sequence[str] = (),
        calendar_names: dict[str, str] | None = None,
    ) -> list[CalendarEvent]:
        """Lit les événements sur `[start, end]` depuis les agendas personnels et EDT sélectionnés.

        Si un calendrier figure dans `timetable_calendar_ids`, ses événements sont marqués
        `EventSource.GOOGLE_TIMETABLE` (`is_course=True`, hors pauses pédagogiques).
        """
        service = self._get_service()
        start_local = start.astimezone(self._tz) if start.tzinfo else start.replace(tzinfo=self._tz)
        end_local = end.astimezone(self._tz) if end.tzinfo else end.replace(tzinfo=self._tz)

        names_map = dict(calendar_names or {})
        if not names_map:
            try:
                for info in self.list_calendars():
                    names_map[info.id] = info.summary
                    if info.primary:
                        names_map["primary"] = info.summary
            except GoogleCalendarError:
                pass

        timetable_set = {cid.strip() for cid in timetable_calendar_ids if cid.strip()}
        personal_list = [cid.strip() for cid in personal_calendar_ids if cid.strip() and cid.strip() not in timetable_set]

        all_events: list[CalendarEvent] = []

        try:
            for cal_id in timetable_set:
                all_events.extend(
                    self._fetch_single_calendar_events(
                        service=service,
                        calendar_id=cal_id,
                        calendar_name=names_map.get(cal_id, cal_id),
                        source=EventSource.GOOGLE_TIMETABLE,
                        start_local=start_local,
                        end_local=end_local,
                    )
                )

            for cal_id in personal_list:
                all_events.extend(
                    self._fetch_single_calendar_events(
                        service=service,
                        calendar_id=cal_id,
                        calendar_name=names_map.get(cal_id, "Principal" if cal_id == "primary" else cal_id),
                        source=EventSource.GOOGLE_PERSONAL,
                        start_local=start_local,
                        end_local=end_local,
                    )
                )
        except HttpError as exc:
            raise GoogleCalendarError(f"Erreur lors de la lecture de Google Calendar : {exc}") from exc

        all_events.sort(key=lambda ev: (ev.start, ev.end, ev.title))
        return all_events

    def create_event(
        self,
        event: ValidatedProposedEvent,
        *,
        calendar_id: str = "primary",
    ) -> dict[str, Any]:
        """Insère un créneau validé dans Google Calendar avec métadonnées SmartPlanner."""
        service = self._get_service()

        description_parts: list[str] = []
        if event.description.strip():
            description_parts.append(event.description.strip())
        if event.rationale.strip() and event.rationale.strip() != event.description.strip():
            description_parts.append(f"Planifié par SmartPlanner : {event.rationale.strip()}")

        body: dict[str, Any] = {
            "summary": event.title,
            "description": "\n\n".join(description_parts),
            "start": {
                "dateTime": event.start.astimezone(self._tz).isoformat(),
                "timeZone": self._timezone_name,
            },
            "end": {
                "dateTime": event.end.astimezone(self._tz).isoformat(),
                "timeZone": self._timezone_name,
            },
            "extendedProperties": {
                "private": {
                    "smartplanner": "true",
                    "original_task": event.original_task,
                    "category": event.category,
                }
            },
        }

        try:
            created = (
                service.events()
                .insert(calendarId=calendar_id, body=body)
                .execute()
            )
        except HttpError as exc:
            raise GoogleCalendarError(
                f"Impossible d'ajouter « {event.title} » dans Google Calendar : {exc}"
            ) from exc

        logger.info("Événement ajouté sur Google Calendar (%s) : %s", calendar_id, event.title)
        return created

    def create_events_batch(
        self,
        events: Sequence[ValidatedProposedEvent],
        *,
        calendar_id: str = "primary",
        only_selected: bool = True,
    ) -> list[dict[str, Any]]:
        """Insère en lot tous les créneaux validés (et cochés si `only_selected=True`)."""
        created_items: list[dict[str, Any]] = []
        for item in events:
            if only_selected and not item.selected:
                continue
            created_items.append(self.create_event(item, calendar_id=calendar_id))
        return created_items

    # ------------------------------------------------------------------
    # Raccourci vocal Android : sous-calendrier `SmartPlanner Inbox`
    # ------------------------------------------------------------------

    def find_calendar_by_name(
        self,
        name: str = VOICE_INBOX_CALENDAR_NAME,
        *,
        calendars: Sequence[GoogleCalendarInfo] | None = None,
    ) -> GoogleCalendarInfo | None:
        """Recherche un calendrier Google par nom (insensible à la casse)."""
        target = name.strip().lower()
        if not target:
            return None
        cal_list = list(calendars) if calendars is not None else self.list_calendars()
        for cal in cal_list:
            if cal.summary.strip().lower() == target:
                return cal
        return None

    def create_secondary_calendar(
        self,
        summary: str = VOICE_INBOX_CALENDAR_NAME,
        *,
        description: str = VOICE_INBOX_CALENDAR_DESCRIPTION,
    ) -> GoogleCalendarInfo:
        """Crée un sous-calendrier Google secondaire (idempotent s'il existe déjà)."""
        existing = self.find_calendar_by_name(summary)
        if existing is not None:
            logger.info("Calendrier secondaire '%s' déjà existant (%s).", summary, existing.id)
            return existing

        service = self._get_service()
        body = {
            "summary": summary,
            "description": description,
            "timeZone": self._timezone_name,
        }
        try:
            created = service.calendars().insert(body=body).execute()
        except HttpError as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status == 403:
                raise GoogleCalendarError(
                    "Autorisation Google insuffisante pour créer un agenda : "
                    "déconnecte puis reconnecte ton compte Google Calendar dans Réglages."
                ) from exc
            raise GoogleCalendarError(
                f"Impossible de créer l'agenda « {summary} » : {exc}"
            ) from exc

        cal_info = GoogleCalendarInfo(
            id=str(created.get("id") or ""),
            summary=str(created.get("summary") or summary),
            primary=False,
            access_role="owner",
        )
        logger.info("Calendrier secondaire créé : %s (%s)", cal_info.summary, cal_info.id)
        return cal_info

    def fetch_inbox_tasks(
        self,
        calendar_id: str,
        *,
        lookback_days: int = 30,
        horizon_days: int = 60,
    ) -> list[dict[str, str]]:
        """Lit les événements dictés dans `SmartPlanner Inbox` pour les importer en tâches brutes."""
        service = self._get_service()
        now_local = datetime.now(self._tz)
        time_min = (now_local - timedelta(days=lookback_days)).isoformat()
        time_max = (now_local + timedelta(days=horizon_days)).isoformat()

        tasks: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        page_token: str | None = None

        try:
            while True:
                response = (
                    service.events()
                    .list(
                        calendarId=calendar_id,
                        timeMin=time_min,
                        timeMax=time_max,
                        singleEvents=True,
                        orderBy="startTime",
                        pageToken=page_token,
                    )
                    .execute()
                )
                for item in response.get("items", []):
                    if item.get("status") == "cancelled":
                        continue
                    event_id = str(item.get("id") or "").strip()
                    if not event_id or event_id in seen_ids:
                        continue
                    private_props = item.get("extendedProperties", {}).get("private", {})
                    if str(private_props.get("smartplanner_inbox_done", "")).lower() == "true":
                        continue
                    summary = str(item.get("summary") or "").strip()
                    if summary.lower().startswith("[planifié]"):
                        continue
                    description = str(item.get("description") or "").strip()
                    if not summary and not description:
                        continue

                    if summary and description and description.lower() not in summary.lower():
                        raw_text = f"{summary} — {description}"
                    else:
                        raw_text = summary or description

                    seen_ids.add(event_id)
                    tasks.append(
                        {
                            "event_id": event_id,
                            "summary": summary or raw_text,
                            "raw_text": raw_text,
                            "calendar_id": calendar_id,
                        }
                    )

                page_token = response.get("nextPageToken")
                if not page_token:
                    break
        except HttpError as exc:
            raise GoogleCalendarError(
                f"Impossible de lire les tâches vocales dans {VOICE_INBOX_CALENDAR_NAME} : {exc}"
            ) from exc

        return tasks

    def delete_event(self, calendar_id: str, event_id: str) -> bool:
        """Supprime un événement d'un calendrier Google (tolère 404/410 s'il n'existe plus)."""
        service = self._get_service()
        try:
            service.events().delete(calendarId=calendar_id, eventId=event_id).execute()
            logger.info("Événement %s supprimé de %s.", event_id, calendar_id)
            return True
        except HttpError as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status in (404, 410):
                logger.debug("Événement %s déjà absent de %s.", event_id, calendar_id)
                return True
            raise GoogleCalendarError(
                f"Impossible de supprimer l'événement {event_id} : {exc}"
            ) from exc
