"""Gestion dynamique et neutre des profils locaux isolés pour SmartPlanner.

Chaque profil utilisateur est stocké dans `%LOCALAPPDATA%\\SmartPlanner\\profiles\\<id>\\`
(tout en assurant la rétrocompatibilité avec un éventuel `config.json` legacy à la racine).
Aucune donnée personnelle (prénom, ville, établissement, magasin local) n'est codée en dur.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from src.models import (
    AppConfig,
    ConstraintsConfig,
    DEFAULT_UI_THEME,
    PlaceLocation,
    ProfilePlaces,
    TransportConfig,
    UserIdentity,
    default_generic_stores,
)
from src.paths import (
    LOCAL_PROFILE_FILENAME,
    MAX_PROFILE_ID_LENGTH,
    discover_profiles,
    get_profiles_dir,
    get_root_data_dir,
    normalize_profile_id,
    release_logging_handlers_for_dir,
)


class ProfileDeletionError(RuntimeError):
    """Erreur explicite et lisible lors de l'impossibilité de supprimer un profil local."""


def get_available_profiles(root_dir: Path | None = None) -> list[dict[str, Any]]:
    """Retourne la liste dynamique des profils détectés localement sur la machine."""
    return discover_profiles(root_dir=root_dir)


def slugify_profile_name(name: str, existing_ids: set[str] | None = None) -> str:
    """Génère un identifiant de profil unique et sûr à partir d'un nom libre."""
    base = normalize_profile_id(name)
    if base == "default":
        base = "profil"
    taken = set(existing_ids or ())
    if base not in taken:
        return base
    suffix = 2
    while True:
        suffix_str = f"-{suffix}"
        max_base_len = max(1, MAX_PROFILE_ID_LENGTH - len(suffix_str))
        trimmed_base = base[:max_base_len].rstrip("-_") or "profil"
        candidate = f"{trimmed_base}{suffix_str}"
        if candidate not in taken:
            return candidate
        suffix += 1


def get_profile_dir(profile_id: str, root_dir: Path | None = None) -> Path:
    """Résout le dossier de données d'un profil (`<root>` pour `default` legacy, sinon `<root>/profiles/<id>`)."""
    norm = normalize_profile_id(profile_id)
    base = get_root_data_dir(root_dir, create=False)
    if norm == "default":
        return base
    return base / "profiles" / norm


def build_profile_config(
    profile_id: str | None = None,
    *,
    profile_label: str = "",
) -> AppConfig:
    """Construit une configuration initiale neutre et générique pour un profil."""
    norm = normalize_profile_id(profile_id)
    clean_label = str(profile_label or "").strip()
    return AppConfig(
        profile_id=norm,
        profile_label=clean_label,
        places=ProfilePlaces(),
        ui_theme=DEFAULT_UI_THEME,
        theme_preset=DEFAULT_UI_THEME,
        user_identity=UserIdentity(first_name=clean_label),
        constraints=ConstraintsConfig(),
        transport=TransportConfig(),
        favorite_stores=default_generic_stores(),
    )


def _coerce_place_location(
    raw_place: PlaceLocation | dict[str, Any] | None,
    *,
    fallback_address: str = "",
    fallback_city: str = "",
    fallback_postcode: str = "",
    fallback_lat: float | None = None,
    fallback_lon: float | None = None,
) -> PlaceLocation:
    """Construit un `PlaceLocation` cohérent à partir d'un objet structuré ou de champs plats."""
    if isinstance(raw_place, PlaceLocation):
        return raw_place
    if isinstance(raw_place, dict):
        merged = dict(raw_place)
        if not merged.get("address") and fallback_address:
            merged["address"] = fallback_address
        if not merged.get("city") and fallback_city:
            merged["city"] = fallback_city
        if not merged.get("postcode") and fallback_postcode:
            merged["postcode"] = fallback_postcode
        if merged.get("lat") is None and fallback_lat is not None and merged.get("status") != "manual":
            merged["lat"] = fallback_lat
        if merged.get("lon") is None and fallback_lon is not None and merged.get("status") != "manual":
            merged["lon"] = fallback_lon
        return PlaceLocation.model_validate(merged)
    return PlaceLocation(
        address=str(fallback_address or "").strip(),
        city=str(fallback_city or "").strip(),
        postcode=str(fallback_postcode or "").strip(),
        lat=fallback_lat,
        lon=fallback_lon,
    )


