"""Gestion centralisée des chemins, ressources PyInstaller et journaux.

Ce module garantit un fonctionnement identique :
- en développement local (`python -m src.main`),
- une fois compilé en exécutable Windows `--onefile --windowed` (`sys._MEIPASS`).

Les données persistantes (config.json, token.json, cache .ics, logs) sont
toujours stockées dans `%LOCALAPPDATA%\\SmartPlanner` afin de ne jamais
écrire dans le répertoire de l'exécutable.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import unicodedata
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "SmartPlanner"
DATA_DIR_ENV_VAR = "SMARTPLANNER_DATA_DIR"
PROFILE_ENV_VAR = "SMARTPLANNER_PROFILE"
LOCAL_PROFILE_FILENAME = "profile.local.json"
LAST_PROFILE_FILENAME = "last_profile.json"
DEFAULT_GEMINI_ENV_VAR = "DEFAULT_GEMINI_API_KEY"
FALLBACK_GEMINI_ENV_VAR = "GEMINI_API_KEY"
DEFAULT_TASKS_API_TOKEN_ENV_VAR = "SMARTPLANNER_TASKS_API_TOKEN"
FALLBACK_TASKS_API_TOKEN_ENV_VAR = "TASKS_API_TOKEN"
AI_PROXY_URL_ENV_VAR = "SMARTPLANNER_AI_PROXY_URL"
_PROFILE_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_MULTI_DASH_RE = re.compile(r"-{2,}")
MAX_PROFILE_ID_LENGTH = 48


def normalize_profile_id(raw: str | None) -> str:
    """Normalise un identifiant de profil local en slug sûr (`default`, `alex`, `travail`, etc.)."""
    text = unicodedata.normalize("NFKD", str(raw or "").strip())
    ascii_text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    ascii_text = ascii_text.replace(" ", "-")
    cleaned = _PROFILE_SLUG_RE.sub("", ascii_text)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip("-_")
    if len(cleaned) > MAX_PROFILE_ID_LENGTH:
        cleaned = cleaned[:MAX_PROFILE_ID_LENGTH].rstrip("-_")
    if not cleaned or cleaned == "default":
        return "default"
    return cleaned


def get_root_data_dir(override: Path | None = None, *, create: bool = True) -> Path:
    """Retourne le dossier racine des données SmartPlanner (`%LOCALAPPDATA%\\SmartPlanner`).

    Si `override` pointe vers un sous-dossier `profiles/<id>`, remonte automatiquement au parent.
    """
    if override is not None:
        base = Path(override)
        if base.parent.name == "profiles":
            base = base.parent.parent
    elif env_override := os.environ.get(DATA_DIR_ENV_VAR, "").strip():
        base = Path(env_override)
        if base.parent.name == "profiles":
            base = base.parent.parent
    else:
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            base = Path(local_app_data) / APP_NAME
        else:
            base = Path.home() / "AppData" / "Local" / APP_NAME

    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def get_profiles_dir(root_dir: Path | None = None, *, create: bool = False) -> Path:
    """Retourne le dossier contenant les profils locaux (`<root>\\profiles`)."""
    profiles_dir = get_root_data_dir(root_dir, create=create) / "profiles"
    if create:
        profiles_dir.mkdir(parents=True, exist_ok=True)
    return profiles_dir


def _is_configured_legacy_config(raw: dict[str, object]) -> bool:
    """Indique si un `config.json` racine legacy contient un vrai profil utilisateur configuré."""
    if not isinstance(raw, dict):
        return False
    if raw.get("onboarding_completed"):
        return True
    if str(raw.get("profile_label") or "").strip():
        return True
    identity = raw.get("user_identity")
    if isinstance(identity, dict) and str(identity.get("first_name") or "").strip():
        return True
    transport = raw.get("transport")
    if isinstance(transport, dict) and (
        str(transport.get("home_address") or "").strip()
        or str(transport.get("home_city") or "").strip()
    ):
        return True
    if str(raw.get("ics_url") or "").strip():
        return True
    if raw.get("todo_tasks") or raw.get("dynamic_rules") or raw.get("recurring_dynamic_events"):
        return True
    return False


def _read_profile_summary(profile_id: str, profile_dir: Path, *, is_legacy_root: bool = False) -> dict[str, object]:
    """Lit les métadonnées d'affichage d'un profil depuis son `config.json`."""
    config_file = profile_dir / "config.json"
    raw: dict[str, object] = {}
    if config_file.is_file():
        try:
            loaded = json.loads(config_file.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            raw = {}

    identity = raw.get("user_identity") if isinstance(raw.get("user_identity"), dict) else {}
    transport = raw.get("transport") if isinstance(raw.get("transport"), dict) else {}

    label = (
        str(raw.get("profile_label") or "").strip()
        or str(identity.get("first_name") or "").strip()
        or ("Profil principal" if is_legacy_root else profile_id.replace("-", " ").replace("_", " ").title())
    )
    city = str(transport.get("home_city") or "").strip()
    address = str(transport.get("home_address") or "").strip()
    school = str(raw.get("school_or_workplace") or "").strip()

    subtitle_parts = [part for part in (city or address, school) if part]
    subtitle = " · ".join(subtitle_parts) if subtitle_parts else "Profil local"

    return {
        "id": profile_id,
        "label": label,
        "subtitle": subtitle,
        "city": city,
        "address": address,
        "school_or_workplace": school,
        "is_legacy_root": is_legacy_root,
    }


def discover_profiles(root_dir: Path | None = None) -> list[dict[str, object]]:
    """Découvre dynamiquement tous les profils existants dans `<root>/profiles/*` (+ racine legacy si configurée)."""
    base = get_root_data_dir(root_dir, create=False)
    discovered: list[dict[str, object]] = []
    seen_ids: set[str] = set()

    profiles_dir = base / "profiles"
    if profiles_dir.is_dir():
        for entry in sorted(profiles_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir():
                continue
            if not (entry / "config.json").is_file() and not (entry / LOCAL_PROFILE_FILENAME).is_file():
                continue
            pid = normalize_profile_id(entry.name)
            if pid == "default" or pid in seen_ids:
                continue
            seen_ids.add(pid)
            discovered.append(_read_profile_summary(pid, entry, is_legacy_root=False))

    # Rétrocompatibilité : si un profil legacy existe à la racine (`<root>/config.json`) et est configuré, le conserver accessible
    legacy_config = base / "config.json"
    if legacy_config.is_file():
        try:
            raw = json.loads(legacy_config.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        if isinstance(raw, dict) and _is_configured_legacy_config(raw):
            discovered.append(_read_profile_summary("default", base, is_legacy_root=True))

    return discovered


def get_last_profile_id(root_dir: Path | None = None) -> str | None:
    """Lit le dernier identifiant de profil utilisé depuis `<root>/last_profile.json`."""
    path = get_root_data_dir(root_dir, create=False) / LAST_PROFILE_FILENAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            raw = str(data.get("last_profile_id") or "").strip()
            return normalize_profile_id(raw) if raw else None
    except (OSError, json.JSONDecodeError):
        return None
    return None


def set_last_profile_id(profile_id: str | None, root_dir: Path | None = None) -> None:
    """Enregistre le dernier profil actif dans `<root>/last_profile.json`."""
    base = get_root_data_dir(root_dir, create=True)
    path = base / LAST_PROFILE_FILENAME
    cleaned = normalize_profile_id(profile_id) if profile_id else ""
    try:
        if not cleaned:
            if path.is_file():
                path.unlink()
            return
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"last_profile_id": cleaned}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def resolve_local_profile_id(
    *,
    project_root: Path | None = None,
    env_path: Path | None = None,
    root_dir: Path | None = None,
) -> str | None:
    """Résout le profil local actif (variable d'env, `profile.local.json`, `.env`, `last_profile.json` ou premier profil découvert).

    Retourne `None` s'il n'existe encore aucun profil sur la machine (premier lancement).
    """
    env_val = os.environ.get(PROFILE_ENV_VAR, "").strip()
    if env_val:
        return normalize_profile_id(env_val)

    candidates: list[Path] = []
    if project_root is not None:
        candidates.append(Path(project_root) / LOCAL_PROFILE_FILENAME)
    else:
        if is_frozen():
            candidates.append(Path(sys.executable).resolve().parent / LOCAL_PROFILE_FILENAME)
        else:
            candidates.append(Path(__file__).resolve().parent.parent / LOCAL_PROFILE_FILENAME)

    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    raw_prof = data.get("profile") or data.get("profile_id") or ""
                    if str(raw_prof).strip():
                        return normalize_profile_id(str(raw_prof))
                elif isinstance(data, str) and data.strip():
                    return normalize_profile_id(data)
            except (OSError, json.JSONDecodeError):
                pass

    bundled_env = load_bundled_env(env_path=env_path)
    if env_prof := bundled_env.get(PROFILE_ENV_VAR, "").strip():
        return normalize_profile_id(env_prof)

    existing = discover_profiles(root_dir=root_dir)
    if existing:
        existing_ids = {str(p["id"]) for p in existing}
        last_id = get_last_profile_id(root_dir=root_dir)
        if last_id and last_id in existing_ids:
            return last_id
        return str(existing[0]["id"])

    return None


def is_frozen() -> bool:
    """Indique si l'application tourne depuis un binaire PyInstaller."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_bundle_dir() -> Path:
    """Retourne le répertoire des ressources en lecture seule.

    - En mode compilé PyInstaller : `sys._MEIPASS`.
    - En développement : racine du projet (`smart-planner/`).
    """
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def get_resource_path(*parts: str | Path) -> Path:
    """Résout un chemin vers une ressource embarquée (assets, credentials.json, .env)."""
    return get_bundle_dir().joinpath(*parts)


def get_app_data_dir(
    override: Path | None = None,
    *,
    profile: str | None = None,
) -> Path:
    """Retourne et crée le dossier de données utilisateur persistantes.

    Priorité :
    1. Argument explicite `override` (utile pour les tests unitaires).
    2. Variable d'environnement `SMARTPLANNER_DATA_DIR`.
    3. `%LOCALAPPDATA%\\SmartPlanner` sous Windows (ou repli utilisateur),
       isolé dans `profiles/<profile>` lorsqu'un profil nommé est actif.
    """
    if override is not None:
        base_dir = Path(override)
    elif env_override := os.environ.get(DATA_DIR_ENV_VAR, "").strip():
        base_dir = Path(env_override)
    else:
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            base_dir = Path(local_app_data) / APP_NAME
        else:
            base_dir = Path.home() / "AppData" / "Local" / APP_NAME

        active_profile = normalize_profile_id(
            profile if profile is not None else os.environ.get(PROFILE_ENV_VAR, "")
        )
        if active_profile != "default":
            base_dir = base_dir / "profiles" / active_profile

    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir


def get_config_path(data_dir: Path | None = None) -> Path:
    """Chemin vers `%LOCALAPPDATA%\\SmartPlanner\\config.json`."""
    return get_app_data_dir(data_dir) / "config.json"


def get_token_path(data_dir: Path | None = None) -> Path:
    """Chemin vers `%LOCALAPPDATA%\\SmartPlanner\\token.json`."""
    return get_app_data_dir(data_dir) / "token.json"


def get_cache_dir(data_dir: Path | None = None) -> Path:
    """Dossier de cache local (`%LOCALAPPDATA%\\SmartPlanner\\cache`)."""
    cache_dir = get_app_data_dir(data_dir) / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def get_ics_cache_path(data_dir: Path | None = None) -> Path:
    """Fichier de cache local pour le dernier emploi du temps `.ics` téléchargé."""
    return get_cache_dir(data_dir) / "timetable.ics"


def get_browser_profile_dir(data_dir: Path | None = None) -> Path:
    """Dossier de profil navigateur persistant Playwright (`%LOCALAPPDATA%\\SmartPlanner\\browser_profile`)."""
    profile_dir = get_app_data_dir(data_dir) / "browser_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    return profile_dir


def get_edt_watch_dirs(override_dirs: list[Path] | None = None) -> list[Path]:
    """Retourne les dossiers `EDT` surveillés pour l'auto-import `.ics` (projet `EDT/` et `~/EDT`)."""
    if override_dirs is not None:
        return [Path(d) for d in override_dirs]

    candidates: list[Path] = []
    if is_frozen():
        candidates.append(Path(sys.executable).resolve().parent / "EDT")
    else:
        candidates.append(Path(__file__).resolve().parent.parent / "EDT")
    candidates.append(Path.home() / "EDT")

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path.resolve()) if path.exists() else str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def get_logs_dir(data_dir: Path | None = None) -> Path:
    """Dossier des journaux (`%LOCALAPPDATA%\\SmartPlanner\\logs`)."""
    logs_dir = get_app_data_dir(data_dir) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir


