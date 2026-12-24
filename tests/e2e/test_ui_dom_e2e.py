"""Tests E2E UI / DOM (Playwright + Edge/Chromium) câblés sur le vrai `SmartPlannerBridge`."""

from __future__ import annotations

from typing import Any, Callable
from unittest.mock import MagicMock, patch

import pytest
import requests

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_ui]


def _make_mock_response(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


def test_e2e_ui_navigation_tabs_recurring_and_four_advanced_accordions(
    make_ui_session: Callable[..., dict[str, Any]],
) -> None:
    """Navigation réelle entre les 5 onglets, `Réglages → Récurrents` et les 4 sous-accordéons `Avancé`."""
    sess = make_ui_session(precreate_profile={"name": "Clara", "commute_mode": "car"})
    page = sess["page"]

    # 1. Navigation entre les 5 onglets principaux
    nav_expectations = [
        ("#nav-overview", "#view-overview"),
        ("#nav-tasks", "#view-tasks"),
        ("#nav-planning", "#view-planning"),
        ("#nav-groceries", "#view-groceries"),
        ("#nav-settings", "#view-settings"),
    ]
    all_views = [v for _, v in nav_expectations]
    for nav_sel, view_sel in nav_expectations:
        page.click(nav_sel)
        assert "active" in (page.get_attribute(nav_sel, "class") or "")
        assert "active" in (page.get_attribute(view_sel, "class") or "")
        page.locator(view_sel).wait_for(state="visible", timeout=2000)
        for other_view in all_views:
            if other_view != view_sel:
                assert "active" not in (page.get_attribute(other_view, "class") or "")
                page.locator(other_view).wait_for(state="hidden", timeout=2000)

    # 2. Sous-onglet Réglages → Récurrents
    page.click('#settings-subtabs [data-settings-subtab="recurring"]')
    assert page.locator("#settings-pane-recurring").is_visible()
    assert not page.locator("#settings-pane-profile").is_visible()

    # 3. Sous-onglet Réglages → Avancé (appearance) + 4 sous-accordéons repliés par défaut
    page.click('#settings-subtabs [data-settings-subtab="appearance"]')
    assert page.locator("#settings-pane-appearance").is_visible()

    parent_acc = page.locator("#settings-advanced-accordion")
    assert parent_acc.evaluate("el => el.open") is False
    parent_acc.locator("> summary").click()
    assert parent_acc.evaluate("el => el.open") is True

    sub_accordions = [
        ("#advanced-accordion-ai", "#input-ai-proxy-url"),
        ("#card-ai-provider", "#sel-ai-provider"),
        ("#card-tasks-api", "#input-tasks-api-url"),
        ("#card-ota-manifest-url", "#input-update-manifest-url"),
    ]
    for acc_sel, inner_field_sel in sub_accordions:
        acc = page.locator(acc_sel)
        assert acc.evaluate("el => el.open") is False, f"{acc_sel} devrait être replié par défaut"
        acc.locator("> summary").click()
        assert acc.evaluate("el => el.open") is True, f"{acc_sel} devrait s'ouvrir au clic"
        assert page.locator(inner_field_sel).is_visible()

    assert sess["page_errors"] == []


def test_e2e_ui_numeric_steppers_buttons_shift_keyboard_and_wheel_lock(
    make_ui_session: Callable[..., dict[str, Any]],
) -> None:
    """Champs numériques : spinners natifs masqués, boutons −/+, clavier Shift×5, bornes et blocage molette."""
    sess = make_ui_session(precreate_profile={"name": "Hugo"})
    page = sess["page"]

    page.click("#nav-settings")
    page.click('#settings-subtabs [data-settings-subtab="profile"]')
    assert page.locator("#settings-pane-profile").is_visible()

    # 1. Vérifie que la règle CSS de masquage des spinners natifs est bien active dans la feuille chargée
    has_spinner_hide_rule = page.evaluate(
        """() => {
          for (const sheet of Array.from(document.styleSheets || [])) {
            let rules;
            try { rules = sheet.cssRules; } catch { continue; }
            for (const rule of Array.from(rules || [])) {
              const txt = rule.cssText || "";
              if (txt.includes("-webkit-inner-spin-button") && txt.includes("none")) {
                return true;
              }
            }
          }
          return false;
        }"""
    )
    assert has_spinner_hide_rule is True

    # 2. Cible le champ `#input-morning-prep` (min=0, max=180, step=5, def=30)
    inp = page.locator("#input-morning-prep")
    assert inp.get_attribute("data-sp-num-enhanced") == "1"
    wrapper = inp.locator("xpath=..")
    assert "sp-num-stepper" in (wrapper.get_attribute("class") or "")

    btn_dec = wrapper.locator('[data-sp-step="-1"]')
    btn_inc = wrapper.locator('[data-sp-step="1"]')
    assert btn_dec.is_visible()
    assert btn_inc.is_visible()

    # Valeur initiale = 30
    assert inp.input_value() == "30"

    # Clic + / -
    btn_inc.click()
    assert inp.input_value() == "35"
    btn_dec.click()
    assert inp.input_value() == "30"

    # Clavier ArrowUp / Shift+ArrowUp (step * 5 = +25) / Shift+ArrowDown
    inp.focus()
    page.keyboard.press("ArrowUp")
    assert inp.input_value() == "35"
    page.keyboard.press("Shift+ArrowUp")
    assert inp.input_value() == "60"
    page.keyboard.press("Shift+ArrowDown")
    assert inp.input_value() == "35"
    page.keyboard.press("ArrowDown")
    assert inp.input_value() == "30"

    # Clamping max (180) et min (0) + désactivation des boutons aux bornes
    inp.fill("175")
    inp.focus()
    page.keyboard.press("Shift+ArrowUp")
    assert inp.input_value() == "180"
    assert btn_inc.is_disabled()

    inp.fill("5")
    inp.focus()
    page.keyboard.press("Shift+ArrowDown")
    assert inp.input_value() == "0"
    assert btn_dec.is_disabled()

    # Blocage molette (wheel) sur l'input focusé
    inp.fill("30")
    inp.focus()
    inp.evaluate(
        """el => {
          el.dispatchEvent(new WheelEvent("wheel", { deltaY: -120, bubbles: true, cancelable: true }));
          el.dispatchEvent(new WheelEvent("wheel", { deltaY: 120, bubbles: true, cancelable: true }));
        }"""
    )
    assert inp.input_value() == "30"

    assert sess["page_errors"] == []


def test_e2e_ui_places_picker_and_minimap_home_barycenter_and_offline_fallback(
    make_ui_session: Callable[..., dict[str, Any]],
) -> None:
    """Sélecteur de lieux + mini-carte : domicile seul -> barycentre -> repli hors ligne (tuiles + recherche)."""
    home_ban = {
        "features": [
            {
                "geometry": {"coordinates": [6.0539, 48.9041]},
                "properties": {
                    "id": "ban-home-1",
                    "label": "10 Rue Victor Hugo 54700 Pont-à-Mousson",
                    "name": "10 Rue Victor Hugo",
                    "postcode": "54700",
                    "city": "Pont-à-Mousson",
                    "type": "housenumber",
                },
            }
        ]
    }
    school_photon = {
        "features": [
            {
                "geometry": {"coordinates": [6.1597, 48.6652]},
                "properties": {
                    "osm_id": 501,
                    "name": "Université de Lorraine - Campus Sciences",
                    "street": "Boulevard des Aiguillettes",
                    "postcode": "54500",
                    "city": "Vandœuvre-lès-Nancy",
                    "state": "Grand Est",
                    "country": "France",
                    "osm_key": "amenity",
                    "osm_value": "university",
                },
            }
        ]
    }

    def fake_geo_get(url: str, params: dict[str, Any] | None = None, **_kwargs: Any) -> MagicMock:
        q = str((params or {}).get("q", "")).lower()
        if "victor hugo" in q and "api-adresse.data.gouv.fr" in url:
            return _make_mock_response(home_ban)
        if "lorraine" in q and "photon.komoot.io" in url:
            return _make_mock_response(school_photon)
        return _make_mock_response({"features": []})

    # --- Phase A : Domicile seul -> Barycentre (en ligne avec tuiles mockées 200) ---
    sess = make_ui_session(precreate_profile={"name": "Léa"}, block_osm_tiles=False)
    page = sess["page"]
    page.click("#nav-settings")
    page.click('#settings-subtabs [data-settings-subtab="profile"]')

    with patch("src.services.location_transport_service.requests.get", side_effect=fake_geo_get):
        # 1. Sélection domicile vérifié
        page.fill("#input-place-home", "10 Rue Victor Hugo")
        home_item = page.locator("#settings-place-home-suggestions .ban-suggestion-item").first
        home_item.wait_for(state="visible", timeout=5000)
        home_item.click()

        assert "Vérifié" in (page.locator("#settings-place-home-status").text_content() or "")

        # Mini-carte en mode "domicile seul" : 1 pin domicile, 0 segment, pas de bouton "Tout voir"
        map_host = page.locator("#settings-places-map")
        map_host.locator(".places-map-pin.is-home").wait_for(state="visible", timeout=5000)
        assert map_host.locator(".places-map-pin").count() == 1
        assert map_host.locator(".places-map-route-line").count() == 0
        assert map_host.locator('[data-map-action="fit-all"]').count() == 0
        assert "hors ligne" not in (map_host.locator(".places-map-status-chip").text_content() or "").lower()

        # 2. Ajout École / Travail vérifié -> passage en mode barycentre
        page.fill("#input-profile-school", "Université de Lorraine")
        school_item = page.locator("#settings-place-school-suggestions .ban-suggestion-item").first
        school_item.wait_for(state="visible", timeout=5000)
        school_item.click()

        assert "Vérifié" in (page.locator("#settings-place-school-status").text_content() or "")

        # Mini-carte en mode barycentre (vue schématique hors ligne par défaut : zéro tuile CARTO sans clé)
        map_host.locator(".places-map-pin.is-work").wait_for(state="visible", timeout=5000)
        map_host.locator(".places-map-viewport.is-offline").wait_for(state="visible", timeout=5000)
        assert map_host.locator(".places-map-tile").count() == 0
        assert map_host.locator(".places-map-attrib").count() == 0
        assert map_host.locator(".places-map-pin").count() == 2
        assert map_host.locator(".places-map-route-line").count() >= 1
        assert map_host.locator('[data-map-action="center-home"]').is_visible()
        assert map_host.locator('[data-map-action="fit-all"]').is_visible()
        assert map_host.locator(".places-map-status-chip").text_content() == "Vue d'ensemble (2 lieux)"

        # Clic sur École · Travail -> le chip de focus doit afficher "Centré sur École / Travail" (pas Domicile)
        map_host.locator('.places-map-legend-chip[data-map-focus="work_or_school"]').click()
        assert map_host.locator(".places-map-status-chip").text_content() == "Centré sur École / Travail"

        # Retour Domicile puis Tout voir
        map_host.locator('[data-map-action="center-home"]').click()
        assert map_host.locator(".places-map-status-chip").text_content() == "Centré sur le domicile"
        map_host.locator('[data-map-action="fit-all"]').click()
        assert map_host.locator(".places-map-status-chip").text_content() == "Vue d'ensemble (2 lieux)"

    # 3. Recherche hors ligne dans le champ salle de sport -> saisie manuelle explicite
    with patch(
        "src.services.location_transport_service.requests.get",
        side_effect=requests.ConnectionError("offline"),
    ):
        page.fill("#input-place-gym", "Basic-Fit Pont-à-Mousson")
        manual_btn = page.locator('#settings-place-gym-suggestions [data-place-manual="1"]')
        manual_btn.wait_for(state="visible", timeout=5000)
        manual_btn.click()
        assert "Saisie manuelle" in (page.locator("#settings-place-gym-status").text_content() or "")

    assert sess["page_errors"] == []

    # --- Phase B : Mini-carte en mode hors ligne (toutes les tuiles OSM échouent) ---
    offline_sess = make_ui_session(
        precreate_profile={
            "name": "OfflineMap",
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
                    "label": "Université de Lorraine",
                    "address": "Boulevard des Aiguillettes, 54500 Vandœuvre-lès-Nancy",
                    "city": "Vandœuvre-lès-Nancy",
                    "postcode": "54500",
                    "lat": 48.6652,
                    "lon": 6.1597,
                    "status": "verified",
                    "source": "photon",
                },
            },
        },
        block_osm_tiles=True,
    )
    off_page = offline_sess["page"]
    off_page.click("#nav-settings")
    off_page.click('#settings-subtabs [data-settings-subtab="profile"]')

    off_map = off_page.locator("#settings-places-map")
    off_map.locator(".places-map-viewport.is-offline").wait_for(state="visible", timeout=5000)
    assert off_map.locator(".places-map-attrib").count() == 0
    assert off_map.locator(".places-map-tile").count() == 0
    assert off_map.locator(".places-map-pin").count() == 2
    assert offline_sess["page_errors"] == []


