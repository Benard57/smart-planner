"""Tests du menu global « + Ajouter » (8 entrées + touche N), de l'annulation réversible d'un cours et des règles récurrentes autonomes."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from src.config_manager import ConfigManager
from src.models import CalendarEvent, DynamicRecurringRule, EventSource
from src.services.google_calendar import GoogleCalendarService
from src.services.ics_service import ICSService
from src.ui.bridge import SmartPlannerBridge

PARIS = ZoneInfo("Europe/Paris")


def test_single_course_cancel_exposes_dismissed_item_and_restores_louanne_locally(tmp_path: Path) -> None:
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    louanne = DynamicRecurringRule(
        id="louanne-mon",
        title="Cours Complétude avec Louanne",
        enabled=True,
        days_of_week=[0],  # Lundi
        duration_minutes=60,
        anchor_mode="after_last_course",
        offset_minutes=30,
        fallback_start_time="17:30",
    )
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": "", "dynamic_rules": [louanne]})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )

    # Trouver le lundi de la semaine courante du bridge
    now_paris = datetime.now(PARIS)
    monday_date = (now_paris - timedelta(days=now_paris.weekday())).date()
    c_morning = CalendarEvent(
        id="ics-mon-1",
        title="CM Maths",
        start=datetime(monday_date.year, monday_date.month, monday_date.day, 8, 30, tzinfo=PARIS),
        end=datetime(monday_date.year, monday_date.month, monday_date.day, 10, 30, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
    )
    c_afternoon = CalendarEvent(
        id="ics-mon-2",
        title="TD Optique",
        start=datetime(monday_date.year, monday_date.month, monday_date.day, 14, 0, tzinfo=PARIS),
        end=datetime(monday_date.year, monday_date.month, monday_date.day, 16, 0, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
    )
    bridge._events = [c_morning, c_afternoon]

    # 1. En pur local (sans Google Calendar), Louanne est calculée à 16:30 (après TD Optique 16:00 + 30m)
    agenda_initial = bridge._build_agenda_payload(now=datetime(monday_date.year, monday_date.month, monday_date.day, 8, 0, tzinfo=PARIS))
    mon_day = agenda_initial["days"][0]
    louanne_item = next(it for it in mon_day["items"] if "louanne" in it["title"].lower())
    assert "16:30" in louanne_item["time_label"]
    optique_item = next(it for it in mon_day["items"] if "optique" in it["title"].lower())
    dismiss_key = optique_item["dismiss_key"]
    assert dismiss_key

    # 2. Annuler TD Optique -> apparaît dans dismissed_items ET Louanne remonte à 11:00 (10:30 + 30m)
    dis_resp = bridge.dismiss_ics_event(dismiss_key)
    assert dis_resp["ok"] is True
    mon_after_cancel = dis_resp["data"]["agenda"]["days"][0]
    assert all("optique" not in it["title"].lower() for it in mon_after_cancel["items"])
    assert any("optique" in d["title"].lower() and d["is_dismissed"] is True for d in mon_after_cancel["dismissed_items"])
    louanne_shifted = next(it for it in mon_after_cancel["items"] if "louanne" in it["title"].lower())
    assert "11:00" in louanne_shifted["time_label"]

    # 3. Rétablir uniquement ce cours (Undo / bouton Rétablir) -> TD Optique revient et Louanne repasse à 16:30
    rest_resp = bridge.restore_single_dismissed_ics_event(dismiss_key)
    assert rest_resp["ok"] is True
    mon_restored = rest_resp["data"]["agenda"]["days"][0]
    assert any("optique" in it["title"].lower() for it in mon_restored["items"])
    assert mon_restored["dismissed_items"] == []
    louanne_restored = next(it for it in mon_restored["items"] if "louanne" in it["title"].lower())
    assert "16:30" in louanne_restored["time_label"]


def test_global_quick_add_has_eight_entries_and_unified_cancel_vocabulary() -> None:
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))

    # Bouton + Ajouter visible en .btn-primary + 8 entrées dans #global-quick-menu
    assert "+ Ajouter" in html
    for action in ("task", "idea", "impromptu", "event", "dismiss-course", "appointment", "grocery", "recurring"):
        assert f'data-quick-action="{action}"' in html

    # Toggle Semaine « Afficher les cours annulés » (activé par défaut) + vocabulaire unifié « Annuler ce cours »
    assert 'id="toggle-show-dismissed-courses" checked' in html
    assert "Afficher les cours annulés" in html
    assert "Annuler ce cours" in js
    assert "restore_single_dismissed_ics_event" in js
    assert "cancelled-badge" in js
    assert "btn btn-secondary btn-sm btn-restore-course" in js


def test_cancelled_course_ghost_in_week_and_today_and_annotated_free_gap(tmp_path: Path) -> None:
    """Point 1 : un cours annulé reste en fantôme dans Semaine & Aujourd'hui, et son trou mentionne '(IoT annulé)'."""
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )

    now_paris = datetime.now(PARIS)
    # Choisir un jour futur dans la semaine courante (ou demain si dimanche)
    target_day = now_paris.date() if now_paris.hour < 12 else (now_paris.date() + timedelta(days=1))
    # Assurer qu'on reste dans la même semaine calendaire que `fixed_now`
    fixed_now = datetime(target_day.year, target_day.month, target_day.day, 8, 0, tzinfo=PARIS)
    iot_course = CalendarEvent(
        id="ics-iot-42",
        title="IoT",
        start=datetime(target_day.year, target_day.month, target_day.day, 14, 0, tzinfo=PARIS),
        end=datetime(target_day.year, target_day.month, target_day.day, 15, 30, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
        location="CLJ1-204",
    )
    bridge._events = [iot_course]
    bridge._raw_events = [iot_course]

    agenda_before = bridge._build_agenda_payload(now=fixed_now)
    day_before = next(d for d in agenda_before["days"] if d["date_iso"] == target_day.isoformat())
    iot_item = next(it for it in day_before["items"] if it["title"] == "IoT")
    dismiss_key = iot_item["dismiss_key"]

    bridge.dismiss_ics_event(dismiss_key)
    agenda_after = bridge._build_agenda_payload(now=fixed_now)

    # 1. Semaine : fantôme présent dans dismissed_items avec badge Annulé
    day_after = next(d for d in agenda_after["days"] if d["date_iso"] == target_day.isoformat())
    assert any(
        d["title"] == "IoT" and d["is_dismissed"] is True and d["badge"] == "Annulé"
        for d in day_after["dismissed_items"]
    )
    # 2. Aujourd'hui : fantôme présent chronologiquement dans upcoming_14d_events
    assert any(
        ev["title"] == "IoT" and ev["is_dismissed"] is True and ev["badge"] == "Annulé"
        for ev in agenda_after["upcoming_14d_events"]
    )
    # 3. Créneau LIBRE annoté avec '(IoT annulé)' et plage horaire
    annotated_gap = next(
        (fs for fs in day_after["free_slots"] if "IoT" in (fs.get("cancelled_courses") or [])),
        None,
    )
    assert annotated_gap is not None
    assert "(IoT annulé)" in annotated_gap["label"]
    assert "–" in annotated_gap["label"]
    assert "libres" in annotated_gap["label"]


def test_restore_course_recalculates_commutes_rules_and_asks_on_placed_task_conflict(tmp_path: Path) -> None:
    """Point 2 : Rétablir recalcule trajets T1/T2 + règles dynamiques + free_slots et demande quoi faire si une tâche occupe le créneau."""
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    louanne = DynamicRecurringRule(
        id="louanne-mon",
        title="Cours Complétude avec Louanne",
        enabled=True,
        days_of_week=[0],  # Lundi
        duration_minutes=60,
        anchor_mode="after_last_course",
        offset_minutes=30,
        fallback_start_time="17:30",
    )
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": "", "dynamic_rules": [louanne]})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )

    # Lundi 7 décembre 2026 : CM Maths 08:30–10:30 + TD IoT 14:00–16:00 (campus Mont Houy -> trajets T1/T2 actifs)
    mon = datetime(2026, 12, 7, 7, 0, tzinfo=PARIS)
    c_am = CalendarEvent(
        id="ics-mon-am",
        title="CM Maths",
        start=datetime(2026, 12, 7, 8, 30, tzinfo=PARIS),
        end=datetime(2026, 12, 7, 10, 30, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
        campus="Mont Houy",
        location="CLJ1-101",
    )
    c_pm = CalendarEvent(
        id="ics-mon-pm",
        title="TD IoT",
        start=datetime(2026, 12, 7, 14, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 7, 16, 0, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
        campus="Mont Houy",
        location="CLJ1-204",
    )
    bridge._events = [c_am, c_pm]
    bridge._raw_events = [c_am, c_pm]
    bridge.save_todo_tasks([{"raw_text": "Réviser IoT", "duration_minutes": 45}])

    def _monday(agenda_dict: dict) -> dict:
        return next(d for d in agenda_dict["days"] if d["date_iso"] == "2026-12-07")

    ag_init = bridge._build_agenda_payload(now=mon)
    mon_init = _monday(ag_init)
    retour_init = next(it for it in mon_init["items"] if "trajet retour" in it["title"].lower())
    assert retour_init["start_iso"].startswith("2026-12-07T16:")
    iot_key = next(it["dismiss_key"] for it in mon_init["items"] if it["title"] == "TD IoT")

    # 1. Annuler TD IoT -> trajet retour remonte après 10:30, Louanne passe à 11:00, créneau 14:00–16:00 libéré
    bridge.dismiss_ics_event(iot_key)
    ag_cancel = bridge._build_agenda_payload(now=mon)
    mon_cancel = _monday(ag_cancel)
    retour_cancel = next(it for it in mon_cancel["items"] if "trajet retour" in it["title"].lower())
    assert retour_cancel["start_iso"].startswith("2026-12-07T10:")
    louanne_cancel = next(it for it in mon_cancel["items"] if "louanne" in it["title"].lower())
    assert "11:00" in louanne_cancel["time_label"]

    # 2. Placer la tâche « Réviser IoT » dans le créneau libéré (14:00–14:45)
    assign_resp = bridge.assign_task_to_free_slot(
        {"raw_text": "Réviser IoT", "duration_minutes": 45},
        "2026-12-07T14:00:00+01:00",
        "2026-12-07T16:00:00+01:00",
    )
    assert assign_resp["ok"] is True

    # 3. Tenter de rétablir TD IoT SANS résolution -> demande confirmation, ne supprime rien en silence !
    ask_resp = bridge.restore_single_dismissed_ics_event(iot_key)
    assert ask_resp["ok"] is True
    assert ask_resp["data"]["needs_confirmation"] is True
    assert any(c["title"] == "Réviser IoT" for c in ask_resp["data"]["conflicts"])
    assert iot_key in cfg_mgr.load().dismissed_ics_events

    # 4. Choisir « Remettre dans la liste » -> tâche retirée du créneau et remise dans todo_tasks,
    #    TD IoT rétabli, trajet retour + Louanne recalculés à 16:00/16:30, trou 14:00–16:00 retiré !
    res_return = bridge.restore_single_dismissed_ics_event(iot_key, "return_to_list")
    assert res_return["ok"] is True
    assert res_return["data"]["needs_confirmation"] is False
    assert "Réviser IoT" in res_return["data"]["returned_tasks"]
    assert any(t["raw_text"] == "Réviser IoT" for t in res_return["data"]["todo_tasks"])

    ag_restored = bridge._build_agenda_payload(now=mon)
    mon_restored = _monday(ag_restored)
    assert any(it["title"] == "TD IoT" for it in mon_restored["items"])
    assert all(it["title"] != "Réviser IoT" for it in mon_restored["items"])
    retour_restored = next(it for it in mon_restored["items"] if "trajet retour" in it["title"].lower())
    assert retour_restored["start_iso"].startswith("2026-12-07T16:")
    louanne_restored = next(it for it in mon_restored["items"] if "louanne" in it["title"].lower())
    assert "16:30" in louanne_restored["time_label"]
    # Aucun trou libre ne doit chevaucher 14:00–16:00 après rétablissement
    for fs in mon_restored["free_slots"]:
        fs_s = datetime.fromisoformat(fs["start_iso"])
        fs_e = datetime.fromisoformat(fs["end_iso"])
        assert fs_e <= c_pm.start or fs_s >= c_pm.end

    # 5. Vérifier le second choix « Garder les deux »
    bridge.dismiss_ics_event(iot_key)
    bridge.assign_task_to_free_slot(
        {"raw_text": "Réviser IoT", "duration_minutes": 45},
        "2026-12-07T14:00:00+01:00",
        "2026-12-07T16:00:00+01:00",
    )
    res_keep = bridge.restore_single_dismissed_ics_event(iot_key, "keep_both")
    assert res_keep["ok"] is True
    assert res_keep["data"]["needs_confirmation"] is False
    mon_keep = _monday(bridge._build_agenda_payload(now=mon))
    assert any(it["title"] == "TD IoT" for it in mon_keep["items"])
    assert any(it["title"] == "Réviser IoT" for it in mon_keep["items"])

    # 6. Vérifier le toast 8s « Cours annulé · » + « Annuler » et la modale de choix dans le frontend JS
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    js_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))
    assert '"Cours annulé ·"' in js_text
    assert "8000" in js_text
    assert "La remettre dans la liste ou garder les deux ?" in js_text


def test_stable_ics_uid_date_key_survives_reimport_restart_and_series_cancel(tmp_path: Path) -> None:
    """Point 3 : clé stable (UID + date sans titre ni heure), survie au ré-import .ics et au redémarrage, et annulation de série."""
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
    cfg_mgr.save(cfg)

    ics_v1 = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//UPHF//Test//FR\n"
        "BEGIN:VEVENT\n"
        "UID:uphf-iot-mon\n"
        "SUMMARY:TD : IoT\n"
        "LOCATION:CLJ1-204\n"
        "DTSTART:20261207T130000Z\n"
        "DTEND:20261207T143000Z\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:uphf-iot-wed\n"
        "SUMMARY:TD : IoT\n"
        "LOCATION:CLJ1-204\n"
        "DTSTART:20261209T130000Z\n"
        "DTEND:20261209T143000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    ics_svc = ICSService(data_dir=tmp_path, timezone="Europe/Paris")
    ics_svc.cache_path.parent.mkdir(parents=True, exist_ok=True)
    ics_svc.cache_path.write_text(ics_v1, encoding="utf-8")

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    fixed_now = datetime(2026, 12, 7, 8, 0, tzinfo=PARIS)
    bridge1 = SmartPlannerBridge(config_manager=cfg_mgr, google_service=google_mock, ics_service=ics_svc)
    ag1 = bridge1._sync_events_internal(now=fixed_now, week_offset=0)

    mon_item = next(it for it in ag1["days"][0]["items"] if it["title"] == "IoT")
    assert mon_item["dismiss_key"] == "uid:uphf-iot-mon|2026-12-07"
    assert "IoT" not in mon_item["dismiss_key"]
    assert "14:00" not in mon_item["dismiss_key"]
    assert mon_item["series_key"] == "series:iot"

    # 1. Annuler uniquement la séance du lundi -> mercredi reste actif
    bridge1.dismiss_ics_event(mon_item["dismiss_key"])
    assert "uid:uphf-iot-mon|2026-12-07" in cfg_mgr.load().dismissed_ics_events

    # 2. Ré-importer un .ics modifié (titre légèrement différent + horaire décalé de 15 min) + redémarrage complet du bridge
    ics_v2 = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//UPHF//Test//FR\n"
        "BEGIN:VEVENT\n"
        "UID:uphf-iot-mon\n"
        "SUMMARY:TD : IoT (Amphi B)\n"
        "LOCATION:CLJ2-AMPHI\n"
        "DTSTART:20261207T131500Z\n"
        "DTEND:20261207T144500Z\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:uphf-iot-wed\n"
        "SUMMARY:TD : IoT\n"
        "LOCATION:CLJ1-204\n"
        "DTSTART:20261209T130000Z\n"
        "DTEND:20261209T143000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    ics_svc.cache_path.write_text(ics_v2, encoding="utf-8")

    # Redémarrage simulé : nouvelle instance ConfigManager + SmartPlannerBridge
    bridge2 = SmartPlannerBridge(
        config_manager=ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env"),
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path, timezone="Europe/Paris"),
    )
    ag2 = bridge2._sync_events_internal(now=fixed_now, week_offset=0)
    # Lundi toujours annulé (en fantôme), mercredi toujours actif !
    assert all("iot" not in it["title"].lower() for it in ag2["days"][0]["items"])
    assert any("iot" in d["title"].lower() for d in ag2["days"][0]["dismissed_items"])
    assert any("iot" in it["title"].lower() for it in ag2["days"][2]["items"])

    # 3. Annuler toutes les séances de ce cours (`series:iot`) -> lundi ET mercredi annulés, persisté
    bridge2.dismiss_ics_event("series:iot")
    bridge3 = SmartPlannerBridge(
        config_manager=ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env"),
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path, timezone="Europe/Paris"),
    )
    ag3 = bridge3._sync_events_internal(now=fixed_now, week_offset=0)
    assert all("iot" not in it["title"].lower() for it in ag3["days"][0]["items"])
    assert all("iot" not in it["title"].lower() for it in ag3["days"][2]["items"])

    # 4. Menu "⋯" dans le frontend JS propose bien les 2 options
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    js_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))
    assert "Annuler cette séance" in js_text
    assert "Annuler toutes les séances de ce cours" in js_text


