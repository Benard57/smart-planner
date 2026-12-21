"""Source de vérité unique pour la version de SmartPlanner et le manifeste OTA."""

from __future__ import annotations

import re

APP_VERSION = "0.2.0"
DEFAULT_UPDATE_MANIFEST_URL = (
    "https://github.com/Benard57/smart-planner/releases/latest/download/latest.json"
)
UPDATE_MANIFEST_ENV_VAR = "SMARTPLANNER_UPDATE_MANIFEST_URL"

_SEMVER_RE = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+].*)?\s*$", re.IGNORECASE)


def normalize_version(raw: str | None) -> str:
    """Normalise une chaîne de version (ex. `v1.2.3` -> `1.2.3`)."""
    cleaned = str(raw or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:].strip()
    return cleaned


def parse_version(raw: str | None) -> tuple[int, int, int]:
    """Convertit une version semver (`vX.Y.Z` ou `X.Y.Z`) en tuple `(major, minor, patch)`.

    Lève `ValueError` si la chaîne est vide ou invalide.
    """
    cleaned = str(raw or "").strip()
    match = _SEMVER_RE.match(cleaned)
    if not match:
        raise ValueError(f"Version invalide : {raw!r} (format attendu : X.Y.Z).")
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    patch = int(match.group(3) or 0)
    return (major, minor, patch)


def is_newer_version(candidate: str | None, current: str | None = None) -> bool:
    """Indique si `candidate` est strictement plus récente que `current` (défaut : `APP_VERSION`)."""
    ref = APP_VERSION if current is None else current
    return parse_version(candidate) > parse_version(ref)
