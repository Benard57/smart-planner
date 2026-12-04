"""Service horaire officiel de la ligne de tramway T1 Transvilles (Valenciennes).

Modélise les passages réels entre :
- **Nungesser** (à 9 min à pied du 14 rue Jean Bernier, Valenciennes)
- **Campus Mont Houy** (à 4 min à pied des bâtiments INSA Hauts-de-France :
  Claudin Le Jeune, Abel de Pujol, Carpeaux)

Durée de rame officielle : **9 minutes** entre Nungesser et Campus Mont Houy.
Fréquences officielles intégrées :
- Semaine (lun–ven) : toutes les **10 min** de 07h00 à 20h00 (`:04, :14, :24, :34, :44, :54`
  sens aller → arrivée `:13, :23, :33, :43, :53, :03`), et toutes les **20–30 min** tôt le
  matin et tard le soir.
- Samedi : toutes les **20 min** en journée, **30 min** le soir.
- Dimanche : toutes les **30 min** toute la journée.

Prend en charge une mise à jour depuis les données publiques GTFS Transvilles
(`transport.data.gouv.fr`) stockées dans `%LOCALAPPDATA%\\SmartPlanner\\cache\\transvilles_t1_schedule.json`.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import unicodedata
import zipfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import requests
from pydantic import BaseModel, Field

from src.paths import get_cache_dir

logger = logging.getLogger("smartplanner.transvilles")

TRANSVILLES_GTFS_DISCOVERY_URL = "https://transport.data.gouv.fr/api/datasets?q=transvilles"
TRANSVILLES_CACHE_FILENAME = "transvilles_t1_schedule.json"
DEFAULT_HTTP_TIMEOUT_SECONDS = 20
DEFAULT_USER_AGENT = "SmartPlanner/0.1 (+https://github.com/Benard57/smart-planner)"

ORIGIN_STOP_NAME = "Nungesser"
CAMPUS_STOP_NAME = "Campus Mont Houy"
DEFAULT_HOME_ADDRESS = "14 rue Jean Bernier, Valenciennes"
OFFICIAL_T1_RIDE_MINUTES = 9
DEFAULT_WALK_TO_STOP_MINUTES = 9
DEFAULT_CAMPUS_WALK_MINUTES = 4
DEFAULT_GRACE_MINUTES = 5

DayType = Literal["weekday", "saturday", "sunday"]


class TransvillesServiceError(Exception):
    """Erreur métier lors du chargement ou de la mise à jour GTFS Transvilles T1."""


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
    """Grille horaire structurée de la ligne T1 persistée dans `transvilles_t1_schedule.json`."""

    line: str = "T1"
    origin_stop: str = ORIGIN_STOP_NAME
    campus_stop: str = CAMPUS_STOP_NAME
    ride_minutes: int = OFFICIAL_T1_RIDE_MINUTES
    source: str = "official_builtin"
    updated_at: str = ""
    outbound: dict[DayType, list[str]] = Field(default_factory=dict)
    inbound: dict[DayType, list[str]] = Field(default_factory=dict)


def _minutes_to_hhmm(total_minutes: int) -> str:
    h, m = divmod(total_minutes % (24 * 60), 60)
    return f"{h:02d}:{m:02d}"


def _hhmm_to_minutes(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _generate_regular_departures(start_min: int, end_min: int, step: int) -> list[str]:
    return [_minutes_to_hhmm(m) for m in range(start_min, end_min + 1, step)]


def build_official_t1_schedule() -> TransvillesScheduleData:
    """Construit la grille horaire officielle intégrée de la ligne T1 Transvilles.

    - Sens aller (Denain / Anzin → Famars Université) à **Nungesser** :
      - Semaine : 05h44–06h44 (20 min), 06h54–20h04 (**10 min** : `:04, :14, :24, :34, :44, :54`),
        20h24–22h54 (20–30 min).
      - Samedi : 06h14–20h14 (**20 min**), 20h44–22h44 (**30 min**).
      - Dimanche : 07h14–22h14 (**30 min**).
    - Sens retour (Famars Université → Anzin / Denain) à **Campus Mont Houy** :
      - Semaine : 05h42–06h42 (20 min), 06h52–20h02 (**10 min** : `:02, :12, :22, :32, :42, :52`),
        20h22–22h52 (20–30 min).
      - Samedi : 06h12–20h12 (**20 min**), 20h42–22h42 (**30 min**).
      - Dimanche : 07h12–22h12 (**30 min**).
    """
    # Aller : Nungesser -> Campus Mont Houy (9 min)
    out_weekday = sorted(
        set(
            _generate_regular_departures(5 * 60 + 44, 6 * 60 + 44, 20)
            + _generate_regular_departures(6 * 60 + 54, 20 * 60 + 4, 10)
            + _generate_regular_departures(20 * 60 + 24, 21 * 60 + 4, 20)
            + _generate_regular_departures(21 * 60 + 24, 22 * 60 + 54, 30)
        )
    )
    out_saturday = sorted(
        set(
            _generate_regular_departures(6 * 60 + 14, 20 * 60 + 14, 20)
            + _generate_regular_departures(20 * 60 + 44, 22 * 60 + 44, 30)
        )
    )
    out_sunday = _generate_regular_departures(7 * 60 + 14, 22 * 60 + 14, 30)

    # Retour : Campus Mont Houy -> Nungesser (9 min)
    in_weekday = sorted(
        set(
            _generate_regular_departures(5 * 60 + 42, 6 * 60 + 42, 20)
            + _generate_regular_departures(6 * 60 + 52, 20 * 60 + 2, 10)
            + _generate_regular_departures(20 * 60 + 22, 21 * 60 + 2, 20)
            + _generate_regular_departures(21 * 60 + 22, 22 * 60 + 52, 30)
        )
    )
    in_saturday = sorted(
        set(
            _generate_regular_departures(6 * 60 + 12, 20 * 60 + 12, 20)
            + _generate_regular_departures(20 * 60 + 42, 22 * 60 + 42, 30)
        )
    )
    in_sunday = _generate_regular_departures(7 * 60 + 12, 22 * 60 + 12, 30)

    return TransvillesScheduleData(
        line="T1",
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
    """Extrait les horaires réels de la ligne T1 (Nungesser ↔ Campus Mont Houy) d'une archive GTFS."""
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

    # 1. Identifier la route T1
    t1_route_ids: set[str] = set()
    for row in _read_csv("routes.txt"):
        short_name = _normalize_ascii(row.get("route_short_name", ""))
        long_name = _normalize_ascii(row.get("route_long_name", ""))
        if short_name == "t1" or "tram t1" in long_name or "ligne t1" in long_name:
            rid = (row.get("route_id") or "").strip()
            if rid:
                t1_route_ids.add(rid)

    if not t1_route_ids:
        raise TransvillesServiceError("Ligne T1 introuvable dans routes.txt du GTFS Transvilles.")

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
        if "mont houy" in sname or "campus mont houy" in sname or "universite" in sname and "famars" not in sname:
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

    # 4. Associer les trips T1 à leur service_id
    t1_trips: dict[str, set[DayType]] = {}
    for row in _read_csv("trips.txt"):
        if (row.get("route_id") or "").strip() not in t1_route_ids:
            continue
        tid = (row.get("trip_id") or "").strip()
        svid = (row.get("service_id") or "").strip()
        if not tid:
            continue
        t1_trips[tid] = service_day_types.get(svid, {"weekday"})

    # 5. Parcourir stop_times.txt pour relier Nungesser <-> Campus Mont Houy par trip
    trip_stops: dict[str, dict[str, tuple[int, int]]] = {}
    target_stops = nungesser_ids | mont_houy_ids
    for row in _read_csv("stop_times.txt"):
        tid = (row.get("trip_id") or "").strip()
        if tid not in t1_trips:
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

    outbound_sets: dict[DayType, set[str]] = {"weekday": set(), "saturday": set(), "sunday": set()}
    inbound_sets: dict[DayType, set[str]] = {"weekday": set(), "saturday": set(), "sunday": set()}
    ride_samples: list[int] = []

    for tid, stops_map in trip_stops.items():
        if "nungesser" not in stops_map or "mont_houy" not in stops_map:
            continue
        n_seq, n_min = stops_map["nungesser"]
        m_seq, m_min = stops_map["mont_houy"]
        dtypes = t1_trips[tid]

        if n_seq < m_seq and m_min > n_min:
            ride_samples.append(m_min - n_min)
            for dt in dtypes:
                outbound_sets[dt].add(_minutes_to_hhmm(n_min))
        elif m_seq < n_seq and n_min > m_min:
            ride_samples.append(n_min - m_min)
            for dt in dtypes:
                inbound_sets[dt].add(_minutes_to_hhmm(m_min))

    if not any(outbound_sets.values()) and not any(inbound_sets.values()):
        raise TransvillesServiceError("Aucun passage T1 entre Nungesser et Campus Mont Houy trouvé dans le GTFS.")

    builtin = build_official_t1_schedule()
    ride_min = round(sum(ride_samples) / len(ride_samples)) if ride_samples else OFFICIAL_T1_RIDE_MINUTES
    ride_min = max(5, min(20, int(ride_min)))

    return TransvillesScheduleData(
        line="T1",
        origin_stop=ORIGIN_STOP_NAME,
        campus_stop=CAMPUS_STOP_NAME,
        ride_minutes=ride_min,
        source="gtfs_transvilles",
        updated_at=datetime.now(ZoneInfo("Europe/Paris")).isoformat(timespec="seconds"),
        outbound={
            dt: sorted(outbound_sets[dt]) if outbound_sets[dt] else builtin.outbound[dt]
            for dt in ("weekday", "saturday", "sunday")
        },
        inbound={
            dt: sorted(inbound_sets[dt]) if inbound_sets[dt] else builtin.inbound[dt]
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
        """Retourne les métadonnées de la grille horaire T1 active (pour l'onglet Réglages)."""
        sched = self.load_schedule()
        return {
            "line": sched.line,
            "origin_stop": sched.origin_stop,
            "campus_stop": sched.campus_stop,
            "ride_minutes": sched.ride_minutes,
            "source": sched.source,
            "updated_at": sched.updated_at,
            "cache_active": self.cache_path.is_file(),
            "weekday_outbound_count": len(sched.outbound.get("weekday", [])),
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
    ) -> TramTrip:
        """Trouve le dernier tram T1 à Nungesser permettant d'arriver à l'INSA <= `course_start_dt + grace_min`."""
        sched = self.load_schedule()
        start_local = (
            course_start_dt.astimezone(self._tz)
            if course_start_dt.tzinfo is not None
            else course_start_dt.replace(tzinfo=self._tz)
        )
        day = start_local.date()
        dtype = self._day_type(day)
        ride_min = sched.ride_minutes

        deadline_insa = start_local + timedelta(minutes=max(0, grace_min))
        latest_stop_arrival = deadline_insa - timedelta(minutes=max(0, campus_walk_min))
        latest_tram_dep = latest_stop_arrival - timedelta(minutes=ride_min)

        departures = sched.outbound.get(dtype, [])
        chosen_dep: datetime | None = None
        for hhmm in departures:
            h, m = divmod(_hhmm_to_minutes(hhmm), 60)
            cand = datetime.combine(day, time(h, m), tzinfo=self._tz)
            if cand <= latest_tram_dep:
                chosen_dep = cand
            else:
                break

        # Repli si cours extrêmement matinal avant le premier tram
        if chosen_dep is None:
            if departures:
                h, m = divmod(_hhmm_to_minutes(departures[0]), 60)
                chosen_dep = datetime.combine(day, time(h, m), tzinfo=self._tz)
            else:
                chosen_dep = latest_tram_dep

        tram_arr = chosen_dep + timedelta(minutes=ride_min)
        leave_home = chosen_dep - timedelta(minutes=max(0, walk_to_stop_min))
        arrive_insa = tram_arr + timedelta(minutes=max(0, campus_walk_min))

        return TramTrip(
            direction="outbound",
            line=sched.line,
            departure_stop=sched.origin_stop,
            arrival_stop=sched.campus_stop,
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
    ) -> TramTrip:
        """Trouve le premier tram T1 au départ de Campus Mont Houy après la fin du dernier cours."""
        sched = self.load_schedule()
        end_local = (
            last_course_end_dt.astimezone(self._tz)
            if last_course_end_dt.tzinfo is not None
            else last_course_end_dt.replace(tzinfo=self._tz)
        )
        day = end_local.date()
        dtype = self._day_type(day)
        ride_min = sched.ride_minutes

        earliest_at_stop = end_local + timedelta(minutes=max(0, campus_walk_min))
        departures = sched.inbound.get(dtype, [])

        chosen_dep: datetime | None = None
        for hhmm in departures:
            h, m = divmod(_hhmm_to_minutes(hhmm), 60)
            cand = datetime.combine(day, time(h, m), tzinfo=self._tz)
            if cand >= earliest_at_stop:
                chosen_dep = cand
                break

        # Repli si fin de cours après le dernier tram du soir
        if chosen_dep is None:
            chosen_dep = earliest_at_stop + timedelta(minutes=10)

        wait_min = max(0, int((chosen_dep - earliest_at_stop).total_seconds() // 60))
        tram_arr = chosen_dep + timedelta(minutes=ride_min)
        arrive_home = tram_arr + timedelta(minutes=max(0, walk_to_stop_min))

        return TramTrip(
            direction="return",
            line=sched.line,
            departure_stop=sched.campus_stop,
            arrival_stop=sched.origin_stop,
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
