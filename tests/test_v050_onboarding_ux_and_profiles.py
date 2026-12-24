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
