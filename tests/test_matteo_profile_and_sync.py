"""Tests unitaires et d'intégration pour les profils dynamiques isolés, l'onboarding neutre et la synchro."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.config_manager import ConfigManager
from src.core.scheduler import (
    _is_interval_allowed_for_task,
    compute_ics_dismissal_key,
    is_train_event,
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
    MobileInboxItem,
    TaskInput,
)
from src.paths import (
    APP_NAME,
    MAX_PROFILE_ID_LENGTH,
    discover_profiles,
    get_app_data_dir,
    get_credentials_path,
    get_credentials_search_paths,
    normalize_profile_id,
    resolve_local_profile_id,
)
from src.profiles import (
    build_profile_config,
    create_profile_on_disk,
    delete_profile_on_disk,
    get_available_profiles,
    get_profile_ui_metadata,
    rename_profile_on_disk,
    slugify_profile_name,
)
from src.services.booking_automation import detect_proactive_appointment_proposals
from src.services.gemini_service import GeminiSchedulerService
from src.services.google_calendar import GoogleCalendarService, MissingCredentialsError
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def _dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


# ---------------------------------------------------------------------------
# 1. Premier lancement sans profil & profils dynamiques isolés
# ---------------------------------------------------------------------------


def test_first_launch_without_profiles_opens_neutral_onboarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SMARTPLANNER_DATA_DIR", raising=False)
    monkeypatch.delenv("SMARTPLANNER_PROFILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    root_dir = tmp_path / APP_NAME
    assert discover_profiles(root_dir=root_dir) == []
    assert get_available_profiles(root_dir=root_dir) == []
    assert resolve_local_profile_id(project_root=tmp_path, env_path=tmp_path / "missing.env", root_dir=root_dir) is None

    bridge = SmartPlannerBridge(data_dir=root_dir, prompt_profile_on_launch=True)
    init = bridge.get_initial_state(fast_boot=True)
    assert init["ok"] is True
    data = init["data"]
    assert data["available_profiles"] == []
    assert data["needs_onboarding"] is True
    assert data["prompt_profile_on_launch"] is False
    # Aucun config.json fantôme écrit avant la création effective d'un profil
    assert not (root_dir / "config.json").exists()

    # Création d'un premier profil neutre via l'écran d'onboarding
    created = bridge.create_profile(
        {
            "name": "Alex",
            "city": "Lyon",
            "school_or_workplace": "Entreprise Tech",
            "commute_mode": "bike",
            "sleep_start": "23:00",
            "sleep_end": "07:00",
        }
    )
    assert created["ok"] is True
    c_data = created["data"]
    assert c_data["created_profile_id"] == "alex"
    assert c_data["profile_id"] == "alex"
    assert c_data["needs_onboarding"] is False
    assert (root_dir / "profiles" / "alex" / "config.json").is_file()
    assert c_data["config"]["profile_label"] == "Alex"
    assert c_data["config"]["school_or_workplace"] == "Entreprise Tech"
    assert c_data["config"]["transport"]["home_city"] == "Lyon"
    assert c_data["config"]["transport"]["commute_mode"] == "bike"
    assert c_data["config"]["constraints"]["sleep_start"] == "23:00"
    assert c_data["config"]["constraints"]["sleep_end"] == "07:00"
    assert c_data["campus_pack_active"] is False
    assert len(c_data["available_profiles"]) == 1
    assert c_data["available_profiles"][0]["id"] == "alex"


def test_existing_profiles_retrocompatibility_and_crud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SMARTPLANNER_DATA_DIR", raising=False)
    monkeypatch.delenv("SMARTPLANNER_PROFILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    root_dir = tmp_path / APP_NAME
    # Simule un profil local déjà présent sur la machine dans profiles/matteo (rétrocompatibilité)
    existing_dir = root_dir / "profiles" / "matteo"
    existing_dir.mkdir(parents=True)
    existing_cfg = {
        "profile_id": "matteo",
        "profile_label": "Mattéo",
        "onboarding_completed": True,
        "todo_tasks": [{"id": "t-keep", "raw_text": "Tâche existante à préserver"}],
        "transport": {"home_city": "Valenciennes", "home_address": "Adresse locale perso"},
    }
    (existing_dir / "config.json").write_text(json.dumps(existing_cfg), encoding="utf-8")

    # Simule aussi un profil legacy racine configuré
    legacy_cfg = {
        "profile_id": "default",
        "profile_label": "Profil Historique",
        "onboarding_completed": True,
    }
    (root_dir / "config.json").write_text(json.dumps(legacy_cfg), encoding="utf-8")

    bridge = SmartPlannerBridge(data_dir=root_dir, prompt_profile_on_launch=True)
    init = bridge.get_initial_state(fast_boot=True)
    assert init["ok"] is True
    ids = [p["id"] for p in init["data"]["available_profiles"]]
    assert "matteo" in ids
    assert "default" in ids
    assert init["data"]["prompt_profile_on_launch"] is True
    assert init["data"]["needs_onboarding"] is False

    # Vérifie que les données existantes du profil local ne sont JAMAIS supprimées ni écrasées
    sw_m = bridge.switch_profile("matteo")
    assert sw_m["ok"] is True
    assert sw_m["data"]["config"]["transport"]["home_address"] == "Adresse locale perso"
    assert [t["raw_text"] for t in sw_m["data"]["config"]["todo_tasks"]] == ["Tâche existante à préserver"]

    # Créer un nouveau profil supplémentaire
    c2 = bridge.create_profile({"name": "Camille", "city": "Bordeaux", "commute_mode": "walk"})
    assert c2["ok"] is True
    assert c2["data"]["profile_id"] == "camille"
    assert {p["id"] for p in c2["data"]["available_profiles"]} == {"matteo", "default", "camille"}

    # Renommer le profil Camille -> Camille Pro
    ren = bridge.rename_profile("camille", "Camille Pro")
    assert ren["ok"] is True
    assert ren["data"]["new_name"] == "Camille Pro"
    assert ren["data"]["config"]["profile_label"] == "Camille Pro"
    cam_meta = next(p for p in ren["data"]["available_profiles"] if p["id"] == "camille")
    assert cam_meta["label"] == "Camille Pro"

    # Supprimer le profil Camille -> bascule proprement sans toucher aux autres profils
    deleted = bridge.delete_profile("camille")
    assert deleted["ok"] is True
    assert not (root_dir / "profiles" / "camille").exists()
    assert (existing_dir / "config.json").is_file()
    remaining_ids = [p["id"] for p in deleted["data"]["available_profiles"]]
    assert "camille" not in remaining_ids
    assert "matteo" in remaining_ids


def test_profile_isolation_paths_and_local_resolver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMARTPLANNER_DATA_DIR", raising=False)
    monkeypatch.delenv("SMARTPLANNER_PROFILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    default_dir = get_app_data_dir()
    assert default_dir == tmp_path / APP_NAME

    alex_dir = get_app_data_dir(profile="alex")
    assert alex_dir == tmp_path / APP_NAME / "profiles" / "alex"
    assert alex_dir != default_dir

    proj = tmp_path / "repo"
    proj.mkdir()
    assert resolve_local_profile_id(project_root=proj, env_path=tmp_path / "missing.env", root_dir=default_dir) is None
    (proj / "profile.local.json").write_text('{"profile": "alex"}\n', encoding="utf-8")
    assert resolve_local_profile_id(project_root=proj, env_path=tmp_path / "missing.env", root_dir=default_dir) == "alex"


def test_neutral_defaults_have_no_hardcoded_personal_data() -> None:
    cfg = build_profile_config("alex", profile_label="Alex")
    assert cfg.profile_id == "alex"
    assert cfg.profile_label == "Alex"
    assert cfg.ui_theme == DEFAULT_UI_THEME
    assert cfg.transport.home_address == ""
    assert cfg.transport.home_city == ""
    assert cfg.transport.nearest_tram_stop == ""
    assert cfg.transport.campus_stop == ""
    assert cfg.transport.tram_line == ""
    assert cfg.transport.commute_mode == "transit"
    assert cfg.known_campuses == []
    assert cfg.routines == []
    assert cfg.dynamic_rules == []

    ui = get_profile_ui_metadata("alex", config=cfg)
    raw_ui = json.dumps(ui, ensure_ascii=False).lower()
    for forbidden in ("matteo", "mattéo", "chloé", "chloe", "louanne", "valenciennes", "maidières", "insa", "basic-fit", "clarinette", "otera"):
        assert forbidden not in raw_ui, f"Référence personnelle trouvée dans profile_ui : {forbidden}"


# ---------------------------------------------------------------------------
# 2. Lecture des trains SNCF sans doublon
# ---------------------------------------------------------------------------


def test_sncf_train_events_detection_and_deduplication() -> None:
    ev_sncf = CalendarEvent(
        id="gcal-train-sncf",
        title="TGV INOUI 5114 · Paris Gare de Lyon - Lyon Part-Dieu",
        start=_dt(2026, 12, 11, 17, 12),
        end=_dt(2026, 12, 11, 19, 36),
        source=EventSource.GOOGLE_PERSONAL,
        location="Gare de Lyon",
        description="Billet SNCF Connect — Voiture 14 Place 62",
    )
    ev_gmail_dup = CalendarEvent(
        id="gcal-train-gmail",
        title="Train vers Lyon Part-Dieu",
        start=_dt(2026, 12, 11, 17, 12),
        end=_dt(2026, 12, 11, 19, 36),
        source=EventSource.GOOGLE_PERSONAL,
    )

    assert is_train_event(ev_sncf) is True
    assert is_train_event(ev_gmail_dup) is True

    merged = merge_events([], [ev_sncf, ev_gmail_dup], tz=PARIS)
    assert len(merged) == 1
    assert merged[0].id == "gcal-train-sncf"


# ---------------------------------------------------------------------------
# 3. Synchronisation complète Google Calendar (événements, éditions, suppressions, cours .ics)
# ---------------------------------------------------------------------------


def _build_fake_gcal_api(initial_items: list[dict] | None = None):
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
        "items": [{"id": "primary", "summary": "user@example.com", "primary": True}]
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
        ics_uid="uid-course-math-1",
        title="Mathématiques",
        start=_dt(2026, 12, 8, 8, 30),
        end=_dt(2026, 12, 8, 10, 30),
        source=EventSource.ICS_TIMETABLE,
        course_type=CourseType.CM,
        location="Bâtiment A - Amphi 1",
    )

    res1 = gcal.sync_ics_courses([course], calendar_id="primary")
    assert res1["created"] == 1
    assert res1["deleted"] == 0
    assert len(store) == 1

    res2 = gcal.sync_ics_courses([course], calendar_id="primary")
    assert res2["created"] == 0
    assert res2["skipped"] == 1
    assert len(store) == 1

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

    res3 = gcal.sync_ics_courses(
        [],
        calendar_id="primary",
        window_start=_dt(2026, 12, 8, 0, 0),
        window_end=_dt(2026, 12, 9, 0, 0),
    )
    assert res3["deleted"] == 1
    assert len(store) == 0


def test_bridge_pushes_updates_and_deletes_events_on_google_and_hides_dismissed_courses(tmp_path: Path) -> None:
    data_dir = tmp_path / "profiles" / "alex"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="alex")

    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = True
    fake_google.list_calendars.return_value = [
        GoogleCalendarInfo(id="alex@example.com", summary="alex@example.com", primary=True),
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
UID:course-1
DTSTART:{d_str}T080000Z
DTEND:{d_str}T100000Z
SUMMARY:TD : AUTOMATIQUE
LOCATION:Salle 104
END:VEVENT
END:VCALENDAR
""".encode("utf-8")
    )

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="alex",
        config_manager=cfg_mgr,
        ics_service=ics_svc,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )

    init_resp = bridge.get_initial_state()
    assert init_resp["ok"] is True
    assert init_resp["data"]["profile_id"] == "alex"

    start_ev = datetime.now(PARIS).replace(hour=18, minute=0, second=0, microsecond=0) + timedelta(days=2)
    end_ev = start_ev + timedelta(hours=2)
    imp_resp = bridge.add_impromptu_event(
        "Réunion projet",
        start_ev.isoformat(),
        end_ev.isoformat(),
        is_party=False,
    )
    assert imp_resp["ok"] is True
    assert imp_resp["data"]["synced_google"] is True
    fake_google.create_event.assert_called()

    loc_id = cfg_mgr.load(force_reload=True).local_confirmed_events[-1].id
    new_start = start_ev + timedelta(hours=1)
    new_end = end_ev + timedelta(hours=1)
    edit_resp = bridge.edit_placed_event_time(loc_id, new_start.isoformat(), new_end.isoformat())
    assert edit_resp["ok"] is True
    fake_google.update_event.assert_called_once()

    del_resp = bridge.delete_placed_event(loc_id)
    assert del_resp["ok"] is True
    fake_google.delete_event.assert_called_with("primary", "gcal-imp-42")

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
    assert all(
        d_item["dismiss_key"] != dismiss_key
        for day in hide_resp["data"]["agenda"]["days"]
        for d_item in day["dismissed_items"]
    )
    assert any(item["dismiss_key"] == dismiss_key for item in hide_resp["data"]["agenda"]["dismissed_ics_list"])

    pref_resp = bridge.set_show_dismissed_courses(False)
    assert pref_resp["ok"] is True
    assert cfg_mgr.load(force_reload=True).show_dismissed_courses is False