def test_e2e_ui_minimap_tile_http_403_png_triggers_clean_offline_fallback(
    make_ui_session: Callable[..., dict[str, Any]],
) -> None:
    """Si un fournisseur de tuiles configuré répond HTTP 403 avec un PNG d'erreur, aucun PNG 403 n'est affiché et le repli hors ligne s'active."""
    sess = make_ui_session(
        precreate_profile={
            "name": "Tile403",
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
                    "label": "Université de Lorraine",
                    "address": "Boulevard des Aiguillettes, 54500 Vandœuvre-lès-Nancy",
                    "city": "Vandœuvre-lès-Nancy",
                    "postcode": "54500",
                    "lat": 48.6652,
                    "lon": 6.1597,
                    "status": "verified",
                    "source": "photon",
                },
            },
        },
        block_osm_tiles=False,
        tile_status=403,
    )
    page = sess["page"]
    page.click("#nav-settings")
    page.click('#settings-subtabs [data-settings-subtab="profile"]')

    map_host = page.locator("#settings-places-map")
    map_host.locator(".places-map-viewport").wait_for(state="visible", timeout=5000)

    # Active explicitement une clé API CARTO puis déclenche un re-rendu pour exercer la protection HTTP 403 / tuile suspecte
    page.evaluate(
        """() => {
          window.SmartPlanner = window.SmartPlanner || {};
          window.SmartPlanner.placesMapConfig = { tileApiKey: "test-invalid-key" };
        }"""
    )
    map_host.locator('[data-map-action="zoom-in"]').click()

    map_host.locator(".places-map-viewport.is-offline").wait_for(state="visible", timeout=5000)
    page.wait_for_function(
        """() => {
          const el = document.querySelector('#settings-places-map .places-map-status-chip');
          return el && el.textContent === 'Hors ligne · aperçu relatif';
        }""",
        timeout=5000,
    )
    assert map_host.locator(".places-map-status-chip").text_content() == "Hors ligne · aperçu relatif"
    assert map_host.locator(".places-map-attrib").count() == 0
    assert map_host.locator(".places-map-tile.is-loaded").count() == 0
    rendered_srcs = map_host.locator(".places-map-tile").evaluate_all(
        "els => els.map(el => el.getAttribute('src')).filter(Boolean)"
    )
    assert rendered_srcs == []
    assert map_host.locator(".places-map-pin").count() == 2
    assert sess["page_errors"] == []


