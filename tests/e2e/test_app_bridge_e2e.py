"""Tests applicatifs / E2E du pont Python (`SmartPlannerBridge`), des profils, lieux, courses (T27) et OTA."""

from __future__ import annotations

import http.server
import json
import logging
import socketserver
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.paths import get_log_file_path, setup_logging
from src.ui.bridge import SmartPlannerBridge
from src.version import APP_VERSION, DEFAULT_UPDATE_MANIFEST_URL, is_universal_version, parse_version

pytestmark = pytest.mark.e2e


class _ManifestServer:
    """Serveur HTTP local réel servant un manifeste OTA `latest.json` modifiable à la volée."""

    def __init__(self, initial_payload: dict[str, Any]) -> None:
        self.payload = initial_payload
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                body = json.dumps(parent.payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}/latest.json"

    def __enter__(self) -> "_ManifestServer":
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


def test_e2e_profile_lifecycle_switch_delete_active_without_winerror32_and_relaunch(
    tmp_path: Path,
    clean_logger: None,
) -> None:
    """Parcours complet : création -> données isolées -> bascule -> suppression profil actif (sans WinError 32) -> onboarding."""
    bridge = SmartPlannerBridge(data_dir=tmp_path)

    # 0. Démarrage à froid sans profil -> onboarding requis
    boot = bridge.get_initial_state(fast_boot=True)
    assert boot["ok"] is True
    assert boot["data"]["needs_onboarding"] is True
    assert boot["data"]["available_profiles"] == []

    # 1. Création du profil 1 (Camille) + écriture de courses isolées
    c1 = bridge.create_profile({"name": "Camille", "commute_mode": "car"})
    assert c1["ok"] is True
    assert c1["data"]["profile_id"] == "camille"
    save_g1 = bridge.save_grocery_items([{"name": "Pâtes complètes", "store": "Supermarché", "quantity": "2"}])
    assert save_g1["ok"] is True

    # 2. Création du profil 2 (Alex) + données distinctes
    c2 = bridge.create_profile({"name": "Alex", "commute_mode": "transit"})
    assert c2["ok"] is True
    assert c2["data"]["profile_id"] == "alex"
    save_g2 = bridge.save_grocery_items([{"name": "Café moulu", "store": "Supermarché", "quantity": "1"}])
    assert save_g2["ok"] is True

    # 3. Bascule vers Camille -> vérifie l'étanchéité complète des données entre profils
    sw1 = bridge.switch_profile("camille")
    assert sw1["ok"] is True
    assert sw1["data"]["profile_id"] == "camille"
    camille_items = [it["name"] for it in sw1["data"]["config"]["grocery_items"]]
    assert camille_items == ["Pâtes complètes"]

    # 4. Re-bascule vers Alex et ouverture d'un FileHandler actif DANS son dossier (cas historique WinError 32)
    sw2 = bridge.switch_profile("alex")
    assert sw2["ok"] is True
    assert sw2["data"]["profile_id"] == "alex"
    alex_dir = tmp_path / "profiles" / "alex"
    assert alex_dir.is_dir()

    lg = setup_logging(level=logging.INFO, data_dir=alex_dir)
    lg.info("Simulation de log ouvert dans le profil actif alex")
    assert get_log_file_path(alex_dir).is_file()

    # 5. Suppression du profil actif Alex -> aucun WinError 32, bascule auto vers Camille
    del_alex = bridge.delete_profile("alex")
    assert del_alex["ok"] is True
    assert not alex_dir.exists()
    assert del_alex["data"]["deleted_profile_id"] == "alex"
    assert del_alex["data"]["profile_id"] == "camille"
    assert del_alex["data"]["needs_onboarding"] is False
    assert [p["id"] for p in del_alex["data"]["available_profiles"]] == ["camille"]

    # 6. Redémarrage complet (nouvelle instance Bridge) -> retrouve Camille et ses courses
    restarted = SmartPlannerBridge(data_dir=tmp_path)
    state_after_restart = restarted.get_initial_state(fast_boot=True)
    assert state_after_restart["ok"] is True
    assert state_after_restart["data"]["needs_onboarding"] is False
    assert state_after_restart["data"]["profile_id"] == "camille"
    assert [it["name"] for it in state_after_restart["data"]["config"]["grocery_items"]] == ["Pâtes complètes"]

    # 7. Suppression du dernier profil actif Camille -> retour propre sur l'onboarding
    camille_dir = tmp_path / "profiles" / "camille"
    setup_logging(level=logging.INFO, data_dir=camille_dir)
    del_camille = restarted.delete_profile("camille")
    assert del_camille["ok"] is True
    assert not camille_dir.exists()
    assert del_camille["data"]["needs_onboarding"] is True
    assert del_camille["data"]["available_profiles"] == []

    # 8. Redémarrage après suppression du dernier profil -> onboarding propre, re-création possible
    restarted_empty = SmartPlannerBridge(data_dir=tmp_path)
    empty_state = restarted_empty.get_initial_state(fast_boot=True)
    assert empty_state["ok"] is True
    assert empty_state["data"]["needs_onboarding"] is True
    recreated = restarted_empty.create_profile({"name": "Nouveau Profil"})
    assert recreated["ok"] is True
    assert recreated["data"]["profile_id"] == "nouveau-profil"


