"""Smoke test E2E du binaire Windows packagé (`dist/SmartPlanner/SmartPlanner.exe`).

Vérifie en bac à sable (`LOCALAPPDATA` temporaire) :
1. La présence et validité XML de `SmartPlanner.exe.config` (`loadFromRemoteSources enabled="true"`).
2. La résilience Mark-of-the-Web (MOTW) : pose un flux NTFS `Zone.Identifier` (`ZoneId=3`) sur les DLL `.NET`
   (`Python.Runtime.dll`, `ClrLoader.dll`, `Microsoft.Web.WebView2.Core.dll`) avant lancement et confirme
   que le binaire démarre sans crash et nettoie ces flux automatiquement.
3. L'absence de secrets ou de données personnelles dans les logs générés et dans les assets packagés.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_binary]

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DIST_DIR = ROOT_DIR / "dist" / "SmartPlanner"
EXE_PATH = DIST_DIR / "SmartPlanner.exe"
EXE_CONFIG_PATH = DIST_DIR / "SmartPlanner.exe.config"

_CRITICAL_DOTNET_DLL_NAMES = (
    "Python.Runtime.dll",
    "ClrLoader.dll",
    "Microsoft.Web.WebView2.Core.dll",
)

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google/Gemini API key", re.compile(r"AIza[0-9A-Za-z_\-]{20,}")),
    ("Bearer token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}")),
    ("Private key PEM", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("TryCloudflare quick tunnel", re.compile(r"trycloudflare\.com", re.IGNORECASE)),
    ("Personal homelab host", re.compile(r"pc-server-linux|tail246a93\.ts\.net", re.IGNORECASE)),
    ("OAuth secret/refresh token", re.compile(r'"(?:client_secret|refresh_token)"\s*:\s*"[^"]{8,}"')),
]

_ASSET_PERSONAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    *_SECRET_PATTERNS,
    ("Hardcoded Windows user path", re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.IGNORECASE)),
    ("Personal identifier in UI assets", re.compile(r"\b(?:matte|benard57|benard)\b", re.IGNORECASE)),
]

_SENSITIVE_ENV_VARS = (
    "SMARTPLANNER_DATA_DIR",
    "SMARTPLANNER_PROFILE",
    "GEMINI_API_KEY",
    "DEFAULT_GEMINI_API_KEY",
    "SMARTPLANNER_AI_PROXY_URL",
    "SMARTPLANNER_TASKS_API_TOKEN",
    "TASKS_API_TOKEN",
    "PROMPTS_API_URL",
    "PROMPTS_API_TOKEN",
    "SMARTPLANNER_UPDATE_MANIFEST_URL",
)


def _require_packaged_binary() -> Path:
    if sys.platform != "win32":
        pytest.skip("Smoke test binaire réservé à Windows (SmartPlanner.exe).")
    if not EXE_PATH.is_file():
        if os.environ.get("SMARTPLANNER_REQUIRE_BINARY", "").strip() == "1":
            pytest.fail(f"Binaire packagé introuvable (SMARTPLANNER_REQUIRE_BINARY=1) : {EXE_PATH}")
        pytest.skip(f"Binaire packagé absent ({EXE_PATH}) — lancez `python build.py` pour activer ce test.")
    return EXE_PATH


def _find_packaged_dotnet_dlls(dist_dir: Path) -> list[Path]:
    internal_dir = dist_dir / "_internal"
    found: list[Path] = []
    if not internal_dir.is_dir():
        return found
    for dll_name in _CRITICAL_DOTNET_DLL_NAMES:
        found.extend(internal_dir.rglob(dll_name))
    return sorted(set(found))


def _has_zone_identifier(path: Path) -> bool:
    ads_path = f"{path}:Zone.Identifier"
    try:
        with open(ads_path, "rb"):
            return True
    except OSError:
        return False


def _remove_zone_identifier(path: Path) -> None:
    try:
        os.remove(f"{path}:Zone.Identifier")
    except OSError:
        pass


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=8)
    except Exception:
        pass


def test_e2e_packaged_binary_config_and_assets_secret_scan() -> None:
    """Vérifie `SmartPlanner.exe.config` et l'absence de secrets/fichiers perso dans `dist/SmartPlanner`."""
    _require_packaged_binary()

    # 1. SmartPlanner.exe.config valide avec loadFromRemoteSources=true
    assert EXE_CONFIG_PATH.is_file(), f"Fichier manquant : {EXE_CONFIG_PATH}"
    tree = ET.parse(EXE_CONFIG_PATH)
    root = tree.getroot()
    assert root.tag == "configuration"
    lfrs = root.find("./runtime/loadFromRemoteSources")
    assert lfrs is not None and lfrs.attrib.get("enabled") == "true"

    # 2. Aucun fichier d'état ou secret développeur embarqué dans dist/SmartPlanner
    forbidden_filenames = {".env", "token.json", "profile.local.json", "last_profile.json"}
    found_forbidden = [
        str(p.relative_to(DIST_DIR))
        for p in DIST_DIR.rglob("*")
        if p.is_file() and p.name.lower() in forbidden_filenames
    ]
    assert found_forbidden == [], f"Fichiers sensibles embarqués dans dist/SmartPlanner : {found_forbidden}"

    # 3. Scan des assets UI web et de la config .NET contre secrets / données personnelles
    scan_files: list[Path] = [EXE_CONFIG_PATH]
    web_assets_dir = DIST_DIR / "_internal" / "src" / "ui" / "web"
    assert web_assets_dir.is_dir(), f"Assets web introuvables dans le bundle : {web_assets_dir}"
    for ext in ("*.html", "*.js", "*.css", "*.json"):
        scan_files.extend(web_assets_dir.rglob(ext))

    findings: list[str] = []
    for file_path in scan_files:
        text = file_path.read_text(encoding="utf-8", errors="ignore")
        rel = file_path.relative_to(DIST_DIR)
        for label, pattern in _ASSET_PERSONAL_PATTERNS:
            match = pattern.search(text)
            if match:
                findings.append(f"{rel}: {label} ({match.group(0)!r})")
    assert findings == [], "Secrets ou données perso détectés dans les assets packagés :\n" + "\n".join(findings)


