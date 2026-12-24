"""Tests unitaires pour le système de mise à jour OTA léger (`src/version.py`, `src/updater.py`, manifeste)."""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.generate_update_manifest import generate_manifest
from src import __version__
from src.models import AppConfig
from src.ui.bridge import SmartPlannerBridge
from src.updater import (
    EXCLUDED_USER_DIRS,
    EXCLUDED_USER_FILES,
    UpdateError,
    UpdateManifest,
    build_windows_replace_script,
    check_for_update,
    compute_sha256,
    download_update,
    prepare_windows_backup_and_script,
    validate_manifest,
)
from src.version import (
    APP_VERSION,
    DEFAULT_UPDATE_MANIFEST_URL,
    is_newer_version,
    is_universal_version,
    normalize_version,
    parse_version,
)


class _FakeHTTPResponse(io.BytesIO):
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(body)
        self.headers = headers or {"Content-Length": str(len(body))}

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_version_single_source_of_truth() -> None:
    assert __version__ == APP_VERSION
    assert APP_VERSION == "0.6.1-universal"
    assert DEFAULT_UPDATE_MANIFEST_URL == ""
    assert is_universal_version(APP_VERSION) is True
    assert is_universal_version("0.3.0") is False
    assert normalize_version("v1.2.3") == "1.2.3"
    assert parse_version("v0.2.5") == (0, 2, 5)
    assert parse_version("0.6.1-universal") == (0, 6, 1)
    assert parse_version("1.4") == (1, 4, 0)
    assert is_newer_version("0.2.0", "0.1.0") is True
    assert is_newer_version("v0.1.0", "0.1.0") is False
    assert is_newer_version("0.0.9", "0.1.0") is False
    # Isolation du canal universal : jamais proposer une release main (v0.3.0, v0.3.1 ou v0.7.0)
    assert is_newer_version("0.3.0", "0.6.1-universal") is False
    assert is_newer_version("0.3.1", "0.6.1-universal") is False
    assert is_newer_version("0.7.0", "0.6.1-universal") is False
    assert is_newer_version("0.6.1-universal", "0.6.1-universal") is False
    assert is_newer_version("0.6.2-universal", "0.6.1-universal") is True
    assert is_newer_version("0.6.1-universal", "0.6.0-universal") is True
    with pytest.raises(ValueError):
        parse_version("invalid")


def test_validate_manifest_rules() -> None:
    sha = hashlib.sha256(b"hello").hexdigest()
    m = validate_manifest(
        {
            "version": "v0.2.0",
            "url": "https://example.com/SmartPlanner.exe",
            "sha256": sha.upper(),
            "notes": "Corrections",
        }
    )
    assert m.version == "0.2.0"
    assert m.sha256 == sha
    assert m.is_zip is False

    with pytest.raises(UpdateError):
        validate_manifest({"version": "0.2.0", "url": "ftp://example.com/a.exe", "sha256": sha})
    with pytest.raises(UpdateError):
        validate_manifest({"version": "0.2.0", "url": "https://example.com/a.exe", "sha256": "bad"})
    with pytest.raises(UpdateError):
        validate_manifest({"version": "not-a-ver", "url": "https://example.com/a.exe", "sha256": sha})


def test_check_for_update_states() -> None:
    sha = hashlib.sha256(b"bin").hexdigest()

    # 1. Mise à jour disponible
    payload_new = json.dumps(
        {
            "version": "0.3.0",
            "url": "https://example.com/SmartPlanner.exe",
            "sha256": sha,
            "notes": "Nouveau mode OTA",
        }
    ).encode("utf-8")
    with patch("src.updater.urllib.request.urlopen", return_value=_FakeHTTPResponse(payload_new)):
        res = check_for_update(current_version="0.1.0", manifest_url="https://example.com/latest.json")
    assert res["status"] == "update_available"
    assert res["latest_version"] == "0.3.0"
    assert res["notes"] == "Nouveau mode OTA"

    # 2. À jour
    payload_same = json.dumps(
        {
            "version": "0.1.0",
            "url": "https://example.com/SmartPlanner.exe",
            "sha256": sha,
        }
    ).encode("utf-8")
    with patch("src.updater.urllib.request.urlopen", return_value=_FakeHTTPResponse(payload_same)):
        res = check_for_update(current_version="0.1.0", manifest_url="https://example.com/latest.json")
    assert res["status"] == "up_to_date"

    # 3. Erreur réseau propre
    with patch(
        "src.updater.urllib.request.urlopen",
        side_effect=urllib.error.URLError("offline"),
    ):
        res = check_for_update(current_version="0.1.0", manifest_url="https://example.com/latest.json")
    assert res["status"] == "error"
    assert "connexion" in res["error"].lower()

    # 4. Sans URL configurée (défaut universal) : aucun appel à releases/latest, erreur explicite
    res_unconfigured = check_for_update(current_version="0.4.1-universal", manifest_url="")
    assert res_unconfigured["status"] == "error"
    assert "universal" in res_unconfigured["error"].lower()

    # 5. Canal universal recevant un manifeste main (ex. 0.5.0 sans -universal) : jamais update_available
    payload_main = json.dumps(
        {
            "version": "0.5.0",
            "url": "https://example.com/SmartPlanner.exe",
            "sha256": sha,
        }
    ).encode("utf-8")
    with patch("src.updater.urllib.request.urlopen", return_value=_FakeHTTPResponse(payload_main)):
        res_iso = check_for_update(
            current_version="0.4.1-universal",
            manifest_url="https://example.com/latest.json",
        )
    assert res_iso["status"] == "up_to_date"


