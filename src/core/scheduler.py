"""Moteur de planification hybride déterministe + IA pour SmartPlanner.

Ce module combine :
1. Fusion et déduplication des événements `.ics` (UPHF) et Google Calendar.
2. Génération déterministe des contraintes quotidiennes :
   - sommeil,
   - repas adaptatifs (déjeuner / dîner décalés ou ajustés si un cours chevauche),
   - trajets domicile <-> campus (avant le 1er cours et après le dernier cours du jour),
   - tampon « lendemain de soirée » (fin 00h30–06h00 ou mot-clé festif -> matinée bloquée jusqu'à 11h00).
3. Calcul mathématique des créneaux libres (`FreeSlot`) par soustraction d'intervalles
   (heure de départ arrondie aux 15 min supérieures, micro-trous < 15 min ignorés).
4. Orchestration de `GeminiSchedulerService` avec guardrails déterministes anti-chevauchement
   (recalage automatique ou bascule en `UnscheduledTask` avec explication en français).
"""

from __future__ import annotations

import logging
import math
import re
import threading
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from difflib import SequenceMatcher
from typing import Sequence
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from src.core.fr_parser import (
    classify_gemini_fallback_reason,
    is_matteo_gym_text,
    parse_french_datetime,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintKind,
    ConstraintsConfig,
    DynamicAnchorMode,
    EventSource,
    FreeSlot,
    PartyBufferConfig,
    ProposedEvent,
    ScheduleProposal,
    TaskInput,
    TimetableMode,
    TransportConfig,
    UnscheduledTask,
    ValidatedProposedEvent,
    parse_hhmm,
)
from src.services.gemini_service import (
    GeminiSchedulerService,
    GeminiServiceError,
    sanitize_natural_text,
)
from src.services.google_calendar import GoogleCalendarService, detect_is_train_event
from src.services.ics_service import ICSService
from src.services.location_transport_service import is_campus_pack_active, resolve_campus_building
from src.services.transvilles_service import TransvillesT1Service

logger = logging.getLogger("smartplanner.scheduler")

_FRENCH_WEEKDAYS = (
    "Lundi",
    "Mardi",
    "Mercredi",
    "Jeudi",
    "Vendredi",
    "Samedi",
    "Dimanche",
)
_FRENCH_MONTHS = (
    "",
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)

