"""Tests unitaires de la Phase 1 : paths, models et config_manager."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from src.config_manager import ConfigManager
from src.models import (
    AppConfig,
    CalendarEvent,
    ConstraintsConfig,
    CourseType,
    DynamicAnchorMode,
    DynamicRecurringRule,
    EventSource,
    FreeSlot,
    PartyBufferConfig,
    ProposedEvent,
    ScheduleProposal,
    TimetableMode,
    TransportConfig,
    ValidatedProposedEvent,
    normalize_hhmm,
    parse_hhmm,
)
from src.paths import (
    APP_NAME,
    get_app_data_dir,
    get_credentials_path,
    get_default_gemini_api_key,
    get_resource_path,
    is_frozen,
    parse_env_file,
    setup_logging,
)


# ---------------------------------------------------------------------------
# Tests src/paths.py
# ---------------------------------------------------------------------------


def test_app_data_dir_uses_localappdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMARTPLANNER_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    result = get_app_data_dir()
    assert result == tmp_path / APP_NAME
    assert result.is_dir()


def test_resource_path_uses_meipass_when_frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bundle = tmp_path / "meipass_bundle"
    fake_bundle.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)

    assert is_frozen() is True
    assert get_resource_path("assets", "icons", "app.ico") == fake_bundle / "assets" / "icons" / "app.ico"


def test_credentials_path_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bundle = tmp_path / "bundle"
    fake_bundle.mkdir()
    data_dir = tmp_path / "appdata"
    data_dir.mkdir()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)

    # Aucun fichier présent
    assert get_credentials_path(data_dir) is None

    # Fichier embarqué dans sys._MEIPASS
    bundled_creds = fake_bundle / "credentials.json"
    bundled_creds.write_text('{"installed": {}}', encoding="utf-8")
    assert get_credentials_path(data_dir) == bundled_creds

    # Surcharge utilisateur dans %LOCALAPPDATA%\SmartPlanner prioritaire
    user_creds = data_dir / "credentials.json"
    user_creds.write_text('{"installed": {"custom": true}}', encoding="utf-8")
    assert get_credentials_path(data_dir) == user_creds


def test_parse_env_file_and_gemini_key_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\ufeff# Commentaire\n"
        "export DEFAULT_GEMINI_API_KEY='bundled-default-key'\n"
        'GEMINI_API_KEY="bundled-fallback-key" # inline comment\n',
        encoding="utf-8",
    )

    parsed = parse_env_file(env_file)
    assert parsed["DEFAULT_GEMINI_API_KEY"] == "bundled-default-key"
    assert parsed["GEMINI_API_KEY"] == "bundled-fallback-key"

    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert get_default_gemini_api_key(env_path=env_file) == "bundled-default-key"

    # La variable d'environnement DEFAULT_GEMINI_API_KEY prime sur le fichier .env
    monkeypatch.setenv("DEFAULT_GEMINI_API_KEY", "env-override-key")
    assert get_default_gemini_api_key(env_path=env_file) == "env-override-key"


def test_setup_logging_creates_file_and_is_idempotent(tmp_path: Path) -> None:
    logger = logging.getLogger("smartplanner")
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    try:
        log1 = setup_logging(data_dir=tmp_path)
        count_after_first = len(log1.handlers)
        log2 = setup_logging(data_dir=tmp_path)
        assert log1 is log2
        assert len(log2.handlers) == count_after_first

        log1.info("Test log Phase 1")
        assert (tmp_path / "logs" / "smartplanner.log").is_file()
    finally:
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)


# ---------------------------------------------------------------------------
# Tests src/models.py
# ---------------------------------------------------------------------------


def test_hhmm_normalization_and_validation() -> None:
    assert normalize_hhmm("9:05") == "09:05"
    assert normalize_hhmm("11h00") == "11:00"
    assert parse_hhmm("00:30").hour == 0
    assert parse_hhmm("00:30").minute == 30

    with pytest.raises(ValueError):
        normalize_hhmm("25:00")
    with pytest.raises(ValueError):
        normalize_hhmm("not-a-time")


def test_calendar_event_timezone_and_course_flags() -> None:
    paris = ZoneInfo("Europe/Paris")
    start = datetime(2026, 12, 4, 8, 30, tzinfo=paris)
    end = datetime(2026, 12, 4, 10, 30, tzinfo=paris)

    ics_course = CalendarEvent(
        title="Chimie Organique",
        start=start,
        end=end,
        source=EventSource.ICS_TIMETABLE,
        location="Carpeaux - Salle 204",
        campus="Carpeaux",
        course_type=CourseType.TD,
    )
    assert ics_course.duration_minutes == 120
    assert ics_course.is_course is True
    assert ics_course.is_personal_google is False

    google_edt_course = CalendarEvent(
        title="Biologie Cellulaire",
        start=start,
        end=end,
        source=EventSource.GOOGLE_TIMETABLE,
        calendar_id="uphf-edt@group.calendar.google.com",
    )
    assert google_edt_course.is_course is True
    assert google_edt_course.is_personal_google is False

    personal = CalendarEvent(
        title="Soirée Tonus",
        start=datetime(2026, 12, 4, 22, 0, tzinfo=paris),
        end=datetime(2026, 12, 5, 2, 30, tzinfo=paris),
        source=EventSource.GOOGLE_PERSONAL,
    )
    assert personal.is_course is False
    assert personal.is_personal_google is True

    # Datetime naïf refusé
    with pytest.raises(ValidationError):
        CalendarEvent(
            title="Naïf",
            start=datetime(2026, 12, 4, 8, 0),
            end=datetime(2026, 12, 4, 9, 0),
            source=EventSource.GOOGLE_PERSONAL,
        )

    # Fin <= début refusée
    with pytest.raises(ValidationError):
        CalendarEvent(
            title="Inversé",
            start=end,
            end=start,
            source=EventSource.GOOGLE_PERSONAL,
        )


def test_app_config_defaults_and_validations() -> None:
    cfg = AppConfig()
    assert cfg.timezone == "Europe/Paris"
    assert cfg.get_zoneinfo() == ZoneInfo("Europe/Paris")
    assert cfg.timetable_mode == TimetableMode.AUTO
    assert cfg.constraints.party_buffer.end_window_start == "00:30"
    assert cfg.constraints.party_buffer.end_window_end == "06:00"
    assert cfg.constraints.party_buffer.next_day_start_time == "11:00"
    assert "tonus" in cfg.constraints.party_buffer.keywords
    assert "Mont Houy" in cfg.known_campuses
    assert "Carpeaux" in cfg.known_campuses

    with pytest.raises(ValidationError):
        AppConfig(timezone="Mars/Olympus_Mons")

    with pytest.raises(ValidationError):
        ConstraintsConfig(lunch_start="14:00", lunch_end="12:00")


def test_schedule_proposal_and_validated_event_conversion() -> None:
    paris = ZoneInfo("Europe/Paris")
    proposal = ScheduleProposal(
        proposed_events=[
            ProposedEvent(
                title="Ficher la chimie",
                start_iso="2026-12-04T14:00:00+01:00",
                end_iso="2026-12-04T16:00:00+01:00",
                slot_id="S2",
                original_task="Ficher la chimie 2h avant jeudi",
                rationale="Placé en début d'après-midi dans un créneau calme.",
            )
        ],
        assistant_summary="J'ai planifié tes révisions de chimie mercredi après-midi.",
    )
    assert len(proposal.proposed_events) == 1

    validated = ValidatedProposedEvent(
        title=proposal.proposed_events[0].title,
        start=datetime(2026, 12, 4, 14, 0, tzinfo=paris),
        end=datetime(2026, 12, 4, 16, 0, tzinfo=paris),
        slot_id="S2",
        original_task=proposal.proposed_events[0].original_task,
        rationale=proposal.proposed_events[0].rationale,
    )
    cal_event = validated.to_calendar_event()
    assert cal_event.source == EventSource.AI_PROPOSAL
    assert cal_event.duration_minutes == 120
    assert cal_event.is_smartplanner_created is True


def test_free_slot_duration() -> None:
    paris = ZoneInfo("Europe/Paris")
    slot = FreeSlot(
        slot_id="S1",
        start=datetime(2026, 12, 4, 14, 0, tzinfo=paris),
        end=datetime(2026, 12, 4, 16, 45, tzinfo=paris),
        day_label="Vendredi 4 décembre",
    )
    assert slot.duration_minutes == 165


# ---------------------------------------------------------------------------
# Tests src/config_manager.py
# ---------------------------------------------------------------------------


def test_config_manager_first_launch_hydrates_embedded_gemini_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_GEMINI_API_KEY=AIza-embedded-build-key\n", encoding="utf-8")
    data_dir = tmp_path / "appdata"

    manager = ConfigManager(data_dir=data_dir, env_path=env_file)
    cfg = manager.load()

    assert manager.config_path.is_file()
    assert cfg.gemini_api_key == "AIza-embedded-build-key"
    assert cfg.gemini_api_key_overridden is False
    assert manager.get_effective_gemini_api_key() == "AIza-embedded-build-key"

    # L'utilisatrice peut modifier sa clé dans les Réglages
    updated = manager.set_gemini_api_key("AIza-user-custom-key")
    assert updated.gemini_api_key == "AIza-user-custom-key"
    assert updated.gemini_api_key_overridden is True

    # Rechargement depuis le disque conserve le choix de l'utilisatrice
    reloaded = manager.load(force_reload=True)
    assert reloaded.gemini_api_key == "AIza-user-custom-key"

    # L'utilisatrice peut volontairement vider sa clé sans qu'elle soit réinjectée silencieusement
    cleared = manager.set_gemini_api_key("")
    assert cleared.gemini_api_key == ""
    assert cleared.gemini_api_key_overridden is True
    assert manager.load(force_reload=True).gemini_api_key == ""
    assert manager.get_effective_gemini_api_key() == ""

    # Restauration explicite de la clé par défaut embarquée
    restored = manager.restore_default_gemini_api_key()
    assert restored.gemini_api_key == "AIza-embedded-build-key"
    assert restored.gemini_api_key_overridden is False

    # Si le fichier .env change de DEFAULT_GEMINI_API_KEY alors que l'utilisatrice n'a pas surchargé la clé,
    # ConfigManager resynchronise automatiquement config.json au chargement.
    env_file.write_text("DEFAULT_GEMINI_API_KEY=AIza-rotated-free-tier-key\n", encoding="utf-8")
    rotated = manager.load(force_reload=True)
    assert rotated.gemini_api_key == "AIza-rotated-free-tier-key"
    assert rotated.gemini_api_key_overridden is False
    assert manager.get_effective_gemini_api_key(rotated) == "AIza-rotated-free-tier-key"


def test_config_manager_persists_constraints_and_timetable_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    manager = ConfigManager(data_dir=tmp_path / "appdata", env_path=tmp_path / "missing.env")
    cfg = manager.load()
    cfg.ics_url = "https://vtmob.uphf.fr/esup-vtclient-up4/ical/exemple.ics"
    cfg.google_timetable_calendar_ids = ["edt-uphf@group.calendar.google.com"]
    cfg.constraints.commute_minutes = 25
    cfg.constraints.party_buffer = PartyBufferConfig(
        enabled=True,
        end_window_start="00:30",
        end_window_end="06:00",
        next_day_start_time="11:30",
        keywords=["soirée", "gala", "tonus"],
    )
    manager.save(cfg)

    reloaded = manager.load(force_reload=True)
    assert reloaded.ics_url == "https://vtmob.uphf.fr/esup-vtclient-up4/ical/exemple.ics"
    assert reloaded.google_timetable_calendar_ids == ["edt-uphf@group.calendar.google.com"]
    assert reloaded.constraints.commute_minutes == 25
    assert reloaded.constraints.party_buffer.next_day_start_time == "11:30"
    assert reloaded.constraints.party_buffer.keywords == ["soirée", "gala", "tonus"]


def test_config_manager_recovers_from_corrupt_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    data_dir = tmp_path / "appdata"
    data_dir.mkdir(parents=True)
    corrupt_path = data_dir / "config.json"
    corrupt_path.write_text("{json cassé !!", encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_GEMINI_API_KEY=AIza-recovery-key\n", encoding="utf-8")

    manager = ConfigManager(data_dir=data_dir, env_path=env_file)
    recovered = manager.load()

    assert recovered.timezone == "Europe/Paris"
    assert recovered.gemini_api_key == "AIza-recovery-key"
    backups = list(data_dir.glob("config.json.corrupt.*.bak"))
    assert len(backups) == 1
    assert json.loads(corrupt_path.read_text(encoding="utf-8"))["gemini_api_key"] == "AIza-recovery-key"


def test_app_config_grace_transport_and_dynamic_rules_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    cfg = AppConfig()
    assert cfg.course_start_grace_minutes == 5
    assert cfg.transport.home_address == "14 rue Jean Bernier, Valenciennes"
    assert cfg.transport.tram_line == "T1"
    assert cfg.transport.nearest_tram_stop == "Nungesser"
    assert cfg.transport.campus_stop == "Campus Mont Houy"
    assert cfg.transport.walk_to_tram_minutes == 9
    assert cfg.transport.campus_walk_minutes == 4
    assert cfg.transport.tram_ride_minutes == 9
    assert cfg.dynamic_rules == []

    with pytest.raises(ValidationError):
        DynamicRecurringRule(title="   ", days_of_week=[0])
    with pytest.raises(ValidationError):
        DynamicRecurringRule(title="Cours particulier", days_of_week=[9])
    with pytest.raises(ValidationError):
        DynamicRecurringRule(title="Cours particulier", days_of_week=[0], fallback_start_time="25:99")

    manager = ConfigManager(data_dir=tmp_path / "appdata", env_path=tmp_path / "missing.env")
    loaded = manager.load()
    loaded.course_start_grace_minutes = 7
    loaded.transport = TransportConfig(walk_to_tram_minutes=8, campus_walk_minutes=5)
    loaded.dynamic_rules = [
        DynamicRecurringRule(
            id="rule-1",
            title="Cours particulier",
            days_of_week=[4, 0, 2, 0],
            duration_minutes=60,
            anchor_mode=DynamicAnchorMode.AFTER_LAST_COURSE,
            offset_minutes=30,
            fallback_start_time="17h30",
        )
    ]
    manager.save(loaded)

    reloaded = manager.load(force_reload=True)
    assert reloaded.course_start_grace_minutes == 7
    assert reloaded.transport.walk_to_tram_minutes == 8
    assert reloaded.transport.campus_walk_minutes == 5
    assert len(reloaded.dynamic_rules) == 1
    assert reloaded.dynamic_rules[0].days_of_week == [0, 2, 4]
    assert reloaded.dynamic_rules[0].fallback_start_time == "17:30"


def test_app_config_theme_presets_category_colors_and_groceries_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    from src.models import GroceryItemInput, THEME_PRESETS

    cfg = AppConfig()
    assert cfg.ui_theme == "night-bordeaux"
    assert cfg.theme_preset == "night-bordeaux"
    assert set(THEME_PRESETS.keys()) == {
        "night-bordeaux",
        "jungle-brass",
        "botanical-cream",
        "matcha-bone",
    }
    assert set(cfg.category_colors.keys()) == {
        "cours",
        "cours_particulier",
        "perso",
        "trajet",
        "courses",
        "ia_proposal",
        "routine",
        "soiree",
    }
    # Migration douce des anciens noms de thèmes
    assert AppConfig(theme_preset="midnight_indigo").ui_theme == "night-bordeaux"
    assert AppConfig(theme_preset="rose_quartz").ui_theme == "botanical-cream"
    assert AppConfig(theme_preset="matcha_sage").ui_theme == "matcha-bone"
    assert AppConfig(theme_preset="sunset_coral").ui_theme == "jungle-brass"
    store_names = {s.name for s in cfg.favorite_stores}
    assert {"Otera", "Picard", "E.Leclerc Express", "Auchan", "Carrefour City", "Lidl"}.issubset(store_names)

    stores_by_name = {s.name: s for s in cfg.favorite_stores}
    assert "Chemin Vert" in stores_by_name["Picard"].area
    assert "Aulnoy-lez-Valenciennes" in stores_by_name["Picard"].area
    assert "12-16 Rue Michel Moriamez" in stores_by_name["E.Leclerc Express"].area
    assert "Aulnoy-lez-Valenciennes" in stores_by_name["E.Leclerc Express"].area

    with pytest.raises(ValidationError):
        AppConfig(category_colors={"cours": "not-a-hex"})

    manager = ConfigManager(data_dir=tmp_path / "appdata", env_path=tmp_path / "missing.env")
    loaded = manager.load()
    loaded.ui_theme = "matcha-bone"
    loaded.theme_preset = "matcha-bone"
    loaded.category_colors["courses"] = "#889063"
    loaded.grocery_items = [
        GroceryItemInput(name="Poulet", store="Otera", quantity="500g"),
        GroceryItemInput(name="Beurre", store="Auchan"),
    ]
    manager.save(loaded)

    reloaded = manager.load(force_reload=True)
    assert reloaded.ui_theme == "matcha-bone"
    assert reloaded.theme_preset == "matcha-bone"
    assert reloaded.category_colors["courses"] == "#889063"
    assert len(reloaded.grocery_items) == 2
    assert reloaded.grocery_items[0].store == "Otera"


def test_config_manager_migrates_legacy_downtown_picard_and_adds_leclerc_express(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    data_dir = tmp_path / "legacy_appdata"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "config.json").write_text(
        json.dumps(
            {
                "favorite_stores": [
                    {
                        "name": "Otera",
                        "area": "Aulnoy-lez-Valenciennes (Zone Mont Houy)",
                        "lat": 50.324,
                        "lon": 3.516,
                        "avg_shop_minutes": 15,
                    },
                    {
                        "name": "Picard",
                        "area": "Valenciennes Centre (Av. Clemenceau)",
                        "lat": 50.354,
                        "lon": 3.524,
                        "avg_shop_minutes": 10,
                    },
                    {
                        "name": "Auchan",
                        "area": "Petite-Forêt (C.C. Aushopping)",
                        "lat": 50.371,
                        "lon": 3.479,
                        "avg_shop_minutes": 20,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = ConfigManager(data_dir=data_dir, env_path=tmp_path / "missing.env")
    migrated = manager.load()
    by_name = {s.name: s for s in migrated.favorite_stores}
    assert "Chemin Vert" in by_name["Picard"].area
    assert by_name["Picard"].lat == pytest.approx(50.332)
    assert "E.Leclerc Express" in by_name
    assert "12-16 Rue Michel Moriamez" in by_name["E.Leclerc Express"].area
