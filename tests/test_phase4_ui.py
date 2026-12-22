"""Tests unitaires et bout-en-bout de la couche UI pywebview (`SmartPlannerBridge` & `src/ui/web/`)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.models import (
    CalendarEvent,
    CourseType,
    EventSource,
    GoogleCalendarInfo,
)
from src.paths import get_resource_path
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.app import get_web_index_path
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


class _SimpleHTMLValidator(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        for k, v in attrs:
            if k == "id" and v:
                self.ids.add(v)


def test_web_assets_and_icon_exist_and_are_valid() -> None:
    index_path = get_web_index_path()
    css_path = index_path.parent / "styles.css"
    js_path = index_path.parent / "app.js"
    ico_path = get_resource_path("assets", "icon.ico")

    assert index_path.is_file()
    assert css_path.is_file()
    assert js_path.is_file()
    assert ico_path.is_file()

    html_text = index_path.read_text(encoding="utf-8")
    css_text = css_path.read_text(encoding="utf-8")
    js_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(index_path.parent.rglob("*.js")))

    parser = _SimpleHTMLValidator()
    parser.feed(html_text)
    assert "view-tasks" in parser.ids
    assert "view-planning" in parser.ids
    assert "view-settings" in parser.ids
    assert "week-grid" in parser.ids
    assert "week-nav-bar" in parser.ids
    assert "btn-week-prev" in parser.ids
    assert "btn-week-today" in parser.ids
    assert "btn-week-next" in parser.ids
    assert "task-options-bar" in parser.ids
    assert "task-duration-input" in parser.ids
    assert "task-max-session" in parser.ids
    assert "task-cognitive-load" in parser.ids
    assert "task-avoid-after-courses" in parser.ids
    assert "task-free-days-only" in parser.ids
    assert "task-buffer-next" in parser.ids
    assert "card-routines" in parser.ids
    assert "routines-tracker-list" in parser.ids
    assert "card-meal-plan" in parser.ids
    assert "btn-meals-to-groceries" in parser.ids
    assert "meal-ingredients-preview" in parser.ids
    assert "btn-confirm-meal-groceries" in parser.ids
    assert "view-appointments" in parser.ids
    assert "appointment-alert-banner" in parser.ids
    assert "btn-banner-book-appointment" in parser.ids
    assert "card-user-identity" in parser.ids
    assert "btn-confirm-proposals" in parser.ids
    assert "input-course-grace" in parser.ids
    assert "card-transit" in parser.ids
    assert "btn-update-transvilles" in parser.ids
    assert "toggle-tram-enabled" in parser.ids
    assert "card-dynamic-rules" in parser.ids
    assert "view-groceries" in parser.ids
    assert "card-appearance" in parser.ids
    assert "theme-presets-grid" in parser.ids
    assert "category-colors-grid" in parser.ids

    # Vérifier le sous-titre renommé (sans UPHF) et le champ quantité clarifié
    from src.ui.app import WINDOW_TITLE

    assert WINDOW_TITLE == "SmartPlanner — Assistant planning"
    assert "<title>SmartPlanner — Assistant planning</title>" in html_text
    assert '<span class="brand-sub">Assistant planning</span>' in html_text
    assert "Assistant planning UPHF" not in html_text
    assert "Assistant Planning UPHF" not in html_text
    assert "Quantité / Unité (ex: 500 g, 1 kg, 6 pièces, 2 lots)" in html_text
    assert 'placeholder="ex: 500 g, 1 kg, 4 unités..."' in html_text
    assert "Qté (optionnel)" not in html_text
    assert "Supermarché" in js_text
    assert "Chemin Vert" not in js_text

    # Vérifier la fiche Transports généralisée + pack campus optionnel (masqué par défaut)
    assert "Adresse locale &amp; Transports à proximité" in html_text
    assert "btn-geocode-address" in html_text
    assert "sel-transport-campus-pack" in html_text
    assert 'id="transvilles-pack-block"' in html_text
    assert '<span class="toggle-label">Actif</span>' in html_text
    assert "white-space: nowrap;" in css_text
    assert "tertiales" not in html_text.lower()
    assert "tertiales" not in js_text.lower()
    assert "campus-commutes-grid" not in html_text
    assert "tram-campus-grid" not in html_text

    # Vérifier les 3 exemples neutres demandés et l'absence de chimie/sport dans la barre d'exemples
    assert "Finir le compte-rendu de TP 1h30 avant jeudi" in html_text
    assert "Faire les courses 1h demain en fin d'aprèm" in html_text
    assert "Préparer ma présentation 2h avant vendredi" in html_text
    assert "chimie" not in html_text.lower()
    examples_match = re.search(r'id="task-examples-bar".*?</div>', html_text, re.DOTALL)
    assert examples_match is not None
    assert re.search(r"\bsport\b", examples_match.group(0), re.IGNORECASE) is None

    # Vérifier les 3 lieux nommés et les objectifs de sommeil + préparation matin
    assert "input-place-home" in parser.ids
    assert "input-profile-school" in parser.ids
    assert "input-place-gym" in parser.ids
    assert "input-morning-prep" in parser.ids
    assert "input-onboard-gym" in parser.ids
    assert "input-onboard-morning-prep" in parser.ids
    assert "Objectif de coucher" in html_text
    assert "Objectif de réveil" in html_text
    assert "Temps de préparation le matin (min)" in html_text

    # Vérifier la nouvelle typographie éditoriale et les 4 thèmes [data-theme="..."]
    assert "Playfair+Display" in html_text
    assert "Plus+Jakarta+Sans" in html_text
    assert 'data-theme="night-bordeaux"' in html_text
    assert "btn-apply-theme-colors" in parser.ids
    assert '"Playfair Display"' in css_text
    assert '"Plus Jakarta Sans"' in css_text
    assert "#0F0406" in css_text
    assert "#651926" in css_text
    assert '[data-theme="jungle-brass"]' in css_text
    assert '[data-theme="botanical-cream"]' in css_text
    assert '[data-theme="matcha-bone"]' in css_text
    assert "tabular-nums" in css_text
    assert "repeat(7" in css_text

    # Vérifier les appels bridge côté JS
    for method in (
        "get_initial_state",
        "refresh_agenda",
        "set_week_offset",
        "save_routines",
        "toggle_routine_completion",
        "generate_proposal",
        "confirm_proposals",
        "connect_google",
        "disconnect_google",
        "import_local_ics",
        "create_profile",
        "rename_profile",
        "delete_profile",
        "switch_profile",
        "save_settings",
        "update_transvilles_schedule",
        "sync_dynamic_rules",
        "optimize_groceries",
        "confirm_grocery_slot",
        "generate_groceries_from_meals",
        "apply_meal_groceries",
        "suggest_weekly_meals",
        "save_appointment_requests",
        "search_appointment_slots",
        "confirm_and_book_appointment",
    ):
        assert method in js_text

    # Build public universal : aucun bouton "Restaurer la clé par défaut" dans l'UI
    assert "btn-restore-key" not in html_text
    assert "Restaurer la clé par défaut" not in html_text


def _build_test_bridge(
    tmp_path: Path,
    *,
    google_connected: bool = True,
) -> tuple[SmartPlannerBridge, MagicMock, MagicMock, ConfigManager]:
    data_dir = tmp_path / "appdata"
    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_GEMINI_API_KEY=AIza-bridge-default-key\n", encoding="utf-8")
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=env_file)

    now = datetime.now(PARIS).replace(hour=9, minute=0, second=0, microsecond=0)
    day1 = now + timedelta(days=1)
    day2 = now + timedelta(days=2)
    day3 = now + timedelta(days=3)

    ics_service = ICSService(data_dir=data_dir)
    # Écrire un vrai fichier .ics UPHF dans le cache (jours +1 et +3 pour rester indépendant de l'heure locale)
    d1_str = day1.strftime("%Y%m%d")
    d3_str = day3.strftime("%Y%m%d")
    sample_ics = f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:bridge-cm-1
DTSTART:{d1_str}T073000Z
DTEND:{d1_str}T093000Z
SUMMARY:CM : SYNTHESE LOGIQUE
LOCATION:CLAUDIN LE JEUNE 2 - E11
END:VEVENT
BEGIN:VEVENT
UID:bridge-hol-1
DTSTART:{d3_str}T070000Z
DTEND:{d3_str}T180000Z
SUMMARY:RES
DESCRIPTION:Pause pédagogique
END:VEVENT
END:VCALENDAR
""".encode("utf-8")
    ics_service.cache_path.write_bytes(sample_ics)

    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = google_connected
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="alice@gmail.com", summary="alice@gmail.com", primary=True),
        GoogleCalendarInfo(id="edt-uphf@group.calendar.google.com", summary="EDT UPHF Android"),
    ]
    fake_google.fetch_events.return_value = [
        CalendarEvent(
            id="gcal-party-1",
            title="Soirée Tonus",
            start=day1.replace(hour=22, minute=0),
            end=day2.replace(hour=2, minute=0),
            source=EventSource.GOOGLE_PERSONAL,
        )
    ]
    fake_google.create_events_batch.return_value = [{"id": "gcal-created-1"}]

    # Proposition Gemini valide située à J+2 après-midi (après 11h00 + déjeuner)
    prop_start = day2.replace(hour=14, minute=0)
    prop_end = day2.replace(hour=15, minute=30)
    fake_gemini_client = MagicMock()
    fake_gemini_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Compte-rendu de TP",
                        "description": "Rédiger et relire le compte-rendu.",
                        "start_iso": prop_start.isoformat(),
                        "end_iso": prop_end.isoformat(),
                        "slot_id": "S1",
                        "original_task": "Finir le compte-rendu de TP 1h30 avant jeudi",
                        "rationale": "Placé demain après-midi après ta matinée de récupération.",
                        "category": "etudes",
                    }
                ],
                "unscheduled_tasks": [
                    {
                        "task": "Tâche impossible",
                        "reason": "Aucun créneau compatible.",
                    }
                ],
                "assistant_summary": "Ton compte-rendu est planifié demain après-midi.",
            },
            ensure_ascii=False,
        )
    )
    gemini_service = GeminiSchedulerService(api_key="AIza-test", client=fake_gemini_client)

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        config_manager=cfg_manager,
        ics_service=ics_service,
        google_service=fake_google,
        gemini_service=gemini_service,
    )
    return bridge, fake_google, fake_gemini_client, cfg_manager