_TITLE_PREFIX_RE = re.compile(r"^(?:cm|td|tp|auto|exam(?:en)?|ds|partiel)\s*[:\-–—]?\s+", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")

MAX_PROPOSED_DURATION_MINUTES = 480  # 8h max pour un seul bloc
MIN_PROPOSED_DURATION_MINUTES = 10  # autorise les micro-tâches (préréglage 10m)
MAX_AUTO_RELOCATION_HOURS = 24


class SchedulingResult(BaseModel):
    """Résultat complet d'une session de planification prêt pour la prévisualisation UI."""

    window_start: datetime
    window_end: datetime
    events: list[CalendarEvent] = Field(default_factory=list)
    dynamic_events: list[CalendarEvent] = Field(default_factory=list)
    routine_events: list[CalendarEvent] = Field(default_factory=list)
    constraint_blocks: list[CalendarEvent] = Field(default_factory=list)
    free_slots: list[FreeSlot] = Field(default_factory=list)
    proposed_events: list[ValidatedProposedEvent] = Field(default_factory=list)
    unscheduled_tasks: list[UnscheduledTask] = Field(default_factory=list)
    assistant_summary: str = ""
    party_context_notes: list[str] = Field(default_factory=list)
    guardrail_notes: list[str] = Field(default_factory=list)
    fallback_used: bool = False
    fallback_reason: str = ""


# ---------------------------------------------------------------------------
# Utilitaires temps, texte et intervalles
# ---------------------------------------------------------------------------


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_only.lower().strip()


def _normalize_title_for_dedup(title: str) -> str:
    norm = _normalize_text(title)
    norm = _TITLE_PREFIX_RE.sub("", norm)
    norm = _NON_ALNUM_RE.sub(" ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def format_french_day_label(dt: datetime) -> str:
    """Formate une date en libellé français lisible (ex: `Vendredi 4 décembre`)."""
    return f"{_FRENCH_WEEKDAYS[dt.weekday()]} {dt.day} {_FRENCH_MONTHS[dt.month]}"


_SHORT_FRENCH_MONTHS = (
    "",
    "janv.",
    "févr.",
    "mars",
    "avr.",
    "mai",
    "juin",
    "juil.",
    "août",
    "sept.",
    "oct.",
    "nov.",
    "déc.",
)


def get_calendar_week_bounds(
    reference_dt: datetime,
    *,
    week_offset: int = 0,
    tz: ZoneInfo | None = None,
) -> tuple[datetime, datetime]:
    """Calcule les bornes `[Lundi 00:00, Lundi suivant 00:00)` de la semaine calendaire.

    La 1ʳᵉ colonne (index 0) est toujours le Lundi et la 7ᵉ colonne (index 6) le Dimanche.
    """
    ref_local = (
        reference_dt.astimezone(tz)
        if (tz is not None and reference_dt.tzinfo is not None)
        else (reference_dt.replace(tzinfo=tz) if tz is not None else reference_dt)
    )
    monday_date = ref_local.date() - timedelta(days=ref_local.weekday()) + timedelta(days=7 * week_offset)
    week_start = datetime.combine(monday_date, time(0, 0), tzinfo=ref_local.tzinfo)
    week_end = week_start + timedelta(days=7)
    return week_start, week_end


def format_french_week_label(monday: date) -> str:
    """Formate un libellé de semaine calendaire (ex: `Semaine du 30 nov. au 6 déc. 2026`)."""
    sunday = monday + timedelta(days=6)
    if monday.year != sunday.year:
        return (
            f"Semaine du {monday.day} {_SHORT_FRENCH_MONTHS[monday.month]} {monday.year} "
            f"au {sunday.day} {_SHORT_FRENCH_MONTHS[sunday.month]} {sunday.year}"
        )
    if monday.month == sunday.month:
        return f"Semaine du {monday.day} au {sunday.day} {_SHORT_FRENCH_MONTHS[sunday.month]} {sunday.year}"
    return (
        f"Semaine du {monday.day} {_SHORT_FRENCH_MONTHS[monday.month]} "
        f"au {sunday.day} {_SHORT_FRENCH_MONTHS[sunday.month]} {sunday.year}"
    )


def round_up_15_minutes(dt: datetime, tz: ZoneInfo | None = None) -> datetime:
    """Arrondit `dt` aux 15 minutes supérieures (sans jamais créer d'heure DST invalide)."""
    target_tz = tz or (dt.tzinfo if isinstance(dt.tzinfo, ZoneInfo) else None)
    local_dt = dt.astimezone(target_tz) if (target_tz and dt.tzinfo) else dt
    if local_dt.tzinfo is None and target_tz is not None:
        local_dt = local_dt.replace(tzinfo=target_tz)

    dt_clean = local_dt.replace(second=0, microsecond=0)
    needs_bump = local_dt.second > 0 or local_dt.microsecond > 0
    minute_mod = dt_clean.minute % 15

    if minute_mod == 0 and not needs_bump:
        return dt_clean

    delta_minutes = (15 - minute_mod) if minute_mod != 0 else 15
    if dt_clean.tzinfo is not None:
        utc_shifted = dt_clean.astimezone(timezone.utc) + timedelta(minutes=delta_minutes)
        return utc_shifted.astimezone(dt_clean.tzinfo)
    return dt_clean + timedelta(minutes=delta_minutes)


def _merge_intervals(intervals: Sequence[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Fusionne les intervalles qui se chevauchent ou se touchent."""
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return []
    merged: list[tuple[datetime, datetime]] = [valid[0]]
    for start, end in valid[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _subtract_intervals(
    window_start: datetime,
    window_end: datetime,
    busy_intervals: Sequence[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """Retourne les sous-intervalles libres de `[window_start, window_end]` hors `busy_intervals`."""
    if window_end <= window_start:
        return []

    clipped = [
        (max(s, window_start), min(e, window_end))
        for s, e in busy_intervals
        if e > window_start and s < window_end
    ]
    merged_busy = _merge_intervals(clipped)

    gaps: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for b_start, b_end in merged_busy:
        if b_start > cursor:
            gaps.append((cursor, b_start))
        cursor = max(cursor, b_end)

    if cursor < window_end:
        gaps.append((cursor, window_end))
    return gaps


def _clip_interval(
    start: datetime,
    end: datetime,
    window_start: datetime,
    window_end: datetime,
) -> tuple[datetime, datetime] | None:
    clipped_start = max(start, window_start)
    clipped_end = min(end, window_end)
    if clipped_end <= clipped_start:
        return None
    return clipped_start, clipped_end


# ---------------------------------------------------------------------------
# 1. Fusion et déduplication des événements
# ---------------------------------------------------------------------------


_TRAIN_NUMBER_RE = re.compile(r"\b(?:tgv|inoui|ouigo|ter|ic|train)\s*(?:n[°o]?\s*)?(\d{3,6})\b", re.IGNORECASE)


def is_train_event(ev: CalendarEvent) -> bool:
    """Indique si un événement correspond à un trajet en train (ex: SNCF Connect Lille Europe – Lorraine TGV)."""
    if ev.is_train:
        return True
    if ev.is_holiday or ev.is_course or ev.source == EventSource.CONSTRAINT:
        return False
    return detect_is_train_event(ev.title, ev.location, ev.description)


def _extract_train_number(ev: CalendarEvent) -> str | None:
    text = _normalize_text(f"{ev.title} {ev.description or ''}")
    m = _TRAIN_NUMBER_RE.search(text)
    return m.group(1) if m else None


def _event_richness_score(ev: CalendarEvent) -> tuple[int, int, int, int, int, int, int]:
    """Score permettant de conserver la version la plus riche en cas de doublon."""
    return (
        0 if ev.smartplanner_kind == "ics_course" else 1,
        1 if ev.campus else 0,
        1 if ev.course_type else 0,
        1 if ev.location else 0,
        1 if ev.description else 0,
        1 if ev.source == EventSource.ICS_TIMETABLE else 0,
        len(ev.description or "") + len(ev.title or ""),
    )


def _titles_are_similar(title_a: str, title_b: str) -> bool:
    norm_a = _normalize_title_for_dedup(title_a)
    norm_b = _normalize_title_for_dedup(title_b)
    if not norm_a or not norm_b:
        return norm_a == norm_b
    if norm_a == norm_b:
        return True
    if min(len(norm_a), len(norm_b)) >= 4 and (norm_a in norm_b or norm_b in norm_a):
        return True
    return SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.78


def _is_duplicate_event(existing: CalendarEvent, candidate: CalendarEvent) -> bool:
    # Même identifiant exact au sein de la même source
    if existing.source == candidate.source and existing.id == candidate.id:
        return True

    # Même clé de synchronisation SmartPlanner (ex. cours .ics miroité sur Google Calendar)
    if (
        existing.smartplanner_sync_key
        and candidate.smartplanner_sync_key
        and existing.smartplanner_sync_key == candidate.smartplanner_sync_key
    ):
        return True

    start_diff = abs((existing.start - candidate.start).total_seconds())
    end_diff = abs((existing.end - candidate.end).total_seconds())

    # Déduplication dédiée des trajets de train (SNCF Connect + auto-import Gmail / multi-agendas)
    if is_train_event(existing) and is_train_event(candidate):
        if start_diff <= 300 and end_diff <= 300:
            return True
        num_a = _extract_train_number(existing)
        num_b = _extract_train_number(candidate)
        if num_a and num_b and num_a == num_b and existing.start.date() == candidate.start.date():
            return True

    # Horaires quasi identiques (<= 60 secondes d'écart)
    if start_diff > 60 or end_diff > 60:
        return False

    # Même UID iCalendar (cours .ics et sa copie synchronisée dans Google Calendar)
    if existing.ics_uid and candidate.ics_uid and existing.ics_uid == candidate.ics_uid:
        return True

    # Déduplication des vacances / pauses pédagogiques identiques
    if existing.is_holiday and candidate.is_holiday:
        return _titles_are_similar(existing.title, candidate.title)

    # Déduplication des cours apparaissant à la fois dans .ics et sous-calendrier Google EDT (ou miroir SmartPlanner)
    if (existing.is_course or existing.smartplanner_kind == "ics_course") and (
        candidate.is_course or candidate.smartplanner_kind == "ics_course"
    ):
        return _titles_are_similar(existing.title, candidate.title)

    # Doublon strict dans la même source (ex: 2 agendas persos partageant le même événement)
    if existing.source == candidate.source:
        return _titles_are_similar(existing.title, candidate.title)

    return False


def merge_events(
    ics_events: Sequence[CalendarEvent],
    google_events: Sequence[CalendarEvent],
    *,
    tz: ZoneInfo | None = None,
) -> list[CalendarEvent]:
    """Fusionne et déduplique les événements `.ics` et Google Calendar.

    - Déduplique les cours présents simultanément dans le `.ics` et dans un
      sous-calendrier Google EDT (même créneau + titre similaire) en conservant
      l'entrée la plus riche en métadonnées (campus, type de séance, salle).
    - Préserve `is_holiday=True` sans jamais les requalifier en cours.
    """
    combined = list(ics_events) + list(google_events)
    if tz is not None:
        normalized: list[CalendarEvent] = []
        for ev in combined:
            if ev.start.tzinfo != tz or ev.end.tzinfo != tz:
                normalized.append(
                    ev.model_copy(
                        update={
                            "start": ev.start.astimezone(tz),
                            "end": ev.end.astimezone(tz),
                        }
                    )
                )
            else:
                normalized.append(ev)
        combined = normalized

    merged: list[CalendarEvent] = []
    for candidate in combined:
        matched_index: int | None = None
        for idx, existing in enumerate(merged):
            if _is_duplicate_event(existing, candidate):
                matched_index = idx
                break

        if matched_index is None:
            merged.append(candidate)
        else:
            existing = merged[matched_index]
            if _event_richness_score(candidate) > _event_richness_score(existing):
                merged[matched_index] = candidate

    merged.sort(key=lambda ev: (ev.start, ev.end, ev.title))
    return merged


# ---------------------------------------------------------------------------
# 2. Contraintes fixes : Sommeil, Trajets Transvilles T1, Repas adaptatifs, Soirée
# ---------------------------------------------------------------------------


def _matches_party_keyword(event: CalendarEvent, keywords: Sequence[str]) -> str | None:
    """Retourne le premier mot-clé festif trouvé dans le titre/description, ou `None`."""
    haystack = _normalize_text(f"{event.title} {event.description or ''}")
    if not haystack:
        return None

    for raw_kw in keywords:
        kw = _normalize_text(raw_kw)
        if not kw:
            continue
        if len(kw) <= 3:
            # Mot court (ex: "bar") : évite les faux positifs comme "barème" ou "rhubarbe"
            pattern = rf"\b{re.escape(kw)}s?\b"
        else:
            # Préfixe de mot (ex: "anniv" -> "anniversaire", "soirée" -> "soirées")
            pattern = rf"\b{re.escape(kw)}"
        if re.search(pattern, haystack):
            return raw_kw
    return None


def _time_in_window(t: time, start_t: time, end_t: time) -> bool:
    if start_t <= end_t:
        return start_t <= t <= end_t
    # Fenêtre traversant minuit (ex: 23:30 -> 06:00)
    return t >= start_t or t <= end_t


def _detect_party_recoveries(
    events: Sequence[CalendarEvent],
    party_cfg: PartyBufferConfig,
    tz: ZoneInfo,
) -> dict[date, tuple[datetime, list[str]]]:
    """Identifie les matinées à protéger suite à un événement personnel tardif ou festif.

    Retourne `{recovery_date: (latest_event_end, [trigger_titles])}`.
    """
    if not party_cfg.enabled:
        return {}

    win_start = parse_hhmm(party_cfg.end_window_start)
    win_end = parse_hhmm(party_cfg.end_window_end)
    recoveries: dict[date, tuple[datetime, list[str]]] = {}

    for ev in events:
        # Uniquement événements personnels chronométrés (jamais les cours ni les journées entières)
        if not ev.is_personal_google or ev.is_all_day or ev.is_holiday:
            continue

        ev_end_local = ev.end.astimezone(tz)
        end_t = ev_end_local.time()
        late_night_match = _time_in_window(end_t, win_start, win_end)
        keyword_match = _matches_party_keyword(ev, party_cfg.keywords)

        if not late_night_match and keyword_match is None:
            continue

        # Si l'événement finit après minuit (<= win_end, ex: 00:00..06:00), le lendemain = date de fin
        # Sinon (événement festif en soirée avant minuit), le lendemain = jour suivant
        if end_t <= win_end:
            recovery_day = ev_end_local.date()
        else:
            recovery_day = ev_end_local.date() + timedelta(days=1)

        if recovery_day in recoveries:
            prev_end, titles = recoveries[recovery_day]
            if ev.title not in titles:
                titles.append(ev.title)
            recoveries[recovery_day] = (max(prev_end, ev_end_local), titles)
        else:
            recoveries[recovery_day] = (ev_end_local, [ev.title])

    return recoveries


def _build_sleep_blocks(
    window_start: datetime,
    window_end: datetime,
    constraints: ConstraintsConfig,
    tz: ZoneInfo,
) -> list[CalendarEvent]:
    sleep_start_t = parse_hhmm(constraints.sleep_start)
    sleep_end_t = parse_hhmm(constraints.sleep_end)
    blocks: list[CalendarEvent] = []

    current_day = window_start.date() - timedelta(days=1)
    last_day = window_end.date() + timedelta(days=1)

    while current_day <= last_day:
        s_dt = datetime.combine(current_day, sleep_start_t, tzinfo=tz)
        if sleep_end_t <= sleep_start_t:
            e_dt = datetime.combine(current_day + timedelta(days=1), sleep_end_t, tzinfo=tz)
        else:
            e_dt = datetime.combine(current_day, sleep_end_t, tzinfo=tz)

        clipped = _clip_interval(s_dt, e_dt, window_start, window_end)
        if clipped is not None:
            c_start, c_end = clipped
            blocks.append(
                CalendarEvent(
                    id=f"constraint-sleep-{current_day.isoformat()}",
                    title="Sommeil",
                    start=c_start,
                    end=c_end,
                    source=EventSource.CONSTRAINT,
                    constraint_kind=ConstraintKind.SLEEP,
                    description=f"Repos nocturne ({constraints.sleep_start} – {constraints.sleep_end})",
                )
            )
        current_day += timedelta(days=1)

    return blocks


def _resolve_course_destination_key(
    location_hint: str,
    campus: str | None,
    *,
    campus_pack_active: bool = True,
) -> tuple[str, str]:
    """Identifie le bâtiment campus depuis le pack campus optionnel (si actif), sinon générique."""
    if campus_pack_active:
        combined = f"{location_hint or ''} {campus or ''}".strip()
        building = resolve_campus_building(combined)
        if building is not None:
            return (str(building["key"]), str(building.get("label") or building["key"]))
        norm = _normalize_text(combined)
        if re.search(r"\bclj\s*[123]?\b|claudin\s+le\s*jeune", norm):
            return ("claudin_lejeune", "Claudin Le Jeune")
        if "carpeaux" in norm:
            return ("carpeaux", "Carpeaux")
        return ("default", campus or "Campus Mont Houy")
    return ("default", campus or "Campus")


def _resolve_commute_mode_for_course(
    transport: TransportConfig | None,
    dest_key: str,
) -> str:
    """Retourne le mode de trajet (`walk`, `bike`, `car`, `transit`, `tram`) selon la préférence."""
    if transport is None:
        return "tram"
    if transport.commute_mode in ("walk", "bike", "car", "transit", "tram"):
        return transport.commute_mode
    # Mode `auto` : choisit par destination (ex: Carpeaux à pied, Claudin Le Jeune en tram)
    return transport.destination_modes.get(dest_key, "tram")


def _resolve_direct_mode_minutes(
    mode: str,
    transport: TransportConfig | None,
    constraints: ConstraintsConfig,
    dest_key: str,
) -> tuple[int, str]:
    """Retourne `(duree_min, libelle_mode)` pour les modes directs (marche, vélo, voiture)."""
    if mode == "walk":
        return (_resolve_walk_minutes(transport, dest_key), "À pied")
    if mode == "bike":
        mins = max(5, int(constraints.commute_minutes or 12))
        return (mins, "À vélo")
    if mode == "car":
        mins = max(5, int(constraints.commute_minutes or 15))
        return (mins, "En voiture")
    return (_resolve_walk_minutes(transport, dest_key), "À pied")


def _resolve_walk_minutes(transport: TransportConfig | None, dest_key: str) -> int:
    if transport is not None and transport.walk_minutes_by_destination:
        if dest_key in transport.walk_minutes_by_destination:
            return max(1, int(transport.walk_minutes_by_destination[dest_key]))
        if "default" in transport.walk_minutes_by_destination:
            return max(1, int(transport.walk_minutes_by_destination["default"]))
    if dest_key == "carpeaux":
        return 8
    if dest_key == "claudin_lejeune":
        return 15
    return 10


def is_in_matteo_closure_period(day: date) -> bool:
    """Période de fermeture / vacances de fin d'année (du 21 décembre au 4 janvier inclus)."""
    return (day.month == 12 and day.day >= 21) or (day.month == 1 and day.day <= 4)


_LORRAINE_DEST_RE = re.compile(
    r"\b(?:lorraine\s+tgv|pont[\s\-]?a[\s\-]?mousson|maidieres)\b",
    re.IGNORECASE,
)


def is_lorraine_bound_train(ev: CalendarEvent) -> bool:
    """Retourne True si l'événement est un train vers Lorraine TGV / Pont-à-Mousson / Maidières."""
    if not is_train_event(ev):
        return False
    norm = _normalize_text(f"{ev.title} {ev.location or ''} {ev.description or ''}")
    return bool(_LORRAINE_DEST_RE.search(norm))


def is_valenciennes_departure_train(ev: CalendarEvent) -> bool:
    """Retourne True si l'événement est un train au départ de Valenciennes (ex. Valenciennes → Lille)."""
    if not is_train_event(ev):
        return False
    norm = _normalize_text(f"{ev.title} {ev.location or ''} {ev.description or ''}")
    if _LORRAINE_DEST_RE.search(norm):
        return False
    # Exclut les trains arrivant À Valenciennes (ex. "Lille -> Valenciennes" / "Train to Valenciennes")
    if re.search(r"(?:->|→|vers|to)\s+valenciennes\b", norm):
        return False
    if "valenciennes" in norm:
        return True
    if re.search(r"\b(?:lille\s+flandres|lille\s+europe|(?:to|vers|->|→)\s+lille)\b", norm):
        return True
    return False


def _build_train_approach_commute_blocks(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    tz: ZoneInfo,
    transport: TransportConfig | None,
) -> list[CalendarEvent]:
    """Calcule le bloc tram d'approche vers la Gare de Valenciennes avant un train au départ de Valenciennes
    (profil Mattéo), en tenant compte de la marge en gare et du point de départ (Chemin Vert ou cours sur le campus)."""
    margin_min = max(0, int(transport.train_station_margin_minutes)) if transport is not None else 10
    walk_home_to_tram = int(transport.walk_to_tram_minutes) if transport is not None else 2
    origin_stop = (transport.nearest_tram_stop if transport is not None else "Chemin Vert") or "Chemin Vert"

    existing_commute_spans: list[tuple[datetime, datetime]] = [
        (ev.start.astimezone(tz), ev.end.astimezone(tz))
        for ev in events
        if not ev.is_all_day
        and not ev.is_holiday
        and (ev.constraint_kind == ConstraintKind.COMMUTE or (ev.title or "").lower().startswith("tram gare"))
    ]

    def _already_covered(s_dt: datetime, e_dt: datetime) -> bool:
        for es, ee in existing_commute_spans:
            if abs((es - s_dt).total_seconds()) <= 300 and abs((ee - e_dt).total_seconds()) <= 300:
                return True
        return False

    courses = [
        ev for ev in events
        if ev.is_course and not ev.is_all_day and not ev.is_holiday and not is_train_event(ev)
    ]

    blocks: list[CalendarEvent] = []
    seen_keys: set[tuple[str, str]] = set()
    for idx, ev in enumerate(events):
        if ev.is_all_day or ev.is_holiday or not is_valenciennes_departure_train(ev):
            continue
        train_start = ev.start.astimezone(tz)
        if train_start <= window_start or (train_start - timedelta(hours=1)) >= window_end:
            continue

        target_arrival = train_start - timedelta(minutes=margin_min)
        train_day = train_start.date()

        # Vérifie si Mattéo a un cours sur le campus juste avant ce train (dans les 2h30 précédentes)
        prior_courses = [
            c for c in courses
            if c.start.astimezone(tz).date() == train_day
            and c.start.astimezone(tz) < train_start
            and c.end.astimezone(tz) >= (train_start - timedelta(minutes=150))
        ]
        prev_course = max(prior_courses, key=lambda c: c.end.astimezone(tz)) if prior_courses else None

        if prev_course is not None:
            # Départ depuis le campus (Mont Houy / Carpeaux / Claudin Lejeune) : 4 min marche + 17 min tram + 2 min quai
            walk_campus_stop = 4
            tram_campus_gare = 17
            walk_platform = 2
            tram_dep = target_arrival - timedelta(minutes=tram_campus_gare + walk_platform)
            leave_time = tram_dep - timedelta(minutes=walk_campus_stop)
            campus_lbl = prev_course.campus or "Campus Mont Houy"
            course_end = prev_course.end.astimezone(tz)
            if leave_time < course_end:
                title = (
                    f"Tram Gare · Quitter le cours à {leave_time.strftime('%H:%M')} "
                    f"→ Tram {tram_dep.strftime('%H:%M')} → Gare {target_arrival.strftime('%H:%M')} "
                    f"(marge {margin_min} min)"
                )
                desc = (
                    f"Départ anticipé du cours ({prev_course.title}, fin {course_end.strftime('%H:%M')}) "
                    f"à {leave_time.strftime('%H:%M')} depuis {campus_lbl} (4 min marche) → "
                    f"Tram {tram_dep.strftime('%H:%M')} → Gare de Valenciennes {target_arrival.strftime('%H:%M')} "
                    f"({margin_min} min avant le train de {train_start.strftime('%H:%M')})."
                )
            else:
                title = (
                    f"Tram Gare · Départ {campus_lbl} {leave_time.strftime('%H:%M')} "
                    f"→ Tram {tram_dep.strftime('%H:%M')} → Gare {target_arrival.strftime('%H:%M')} "
                    f"(marge {margin_min} min)"
                )
                desc = (
                    f"Départ {campus_lbl} à {leave_time.strftime('%H:%M')} après {prev_course.title} (4 min marche) → "
                    f"Tram {tram_dep.strftime('%H:%M')} → Gare de Valenciennes {target_arrival.strftime('%H:%M')} "
                    f"({margin_min} min avant le train de {train_start.strftime('%H:%M')})."
                )
        else:
            # Départ depuis le domicile / Chemin Vert : 2 min marche + 14 min tram + 2 min quai
            tram_cv_gare = 14
            walk_platform = 2
            tram_dep = target_arrival - timedelta(minutes=tram_cv_gare + walk_platform)
            leave_time = tram_dep - timedelta(minutes=walk_home_to_tram)
            title = (
                f"Tram Gare · {origin_stop} {tram_dep.strftime('%H:%M')} "
                f"→ Gare {target_arrival.strftime('%H:%M')} (marge {margin_min} min)"
            )
            desc = (
                f"Départ domicile à {leave_time.strftime('%H:%M')} ({walk_home_to_tram} min marche vers {origin_stop}) → "
                f"Tram {tram_dep.strftime('%H:%M')} → Gare de Valenciennes {target_arrival.strftime('%H:%M')} "
                f"({margin_min} min avant le train de {train_start.strftime('%H:%M')})."
            )

        clipped = _clip_interval(leave_time, train_start, window_start, window_end)
        if clipped is None:
            continue
        key = (clipped[0].strftime("%Y%m%d%H%M"), clipped[1].strftime("%Y%m%d%H%M"))
        if key in seen_keys or _already_covered(clipped[0], clipped[1]):
            continue
        seen_keys.add(key)
        blocks.append(
            CalendarEvent(
                id=f"constraint-commute-train-{idx}-{train_start.strftime('%Y%m%d%H%M')}",
                title=title,
                start=clipped[0],
                end=clipped[1],
                source=EventSource.CONSTRAINT,
                constraint_kind=ConstraintKind.COMMUTE,
                location="Gare de Valenciennes",
                description=desc,
            )
        )
    return blocks


def _build_commute_blocks(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    constraints: ConstraintsConfig,
    tz: ZoneInfo,
    *,
    grace_minutes: int = 0,
    transport: TransportConfig | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    profile_id: str = "default",
) -> list[CalendarEvent]:
    """Ajoute Trajet aller avant le 1er cours et Trajet retour après le dernier cours (Tram T1/T2 ou à pied)."""
    courses_by_day: dict[date, list[CalendarEvent]] = {}
    trains_by_day: dict[date, list[CalendarEvent]] = {}
    for ev in events:
        if ev.is_all_day or ev.is_holiday:
            continue
        if is_train_event(ev):
            trains_by_day.setdefault(ev.start.astimezone(tz).date(), []).append(ev)
            continue
        if not ev.is_course:
            continue
        day = ev.start.astimezone(tz).date()
        if profile_id == "matteo" and is_in_matteo_closure_period(day):
            continue
        courses_by_day.setdefault(day, []).append(ev)

    use_t1 = transport is None or transport.enabled
    t1_service = transvilles_service or TransvillesT1Service(timezone=str(tz))
    grace_delta = timedelta(minutes=max(0, grace_minutes))

    blocks: list[CalendarEvent] = []
    for day, day_courses in sorted(courses_by_day.items()):
        first_course = min(day_courses, key=lambda c: (c.start, c.end))
        last_course = max(day_courses, key=lambda c: (c.end, c.start))

        first_start = first_course.start.astimezone(tz)
        first_end = first_course.end.astimezone(tz)
        last_end = last_course.end.astimezone(tz)

        # Sur le profil Mattéo, si un train au départ de Valenciennes (ou vers Lorraine TGV)
        # suit directement le dernier cours, on ne génère pas de trajet retour campus → domicile.
        skip_campus_return = False
        if profile_id == "matteo":
            for tr in trains_by_day.get(day, ()):
                tr_start = tr.start.astimezone(tz)
                if (
                    (is_valenciennes_departure_train(tr) or is_lorraine_bound_train(tr))
                    and (last_end - timedelta(minutes=30)) <= tr_start <= (last_end + timedelta(minutes=120))
                ):
                    skip_campus_return = True
                    break

        if use_t1:
            walk_home = transport.walk_to_tram_minutes if transport is not None else 9
            walk_campus = transport.campus_walk_minutes if transport is not None else 4
            home_addr = (transport.home_address if transport is not None else "") or "Domicile"
            pack_active = True if transport is None else is_campus_pack_active(transport)
            origin_stop = (
                (transport.nearest_tram_stop if transport is not None else "")
                or ("Nungesser" if pack_active else "Arrêt proche")
            )

            first_loc_hint = f"{first_course.location or ''} {first_course.title or ''}".strip()
            first_dest_key, first_dest_label = _resolve_course_destination_key(
                first_loc_hint,
                first_course.campus,
                campus_pack_active=pack_active,
            )
            first_mode = _resolve_commute_mode_for_course(transport, first_dest_key)

            if first_mode in ("walk", "bike", "car"):
                direct_min, mode_label = _resolve_direct_mode_minutes(
                    first_mode, transport, constraints, first_dest_key
                )
                aller_end = min(first_start + grace_delta, first_end)
                aller_start = aller_end - timedelta(minutes=direct_min)
                clipped = _clip_interval(aller_start, aller_end, window_start, window_end)
                if clipped is not None:
                    blocks.append(
                        CalendarEvent(
                            id=f"constraint-commute-aller-{day.isoformat()}",
                            title=f"Trajet aller · {mode_label} ({direct_min} min → {first_dest_label})",
                            start=clipped[0],
                            end=clipped[1],
                            source=EventSource.CONSTRAINT,
                            constraint_kind=ConstraintKind.COMMUTE,
                            campus=first_course.campus or ("Campus Mont Houy" if pack_active else "Campus"),
                            location=first_course.location,
                            description=(
                                f"{mode_label} · Départ {clipped[0].strftime('%H:%M')} ({home_addr}) "
                                f"→ {first_dest_label} {clipped[1].strftime('%H:%M')} ({direct_min} min)"
                            ),
                        )
                    )
            else:
                outbound = t1_service.find_best_outbound_trip(
                    first_start,
                    walk_to_stop_min=walk_home,
                    campus_walk_min=walk_campus,
                    grace_min=grace_minutes,
                    home_address=home_addr,
                    origin_stop=origin_stop,
                    location=first_loc_hint,
                    campus=first_course.campus,
                )
                aller_end = min(outbound.arrive_destination_dt, first_end)
                clipped = _clip_interval(outbound.home_departure_dt, aller_end, window_start, window_end)
                if clipped is not None:
                    blocks.append(
                        CalendarEvent(
                            id=f"constraint-commute-aller-{day.isoformat()}",
                            title=f"Trajet aller · {outbound.tram_label}",
                            start=clipped[0],
                            end=clipped[1],
                            source=EventSource.CONSTRAINT,
                            constraint_kind=ConstraintKind.COMMUTE,
                            campus=first_course.campus or "Campus Mont Houy",
                            location=first_course.location,
                            description=outbound.detail_description,
                        )
                    )

            last_loc_hint = f"{last_course.location or ''} {last_course.title or ''}".strip()
            last_dest_key, last_dest_label = _resolve_course_destination_key(
                last_loc_hint,
                last_course.campus,
                campus_pack_active=pack_active,
            )
            last_mode = _resolve_commute_mode_for_course(transport, last_dest_key)

            if skip_campus_return:
                pass
            elif last_mode in ("walk", "bike", "car"):
                direct_min, mode_label = _resolve_direct_mode_minutes(
                    last_mode, transport, constraints, last_dest_key
                )
                retour_start = last_end
                retour_end = last_end + timedelta(minutes=direct_min)
                clipped_ret = _clip_interval(retour_start, retour_end, window_start, window_end)
                if clipped_ret is not None:
                    blocks.append(
                        CalendarEvent(
                            id=f"constraint-commute-retour-{day.isoformat()}",
                            title=f"Trajet retour · {mode_label} ({direct_min} min ← {last_dest_label})",
                            start=clipped_ret[0],
                            end=clipped_ret[1],
                            source=EventSource.CONSTRAINT,
                            constraint_kind=ConstraintKind.COMMUTE,
                            campus=last_course.campus or ("Campus Mont Houy" if pack_active else "Campus"),
                            location=last_course.location,
                            description=(
                                f"{mode_label} · Sortie {last_dest_label} {clipped_ret[0].strftime('%H:%M')} "
                                f"→ Domicile {clipped_ret[1].strftime('%H:%M')} ({direct_min} min)"
                            ),
                        )
                    )
            else:
                retour = t1_service.find_best_return_trip(
                    last_end,
                    walk_to_stop_min=walk_home,
                    campus_walk_min=walk_campus,
                    home_address=home_addr,
                    origin_stop=origin_stop,
                    location=last_loc_hint,
                    campus=last_course.campus,
                )
                clipped_ret = _clip_interval(
                    retour.leave_origin_dt,
                    retour.arrive_destination_dt,
                    window_start,
                    window_end,
                )
                if clipped_ret is not None:
                    blocks.append(
                        CalendarEvent(
                            id=f"constraint-commute-retour-{day.isoformat()}",
                            title=f"Trajet retour · {retour.tram_label}",
                            start=clipped_ret[0],
                            end=clipped_ret[1],
                            source=EventSource.CONSTRAINT,
                            constraint_kind=ConstraintKind.COMMUTE,
                            campus=last_course.campus or "Campus Mont Houy",
                            location=last_course.location,
                            description=retour.detail_description,
                        )
                    )
        else:
            fallback_min = constraints.commute_minutes
            if fallback_min > 0:
                aller_end = min(first_start + grace_delta, first_end)
                aller_start = aller_end - timedelta(minutes=fallback_min)
                clipped = _clip_interval(aller_start, aller_end, window_start, window_end)
                if clipped is not None:
                    dest = first_course.campus or "Campus Mont Houy"
                    grace_note = f" · marge +{grace_minutes} min" if grace_minutes > 0 else ""
                    blocks.append(
                        CalendarEvent(
                            id=f"constraint-commute-aller-{day.isoformat()}",
                            title="Trajet aller",
                            start=clipped[0],
                            end=clipped[1],
                            source=EventSource.CONSTRAINT,
                            constraint_kind=ConstraintKind.COMMUTE,
                            campus="Campus Mont Houy",
                            location=first_course.location,
                            description=f"Domicile → {dest} ({fallback_min} min{grace_note})",
                        )
                    )

                if not skip_campus_return:
                    retour_start = last_end
                    retour_end = last_end + timedelta(minutes=fallback_min)
                    clipped_ret = _clip_interval(retour_start, retour_end, window_start, window_end)
                    if clipped_ret is not None:
                        origin = last_course.campus or "Campus Mont Houy"
                        blocks.append(
                            CalendarEvent(
                                id=f"constraint-commute-retour-{day.isoformat()}",
                                title="Trajet retour",
                                start=clipped_ret[0],
                                end=clipped_ret[1],
                                source=EventSource.CONSTRAINT,
                                constraint_kind=ConstraintKind.COMMUTE,
                                campus="Campus Mont Houy",
                                location=last_course.location,
                                description=f"{origin} → Domicile ({fallback_min} min)",
                            )
                        )

    return blocks


def _build_adaptive_meal_block_for_day(
    *,
    day: date,
    meal_start_str: str,
    meal_end_str: str,
    min_duration_min: int,
    busy_intervals: Sequence[tuple[datetime, datetime]],
    window_start: datetime,
    window_end: datetime,
    tz: ZoneInfo,
    kind: ConstraintKind,
    title: str,
) -> CalendarEvent | None:
    """Calcule un bloc repas adaptatif pour une journée donnée.

    - Si la plage nominale est libre -> bloque toute la plage.
    - Si un cours/événement chevauche partiellement mais laisse >= `min_duration_min`
      dans la plage -> réduit la pause repas à ce sous-créneau libre.
    - Sinon -> décale la pause repas juste avant ou juste après le cours dans une
      zone élargie (`[-75 min, +90 min]`) pour garantir du temps pour manger.
    """
    nom_start = datetime.combine(day, parse_hhmm(meal_start_str), tzinfo=tz)
    nom_end = datetime.combine(day, parse_hhmm(meal_end_str), tzinfo=tz)
    if nom_end <= nom_start:
        return None

    min_dur = timedelta(minutes=min(min_duration_min, int((nom_end - nom_start).total_seconds() // 60)))

    # 1. Vérifier les trous disponibles dans la fenêtre nominale
    nominal_gaps = _subtract_intervals(nom_start, nom_end, busy_intervals)
    chosen: tuple[datetime, datetime] | None = None
    adapted = False

    if len(nominal_gaps) == 1 and nominal_gaps[0] == (nom_start, nom_end):
        chosen = (nom_start, nom_end)
    else:
        adapted = True
        sufficient_nominal = [g for g in nominal_gaps if (g[1] - g[0]) >= min_dur]
        if sufficient_nominal:
            # Choisir le plus grand créneau libre encore dans la plage nominale
            chosen = max(sufficient_nominal, key=lambda g: (g[1] - g[0], -abs((g[0] - nom_start).total_seconds())))
        else:
            # 2. Chercher dans une fenêtre élargie juste avant ou juste après le chevauchement
            exp_start = nom_start - timedelta(minutes=75)
            exp_end = nom_end + timedelta(minutes=90)
            expanded_gaps = _subtract_intervals(exp_start, exp_end, busy_intervals)
            nom_mid = nom_start + (nom_end - nom_start) / 2

            candidates: list[tuple[float, datetime, datetime]] = []
            for g_start, g_end in expanded_gaps:
                if (g_end - g_start) < min_dur:
                    continue
                # Ancrer la pause repas au plus près du créneau nominal
                if g_end <= nom_start:
                    cand_start, cand_end = g_end - min_dur, g_end
                elif g_start >= nom_end:
                    cand_start, cand_end = g_start, g_start + min_dur
                elif g_start >= nom_start:
                    # Démarre pendant la plage nominale et se prolonge après (ex: cours fini à 13:00)
                    cand_start, cand_end = g_start, g_start + min_dur
                elif g_end <= nom_end:
                    # Fin pendant la plage nominale (ex: cours commence à 12:30)
                    cand_start, cand_end = g_end - min_dur, g_end
                else:
                    cand_start, cand_end = nom_start, nom_start + min_dur

                cand_mid = cand_start + (cand_end - cand_start) / 2
                distance = abs((cand_mid - nom_mid).total_seconds())
                candidates.append((distance, cand_start, cand_end))

            if candidates:
                candidates.sort(key=lambda item: item[0])
                _, c_s, c_e = candidates[0]
                chosen = (c_s, c_e)
            elif nominal_gaps:
                # Repli ultime : garder au moins un petit créneau >= 15 min dans la plage nominale
                best_small = max(nominal_gaps, key=lambda g: g[1] - g[0])
                if (best_small[1] - best_small[0]) >= timedelta(minutes=15):
                    chosen = best_small

    if chosen is None:
        return None

    clipped = _clip_interval(chosen[0], chosen[1], window_start, window_end)
    if clipped is None:
        return None

    desc = (
        f"{title} adapté autour des cours ({clipped[0].strftime('%H:%M')} – {clipped[1].strftime('%H:%M')})"
        if adapted
        else f"{title} ({meal_start_str} – {meal_end_str})"
    )
    return CalendarEvent(
        id=f"constraint-{kind.value}-{day.isoformat()}",
        title=title,
        start=clipped[0],
        end=clipped[1],
        source=EventSource.CONSTRAINT,
        constraint_kind=kind,
        description=desc,
    )


def _build_party_blocks_and_notes(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    constraints: ConstraintsConfig,
    tz: ZoneInfo,
) -> tuple[list[CalendarEvent], list[str]]:
    party_cfg = constraints.party_buffer
    recoveries = _detect_party_recoveries(events, party_cfg, tz)
    if not recoveries:
        return [], []

    sleep_end_t = parse_hhmm(constraints.sleep_end)
    target_start_t = parse_hhmm(party_cfg.next_day_start_time)
    blocks: list[CalendarEvent] = []
    notes: list[str] = []

    for recovery_day, (latest_end, trigger_titles) in sorted(recoveries.items()):
        day_midnight = datetime.combine(recovery_day, time(0, 0), tzinfo=tz)
        if day_midnight >= window_end:
            continue

        configured_target = datetime.combine(recovery_day, target_start_t, tzinfo=tz)
        if latest_end.date() == recovery_day:
            min_recovery_target = latest_end + timedelta(hours=party_cfg.min_recovery_hours)
            target_end = max(configured_target, min_recovery_target)
        else:
            target_end = configured_target

        if target_end <= window_start:
            continue

        sleep_end_dt = datetime.combine(recovery_day, sleep_end_t, tzinfo=tz)
        block_start = max(day_midnight, sleep_end_dt, latest_end if latest_end.date() == recovery_day else day_midnight)

        triggers_label = ", ".join(f"« {t} »" for t in trigger_titles)
        day_label = format_french_day_label(target_end)
        note = (
            f"Lendemain de soirée détecté le {day_label} suite à {triggers_label} "
            f"(matinée bloquée jusqu'à {target_end.strftime('%H:%M')}) : "
            "éviter les tâches intellectuelles lourdes juste après le réveil ; "
            "privilégier une reprise douce ou reporter les révisions exigeantes plus tard."
        )
        notes.append(note)

        if target_end > block_start:
            clipped = _clip_interval(block_start, target_end, window_start, window_end)
            if clipped is not None:
                blocks.append(
                    CalendarEvent(
                        id=f"constraint-party-buffer-{recovery_day.isoformat()}",
                        title="Repos lendemain de soirée",
                        start=clipped[0],
                        end=clipped[1],
                        source=EventSource.CONSTRAINT,
                        constraint_kind=ConstraintKind.PARTY_BUFFER,
                        description=note,
                    )
                )

    return blocks, notes


def extract_party_context_notes(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    config: AppConfig,
) -> list[str]:
    """Extrait les indications bien-être lendemain de soirée à transmettre au prompt Gemini."""
    tz = config.get_zoneinfo()
    w_start = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
    w_end = window_end.astimezone(tz) if window_end.tzinfo else window_end.replace(tzinfo=tz)
    _, notes = _build_party_blocks_and_notes(events, w_start, w_end, config.constraints, tz)
    return notes


def _is_dynamic_rule_already_synced(
    rule_title_norm: str,
    start_dt: datetime,
    end_dt: datetime,
    existing_events: Sequence[CalendarEvent],
    tz: ZoneInfo,
) -> bool:
    """Évite de dupliquer une tâche dynamique déjà présente dans Google Calendar."""
    for ev in existing_events:
        if ev.is_all_day or ev.is_holiday or ev.source == EventSource.DYNAMIC_RULE:
            continue
        ev_start = ev.start.astimezone(tz)
        ev_end = ev.end.astimezone(tz)
        if ev_end <= start_dt or ev_start >= end_dt:
            continue
        if _titles_are_similar(rule_title_norm, _normalize_title_for_dedup(ev.title)):
            return True
    return False


def build_dynamic_rule_events(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    config: AppConfig,
) -> list[CalendarEvent]:
    """Génère les occurrences concrètes des règles récurrentes dynamiques sur `[window_start, window_end]`.

    - `anchor_mode == "after_last_course"` : place la tâche `offset_minutes` après la fin
      du dernier cours en présentiel de la journée, ou à `fallback_start_time` s'il n'y a
      aucun cours ce jour-là.
    - `anchor_mode == "fixed_time"` : place la tâche à `fallback_start_time`.
    """
    rules = config.get_all_dynamic_rules()
    if not rules:
        return []

    tz = config.get_zoneinfo()
    w_start = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
    w_end = window_end.astimezone(tz) if window_end.tzinfo else window_end.replace(tzinfo=tz)
    if w_end <= w_start:
        return []

    courses_by_day: dict[date, list[CalendarEvent]] = {}
    for ev in events:
        if not ev.is_course or ev.is_all_day or ev.is_holiday:
            continue
        day = ev.start.astimezone(tz).date()
        courses_by_day.setdefault(day, []).append(ev)

    generated: list[CalendarEvent] = []
    current_day = w_start.date()
    while current_day <= w_end.date():
        weekday = current_day.weekday()
        day_courses = courses_by_day.get(current_day, [])

        for rule in rules:
            if not rule.enabled or weekday not in rule.days_of_week:
                continue

            if rule.anchor_mode == DynamicAnchorMode.AFTER_LAST_COURSE and day_courses:
                last_course = max(day_courses, key=lambda c: (c.end, c.start))
                last_end_local = last_course.end.astimezone(tz)
                start_dt = last_end_local + timedelta(minutes=rule.offset_minutes)
                anchor_note = (
                    f"Dynamique : +{rule.offset_minutes} min après le dernier cours "
                    f"(fin {last_end_local.strftime('%H:%M')})"
                )
            else:
                start_dt = datetime.combine(current_day, parse_hhmm(rule.fallback_start_time), tzinfo=tz)
                anchor_note = (
                    "Horaire de repli (aucun cours ce jour)"
                    if rule.anchor_mode == DynamicAnchorMode.AFTER_LAST_COURSE
                    else "Horaire fixe récurrent"
                )

            end_dt = start_dt + timedelta(minutes=rule.duration_minutes)
            clipped = _clip_interval(start_dt, end_dt, w_start, w_end)
            if clipped is None:
                continue

            rule_title_norm = _normalize_title_for_dedup(rule.title)
            if _is_dynamic_rule_already_synced(rule_title_norm, clipped[0], clipped[1], events, tz):
                continue

            desc = f"{rule.description} — {anchor_note}" if rule.description else anchor_note
            generated.append(
                CalendarEvent(
                    id=f"dynamic-{rule.id}-{current_day.isoformat()}",
                    title=rule.title,
                    start=clipped[0],
                    end=clipped[1],
                    source=EventSource.DYNAMIC_RULE,
                    location=rule.location or None,
                    description=desc,
                    is_smartplanner_created=True,
                )
            )

        current_day += timedelta(days=1)

    generated.sort(key=lambda e: (e.start, e.end, e.title))
    return generated


BASIC_FIT_DEFAULT_DURATION_MINUTES = 70
BASIC_FIT_WALK_TO_TRAM_MINUTES = 2
BASIC_FIT_TRAM_MINUTES = 10
BASIC_FIT_WALK_FROM_TRAM_MINUTES = 15
BASIC_FIT_COMMUTE_MINUTES = (
    BASIC_FIT_WALK_TO_TRAM_MINUTES
    + BASIC_FIT_TRAM_MINUTES
    + BASIC_FIT_WALK_FROM_TRAM_MINUTES
)  # 27 min (2m -> Chemin Vert + 10m tram Porte de Paris + 15m marche)
BASIC_FIT_LOCATION = "Basic-Fit, Avenue Villars, Valenciennes"

_BASIC_FIT_RE = re.compile(r"\bbasic[\s\-]?fit\b", re.IGNORECASE)


def is_basic_fit_text(text: str | None, *, include_gym_synonyms: bool = False) -> bool:
    """Détecte si un titre, lieu ou texte concerne une séance Basic-Fit (ou équivalent salle/muscu chez Mattéo)."""
    if not text:
        return False
    if _BASIC_FIT_RE.search(str(text)):
        return True
    if include_gym_synonyms:
        return is_matteo_gym_text(text)
    return False


def is_basic_fit_event(ev: CalendarEvent, *, include_gym_synonyms: bool = False) -> bool:
    """Retourne True si l'événement est une séance Basic-Fit (hors blocs trajet/contrainte)."""
    if ev.source == EventSource.CONSTRAINT or ev.is_all_day or ev.is_holiday:
        return False
    title_low = (ev.title or "").lower()
    if "trajet" in title_low or "retour" in title_low and "basic" in title_low and "aller" in title_low:
        return False
    if title_low.startswith("trajet "):
        return False
    return is_basic_fit_text(ev.title, include_gym_synonyms=include_gym_synonyms) or is_basic_fit_text(
        ev.location, include_gym_synonyms=include_gym_synonyms
    )


def build_basic_fit_commute_events(
    session_start: datetime,
    session_end: datetime,
    *,
    tz: ZoneInfo,
    event_id_prefix: str = "basicfit",
) -> tuple[CalendarEvent, CalendarEvent]:
    """Construit les blocs trajet aller et retour Basic-Fit (Avenue Villars) pour le profil Mattéo.

    - Aller (27 min) : Domicile -> 2 min marche Chemin Vert -> ~10 min tram Porte de Paris -> 15 min marche Basic-Fit.
    - Retour (27 min) : 15 min marche Basic-Fit -> Porte de Paris -> ~10 min tram Chemin Vert -> 2 min marche Domicile.
    """
    s_local = session_start.astimezone(tz) if session_start.tzinfo else session_start.replace(tzinfo=tz)
    e_local = session_end.astimezone(tz) if session_end.tzinfo else session_end.replace(tzinfo=tz)
    commute_delta = timedelta(minutes=BASIC_FIT_COMMUTE_MINUTES)

    aller = CalendarEvent(
        id=f"constraint-commute-basicfit-aller-{event_id_prefix}-{s_local.strftime('%Y%m%d%H%M')}",
        title="Trajet aller · Basic-Fit (27 min : Chemin Vert → Porte de Paris + 15m marche)",
        start=s_local - commute_delta,
        end=s_local,
        source=EventSource.CONSTRAINT,
        constraint_kind=ConstraintKind.COMMUTE,
        location=BASIC_FIT_LOCATION,
        description=(
            "Domicile → 2 min à pied vers Chemin Vert → Tram vers Porte de Paris (~10 min) "
            "→ 15 min à pied jusqu'à Basic-Fit Avenue Villars."
        ),
    )
    retour = CalendarEvent(
        id=f"constraint-commute-basicfit-retour-{event_id_prefix}-{e_local.strftime('%Y%m%d%H%M')}",
        title="Trajet retour · Basic-Fit (27 min : 15m marche → Porte de Paris → Chemin Vert)",
        start=e_local,
        end=e_local + commute_delta,
        source=EventSource.CONSTRAINT,
        constraint_kind=ConstraintKind.COMMUTE,
        location="Domicile",
        description=(
            "15 min à pied depuis Basic-Fit Avenue Villars vers Porte de Paris → Tram vers Chemin Vert (~10 min) "
            "→ 2 min à pied jusqu'au domicile."
        ),
    )
    return aller, retour


def _build_basic_fit_commute_blocks(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    tz: ZoneInfo,
) -> list[CalendarEvent]:
    """Génère les trajets aller/retour Basic-Fit (27 min) pour chaque séance Basic-Fit du profil Mattéo.

    Ignore les trajets déjà matérialisés dans `events` (ex. synchronisés via Google Calendar) pour éviter tout doublon.
    """
    existing_commute_spans: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.is_all_day or ev.is_holiday:
            continue
        title_low = (ev.title or "").lower()
        if ("trajet" in title_low and is_basic_fit_text(ev.title)) or ev.constraint_kind == ConstraintKind.COMMUTE:
            existing_commute_spans.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))

    def _already_covered(start_dt: datetime, end_dt: datetime) -> bool:
        for es, ee in existing_commute_spans:
            if abs((es - start_dt).total_seconds()) <= 300 and abs((ee - end_dt).total_seconds()) <= 300:
                return True
        return False

    blocks: list[CalendarEvent] = []
    seen_keys: set[tuple[str, str]] = set()
    for idx, ev in enumerate(events):
        if not is_basic_fit_event(ev, include_gym_synonyms=True):
            continue
        ev_s = ev.start.astimezone(tz)
        ev_e = ev.end.astimezone(tz)
        if ev_e <= window_start or ev_s >= window_end:
            continue
        aller, retour = build_basic_fit_commute_events(
            ev_s,
            ev_e,
            tz=tz,
            event_id_prefix=str(idx),
        )
        for blk in (aller, retour):
            if blk.end <= window_start or blk.start >= window_end:
                continue
            key = (blk.start.strftime("%Y%m%d%H%M"), blk.end.strftime("%Y%m%d%H%M"))
            if key in seen_keys or _already_covered(blk.start, blk.end):
                continue
            seen_keys.add(key)
            blocks.append(blk)
    return blocks


def build_constraint_blocks(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    config: AppConfig,
    *,
    transvilles_service: TransvillesT1Service | None = None,
) -> list[CalendarEvent]:
    """Génère tous les blocs de contraintes automatiques sur `[window_start, window_end]`.

    Ordre de génération :
    1. Sommeil nocturne
    2. Trajets aller/retour (1er et dernier cours, horaires réels Tram T1 Nungesser ↔ Mont Houy)
    3. Tampon « lendemain de soirée »
    4. Repas adaptatifs (déjeuner / dîner ajustés autour des cours, trajets et règles dynamiques)
    """
    tz = config.get_zoneinfo()
    w_start = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
    w_end = window_end.astimezone(tz) if window_end.tzinfo else window_end.replace(tzinfo=tz)
    if w_end <= w_start:
        return []

    constraints = config.constraints

    sleep_blocks = _build_sleep_blocks(w_start, w_end, constraints, tz)
    commute_blocks = _build_commute_blocks(
        events,
        w_start,
        w_end,
        constraints,
        tz,
        grace_minutes=config.course_start_grace_minutes,
        transport=config.transport,
        transvilles_service=transvilles_service,
        profile_id=getattr(config, "profile_id", "default"),
    )
    if getattr(config, "profile_id", "default") == "matteo":
        commute_blocks.extend(_build_basic_fit_commute_blocks(events, w_start, w_end, tz))
        commute_blocks.extend(_build_train_approach_commute_blocks(events, w_start, w_end, tz, config.transport))
    party_blocks, _ = _build_party_blocks_and_notes(events, w_start, w_end, constraints, tz)

    # Intervalles déjà occupés utilisés pour adapter intelligemment les pauses repas
    busy_for_meals: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.is_holiday or ev.is_all_day:
            continue
        busy_for_meals.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    if config.get_all_dynamic_rules() and not any(ev.source == EventSource.DYNAMIC_RULE for ev in events):
        for dyn in build_dynamic_rule_events(events, w_start, w_end, config):
            busy_for_meals.append((dyn.start.astimezone(tz), dyn.end.astimezone(tz)))
    for block in (*sleep_blocks, *commute_blocks, *party_blocks):
        busy_for_meals.append((block.start, block.end))

    meal_blocks: list[CalendarEvent] = []
    current_day = w_start.date()
    while current_day <= w_end.date():
        if constraints.lunch_enabled:
            lunch = _build_adaptive_meal_block_for_day(
                day=current_day,
                meal_start_str=constraints.lunch_start,
                meal_end_str=constraints.lunch_end,
                min_duration_min=constraints.lunch_min_duration_min,
                busy_intervals=busy_for_meals,
                window_start=w_start,
                window_end=w_end,
                tz=tz,
                kind=ConstraintKind.LUNCH,
                title="Pause déjeuner",
            )
            if lunch is not None:
                meal_blocks.append(lunch)

        if constraints.dinner_enabled:
            dinner_nom_min = int(
                (
                    datetime.combine(current_day, parse_hhmm(constraints.dinner_end), tzinfo=tz)
                    - datetime.combine(current_day, parse_hhmm(constraints.dinner_start), tzinfo=tz)
                ).total_seconds()
                // 60
            )
            dinner = _build_adaptive_meal_block_for_day(
                day=current_day,
                meal_start_str=constraints.dinner_start,
                meal_end_str=constraints.dinner_end,
                min_duration_min=min(45, dinner_nom_min),
                busy_intervals=busy_for_meals,
                window_start=w_start,
                window_end=w_end,
                tz=tz,
                kind=ConstraintKind.DINNER,
                title="Pause dîner",
            )
            if dinner is not None:
                meal_blocks.append(dinner)

        current_day += timedelta(days=1)

    all_blocks = sleep_blocks + commute_blocks + party_blocks + meal_blocks
    all_blocks.sort(key=lambda b: (b.start, b.end, b.title))
    return all_blocks


def build_routine_events(
    events: Sequence[CalendarEvent],
    constraint_blocks: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    config: AppConfig,
) -> list[CalendarEvent]:
    """Réserve automatiquement un micro-créneau léger pour chaque routine `auto_schedule=True`."""
    active_habits = [h for h in config.routines if h.enabled and h.auto_schedule]
    if not active_habits:
        return []

    tz = config.get_zoneinfo()
    w_start = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
    w_end = window_end.astimezone(tz) if window_end.tzinfo else window_end.replace(tzinfo=tz)
    if w_end <= w_start:
        return []

    base_busy: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.is_holiday or ev.is_all_day:
            continue
        base_busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for block in constraint_blocks:
        base_busy.append((block.start.astimezone(tz), block.end.astimezone(tz)))

    scheduled: list[CalendarEvent] = []
    busy_with_routines = list(base_busy)

    current_day = w_start.date()
    while current_day <= w_end.date():
        weekday = current_day.weekday()
        day_lo = max(w_start, datetime.combine(current_day, time(7, 30), tzinfo=tz))
        day_hi = min(w_end, datetime.combine(current_day, time(21, 30), tzinfo=tz))

        if day_hi > day_lo:
            for habit in active_habits:
                if weekday not in habit.target_days:
                    continue
                dur = timedelta(minutes=habit.duration_minutes)
                pref_t = parse_hhmm(habit.preferred_time)
                desired_start = datetime.combine(current_day, pref_t, tzinfo=tz)

                gaps = _subtract_intervals(day_lo, day_hi, busy_with_routines)
                best_pair: tuple[datetime, datetime] | None = None
                best_dist: float | None = None

                for g_start, g_end in gaps:
                    if (g_end - g_start) < dur:
                        continue
                    latest_s = g_end - dur
                    cand_s = min(max(desired_start, g_start), latest_s)
                    cand_e = cand_s + dur
                    dist = abs((cand_s - desired_start).total_seconds())
                    if best_dist is None or dist < best_dist:
                        best_dist = dist
                        best_pair = (cand_s, cand_e)

                if best_pair is None:
                    continue

                r_start, r_end = best_pair
                busy_with_routines.append((r_start, r_end))
                scheduled.append(
                    CalendarEvent(
                        id=f"routine-{habit.id}-{current_day.isoformat()}",
                        title=habit.title,
                        start=r_start,
                        end=r_end,
                        source=EventSource.ROUTINE,
                        description=f"Routine quotidienne ({habit.duration_minutes} min)",
                    )
                )

        current_day += timedelta(days=1)

    scheduled.sort(key=lambda e: (e.start, e.end, e.title))
    return scheduled


# ---------------------------------------------------------------------------
# 3. Calcul mathématique des créneaux libres (`FreeSlot`)
# ---------------------------------------------------------------------------


def _split_interval_at_midnights(
    start: datetime,
    end: datetime,
    tz: ZoneInfo,
) -> list[tuple[datetime, datetime]]:
    """Découpe un intervalle libre qui traverserait minuit pour la lisibilité par journée."""
    parts: list[tuple[datetime, datetime]] = []
    cursor = start.astimezone(tz)
    end_local = end.astimezone(tz)

    while cursor < end_local:
        next_midnight = datetime.combine(cursor.date() + timedelta(days=1), time(0, 0), tzinfo=tz)
        chunk_end = min(end_local, next_midnight)
        if chunk_end > cursor:
            parts.append((cursor, chunk_end))
        cursor = chunk_end
    return parts


def compute_free_slots(
    events: Sequence[CalendarEvent],
    constraint_blocks: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    *,
    tz: ZoneInfo | None = None,
    min_slot_minutes: int = 15,
    round_start: bool = True,
) -> list[FreeSlot]:
    """Soustrait événements et contraintes de `[window_start, window_end]` pour extraire les `FreeSlot`.

    - Arrondit `window_start` aux 15 minutes supérieures par défaut (`round_start=True`).
    - Ignore les événements `is_holiday=True` et `is_all_day=True` (ne bloquent pas les révisions).
    - Ignore les micro-trous strictement inférieurs à `min_slot_minutes` (15 min par défaut).
    """
    target_tz = tz or (window_start.tzinfo if isinstance(window_start.tzinfo, ZoneInfo) else ZoneInfo("Europe/Paris"))
    w_start = window_start.astimezone(target_tz) if window_start.tzinfo else window_start.replace(tzinfo=target_tz)
    w_end = window_end.astimezone(target_tz) if window_end.tzinfo else window_end.replace(tzinfo=target_tz)

    eff_start = round_up_15_minutes(w_start, target_tz) if round_start else w_start
    if w_end <= eff_start:
        return []

    busy: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.is_holiday or ev.is_all_day:
            continue
        busy.append((ev.start.astimezone(target_tz), ev.end.astimezone(target_tz)))

    for block in constraint_blocks:
        busy.append((block.start.astimezone(target_tz), block.end.astimezone(target_tz)))

    raw_gaps = _subtract_intervals(eff_start, w_end, busy)

    slots: list[FreeSlot] = []
    min_delta = timedelta(minutes=max(1, min_slot_minutes))
    slot_idx = 1

    for gap_start, gap_end in raw_gaps:
        for chunk_start, chunk_end in _split_interval_at_midnights(gap_start, gap_end, target_tz):
            if (chunk_end - chunk_start) < min_delta:
                continue
            slots.append(
                FreeSlot(
                    slot_id=f"S{slot_idx}",
                    start=chunk_start,
                    end=chunk_end,
                    day_label=format_french_day_label(chunk_start),
                )
            )
            slot_idx += 1

    return slots


MIN_FREE_GAP_MINUTES = 20


def compute_free_gaps(
    *,
    events: Sequence[CalendarEvent],
    config: AppConfig,
    window_start: datetime,
    window_end: datetime,
    proposals: Sequence[ValidatedProposedEvent] = (),
    extra_blockers: Sequence[CalendarEvent] = (),
    dynamic_events: Sequence[CalendarEvent] | None = None,
    constraint_blocks: Sequence[CalendarEvent] | None = None,
    routine_events: Sequence[CalendarEvent] | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    min_gap_minutes: int = MIN_FREE_GAP_MINUTES,
    round_start: bool = True,
    apply_evening_cap: bool = True,
    apply_pre_course_margin: bool = True,
) -> list[FreeSlot]:
    """Source de vérité unique pour le calcul des créneaux libres sur `[window_start, window_end]`.

    Utilisée partout : affichage des trous dans Semaine, Aujourd'hui, sélecteur de tâches,
    placement direct, génération IA/locale, reports et avancées.

    Retire systématiquement :
    - les cours actifs (un cours ENT annulé via `config.dismissed_ics_events` libère son créneau),
    - les règles récurrentes dynamiques, routines et événements confirmés (Google + locaux),
    - tous les placements proposés (`proposals`),
    - le sommeil, les repas adaptatifs, les tampons lendemain de soirée,
    - les trajets aller/retour et la marge obligatoire de 20 min avant cours/trajet,
    - le plafond du soir pour les tâches (21:30 par défaut),
    - tous les trous strictement inférieurs à 20 min (`MIN_FREE_GAP_MINUTES`).
    """
    tz = config.get_zoneinfo()
    w_start = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
    w_end = window_end.astimezone(tz) if window_end.tzinfo else window_end.replace(tzinfo=tz)
    eff_start = round_up_15_minutes(w_start, tz) if round_start else w_start
    if w_end <= eff_start:
        return []

    day_calc_start = w_start.replace(hour=0, minute=0, second=0, microsecond=0)
    active_events = filter_dismissed_ics_events(events, config.dismissed_ics_events, tz=tz)

    dyn_events = (
        list(dynamic_events)
        if dynamic_events is not None
        else build_dynamic_rule_events(
            events=active_events,
            window_start=day_calc_start,
            window_end=w_end,
            config=config,
        )
    )
    effective_events = list(active_events) + dyn_events

    cons_blocks = (
        list(constraint_blocks)
        if constraint_blocks is not None
        else build_constraint_blocks(
            events=effective_events,
            window_start=day_calc_start,
            window_end=w_end,
            config=config,
            transvilles_service=transvilles_service,
        )
    )
    rout_events = (
        list(routine_events)
        if routine_events is not None
        else build_routine_events(
            events=effective_events,
            constraint_blocks=cons_blocks,
            window_start=day_calc_start,
            window_end=w_end,
            config=config,
        )
    )

    all_blocking_events: list[CalendarEvent] = list(effective_events) + list(rout_events)
    for prop in proposals:
        all_blocking_events.append(prop.to_calendar_event())

    all_constraints: list[CalendarEvent] = list(cons_blocks) + list(extra_blockers)

    if apply_pre_course_margin:
        margin_delta = timedelta(minutes=DEFAULT_PRE_COURSE_MARGIN_MINUTES)
        for deadline in _build_pre_course_deadlines(effective_events, cons_blocks, tz):
            m_start = deadline - margin_delta
            if deadline > eff_start and m_start < w_end:
                all_constraints.append(
                    CalendarEvent(
                        id=f"pre-course-margin-{deadline.strftime('%Y%m%d%H%M')}",
                        title="Marge avant cours",
                        start=m_start,
                        end=deadline,
                        source=EventSource.CONSTRAINT,
                    )
                )

    if apply_evening_cap:
        cur_day = eff_start.date()
        end_day = w_end.date()
        while cur_day <= end_day:
            cap_start = datetime.combine(cur_day, DEFAULT_LATEST_TASK_END, tzinfo=tz)
            cap_end = datetime.combine(cur_day + timedelta(days=1), time(0, 0), tzinfo=tz)
            if cap_end > eff_start and cap_start < w_end:
                all_constraints.append(
                    CalendarEvent(
                        id=f"evening-cap-{cur_day.isoformat()}",
                        title="Plafond du soir",
                        start=cap_start,
                        end=cap_end,
                        source=EventSource.CONSTRAINT,
                    )
                )
            cur_day += timedelta(days=1)

    eff_min_gap = max(MIN_FREE_GAP_MINUTES, int(min_gap_minutes))
    return compute_free_slots(
        events=all_blocking_events,
        constraint_blocks=all_constraints,
        window_start=eff_start,
        window_end=w_end,
        tz=tz,
        min_slot_minutes=eff_min_gap,
        round_start=False,
    )


def compute_free_gaps_for_day(
    day: date,
    *,
    events: Sequence[CalendarEvent],
    config: AppConfig,
    proposals: Sequence[ValidatedProposedEvent] = (),
    extra_blockers: Sequence[CalendarEvent] = (),
    now: datetime | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    min_gap_minutes: int = MIN_FREE_GAP_MINUTES,
    round_start: bool = True,
    apply_evening_cap: bool = True,
    apply_pre_course_margin: bool = True,
) -> list[FreeSlot]:
    """Calcule les créneaux libres d'une journée donnée via la source de vérité unique `compute_free_gaps`."""
    tz = config.get_zoneinfo()
    day_start = datetime.combine(day, time(0, 0), tzinfo=tz)
    day_end = day_start + timedelta(days=1)
    effective_start = day_start
    if now is not None:
        now_local = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
        if now_local.date() == day and now_local > day_start:
            effective_start = now_local
        elif now_local.date() > day:
            return []

    return compute_free_gaps(
        events=events,
        config=config,
        window_start=effective_start,
        window_end=day_end,
        proposals=proposals,
        extra_blockers=extra_blockers,
        transvilles_service=transvilles_service,
        min_gap_minutes=min_gap_minutes,
        round_start=round_start,
        apply_evening_cap=apply_evening_cap,
        apply_pre_course_margin=apply_pre_course_margin,
    )


# ---------------------------------------------------------------------------
# 4. Guardrails déterministes anti-chevauchement & recalage automatique
# ---------------------------------------------------------------------------


def _parse_iso_to_tz(raw_iso: str, tz: ZoneInfo) -> datetime | None:
    try:
        cleaned = raw_iso.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(cleaned)
    except (ValueError, AttributeError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def _carve_from_remaining(
    remaining: list[tuple[str, datetime, datetime]],
    used_start: datetime,
    used_end: datetime,
) -> list[tuple[str, datetime, datetime]]:
    """Soustrait `[used_start, used_end]` de la liste des sous-intervalles libres restants."""
    updated: list[tuple[str, datetime, datetime]] = []
    for sid, sub_s, sub_e in remaining:
        if used_end <= sub_s or used_start >= sub_e:
            updated.append((sid, sub_s, sub_e))
            continue
        if used_start > sub_s:
            updated.append((sid, sub_s, used_start))
        if used_end < sub_e:
            updated.append((sid, used_end, sub_e))
    return updated


def _find_exact_fit(
    remaining: Sequence[tuple[str, datetime, datetime]],
    start: datetime,
    end: datetime,
    preferred_slot_id: str,
) -> str | None:
    """Retourne le `slot_id` contenant intégralement `[start, end]`, ou `None`."""
    # Priorité au slot_id annoncé par Gemini
    for sid, sub_s, sub_e in remaining:
        if sid == preferred_slot_id and sub_s <= start and end <= sub_e:
            return sid
    for sid, sub_s, sub_e in remaining:
        if sub_s <= start and end <= sub_e:
            return sid
    return None


def _build_course_day_windows(
    existing_events: Sequence[CalendarEvent],
    tz: ZoneInfo,
) -> dict[date, tuple[datetime, datetime]]:
    """Associe chaque journée de cours à `(début_premier_cours, fin_dernier_cours)`."""
    windows: dict[date, tuple[datetime, datetime]] = {}
    for ev in existing_events:
        if not ev.is_course or ev.is_holiday or ev.is_all_day:
            continue
        ev_s = ev.start.astimezone(tz)
        ev_e = ev.end.astimezone(tz)
        day = ev_s.date()
        if day not in windows:
            windows[day] = (ev_s, ev_e)
        else:
            prev_s, prev_e = windows[day]
            windows[day] = (min(prev_s, ev_s), max(prev_e, ev_e))
    return windows


def _match_task_for_proposal(
    raw_ev: ProposedEvent,
    tasks: Sequence[TaskInput],
) -> TaskInput | None:
    """Relie une proposition Gemini à son `TaskInput` d'origine (pour appliquer ses contraintes)."""
    if not tasks:
        return None
    orig_norm = _normalize_text(raw_ev.original_task or "")
    title_norm = _normalize_text(raw_ev.title or "")

    for t in tasks:
        t_norm = _normalize_text(t.raw_text)
        if orig_norm and (orig_norm == t_norm or t_norm in orig_norm or orig_norm in t_norm):
            return t
    for t in tasks:
        t_norm = _normalize_text(t.raw_text)
        if title_norm and (title_norm == t_norm or t_norm in title_norm or title_norm in t_norm):
            return t
    if len(tasks) == 1:
        return tasks[0]
    return None


_ERRAND_SHOP_KEYWORDS = (
    "achat",
    "acheter",
    "magasin",
    "boutique",
    "courses",
    "supermarche",
    "shopping",
    "cadeau",
    "cadeaux",
    "poste",
    "colis",
    "banque",
    "mairie",
    "prefecture",
    "administration",
    "administratif",
    "pharmacie",
    "coiffeur",
    "auchan",
    "leclerc",
    "picard",
    "otera",
    "carrefour",
    "lidl",
    "fnac",
    "decathlon",
    "ikea",
    "centre commercial",
)
_ERRAND_SHOP_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _ERRAND_SHOP_KEYWORDS) + r")"
)

_PARTY_SOCIAL_KEYWORDS = (
    "soiree",
    "sortie",
    "anniversaire",
    "diner",
    "fete",
    "tonus",
    "afterwork",
    "apero",
    "boite de nuit",
    "boite",
    "club",
    "pub",
)
_PARTY_SOCIAL_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _PARTY_SOCIAL_KEYWORDS) + r")\b"
)

_COURSEWORK_PRIORITY_RE = re.compile(
    r"\b(?:rattraper|rattrapage|cours|revis\w*|tp|td|presentation|devoir\w*|partiel\w*)\b"
)

_SELF_CARE_KEYWORDS = (
    "epilation",
    "epiler",
    "lumiere pulsee",
    "sourcil",
    "sourcils",
    "soin",
    "soins",
    "masque",
    "relax",
    "manucure",
    "pedicure",
    "skincare",
    "gommage",
    "detente",
    "massage",
    "bain",
)
_SELF_CARE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _SELF_CARE_KEYWORDS) + r")\b"
)
_CV_RE = re.compile(r"\bcv\b")

