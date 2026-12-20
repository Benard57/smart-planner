"""Tests unitaires et d'intégration pour le profil isolé Mattéo, la synchro Google/Apple et les trajets."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.core.fr_parser import is_matteo_gym_text, parse_french_datetime
from src.core.scheduler import (
    BASIC_FIT_COMMUTE_MINUTES,
    BASIC_FIT_DEFAULT_DURATION_MINUTES,
    _estimate_auto_duration,
    _is_interval_allowed_for_task,
    build_constraint_blocks,
    compute_free_gaps,
    compute_ics_dismissal_key,
    generate_schedule_proposal,
    is_basic_fit_text,
    is_in_matteo_closure_period,
    is_lorraine_bound_train,
    is_train_event,
    is_valenciennes_departure_train,
    merge_events,
    parse_hhmm,
)
from src.models import (
    AppConfig,
    AppointmentRequest,
    CalendarEvent,
    CourseType,
    DEFAULT_UI_THEME,
    EventSource,
    GoogleCalendarInfo,
    GroceryStore,
    MobileInboxItem,
    TaskInput,
    TransportConfig,
)
from src.paths import (
    APP_NAME,
    get_app_data_dir,
    get_credentials_path,
    get_credentials_search_paths,
    resolve_local_profile_id,
)
from src.profiles import build_profile_config, get_available_profiles, get_profile_ui_metadata
from src.services.booking_automation import detect_proactive_appointment_proposals
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService, MissingCredentialsError
from src.services.ics_service import ICSService
from src.services.transvilles_service import TransvillesT1Service
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


# ---------------------------------------------------------------------------
# 1. Isolation du profil Mattéo vs profil par défaut (Chloé)
# ---------------------------------------------------------------------------


def test_profile_isolation_paths_and_local_resolver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMARTPLANNER_DATA_DIR", raising=False)
    monkeypatch.delenv("SMARTPLANNER_PROFILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    # Par défaut (Chloé) : dossier racine inchangé
    default_dir = get_app_data_dir()
    assert default_dir == tmp_path / APP_NAME

    # Profil Mattéo : dossier isolé dans profiles/matteo
    matteo_dir = get_app_data_dir(profile="matteo")
    assert matteo_dir == tmp_path / APP_NAME / "profiles" / "matteo"
    assert matteo_dir != default_dir

    # Résolution depuis profile.local.json (sans toucher au profil par défaut)
    proj = tmp_path / "repo"
    proj.mkdir()
    assert resolve_local_profile_id(project_root=proj, env_path=tmp_path / "missing.env") == "default"
    (proj / "profile.local.json").write_text('{"profile": "matteo"}\n', encoding="utf-8")
    assert resolve_local_profile_id(project_root=proj, env_path=tmp_path / "missing.env") == "matteo"


def test_matteo_profile_config_is_isolated_and_preserves_defaults(tmp_path: Path) -> None:
    # Le profil par défaut (Chloé) reste strictement inchangé
    chloe_cfg = AppConfig()
    assert chloe_cfg.profile_id == "default"
    assert chloe_cfg.transport.home_address == "14 rue Jean Bernier, Valenciennes"
    assert chloe_cfg.transport.nearest_tram_stop == "Nungesser"

    # Le profil Mattéo s'initialise avec ses adresses, magasins, habitudes et palette par défaut intacte
    matteo_dir = tmp_path / "matteo_data"
    mgr = ConfigManager(data_dir=matteo_dir, env_path=tmp_path / "missing.env", profile="matteo")
    cfg = mgr.load()

    assert cfg.profile_id == "matteo"
    assert cfg.profile_label == "Mattéo"
    assert cfg.ui_theme == DEFAULT_UI_THEME
    assert cfg.auto_sync_to_google is True
    assert cfg.auto_sync_ics_to_google is True
    assert cfg.course_start_grace_minutes == 8
    assert cfg.constraints.noisy_task_start == "09:00"
    assert cfg.constraints.noisy_task_end == "23:00"
    assert cfg.transport.home_address == "14 Rue Michel Moriamez, Aulnoy-lez-Valenciennes"
    assert cfg.transport.nearest_tram_stop == "Chemin Vert"
    assert cfg.transport.walk_to_tram_minutes == 2
    assert cfg.transport.walk_minutes_by_destination["carpeaux"] == 8
    assert cfg.transport.walk_minutes_by_destination["claudin_lejeune"] == 15
    assert cfg.transport.commute_mode == "auto"
    assert cfg.transport.destination_modes["carpeaux"] == "walk"
    assert cfg.transport.destination_modes["claudin_lejeune"] == "tram"
    assert cfg.transport.parents_home_address == "4 rue Saint-Rémy, 54700 Maidières"
    assert cfg.transport.main_train_route == "Lille Europe – Lorraine TGV"

    # Magasins nettoyés : uniquement E.Leclerc (12 Rue Michel Moriamez), Auchan, Picard
    assert [s.name for s in cfg.favorite_stores] == ["E.Leclerc", "Auchan", "Picard"]
    assert "12 Rue Michel Moriamez" in cfg.favorite_stores[0].area
    assert cfg.last_drive_provider == "E.Leclerc Drive"

    # Clarinette (banda) disponible en routine souple ; pas d'automatisation rigide pour le sport ni de créneaux permanents
    assert any("clarinette" in r.title.lower() and r.auto_schedule is False for r in cfg.routines)
    assert cfg.dynamic_rules == []

    # Rechargement : les migrations Chloé ne doivent jamais écraser le profil Mattéo
    reloaded = mgr.load(force_reload=True)
    assert reloaded.transport.home_address == "14 Rue Michel Moriamez, Aulnoy-lez-Valenciennes"
    assert reloaded.transport.nearest_tram_stop == "Chemin Vert"
    assert reloaded.transport.walk_to_tram_minutes == 2
    assert reloaded.course_start_grace_minutes == 8
    assert reloaded.constraints.noisy_task_end == "23:00"
    assert [s.name for s in reloaded.favorite_stores] == ["E.Leclerc", "Auchan", "Picard"]

    # Métadonnées UI : exemples révisions/gaming/MOO, raccourci souple Basic-Fit, RDV minimal, pas de cours permanents
    ui = get_profile_ui_metadata("matteo")
    assert any("gaming" in ex.lower() for ex in ui["task_examples"])
    assert any("moo" in ex.lower() for ex in ui["task_examples"])
    assert any("révis" in ex.lower() for ex in ui["task_examples"])
    assert any("basic-fit" in act["label"].lower() for act in ui["flexible_activities"])
    assert ui["minimal_appointments"] is True
    assert ui["show_estheticienne_preset"] is False
    assert ui["show_permanent_recurring_rules"] is False
    assert ui["show_drive_auto_tab"] is False
    assert cfg.recurring_grocery_reminder_enabled is False

    # Profil Chloé conserve bien les cours permanents, Drive auto et la limite bruyante à 20:00
    assert chloe_cfg.course_start_grace_minutes == 5
    assert chloe_cfg.constraints.noisy_task_end == "20:00"
    chloe_ui = get_profile_ui_metadata("default")
    assert chloe_ui["show_permanent_recurring_rules"] is True
    assert chloe_ui["show_drive_auto_tab"] is True
    assert chloe_ui["profile_label"] == "Chloé"


# ---------------------------------------------------------------------------
# 2. Trajets Chemin Vert (tram) et option à pied selon bâtiment (Claudin Le Jeune / Carpeaux)
# ---------------------------------------------------------------------------


def test_chemin_vert_tram_and_walk_by_destination() -> None:
    cfg = build_profile_config("matteo")
    t1_svc = TransvillesT1Service()

    # Lundi 7 déc 2026 : 1er cours à Carpeaux (à pied), dernier cours à Claudin Le Jeune 2 (tram Chemin Vert)
    events = [
        CalendarEvent(
            id="c1",
            title="TP Électronique",
            start=_dt(2026, 12, 7, 8, 30),
            end=_dt(2026, 12, 7, 10, 30),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TP,
            location="CARPEAUX - S12",
            campus="Carpeaux",
        ),
        CalendarEvent(
            id="c2",
            title="TD Algèbre",
            start=_dt(2026, 12, 7, 14, 0),
            end=_dt(2026, 12, 7, 16, 0),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TD,
            location="CLAUDIN LE JEUNE 2 - E11",
            campus="Claudin Le Jeune 2",
        ),
    ]

    blocks = build_constraint_blocks(
        events=events,
        window_start=_dt(2026, 12, 7, 0, 0),
        window_end=_dt(2026, 12, 8, 0, 0),
        config=cfg,
        transvilles_service=t1_svc,
    )
    commutes = [b for b in blocks if b.id.startswith("constraint-commute-")]
    assert len(commutes) == 2

    aller = next(b for b in commutes if "aller" in b.id)
    retour = next(b for b in commutes if "retour" in b.id)

    # Aller vers Carpeaux -> à pied (8 min)
    assert "À pied" in aller.title
    assert "Carpeaux" in aller.title
    assert aller.duration_minutes == 8

    # Retour depuis Claudin Le Jeune -> Tram T1/T2 depuis Moriamez Recherche vers Chemin Vert (marche 2 min)
    assert "Tram" in retour.title
    assert "Moriamez Recherche →" in retour.title
    assert "Chemin Vert" in retour.title

    # Si Claudin Lejeune est basculé à pied -> 15 min
    cfg_walk_claudin = cfg.model_copy(
        update={
            "transport": cfg.transport.model_copy(
                update={"destination_modes": {"carpeaux": "walk", "claudin_lejeune": "walk"}}
            )
        }
    )
    blocks_walk = build_constraint_blocks(
        events=events,
        window_start=_dt(2026, 12, 7, 0, 0),
        window_end=_dt(2026, 12, 8, 0, 0),
        config=cfg_walk_claudin,
        transvilles_service=t1_svc,
    )
    retour_walk = next(b for b in blocks_walk if b.id.startswith("constraint-commute-") and "retour" in b.id)
    assert "À pied" in retour_walk.title
    assert retour_walk.duration_minutes == 15


# ---------------------------------------------------------------------------
# 3. Lecture des trains SNCF Connect (Lille Europe – Lorraine TGV) sans doublon
# ---------------------------------------------------------------------------


def test_sncf_train_events_detection_and_deduplication() -> None:
    ev_sncf = CalendarEvent(
        id="gcal-train-sncf",
        title="TGV INOUI 5114 · Lille Europe - Lorraine TGV",
        start=_dt(2026, 12, 11, 17, 12),
        end=_dt(2026, 12, 11, 19, 36),
        source=EventSource.GOOGLE_PERSONAL,
        location="Gare de Lille Europe",
        description="Billet SNCF Connect — Voiture 14 Place 62",
    )
    ev_gmail_dup = CalendarEvent(
        id="gcal-train-gmail",
        title="Train vers Lorraine TGV",
        start=_dt(2026, 12, 11, 17, 12),
        end=_dt(2026, 12, 11, 19, 36),
        source=EventSource.GOOGLE_PERSONAL,
    )

    assert is_train_event(ev_sncf) is True
    assert is_train_event(ev_gmail_dup) is True

    merged = merge_events([], [ev_sncf, ev_gmail_dup], tz=PARIS)
    assert len(merged) == 1
    # Conserve la version la plus riche (avec voiture/place et gare)
    assert merged[0].id == "gcal-train-sncf"


# ---------------------------------------------------------------------------
# 4. Synchronisation complète Google Calendar (événements, éditions, suppressions, cours .ics)
# ---------------------------------------------------------------------------


def _build_fake_gcal_api(initial_items: list[dict] | None = None):
    """Simule l'API Google Calendar v3 en mémoire pour tester sync_ics_courses de façon réaliste."""
    store: dict[str, dict] = {}
    seq = {"n": 1}
    for it in (initial_items or []):
        store[it["id"]] = dict(it)

    service = MagicMock()

    def _list(calendarId="primary", **kwargs):
        req = MagicMock()
        req.execute.return_value = {"items": list(store.values())}
        return req

    def _insert(calendarId="primary", body=None):
        req = MagicMock()
        eid = f"gcal-ev-{seq['n']}"
        seq["n"] += 1
        item = {"id": eid, **(body or {})}
        store[eid] = item
        req.execute.return_value = item
        return req

    def _patch(calendarId="primary", eventId="", body=None):
        req = MagicMock()
        cur = store.get(eventId, {"id": eventId})
        cur.update(body or {})
        store[eventId] = cur
        req.execute.return_value = cur
        return req

    def _delete(calendarId="primary", eventId=""):
        req = MagicMock()
        store.pop(eventId, None)
        req.execute.return_value = {}
        return req

    service.calendarList.return_value.list.return_value.execute.return_value = {
        "items": [{"id": "primary", "summary": "matteo@gmail.com", "primary": True}]
    }
    service.events.return_value.list.side_effect = _list
    service.events.return_value.insert.side_effect = _insert
    service.events.return_value.patch.side_effect = _patch
    service.events.return_value.delete.side_effect = _delete
    return service, store


