"""Tests unitaires pour le géocodage BAN, les transports généralisés (Overpass / transport.data.gouv.fr)
et le pack campus optionnel `data/campus_packs/insa_hdf_valenciennes.json`."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.models import AppConfig, TransportConfig
from src.services.location_transport_service import (
    DEFAULT_CAMPUS_PACK_ID,
    LocationTransportError,
    detect_campus_pack_for_location,
    discover_transport_providers,
    fetch_nearby_stops_overpass,
    geocode_address_ban,
    is_campus_pack_active,
    list_available_campus_packs,
    load_campus_pack,
    resolve_campus_building,
)
from src.services.transvilles_service import resolve_campus_stop
from src.ui.bridge import SmartPlannerBridge


def _mock_json_response(payload: Any, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


def test_campus_pack_json_exists_and_activates_only_for_valenciennes() -> None:
    pack = load_campus_pack(DEFAULT_CAMPUS_PACK_ID)
    assert pack is not None
    assert pack["id"] == "insa_hdf_valenciennes"
    assert "carpeaux" in pack["buildings"]
    assert "claudin_lejeune" in pack["buildings"]

    packs = list_available_campus_packs()
    assert any(p["id"] == "insa_hdf_valenciennes" for p in packs)

    # Auto-détection selon la ville / code postal
    assert detect_campus_pack_for_location(city="Valenciennes") == "insa_hdf_valenciennes"
    assert detect_campus_pack_for_location(city="Aulnoy-lez-Valenciennes") == "insa_hdf_valenciennes"
    assert detect_campus_pack_for_location(city="Lyon", postcode="69002") is None
    assert detect_campus_pack_for_location(city="Paris", postcode="75001") is None

    # Activation selon TransportConfig
    t_empty = TransportConfig()
    assert is_campus_pack_active(t_empty) is False

    t_lyon = TransportConfig(home_address="10 Rue de la République, Lyon", home_city="Lyon", home_postcode="69002")
    assert is_campus_pack_active(t_lyon) is False

    t_val = TransportConfig(home_address="10 Rue Exemple, Valenciennes", home_city="Valenciennes", home_postcode="59300")
    assert is_campus_pack_active(t_val) is True

    # Option explicite utilisateur (forcer ON ou OFF)
    t_forced_on = TransportConfig(home_city="Lyon", campus_pack="insa_hdf_valenciennes")
    assert is_campus_pack_active(t_forced_on) is True

    t_forced_off = TransportConfig(home_city="Valenciennes", campus_pack="none")
    assert is_campus_pack_active(t_forced_off) is False

    # Résolution des bâtiments uniquement quand le pack est actif
    b = resolve_campus_building("CARPEAUX - AMPHI")
    assert b is not None and b["key"] == "carpeaux"
    assert resolve_campus_stop("CARPEAUX - AMPHI", campus_pack_active=True) == ("Campus Mont Houy", 0)
    assert resolve_campus_stop("CLJ2-AMPHI", campus_pack_active=True) == ("Moriamez Recherche", 2)
    assert resolve_campus_stop("CLJ2-AMPHI", campus_pack_active=False) == ("Campus", 0)


def test_geocode_address_ban_parses_coordinates_and_city() -> None:
    ban_payload = {
        "features": [
            {
                "geometry": {"type": "Point", "coordinates": [4.8357, 45.764]},
                "properties": {
                    "label": "10 Rue de la République 69001 Lyon",
                    "city": "Lyon",
                    "postcode": "69001",
                    "score": 0.94,
                },
            }
        ]
    }
    with patch("src.services.location_transport_service.requests.get", return_value=_mock_json_response(ban_payload)):
        geo = geocode_address_ban("10 rue de la République Lyon")

    assert geo.label == "10 Rue de la République 69001 Lyon"
    assert geo.lat == pytest.approx(45.764)
    assert geo.lon == pytest.approx(4.8357)
    assert geo.city == "Lyon"
    assert geo.postcode == "69001"

    with pytest.raises(LocationTransportError):
        geocode_address_ban("ab")


def test_fetch_nearby_stops_overpass_and_transport_providers() -> None:
    overpass_payload = {
        "elements": [
            {
                "type": "node",
                "lat": 45.7645,
                "lon": 4.8360,
                "tags": {
                    "name": "Hôtel de Ville - Louis Pradel",
                    "station": "subway",
                    "network": "TCL",
                    "route_ref": "A;C",
                },
            },
            {
                "type": "node",
                "lat": 45.7652,
                "lon": 4.8372,
                "tags": {
                    "name": "Cordeliers",
                    "highway": "bus_stop",
                    "network": "TCL",
                    "route_ref": "C3;C13",
                },
            },
        ]
    }
    with patch(
        "src.services.location_transport_service.requests.post",
        return_value=_mock_json_response(overpass_payload),
    ):
        stops = fetch_nearby_stops_overpass(45.764, 4.8357, radius_m=800)

    assert len(stops) == 2
    assert stops[0].name == "Hôtel de Ville - Louis Pradel"
    assert stops[0].mode == "metro"
    assert stops[0].lines == ["A", "C"]
    assert stops[0].walk_minutes >= 1
    assert stops[1].mode == "bus"

    tdg_payload = [
        {
            "title": "Réseau TCL Lyon",
            "type": "public-transit",
            "page_url": "https://transport.data.gouv.fr/datasets/tcl",
            "resources": [{"format": "GTFS", "original_url": "https://example.org/tcl.zip"}],
        }
    ]
    with patch(
        "src.services.location_transport_service.requests.get",
        return_value=_mock_json_response(tdg_payload),
    ):
        providers = discover_transport_providers("Lyon")

    assert len(providers) == 1
    assert providers[0].title == "Réseau TCL Lyon"
    assert providers[0].gtfs_url == "https://example.org/tcl.zip"


def test_bridge_geocode_and_discover_transport_persists_locally(tmp_path: Path) -> None:
    bridge = SmartPlannerBridge(data_dir=tmp_path, profile="default")

    ban_payload = {
        "features": [
            {
                "geometry": {"type": "Point", "coordinates": [3.523, 50.357]},
                "properties": {
                    "label": "10 Place d'Armes 59300 Valenciennes",
                    "city": "Valenciennes",
                    "postcode": "59300",
                    "score": 0.96,
                },
            }
        ]
    }
    overpass_payload = {
        "elements": [
            {
                "type": "node",
                "lat": 50.3575,
                "lon": 3.5235,
                "tags": {"name": "Hôtel de Ville", "railway": "tram_stop", "network": "Transvilles", "route_ref": "T1;T2"},
            }
        ]
    }
    tdg_payload = [
        {
            "title": "Réseau Transvilles",
            "type": "public-transit",
            "resources": [{"format": "GTFS", "original_url": "https://example.org/transvilles.zip"}],
        }
    ]

    def fake_get(url: str, *args: Any, **kwargs: Any) -> MagicMock:
        if "api-adresse.data.gouv.fr" in url:
            return _mock_json_response(ban_payload)
        return _mock_json_response(tdg_payload)

    with (
        patch("src.services.location_transport_service.requests.get", side_effect=fake_get),
        patch(
            "src.services.location_transport_service.requests.post",
            return_value=_mock_json_response(overpass_payload),
        ),
    ):
        resp = bridge.geocode_and_discover_transport("10 Place d'Armes Valenciennes")

    assert resp["ok"] is True
    data = resp["data"]
    assert data["geocoded"]["city"] == "Valenciennes"
    assert data["campus_pack_active"] is True
    assert data["active_campus_pack"] == "insa_hdf_valenciennes"
    assert data["config"]["transport"]["home_city"] == "Valenciennes"
    assert data["config"]["transport"]["nearest_tram_stop"] == "Hôtel de Ville"
    assert data["config"]["transport"]["transport_provider"] == "Réseau Transvilles"
    assert len(data["config"]["transport"]["nearby_stops"]) == 1

    # Vérifie que la config a bien été sauvegardée localement dans tmp_path/config.json
    reloaded = AppConfig.model_validate_json((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert reloaded.transport.home_address == "10 Place d'Armes 59300 Valenciennes"
    assert reloaded.transport.home_lat == pytest.approx(50.357)
    assert reloaded.transport.home_lon == pytest.approx(3.523)


def test_v030_universal_onboarding_ban_autocomplete_and_local_profile(tmp_path: Path) -> None:
    from src.version import APP_VERSION

    assert APP_VERSION == "0.5.0-universal"

    bridge = SmartPlannerBridge(data_dir=tmp_path, profile="default")
    init = bridge.get_initial_state(fast_boot=True)
    assert init["ok"] is True
    assert init["data"]["version"] == "0.5.0-universal"
    assert init["data"]["needs_onboarding"] is True

    ban_suggestions = {
        "features": [
            {
                "geometry": {"type": "Point", "coordinates": [4.8357, 45.764]},
                "properties": {
                    "label": "10 Rue de la République 69001 Lyon",
                    "city": "Lyon",
                    "postcode": "69001",
                    "score": 0.95,
                },
            }
        ]
    }
    with patch(
        "src.services.location_transport_service.requests.get",
        return_value=_mock_json_response(ban_suggestions),
    ):
        ac = bridge.autocomplete_address_ban("10 rue de la République")
    assert ac["ok"] is True
    assert len(ac["data"]["suggestions"]) == 1
    assert ac["data"]["suggestions"][0]["city"] == "Lyon"

    with (
        patch("src.services.location_transport_service.requests.post", return_value=_mock_json_response({"elements": []})),
        patch("src.services.location_transport_service.requests.get", return_value=_mock_json_response([])),
    ):
        onboard = bridge.complete_onboarding(
            {
                "first_name": "Camille",
                "address": "10 Rue de la République 69001 Lyon",
                "lat": 45.764,
                "lon": 4.8357,
                "city": "Lyon",
                "postcode": "69001",
                "school_or_workplace": "Université Lyon 1",
                "commute_mode": "bike",
            }
        )
    assert onboard["ok"] is True
    assert onboard["data"]["onboarding_completed"] is True
    assert onboard["data"]["campus_pack_active"] is False
    assert onboard["data"]["config"]["profile_label"] == "Camille"
    assert onboard["data"]["config"]["school_or_workplace"] == "Université Lyon 1"
    assert onboard["data"]["config"]["transport"]["commute_mode"] == "bike"
    assert (tmp_path / "config.json").is_file()

    init_after = bridge.get_initial_state(fast_boot=True)
    assert init_after["data"]["needs_onboarding"] is False


def test_v030_generic_commute_modes_ai_proxy_and_settings_layout() -> None:
    from src.services.gemini_service import GeminiSchedulerService

    cfg = AppConfig(ai_proxy_url="https://proxy.exemple.fr/")
    assert cfg.ai_provider == "gemini"
    assert cfg.ai_proxy_url == "https://proxy.exemple.fr"

    for mode in ("walk", "bike", "car", "transit"):
        t = TransportConfig(commute_mode=mode)
        assert t.commute_mode == mode

    # GeminiSchedulerService accepte ai_proxy_url sans clé locale embarquée
    svc = GeminiSchedulerService(api_key="", ai_proxy_url="https://proxy.exemple.fr")
    with patch("src.services.gemini_service.genai.Client") as mock_client:
        svc._get_client()
        mock_client.assert_called_once()
        kwargs = mock_client.call_args.kwargs
        assert kwargs["api_key"] == "proxy"
        assert kwargs["http_options"].base_url == "https://proxy.exemple.fr"

    # Vérifie les 3 sections de Réglages + accordéon Avancé replié par défaut dans index.html
    html = Path("src/ui/web/index.html").read_text(encoding="utf-8")
    assert 'data-settings-subtab="profile"' in html
    assert 'data-settings-subtab="transport"' in html
    assert 'data-settings-subtab="appearance"' in html
    assert 'id="settings-advanced-accordion"' in html
    assert '<details class="card settings-card advanced-accordion" id="settings-advanced-accordion">' in html
    assert 'id="input-ai-proxy-url"' in html
    assert 'id="input-update-manifest-url"' in html
    assert 'id="onboarding-form"' in html
    assert 'id="settings-version-badge">v0.5.0-universal<' in html


def test_v030_overpass_local_cache_and_offline_error_and_ai_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import requests as _requests
    from src.paths import get_default_ai_proxy_url
    from src.services.gemini_service import GeminiSchedulerService, MissingApiKeyError
    from src.services.location_transport_service import fetch_nearby_stops_overpass_with_status

    # 1. Cache local Overpass : 1er appel réseau -> cache écrit ; 2e appel servi depuis cache sans réseau
    overpass_payload = {
        "elements": [
            {
                "type": "node",
                "lat": 48.8566,
                "lon": 2.3522,
                "tags": {"name": "Hôtel de Ville", "station": "subway", "network": "RATP", "route_ref": "1;11"},
            }
        ]
    }
    with patch(
        "src.services.location_transport_service.requests.post",
        return_value=_mock_json_response(overpass_payload),
    ) as mock_post:
        stops1, from_cache1, err1 = fetch_nearby_stops_overpass_with_status(
            48.8566, 2.3522, radius_m=600, data_dir=tmp_path
        )
        assert len(stops1) == 1
        assert from_cache1 is False
        assert err1 == ""
        assert mock_post.call_count == 1

    with patch(
        "src.services.location_transport_service.requests.post",
        side_effect=_requests.ConnectionError("offline"),
    ):
        stops2, from_cache2, err2 = fetch_nearby_stops_overpass_with_status(
            48.8566, 2.3522, radius_m=600, data_dir=tmp_path
        )
        assert len(stops2) == 1
        assert from_cache2 is True
        assert err2 == ""

        # Sans cache et hors ligne -> message d'erreur propre et non bloquant
        stops3, from_cache3, err3 = fetch_nearby_stops_overpass_with_status(
            43.6047, 1.4442, radius_m=600, data_dir=tmp_path
        )
        assert stops3 == []
        assert from_cache3 is False
        assert "hors ligne" in err3.lower() or "indisponible" in err3.lower()

    # 2. ai_proxy_url via variable d'environnement SMARTPLANNER_AI_PROXY_URL
    monkeypatch.setenv("SMARTPLANNER_AI_PROXY_URL", "https://proxy.smartplanner.local/")
    assert get_default_ai_proxy_url(env_path=tmp_path / "missing.env") == "https://proxy.smartplanner.local"
    monkeypatch.delenv("SMARTPLANNER_AI_PROXY_URL", raising=False)

    # 3. Sans clé Gemini ni proxy -> erreur métier claire pointant vers Réglages -> Avancé (sans crash)
    svc_no_key = GeminiSchedulerService(api_key="", ai_proxy_url="")
    with pytest.raises(MissingApiKeyError, match="Réglages → Avancé"):
        svc_no_key._get_client()


def test_car_mode_skips_overpass_and_returns_drive_estimate(tmp_path: Path) -> None:
    """En mode voiture (`car`/`drive`), Overpass n'est jamais appelé et le trajet voiture est estimé."""
    from src.services.location_transport_service import GeocodedAddress, resolve_local_transport
    from src.ui.bridge import SmartPlannerBridge

    fake_geo = GeocodedAddress(
        label="10 Rue de la Gare, Angers",
        lat=47.4646,
        lon=-0.5569,
        city="Angers",
        postcode="49000",
        score=0.95,
    )

    with (
        patch("src.services.location_transport_service.geocode_address_ban", return_value=fake_geo),
        patch(
            "src.services.location_transport_service.fetch_nearby_stops_overpass_with_status",
            side_effect=AssertionError("Overpass ne doit pas être appelé en mode voiture"),
        ),
        patch(
            "src.services.location_transport_service.discover_transport_providers",
            side_effect=AssertionError("discover_transport_providers ne doit pas être appelé en mode voiture"),
        ),
    ):
        res = resolve_local_transport(
            "10 Rue de la Gare, Angers",
            commute_mode="car",
            data_dir=tmp_path,
        )
        assert res["nearby_stops"] == []
        assert res["overpass_error"] == ""
        assert res["provider_label"] == ""
        assert res["geocoded"]["city"] == "Angers"

    # Vérification côté bridge : geocode_and_discover_transport en mode voiture retourne estimated_drive_minutes
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    bridge.save_settings(
        {
            "school_or_workplace": "Campus Belle-Beille, Angers",
            "transport": {"commute_mode": "car"},
        }
    )
    with (
        patch("src.services.location_transport_service.geocode_address_ban", return_value=fake_geo),
        patch(
            "src.services.location_transport_service.fetch_nearby_stops_overpass_with_status",
            side_effect=AssertionError("Overpass interdit en mode voiture"),
        ),
        patch("src.ui.bridge.travel_minutes", return_value=14) as mock_tm,
    ):
        out = bridge.geocode_and_discover_transport("10 Rue de la Gare, Angers", "car")
        assert out["ok"] is True
        assert out["data"]["overpass_error"] == ""
        assert out["data"]["nearby_stops"] == []
        assert out["data"]["estimated_drive_minutes"] == 14
        assert mock_tm.called