def test_e2e_search_places_ambiguous_offline_and_groceries_t27_local_fallback(
    tmp_path: Path,
    clean_logger: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parcours lieux ambigus + hors ligne + repli local déterministe courses (T27) sans adresse ni IA."""
    bridge = SmartPlannerBridge(data_dir=tmp_path)
    created = bridge.create_profile({"name": "Nora"})
    assert created["ok"] is True

    photon_ambiguous = {
        "features": [
            {
                "geometry": {"coordinates": [6.1597, 48.6652]},
                "properties": {
                    "osm_id": 201,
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
                    "osm_id": 202,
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

    def fake_get(url: str, **_kwargs: Any) -> MagicMock:
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = photon_ambiguous if "photon.komoot.io" in url else {"features": []}
        return resp

    # 1. Recherche ambiguë -> plusieurs suggestions distinctes avec distance au domicile
    with patch("src.services.location_transport_service.requests.get", side_effect=fake_get):
        res = bridge.search_places("Université de Lorraine", "work_or_school", 48.9041, 6.0539)
    assert res["ok"] is True
    assert res["data"]["offline"] is False
    assert res["data"]["ambiguous"] is True
    assert len(res["data"]["suggestions"]) == 2
    cities = {s["city"] for s in res["data"]["suggestions"]}
    assert cities == {"Vandœuvre-lès-Nancy", "Metz"}
    assert all(s["distance_km"] is not None for s in res["data"]["suggestions"])

    # 2. Fallback hors ligne / sans réseau -> pas de crash, flag offline=True et message guidé
    for exc in (requests.ConnectionError("network unreachable"), requests.Timeout("timed out")):
        with patch("src.services.location_transport_service.requests.get", side_effect=exc):
            off = bridge.search_places("Basic-Fit Pont-à-Mousson", "gym")
        assert off["ok"] is True
        assert off["data"]["offline"] is True
        assert off["data"]["suggestions"] == []
        assert off["data"]["error"]
        assert "hors ligne" in off["data"]["error"].lower() or "manuelle" in off["data"]["error"].lower()

    # 3. T27 — Repli local courses sans adresse domicile, sans magasin géolocalisé et sans IA
    for env_key in ("GEMINI_API_KEY", "DEFAULT_GEMINI_API_KEY", "SMARTPLANNER_AI_PROXY_URL"):
        monkeypatch.delenv(env_key, raising=False)
    items = [
        {"name": "Lait demi-écrémé", "store": "Supermarché", "quantity": "2L"},
        {"name": "Pommes Gala", "store": "Supermarché", "quantity": "1 kg"},
    ]
    saved = bridge.save_grocery_items(items)
    assert saved["ok"] is True

    opt = bridge.optimize_groceries(items, departure_mode="home")

    assert opt["ok"] is True, f"T27 ne doit jamais échouer brutalement : {opt}"
    data = opt["data"]
    assert len(data["stops"]) == 1
    assert data["stops"][0]["store"] == "Supermarché"
    aisle_names = {a["aisle"] for a in data["stops"][0]["aisles"]}
    assert "Frais" in aisle_names
    assert "Réglages → Transports" in data["assistant_summary"]
    assert "traceback" not in json.dumps(data, ensure_ascii=False).lower()


def test_e2e_ota_universal_channel_isolation_over_real_http(
    tmp_path: Path,
    clean_logger: None,
) -> None:
    """Le canal universal ne propose jamais une release `main` (v0.3.0 / 0.9.0 sans -universal)."""
    assert is_universal_version(APP_VERSION) is True
    assert DEFAULT_UPDATE_MANIFEST_URL == ""

    bridge = SmartPlannerBridge(data_dir=tmp_path)
    bridge.create_profile({"name": "OTAUser"})

    # 1. Sans URL configurée -> jamais de fallback silencieux sur `main` / `releases/latest`
    unconfigured = bridge.check_for_updates("")
    assert unconfigured["ok"] is True
    assert unconfigured["data"]["status"] == "error"
    assert "universal" in unconfigured["data"]["error"].lower()

    valid_sha = "a" * 64
    with _ManifestServer(
        {
            "version": "v0.3.0",
            "url": "https://example.invalid/SmartPlanner-v0.3.0.zip",
            "sha256": valid_sha,
            "notes": "Release branche main",
        }
    ) as srv:
        # 2. Manifeste `main` v0.3.0 -> jamais proposé (et aucun téléchargement armé)
        r_main_old = bridge.check_for_updates(srv.url)
        assert r_main_old["ok"] is True
        assert r_main_old["data"]["status"] == "up_to_date"
        assert bridge.start_update_download()["ok"] is False

        # 3. Manifeste `main` avec numéro supérieur (0.9.0 ou 2.0.0) sans suffixe `-universal` -> JAMAIS proposé
        for non_universal_ver in ("0.9.0", "v1.0.0", "2.4.0"):
            srv.payload = {
                "version": non_universal_ver,
                "url": f"https://example.invalid/SmartPlanner-{non_universal_ver}.zip",
                "sha256": valid_sha,
                "notes": "Branche main future",
            }
            r_main_high = bridge.check_for_updates(srv.url)
            assert r_main_high["ok"] is True
            assert r_main_high["data"]["status"] == "up_to_date", (
                f"Une release non-universal ({non_universal_ver}) ne doit jamais être proposée sur {APP_VERSION}"
            )
            assert bridge.start_update_download()["ok"] is False

        # 4. Même version universal -> up_to_date
        srv.payload = {
            "version": APP_VERSION,
            "url": f"https://example.invalid/SmartPlanner-{APP_VERSION}.zip",
            "sha256": valid_sha,
            "notes": "Même version",
        }
        r_same = bridge.check_for_updates(srv.url)
        assert r_same["ok"] is True
        assert r_same["data"]["status"] == "up_to_date"

        # 5. Nouvelle version `-universal` -> proposée proprement
        major, minor, patch = parse_version(APP_VERSION)
        next_universal_ver = f"{major}.{minor}.{patch + 1}-universal"
        srv.payload = {
            "version": next_universal_ver,
            "url": f"https://example.invalid/SmartPlanner-{next_universal_ver}.zip",
            "sha256": valid_sha,
            "notes": "Correctifs universal",
        }
        r_new = bridge.check_for_updates(srv.url)
        assert r_new["ok"] is True
        assert r_new["data"]["status"] == "update_available"
        assert r_new["data"]["latest_version"] == next_universal_ver
        assert r_new["data"]["notes"] == "Correctifs universal"
