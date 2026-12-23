"""Tests de packaging PyInstaller et de résilience Mark-of-the-Web (MOTW) pour .NET / pywebview."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import pytest

import build as build_script
from src.main import unblock_windows_runtime_dlls

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_smartplanner_spec_disables_upx_and_collects_clr_packages() -> None:
    """SmartPlanner.spec désactive UPX (évite la corruption de Python.Runtime.dll) et collecte pythonnet/clr_loader/webview."""
    spec_text = (ROOT_DIR / "SmartPlanner.spec").read_text(encoding="utf-8")
    assert "upx=False" in spec_text
    assert "upx=True" not in spec_text
    for pkg in ("pythonnet", "clr_loader", "webview"):
        assert pkg in spec_text
    assert "collect_dynamic_libs" in spec_text
    assert "collect_data_files" in spec_text


def test_build_writes_valid_netfx_exe_config_and_verifies_onedir(tmp_path: Path) -> None:
    """build.py génère SmartPlanner.exe.config avec loadFromRemoteSources=true et vérifie les DLLs critiques."""
    fake_exe = tmp_path / "SmartPlanner.exe"
    fake_exe.write_bytes(b"MZ")

    cfg_path = build_script._write_netfx_exe_config(fake_exe)
    assert cfg_path == tmp_path / "SmartPlanner.exe.config"
    assert cfg_path.is_file()

    tree = ET.parse(cfg_path)
    root = tree.getroot()
    assert root.tag == "configuration"
    lfrs = root.find("./runtime/loadFromRemoteSources")
    assert lfrs is not None
    assert lfrs.attrib.get("enabled") == "true"

    internal = tmp_path / "_internal"
    (internal / "pythonnet" / "runtime").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="Python.Runtime.dll"):
        build_script._verify_onedir_runtime_assets(fake_exe)

    (internal / "pythonnet" / "runtime" / "Python.Runtime.dll").write_bytes(b"dll")
    (internal / "clr_loader" / "ffi" / "dlls" / "amd64").mkdir(parents=True)
    (internal / "clr_loader" / "ffi" / "dlls" / "amd64" / "ClrLoader.dll").write_bytes(b"dll")
    (internal / "webview" / "lib").mkdir(parents=True)
    (internal / "webview" / "lib" / "Microsoft.Web.WebView2.Core.dll").write_bytes(b"dll")

    build_script._verify_onedir_runtime_assets(fake_exe)


def test_unblock_windows_runtime_dlls_removes_zone_identifier(tmp_path: Path) -> None:
    """unblock_windows_runtime_dlls supprime le flux Zone.Identifier sur les DLLs pythonnet/clr_loader/webview."""
    dll_paths = [
        tmp_path / "pythonnet" / "runtime" / "Python.Runtime.dll",
        tmp_path / "clr_loader" / "ffi" / "dlls" / "amd64" / "ClrLoader.dll",
        tmp_path / "webview" / "lib" / "Microsoft.Web.WebView2.Core.dll",
    ]
    for p in dll_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"dummy-dll")

    if sys.platform == "win32":
        for p in dll_paths:
            Path(f"{p}:Zone.Identifier").write_text("[ZoneTransfer]\r\nZoneId=3\r\n", encoding="utf-8")

        removed = unblock_windows_runtime_dlls(base_dir=tmp_path)
        assert removed == len(dll_paths)
        # Deuxième appel idempotent : aucun flux restant
        assert unblock_windows_runtime_dlls(base_dir=tmp_path) == 0
    else:
        removed_calls: list[str] = []
        with (
            patch("src.main.sys.platform", "win32"),
            patch("src.main.os.remove", side_effect=lambda path: removed_calls.append(str(path))),
        ):
            removed = unblock_windows_runtime_dlls(base_dir=tmp_path)
        assert removed == len(dll_paths)
        assert all(call.endswith(":Zone.Identifier") for call in removed_calls)
