"""Tests unitaires : lieux nommés du profil, réveil adaptatif, origine sport, travel_minutes et rétrocompatibilité."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import requests

from src.config_manager import ConfigManager
from src.core.scheduler import (
    build_constraint_blocks,
    build_dynamic_rule_events,
    compute_effective_wake_time,
    estimate_home_work_travel_minutes,
    estimate_sport_travel_minutes,
    resolve_sport_origin,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintKind,
    ConstraintsConfig,
    CourseType,
    DynamicAnchorMode,
    DynamicRecurringRule,
    EventSource,
    PlaceLocation,
    ProfilePlaces,
    TransportConfig,
)
from src.profiles import build_profile_config
from src.services.location_transport_service import (
    DEFAULT_TRAVEL_FALLBACK_MINUTES,
    clear_travel_minutes_cache,
    resolve_maps_proxy_url,
    travel_minutes,
)
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=PARIS)


# ---------------------------------------------------------------------------
# 1. Lieux nommés du profil (`home`, `work_or_school`, `gym`)
# ---------------------------------------------------------------------------


def test_blank_profile_has_empty_places_and_no_personal_defaults() -> None:
    cfg = build_profile_config("nouvel-utilisateur")
    assert cfg.places.home.address == ""
    assert cfg.places.home.city == ""
    assert cfg.places.work_or_school.address == ""
    assert cfg.places.gym.address == ""
    assert cfg.school_or_workplace == ""
    assert cfg.transport.home_address == ""
    assert cfg.transport.home_city == ""
    assert cfg.dynamic_rules == []
    assert cfg.routines == []


def test_places_save_and_edit_via_bridge_in_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Empêche tout appel réseau BAN/Overpass pendant le test
    monkeypatch.setattr(
        "src.ui.bridge.resolve_local_transport",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    bridge = SmartPlannerBridge(data_dir=tmp_path)

    create_res = bridge.create_profile(
        {
            "name": "Alex",
            "address": "10 Rue de la République, Lyon",
            "school_or_workplace": "Université Lyon 1",
            "gym_address": "Basic-Fit Part-Dieu, Lyon",
            "commute_mode": "transit",
            "bedtime_target": "23:30",
            "wake_target": "08:30",
            "morning_prep_minutes": 30,
        }
    )
    assert create_res["ok"] is True
    cfg_data = create_res["data"]["config"]
    assert cfg_data["places"]["home"]["address"] == "10 Rue de la République, Lyon"
    assert cfg_data["places"]["work_or_school"]["address"] == "Université Lyon 1"
    assert cfg_data["places"]["gym"]["address"] == "Basic-Fit Part-Dieu, Lyon"
    assert cfg_data["constraints"]["bedtime_target"] == "23:30"
    assert cfg_data["constraints"]["wake_target"] == "08:30"
    assert cfg_data["constraints"]["morning_prep_minutes"] == 30

    # Édition des lieux via save_settings
    save_res = bridge.save_settings(
        {
            "places": {
                "home": {"address": "25 Cours Lafayette, Lyon", "city": "Lyon"},
                "work_or_school": {"address": "Campus La Doua, Villeurbanne"},
                "gym": {"address": "Fitness Park Bellecour"},
            },
            "constraints": {
                "bedtime_target": "23:00",
                "wake_target": "08:00",
                "morning_prep_minutes": 40,
            },
        }
    )
    assert save_res["ok"] is True
    updated = save_res["data"]["config"]
    assert updated["places"]["home"]["address"] == "25 Cours Lafayette, Lyon"
    assert updated["places"]["home"]["city"] == "Lyon"
    assert updated["transport"]["home_address"] == "25 Cours Lafayette, Lyon"
    assert updated["places"]["work_or_school"]["address"] == "Campus La Doua, Villeurbanne"
    assert updated["school_or_workplace"] == "Campus La Doua, Villeurbanne"
    assert updated["places"]["gym"]["address"] == "Fitness Park Bellecour"
    assert updated["constraints"]["bedtime_target"] == "23:00"
    assert updated["constraints"]["sleep_start"] == "23:00"
    assert updated["constraints"]["wake_target"] == "08:00"
    assert updated["constraints"]["sleep_end"] == "08:00"
    assert updated["constraints"]["morning_prep_minutes"] == 40


# ---------------------------------------------------------------------------
# 2. Point de départ intelligent pour le sport (`work_or_school` vs `home`)
# ---------------------------------------------------------------------------


def test_sport_origin_uses_work_or_school_right_after_course() -> None:
    cfg = AppConfig(
        places=ProfilePlaces(
            home=PlaceLocation(address="10 Rue des Lilas, Nantes"),
            work_or_school=PlaceLocation(address="Campus Sciences, Nantes"),
            gym=PlaceLocation(address="Salle Atlas, Nantes"),
        )
    )
    course = CalendarEvent(
        title="TD Traitement du signal",
        start=_dt(2026, 12, 7, 15, 30),
        end=_dt(2026, 12, 7, 17, 30),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.TD,
    )
    origin = resolve_sport_origin(_dt(2026, 12, 7, 18, 0), [course], cfg, tz=PARIS)
    assert origin == "work_or_school"


def test_sport_origin_uses_work_or_school_after_workplace_event() -> None:
    cfg = AppConfig(
        places=ProfilePlaces(
            home=PlaceLocation(address="5 Rue Victor Hugo, Bordeaux"),
            work_or_school=PlaceLocation(address="Technopole Bordeaux"),
            gym=PlaceLocation(address="Gym Centre"),
        )
    )
    work_meeting = CalendarEvent(
        title="Réunion équipe",
        start=_dt(2026, 12, 8, 16, 0),
        end=_dt(2026, 12, 8, 17, 45),
        source=EventSource.GOOGLE_PERSONAL,
        location="Technopole Bordeaux - Salle B",
    )
    origin = resolve_sport_origin(_dt(2026, 12, 8, 18, 15), [work_meeting], cfg, tz=PARIS)
    assert origin == "work_or_school"


def test_sport_origin_defaults_to_home_without_recent_course() -> None:
    cfg = AppConfig(
        places=ProfilePlaces(
            home=PlaceLocation(address="10 Rue des Lilas, Nantes"),
            work_or_school=PlaceLocation(address="Campus Sciences, Nantes"),
            gym=PlaceLocation(address="Salle Atlas, Nantes"),
        )
    )
    # Aucun événement avant le sport -> domicile
    assert resolve_sport_origin(_dt(2026, 12, 9, 18, 0), [], cfg, tz=PARIS) == "home"

    # Cours terminé 4h plus tôt (> 90 min d'écart) -> retour au domicile entre temps
    morning_course = CalendarEvent(
        title="CM Physique",
        start=_dt(2026, 12, 9, 10, 0),
        end=_dt(2026, 12, 9, 12, 0),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.CM,
    )
    assert resolve_sport_origin(_dt(2026, 12, 9, 18, 0), [morning_course], cfg, tz=PARIS) == "home"


def test_estimate_sport_travel_minutes_passes_resolved_origin() -> None:
    clear_travel_minutes_cache()
    cfg = AppConfig(
        places=ProfilePlaces(
            home=PlaceLocation(address="Maison A"),
            work_or_school=PlaceLocation(address="Campus B"),
            gym=PlaceLocation(address="Gym C"),
        ),
        transport=TransportConfig(commute_mode="bike"),
    )
    seen: list[tuple[str, str, str]] = []

    def fake_provider(origin: str, dest: str, _dep: datetime | None, mode: str) -> int:
        seen.append((origin, dest, mode))
        return 11 if origin == "Campus B" else 18

    course = CalendarEvent(
        title="TP Audio",
        start=_dt(2026, 12, 10, 16, 0),
        end=_dt(2026, 12, 10, 17, 30),
        source=EventSource.ICS_TIMETABLE,
    )
    origin_after_course, mins_after_course = estimate_sport_travel_minutes(
        _dt(2026, 12, 10, 18, 0),
        [course],
        cfg,
        tz=PARIS,
        provider_fn=fake_provider,
    )
    assert origin_after_course == "work_or_school"
    assert mins_after_course == 11

    origin_free_day, mins_free_day = estimate_sport_travel_minutes(
        _dt(2026, 12, 11, 18, 0),
        [],
        cfg,
        tz=PARIS,
        provider_fn=fake_provider,
    )
    assert origin_free_day == "home"
    assert mins_free_day == 18
    assert seen == [("Campus B", "Gym C", "bike"), ("Maison A", "Gym C", "bike")]


# ---------------------------------------------------------------------------
# 3. Réveil adaptatif (`wake_target` + `morning_prep_minutes` + trajet)
# ---------------------------------------------------------------------------


def test_adaptive_wake_time_mandatory_example_08h30_target_08h00_course_gives_07h00() -> None:
    """Objectif 08:30 + premier cours 08:00 + 30 min trajet + 30 min prépa -> réveil effectif 07:00."""
    cfg = AppConfig(
        course_start_grace_minutes=0,
        constraints=ConstraintsConfig(
            bedtime_target="23:30",
            wake_target="08:30",
            morning_prep_minutes=30,
            commute_minutes=30,
        ),
        transport=TransportConfig(enabled=False),
    )
    course = CalendarEvent(
        title="CM Mathématiques",
        start=_dt(2026, 12, 7, 8, 0),
        end=_dt(2026, 12, 7, 10, 0),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.CM,
    )
    blocks = build_constraint_blocks(
        events=[course],
        window_start=_dt(2026, 12, 7, 0, 0),
        window_end=_dt(2026, 12, 8, 0, 0),
        config=cfg,
    )
    commutes = [b for b in blocks if b.constraint_kind == ConstraintKind.COMMUTE]
    sleep_morning = [
        b
        for b in blocks
        if b.constraint_kind == ConstraintKind.SLEEP and b.start == _dt(2026, 12, 7, 0, 0)
    ]
    assert len(sleep_morning) == 1
    assert sleep_morning[0].end == _dt(2026, 12, 7, 7, 0)

    effective_wake = compute_effective_wake_time(
        date(2026, 12, 7),
        [course],
        commutes,
        cfg.constraints,
        PARIS,
    )
    assert effective_wake == _dt(2026, 12, 7, 7, 0)


def test_adaptive_wake_time_stays_at_wake_target_on_free_day_or_late_morning() -> None:
    cfg = AppConfig(
        course_start_grace_minutes=0,
        constraints=ConstraintsConfig(
            bedtime_target="23:30",
            wake_target="08:30",
            morning_prep_minutes=30,
            commute_minutes=30,
        ),
        transport=TransportConfig(enabled=False),
    )
    # Journée libre -> 08:30
    blocks_free = build_constraint_blocks(
        events=[],
        window_start=_dt(2026, 12, 8, 0, 0),
        window_end=_dt(2026, 12, 9, 0, 0),
        config=cfg,
    )
    sleep_free = [
        b
        for b in blocks_free
        if b.constraint_kind == ConstraintKind.SLEEP and b.start == _dt(2026, 12, 8, 0, 0)
    ]
    assert len(sleep_free) == 1
    assert sleep_free[0].end == _dt(2026, 12, 8, 8, 30)

    # Cours à 10:30 (10:30 - 30m trajet - 30m prépa = 09:30 > 08:30) -> reste 08:30
    late_course = CalendarEvent(
        title="TD Réseaux",
        start=_dt(2026, 12, 9, 10, 30),
        end=_dt(2026, 12, 9, 12, 0),
        source=EventSource.ICS_TIMETABLE,
    )
    effective_late = compute_effective_wake_time(
        date(2026, 12, 9),
        [late_course],
        [],
        cfg.constraints,
        PARIS,
    )
    assert effective_late == _dt(2026, 12, 9, 8, 30)


# ---------------------------------------------------------------------------
# 4. Rétrocompatibilité avec un ancien `config.json`
# ---------------------------------------------------------------------------


def test_legacy_config_json_loads_without_crash_and_hydrates_new_fields(tmp_path: Path) -> None:
    legacy_payload = {
        "schema_version": 1,
        "profile_id": "legacy-user",
        "profile_label": "Sam",
        "school_or_workplace": "IUT Informatique",
        "constraints": {
            "sleep_start": "23:00",
            "sleep_end": "08:00",
            "commute_minutes": 25,
        },
        "transport": {
            "home_address": "12 Avenue Jean Jaurès, Lille",
            "home_city": "Lille",
            "commute_mode": "transit",
        },
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

    manager = ConfigManager(data_dir=tmp_path, profile="legacy-user")
    loaded = manager.load(force_reload=True)

    assert loaded.constraints.sleep_start == "23:00"
    assert loaded.constraints.bedtime_target == "23:00"
    assert loaded.constraints.sleep_end == "08:00"
    assert loaded.constraints.wake_target == "08:00"
    assert loaded.constraints.morning_prep_minutes == 30
    assert loaded.places.home.address == "12 Avenue Jean Jaurès, Lille"
    assert loaded.places.home.city == "Lille"
    assert loaded.places.work_or_school.address == "IUT Informatique"
    assert loaded.places.gym.address == ""


# ---------------------------------------------------------------------------
# 5. `travel_minutes` : cache local + fallback propre
# ---------------------------------------------------------------------------


def test_travel_minutes_fallback_by_mode_and_coords(tmp_path: Path) -> None:
    clear_travel_minutes_cache(data_dir=tmp_path)

    # Fallback par mode sans API/proxy configuré
    for mode, expected in DEFAULT_TRAVEL_FALLBACK_MINUTES.items():
        assert travel_minutes("Point A", "Point B", mode=mode, use_cache=False) == expected

    # Alias `car` -> `drive`, `fallback_minutes` personnalisé
    assert travel_minutes("Point A", "Point B", mode="car", fallback_minutes=19, use_cache=False) == 19

    # Même origine et destination -> 0 min
    assert travel_minutes("10 Rue de Paris", "10 rue de paris", mode="walk", use_cache=False) == 0

    # Estimation par coordonnées GPS quand disponibles
    p1 = PlaceLocation(address="Départ", lat=45.7640, lon=4.8357)
    p2 = PlaceLocation(address="Arrivée", lat=45.7820, lon=4.8720)
    walk_est = travel_minutes(p1, p2, mode="walk", use_cache=False)
    bike_est = travel_minutes(p1, p2, mode="bike", use_cache=False)
    drive_est = travel_minutes(p1, p2, mode="drive", use_cache=False)
    assert walk_est > bike_est >= drive_est >= 1


def test_travel_minutes_local_cache_and_time_bucket(tmp_path: Path) -> None:
    clear_travel_minutes_cache(data_dir=tmp_path)
    calls = {"count": 0}

    def counting_provider(_o: str, _d: str, _dep: datetime | None, _mode: str) -> int:
        calls["count"] += 1
        return 24

    dep_1 = _dt(2026, 12, 7, 8, 5)
    dep_same_bucket = _dt(2026, 12, 7, 8, 12)  # même tranche 08:00-08:14
    dep_other_bucket = _dt(2026, 12, 7, 8, 30)  # tranche 08:30-08:44

    first = travel_minutes(
        "Domicile",
        "Université",
        departure_time=dep_1,
        mode="drive",
        data_dir=tmp_path,
        provider_fn=counting_provider,
    )
    second = travel_minutes(
        "Domicile",
        "Université",
        departure_time=dep_same_bucket,
        mode="drive",
        data_dir=tmp_path,
        provider_fn=counting_provider,
    )
    assert first == 24
    assert second == 24
    assert calls["count"] == 1  # servi depuis le cache mémoire

    # Vérifie le cache disque après purge mémoire uniquement
    from src.services import location_transport_service as lts

    lts._TRAVEL_MEMORY_CACHE.clear()
    third = travel_minutes(
        "Domicile",
        "Université",
        departure_time=dep_same_bucket,
        mode="drive",
        data_dir=tmp_path,
        provider_fn=counting_provider,
    )
    assert third == 24
    assert calls["count"] == 1  # servi depuis le cache disque

    # Autre tranche horaire -> recalcule
    fourth = travel_minutes(
        "Domicile",
        "Université",
        departure_time=dep_other_bucket,
        mode="drive",
        data_dir=tmp_path,
        provider_fn=counting_provider,
    )
    assert fourth == 24
    assert calls["count"] == 2


# ---------------------------------------------------------------------------
# 6. Routines récurrentes hebdomadaires génériques (sans valeurs imposées)
# ---------------------------------------------------------------------------


def test_any_user_can_create_generic_weekly_recurring_rules(tmp_path: Path) -> None:
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    bridge.create_profile({"name": "Camille"})

    rules_payload = [
        {
            "id": "rule-music",
            "title": "Cours de guitare",
            "enabled": True,
            "days_of_week": [2],  # Mercredi
            "duration_minutes": 60,
            "anchor_mode": "fixed_time",
            "offset_minutes": 0,
            "fallback_start_time": "18:30",
            "location": "Conservatoire",
        },
        {
            "id": "rule-sport",
            "title": "Séance sport",
            "enabled": True,
            "days_of_week": [0, 3],  # Lundi, Jeudi
            "duration_minutes": 75,
            "anchor_mode": "after_last_course",
            "offset_minutes": 20,
            "fallback_start_time": "17:30",
            "location": "Salle de sport",
        },
    ]
    res = bridge.save_settings({"dynamic_rules": rules_payload})
    assert res["ok"] is True

    cfg = AppConfig.model_validate(res["data"]["config"])
    assert len(cfg.dynamic_rules) == 2

    monday_course = CalendarEvent(
        title="CM Info",
        start=_dt(2026, 12, 7, 14, 0),
        end=_dt(2026, 12, 7, 16, 0),
        source=EventSource.ICS_TIMETABLE,
    )
    generated = build_dynamic_rule_events(
        [monday_course],
        _dt(2026, 12, 7, 0, 0),
        _dt(2026, 12, 14, 0, 0),
        cfg,
    )
    titles = [ev.title for ev in generated]
    assert titles == ["Séance sport", "Cours de guitare", "Séance sport"]
    # Lundi : 16:00 + 20 min = 16:20
    assert generated[0].start == _dt(2026, 12, 7, 16, 20)
    # Mercredi : heure fixe 18:30
    assert generated[1].start == _dt(2026, 12, 9, 18, 30)
    # Jeudi sans cours : repli 17:30
    assert generated[2].start == _dt(2026, 12, 10, 17, 30)


# ---------------------------------------------------------------------------
# 7. Proxy Maps (`POST /routes/travel-minutes`) : priorité, auth, cache, fallback
# ---------------------------------------------------------------------------


def test_maps_proxy_url_resolution_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMARTPLANNER_MAPS_PROXY_URL", raising=False)
    monkeypatch.delenv("SMARTPLANNER_AI_PROXY_URL", raising=False)

    cfg = AppConfig(ai_proxy_url="https://ai-proxy.exemple.fr/")

    # 1. Vide sans env ni config
    assert resolve_maps_proxy_url() == ""

    # 2. SMARTPLANNER_AI_PROXY_URL si rien d'autre
    monkeypatch.setenv("SMARTPLANNER_AI_PROXY_URL", "https://env-ai.exemple.fr/")
    assert resolve_maps_proxy_url() == "https://env-ai.exemple.fr"

    # 3. config.ai_proxy_url prioritaire sur SMARTPLANNER_AI_PROXY_URL
    assert resolve_maps_proxy_url(config=cfg) == "https://ai-proxy.exemple.fr"

    # 4. SMARTPLANNER_MAPS_PROXY_URL prioritaire sur config.ai_proxy_url
    monkeypatch.setenv("SMARTPLANNER_MAPS_PROXY_URL", "https://maps-proxy.exemple.fr/")
    assert resolve_maps_proxy_url(config=cfg) == "https://maps-proxy.exemple.fr"

    # 5. proxy_url explicite prioritaire sur tout
    assert (
        resolve_maps_proxy_url(proxy_url="https://explicit.exemple.fr/", config=cfg)
        == "https://explicit.exemple.fr"
    )


def test_travel_minutes_http_proxy_200_auth_header_and_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_travel_minutes_cache(data_dir=tmp_path)
    monkeypatch.delenv("SMARTPLANNER_MAPS_PROXY_URL", raising=False)
    monkeypatch.delenv("SMARTPLANNER_AI_PROXY_URL", raising=False)

    calls: list[dict] = []

    def fake_post(url: str, *, json: dict, headers: dict, timeout: float):  # noqa: A002
        calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"duration_minutes": 27, "cached": False}
        return resp

    monkeypatch.setattr(requests, "post", fake_post)

    cfg = AppConfig(
        ai_proxy_url="https://proxy.exemple.fr/",
        gemini_api_key="tok_client_secret_xyz",
    )
    dep = _dt(2026, 12, 10, 8, 5)

    first = travel_minutes(
        "10 Rue de Paris, Angers",
        "Campus Belle-Beille, Angers",
        departure_time=dep,
        mode="drive",
        config=cfg,
        data_dir=tmp_path,
    )
    second = travel_minutes(
        "10 Rue de Paris, Angers",
        "Campus Belle-Beille, Angers",
        departure_time=_dt(2026, 12, 10, 8, 12),  # même tranche de 15 min
        mode="drive",
        config=cfg,
        data_dir=tmp_path,
    )

    assert first == 27
    assert second == 27
    assert len(calls) == 1
    assert calls[0]["url"] == "https://proxy.exemple.fr/routes/travel-minutes"
    assert calls[0]["headers"]["x-goog-api-key"] == "tok_client_secret_xyz"
    assert calls[0]["json"]["mode"] == "drive"
    assert calls[0]["json"]["origin"] == "10 Rue de Paris, Angers"
    assert calls[0]["json"]["destination"] == "Campus Belle-Beille, Angers"


def test_travel_minutes_http_proxy_401_and_network_error_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_travel_minutes_cache(data_dir=tmp_path)
    monkeypatch.delenv("SMARTPLANNER_MAPS_PROXY_URL", raising=False)

    cfg = AppConfig(
        ai_proxy_url="https://proxy.exemple.fr",
        gemini_api_key="bad-token",
    )

    # 1. HTTP 401 -> fallback propre sans crash
    def fake_401(*_args, **_kwargs):
        resp = MagicMock()
        resp.status_code = 401
        err = requests.HTTPError("401 Unauthorized", response=resp)
        resp.raise_for_status.side_effect = err
        return resp

    monkeypatch.setattr(requests, "post", fake_401)
    assert (
        travel_minutes(
            "Domicile",
            "Université",
            mode="drive",
            fallback_minutes=21,
            config=cfg,
            use_cache=False,
        )
        == 21
    )

    # 2. Timeout / erreur réseau -> fallback haversine si coordonnées présentes
    def fake_timeout(*_args, **_kwargs):
        raise requests.Timeout("timed out")

    monkeypatch.setattr(requests, "post", fake_timeout)
    p1 = PlaceLocation(address="Domicile", lat=47.4784, lon=-0.5632)
    p2 = PlaceLocation(address="Campus", lat=47.4712, lon=-0.5518)
    est = travel_minutes(p1, p2, mode="walk", config=cfg, use_cache=False)
    assert est >= 1


def test_scheduler_sport_and_wake_time_use_resolved_proxy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_travel_minutes_cache(data_dir=tmp_path)
    monkeypatch.delenv("SMARTPLANNER_MAPS_PROXY_URL", raising=False)
    monkeypatch.delenv("SMARTPLANNER_AI_PROXY_URL", raising=False)

    calls: list[dict] = []

    def fake_post(url: str, *, json: dict, headers: dict, timeout: float):  # noqa: A002
        calls.append({"url": url, "json": json, "headers": headers})
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        if "Gym" in json["destination"]:
            resp.json.return_value = {"duration_minutes": 14}
        else:
            resp.json.return_value = {"duration_minutes": 35}
        return resp

    monkeypatch.setattr(requests, "post", fake_post)

    cfg = AppConfig(
        ai_proxy_url="https://proxy.exemple.fr",
        gemini_api_key="tok_matteo_123",
        places=ProfilePlaces(
            home=PlaceLocation(address="10 Rue de la Gare, Angers"),
            work_or_school=PlaceLocation(address="Campus Belle-Beille, Angers"),
            gym=PlaceLocation(address="Basic-Fit Gym, Angers"),
        ),
        transport=TransportConfig(commute_mode="car"),
        constraints=ConstraintsConfig(
            wake_target="08:00",
            morning_prep_minutes=30,
            commute_minutes=15,
        ),
    )

    course = CalendarEvent(
        title="CM Réseaux",
        start=_dt(2026, 12, 8, 8, 30),
        end=_dt(2026, 12, 8, 10, 30),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.CM,
    )

    # 1. compute_effective_wake_time utilise travel_minutes (35 min via proxy) -> 08:30 - 35 - 30 = 07:25
    wake_dt = compute_effective_wake_time(
        date(2026, 12, 8),
        [course],
        [],
        cfg.constraints,
        PARIS,
        config=cfg,
        data_dir=tmp_path,
    )
    assert wake_dt == _dt(2026, 12, 8, 7, 25)
    assert estimate_home_work_travel_minutes(
        cfg,
        departure_time=_dt(2026, 12, 8, 8, 30),
        data_dir=tmp_path,
    ) == 35  # servi depuis le cache 20 min

    # 2. estimate_sport_travel_minutes utilise le proxy résolu + header x-goog-api-key
    origin_key, sport_mins = estimate_sport_travel_minutes(
        _dt(2026, 12, 8, 11, 0),
        [course],
        cfg,
        tz=PARIS,
        data_dir=tmp_path,
    )
    assert origin_key == "work_or_school"
    assert sport_mins == 14
    assert len(calls) == 2
    assert all(c["headers"]["x-goog-api-key"] == "tok_matteo_123" for c in calls)
