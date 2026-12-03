# -*- mode: python ; coding: utf-8 -*-
"""Spécification PyInstaller officielle pour SmartPlanner (pywebview --onefile --windowed)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT_DIR = Path(SPECPATH).resolve()

datas = [
    (str(ROOT_DIR / "assets"), "assets"),
    (str(ROOT_DIR / "src" / "ui" / "web"), "src/ui/web"),
]
binaries = []
hiddenimports = [
    "bottle",
    "proxy_tools",
    "webview",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "google_auth_oauthlib",
    "google_auth_oauthlib.flow",
    "google_auth_httplib2",
    "httplib2",
    "pydantic_core",
    "zoneinfo",
    "x_wr_timezone",
    "dateutil",
    "certifi",
    "truststore",
]

# Embarquer credentials.json dans sys._MEIPASS s'il est présent au moment du build
credentials_file = ROOT_DIR / "credentials.json"
if credentials_file.is_file():
    datas.append((str(credentials_file), "."))

# Inclure le module de secrets généré au build par build.py (ignoré par Git)
if (ROOT_DIR / "src" / "_embedded_secrets.py").is_file():
    hiddenimports.append("src._embedded_secrets")

# Collecte complète des paquets contenant des données / DLLs / sous-modules dynamiques
for pkg_name in (
    "webview",
    "pythonnet",
    "clr_loader",
    "googleapiclient",
    "google.auth",
    "google.genai",
    "pydantic",
    "icalendar",
    "recurring_ical_events",
    "tzdata",
):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg_name)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

block_cipher = None

a = Analysis(
    [str(ROOT_DIR / "src" / "main.py")],
    pathex=[str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "_pytest", "customtkinter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

icon_path = ROOT_DIR / "assets" / "icon.ico"

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="SmartPlanner",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # Désactivé pour limiter les faux positifs Windows Defender
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # --windowed : aucune fenêtre console Windows
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_path) if icon_path.is_file() else None,
)