def test_download_update_verifies_sha256_and_reports_progress(tmp_path: Path) -> None:
    content = b"X" * 200_000
    good_sha = hashlib.sha256(content).hexdigest()
    progress_calls: list[int] = []

    manifest = UpdateManifest(
        version="0.2.0",
        url="https://example.com/SmartPlanner.exe",
        sha256=good_sha,
    )
    with patch("src.updater.urllib.request.urlopen", return_value=_FakeHTTPResponse(content)):
        out = download_update(
            manifest,
            dest_dir=tmp_path / "dl",
            progress_callback=lambda _d, _t, pct: progress_calls.append(pct),
        )
    assert out.is_file()
    assert compute_sha256(out) == good_sha
    assert progress_calls and progress_calls[-1] == 100

    # Mauvais SHA-256 : rejet strict + suppression du fichier temporaire
    bad_manifest = UpdateManifest(
        version="0.2.0",
        url="https://example.com/SmartPlanner.exe",
        sha256="0" * 64,
    )
    bad_dir = tmp_path / "dl_bad"
    with patch("src.updater.urllib.request.urlopen", return_value=_FakeHTTPResponse(content)):
        with pytest.raises(UpdateError, match="SHA-256"):
            download_update(bad_manifest, dest_dir=bad_dir)
    assert list(bad_dir.iterdir()) == []


def test_prepare_backup_and_windows_replace_script_exe_and_zip(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    target_exe = app_dir / "SmartPlanner.exe"
    target_exe.write_bytes(b"OLD_BINARY")
    # Fichier utilisateur à préserver
    (app_dir / "config.json").write_text('{"profile_id": "default"}', encoding="utf-8")

    # Cas 1 : .exe (onefile)
    new_exe = tmp_path / "dl_exe" / "SmartPlanner.exe"
    new_exe.parent.mkdir()
    new_exe.write_bytes(b"NEW_BINARY")
    script_exe, backup_exe = prepare_windows_backup_and_script(
        new_exe,
        target_exe=target_exe,
        pid=4242,
        backup_dir=tmp_path / "backup",
    )
    assert backup_exe is not None and backup_exe.read_bytes() == b"OLD_BINARY"
    script_text = script_exe.read_text(encoding="utf-8")
    assert "APP_PID=4242" in script_text
    assert "tasklist" in script_text
    assert 'copy /Y "%UPDATE_SRC%" "%TARGET_EXE%"' in script_text
    assert 'start "" "%TARGET_EXE%"' in script_text

    # Cas 2 : .zip (onedir) — vérifie l'exclusion des données/profils utilisateur
    zip_path = tmp_path / "dl_zip" / "SmartPlanner-win64.zip"
    zip_path.parent.mkdir()
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("SmartPlanner/SmartPlanner.exe", b"NEW_ONEDIR_BINARY")
    script_zip, _ = prepare_windows_backup_and_script(
        zip_path,
        target_exe=target_exe,
        pid=9999,
        backup_dir=tmp_path / "backup_zip",
    )
    zip_script_text = script_zip.read_text(encoding="utf-8")
    assert "robocopy" in zip_script_text
    for f_name in EXCLUDED_USER_FILES:
        assert f'"{f_name}"' in zip_script_text
    for d_name in EXCLUDED_USER_DIRS:
        assert f'"{d_name}"' in zip_script_text
    assert (app_dir / "config.json").read_text(encoding="utf-8") == '{"profile_id": "default"}'


def test_generate_update_manifest_script(tmp_path: Path) -> None:
    artifact = tmp_path / "SmartPlanner.exe"
    artifact.write_bytes(b"release-payload")
    out_path = tmp_path / "latest.json"

    manifest = generate_manifest(
        artifact,
        version="v0.4.0",
        url="https://github.com/Benard57/smart-planner/releases/download/v0.4.0/SmartPlanner.exe",
        notes="Amélioration OTA",
        output_path=out_path,
    )
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved == manifest
    assert saved["version"] == "0.4.0"
    assert saved["sha256"] == compute_sha256(artifact)
    assert saved["notes"] == "Amélioration OTA"


def test_bridge_update_endpoints_and_profile_isolation(tmp_path: Path) -> None:
    chloe_dir = tmp_path / "chloe"
    matteo_dir = tmp_path / "matteo"

    bridge_chloe = SmartPlannerBridge(data_dir=chloe_dir, profile="default")
    bridge_matteo = SmartPlannerBridge(data_dir=matteo_dir, profile="matteo")

    bridge_chloe.save_settings({"update_manifest_url": "https://example.com/universal/latest.json"})
    sha = hashlib.sha256(b"payload").hexdigest()
    manifest_bytes = json.dumps(
        {
            "version": "0.7.0-universal",
            "url": "https://example.com/SmartPlanner.exe",
            "sha256": sha,
            "notes": "Test",
        }
    ).encode("utf-8")

    with patch("src.updater.urllib.request.urlopen", return_value=_FakeHTTPResponse(manifest_bytes)):
        resp = bridge_chloe.check_for_updates()

    assert resp["ok"] is True
    assert resp["data"]["status"] == "update_available"
    assert resp["data"]["latest_version"] == "0.7.0-universal"

    status_resp = bridge_chloe.get_update_status()
    assert status_resp["ok"] is True
    assert status_resp["data"]["status"] == "update_available"

    # Isolation stricte des profils intacte
    assert bridge_chloe._config.profile_id == "default"
    assert bridge_matteo._config.profile_id == "matteo"
    assert (chloe_dir / "config.json").is_file()
    assert (matteo_dir / "profiles" / "matteo" / "config.json").is_file()
    assert bridge_chloe._data_dir != bridge_matteo._data_dir

    # AppConfig accepte update_manifest_url sans casser les anciennes configs
    cfg = AppConfig.model_validate({})
    assert cfg.update_manifest_url == ""
