"""Tests unitaires de la Phase 2 : ics_service (UPHF), google_calendar et gemini_service."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import requests

from src.models import (
    CalendarEvent,
    CourseType,
    EventSource,
    FreeSlot,
    ScheduleProposal,
    TaskInput,
    ValidatedProposedEvent,
)
from src.services.gemini_service import (
    DEFAULT_GEMINI_MODEL,
    GeminiResponseError,
    GeminiSchedulerService,
    MissingApiKeyError,
    resolve_gemini_model,
)
from src.services.google_calendar import (
    AuthenticationRequiredError,
    GoogleCalendarService,
    MissingCredentialsError,
)
from src.services.ics_service import (
    ICSService,
    ICSServiceError,
    extract_uphf_campus,
    parse_uphf_event_metadata,
)

PARIS = ZoneInfo("Europe/Paris")

# Extrait réaliste d'un export ESUP-VTClient UPHF (horaires UTC 'Z', doublon nul, RES vacances, RES cours, CM/TD/TP/AUTO, récurrence)
UPHF_SAMPLE_ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//ESUP-VTClient//UPHF//FR
CALSCALE:GREGORIAN
METHOD:PUBLISH
BEGIN:VEVENT
UID:uphf-null-dup-1
DTSTART:20261204T073000Z
DTEND:20261204T073000Z
SUMMARY:CM : SYNTHESE LOGIQUE
LOCATION:CLAUDIN LE JEUNE 2 - AMPHI 150
DESCRIPTION:Doublon nul UPHF a ignorer
END:VEVENT
BEGIN:VEVENT
UID:uphf-cm-1
DTSTART:20261204T073000Z
DTEND:20261204T093000Z
SUMMARY:CM : SYNTHESE LOGIQUE
LOCATION:CLAUDIN LE JEUNE 2 - AMPHI 150
DESCRIPTION:Enseignant : M. MARTIN
END:VEVENT
BEGIN:VEVENT
UID:uphf-td-1
DTSTART:20261204T100000Z
DTEND:20261204T113000Z
SUMMARY:TD : CHIMIE ORGANIQUE
LOCATION:ABEL DE PUJOL 1 - S104
DESCRIPTION:Groupe TD2
END:VEVENT
BEGIN:VEVENT
UID:uphf-tp-1
DTSTART:20261205T130000Z
DTEND:20261205T150000Z
SUMMARY:TP : ELECTRONIQUE
LOCATION:MABUSE - SALLE TP2
DESCRIPTION:Groupe TP1
END:VEVENT
BEGIN:VEVENT
UID:uphf-auto-1
DTSTART:20261205T151500Z
DTEND:20261205T164500Z
SUMMARY:AUTO : PROJET TUTORE
LOCATION:LOUISE D EPINAY - B04
DESCRIPTION:Travail en autonomie encadre
END:VEVENT
BEGIN:VEVENT
UID:uphf-res-holiday-1
DTSTART:20261206T070000Z
DTEND:20261206T180000Z
SUMMARY:RES
LOCATION:
DESCRIPTION:Pause p\xc3\xa9dagogique\\nCommentaire : Vacances de fin de semestre
END:VEVENT
BEGIN:VEVENT
UID:uphf-res-indispo-1
DTSTART:20261207T070000Z
DTEND:20261207T180000Z
SUMMARY:RES
DESCRIPTION:Indisponible
END:VEVENT
BEGIN:VEVENT
UID:uphf-res-tp-room-1
DTSTART:20261208T080000Z
DTEND:20261208T100000Z
SUMMARY:RES
LOCATION:CLJ1-TP6
DESCRIPTION:+ TP Chimie Analytique\\nCommentaire : TP Dosage acide-base\\nEnseignant : Mme DURAND
END:VEVENT
BEGIN:VEVENT
UID:uphf-res-td-room-2
DTSTART:20261208T123000Z
DTEND:20261208T140000Z
SUMMARY:RES
LOCATION:AB1-206 S
DESCRIPTION:+ TD Alg\xc3\xa8bre\\nCommentaire : Soutien Alg\xc3\xa8bre Lin\xc3\xa9aire
END:VEVENT
BEGIN:VEVENT
UID:uphf-recurring-1
DTSTART:20261204T150000Z
DTEND:20261204T160000Z
RRULE:FREQ=DAILY;COUNT=2
SUMMARY:TD : ANGLAIS TECHNIQUE
LOCATION:CARPEAUX - SALLE 210
END:VEVENT
END:VCALENDAR
"""