def test_profile_hot_switch_isolates_tasks(tmp_path: Path) -> None:
    root_data = tmp_path / "appdata"
    create_profile_on_disk("Alice", root_dir=root_data, city="Lyon")
    create_profile_on_disk("Bob", root_dir=root_data, city="Nantes")

    bridge = SmartPlannerBridge(data_dir=root_data, prompt_profile_on_launch=True)
    init = bridge.get_initial_state(fast_boot=True)
    assert init["ok"] is True
    assert init["data"]["prompt_profile_on_launch"] is True
    assert {p["id"] for p in init["data"]["available_profiles"]} == {"alice", "bob"}

    bridge.switch_profile("alice")
    bridge.save_todo_tasks([{"id": "t-a1", "raw_text": "Tâche Alice"}])

    sw_bob = bridge.switch_profile("bob")
    assert sw_bob["ok"] is True
    assert sw_bob["data"]["profile_id"] == "bob"
    assert sw_bob["data"]["config"]["todo_tasks"] == []

    bridge.save_todo_tasks([{"id": "t-b1", "raw_text": "Tâche Bob"}])
    sw_alice = bridge.switch_profile("alice")
    assert sw_alice["ok"] is True
    assert [t["raw_text"] for t in sw_alice["data"]["config"]["todo_tasks"]] == ["Tâche Alice"]