def get_log_file_path(data_dir: Path | None = None) -> Path:
    """Fichier principal de journalisation rotative."""
    return get_logs_dir(data_dir) / "smartplanner.log"


def get_credentials_search_paths(data_dir: Path | None = None) -> list[Path]:
    """Retourne les chemins vérifiés pour `credentials.json` par ordre de priorité.

    Ordre de recherche :
    1. Dossier de données actif (ex. `%LOCALAPPDATA%\\SmartPlanner\\profiles\\<profil>\\credentials.json`)
    2. Dossier racine partagé `%LOCALAPPDATA%\\SmartPlanner\\credentials.json` (fallback pour profils isolés)
    3. Ressource embarquée / racine du projet (`sys._MEIPASS/credentials.json` ou `<repo>/credentials.json`)
    """
    active_dir = get_app_data_dir(data_dir)
    raw_candidates: list[Path] = [active_dir / "credentials.json"]

    # Fallback dossier racine partagé lorsque le profil est isolé sous `profiles/<id>`
    if active_dir.parent.name == "profiles":
        raw_candidates.append(active_dir.parent.parent / "credentials.json")

    if data_dir is None:
        raw_candidates.append(get_app_data_dir(None, profile="default") / "credentials.json")

    raw_candidates.append(get_resource_path("credentials.json"))

    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in raw_candidates:
        key = str(candidate).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(candidate)
    return deduped


