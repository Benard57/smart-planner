"""Modèles de données Pydantic stricts pour SmartPlanner.

Centralise :
- les événements unifiés (Google Calendar personnel, EDT .ics UPHF, sous-calendrier Google, contraintes),
- les créneaux libres calculés par `scheduler.py`,
- les schémas de sortie JSON structurée utilisés avec le SDK `google-genai`,
- la configuration persistée dans `%LOCALAPPDATA%\\SmartPlanner\\config.json`.
"""

from __future__ import annotations

import re
from datetime import datetime, time
from enum import Enum
from typing import Annotated
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

_HHMM_REGEX = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

DEFAULT_PARTY_KEYWORDS: list[str] = [
    "soirée",
    "bar",
    "boîte",
    "anniv",
    "fête",
    "gala",
    "tonus",
]

DEFAULT_UPHF_CAMPUSES: list[str] = [
    "Claudin Le Jeune 1",
    "Claudin Le Jeune 2",
    "Claudin Le Jeune 3",
    "Abel de Pujol 1",
    "Abel de Pujol 2",
    "Abel de Pujol 3",
    "Mabuse",
    "Louise d'Épinay",
    "Valenciennes",
    "Tertiales",
    "Carpeaux",
    "Mont Houy",
    "Arenberg",
    "Maubeuge",
    "Cambrai",
]

DEFAULT_TRAM_TRAVEL_BY_CAMPUS: dict[str, int] = {
    "Mont Houy": 18,
    "Les Tertiales": 8,
    "Tertiales": 8,
    "Arenberg": 25,
    "Claudin Le Jeune": 18,
    "Abel de Pujol": 18,
    "Mabuse": 18,
    "Louise d'Épinay": 18,
    "Carpeaux": 8,
}


def normalize_hhmm(value: str) -> str:
    """Valide et normalise une heure au format canonique `HH:MM` (ex: `9:05` -> `09:05`)."""
    if not isinstance(value, str):
        raise ValueError("L'horaire doit être une chaîne au format HH:MM.")
    cleaned = value.strip().lower().replace("h", ":")
    match = _HHMM_REGEX.match(cleaned)
    if not match:
        raise ValueError(f"Horaire invalide '{value}' : format attendu HH:MM (ex: 07:30).")
    hour, minute = int(match.group(1)), int(match.group(2))
    return f"{hour:02d}:{minute:02d}"


def parse_hhmm(value: str) -> time:
    """Convertit un horaire `HH:MM` validé en objet `datetime.time`."""
    normalized = normalize_hhmm(value)
    hour_str, minute_str = normalized.split(":")
    return time(hour=int(hour_str), minute=int(minute_str))


class EventSource(str, Enum):
    """Origine d'un événement dans le planning unifié."""

    GOOGLE_PERSONAL = "google_personal"
    ICS_TIMETABLE = "ics_timetable"
    GOOGLE_TIMETABLE = "google_timetable"
    CONSTRAINT = "constraint"
    DYNAMIC_RULE = "dynamic_rule"
    AI_PROPOSAL = "ai_proposal"


class CourseType(str, Enum):
    """Type de séance universitaire extrait de l'EDT (ex: ESUP-VTClient UPHF)."""

    CM = "CM"
    TD = "TD"
    TP = "TP"
    AUTO = "AUTO"
    EXAM = "EXAM"
    OTHER = "OTHER"


class ConstraintKind(str, Enum):
    """Type de bloc de contrainte généré automatiquement par `scheduler.py`."""

    SLEEP = "sleep"
    LUNCH = "lunch"
    DINNER = "dinner"
    COMMUTE = "commute"
    PARTY_BUFFER = "party_buffer"


class TimetableMode(str, Enum):
    """Mode de récupération de l'emploi du temps scolaire."""

    AUTO = "auto"
    ICS = "ics"
    GOOGLE_SUBCALENDAR = "google_subcalendar"
    BOTH = "both"