def test_overpass_and_providers_filter_airline_operators(tmp_path: Path) -> None:
    """Les opérateurs aériens (Air France, KLM, airline, aeroway) sont filtrés en mode transit."""
    from src.services.location_transport_service import (
        discover_transport_providers,
        fetch_nearby_stops_overpass_with_status,
        is_excluded_transit_operator,
    )

    assert is_excluded_transit_operator("Air France") is True
    assert is_excluded_transit_operator("KLM Royal Dutch Airlines") is True
    assert is_excluded_transit_operator("Regional Airline Express") is True
    assert is_excluded_transit_operator("Transvilles") is False
    assert is_excluded_transit_operator("Irigo") is False

    # 1. Overpass : ignore aeroway et nettoie operator Air France / KLM
    fake_overpass = {
        "elements": [
            {
                "type": "node",
                "lat": 48.8567,
                "lon": 2.3523,
                "tags": {"name": "Terminal Air France", "aeroway": "terminal", "operator": "Air France"},
            },
            {
                "type": "node",
                "lat": 48.8568,
                "lon": 2.3524,
                "tags": {"name": "Navette Centre", "highway": "bus_stop", "operator": "Air France / KLM"},
            },
            {
                "type": "node",
                "lat": 48.8570,
                "lon": 2.3526,
                "tags": {"name": "Châtelet", "railway": "tram_stop", "network": "RATP"},
            },
        ]
    }
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = fake_overpass

    with patch("src.services.location_transport_service.requests.post", return_value=mock_resp):
        stops, _cached, err = fetch_nearby_stops_overpass_with_status(
            48.8566, 2.3522, radius_m=500, data_dir=tmp_path, use_cache=False
        )
    assert err == ""
    names = [s.name for s in stops]
    assert "Terminal Air France" not in names
    assert "Navette Centre" in names
    navette = next(s for s in stops if s.name == "Navette Centre")
    assert navette.operator == ""
    chatelet = next(s for s in stops if s.name == "Châtelet")
    assert chatelet.operator == "RATP"

    # 2. transport.data.gouv.fr : ignore les jeux de données aériens (vols Air France KLM, modes=["air"], aéroport)
    fake_datasets = [
        {"title": "Programme des vols Air France KLM", "type": "public-transit", "resources": []},
        {"title": "Air France - KLM Navettes", "type": "public-transit", "resources": []},
        {"title": "Some Airline Bus", "type": "public-transit", "resources": []},
        {"title": "Liaison régionale", "type": "public-transit", "modes": ["air"], "resources": []},
        {"title": "Navette Aéroport Paris", "type": "public-transit", "resources": []},
        {"title": "Réseau Irigo Angers", "type": "public-transit", "resources": []},
    ]
    mock_get = MagicMock()
    mock_get.raise_for_status.return_value = None
    mock_get.json.return_value = fake_datasets
    with patch("src.services.location_transport_service.requests.get", return_value=mock_get):
        providers = discover_transport_providers("Angers")
    assert [p.title for p in providers] == ["Réseau Irigo Angers"]

    # Si seuls des jeux aériens existent -> liste vide (fallback UI "non détecté")
    mock_get.json.return_value = [
        {"title": "Programme des vols Air France KLM", "type": "public-transit", "resources": []},
    ]
    with patch("src.services.location_transport_service.requests.get", return_value=mock_get):
        providers_empty = discover_transport_providers("CommuneRurale")
    assert providers_empty == []