def test_sync_ics_courses_idempotent_and_deduplicated_on_read() -> None:
    fake_api, store = _build_fake_gcal_api()
    fake_creds = MagicMock()
    fake_creds.valid = True
    gcal = GoogleCalendarService(credentials=fake_creds, service_builder=lambda _c: fake_api)

    course = CalendarEvent(
        id="ics-math-1",
        ics_uid="uid-insa-math-1",
        title="Mathématiques",
        start=_dt(2026, 12, 8, 8, 30),
        end=_dt(2026, 12, 8, 10, 30),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.CM,
        location="CLAUDIN LE JEUNE 1 - Amphi A",
        campus="Claudin Le Jeune 1",
    )

    # 1er push : crée 1 événement sur Google Calendar
    res1 = gcal.sync_ics_courses([course], calendar_id="primary")
    assert res1["created"] == 1
    assert res1["deleted"] == 0
    assert len(store) == 1

    # 2e push identique : idempotent (0 doublon)
    res2 = gcal.sync_ics_courses([course], calendar_id="primary")
    assert res2["created"] == 0
    assert res2["skipped"] == 1
    assert len(store) == 1

    # Lecture Google Calendar + fusion avec .ics : aucun doublon dans SmartPlanner !
    gcal_events = gcal.fetch_events(
        _dt(2026, 12, 8, 0, 0),
        _dt(2026, 12, 9, 0, 0),
        personal_calendar_ids=["primary"],
    )
    assert len(gcal_events) == 1
    assert gcal_events[0].smartplanner_kind == "ics_course"
    merged = merge_events([course], gcal_events, tz=PARIS)
    assert len(merged) == 1
    assert merged[0].source == EventSource.ICS_TIMETABLE

    # Si le cours est annulé (retiré des cours actifs), la resynchro le retire de Google Calendar
    res3 = gcal.sync_ics_courses(
        [],
        calendar_id="primary",
        window_start=_dt(2026, 12, 8, 0, 0),
        window_end=_dt(2026, 12, 9, 0, 0),
    )
    assert res3["deleted"] == 1
    assert len(store) == 0