SHOP_OPEN_TIME = time(9, 30)
SHOP_CLOSE_TIME = time(19, 0)
DEFAULT_LATEST_TASK_END = time(21, 30)
NOISY_TASK_EARLIEST_START = time(9, 0)
NOISY_TASK_LATEST_END = time(20, 0)
DEFAULT_PRE_COURSE_MARGIN_MINUTES = 20

_HOME_REQUIRED_KEYWORDS = (
    "pc",
    "ordinateur",
    "comptes",
    "pret",
    "courses",
    "scier",
    "scie",
    "lattes",
    "bricolage",
    "bricoler",
    "menage",
    "lessive",
    "cuisiner",
    "cuisine",
    "epilation",
    "epiler",
    "lumiere pulsee",
    "lave-vaisselle",
    "lave vaisselle",
    "lave-vaiselle",
    "lave vaiselle",
    "vaisselle",
    "vaiselle",
    "aspirateur",
    "aspriateur",
    "ranger",
    "douche",
    "etendre le linge",
    "repassage",
    "percer",
    "clouer",
    "meuble",
    "meubles",
    "tondre",
    "poubelle",
)
_HOME_REQUIRED_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _HOME_REQUIRED_KEYWORDS) + r")\b"
)

_NOISY_TASK_KEYWORDS = (
    "scier",
    "scie",
    "percer",
    "perceuse",
    "clouer",
    "marteau",
    "lattes",
    "meuble",
    "meubles",
    "bricolage",
    "bricoler",
    "aspirateur",
    "aspriateur",
    "tondre",
    "tondeuse",
    "poncer",
)
_NOISY_TASK_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _NOISY_TASK_KEYWORDS) + r")\b"
)