# ---------------------------------------------------------------------------
# Tests src/services/ics_service.py (UPHF ESUP-VTClient)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_location", "expected_campus"),
    [
        ("CLAUDIN LE JEUNE 1 - S12", "Claudin Le Jeune 1"),
        ("CLJ1-TP6", "Claudin Le Jeune 1"),
        ("CLAUDIN LE JEUNE 2 - AMPHI", "Claudin Le Jeune 2"),
        ("CLJ3-101", "Claudin Le Jeune 3"),
        ("ABEL DE PUJOL 1 - S104", "Abel de Pujol 1"),
        ("AB1-206 S", "Abel de Pujol 1"),
        ("AB2-108", "Abel de Pujol 2"),
        ("ABEL DE PUJOL 3 - LABO", "Abel de Pujol 3"),
        ("MABUSE - TP2", "Mabuse"),
        ("LOUISE D EPINAY - B04", "Louise d'Épinay"),
        ("Louise d'Épinay - S01", "Louise d'Épinay"),
        ("CARPEAUX - AMPHI 200", "Carpeaux"),
        ("MONT HOUY - INSA", "Campus Mont Houy"),
        ("VALENCIENNES - SALLE 5", "Campus Mont Houy"),
    ],
)
def test_uphf_campus_mapping(raw_location: str, expected_campus: str) -> None:
    assert extract_uphf_campus(raw_location) == expected_campus


def test_parse_uphf_ics_full_rules(tmp_path: Path) -> None:
    service = ICSService(data_dir=tmp_path)
    window_start = datetime(2026, 12, 4, 0, 0, tzinfo=PARIS)
    window_end = datetime(2026, 12, 11, 0, 0, tzinfo=PARIS)

    events = service.parse_ics_bytes(UPHF_SAMPLE_ICS, window_start, window_end)

    # 10 VEVENTs dans le fichier : 1 doublon nul ignoré, 1 RRULE COUNT=2 (+1) => 10 événements valides
    assert len(events) == 10

    # 1. Vérifier que le doublon nul 073000Z -> 073000Z a été ignoré
    cm_events = [e for e in events if e.title == "SYNTHESE LOGIQUE"]
    assert len(cm_events) == 1
    cm = cm_events[0]
    assert cm.course_type == CourseType.CM
    assert cm.campus == "Claudin Le Jeune 2"
    assert cm.is_course is True
    assert cm.is_holiday is False
    # 07:30Z en décembre = 08:30 Europe/Paris (+01:00)
    assert cm.start == datetime(2026, 12, 4, 8, 30, tzinfo=PARIS)
    assert cm.end == datetime(2026, 12, 4, 10, 30, tzinfo=PARIS)

    # 2. TD / TP / AUTO
    td = next(e for e in events if e.title == "CHIMIE ORGANIQUE")
    assert td.course_type == CourseType.TD
    assert td.campus == "Abel de Pujol 1"

    tp = next(e for e in events if e.title == "ELECTRONIQUE")
    assert tp.course_type == CourseType.TP
    assert tp.campus == "Mabuse"

    auto = next(e for e in events if e.title == "PROJET TUTORE")
    assert auto.course_type == CourseType.AUTO
    assert auto.campus == "Louise d'Épinay"

    # 3. RES Pause pédagogique & Indisponible sans salle -> vacances, PAS un cours !
    vacances = next(e for e in events if e.title == "Vacances de fin de semestre")
    assert vacances.is_holiday is True
    assert vacances.is_course is False
    assert vacances.campus is None

    indispo = next(e for e in events if e.title == "Indisponible")
    assert indispo.is_holiday is True
    assert indispo.is_course is False

    # 4. RES avec salle CLJ1-TP6 et AB1-206 S -> vrais cours en présentiel avec titre extrait de Commentaire :
    res_tp = next(e for e in events if e.location == "CLJ1-TP6")
    assert res_tp.is_course is True
    assert res_tp.is_holiday is False
    assert res_tp.title == "Dosage acide-base"
    assert res_tp.course_type == CourseType.TP
    assert res_tp.campus == "Claudin Le Jeune 1"
    assert res_tp.start == datetime(2026, 12, 8, 9, 0, tzinfo=PARIS)

    res_td = next(e for e in events if e.location == "AB1-206 S")
    assert res_td.is_course is True
    assert res_td.is_holiday is False
    assert res_td.title == "Soutien Algèbre Linéaire"
    assert res_td.course_type == CourseType.TD
    assert res_td.campus == "Abel de Pujol 1"

    # 5. Récurrence RRULE expandue sur 2 jours consécutifs
    english_events = [e for e in events if e.title == "ANGLAIS TECHNIQUE"]
    assert len(english_events) == 2
    assert english_events[0].campus == "Carpeaux"
    assert english_events[0].start == datetime(2026, 12, 4, 16, 0, tzinfo=PARIS)
    assert english_events[1].start == datetime(2026, 12, 5, 16, 0, tzinfo=PARIS)


def test_ics_summer_dst_utc_conversion(tmp_path: Path) -> None:
    summer_ics = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:summer-1