def get_credentials_path(data_dir: Path | None = None) -> Path | None:
    """Localise `credentials.json` (OAuth 2.0 Desktop App) avec repli partagé pour profils isolés."""
    for candidate in get_credentials_search_paths(data_dir):
        if candidate.is_file():
            return candidate
    return None


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse un fichier `.env` simple sans dépendance externe.

    Supporte les commentaires `#`, le préfixe `export `, les guillemets simples
    ou doubles et le BOM UTF-8.
    """
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    try:
        content = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if value and value[0] in ("'", '"'):
            quote = value[0]
            closing_idx = value.find(quote, 1)
            if closing_idx != -1:
                value = value[1:closing_idx]
            else:
                value = value[1:]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()

        values[key] = value

    return values


def load_bundled_env(env_path: Path | None = None) -> dict[str, str]:
    """Charge les variables du fichier `.env` embarqué ou à la racine du projet."""
    target = env_path if env_path is not None else get_resource_path(".env")
    return parse_env_file(target)


def _load_embedded_gemini_api_key() -> str:
    """Lit la clé API Gemini injectée au build dans `src/_embedded_secrets.py` (désactivé sur `universal`)."""
    from src.version import APP_VERSION, is_universal_version

    if is_universal_version(APP_VERSION):
        return ""
    try:
        from src import _embedded_secrets  # type: ignore[import-not-found]
    except ImportError:
        return ""
    raw = getattr(_embedded_secrets, "DEFAULT_GEMINI_API_KEY", "")
    return str(raw).strip() if raw else ""


def get_default_gemini_api_key(env_path: Path | None = None) -> str:
    """Récupère la clé API Gemini par défaut (environnement, `.env` ou secret embarqué au build).

    Ordre de priorité :
    1. Variable d'environnement `DEFAULT_GEMINI_API_KEY`
    2. `DEFAULT_GEMINI_API_KEY` dans le fichier `.env` (racine projet ou `sys._MEIPASS`)
    3. `DEFAULT_GEMINI_API_KEY` dans `src/_embedded_secrets.py` (généré par `build.py`
       pour les binaires PyInstaller ; ignoré si `env_path` explicite est fourni)
    4. Variable d'environnement `GEMINI_API_KEY`
    5. `GEMINI_API_KEY` dans le fichier `.env`
    """
    bundled_env = load_bundled_env(env_path=env_path)
    embedded_key = "" if env_path is not None else _load_embedded_gemini_api_key()

    candidates = (
        os.environ.get(DEFAULT_GEMINI_ENV_VAR, ""),
        bundled_env.get(DEFAULT_GEMINI_ENV_VAR, ""),
        embedded_key,
        os.environ.get(FALLBACK_GEMINI_ENV_VAR, ""),
        bundled_env.get(FALLBACK_GEMINI_ENV_VAR, ""),
    )
    for candidate in candidates:
        cleaned = candidate.strip()
        if cleaned:
            return cleaned
    return ""


def _load_embedded_tasks_api_token() -> str:
    """Lit le token Bearer de l'API tâches injecté au build dans `src/_embedded_secrets.py` (si présent)."""
    try:
        from src import _embedded_secrets  # type: ignore[import-not-found]
    except ImportError:
        return ""
    raw = getattr(_embedded_secrets, "DEFAULT_TASKS_API_TOKEN", "")
    return str(raw).strip() if raw else ""