def test_profile_slug_truncation_collision_and_path_traversal(tmp_path: Path) -> None:
    """Vérifie la troncature <= 48 chars, l'unicité en collision et l'isolation de chemin."""
    long_name = "Profil Très Long " + ("A" * 120)
    norm = normalize_profile_id(long_name)
    assert len(norm) <= MAX_PROFILE_ID_LENGTH == 48
    assert not norm.endswith(("-", "_"))
    assert normalize_profile_id(norm) == norm

    # Collision sur noms très longs : unicité garantie et longueur <= 48 conservée
    root_data = tmp_path / "appdata"
    slug1, dir1, _ = create_profile_on_disk(long_name, root_dir=root_data)
    slug2, dir2, _ = create_profile_on_disk(long_name, root_dir=root_data)
    slug3 = slugify_profile_name(long_name, existing_ids={slug1, slug2})
    assert len({slug1, slug2, slug3}) == 3
    for slug in (slug1, slug2, slug3):
        assert len(slug) <= MAX_PROFILE_ID_LENGTH
        assert normalize_profile_id(slug) == slug
    assert dir1 != dir2

    # Protection contre la traversée de chemin
    profiles_root = (root_data / "profiles").resolve()
    for raw in ("../evil", "..\\..\\Windows\\System32", "é ' / \\ .."):
        slug, pdir, _ = create_profile_on_disk(raw, root_dir=root_data)
        assert ".." not in slug and "/" not in slug and "\\" not in slug
        assert pdir.resolve().parent == profiles_root