def test_bridge_pushes_updates_and_deletes_events_on_google_and_hides_dismissed_courses(tmp_path: Path) -> None:
    data_dir = tmp_path / "matteo_appdata"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="matteo")

    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="matteo@gmail.com", summary="matteo@gmail.com", primary=True),
    ]
    fake_google.fetch_events.return_value = []
    fake_google.create_event.return_value = {"id": "gcal-imp-42"}
    fake_google.update_event.return_value = {"id": "gcal-imp-42"}
    fake_google.delete_event.return_value = True
    fake_google.sync_ics_courses.return_value = {"created": 1, "updated": 0, "deleted": 0, "skipped": 0, "calendar_id": "primary"}

    ics_svc = ICSService(data_dir=data_dir)
    today = datetime.now(PARIS).date()
    course_day = today if today.weekday() == 6 else (today + timedelta(days=1))
    d_str = course_day.strftime("%Y%m%d")
    ics_svc.cache_path.write_bytes(
        f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:matteo-course-1
DTSTART:{d_str}T080000Z
DTEND:{d_str}T100000Z
SUMMARY:TD : AUTOMATIQUE
LOCATION:CARPEAUX - S04
END:VEVENT
END:VCALENDAR
""".encode("utf-8")
    )

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="matteo",
        config_manager=cfg_mgr,
        ics_service=ics_svc,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )

    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert init_resp["data"]["profile_id"] == "matteo"
    assert init_resp["data"]["profile_ui"]["profile_id"] == "matteo"

    # 1. Ajout d'un événement via add_impromptu_event -> poussé sur Google Calendar !
    start_ev = datetime.now(PARIS).replace(hour=18, minute=0, second=0, microsecond=0) + timedelta(days=2)
    end_ev = start_ev + timedelta(hours=2)
    imp_resp = bridge.add_impromptu_event(
        "Session MOO entre potes",
        start_ev.isoformat(),
        end_ev.isoformat(),
        is_party=False,
    )
    assert imp_resp["ok"] is True
    assert imp_resp["data"]["synced_google"] is True
    fake_google.create_event.assert_called()

    # 2. Modification de l'horaire -> appelle update_event sur Google Calendar !
    loc_id = cfg_mgr.load(force_reload=True).local_confirmed_events[-1].id
    new_start = start_ev + timedelta(hours=1)
    new_end = end_ev + timedelta(hours=1)
    edit_resp = bridge.edit_placed_event_time(loc_id, new_start.isoformat(), new_end.isoformat())
    assert edit_resp["ok"] is True
    fake_google.update_event.assert_called_once()

    # 3. Suppression -> appelle delete_event sur Google Calendar !
    del_resp = bridge.delete_placed_event(loc_id)
    assert del_resp["ok"] is True
    fake_google.delete_event.assert_called_with("primary", "gcal-imp-42")

    # 4. Cours annulé : d'abord en fantôme, puis masqué/retiré complètement (tout en restant dans Réglages)
    course_ev = next(ev for ev in bridge._raw_events if ev.is_course)
    dismiss_key = compute_ics_dismissal_key(course_ev, tz=PARIS)
    dis_resp = bridge.dismiss_ics_event(dismiss_key)
    assert dis_resp["ok"] is True
    assert any(
        d_item["dismiss_key"] == dismiss_key
        for day in dis_resp["data"]["agenda"]["days"]
        for d_item in day["dismissed_items"]
    )

    hide_resp = bridge.hide_dismissed_ics_event(dismiss_key)
    assert hide_resp["ok"] is True
    # Plus aucun fantôme dans Semaine ni Aujourd'hui, mais toujours rétablissable dans Réglages !
    assert all(
        d_item["dismiss_key"] != dismiss_key
        for day in hide_resp["data"]["agenda"]["days"]
        for d_item in day["dismissed_items"]
    )
    assert any(item["dismiss_key"] == dismiss_key for item in hide_resp["data"]["agenda"]["dismissed_ics_list"])

    # Préférence globale afficher/masquer les cours annulés persistée
    pref_resp = bridge.set_show_dismissed_courses(False)
    assert pref_resp["ok"] is True
    assert cfg_mgr.load(force_reload=True).show_dismissed_courses is False


# ---------------------------------------------------------------------------
# 5. Sélecteur de profil au lancement, bascule isolée, migration & horaires bruyants
# ---------------------------------------------------------------------------


def test_profile_launch_picker_and_isolated_hot_switch(tmp_path: Path) -> None:
    profiles = get_available_profiles()
    assert [p["id"] for p in profiles] == ["matteo", "default"]
    assert [p["label"] for p in profiles] == ["Mattéo", "Chloé"]

    root_data = tmp_path / "appdata"
    bridge = SmartPlannerBridge(
        data_dir=root_data,
        profile="matteo",
        prompt_profile_on_launch=True,
    )
    init_matteo = bridge.get_initial_state(fast_boot=True)
    assert init_matteo["ok"] is True
    assert init_matteo["data"]["prompt_profile_on_launch"] is True
    assert init_matteo["data"]["profile_id"] == "matteo"
    assert len(init_matteo["data"]["available_profiles"]) == 2

    # Enregistre une tâche sur le profil Mattéo
    bridge.save_todo_tasks([{"id": "t-m1", "raw_text": "Session MOO"}])

    # Bascule à chaud sur le profil Chloé : données strictement isolées
    sw_chloe = bridge.switch_profile("default")
    assert sw_chloe["ok"] is True
    assert sw_chloe["data"]["profile_id"] == "default"
    assert sw_chloe["data"]["config"]["transport"]["home_address"] == "14 rue Jean Bernier, Valenciennes"
    assert sw_chloe["data"]["config"]["todo_tasks"] == []

    # Enregistre une tâche côté Chloé et rebascule sur Mattéo
    bridge.save_todo_tasks([{"id": "t-c1", "raw_text": "TP Chloé"}])
    sw_back = bridge.switch_profile("matteo")
    assert sw_back["ok"] is True
    assert sw_back["data"]["profile_id"] == "matteo"
    assert sw_back["data"]["config"]["transport"]["home_address"] == "14 Rue Michel Moriamez, Aulnoy-lez-Valenciennes"
    assert [t["raw_text"] for t in sw_back["data"]["config"]["todo_tasks"]] == ["Session MOO"]


def test_matteo_legacy_config_migration(tmp_path: Path) -> None:
    matteo_dir = tmp_path / "matteo_old"
    mgr = ConfigManager(data_dir=matteo_dir, env_path=tmp_path / "missing.env", profile="matteo")
    legacy = build_profile_config("matteo")
    legacy.course_start_grace_minutes = 5
    legacy.constraints.noisy_task_end = "20:00"
    legacy.transport.home_address = "14 rue Michel Moriamé, 59300 Aulnoy-lez-Valenciennes"
    legacy.transport.walk_to_tram_minutes = 4
    legacy.transport.walk_minutes_by_destination = {"carpeaux": 11, "claudin_lejeune": 16, "default": 12}
    legacy.favorite_stores = [
        GroceryStore(name="E.Leclerc", area="12 rue Michel Moriamé", priority=1),
        GroceryStore(name="Carrefour City", area="Valenciennes Centre", priority=2),
        GroceryStore(name="Otera", area="Zone Mont Houy", priority=3),
    ]
    mgr.save(legacy)

    migrated = mgr.load(force_reload=True)
    assert migrated.transport.home_address == "14 Rue Michel Moriamez, Aulnoy-lez-Valenciennes"
    assert migrated.transport.walk_to_tram_minutes == 2
    assert migrated.transport.walk_minutes_by_destination["carpeaux"] == 8
    assert migrated.transport.walk_minutes_by_destination["claudin_lejeune"] == 15
    assert migrated.course_start_grace_minutes == 8
    assert migrated.constraints.noisy_task_start == "09:00"
    assert migrated.constraints.noisy_task_end == "23:00"
    assert [s.name for s in migrated.favorite_stores] == ["E.Leclerc", "Auchan", "Picard"]


def test_noisy_task_hours_matteo_until_23h_vs_chloe_until_20h() -> None:
    matteo_cfg = build_profile_config("matteo")
    chloe_cfg = AppConfig()
    noisy_task = TaskInput(raw_text="Passer l'aspirateur dans l'appartement", duration_minutes=30)

    # 21:00 -> 21:30 : autorisé pour Mattéo (09:00–23:00), interdit pour Chloé (09:00–20:00)
    s_late = _dt(2026, 12, 9, 21, 0)
    e_late = _dt(2026, 12, 9, 21, 30)
    ok_matteo, _ = _is_interval_allowed_for_task(
        s_late,
        e_late,
        noisy_task,
        {},
        [],
        noisy_earliest=parse_hhmm(matteo_cfg.constraints.noisy_task_start),
        noisy_latest=parse_hhmm(matteo_cfg.constraints.noisy_task_end),
    )
    ok_chloe, reason_chloe = _is_interval_allowed_for_task(
        s_late,
        e_late,
        noisy_task,
        {},
        [],
        noisy_earliest=parse_hhmm(chloe_cfg.constraints.noisy_task_start),
        noisy_latest=parse_hhmm(chloe_cfg.constraints.noisy_task_end),
    )
    assert ok_matteo is True
    assert ok_chloe is False
    assert "bruyante" in (reason_chloe or "").lower()

    # 22:15 -> 22:45 : toujours autorisé pour Mattéo (< 23:00)
    ok_matteo_2245, _ = _is_interval_allowed_for_task(
        _dt(2026, 12, 9, 22, 15),
        _dt(2026, 12, 9, 22, 45),
        noisy_task,
        {},
        [],
        noisy_earliest=parse_hhmm(matteo_cfg.constraints.noisy_task_start),
        noisy_latest=parse_hhmm(matteo_cfg.constraints.noisy_task_end),
    )
    assert ok_matteo_2245 is True


# ---------------------------------------------------------------------------
# 6. Correctifs des 3 bugs signalés
# ---------------------------------------------------------------------------


def test_bugfix1_proactive_appointments_never_blocks_with_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"playwright": False}

    def _boom(*args, **kwargs):
        called["playwright"] = True
        raise AssertionError("Playwright ne doit pas être appelé pendant le rafraîchissement agenda")

    monkeypatch.setattr(
        "src.services.appointment_service.AppointmentService.fetch_available_slots",
        _boom,
    )

    cfg = AppConfig()
    cfg.appointment_requests = [
        AppointmentRequest(
            id="req-planity",
            title="Esthéticienne",
            provider_name="Institut Test",
            booking_url="https://www.planity.com/institut-test",
            duration_minutes=45,
            status="pending",
            recurrence_days=28,
        )
    ]
    proposals = detect_proactive_appointment_proposals(
        requests=cfg.appointment_requests,
        events=[],
        config=cfg,
        now=_dt(2026, 12, 7, 10, 0),
    )
    assert called["playwright"] is False
    assert isinstance(proposals, list)


def test_bugfix2_schedule_task_now_persists_offline(tmp_path: Path) -> None:
    data_dir = tmp_path / "offline_matteo"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="matteo")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="matteo",
        config_manager=cfg_mgr,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge.get_initial_state(fast_boot=True)

    resp = bridge.schedule_task_now(
        {"raw_text": "Réviser l'examen de méca", "duration_minutes": 60}
    )
    assert resp["ok"] is True
    assert resp["data"]["pushed_to_google"] is False

    reloaded = cfg_mgr.load(force_reload=True)
    assert any("méca" in ev.title.lower() for ev in reloaded.local_confirmed_events)


def test_bugfix3_mobile_capture_uses_google_service_is_authenticated(tmp_path: Path) -> None:
    data_dir = tmp_path / "mob_cap"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="matteo")
    cfg = cfg_mgr.load()
    cfg.mobile_inbox = [
        MobileInboxItem(
            id="mob-1",
            raw_text="Dentiste jeudi 14h",
            kind="event",
            title="Dentiste",
            date_iso="2026-12-10",
            start_time="14:00",
            duration_minutes=45,
            inbox_event_id="gcal-mob-1",
        ),
        MobileInboxItem(
            id="mob-2",
            raw_text="Capture à ignorer",
            kind="task",
            title="Capture à ignorer",
            inbox_event_id="gcal-mob-2",
        ),
    ]
    cfg_mgr.save(cfg)

    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.create_event.return_value = {"id": "gcal-created-1"}
    fake_google.delete_event.return_value = True

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="matteo",
        config_manager=cfg_mgr,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    # Simule un état où le flag _google_connected n'a pas encore été rafraîchi mais le service est authentifié
    bridge._google_connected = False
    bridge._voice_inbox_calendar_id = "inbox-cal"

    val_resp = bridge.validate_mobile_capture("mob-1")
    assert val_resp["ok"] is True
    fake_google.create_event.assert_called_once()
    fake_google.delete_event.assert_any_call("inbox-cal", "gcal-mob-1")

    # Réinitialise le flag _google_connected à False pour tester dismiss_mobile_capture indépendamment
    bridge._google_connected = False
    bridge._voice_inbox_calendar_id = "inbox-cal"
    dis_resp = bridge.dismiss_mobile_capture("mob-2")
    assert dis_resp["ok"] is True
    fake_google.delete_event.assert_any_call("inbox-cal", "gcal-mob-2")


# ---------------------------------------------------------------------------
# 7. Fallback credentials.json pour profils isolés & correctifs CSS Semaine/Tiroir
# ---------------------------------------------------------------------------


def test_credentials_fallback_for_isolated_profile_and_clear_missing_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_root = tmp_path / "repo"
    fake_root.mkdir()
    monkeypatch.setattr("src.paths.get_bundle_dir", lambda: fake_root)

    shared_root = tmp_path / "SmartPlanner"
    matteo_dir = shared_root / "profiles" / "matteo"
    matteo_dir.mkdir(parents=True)

    # 1. Absent partout -> MissingCredentialsError liste explicitement les chemins vérifiés
    search_paths = get_credentials_search_paths(matteo_dir)
    assert search_paths[0] == matteo_dir / "credentials.json"
    assert search_paths[1] == shared_root / "credentials.json"
    assert fake_root / "credentials.json" in search_paths
    assert get_credentials_path(matteo_dir) is None

    gcal = GoogleCalendarService(data_dir=matteo_dir)
    with pytest.raises(MissingCredentialsError) as exc_info:
        gcal.authenticate(open_browser=False)
    err_msg = str(exc_info.value)
    assert str(matteo_dir / "credentials.json") in err_msg
    assert str(shared_root / "credentials.json") in err_msg

    # 2. Présent dans le dossier racine partagé -> trouvé automatiquement par le profil Mattéo
    shared_creds = shared_root / "credentials.json"
    shared_creds.write_text('{"installed": {}}', encoding="utf-8")
    assert get_credentials_path(matteo_dir) == shared_creds

    # 3. Présent dans le dossier profil -> prioritaire sur le dossier racine partagé
    matteo_creds = matteo_dir / "credentials.json"
    matteo_creds.write_text('{"installed": {}}', encoding="utf-8")
    assert get_credentials_path(matteo_dir) == matteo_creds


def test_ui_css_commute_two_lines_and_soir_drawer_grid() -> None:
    css_text = Path("src/ui/web/styles.css").read_text(encoding="utf-8")
    assert ".event-pill.cat-commute .event-title" in css_text
    assert "line-clamp: 2;" in css_text
    assert ".planning-side-drawer .routine-days-checks" in css_text
    assert "grid-template-columns: repeat(7, minmax(0, 1fr));" in css_text


# ---------------------------------------------------------------------------
# 8. Basic-Fit (Avenue Villars) : 70 min par défaut, trajets 27 min aller/retour,
#    conflits, créneaux libres, synchro Google Calendar & note Hevy (profil Mattéo)
# ---------------------------------------------------------------------------


def test_basic_fit_default_duration_70m_and_commute_blocks_matteo_only() -> None:
    assert is_basic_fit_text("Basic-Fit") is True
    assert is_basic_fit_text("séance Basic-Fit") is True
    assert is_basic_fit_text("sport Basic-Fit") is True

    # Durée par défaut : 70 min chez Mattéo (sauf durée explicite), inchangé chez Chloé
    assert _estimate_auto_duration("Basic-Fit", profile_id="matteo") == BASIC_FIT_DEFAULT_DURATION_MINUTES == 70
    assert _estimate_auto_duration("séance Basic-Fit", profile_id="matteo") == 70
    assert _estimate_auto_duration("sport Basic-Fit", profile_id="matteo") == 70
    assert _estimate_auto_duration("Basic-Fit 45 min", profile_id="matteo") == 45
    assert _estimate_auto_duration("Basic-Fit", profile_id="default") == 60

    # Trajets aller/retour (27 min : 2m -> Chemin Vert + 10m tram Porte de Paris + 15m marche)
    matteo_cfg = build_profile_config("matteo")
    chloe_cfg = AppConfig()
    bf_ev = CalendarEvent(
        id="bf-1",
        title="Basic-Fit (Avenue Villars)",
        start=_dt(2026, 12, 9, 17, 0),
        end=_dt(2026, 12, 9, 18, 10),
        source=EventSource.GOOGLE_PERSONAL,
        location="Basic-Fit, Avenue Villars, Valenciennes",
    )

    matteo_blocks = build_constraint_blocks(
        events=[bf_ev],
        window_start=_dt(2026, 12, 9, 0, 0),
        window_end=_dt(2026, 12, 10, 0, 0),
        config=matteo_cfg,
    )
    bf_commutes = [b for b in matteo_blocks if "basicfit" in b.id]
    assert len(bf_commutes) == 2
    aller = next(b for b in bf_commutes if "aller" in b.id)
    retour = next(b for b in bf_commutes if "retour" in b.id)
    assert aller.start == _dt(2026, 12, 9, 16, 33)
    assert aller.end == _dt(2026, 12, 9, 17, 0)
    assert aller.duration_minutes == BASIC_FIT_COMMUTE_MINUTES == 27
    assert retour.start == _dt(2026, 12, 9, 18, 10)
    assert retour.end == _dt(2026, 12, 9, 18, 37)
    assert retour.duration_minutes == 27

    # Les trajets Basic-Fit sont bien déduits des créneaux libres
    free_gaps = compute_free_gaps(
        events=[bf_ev],
        config=matteo_cfg,
        window_start=_dt(2026, 12, 9, 14, 0),
        window_end=_dt(2026, 12, 9, 21, 0),
        round_start=False,
    )
    for gap in free_gaps:
        assert not (gap.start < retour.end and gap.end > aller.start)

    # Profil Chloé : aucun bloc trajet Basic-Fit généré
    chloe_blocks = build_constraint_blocks(
        events=[bf_ev],
        window_start=_dt(2026, 12, 9, 0, 0),
        window_end=_dt(2026, 12, 10, 0, 0),
        config=chloe_cfg,
    )
    assert not any("basicfit" in b.id for b in chloe_blocks)

    # Conflit détecté si le trajet aller/retour Basic-Fit chevauche un événement existant
    bf_task = TaskInput(raw_text="Séance Basic-Fit", duration_minutes=70)
    busy_conflict = [(_dt(2026, 12, 9, 16, 0), _dt(2026, 12, 9, 16, 45))]
    ok_conflict, reason = _is_interval_allowed_for_task(
        _dt(2026, 12, 9, 17, 0),
        _dt(2026, 12, 9, 18, 10),
        bf_task,
        {},
        busy_conflict,
        basic_fit_commute_min=BASIC_FIT_COMMUTE_MINUTES,
    )
    assert ok_conflict is False
    assert "basic-fit" in (reason or "").lower()

    # Raccourci UI Mattéo : label + 70 min + note Hevy optionnelle
    ui = get_profile_ui_metadata("matteo")
    bf_act = next(a for a in ui["flexible_activities"] if a["id"] == "basic-fit")
    assert bf_act["label"] == "Basic-Fit (70 min + trajets)"
    assert bf_act["duration_minutes"] == 70
    assert bf_act["commute_minutes"] == 27
    assert bf_act["supports_hevy_note"] is True


def test_basic_fit_assign_slot_syncs_google_commutes_and_hevy_note(tmp_path: Path) -> None:
    data_dir = tmp_path / "matteo_bf_gcal"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="matteo")

    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="matteo@gmail.com", summary="matteo@gmail.com", primary=True),
    ]
    fake_google.fetch_events.return_value = []
    fake_google.create_events_batch.return_value = [{"id": "gcal-bf-session"}]
    fake_google.create_event.side_effect = [{"id": "gcal-bf-aller"}, {"id": "gcal-bf-retour"}]

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="matteo",
        config_manager=cfg_mgr,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge.get_initial_state(fast_boot=True)

    # Placement sur un créneau libre demain 15h00 (avec 27 min aller avant et 27 min retour après)
    day = (datetime.now(PARIS) + timedelta(days=2)).date()
    session_start = datetime(day.year, day.month, day.day, 15, 0, tzinfo=PARIS)
    slot_end = datetime(day.year, day.month, day.day, 19, 0, tzinfo=PARIS)

    resp = bridge.assign_task_to_free_slot(
        {
            "id": "bf-task-1",
            "raw_text": "Basic-Fit (Avenue Villars)",
            "description": "Basic-Fit, Avenue Villars, Valenciennes · Hevy : Push A",
        },
        session_start.isoformat(),
        slot_end.isoformat(),
        None,  # Aucune durée explicite -> 70 min par défaut !
        False,
    )
    assert resp["ok"] is True
    # Session poussée via create_events_batch + 2 trajets aller/retour poussés via create_event
    fake_google.create_events_batch.assert_called_once()
    assert fake_google.create_event.call_count == 2

    reloaded = cfg_mgr.load(force_reload=True)
    session_ev = next(e for e in reloaded.local_confirmed_events if "Basic-Fit (Avenue Villars)" in e.title)
    assert session_ev.placed_minutes == 70
    assert "Hevy : Push A" in session_ev.description
    commute_evs = [e for e in reloaded.local_confirmed_events if e.category == "trajet" and "Basic-Fit" in e.title]
    assert len(commute_evs) == 2


def test_basic_fit_internal_e2e_simulation_strict_invariants(tmp_path: Path) -> None:
    """Simulation interne E2E (profil Mattéo) vérifiant les invariants stricts Basic-Fit :
    1. Aucun doublon ni préfixe parasite ('OTHER •'), même si l'agenda Google principal est aussi dans timetable_calendar_ids.
    2. Durée exacte de la séance = 70 min par défaut.
    3. Trajet aller = 27 min finissant pile au début de la séance (aller.end == seance.start).
    4. Trajet retour = 27 min démarrant pile à la fin de la séance (retour.start == seance.end), présent dans l'agenda.
    """

    def _assert_day_basic_fit_invariants(agenda: dict, target_date_iso: str, expected_start: datetime) -> None:
        day_obj = next((d for d in agenda["days"] if d["date_iso"] == target_date_iso), None)
        assert day_obj is not None, f"Jour {target_date_iso} introuvable dans agenda['days']"
        items = day_obj["items"]

        # 1. Aucun préfixe 'OTHER' sur aucun item Basic-Fit / trajet
        bf_related = [
            it for it in items
            if "basic-fit" in (it.get("title") or "").lower()
            or "basic-fit" in (it.get("display_title") or "").lower()
            or "basic-fit" in (it.get("location") or "").lower()
        ]
        for it in bf_related:
            assert "OTHER" not in (it.get("display_title") or ""), f"Préfixe parasite OTHER : {it}"
            assert (it.get("badge") or "") != "OTHER", f"Badge parasite OTHER : {it}"

        # 2. Exactement 1 séance Basic-Fit (pas de doublon, pas de catégorie 'course', durée 70 min)
        sessions = [
            it for it in bf_related
            if it.get("category") != "commute"
            and not (it.get("title") or "").lower().startswith("trajet ")
        ]
        assert len(sessions) == 1, f"Attendu exactement 1 séance Basic-Fit, trouvé {len(sessions)} : {sessions}"
        seance = sessions[0]
        assert seance["category"] != "course", f"Basic-Fit classé à tort comme cours : {seance}"
        s_start = datetime.fromisoformat(seance["start_iso"])
        s_end = datetime.fromisoformat(seance["end_iso"])
        assert s_start == expected_start
        assert int((s_end - s_start).total_seconds() // 60) == 70
        assert seance["duration_minutes"] == 70

        # 3. Exactement 1 trajet aller (27 min, aller.end == seance.start) et 1 trajet retour (27 min, retour.start == seance.end)
        commutes = [
            it for it in bf_related
            if it.get("category") == "commute"
            or (it.get("title") or "").lower().startswith("trajet ")
        ]
        assert len(commutes) == 2, f"Attendu exactement 2 trajets Basic-Fit (aller+retour), trouvé {len(commutes)} : {commutes}"
        for c in commutes:
            assert c["category"] == "commute", f"Trajet Basic-Fit mal classé : {c}"

        allers = [c for c in commutes if "aller" in (c.get("title") or "").lower()]
        retours = [c for c in commutes if "retour" in (c.get("title") or "").lower()]
        assert len(allers) == 1, f"Trajet aller manquant ou dupliqué : {commutes}"
        assert len(retours) == 1, f"Trajet retour manquant ou dupliqué : {commutes}"

        a_start = datetime.fromisoformat(allers[0]["start_iso"])
        a_end = datetime.fromisoformat(allers[0]["end_iso"])
        r_start = datetime.fromisoformat(retours[0]["start_iso"])
        r_end = datetime.fromisoformat(retours[0]["end_iso"])

        assert int((a_end - a_start).total_seconds() // 60) == 27
        assert a_end == s_start, f"Aller désaligné : aller.end={a_end} != seance.start={s_start}"
        assert int((r_end - r_start).total_seconds() // 60) == 27
        assert r_start == s_end, f"Retour désaligné : retour.start={r_start} != seance.end={s_end}"

        # Aucun trajet campus parasite généré pour une journée sans cours
        all_commutes = [it for it in items if it.get("category") == "commute"]
        assert len(all_commutes) == 2, f"Trajets parasites détectés : {all_commutes}"

    # --- Scénario 1 : Google Calendar connecté + 'primary' présent dans google_timetable_calendar_ids ---
    fake_api, _store = _build_fake_gcal_api()
    fake_creds = MagicMock()
    fake_creds.valid = True
    gcal_real_logic = GoogleCalendarService(credentials=fake_creds, service_builder=lambda _c: fake_api)

    dir_online = tmp_path / "sim_online"
    cfg_mgr_on = ConfigManager(data_dir=dir_online, env_path=tmp_path / "missing.env", profile="matteo")
    cfg_on = cfg_mgr_on.load()
    # Reproduit le cas réel où 'primary' est aussi listé dans google_timetable_calendar_ids
    cfg_mgr_on.save(cfg_on.model_copy(update={"google_timetable_calendar_ids": ["primary"]}))

    bridge_on = SmartPlannerBridge(
        data_dir=dir_online,
        profile="matteo",
        config_manager=cfg_mgr_on,
        google_service=gcal_real_logic,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge_on.get_initial_state(fast_boot=True)

    today = datetime.now(PARIS).date()
    # Choisit un jour dans la semaine courante (semaine affichée par défaut)
    week_monday = today - timedelta(days=today.weekday())
    target_day = week_monday + timedelta(days=min(6, today.weekday() + 1 if today.weekday() < 6 else 6))
    session_start = datetime(target_day.year, target_day.month, target_day.day, 15, 0, tzinfo=PARIS)
    slot_end = datetime(target_day.year, target_day.month, target_day.day, 19, 0, tzinfo=PARIS)

    place_resp = bridge_on.assign_task_to_free_slot(
        {
            "id": "bf-sim-1",
            "raw_text": "Basic-Fit (Avenue Villars)",
            "description": "Basic-Fit, Avenue Villars, Valenciennes · Hevy : Push A",
        },
        session_start.isoformat(),
        slot_end.isoformat(),
        None,
        False,
    )
    assert place_resp["ok"] is True, place_resp
    _assert_day_basic_fit_invariants(place_resp["data"]["agenda"], target_day.isoformat(), session_start)

    # Rafraîchissement complet après sync Google : toujours 0 doublon, 0 OTHER, aller + séance + retour alignés
    refresh_resp = bridge_on.refresh_agenda(0)
    assert refresh_resp["ok"] is True
    _assert_day_basic_fit_invariants(refresh_resp["data"], target_day.isoformat(), session_start)

    # --- Scénario 2 : Mode hors-ligne ---
    dir_offline = tmp_path / "sim_offline"
    cfg_mgr_off = ConfigManager(data_dir=dir_offline, env_path=tmp_path / "missing.env", profile="matteo")
    fake_gcal_off = MagicMock(spec=GoogleCalendarService)
    fake_gcal_off.is_authenticated.return_value = False
    bridge_off = SmartPlannerBridge(
        data_dir=dir_offline,
        profile="matteo",
        config_manager=cfg_mgr_off,
        google_service=fake_gcal_off,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge_off.get_initial_state(fast_boot=True)
    off_resp = bridge_off.assign_task_to_free_slot(
        {"id": "bf-off-1", "raw_text": "séance Basic-Fit"},
        session_start.isoformat(),
        slot_end.isoformat(),
        None,
        False,
    )
    assert off_resp["ok"] is True, off_resp
    _assert_day_basic_fit_invariants(off_resp["data"]["agenda"], target_day.isoformat(), session_start)

    # --- Scénario 3 : Ajout rapide add_impromptu_event sans end_iso explicite ---
    dir_imp = tmp_path / "sim_imp"
    cfg_mgr_imp = ConfigManager(data_dir=dir_imp, env_path=tmp_path / "missing.env", profile="matteo")
    bridge_imp = SmartPlannerBridge(
        data_dir=dir_imp,
        profile="matteo",
        config_manager=cfg_mgr_imp,
        google_service=fake_gcal_off,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge_imp.get_initial_state(fast_boot=True)
    imp_resp = bridge_imp.add_impromptu_event("Basic-Fit", session_start.isoformat(), "")
    assert imp_resp["ok"] is True, imp_resp
    _assert_day_basic_fit_invariants(imp_resp["data"]["agenda"], target_day.isoformat(), session_start)

    # --- Scénario 4 : Journée AVEC cours INSA + séance Basic-Fit en soirée (aucun mélange campus/Basic-Fit) ---
    dir_mix = tmp_path / "sim_mix"
    cfg_mgr_mix = ConfigManager(data_dir=dir_mix, env_path=tmp_path / "missing.env", profile="matteo")
    ics_mix = ICSService(data_dir=dir_mix)
    d_str = target_day.strftime("%Y%m%d")
    ics_mix.cache_path.write_bytes(
        f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:matteo-mix-course-1
DTSTART:{d_str}T073000Z
DTEND:{d_str}T093000Z
SUMMARY:TD : AUTOMATIQUE
LOCATION:CARPEAUX - S04
END:VEVENT
END:VCALENDAR
""".encode("utf-8")
    )
    bridge_mix = SmartPlannerBridge(
        data_dir=dir_mix,
        profile="matteo",
        config_manager=cfg_mgr_mix,
        ics_service=ics_mix,
        google_service=fake_gcal_off,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge_mix.get_initial_state(fast_boot=True)
    eve_start = datetime(target_day.year, target_day.month, target_day.day, 17, 0, tzinfo=PARIS)
    eve_end = datetime(target_day.year, target_day.month, target_day.day, 20, 30, tzinfo=PARIS)
    mix_resp = bridge_mix.assign_task_to_free_slot(
        {"id": "bf-mix-1", "raw_text": "Basic-Fit (Avenue Villars)"},
        eve_start.isoformat(),
        eve_end.isoformat(),
        None,
        False,
    )
    assert mix_resp["ok"] is True, mix_resp
    day_mix = next(d for d in mix_resp["data"]["agenda"]["days"] if d["date_iso"] == target_day.isoformat())
    bf_mix_items = [
        it for it in day_mix["items"]
        if "basic-fit" in (it.get("title") or "").lower()
    ]
    bf_mix_sessions = [it for it in bf_mix_items if it["category"] != "commute"]
    bf_mix_commutes = [it for it in bf_mix_items if it["category"] == "commute"]
    assert len(bf_mix_sessions) == 1
    assert bf_mix_sessions[0]["duration_minutes"] == 70
    assert len(bf_mix_commutes) == 2
    a_mix = next(c for c in bf_mix_commutes if "aller" in c["title"].lower())
    r_mix = next(c for c in bf_mix_commutes if "retour" in c["title"].lower())
    assert datetime.fromisoformat(a_mix["end_iso"]) == eve_start
    assert datetime.fromisoformat(r_mix["start_iso"]) == eve_start + timedelta(minutes=70)
    assert a_mix["duration_minutes"] == 27
    assert r_mix["duration_minutes"] == 27


def test_basic_fit_cascade_deletion_and_return_to_list_removes_commutes_and_google_events(
    tmp_path: Path,
) -> None:
    """Vérifie la suppression en cascade d'une séance Basic-Fit (aller 27m + séance 70m + retour 27m) :
    - via delete_placed_event (avec Google Calendar mocké) : séance + aller + retour supprimés localement,
      dans l'agenda, dans les contraintes et sur Google Calendar (3 appels delete_event).
    - via return_placed_task_to_list : idem + tâche remise en liste.
    - suppression directe d'un trajet isolé : propre et sans erreur.
    """
    today = datetime.now(PARIS).date()
    week_monday = today - timedelta(days=today.weekday())
    target_day = week_monday + timedelta(days=min(6, today.weekday() + 1 if today.weekday() < 6 else 6))
    session_start = datetime(target_day.year, target_day.month, target_day.day, 15, 0, tzinfo=PARIS)
    slot_end = datetime(target_day.year, target_day.month, target_day.day, 19, 0, tzinfo=PARIS)

    # 1. Suppression via delete_placed_event avec synchro Google mockée
    data_dir = tmp_path / "bf_cascade_del"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="matteo")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="matteo@gmail.com", summary="matteo@gmail.com", primary=True),
    ]
    fake_google.fetch_events.return_value = []
    fake_google.create_events_batch.return_value = [{"id": "gcal-bf-session"}]
    fake_google.create_event.side_effect = [{"id": "gcal-bf-aller"}, {"id": "gcal-bf-retour"}]
    fake_google.delete_event.return_value = True

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="matteo",
        config_manager=cfg_mgr,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge.get_initial_state(fast_boot=True)

    place_resp = bridge.assign_task_to_free_slot(
        {"id": "bf-del-1", "raw_text": "Basic-Fit (Avenue Villars)"},
        session_start.isoformat(),
        slot_end.isoformat(),
        None,
        False,
    )
    assert place_resp["ok"] is True
    session_loc_id = place_resp["data"]["placed_event"]["id"]

    # Avant suppression : séance + 2 trajets présents dans local_confirmed_events et dans l'agenda
    assert len(cfg_mgr.load(force_reload=True).local_confirmed_events) == 3

    del_resp = bridge.delete_placed_event(session_loc_id)
    assert del_resp["ok"] is True

    # Après suppression : 0 événement Basic-Fit ni trajet Basic-Fit dans local_confirmed_events, agenda et contraintes
    assert cfg_mgr.load(force_reload=True).local_confirmed_events == []
    day_after = next(d for d in del_resp["data"]["agenda"]["days"] if d["date_iso"] == target_day.isoformat())
    assert not any("basic-fit" in (it.get("title") or "").lower() for it in day_after["items"])
    assert not any("basicfit" in b.id for b in bridge._constraints)

    # delete_event a bien été appelé pour les 3 IDs Google (séance + aller + retour)
    deleted_gcal_ids = {call.args[1] for call in fake_google.delete_event.call_args_list}
    assert deleted_gcal_ids == {"gcal-bf-session", "gcal-bf-aller", "gcal-bf-retour"}

    # 2. Remise en liste via return_placed_task_to_list (avec ID Google passé directement)
    fake_google.reset_mock()
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="matteo@gmail.com", summary="matteo@gmail.com", primary=True),
    ]
    fake_google.fetch_events.return_value = []
    fake_google.create_events_batch.return_value = [{"id": "gcal-bf-s2"}]
    fake_google.create_event.side_effect = [{"id": "gcal-bf-a2"}, {"id": "gcal-bf-r2"}]
    fake_google.delete_event.return_value = True

    place2 = bridge.assign_task_to_free_slot(
        {"id": "bf-ret-1", "raw_text": "Basic-Fit (Avenue Villars)"},
        session_start.isoformat(),
        slot_end.isoformat(),
        None,
        False,
    )
    assert place2["ok"] is True

    ret_resp = bridge.return_placed_task_to_list("gcal-bf-s2")
    assert ret_resp["ok"] is True
    assert cfg_mgr.load(force_reload=True).local_confirmed_events == []
    day_ret = next(d for d in ret_resp["data"]["agenda"]["days"] if d["date_iso"] == target_day.isoformat())
    assert not any("basic-fit" in (it.get("title") or "").lower() for it in day_ret["items"])
    assert any("basic-fit" in t["raw_text"].lower() for t in ret_resp["data"]["todo_tasks"])
    deleted_gcal_ids_2 = {call.args[1] for call in fake_google.delete_event.call_args_list}
    assert deleted_gcal_ids_2 == {"gcal-bf-s2", "gcal-bf-a2", "gcal-bf-r2"}

    # 3. Suppression directe d'un trajet isolé : propre, sans erreur ni crash
    fake_google.reset_mock()
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="matteo@gmail.com", summary="matteo@gmail.com", primary=True),
    ]
    fake_google.fetch_events.return_value = []
    fake_google.create_events_batch.return_value = [{"id": "gcal-bf-s3"}]
    fake_google.create_event.side_effect = [{"id": "gcal-bf-a3"}, {"id": "gcal-bf-r3"}]
    fake_google.delete_event.return_value = True

    place3 = bridge.assign_task_to_free_slot(
        {"id": "bf-iso-1", "raw_text": "Basic-Fit (Avenue Villars)"},
        session_start.isoformat(),
        slot_end.isoformat(),
        None,
        False,
    )
    assert place3["ok"] is True
    aller_loc = next(
        e for e in cfg_mgr.load(force_reload=True).local_confirmed_events
        if "aller" in e.title.lower() and "basic-fit" in e.title.lower()
    )
    del_commute_resp = bridge.delete_placed_event(aller_loc.id)
    assert del_commute_resp["ok"] is True
    # Seul le trajet aller a été supprimé sur Google ; la séance reste intacte
    assert {call.args[1] for call in fake_google.delete_event.call_args_list} == {"gcal-bf-a3"}
    remaining_titles = [e.title for e in cfg_mgr.load(force_reload=True).local_confirmed_events]
    assert any("Basic-Fit (Avenue Villars)" in t for t in remaining_titles)


