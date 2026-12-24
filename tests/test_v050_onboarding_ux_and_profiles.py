"""Tests unitaires v0.5.0-universal : suppression profil actif, recherche de lieux guidée, champs numériques et mini-carte."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from src.paths import get_log_file_path, release_logging_handlers_for_dir, setup_logging
from src.profiles import ProfileDeletionError, delete_profile_on_disk
from src.ui.bridge import SmartPlannerBridge


def _reset_smartplanner_logger() -> None:
    lg = logging.getLogger("smartplanner")
    for h in list(lg.handlers):
        try:
            h.flush()
            h.close()
        except Exception:
            pass
        lg.removeHandler(h)


def test_delete_active_profile_releases_open_log_handler_without_winerror32(tmp_path: Path) -> None:
    """Supprimer le profil actif alors qu'un FileHandler pointe dans son dossier ne doit jamais lever WinError 32."""
    _reset_smartplanner_logger()
    try:
        bridge = SmartPlannerBridge(data_dir=tmp_path)
        c1 = bridge.create_profile({"name": "Camille"})
        assert c1["ok"] is True
        c2 = bridge.create_profile({"name": "Alex"})
        assert c2["ok"] is True
        assert bridge._profile == "alex"

        alex_dir = tmp_path / "profiles" / "alex"
        assert alex_dir.is_dir()

        # Simule l'ancien comportement : un RotatingFileHandler ouvert dans le dossier du profil actif
        lg = setup_logging(level=logging.INFO, data_dir=alex_dir)
        lg.info("Log ouvert dans le profil actif alex")
        assert get_log_file_path(alex_dir).is_file()

        res = bridge.delete_profile("alex")
        assert res["ok"] is True
        assert not alex_dir.exists()
        assert res["data"]["deleted_profile_id"] == "alex"
        assert res["data"]["profile_id"] == "camille"
        assert res["data"]["switched_to_profile_label"] == "Camille"
        assert [p["id"] for p in res["data"]["available_profiles"]] == ["camille"]

        # Le logger continue de fonctionner sur le dossier racine de repli
        root_log = get_log_file_path(tmp_path)
        lg.info("Log redirigé vers la racine")
        assert root_log.is_file()
    finally:
        _reset_smartplanner_logger()


def test_delete_last_active_profile_returns_to_onboarding_cleanly(tmp_path: Path) -> None:
    _reset_smartplanner_logger()
    try:
        bridge = SmartPlannerBridge(data_dir=tmp_path)
        created = bridge.create_profile({"name": "Solo"})
        assert created["ok"] is True
        solo_dir = tmp_path / "profiles" / "solo"

        setup_logging(level=logging.INFO, data_dir=solo_dir)
        res = bridge.delete_profile("solo")
        assert res["ok"] is True
        assert not solo_dir.exists()
        assert res["data"]["deleted_profile_id"] == "solo"
        assert res["data"]["needs_onboarding"] is True
        assert res["data"]["available_profiles"] == []
    finally:
        _reset_smartplanner_logger()


def test_delete_profile_persistent_lock_returns_clean_message_never_raw_winerror(tmp_path: Path) -> None:
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    bridge.create_profile({"name": "Verrouille"})

    def fake_locked_delete(*_args, **_kwargs):
        raise PermissionError("[WinError 32] The process cannot access the file")

    with patch("src.ui.bridge.delete_profile_on_disk", side_effect=fake_locked_delete):
        res = bridge.delete_profile("verrouille")

    assert res["ok"] is False
    assert "WinError" not in res["error"]
    assert "verrouill" in res["error"].lower() or "ouvert" in res["error"].lower()
    # Le profil actif reste intact après échec
    assert bridge._profile == "verrouille"
    assert bridge._has_active_profile is True


def test_delete_profile_on_disk_handles_locked_non_critical_file_by_removing_config(tmp_path: Path) -> None:
    """Si un fichier non critique reste bloqué par un processus tiers, config.json est retiré et le profil disparaît."""
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    bridge.create_profile({"name": "Externe"})
    target_dir = tmp_path / "profiles" / "externe"
    lock_file = target_dir / "external.lock"
    lock_file.write_text("locked", encoding="utf-8")

    with patch("src.profiles.shutil.rmtree", side_effect=PermissionError("[WinError 32] locked")):
        deleted = delete_profile_on_disk("externe", root_dir=tmp_path)

    assert deleted is True
    assert not (target_dir / "config.json").exists()