def test_noisy_task_hours_respect_configurable_limits() -> None:
    cfg_default = AppConfig()
    cfg_extended = AppConfig()
    cfg_extended.constraints.noisy_task_end = "23:00"
    noisy_task = TaskInput(raw_text="Passer l'aspirateur dans l'appartement", duration_minutes=30)

    s_late = _dt(2026, 12, 9, 21, 0)
    e_late = _dt(2026, 12, 9, 21, 30)
    ok_ext, _ = _is_interval_allowed_for_task(
        s_late,
        e_late,
        noisy_task,
        {},
        [],
        noisy_earliest=parse_hhmm(cfg_extended.constraints.noisy_task_start),
        noisy_latest=parse_hhmm(cfg_extended.constraints.noisy_task_end),
    )
    ok_def, reason_def = _is_interval_allowed_for_task(
        s_late,
        e_late,
        noisy_task,
        {},
        [],
        noisy_earliest=parse_hhmm(cfg_default.constraints.noisy_task_start),
        noisy_latest=parse_hhmm(cfg_default.constraints.noisy_task_end),
    )
    assert ok_ext is True
    assert ok_def is False
    assert "bruyante" in (reason_def or "").lower()


# ---------------------------------------------------------------------------
# 4. Non-régression des correctifs & fallback credentials.json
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
            title="Coiffeur",
            provider_name="Salon Test",
            booking_url="https://www.planity.com/salon-test",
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
    data_dir = tmp_path / "offline_user"
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="alex")
    fake_google = MagicMock(spec=GoogleCalendarService)
    fake_google.is_authenticated.return_value = False

    bridge = SmartPlannerBridge(
        data_dir=data_dir,
        profile="alex",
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
    cfg_mgr = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env", profile="alex")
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
        profile="alex",
        config_manager=cfg_mgr,
        google_service=fake_google,
        gemini_service=MagicMock(spec=GeminiSchedulerService),
    )
    bridge._google_connected = False
    bridge._voice_inbox_calendar_id = "inbox-cal"

    val_resp = bridge.validate_mobile_capture("mob-1")
    assert val_resp["ok"] is True
    fake_google.create_event.assert_called_once()
    fake_google.delete_event.assert_any_call("inbox-cal", "gcal-mob-1")

    bridge._google_connected = False
    bridge._voice_inbox_calendar_id = "inbox-cal"
    dis_resp = bridge.dismiss_mobile_capture("mob-2")
    assert dis_resp["ok"] is True
    fake_google.delete_event.assert_any_call("inbox-cal", "gcal-mob-2")