# ---------------------------------------------------------------------------
# 9. Trains Lorraine TGV / Pont-à-Mousson, période de fermeture (21 déc – 4 jan)
#    et tram d'approche avant un train Valenciennes -> Lille (Chemin Vert / Campus)
# ---------------------------------------------------------------------------


def test_lorraine_train_dedup_no_return_tram_and_no_cancel_course(tmp_path: Path) -> None:
    """Un train 'Train to LORRAINE TGV' (14:01 - 16:48) même lu depuis un calendrier listé dans
    google_timetable_calendar_ids + doublon Gmail :
    - apparaît 1 seule fois en catégorie 'train' (pas de doublon, pas de can_dismiss / 'Annuler ce cours'),
    - ne génère JAMAIS de 'Trajet retour · Tram T1' à 16:48.
    """
    initial_gcal = [
        {
            "id": "gcal-train-1",
            "summary": "Train to LORRAINE TGV",
            "start": {"dateTime": "2026-12-11T14:01:00+01:00", "timeZone": "Europe/Paris"},
            "end": {"dateTime": "2026-12-11T16:48:00+01:00", "timeZone": "Europe/Paris"},
            "location": "Gare de Lille Europe",
            "description": "Billet SNCF Connect — Voiture 12 Place 41",
        },
        {
            "id": "gcal-train-dup",
            "summary": "Train to LORRAINE TGV",
            "start": {"dateTime": "2026-12-11T14:01:00+01:00", "timeZone": "Europe/Paris"},
            "end": {"dateTime": "2026-12-11T16:48:00+01:00", "timeZone": "Europe/Paris"},
        },
    ]
    fake_api, _store = _build_fake_gcal_api(initial_gcal)
    fake_creds = MagicMock()
    fake_creds.valid = True
    gcal_svc = GoogleCalendarService(credentials=fake_creds, service_builder=lambda _c: fake_api)

    data_dir = tmp_path / "matteo_lorraine"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="matteo")
    cfg = cfg_mgr.load()
    # Reproduit le cas où primary est aussi dans timetable_calendar_ids
    cfg_mgr.save(cfg.model_copy(update={"google_timetable_calendar_ids": ["primary"]}))

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="matteo",
        config_manager=cfg_mgr,
        google_service=gcal_svc,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    fixed_now = _dt(2026, 12, 11, 8, 0)
    agenda = bridge._sync_events_internal(now=fixed_now, week_offset=0)
    fri = next(d for d in agenda["days"] if d["date_iso"] == "2026-12-11")

    train_items = [it for it in fri["items"] if "lorraine" in (it.get("title") or "").lower()]
    assert len(train_items) == 1, f"Doublon train détecté : {train_items}"
    tr = train_items[0]
    assert tr["category"] == "train"
    assert tr["badge"] == "Train"
    assert tr["can_dismiss"] is False, "Un train ne doit jamais proposer 'Annuler ce cours'"

    # Aucun trajet retour tram Valenciennes généré après l'arrivée à Lorraine TGV
    commute_items = [it for it in fri["items"] if it.get("category") == "commute"]
    assert commute_items == [], f"Trajet retour parasite généré après train Lorraine TGV : {commute_items}"