def test_bridge_end_to_end_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, fake_google, _fake_gemini, cfg_manager = _build_test_bridge(tmp_path)

    # 1. get_initial_state() + sérialisation JSON stricte
    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    json.dumps(init_resp)  # doit être 100% JSON sérialisable pour pywebview

    init_data = init_resp["data"]
    assert init_data["google_connected"] is True
    assert init_data["google_email"] == "alice@gmail.com"
    assert len(init_data["calendars"]) == 2
    assert len(init_data["agenda"]["days"]) == 7

    # Vérifier la grille Lundi -> Dimanche : aujourd'hui est mis en évidence sur sa vraie colonne,
    # et les événements J+1 / J+2 / J+3 apparaissent sur leurs dates respectives s'ils sont dans la semaine courante
    days = init_data["agenda"]["days"]
    today_date = datetime.now(PARIS).date()
    assert days[0]["short_label"].startswith("Lun ")
    assert days[6]["short_label"].startswith("Dim ")
    assert days[today_date.weekday()]["is_today"] is True
    assert sum(1 for d in days if d["is_today"]) == 1

    days_by_iso = {d["date_iso"]: d for d in days}
    d1_iso = (today_date + timedelta(days=1)).isoformat()
    d2_iso = (today_date + timedelta(days=2)).isoformat()
    d3_iso = (today_date + timedelta(days=3)).isoformat()
    if d1_iso in days_by_iso:
        assert any(item["category"] == "course" for item in days_by_iso[d1_iso]["items"])
        assert any(item["category"] == "commute" for item in days_by_iso[d1_iso]["items"])
    if d2_iso in days_by_iso:
        assert days_by_iso[d2_iso]["party_alert"] is not None
        assert days_by_iso[d2_iso]["party_alert"]["until"] == "11h00"
    if d3_iso in days_by_iso:
        assert days_by_iso[d3_iso]["is_holiday"] is True

    # 2. generate_proposal() + aperçu IA ajouté dans l'agenda
    gen_resp = bridge.generate_proposal(["Finir le compte-rendu de TP 1h30 avant jeudi"])
    assert gen_resp["ok"] is True
    json.dumps(gen_resp)
    gen_data = gen_resp["data"]
    assert len(gen_data["proposed_events"]) == 1
    assert len(gen_data["unscheduled_tasks"]) == 1
    prop_id = gen_data["proposed_events"][0]["id"]
    # Vérifier que la proposition IA apparaît dans le planning (si day+2 tombe dans la semaine courante)
    if any(d["date_iso"] == gen_data["proposed_events"][0]["start_iso"][:10] for d in gen_data["agenda"]["days"]):
        assert any(
            item["category"] == "ai"
            for day in gen_data["agenda"]["days"]
            for item in day["items"]
        )

    # 3. confirm_proposals(selected_ids) pousse uniquement les créneaux sélectionnés
    confirm_resp = bridge.confirm_proposals([prop_id])
    assert confirm_resp["ok"] is True
    assert confirm_resp["data"]["pushed_count"] == 1
    assert confirm_resp["data"]["remaining_proposals"] == []
    fake_google.create_events_batch.assert_called_once()

    # 4. save_settings() + restore_default_gemini_key()
    save_resp = bridge.save_settings(
        {
            "google_timetable_calendar_ids": ["edt-uphf@group.calendar.google.com"],
            "gemini_api_key": "AIza-user-override",
            "constraints": {
                "commute_minutes": 20,
                "party_buffer": {"next_day_start_time": "11:30"},
            },
        }
    )
    assert save_resp["ok"] is True
    reloaded = cfg_manager.load(force_reload=True)
    assert reloaded.google_timetable_calendar_ids == ["edt-uphf@group.calendar.google.com"]
    assert reloaded.constraints.commute_minutes == 20
    assert reloaded.constraints.party_buffer.next_day_start_time == "11:30"
    assert reloaded.gemini_api_key == "AIza-user-override"

    restore_resp = bridge.restore_default_gemini_key()
    assert restore_resp["ok"] is True
    assert restore_resp["data"]["gemini_api_key"] == "AIza-bridge-default-key"

    # 5. import_local_ics() avec boîte de dialogue simulée (annulation + import réel)
    fake_window = MagicMock()
    bridge._attach_window(fake_window)

    fake_window.create_file_dialog.return_value = None
    assert bridge.import_local_ics() == {"ok": True, "data": {"cancelled": True}}

    local_ics = tmp_path / "Edt_Test.ics"
    local_ics.write_bytes(bridge._ics_service.cache_path.read_bytes())
    fake_window.create_file_dialog.return_value = (str(local_ics),)
    imp_resp = bridge.import_local_ics()
    assert imp_resp["ok"] is True
    assert imp_resp["data"]["cancelled"] is False
    assert imp_resp["data"]["file_name"] == "Edt_Test.ics"

    # 6. disconnect_google() & connect_google()
    fake_google.is_authenticated.return_value = False
    disc_resp = bridge.disconnect_google()
    assert disc_resp["ok"] is True
    assert disc_resp["data"]["google_connected"] is False
    fake_google.disconnect.assert_called_once()

    # Confirmation sans être connecté renvoie une erreur propre
    assert bridge.confirm_proposals(["inexistant"])["ok"] is False

    fake_google.is_authenticated.return_value = True
    conn_resp = bridge.connect_google()
    assert conn_resp["ok"] is True
    assert conn_resp["data"]["google_connected"] is True
    fake_google.authenticate.assert_called_once()