def create_profile_on_disk(
    name: str,
    *,
    root_dir: Path | None = None,
    city: str = "",
    address: str = "",
    postcode: str = "",
    school_or_workplace: str = "",
    gym_address: str = "",
    home_place: PlaceLocation | dict[str, Any] | None = None,
    work_or_school_place: PlaceLocation | dict[str, Any] | None = None,
    gym_place: PlaceLocation | dict[str, Any] | None = None,
    commute_mode: str = "transit",
    sleep_start: str = "23:30",
    sleep_end: str = "07:30",
    bedtime_target: str | None = None,
    wake_target: str | None = None,
    morning_prep_minutes: int = 30,
    home_lat: float | None = None,
    home_lon: float | None = None,
    nearby_stops: list[dict[str, Any]] | None = None,
    nearest_tram_stop: str = "",
    walk_to_tram_minutes: int | None = None,
    transport_provider: str = "",
    campus_pack: str = "auto",
) -> tuple[str, Path, AppConfig]:
    """Crée un nouveau profil isolé dans `<root>/profiles/<slug>/config.json`."""
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("Le nom du profil ne peut pas être vide.")

    existing = {str(p["id"]) for p in discover_profiles(root_dir=root_dir)}
    profiles_root = get_profiles_dir(root_dir=root_dir, create=True)
    if profiles_root.is_dir():
        for entry in profiles_root.iterdir():
            if entry.is_dir():
                existing.add(normalize_profile_id(entry.name))

    slug = slugify_profile_name(clean_name, existing_ids=existing)
    profile_dir = profiles_root / slug
    profile_dir.mkdir(parents=True, exist_ok=True)

    valid_mode = str(commute_mode or "transit").strip().lower()
    if valid_mode == "drive":
        valid_mode = "car"
    if valid_mode not in ("transit", "walk", "bike", "car", "tram", "auto"):
        valid_mode = "transit"

    resolved_bedtime = (bedtime_target or sleep_start or "23:30").strip()
    resolved_wake = (wake_target or sleep_end or "07:30").strip()
    resolved_prep = max(0, min(180, int(morning_prep_minutes)))
    clean_addr = str(address or "").strip()
    clean_city = str(city or "").strip()
    clean_postcode = str(postcode or "").strip()
    clean_school = str(school_or_workplace or "").strip()
    clean_gym = str(gym_address or "").strip()

    resolved_home = _coerce_place_location(
        home_place,
        fallback_address=clean_addr,
        fallback_city=clean_city,
        fallback_postcode=clean_postcode,
        fallback_lat=home_lat,
        fallback_lon=home_lon,
    )
    resolved_work = _coerce_place_location(
        work_or_school_place,
        fallback_address=clean_school,
    )
    resolved_gym = _coerce_place_location(
        gym_place,
        fallback_address=clean_gym,
    )

    transport_kwargs: dict[str, Any] = {
        "home_address": resolved_home.address or clean_addr,
        "home_city": resolved_home.city or clean_city,
        "home_postcode": resolved_home.postcode or clean_postcode,
        "commute_mode": valid_mode,
        "campus_pack": campus_pack if campus_pack in ("auto", "insa_hdf_valenciennes", "none") else "auto",
        "home_lat": resolved_home.lat,
        "home_lon": resolved_home.lon,
        "nearby_stops": list(nearby_stops or []),
        "nearest_tram_stop": str(nearest_tram_stop or "").strip(),
        "transport_provider": str(transport_provider or "").strip(),
    }
    if walk_to_tram_minutes is not None:
        transport_kwargs["walk_to_tram_minutes"] = max(0, min(60, int(walk_to_tram_minutes)))

    cfg = AppConfig(
        profile_id=slug,
        profile_label=clean_name,
        school_or_workplace=resolved_work.display or clean_school,
        places=ProfilePlaces(
            home=resolved_home,
            work_or_school=resolved_work,
            gym=resolved_gym,
        ),
        onboarding_completed=True,
        ui_theme=DEFAULT_UI_THEME,
        theme_preset=DEFAULT_UI_THEME,
        user_identity=UserIdentity(first_name=clean_name),
        constraints=ConstraintsConfig(
            bedtime_target=resolved_bedtime,
            wake_target=resolved_wake,
            morning_prep_minutes=resolved_prep,
            sleep_start=resolved_bedtime,
            sleep_end=resolved_wake,
        ),
        transport=TransportConfig(**transport_kwargs),
        favorite_stores=default_generic_stores(),
    )

    config_path = profile_dir / "config.json"
    tmp_path = config_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(cfg.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, config_path)
    return slug, profile_dir, cfg