def test_release_logging_handlers_for_dir_returns_zero_when_unrelated(tmp_path: Path) -> None:
    _reset_smartplanner_logger()
    try:
        other = tmp_path / "other"
        setup_logging(level=logging.INFO, data_dir=tmp_path / "root")
        assert release_logging_handlers_for_dir(other) == 0
    finally:
        _reset_smartplanner_logger()


def test_place_location_verification_status_and_no_silent_guessing(tmp_path: Path) -> None:
    """Un lieu saisi à la main ou sans coordonnées n'est jamais rattaché silencieusement."""
    from src.models import PlaceLocation

    empty_place = PlaceLocation()
    assert empty_place.status == "empty"
    assert empty_place.is_verified is False

    unverified = PlaceLocation(address="Université de Lorraine")
    assert unverified.status == "unverified"
    assert unverified.is_verified is False

    # Impossible d'être "verified" sans lat/lon
    forced_without_coords = PlaceLocation(address="Basic-Fit", status="verified")
    assert forced_without_coords.status == "unverified"
    assert forced_without_coords.is_verified is False

    manual = PlaceLocation(address="12 Impasse Privée, Metz", status="manual", source="manual")
    assert manual.status == "manual"
    assert manual.is_verified is False

    verified = PlaceLocation(
        label="Basic-Fit Pont-à-Mousson",
        address="Zone Commerciale, 54700 Pont-à-Mousson",
        city="Pont-à-Mousson",
        postcode="54700",
        lat=48.9032,
        lon=6.0541,
        source="photon",
    )
    assert verified.status == "verified"
    assert verified.is_verified is True

    # Création de profil avec lieux explicites (1 vérifié, 1 manuel, 1 non vérifié) : zéro appel réseau silencieux
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    with patch("src.ui.bridge.resolve_local_transport", side_effect=AssertionError("ne doit pas géocoder en silence")):
        res = bridge.create_profile(
            {
                "name": "Léa",
                "places": {
                    "home": {
                        "address": "10 Rue Victor Hugo, 54700 Pont-à-Mousson",
                        "city": "Pont-à-Mousson",
                        "postcode": "54700",
                        "lat": 48.9041,
                        "lon": 6.0539,
                        "status": "verified",
                        "source": "ban",
                    },
                    "work_or_school": {
                        "label": "Université de Lorraine — Campus Sciences",
                        "address": "Boulevard des Aiguillettes, 54500 Vandœuvre-lès-Nancy",
                        "city": "Vandœuvre-lès-Nancy",
                        "postcode": "54500",
                        "lat": 48.6652,
                        "lon": 6.1597,
                        "status": "verified",
                        "source": "photon",
                    },
                    "gym": {
                        "address": "Basic-Fit Pont-à-Mousson",
                        "status": "manual",
                        "source": "manual",
                    },
                },
                "commute_mode": "car",
            }
        )
    assert res["ok"] is True
    places = res["data"]["config"]["places"]
    assert places["home"]["status"] == "verified"
    assert places["home"]["lat"] == pytest.approx(48.9041)
    assert places["work_or_school"]["status"] == "verified"
    assert places["work_or_school"]["lat"] == pytest.approx(48.6652)
    assert places["gym"]["status"] == "manual"
    assert places["gym"]["lat"] is None


def test_search_places_disambiguates_pois_with_distance_and_handles_offline(tmp_path: Path) -> None:
    """search_places retourne plusieurs propositions claires (avec distance au domicile) et gère le hors-ligne."""
    import requests as _req
    from unittest.mock import MagicMock

    photon_payload = {
        "features": [
            {
                "geometry": {"coordinates": [6.1597, 48.6652]},
                "properties": {
                    "osm_id": 101,
                    "name": "Université de Lorraine - Campus Sciences",
                    "street": "Boulevard des Aiguillettes",
                    "postcode": "54500",
                    "city": "Vandœuvre-lès-Nancy",
                    "state": "Grand Est",
                    "country": "France",
                    "osm_key": "amenity",
                    "osm_value": "university",
                },
            },
            {
                "geometry": {"coordinates": [6.2289, 49.1095]},
                "properties": {
                    "osm_id": 102,
                    "name": "Université de Lorraine - Campus Bridoux",
                    "street": "Rue du Général Delestraint",
                    "postcode": "57070",
                    "city": "Metz",
                    "state": "Grand Est",
                    "country": "France",
                    "osm_key": "amenity",
                    "osm_value": "university",
                },
            },
        ]
    }
    ban_empty = {"features": []}

    def fake_get(url: str, **_kwargs):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "photon.komoot.io" in url:
            resp.json.return_value = photon_payload
        else:
            resp.json.return_value = ban_empty
        return resp

    bridge = SmartPlannerBridge(data_dir=tmp_path)
    with patch("src.services.location_transport_service.requests.get", side_effect=fake_get):
        res = bridge.search_places("Université de Lorraine", "work_or_school", 48.9041, 6.0539)

    assert res["ok"] is True
    data = res["data"]
    assert data["offline"] is False
    assert data["ambiguous"] is True
    assert len(data["suggestions"]) == 2
    assert data["suggestions"][0]["city"] == "Vandœuvre-lès-Nancy"
    assert data["suggestions"][1]["city"] == "Metz"
    assert data["suggestions"][0]["distance_km"] is not None
    assert data["suggestions"][0]["category"] == "Université / Campus"

    # Mode hors ligne -> flag offline=True + message guidé sans crash
    with patch("src.services.location_transport_service.requests.get", side_effect=_req.ConnectionError("offline")):
        off = bridge.search_places("Basic-Fit Pont-à-Mousson", "gym")
    assert off["ok"] is True
    assert off["data"]["offline"] is True
    assert off["data"]["suggestions"] == []
    assert "hors ligne" in off["data"]["error"].lower() or "manuelle" in off["data"]["error"].lower()