def test_bridge_settings_grace_t1_and_dynamic_rules_sync(tmp_path: Path) -> None:
    bridge, fake_google, _fake_gemini, cfg_manager = _build_test_bridge(tmp_path)

    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert init_resp["data"]["config"]["course_start_grace_minutes"] == 5
    assert init_resp["data"]["config"]["transport"]["tram_line"] == ""
    assert init_resp["data"]["config"]["transport"]["nearest_tram_stop"] == ""
    assert init_resp["data"]["config"]["transport"]["campus_pack"] == "auto"

    save_resp = bridge.save_settings(
        {
            "course_start_grace_minutes": 8,
            "transport": {
                "enabled": True,
                "walk_to_tram_minutes": 8,
                "campus_walk_minutes": 5,
            },
            "dynamic_rules": [
                {
                    "id": "cours-part-1",
                    "title": "Cours particulier",
                    "enabled": True,
                    "days_of_week": [0, 1, 2, 3, 4, 5, 6],
                    "duration_minutes": 60,
                    "anchor_mode": "after_last_course",
                    "offset_minutes": 30,
                    "fallback_start_time": "17:30",
                }
            ],
        }
    )
    assert save_resp["ok"] is True
    json.dumps(save_resp)

    reloaded = cfg_manager.load(force_reload=True)
    assert reloaded.course_start_grace_minutes == 8
    assert reloaded.transport.walk_to_tram_minutes == 8
    assert reloaded.transport.campus_walk_minutes == 5
    assert len(reloaded.dynamic_rules) == 1

    agenda = save_resp["data"]["agenda"]
    assert len(agenda["dynamic_occurrences"]) >= 6
    assert any(
        item["category"] == "dynamic" and item["title"] == "Cours particulier"
        for day in agenda["days"]
        for item in day["items"]
    )

    fake_google.create_events_batch.side_effect = (
        lambda evs, **_kw: [{"id": f"gcal-dyn-{i}"} for i, _ in enumerate(evs)]
    )
    sync_resp = bridge.sync_dynamic_rules()
    assert sync_resp["ok"] is True
    assert sync_resp["data"]["pushed_count"] == len(agenda["dynamic_occurrences"])
    fake_google.create_events_batch.assert_called_once()
    pushed_events = fake_google.create_events_batch.call_args.args[0]
    assert len(pushed_events) == len(agenda["dynamic_occurrences"])
    # Jour +1 a un cours jusqu'à 10h30 (07:30Z -> 09:30Z = 08:30 -> 10:30 local) => dynamique placé à 11:00
    assert any(ev.start.hour == 11 and ev.start.minute == 0 for ev in pushed_events)


