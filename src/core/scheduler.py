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
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from difflib import SequenceMatcher
from typing import Sequence
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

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
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService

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
MIN_PROPOSED_DURATION_MINUTES = 15
MAX_AUTO_RELOCATION_HOURS = 24


class SchedulingResult(BaseModel):
    """Résultat complet d'une session de planification prêt pour la prévisualisation UI."""

    window_start: datetime
    window_end: datetime
    events: list[CalendarEvent] = Field(default_factory=list)
    dynamic_events: list[CalendarEvent] = Field(default_factory=list)
    constraint_blocks: list[CalendarEvent] = Field(default_factory=list)
    free_slots: list[FreeSlot] = Field(default_factory=list)
    proposed_events: list[ValidatedProposedEvent] = Field(default_factory=list)
    unscheduled_tasks: list[UnscheduledTask] = Field(default_factory=list)
    assistant_summary: str = ""
    party_context_notes: list[str] = Field(default_factory=list)
    guardrail_notes: list[str] = Field(default_factory=list)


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


def _event_richness_score(ev: CalendarEvent) -> tuple[int, int, int, int, int]:
    """Score permettant de conserver la version la plus riche en cas de doublon."""
    return (
        1 if ev.campus else 0,
        1 if ev.course_type else 0,
        1 if ev.location else 0,
        1 if ev.description else 0,
        1 if ev.source == EventSource.ICS_TIMETABLE else 0,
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

    # Horaires quasi identiques (<= 60 secondes d'écart)
    if abs((existing.start - candidate.start).total_seconds()) > 60:
        return False
    if abs((existing.end - candidate.end).total_seconds()) > 60:
        return False

    # Déduplication des vacances / pauses pédagogiques identiques
    if existing.is_holiday and candidate.is_holiday:
        return _titles_are_similar(existing.title, candidate.title)

    # Déduplication des cours apparaissant à la fois dans .ics et sous-calendrier Google EDT
    if existing.is_course and candidate.is_course:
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
# 2. Contraintes fixes : Sommeil, Trajets campus, Repas adaptatifs, Lendemain de soirée
# ---------------------------------------------------------------------------


def _match_campus_minutes(
    course: CalendarEvent,
    minutes_by_campus: dict[str, int],
) -> int | None:
    """Recherche une durée configurée correspondant au campus ou au lieu du cours."""
    if not minutes_by_campus:
        return None

    campus_map = {
        _normalize_text(name): minutes
        for name, minutes in minutes_by_campus.items()
    }

    if course.campus:
        norm_campus = _normalize_text(course.campus)
        if norm_campus in campus_map:
            return campus_map[norm_campus]

    search_targets = [
        _normalize_text(text)
        for text in (course.campus, course.location)
        if text
    ]
    best_match_len = 0
    best_minutes: int | None = None
    for key, minutes in campus_map.items():
        for target in search_targets:
            if key in target or (len(target) >= 4 and target in key):
                if len(key) > best_match_len:
                    best_match_len = len(key)
                    best_minutes = minutes
    return best_minutes


def _is_offpeak_tram_time(dt: datetime) -> bool:
    """Indique si l'horaire correspond aux heures creuses de la ligne T1 (soir, tôt le matin, dimanche)."""
    if dt.weekday() == 6:
        return True
    t = dt.time()
    return t < time(7, 0) or t >= time(20, 0)


def resolve_commute_details(
    course: CalendarEvent,
    constraints: ConstraintsConfig,
    *,
    transport: TransportConfig | None = None,
    reference_dt: datetime | None = None,
) -> tuple[int, str]:
    """Résout `(durée_minutes, détail_lisible)` pour un trajet domicile <-> campus.

    Priorité :
    1. Surcharge manuelle par campus dans `constraints.campus_commute_minutes`.
    2. Calcul multimodal Ligne T1 Transvilles (marche + attente + rame) si activé
       et si le campus/lieu correspond à `transport.tram_travel_by_campus`.
    3. Repli sur `constraints.commute_minutes`.
    """
    override = _match_campus_minutes(course, constraints.campus_commute_minutes)
    if override is not None:
        return override, f"{override} min"

    if transport is not None and transport.enabled:
        tram_ride = _match_campus_minutes(course, transport.tram_travel_by_campus)
        if tram_ride is not None:
            ref = reference_dt or course.start
            wait_min = (
                transport.offpeak_wait_minutes
                if _is_offpeak_tram_time(ref)
                else math.ceil(transport.tram_headway_minutes / 2)
            )
            walk_min = transport.walk_to_tram_minutes
            total = walk_min + wait_min + tram_ride
            line_label = transport.tram_line or "T1"
            detail = f"{total} min ({walk_min}m marche + {wait_min}m attente {line_label} + {tram_ride}m rame)"
            return total, detail

    return constraints.commute_minutes, f"{constraints.commute_minutes} min"


def resolve_commute_minutes(
    course: CalendarEvent,
    constraints: ConstraintsConfig,
    *,
    transport: TransportConfig | None = None,
    reference_dt: datetime | None = None,
) -> int:
    """Résout la durée de trajet (minutes) selon les surcharges campus, la ligne T1 ou le défaut."""
    minutes, _ = resolve_commute_details(
        course,
        constraints,
        transport=transport,
        reference_dt=reference_dt,
    )
    return minutes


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


def _build_commute_blocks(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    constraints: ConstraintsConfig,
    tz: ZoneInfo,
    *,
    grace_minutes: int = 0,
    transport: TransportConfig | None = None,
) -> list[CalendarEvent]:
    """Ajoute Trajet aller avant le 1er cours (avec tolérance d'arrivée) et Trajet retour après le dernier cours."""
    courses_by_day: dict[date, list[CalendarEvent]] = {}
    for ev in events:
        if not ev.is_course or ev.is_all_day or ev.is_holiday:
            continue
        day = ev.start.astimezone(tz).date()
        courses_by_day.setdefault(day, []).append(ev)

    grace_delta = timedelta(minutes=max(0, grace_minutes))
    origin_label = (
        transport.nearest_tram_stop
        if (transport is not None and transport.enabled and transport.nearest_tram_stop)
        else "Domicile"
    )

    blocks: list[CalendarEvent] = []
    for day, day_courses in sorted(courses_by_day.items()):
        first_course = min(day_courses, key=lambda c: (c.start, c.end))
        last_course = max(day_courses, key=lambda c: (c.end, c.start))

        first_start = first_course.start.astimezone(tz)
        first_end = first_course.end.astimezone(tz)
        aller_min, aller_detail = resolve_commute_details(
            first_course,
            constraints,
            transport=transport,
            reference_dt=first_start,
        )
        if aller_min > 0:
            aller_end = min(first_start + grace_delta, first_end)
            aller_start = aller_end - timedelta(minutes=aller_min)
            clipped = _clip_interval(aller_start, aller_end, window_start, window_end)
            if clipped is not None:
                dest = first_course.campus or first_course.location or "campus"
                grace_note = f" · marge +{grace_minutes} min" if grace_minutes > 0 else ""
                blocks.append(
                    CalendarEvent(
                        id=f"constraint-commute-aller-{day.isoformat()}",
                        title="Trajet aller",
                        start=clipped[0],
                        end=clipped[1],
                        source=EventSource.CONSTRAINT,
                        constraint_kind=ConstraintKind.COMMUTE,
                        campus=first_course.campus,
                        location=first_course.location,
                        description=f"{origin_label} → {dest} ({aller_detail}{grace_note})",
                    )
                )

        last_end = last_course.end.astimezone(tz)
        retour_min, retour_detail = resolve_commute_details(
            last_course,
            constraints,
            transport=transport,
            reference_dt=last_end,
        )
        if retour_min > 0:
            retour_start = last_end
            retour_end = last_end + timedelta(minutes=retour_min)
            clipped = _clip_interval(retour_start, retour_end, window_start, window_end)
            if clipped is not None:
                origin = last_course.campus or last_course.location or "campus"
                blocks.append(
                    CalendarEvent(
                        id=f"constraint-commute-retour-{day.isoformat()}",
                        title="Trajet retour",
                        start=clipped[0],
                        end=clipped[1],
                        source=EventSource.CONSTRAINT,
                        constraint_kind=ConstraintKind.COMMUTE,
                        campus=last_course.campus,
                        location=last_course.location,
                        description=f"{origin} → {origin_label} ({retour_detail})",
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
    if not config.dynamic_rules:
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

        for rule in config.dynamic_rules:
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


def build_constraint_blocks(
    events: Sequence[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    config: AppConfig,
) -> list[CalendarEvent]:
    """Génère tous les blocs de contraintes automatiques sur `[window_start, window_end]`.

    Ordre de génération :
    1. Sommeil nocturne
    2. Trajets aller/retour (1er et dernier cours en présentiel, ligne T1 + marge début cours)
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
    )
    party_blocks, _ = _build_party_blocks_and_notes(events, w_start, w_end, constraints, tz)

    # Intervalles déjà occupés utilisés pour adapter intelligemment les pauses repas
    busy_for_meals: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.is_holiday or ev.is_all_day:
            continue
        busy_for_meals.append((ev.start.astimezone(tz), ev.end.astimezone(tz)))
    if config.dynamic_rules and not any(ev.source == EventSource.DYNAMIC_RULE for ev in events):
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


def _find_nearest_relocation(
    remaining: Sequence[tuple[str, datetime, datetime]],
    desired_start: datetime,
    duration: timedelta,
    *,
    break_minutes: int,
    original_slot_starts: dict[str, datetime],
    max_relocation_hours: int = MAX_AUTO_RELOCATION_HOURS,
) -> tuple[str, datetime, datetime] | None:
    """Trouve le créneau libre valide le plus proche pouvant accueillir `duration`."""
    break_delta = timedelta(minutes=max(0, break_minutes))
    max_drift_seconds = max_relocation_hours * 3600

    best_key: tuple[int, float, int] | None = None
    best_fit: tuple[str, datetime, datetime] | None = None

    for sid, sub_s, sub_e in remaining:
        if (sub_e - sub_s) < duration:
            continue

        # Si ce sous-intervalle démarre juste après un créneau déjà alloué (donc > début du FreeSlot),
        # on applique la pause inter-tâches si l'espace le permet.
        effective_sub_s = sub_s
        orig_start = original_slot_starts.get(sid)
        if orig_start is not None and sub_s > orig_start:
            if (sub_e - (sub_s + break_delta)) >= duration:
                effective_sub_s = sub_s + break_delta

        latest_start = sub_e - duration
        if latest_start < effective_sub_s:
            effective_sub_s = sub_s
            latest_start = sub_e - duration

        cand_start = min(max(desired_start, effective_sub_s), latest_start)
        cand_end = cand_start + duration

        distance_sec = abs((cand_start - desired_start).total_seconds())
        same_day = cand_start.date() == desired_start.date()
        if not same_day and distance_sec > max_drift_seconds:
            continue

        # Préférer même jour, puis plus petite distance, puis plutôt plus tôt (pour respecter les deadlines)
        is_later = 1 if cand_start > desired_start else 0
        rank_key = (0 if same_day else 1, distance_sec, is_later)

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
) -> tuple[list[ValidatedProposedEvent], list[UnscheduledTask], list[str]]:
    """Vérifie et corrige de manière déterministe chaque proposition renvoyée par Gemini.

    Garantit mathématiquement :
    - chaque `ValidatedProposedEvent` tient intégralement dans un `FreeSlot` valide,
    - aucun chevauchement entre deux événements proposés,
    - durée cohérente (`15 min` à `8h`).
    """
    remaining: list[tuple[str, datetime, datetime]] = [
        (slot.slot_id, slot.start.astimezone(tz), slot.end.astimezone(tz))
        for slot in free_slots
    ]
    original_slot_starts = {slot.slot_id: slot.start.astimezone(tz) for slot in free_slots}

    validated: list[ValidatedProposedEvent] = []
    unscheduled: list[UnscheduledTask] = list(proposal.unscheduled_tasks)
    guardrail_notes: list[str] = []

    for raw_ev in proposal.proposed_events:
        start_dt = _parse_iso_to_tz(raw_ev.start_iso, tz)
        end_dt = _parse_iso_to_tz(raw_ev.end_iso, tz)

        if start_dt is None or end_dt is None or end_dt <= start_dt:
            reason = "L'horaire proposé par l'assistant était invalide."
            unscheduled.append(UnscheduledTask(task=raw_ev.original_task or raw_ev.title, reason=reason))
            guardrail_notes.append(f"« {raw_ev.title} » écarté : horaire invalide ({raw_ev.start_iso} -> {raw_ev.end_iso}).")
            continue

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

        matched_sid = _find_exact_fit(remaining, start_dt, end_dt, raw_ev.slot_id)
        if matched_sid is not None:
            remaining = _carve_from_remaining(remaining, start_dt, end_dt)
            validated.append(
                ValidatedProposedEvent(
                    title=raw_ev.title,
                    description=raw_ev.description,
                    start=start_dt,
                    end=end_dt,
                    slot_id=matched_sid,
                    original_task=raw_ev.original_task,
                    rationale=raw_ev.rationale,
                    category=raw_ev.category,
                    selected=True,
                    warning=None,
                )
            )
            continue

        # Tentative de recalage automatique dans le créneau libre valide le plus proche
        relocated = _find_nearest_relocation(
            remaining,
            start_dt,
            duration,
            break_minutes=break_minutes,
            original_slot_starts=original_slot_starts,
            max_relocation_hours=max_relocation_hours,
        )
        if relocated is not None:
            new_sid, new_start, new_end = relocated
            remaining = _carve_from_remaining(remaining, new_start, new_end)
            warning_msg = (
                f"Créneau recalé automatiquement ({start_dt.strftime('%H:%M')}–{end_dt.strftime('%H:%M')} "
                f"→ {new_start.strftime('%d/%m %H:%M')}–{new_end.strftime('%H:%M')}) pour éviter tout conflit."
            )
            guardrail_notes.append(f"« {raw_ev.title} » : {warning_msg}")
            validated.append(
                ValidatedProposedEvent(
                    title=raw_ev.title,
                    description=raw_ev.description,
                    start=new_start,
                    end=new_end,
                    slot_id=new_sid,
                    original_task=raw_ev.original_task,
                    rationale=raw_ev.rationale,
                    category=raw_ev.category,
                    selected=True,
                    warning=warning_msg,
                )
            )
        else:
            reason = (
                f"Le créneau initialement envisagé ({start_dt.strftime('%d/%m %H:%M')}–{end_dt.strftime('%H:%M')}) "
                f"entrait en conflit avec ton emploi du temps et aucun autre créneau libre de {duration_min} min "
                "n'était disponible à proximité."
            )
            unscheduled.append(UnscheduledTask(task=raw_ev.original_task or raw_ev.title, reason=reason))
            guardrail_notes.append(f"« {raw_ev.title} » basculé en non planifié : aucun créneau libre compatible.")

    validated.sort(key=lambda ev: (ev.start, ev.end, ev.title))
    return validated, unscheduled, guardrail_notes


# ---------------------------------------------------------------------------
# 5. Orchestration complète (`generate_schedule_proposal` & `SmartScheduler`)
# ---------------------------------------------------------------------------


def generate_schedule_proposal(
    *,
    tasks: Sequence[TaskInput | str],
    events: Sequence[CalendarEvent],
    config: AppConfig,
    gemini_service: GeminiSchedulerService,
    now: datetime | None = None,
    horizon_days: int | None = None,
) -> SchedulingResult:
    """Pipeline complet : contraintes -> `FreeSlot` -> Gemini -> guardrails anti-chevauchement."""
    tz = config.get_zoneinfo()
    current_now = (
        now.astimezone(tz)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    )

    days = horizon_days if horizon_days is not None else config.scheduling.horizon_days
    window_start = round_up_15_minutes(current_now, tz)
    window_end = window_start + timedelta(days=days)

    dynamic_events = build_dynamic_rule_events(
        events=events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    effective_events = list(events) + dynamic_events

    constraint_blocks = build_constraint_blocks(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    party_notes = extract_party_context_notes(
        events=effective_events,
        window_start=window_start,
        window_end=window_end,
        config=config,
    )
    free_slots = compute_free_slots(
        events=effective_events,
        constraint_blocks=constraint_blocks,
        window_start=window_start,
        window_end=window_end,
        tz=tz,
        min_slot_minutes=config.scheduling.min_free_slot_minutes,
        round_start=False,  # déjà arrondi
    )

    raw_proposal = gemini_service.propose_schedule(
        now=current_now,
        tasks=tasks,
        free_slots=free_slots,
        existing_events=effective_events,
        break_minutes=config.scheduling.default_break_between_tasks_minutes,
        extra_context_notes=party_notes,
    )

    validated, unscheduled, guardrail_notes = validate_and_repair_proposal(
        proposal=raw_proposal,
        free_slots=free_slots,
        tz=tz,
        break_minutes=config.scheduling.default_break_between_tasks_minutes,
    )

    return SchedulingResult(
        window_start=window_start,
        window_end=window_end,
        events=list(events),
        dynamic_events=dynamic_events,
        constraint_blocks=constraint_blocks,
        free_slots=free_slots,
        proposed_events=validated,
        unscheduled_tasks=unscheduled,
        assistant_summary=raw_proposal.assistant_summary,
        party_context_notes=party_notes,
        guardrail_notes=guardrail_notes,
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

    @property
    def config(self) -> AppConfig:
        return self._config

    def collect_week_events(
        self,
        *,
        now: datetime | None = None,
        horizon_days: int | None = None,
    ) -> tuple[list[CalendarEvent], list[str]]:
        """Collecte et fusionne Google Calendar + EDT `.ics` sur la fenêtre (avec lookback 12h pour soirées)."""
        tz = self._config.get_zoneinfo()
        current_now = (
            now.astimezone(tz)
            if (now is not None and now.tzinfo is not None)
            else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
        )
        days = horizon_days if horizon_days is not None else self._config.scheduling.horizon_days

        # Lookback 12h avant maintenant afin de détecter une soirée de la veille
        fetch_start = current_now - timedelta(hours=12)
        fetch_end = current_now + timedelta(days=days)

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

        gemini = self._gemini_service or GeminiSchedulerService(
            api_key=self._config.gemini_api_key,
            model=self._config.gemini_model,
        )
        return generate_schedule_proposal(
            tasks=tasks,
            events=merged_events,
            config=self._config,
            gemini_service=gemini,
            now=now,
            horizon_days=horizon_days,
        )
