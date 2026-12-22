"""Tests unitaires du moteur horaire officiel Transvilles T1 (Nungesser ↔ Campus Mont Houy INSA)."""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.core.scheduler import build_constraint_blocks
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintKind,
    CourseType,
    EventSource,
)
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.services.transvilles_service import (
    TransvillesT1Service,
    build_official_t1_schedule,
    parse_gtfs_zip_bytes,
    resolve_campus_stop,
)
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def _make_sample_gtfs_zip() -> bytes:
    """Construit une archive GTFS Transvilles réaliste en mémoire pour la ligne T1."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "routes.txt",
            "route_id,route_short_name,route_long_name,route_type\n"
            "R_T1,T1,Tramway T1 Denain - Famars Université,0\n"
            "R_T2,T2,Tramway T2 Valenciennes - Vieux-Condé,0\n",
        )
        zf.writestr(
            "stops.txt",
            "stop_id,stop_name\n"
            "ST_NUNG,Nungesser\n"
            "ST_VOSGES,Vosges\n"
            "ST_MHOUY,Campus Mont Houy\n"
            "ST_OTHER,Gare de Valenciennes\n",
        )
        zf.writestr(
            "calendar.txt",
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            "SVC_WK,1,1,1,1,1,0,0,20260101,20261231\n"
            "SVC_SAT,0,0,0,0,0,1,0,20260101,20261231\n"
            "SVC_SUN,0,0,0,0,0,0,1,20260101,20261231\n",
        )
        zf.writestr(
            "trips.txt",
            "route_id,service_id,trip_id,direction_id\n"
            "R_T1,SVC_WK,TR_OUT_1,0\n"
            "R_T1,SVC_WK,TR_OUT_2,0\n"
            "R_T1,SVC_WK,TR_IN_1,1\n"
            "R_T1,SVC_SAT,TR_SAT_1,0\n"
            "R_T1,SVC_SUN,TR_SUN_1,0\n"
            "R_T2,SVC_WK,TR_T2_UNIV,0\n"
            "R_T2,SVC_WK,TR_T2_VOSGES,0\n",
        )
        zf.writestr(
            "stop_times.txt",
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "TR_OUT_1,07:45:00,07:45:00,ST_NUNG,10\n"
            "TR_OUT_1,07:54:00,07:54:00,ST_MHOUY,16\n"
            "TR_OUT_2,10:05:00,10:05:00,ST_NUNG,10\n"
            "TR_OUT_2,10:14:00,10:14:00,ST_MHOUY,16\n"
            "TR_IN_1,17:41:00,17:41:00,ST_MHOUY,4\n"
            "TR_IN_1,17:50:00,17:50:00,ST_NUNG,10\n"
            "TR_SAT_1,07:36:00,07:36:00,ST_NUNG,10\n"
            "TR_SAT_1,07:45:00,07:45:00,ST_MHOUY,16\n"
            "TR_SUN_1,09:46:00,09:46:00,ST_NUNG,10\n"
            "TR_SUN_1,09:55:00,09:55:00,ST_MHOUY,16\n"
            # Rame T2 prolongée jusqu'à Famars Université (passe par Nungesser ET Campus Mont Houy)
            "TR_T2_UNIV,07:50:00,07:50:00,ST_NUNG,10\n"
            "TR_T2_UNIV,07:59:00,07:59:00,ST_MHOUY,16\n"
            # Rame T2 limitée au terminus Vosges (ne dessert PAS Campus Mont Houy -> doit être ignorée)
            "TR_T2_VOSGES,07:51:00,07:51:00,ST_NUNG,10\n"
            "TR_T2_VOSGES,07:56:00,07:56:00,ST_VOSGES,14\n",
        )
    return buf.getvalue()


def test_transvilles_t1_t2_outbound_weekday_08h00_picks_t2_renfort(tmp_path: Path) -> None:
    """Cours en semaine à 08:00 (tolérance 5 min → arrivée INSA <= 08:05) :
    Le renfort Tram T2 07:49 Nungesser → 07:58 Mont Houy est plus optimal que le T1 de 07:44."""
    service = TransvillesT1Service(data_dir=tmp_path)
    # Vendredi 4 décembre 2026, 08:00
    trip = service.find_best_outbound_trip(_dt(2026, 12, 4, 8, 0))

    assert trip.direction == "outbound"
    assert trip.line == "T2"
    assert trip.day_type == "weekday"
    assert trip.ride_minutes == 9
    assert trip.leave_origin_dt == _dt(2026, 12, 4, 7, 40)
    assert trip.home_departure_dt == _dt(2026, 12, 4, 7, 40)
    assert trip.tram_departure_dt == _dt(2026, 12, 4, 7, 49)
    assert trip.tram_arrival_dt == _dt(2026, 12, 4, 7, 58)
    assert trip.arrive_destination_dt == _dt(2026, 12, 4, 8, 2)
    assert trip.arrive_destination_dt <= _dt(2026, 12, 4, 8, 5)
    assert trip.tram_label == "Tram T2 (07:49 Nungesser → 07:58 Mont Houy)"
    assert trip.total_minutes == 22

    # Sans tolérance (grace_min=0 -> arrivée INSA <= 08:00 -> Nungesser <= 07:47) :
    # le T2 de 07:49 arrive trop tard (08:02), donc le moteur sélectionne le T1 de 07:44 !
    strict_trip = service.find_best_outbound_trip(_dt(2026, 12, 4, 8, 0), grace_min=0)
    assert strict_trip.line == "T1"
    assert strict_trip.tram_departure_dt == _dt(2026, 12, 4, 7, 44)
    assert strict_trip.tram_label == "Tram T1 (07:44 Nungesser → 07:53 Mont Houy)"


def test_transvilles_t1_outbound_weekday_10h15(tmp_path: Path) -> None:
    """Cours en semaine à 10:15 (tolérance 5 min → arrivée INSA <= 10:20) :
    Tram T1 10:04 Nungesser → 10:13 Mont Houy, départ domicile 09:55, arrivée INSA 10:17."""
    service = TransvillesT1Service(data_dir=tmp_path)
    # Lundi 7 décembre 2026, 10:15
    trip = service.find_best_outbound_trip(_dt(2026, 12, 7, 10, 15))

    assert trip.day_type == "weekday"
    assert trip.leave_origin_dt == _dt(2026, 12, 7, 9, 55)
    assert trip.tram_departure_dt == _dt(2026, 12, 7, 10, 4)
    assert trip.tram_arrival_dt == _dt(2026, 12, 7, 10, 13)
    assert trip.arrive_destination_dt == _dt(2026, 12, 7, 10, 17)
    assert trip.arrive_destination_dt <= _dt(2026, 12, 7, 10, 20)
    assert trip.tram_label == "Tram T1 (10:04 Nungesser → 10:13 Mont Houy)"

    # Avec tolérance 0 min (arrivée INSA <= 10:15 → Nungesser <= 10:02) : bascule sur le tram de 09:54
    strict_trip = service.find_best_outbound_trip(_dt(2026, 12, 7, 10, 15), grace_min=0)
    assert strict_trip.tram_departure_dt == _dt(2026, 12, 7, 9, 54)
    assert strict_trip.arrive_destination_dt == _dt(2026, 12, 7, 10, 7)


def test_transvilles_t1_outbound_weekend_saturday_and_sunday(tmp_path: Path) -> None:
    """Week-end : cadence 20 min le samedi et 30 min le dimanche."""
    service = TransvillesT1Service(data_dir=tmp_path)

    # Samedi 5 décembre 2026, cours à 08:00 (passages 07:14, 07:34, 07:54)
    sat_trip = service.find_best_outbound_trip(_dt(2026, 12, 5, 8, 0))
    assert sat_trip.day_type == "saturday"
    assert sat_trip.leave_origin_dt == _dt(2026, 12, 5, 7, 25)
    assert sat_trip.tram_departure_dt == _dt(2026, 12, 5, 7, 34)
    assert sat_trip.tram_arrival_dt == _dt(2026, 12, 5, 7, 43)
    assert sat_trip.arrive_destination_dt == _dt(2026, 12, 5, 7, 47)
    assert sat_trip.tram_label == "Tram T1 (07:34 Nungesser → 07:43 Mont Houy)"

    # Dimanche 6 décembre 2026, cours à 10:15 (passages 09:14, 09:44, 10:14)
    sun_trip = service.find_best_outbound_trip(_dt(2026, 12, 6, 10, 15))
    assert sun_trip.day_type == "sunday"
    assert sun_trip.leave_origin_dt == _dt(2026, 12, 6, 9, 35)
    assert sun_trip.tram_departure_dt == _dt(2026, 12, 6, 9, 44)
    assert sun_trip.tram_arrival_dt == _dt(2026, 12, 6, 9, 53)
    assert sun_trip.arrive_destination_dt == _dt(2026, 12, 6, 9, 57)
    assert sun_trip.tram_label == "Tram T1 (09:44 Nungesser → 09:53 Mont Houy)"


def test_transvilles_t1_return_trip_weekday_and_sunday(tmp_path: Path) -> None:
    """Retour depuis Campus Mont Houy vers Domicile (4 min marche + attente + 9 min tram + 9 min marche)."""
    service = TransvillesT1Service(data_dir=tmp_path)

    # Semaine pointe 17:30 : à l'arrêt 17:34 -> renfort Tram T2 17:37 -> Nungesser 17:46 -> domicile 17:55 (3 min attente)
    wk_ret = service.find_best_return_trip(_dt(2026, 12, 4, 17, 30))
    assert wk_ret.direction == "return"
    assert wk_ret.line == "T2"
    assert wk_ret.day_type == "weekday"
    assert wk_ret.leave_origin_dt == _dt(2026, 12, 4, 17, 30)
    assert wk_ret.tram_departure_dt == _dt(2026, 12, 4, 17, 37)
    assert wk_ret.tram_arrival_dt == _dt(2026, 12, 4, 17, 46)
    assert wk_ret.arrive_destination_dt == _dt(2026, 12, 4, 17, 55)
    assert wk_ret.wait_minutes == 3
    assert wk_ret.tram_label == "Tram T2 (17:37 Mont Houy → 17:46 Nungesser)"

    # Dimanche : sortie à 16:00 -> à l'arrêt 16:04 -> tram T1 16:12 -> Nungesser 16:21 -> domicile 16:30
    sun_ret = service.find_best_return_trip(_dt(2026, 12, 6, 16, 0))
    assert sun_ret.line == "T1"
    assert sun_ret.day_type == "sunday"
    assert sun_ret.tram_departure_dt == _dt(2026, 12, 6, 16, 12)
    assert sun_ret.arrive_destination_dt == _dt(2026, 12, 6, 16, 30)


def test_parse_gtfs_zip_includes_t2_universite_and_ignores_t2_vosges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_zip = _make_sample_gtfs_zip()
    parsed = parse_gtfs_zip_bytes(raw_zip)

    assert parsed.source == "gtfs_transvilles"
    assert parsed.ride_minutes == 9
    assert parsed.lines == ["T1", "T2"]
    # La rame T2 prolongée Université (07:50) est incluse, mais la rame T2 terminus Vosges (07:51) est ignorée !
    assert [(d.time, d.line) for d in parsed.outbound["weekday"]] == [
        ("07:45", "T1"),
        ("07:50", "T2"),
        ("10:05", "T1"),
    ]
    assert [(d.time, d.line) for d in parsed.outbound["saturday"]] == [("07:36", "T1")]
    assert [(d.time, d.line) for d in parsed.outbound["sunday"]] == [("09:46", "T1")]
    assert [(d.time, d.line) for d in parsed.inbound["weekday"]] == [("17:41", "T1")]

    # Mise à jour réseau simulée -> écriture dans cache/transvilles_t1_schedule.json
    def fake_get(url: str, **_kwargs):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "api/datasets" in url:
            resp.json.return_value = [
                {"resources": [{"format": "GTFS", "original_url": "https://example.org/transvilles.zip"}]}
            ]
        else:
            resp.content = raw_zip
        return resp

    monkeypatch.setattr("src.services.transvilles_service.requests.get", fake_get)

    service = TransvillesT1Service(data_dir=tmp_path)
    updated = service.update_schedule_from_gtfs()
    assert updated.source == "gtfs_transvilles"
    assert service.cache_path.is_file()
    assert service.cache_path.name == "transvilles_t1_schedule.json"

    # Rechargement depuis le cache JSON : pour un cours à 08:00, la rame T2 (07:50) bat la T1 (07:45)
    # et la rame T2 Vosges (07:51) a bien été filtrée !
    reloaded_service = TransvillesT1Service(data_dir=tmp_path)
    trip = reloaded_service.find_best_outbound_trip(_dt(2026, 12, 4, 8, 0))
    assert trip.schedule_source == "gtfs_transvilles"
    assert trip.line == "T2"
    assert trip.tram_departure_dt == _dt(2026, 12, 4, 7, 50)
    assert trip.tram_arrival_dt == _dt(2026, 12, 4, 7, 59)
    assert trip.tram_label == "Tram T2 (07:50 Nungesser → 07:59 Mont Houy)"

    # Repli propre sur la grille officielle intégrée en cas de panne réseau
    def failing_get(*_args, **_kwargs):
        raise OSError("Pas de connexion Internet")

    monkeypatch.setattr("src.services.transvilles_service.requests.get", failing_get)
    offline_service = TransvillesT1Service(data_dir=tmp_path / "offline")
    fallback = offline_service.update_schedule_from_gtfs()
    assert fallback.source == "official_builtin"
    assert offline_service.cache_path.is_file()
    assert len(fallback.outbound["weekday"]) == len(build_official_t1_schedule().outbound["weekday"])


def test_scheduler_and_bridge_expose_exact_t1_trip_and_update_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AppConfig()
    cfg.transport.home_city = "Valenciennes"
    cfg.transport.nearest_tram_stop = "Nungesser"
    cfg.transport.walk_to_tram_minutes = 9
    cfg.transport.campus_walk_minutes = 4
    service = TransvillesT1Service(data_dir=tmp_path)

    # Cours à 10:15 -> 12:15 en semaine à Claudin Le Jeune 2 -> arrêt Moriamez Recherche (11 min de rame)
    course = CalendarEvent(
        title="SYSTÈMES EMBARQUÉS",
        start=_dt(2026, 12, 7, 10, 15),
        end=_dt(2026, 12, 7, 12, 15),
        source=EventSource.ICS_TIMETABLE,
        campus="Claudin Le Jeune 2",
        course_type=CourseType.CM,
    )
    blocks = build_constraint_blocks(
        events=[course],
        window_start=_dt(2026, 12, 7, 0, 0),
        window_end=_dt(2026, 12, 8, 0, 0),
        config=cfg,
        transvilles_service=service,
    )
    commutes = [b for b in blocks if b.constraint_kind == ConstraintKind.COMMUTE]
    assert len(commutes) == 2
    assert commutes[0].title == "Trajet aller · Tram T1 (10:04 Nungesser → 10:15 Moriamez Recherche)"
    assert commutes[0].start == _dt(2026, 12, 7, 9, 55)
    assert commutes[0].end == _dt(2026, 12, 7, 10, 19)
    assert commutes[1].title == "Trajet retour · Tram T1 (12:20 Moriamez Recherche → 12:31 Nungesser)"
    assert commutes[1].start == _dt(2026, 12, 7, 12, 15)
    assert commutes[1].end == _dt(2026, 12, 7, 12, 40)

    # Endpoint Bridge update_transvilles_schedule()
    raw_zip = _make_sample_gtfs_zip()

    def fake_get(url: str, **_kwargs):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "api/datasets" in url:
            resp.json.return_value = [
                {"resources": [{"format": "GTFS", "original_url": "https://example.org/transvilles.zip"}]}
            ]
        else:
            resp.content = raw_zip
        return resp

    monkeypatch.setattr("src.services.transvilles_service.requests.get", fake_get)

    data_dir = tmp_path / "bridge_appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []
    fake_gemini = MagicMock(spec=GeminiSchedulerService)

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=fake_gemini,
        transvilles_service=TransvillesT1Service(data_dir=data_dir),
    )

    resp = bridge.update_transvilles_schedule()
    assert resp["ok"] is True
    assert resp["data"]["transvilles_status"]["source"] == "gtfs_transvilles"
    assert resp["data"]["transvilles_status"]["cache_active"] is True


def test_campus_stop_mapping_and_9min_walk_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vérifie le mapping des 3 arrêts campus (Mont Houy / Moriamez Recherche / Université)
    et la migration automatique de 5 min (Saint-Waast) -> 9 min (Nungesser)."""
    assert resolve_campus_stop("CLJ2-AMPHI") == ("Moriamez Recherche", 2)
    assert resolve_campus_stop("AB2-014 E (ABEL DE PUJOL2)") == ("Moriamez Recherche", 2)
    assert resolve_campus_stop("AB1-206 S") == ("Moriamez Recherche", 2)
    assert resolve_campus_stop("AB3-LABO (ABEL DE PUJOL 3)") == ("Université", 3)
    assert resolve_campus_stop("CARPEAUX - SALLE 102") == ("Campus Mont Houy", 0)
    assert resolve_campus_stop("MABUSE - TP2") == ("Campus Mont Houy", 0)
    assert resolve_campus_stop("Louise d'Épinay - S01") == ("Campus Mont Houy", 0)

    service = TransvillesT1Service(data_dir=tmp_path)

    # AB2-014 à 08:00 -> Moriamez Recherche (11 min de rame), Tram T2 07:49 -> 08:00, départ domicile 07:40 (9 min)
    trip_ab2 = service.find_best_outbound_trip(
        _dt(2026, 12, 4, 8, 0),
        location="AB2-014 E (ABEL DE PUJOL2)",
    )
    assert trip_ab2.line == "T2"
    assert trip_ab2.arrival_stop == "Moriamez Recherche"
    assert trip_ab2.ride_minutes == 11
    assert trip_ab2.home_departure_dt == _dt(2026, 12, 4, 7, 40)
    assert trip_ab2.tram_departure_dt == _dt(2026, 12, 4, 7, 49)
    assert trip_ab2.tram_arrival_dt == _dt(2026, 12, 4, 8, 0)
    assert trip_ab2.tram_label == "Tram T2 (07:49 Nungesser → 08:00 Moriamez Recherche)"

    # AB3 à 08:00 -> Université (12 min de rame), Tram T2 07:49 -> 08:01, départ domicile 07:40
    trip_ab3 = service.find_best_outbound_trip(
        _dt(2026, 12, 4, 8, 0),
        location="AB3-105",
        campus="Abel de Pujol 3",
    )
    assert trip_ab3.arrival_stop == "Université"
    assert trip_ab3.ride_minutes == 12
    assert trip_ab3.home_departure_dt == _dt(2026, 12, 4, 7, 40)
    assert trip_ab3.tram_arrival_dt == _dt(2026, 12, 4, 8, 1)
    assert trip_ab3.tram_label == "Tram T2 (07:49 Nungesser → 08:01 Université)"

    # Carpeaux à 08:00 -> Campus Mont Houy (9 min de rame), Tram T2 07:49 -> 07:58, départ domicile 07:40
    trip_carp = service.find_best_outbound_trip(
        _dt(2026, 12, 4, 8, 0),
        location="CARPEAUX - AMPHI",
        campus="Carpeaux",
    )
    assert trip_carp.arrival_stop == "Campus Mont Houy"
    assert trip_carp.ride_minutes == 9
    assert trip_carp.home_departure_dt == _dt(2026, 12, 4, 7, 40)
    assert trip_carp.tram_label == "Tram T2 (07:49 Nungesser → 07:58 Mont Houy)"

    # Vérifie que ConfigManager ne modifie pas silencieusement un arrêt ou temps de marche configuré
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    import json

    legacy_dir = tmp_path / "legacy_walk"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "config.json").write_text(
        json.dumps(
            {
                "transport": {
                    "enabled": True,
                    "home_address": "10 Rue Exemple, Lyon",
                    "nearest_tram_stop": "Bellecour",
                    "walk_to_tram_minutes": 6,
                }
            }
        ),
        encoding="utf-8",
    )
    loaded_cfg = ConfigManager(data_dir=legacy_dir, env_path=tmp_path / "missing.env").load()
    assert loaded_cfg.transport.walk_to_tram_minutes == 6
    assert loaded_cfg.transport.nearest_tram_stop == "Bellecour"