def test_matteo_closure_period_dec21_to_jan4_skips_auto_campus_commutes() -> None:
    assert is_in_matteo_closure_period(_dt(2026, 12, 20, 10, 0).date()) is False
    assert is_in_matteo_closure_period(_dt(2026, 12, 21, 10, 0).date()) is True
    assert is_in_matteo_closure_period(_dt(2026, 12, 25, 10, 0).date()) is True
    assert is_in_matteo_closure_period(_dt(2027, 1, 1, 10, 0).date()) is True
    assert is_in_matteo_closure_period(_dt(2027, 1, 4, 10, 0).date()) is True
    assert is_in_matteo_closure_period(_dt(2027, 1, 5, 10, 0).date()) is False

    matteo_cfg = build_profile_config("matteo")
    chloe_cfg = AppConfig()
    course_in_closure = CalendarEvent(
        id="ics-dec22",
        title="TD Résiduel",
        start=_dt(2026, 12, 22, 10, 0),
        end=_dt(2026, 12, 22, 12, 0),
        source=EventSource.ICS_TIMETABLE,
        location="CARPEAUX - S04",
        campus="Carpeaux",
    )

    matteo_blocks = build_constraint_blocks(
        events=[course_in_closure],
        window_start=_dt(2026, 12, 22, 0, 0),
        window_end=_dt(2026, 12, 23, 0, 0),
        config=matteo_cfg,
    )
    assert not any(b.id.startswith("constraint-commute-") for b in matteo_blocks)

    # Profil Chloé non impacté
    chloe_blocks = build_constraint_blocks(
        events=[course_in_closure],
        window_start=_dt(2026, 12, 22, 0, 0),
        window_end=_dt(2026, 12, 23, 0, 0),
        config=chloe_cfg,
    )
    assert any(b.id.startswith("constraint-commute-") for b in chloe_blocks)