class CalendarEvent(BaseModel):
    """Événement normalisé issu de Google Calendar, d'un flux `.ics` ou d'une contrainte."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    title: str = Field(..., min_length=1)
    start: datetime
    end: datetime
    source: EventSource
    calendar_id: str | None = None
    calendar_name: str | None = None
    location: str | None = None
    campus: str | None = None
    course_type: CourseType | None = None
    description: str | None = None
    is_all_day: bool = False
    is_holiday: bool = False
    is_smartplanner_created: bool = False
    constraint_kind: ConstraintKind | None = None

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Le titre de l'événement ne peut pas être vide.")
        return cleaned

    @field_validator("start", "end")
    @classmethod
    def _ensure_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Les dates d'événements doivent inclure un fuseau horaire (timezone-aware).")
        return value

    @model_validator(mode="after")
    def _validate_interval(self) -> CalendarEvent:
        if self.end <= self.start:
            raise ValueError("La date de fin d'un événement doit être strictement postérieure au début.")
        return self

    @property
    def duration_minutes(self) -> int:
        """Durée de l'événement en minutes entières."""
        return int((self.end - self.start).total_seconds() // 60)

    @property
    def is_course(self) -> bool:
        """Indique si l'événement correspond à un cours en présentiel nécessitant un trajet.

        Les pauses pédagogiques / vacances (`is_holiday=True`) sont explicitement
        exclues afin de ne pas bloquer la journée ni ajouter de trajet campus.
        """
        if self.is_holiday:
            return False
        return self.source in (EventSource.ICS_TIMETABLE, EventSource.GOOGLE_TIMETABLE)

    @property
    def is_personal_google(self) -> bool:
        """Indique si l'événement provient d'un agenda Google personnel (hors cours)."""
        return self.source == EventSource.GOOGLE_PERSONAL


class GoogleCalendarInfo(BaseModel):
    """Métadonnées d'un calendrier Google (utilisé dans les Réglages pour choisir les sous-calendriers EDT)."""

    id: str
    summary: str
    primary: bool = False
    background_color: str | None = None
    access_role: str | None = None


class FreeSlot(BaseModel):
    """Créneau libre continu calculé de manière déterministe par `scheduler.py`."""

    slot_id: str = Field(..., min_length=1)
    start: datetime
    end: datetime
    day_label: str = Field(default="")

    @field_validator("start", "end")
    @classmethod
    def _ensure_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Les bornes d'un FreeSlot doivent être timezone-aware.")
        return value

    @model_validator(mode="after")
    def _validate_interval(self) -> FreeSlot:
        if self.end <= self.start:
            raise ValueError("La fin d'un FreeSlot doit être postérieure à son début.")
        return self

    @property
    def duration_minutes(self) -> int:
        """Durée disponible dans ce créneau en minutes."""
        return int((self.end - self.start).total_seconds() // 60)


class TaskInput(BaseModel):
    """Tâche saisie en langage naturel par l'utilisatrice avant placement IA."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    raw_text: str = Field(..., min_length=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now().astimezone())

    @field_validator("raw_text")
    @classmethod
    def _strip_raw_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Le texte de la tâche ne peut pas être vide.")
        return cleaned


# ---------------------------------------------------------------------------
# Schémas de sortie JSON structurée pour le SDK `google-genai`
# ---------------------------------------------------------------------------


class ProposedEvent(BaseModel):
    """Créneau proposé par Gemini pour une tâche ou sous-tâche (schéma JSON structuré)."""

    title: str = Field(
        ...,
        description="Titre court et clair de l'événement à créer dans Google Calendar.",
    )
    description: str = Field(
        default="",
        description="Notes ou conseils concis pour réaliser la tâche.",
    )
    start_iso: str = Field(
        ...,
        description="Date et heure de début au format ISO 8601 avec fuseau horaire (ex: 2026-12-04T14:00:00+01:00).",
    )
    end_iso: str = Field(
        ...,
        description="Date et heure de fin au format ISO 8601 avec fuseau horaire (ex: 2026-12-04T16:00:00+01:00).",
    )
    slot_id: str = Field(
        ...,
        description="Identifiant exact du créneau libre sélectionné (ex: S1, S2).",
    )
    original_task: str = Field(
        ...,
        description="Phrase d'origine saisie par l'utilisatrice pour cette tâche.",
    )
    rationale: str = Field(
        ...,
        description="Courte justification chaleureuse en français expliquant le choix de ce créneau.",
    )
    category: str = Field(
        default="etudes",
        description="Catégorie courte : etudes, revisions, projet, perso, sport ou admin.",
    )


class UnscheduledTask(BaseModel):
    """Tâche que l'IA n'a pas pu placer faute de créneau adapté."""

    task: str = Field(..., description="Texte original de la tâche non planifiée.")
    reason: str = Field(
        ...,
        description="Raison claire en français expliquant pourquoi aucun créneau n'a convenu.",
    )


class ScheduleProposal(BaseModel):
    """Réponse structurée complète retournée par Gemini (`response_schema`)."""

    proposed_events: list[ProposedEvent] = Field(
        default_factory=list,
        description="Liste ordonnée des événements proposés dans les créneaux libres fournis.",
    )
    unscheduled_tasks: list[UnscheduledTask] = Field(
        default_factory=list,
        description="Liste des tâches impossibles à placer avec leur explication.",
    )
    assistant_summary: str = Field(
        default="",
        description="Résumé concis et bienveillant en français (1 à 2 phrases) du planning proposé.",
    )


class ValidatedProposedEvent(BaseModel):
    """Proposition IA vérifiée par les guardrails déterministes, prête pour la prévisualisation UI."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    title: str
    description: str = ""
    start: datetime
    end: datetime
    slot_id: str
    original_task: str
    rationale: str
    category: str = "etudes"
    selected: bool = True
    warning: str | None = None

    @field_validator("start", "end")
    @classmethod
    def _ensure_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Les dates d'une proposition validée doivent être timezone-aware.")
        return value

    @model_validator(mode="after")
    def _validate_interval(self) -> ValidatedProposedEvent:
        if self.end <= self.start:
            raise ValueError("La fin d'une proposition validée doit être postérieure au début.")
        return self

    @property
    def duration_minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def to_calendar_event(self) -> CalendarEvent:
        """Convertit la proposition en `CalendarEvent` affichable sur la grille Planning."""
        return CalendarEvent(
            id=f"preview-{self.id}",
            title=self.title,
            start=self.start,
            end=self.end,
            source=EventSource.AI_PROPOSAL,
            description=self.description or self.rationale,
            is_smartplanner_created=True,
        )


# ---------------------------------------------------------------------------
# Configuration persistée (`%LOCALAPPDATA%\SmartPlanner\config.json`)
# ---------------------------------------------------------------------------


class PartyBufferConfig(BaseModel):
    """Paramètres du tampon automatique « lendemain de soirée »."""

    enabled: bool = True
    end_window_start: str = "00:30"
    end_window_end: str = "06:00"
    next_day_start_time: str = "11:00"
    min_recovery_hours: Annotated[float, Field(ge=0.0, le=14.0)] = 6.0
    keywords: list[str] = Field(default_factory=lambda: list(DEFAULT_PARTY_KEYWORDS))

    @field_validator("end_window_start", "end_window_end", "next_day_start_time")
    @classmethod
    def _validate_time_fields(cls, value: str) -> str:
        return normalize_hhmm(value)

    @field_validator("keywords")
    @classmethod
    def _clean_keywords(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in values:
            word = item.strip().lower()
            if word and word not in seen:
                seen.add(word)
                cleaned.append(word)
        return cleaned


class ConstraintsConfig(BaseModel):
    """Contraintes quotidiennes fixes bloquées avant le placement des tâches."""

    sleep_start: str = "23:30"
    sleep_end: str = "07:30"
    lunch_enabled: bool = True
    lunch_start: str = "12:00"
    lunch_end: str = "13:30"
    lunch_min_duration_min: Annotated[int, Field(ge=15, le=120)] = 45
    dinner_enabled: bool = True
    dinner_start: str = "19:30"
    dinner_end: str = "20:30"
    commute_minutes: Annotated[int, Field(ge=0, le=180)] = 30
    campus_commute_minutes: dict[str, int] = Field(default_factory=dict)
    party_buffer: PartyBufferConfig = Field(default_factory=PartyBufferConfig)

    @field_validator("campus_commute_minutes")
    @classmethod
    def _validate_campus_commutes(cls, values: dict[str, int]) -> dict[str, int]:
        cleaned: dict[str, int] = {}
        for campus, minutes in values.items():
            key = campus.strip()
            if not key:
                continue
            if not (0 <= int(minutes) <= 180):
                raise ValueError(
                    f"Durée de trajet invalide pour '{key}' : attendu entre 0 et 180 minutes."
                )
            cleaned[key] = int(minutes)
        return cleaned

    @field_validator(
        "sleep_start",
        "sleep_end",
        "lunch_start",
        "lunch_end",
        "dinner_start",
        "dinner_end",
    )
    @classmethod
    def _validate_times(cls, value: str) -> str:
        return normalize_hhmm(value)

    @model_validator(mode="after")
    def _validate_meal_ranges(self) -> ConstraintsConfig:
        if parse_hhmm(self.lunch_end) <= parse_hhmm(self.lunch_start):
            raise ValueError("L'heure de fin du déjeuner doit être postérieure à l'heure de début.")
        if parse_hhmm(self.dinner_end) <= parse_hhmm(self.dinner_start):
            raise ValueError("L'heure de fin du dîner doit être postérieure à l'heure de début.")
        return self


class SchedulingConfig(BaseModel):
    """Paramètres généraux du moteur de planification."""

    horizon_days: Annotated[int, Field(ge=1, le=14)] = 7
    min_free_slot_minutes: Annotated[int, Field(ge=15, le=180)] = 15
    default_break_between_tasks_minutes: Annotated[int, Field(ge=0, le=60)] = 15


class TransportConfig(BaseModel):
    """Configuration transport domicile et ligne de tram T1 Transvilles."""

    enabled: bool = True
    home_address: str = "14 rue Jean Bernier, Valenciennes"
    tram_line: str = "T1"
    nearest_tram_stop: str = "Saint-Waast / Pont Jacob (Ligne T1)"
    walk_to_tram_minutes: Annotated[int, Field(ge=0, le=60)] = 5
    tram_headway_minutes: Annotated[int, Field(ge=1, le=60)] = 10
    offpeak_wait_minutes: Annotated[int, Field(ge=0, le=60)] = 10
    tram_travel_by_campus: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_TRAM_TRAVEL_BY_CAMPUS)
    )

    @field_validator("home_address", "tram_line", "nearest_tram_stop")
    @classmethod
    def _clean_transport_strings(cls, value: str) -> str:
        return value.strip()

    @field_validator("tram_travel_by_campus")
    @classmethod
    def _validate_tram_campus_times(cls, values: dict[str, int]) -> dict[str, int]:
        cleaned: dict[str, int] = {}
        for campus, minutes in values.items():
            key = campus.strip()
            if not key:
                continue
            val = int(minutes)
            if not (0 <= val <= 180):
                raise ValueError(
                    f"Temps de trajet tram invalide pour '{key}' : attendu entre 0 et 180 minutes."
                )
            cleaned[key] = val
        return cleaned


class DynamicAnchorMode(str, Enum):
    """Mode d'ancrage d'une tâche récurrente dynamique."""

    AFTER_LAST_COURSE = "after_last_course"
    FIXED_TIME = "fixed_time"


class DynamicRecurringRule(BaseModel):
    """Tâche récurrente dynamique qui suit la fin des cours (ex: cours particulier)."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    title: str = Field(..., min_length=1)
    enabled: bool = True
    days_of_week: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    duration_minutes: Annotated[int, Field(ge=15, le=480)] = 60
    anchor_mode: DynamicAnchorMode = DynamicAnchorMode.AFTER_LAST_COURSE
    offset_minutes: Annotated[int, Field(ge=0, le=240)] = 30
    fallback_start_time: str = "17:30"
    location: str = ""
    description: str = ""

    @field_validator("title", "location", "description")
    @classmethod
    def _strip_rule_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("title")
    @classmethod
    def _require_non_empty_title(cls, value: str) -> str:
        if not value:
            raise ValueError("Le titre d'une règle dynamique ne peut pas être vide.")
        return value

    @field_validator("days_of_week")
    @classmethod
    def _validate_days_of_week(cls, values: list[int]) -> list[int]:
        cleaned: list[int] = []
        seen: set[int] = set()
        for raw_day in values:
            day = int(raw_day)
            if not (0 <= day <= 6):
                raise ValueError(f"Jour de semaine invalide ({day}) : attendu entre 0 (lundi) et 6 (dimanche).")
            if day not in seen:
                seen.add(day)
                cleaned.append(day)
        if not cleaned:
            raise ValueError("Sélectionne au moins un jour de la semaine pour la règle dynamique.")
        return sorted(cleaned)

    @field_validator("fallback_start_time")
    @classmethod
    def _validate_fallback_time(cls, value: str) -> str:
        return normalize_hhmm(value)


class AppConfig(BaseModel):
    """Configuration complète de SmartPlanner enregistrée dans `config.json`."""

    schema_version: int = 1
    timezone: str = "Europe/Paris"
    timetable_mode: TimetableMode = TimetableMode.AUTO
    ics_url: str = ""
    google_personal_calendar_ids: list[str] = Field(default_factory=lambda: ["primary"])
    google_timetable_calendar_ids: list[str] = Field(default_factory=list)
    google_target_calendar_id: str = "primary"
    known_campuses: list[str] = Field(default_factory=lambda: list(DEFAULT_UPHF_CAMPUSES))
    gemini_api_key: str = ""
    gemini_api_key_overridden: bool = False
    gemini_model: str = "gemini-4-hydrogen"
    course_start_grace_minutes: Annotated[int, Field(ge=0, le=30)] = 5
    constraints: ConstraintsConfig = Field(default_factory=ConstraintsConfig)
    transport: TransportConfig = Field(default_factory=TransportConfig)
    scheduling: SchedulingConfig = Field(default_factory=SchedulingConfig)
    dynamic_rules: list[DynamicRecurringRule] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        tz_name = value.strip() or "Europe/Paris"
        try:
            ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Fuseau horaire IANA invalide : '{tz_name}'.") from exc
        return tz_name

    @field_validator("ics_url", "gemini_api_key", "gemini_model", "google_target_calendar_id")
    @classmethod
    def _strip_strings(cls, value: str) -> str:
        return value.strip()

    @field_validator("google_personal_calendar_ids", "google_timetable_calendar_ids", "known_campuses")
    @classmethod
    def _deduplicate_string_list(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in values:
            val = item.strip()
            if val and val not in seen:
                seen.add(val)
                cleaned.append(val)
        return cleaned

    def get_zoneinfo(self) -> ZoneInfo:
        """Retourne l'objet `ZoneInfo` correspondant au fuseau configuré."""
        return ZoneInfo(self.timezone)
