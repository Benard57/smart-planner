"""Service d'import et de parsing d'emploi du temps `.ics` (spécialisé UPHF ESUP-VTClient).

Fonctionnalités :
- Chargement depuis une URL distante (ex: `vtmob.uphf.fr/esup-vtclient-up4`) avec cache local.
- Import d'un fichier `.ics` local copié dans `%LOCALAPPDATA%\\SmartPlanner\\cache\\timetable.ics`.
- Expansion des événements récurrents (`recurring-ical-events`) et conversion explicite
  des horaires UTC (`Z`) vers `Europe/Paris` (`zoneinfo`).
- Filtrage des doublons nuls (`dtend <= dtstart`).
- Traitement intelligent des événements `SUMMARY:RES` (pauses pédagogiques / vacances
  vs réservations de cours en présentiel avec extraction de `Commentaire :`).
- Nettoyage de `SUMMARY` (`CM`, `TD`, `TP`, `AUTO`, `EXAM`) et mapping des bâtiments UPHF.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Sequence
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events
import requests
from pydantic import BaseModel, Field

from src.models import CalendarEvent, CourseType, DEFAULT_UPHF_CAMPUSES, EventSource
from src.paths import get_cache_dir, get_edt_watch_dirs, get_ics_cache_path

logger = logging.getLogger("smartplanner.ics")

DEFAULT_HTTP_TIMEOUT_SECONDS = 15
DEFAULT_USER_AGENT = "SmartPlanner/0.1 (+https://github.com/Benard57/smart-planner)"

_RES_SUMMARY_RE = re.compile(r"^RES(?:\s*[:\-–—]\s*(.*))?$", re.IGNORECASE)
_COURSE_PREFIX_RE = re.compile(
    r"^\s*(CM|TD|TP|AUTO|EXAMEN|EXAM|DS|PARTIEL)\s*(?:[:\-–—]\s*|\s+)(.+)$",
    re.IGNORECASE,
)
_COMMENTAIRE_RE = re.compile(r"(?im)^\s*commentaire\s*:\s*(.+?)\s*$")
_PLUS_COURSE_RE = re.compile(
    r"(?im)(?:^|\n)\s*\+\s*(CM|TD|TP|AUTO|EXAMEN|EXAM)\b\s*[:\-–—]?\s*(.*)$"
)
_TYPE_FIELD_RE = re.compile(r"(?im)^\s*type(?:\s+de\s+s[eé]ance)?\s*:\s*(CM|TD|TP|AUTO|EXAMEN|EXAM)\b")
_HOLIDAY_KEYWORDS = ("PAUSE PEDAGOGIQUE", "INDISPONIBLE")

# Patterns ordonnés du plus spécifique (bâtiments numérotés) au plus général
_UPHF_BUILDING_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:CLAUDIN\s+LE\s+JEUNE\s*1|CLJ\s*[-]?\s*1)(?![0-9])"), "Claudin Le Jeune 1"),
    (re.compile(r"\b(?:CLAUDIN\s+LE\s+JEUNE\s*2|CLJ\s*[-]?\s*2)(?![0-9])"), "Claudin Le Jeune 2"),
    (re.compile(r"\b(?:CLAUDIN\s+LE\s+JEUNE\s*3|CLJ\s*[-]?\s*3)(?![0-9])"), "Claudin Le Jeune 3"),
    (re.compile(r"\b(?:CLAUDIN\s+LE\s+JEUNE|CLJ)\b"), "Claudin Le Jeune"),
    (re.compile(r"\b(?:ABEL\s+DE\s+PUJOL\s*1|AB\s*[-]?\s*1|ADP\s*[-]?\s*1)(?![0-9])"), "Abel de Pujol 1"),
    (re.compile(r"\b(?:ABEL\s+DE\s+PUJOL\s*2|AB\s*[-]?\s*2|ADP\s*[-]?\s*2)(?![0-9])"), "Abel de Pujol 2"),
    (re.compile(r"\b(?:ABEL\s+DE\s+PUJOL\s*3|AB\s*[-]?\s*3|ADP\s*[-]?\s*3)(?![0-9])"), "Abel de Pujol 3"),
    (re.compile(r"\b(?:ABEL\s+DE\s+PUJOL|ADP)\b"), "Abel de Pujol"),
    (re.compile(r"\b(?:MABUSE|MAB)(?![A-Z])"), "Mabuse"),
    (re.compile(r"\b(?:LOUISE\s+D['’\s]+EPINAY|LDE)\b"), "Louise d'Épinay"),
    (re.compile(r"\bCARPEAUX\b"), "Carpeaux"),
    (re.compile(r"\b(?:CAMPUS\s+)?MONT\s*HOUY\b"), "Campus Mont Houy"),
    (re.compile(r"\bINSA\b"), "Campus Mont Houy"),
    (re.compile(r"\bVALENCIENNES\b"), "Campus Mont Houy"),
]


class ICSServiceError(Exception):
    """Erreur métier lors du téléchargement ou du parsing d'un emploi du temps `.ics`."""