def test_unified_cancel_vocabulary_and_settings_dismissed_courses_list(tmp_path: Path) -> None:
    """Point 4 : vocabulaire unique 'Annuler ce cours' et liste détaillée 'Cours annulés (N)' + 'Tout rétablir' dans Réglages."""
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))

    assert "Cours annulés (0)" in html
    assert 'id="settings-dismissed-courses-panel"' in html
    assert 'id="settings-dismissed-courses-list"' in html
    assert 'id="btn-restore-all-dismissed-ics"' in html
    assert "Tout rétablir" in html
    assert "masqués" not in html.lower()
    assert "Cours annulés (${dismissedCount})" in js

    # Vérifier le payload backend `dismissed_ics_list` (titre, date/heure, clé de rétablissement)
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
    cfg_mgr.save(cfg)

    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )
    fixed_now = datetime(2026, 12, 7, 8, 0, tzinfo=PARIS)
    iot = CalendarEvent(
        id="ics-iot-1",
        ics_uid="uid-iot-1",
        title="IoT",
        start=datetime(2026, 12, 7, 14, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 7, 15, 30, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
    )
    bridge._events = [iot]
    bridge._raw_events = [iot]

    bridge.dismiss_ics_event("uid:uid-iot-1|2026-12-07")
    ag = bridge._build_agenda_payload(now=fixed_now)
    assert ag["dismissed_ics_count"] == 1
    assert len(ag["dismissed_ics_list"]) == 1
    entry = ag["dismissed_ics_list"][0]
    assert entry["title"] == "IoT"
    assert "14:00–15:30" in entry["date_label"]
    assert entry["dismiss_key"] == "uid:uid-iot-1|2026-12-07"


def test_week_dismissed_courses_separated_and_masquer_contained(tmp_path: Path) -> None:
    """Profil Chloé (default) : les cours annulés ne chevauchent pas la timeline active (tâches/trajets)
    et le bouton 'Masquer' reste aligné et contenu dans la carte sans déborder."""
    web_dir = Path(__file__).resolve().parents[1] / "src" / "ui" / "web"
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted(web_dir.rglob("*.js")))
    css = (web_dir / "styles.css").read_text(encoding="utf-8")

    # 1. Rendu Semaine : les cours annulés sont rendus dans la section dédiée `.day-dismissed-section`
    #    (en dehors de `timelineEntries`), et les actions Rétablir / Masquer sont sous `.event-title`.
    assert "day-dismissed-section" in js
    assert 'data-action="hide-dismissed-course"' in js
    fn_start = js.index("function renderDismissedCoursePillHtml(item)")
    fn_end = js.index("function renderWorkIntensityPills()", fn_start)
    fn_body = js[fn_start:fn_end]
    assert fn_body.index("event-title") < fn_body.index("dismissed-course-actions")
    assert fn_body.index("dismissed-course-actions") < fn_body.index("Masquer")

    # 2. CSS : `.day-col` et `.event-pill.is-dismissed-course` empêchent tout débordement horizontal
    assert ".day-dismissed-section" in css
    assert ".event-pill.is-dismissed-course .dismissed-course-actions" in css
    assert "flex-wrap: wrap;" in css

    # 3. Payload backend profil Chloé (default) : un cours annulé à 14h–15h30 ne chevauche pas
    #    une tâche active placée de 13h45 à 15h45 dans `day['items']`.
    cfg_mgr = ConfigManager(data_dir=tmp_path, env_path=tmp_path / "missing.env")
    cfg = cfg_mgr.load().model_copy(update={"gemini_api_key": ""})
    cfg_mgr.save(cfg)
    google_mock = MagicMock(spec=GoogleCalendarService)
    google_mock.is_authenticated.return_value = False
    google_mock.list_calendars.return_value = []
    google_mock.fetch_events.return_value = []

    bridge = SmartPlannerBridge(
        config_manager=cfg_mgr,
        google_service=google_mock,
        ics_service=ICSService(data_dir=tmp_path),
    )
    fixed_now = datetime(2026, 12, 7, 8, 0, tzinfo=PARIS)
    course_cancelled = CalendarEvent(
        id="ics-org-1",
        ics_uid="uid-org-1",
        title="Organi Des Entreprises",
        start=datetime(2026, 12, 7, 14, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 7, 15, 30, tzinfo=PARIS),
        source=EventSource.ICS_TIMETABLE,
    )
    active_task_ev = CalendarEvent(
        id="ev-algo-1",
        title="réviser algo avec eliott",
        start=datetime(2026, 12, 7, 13, 45, tzinfo=PARIS),
        end=datetime(2026, 12, 7, 15, 45, tzinfo=PARIS),
        source=EventSource.GOOGLE_PERSONAL,
    )
    bridge._events = [course_cancelled, active_task_ev]
    bridge._raw_events = [course_cancelled, active_task_ev]

    bridge.dismiss_ics_event("uid:uid-org-1|2026-12-07")
    ag = bridge._build_agenda_payload(now=fixed_now)
    mon = ag["days"][0]
    assert any("eliott" in it["title"].lower() for it in mon["items"])
    assert all("organi" not in it["title"].lower() for it in mon["items"])
    assert any("organi" in d["title"].lower() for d in mon["dismissed_items"])