def is_home_required_task(raw_text: str, task: TaskInput | None = None) -> bool:
    """Détecte une tâche nécessitant d'être chez soi (interdite dans un trou entre deux cours sur le campus)."""
    if task is not None and getattr(task, "requires_home", False):
        return True
    norm = _normalize_text(raw_text or "")
    return bool(_HOME_REQUIRED_RE.search(norm))


def is_noisy_task(raw_text: str) -> bool:
    """Détecte une tâche bruyante / bricolage (autorisée uniquement entre 09h00 et 20h00)."""
    norm = _normalize_text(raw_text or "")
    return bool(_NOISY_TASK_RE.search(norm))


_ICS_EVENT_ID_TS_RE = re.compile(r"^ics-(.+)-(\d{9,})$")


def _extract_stable_ics_uid(ev: CalendarEvent) -> str:
    """Extrait l'UID ICS stable (indépendant du titre et de l'heure exacte)."""
    if getattr(ev, "ics_uid", None):
        return str(ev.ics_uid).strip()
    raw_id = (ev.id or "").strip()
    m = _ICS_EVENT_ID_TS_RE.match(raw_id)
    if m:
        return m.group(1).strip()
    return raw_id


def compute_ics_dismissal_key(ev: CalendarEvent, tz: ZoneInfo | None = None) -> str:
    """Construit un identifiant stable d'occurrence (`uid:<UID>|<YYYY-MM-DD>`), sans titre ni heure."""
    start_dt = ev.start.astimezone(tz) if tz is not None else ev.start
    uid = _extract_stable_ics_uid(ev)
    return f"uid:{uid}|{start_dt.date().isoformat()}"


def compute_ics_series_key(ev: CalendarEvent) -> str:
    """Construit la clé de série (`series:<titre_normalisé>`) pour annuler toutes les séances d'un cours."""
    norm = _normalize_text(ev.title or "")
    return f"series:{norm}" if norm else ""


def match_ics_dismissal_key(
    ev: CalendarEvent,
    dismissed_set: set[str],
    tz: ZoneInfo | None = None,
) -> str:
    """Retourne la clé d'annulation correspondante dans `dismissed_set` (occurrence stable, série ou format historique)."""
    if not dismissed_set:
        return ""
    stable_key = compute_ics_dismissal_key(ev, tz=tz)
    if stable_key in dismissed_set:
        return stable_key
    series_key = compute_ics_series_key(ev)
    if series_key and series_key in dismissed_set:
        return series_key
    # Rétro-compatibilité avec d'anciennes clés déjà présentes dans config.json
    start_dt = ev.start.astimezone(tz) if tz is not None else ev.start
    legacy_uid_key = f"{(ev.id or '').strip()}|{start_dt.isoformat()}"
    if legacy_uid_key in dismissed_set:
        return legacy_uid_key
    legacy_title_key = f"{(ev.title or '').strip()}|{start_dt.isoformat()}"
    if legacy_title_key in dismissed_set:
        return legacy_title_key
    legacy_raw_key = f"{(ev.id or '').strip()}|{ev.start.isoformat()}"
    if legacy_raw_key in dismissed_set:
        return legacy_raw_key
    return ""


def filter_dismissed_ics_events(
    events: Sequence[CalendarEvent],
    dismissed_keys: Sequence[str],
    tz: ZoneInfo | None = None,
) -> list[CalendarEvent]:
    """Filtre les cours ENT (`.ics` / Google EDT) annulés (séance unique ou série complète)."""
    if not dismissed_keys:
        return list(events)
    dismissed_set = {k.strip() for k in dismissed_keys if k and k.strip()}
    if not dismissed_set:
        return list(events)

    kept: list[CalendarEvent] = []
    for ev in events:
        if ev.is_course or ev.source in (EventSource.ICS_TIMETABLE, EventSource.GOOGLE_TIMETABLE):
            if match_ics_dismissal_key(ev, dismissed_set, tz=tz):
                continue
        kept.append(ev)
    return kept


def _build_pre_course_deadlines(
    existing_events: Sequence[CalendarEvent],
    constraint_blocks: Sequence[CalendarEvent],
    tz: ZoneInfo,
) -> list[datetime]:
    """Calcule les bornes de début de cours (ou départ trajet aller) avant lesquelles laisser 20 min de marge."""
    commutes = [
        (b.start.astimezone(tz), b.end.astimezone(tz))
        for b in constraint_blocks
        if b.constraint_kind == ConstraintKind.COMMUTE
    ]
    deadlines: list[datetime] = []
    for ev in existing_events:
        if not ev.is_course or ev.is_holiday or ev.is_all_day:
            continue
        c_start = ev.start.astimezone(tz)
        # Si un trajet aller précède immédiatement ce cours, la marge de 20 min s'applique avant le départ du trajet
        effective_boundary = c_start
        for cm_s, cm_e in commutes:
            if cm_s < c_start and abs((c_start - cm_e).total_seconds()) <= 900:
                if cm_s < effective_boundary:
                    effective_boundary = cm_s
        deadlines.append(effective_boundary)
    deadlines.sort()
    return deadlines


def is_errand_or_shop_task(raw_text: str) -> bool:
    """Détecte une tâche impliquant commerces, achats, cadeaux, poste, banque ou administration en personne."""
    norm = _normalize_text(raw_text or "")
    return bool(_ERRAND_SHOP_RE.search(norm))


def is_party_or_social_task(raw_text: str) -> bool:
    """Détecte un événement festif/social (soirée, sortie, anniversaire, dîner...)."""
    norm = _normalize_text(raw_text or "")
    return bool(_PARTY_SOCIAL_RE.search(norm))


def is_coursework_priority_task(raw_text: str) -> bool:
    """Détecte une tâche scolaire prioritaire (échéance implicite avant le prochain lundi 08h00)."""
    norm = _normalize_text(raw_text or "")
    return bool(_COURSEWORK_PRIORITY_RE.search(norm))


def is_self_care_task(raw_text: str) -> bool:
    """Détecte un soin personnel ou moment détente (hors plafond de travail, privilégié le week-end en soirée)."""
    norm = _normalize_text(raw_text or "")
    return bool(_SELF_CARE_RE.search(norm))


def is_study_or_cv_task(raw_text: str) -> bool:
    """Détecte une tâche d'études, rattrapage de cours, présentation, TP, TD, révision ou CV."""
    norm = _normalize_text(raw_text or "")
    return bool(_COURSEWORK_PRIORITY_RE.search(norm) or _CV_RE.search(norm))


def _next_monday_8am(ref: datetime, tz: ZoneInfo) -> datetime:
    """Retourne le prochain lundi à 08h00 strictement après `ref`."""
    local = ref.astimezone(tz) if ref.tzinfo else ref.replace(tzinfo=tz)
    if local.weekday() == 0 and local.time() < time(8, 0):
        target_day = local.date()
    else:
        days_ahead = (7 - local.weekday()) % 7 or 7
        target_day = local.date() + timedelta(days=days_ahead)
    return datetime.combine(target_day, time(8, 0), tzinfo=tz)