DTSTART:20260706T073000Z
DTEND:20260706T093000Z
SUMMARY:CM : THERMODYNAMIQUE
LOCATION:VALENCIENNES - AMPHI A
END:VEVENT
END:VCALENDAR
"""
    service = ICSService(data_dir=tmp_path)
    events = service.parse_ics_bytes(
        summer_ics,
        datetime(2026, 7, 6, 0, 0, tzinfo=PARIS),
        datetime(2026, 7, 7, 0, 0, tzinfo=PARIS),
    )
    assert len(events) == 1
    # 07:30Z en juillet = 09:30 Europe/Paris (+02:00 heure d'été)
    assert events[0].start == datetime(2026, 7, 6, 9, 30, tzinfo=PARIS)
    assert events[0].campus == "Campus Mont Houy"


def test_import_local_ics_file_copies_to_cache_and_parses(tmp_path: Path) -> None:
    local_file = tmp_path / "mon_edt_uphf.ics"
    local_file.write_bytes(UPHF_SAMPLE_ICS)
    data_dir = tmp_path / "appdata"

    service = ICSService(data_dir=data_dir)
    result = service.import_local_ics_file(
        local_file,
        start=datetime(2026, 12, 4, 0, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 11, 0, 0, tzinfo=PARIS),
    )

    assert service.cache_path.is_file()
    assert service.cache_path.read_bytes() == UPHF_SAMPLE_ICS
    assert len(result.events) == 10
    assert result.used_cache is False

    # Rechargement depuis le cache persistant
    cached = service.load_cached_events(
        datetime(2026, 12, 4, 0, 0, tzinfo=PARIS),
        datetime(2026, 12, 11, 0, 0, tzinfo=PARIS),
    )
    assert cached.used_cache is True
    assert len(cached.events) == 10


def test_auto_import_latest_downloaded_ics_from_edt_folder(tmp_path: Path) -> None:
    """Détecte un nouveau `.ics` dans `EDT/`, ignore le même fichier déjà importé,
    puis importe automatiquement une version plus récente sans doublon."""
    import os

    edt_dir = tmp_path / "EDT"
    edt_dir.mkdir(parents=True, exist_ok=True)
    data_dir = tmp_path / "appdata"
    service = ICSService(data_dir=data_dir)

    # Fichier invalide ignoré
    (edt_dir / "not_a_calendar.ics").write_text("bonjour", encoding="utf-8")
    assert service.auto_import_latest_downloaded_ics(watch_dirs=[edt_dir]) is None

    # Premier export `.ics` valide déposé dans EDT/
    first_ics = edt_dir / "Edt_Semaine1.ics"
    first_ics.write_bytes(UPHF_SAMPLE_ICS)
    os.utime(first_ics, (1700000100, 1700000100))

    res1 = service.auto_import_latest_downloaded_ics(
        watch_dirs=[edt_dir],
        start=datetime(2026, 12, 4, 0, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 11, 0, 0, tzinfo=PARIS),
    )
    assert res1 is not None
    assert res1["file_name"] == "Edt_Semaine1.ics"
    assert res1["imported_count"] == 10
    assert service.cache_path.is_file()

    # Second appel sans nouveau fichier -> aucun ré-import redondant
    assert service.auto_import_latest_downloaded_ics(watch_dirs=[edt_dir]) is None

    # Nouveau fichier plus récent déposé dans EDT/ -> auto-importé
    second_ics = edt_dir / "Edt_Semaine2.ics"
    second_ics.write_bytes(UPHF_SAMPLE_ICS)
    os.utime(second_ics, (1700000500, 1700000500))

    res2 = service.auto_import_latest_downloaded_ics(
        watch_dirs=[edt_dir],
        start=datetime(2026, 12, 4, 0, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 11, 0, 0, tzinfo=PARIS),
    )
    assert res2 is not None
    assert res2["file_name"] == "Edt_Semaine2.ics"
    assert res2["imported_count"] == 10


def test_fetch_url_and_offline_cache_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "appdata"
    service = ICSService(data_dir=data_dir)
    start = datetime(2026, 12, 4, 0, 0, tzinfo=PARIS)
    end = datetime(2026, 12, 11, 0, 0, tzinfo=PARIS)

    # 1. Téléchargement réussi -> écriture du cache
    fake_resp = MagicMock()
    fake_resp.content = UPHF_SAMPLE_ICS
    fake_resp.raise_for_status.return_value = None
    monkeypatch.setattr(requests, "get", MagicMock(return_value=fake_resp))

    ok_result = service.fetch_events(start, end, ics_url="https://vtmob.uphf.fr/esup-vtclient-up4/test.ics")
    assert ok_result.used_cache is False
    assert len(ok_result.events) == 10
    assert service.cache_path.is_file()

    # 2. Panne réseau -> repli propre sur le cache local avec avertissement
    monkeypatch.setattr(
        requests,
        "get",
        MagicMock(side_effect=requests.ConnectionError("UPHF hors ligne")),
    )
    fallback_result = service.fetch_events(start, end, ics_url="https://vtmob.uphf.fr/esup-vtclient-up4/test.ics")
    assert fallback_result.used_cache is True
    assert len(fallback_result.events) == 10
    assert len(fallback_result.warnings) == 1


def test_res_with_plus_td_without_location_still_counts_as_course() -> None:
    meta = parse_uphf_event_metadata(
        summary="RES",
        location="",
        description="+ TD Programmation Python\nCommentaire : Révision Examen",
    )
    assert meta.is_holiday is False
    assert meta.course_type == CourseType.TD
    assert meta.title == "Révision Examen"


# ---------------------------------------------------------------------------
# Tests src/services/google_calendar.py (OAuth + Multi-calendriers mockés)
# ---------------------------------------------------------------------------


def _build_fake_google_api() -> MagicMock:
    api = MagicMock()

    # Pagination sur calendarList().list()
    cal_list_page_1 = {
        "items": [
            {
                "id": "edt-uphf@group.calendar.google.com",
                "summary": "EDT UPHF Android",
                "primary": False,
                "backgroundColor": "#3B82F6",
            }
        ],
        "nextPageToken": "page-2",
    }
    cal_list_page_2 = {
        "items": [
            {
                "id": "alice@gmail.com",
                "summary": "alice@gmail.com",
                "primary": True,
                "backgroundColor": "#10B981",
            }
        ],
    }

    def calendar_list_side_effect(pageToken=None, showHidden=False):
        req = MagicMock()
        req.execute.return_value = cal_list_page_2 if pageToken == "page-2" else cal_list_page_1
        return req

    api.calendarList.return_value.list.side_effect = calendar_list_side_effect

    # Événements par calendrier
    personal_items = [
        {
            "id": "ev-party-1",
            "status": "confirmed",
            "summary": "Soirée Tonus",
            "start": {"dateTime": "2026-12-04T21:00:00Z"},
            "end": {"dateTime": "2026-12-05T01:30:00Z"},
        },
        {
            "id": "ev-sp-1",
            "status": "confirmed",
            "summary": "Ficher la chimie",
            "start": {"dateTime": "2026-12-05T14:00:00+01:00"},
            "end": {"dateTime": "2026-12-05T16:00:00+01:00"},
            "extendedProperties": {"private": {"smartplanner": "true"}},
        },
        {
            "id": "ev-cancelled",
            "status": "cancelled",
            "summary": "Annulé",
            "start": {"dateTime": "2026-12-05T10:00:00+01:00"},
            "end": {"dateTime": "2026-12-05T11:00:00+01:00"},
        },
    ]
    timetable_items = [
        {
            "id": "edt-1",
            "status": "confirmed",
            "summary": "CM : SYNTHESE LOGIQUE",
            "location": "CLJ1-TP6",
            "start": {"dateTime": "2026-12-04T07:30:00Z"},
            "end": {"dateTime": "2026-12-04T09:30:00Z"},
        },
        {
            "id": "edt-holiday",
            "status": "confirmed",
            "summary": "RES",
            "description": "Pause pédagogique",
            "start": {"dateTime": "2026-12-06T08:00:00+01:00"},
            "end": {"dateTime": "2026-12-06T18:00:00+01:00"},
        },
    ]

    def events_list_side_effect(**kwargs):
        req = MagicMock()
        cal_id = kwargs["calendarId"]
        if cal_id == "edt-uphf@group.calendar.google.com":
            req.execute.return_value = {"items": timetable_items}
        else:
            req.execute.return_value = {"items": personal_items}
        return req

    api.events.return_value.list.side_effect = events_list_side_effect
    api.events.return_value.insert.return_value.execute.return_value = {
        "id": "created-123",
        "htmlLink": "https://calendar.google.com/event?eid=123",
    }
    return api


def test_google_calendar_missing_credentials_and_auth_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_bundle = tmp_path / "bundle"
    empty_bundle.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(empty_bundle), raising=False)

    service = GoogleCalendarService(data_dir=tmp_path / "appdata")
    assert service.is_authenticated() is False

    with pytest.raises(MissingCredentialsError):
        service.authenticate(open_browser=False)

    with pytest.raises(AuthenticationRequiredError):
        service.list_calendars()


def test_google_calendar_oauth_saves_token_and_disconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bundle = tmp_path / "bundle"
    fake_bundle.mkdir()
    (fake_bundle / "credentials.json").write_text('{"installed": {}}', encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)

    fake_creds = MagicMock()
    fake_creds.valid = True
    fake_creds.to_json.return_value = json.dumps(
        {
            "token": "fake-access-token",
            "refresh_token": "fake-refresh-token",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_id": "fake-client",
            "client_secret": "fake-secret",
            "scopes": ["https://www.googleapis.com/auth/calendar.events"],
        }
    )

    fake_flow = MagicMock()
    fake_flow.run_local_server.return_value = fake_creds
    monkeypatch.setattr(
        "src.services.google_calendar.InstalledAppFlow.from_client_secrets_file",
        MagicMock(return_value=fake_flow),
    )

    data_dir = tmp_path / "appdata"
    service = GoogleCalendarService(data_dir=data_dir)
    creds = service.authenticate(open_browser=False)

    assert creds is fake_creds
    assert service.token_path == data_dir / "token.json"
    assert service.token_path.is_file()
    assert service.is_authenticated() is True

    # Vérifie que le message de confirmation OAuth en français est bien passé à run_local_server()
    from src.services.google_calendar import OAUTH_SUCCESS_MESSAGE

    fake_flow.run_local_server.assert_called_once()
    call_kwargs = fake_flow.run_local_server.call_args.kwargs
    assert call_kwargs["success_message"] == OAUTH_SUCCESS_MESSAGE
    assert "SmartPlanner" in call_kwargs["success_message"]
    assert "fermer cet onglet" in call_kwargs["success_message"].lower()

    service.disconnect()
    assert not service.token_path.exists()
    assert service.is_authenticated() is False


def test_google_calendar_multi_calendars_and_insert(tmp_path: Path) -> None:
    fake_creds = MagicMock()
    fake_creds.valid = True
    fake_api = _build_fake_google_api()

    service = GoogleCalendarService(
        data_dir=tmp_path / "appdata",
        credentials=fake_creds,
        service_builder=lambda _creds: fake_api,
    )

    # 1. list_calendars() avec pagination et tri primary en premier
    calendars = service.list_calendars()
    assert len(calendars) == 2
    assert calendars[0].primary is True
    assert calendars[0].id == "alice@gmail.com"
    assert calendars[1].id == "edt-uphf@group.calendar.google.com"
    assert service.get_account_email() == "alice@gmail.com"

    # 2. fetch_events() distingue agenda personnel et sous-calendrier EDT Android
    events = service.fetch_events(
        start=datetime(2026, 12, 4, 0, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 11, 0, 0, tzinfo=PARIS),
        personal_calendar_ids=["primary"],
        timetable_calendar_ids=["edt-uphf@group.calendar.google.com"],
    )

    # 2 persos (annulé ignoré) + 2 EDT = 4 événements
    assert len(events) == 4

    course_ev = next(e for e in events if e.id == "edt-1")
    assert course_ev.source == EventSource.GOOGLE_TIMETABLE
    assert course_ev.is_course is True
    assert course_ev.title == "SYNTHESE LOGIQUE"
    assert course_ev.course_type == CourseType.CM
    assert course_ev.campus == "Claudin Le Jeune 1"
    assert course_ev.start == datetime(2026, 12, 4, 8, 30, tzinfo=PARIS)

    holiday_ev = next(e for e in events if e.id == "edt-holiday")
    assert holiday_ev.is_holiday is True
    assert holiday_ev.is_course is False

    party_ev = next(e for e in events if e.id == "ev-party-1")
    assert party_ev.source == EventSource.GOOGLE_PERSONAL
    assert party_ev.is_personal_google is True
    assert party_ev.start == datetime(2026, 12, 4, 22, 0, tzinfo=PARIS)
    assert party_ev.end == datetime(2026, 12, 5, 2, 30, tzinfo=PARIS)

    sp_ev = next(e for e in events if e.id == "ev-sp-1")
    assert sp_ev.is_smartplanner_created is True

    # 3. Insertion en lot uniquement des événements cochés
    to_insert = [
        ValidatedProposedEvent(
            title="Ficher la chimie",
            description="Chapitres 1 et 2",
            start=datetime(2026, 12, 7, 14, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 7, 16, 0, tzinfo=PARIS),
            slot_id="S1",
            original_task="Ficher la chimie 2h avant jeudi",
            rationale="Créneau calme l'après-midi.",
            selected=True,
        ),
        ValidatedProposedEvent(
            title="Tâche décochée",
            start=datetime(2026, 12, 7, 16, 30, tzinfo=PARIS),
            end=datetime(2026, 12, 7, 17, 30, tzinfo=PARIS),
            slot_id="S1",
            original_task="Ignorée",
            rationale="Non retenue.",
            selected=False,
        ),
    ]
    created = service.create_events_batch(to_insert, calendar_id="primary")
    assert len(created) == 1
    assert created[0]["id"] == "created-123"

    insert_kwargs = fake_api.events.return_value.insert.call_args.kwargs
    assert insert_kwargs["calendarId"] == "primary"
    body = insert_kwargs["body"]
    assert body["summary"] == "Ficher la chimie"
    assert body["start"]["timeZone"] == "Europe/Paris"
    assert body["extendedProperties"]["private"]["smartplanner"] == "true"


def test_google_calendar_voice_inbox_create_fetch_and_delete(tmp_path: Path) -> None:
    fake_creds = MagicMock()
    fake_creds.valid = True
    fake_api = MagicMock()

    # 1. Initialement seul le calendrier principal existe
    fake_api.calendarList.return_value.list.return_value.execute.return_value = {
        "items": [{"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True}]
    }
    fake_api.calendars.return_value.insert.return_value.execute.return_value = {
        "id": "inbox-cal-1@group.calendar.google.com",
        "summary": "SmartPlanner Inbox",
    }
    fake_api.events.return_value.list.return_value.execute.return_value = {
        "items": [
            {
                "id": "voice-ev-1",
                "status": "confirmed",
                "summary": "Finir le dossier avant vendredi",
                "description": "2h de rédaction",
            },
            {
                "id": "voice-ev-1",
                "status": "confirmed",
                "summary": "Finir le dossier avant vendredi",
            },
            {
                "id": "voice-ev-cancelled",
                "status": "cancelled",
                "summary": "Annulé",
            },
        ]
    }
    fake_api.events.return_value.delete.return_value.execute.return_value = None

    service = GoogleCalendarService(
        data_dir=tmp_path / "appdata",
        credentials=fake_creds,
        service_builder=lambda _creds: fake_api,
    )

    assert service.find_calendar_by_name("SmartPlanner Inbox") is None

    created_cal = service.create_secondary_calendar("SmartPlanner Inbox")
    assert created_cal.id == "inbox-cal-1@group.calendar.google.com"
    assert created_cal.summary == "SmartPlanner Inbox"
    fake_api.calendars.return_value.insert.assert_called_once()

    # Idempotence : si SmartPlanner Inbox existe déjà, ne recrée pas de doublon
    fake_api.calendarList.return_value.list.return_value.execute.return_value = {
        "items": [
            {"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True},
            {"id": "inbox-cal-1@group.calendar.google.com", "summary": "SmartPlanner Inbox"},
        ]
    }
    existing_cal = service.create_secondary_calendar("SmartPlanner Inbox")
    assert existing_cal.id == "inbox-cal-1@group.calendar.google.com"
    assert fake_api.calendars.return_value.insert.call_count == 1

    # Lecture des tâches vocales (dédupliquées par event_id + annulés ignorés)
    inbox_tasks = service.fetch_inbox_tasks(created_cal.id)
    assert len(inbox_tasks) == 1
    assert inbox_tasks[0]["event_id"] == "voice-ev-1"
    assert "Finir le dossier avant vendredi" in inbox_tasks[0]["raw_text"]
    assert "2h de rédaction" in inbox_tasks[0]["raw_text"]

    # Suppression propre après planification
    assert service.delete_event(created_cal.id, "voice-ev-1") is True
    fake_api.events.return_value.delete.assert_called_once_with(
        calendarId="inbox-cal-1@group.calendar.google.com",
        eventId="voice-ev-1",
    )


# ---------------------------------------------------------------------------
# Tests src/services/gemini_service.py (google-genai mocké)
# ---------------------------------------------------------------------------


def test_resolve_gemini_model_upgrades_deprecated(tmp_path: Path) -> None:
    from src.config_manager import ConfigManager

    assert DEFAULT_GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert resolve_gemini_model("gemini-1.5-flash") == DEFAULT_GEMINI_MODEL
    assert resolve_gemini_model("gemini-2.0-flash") == DEFAULT_GEMINI_MODEL
    assert resolve_gemini_model("gemini-2.5-flash") == DEFAULT_GEMINI_MODEL
    assert resolve_gemini_model("gemini-3.5-flash-lite") == "gemini-3.5-flash-lite"
    assert resolve_gemini_model("gemini-3.8-flash") == "gemini-3.8-flash"
    assert resolve_gemini_model("gemini-4-hydrogen") == "gemini-4-hydrogen"
    assert resolve_gemini_model("") == DEFAULT_GEMINI_MODEL

    # Migration automatique d'un ancien config.json pointant vers gemini-2.5-flash / 2.0-flash / 4-hydrogen
    for legacy in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-4-hydrogen"):
        legacy_dir = tmp_path / legacy
        legacy_dir.mkdir()
        (legacy_dir / "config.json").write_text(json.dumps({"gemini_model": legacy}), encoding="utf-8")
        manager = ConfigManager(data_dir=legacy_dir, env_path=tmp_path / "missing.env")
        migrated = manager.load()
        assert migrated.gemini_model == "gemini-3.5-flash-lite", legacy

    # Un modèle actif choisi explicitement (ex. gemini-3.8-flash) n'est pas écrasé
    keep_dir = tmp_path / "keep"
    keep_dir.mkdir()
    (keep_dir / "config.json").write_text(json.dumps({"gemini_model": "gemini-3.8-flash"}), encoding="utf-8")
    kept = ConfigManager(data_dir=keep_dir, env_path=tmp_path / "missing.env").load()
    assert kept.gemini_model == "gemini-3.8-flash"


def test_gemini_service_uses_generate_content_free_tier_and_falls_back_to_3_8_flash() -> None:
    """Vérifie l'appel standard `models.generate_content` (gemini-3.5-flash-lite) et le repli vers gemini-3.8-flash."""
    fake_payload = {
        "proposed_events": [
            {
                "title": "Réviser l'algèbre",
                "description": "Exercices du TD 3.",
                "start_iso": "2026-12-04T14:00:00+01:00",
                "end_iso": "2026-12-04T15:30:00+01:00",
                "slot_id": "S1",
                "original_task": "Réviser l'algèbre 1h30",
                "rationale": "Créneau calme vendredi après-midi.",
                "category": "revisions",
            }
        ],
        "unscheduled_tasks": [],
        "assistant_summary": "Révision placée vendredi après-midi via generate_content.",
    }

    called_models: list[str] = []

    class FakeModels:
        def generate_content(self, *, model: str, contents: str, config: dict):
            called_models.append(model)
            assert config["response_mime_type"] == "application/json"
            if model == "gemini-3.5-flash-lite":
                raise RuntimeError("402 payment_required: quota preview")
            return SimpleNamespace(text=json.dumps(fake_payload, ensure_ascii=False))

    fake_client = SimpleNamespace(models=FakeModels())
    service = GeminiSchedulerService(
        api_key="AIza-free-tier-key",
        model="gemini-3.5-flash-lite",
        client=fake_client,
    )
    now = datetime(2026, 12, 4, 10, 0, tzinfo=PARIS)
    slots = [
        FreeSlot(
            slot_id="S1",
            start=datetime(2026, 12, 4, 14, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 4, 18, 0, tzinfo=PARIS),
            day_label="Vendredi 04/12",
        )
    ]

    proposal = service.propose_schedule(
        now=now,
        tasks=[TaskInput(raw_text="Réviser l'algèbre 1h30")],
        free_slots=slots,
    )

    assert called_models == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert len(proposal.proposed_events) == 1
    assert proposal.proposed_events[0].title == "Réviser l'algèbre"