def test_bridge_groceries_optimization_and_appearance_presets(tmp_path: Path) -> None:
    from src.services.gemini_service import compute_optimal_store_loop
    from src.models import GroceryStore

    # Vérifier l'optimisation de boucle géographique avec des coordonnées explicites
    stores = [
        GroceryStore(name="Magasin C", lat=45.780, lon=4.860, avg_shop_minutes=20),
        GroceryStore(name="Magasin A", lat=45.755, lon=4.835, avg_shop_minutes=15),
        GroceryStore(name="Magasin B", lat=45.764, lon=4.842, avg_shop_minutes=10),
    ]
    ordered, travel_min, shop_min = compute_optimal_store_loop(
        stores,
        departure_coords=(45.750, 4.830),
        home_coords=(45.775, 4.855),
    )
    assert [s.name for s in ordered] == ["Magasin A", "Magasin B", "Magasin C"]
    assert travel_min > 0 and shop_min == 45

    bridge, fake_google, fake_gemini_client, cfg_manager = _build_test_bridge(tmp_path)
    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert any(s["name"] == "Supermarché" for s in init_resp["data"]["store_presets"])
    assert set(init_resp["data"]["theme_presets"].keys()) == {
        "night-bordeaux",
        "jungle-brass",
        "botanical-cream",
        "matcha-bone",
    }

    # Sauvegarde thème éditorial + couleur personnalisée
    save_resp = bridge.save_settings(
        {
            "ui_theme": "botanical-cream",
            "category_colors": {"courses": "#a8b58a"},
        }
    )
    assert save_resp["ok"] is True
    reloaded = cfg_manager.load(force_reload=True)
    assert reloaded.ui_theme == "botanical-cream"
    assert reloaded.theme_preset == "botanical-cream"
    assert reloaded.category_colors["courses"] == "#A8B58A"

    # Optimisation des courses via Gemini mocké
    now = datetime.now(PARIS).replace(hour=9, minute=0, second=0, microsecond=0)
    slot_start = (now + timedelta(days=2)).replace(hour=15, minute=0)
    slot_end = (now + timedelta(days=2)).replace(hour=16, minute=0)
    fake_gemini_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "departure_label": "10 Rue Exemple, Valenciennes",
                "return_label": "10 Rue Exemple, Valenciennes",
                "route_summary": "10 Rue Exemple → Picard → Otera → 10 Rue Exemple",
                "total_travel_minutes": 20,
                "total_shop_minutes": 25,
                "total_duration_minutes": 45,
                "stops": [
                    {
                        "store": "Picard",
                        "order_index": 1,
                        "address_hint": "Av. Clemenceau",
                        "estimated_travel_minutes": 6,
                        "estimated_shop_minutes": 10,
                        "aisles": [{"aisle": "Surgelés", "items": ["Steaks hachés (x4)"]}],
                    },
                    {
                        "store": "Otera",
                        "order_index": 2,
                        "address_hint": "Zone Mont Houy",
                        "estimated_travel_minutes": 14,
                        "estimated_shop_minutes": 15,
                        "aisles": [{"aisle": "Boucherie/Frais", "items": ["Poulet (500g)"]}],
                    },
                ],
                "recommended_slots": [
                    {
                        "slot_id": "S2",
                        "day_label": "Après-demain",
                        "start_iso": slot_start.isoformat(),
                        "end_iso": slot_end.isoformat(),
                        "rationale": "Créneau calme en fin d'après-midi.",
                    }
                ],
                "assistant_summary": "Tournée optimisée en 45 min.",
            },
            ensure_ascii=False,
        )
    )

    opt_resp = bridge.optimize_groceries(
        [
            {"name": "Poulet", "store": "Otera", "quantity": "500g"},
            {"name": "Steaks hachés", "store": "Picard", "quantity": "x4"},
        ],
        departure_mode="home",
    )
    assert opt_resp["ok"] is True
    assert opt_resp["data"]["total_duration_minutes"] == 45
    assert len(opt_resp["data"]["stops"]) == 2
    assert len(cfg_manager.load(force_reload=True).grocery_items) == 2

    conf_resp = bridge.confirm_grocery_slot(
        {
            "title": "Courses : Picard → Otera",
            "start_iso": slot_start.isoformat(),
            "end_iso": slot_end.isoformat(),
            "slot_id": "S2",
            "rationale": "Créneau calme",
        }
    )
    assert conf_resp["ok"] is True
    fake_google.create_event.assert_called_once()