def test_pre_train_tram_calculation_from_chemin_vert_and_from_campus_with_margin() -> None:
    train_val_lille = CalendarEvent(
        id="tr-val-lille",
        title="TER Valenciennes → Lille Flandres",
        start=_dt(2026, 12, 11, 16, 25),
        end=_dt(2026, 12, 11, 17, 15),
        source=EventSource.GOOGLE_PERSONAL,
        is_train=True,
        location="Gare de Valenciennes",
    )
    assert is_valenciennes_departure_train(train_val_lille) is True
    assert is_lorraine_bound_train(train_val_lille) is False

    # 1. Depuis Chemin Vert / domicile avec marge 10 min :
    #    arrivée gare 16:15 -> tram 15:59 (14m + 2m quai) -> départ domicile 15:57 (2m marche)
    cfg_10 = build_profile_config("matteo")
    cfg_10 = cfg_10.model_copy(
        update={"transport": cfg_10.transport.model_copy(update={"train_station_margin_minutes": 10})}
    )
    blocks_cv_10 = build_constraint_blocks(
        events=[train_val_lille],
        window_start=_dt(2026, 12, 11, 0, 0),
        window_end=_dt(2026, 12, 12, 0, 0),
        config=cfg_10,
    )
    tram_10 = [b for b in blocks_cv_10 if b.id.startswith("constraint-commute-train-")]
    assert len(tram_10) == 1
    assert tram_10[0].start == _dt(2026, 12, 11, 15, 57)
    assert tram_10[0].end == _dt(2026, 12, 11, 16, 25)
    assert "Chemin Vert 15:59" in tram_10[0].title
    assert "Gare 16:15" in tram_10[0].title
    assert "marge 10 min" in tram_10[0].title

    # 2. Depuis Chemin Vert avec marge 5 min :
    #    arrivée gare 16:20 -> tram 16:04 -> départ domicile 16:02
    cfg_5 = cfg_10.model_copy(
        update={"transport": cfg_10.transport.model_copy(update={"train_station_margin_minutes": 5})}
    )
    blocks_cv_5 = build_constraint_blocks(
        events=[train_val_lille],
        window_start=_dt(2026, 12, 11, 0, 0),
        window_end=_dt(2026, 12, 12, 0, 0),
        config=cfg_5,
    )
    tram_5 = [b for b in blocks_cv_5 if b.id.startswith("constraint-commute-train-")]
    assert len(tram_5) == 1
    assert tram_5[0].start == _dt(2026, 12, 11, 16, 2)
    assert "Chemin Vert 16:04" in tram_5[0].title
    assert "Gare 16:20" in tram_5[0].title
    assert "marge 5 min" in tram_5[0].title

    # 3. Depuis un cours sur le campus qui finit à 16:00 (train 16:25, marge 10 min) :
    #    arrivée gare 16:15 -> tram campus 15:56 (17m + 2m quai) -> quitter le cours à 15:52 (4m marche)
    #    + aucun trajet retour campus -> domicile parasite !
    campus_course = CalendarEvent(
        id="c-campus-1",
        title="TD Automatique",
        start=_dt(2026, 12, 11, 14, 0),
        end=_dt(2026, 12, 11, 16, 0),
        source=EventSource.ICS_TIMETABLE,
        location="CARPEAUX - S04",
        campus="Carpeaux",
    )
    blocks_campus = build_constraint_blocks(
        events=[campus_course, train_val_lille],
        window_start=_dt(2026, 12, 11, 0, 0),
        window_end=_dt(2026, 12, 12, 0, 0),
        config=cfg_10,
    )
    tram_campus = [b for b in blocks_campus if b.id.startswith("constraint-commute-train-")]
    assert len(tram_campus) == 1
    assert tram_campus[0].start == _dt(2026, 12, 11, 15, 52)
    assert tram_campus[0].end == _dt(2026, 12, 11, 16, 25)
    assert "Quitter le cours à 15:52" in tram_campus[0].title
    assert "Tram 15:56" in tram_campus[0].title
    assert "Gare 16:15" in tram_campus[0].title
    # Pas de trajet retour campus -> domicile généré après le cours puisque Mattéo part à la gare !
    assert not any("constraint-commute-retour-" in b.id for b in blocks_campus)

    # Le bloc tram avant train est bien soustrait des créneaux libres
    gaps = compute_free_gaps(
        events=[train_val_lille],
        config=cfg_10,
        window_start=_dt(2026, 12, 11, 14, 0),
        window_end=_dt(2026, 12, 11, 18, 0),
        round_start=False,
    )
    for g in gaps:
        assert not (g.start < _dt(2026, 12, 11, 16, 25) and g.end > _dt(2026, 12, 11, 15, 57))