def test_gemini_service_dynamic_model_discovery_via_models_list_on_404_and_402() -> None:
    """Si les modèles statiques renvoient 404/402, interroge `client.models.list()` pour choisir un Flash/Lite actif."""
    fake_payload = {
        "proposed_events": [
            {
                "title": "Ficher le cours",
                "description": "Synthèse rapide.",
                "start_iso": "2026-12-04T14:00:00+01:00",
                "end_iso": "2026-12-04T15:00:00+01:00",
                "slot_id": "S1",
                "original_task": "Ficher le cours 1h",
                "rationale": "Créneau libre l'après-midi.",
                "category": "revisions",
            }
        ],
        "unscheduled_tasks": [],
        "assistant_summary": "Fiches placées via découverte dynamique de modèle actif.",
    }

    called_models: list[str] = []
    list_called = False

    class FakeModelsWithList:
        def list(self):
            nonlocal list_called
            list_called = True
            return [
                SimpleNamespace(name="models/gemini-2.0-flash", supported_actions=["generateContent"]),
                SimpleNamespace(name="models/gemini-3.8-flash-lite-tts", supported_actions=["generateContent"]),
                SimpleNamespace(name="models/gemini-embedding-2", supported_actions=["embedContent"]),
                SimpleNamespace(name="models/gemini-omni-flash-preview", supported_actions=["generateContent"]),
                SimpleNamespace(name="models/gemini-3.1-flash-lite-image", supported_actions=["generateContent"]),
                SimpleNamespace(name="models/gemini-3.9-flash-lite", supported_actions=["generateContent"]),
                SimpleNamespace(name="models/gemini-3.7-flash", supported_actions=["generateContent"]),
            ]

        def generate_content(self, *, model: str, contents: str, config: dict):
            called_models.append(model)
            if model in ("gemini-3.5-flash-lite", "gemini-3.8-flash"):
                raise RuntimeError("404 NOT_FOUND: model deprecated")
            if model == "gemini-4-hydrogen":
                raise RuntimeError("402 payment_required: not in Free Tier")
            if model == "gemini-3.9-flash-lite":
                return SimpleNamespace(text=json.dumps(fake_payload, ensure_ascii=False))
            raise RuntimeError(f"Unexpected model {model}")

    fake_client = SimpleNamespace(models=FakeModelsWithList())
    service = GeminiSchedulerService(api_key="AIza-free-tier-key", client=fake_client)
    now = datetime(2026, 12, 4, 10, 0, tzinfo=PARIS)
    slots = [
        FreeSlot(
            slot_id="S1",
            start=datetime(2026, 12, 4, 14, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 4, 18, 0, tzinfo=PARIS),
            day_label="Vendredi 04/12",
        )
    ]

    proposal = service.propose_schedule(
        now=now,
        tasks=[TaskInput(raw_text="Ficher le cours 1h")],
        free_slots=slots,
    )

    assert list_called is True
    assert called_models == [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.9-flash-lite",
    ]
    assert service.model == "gemini-3.9-flash-lite"
    assert len(proposal.proposed_events) == 1
    assert proposal.proposed_events[0].title == "Ficher le cours"