def test_bridge_android_voice_inbox_detection_creation_import_and_cleanup(tmp_path: Path) -> None:
    bridge, fake_google, fake_gemini_client, _cfg_manager = _build_test_bridge(tmp_path)

    # 1. Vérifier les éléments UI pour SmartPlanner Inbox dans index.html et app.js
    index_html = get_web_index_path().read_text(encoding="utf-8")
    app_js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(get_web_index_path().parent.rglob("*.js")))
    assert "card-voice-inbox" in index_html
    assert "btn-create-voice-inbox" in index_html
    assert "SmartPlanner Inbox" in index_html
    assert "create_voice_inbox_calendar" in app_js

    # 2. Avant création : voice_inbox_exists == False
    fake_google.fetch_inbox_tasks.return_value = []
    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert init_resp["data"]["voice_inbox_exists"] is False
    assert init_resp["data"]["voice_inbox_tasks"] == []

    # 3. Création via create_voice_inbox_calendar()
    inbox_cal = GoogleCalendarInfo(
        id="inbox-android@group.calendar.google.com",
        summary="SmartPlanner Inbox",
        primary=False,
    )
    fake_google.create_secondary_calendar.return_value = inbox_cal
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="alice@gmail.com", summary="alice@gmail.com", primary=True),
        GoogleCalendarInfo(id="edt-uphf@group.calendar.google.com", summary="EDT UPHF Android"),
        inbox_cal,
    ]
    fake_google.fetch_inbox_tasks.return_value = [
        {
            "event_id": "voice-ev-42",
            "summary": "Finir le dossier avant vendredi",
            "raw_text": "Finir le dossier avant vendredi",
            "calendar_id": inbox_cal.id,
        }
    ]
    fake_google.delete_event.return_value = True

    create_resp = bridge.create_voice_inbox_calendar()
    assert create_resp["ok"] is True
    assert create_resp["data"]["created"] is True
    assert create_resp["data"]["voice_inbox_exists"] is True
    assert create_resp["data"]["voice_inbox_calendar_id"] == inbox_cal.id
    fake_google.create_secondary_calendar.assert_called_once_with("SmartPlanner Inbox")

    # 4. refresh_agenda() remonte bien les tâches vocales importées avec leur event_id
    refresh_resp = bridge.refresh_agenda()
    assert refresh_resp["ok"] is True
    assert refresh_resp["data"]["voice_inbox_exists"] is True
    assert len(refresh_resp["data"]["voice_inbox_tasks"]) == 1
    assert refresh_resp["data"]["voice_inbox_tasks"][0]["event_id"] == "voice-ev-42"

    # 5. Génération IA sur la tâche vocale puis validation -> suppression automatique dans SmartPlanner Inbox
    now = datetime.now(PARIS).replace(hour=9, minute=0, second=0, microsecond=0)
    prop_start = (now + timedelta(days=2)).replace(hour=14, minute=0)
    prop_end = (now + timedelta(days=2)).replace(hour=16, minute=0)
    fake_gemini_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(
            {
                "proposed_events": [
                    {
                        "title": "Finir le dossier",
                        "description": "Tâche importée par la voix Android.",
                        "start_iso": prop_start.isoformat(),
                        "end_iso": prop_end.isoformat(),
                        "slot_id": "S1",
                        "original_task": "Finir le dossier avant vendredi",
                        "rationale": "Placé sur un créneau calme.",
                        "category": "etudes",
                    }
                ],
                "unscheduled_tasks": [],
                "assistant_summary": "Dossier planifié.",
            },
            ensure_ascii=False,
        )
    )

    gen_resp = bridge.generate_proposal(
        [{"raw_text": "Finir le dossier avant vendredi", "inbox_event_id": "voice-ev-42"}]
    )
    assert gen_resp["ok"] is True
    prop_id = gen_resp["data"]["proposed_events"][0]["id"]

    # Une fois supprimé côté Google, le refresh suivant ne renvoie plus voice-ev-42
    fake_google.fetch_inbox_tasks.return_value = []
    confirm_resp = bridge.confirm_proposals([prop_id])
    assert confirm_resp["ok"] is True
    assert confirm_resp["data"]["pushed_count"] == 1
    assert confirm_resp["data"]["cleaned_inbox_count"] == 1
    assert confirm_resp["data"]["cleaned_inbox_event_ids"] == ["voice-ev-42"]
    fake_google.delete_event.assert_called_once_with(inbox_cal.id, "voice-ev-42")
    assert confirm_resp["data"]["agenda"]["voice_inbox_tasks"] == []