class _WeekendBudgetTracker:
    """Applique les limites de charge du week-end selon `work_intensity` (`relax`, `balanced`, `productive`).

    - Les soins personnels / détente (`is_self_care_task`) et soirées (`is_party_or_social_task`)
      ne consomment PAS le plafond de travail/courses.
    - `balanced` : jusqu'à 4h30 (`270 min`) de travail/courses sur le week-end, en préservant au moins
      une demi-journée libre (samedi matin ou dimanche matin).
    - `relax` : dimanche sans travail lourd (soins le dimanche soir autorisés), courses autorisées samedi
      après-midi (`13:30–19:00`) et tâches légères samedi matin (`<= 90 min`).
    - `productive` : jusqu'à 8h (`480 min`) sur le week-end.
    """

    def __init__(
        self,
        work_intensity: str = "balanced",
        free_slots: Sequence[FreeSlot] = (),
        tz: ZoneInfo | None = None,
    ) -> None:
        raw = (work_intensity or "balanced").strip().lower()
        self.work_intensity = raw if raw in ("relax", "balanced", "productive") else "balanced"
        self._weekend_minutes: dict[tuple[int, int], int] = {}
        self._day_minutes: dict[tuple[int, int, int], int] = {}
        self._sat_morning_work_minutes: dict[tuple[int, int], int] = {}
        self._morning_days: dict[tuple[int, int], set[int]] = {}
        self._available_weekend_days: dict[tuple[int, int], set[int]] = {}
        for slot in free_slots:
            s_dt = slot.start.astimezone(tz) if tz is not None else slot.start
            if s_dt.weekday() in (5, 6) and slot.duration_minutes >= 45:
                self._available_weekend_days.setdefault(self._week_key(s_dt.date()), set()).add(s_dt.weekday())

    @staticmethod
    def _week_key(day: date) -> tuple[int, int]:
        iso = day.isocalendar()
        return (iso[0], iso[1])

    @staticmethod
    def _is_morning(start: datetime, end: datetime) -> bool:
        return start.time() < time(12, 30)

    def _has_both_weekend_days_free(self, wk: tuple[int, int]) -> bool:
        return self._available_weekend_days.get(wk, set()) == {5, 6}

    def check(self, start: datetime, end: datetime, task_text: str = "") -> tuple[bool, str | None]:
        weekday = start.weekday()
        if weekday not in (5, 6):
            return True, None
        if task_text and (is_self_care_task(task_text) or is_party_or_social_task(task_text)):
            return True, None

        dur_min = max(0, int((end - start).total_seconds() // 60))
        wk = self._week_key(start.date())
        used_min = self._weekend_minutes.get(wk, 0)
        day_used = self._day_minutes.get((wk[0], wk[1], weekday), 0)
        mornings = self._morning_days.get(wk, set())

        if self.work_intensity == "relax":
            if weekday == 6:
                return False, "mode Relax : dimanche préservé du travail lourd"
            # Samedi : courses/achats autorisés samedi après-midi (13:30–19:00)
            if task_text and is_errand_or_shop_task(task_text):
                if used_min + dur_min > 180:
                    return False, "mode Relax : plafond week-end atteint"
                return True, None
            if end.time() > time(13, 0):
                return False, "mode Relax : samedi après-midi préservé hors courses"
            sat_am_used = self._sat_morning_work_minutes.get(wk, 0)
            if sat_am_used + dur_min > 90:
                return False, "mode Relax : maximum 1h30 de tâches le samedi matin"
            return True, None

        if self.work_intensity == "balanced":
            if used_min + dur_min > 270:
                return False, "mode Équilibré : plafond de 4h30 atteint ce week-end (débordement semaine suivante)"
            # Équilibrage Samedi / Dimanche : max ~55% (150 min) sur une seule journée quand les deux jours sont libres
            other_wd = 6 if weekday == 5 else 5
            other_day_used = self._day_minutes.get((wk[0], wk[1], other_wd), 0)
            if (
                self._has_both_weekend_days_free(wk)
                and (day_used + dur_min) > 150
                and day_used > 0
                and not (other_day_used > 0 and (other_day_used + dur_min) > 150)
            ):
                return (
                    False,
                    "équilibrage week-end : maximum 55% du volume sur une seule journée (répartition samedi/dimanche)",
                )
            if self._is_morning(start, end):
                if other_wd in mornings:
                    return False, "mode Équilibré : une matinée du week-end reste préservée pour le repos"
            return True, None

        # Mode "productive" : plafond large (8h/week-end), équilibré max 55% par jour si les 2 jours sont libres
        if used_min + dur_min > 480:
            return False, "mode Productif : plafond week-end atteint"
        other_wd = 6 if weekday == 5 else 5
        other_day_used = self._day_minutes.get((wk[0], wk[1], other_wd), 0)
        if (
            self._has_both_weekend_days_free(wk)
            and (day_used + dur_min) > 264
            and day_used > 0
            and not (other_day_used > 0 and (other_day_used + dur_min) > 264)
        ):
            return (
                False,
                "équilibrage week-end : maximum 55% du volume sur une seule journée (répartition samedi/dimanche)",
            )
        return True, None

    def day_balance_penalty(self, start: datetime, task_text: str = "") -> int:
        """Favorise le jour le moins chargé entre samedi et dimanche pour équilibrer le week-end."""
        weekday = start.weekday()
        if weekday not in (5, 6):
            return 0
        if task_text and (is_self_care_task(task_text) or is_party_or_social_task(task_text)):
            return 0
        wk = self._week_key(start.date())
        if not self._has_both_weekend_days_free(wk):
            return 0
        day_used = self._day_minutes.get((wk[0], wk[1], weekday), 0)
        other_used = self._day_minutes.get((wk[0], wk[1], 6 if weekday == 5 else 5), 0)
        return 1 if day_used > other_used + 30 else 0

    def record(self, start: datetime, end: datetime, task_text: str = "") -> None:
        weekday = start.weekday()
        if weekday not in (5, 6):
            return
        if task_text and (is_self_care_task(task_text) or is_party_or_social_task(task_text)):
            return
        dur_min = max(0, int((end - start).total_seconds() // 60))
        wk = self._week_key(start.date())
        self._weekend_minutes[wk] = self._weekend_minutes.get(wk, 0) + dur_min
        self._day_minutes[(wk[0], wk[1], weekday)] = self._day_minutes.get((wk[0], wk[1], weekday), 0) + dur_min
        if weekday == 5 and end.time() <= time(13, 0) and not (task_text and is_errand_or_shop_task(task_text)):
            self._sat_morning_work_minutes[wk] = self._sat_morning_work_minutes.get(wk, 0) + dur_min
        if self._is_morning(start, end):
            self._morning_days.setdefault(wk, set()).add(weekday)


def _slot_preference_penalty(start: datetime, end: datetime, task_text: str) -> int:
    """Retourne une pénalité de préférence horaire (0 = idéal, 1 = acceptable, 2 = sous-optimal)."""
    if not task_text:
        return 0
    wd = start.weekday()
    st = start.time()
    et = end.time()

    if is_self_care_task(task_text):
        if wd in (5, 6) and st >= time(18, 30) and et <= DEFAULT_LATEST_TASK_END:
            return 0
        if st >= time(18, 30) and et <= DEFAULT_LATEST_TASK_END:
            return 1
        return 2

    if is_errand_or_shop_task(task_text):
        if wd == 5 and st >= time(13, 30) and et <= time(19, 0):
            return 0
        if wd < 5 and st >= time(16, 0) and et <= time(19, 0):
            return 0
        return 1

    if is_noisy_task(task_text) or (is_home_required_task(task_text) and not is_study_or_cv_task(task_text)):
        if wd == 5 and time(9, 30) <= st and et <= time(19, 0):
            return 0
        if wd < 5 and time(9, 0) <= st and et <= NOISY_TASK_LATEST_END:
            return 1
        if wd == 6 and time(10, 0) <= st and et <= time(19, 0):
            return 1
        return 2

    if is_study_or_cv_task(task_text):
        if wd == 6 and ((st >= time(10, 0) and et <= time(12, 30)) or (st >= time(14, 0) and et <= time(18, 30))):
            return 0
        if wd == 5 and time(9, 30) <= st and et <= time(18, 30):
            return 1
        if wd < 5 and time(9, 0) <= st and et <= time(19, 30):
            return 1
        return 2

    return 0


def _build_clean_relocation_rationale(
    new_start: datetime,
    new_end: datetime,
    task_text: str,
) -> str:
    """Construit un motif naturel en français correspondant exactement au nouveau jour/horaire réel."""
    day_lbl = format_french_day_label(new_start).lower()
    span = f"{new_start.strftime('%H:%M')}–{new_end.strftime('%H:%M')}"
    if is_self_care_task(task_text):
        return f"Moment détente placé {day_lbl} ({span}) pour profiter de ta soirée au calme."
    if is_errand_or_shop_task(task_text):
        return f"Placé {day_lbl} ({span}) pendant les horaires d'ouverture des commerces."
    if is_study_or_cv_task(task_text):
        return f"Session de travail placée au calme {day_lbl} ({span}) pour avancer sereinement."
    return f"Placé {day_lbl} ({span}) sur un créneau libre adapté à ton rythme de la semaine."


def _is_interval_allowed_for_task(
    start: datetime,
    end: datetime,
    task: TaskInput | None,
    course_day_windows: dict[date, tuple[datetime, datetime]],
    busy_intervals: Sequence[tuple[datetime, datetime]],
    *,
    task_text_override: str = "",
    weekend_tracker: _WeekendBudgetTracker | None = None,
    pre_course_deadlines: Sequence[datetime] = (),
    noisy_earliest: time = NOISY_TASK_EARLIEST_START,
    noisy_latest: time = NOISY_TASK_LATEST_END,
    basic_fit_commute_min: int = 0,
) -> tuple[bool, str | None]:
    """Vérifie les contraintes explicites de `task`, les horaires commerces/bruit/21h30, le domicile et la marge avant cours."""
    check_text = task.raw_text if task is not None else task_text_override
    is_party = bool(check_text and is_party_or_social_task(check_text))
    is_shop = bool(check_text and is_errand_or_shop_task(check_text))
    is_noisy = bool(check_text and is_noisy_task(check_text))
    needs_home = is_home_required_task(check_text, task=task)
    explicit_weekday = task.preferred_weekday if task is not None else None

    if basic_fit_commute_min > 0 and is_basic_fit_text(check_text, include_gym_synonyms=True):
        bf_delta = timedelta(minutes=basic_fit_commute_min)
        bf_start = start - bf_delta
        bf_end = end + bf_delta
        for b_start, b_end in busy_intervals:
            if bf_start < b_end and bf_end > b_start:
                return (
                    False,
                    f"les trajets aller/retour Basic-Fit ({basic_fit_commute_min} min chacun) chevauchent un autre créneau",
                )

    # Plafond horaire strict à 21h30 pour toute tâche planifiée (hors soirées, et étendu si plage bruit > 21h30)
    latest_end_cap = max(DEFAULT_LATEST_TASK_END, noisy_latest) if is_noisy else DEFAULT_LATEST_TASK_END
    if not is_party:
        if end.date() > start.date() or end.time() > latest_end_cap:
            return False, f"les tâches planifiées doivent se terminer au plus tard à {latest_end_cap.strftime('%Hh%M')}"

    # Tâches bruyantes / bricolage : strictement dans [noisy_earliest, noisy_latest]
    if is_noisy:
        if start.time() < noisy_earliest or end.time() > noisy_latest:
            return (
                False,
                f"les tâches bruyantes ou de bricolage sont limitées à {noisy_earliest.strftime('%Hh%M')}–{noisy_latest.strftime('%Hh%M')}",
            )

    if is_shop:
        if start.weekday() == 6:
            return False, "les commerces et services sont fermés le dimanche"
        if start.time() < SHOP_OPEN_TIME or end.time() > SHOP_CLOSE_TIME:
            return False, "horaires d'ouverture des commerces (lundi au samedi 09h30–19h00)"

    # Règle domicile : interdit dans un trou entre deux cours sur le campus
    day = start.date()
    if needs_home and day in course_day_windows:
        first_course_start, last_course_end = course_day_windows[day]
        if not (end <= first_course_start or start >= last_course_end):
            return False, "nécessite d'être chez soi (interdit entre deux cours sur le campus)"

    # Marge obligatoire de 20 min avant le début du cours suivant (en plus du trajet)
    if pre_course_deadlines and not is_party:
        pre_course_gap = timedelta(minutes=DEFAULT_PRE_COURSE_MARGIN_MINUTES)
        for deadline in pre_course_deadlines:
            if deadline.date() == day and deadline >= end:
                if (deadline - end) < pre_course_gap:
                    return (
                        False,
                        f"marge minimale obligatoire de {DEFAULT_PRE_COURSE_MARGIN_MINUTES} min avant le cours suivant",
                    )
                break

    # Si l'utilisatrice a explicitement choisi un jour précis (sauf commerce demandé le dimanche), on le force en priorité absolue
    if explicit_weekday is not None and not (is_shop and explicit_weekday == 6):
        if start.weekday() != explicit_weekday:
            day_names = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
            return False, f"jour souhaité par l'utilisatrice : {day_names[explicit_weekday]}"

    # Un choix explicite de jour le week-end assouplit le plafond week-end pour respecter la demande
    bypass_weekend_cap = explicit_weekday is not None and start.weekday() == explicit_weekday
    if weekend_tracker is not None and not bypass_weekend_cap:
        wk_ok, wk_reason = weekend_tracker.check(start, end, task_text=check_text)
        if not wk_ok:
            return False, wk_reason

    if task is None:
        return True, None

    if task.free_days_only and day in course_day_windows:
        return False, "réservée aux jours sans cours"

    if task.avoid_after_courses and day in course_day_windows:
        first_course_start, _last_course_end = course_day_windows[day]
        # Ne jamais placer après le début/la fin des cours sur une journée de cours
        if start >= first_course_start:
            return False, "ne doit pas être placée après les cours"

    if task.buffer_before_next_event_min > 0:
        min_gap = timedelta(minutes=task.buffer_before_next_event_min)
        for b_start, _b_end in busy_intervals:
            if b_start >= end:
                if (b_start - end) < min_gap:
                    return (
                        False,
                        f"marge minimale de {task.buffer_before_next_event_min} min avant l'événement suivant non respectée",
                    )
                break

    return True, None


def _find_nearest_relocation(
    remaining: Sequence[tuple[str, datetime, datetime]],
    desired_start: datetime,
    duration: timedelta,
    *,
    break_minutes: int,
    original_slot_starts: dict[str, datetime],
    max_relocation_hours: int = MAX_AUTO_RELOCATION_HOURS,
    task: TaskInput | None = None,
    task_text_override: str = "",
    course_day_windows: dict[date, tuple[datetime, datetime]] | None = None,
    busy_intervals: Sequence[tuple[datetime, datetime]] = (),
    avoid_dates: set[date] | None = None,
    weekend_tracker: _WeekendBudgetTracker | None = None,
    min_start: datetime | None = None,
    use_smart_preferences: bool = False,
    pre_course_deadlines: Sequence[datetime] = (),
    noisy_earliest: time = NOISY_TASK_EARLIEST_START,
    noisy_latest: time = NOISY_TASK_LATEST_END,
    basic_fit_commute_min: int = 0,
) -> tuple[str, datetime, datetime] | None:
    """Trouve le créneau libre valide le plus proche pouvant accueillir `duration` en respectant toutes les contraintes."""
    break_delta = timedelta(minutes=max(0, break_minutes))
    max_drift_seconds = max_relocation_hours * 3600
    c_windows = course_day_windows or {}
    used_dates = avoid_dates or set()
    buffer_delta = timedelta(minutes=task.buffer_before_next_event_min) if task else timedelta(0)
    pre_course_delta = timedelta(minutes=DEFAULT_PRE_COURSE_MARGIN_MINUTES)
    check_text = task.raw_text if task is not None else task_text_override
    is_party = bool(check_text and is_party_or_social_task(check_text))
    is_shop = bool(check_text and is_errand_or_shop_task(check_text))
    is_noisy = bool(check_text and is_noisy_task(check_text))
    is_self_care = bool(check_text and is_self_care_task(check_text))
    is_study = bool(check_text and is_study_or_cv_task(check_text))
    needs_home = is_home_required_task(check_text, task=task)

    best_key: tuple[int, int, int, int, int, float, int] | None = None
    best_fit: tuple[str, datetime, datetime] | None = None
    is_coursework = bool(check_text and is_coursework_priority_task(check_text))
    # Prochain lundi 08h00 à partir de `desired_start` (échéance implicite pour les tâches scolaires)
    days_to_next_mon = (7 - desired_start.weekday()) % 7
    if days_to_next_mon == 0 and desired_start.time() >= time(8, 0):
        days_to_next_mon = 7
    next_monday_8am = datetime.combine(
        desired_start.date() + timedelta(days=days_to_next_mon),
        time(8, 0),
        tzinfo=desired_start.tzinfo,
    )

    for sid, sub_s, sub_e in remaining:
        if (sub_e - sub_s) < duration:
            continue

        # Respecter une borne minimale (ex. report strictement après le créneau manqué)
        effective_sub_s = max(sub_s, min_start) if min_start is not None else sub_s
        effective_sub_e = sub_e
        tz_local = effective_sub_s.tzinfo
        day_d = effective_sub_s.date()

        # Plafond horaire strict (21h30 par défaut, ou étendu si plage bruit > 21h30)
        if not is_party:
            day_latest_t = max(DEFAULT_LATEST_TASK_END, noisy_latest) if is_noisy else DEFAULT_LATEST_TASK_END
            day_latest = datetime.combine(day_d, day_latest_t, tzinfo=tz_local)
            effective_sub_e = min(effective_sub_e, day_latest)

        # Tâches bruyantes / bricolage : plage configurée (09h00–20h00 par défaut, 09h00–23h00 pour Mattéo)
        if is_noisy:
            noisy_open = datetime.combine(day_d, noisy_earliest, tzinfo=tz_local)
            noisy_close = datetime.combine(day_d, noisy_latest, tzinfo=tz_local)
            effective_sub_s = max(effective_sub_s, noisy_open)
            effective_sub_e = min(effective_sub_e, noisy_close)

        # Si tâche de type achats/commerces : exclure le dimanche et borner à 09h30–19h00
        if is_shop:
            if day_d.weekday() == 6:
                continue
            day_open = datetime.combine(day_d, SHOP_OPEN_TIME, tzinfo=tz_local)
            day_close = datetime.combine(day_d, SHOP_CLOSE_TIME, tzinfo=tz_local)
            effective_sub_s = max(effective_sub_s, day_open)
            effective_sub_e = min(effective_sub_e, day_close)

        if basic_fit_commute_min > 0 and is_basic_fit_text(check_text, include_gym_synonyms=True):
            bf_delta = timedelta(minutes=basic_fit_commute_min)
            effective_sub_s = effective_sub_s + bf_delta
            effective_sub_e = effective_sub_e - bf_delta

        if (effective_sub_e - effective_sub_s) < duration:
            continue

        # Marge obligatoire de 20 min avant le début du cours suivant (en plus du trajet)
        if pre_course_deadlines and not is_party:
            for deadline in pre_course_deadlines:
                if deadline.date() == day_d and deadline >= effective_sub_e:
                    capped_course_e = deadline - pre_course_delta
                    if capped_course_e < effective_sub_e:
                        effective_sub_e = capped_course_e
                    break

        if (effective_sub_e - effective_sub_s) < duration:
            continue

        # Si une marge explicite avant l'événement suivant est exigée, réduire la borne supérieure
        if buffer_delta > timedelta(0):
            for b_start, _b_end in busy_intervals:
                if b_start >= sub_e:
                    capped_e = b_start - buffer_delta
                    if capped_e < effective_sub_e:
                        effective_sub_e = capped_e
                    break

        if (effective_sub_e - effective_sub_s) < duration:
            continue

        # Pause inter-tâches si ce sous-intervalle démarre juste après un créneau déjà alloué
        orig_start = original_slot_starts.get(sid)
        if orig_start is not None and sub_s > orig_start and effective_sub_s == sub_s:
            if (effective_sub_e - (effective_sub_s + break_delta)) >= duration:
                effective_sub_s = effective_sub_s + break_delta

        latest_start = effective_sub_e - duration
        if latest_start < effective_sub_s:
            continue

        # Construire les heures candidates dans ce sous-intervalle (début souhaité, début dispo, ancres intelligentes)
        candidate_starts: list[datetime] = [
            min(max(desired_start, effective_sub_s), latest_start),
            effective_sub_s,
        ]
        if use_smart_preferences:
            wd = day_d.weekday()
            anchor_times: list[time] = []
            if is_self_care:
                anchor_times = [time(18, 30), time(20, 30)]
            elif is_shop:
                anchor_times = [time(13, 30)] if wd == 5 else [time(16, 0)]
            elif is_noisy or (needs_home and not is_study):
                anchor_times = [time(10, 0), time(14, 0)]
            elif is_study and wd == 6:
                anchor_times = [time(10, 0), time(14, 0)]
            for anchor_t in anchor_times:
                anchor_dt = datetime.combine(day_d, anchor_t, tzinfo=tz_local)
                if effective_sub_s <= anchor_dt <= latest_start and anchor_dt not in candidate_starts:
                    candidate_starts.append(anchor_dt)

        for cand_start in candidate_starts:
            cand_end = cand_start + duration
            allowed, _reason = _is_interval_allowed_for_task(
                cand_start,
                cand_end,
                task,
                c_windows,
                busy_intervals,
                task_text_override=task_text_override,
                weekend_tracker=weekend_tracker,
                pre_course_deadlines=pre_course_deadlines,
                noisy_earliest=noisy_earliest,
                noisy_latest=noisy_latest,
                basic_fit_commute_min=basic_fit_commute_min,
            )
            if not allowed:
                continue

            distance_sec = abs((cand_start - desired_start).total_seconds())
            same_day = cand_start.date() == desired_start.date()
            has_strong_rules = bool(
                used_dates
                or is_shop
                or is_noisy
                or needs_home
                or is_self_care
                or use_smart_preferences
                or min_start is not None
                or (weekend_tracker is not None and weekend_tracker.work_intensity in ("relax", "balanced"))
                or (
                    task is not None
                    and (
                        task.preferred_weekday is not None
                        or task.free_days_only
                        or task.avoid_after_courses
                        or task.requires_home
                        or task.buffer_before_next_event_min > 0
                    )
                )
            )
            if not has_strong_rules and not same_day and distance_sec > max_drift_seconds:
                continue

            day_already_used = 1 if cand_start.date() in used_dates else 0
            # Ne jamais sauter à la semaine suivante si un créneau existe dans la semaine courante (surtout avant lundi 08h00)
            if is_coursework and use_smart_preferences:
                week_tier = 0 if cand_end <= next_monday_8am else 1 + max(0, (cand_start.date() - next_monday_8am.date()).days // 7)
            else:
                week_tier = max(0, (cand_start.date() - desired_start.date()).days // 7) if use_smart_preferences else 0
            pref_penalty = _slot_preference_penalty(cand_start, cand_end, check_text) if use_smart_preferences else 0
            balance_penalty = (
                weekend_tracker.day_balance_penalty(cand_start, check_text)
                if (weekend_tracker is not None and use_smart_preferences)
                else 0
            )
            is_later = 1 if cand_start > desired_start else 0
            same_day_rank = 0 if (same_day and not used_dates and not use_smart_preferences) else 1
            rank_key = (day_already_used, week_tier, pref_penalty, balance_penalty, same_day_rank, distance_sec, is_later)

            if best_key is None or rank_key < best_key:
                best_key = rank_key
                best_fit = (sid, cand_start, cand_end)

    return best_fit


def validate_and_repair_proposal(
    proposal: ScheduleProposal,
    free_slots: Sequence[FreeSlot],
    *,
    tz: ZoneInfo,
    break_minutes: int = 15,
    max_relocation_hours: int = MAX_AUTO_RELOCATION_HOURS,
    tasks: Sequence[TaskInput | str] = (),
    existing_events: Sequence[CalendarEvent] = (),
    constraint_blocks: Sequence[CalendarEvent] = (),
    work_intensity: str = "balanced",
    noisy_earliest: time = NOISY_TASK_EARLIEST_START,
    noisy_latest: time = NOISY_TASK_LATEST_END,
    basic_fit_commute_min: int = 0,
) -> tuple[list[ValidatedProposedEvent], list[UnscheduledTask], list[str]]:
    """Vérifie et corrige de manière déterministe chaque proposition renvoyée par Gemini.

    Garantit mathématiquement :
    - chaque `ValidatedProposedEvent` tient intégralement dans un `FreeSlot` valide,
    - aucun chevauchement entre deux événements proposés,
    - durée cohérente (`10 min` à `8h`),
    - respect strict des règles avancées des tâches (`max_session_minutes`, `avoid_after_courses`,
      `free_days_only`, `buffer_before_next_event_min`),
    - interdiction des commerces/achats le dimanche (lun–sam 09h30–19h00),
    - respect du rythme hebdomadaire (`relax`, `balanced`, `productive`) et débordement sur 14 jours,
    - nettoyage de tout code technique `S1`, `S8`... dans les textes naturels.
    """
    normalized_tasks: list[TaskInput] = [
        t if isinstance(t, TaskInput) else TaskInput(raw_text=str(t))
        for t in tasks
        if (t.raw_text.strip() if isinstance(t, TaskInput) else str(t).strip())
    ]
    course_day_windows = _build_course_day_windows(existing_events, tz)
    pre_course_deadlines = _build_pre_course_deadlines(existing_events, constraint_blocks, tz)
    weekend_tracker = _WeekendBudgetTracker(work_intensity, free_slots=free_slots, tz=tz)

    raw_busy: list[tuple[datetime, datetime]] = []
    for ev in existing_events:
        if ev.is_holiday or ev.is_all_day:
            continue
        raw_busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for blk in constraint_blocks:
        raw_busy.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))
    busy_intervals = sorted(raw_busy, key=lambda pair: (pair[0], pair[1]))

    remaining: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots
    ]
    original_slot_starts = {slot.slot_id: slot.start.astimezone(tz) for slot in free_slots}

    validated: list[ValidatedProposedEvent] = []
    unscheduled: list[UnscheduledTask] = [
        u.model_copy(update={"reason": sanitize_natural_text(u.reason) or u.reason})
        for u in proposal.unscheduled_tasks
    ]
    guardrail_notes: list[str] = []
    task_used_dates: dict[str, set[date]] = {}

    for raw_ev in proposal.proposed_events:
        start_dt = _parse_iso_to_tz(raw_ev.start_iso, tz)
        end_dt = _parse_iso_to_tz(raw_ev.end_iso, tz)

        if start_dt is None or end_dt is None or end_dt <= start_dt:
            reason = "L'horaire proposé par l'assistant était invalide."
            unscheduled.append(UnscheduledTask(task=raw_ev.original_task or raw_ev.title, reason=reason))
            guardrail_notes.append(f"« {raw_ev.title} » écarté : horaire invalide ({raw_ev.start_iso} -> {raw_ev.end_iso}).")
            continue

        matched_task = _match_task_for_proposal(raw_ev, normalized_tasks)
        task_text = raw_ev.original_task or raw_ev.title
        clean_rationale = sanitize_natural_text(raw_ev.rationale) or raw_ev.rationale
        clean_description = sanitize_natural_text(raw_ev.description)
        duration = end_dt - start_dt
        duration_min = int(duration.total_seconds() // 60)

        if duration_min < MIN_PROPOSED_DURATION_MINUTES or duration_min > MAX_PROPOSED_DURATION_MINUTES:
            reason = (
                f"La durée proposée ({duration_min} min) n'est pas cohérente "
                f"(attendue entre {MIN_PROPOSED_DURATION_MINUTES} min et {MAX_PROPOSED_DURATION_MINUTES // 60}h)."
            )
            unscheduled.append(UnscheduledTask(task=raw_ev.original_task or raw_ev.title, reason=reason))
            guardrail_notes.append(f"« {raw_ev.title} » écarté : durée incohérente ({duration_min} min).")
            continue

        # Découpage déterministe automatique si Gemini renvoie un bloc dépassant `max_session_minutes`
        session_chunks: list[tuple[str, timedelta, datetime]] = []
        if (
            matched_task is not None
            and matched_task.max_session_minutes is not None
            and duration_min > matched_task.max_session_minutes
        ):
            temp_task = matched_task.model_copy(update={"duration_minutes": duration_min})
            chunk_mins = temp_task.split_session_durations()
            total_chunks = len(chunk_mins)
            guardrail_notes.append(
                f"« {raw_ev.title} » découpée automatiquement en {total_chunks} sessions "
                f"(max {matched_task.max_session_minutes} min/bloc)."
            )
            for idx, c_min in enumerate(chunk_mins, start=1):
                c_title = f"{raw_ev.title} ({idx}/{total_chunks})"
                c_desired = start_dt + timedelta(days=idx - 1)
                session_chunks.append((c_title, timedelta(minutes=c_min), c_desired))
        else:
            session_chunks.append((raw_ev.title, duration, start_dt))

        task_key = matched_task.id if matched_task is not None else _normalize_text(raw_ev.original_task or raw_ev.title)
        used_days_for_task = task_used_dates.setdefault(task_key, set())
        is_split_series = len(session_chunks) > 1

        ref_now_guard = free_slots[0].start.astimezone(tz) if free_slots else datetime.now(tz)
        task_deadline_dt: datetime | None = None
        if matched_task is not None and matched_task.due_date:
            try:
                due_d = date.fromisoformat(matched_task.due_date[:10])
                task_deadline_dt = datetime.combine(due_d, time(21, 30), tzinfo=tz)
            except ValueError:
                task_deadline_dt = None
        parsed_guard = parse_french_datetime(task_text, now=ref_now_guard)
        if parsed_guard.deadline is not None:
            if task_deadline_dt is None or parsed_guard.deadline < task_deadline_dt:
                task_deadline_dt = parsed_guard.deadline

        for chunk_idx, (chunk_title, chunk_dur, desired_chunk_start) in enumerate(session_chunks):
            chunk_end = desired_chunk_start + chunk_dur
            chunk_dur_min = int(chunk_dur.total_seconds() // 60)

            allowed, violation_reason = _is_interval_allowed_for_task(
                desired_chunk_start,
                chunk_end,
                matched_task,
                course_day_windows,
                busy_intervals,
                task_text_override=task_text,
                weekend_tracker=weekend_tracker,
                pre_course_deadlines=pre_course_deadlines,
                noisy_earliest=noisy_earliest,
                noisy_latest=noisy_latest,
                basic_fit_commute_min=basic_fit_commute_min,
            )
            if allowed and task_deadline_dt is not None and chunk_end > task_deadline_dt:
                allowed = False
                violation_reason = f"après l'échéance stricte ({task_deadline_dt.strftime('%d/%m %H:%M')})"
            avoid_days_now = set(used_days_for_task) if (is_split_series or matched_task and matched_task.max_session_minutes) else set()
            day_conflict = bool(avoid_days_now and desired_chunk_start.date() in avoid_days_now)

            matched_sid = (
                _find_exact_fit(remaining, desired_chunk_start, chunk_end, raw_ev.slot_id)
                if (allowed and not day_conflict and not is_split_series)
                else None
            )
            if matched_sid is not None:
                remaining = _carve_from_remaining(remaining, desired_chunk_start, chunk_end)
                used_days_for_task.add(desired_chunk_start.date())
                weekend_tracker.record(desired_chunk_start, chunk_end, task_text=task_text)
                validated.append(
                    ValidatedProposedEvent(
                        title=chunk_title,
                        description=clean_description,
                        start=desired_chunk_start,
                        end=chunk_end,
                        slot_id=matched_sid,
                        original_task=raw_ev.original_task,
                        task_id=matched_task.id if matched_task is not None else None,
                        rationale=clean_rationale,
                        category=raw_ev.category,
                        selected=True,
                        warning=None,
                    )
                )
                continue

            # Tentative de recalage automatique dans un créneau conforme aux contraintes (strictement <= deadline)
            reloc_remaining = remaining
            if task_deadline_dt is not None:
                reloc_remaining = [
                    (sid, s, min(e, task_deadline_dt))
                    for sid, s, e in remaining
                    if s < task_deadline_dt and (min(e, task_deadline_dt) - s) >= chunk_dur
                ]
            relocated = _find_nearest_relocation(
                reloc_remaining,
                min(desired_chunk_start, task_deadline_dt - chunk_dur) if (task_deadline_dt is not None and desired_chunk_start > task_deadline_dt) else desired_chunk_start,
                chunk_dur,
                break_minutes=break_minutes,
                original_slot_starts=original_slot_starts,
                max_relocation_hours=max_relocation_hours,
                task=matched_task,
                task_text_override=task_text,
                course_day_windows=course_day_windows,
                busy_intervals=busy_intervals,
                avoid_dates=avoid_days_now,
                weekend_tracker=weekend_tracker,
                pre_course_deadlines=pre_course_deadlines,
                use_smart_preferences=bool(not allowed),
                noisy_earliest=noisy_earliest,
                noisy_latest=noisy_latest,
                basic_fit_commute_min=basic_fit_commute_min,
            )
            if relocated is not None:
                new_sid, new_start, new_end = relocated
                if basic_fit_commute_min > 0 and is_basic_fit_text(task_text, include_gym_synonyms=True):
                    bf_delta = timedelta(minutes=basic_fit_commute_min)
                    remaining = _carve_from_remaining(remaining, new_start - bf_delta, new_end + bf_delta)
                else:
                    remaining = _carve_from_remaining(remaining, new_start, new_end)
                used_days_for_task.add(new_start.date())
                weekend_tracker.record(new_start, new_end, task_text=task_text)

                # Toujours mettre à jour `rationale` en français naturel correspondant au NOUVEAU jour/horaire réel
                updated_rationale = _build_clean_relocation_rationale(new_start, new_end, task_text)
                if is_split_series:
                    warning_msg = (
                        f"Session découpée automatiquement (max {matched_task.max_session_minutes} min/bloc) "
                        f"et placée le {new_start.strftime('%d/%m %H:%M')}–{new_end.strftime('%H:%M')}."
                    )
                elif not allowed and violation_reason:
                    # Placement guidé par une règle métier (commerces / rythme week-end) : motif propre sans bandeau technique
                    warning_msg = None
                    guardrail_notes.append(f"« {chunk_title} » : {updated_rationale}")
                else:
                    warning_msg = (
                        f"Créneau recalé ({new_start.strftime('%d/%m %H:%M')}–{new_end.strftime('%H:%M')}) "
                        "pour éviter un chevauchement."
                    )
                    guardrail_notes.append(f"« {chunk_title} » : {warning_msg}")
                validated.append(
                    ValidatedProposedEvent(
                        title=chunk_title,
                        description=clean_description,
                        start=new_start,
                        end=new_end,
                        slot_id=new_sid,
                        original_task=raw_ev.original_task,
                        task_id=matched_task.id if matched_task is not None else None,
                        rationale=updated_rationale,
                        category=raw_ev.category,
                        selected=True,
                        warning=warning_msg,
                    )
                )
            else:
                if not allowed and violation_reason:
                    reason = (
                        f"Impossible de placer « {chunk_title} » : contrainte non satisfaite ({violation_reason}) "
                        f"sur les créneaux libres disponibles."
                    )
                else:
                    reason = (
                        f"Le créneau initialement envisagé ({desired_chunk_start.strftime('%d/%m %H:%M')}–{chunk_end.strftime('%H:%M')}) "
                        f"entrait en conflit avec ton emploi du temps et aucun autre créneau libre de {chunk_dur_min} min "
                        "n'était disponible à proximité."
                    )
                unscheduled.append(UnscheduledTask(task=raw_ev.original_task or chunk_title, reason=reason))
                guardrail_notes.append(f"« {chunk_title} » basculé en non planifié : aucun créneau libre compatible.")

    validated.sort(key=lambda ev: (ev.start, ev.end, ev.title))
    return validated, unscheduled, guardrail_notes


# ---------------------------------------------------------------------------
# 5. Repli local déterministe & Orchestration complète (`generate_schedule_proposal` & `SmartScheduler`)
# ---------------------------------------------------------------------------

_DURATION_HOURS_MIN_RE = re.compile(r"(\d+)\s*h(?:\s*(\d{1,2}))?", re.IGNORECASE)
_DURATION_MIN_ONLY_RE = re.compile(r"(\d+)\s*(?:min|minutes?|mn)\b", re.IGNORECASE)
_COGNITIVE_ORDER = {"heavy": 0, "medium": 1, "light": 2}


def _extract_duration_from_text(raw_text: str, default_minutes: int = 60) -> int:
    """Extrait une durée approximative en minutes depuis un libellé libre (ex. '1h30', '45 min')."""
    text = raw_text or ""
    m_hm = _DURATION_HOURS_MIN_RE.search(text)
    if m_hm:
        hours = int(m_hm.group(1))
        mins = int(m_hm.group(2) or 0)
        total = hours * 60 + mins
        if MIN_PROPOSED_DURATION_MINUTES <= total <= MAX_PROPOSED_DURATION_MINUTES:
            return total
    m_min = _DURATION_MIN_ONLY_RE.search(text)
    if m_min:
        total = int(m_min.group(1))
        if MIN_PROPOSED_DURATION_MINUTES <= total <= MAX_PROPOSED_DURATION_MINUTES:
            return total
    return default_minutes


# Heuristiques de durée par mots-clés (texte normalisé sans accents, minuscules).
# L'ordre compte : la première catégorie qui correspond l'emporte (micro-tâches d'abord).
_AUTO_DURATION_KEYWORDS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (
        15,
        (
            "lave-vaisselle",
            "lave vaisselle",
            "lave-vaiselle",
            "lave vaiselle",
            "vaisselle",
            "vaiselle",
            "poubelle",
            "lessive",
            "etendre le linge",
            "arroser",
            "appeler",
            "mail",
            "payer",
            "rappel",
        ),
    ),
    (
        30,
        (
            "aspirateur",
            "menage rapide",
            "ranger",
            "douche",
            "preparer sac",
            "preparer mon sac",
            "preparer le sac",
            "administratif",
        ),
    ),
    (45, ("courses", "sport", "relire")),
    (
        60,
        (
            "revis",
            "devoir",
            "tp",
            "projet",
            "code",
            "presentation",
            "compte-rendu",
            "compte rendu",
        ),
    ),
)
_AUTO_DURATION_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = tuple(
    (minutes, re.compile(r"\b(?:" + "|".join(re.escape(k) for k in keywords) + r")"))
    for minutes, keywords in _AUTO_DURATION_KEYWORDS
)
DEFAULT_AUTO_DURATION_MINUTES = 60
_AUTO_DURATION_FUZZY_RATIO = 0.80


def _estimate_auto_duration(raw_text: str, *, profile_id: str = "default") -> int:
    """Estime la durée d'une tâche en mode Auto : durée écrite dans le titre, sinon mots-clés (exact + tolérance fautes), sinon 60 min."""
    explicit = _extract_duration_from_text(raw_text, default_minutes=0)
    if explicit:
        return explicit
    if profile_id == "matteo" and is_basic_fit_text(raw_text, include_gym_synonyms=True):
        return BASIC_FIT_DEFAULT_DURATION_MINUTES
    norm = _normalize_text(raw_text or "")
    for minutes, pattern in _AUTO_DURATION_PATTERNS:
        if pattern.search(norm):
            return minutes

    # Repli tolérant aux fautes d'orthographe courantes (ex. "vaiselle", "poubele", "aspriateur")
    tokens = re.findall(r"[a-z]+", norm)
    bigrams = [f"{a} {b}" for a, b in zip(tokens, tokens[1:])]
    for minutes, keywords in _AUTO_DURATION_KEYWORDS:
        for kw in keywords:
            kw_clean = kw.replace("-", " ").strip()
            if len(kw_clean) < 5:
                continue
            pool = bigrams if " " in kw_clean else tokens
            for cand in pool:
                if abs(len(cand) - len(kw_clean)) > 2:
                    continue
                if SequenceMatcher(None, kw_clean, cand).ratio() >= _AUTO_DURATION_FUZZY_RATIO:
                    return minutes

    return DEFAULT_AUTO_DURATION_MINUTES

def _infer_task_category(raw_text: str) -> str:
    """Catégorise sommairement une tâche pour le repli local déterministe."""
    norm = _normalize_text(raw_text)
    if any(k in norm for k in ("revis", "devoir", "partiel", "cours", "td", "tp", "exam", "memoire", "rapport")):
        return "etudes"
    if any(k in norm for k in ("sport", "muscu", "course", "velo", "piscine", "yoga", "salle")):
        return "sport"
    if any(k in norm for k in ("course", "supermarche", "auchan", "picard", "otera", "leclerc", "menage", "lessive")):
        return "courses"
    if any(k in norm for k in ("rdv", "medecin", "banque", "caf", "impot", "admin", "dossier", "mail")):
        return "administratif"
    return "personnel"


_DESC_SPLIT_RE = re.compile(
    r"(?:d[eé]couper|diviser|r[eé]partir|fractionner|scinder|faire)?\s*(?:en|sur)\s+(\d+)\s*(?:sessions?|blocs?|fois|s[eé]ances?)",
    re.IGNORECASE,
)
_DESC_DELAY_RE = re.compile(
    r"(\d+)(?:\s*(?:-|–|à|a)\s*(\d+))?\s*jours?\s+apr[eè]s\s+([a-zA-ZÀ-ÿ0-9 '\-]{3,40})",
    re.IGNORECASE,
)
_IMPORTANCE_ORDER = {"high": 0, "normal": 1, "low": 2}


def _extract_description_constraints(
    task: TaskInput,
    *,
    existing_events: Sequence[CalendarEvent],
    tz: ZoneInfo,
) -> tuple[int | None, datetime | None, datetime | None]:
    """Extrait `(session_count, min_start_from_delay, max_due_end)` depuis `task.description` et `task.due_date`."""
    desc = (task.description or "").strip()
    session_count: int | None = None
    min_start: datetime | None = None
    max_due_end: datetime | None = None

    if task.due_date:
        try:
            due_d = date.fromisoformat(task.due_date[:10])
            max_due_end = datetime.combine(due_d, time(21, 30), tzinfo=tz)
        except ValueError:
            max_due_end = None

    parsed_dl = parse_french_datetime(task.raw_text, now=datetime.now(tz))
    if parsed_dl.deadline is not None:
        if max_due_end is None or parsed_dl.deadline < max_due_end:
            max_due_end = parsed_dl.deadline

    if not desc:
        return session_count, min_start, max_due_end

    m_split = _DESC_SPLIT_RE.search(desc)
    if m_split:
        try:
            cnt = int(m_split.group(1))
            if 2 <= cnt <= 10:
                session_count = cnt
        except ValueError:
            pass

    m_delay = _DESC_DELAY_RE.search(desc)
    if m_delay:
        try:
            min_days = int(m_delay.group(1))
            raw_anchor = _normalize_text(m_delay.group(3))
            # Stop words courants après le mot-clé cible
            anchor_words = [
                w
                for w in re.split(r"[\s,.;:!?]+", raw_anchor)
                if len(w) >= 3 and w not in ("une", "des", "les", "mon", "mes", "son", "ses", "pour", "avec", "peut")
            ]
            if anchor_words and min_days >= 1:
                stem = anchor_words[0][:5]
                matched_dates: list[datetime] = []
                for ev in existing_events:
                    if ev.is_holiday:
                        continue
                    hay = _normalize_text(f"{ev.title} {ev.description or ''}")
                    if any(w in hay for w in anchor_words) or (len(stem) >= 4 and stem in hay):
                        matched_dates.append(ev.end.astimezone(tz))
                if matched_dates:
                    anchor_dt = min(matched_dates)
                    target_day = anchor_dt.date() + timedelta(days=min_days)
                    min_start = datetime.combine(target_day, time(8, 0), tzinfo=tz)
        except ValueError:
            pass

    return session_count, min_start, max_due_end


def _fallback_deterministic_schedule(
    *,
    tasks: Sequence[TaskInput],
    free_slots: Sequence[FreeSlot],
    tz: ZoneInfo,
    break_minutes: int = 15,
    existing_events: Sequence[CalendarEvent] = (),
    constraint_blocks: Sequence[CalendarEvent] = (),
    error_reason: str = "",
    work_intensity: str = "balanced",
    noisy_earliest: time = NOISY_TASK_EARLIEST_START,
    noisy_latest: time = NOISY_TASK_LATEST_END,
    profile_id: str = "default",
) -> tuple[list[ValidatedProposedEvent], list[UnscheduledTask], list[str], str]:
    """Place les tâches de manière 100 % déterministe dans les créneaux libres si Gemini est indisponible.

    Respecte strictement :
    - `duration_minutes` (ou durée estimée par mots-clés réalistes en mode Auto),
    - `max_session_minutes` (découpage automatique sur plusieurs jours distincts),
    - `avoid_after_courses`, `free_days_only`, `buffer_before_next_event_min`,
    - l'interdiction des commerces/achats le dimanche (lun–sam 09h30–19h00),
    - l'équilibre Travail / Plaisir & Week-end (`relax`, `balanced`, `productive`) avec débordement sur 14 jours,
    - les trajets Transvilles T1/T2, repas, sommeil et pauses déjà soustraits dans `free_slots`.
    """
    if not tasks:
        return [], [], [], "Aucune tâche à planifier."

    if not free_slots:
        unscheduled = [
            UnscheduledTask(
                task=t.raw_text,
                reason="Aucun créneau libre disponible sur la période demandée.",
            )
            for t in tasks
        ]
        return [], unscheduled, [], "Aucun créneau libre n'a été trouvé sur la période demandée."

    course_day_windows = _build_course_day_windows(existing_events, tz)
    pre_course_deadlines = _build_pre_course_deadlines(existing_events, constraint_blocks, tz)
    weekend_tracker = _WeekendBudgetTracker(work_intensity, free_slots=free_slots, tz=tz)

    raw_busy: list[tuple[datetime, datetime]] = []
    for ev in existing_events:
        if ev.is_holiday or ev.is_all_day:
            continue
        raw_busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for blk in constraint_blocks:
        raw_busy.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))
    busy_intervals = sorted(raw_busy, key=lambda pair: (pair[0], pair[1]))

    remaining: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots
    ]
    original_slot_starts = {slot.slot_id: slot.start.astimezone(tz) for slot in free_slots}
    anchor_dt = free_slots[0].start.astimezone(tz)

    # Trier les tâches : jour souhaité explicite en priorité absolue, puis importance haute, puis tâches scolaires, puis contraintes fortes
    ordered_tasks = sorted(
        tasks,
        key=lambda t: (
            0 if t.preferred_weekday is not None else 1,
            _IMPORTANCE_ORDER.get(getattr(t, "importance", "normal"), 1),
            0 if is_coursework_priority_task(t.raw_text) else 1,
            0 if t.free_days_only else 1,
            0 if t.avoid_after_courses else 1,
            0 if is_errand_or_shop_task(t.raw_text) else 1,
            _COGNITIVE_ORDER.get(t.cognitive_load, 1),
            -(t.duration_minutes or _estimate_auto_duration(t.raw_text, profile_id=profile_id)),
        ),
    )

    validated: list[ValidatedProposedEvent] = []
    unscheduled: list[UnscheduledTask] = []
    is_instant_mode = error_reason in ("mode_instantane", "annule")
    guardrail_notes: list[str] = (
        []
        if is_instant_mode
        else ["Planification effectuée par le moteur local déterministe (API Gemini indisponible ou quota atteint)."]
    )
    basic_fit_commute_min = BASIC_FIT_COMMUTE_MINUTES if profile_id == "matteo" else 0

    for task in ordered_tasks:
        total_dur = (
            task.duration_minutes
            if task.duration_minutes is not None
            else _estimate_auto_duration(task.raw_text, profile_id=profile_id)
        )
        total_dur = max(MIN_PROPOSED_DURATION_MINUTES, min(MAX_PROPOSED_DURATION_MINUTES, total_dur))

        desc_sessions, desc_min_start, desc_max_due = _extract_description_constraints(
            task,
            existing_events=existing_events,
            tz=tz,
        )
        eff_max_session = task.max_session_minutes
        if eff_max_session is None and desc_sessions is not None and total_dur >= 30:
            eff_max_session = max(15, math.ceil(total_dur / desc_sessions))

        task_with_dur = task.model_copy(
            update={
                "duration_minutes": total_dur,
                "max_session_minutes": eff_max_session,
            }
        )
        chunk_mins = task_with_dur.split_session_durations()
        total_chunks = len(chunk_mins)
        used_days: set[date] = set()
        category = _infer_task_category(task.raw_text)

        if total_chunks > 1:
            guardrail_notes.append(
                f"« {task.raw_text} » découpée automatiquement en {total_chunks} sessions "
                f"(max {eff_max_session} min/bloc)."
            )

        base_anchor = max(anchor_dt, desc_min_start) if desc_min_start is not None else anchor_dt
        for idx, c_min in enumerate(chunk_mins, start=1):
            chunk_title = f"{task.raw_text.strip()} ({idx}/{total_chunks})" if total_chunks > 1 else task.raw_text.strip()
            desired_start = base_anchor + timedelta(days=idx - 1)
            if desc_max_due is not None and desired_start > desc_max_due:
                desired_start = base_anchor

            # Filtrer STRICTEMENT les créneaux avant l'échéance (ne jamais placer après la deadline)
            candidate_remaining = remaining
            if desc_max_due is not None:
                candidate_remaining = [
                    (sid, s, min(e, desc_max_due))
                    for sid, s, e in remaining
                    if s < desc_max_due and (min(e, desc_max_due) - s) >= timedelta(minutes=c_min)
                ]

            relocated = _find_nearest_relocation(
                candidate_remaining,
                desired_start,
                timedelta(minutes=c_min),
                break_minutes=break_minutes,
                original_slot_starts=original_slot_starts,
                max_relocation_hours=24 * 14,
                task=task_with_dur,
                course_day_windows=course_day_windows,
                busy_intervals=busy_intervals,
                avoid_dates=set(used_days) if total_chunks > 1 else set(),
                weekend_tracker=weekend_tracker,
                pre_course_deadlines=pre_course_deadlines,
                min_start=desc_min_start,
                use_smart_preferences=True,
                noisy_earliest=noisy_earliest,
                noisy_latest=noisy_latest,
                basic_fit_commute_min=basic_fit_commute_min,
            )
            if relocated is not None:
                sid, new_start, new_end = relocated
                if basic_fit_commute_min > 0 and is_basic_fit_text(task.raw_text, include_gym_synonyms=True):
                    bf_delta = timedelta(minutes=basic_fit_commute_min)
                    remaining = _carve_from_remaining(remaining, new_start - bf_delta, new_end + bf_delta)
                else:
                    remaining = _carve_from_remaining(remaining, new_start, new_end)
                used_days.add(new_start.date())
                weekend_tracker.record(new_start, new_end, task_text=task.raw_text)
                ev_desc = (
                    f"{task.description} ({c_min} min)"
                    if task.description
                    else f"Planifié automatiquement par SmartPlanner ({c_min} min)."
                )
                validated.append(
                    ValidatedProposedEvent(
                        title=chunk_title,
                        description=ev_desc,
                        start=new_start,
                        end=new_end,
                        slot_id=sid,
                        original_task=task.raw_text,
                        task_id=task.id,
                        rationale=_build_clean_relocation_rationale(new_start, new_end, task.raw_text),
                        category=category,
                        selected=True,
                        warning=None,
                    )
                )
            else:
                constraint_bits: list[str] = []
                if task.free_days_only:
                    constraint_bits.append("jour sans cours uniquement")
                if task.avoid_after_courses:
                    constraint_bits.append("éviter après une journée de cours")
                if is_errand_or_shop_task(task.raw_text):
                    constraint_bits.append("commerces ouverts lun–sam 09h30–19h00")
                if task.buffer_before_next_event_min > 0:
                    constraint_bits.append(f"marge de {task.buffer_before_next_event_min} min avant l'événement suivant")
                details = f" ({', '.join(constraint_bits)})" if constraint_bits else ""
                unscheduled.append(
                    UnscheduledTask(
                        task=task.raw_text,
                        reason=f"Aucun créneau libre de {c_min} min compatible{details} sur la période.",
                    )
                )

    validated.sort(key=lambda ev: (ev.start, ev.end, ev.title))

    err_low = (error_reason or "").lower()
    if error_reason == "mode_instantane":
        summary = (
            f"Planning instantané généré localement : {len(validated)} créneau(x) placé(s) "
            "en respectant tes cours, trajets Transvilles et ton équilibre"
            + (f", {len(unscheduled)} tâche(s) non placée(s)." if unscheduled else ".")
        )
        return validated, unscheduled, guardrail_notes, sanitize_natural_text(summary)
    if "annul" in err_low:
        summary = (
            f"Mode rapide activé : {len(validated)} créneau(x) placé(s) instantanément "
            "en respectant tes cours, trajets Transvilles et ton équilibre"
            + (f", {len(unscheduled)} tâche(s) non placée(s)." if unscheduled else ".")
        )
        return validated, unscheduled, guardrail_notes, sanitize_natural_text(summary)

    if "402" in err_low or "payment" in err_low:
        cause = "API Gemini (402 / quota prépayé non requis)"
    elif "429" in err_low or "resource_exhausted" in err_low or "quota" in err_low:
        cause = "quota Gemini atteint (429)"
    else:
        cause = "API Gemini momentanément indisponible"

    summary = (
        f"Mode local déterministe activé ({cause}) : "
        f"{len(validated)} créneau(x) placé(s) en respectant tes cours, trajets Transvilles et ton équilibre"
        + (f", {len(unscheduled)} tâche(s) non placée(s)." if unscheduled else ".")
    )
    return validated, unscheduled, guardrail_notes, sanitize_natural_text(summary)


_WEEKDAY_NAME_TO_INDEX = {
    "lundi": 0,
    "mardi": 1,
    "mercredi": 2,
    "jeudi": 3,
    "vendredi": 4,
    "samedi": 5,
    "dimanche": 6,
}
_EXPLICIT_TIME_RE = re.compile(r"\b(\d{1,2})\s*[h:]\s*(\d{2})?\b", re.IGNORECASE)
_EXPLICIT_TIME_RANGE_RE = re.compile(
    r"\b(\d{1,2})\s*[h:]\s*(\d{2})?\s*(?:-|–|—|a|à|jusqu'?a|jusqu'?à)\s*(\d{1,2})\s*[h:]\s*(\d{2})?\b",
    re.IGNORECASE,
)


def _infer_impromptu_event_window(
    title: str,
    *,
    now: datetime,
    tz: ZoneInfo,
    start: datetime | None = None,
    end: datetime | None = None,
    is_party: bool | None = None,
) -> tuple[datetime, datetime, bool]:
    """Détermine `(start, end, is_party_flag)` pour une soirée ou un imprévu prioritaire."""
    party_flag = is_party_or_social_task(title) if is_party is None else bool(is_party)
    norm = _normalize_text(title)
    explicit_range = _EXPLICIT_TIME_RANGE_RE.search(norm)

    if start is not None:
        ev_start = start.astimezone(tz) if start.tzinfo else start.replace(tzinfo=tz)
    else:
        target_day = now.date()
        if "apres-demain" in norm or "apres demain" in norm:
            target_day = now.date() + timedelta(days=2)
        elif "demain" in norm:
            target_day = now.date() + timedelta(days=1)
        elif "ce soir" in norm or "aujourd" in norm:
            target_day = now.date()
        else:
            for name, wd in _WEEKDAY_NAME_TO_INDEX.items():
                if re.search(rf"\b{name}\b", norm):
                    delta = (wd - now.weekday()) % 7
                    target_day = now.date() + timedelta(days=delta)
                    break

        start_hour, start_min = (20, 0) if party_flag else (18, 0)
        m_time = explicit_range or _EXPLICIT_TIME_RE.search(norm)
        if m_time:
            h_val = int(m_time.group(1))
            m_val = int(m_time.group(2) or 0)
            if 0 <= h_val <= 23 and 0 <= m_val <= 59:
                start_hour, start_min = h_val, m_val

        ev_start = datetime.combine(target_day, time(start_hour, start_min), tzinfo=tz)
        if ev_start < now and target_day == now.date():
            ev_start = round_up_15_minutes(now, tz)

    if end is not None:
        ev_end = end.astimezone(tz) if end.tzinfo else end.replace(tzinfo=tz)
        if ev_end <= ev_start:
            ev_end = ev_start + timedelta(hours=3)
    elif explicit_range is not None:
        end_h = int(explicit_range.group(3))
        end_m = int(explicit_range.group(4) or 0)
        if 0 <= end_h <= 23 and 0 <= end_m <= 59:
            ev_end = datetime.combine(ev_start.date(), time(end_h, end_m), tzinfo=tz)
            if ev_end <= ev_start:
                ev_end = ev_end + timedelta(days=1)
        else:
            ev_end = ev_start + timedelta(hours=2)
    elif party_flag:
        # Vendredi ou samedi soir -> jusqu'à 02:00 ; semaine -> jusqu'à 01:00
        end_hour = 2 if ev_start.weekday() in (4, 5) else 1
        next_day = ev_start.date() + timedelta(days=1)
        ev_end = datetime.combine(next_day, time(end_hour, 0), tzinfo=tz)
        if ev_end <= ev_start:
            ev_end = ev_start + timedelta(hours=4)
    else:
        ev_end = ev_start + timedelta(hours=2)

    return ev_start, ev_end, party_flag


def add_impromptu_event_and_reschedule(
    *,
    title: str,
    existing_events: Sequence[CalendarEvent],
    existing_proposals: Sequence[ValidatedProposedEvent],
    config: AppConfig,
    start: datetime | None = None,
    end: datetime | None = None,
    is_party: bool | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
) -> tuple[CalendarEvent, list[ValidatedProposedEvent], list[str], list[UnscheduledTask]]:
    """Ajoute une soirée / un imprévu en priorité absolue et décale automatiquement les tâches IA en conflit.

    Gère également le tampon « lendemain de soirée » (matinée suivante bloquée jusqu'à 11h00) :
    toute tâche IA planifiée sur la soirée OU sur la matinée de récupération est automatiquement
    déplacée vers le prochain créneau libre compatible.
    """
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )
    ev_start, ev_end, party_flag = _infer_impromptu_event_window(
        title,
        now=current_now,
        tz=tz,
        start=start,
        end=end,
        is_party=is_party,
    )

    new_event = CalendarEvent(
        title=title.strip() or "Soirée / Imprévu",
        start=ev_start,
        end=ev_end,
        source=EventSource.GOOGLE_PERSONAL,
        description=(
            "Soirée / événement social prioritaire ajouté dans SmartPlanner "
            "(matinée suivante préservée automatiquement)."
            if party_flag
            else "Imprévu prioritaire ajouté dans SmartPlanner."
        ),
        is_smartplanner_created=True,
    )

    days = max(14, config.scheduling.horizon_days)
    window_start = min(round_up_15_minutes(current_now, tz), ev_start)
    window_end = max(window_start + timedelta(days=days), ev_end + timedelta(days=7))

    updated_events = filter_dismissed_ics_events(existing_events, config.dismissed_ics_events, tz=tz) + [new_event]
    dynamic_events = build_dynamic_rule_events(
        events=updated_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    effective_events = updated_events + dynamic_events
    constraint_blocks = build_constraint_blocks(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
        transvilles_service=transvilles_service,
    )
    routine_events = build_routine_events(
        events=effective_events,
        constraint_blocks=constraint_blocks,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    all_fixed_events = effective_events + routine_events

    # Intervalles nouvellement bloqués : la soirée elle-même + tous les blocs de contraintes (ex. repos lendemain)
    blocking_intervals: list[tuple[datetime, datetime]] = [(ev_start, ev_end)]
    for blk in constraint_blocks:
        blocking_intervals.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))

    kept: list[ValidatedProposedEvent] = []
    conflicting: list[ValidatedProposedEvent] = []
    for prop in existing_proposals:
        p_s = prop.start.astimezone(tz)
        p_e = prop.end.astimezone(tz)
        has_conflict = any(not (p_e <= b_s or p_s >= b_e) for b_s, b_e in blocking_intervals)
        if has_conflict:
            conflicting.append(prop)
        else:
            kept.append(prop)

    if not conflicting:
        return new_event, list(existing_proposals), [], []

    free_slots = compute_free_gaps(
        events=updated_events,
        config=config,
        window_start=round_up_15_minutes(current_now, tz),
        window_end=window_end,
        proposals=kept,
        dynamic_events=dynamic_events,
        constraint_blocks=constraint_blocks,
        routine_events=routine_events,
        transvilles_service=transvilles_service,
        round_start=False,
    )
    remaining: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots
    ]
    original_slot_starts = {slot.slot_id: slot.start.astimezone(tz) for slot in free_slots}
    weekend_tracker = _WeekendBudgetTracker(config.work_intensity, free_slots=free_slots, tz=tz)

    for prop in kept:
        p_s = prop.start.astimezone(tz)
        p_e = prop.end.astimezone(tz)
        weekend_tracker.record(p_s, p_e)

    course_day_windows = _build_course_day_windows(all_fixed_events, tz)
    pre_course_deadlines = _build_pre_course_deadlines(all_fixed_events, constraint_blocks, tz)
    raw_busy: list[tuple[datetime, datetime]] = []
    for ev in all_fixed_events:
        if ev.is_holiday or ev.is_all_day:
            continue
        raw_busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for blk in constraint_blocks:
        raw_busy.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))
    busy_intervals = sorted(raw_busy, key=lambda pair: (pair[0], pair[1]))

    rescheduled_notices: list[str] = []
    unscheduled: list[UnscheduledTask] = []
    final_proposals = list(kept)

    noisy_earliest = parse_hhmm(config.constraints.noisy_task_start)
    noisy_latest = parse_hhmm(config.constraints.noisy_task_end)
    basic_fit_commute_min = BASIC_FIT_COMMUTE_MINUTES if config.profile_id == "matteo" else 0
    for prop in conflicting:
        dur = prop.end - prop.start
        min_after = max(round_up_15_minutes(current_now, tz), prop.start.astimezone(tz))
        relocated = _find_nearest_relocation(
            remaining,
            min_after,
            dur,
            break_minutes=config.scheduling.default_break_between_tasks_minutes,
            original_slot_starts=original_slot_starts,
            max_relocation_hours=24 * 14,
            task_text_override=prop.original_task or prop.title,
            course_day_windows=course_day_windows,
            busy_intervals=busy_intervals,
            weekend_tracker=weekend_tracker,
            pre_course_deadlines=pre_course_deadlines,
            min_start=round_up_15_minutes(current_now, tz),
            noisy_earliest=noisy_earliest,
            noisy_latest=noisy_latest,
            basic_fit_commute_min=basic_fit_commute_min,
        )
        if relocated is not None:
            new_sid, new_s, new_e = relocated
            remaining = _carve_from_remaining(remaining, new_s, new_e)
            weekend_tracker.record(new_s, new_e)
            day_label = format_french_day_label(new_s)
            notice = (
                f"« {prop.title} » décalé automatiquement au {day_label.lower()} "
                f"({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}) suite à « {new_event.title} »."
            )
            rescheduled_notices.append(notice)
            final_proposals.append(
                prop.model_copy(
                    update={
                        "start": new_s,
                        "end": new_e,
                        "slot_id": new_sid,
                        "rationale": sanitize_natural_text(
                            f"Décalé automatiquement au {day_label.lower()} pour laisser place à « {new_event.title} »."
                        ),
                        "warning": notice,
                    }
                )
            )
        else:
            unscheduled.append(
                UnscheduledTask(
                    task=prop.original_task or prop.title,
                    reason=(
                        f"En conflit avec « {new_event.title} » et aucun autre créneau libre compatible "
                        "n'a été trouvé sur les 14 prochains jours."
                    ),
                )
            )

    final_proposals.sort(key=lambda p: (p.start, p.end, p.title))
    return new_event, final_proposals, rescheduled_notices, unscheduled