def get_default_tasks_api_token(env_path: Path | None = None) -> str:
    """Récupère le token Bearer par défaut de l'API tâches (env, `.env` ou secret embarqué au build)."""
    bundled_env = load_bundled_env(env_path=env_path)
    embedded_token = "" if env_path is not None else _load_embedded_tasks_api_token()

    candidates = (
        os.environ.get(DEFAULT_TASKS_API_TOKEN_ENV_VAR, ""),
        bundled_env.get(DEFAULT_TASKS_API_TOKEN_ENV_VAR, ""),
        embedded_token,
        os.environ.get(FALLBACK_TASKS_API_TOKEN_ENV_VAR, ""),
        bundled_env.get(FALLBACK_TASKS_API_TOKEN_ENV_VAR, ""),
    )
    for candidate in candidates:
        cleaned = candidate.strip()
        if cleaned:
            return cleaned
    return ""


def get_default_ai_proxy_url(env_path: Path | None = None) -> str:
    """Récupère l'URL de proxy IA optionnelle depuis l'environnement ou `.env`."""
    bundled_env = load_bundled_env(env_path=env_path)
    for candidate in (
        os.environ.get(AI_PROXY_URL_ENV_VAR, ""),
        bundled_env.get(AI_PROXY_URL_ENV_VAR, ""),
    ):
        cleaned = str(candidate or "").strip().rstrip("/")
        if cleaned:
            if "://" not in cleaned:
                cleaned = f"https://{cleaned}"
            return cleaned
    return ""