def test_bridge_weekly_grid_monday_to_sunday_and_week_offset_navigation(tmp_path: Path) -> None:
    """Pour un vendredi (2026-12-04), la grille commence Lundi 2026-11-30 (index 0),
    place Vendredi 2026-12-04 à l'index 4 (5e colonne, is_today=True), et décale de ±7j avec weekOffset."""
    bridge, _fake_google, _fake_gemini, _cfg_manager = _build_test_bridge(tmp_path)
    friday = datetime(2026, 12, 4, 14, 15, tzinfo=PARIS)

    # Semaine courante (offset = 0)
    agenda_0 = bridge._sync_events_internal(now=friday, week_offset=0)
    days_0 = agenda_0["days"]
    assert len(days_0) == 7
    assert agenda_0["week_offset"] == 0
    assert agenda_0["week_start_iso"] == "2026-11-30"
    assert agenda_0["week_end_iso"] == "2026-12-06"
    assert agenda_0["range_label"] == "Semaine du 30 nov. au 6 déc. 2026"
    assert days_0[0]["date_iso"] == "2026-11-30"
    assert days_0[0]["short_label"] == "Lun 30"
    assert days_0[0]["is_today"] is False
    assert days_0[4]["date_iso"] == "2026-12-04"
    assert days_0[4]["short_label"] == "Ven 04"
    assert days_0[4]["is_today"] is True
    assert days_0[6]["date_iso"] == "2026-12-06"
    assert days_0[6]["short_label"] == "Dim 06"

    # Semaine précédente (offset = -1) : Lundi 23 nov. -> Dimanche 29 nov.
    agenda_prev = bridge._sync_events_internal(now=friday, week_offset=-1)
    assert agenda_prev["week_offset"] == -1
    assert agenda_prev["days"][0]["date_iso"] == "2026-11-23"
    assert agenda_prev["days"][6]["date_iso"] == "2026-11-29"
    assert all(not d["is_today"] for d in agenda_prev["days"])

    # Semaine suivante (offset = +1) : Lundi 7 déc. -> Dimanche 13 déc.
    agenda_next = bridge._sync_events_internal(now=friday, week_offset=1)
    assert agenda_next["week_offset"] == 1
    assert agenda_next["days"][0]["date_iso"] == "2026-12-07"
    assert agenda_next["days"][6]["date_iso"] == "2026-12-13"
    assert all(not d["is_today"] for d in agenda_next["days"])

    # API publique set_week_offset(-1 / +1 / 0)
    resp_next = bridge.set_week_offset(1)
    assert resp_next["ok"] is True
    assert resp_next["data"]["week_offset"] == 1
    resp_home = bridge.set_week_offset(0)
    assert resp_home["ok"] is True
    assert resp_home["data"]["week_offset"] == 0