def test_credentials_fallback_for_isolated_profile_and_clear_missing_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_root = tmp_path / "repo"
    fake_root.mkdir()
    monkeypatch.setattr("src.paths.get_bundle_dir", lambda: fake_root)

    shared_root = tmp_path / "SmartPlanner"
    user_dir = shared_root / "profiles" / "alex"
    user_dir.mkdir(parents=True)

    search_paths = get_credentials_search_paths(user_dir)
    assert search_paths[0] == user_dir / "credentials.json"
    assert search_paths[1] == shared_root / "credentials.json"
    assert fake_root / "credentials.json" in search_paths
    assert get_credentials_path(user_dir) is None

    gcal = GoogleCalendarService(data_dir=user_dir)
    with pytest.raises(MissingCredentialsError) as exc_info:
        gcal.authenticate(open_browser=False)
    err_msg = str(exc_info.value)
    assert str(user_dir / "credentials.json") in err_msg
    assert str(shared_root / "credentials.json") in err_msg

    shared_creds = shared_root / "credentials.json"
    shared_creds.write_text('{"installed": {}}', encoding="utf-8")
    assert get_credentials_path(user_dir) == shared_creds

    user_creds = user_dir / "credentials.json"
    user_creds.write_text('{"installed": {}}', encoding="utf-8")
    assert get_credentials_path(user_dir) == user_creds


def test_ui_css_commute_two_lines_and_soir_drawer_grid() -> None:
    css_text = Path("src/ui/web/styles.css").read_text(encoding="utf-8")
    assert ".event-pill.cat-commute .event-title" in css_text
    assert "line-clamp: 2;" in css_text
    assert ".planning-side-drawer .routine-days-checks" in css_text
    assert "grid-template-columns: repeat(7, minmax(0, 1fr));" in css_text