def rename_profile_on_disk(
    profile_id: str,
    new_name: str,
    *,
    root_dir: Path | None = None,
) -> AppConfig:
    """Renomme l'étiquette d'affichage d'un profil existant sans perdre ses données."""
    clean_name = str(new_name or "").strip()
    if not clean_name:
        raise ValueError("Le nouveau nom du profil ne peut pas être vide.")

    norm = normalize_profile_id(profile_id)
    profile_dir = get_profile_dir(norm, root_dir=root_dir)
    config_path = profile_dir / "config.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"Profil introuvable : {norm}")

    raw = json.loads(config_path.read_text(encoding="utf-8-sig"))
    cfg = AppConfig.model_validate(raw)
    old_label = cfg.profile_label.strip()
    identity = cfg.user_identity
    if not identity.first_name or identity.first_name == old_label:
        identity = identity.model_copy(update={"first_name": clean_name})

    updated = cfg.model_copy(
        update={
            "profile_label": clean_name,
            "user_identity": identity,
        }
    )
    tmp_path = config_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(updated.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, config_path)
    return updated


def _make_writable_and_retry(func: Any, path: str, _exc: Any) -> None:
    """Retire l'attribut lecture seule sous Windows avant de retenter une suppression."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    func(path)


def _remove_dir_resilient(target_dir: Path, *, retries: int = 4, delay_s: float = 0.08) -> bool:
    """Supprime un dossier profil de façon résiliente sous Windows (gestion des verrous transitoires).

    Retourne `True` si le profil est supprimé (ou rendu inexistant côté config si un fichier non critique
    reste verrouillé par un processus externe), lève `ProfileDeletionError` si `config.json` reste verrouillé.
    """
    last_err: OSError | None = None
    for attempt in range(max(1, retries)):
        try:
            shutil.rmtree(target_dir, onexc=_make_writable_and_retry)
            return True
        except OSError as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(delay_s * (attempt + 1))

    # Repli propre : supprimer d'abord les fichiers identifiants du profil + tout ce qui n'est pas verrouillé
    critical_files = (target_dir / "config.json", target_dir / LOCAL_PROFILE_FILENAME)
    for cf in critical_files:
        if cf.is_file():
            try:
                os.chmod(cf, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            try:
                cf.unlink()
            except OSError as exc:
                raise ProfileDeletionError(
                    "Un fichier du profil est en cours d'utilisation par un autre programme. "
                    "Ferme les fenêtres qui l'utilisent puis réessaie."
                ) from exc

    # Nettoyage au mieux du reste du dossier (un fichier log externe verrouillé sera purgé au redémarrage)
    for root_str, dirs, files in os.walk(target_dir, topdown=False):
        root_p = Path(root_str)
        for fname in files:
            fpath = root_p / fname
            try:
                os.chmod(fpath, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            try:
                fpath.unlink()
            except OSError:
                pass
        for dname in dirs:
            try:
                (root_p / dname).rmdir()
            except OSError:
                pass
    try:
        target_dir.rmdir()
    except OSError:
        # Si seul un fichier non critique reste bloqué par un processus externe, le profil est
        # déjà invisible (`config.json` supprimé) et le dossier vide/orphelin sera purgé ensuite.
        if any(cf.exists() for cf in critical_files):
            raise ProfileDeletionError(
                "Impossible de supprimer ce profil pour le moment : un fichier est verrouillé par Windows."
            ) from last_err
    return True


def cleanup_orphaned_profile_dirs(root_dir: Path | None = None) -> int:
    """Purge au mieux les sous-dossiers `profiles/*` orphelins (sans `config.json` ni `profile.local.json`)."""
    base = get_root_data_dir(root_dir, create=False)
    profiles_dir = base / "profiles"
    if not profiles_dir.is_dir():
        return 0
    cleaned = 0
    for entry in list(profiles_dir.iterdir()):
        if not entry.is_dir():
            continue
        if (entry / "config.json").is_file() or (entry / LOCAL_PROFILE_FILENAME).is_file():
            continue
        try:
            shutil.rmtree(entry, onexc=_make_writable_and_retry)
            cleaned += 1
        except OSError:
            pass
    return cleaned


def delete_profile_on_disk(
    profile_id: str,
    *,
    root_dir: Path | None = None,
) -> bool:
    """Supprime un profil isolé sous `<root>/profiles/<id>/` (ou le `config.json` legacy si `default`)."""
    norm = normalize_profile_id(profile_id)
    base = get_root_data_dir(root_dir, create=False)

    if norm == "default":
        legacy_cfg = base / "config.json"
        if legacy_cfg.is_file():
            try:
                os.chmod(legacy_cfg, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            try:
                legacy_cfg.unlink()
            except OSError as exc:
                raise ProfileDeletionError(
                    "Impossible de supprimer le profil principal pour le moment : le fichier de configuration est verrouillé."
                ) from exc
            return True
        return False

    profiles_dir = (base / "profiles").resolve()
    target_dir = (profiles_dir / norm).resolve()
    # Sécurité : garantir que la cible est strictement un enfant direct de `profiles/`
    if target_dir.parent != profiles_dir or not target_dir.is_dir():
        return False

    # Libère tout handle de log ouvert dans le dossier du profil avant suppression (évite WinError 32)
    release_logging_handlers_for_dir(target_dir, fallback_data_dir=base)
    return _remove_dir_resilient(target_dir)


def get_profile_ui_metadata(
    profile_id: str | None = None,
    *,
    profile_label: str = "",
    config: AppConfig | None = None,
) -> dict[str, Any]:
    """Retourne les libellés, exemples et placeholders génériques neutres pour l'UI."""
    norm = normalize_profile_id(profile_id)
    resolved_label = str(profile_label or "").strip()
    if not resolved_label and config is not None:
        resolved_label = (config.profile_label or config.user_identity.first_name or "").strip()

    default_store = "Supermarché"
    if config is not None and config.favorite_stores:
        first_name = str(config.favorite_stores[0].name or "").strip()
        if first_name:
            default_store = first_name

    return {
        "profile_id": norm,
        "profile_label": resolved_label,
        "show_permanent_recurring_rules": True,
        "show_drive_auto_tab": True,
        "task_placeholder": "Ex : Préparer le dossier 1h30 avant jeudi, faire les courses 1h demain",
        "task_examples": [
            "Préparer le dossier 1h30 avant jeudi",
            "Faire les courses 1h demain en fin d'après-midi",
            "Réviser la présentation 2h avant vendredi",
        ],
        "flexible_activities": [],
        "recurring_card_title": "Récurrents",
        "recurring_preset": None,
        "recurring_desc": "Créneaux permanents ancrés sur ton emploi du temps et habitudes récurrentes.",
        "recurring_title_placeholder": "Ex : Sport, Cours particulier, Révision…",
        "quick_recurring_sub": "Créneau permanent récurrent",
        "planning_permanent_btn_label": "Créneaux permanents",
        "routine_placeholder": "Ex : Lire 15 min, Sport 20 min...",
        "grocery_default_store": default_store,
        "grocery_placeholder": "Article ou action (ex : Poulet, Pâtes, Récupérer colis…)",
        "minimal_appointments": False,
        "show_estheticienne_preset": False,
        "appointment_placeholder": "Ex : Coiffeur, Dentiste, Médecin…",
        "appointment_provider_placeholder": "Ex : Cabinet ou prestataire",
        "default_drive_provider": (config.last_drive_provider if config and config.last_drive_provider else "E.Leclerc Drive"),
        "apple_calendar_hint": "Pousse tes événements et ton emploi du temps (.ics) sur Google Calendar pour les retrouver sur tous tes appareils.",
        "transit_desc": "Configure ton adresse ou ta ville pour détecter automatiquement les arrêts de transport à proximité (bus, tram, métro, train).",
    }