def test_v1_full_ui_integrity_and_edt_auto_import_on_startup_and_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit V1 : vérifie zéro ID manquant/dupliqué, toutes les vues & APIs JS <-> Bridge,
    et l'auto-import `.ics` au démarrage (`get_initial_state`) et sur `refresh_agenda`."""
    import inspect
    import os
    import re

    index_path = get_web_index_path()
    html = index_path.read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(index_path.parent.rglob("*.js")))

    all_html_ids = re.findall(r'id="([^"]+)"', html)
    html_ids = set(all_html_ids)
    assert len(all_html_ids) == len(html_ids), "Des IDs HTML dupliqués ont été détectés !"

    js_dom_ids = set(re.findall(r'\$\("([^"]+)"\)', js))
    assert js_dom_ids - html_ids == set()

    nav_views = re.findall(r'data-view="([^"]+)"', html)
    assert nav_views == ["overview", "tasks", "planning", "groceries", "settings"]
    assert all(f"view-{v}" in html_ids for v in nav_views)

    api_calls = set(re.findall(r'callApi\("([^"]+)"', js))
    bridge_methods = {
        name
        for name, _ in inspect.getmembers(SmartPlannerBridge, predicate=inspect.isfunction)
        if not name.startswith("_")
    }
    assert api_calls - bridge_methods == set()

    # Auto-import depuis le dossier EDT/ sur get_initial_state() puis refresh_agenda()
    edt_dir = tmp_path / "EDT"
    edt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("src.services.ics_service.get_edt_watch_dirs", lambda *_a, **_kw: [edt_dir])

    now = datetime.now(PARIS).replace(hour=9, minute=0, second=0, microsecond=0)
    day_utc = (now + timedelta(days=1)).strftime("%Y%m%d")
    sample_ics = (
        f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        f"UID:auto-edt-1\r\nDTSTART:{day_utc}T080000Z\r\nDTEND:{day_utc}T100000Z\r\n"
        f"SUMMARY:CM : AUTOMATIQUE\r\nLOCATION:CLJ2-AMPHI\r\n"
        f"END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode("utf-8")

    f1 = edt_dir / "UPHF_EDT_v1.ics"
    f1.write_bytes(sample_ics)
    os.utime(f1, (1700001000, 1700001000))

    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )

    # 1. Démarrage : get_initial_state() détecte et importe UPHF_EDT_v1.ics
    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert init_resp["data"]["auto_imported_ics"] is not None
    assert init_resp["data"]["auto_imported_ics"]["file_name"] == "UPHF_EDT_v1.ics"

    # 2. Refresh immédiat sans nouveau fichier : auto_imported_ics == None
    ref1 = bridge.refresh_agenda()
    assert ref1["ok"] is True
    assert ref1["data"]["auto_imported_ics"] is None

    # 3. Dépôt d'un fichier plus récent -> refresh_agenda() l'auto-importe
    f2 = edt_dir / "UPHF_EDT_v2.ics"
    f2.write_bytes(sample_ics)
    os.utime(f2, (1700002000, 1700002000))

    ref2 = bridge.refresh_agenda()
    assert ref2["ok"] is True
    assert ref2["data"]["auto_imported_ics"] is not None
    assert ref2["data"]["auto_imported_ics"]["file_name"] == "UPHF_EDT_v2.ics"