def postpone_proposed_event(
    *,
    title: str,
    original_task: str,
    duration_minutes: int,
    missed_start: datetime,
    missed_end: datetime,
    existing_events: Sequence[CalendarEvent],
    other_proposals: Sequence[ValidatedProposedEvent],
    config: AppConfig,
    category: str = "personnel",
    task_constraints: TaskInput | None = None,
    task_id: str | None = None,
    deadline: datetime | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
) -> tuple[ValidatedProposedEvent | None, str]:
    """Déplace une tâche vers le prochain créneau libre compatible (sans dépasser son échéance)."""
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )
    m_start = missed_start.astimezone(tz) if missed_start.tzinfo else missed_start.replace(tzinfo=tz)
    m_end = missed_end.astimezone(tz) if missed_end.tzinfo else missed_end.replace(tzinfo=tz)

    # Déterminer la deadline stricte éventuelle (explicite, issue de task_constraints ou du libellé)
    eff_deadline: datetime | None = None
    if deadline is not None:
        eff_deadline = deadline.astimezone(tz) if deadline.tzinfo else deadline.replace(tzinfo=tz)
    elif task_constraints is not None and task_constraints.due_date:
        try:
            due_d = date.fromisoformat(task_constraints.due_date[:10])
            eff_deadline = datetime.combine(due_d, DEFAULT_LATEST_TASK_END, tzinfo=tz)
        except ValueError:
            eff_deadline = None
    else:
        parsed_dl = parse_french_datetime(original_task or title, now=current_now)
        if parsed_dl.deadline is not None:
            eff_deadline = parsed_dl.deadline.astimezone(tz) if parsed_dl.deadline.tzinfo else parsed_dl.deadline.replace(tzinfo=tz)

    search_after = round_up_15_minutes(max(current_now, m_end), tz)
    days = max(14, config.scheduling.horizon_days)
    window_start = min(round_up_15_minutes(current_now, tz), m_start)
    window_end = search_after + timedelta(days=days)
    safe_dur = max(MIN_PROPOSED_DURATION_MINUTES, min(MAX_PROPOSED_DURATION_MINUTES, int(duration_minutes)))

    if eff_deadline is not None:
        if search_after + timedelta(minutes=safe_dur) > eff_deadline:
            return (
                None,
                f"Aucun créneau libre de {safe_dur} min disponible avant l'échéance ({eff_deadline.strftime('%d/%m %H:%M')}) pour « {title} ».",
            )
        window_end = min(window_end, eff_deadline)

    # Bloquer explicitement le créneau d'origine pour qu'il ne soit pas reproposé
    missed_blocker = CalendarEvent(
        id=f"postponed-origin-{m_start.strftime('%Y%m%d%H%M')}",
        title="Créneau reporté",
        start=m_start,
        end=m_end,
        source=EventSource.CONSTRAINT,
    )
    active_existing = filter_dismissed_ics_events(existing_events, config.dismissed_ics_events, tz=tz)
    dynamic_events = build_dynamic_rule_events(
        events=active_existing,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    effective_events = list(active_existing) + dynamic_events
    constraint_blocks = build_constraint_blocks(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
        transvilles_service=transvilles_service,
    )
    routine_events = build_routine_events(
        events=effective_events,
        constraint_blocks=constraint_blocks,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    all_fixed = effective_events + routine_events

    free_slots = compute_free_gaps(
        events=active_existing,
        config=config,
        window_start=search_after,
        window_end=window_end,
        proposals=other_proposals,
        extra_blockers=[missed_blocker],
        dynamic_events=dynamic_events,
        constraint_blocks=constraint_blocks,
        routine_events=routine_events,
        transvilles_service=transvilles_service,
        round_start=False,
    )
    remaining: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots
        if eff_deadline is None or slot.end.astimezone(tz) <= eff_deadline
    ]
    original_slot_starts = {slot.slot_id: slot.start.astimezone(tz) for slot in free_slots}
    weekend_tracker = _WeekendBudgetTracker(config.work_intensity, free_slots=free_slots, tz=tz)

    for prop in other_proposals:
        p_s = prop.start.astimezone(tz)
        p_e = prop.end.astimezone(tz)
        weekend_tracker.record(p_s, p_e)

    course_day_windows = _build_course_day_windows(all_fixed, tz)
    pre_course_deadlines = _build_pre_course_deadlines(all_fixed, constraint_blocks, tz)
    raw_busy: list[tuple[datetime, datetime]] = []
    for ev in all_fixed:
        if ev.is_holiday or ev.is_all_day:
            continue
        raw_busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for blk in constraint_blocks:
        raw_busy.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))
    busy_intervals = sorted(raw_busy, key=lambda pair: (pair[0], pair[1]))

    noisy_earliest = parse_hhmm(config.constraints.noisy_task_start)
    noisy_latest = parse_hhmm(config.constraints.noisy_task_end)
    basic_fit_commute_min = BASIC_FIT_COMMUTE_MINUTES if config.profile_id == "matteo" else 0
    relocated = _find_nearest_relocation(
        remaining,
        search_after,
        timedelta(minutes=safe_dur),
        break_minutes=config.scheduling.default_break_between_tasks_minutes,
        original_slot_starts=original_slot_starts,
        max_relocation_hours=24 * 14,
        task=task_constraints,
        task_text_override=original_task or title,
        course_day_windows=course_day_windows,
        busy_intervals=busy_intervals,
        weekend_tracker=weekend_tracker,
        pre_course_deadlines=pre_course_deadlines,
        min_start=search_after,
        noisy_earliest=noisy_earliest,
        noisy_latest=noisy_latest,
        basic_fit_commute_min=basic_fit_commute_min,
    )
    if relocated is None:
        if eff_deadline is not None:
            return (
                None,
                f"Aucun créneau libre de {safe_dur} min disponible avant l'échéance ({eff_deadline.strftime('%d/%m %H:%M')}) pour « {title} ».",
            )
        return None, f"Aucun prochain créneau libre de {safe_dur} min trouvé sur les {days} prochains jours pour « {title} »."

    sid, new_s, new_e = relocated
    missed_label = format_french_day_label(m_start).lower()
    new_label = format_french_day_label(new_s).lower()
    is_truly_missed = m_end <= current_now
    origin_desc = (
        f"Reporté après le créneau manqué du {missed_label} ({m_start.strftime('%H:%M')}–{m_end.strftime('%H:%M')})."
        if is_truly_missed
        else f"Reporté depuis {missed_label} {m_start.strftime('%H:%M')}."
    )
    rescheduled = ValidatedProposedEvent(
        title=title.strip(),
        description=origin_desc,
        start=new_s,
        end=new_e,
        slot_id=sid,
        original_task=original_task or title,
        task_id=task_id or (task_constraints.id if task_constraints is not None else None),
        rationale=sanitize_natural_text(
            f"Reporté au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')})."
        ),
        category=category or _infer_task_category(title),
        selected=True,
        warning=None,
    )
    return (
        rescheduled,
        f"« {title.strip()} » reporté au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}).",
    )