def test_e2e_ui_minimap_close_pins_anti_overlap_and_zero_carto_requests_by_default(
    make_ui_session: Callable[..., dict[str, Any]],
) -> None:
    """Trois lieux très proches ne se chevauchent pas en vue d'ensemble et aucune requête CARTO n'est émise sans clé API."""
    sess = make_ui_session(
        precreate_profile={
            "name": "ClosePins",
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
                    "label": "Lycée Marquette",
                    "address": "Rue Marquette, 54700 Pont-à-Mousson",
                    "city": "Pont-à-Mousson",
                    "postcode": "54700",
                    "lat": 48.9044,
                    "lon": 6.0542,
                    "status": "verified",
                    "source": "photon",
                },
                "gym": {
                    "label": "Basic-Fit",
                    "address": "Centre-ville, 54700 Pont-à-Mousson",
                    "city": "Pont-à-Mousson",
                    "postcode": "54700",
                    "lat": 48.9042,
                    "lon": 6.0537,
                    "status": "verified",
                    "source": "photon",
                },
            },
        },
        block_osm_tiles=False,
    )
    page = sess["page"]
    carto_requests: list[str] = []
    page.on("request", lambda req: carto_requests.append(req.url) if "cartocdn.com" in req.url else None)

    page.click("#nav-settings")
    page.click('#settings-subtabs [data-settings-subtab="profile"]')

    map_host = page.locator("#settings-places-map")
    viewport = map_host.locator(".places-map-viewport.is-offline")
    viewport.wait_for(state="visible", timeout=5000)

    pins = map_host.locator(".places-map-pin")
    assert pins.count() == 3
    assert carto_requests == []
    assert map_host.locator(".places-map-tile").count() == 0
    assert map_host.locator(".places-map-attrib").count() == 0

    vp_box = viewport.bounding_box()
    assert vp_box is not None

    pin_boxes = [pins.nth(i).bounding_box() for i in range(3)]
    assert all(b is not None for b in pin_boxes)

    # Aucun chevauchement 2 à 2 entre Domicile, École · Travail et Sport
    for i in range(len(pin_boxes)):
        b1 = pin_boxes[i]
        assert b1["x"] >= vp_box["x"] - 1
        assert b1["x"] + b1["width"] <= vp_box["x"] + vp_box["width"] + 1
        assert b1["y"] >= vp_box["y"] - 1
        assert b1["y"] + b1["height"] <= vp_box["y"] + vp_box["height"] + 1
        for j in range(i + 1, len(pin_boxes)):
            b2 = pin_boxes[j]
            intersects_x = b1["x"] < b2["x"] + b2["width"] and b2["x"] < b1["x"] + b1["width"]
            intersects_y = b1["y"] < b2["y"] + b2["height"] and b2["y"] < b1["y"] + b1["height"]
            assert not (intersects_x and intersects_y), f"Chevauchement détecté entre pins {i} ({b1}) et {j} ({b2})"

    assert sess["page_errors"] == []