def test_e2e_packaged_binary_sandbox_launch_with_motw_and_log_scan(tmp_path: Path) -> None:
    """Lance `SmartPlanner.exe` en sandbox `LOCALAPPDATA` après pose de MOTW sur les DLL `.NET`."""
    exe_path = _require_packaged_binary()
    dotnet_dlls = _find_packaged_dotnet_dlls(DIST_DIR)
    assert len(dotnet_dlls) >= 3, f"DLLs .NET attendues introuvables dans {DIST_DIR}: {dotnet_dlls}"

    sandbox_localappdata = tmp_path / "localappdata"
    sandbox_localappdata.mkdir(parents=True, exist_ok=True)
    expected_log = sandbox_localappdata / "SmartPlanner" / "logs" / "smartplanner.log"

    env = os.environ.copy()
    for var in _SENSITIVE_ENV_VARS:
        env.pop(var, None)
    env["LOCALAPPDATA"] = str(sandbox_localappdata)

    # Pose un flux Zone.Identifier (MOTW = zone Internet 3) sur chaque DLL .NET avant le lancement
    for dll in dotnet_dlls:
        Path(f"{dll}:Zone.Identifier").write_text("[ZoneTransfer]\r\nZoneId=3\r\n", encoding="utf-8")
        assert _has_zone_identifier(dll), f"Impossible de poser Zone.Identifier sur {dll}"

    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            [str(exe_path)],
            cwd=str(DIST_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Attend jusqu'à 12s le démarrage effectif (création du log + suppression des Zone.Identifier)
        deadline = time.monotonic() + 12.0
        boot_logged = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if expected_log.is_file():
                log_preview = expected_log.read_text(encoding="utf-8", errors="ignore")
                if "Démarrage de SmartPlanner" in log_preview:
                    boot_logged = True
                    # Laisse encore 1.5s pour détecter un éventuel crash tardif WebView2/CLR
                    time.sleep(1.5)
                    break
            time.sleep(0.25)

        exit_code = proc.poll()
        still_running = exit_code is None
        _terminate_process_tree(proc)

        # Vérifie que le binaire n'a pas crashé au lancement
        assert still_running, (
            f"SmartPlanner.exe s'est terminé prématurément (code={exit_code}). "
            f"Log: {expected_log.read_text(encoding='utf-8', errors='ignore') if expected_log.is_file() else '<absent>'}"
        )
        assert boot_logged, f"Le log de démarrage sandbox n'a pas été écrit dans {expected_log}"

        # Vérifie que SmartPlanner.exe a bien nettoyé tous les flux Zone.Identifier des DLL .NET
        remaining_motw = [str(dll.relative_to(DIST_DIR)) for dll in dotnet_dlls if _has_zone_identifier(dll)]
        assert remaining_motw == [], f"Flux Zone.Identifier non nettoyés au démarrage : {remaining_motw}"

        # Vérifie l'absence d'erreurs fatales et de secrets dans les logs produits
        log_files = list((sandbox_localappdata / "SmartPlanner" / "logs").glob("*.log*"))
        assert log_files, "Aucun fichier log trouvé dans le sandbox LOCALAPPDATA."
        combined_logs = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in log_files)

        for fatal_marker in ("Traceback (most recent call last)", "FileLoadException", "BadImageFormatException", "WinError 32"):
            assert fatal_marker not in combined_logs, f"Erreur fatale détectée dans les logs : {fatal_marker}"

        secret_hits: list[str] = []
        for label, pattern in _SECRET_PATTERNS:
            match = pattern.search(combined_logs)
            if match:
                secret_hits.append(f"{label} ({match.group(0)!r})")
        assert secret_hits == [], f"Secrets détectés dans les logs sandbox : {secret_hits}"
    finally:
        if proc is not None:
            _terminate_process_tree(proc)
        for dll in dotnet_dlls:
            _remove_zone_identifier(dll)