def _find_earliest_slot_before(
    remaining: Sequence[tuple[str, datetime, datetime]],
    *,
    earliest_start: datetime,
    before_start: datetime,
    duration: timedelta,
    break_minutes: int,
    original_slot_starts: dict[str, datetime],
    task: TaskInput | None,
    task_text_override: str,
    course_day_windows: dict[date, tuple[datetime, datetime]],
    busy_intervals: Sequence[tuple[datetime, datetime]],
    weekend_tracker: _WeekendBudgetTracker,
    pre_course_deadlines: Sequence[datetime] = (),
    noisy_earliest: time = NOISY_TASK_EARLIEST_START,
    noisy_latest: time = NOISY_TASK_LATEST_END,
    basic_fit_commute_min: int = 0,
) -> tuple[str, datetime, datetime] | None:
    """Cherche le créneau libre compatible le plus tôt possible strictement avant `before_start`."""
    break_delta = timedelta(minutes=max(0, break_minutes))
    buffer_delta = timedelta(minutes=task.buffer_before_next_event_min) if task else timedelta(0)
    check_text = task.raw_text if task is not None else task_text_override
    is_shop = bool(check_text and is_errand_or_shop_task(check_text))

    for sid, sub_s, sub_e in sorted(remaining, key=lambda item: (item[1], item[2])):
        if sub_s >= before_start:
            break
        eff_s = max(sub_s, earliest_start)
        eff_e = sub_e
        if is_shop:
            if eff_s.weekday() == 6:
                continue
            day_open = datetime.combine(eff_s.date(), SHOP_OPEN_TIME, tzinfo=eff_s.tzinfo)
            day_close = datetime.combine(eff_s.date(), SHOP_CLOSE_TIME, tzinfo=eff_s.tzinfo)
            eff_s = max(eff_s, day_open)
            eff_e = min(eff_e, day_close)
        if buffer_delta > timedelta(0):
            for b_start, _b_end in busy_intervals:
                if b_start >= sub_e:
                    capped_e = b_start - buffer_delta
                    if capped_e < eff_e:
                        eff_e = capped_e
                    break

        orig_start = original_slot_starts.get(sid)
        if orig_start is not None and sub_s > orig_start and eff_s == sub_s:
            if (eff_e - (eff_s + break_delta)) >= duration:
                eff_s = eff_s + break_delta

        if (eff_e - eff_s) < duration:
            continue
        if eff_s >= before_start:
            continue

        cand_start = eff_s
        cand_end = cand_start + duration
        allowed, _reason = _is_interval_allowed_for_task(
            cand_start,
            cand_end,
            task,
            course_day_windows,
            busy_intervals,
            task_text_override=task_text_override,
            weekend_tracker=weekend_tracker,
            pre_course_deadlines=pre_course_deadlines,
            noisy_earliest=noisy_earliest,
            noisy_latest=noisy_latest,
            basic_fit_commute_min=basic_fit_commute_min,
        )
        if allowed:
            return sid, cand_start, cand_end

    return None


def advance_proposed_event(
    *,
    title: str,
    original_task: str,
    duration_minutes: int,
    current_start: datetime,
    current_end: datetime,
    existing_events: Sequence[CalendarEvent],
    other_proposals: Sequence[ValidatedProposedEvent],
    config: AppConfig,
    category: str = "personnel",
    task_constraints: TaskInput | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
) -> tuple[ValidatedProposedEvent | None, list[ValidatedProposedEvent], str]:
    """Avance un créneau proposé vers le créneau libre compatible le plus tôt possible avant sa date actuelle.

    Stratégie progressive :
    1. Cherche un créneau libre plus tôt respectant le rythme configuré (`work_intensity`).
    2. Sinon, assouplit ponctuellement le plafond week-end (`productive`) pour permettre d'avancer avant lundi.
    3. Sinon, tente un échange propre avec une tâche non urgente placée plus tôt (ex. ménage, CV, rangement).
    """
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )
    c_start = current_start.astimezone(tz) if current_start.tzinfo else current_start.replace(tzinfo=tz)
    c_end = current_end.astimezone(tz) if current_end.tzinfo else current_end.replace(tzinfo=tz)

    search_start = round_up_15_minutes(current_now, tz)
    if search_start >= c_start:
        return (
            None,
            list(other_proposals),
            f"« {title} » est déjà sur le créneau le plus tôt disponible.",
        )

    days = max(14, config.scheduling.horizon_days)
    window_start = search_start
    window_end = max(search_start + timedelta(days=days), c_end + timedelta(days=7))

    active_existing = filter_dismissed_ics_events(existing_events, config.dismissed_ics_events, tz=tz)
    dynamic_events = build_dynamic_rule_events(
        events=active_existing,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    effective_events = list(active_existing) + dynamic_events
    constraint_blocks = build_constraint_blocks(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
        transvilles_service=transvilles_service,
    )
    routine_events = build_routine_events(
        events=effective_events,
        constraint_blocks=constraint_blocks,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    all_fixed = effective_events + routine_events

    safe_dur = max(MIN_PROPOSED_DURATION_MINUTES, min(MAX_PROPOSED_DURATION_MINUTES, int(duration_minutes)))
    dur_delta = timedelta(minutes=safe_dur)

    free_slots = compute_free_gaps(
        events=active_existing,
        config=config,
        window_start=search_start,
        window_end=window_end,
        proposals=(),
        dynamic_events=dynamic_events,
        constraint_blocks=constraint_blocks,
        routine_events=routine_events,
        transvilles_service=transvilles_service,
        round_start=False,
    )
    base_remaining: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots
    ]
    original_slot_starts = {slot.slot_id: slot.start.astimezone(tz) for slot in free_slots}

    course_day_windows = _build_course_day_windows(all_fixed, tz)
    pre_course_deadlines = _build_pre_course_deadlines(all_fixed, constraint_blocks, tz)
    raw_busy: list[tuple[datetime, datetime]] = []
    for ev in all_fixed:
        if ev.is_holiday or ev.is_all_day:
            continue
        raw_busy.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    for blk in constraint_blocks:
        raw_busy.append((blk.start.astimezone(tz), blk.end.astimezone(tz)))
    busy_intervals = sorted(raw_busy, key=lambda pair: (pair[0], pair[1]))

    # Créneaux libres en retirant également les autres propositions (même source de vérité)
    free_slots_with_others = compute_free_gaps(
        events=active_existing,
        config=config,
        window_start=search_start,
        window_end=window_end,
        proposals=other_proposals,
        dynamic_events=dynamic_events,
        constraint_blocks=constraint_blocks,
        routine_events=routine_events,
        transvilles_service=transvilles_service,
        round_start=False,
    )
    remaining_with_others: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots_with_others
    ]

    # 1 & 2. Recherche directe : d'abord avec le rythme configuré, puis avec assouplissement ponctuel week-end
    intensities_to_try = [config.work_intensity]
    if config.work_intensity != "productive":
        intensities_to_try.append("productive")

    noisy_earliest = parse_hhmm(config.constraints.noisy_task_start)
    noisy_latest = parse_hhmm(config.constraints.noisy_task_end)
    basic_fit_commute_min = BASIC_FIT_COMMUTE_MINUTES if config.profile_id == "matteo" else 0
    for idx_tier, intensity_mode in enumerate(intensities_to_try):
        tracker = _WeekendBudgetTracker(intensity_mode)
        for prop in other_proposals:
            tracker.record(prop.start.astimezone(tz), prop.end.astimezone(tz))

        found = _find_earliest_slot_before(
            remaining_with_others,
            earliest_start=search_start,
            before_start=c_start,
            duration=dur_delta,
            break_minutes=config.scheduling.default_break_between_tasks_minutes,
            original_slot_starts=original_slot_starts,
            task=task_constraints,
            task_text_override=original_task or title,
            course_day_windows=course_day_windows,
            busy_intervals=busy_intervals,
            weekend_tracker=tracker,
            pre_course_deadlines=pre_course_deadlines,
            noisy_earliest=noisy_earliest,
            noisy_latest=noisy_latest,
            basic_fit_commute_min=basic_fit_commute_min,
        )
        if found is not None:
            sid, new_s, new_e = found
            new_label = format_french_day_label(new_s).lower()
            relaxed_note = (
                " (plafond week-end ponctuellement assoupli)"
                if idx_tier > 0 and new_s.weekday() in (5, 6)
                else ""
            )
            advanced = ValidatedProposedEvent(
                title=title.strip(),
                description=f"Avancé manuellement au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}).",
                start=new_s,
                end=new_e,
                slot_id=sid,
                original_task=original_task or title,
                rationale=sanitize_natural_text(
                    f"Avancé sur le créneau libre le plus tôt compatible : {new_label} "
                    f"({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}){relaxed_note}."
                ),
                category=category or _infer_task_category(title),
                selected=True,
                warning=None,
            )
            return (
                advanced,
                list(other_proposals),
                f"« {title} » avancé au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}){relaxed_note}.",
            )

    # 3. Échange intelligent avec une tâche non urgente (ex. ménage, CV, rangement) placée plus tôt
    non_urgent_earlier = sorted(
        [
            p
            for p in other_proposals
            if p.start.astimezone(tz) < c_start
            and not is_coursework_priority_task(p.original_task or p.title)
            and not is_party_or_social_task(p.original_task or p.title)
        ],
        key=lambda p: (p.start.astimezone(tz), p.end.astimezone(tz)),
    )

    for victim in non_urgent_earlier:
        others_without_victim = [p for p in other_proposals if p.id != victim.id]
        rem_without_victim = list(base_remaining)
        for prop in others_without_victim:
            rem_without_victim = _carve_from_remaining(
                rem_without_victim,
                prop.start.astimezone(tz),
                prop.end.astimezone(tz),
            )
        relaxed_tracker = _WeekendBudgetTracker("productive")
        for prop in others_without_victim:
            relaxed_tracker.record(prop.start.astimezone(tz), prop.end.astimezone(tz))

        found_swap = _find_earliest_slot_before(
            rem_without_victim,
            earliest_start=search_start,
            before_start=c_start,
            duration=dur_delta,
            break_minutes=config.scheduling.default_break_between_tasks_minutes,
            original_slot_starts=original_slot_starts,
            task=task_constraints,
            task_text_override=original_task or title,
            course_day_windows=course_day_windows,
            busy_intervals=busy_intervals,
            weekend_tracker=relaxed_tracker,
            pre_course_deadlines=pre_course_deadlines,
            noisy_earliest=noisy_earliest,
            noisy_latest=noisy_latest,
            basic_fit_commute_min=basic_fit_commute_min,
        )
        if found_swap is None:
            continue

        sid, new_s, new_e = found_swap
        rem_after_target = _carve_from_remaining(rem_without_victim, new_s, new_e)
        relaxed_tracker.record(new_s, new_e)

        # Replacer la tâche non urgente déplacée à partir de l'ancien créneau (ou juste après)
        victim_dur = victim.end - victim.start
        victim_reloc = _find_nearest_relocation(
            rem_after_target,
            c_start,
            victim_dur,
            break_minutes=config.scheduling.default_break_between_tasks_minutes,
            original_slot_starts=original_slot_starts,
            max_relocation_hours=24 * 14,
            task_text_override=victim.original_task or victim.title,
            course_day_windows=course_day_windows,
            busy_intervals=busy_intervals,
            weekend_tracker=_WeekendBudgetTracker(config.work_intensity),
            min_start=max(new_e, search_start),
            noisy_earliest=noisy_earliest,
            noisy_latest=noisy_latest,
            basic_fit_commute_min=basic_fit_commute_min,
        )
        if victim_reloc is None:
            continue

        v_sid, v_new_s, v_new_e = victim_reloc
        new_label = format_french_day_label(new_s).lower()
        v_label = format_french_day_label(v_new_s).lower()

        advanced = ValidatedProposedEvent(
            title=title.strip(),
            description=f"Avancé au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}) par échange avec « {victim.title} ».",
            start=new_s,
            end=new_e,
            slot_id=sid,
            original_task=original_task or title,
            rationale=sanitize_natural_text(
                f"Avancé au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}) "
                f"en décalant « {victim.title} » au {v_label}."
            ),
            category=category or _infer_task_category(title),
            selected=True,
            warning=None,
        )
        moved_victim = victim.model_copy(
            update={
                "start": v_new_s,
                "end": v_new_e,
                "slot_id": v_sid,
                "rationale": sanitize_natural_text(
                    f"Décalé au {v_label} ({v_new_s.strftime('%H:%M')}–{v_new_e.strftime('%H:%M')}) "
                    f"pour avancer « {title} »."
                ),
            }
        )
        updated_others = sorted(
            others_without_victim + [moved_victim],
            key=lambda p: (p.start, p.end, p.title),
        )
        return (
            advanced,
            updated_others,
            f"« {title} » avancé au {new_label} ({new_s.strftime('%H:%M')}–{new_e.strftime('%H:%M')}) — « {victim.title} » déplacé au {v_label}.",
        )

    return (
        None,
        list(other_proposals),
        f"Aucun créneau libre compatible plus tôt n'a été trouvé avant le {format_french_day_label(c_start).lower()} pour « {title} ».",
    )


