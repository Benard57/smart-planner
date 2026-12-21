"""Service horaire officiel des lignes de tramway T1 & T2 Transvilles (Valenciennes).

Modélise les passages réels entre :
- **Nungesser** (ou l'arrêt configuré par l'utilisateur)
- **Campus Mont Houy** (bâtiments définis dans le pack campus optionnel `insa_hdf_valenciennes`)

Durée de rame officielle : **9 minutes** entre Nungesser et Campus Mont Houy.
Lignes prises en charge :
- **Ligne T1** (Denain / Anzin ↔ Famars Université) :
  - Semaine (lun–ven) : toutes les **10 min** de 07h00 à 20h00 (`:04, :14, :24, :34, :44, :54`
    sens aller), et toutes les **20–30 min** tôt le matin et tard le soir.
  - Samedi : toutes les **20 min** en journée, **30 min** le soir.
  - Dimanche : toutes les **30 min** toute la journée.
- **Ligne T2 prolongée Famars Université** (renforts semaine matin & fin d'après-midi) :
  - Rames T2 desservant effectivement **Nungesser** ET **Campus Mont Houy** (les rames T2
    limitées au terminus *Vosges* sont automatiquement filtrées lors du parsing GTFS).

Prend en charge une mise à jour depuis les données publiques GTFS Transvilles
(`transport.data.gouv.fr`) stockées dans `%LOCALAPPDATA%\\SmartPlanner\\cache\\transvilles_t1_schedule.json`.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import unicodedata
import zipfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import requests
from pydantic import BaseModel, Field, field_validator

from src.paths import get_cache_dir
from src.services.location_transport_service import resolve_campus_building

logger = logging.getLogger("smartplanner.transvilles")

TRANSVILLES_GTFS_DISCOVERY_URL = "https://transport.data.gouv.fr/api/datasets?q=transvilles"
TRANSVILLES_CACHE_FILENAME = "transvilles_t1_schedule.json"
DEFAULT_HTTP_TIMEOUT_SECONDS = 20
DEFAULT_USER_AGENT = "SmartPlanner/0.1 (+https://github.com/Benard57/smart-planner)"

ORIGIN_STOP_NAME = "Nungesser"
CHEMIN_VERT_STOP_NAME = "Chemin Vert"
CAMPUS_STOP_NAME = "Campus Mont Houy"
MORIAMEZ_STOP_NAME = "Moriamez Recherche"
UNIVERSITE_STOP_NAME = "Université"
DEFAULT_HOME_ADDRESS = "Domicile"
OFFICIAL_T1_RIDE_MINUTES = 9
CHEMIN_VERT_OFFSET_FROM_NUNGESSER_MINUTES = 7
DEFAULT_WALK_TO_STOP_MINUTES = 9
DEFAULT_CAMPUS_WALK_MINUTES = 4
DEFAULT_GRACE_MINUTES = 5


def resolve_origin_stop_offset(origin_stop: str | None) -> tuple[str, int]:
    """Retourne `(nom_arret_canonique, decalage_min_depuis_nungesser)`.

    - `Nungesser` -> `("Nungesser", 0)` (9 min jusqu'à Campus Mont Houy).
    - `Chemin Vert` -> `("Chemin Vert", 7)` (2 min jusqu'à Campus Mont Houy, 4 min jusqu'à Moriamez Recherche).
    """
    cleaned = (origin_stop or "").strip()
    if not cleaned:
        return (ORIGIN_STOP_NAME, 0)
    norm = _normalize_ascii(cleaned)
    if "chemin vert" in norm:
        return (CHEMIN_VERT_STOP_NAME, CHEMIN_VERT_OFFSET_FROM_NUNGESSER_MINUTES)
    if "nungesser" in norm:
        return (ORIGIN_STOP_NAME, 0)
    return (cleaned, 0)

_RE_UNIVERSITE_BUILDING = re.compile(r"\bab\s*3\b|abel\s+de\s+pujol\s*3", re.IGNORECASE)
_RE_MORIAMEZ_BUILDING = re.compile(
    r"\bclj\s*[123]?\b|claudin\s+le\s+jeune|\bab\s*[12]\b|abel\s+de\s+pujol\s*[12]",
    re.IGNORECASE,
)


def resolve_campus_stop(
    location_or_title: str | None = None,
    campus: str | None = None,
    *,
    campus_pack_active: bool = True,
) -> tuple[str, int]:
    """Détermine l'arrêt tram T1/T2 optimal sur le campus via le pack `insa_hdf_valenciennes`.

    Si le pack campus est désactivé, retourne l'arrêt générique `("Campus", 0)`.
    """
    if not campus_pack_active:
        return (campus or "Campus", 0)
    combined = f"{location_or_title or ''} {campus or ''}".strip()
    building = resolve_campus_building(combined)
    if building is not None:
        return (
            str(building.get("tram_stop") or CAMPUS_STOP_NAME),
            int(building.get("extra_ride_minutes") or 0),
        )
    norm = _normalize_ascii(combined)
    if _RE_UNIVERSITE_BUILDING.search(norm):
        return (UNIVERSITE_STOP_NAME, 3)
    if _RE_MORIAMEZ_BUILDING.search(norm):
        return (MORIAMEZ_STOP_NAME, 2)
    return (CAMPUS_STOP_NAME, 0)

DayType = Literal["weekday", "saturday", "sunday"]
TramLine = Literal["T1", "T2"]


class TransvillesServiceError(Exception):
    """Erreur métier lors du chargement ou de la mise à jour GTFS Transvilles T1/T2."""


class TramDeparture(BaseModel):
    """Passage horaire individuel avec numéro de ligne (`T1` ou `T2` renfort Université)."""

    time: str
    line: TramLine = "T1"


class TramTrip(BaseModel):
    """Trajet complet calculé autour d'un passage réel du tramway T1 Transvilles."""

    direction: Literal["outbound", "return"]
    line: str = "T1"
    departure_stop: str
    arrival_stop: str
    home_address: str = DEFAULT_HOME_ADDRESS
    leave_origin_dt: datetime
    tram_departure_dt: datetime
    tram_arrival_dt: datetime
    arrive_destination_dt: datetime
    walk_to_stop_minutes: int
    wait_minutes: int
    ride_minutes: int
    walk_from_stop_minutes: int
    day_type: DayType
    schedule_source: str = "official_builtin"

    @property
    def home_departure_dt(self) -> datetime:
        """Heure exacte de départ du domicile (`tram_departure_dt - walk_to_stop_minutes`)."""
        return self.leave_origin_dt

    @property
    def total_minutes(self) -> int:
        return max(1, int((self.arrive_destination_dt - self.leave_origin_dt).total_seconds() // 60))

    @property
    def tram_label(self) -> str:
        dep = self.tram_departure_dt.strftime("%H:%M")
        arr = self.tram_arrival_dt.strftime("%H:%M")
        short_dep = "Mont Houy" if "Mont Houy" in self.departure_stop else self.departure_stop
        short_arr = "Mont Houy" if "Mont Houy" in self.arrival_stop else self.arrival_stop
        return f"Tram {self.line} ({dep} {short_dep} → {arr} {short_arr})"

    @property
    def detail_description(self) -> str:
        if self.direction == "outbound":
            return (
                f"{self.tram_label} · Départ {self.leave_origin_dt.strftime('%H:%M')} "
                f"({self.walk_to_stop_minutes} min à pied) → Arrivée INSA "
                f"{self.arrive_destination_dt.strftime('%H:%M')} ({self.walk_from_stop_minutes} min)"
            )
        wait_part = f", {self.wait_minutes} min attente" if self.wait_minutes > 0 else ""
        return (
            f"{self.tram_label} · Sortie INSA {self.leave_origin_dt.strftime('%H:%M')} "
            f"({self.walk_to_stop_minutes} min à pied{wait_part}) → Domicile "
            f"{self.arrive_destination_dt.strftime('%H:%M')} ({self.walk_from_stop_minutes} min)"
        )


class TransvillesScheduleData(BaseModel):
    """Grille horaire structurée des lignes T1 & T2 (Université) persistée dans `transvilles_t1_schedule.json`."""

    line: str = "T1/T2"
    lines: list[str] = Field(default_factory=lambda: ["T1", "T2"])
    origin_stop: str = ORIGIN_STOP_NAME
    campus_stop: str = CAMPUS_STOP_NAME
    ride_minutes: int = OFFICIAL_T1_RIDE_MINUTES
    source: str = "official_builtin"
    updated_at: str = ""
    outbound: dict[DayType, list[TramDeparture]] = Field(default_factory=dict)
    inbound: dict[DayType, list[TramDeparture]] = Field(default_factory=dict)

    @field_validator("outbound", "inbound", mode="before")
    @classmethod
    def _coerce_legacy_departure_lists(cls, value: Any) -> Any:
        """Accepte à la fois les nouveaux objets `{time, line}` et l'ancien format `["07:44", ...]`."""
        if not isinstance(value, dict):
            return value
        normalized: dict[str, list[dict[str, str]]] = {}
        for day_key, entries in value.items():
            if not isinstance(entries, list):
                continue
            items: list[dict[str, str]] = []
            for entry in entries:
                if isinstance(entry, str):
                    items.append({"time": entry.strip(), "line": "T1"})
                elif isinstance(entry, TramDeparture):
                    items.append({"time": entry.time, "line": entry.line})
                elif isinstance(entry, dict) and entry.get("time"):
                    line_val = str(entry.get("line") or "T1").upper()
                    items.append(
                        {
                            "time": str(entry["time"]).strip(),
                            "line": "T2" if line_val == "T2" else "T1",
                        }
                    )
            normalized[str(day_key)] = items
        return normalized


def _minutes_to_hhmm(total_minutes: int) -> str:
    h, m = divmod(total_minutes % (24 * 60), 60)
    return f"{h:02d}:{m:02d}"


def _hhmm_to_minutes(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _generate_regular_departures(
    start_min: int,
    end_min: int,
    step: int,
    *,
    line: TramLine = "T1",
) -> list[TramDeparture]:
    return [TramDeparture(time=_minutes_to_hhmm(m), line=line) for m in range(start_min, end_min + 1, step)]


def _merge_sorted_departures(entries: list[TramDeparture]) -> list[TramDeparture]:
    unique: dict[tuple[str, TramLine], TramDeparture] = {}
    for dep in entries:
        unique[(dep.time, dep.line)] = dep
    return sorted(unique.values(), key=lambda d: (_hhmm_to_minutes(d.time), d.line))


def build_official_t1_schedule() -> TransvillesScheduleData:
    """Construit la grille horaire officielle intégrée des lignes T1 & T2 (renfort Université).

    - **Sens aller** (vers *Famars Université*) à **Nungesser** (9 min jusqu'à Campus Mont Houy) :
      - Semaine T1 : 05h44–06h44 (20 min), 06h54–20h04 (**10 min** : `:04, :14, :24, :34, :44, :54`),
        20h24–22h54 (20–30 min).
      - Semaine T2 prolongée Université (renforts pointe) : matin 07h19–08h59 (`:19, :29, :39, :49, :59`)
        et fin d'après-midi 16h19–18h59 (`:19, :39, :59`).
      - Samedi (T1) : 06h14–20h14 (**20 min**), 20h44–22h44 (**30 min**).
      - Dimanche (T1) : 07h14–22h14 (**30 min**).
    - **Sens retour** (depuis *Campus Mont Houy* vers *Nungesser*) :
      - Semaine T1 : 05h42–06h42 (20 min), 06h52–20h02 (**10 min** : `:02, :12, :22, :32, :42, :52`),
        20h22–22h52 (20–30 min).
      - Semaine T2 prolongée Université (renforts pointe) : matin 07h27–08h47 (`:27, :47`)
        et fin d'après-midi 16h17–18h57 (`:17, :27, :37, :47, :57`).
      - Samedi (T1) : 06h12–20h12 (**20 min**), 20h42–22h42 (**30 min**).
      - Dimanche (T1) : 07h12–22h12 (**30 min**).
    """
    # Aller : Nungesser -> Campus Mont Houy (9 min)
    out_weekday = _merge_sorted_departures(
        _generate_regular_departures(5 * 60 + 44, 6 * 60 + 44, 20, line="T1")
        + _generate_regular_departures(6 * 60 + 54, 20 * 60 + 4, 10, line="T1")
        + _generate_regular_departures(20 * 60 + 24, 21 * 60 + 4, 20, line="T1")
        + _generate_regular_departures(21 * 60 + 24, 22 * 60 + 54, 30, line="T1")
        # Renforts T2 prolongés jusqu'à Famars Université
        + _generate_regular_departures(7 * 60 + 19, 8 * 60 + 59, 10, line="T2")
        + _generate_regular_departures(16 * 60 + 19, 18 * 60 + 59, 20, line="T2")
    )
    out_saturday = _merge_sorted_departures(
        _generate_regular_departures(6 * 60 + 14, 20 * 60 + 14, 20, line="T1")
        + _generate_regular_departures(20 * 60 + 44, 22 * 60 + 44, 30, line="T1")
    )
    out_sunday = _generate_regular_departures(7 * 60 + 14, 22 * 60 + 14, 30, line="T1")

    # Retour : Campus Mont Houy -> Nungesser (9 min)
    in_weekday = _merge_sorted_departures(
        _generate_regular_departures(5 * 60 + 42, 6 * 60 + 42, 20, line="T1")
        + _generate_regular_departures(6 * 60 + 52, 20 * 60 + 2, 10, line="T1")
        + _generate_regular_departures(20 * 60 + 22, 21 * 60 + 2, 20, line="T1")
        + _generate_regular_departures(21 * 60 + 22, 22 * 60 + 52, 30, line="T1")
        # Renforts T2 prolongés depuis Famars Université
        + _generate_regular_departures(7 * 60 + 27, 8 * 60 + 47, 20, line="T2")
        + _generate_regular_departures(16 * 60 + 17, 18 * 60 + 57, 10, line="T2")
    )
    in_saturday = _merge_sorted_departures(
        _generate_regular_departures(6 * 60 + 12, 20 * 60 + 12, 20, line="T1")
        + _generate_regular_departures(20 * 60 + 42, 22 * 60 + 42, 30, line="T1")
    )
    in_sunday = _generate_regular_departures(7 * 60 + 12, 22 * 60 + 12, 30, line="T1")

    return TransvillesScheduleData(
        line="T1/T2",
        lines=["T1", "T2"],
        origin_stop=ORIGIN_STOP_NAME,
        campus_stop=CAMPUS_STOP_NAME,
        ride_minutes=OFFICIAL_T1_RIDE_MINUTES,
        source="official_builtin",
        updated_at="",
        outbound={
            "weekday": out_weekday,
            "saturday": out_saturday,
            "sunday": out_sunday,
        },
        inbound={
            "weekday": in_weekday,
            "saturday": in_saturday,
            "sunday": in_sunday,
        },
    )


def _normalize_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def _parse_gtfs_time_to_minutes(raw: str) -> int | None:
    parts = raw.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if h >= 24:
        return None
    return h * 60 + m


def parse_gtfs_zip_bytes(raw_zip: bytes) -> TransvillesScheduleData:
    """Extrait les horaires réels des lignes T1 et T2 (prolongées Université) entre Nungesser et Campus Mont Houy.

    Les rames T2 qui font terminus à *Vosges* (ou ne desservent pas à la fois *Nungesser*
    et *Campus Mont Houy*) sont automatiquement filtrées.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip))
    except zipfile.BadZipFile as exc:
        raise TransvillesServiceError("Archive GTFS Transvilles invalide.") from exc

    def _read_csv(filename: str) -> list[dict[str, str]]:
        if filename not in zf.namelist():
            return []
        with zf.open(filename) as handle:
            text = handle.read().decode("utf-8-sig", errors="replace")
        return list(csv.DictReader(io.StringIO(text)))

    # 1. Identifier les routes T1 et T2
    tram_route_lines: dict[str, TramLine] = {}
    for row in _read_csv("routes.txt"):
        short_name = _normalize_ascii(row.get("route_short_name", ""))
        long_name = _normalize_ascii(row.get("route_long_name", ""))
        rid = (row.get("route_id") or "").strip()
        if not rid:
            continue
        if short_name == "t1" or "tram t1" in long_name or "ligne t1" in long_name:
            tram_route_lines[rid] = "T1"
        elif short_name == "t2" or "tram t2" in long_name or "ligne t2" in long_name:
            tram_route_lines[rid] = "T2"

    if not tram_route_lines:
        raise TransvillesServiceError("Lignes T1/T2 introuvables dans routes.txt du GTFS Transvilles.")

    # 2. Identifier les arrêts Nungesser et Campus Mont Houy
    nungesser_ids: set[str] = set()
    mont_houy_ids: set[str] = set()
    for row in _read_csv("stops.txt"):
        sname = _normalize_ascii(row.get("stop_name", ""))
        sid = (row.get("stop_id") or "").strip()
        if not sid:
            continue
        if "nungesser" in sname:
            nungesser_ids.add(sid)
        if "mont houy" in sname or "campus mont houy" in sname or ("universite" in sname and "famars" not in sname):
            mont_houy_ids.add(sid)

    if not nungesser_ids or not mont_houy_ids:
        raise TransvillesServiceError("Arrêts Nungesser ou Campus Mont Houy introuvables dans stops.txt.")

    # 3. Classifier les service_id par type de journée (weekday / saturday / sunday)
    service_day_types: dict[str, set[DayType]] = {}
    for row in _read_csv("calendar.txt"):
        svid = (row.get("service_id") or "").strip()
        if not svid:
            continue
        dtypes: set[DayType] = set()
        if any(row.get(d) == "1" for d in ("monday", "tuesday", "wednesday", "thursday", "friday")):
            dtypes.add("weekday")
        if row.get("saturday") == "1":
            dtypes.add("saturday")
        if row.get("sunday") == "1":
            dtypes.add("sunday")
        if dtypes:
            service_day_types[svid] = dtypes

    # 4. Associer les trips T1 / T2 à leur ligne et leur service_id
    tram_trips: dict[str, tuple[TramLine, set[DayType]]] = {}
    for row in _read_csv("trips.txt"):
        rid = (row.get("route_id") or "").strip()
        if rid not in tram_route_lines:
            continue
        tid = (row.get("trip_id") or "").strip()
        svid = (row.get("service_id") or "").strip()
        if not tid:
            continue
        tram_trips[tid] = (tram_route_lines[rid], service_day_types.get(svid, {"weekday"}))

    # 5. Parcourir stop_times.txt pour relier Nungesser <-> Campus Mont Houy par trip
    # (Seuls les trips passant par LES DEUX arrêts sont retenus : les T2 terminus Vosges sont exclus)
    trip_stops: dict[str, dict[str, tuple[int, int]]] = {}
    target_stops = nungesser_ids | mont_houy_ids
    for row in _read_csv("stop_times.txt"):
        tid = (row.get("trip_id") or "").strip()
        if tid not in tram_trips:
            continue
        sid = (row.get("stop_id") or "").strip()
        if sid not in target_stops:
            continue
        dep_min = _parse_gtfs_time_to_minutes(row.get("departure_time") or row.get("arrival_time") or "")
        if dep_min is None:
            continue
        try:
            seq = int(row.get("stop_sequence") or "0")
        except ValueError:
            seq = 0
        key = "nungesser" if sid in nungesser_ids else "mont_houy"
        trip_stops.setdefault(tid, {})[key] = (seq, dep_min)

    outbound_sets: dict[DayType, set[tuple[str, TramLine]]] = {
        "weekday": set(),
        "saturday": set(),
        "sunday": set(),
    }
    inbound_sets: dict[DayType, set[tuple[str, TramLine]]] = {
        "weekday": set(),
        "saturday": set(),
        "sunday": set(),
    }
    ride_samples: list[int] = []
    detected_lines: set[TramLine] = set()

    for tid, stops_map in trip_stops.items():
        if "nungesser" not in stops_map or "mont_houy" not in stops_map:
            continue
        n_seq, n_min = stops_map["nungesser"]
        m_seq, m_min = stops_map["mont_houy"]
        line, dtypes = tram_trips[tid]

        if n_seq < m_seq and m_min > n_min:
            ride_samples.append(m_min - n_min)
            detected_lines.add(line)
            hhmm = _minutes_to_hhmm(n_min)
            for dt in dtypes:
                outbound_sets[dt].add((hhmm, line))
        elif m_seq < n_seq and n_min > m_min:
            ride_samples.append(n_min - m_min)
            detected_lines.add(line)
            hhmm = _minutes_to_hhmm(m_min)
            for dt in dtypes:
                inbound_sets[dt].add((hhmm, line))

    if not any(outbound_sets.values()) and not any(inbound_sets.values()):
        raise TransvillesServiceError("Aucun passage T1/T2 entre Nungesser et Campus Mont Houy trouvé dans le GTFS.")

    builtin = build_official_t1_schedule()
    ride_min = round(sum(ride_samples) / len(ride_samples)) if ride_samples else OFFICIAL_T1_RIDE_MINUTES
    ride_min = max(5, min(20, int(ride_min)))
    lines_list = sorted(detected_lines) if detected_lines else ["T1", "T2"]

    def _to_sorted_departures(pairs: set[tuple[str, TramLine]]) -> list[TramDeparture]:
        return _merge_sorted_departures([TramDeparture(time=t, line=ln) for t, ln in pairs])

    return TransvillesScheduleData(
        line="/".join(lines_list),
        lines=lines_list,
        origin_stop=ORIGIN_STOP_NAME,
        campus_stop=CAMPUS_STOP_NAME,
        ride_minutes=ride_min,
        source="gtfs_transvilles",
        updated_at=datetime.now(ZoneInfo("Europe/Paris")).isoformat(timespec="seconds"),
        outbound={
            dt: _to_sorted_departures(outbound_sets[dt]) if outbound_sets[dt] else builtin.outbound[dt]
            for dt in ("weekday", "saturday", "sunday")
        },
        inbound={
            dt: _to_sorted_departures(inbound_sets[dt]) if inbound_sets[dt] else builtin.inbound[dt]
            for dt in ("weekday", "saturday", "sunday")
        },
    )


class TransvillesT1Service:
    """Moteur horaire officiel Ligne T1 Transvilles (Nungesser ↔ Campus Mont Houy INSA)."""

    def __init__(
        self,
        data_dir: Path | None = None,
        timezone: str = "Europe/Paris",
        *,
        schedule: TransvillesScheduleData | None = None,
        timeout_seconds: int = DEFAULT_HTTP_TIMEOUT_SECONDS,
    ) -> None:
        self._data_dir = data_dir
        self._tz = ZoneInfo(timezone)
        self._timeout_seconds = timeout_seconds
        self._schedule: TransvillesScheduleData | None = schedule

    @property
    def cache_path(self) -> Path:
        """Chemin vers `%LOCALAPPDATA%\\SmartPlanner\\cache\\transvilles_t1_schedule.json`."""
        return get_cache_dir(self._data_dir) / TRANSVILLES_CACHE_FILENAME

    def _save_cache_atomic(self, data: TransvillesScheduleData) -> Path:
        target = self.cache_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(".json.tmp")
        payload = json.dumps(data.model_dump(mode="json"), ensure_ascii=False, indent=2)
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        return target

    def load_schedule(self, *, force_reload: bool = False) -> TransvillesScheduleData:
        """Charge les horaires T1 depuis le cache JSON ou le barème officiel intégré."""
        if self._schedule is not None and not force_reload:
            return self._schedule

        if self.cache_path.is_file():
            try:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                self._schedule = TransvillesScheduleData.model_validate(raw)
                return self._schedule
            except Exception as exc:
                logger.warning("Cache horaire T1 illisible (%s), repli sur grille officielle intégrée.", exc)

        self._schedule = build_official_t1_schedule()
        return self._schedule

    def get_schedule_status(self) -> dict[str, Any]:
        """Retourne les métadonnées de la grille horaire T1/T2 active (pour l'onglet Réglages)."""
        sched = self.load_schedule()
        wk_out = sched.outbound.get("weekday", [])
        return {
            "line": sched.line,
            "lines": list(sched.lines),
            "origin_stop": sched.origin_stop,
            "campus_stop": sched.campus_stop,
            "ride_minutes": sched.ride_minutes,
            "source": sched.source,
            "updated_at": sched.updated_at,
            "cache_active": self.cache_path.is_file(),
            "weekday_outbound_count": len(wk_out),
            "weekday_t1_outbound_count": sum(1 for d in wk_out if d.line == "T1"),
            "weekday_t2_outbound_count": sum(1 for d in wk_out if d.line == "T2"),
            "saturday_outbound_count": len(sched.outbound.get("saturday", [])),
            "sunday_outbound_count": len(sched.outbound.get("sunday", [])),
        }

    def _discover_gtfs_zip_url(self) -> str | None:
        resp = requests.get(
            TRANSVILLES_GTFS_DISCOVERY_URL,
            timeout=self._timeout_seconds,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        )
        resp.raise_for_status()
        datasets = resp.json()
        if not isinstance(datasets, list):
            return None

        for dataset in datasets:
            if not isinstance(dataset, dict):
                continue
            for res in dataset.get("resources", []):
                if not isinstance(res, dict):
                    continue
                fmt = str(res.get("format") or "").upper()
                url = str(res.get("original_url") or res.get("url") or "").strip()
                if fmt == "GTFS" and url:
                    return url
        return None

    def update_schedule_from_gtfs(self, *, gtfs_url: str | None = None) -> TransvillesScheduleData:
        """Télécharge les horaires officiels GTFS Transvilles et met à jour le cache local.

        En cas d'indisponibilité réseau ou d'échec de parsing GTFS, conserve ou écrit
        la grille officielle intégrée sans bloquer l'utilisatrice.
        """
        try:
            target_url = (gtfs_url or "").strip() or self._discover_gtfs_zip_url()
            if not target_url:
                raise TransvillesServiceError("Aucun flux GTFS Transvilles trouvé sur transport.data.gouv.fr.")

            resp = requests.get(
                target_url,
                timeout=self._timeout_seconds,
                headers={"User-Agent": DEFAULT_USER_AGENT},
            )
            resp.raise_for_status()
            parsed = parse_gtfs_zip_bytes(resp.content)
            self._save_cache_atomic(parsed)
            self._schedule = parsed
            logger.info(
                "Horaires Transvilles T1 mis à jour depuis GTFS (%d passages semaine).",
                len(parsed.outbound.get("weekday", [])),
            )
            return parsed
        except Exception as exc:
            logger.warning("Mise à jour GTFS Transvilles impossible (%s) — utilisation grille officielle intégrée.", exc)
            fallback = build_official_t1_schedule().model_copy(
                update={
                    "source": "official_builtin",
                    "updated_at": datetime.now(self._tz).isoformat(timespec="seconds"),
                }
            )
            self._save_cache_atomic(fallback)
            self._schedule = fallback
            return fallback

    @staticmethod
    def _day_type(target_date: date) -> DayType:
        wd = target_date.weekday()
        if wd == 5:
            return "saturday"
        if wd == 6:
            return "sunday"
        return "weekday"

    def find_best_outbound_trip(
        self,
        course_start_dt: datetime,
        *,
        walk_to_stop_min: int = DEFAULT_WALK_TO_STOP_MINUTES,
        campus_walk_min: int = DEFAULT_CAMPUS_WALK_MINUTES,
        grace_min: int = DEFAULT_GRACE_MINUTES,
        home_address: str = DEFAULT_HOME_ADDRESS,
        origin_stop: str | None = None,
        location: str | None = None,
        campus: str | None = None,
    ) -> TramTrip:
        """Trouve le dernier tram T1/T2 à l'arrêt de départ permettant d'arriver au bâtiment <= `course_start_dt + grace_min`."""
        sched = self.load_schedule()
        start_local = (
            course_start_dt.astimezone(self._tz)
            if course_start_dt.tzinfo is not None
            else course_start_dt.replace(tzinfo=self._tz)
        )
        day = start_local.date()
        dtype = self._day_type(day)
        eff_origin, origin_offset = resolve_origin_stop_offset(origin_stop or sched.origin_stop)
        arrival_stop, extra_ride_min = resolve_campus_stop(location, campus)
        base_ride_min = max(1, sched.ride_minutes - origin_offset)
        ride_min = base_ride_min + extra_ride_min

        deadline_insa = start_local + timedelta(minutes=max(0, grace_min))
        latest_stop_arrival = deadline_insa - timedelta(minutes=max(0, campus_walk_min))
        latest_tram_dep = latest_stop_arrival - timedelta(minutes=ride_min)

        departures = sched.outbound.get(dtype, [])
        chosen_dep: datetime | None = None
        chosen_line: TramLine = "T1"
        for dep in departures:
            h, m = divmod(_hhmm_to_minutes(dep.time), 60)
            cand = datetime.combine(day, time(h, m), tzinfo=self._tz) + timedelta(minutes=origin_offset)
            if cand <= latest_tram_dep:
                chosen_dep = cand
                chosen_line = dep.line
            else:
                break

        # Repli si cours extrêmement matinal avant le premier tram
        if chosen_dep is None:
            if departures:
                h, m = divmod(_hhmm_to_minutes(departures[0].time), 60)
                chosen_dep = datetime.combine(day, time(h, m), tzinfo=self._tz) + timedelta(minutes=origin_offset)
                chosen_line = departures[0].line
            else:
                chosen_dep = latest_tram_dep
                chosen_line = "T1"

        tram_arr = chosen_dep + timedelta(minutes=ride_min)
        leave_home = chosen_dep - timedelta(minutes=max(0, walk_to_stop_min))
        arrive_insa = tram_arr + timedelta(minutes=max(0, campus_walk_min))

        return TramTrip(
            direction="outbound",
            line=chosen_line,
            departure_stop=eff_origin,
            arrival_stop=arrival_stop,
            home_address=home_address,
            leave_origin_dt=leave_home,
            tram_departure_dt=chosen_dep,
            tram_arrival_dt=tram_arr,
            arrive_destination_dt=arrive_insa,
            walk_to_stop_minutes=max(0, walk_to_stop_min),
            wait_minutes=0,
            ride_minutes=ride_min,
            walk_from_stop_minutes=max(0, campus_walk_min),
            day_type=dtype,
            schedule_source=sched.source,
        )

    def find_best_return_trip(
        self,
        last_course_end_dt: datetime,
        *,
        walk_to_stop_min: int = DEFAULT_WALK_TO_STOP_MINUTES,
        campus_walk_min: int = DEFAULT_CAMPUS_WALK_MINUTES,
        home_address: str = DEFAULT_HOME_ADDRESS,
        origin_stop: str | None = None,
        location: str | None = None,
        campus: str | None = None,
    ) -> TramTrip:
        """Trouve le premier tram T1/T2 au départ de l'arrêt du bâtiment après la fin du dernier cours."""
        sched = self.load_schedule()
        end_local = (
            last_course_end_dt.astimezone(self._tz)
            if last_course_end_dt.tzinfo is not None
            else last_course_end_dt.replace(tzinfo=self._tz)
        )
        day = end_local.date()
        dtype = self._day_type(day)
        eff_origin, origin_offset = resolve_origin_stop_offset(origin_stop or sched.origin_stop)
        departure_stop, extra_ride_min = resolve_campus_stop(location, campus)
        base_ride_min = max(1, sched.ride_minutes - origin_offset)
        ride_min = base_ride_min + extra_ride_min

        earliest_at_stop = end_local + timedelta(minutes=max(0, campus_walk_min))
        departures = sched.inbound.get(dtype, [])

        chosen_dep: datetime | None = None
        chosen_line: TramLine = "T1"
        for dep in departures:
            h, m = divmod(_hhmm_to_minutes(dep.time), 60)
            cand_mont_houy = datetime.combine(day, time(h, m), tzinfo=self._tz)
            cand_at_stop = cand_mont_houy - timedelta(minutes=extra_ride_min)
            if cand_at_stop >= earliest_at_stop:
                chosen_dep = cand_at_stop
                chosen_line = dep.line
                break

        # Repli si fin de cours après le dernier tram du soir
        if chosen_dep is None:
            chosen_dep = earliest_at_stop + timedelta(minutes=10)
            chosen_line = "T1"

        wait_min = max(0, int((chosen_dep - earliest_at_stop).total_seconds() // 60))
        tram_arr = chosen_dep + timedelta(minutes=ride_min)
        arrive_home = tram_arr + timedelta(minutes=max(0, walk_to_stop_min))

        return TramTrip(
            direction="return",
            line=chosen_line,
            departure_stop=departure_stop,
            arrival_stop=eff_origin,
            home_address=home_address,
            leave_origin_dt=end_local,
            tram_departure_dt=chosen_dep,
            tram_arrival_dt=tram_arr,
            arrive_destination_dt=arrive_home,
            walk_to_stop_minutes=max(0, campus_walk_min),
            wait_minutes=wait_min,
            ride_minutes=ride_min,
            walk_from_stop_minutes=max(0, walk_to_stop_min),
            day_type=dtype,
            schedule_source=sched.source,
        )