def test_gemini_double_503_fails_over_under_one_second_max_two_models() -> None:
    """Sur un double 503 UNAVAILABLE, la cascade s'arrête après 2 modèles max et bascule en < 1 seconde (sans retry 2.5s)."""
    import time as _time
    from src.services.gemini_service import (
        GEMINI_GLOBAL_BUDGET_SECONDS,
        GEMINI_HTTP_TIMEOUT_MS,
    )

    assert GEMINI_HTTP_TIMEOUT_MS == 10500
    assert GEMINI_HTTP_TIMEOUT_MS >= 10000  # minimum imposé par l'API Google Gemini
    assert GEMINI_GLOBAL_BUDGET_SECONDS == 12.0

    calls: list[str] = []

    class Double503Models:
        def generate_content(self, *, model: str, contents: str, config: dict):
            calls.append(model)
            raise RuntimeError("503 UNAVAILABLE: overloaded")

    service = GeminiSchedulerService(
        api_key="AIza-test",
        model="gemini-3.5-flash-lite",
        client=SimpleNamespace(models=Double503Models()),
    )
    slot = FreeSlot(
        slot_id="S1",
        start=datetime(2026, 12, 5, 9, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 5, 12, 0, tzinfo=PARIS),
        day_label="Samedi 05/12",
    )

    t0 = _time.monotonic()
    with pytest.raises(GeminiResponseError):
        service.propose_schedule(
            now=datetime(2026, 12, 5, 8, 0, tzinfo=PARIS),
            tasks=["Ficher le cours"],
            free_slots=[slot],
        )
    elapsed = _time.monotonic() - t0

    assert calls == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert elapsed < 1.0