class ICSFetchResult(BaseModel):
    """Résultat d'une récupération `.ics` avec métadonnées utiles pour l'UI."""

    events: list[CalendarEvent] = Field(default_factory=list)
    used_cache: bool = False
    source_label: str = ""
    warnings: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class ParsedUPHFMetadata:
    """Métadonnées nettoyées d'un événement issu de l'EDT UPHF (ESUP-VTClient)."""

    title: str
    course_type: CourseType | None
    campus: str | None
    location: str | None
    is_holiday: bool


def _normalize_ascii_upper(text: str) -> str:
    """Supprime les accents et met en majuscules pour un matching robuste."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.upper()


def _map_course_type(token: str | None) -> CourseType | None:
    if not token:
        return None
    upper = token.strip().upper()
    if upper == "CM":
        return CourseType.CM
    if upper == "TD":
        return CourseType.TD
    if upper == "TP":
        return CourseType.TP
    if upper == "AUTO":
        return CourseType.AUTO
    if upper in ("EXAM", "EXAMEN", "DS", "PARTIEL"):
        return CourseType.EXAM
    return CourseType.OTHER


def extract_uphf_campus(
    location: str | None,
    known_campuses: Sequence[str] | None = None,
) -> str | None:
    """Identifie le bâtiment ou campus UPHF à partir du champ `LOCATION`."""
    if not location or not location.strip():
        return None

    normalized = _normalize_ascii_upper(location)
    for pattern, canonical_name in _UPHF_BUILDING_PATTERNS:
        if pattern.search(normalized):
            return canonical_name

    # Repli sur les campus configurés dans `config.json`
    campuses_to_check = known_campuses if known_campuses is not None else DEFAULT_UPHF_CAMPUSES
    for campus in campuses_to_check:
        if _normalize_ascii_upper(campus) in normalized:
            return campus

    return None


def _clean_text(value: object) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _infer_course_type_from_location(location: str) -> CourseType | None:
    upper = _normalize_ascii_upper(location)
    if re.search(r"(?:^|[\s\-_/])TP\d*(?:\b|$)", upper):
        return CourseType.TP
    if re.search(r"(?:^|[\s\-_/])TD\d*(?:\b|$)", upper):
        return CourseType.TD
    if re.search(r"(?:^|[\s\-_/])AMPHI\b", upper):
        return CourseType.CM
    return None


def parse_uphf_event_metadata(
    summary: str | None,
    location: str | None = None,
    description: str | None = None,
    known_campuses: Sequence[str] | None = None,
) -> ParsedUPHFMetadata:
    """Extrait titre propre, type de séance, campus et statut vacances d'un cours UPHF.

    Gère spécifiquement les conventions ESUP-VTClient :
    - `SUMMARY:RES` sans salle + `Pause pédagogique` / `Indisponible` -> vacances (`is_holiday=True`).
    - `SUMMARY:RES` avec salle ou mention `+ TD` / `+ TP` / `+ CM` -> vrai cours présentiel,
      titre extrait depuis `Commentaire :` dans `DESCRIPTION`.
    - Préfixes standards `CM : ...`, `TD : ...`, `TP : ...`, `AUTO : ...`.
    """
    raw_summary = _clean_text(summary)
    raw_location = _clean_text(location)
    raw_description = _clean_text(description)

    location_clean = raw_location or None
    campus = extract_uphf_campus(location_clean, known_campuses=known_campuses)
    desc_norm = _normalize_ascii_upper(raw_description)

    res_match = _RES_SUMMARY_RE.match(raw_summary)
    if res_match:
        comment_match = _COMMENTAIRE_RE.search(raw_description)
        comment_text = comment_match.group(1).strip() if comment_match else ""
        if comment_text in ("-", "--", "N/A", "Aucun"):
            comment_text = ""

        plus_match = _PLUS_COURSE_RE.search(raw_description)

        # Cas 1 : Pause pédagogique / Indisponible sans salle -> vacances / jour férié
        is_holiday_desc = any(kw in desc_norm for kw in _HOLIDAY_KEYWORDS)
        if not location_clean and is_holiday_desc and not plus_match:
            if comment_text:
                holiday_title = comment_text
            elif "PAUSE PEDAGOGIQUE" in desc_norm:
                holiday_title = "Pause pédagogique"
            else:
                holiday_title = "Indisponible"
            return ParsedUPHFMetadata(
                title=holiday_title,
                course_type=None,
                campus=None,
                location=None,
                is_holiday=True,
            )

        # Cas 2 : Réservation avec salle ou mention de cours (+ TD / + TP / + CM) -> cours présentiel
        if location_clean or plus_match:
            course_type: CourseType | None = None
            title = ""

            if comment_text:
                prefix_in_comment = _COURSE_PREFIX_RE.match(comment_text)
                if prefix_in_comment:
                    course_type = _map_course_type(prefix_in_comment.group(1))
                    title = prefix_in_comment.group(2).strip()
                else:
                    title = comment_text

            if plus_match:
                if course_type is None:
                    course_type = _map_course_type(plus_match.group(1))
                if not title:
                    rest = plus_match.group(2).strip()
                    title = rest if rest else f"{plus_match.group(1).upper()} réservé"

            if not title:
                res_suffix = (res_match.group(1) or "").strip()
                title = res_suffix or "Séance réservée"

            if course_type is None and location_clean:
                course_type = _infer_course_type_from_location(location_clean)

            return ParsedUPHFMetadata(
                title=title,
                course_type=course_type or CourseType.OTHER,
                campus=campus,
                location=location_clean,
                is_holiday=False,
            )

        # Cas 3 : Autre RES sans salle ni mention de cours explicite
        fallback_title = comment_text or (res_match.group(1) or "").strip() or "Réservation"
        return ParsedUPHFMetadata(
            title=fallback_title,
            course_type=CourseType.OTHER,
            campus=None,
            location=None,
            is_holiday=False,
        )

    # Cas standard : `CM : SYNTHESE LOGIQUE`, `TD : ...`, `TP : ...`, `AUTO : ...`
    course_type = None
    title = raw_summary or "Cours sans titre"

    prefix_match = _COURSE_PREFIX_RE.match(raw_summary)
    if prefix_match:
        course_type = _map_course_type(prefix_match.group(1))
        title = prefix_match.group(2).strip()
    else:
        type_match = _TYPE_FIELD_RE.search(raw_description) or _PLUS_COURSE_RE.search(raw_description)
        if type_match:
            course_type = _map_course_type(type_match.group(1))
        elif location_clean:
            course_type = _infer_course_type_from_location(location_clean)

    return ParsedUPHFMetadata(
        title=title,
        course_type=course_type or CourseType.OTHER,
        campus=campus,
        location=location_clean,
        is_holiday=False,
    )


class ICSService:
    """Récupère, met en cache et parse un emploi du temps `.ics` (URL ou fichier local)."""

    def __init__(
        self,
        data_dir: Path | None = None,
        timezone: str = "Europe/Paris",
        known_campuses: Sequence[str] | None = None,
        timeout_seconds: int = DEFAULT_HTTP_TIMEOUT_SECONDS,
    ) -> None:
        self._data_dir = data_dir
        self._timezone_name = timezone
        self._tz = ZoneInfo(timezone)
        self._known_campuses = list(known_campuses) if known_campuses is not None else list(DEFAULT_UPHF_CAMPUSES)
        self._timeout_seconds = timeout_seconds

    @property
    def cache_path(self) -> Path:
        """Chemin vers `%LOCALAPPDATA%\\SmartPlanner\\cache\\timetable.ics`."""
        return get_ics_cache_path(self._data_dir)

    @property
    def auto_import_state_path(self) -> Path:
        """Fichier JSON enregistrant le dernier `.ics` auto-importé depuis `EDT/`."""
        return get_cache_dir(self._data_dir) / "ics_auto_import_state.json"

    def _load_auto_import_state(self) -> dict[str, object]:
        if not self.auto_import_state_path.is_file():
            return {}
        try:
            data = json.loads(self.auto_import_state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_auto_import_state(self, state: dict[str, object]) -> None:
        target = self.auto_import_state_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, target)

    def auto_import_latest_downloaded_ics(
        self,
        *,
        watch_dirs: Sequence[Path | str] | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        horizon_days: int = 7,
    ) -> dict[str, object] | None:
        """Détecte le fichier `.ics` UPHF le plus récent déposé dans `EDT/` (ou `~/EDT`).

        S'il est plus récent que le dernier import enregistré, le copie en cache interne,
        le parse immédiatement sans doublon et retourne ses métadonnées ; sinon retourne `None`.
        """
        dirs = (
            [Path(d) for d in watch_dirs]
            if watch_dirs is not None
            else get_edt_watch_dirs()
        )

        candidates: list[tuple[float, int, Path]] = []
        for directory in dirs:
            if not directory.is_dir():
                continue
            try:
                for entry in directory.iterdir():
                    if not entry.is_file() or entry.suffix.lower() != ".ics":
                        continue
                    try:
                        st = entry.stat()
                        if st.st_size <= 0:
                            continue
                        # Vérification rapide d'en-tête iCalendar valide
                        with open(entry, "rb") as fh:
                            head = fh.read(512)
                        if b"BEGIN:VCALENDAR" not in head:
                            continue
                        candidates.append((st.st_mtime, st.st_size, entry))
                    except OSError:
                        continue
            except OSError:
                continue

        if not candidates:
            return None

        # Sélectionner le fichier `.ics` le plus récent
        candidates.sort(key=lambda item: (item[0], item[1], item[2].name), reverse=True)
        newest_mtime, newest_size, newest_path = candidates[0]

        prev_state = self._load_auto_import_state()
        prev_mtime = float(prev_state.get("mtime") or 0.0)
        prev_path = str(prev_state.get("source_path") or "")
        prev_size = int(prev_state.get("size") or 0)

        cache_exists = self.cache_path.is_file()
        is_same_already_imported = (
            cache_exists
            and prev_path == str(newest_path.resolve())
            and abs(newest_mtime - prev_mtime) < 1e-6
            and newest_size == prev_size
        )
        if is_same_already_imported:
            return None

        # Si un import précédent existe déjà et que le fichier candidat n'est pas plus récent, ne pas réimporter
        if cache_exists and prev_mtime > 0.0 and newest_mtime <= prev_mtime:
            return None

        result = self.import_local_ics_file(
            newest_path,
            start=start,
            end=end,
            horizon_days=horizon_days,
        )
        self._save_auto_import_state(
            {
                "source_path": str(newest_path.resolve()),
                "file_name": newest_path.name,
                "mtime": newest_mtime,
                "size": newest_size,
                "imported_at": datetime.now(self._tz).isoformat(timespec="seconds"),
            }
        )
        logger.info(
            "Auto-import .ics réussi depuis %s (%d séance(s)).",
            newest_path,
            len(result.events),
        )
        return {
            "file_name": newest_path.name,
            "source_path": str(newest_path.resolve()),
            "imported_count": len(result.events),
        }

    def _write_cache_atomic(self, raw_bytes: bytes) -> Path:
        target = self.cache_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(".ics.tmp")
        with open(tmp_path, "wb") as handle:
            handle.write(raw_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        return target

    def _normalize_dt(self, raw_value: date | datetime) -> tuple[datetime, bool]:
        """Convertit une date/datetime iCalendar en datetime `ZoneInfo` locale.

        Retourne `(dt_local, is_all_day)`.
        """
        if isinstance(raw_value, datetime):
            if raw_value.tzinfo is None or raw_value.utcoffset() is None:
                return raw_value.replace(tzinfo=self._tz), False
            return raw_value.astimezone(self._tz), False

        # Objet `datetime.date` pur (journée entière)
        return datetime.combine(raw_value, time(0, 0), tzinfo=self._tz), True

    def parse_ics_bytes(
        self,
        raw_bytes: bytes,
        start: datetime,
        end: datetime,
    ) -> list[CalendarEvent]:
        """Parse un contenu `.ics` brut et expanse les récurrences sur `[start, end]`."""
        if not raw_bytes or not raw_bytes.strip():
            raise ICSServiceError("Le fichier .ics est vide.")

        start_local = start.astimezone(self._tz) if start.tzinfo else start.replace(tzinfo=self._tz)
        end_local = end.astimezone(self._tz) if end.tzinfo else end.replace(tzinfo=self._tz)

        try:
            calendar = icalendar.Calendar.from_ical(raw_bytes)
        except Exception as exc:
            raise ICSServiceError(f"Impossible de lire le fichier .ics : {exc}") from exc

        try:
            raw_components = recurring_ical_events.of(calendar).between(start_local, end_local)
        except Exception as exc:
            raise ICSServiceError(f"Erreur lors de l'expansion des récurrences .ics : {exc}") from exc

        events: list[CalendarEvent] = []
        seen_signatures: set[tuple[str, datetime, datetime, str | None]] = set()

        for component in raw_components:
            if getattr(component, "name", "") != "VEVENT":
                continue

            dtstart_prop = component.get("DTSTART")
            if dtstart_prop is None:
                continue

            start_dt, is_all_day = self._normalize_dt(dtstart_prop.dt)

            dtend_prop = component.get("DTEND")
            duration_prop = component.get("DURATION")
            if dtend_prop is not None:
                end_dt, end_is_all_day = self._normalize_dt(dtend_prop.dt)
                is_all_day = is_all_day and end_is_all_day
            elif duration_prop is not None:
                end_dt = start_dt + duration_prop.dt
            else:
                logger.debug("VEVENT ignoré (ni DTEND ni DURATION) : %s", component.get("SUMMARY"))
                continue

            # Filtrage explicite des doublons nuls / événements invalides (ex: 073000Z -> 073000Z)
            if end_dt <= start_dt:
                logger.debug(
                    "VEVENT ignoré car dtend <= dtstart (%s -> %s) : %s",
                    start_dt.isoformat(),
                    end_dt.isoformat(),
                    component.get("SUMMARY"),
                )
                continue

            # Vérifie que l'occurrence chevauche réellement la fenêtre demandée
            if end_dt <= start_local or start_dt >= end_local:
                continue

            raw_summary = _clean_text(component.get("SUMMARY"))
            raw_location = _clean_text(component.get("LOCATION"))
            raw_description = _clean_text(component.get("DESCRIPTION"))
            uid = _clean_text(component.get("UID"))

            meta = parse_uphf_event_metadata(
                summary=raw_summary,
                location=raw_location,
                description=raw_description,
                known_campuses=self._known_campuses,
            )

            signature = (meta.title.lower(), start_dt, end_dt, meta.location)
            if signature in seen_signatures:
                logger.debug("Doublon .ics ignoré : %s (%s)", meta.title, start_dt.isoformat())
                continue
            seen_signatures.add(signature)

            event_id = f"ics-{uid}-{int(start_dt.timestamp())}" if uid else f"ics-{len(events)}-{int(start_dt.timestamp())}"
            events.append(
                CalendarEvent(
                    id=event_id,
                    ics_uid=uid or None,
                    title=meta.title,
                    start=start_dt,
                    end=end_dt,
                    source=EventSource.ICS_TIMETABLE,
                    location=meta.location,
                    campus=meta.campus,
                    course_type=meta.course_type,
                    description=raw_description or None,
                    is_all_day=is_all_day,
                    is_holiday=meta.is_holiday,
                )
            )

        events.sort(key=lambda ev: (ev.start, ev.end, ev.title))
        return events

    def fetch_url_bytes(self, ics_url: str) -> bytes:
        """Télécharge un flux `.ics` distant et met à jour le cache local."""
        url = ics_url.strip()
        if not url:
            raise ICSServiceError("Aucune URL d'emploi du temps .ics configurée.")

        try:
            response = requests.get(
                url,
                timeout=self._timeout_seconds,
                headers={"User-Agent": DEFAULT_USER_AGENT},
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ICSServiceError(f"Impossible de télécharger l'emploi du temps (.ics) : {exc}") from exc

        raw_bytes = response.content
        if b"BEGIN:VCALENDAR" not in raw_bytes:
            raise ICSServiceError(
                "Le lien fourni ne renvoie pas un fichier iCalendar (.ics) valide."
            )

        self._write_cache_atomic(raw_bytes)
        logger.info("Emploi du temps .ics téléchargé et mis en cache (%d octets).", len(raw_bytes))
        return raw_bytes

    def import_local_ics_file(
        self,
        file_path: str | Path,
        start: datetime | None = None,
        end: datetime | None = None,
        horizon_days: int = 7,
    ) -> ICSFetchResult:
        """Copie un fichier `.ics` local dans le cache persistant et le parse immédiatement."""
        source_path = Path(file_path)
        if not source_path.is_file():
            raise ICSServiceError(f"Fichier .ics introuvable : {source_path}")

        try:
            raw_bytes = source_path.read_bytes()
        except OSError as exc:
            raise ICSServiceError(f"Impossible de lire le fichier local : {exc}") from exc

        if b"BEGIN:VCALENDAR" not in raw_bytes:
            raise ICSServiceError("Le fichier sélectionné n'est pas un fichier iCalendar (.ics) valide.")

        # Copie atomique vers %LOCALAPPDATA%\SmartPlanner\cache\timetable.ics
        target = self.cache_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(".ics.tmp")
        shutil.copyfile(source_path, tmp_path)
        os.replace(tmp_path, target)

        now = datetime.now(self._tz)
        window_start = start if start is not None else now
        window_end = end if end is not None else (window_start + timedelta(days=horizon_days))

        events = self.parse_ics_bytes(raw_bytes, window_start, window_end)
        logger.info(
            "Fichier .ics local importé (%s) -> %d événement(s) sur la période.",
            source_path.name,
            len(events),
        )
        return ICSFetchResult(
            events=events,
            used_cache=False,
            source_label=f"Fichier local ({source_path.name})",
        )

    def load_cached_events(self, start: datetime, end: datetime) -> ICSFetchResult:
        """Charge les événements depuis `%LOCALAPPDATA%\\SmartPlanner\\cache\\timetable.ics`."""
        if not self.cache_path.is_file():
            return ICSFetchResult(events=[], used_cache=False, source_label="Aucun cache .ics")

        raw_bytes = self.cache_path.read_bytes()
        events = self.parse_ics_bytes(raw_bytes, start, end)
        return ICSFetchResult(
            events=events,
            used_cache=True,
            source_label="Cache local (timetable.ics)",
        )

    def fetch_events(
        self,
        start: datetime,
        end: datetime,
        ics_url: str = "",
        *,
        allow_cache_fallback: bool = True,
    ) -> ICSFetchResult:
        """Récupère les événements `.ics` depuis une URL ou depuis le cache local."""
        url = ics_url.strip()
        if url:
            try:
                raw_bytes = self.fetch_url_bytes(url)
                events = self.parse_ics_bytes(raw_bytes, start, end)
                return ICSFetchResult(
                    events=events,
                    used_cache=False,
                    source_label="Emploi du temps URL (.ics)",
                )
            except ICSServiceError as exc:
                logger.warning("Échec du téléchargement .ics (%s).", exc)
                if allow_cache_fallback and self.cache_path.is_file():
                    cached = self.load_cached_events(start, end)
                    cached.warnings.append(
                        f"Serveur EDT inaccessible — utilisation de la dernière copie locale ({exc})."
                    )
                    return cached
                raise

        if allow_cache_fallback and self.cache_path.is_file():
            return self.load_cached_events(start, end)

        return ICSFetchResult(events=[], used_cache=False, source_label="Aucune source .ics")
