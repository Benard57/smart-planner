"""Modèles de données Pydantic stricts pour SmartPlanner.

Centralise :
- les événements unifiés (Google Calendar personnel, EDT .ics UPHF, sous-calendrier Google, contraintes),
- les créneaux libres calculés par `scheduler.py`,
- les schémas de sortie JSON structurée utilisés avec le SDK `google-genai`,
- la configuration persistée dans `%LOCALAPPDATA%\\SmartPlanner\\config.json`.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from enum import Enum
from typing import Annotated, Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

_HHMM_REGEX = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_DATE_ISO_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

CognitiveLoad = Literal["light", "medium", "heavy"]


def normalize_hex_color(value: str) -> str:
    """Valide et normalise une couleur hexadécimale `#RRGGBB`."""
    cleaned = str(value or "").strip()
    if not _HEX_COLOR_RE.match(cleaned):
        raise ValueError(f"Couleur hexadécimale invalide '{value}' : format attendu #RRGGBB.")
    return cleaned.upper()


DEFAULT_UI_THEME = "night-bordeaux"

DEFAULT_CATEGORY_COLORS: dict[str, str] = {
    "cours": "#A9B7C6",
    "cours_particulier": "#CF9D7B",
    "perso": "#C49AA6",
    "trajet": "#95929C",
    "courses": "#A8B58A",
    "ia_proposal": "#8C2436",
    "routine": "#A8B58A",
    "soiree": "#B46A72",
}

LEGACY_THEME_MIGRATION: dict[str, str] = {
    "midnight_indigo": "night-bordeaux",
    "rose_quartz": "botanical-cream",
    "matcha_sage": "matcha-bone",
    "sunset_coral": "jungle-brass",
}

THEME_PRESETS: dict[str, dict[str, object]] = {
    "night-bordeaux": {
        "label": "Night Bordeaux",
        "subtitle": "Coffee Bean & Mauve",
        "mode": "dark",
        "accent": "#651926",
        "accent_hover": "#8C2436",
        "swatches": ["#0F0406", "#1C0D11", "#462831", "#651926", "#E2DDE3"],
        "category_colors": {
            "cours": "#A9B7C6",
            "cours_particulier": "#CF9D7B",
            "perso": "#C49AA6",
            "trajet": "#95929C",
            "courses": "#A8B58A",
            "ia_proposal": "#8C2436",
            "routine": "#A8B58A",
            "soiree": "#B46A72",
        },
    },
    "jungle-brass": {
        "label": "Dark Jungle & Brass",
        "subtitle": "Jungle Green & Antique Brass",
        "mode": "dark",
        "accent": "#CF9D7B",
        "accent_hover": "#DCAD8E",
        "swatches": ["#0C1519", "#162127", "#3A3534", "#CF9D7B", "#724B39"],
        "category_colors": {
            "cours": "#9AB3BE",
            "cours_particulier": "#B59F84",
            "perso": "#C48B73",
            "trajet": "#724B39",
            "courses": "#889063",
            "ia_proposal": "#CF9D7B",
            "routine": "#889063",
            "soiree": "#B46A72",
        },
    },
    "botanical-cream": {
        "label": "Vanilla & Rosewood",
        "subtitle": "Vanilla Cream & Blush Petal",
        "mode": "light",
        "accent": "#B46A72",
        "accent_hover": "#9B555D",
        "swatches": ["#FFF7E6", "#FFFFFF", "#F7C8D3", "#B46A72", "#A8B58A"],
        "category_colors": {
            "cours": "#5E7891",
            "cours_particulier": "#8A6D53",
            "perso": "#9D6B84",
            "trajet": "#8C8994",
            "courses": "#6E7F4F",
            "ia_proposal": "#B46A72",
            "routine": "#6E7F4F",
            "soiree": "#C16E7B",
        },
    },
    "matcha-bone": {
        "label": "Kombu & Bone",
        "subtitle": "Bone, Tan & Kombu Green",
        "mode": "light",
        "accent": "#354024",
        "accent_hover": "#485732",
        "swatches": ["#E5D7C4", "#EFE5D6", "#CFB899", "#354024", "#889063"],
        "category_colors": {
            "cours": "#5A6B78",
            "cours_particulier": "#724B39",
            "perso": "#8A5A4A",
            "trajet": "#8F7E68",
            "courses": "#687344",
            "ia_proposal": "#354024",
            "routine": "#687344",
            "soiree": "#94565E",
        },
    },
}

DEFAULT_PARTY_KEYWORDS: list[str] = [
    "soirée",
    "bar",
    "boîte",
    "anniv",
    "fête",
    "gala",
]

DEFAULT_UPHF_CAMPUSES: list[str] = []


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
    ROUTINE = "routine"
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
    ics_uid: str | None = None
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
    smartplanner_kind: str | None = None
    smartplanner_sync_key: str | None = None
    is_train: bool = False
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
    """Tâche saisie par l'utilisatrice avec durée explicite, description, importance, échéance et contraintes."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    raw_text: str = Field(..., min_length=1)
    description: str = ""
    project: str = ""
    importance: Literal["high", "normal", "low"] = "normal"
    due_date: str | None = None
    completed: bool = False
    status: Literal["pending", "placed", "done"] = "pending"
    duration_minutes: Annotated[int, Field(ge=5, le=1440)] | None = None
    remaining_minutes: Annotated[int, Field(ge=0, le=1440)] | None = None
    max_session_minutes: Annotated[int, Field(ge=15, le=480)] | None = None
    cognitive_load: CognitiveLoad = "medium"
    avoid_after_courses: bool = False
    free_days_only: bool = False
    requires_home: bool = False
    buffer_before_next_event_min: Annotated[int, Field(ge=0, le=180)] = 0
    preferred_weekday: Annotated[int, Field(ge=0, le=6)] | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now().astimezone())

    @model_validator(mode="before")
    @classmethod
    def _accept_title_alias(cls, data: object) -> object:
        if isinstance(data, dict) and not data.get("raw_text") and data.get("title"):
            copied = dict(data)
            copied["raw_text"] = copied["title"]
            return copied
        return data

    @field_validator("raw_text")
    @classmethod
    def _strip_raw_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Le texte de la tâche ne peut pas être vide.")
        return cleaned

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("importance", mode="before")
    @classmethod
    def _normalize_importance(cls, value: object) -> str:
        raw = str(value or "").strip().lower()
        mapping = {
            "high": "high",
            "haute": "high",
            "urgente": "high",
            "normal": "normal",
            "normale": "normal",
            "moyenne": "normal",
            "low": "low",
            "basse": "low",
            "faible": "low",
        }
        return mapping.get(raw, "normal")

    @field_validator("due_date", mode="before")
    @classmethod
    def _validate_due_date(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        # Vérifie le format YYYY-MM-DD
        date.fromisoformat(cleaned[:10])
        return cleaned[:10]

    @field_validator("preferred_weekday", mode="before")
    @classmethod
    def _normalize_preferred_weekday(cls, value: object) -> int | None:
        if value is None or value == "" or value == "auto":
            return None
        ival = int(value)
        if 0 <= ival <= 6:
            return ival
        return None

    @field_validator("cognitive_load", mode="before")
    @classmethod
    def _normalize_cognitive_load(cls, value: object) -> str:
        if isinstance(value, str):
            norm = value.strip().lower()
            if norm in ("light", "medium", "heavy"):
                return norm
        return "medium"

    @property
    def title(self) -> str:
        return self.raw_text

    def split_session_durations(self) -> list[int]:
        """Découpe `duration_minutes` en sessions <= `max_session_minutes` (ex. 180 / 60 -> [60, 60, 60])."""
        if self.duration_minutes is None:
            return []
        total = int(self.duration_minutes)
        if self.max_session_minutes is None or total <= self.max_session_minutes:
            return [total]
        cap = int(self.max_session_minutes)
        sessions: list[int] = []
        remaining = total
        while remaining > 0:
            if remaining <= cap:
                sessions.append(remaining)
                break
            if remaining - cap < 15:
                first = remaining // 2
                sessions.append(first)
                sessions.append(remaining - first)
                break
            sessions.append(cap)
            remaining -= cap
        return sessions


TaskItem = TaskInput


HabitTimeSlot = Literal["morning", "noon", "evening"]
GroceryAisle = Literal["Frais", "Épicerie", "Hygiène", "Autre"]


def classify_grocery_aisle(name: str, store: str = "") -> GroceryAisle:
    """Classe automatiquement un article de courses dans Frais, Épicerie, Hygiène ou Autre."""
    low = f"{name or ''}".strip().lower()
    st = f"{store or ''}".strip().lower()

    hygiene_kw = (
        "savon",
        "shampoing",
        "shampooing",
        "gel douche",
        "dentifrice",
        "brosse à dents",
        "brosse a dents",
        "papier toilette",
        "pq",
        "sopalin",
        "essuie-tout",
        "lessive",
        "liquide vaisselle",
        "vaisselle",
        "éponge",
        "eponge",
        "déodorant",
        "deodorant",
        "coton",
        "mouchoir",
        "rasoir",
        "crème hydratante",
        "nettoyant",
        "javel",
        "sac poubelle",
        "sacs poubelle",
        "serviette",
        "tampon",
    )
    if any(k in low for k in hygiene_kw):
        return "Hygiène"

    frais_kw = (
        "lait",
        "beurre",
        "yaourt",
        "fromage",
        "crème fraîche",
        "creme fraiche",
        "crème liquide",
        "creme liquide",
        "œuf",
        "oeuf",
        "poulet",
        "dinde",
        "viande",
        "jambon",
        "steak",
        "bœuf",
        "boeuf",
        "porc",
        "lardon",
        "poisson",
        "saumon",
        "cabillaud",
        "crevette",
        "fruit",
        "légume",
        "legume",
        "tomate",
        "salade",
        "banane",
        "pomme",
        "poire",
        "orange",
        "citron",
        "fraise",
        "carotte",
        "courgette",
        "oignon",
        "ail",
        "avocat",
        "champignon",
        "brocoli",
        "haricot vert",
        "poivron",
        "concombre",
        "épinard",
        "epinard",
        "charcuterie",
        "surgelé",
        "surgele",
        "pâte brisée",
        "pate brisee",
        "pâte feuilletée",
        "pate feuilletee",
        "pain frais",
        "baguette",
    )
    if any(k in low for k in frais_kw) or "primeur" in st or "surgel" in st or "boucherie" in st:
        return "Frais"

    epicerie_kw = (
        "pâte",
        "pate",
        "riz",
        "farine",
        "sucre",
        "sel",
        "poivre",
        "huile",
        "vinaigre",
        "sauce",
        "conserve",
        "café",
        "cafe",
        "thé",
        "the",
        "chocolat",
        "biscuit",
        "gâteau",
        "gateau",
        "céréale",
        "cereale",
        "confiture",
        "miel",
        "eau",
        "jus",
        "soda",
        "coca",
        "pain de mie",
        "pain",
        "épice",
        "epice",
        "curry",
        "lentille",
        "pois chiche",
        "thon",
        "maïs",
        "mais",
        "chips",
        "noix",
        "amande",
        "noisette",
        "compote",
        "flocon",
        "avoine",
        "semoule",
        "quinoa",
        "bouillon",
        "moutarde",
        "ketchup",
        "mayonnaise",
    )
    if any(k in low for k in epicerie_kw):
        return "Épicerie"

    return "Autre"


class RoutineHabit(BaseModel):
    """Habitude / routine quotidienne suivie par créneau (Matin/Midi/Soir) avec streak."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    title: str = Field(..., min_length=1)
    time_slot: HabitTimeSlot = "morning"
    duration_minutes: Annotated[int, Field(ge=5, le=120)] = 10
    target_days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    completions: dict[str, bool] = Field(default_factory=dict)
    checked_today: bool = False
    auto_schedule: bool = False
    preferred_time: str = "08:30"
    enabled: bool = True

    @field_validator("time_slot", mode="before")
    @classmethod
    def _normalize_time_slot(cls, value: object) -> HabitTimeSlot:
        raw = str(value or "").strip().lower()
        mapping: dict[str, HabitTimeSlot] = {
            "morning": "morning",
            "matin": "morning",
            "noon": "noon",
            "midi": "noon",
            "afternoon": "noon",
            "evening": "evening",
            "soir": "evening",
            "night": "evening",
        }
        return mapping.get(raw, "morning")

    @field_validator("title")
    @classmethod
    def _strip_habit_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Le titre d'une routine ne peut pas être vide.")
        return cleaned

    @field_validator("target_days")
    @classmethod
    def _validate_target_days(cls, values: list[int]) -> list[int]:
        cleaned = sorted({int(d) for d in values})
        if not cleaned or any(d < 0 or d > 6 for d in cleaned):
            raise ValueError("target_days doit contenir des indices entre 0 (Lundi) et 6 (Dimanche).")
        return cleaned

    @field_validator("completions")
    @classmethod
    def _validate_completions(cls, values: dict[str, bool]) -> dict[str, bool]:
        cleaned: dict[str, bool] = {}
        for day_key, done in values.items():
            key_str = str(day_key).strip()
            if _DATE_ISO_REGEX.match(key_str) and bool(done):
                cleaned[key_str] = True
        return cleaned

    @field_validator("preferred_time")
    @classmethod
    def _validate_preferred_time(cls, value: str) -> str:
        return normalize_hhmm(value)

    def compute_streak(self, reference_date: date | None = None) -> int:
        """Calcule le nombre de jours cibles consécutifs validés jusqu'à `reference_date`.

        Si `reference_date` est un jour cible non encore coché aujourd'hui, repart du jour
        cible précédent afin de ne pas réinitialiser la série avant la fin de la journée.
        """
        ref = reference_date or date.today()
        target_set = set(self.target_days)
        if not target_set:
            return 0

        cursor = ref
        if cursor.weekday() in target_set and not self.completions.get(cursor.isoformat(), False):
            cursor = cursor - timedelta(days=1)

        streak = 0
        # Remonter au maximum 366 jours pour calculer la série en cours
        for _ in range(366):
            if cursor.weekday() not in target_set:
                cursor = cursor - timedelta(days=1)
                continue
            if self.completions.get(cursor.isoformat(), False):
                streak += 1
                cursor = cursor - timedelta(days=1)
            else:
                break
        return streak

    def compute_week_regularity(self, reference_date: date | None = None) -> tuple[int, int]:
        """Retourne `(jours_validés, jours_cibles)` sur la semaine Lundi → Dimanche en cours."""
        ref = reference_date or date.today()
        monday = ref - timedelta(days=ref.weekday())
        target_set = set(self.target_days)
        done = 0
        total = 0
        for offset in range(7):
            day_d = monday + timedelta(days=offset)
            if day_d.weekday() in target_set:
                total += 1
                if self.completions.get(day_d.isoformat(), False):
                    done += 1
        return done, total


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
    task_id: str | None = None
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

    bedtime_target: str = "23:30"
    wake_target: str = "07:30"
    morning_prep_minutes: Annotated[int, Field(ge=0, le=180)] = 30
    sleep_start: str = "23:30"
    sleep_end: str = "07:30"
    lunch_enabled: bool = True
    lunch_start: str = "12:00"
    lunch_end: str = "13:30"
    lunch_min_duration_min: Annotated[int, Field(ge=15, le=120)] = 45
    dinner_enabled: bool = True
    dinner_start: str = "19:30"
    dinner_end: str = "20:30"
    commute_minutes: Annotated[int, Field(ge=0, le=180)] = 22
    noisy_task_start: str = "09:00"
    noisy_task_end: str = "20:00"
    party_buffer: PartyBufferConfig = Field(default_factory=PartyBufferConfig)

    @model_validator(mode="before")
    @classmethod
    def _sync_sleep_target_aliases(cls, data: object) -> object:
        """Assure la rétrocompatibilité entre `sleep_start`/`sleep_end` et `bedtime_target`/`wake_target`."""
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        has_bed = bool(copied.get("bedtime_target"))
        has_sleep_s = bool(copied.get("sleep_start"))
        if has_bed and not has_sleep_s:
            copied["sleep_start"] = copied["bedtime_target"]
        elif has_sleep_s and not has_bed:
            copied["bedtime_target"] = copied["sleep_start"]

        has_wake = bool(copied.get("wake_target"))
        has_sleep_e = bool(copied.get("sleep_end"))
        if has_wake and not has_sleep_e:
            copied["sleep_end"] = copied["wake_target"]
        elif has_sleep_e and not has_wake:
            copied["wake_target"] = copied["sleep_end"]
        return copied

    @field_validator(
        "bedtime_target",
        "wake_target",
        "sleep_start",
        "sleep_end",
        "lunch_start",
        "lunch_end",
        "dinner_start",
        "dinner_end",
        "noisy_task_start",
        "noisy_task_end",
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
        if parse_hhmm(self.noisy_task_end) <= parse_hhmm(self.noisy_task_start):
            raise ValueError("L'heure de fin des tâches bruyantes doit être postérieure à l'heure de début.")
        return self


class SchedulingConfig(BaseModel):
    """Paramètres généraux du moteur de planification."""

    horizon_days: Annotated[int, Field(ge=1, le=28)] = 14
    min_free_slot_minutes: Annotated[int, Field(ge=15, le=180)] = 15
    default_break_between_tasks_minutes: Annotated[int, Field(ge=0, le=60)] = 15


PlaceVerificationStatus = Literal["empty", "verified", "manual", "unverified"]


class PlaceLocation(BaseModel):
    """Lieu nommé du profil utilisateur (domicile, école/travail, salle de sport)."""

    label: str = ""
    address: str = ""
    city: str = ""
    postcode: str = ""
    lat: float | None = None
    lon: float | None = None
    status: PlaceVerificationStatus = "empty"
    source: str = ""

    @field_validator("label", "address", "city", "postcode", "source", mode="before")
    @classmethod
    def _strip_place_text(cls, value: object) -> str:
        return str(value or "").strip()

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: object) -> str:
        raw = str(value or "").strip().lower()
        return raw if raw in ("empty", "verified", "manual", "unverified") else "empty"

    @model_validator(mode="after")
    def _sync_verification_status(self) -> PlaceLocation:
        has_coords = self.lat is not None and self.lon is not None
        has_text = bool(self.label or self.address or self.city)
        if has_coords:
            if self.status in ("empty", "unverified"):
                self.status = "verified"
        elif not has_text:
            self.status = "empty"
            self.source = ""
        elif self.status in ("empty", "verified"):
            # Un lieu sans coordonnées ne peut jamais être marqué « vérifié »
            self.status = "unverified"
        return self

    @property
    def is_verified(self) -> bool:
        return self.status == "verified" and self.lat is not None and self.lon is not None

    @property
    def display(self) -> str:
        """Retourne un libellé lisible pour l'UI et le calcul de trajet."""
        if self.label and self.address and self.label.lower() not in self.address.lower():
            return f"{self.label} — {self.address}"
        if self.address and self.city and self.city.lower() not in self.address.lower():
            return f"{self.address}, {self.city}"
        return self.address or self.city or self.label


class ProfilePlaces(BaseModel):
    """Lieux nommés du profil : `home`, `work_or_school`, `gym` (aucune valeur perso en dur)."""

    home: PlaceLocation = Field(default_factory=PlaceLocation)
    work_or_school: PlaceLocation = Field(default_factory=PlaceLocation)
    gym: PlaceLocation = Field(default_factory=PlaceLocation)

    @model_validator(mode="before")
    @classmethod
    def _accept_string_shorthands(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        for key in ("home", "work_or_school", "gym"):
            val = copied.get(key)
            if isinstance(val, str):
                copied[key] = {"address": val.strip()}
            elif val is None and key in copied:
                copied[key] = {}
        return copied


class TransportConfig(BaseModel):
    """Configuration du trajet automatique (domicile local, transports à proximité et pack campus optionnel)."""

    enabled: bool = True
    home_address: str = ""
    home_city: str = ""
    home_postcode: str = ""
    tram_line: str = ""
    nearest_tram_stop: str = ""
    campus_stop: str = ""
    walk_to_tram_minutes: Annotated[int, Field(ge=0, le=60)] = 5
    campus_walk_minutes: Annotated[int, Field(ge=0, le=60)] = 5
    tram_ride_minutes: Annotated[int, Field(ge=1, le=60)] = 10
    commute_mode: Literal["transit", "walk", "bike", "car", "tram", "auto"] = "transit"
    destination_modes: dict[str, Literal["tram", "walk"]] = Field(default_factory=dict)
    walk_minutes_by_destination: dict[str, int] = Field(default_factory=dict)
    parents_home_address: str = ""
    main_train_route: str = ""
    train_station_margin_minutes: Annotated[int, Field(ge=0, le=60)] = 10
    home_lat: float | None = None
    home_lon: float | None = None
    campus_pack: Literal["auto", "insa_hdf_valenciennes", "none"] = "auto"
    transport_provider: str = ""
    nearby_stops: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator(
        "home_address",
        "home_city",
        "home_postcode",
        "tram_line",
        "nearest_tram_stop",
        "campus_stop",
        "parents_home_address",
        "main_train_route",
        "transport_provider",
    )
    @classmethod
    def _clean_transport_strings(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("campus_pack", mode="before")
    @classmethod
    def _normalize_campus_pack(cls, value: object) -> str:
        raw = str(value or "").strip().lower()
        return raw if raw in ("auto", "insa_hdf_valenciennes", "none") else "auto"

    @field_validator("nearby_stops", mode="before")
    @classmethod
    def _normalize_nearby_stops(cls, value: object) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, dict) and item.get("name")][:20]

    @field_validator("commute_mode", mode="before")
    @classmethod
    def _normalize_commute_mode(cls, value: object) -> str:
        raw = str(value or "").strip().lower()
        if raw == "drive":
            return "car"
        return raw if raw in ("transit", "walk", "bike", "car", "tram", "auto") else "transit"

    @field_validator("destination_modes", mode="before")
    @classmethod
    def _normalize_destination_modes(cls, value: object) -> dict[str, str]:
        if not isinstance(value, dict):
            return {}
        cleaned: dict[str, str] = {}
        for k, v in value.items():
            key = str(k or "").strip().lower()
            mode = str(v or "").strip().lower()
            if key and mode in ("tram", "walk"):
                cleaned[key] = mode
        return cleaned

    @field_validator("walk_minutes_by_destination", mode="before")
    @classmethod
    def _normalize_walk_minutes(cls, value: object) -> dict[str, int]:
        if not isinstance(value, dict):
            return {}
        cleaned: dict[str, int] = {}
        for k, v in value.items():
            key = str(k or "").strip().lower()
            try:
                mins = int(v)
            except (TypeError, ValueError):
                continue
            if key and 1 <= mins <= 120:
                cleaned[key] = mins
        return cleaned


class DynamicAnchorMode(str, Enum):
    """Mode d'ancrage d'une tâche récurrente dynamique."""

    AFTER_LAST_COURSE = "after_last_course"
    FIXED_TIME = "fixed_time"


class DynamicRecurringRule(BaseModel):
    """Tâche récurrente dynamique qui suit la fin des cours ou une heure fixe."""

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

    @model_validator(mode="before")
    @classmethod
    def _accept_v2_aliases(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        if "weekday" in copied and "days_of_week" not in copied and copied["weekday"] is not None:
            copied["days_of_week"] = [int(copied["weekday"])]
        if "buffer_minutes" in copied and "offset_minutes" not in copied and copied["buffer_minutes"] is not None:
            copied["offset_minutes"] = int(copied["buffer_minutes"])
        if "anchor" in copied and "anchor_mode" not in copied and copied["anchor"]:
            raw_anchor = str(copied["anchor"]).strip().lower()
            if raw_anchor in ("after_last_class", "after_last_course"):
                copied["anchor_mode"] = DynamicAnchorMode.AFTER_LAST_COURSE.value
            elif raw_anchor in ("fixed_time", "fixed"):
                copied["anchor_mode"] = DynamicAnchorMode.FIXED_TIME.value
        return copied

    @property
    def weekday(self) -> int:
        return self.days_of_week[0] if self.days_of_week else 0

    @property
    def anchor(self) -> str:
        return "after_last_class" if self.anchor_mode == DynamicAnchorMode.AFTER_LAST_COURSE else "fixed_time"

    @property
    def buffer_minutes(self) -> int:
        return self.offset_minutes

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


class GroceryStore(BaseModel):
    """Magasin favori configuré localement pour les courses multi-magasins."""

    name: str = Field(..., min_length=1)
    area: str = ""
    lat: float | None = None
    lon: float | None = None
    avg_shop_minutes: Annotated[int, Field(ge=5, le=120)] = 15

    @field_validator("name", "area")
    @classmethod
    def _strip_store_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("name")
    @classmethod
    def _require_store_name(cls, value: str) -> str:
        if not value:
            raise ValueError("Le nom du magasin ne peut pas être vide.")
        return value


def default_generic_stores() -> list[GroceryStore]:
    """Magasins génériques neutres par défaut (modifiables dans les réglages)."""
    return [
        GroceryStore(name="Supermarché", area="", avg_shop_minutes=15),
        GroceryStore(name="Primeur / Frais", area="", avg_shop_minutes=12),
        GroceryStore(name="Surgelés", area="", avg_shop_minutes=10),
        GroceryStore(name="Pharmacie / Hygiène", area="", avg_shop_minutes=10),
    ]


STORE_PRESETS: tuple[GroceryStore, ...] = tuple(default_generic_stores())


class GroceryItemInput(BaseModel):
    """Article de liste de courses associé à un magasin et à un rayon."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    name: str = Field(..., min_length=1)
    store: str = Field(..., min_length=1)
    quantity: str = ""
    aisle: GroceryAisle = "Autre"
    checked: bool = False

    @field_validator("name", "store", "quantity")
    @classmethod
    def _strip_item_fields(cls, value: str) -> str:
        return value.strip()

    @field_validator("aisle", mode="before")
    @classmethod
    def _normalize_aisle(cls, value: object) -> GroceryAisle:
        raw = str(value or "").strip().lower()
        mapping: dict[str, GroceryAisle] = {
            "frais": "Frais",
            "épicerie": "Épicerie",
            "epicerie": "Épicerie",
            "hygiène": "Hygiène",
            "hygiene": "Hygiène",
            "autre": "Autre",
        }
        return mapping.get(raw, "Autre")

    @model_validator(mode="after")
    def _auto_classify_aisle(self) -> GroceryItemInput:
        if self.aisle == "Autre":
            self.aisle = classify_grocery_aisle(self.name, self.store)
        return self


class MealPlanEntry(BaseModel):
    """Plat prévu dans le menu hebdomadaire (Déjeuner ou Dîner avec nombre de portions)."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    dish_name: str = Field(..., min_length=1)
    meal_type: Literal["lunch", "dinner"] = "dinner"
    day_label: str = ""
    servings: Annotated[int, Field(ge=1, le=12)] = 2

    @field_validator("dish_name", "day_label")
    @classmethod
    def _strip_meal_strings(cls, value: str) -> str:
        return value.strip()

    @field_validator("dish_name")
    @classmethod
    def _require_dish_name(cls, value: str) -> str:
        if not value:
            raise ValueError("Le nom du plat ne peut pas être vide.")
        return value


class MealGroceryIngredient(BaseModel):
    """Ingrédient concret extrait d'un menu hebdomadaire avec quantité/unité et magasin cible."""

    name: str = Field(..., min_length=1, description="Nom précis de l'ingrédient (ex: Blancs de poulet, Riz basmati).")
    quantity: str = Field(..., min_length=1, description="Quantité et unité précises (ex: 400 g, 6 œufs, 1 L, 2 boîtes).")
    store: str = Field(..., min_length=1, description="Magasin favori le plus pertinent parmi les magasins configurés.")
    aisle: str = Field(default="Épicerie", description="Rayon du magasin (Fruits & Légumes, Boucherie/Frais, Surgelés, Crèmerie, Épicerie).")
    from_meals: list[str] = Field(default_factory=list, description="Plats du menu utilisant cet ingrédient.")

    @field_validator("name", "quantity", "store", "aisle")
    @classmethod
    def _strip_ingredient_fields(cls, value: str) -> str:
        return value.strip()


class MealsToGroceriesProposal(BaseModel):
    """Sortie structurée de l'IA convertissant un menu hebdomadaire en ingrédients par magasin."""

    ingredients: list[MealGroceryIngredient] = Field(default_factory=list)
    summary: str = ""


class WeeklyMealPlanProposal(BaseModel):
    """Proposition de menu hebdomadaire générée par l'IA."""

    meals: list[MealPlanEntry] = Field(default_factory=list)
    summary: str = ""


class UserIdentity(BaseModel):
    """Coordonnées enregistrées dans Réglages pour le pré-remplissage de réservations externes."""

    first_name: str = ""
    last_name: str = ""
    phone: str = ""
    email: str = ""

    @field_validator("first_name", "last_name", "phone", "email")
    @classmethod
    def _strip_identity(cls, value: str) -> str:
        return value.strip()


class RecurringGroceryItem(BaseModel):
    """Article de courses récurrent (Drive) avec fréquence."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    name: str = Field(..., min_length=1)
    quantity: str = "1"
    store: str = "Supermarché"
    frequency: Literal["weekly", "biweekly", "monthly"] = "weekly"
    enabled: bool = True
    aisle: str = ""

    @field_validator("name", "quantity", "store", "aisle")
    @classmethod
    def _strip_rec_grocery(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("name")
    @classmethod
    def _require_rec_grocery_name(cls, value: str) -> str:
        if not value:
            raise ValueError("Le nom de l'article récurrent ne peut pas être vide.")
        return value


class DriveCartFillResult(BaseModel):
    """Résultat du remplissage automatique du panier Drive."""

    provider: str
    status: Literal["ready_for_checkout", "paused_login", "playwright_unavailable", "failed"]
    added_items: list[str] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    message: str = ""
    profile_dir: str = ""
    checkout_url: str = ""
    screenshot_path: str | None = None


class AppointmentRequest(BaseModel):
    """Demande de recherche et prise de rendez-vous externe avec contraintes EDT."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    title: str = Field(..., min_length=1)
    provider_name: str = ""
    service_label: str = ""
    booking_url: str = ""
    duration_minutes: Annotated[int, Field(ge=5, le=480)] = 45
    target_window_days: Annotated[int, Field(ge=1, le=60)] = 14
    user_identity: UserIdentity | None = None
    no_courses_same_day: bool = True
    min_gap_before_next_event_minutes: Annotated[int, Field(ge=0, le=360)] = 60
    preferred_time_range: tuple[str, str] = ("09:30", "18:30")
    is_recurring: bool = False
    recurrence_weeks: Annotated[int, Field(ge=1, le=52)] = 4
    status: Literal["pending", "matched", "booked", "paused_verification"] = "pending"

    @field_validator("title", "provider_name", "service_label", "booking_url")
    @classmethod
    def _strip_appt_strings(cls, value: str) -> str:
        return value.strip()

    @field_validator("title")
    @classmethod
    def _require_appt_title(cls, value: str) -> str:
        if not value:
            raise ValueError("Le titre du rendez-vous ne peut pas être vide.")
        return value

    @field_validator("preferred_time_range", mode="before")
    @classmethod
    def _validate_preferred_range(cls, value: object) -> tuple[str, str]:
        if isinstance(value, (list, tuple)) and len(value) == 2:
            s = normalize_hhmm(str(value[0]))
            e = normalize_hhmm(str(value[1]))
            if parse_hhmm(e) <= parse_hhmm(s):
                raise ValueError("La fin de preferred_time_range doit être postérieure au début.")
            return (s, e)
        raise ValueError("preferred_time_range doit être une paire (HH:MM, HH:MM).")


class ExternalAppointmentSlot(BaseModel):
    """Créneau disponible détecté sur un site de réservation externe (ou collé manuellement)."""

    slot_id: str = Field(default_factory=lambda: uuid4().hex[:8])
    start: datetime
    end: datetime
    provider_name: str = ""
    booking_url: str = ""
    raw_label: str = ""

    @model_validator(mode="after")
    def _validate_slot(self) -> ExternalAppointmentSlot:
        if self.end <= self.start:
            raise ValueError("La fin du créneau externe doit être postérieure au début.")
        return self


class AppointmentMatch(BaseModel):
    """Créneau externe scoré et validé vis-à-vis de l'emploi du temps."""

    request_id: str
    request_title: str
    provider_name: str = ""
    booking_url: str = ""
    slot: ExternalAppointmentSlot
    score: float
    free_after_minutes: int
    is_course_free_day: bool
    headline: str
    rationale: str = ""


class AppointmentBookingResult(BaseModel):
    """Résultat d'une tentative de réservation automatique via Playwright."""

    status: Literal["booked", "paused_verification", "fallback_manual", "failed"]
    message: str
    screenshot_path: str | None = None
    calendar_event_id: str | None = None
    booking_url: str = ""


class GroceryAisleGroup(BaseModel):
    """Groupe d'articles triés par rayon à l'intérieur d'un magasin."""

    aisle: str = Field(..., description="Nom du rayon (ex: Fruits & Légumes, Boucherie/Frais, Épicerie, Surgelés, Hygiène).")
    items: list[str] = Field(default_factory=list, description="Articles à prendre dans ce rayon.")


class GroceryStoreStop(BaseModel):
    """Étape ordonnée d'un magasin dans la tournée optimale."""

    store: str
    order_index: int = Field(..., ge=1)
    address_hint: str = ""
    estimated_travel_minutes: int = Field(default=8, ge=0)
    estimated_shop_minutes: int = Field(default=15, ge=5)
    aisles: list[GroceryAisleGroup] = Field(default_factory=list)


class GrocerySlotRecommendation(BaseModel):
    """Créneau libre de la semaine recommandé pour effectuer la tournée de courses."""

    slot_id: str
    day_label: str
    start_iso: str
    end_iso: str
    rationale: str


class GroceryOptimizationProposal(BaseModel):
    """Sortie structurée de l'IA pour l'optimisation des courses par rayons et itinéraire."""

    departure_label: str = "Domicile"
    return_label: str = "Domicile"
    route_summary: str = ""
    total_travel_minutes: int = Field(default=0, ge=0)
    total_shop_minutes: int = Field(default=0, ge=0)
    total_duration_minutes: int = Field(default=0, ge=0)
    stops: list[GroceryStoreStop] = Field(default_factory=list)
    recommended_slots: list[GrocerySlotRecommendation] = Field(default_factory=list)
    assistant_summary: str = ""


class IdeaNote(BaseModel):
    """Idée en vrac capturée rapidement dans la planche d'idées."""

    id: str = Field(default_factory=lambda: f"idea-{uuid4().hex[:8]}")
    text: str = Field(..., min_length=1, max_length=400)
    created_at_iso: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @field_validator("text")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("L'idée ne peut pas être vide.")
        return cleaned


class LocalConfirmedEvent(BaseModel):
    """Créneau confirmé localement dans SmartPlanner (fonctionne avec ou sans Google Calendar)."""

    id: str = Field(default_factory=lambda: f"loc-{uuid4().hex[:10]}")
    title: str = Field(..., min_length=1, max_length=240)
    start_iso: str = Field(..., min_length=10)
    end_iso: str = Field(..., min_length=10)
    description: str = ""
    location: str = ""
    category: str = "personnel"
    status: Literal["confirmed"] = "confirmed"
    synced_google: bool = False
    google_event_id: str | None = None
    google_calendar_id: str | None = None
    task_id: str | None = None
    original_task_text: str = ""
    original_duration_minutes: int | None = None
    original_due_date: str | None = None
    original_importance: Literal["high", "normal", "low"] = "normal"
    placed_minutes: int | None = None

    def to_calendar_event(self, tz: ZoneInfo) -> CalendarEvent:
        s_dt = datetime.fromisoformat(self.start_iso.replace("Z", "+00:00"))
        e_dt = datetime.fromisoformat(self.end_iso.replace("Z", "+00:00"))
        s_dt = s_dt.replace(tzinfo=tz) if s_dt.tzinfo is None else s_dt.astimezone(tz)
        e_dt = e_dt.replace(tzinfo=tz) if e_dt.tzinfo is None else e_dt.astimezone(tz)
        is_commute = (self.category or "").strip().lower() == "trajet"
        return CalendarEvent(
            id=self.id,
            title=self.title,
            start=s_dt,
            end=e_dt,
            source=EventSource.CONSTRAINT if is_commute else EventSource.GOOGLE_PERSONAL,
            constraint_kind=ConstraintKind.COMMUTE if is_commute else None,
            description=self.description or None,
            location=self.location or None,
            is_smartplanner_created=True,
        )


MobileCaptureKind = Literal["grocery", "event", "task", "idea"]


class MobileCaptureTriageResult(BaseModel):
    """Schéma JSON retourné par Gemini pour le tri d'une capture mobile brute."""

    kind: MobileCaptureKind = "task"
    title: str = Field(..., min_length=1, max_length=240)
    date_iso: str | None = None
    start_time: str | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    due_date: str | None = None
    quantity: str = Field(default="", max_length=80)
    store: str = Field(default="Supermarché", max_length=80)
    rationale: str = Field(default="", max_length=240)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("Le titre trié ne peut pas être vide.")
        return cleaned

    @field_validator("date_iso", "due_date", mode="before")
    @classmethod
    def _normalize_optional_date(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned or not _DATE_ISO_REGEX.match(cleaned):
            return None
        return cleaned

    @field_validator("start_time", mode="before")
    @classmethod
    def _normalize_optional_time(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned or not _HHMM_REGEX.match(cleaned):
            return None
        h, m = cleaned.split(":")
        return f"{int(h):02d}:{int(m):02d}"


class MobileInboxItem(BaseModel):
    """Capture mobile triée par l'IA, en attente de validation dans la carte « À valider »."""

    id: str = Field(default_factory=lambda: f"mob-{uuid4().hex[:8]}")
    raw_text: str = Field(..., min_length=1, max_length=500)
    kind: MobileCaptureKind = "task"
    title: str = Field(..., min_length=1, max_length=240)
    source_label: str = Field(default="Mobile", max_length=40)
    date_iso: str | None = None
    start_time: str | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    due_date: str | None = None
    quantity: str = Field(default="", max_length=80)
    store: str = Field(default="Supermarché", max_length=80)
    rationale: str = Field(default="", max_length=240)
    inbox_event_id: str | None = None
    created_at_iso: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @field_validator("raw_text", "title")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("Le texte d'une capture mobile ne peut pas être vide.")
        return cleaned

    @field_validator("date_iso", "due_date", mode="before")
    @classmethod
    def _clean_dates(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned if _DATE_ISO_REGEX.match(cleaned) else None

    @field_validator("start_time", mode="before")
    @classmethod
    def _clean_start_time(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned or not _HHMM_REGEX.match(cleaned):
            return None
        h, m = cleaned.split(":")
        return f"{int(h):02d}:{int(m):02d}"


AIProviderMode = Literal["gemini", "ollama", "gemini_then_ollama", "ollama_then_gemini"]


class OllamaConfig(BaseModel):
    """Configuration du moteur IA local Ollama (modèle compact 7B–14B)."""

    base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:7b"
    timeout_seconds: Annotated[float, Field(ge=2.0, le=120.0)] = 20.0

    @field_validator("base_url")
    @classmethod
    def _clean_base_url(cls, value: str) -> str:
        cleaned = str(value or "").strip().rstrip("/")
        if not cleaned:
            return "http://127.0.0.1:11434"
        if not cleaned.startswith(("http://", "https://")):
            cleaned = f"http://{cleaned}"
        return cleaned

    @field_validator("model")
    @classmethod
    def _clean_model(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        return cleaned or "qwen2.5:7b"


class AppConfig(BaseModel):
    """Configuration complète de SmartPlanner enregistrée dans `config.json`."""

    schema_version: int = 1
    profile_id: str = "default"
    profile_label: str = ""
    school_or_workplace: str = ""
    places: ProfilePlaces = Field(default_factory=ProfilePlaces)
    onboarding_completed: bool = False
    timezone: str = "Europe/Paris"
    timetable_mode: TimetableMode = TimetableMode.AUTO
    ics_url: str = ""
    google_personal_calendar_ids: list[str] = Field(default_factory=lambda: ["primary"])
    google_timetable_calendar_ids: list[str] = Field(default_factory=list)
    google_target_calendar_id: str = "primary"
    google_ics_sync_calendar_id: str = "primary"
    auto_sync_to_google: bool = True
    auto_sync_ics_to_google: bool = False
    known_campuses: list[str] = Field(default_factory=list)
    gemini_api_key: str = ""
    gemini_api_key_overridden: bool = False
    gemini_model: str = "gemini-3.5-flash-lite"
    ai_proxy_url: str = ""
    ai_provider: AIProviderMode = "gemini"
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    tasks_api_url: str = ""
    tasks_api_token: str = ""
    update_manifest_url: str = ""

    @field_validator("tasks_api_url", "ai_proxy_url", mode="before")
    @classmethod
    def _normalize_tasks_api_url(cls, value: Any) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            return ""
        if "://" not in cleaned:
            cleaned = f"http://{cleaned}"
        return cleaned.rstrip("/")
    course_start_grace_minutes: Annotated[int, Field(ge=0, le=30)] = 5
    constraints: ConstraintsConfig = Field(default_factory=ConstraintsConfig)
    transport: TransportConfig = Field(default_factory=TransportConfig)
    scheduling: SchedulingConfig = Field(default_factory=SchedulingConfig)
    work_intensity: Literal["relax", "balanced", "productive"] = "balanced"
    dynamic_rules: list[DynamicRecurringRule] = Field(default_factory=list)
    recurring_dynamic_events: list[DynamicRecurringRule] = Field(default_factory=list)
    todo_tasks: list[TaskInput] = Field(default_factory=list)
    idea_notes: list[IdeaNote] = Field(default_factory=list)
    mobile_inbox: list[MobileInboxItem] = Field(default_factory=list)
    local_confirmed_events: list[LocalConfirmedEvent] = Field(default_factory=list)
    routines: list[RoutineHabit] = Field(default_factory=list)
    last_reset_date: str | None = None
    ui_theme: str = DEFAULT_UI_THEME
    theme_preset: str = DEFAULT_UI_THEME
    category_colors: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_CATEGORY_COLORS))
    favorite_stores: list[GroceryStore] = Field(default_factory=default_generic_stores)
    grocery_items: list[GroceryItemInput] = Field(default_factory=list)
    recurring_groceries: list[RecurringGroceryItem] = Field(default_factory=list)
    recurring_grocery_reminder_enabled: bool = True
    last_drive_provider: str = ""
    meal_plan: list[MealPlanEntry] = Field(default_factory=list)
    user_identity: UserIdentity = Field(default_factory=UserIdentity)
    appointment_requests: list[AppointmentRequest] = Field(default_factory=list)
    dismissed_ics_events: list[str] = Field(default_factory=list)
    hidden_dismissed_ics_events: list[str] = Field(default_factory=list)
    show_dismissed_courses: bool = True

    def get_all_dynamic_rules(self) -> list[DynamicRecurringRule]:
        """Retourne l'union dédupliquée de `dynamic_rules` et `recurring_dynamic_events`."""
        combined: list[DynamicRecurringRule] = []
        seen_ids: set[str] = set()
        for rule in (*self.dynamic_rules, *self.recurring_dynamic_events):
            if rule.id not in seen_ids:
                seen_ids.add(rule.id)
                combined.append(rule)
        return combined

    @field_validator("ai_provider", mode="before")
    @classmethod
    def _validate_ai_provider(cls, value: object) -> str:
        raw = str(value or "").strip().lower()
        valid = {"gemini", "ollama", "gemini_then_ollama", "ollama_then_gemini"}
        return raw if raw in valid else "gemini"

    @field_validator("work_intensity", mode="before")
    @classmethod
    def _validate_work_intensity(cls, value: object) -> str:
        raw = str(value or "").strip().lower()
        mapping = {
            "relax": "relax",
            "cool": "relax",
            "detente": "relax",
            "détente": "relax",
            "balanced": "balanced",
            "equilibre": "balanced",
            "équilibré": "balanced",
            "productive": "productive",
            "productif": "productive",
            "intense": "productive",
        }
        return mapping.get(raw, "balanced")

    @field_validator("ui_theme", "theme_preset", mode="before")
    @classmethod
    def _validate_theme_preset(cls, value: object) -> str:
        cleaned = str(value or "").strip() or DEFAULT_UI_THEME
        cleaned = LEGACY_THEME_MIGRATION.get(cleaned, cleaned)
        return cleaned if cleaned in THEME_PRESETS else DEFAULT_UI_THEME

    @model_validator(mode="before")
    @classmethod
    def _sync_ui_theme_and_preset(cls, data: object) -> object:
        if isinstance(data, dict):
            copied = dict(data)
            raw_ui = copied.get("ui_theme")
            raw_preset = copied.get("theme_preset")
            if raw_ui and not raw_preset:
                copied["theme_preset"] = raw_ui
            elif raw_preset and not raw_ui:
                copied["ui_theme"] = raw_preset
            return copied
        return data

    @field_validator("category_colors")
    @classmethod
    def _validate_category_colors(cls, values: dict[str, str]) -> dict[str, str]:
        merged = dict(DEFAULT_CATEGORY_COLORS)
        for key, raw_color in values.items():
            k = key.strip()
            if k in merged and raw_color:
                merged[k] = normalize_hex_color(raw_color)
        return merged

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        tz_name = value.strip() or "Europe/Paris"
        try:
            ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Fuseau horaire IANA invalide : '{tz_name}'.") from exc
        return tz_name

    @field_validator(
        "ics_url",
        "gemini_api_key",
        "gemini_model",
        "google_target_calendar_id",
        "google_ics_sync_calendar_id",
        "profile_id",
        "profile_label",
        "school_or_workplace",
        "update_manifest_url",
    )
    @classmethod
    def _strip_strings(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator(
        "google_personal_calendar_ids",
        "google_timetable_calendar_ids",
        "known_campuses",
        "dismissed_ics_events",
        "hidden_dismissed_ics_events",
    )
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

    @model_validator(mode="after")
    def _sync_profile_places(self) -> AppConfig:
        """Synchronise `places` (`home`, `work_or_school`, `gym`) avec les champs legacy."""
        # Home <-> transport.home_*
        if not self.places.home.address and self.transport.home_address:
            self.places.home.address = self.transport.home_address
        elif self.places.home.address and not self.transport.home_address:
            self.transport.home_address = self.places.home.address

        if not self.places.home.city and self.transport.home_city:
            self.places.home.city = self.transport.home_city
        elif self.places.home.city and not self.transport.home_city:
            self.transport.home_city = self.places.home.city

        if not self.places.home.postcode and self.transport.home_postcode:
            self.places.home.postcode = self.transport.home_postcode
        elif self.places.home.postcode and not self.transport.home_postcode:
            self.transport.home_postcode = self.places.home.postcode

        if self.places.home.lat is None and self.transport.home_lat is not None and self.places.home.status != "manual":
            self.places.home.lat = self.transport.home_lat
        elif self.places.home.lat is not None and self.transport.home_lat is None:
            self.transport.home_lat = self.places.home.lat

        if self.places.home.lon is None and self.transport.home_lon is not None and self.places.home.status != "manual":
            self.places.home.lon = self.transport.home_lon
        elif self.places.home.lon is not None and self.transport.home_lon is None:
            self.transport.home_lon = self.places.home.lon

        # Recalcule le statut de home après synchronisation éventuelle depuis transport
        if self.places.home.lat is not None and self.places.home.lon is not None:
            if self.places.home.status in ("empty", "unverified"):
                self.places.home.status = "verified"
        elif (self.places.home.address or self.places.home.city or self.places.home.label) and self.places.home.status == "empty":
            self.places.home.status = "unverified"

        # work_or_school <-> school_or_workplace
        if not self.places.work_or_school.address and not self.places.work_or_school.label and self.school_or_workplace:
            self.places.work_or_school.address = self.school_or_workplace
            if self.places.work_or_school.status == "empty":
                self.places.work_or_school.status = "unverified"
        elif self.places.work_or_school.display and not self.school_or_workplace:
            self.school_or_workplace = self.places.work_or_school.display

        return self

    def get_zoneinfo(self) -> ZoneInfo:
        """Retourne l'objet `ZoneInfo` correspondant au fuseau configuré."""
        return ZoneInfo(self.timezone)