def test_numeric_stepper_css_hides_native_spinners_and_js_step_logic_works() -> None:
    """Les flèches natives WebKit/Gecko sont masquées et stepNumberValue borne correctement + Shift×5."""
    import json
    import shutil
    import subprocess

    css = Path("src/ui/web/styles.css").read_text(encoding="utf-8")
    assert "::-webkit-inner-spin-button" in css
    assert "::-webkit-outer-spin-button" in css
    assert "-moz-appearance: textfield;" in css
    assert ".sp-num-stepper" in css

    if shutil.which("node") is None:
        return

    script = r"""
const ui = require("./src/ui/web/js/ui/components.js");
console.log(JSON.stringify({
  inc: ui.stepNumberValue("30", 1, { min: 0, max: 180, step: 5 }),
  dec: ui.stepNumberValue("30", -1, { min: 0, max: 180, step: 5 }),
  shiftInc: ui.stepNumberValue("30", 1, { min: 0, max: 180, step: 5, shift: true }),
  clampMin: ui.stepNumberValue("0", -1, { min: 0, max: 180, step: 5 }),
  clampMax: ui.stepNumberValue("175", 1, { min: 0, max: 180, step: 5, shift: true }),
  emptyStart: ui.stepNumberValue("", 1, { min: 5, max: 120, step: 5 }),
}));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(res.stdout)
    assert out == {
        "inc": 35,
        "dec": 25,
        "shiftInc": 55,
        "clampMin": 0,
        "clampMax": 180,
        "emptyStart": 5,
    }


def test_places_picker_js_module_normalization_and_status_meta() -> None:
    """Vérifie le module frontend places_picker.js (états verified/manual/unverified/empty + balisage HTML)."""
    import json
    import shutil
    import subprocess

    html = Path("src/ui/web/index.html").read_text(encoding="utf-8")
    for expected_id in (
        "onboard-address-suggestions",
        "onboard-home-status",
        "onboard-school-suggestions",
        "onboard-school-status",
        "onboard-gym-suggestions",
        "onboard-gym-status",
        "onboard-unverified-banner",
        "settings-place-home-suggestions",
        "settings-place-school-suggestions",
        "settings-place-gym-suggestions",
    ):
        assert f'id="{expected_id}"' in html, f"ID manquant dans index.html : {expected_id}"

    if shutil.which("node") is None:
        return

    script = r"""
const pp = require("./src/ui/web/js/ui/places_picker.js");
const v = pp.normalizePlaceDraft({
  label: "Université de Lorraine — Campus Sciences",
  address: "Boulevard des Aiguillettes, 54500 Vandœuvre-lès-Nancy",
  city: "Vandœuvre-lès-Nancy",
  postcode: "54500",
  lat: 48.6652,
  lon: 6.1597,
  source: "photon",
});
const m = pp.normalizePlaceDraft({ address: "12 Rue Privée", status: "manual" });
const u = pp.normalizePlaceDraft("Basic-Fit Pont-à-Mousson");
const e = pp.normalizePlaceDraft(null);
console.log(JSON.stringify({
  vStatus: pp.computePlaceStatusMeta(v),
  mStatus: pp.computePlaceStatusMeta(m),
  uStatus: pp.computePlaceStatusMeta(u),
  eStatus: pp.computePlaceStatusMeta(e),
  mLat: m.lat,
}));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(res.stdout)
    assert out["vStatus"]["status"] == "verified"
    assert "Vérifié" in out["vStatus"]["badgeText"]
    assert "54500" in out["vStatus"]["detailText"]
    assert out["mStatus"]["status"] == "manual"
    assert out["mLat"] is None
    assert out["uStatus"]["status"] == "unverified"
    assert out["eStatus"]["status"] == "empty"


