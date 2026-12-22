"""Mise à jour OTA légère et sûre pour SmartPlanner (Windows).

Fonctionnalités :
1. Vérification d'un manifeste JSON distant (`latest.json`) contenant :
   `{"version": "0.2.0", "url": "https://...", "sha256": "...", "notes": "..."}`.
2. Téléchargement dans un dossier temporaire avec suivi de progression.
3. Vérification stricte de l'empreinte SHA-256 (suppression immédiate si écart).
4. Sauvegarde de secours du binaire courant et génération d'un script Windows
   (`apply_update.cmd`) qui attend la fermeture du PID courant, remplace
   uniquement les binaires (sans jamais toucher aux données/profils dans
   `%LOCALAPPDATA%\\SmartPlanner`) puis relance l'application.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from src.paths import is_frozen
from src.version import (
    APP_VERSION,
    DEFAULT_UPDATE_MANIFEST_URL,
    UPDATE_MANIFEST_ENV_VAR,
    is_newer_version,
    normalize_version,
    parse_version,
)

logger = logging.getLogger("smartplanner.updater")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DOWNLOAD_CHUNK_SIZE = 64 * 1024  # 64 Ko
_USER_AGENT = f"SmartPlanner-Updater/{APP_VERSION}"

# Éléments strictement exclus lors d'un remplacement d'archive `.zip` (mode onedir)
EXCLUDED_USER_FILES = (
    "config.json",
    "token.json",
    "profile.local.json",
    "credentials.json",
    ".env",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite",
    "*.sqlite3",
)
EXCLUDED_USER_DIRS = ("cache", "logs", "browser_profile", "EDT", "profiles")


class UpdateError(RuntimeError):
    """Erreur métier/réseau propre lors d'une opération de mise à jour OTA."""


@dataclass(frozen=True)
class UpdateManifest:
    """Représentation validée d'un manifeste distant `latest.json`."""

    version: str
    url: str
    sha256: str
    notes: str = ""

    @property
    def is_zip(self) -> bool:
        path = urlparse(self.url).path.lower()
        return path.endswith(".zip")

    @property
    def filename(self) -> str:
        name = Path(urlparse(self.url).path).name
        if name:
            return name
        return f"SmartPlanner-{self.version}.{'zip' if self.is_zip else 'exe'}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "url": self.url,
            "sha256": self.sha256,
            "notes": self.notes,
        }


def resolve_manifest_url(configured_url: str | None = None) -> str:
    """Résout l'URL du manifeste OTA (argument > env > défaut GitHub Releases)."""
    for candidate in (
        configured_url or "",
        os.environ.get(UPDATE_MANIFEST_ENV_VAR, ""),
        DEFAULT_UPDATE_MANIFEST_URL,
    ):
        cleaned = str(candidate).strip()
        if cleaned:
            return cleaned
    return DEFAULT_UPDATE_MANIFEST_URL


def _validate_http_url(url: str) -> str:
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise UpdateError(f"URL de mise à jour invalide : {cleaned!r}")
    return cleaned


def validate_manifest(payload: Any) -> UpdateManifest:
    """Valide le contenu JSON du manifeste distant `latest.json`."""
    if not isinstance(payload, dict):
        raise UpdateError("Le manifeste de mise à jour est invalide (objet JSON attendu).")

    raw_version = str(payload.get("version") or "").strip()
    try:
        parse_version(raw_version)
    except ValueError as exc:
        raise UpdateError(f"Version invalide dans le manifeste : {raw_version!r}.") from exc
    version = normalize_version(raw_version)

    url = _validate_http_url(str(payload.get("url") or ""))

    sha256 = str(payload.get("sha256") or "").strip().lower()
    if not _SHA256_RE.match(sha256):
        raise UpdateError("Empreinte SHA-256 manquante ou invalide dans le manifeste.")

    notes = str(payload.get("notes") or "").strip()
    return UpdateManifest(version=version, url=url, sha256=sha256, notes=notes)


