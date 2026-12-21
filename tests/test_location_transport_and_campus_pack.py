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