def test_gemini_service_missing_api_key_raises() -> None:
    service = GeminiSchedulerService(api_key="")
    now = datetime(2026, 12, 4, 10, 0, tzinfo=PARIS)
    slots = [
        FreeSlot(
            slot_id="S1",
            start=datetime(2026, 12, 4, 14, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 4, 17, 0, tzinfo=PARIS),
            day_label="Vendredi 04/12",
        )
    ]
    with pytest.raises(MissingApiKeyError):
        service.propose_schedule(now=now, tasks=["Ficher la chimie 2h"], free_slots=slots)


def test_gemini_service_structured_schedule_proposal() -> None:
    fake_payload = {
        "proposed_events": [
            {
                "title": "Ficher la chimie",
                "description": "Synthèse des cours de chimie organique.",
                "start_iso": "2026-12-04T14:00:00+01:00",
                "end_iso": "2026-12-04T16:00:00+01:00",
                "slot_id": "S1",
                "original_task": "Ficher la chimie 2h avant jeudi",
                "rationale": "Placé vendredi après-midi pour avancer sereinement avant le TD.",
                "category": "revisions",
            }
        ],
        "unscheduled_tasks": [],
        "assistant_summary": "J'ai placé tes 2h de fiches de chimie vendredi après-midi.",
    }

    fake_client = MagicMock()
    fake_client.interactions.create.return_value = SimpleNamespace(
        output_text=json.dumps(fake_payload, ensure_ascii=False)
    )

    service = GeminiSchedulerService(
        api_key="AIza-test-key",
        model="gemini-4-hydrogen",
        client=fake_client,
    )

    now = datetime(2026, 12, 4, 10, 0, tzinfo=PARIS)
    slots = [
        FreeSlot(
            slot_id="S1",
            start=datetime(2026, 12, 4, 14, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 4, 18, 0, tzinfo=PARIS),
            day_label="Vendredi 04/12",
        )
    ]
    existing = [
        CalendarEvent(
            title="CHIMIE ORGANIQUE",
            start=datetime(2026, 12, 4, 11, 0, tzinfo=PARIS),
            end=datetime(2026, 12, 4, 12, 30, tzinfo=PARIS),
            source=EventSource.ICS_TIMETABLE,
            course_type=CourseType.TD,
            campus="Abel de Pujol 1",
        )
    ]

    proposal = service.propose_schedule(
        now=now,
        tasks=[TaskInput(raw_text="Ficher la chimie 2h avant jeudi")],
        free_slots=slots,
        existing_events=existing,
        break_minutes=15,
    )

    assert isinstance(proposal, ScheduleProposal)
    assert len(proposal.proposed_events) == 1
    assert proposal.proposed_events[0].slot_id == "S1"
    assert proposal.proposed_events[0].title == "Ficher la chimie"
    assert "vendredi" in proposal.assistant_summary.lower()

    # Vérifie les paramètres exacts envoyés au SDK google-genai Interactions API
    call_kwargs = fake_client.interactions.create.call_args.kwargs
    assert call_kwargs["model"] == "gemini-4-hydrogen"
    assert call_kwargs["store"] is False
    assert call_kwargs["response_format"]["type"] == "text"
    assert call_kwargs["response_format"]["mime_type"] == "application/json"
    assert call_kwargs["response_format"]["schema"] == ScheduleProposal.model_json_schema()
    assert "S1" in call_kwargs["input"]
    assert "CHIMIE ORGANIQUE" in call_kwargs["input"]
    assert "Ficher la chimie 2h avant jeudi" in call_kwargs["input"]


def test_gemini_service_empty_slots_and_invalid_json() -> None:
    fake_client = MagicMock()
    service = GeminiSchedulerService(api_key="AIza-test", client=fake_client)
    now = datetime(2026, 12, 4, 10, 0, tzinfo=PARIS)

    # Aucun créneau libre -> pas d'appel réseau inutile
    empty_result = service.propose_schedule(
        now=now,
        tasks=["Relire le cours 1h"],
        free_slots=[],
    )
    assert len(empty_result.proposed_events) == 0
    assert len(empty_result.unscheduled_tasks) == 1
    fake_client.interactions.create.assert_not_called()

    # Réponse JSON invalide -> GeminiResponseError propre
    fake_client.interactions.create.return_value = SimpleNamespace(output_text="{invalide")
    slot = FreeSlot(
        slot_id="S1",
        start=datetime(2026, 12, 4, 14, 0, tzinfo=PARIS),
        end=datetime(2026, 12, 4, 16, 0, tzinfo=PARIS),
    )
    with pytest.raises(GeminiResponseError):
        service.propose_schedule(now=now, tasks=["Relire le cours 1h"], free_slots=[slot])