# ---------------------------------------------------------------------------
# 10. Synonymes salle de sport / muscu -> Basic-Fit (70 min + 27 min A/R = 124 min)
#     sur profil Mattéo uniquement (fr_parser, scheduler et prompt IA Gemini/Ollama)
# ---------------------------------------------------------------------------


def test_matteo_gym_synonyms_fr_parser_scheduler_and_ai_prompt_only_for_matteo() -> None:
    now = _dt(2026, 12, 9, 9, 0)
    phrases = (
        "aller à la salle de sport",
        "salle de sport",
        "aller à la salle",
        "muscu",
        "musculation",
        "séance sport",
    )

    for phrase in phrases:
        assert is_matteo_gym_text(phrase) is True
        assert is_basic_fit_text(phrase, include_gym_synonyms=True) is True
        # Profil Mattéo : 70 min automatiques dans fr_parser et scheduler
        parsed_m = parse_french_datetime(phrase, now=now, profile_id="matteo")
        assert parsed_m.duration_minutes == 70, f"Échec fr_parser Mattéo pour {phrase!r}"
        assert _estimate_auto_duration(phrase, profile_id="matteo") == 70

        # Profil Chloé (default) : inchangé (pas de 70 min forcés)
        parsed_c = parse_french_datetime(phrase, now=now, profile_id="default")
        assert parsed_c.duration_minutes is None, f"Profil default altéré pour {phrase!r}"
        assert _estimate_auto_duration(phrase, profile_id="default") != 70

    # Durée explicite respectée même sur Mattéo
    assert parse_french_datetime("muscu 45 min", now=now, profile_id="matteo").duration_minutes is None
    assert _estimate_auto_duration("muscu 45 min", profile_id="matteo") == 45

    # Événement fixe avec heure simple : 70 min chez Mattéo, 60 min chez Chloé
    fixed_m = parse_french_datetime("aller à la salle de sport demain à 17h", now=now, profile_id="matteo")
    fixed_c = parse_french_datetime("aller à la salle de sport demain à 17h", now=now, profile_id="default")
    assert fixed_m.is_fixed_event is True and fixed_m.duration_minutes == 70
    assert fixed_c.is_fixed_event is True and fixed_c.duration_minutes == 60

    # Trajets aller/retour 27 min générés pour "Aller à la salle de sport" sur Mattéo, PAS sur Chloé
    matteo_cfg = build_profile_config("matteo")
    chloe_cfg = AppConfig()
    gym_ev = CalendarEvent(
        id="gym-ev-1",
        title="Aller à la salle de sport",
        start=_dt(2026, 12, 9, 17, 0),
        end=_dt(2026, 12, 9, 18, 10),
        source=EventSource.GOOGLE_PERSONAL,
    )
    m_blocks = build_constraint_blocks(
        events=[gym_ev],
        window_start=_dt(2026, 12, 9, 0, 0),
        window_end=_dt(2026, 12, 10, 0, 0),
        config=matteo_cfg,
    )
    bf_commutes = [b for b in m_blocks if "basicfit" in b.id]
    assert len(bf_commutes) == 2
    assert {b.duration_minutes for b in bf_commutes} == {27}

    c_blocks = build_constraint_blocks(
        events=[gym_ev],
        window_start=_dt(2026, 12, 9, 0, 0),
        window_end=_dt(2026, 12, 10, 0, 0),
        config=chloe_cfg,
    )
    assert not any("basicfit" in b.id for b in c_blocks)

    # Planification locale : saute un trou de 90 min (< 124 min) et place la séance de 70 min dans un créneau >= 124 min
    busy_morning = CalendarEvent(
        id="busy-1",
        title="Réunion",
        start=_dt(2026, 12, 9, 10, 30),
        end=_dt(2026, 12, 9, 12, 0),
        source=EventSource.GOOGLE_PERSONAL,
    )
    res_local = generate_schedule_proposal(
        tasks=[TaskInput(raw_text="aller à la salle de sport")],
        events=[busy_morning],
        config=matteo_cfg,
        now=_dt(2026, 12, 9, 9, 0),
        force_local=True,
    )
    assert len(res_local.proposed_events) == 1
    placed = res_local.proposed_events[0]
    assert placed.duration_minutes == 70
    # Ne peut pas être dans le créneau 09:00-10:30 (90 min < 124 min requis)
    assert placed.start >= _dt(2026, 12, 9, 13, 30)

    # Contexte envoyé à l'IA (Ollama / Gemini) : inclut explicitement la règle 124 min chez Mattéo, absent chez Chloé
    captured_matteo: dict[str, object] = {}

    def _capture_matteo(**kwargs):
        captured_matteo["notes"] = list(kwargs.get("extra_context_notes") or [])
        raise GeminiServiceError("stop")

    from src.services.gemini_service import GeminiServiceError

    fake_ai_m = MagicMock(spec=GeminiSchedulerService)
    fake_ai_m.propose_schedule.side_effect = _capture_matteo
    generate_schedule_proposal(
        tasks=[TaskInput(raw_text="aller à la salle de sport")],
        events=[],
        config=matteo_cfg,
        gemini_service=fake_ai_m,
        now=now,
    )
    joined_m = "\n".join(str(n) for n in captured_matteo.get("notes", []))
    assert "124 min" in joined_m
    assert "70 min" in joined_m
    assert "27 min" in joined_m
    assert "aller à la salle de sport" in joined_m

    captured_chloe: dict[str, object] = {}

    def _capture_chloe(**kwargs):
        captured_chloe["notes"] = list(kwargs.get("extra_context_notes") or [])
        raise GeminiServiceError("stop")

    fake_ai_c = MagicMock(spec=GeminiSchedulerService)
    fake_ai_c.propose_schedule.side_effect = _capture_chloe
    generate_schedule_proposal(
        tasks=[TaskInput(raw_text="aller à la salle de sport")],
        events=[],
        config=chloe_cfg,
        gemini_service=fake_ai_c,
        now=now,
    )
    joined_c = "\n".join(str(n) for n in captured_chloe.get("notes", []))
    assert "124 min" not in joined_c