def release_logging_handlers_for_dir(
    target_dir: Path,
    *,
    fallback_data_dir: Path | None = None,
) -> int:
    """Ferme et détache tout `FileHandler` pointant dans `target_dir` (évite `WinError 32` à la suppression).

    Si `fallback_data_dir` est fourni et qu'au moins un handler a été fermé, rattache un nouveau
    `RotatingFileHandler` dans `fallback_data_dir/logs/smartplanner.log` afin de préserver les logs.
    """
    try:
        resolved_target = Path(target_dir).resolve()
    except OSError:
        resolved_target = Path(target_dir)

    closed = 0
    saved_level = logging.INFO
    saved_formatter: logging.Formatter | None = None

    for logger_name in ("smartplanner", ""):
        lg = logging.getLogger(logger_name)
        for handler in list(lg.handlers):
            if not isinstance(handler, logging.FileHandler):
                continue
            base_file = getattr(handler, "baseFilename", "")
            if not base_file:
                continue
            try:
                handler_path = Path(base_file).resolve()
            except OSError:
                handler_path = Path(base_file)
            if handler_path == resolved_target or resolved_target in handler_path.parents:
                saved_level = handler.level or saved_level
                if saved_formatter is None:
                    saved_formatter = handler.formatter
                try:
                    handler.flush()
                except Exception:
                    pass
                try:
                    handler.close()
                except Exception:
                    pass
                lg.removeHandler(handler)
                closed += 1

    if closed > 0 and fallback_data_dir is not None:
        sp_logger = logging.getLogger("smartplanner")
        has_file_handler = any(isinstance(h, logging.FileHandler) for h in sp_logger.handlers)
        if not has_file_handler:
            try:
                fallback_log = get_log_file_path(fallback_data_dir)
                new_handler = RotatingFileHandler(
                    filename=fallback_log,
                    maxBytes=1_048_576,
                    backupCount=3,
                    encoding="utf-8",
                )
                new_handler.setLevel(saved_level)
                new_handler.setFormatter(
                    saved_formatter
                    or logging.Formatter(
                        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S",
                    )
                )
                sp_logger.addHandler(new_handler)
            except OSError:
                pass

    return closed


def setup_logging(
    level: int = logging.INFO,
    data_dir: Path | None = None,
) -> logging.Logger:
    """Configure la journalisation rotative dans `%LOCALAPPDATA%\\SmartPlanner\\logs`.

    Idempotent : n'ajoute pas de handlers en double si appelée plusieurs fois.
    """
    logger = logging.getLogger("smartplanner")
    logger.setLevel(level)

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        filename=get_log_file_path(data_dir),
        maxBytes=1_048_576,  # 1 Mo
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if not is_frozen() and sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

    logger.propagate = False
    return logger
