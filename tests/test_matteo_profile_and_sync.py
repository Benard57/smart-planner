"""Tests unitaires et d'intégration pour le profil isolé Mattéo, la synchro Google/Apple et les trajets."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.core.scheduler import (
    build_constraint_blocks,
    compute_ics_dismissal_key,
    is_train_event,
    merge_events,
)
from src.models import (
    AppConfig,
    CalendarEvent,
    CourseType,
    DEFAULT_UI_THEME,
    EventSource,
    GoogleCalendarInfo,
    TransportConfig,
)
from src.paths import APP_NAME, get_app_data_dir, resolve_local_profile_id
from src.profiles import build_profile_config, get_profile_ui_metadata
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService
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
    assert cfg.transport.home_address == "14 rue Michel Moriamé, 59300 Aulnoy-lez-Valenciennes"
    assert cfg.transport.nearest_tram_stop == "Chemin Vert"
    assert cfg.transport.commute_mode == "auto"
    assert cfg.transport.destination_modes["carpeaux"] == "walk"
    assert cfg.transport.destination_modes["claudin_lejeune"] == "tram"
    assert cfg.transport.parents_home_address == "4 rue Saint-Rémy, 54700 Maidières"
    assert cfg.transport.main_train_route == "Lille Europe – Lorraine TGV"

    # Magasins prioritaires : E.Leclerc (12 rue Michel Moriamé), Auchan, Picard
    assert [s.name for s in cfg.favorite_stores[:3]] == ["E.Leclerc", "Auchan", "Picard"]
    assert "12 rue Michel Moriamé" in cfg.favorite_stores[0].area
    assert cfg.last_drive_provider == "E.Leclerc Drive"

    # Clarinette (banda) disponible en routine souple ; pas d'automatisation rigide pour le sport
    assert any("clarinette" in r.title.lower() and r.auto_schedule is False for r in cfg.routines)
    assert cfg.dynamic_rules == []

    # Rechargement : les migrations Chloé ne doivent jamais écraser le profil Mattéo
    reloaded = mgr.load(force_reload=True)
    assert reloaded.transport.home_address == "14 rue Michel Moriamé, 59300 Aulnoy-lez-Valenciennes"
    assert reloaded.transport.nearest_tram_stop == "Chemin Vert"
    assert reloaded.favorite_stores[0].name == "E.Leclerc"

    # Métadonnées UI : exemples révisions/gaming/MOO, raccourci souple Basic-Fit, RDV minimal
    ui = get_profile_ui_metadata("matteo")
    assert any("gaming" in ex.lower() for ex in ui["task_examples"])
    assert any("moo" in ex.lower() for ex in ui["task_examples"])
    assert any("révis" in ex.lower() for ex in ui["task_examples"])
    assert any("basic-fit" in act["label"].lower() for act in ui["flexible_activities"])
    assert ui["minimal_appointments"] is True
    assert ui["show_estheticienne_preset"] is False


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

    # Aller vers Carpeaux -> à pied (11 min)
    assert "À pied" in aller.title
    assert "Carpeaux" in aller.title
    assert aller.duration_minutes == 11

    # Retour depuis Claudin Le Jeune -> Tram T1/T2 depuis Moriamez Recherche vers Chemin Vert (4 min de rame)
    assert "Tram" in retour.title
    assert "Moriamez Recherche →" in retour.title
    assert "Chemin Vert" in retour.title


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
    tomorrow = (datetime.now(PARIS) + timedelta(days=1)).date()
    d_str = tomorrow.strftime("%Y%m%d")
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