def compute_sha256(file_path: Path) -> str:
    """Calcule l'empreinte SHA-256 hexadécimale (minuscules) d'un fichier."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _friendly_network_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return "Aucune release publiée pour le moment (fichier latest.json introuvable)."
        return f"Le serveur de mise à jour a répondu avec l'erreur HTTP {exc.code}."
    if isinstance(exc, urllib.error.URLError):
        return "Impossible de contacter le serveur de mise à jour. Vérifie ta connexion Internet."
    if isinstance(exc, TimeoutError):
        return "Le serveur de mise à jour met trop de temps à répondre. Réessaie plus tard."
    return f"Erreur réseau lors de la vérification : {exc}"


def check_for_update(
    *,
    current_version: str | None = None,
    manifest_url: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Vérifie si une version plus récente est disponible via le manifeste JSON distant."""
    current = normalize_version(current_version or APP_VERSION)
    url = resolve_manifest_url(manifest_url)
    if not url:
        return {
            "status": "error",
            "current_version": current,
            "latest_version": "",
            "manifest_url": "",
            "notes": "",
            "url": "",
            "sha256": "",
            "error": (
                "Aucune source OTA configurée pour ce build universal. "
                "Renseigne une URL de manifeste latest.json (canal universal) dans Réglages → Avancé → Mises à jour."
            ),
        }

    try:
        validated_url = _validate_http_url(url)
        req = urllib.request.Request(
            validated_url,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read(2 * 1024 * 1024)  # Garde-fou 2 Mo
        payload = json.loads(raw_bytes.decode("utf-8-sig"))
        manifest = validate_manifest(payload)
    except UpdateError as exc:
        return {
            "status": "error",
            "current_version": current,
            "latest_version": "",
            "manifest_url": url,
            "notes": "",
            "url": "",
            "sha256": "",
            "error": str(exc),
        }
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {
            "status": "error",
            "current_version": current,
            "latest_version": "",
            "manifest_url": url,
            "notes": "",
            "url": "",
            "sha256": "",
            "error": "Le manifeste de mise à jour reçu n'est pas un JSON valide.",
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("Échec de vérification OTA (%s) : %s", url, exc)
        return {
            "status": "error",
            "current_version": current,
            "latest_version": "",
            "manifest_url": url,
            "notes": "",
            "url": "",
            "sha256": "",
            "error": _friendly_network_error(exc),
        }

    if is_newer_version(manifest.version, current):
        return {
            "status": "update_available",
            "current_version": current,
            "latest_version": manifest.version,
            "manifest_url": url,
            "notes": manifest.notes,
            "url": manifest.url,
            "sha256": manifest.sha256,
            "error": "",
        }

    return {
        "status": "up_to_date",
        "current_version": current,
        "latest_version": manifest.version,
        "manifest_url": url,
        "notes": manifest.notes,
        "url": "",
        "sha256": "",
        "error": "",
    }


def download_update(
    manifest: UpdateManifest,
    *,
    dest_dir: Path | None = None,
    progress_callback: Callable[[int, int, int], None] | None = None,
    timeout: float = 60.0,
) -> Path:
    """Télécharge la mise à jour dans un dossier temporaire et vérifie son SHA-256."""
    target_dir = Path(dest_dir) if dest_dir is not None else Path(tempfile.mkdtemp(prefix="smartplanner_ota_"))
    target_dir.mkdir(parents=True, exist_ok=True)
    part_path = target_dir / f"{manifest.filename}.part"
    final_path = target_dir / manifest.filename

    digest = hashlib.sha256()
    downloaded = 0
    total = 0

    try:
        req = urllib.request.Request(
            _validate_http_url(manifest.url),
            headers={"User-Agent": _USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content_len = resp.headers.get("Content-Length")
            if content_len and content_len.strip().isdigit():
                total = int(content_len.strip())

            with open(part_path, "wb") as handle:
                while True:
                    chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if progress_callback is not None:
                        pct = int(min(100, (downloaded * 100) // total)) if total > 0 else 0
                        progress_callback(downloaded, total, pct)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if part_path.exists():
            part_path.unlink(missing_ok=True)
        raise UpdateError(_friendly_network_error(exc)) from exc

    actual_sha256 = digest.hexdigest().lower()
    if actual_sha256 != manifest.sha256.lower():
        if part_path.exists():
            part_path.unlink(missing_ok=True)
        raise UpdateError(
            "Le fichier téléchargé est corrompu (empreinte SHA-256 invalide). Mise à jour annulée."
        )

    if final_path.exists():
        final_path.unlink()
    os.replace(part_path, final_path)

    if progress_callback is not None:
        progress_callback(downloaded, max(total, downloaded), 100)
    return final_path


def _extract_update_zip(zip_path: Path, extract_dir: Path) -> Path:
    """Extrait l'archive ZIP de mise à jour et retourne le dossier racine contenant l'exe."""
    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            member_path = (extract_dir / member).resolve()
            if not str(member_path).startswith(str(extract_dir.resolve())):
                raise UpdateError("Archive de mise à jour invalide (chemin non sûr).")
        zf.extractall(extract_dir)

    # Si l'archive contient un unique sous-dossier (ex. `SmartPlanner/`), utiliser ce dossier
    entries = [p for p in extract_dir.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return extract_dir


def backup_current_binary(target_exe: Path, backup_dir: Path) -> Path | None:
    """Crée une sauvegarde de secours du binaire courant (sans toucher aux données utilisateur)."""
    if not target_exe.is_file():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"{target_exe.name}.bak"
    shutil.copy2(target_exe, backup_path)
    return backup_path


def build_windows_replace_script(
    *,
    pid: int,
    target_exe: Path,
    source_path: Path,
    is_zip: bool,
    backup_path: Path | None = None,
    relaunch: bool = True,
) -> str:
    """Génère le script batch Windows (`apply_update.cmd`) de remplacement sûr."""
    target_exe_str = str(target_exe.resolve())
    target_dir_str = str(target_exe.resolve().parent)
    source_str = str(source_path.resolve())

    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal EnableExtensions",
        f'set "APP_PID={int(pid)}"',
        f'set "TARGET_EXE={target_exe_str}"',
        f'set "TARGET_DIR={target_dir_str}"',
        f'set "UPDATE_SRC={source_str}"',
    ]
    if backup_path is not None:
        lines.append(f'set "BACKUP_EXE={backup_path.resolve()}"')

    lines += [
        "set /a TRIES=0",
        ":wait_exit",
        'tasklist /FI "PID eq %APP_PID%" /NH 2>nul | find "%APP_PID%" >nul',
        "if errorlevel 1 goto apply",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 60 goto apply",
        "timeout /t 1 /nobreak >nul",
        "goto wait_exit",
        "",
        ":apply",
        "timeout /t 1 /nobreak >nul",
    ]

    if is_zip:
        xf_args = " ".join(f'"{name}"' for name in EXCLUDED_USER_FILES)
        xd_args = " ".join(f'"{name}"' for name in EXCLUDED_USER_DIRS)
        lines += [
            f'robocopy "%UPDATE_SRC%" "%TARGET_DIR%" /E /IS /IT /R:5 /W:1 /XF {xf_args} /XD {xd_args} >nul',
            "if %ERRORLEVEL% GEQ 8 (",
            '  if defined BACKUP_EXE if exist "%BACKUP_EXE%" copy /Y "%BACKUP_EXE%" "%TARGET_EXE%" >nul',
            "  exit /b 1",
            ")",
        ]
    else:
        lines += [
            "set /a COPY_TRIES=0",
            ":copy_exe",
            'copy /Y "%UPDATE_SRC%" "%TARGET_EXE%" >nul',
            "if not errorlevel 1 goto relaunch",
            "set /a COPY_TRIES+=1",
            "if %COPY_TRIES% GEQ 10 (",
            '  if defined BACKUP_EXE if exist "%BACKUP_EXE%" copy /Y "%BACKUP_EXE%" "%TARGET_EXE%" >nul',
            "  exit /b 1",
            ")",
            "timeout /t 1 /nobreak >nul",
            "goto copy_exe",
        ]

    lines.append("")
    lines.append(":relaunch")
    if relaunch:
        lines.append('if exist "%TARGET_EXE%" start "" "%TARGET_EXE%"')
    lines.append("endlocal")
    lines.append('del "%~f0" >nul 2>&1')
    return "\r\n".join(lines) + "\r\n"


def prepare_windows_backup_and_script(
    downloaded_path: Path,
    *,
    target_exe: Path | None = None,
    pid: int | None = None,
    backup_dir: Path | None = None,
    relaunch: bool = True,
) -> tuple[Path, Path | None]:
    """Prépare le backup du binaire courant et le script `apply_update.cmd`."""
    resolved_exe = Path(target_exe) if target_exe is not None else Path(sys.executable)
    current_pid = os.getpid() if pid is None else int(pid)
    work_dir = downloaded_path.parent
    resolved_backup_dir = Path(backup_dir) if backup_dir is not None else (work_dir / "backup")

    backup_path = backup_current_binary(resolved_exe, resolved_backup_dir)
    is_zip = downloaded_path.suffix.lower() == ".zip"
    source_path = downloaded_path
    if is_zip:
        source_path = _extract_update_zip(downloaded_path, work_dir / "extracted")

    script_content = build_windows_replace_script(
        pid=current_pid,
        target_exe=resolved_exe,
        source_path=source_path,
        is_zip=is_zip,
        backup_path=backup_path,
        relaunch=relaunch,
    )
    script_path = work_dir / "apply_update.cmd"
    script_path.write_text(script_content, encoding="utf-8", newline="")
    return script_path, backup_path


def launch_replace_script(script_path: Path) -> None:
    """Lance le script de remplacement détaché sous Windows."""
    if sys.platform != "win32":
        raise UpdateError("L'application automatique de la mise à jour est réservée à Windows.")
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    ) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(script_path)],
        creationflags=creation_flags,
        close_fds=True,
    )


class UpdaterManager:
    """Gestionnaire thread-safe du cycle de vie OTA (vérification, téléchargement, application)."""

    def __init__(self, *, current_version: str | None = None, manifest_url: str | None = None) -> None:
        self._lock = threading.RLock()
        self._current_version = normalize_version(current_version or APP_VERSION)
        self._manifest_url = manifest_url
        self._manifest: UpdateManifest | None = None
        self._downloaded_path: Path | None = None
        self._worker: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "status": "idle",
            "current_version": self._current_version,
            "latest_version": "",
            "notes": "",
            "progress": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "error": "",
            "can_apply": is_frozen() and sys.platform == "win32",
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def check(self, *, manifest_url: str | None = None) -> dict[str, Any]:
        url = resolve_manifest_url(manifest_url if manifest_url is not None else self._manifest_url)
        with self._lock:
            self._state.update(
                {
                    "status": "checking",
                    "error": "",
                    "progress": 0,
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                }
            )

        result = check_for_update(current_version=self._current_version, manifest_url=url)
        with self._lock:
            status = result["status"]
            if status == "update_available":
                self._manifest = UpdateManifest(
                    version=result["latest_version"],
                    url=result["url"],
                    sha256=result["sha256"],
                    notes=result["notes"],
                )
                self._downloaded_path = None
            else:
                self._manifest = None
                self._downloaded_path = None

            self._state.update(
                {
                    "status": status,
                    "current_version": result["current_version"],
                    "latest_version": result["latest_version"],
                    "notes": result["notes"],
                    "error": result["error"],
                    "progress": 0,
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "manifest_url": url,
                }
            )
            return dict(self._state)

    def start_download(self) -> dict[str, Any]:
        with self._lock:
            if self._manifest is None:
                raise UpdateError("Aucune mise à jour disponible à télécharger.")
            if self._state.get("status") == "downloading":
                return dict(self._state)

            manifest = self._manifest
            self._state.update(
                {
                    "status": "downloading",
                    "progress": 0,
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "error": "",
                }
            )

        def _on_progress(downloaded: int, total: int, pct: int) -> None:
            with self._lock:
                self._state["downloaded_bytes"] = downloaded
                self._state["total_bytes"] = total
                self._state["progress"] = pct

        def _run() -> None:
            try:
                path = download_update(manifest, progress_callback=_on_progress)
                with self._lock:
                    self._downloaded_path = path
                    self._state.update(
                        {
                            "status": "ready_to_apply",
                            "progress": 100,
                            "error": "",
                        }
                    )
            except UpdateError as exc:
                with self._lock:
                    self._downloaded_path = None
                    self._state.update({"status": "error", "error": str(exc)})
            except Exception as exc:
                logger.exception("Erreur inattendue pendant le téléchargement OTA")
                with self._lock:
                    self._downloaded_path = None
                    self._state.update(
                        {
                            "status": "error",
                            "error": f"Échec du téléchargement : {exc}",
                        }
                    )

        worker = threading.Thread(target=_run, name="smartplanner-ota-download", daemon=True)
        with self._lock:
            self._worker = worker
        worker.start()
        return self.get_status()

    def apply_update(self, *, backup_dir: Path | None = None) -> dict[str, Any]:
        """Prépare le backup et lance le script Windows de remplacement différé."""
        with self._lock:
            if self._downloaded_path is None or not self._downloaded_path.is_file():
                raise UpdateError("Aucune mise à jour téléchargée prête à être installée.")
            if not is_frozen():
                raise UpdateError(
                    "Application automatique disponible uniquement depuis la version compilée SmartPlanner.exe."
                )
            downloaded = self._downloaded_path
            self._state["status"] = "applying"

        script_path, backup_path = prepare_windows_backup_and_script(
            downloaded,
            target_exe=Path(sys.executable),
            pid=os.getpid(),
            backup_dir=backup_dir,
            relaunch=True,
        )
        launch_replace_script(script_path)
        return {
            "status": "applying",
            "script_path": str(script_path),
            "backup_path": str(backup_path) if backup_path else "",
        }