def test_official_smartplanner_ico_theme_anti_flash_and_fast_boot_cache(tmp_path: Path) -> None:
    """Vérifie l'icône officielle multi-résolutions `.ico`, l'anti-flash de thème et le démarrage cache-first."""
    from PIL import Image

    from src.ui.app import (
        build_window_start_url,
        get_app_icon_path,
        get_theme_window_appearance,
    )

    # 0. URL de démarrage WebView2 : jamais de chemin Windows brut suivi de `?` (cause ERR_FILE_NOT_FOUND / %3F)
    start_url = build_window_start_url(get_web_index_path())
    assert "%3f" not in start_url.lower()
    if "?" in start_url:
        assert start_url.startswith("file:///")
    else:
        assert Path(start_url).is_file()

    # 1. Icône officielle multi-résolutions `src/ui/web/assets/smartplanner.ico`
    ico_path = get_web_index_path().parent / "assets" / "smartplanner.ico"
    assert ico_path.is_file()
    assert get_app_icon_path() == ico_path
    with Image.open(ico_path) as img:
        assert img.format == "ICO"
        sizes = img.info.get("sizes", set())
        for expected_size in ((16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)):
            assert expected_size in sizes

    # 2. Anti-flash thème : <script> synchrone dans <head> AVANT styles.css + couleurs de fond fenêtre
    html = get_web_index_path().read_text(encoding="utf-8")
    script_pos = html.find("smartplanner_theme")
    css_pos = html.find('href="styles.css"')
    assert script_pos != -1 and css_pos != -1 and script_pos < css_pos
    assert "document.documentElement.dataset.theme" in html

    assert get_theme_window_appearance("night-bordeaux") == ("night-bordeaux", "#0F0406", True)
    assert get_theme_window_appearance("jungle-brass") == ("jungle-brass", "#0C1519", True)
    assert get_theme_window_appearance("botanical-cream") == ("botanical-cream", "#FFF7E6", False)
    assert get_theme_window_appearance("matcha-bone") == ("matcha-bone", "#E5D7C4", False)

    # 3. Démarrage cache-first (`fast_boot=True`) : aucun appel réseau Google Calendar
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )

    fast_resp = bridge.get_initial_state(fast_boot=True)
    assert fast_resp["ok"] is True
    assert fast_resp["data"]["sync_pending"] is True
    assert fast_resp["data"]["google_connected"] is True
    fake_google.list_calendars.assert_not_called()
    fake_google.fetch_events.assert_not_called()


def test_optimize_groceries_local_fallback_without_address_or_ai(tmp_path: Path) -> None:
    """T27 : Organiser ma tournée sans clé IA ni adresse/magasin géolocalisé retourne un plan guidé sans erreur brute."""
    data_dir = tmp_path / "appdata"
    cfg_manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False
    fake_google.list_calendars.return_value = []
    fake_google.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_manager,
        ics_service=ICSService(data_dir=data_dir),
        google_service=fake_google,
        gemini_service=GeminiSchedulerService(api_key="", ai_proxy_url=""),
    )

    resp = bridge.optimize_groceries(
        [{"id": "g-1", "name": "Lait demi-écrémé", "store": "Supermarché", "quantity": "2 L"}],
        departure_mode="home",
    )
    assert resp["ok"] is True
    data = resp["data"]
    assert len(data["stops"]) == 1
    assert data["stops"][0]["store"] == "Supermarché"
    assert data["stops"][0]["aisles"][0]["aisle"] == "Frais"
    assert "Réglages → Transports" in data["assistant_summary"]