def schedule_task_immediately(
    *,
    task: TaskInput,
    events: Sequence[CalendarEvent],
    config: AppConfig,
    existing_proposals: Sequence[ValidatedProposedEvent] = (),
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
) -> tuple[ValidatedProposedEvent | None, str]:
    """Place immédiatement `task` sur le tout premier créneau libre disponible (« créneau creux »)."""
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )
    window_start = round_up_15_minutes(current_now, tz)
    window_end = window_start + timedelta(days=config.scheduling.horizon_days)

    free_slots = compute_free_gaps(
        events=events,
        config=config,
        window_start=window_start,
        window_end=window_end,
        proposals=existing_proposals,
        transvilles_service=transvilles_service,
        round_start=False,
    )
    if not free_slots:
        return None, "Aucun créneau libre disponible dans les prochains jours."

    desired_dur = task.duration_minutes or _estimate_auto_duration(task.raw_text, profile_id=config.profile_id)
    desired_dur = max(MIN_PROPOSED_DURATION_MINUTES, min(MAX_PROPOSED_DURATION_MINUTES, desired_dur))
    bf_commute_min = (
        BASIC_FIT_COMMUTE_MINUTES
        if config.profile_id == "matteo" and is_basic_fit_text(task.raw_text, include_gym_synonyms=True)
        else 0
    )
    needed_total_dur = desired_dur + (2 * bf_commute_min)

    # 1. Chercher le premier créneau libre pouvant contenir toute la durée (+ trajets Basic-Fit si applicable)
    chosen_slot: FreeSlot | None = next(
        (s for s in free_slots if s.duration_minutes >= needed_total_dur),
        None,
    )
    eff_dur = desired_dur
    if chosen_slot is None:
        chosen_slot = next((s for s in free_slots if s.duration_minutes >= desired_dur), None) or free_slots[0]
        eff_dur = min(desired_dur, chosen_slot.duration_minutes)
        bf_commute_min = 0

    start_dt = chosen_slot.start.astimezone(tz) + timedelta(minutes=bf_commute_min)
    end_dt = start_dt + timedelta(minutes=eff_dur)
    day_lbl = format_french_day_label(start_dt).lower()
    desc = task.description or f"Placé sur le créneau creux disponible ({eff_dur} min)."

    proposed = ValidatedProposedEvent(
        title=task.raw_text,
        description=desc,
        start=start_dt,
        end=end_dt,
        slot_id=chosen_slot.slot_id,
        original_task=task.raw_text,
        rationale=f"Placé immédiatement sur le prochain créneau creux ({day_lbl}, {start_dt.strftime('%H:%M')}–{end_dt.strftime('%H:%M')}).",
        category=_infer_task_category(task.raw_text),
        selected=True,
        warning=None,
    )
    return proposed, f"« {task.raw_text} » placé {day_lbl} de {start_dt.strftime('%H:%M')} à {end_dt.strftime('%H:%M')}."


def generate_schedule_proposal(
    *,
    tasks: Sequence[TaskInput | str],
    events: Sequence[CalendarEvent],
    config: AppConfig,
    gemini_service: GeminiSchedulerService | None = None,
    transvilles_service: TransvillesT1Service | None = None,
    now: datetime | None = None,
    horizon_days: int | None = None,
    force_local: bool = False,
    cancel_event: threading.Event | None = None,
) -> SchedulingResult:
    """Pipeline complet : soirées prioritaires -> contraintes -> routines -> `FreeSlot` -> Gemini (ou repli local) -> guardrails."""
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )

    days = horizon_days if horizon_days is not None else config.scheduling.horizon_days
    window_start = round_up_15_minutes(current_now, tz)
    window_end = window_start + timedelta(days=days)

    normalized_tasks: list[TaskInput] = [
        t if isinstance(t, TaskInput) else TaskInput(raw_text=str(t))
        for t in tasks
        if (t.raw_text.strip() if isinstance(t, TaskInput) else str(t).strip())
    ]

    # 1. Parseur déterministe français AVANT Gemini :
    #    - Soirées prioritaires -> bloquées en 1er + matinée suivante protégée
    #    - Événements à heure fixe (jour + heure ou plage horaire) -> créés directement sans jamais passer au solveur
    #    - Deadlines ("avant jeudi", "d'ici vendredi", "pour lundi") -> échéance stricte attachée à la tâche
    party_tasks: list[TaskInput] = []
    fixed_event_proposals: list[ValidatedProposedEvent] = []
    fixed_blocking_events: list[CalendarEvent] = []
    regular_tasks: list[TaskInput] = []

    for task_obj in normalized_tasks:
        parsed_fr = parse_french_datetime(task_obj.raw_text, now=current_now, profile_id=config.profile_id)
        if is_party_or_social_task(task_obj.raw_text):
            party_tasks.append(task_obj)
        elif parsed_fr.is_fixed_event and parsed_fr.start is not None and parsed_fr.end is not None:
            fixed_blocking_events.append(
                CalendarEvent(
                    title=parsed_fr.title,
                    start=parsed_fr.start,
                    end=parsed_fr.end,
                    source=EventSource.GOOGLE_PERSONAL,
                    is_smartplanner_created=True,
                )
            )
            day_lbl = format_french_day_label(parsed_fr.start).lower()
            fixed_event_proposals.append(
                ValidatedProposedEvent(
                    title=parsed_fr.title,
                    description=f"Événement à heure fixe détecté automatiquement ({parsed_fr.duration_minutes or 60} min).",
                    start=parsed_fr.start,
                    end=parsed_fr.end,
                    slot_id="FIXED_EVENT",
                    original_task=task_obj.raw_text,
                    rationale=f"Événement fixe placé directement {day_lbl} de {parsed_fr.start.strftime('%H:%M')} à {parsed_fr.end.strftime('%H:%M')}.",
                    category="personnel",
                    selected=True,
                    warning=None,
                )
            )
        else:
            if parsed_fr.deadline_date_iso and not task_obj.due_date:
                task_obj = task_obj.model_copy(update={"due_date": parsed_fr.deadline_date_iso})
            regular_tasks.append(task_obj)

    priority_party_events: list[CalendarEvent] = []
    priority_party_proposals: list[ValidatedProposedEvent] = []
    for pt in party_tasks:
        p_start, p_end, _flag = _infer_impromptu_event_window(
            pt.raw_text,
            now=current_now,
            tz=tz,
            is_party=True,
        )
        priority_party_events.append(
            CalendarEvent(
                title=pt.raw_text.strip(),
                start=p_start,
                end=p_end,
                source=EventSource.GOOGLE_PERSONAL,
                is_smartplanner_created=True,
            )
        )
        day_lbl = format_french_day_label(p_start).lower()
        priority_party_proposals.append(
            ValidatedProposedEvent(
                title=pt.raw_text.strip(),
                description="Soirée / sortie bloquée en priorité absolue (matinée suivante préservée automatiquement).",
                start=p_start,
                end=p_end,
                slot_id="PRIORITY",
                original_task=pt.raw_text,
                rationale=f"Soirée placée en priorité {day_lbl} ({p_start.strftime('%H:%M')}–{p_end.strftime('%H:%M')}) ; matinée suivante protégée.",
                category="personnel",
                selected=True,
                warning=None,
            )
        )

    active_events = filter_dismissed_ics_events(events, config.dismissed_ics_events, tz=tz)
    dynamic_events = build_dynamic_rule_events(
        events=active_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    effective_events = list(active_events) + dynamic_events + priority_party_events + fixed_blocking_events

    constraint_blocks = build_constraint_blocks(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
        transvilles_service=transvilles_service,
    )
    routine_events = build_routine_events(
        events=effective_events,
        constraint_blocks=constraint_blocks,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    events_with_routines = effective_events + routine_events

    party_notes = extract_party_context_notes(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    free_slots = compute_free_gaps(
        events=list(active_events) + priority_party_events + fixed_blocking_events,
        config=config,
        window_start=window_start,
        window_end=window_end,
        proposals=(),
        dynamic_events=dynamic_events,
        constraint_blocks=constraint_blocks,
        routine_events=routine_events,
        transvilles_service=transvilles_service,
        round_start=False,  # déjà arrondi
    )

    pre_fixed_proposals = list(priority_party_proposals) + list(fixed_event_proposals)
    fallback_used = False
    fallback_reason = ""

    noisy_earliest_t = parse_hhmm(config.constraints.noisy_task_start)
    noisy_latest_t = parse_hhmm(config.constraints.noisy_task_end)
    if not regular_tasks and pre_fixed_proposals:
        validated = sorted(pre_fixed_proposals, key=lambda e: (e.start, e.end, e.title))
        unscheduled: list[UnscheduledTask] = []
        guardrail_notes: list[str] = []
        assistant_summary = (
            f"{len(validated)} événement(s) fixe(s) prêt(s) à valider à l'horaire exact."
        )
    elif force_local or gemini_service is None or (cancel_event is not None and cancel_event.is_set()):
        reason_tag = "annule" if (cancel_event is not None and cancel_event.is_set()) else "mode_instantane"
        if not force_local and gemini_service is None:
            fallback_used = True
            fallback_reason = "Clé API manquante ou invalide"
        validated, unscheduled, guardrail_notes, assistant_summary = _fallback_deterministic_schedule(
            tasks=regular_tasks,
            free_slots=free_slots,
            tz=tz,
            break_minutes=config.scheduling.default_break_between_tasks_minutes,
            existing_events=events_with_routines,
            constraint_blocks=constraint_blocks,
            error_reason=reason_tag,
            work_intensity=config.work_intensity,
            noisy_earliest=noisy_earliest_t,
            noisy_latest=noisy_latest_t,
            profile_id=config.profile_id,
        )
        if pre_fixed_proposals:
            validated = sorted(
                pre_fixed_proposals + list(validated),
                key=lambda e: (e.start, e.end, e.title),
            )
    else:
        try:
            ai_context_notes = list(party_notes)
            if config.profile_id == "matteo":
                ai_context_notes.append(
                    "Profil Mattéo — Activité salle de sport / Basic-Fit (Avenue Villars) : "
                    "les libellés « Basic-Fit », « aller à la salle de sport », « salle de sport », "
                    "« aller à la salle », « muscu », « musculation » ou « séance sport » "
                    "(sans durée explicite) correspondent à une séance de 70 min + 27 min de trajet aller "
                    "+ 27 min de trajet retour = 124 min totales requises. "
                    "Ne propose JAMAIS un créneau libre de moins de 124 min pour ces tâches et laisse "
                    "27 min libres avant le début et 27 min libres après la fin de la séance."
                )
            raw_proposal = gemini_service.propose_schedule(
                now=current_now,
                tasks=regular_tasks,
                free_slots=free_slots,
                existing_events=events_with_routines,
                break_minutes=config.scheduling.default_break_between_tasks_minutes,
                extra_context_notes=ai_context_notes,
                work_intensity=config.work_intensity,
                cancel_event=cancel_event,
            )
            validated, unscheduled, guardrail_notes = validate_and_repair_proposal(
                proposal=raw_proposal,
                free_slots=free_slots,
                tz=tz,
                break_minutes=config.scheduling.default_break_between_tasks_minutes,
                tasks=regular_tasks,
                existing_events=events_with_routines,
                constraint_blocks=constraint_blocks,
                work_intensity=config.work_intensity,
                noisy_earliest=noisy_earliest_t,
                noisy_latest=noisy_latest_t,
                basic_fit_commute_min=BASIC_FIT_COMMUTE_MINUTES if config.profile_id == "matteo" else 0,
            )
            assistant_summary = sanitize_natural_text(raw_proposal.assistant_summary)
        except GeminiServiceError as exc:
            logger.warning(
                "Gemini indisponible pendant la planification (%s) — bascule automatique sur le moteur local déterministe.",
                exc,
            )
            fallback_used = True
            fallback_reason = classify_gemini_fallback_reason(exc)
            validated, unscheduled, guardrail_notes, assistant_summary = _fallback_deterministic_schedule(
                tasks=regular_tasks,
                free_slots=free_slots,
                tz=tz,
                break_minutes=config.scheduling.default_break_between_tasks_minutes,
                existing_events=events_with_routines,
                constraint_blocks=constraint_blocks,
                error_reason=str(exc),
                work_intensity=config.work_intensity,
                noisy_earliest=noisy_earliest_t,
                noisy_latest=noisy_latest_t,
                profile_id=config.profile_id,
            )

        if pre_fixed_proposals:
            validated = sorted(
                pre_fixed_proposals + list(validated),
                key=lambda e: (e.start, e.end, e.title),
            )

    return SchedulingResult(
        window_start=window_start,
        window_end=window_end,
        events=list(active_events),
        dynamic_events=dynamic_events,
        routine_events=routine_events,
        constraint_blocks=constraint_blocks,
        free_slots=free_slots,
        proposed_events=validated,
        unscheduled_tasks=unscheduled,
        assistant_summary=assistant_summary,
        party_context_notes=party_notes,
        guardrail_notes=guardrail_notes,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
    )


class SmartScheduler:
    """Façade haut niveau reliant ICSService, GoogleCalendarService et GeminiSchedulerService."""

    def __init__(
        self,
        config: AppConfig,
        *,
        ics_service: ICSService | None = None,
        google_service: GoogleCalendarService | None = None,
        gemini_service: GeminiSchedulerService | None = None,
        transvilles_service: TransvillesT1Service | None = None,
    ) -> None:
        self._config = config
        self._ics_service = ics_service or ICSService(
            timezone=config.timezone,
            known_campuses=config.known_campuses,
        )
        self._google_service = google_service or GoogleCalendarService(
            timezone=config.timezone,
            known_campuses=config.known_campuses,
        )
        self._gemini_service = gemini_service
        self._transvilles_service = transvilles_service or TransvillesT1Service(
            timezone=config.timezone,
        )

    @property
    def config(self) -> AppConfig:
        return self._config

    def collect_week_events(
        self,
        *,
        now: datetime | None = None,
        horizon_days: int | None = None,
        week_offset: int = 0,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        include_dismissed: bool = False,
    ) -> tuple[list[CalendarEvent], list[str]]:
        """Collecte et fusionne Google Calendar + EDT `.ics` sur la semaine cible (avec lookback 12h)."""
        tz = self._config.get_zoneinfo()
        current_now = (
            now.astimezone(tz)
            if (now is not None and now.tzinfo is not None)
            else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
        )
        days = horizon_days if horizon_days is not None else self._config.scheduling.horizon_days

        week_start, week_end = get_calendar_week_bounds(current_now, week_offset=week_offset, tz=tz)

        if window_start is not None:
            fetch_start = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
        else:
            # Lookback 12h avant le Lundi 00h00 (ou avant maintenant) pour détecter une soirée de la veille
            anchor_start = min(week_start, current_now) if week_offset == 0 else week_start
            fetch_start = anchor_start - timedelta(hours=12)

        if window_end is not None:
            fetch_end = window_end.astimezone(tz) if window_end.tzinfo else window_end.replace(tzinfo=tz)
        else:
            # Sur la semaine courante, couvre au moins J+horizon_days pour la planification IA
            fetch_end = max(week_end, current_now + timedelta(days=days)) if week_offset == 0 else week_end

        warnings: list[str] = []
        ics_events: list[CalendarEvent] = []
        google_events: list[CalendarEvent] = []

        mode = self._config.timetable_mode
        should_read_ics = mode in (TimetableMode.ICS, TimetableMode.BOTH) or (
            mode == TimetableMode.AUTO
            and (bool(self._config.ics_url) or self._ics_service.cache_path.is_file())
        )
        should_read_google_timetable = mode in (TimetableMode.GOOGLE_SUBCALENDAR, TimetableMode.BOTH) or (
            mode == TimetableMode.AUTO and bool(self._config.google_timetable_calendar_ids)
        )

        if should_read_ics:
            try:
                ics_res = self._ics_service.fetch_events(
                    fetch_start,
                    fetch_end,
                    ics_url=self._config.ics_url,
                    allow_cache_fallback=True,
                )
                ics_events = ics_res.events
                warnings.extend(ics_res.warnings)
            except Exception as exc:
                logger.warning("Lecture .ics impossible : %s", exc)
                warnings.append(f"Emploi du temps .ics indisponible : {exc}")

        if self._google_service.is_authenticated():
            try:
                google_events = self._google_service.fetch_events(
                    fetch_start,
                    fetch_end,
                    personal_calendar_ids=self._config.google_personal_calendar_ids,
                    timetable_calendar_ids=(
                        self._config.google_timetable_calendar_ids if should_read_google_timetable else ()
                    ),
                )
            except Exception as exc:
                logger.warning("Lecture Google Calendar impossible : %s", exc)
                warnings.append(f"Synchronisation Google Calendar incomplète : {exc}")

        merged = merge_events(ics_events, google_events, tz=tz)
        if not include_dismissed:
            merged = filter_dismissed_ics_events(merged, self._config.dismissed_ics_events, tz=tz)
        return merged, warnings

    def plan_tasks(
        self,
        tasks: Sequence[TaskInput | str],
        *,
        events: Sequence[CalendarEvent] | None = None,
        now: datetime | None = None,
        horizon_days: int | None = None,
    ) -> SchedulingResult:
        """Exécute la planification complète (collecte si nécessaire -> Gemini -> guardrails)."""
        if events is None:
            merged_events, _ = self.collect_week_events(now=now, horizon_days=horizon_days)
        else:
            merged_events = list(events)

        if self._gemini_service is not None:
            gemini = self._gemini_service
        else:
            from src.services.ollama_service import OllamaClient

            ollama_cfg = self._config.ollama
            ollama_client = OllamaClient(
                base_url=ollama_cfg.base_url,
                model=ollama_cfg.model,
                timeout_seconds=ollama_cfg.timeout_seconds,
            )
            gemini = GeminiSchedulerService(
                api_key=self._config.gemini_api_key,
                model=self._config.gemini_model,
                ai_provider=self._config.ai_provider,
                ollama_client=ollama_client,
            )
        return generate_schedule_proposal(
            tasks=tasks,
            events=merged_events,
            config=self._config,
            gemini_service=gemini,
            transvilles_service=self._transvilles_service,
            now=now,
            horizon_days=horizon_days,
        )

    def match_appointment_request(
        self,
        request: object,
        candidate_slots: Sequence[object],
        *,
        now: datetime | None = None,
    ) -> list[object]:
        """Croise les créneaux externes d'une `AppointmentRequest` avec l'EDT complet sur `target_window_days`."""
        from src.services.appointment_service import AppointmentService

        events, _warnings = self.collect_week_events(
            now=now,
            horizon_days=int(getattr(request, "target_window_days", 14)) + 1,
        )
        svc = AppointmentService(timezone=self._config.timezone)
        return svc.match_best_slots(  # type: ignore[arg-type, return-value]
            request,  # type: ignore[arg-type]
            candidate_slots,  # type: ignore[arg-type]
            events=events,
            config=self._config,
            transvilles_service=self._transvilles_service,
            now=now,
        )