def test_places_mini_map_centering_barycenter_tiles_and_offline_contract() -> None:
    """Vérifie le calcul de centrage (domicile seul vs barycentre), les tuiles OSM et le repli hors-ligne."""
    import json
    import shutil
    import subprocess

    html = Path("src/ui/web/index.html").read_text(encoding="utf-8")
    assert 'id="onboard-places-map"' in html
    assert 'id="settings-places-map"' in html
    assert '<script src="js/ui/places_map.js"></script>' in html

    if shutil.which("node") is None:
        return

    script = r"""
const pm = require("./src/ui/web/js/ui/places_map.js");

const emptyVp = pm.computeMapViewport({}, 480, 180);

const homeOnlyVp = pm.computeMapViewport({
  home: { address: "10 Rue Victor Hugo", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9041, lon: 6.0539, status: "verified" },
  gym: { address: "Salle manuelle", status: "manual" },
}, 480, 180);

const multiVp = pm.computeMapViewport({
  home: { address: "10 Rue Victor Hugo", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9041, lon: 6.0539, status: "verified" },
  work_or_school: { label: "Université de Lorraine", city: "Vandœuvre-lès-Nancy", postcode: "54500", lat: 48.6652, lon: 6.1597, status: "verified" },
  gym: { label: "Basic-Fit", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9085, lon: 6.0492, status: "verified" },
}, 520, 180);

const placesAll = {
  home: { address: "10 Rue Victor Hugo", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9041, lon: 6.0539, status: "verified" },
  work_or_school: { label: "Université de Lorraine", city: "Vandœuvre-lès-Nancy", postcode: "54500", lat: 48.6652, lon: 6.1597, status: "verified" },
  gym: { label: "Basic-Fit", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9085, lon: 6.0492, status: "verified" },
};
const workFocusVp = pm.computeMapViewport(placesAll, 520, 180, { focusKey: "work_or_school" });
const gymFocusVp = pm.computeMapViewport(placesAll, 520, 180, { focusKey: "gym" });
const homeFocusVp = pm.computeMapViewport(placesAll, 520, 180, { focusKey: "home" });

// 3 lieux très proches au centre : anti-chevauchement des pins/labels
const clusteredPlaces = {
  home: { address: "10 Rue Victor Hugo", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9041, lon: 6.0539, status: "verified" },
  work_or_school: { label: "Lycée Marquette", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9044, lon: 6.0542, status: "verified" },
  gym: { label: "Basic-Fit", city: "Pont-à-Mousson", postcode: "54700", lat: 48.9042, lon: 6.0537, status: "verified" },
};
const clusteredVp = pm.computeMapViewport(clusteredPlaces, 520, 180);
let hasOverlap = false;
for (let i = 0; i < clusteredVp.points.length; i += 1) {
  for (let j = i + 1; j < clusteredVp.points.length; j += 1) {
    const a = clusteredVp.points[i];
    const b = clusteredVp.points[j];
    const overlapX = Math.abs(a.renderX - b.renderX) < (a.boxW + b.boxW) / 2;
    const overlapY = Math.abs(a.renderY - b.renderY) < (a.boxH + b.boxH) / 2;
    if (overlapX && overlapY) hasOverlap = true;
  }
}

// Sécurité tuiles : CARTO désactivé par défaut sans clé API, autorisé uniquement si clé explicite
const defaultTiles = pm.computeVisibleTiles(multiVp.centerLat, multiVp.centerLon, multiVp.zoom, 520, 180);
const cartoWithoutKeyTiles = pm.computeVisibleTiles(
  multiVp.centerLat,
  multiVp.centerLon,
  multiVp.zoom,
  520,
  180,
  pm.CARTO_TILE_URL_TEMPLATE
);
const cartoWithKeyTpl = pm.resolveTileUrlTemplate({ tileApiKey: "user-test-key" });
const cartoWithKeyTiles = pm.computeVisibleTiles(
  multiVp.centerLat,
  multiVp.centerLon,
  multiVp.zoom,
  520,
  180,
  cartoWithKeyTpl
);

console.log(JSON.stringify({
  emptyMode: emptyVp.mode,
  homeOnlyMode: homeOnlyVp.mode,
  homeOnlyCenter: [homeOnlyVp.centerLat, homeOnlyVp.centerLon],
  homeOnlyUnlocated: homeOnlyVp.unlocatedPlaces.length,
  multiMode: multiVp.mode,
  multiCaption: pm.computeModeCaption(multiVp),
  multiPointsCount: multiVp.points.length,
  multiSegmentsCount: multiVp.segments.length,
  multiCenterLat: multiVp.centerLat,
  multiCenterLon: multiVp.centerLon,
  multiZoom: multiVp.zoom,
  workFocusMode: workFocusVp.mode,
  workFocusKey: workFocusVp.focusedKey,
  workFocusCaption: pm.computeModeCaption(workFocusVp),
  gymFocusCaption: pm.computeModeCaption(gymFocusVp),
  homeFocusCaption: pm.computeModeCaption(homeFocusVp),
  defaultTilesCount: defaultTiles.length,
  cartoWithoutKeyTilesCount: cartoWithoutKeyTiles.length,
  cartoWithKeyTilesCount: cartoWithKeyTiles.length,
  firstKeyTileUrl: cartoWithKeyTiles[0] ? cartoWithKeyTiles[0].url : "",
  cartoWithoutKeySafe: pm.isTileUrlSafe("https://basemaps.cartocdn.com/rastertiles/voyager/10/528/355.png"),
  cartoWithKeySafe: pm.isTileUrlSafe("https://basemaps.cartocdn.com/rastertiles/voyager/10/528/355.png?api_key=abc"),
  suspect403: pm.isSuspectTileResponse({ ok: false, status: 403 }),
  suspectEmpty: pm.isSuspectTileResponse({ ok: true, status: 200, headers: { get: () => "image/png" } }, { size: 0 }),
  suspectHtml: pm.isSuspectTileResponse({ ok: true, status: 200, headers: { get: () => "text/html" } }, { size: 512 }),
  clusteredHasOverlap: hasOverlap,
  clusteredAllInside: clusteredVp.points.every(
    (p) =>
      p.renderX - p.boxW / 2 >= 0 &&
      p.renderX + p.boxW / 2 <= 520 &&
      p.renderY - p.boxH / 2 >= 0 &&
      p.renderY + p.boxH / 2 <= 180
  ),
  clusteredShiftedCount: clusteredVp.points.filter((p) => p.wasShifted).length,
  allPinsInsideViewport: multiVp.points.every((p) => p.renderX >= 0 && p.renderX <= 520 && p.renderY >= 0 && p.renderY <= 180),
}));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(res.stdout)
    assert out["emptyMode"] == "empty"
    assert out["homeOnlyMode"] == "home"
    assert out["homeOnlyCenter"][0] == pytest.approx(48.9041, abs=1e-4)
    assert out["homeOnlyUnlocated"] == 1
    assert out["multiMode"] == "barycenter"
    assert out["multiCaption"] == "Vue d'ensemble (3 lieux)"
    assert out["multiPointsCount"] == 3
    assert out["multiSegmentsCount"] == 2
    assert out["multiCenterLat"] == pytest.approx((48.9041 + 48.6652 + 48.9085) / 3, abs=1e-4)
    assert out["multiCenterLon"] == pytest.approx((6.0539 + 6.1597 + 6.0492) / 3, abs=1e-4)
    assert out["workFocusMode"] == "focus"
    assert out["workFocusKey"] == "work_or_school"
    assert out["workFocusCaption"] == "Centré sur École / Travail"
    assert out["gymFocusCaption"] == "Centré sur Salle de sport"
    assert out["homeFocusCaption"] == "Centré sur le domicile"
    assert 5 <= out["multiZoom"] <= 15
    assert out["defaultTilesCount"] == 0
    assert out["cartoWithoutKeyTilesCount"] == 0
    assert out["cartoWithKeyTilesCount"] >= 2
    assert "api_key=user-test-key" in out["firstKeyTileUrl"]
    assert out["cartoWithoutKeySafe"] is False
    assert out["cartoWithKeySafe"] is True
    assert out["suspect403"] is True
    assert out["suspectEmpty"] is True
    assert out["suspectHtml"] is True
    assert out["clusteredHasOverlap"] is False
    assert out["clusteredAllInside"] is True
    assert out["clusteredShiftedCount"] >= 2
    assert out["allPinsInsideViewport"] is True

