"""Gestion atomique et résiliente de `%LOCALAPPDATA%\\SmartPlanner\\config.json`.

Gère notamment :
- l'initialisation automatique au premier lancement avec hydratation de la clé
  API Gemini par défaut (issue de `DEFAULT_GEMINI_API_KEY` ou du `.env` embarqué),
- la modification/surcharge de la clé par l'utilisatrice depuis l'onglet Réglages,
- l'écriture atomique (`.tmp` + `os.replace`) pour éviter toute corruption de fichier,
- la sauvegarde de secours d'un fichier corrompu avant réinitialisation propre.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src.models import AppConfig, default_valenciennes_stores
from src.paths import get_config_path, get_default_gemini_api_key, normalize_profile_id
from src.profiles import MATTEO_HOME_ADDRESS, build_profile_config, default_matteo_stores

logger = logging.getLogger("smartplanner.config")


class ConfigManager:
    """Charge, valide et persiste `AppConfig` de façon thread-safe."""

    def __init__(
        self,
        data_dir: Path | None = None,
        env_path: Path | None = None,
        *,
        profile: str | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._env_path = env_path
        self._profile = normalize_profile_id(profile) if profile is not None else "default"
        self._lock = threading.RLock()
        self._cached_config: AppConfig | None = None

    @property
    def profile_id(self) -> str:
        """Identifiant du profil actif (`default` ou `matteo`, etc.)."""
        return self._profile

    @property
    def config_path(self) -> Path:
        """Chemin complet vers `config.json`."""
        return get_config_path(self._data_dir)

    def _resolve_default_api_key(self) -> str:
        return get_default_gemini_api_key(env_path=self._env_path)

    def _hydrate_default_api_key(self, config: AppConfig) -> tuple[AppConfig, bool]:
        """Synchronise la clé API Gemini par défaut (`.env` / environnement) si aucune surcharge manuelle n'est active.

        Retourne `(config, modified)`.
        """
        if config.gemini_api_key_overridden:
            return config, False

        default_key = self._resolve_default_api_key()
        if not default_key:
            return config, False

        if config.gemini_api_key == default_key:
            return config, False

        updated = config.model_copy(update={"gemini_api_key": default_key})
        return updated, True

    def _migrate_default_stores(self, config: AppConfig) -> tuple[AppConfig, bool]:
        """Met à jour les magasins Chemin Vert (Picard & E.Leclerc Express) dans les configs par défaut existantes."""
        if normalize_profile_id(config.profile_id) != "default" or self._profile != "default":
            return config, False
        defaults_by_name = {s.name.lower(): s for s in default_valenciennes_stores()}
        picard_default = defaults_by_name.get("picard")
        leclerc_default = defaults_by_name.get("e.leclerc express")

        updated_stores = []
        modified = False
        has_leclerc = False

        for store in config.favorite_stores:
            lower_name = store.name.strip().lower()
            if lower_name == "picard" and picard_default is not None:
                lower_area = (store.area or "").lower()
                if "clemenceau" in lower_area or "valenciennes centre" in lower_area or not lower_area:
                    updated_stores.append(picard_default.model_copy(deep=True))
                    modified = True
                    continue
            if "leclerc" in lower_name:
                has_leclerc = True
            updated_stores.append(store)

        if not has_leclerc and leclerc_default is not None:
            # Insérer juste après Picard ou Otera pour conserver l'ordre logique sur l'axe T1
            insert_idx = next(
                (i + 1 for i, st in enumerate(updated_stores) if st.name.strip().lower() == "picard"),
                min(2, len(updated_stores)),
            )
            updated_stores.insert(insert_idx, leclerc_default.model_copy(deep=True))
            modified = True

        if not modified:
            return config, False
        return config.model_copy(update={"favorite_stores": updated_stores}), True

    def _migrate_transport_config(self, config: AppConfig) -> tuple[AppConfig, bool]:
        """Migre l'ancien trajet (5 min vers Saint-Waast) vers Nungesser (9 min depuis Jean Bernier)."""
        if normalize_profile_id(config.profile_id) != "default" or self._profile != "default":
            return config, False
        transport = config.transport
        home_lower = (transport.home_address or "").lower()
        stop_lower = (transport.nearest_tram_stop or "").lower()

        updates: dict[str, Any] = {}
        if "jean bernier" in home_lower and transport.walk_to_tram_minutes == 5:
            updates["walk_to_tram_minutes"] = 9
        if "saint-waast" in stop_lower or "pont jacob" in stop_lower:
            updates["nearest_tram_stop"] = "Nungesser"

        if not updates:
            return config, False
        new_transport = transport.model_copy(update=updates)
        return config.model_copy(update={"transport": new_transport}), True

    def _migrate_gemini_model(self, config: AppConfig) -> tuple[AppConfig, bool]:
        """Migre les anciens modèles (`gemini-2.5-*`, `gemini-2.0-*`, `gemini-1.5-*`, `gemini-4-hydrogen`)
        vers le modèle Free Tier recommandé `gemini-3.5-flash-lite`."""
        current = (config.gemini_model or "").strip()
        if (
            not current
            or current == "gemini-4-hydrogen"
            or current.startswith(("gemini-1.5-", "gemini-2.0-", "gemini-2.5-"))
        ):
            return config.model_copy(update={"gemini_model": "gemini-3.5-flash-lite"}), True
        return config, False

    def _migrate_matteo_profile(self, config: AppConfig) -> tuple[AppConfig, bool]:
        """Met à jour un profil Mattéo déjà créé sur disque avec les précisions exactes
        (14 Rue Michel Moriamez, 2m Chemin Vert, 8m Carpeaux, 15m Claudin Lejeune,
        tolérance 8 min, tâches bruyantes 09:00–23:00, magasins E.Leclerc/Auchan/Picard).
        """
        if normalize_profile_id(config.profile_id) != "matteo" and self._profile != "matteo":
            return config, False

        modified = False
        updates: dict[str, Any] = {}

        transport = config.transport
        t_updates: dict[str, Any] = {}
        addr_low = (transport.home_address or "").lower()
        if "moriamé" in addr_low or "jean bernier" in addr_low or not addr_low:
            t_updates["home_address"] = MATTEO_HOME_ADDRESS
        if transport.walk_to_tram_minutes in (3, 4, 9):
            t_updates["walk_to_tram_minutes"] = 2
        if transport.campus_walk_minutes == 4:
            t_updates["campus_walk_minutes"] = 3
        walk_map = dict(transport.walk_minutes_by_destination or {})
        walk_changed = False
        if walk_map.get("carpeaux") in (None, 11):
            walk_map["carpeaux"] = 8
            walk_changed = True
        if walk_map.get("claudin_lejeune") in (None, 16):
            walk_map["claudin_lejeune"] = 15
            walk_changed = True
        if walk_map.get("default") in (None, 12):
            walk_map["default"] = 10
            walk_changed = True
        if walk_changed:
            t_updates["walk_minutes_by_destination"] = walk_map
        if t_updates:
            updates["transport"] = transport.model_copy(update=t_updates)
            modified = True

        constraints = config.constraints
        c_updates: dict[str, Any] = {}
        if constraints.noisy_task_end == "20:00":
            c_updates["noisy_task_end"] = "23:00"
        if constraints.commute_minutes == 11:
            c_updates["commute_minutes"] = 8
        if c_updates:
            updates["constraints"] = constraints.model_copy(update=c_updates)
            modified = True

        if config.course_start_grace_minutes == 5:
            updates["course_start_grace_minutes"] = 8
            modified = True

        # Nettoyer les anciennes enseignes héritées (Otera, Carrefour City, Lidl) si présentes
        legacy_unused = {"otera", "carrefour city", "lidl"}
        if any(st.name.strip().lower() in legacy_unused for st in config.favorite_stores) or any(
            "moriamé" in (st.area or "").lower() for st in config.favorite_stores
        ):
            kept_custom = [
                st
                for st in config.favorite_stores
                if st.name.strip().lower() not in legacy_unused
                and st.name.strip().lower() not in {"e.leclerc", "e.leclerc express", "auchan", "picard"}
            ]
            updates["favorite_stores"] = [*default_matteo_stores(), *kept_custom]
            modified = True

        if not modified:
            return config, False
        return config.model_copy(update=updates), True

    def _backup_corrupt_file(self, path: Path) -> Path | None:
        """Renomme un `config.json` illisible afin de ne pas perdre silencieusement le contenu."""
        if not path.is_file():
            return None
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = path.with_name(f"{path.name}.corrupt.{timestamp}.bak")
        try:
            os.replace(path, backup_path)
            logger.warning("Fichier config.json corrompu sauvegardé vers %s", backup_path)
            return backup_path
        except OSError as exc:
            logger.error("Impossible de sauvegarder config.json corrompu : %s", exc)
            return None

    def load(self, *, force_reload: bool = False) -> AppConfig:
        """Charge la configuration depuis le disque ou crée les valeurs par défaut."""
        with self._lock:
            if self._cached_config is not None and not force_reload:
                return self._cached_config.model_copy(deep=True)

            path = self.config_path
            if not path.is_file():
                logger.info("Première initialisation (profil=%s) : création de %s", self._profile, path)
                config = build_profile_config(self._profile)
                config, _ = self._hydrate_default_api_key(config)
                return self.save(config)

            try:
                raw_text = path.read_text(encoding="utf-8")
                raw_data = json.loads(raw_text)
                config = AppConfig.model_validate(raw_data)
            except (OSError, json.JSONDecodeError, ValidationError) as exc:
                logger.warning("Erreur lors de la lecture de %s (%s). Réinitialisation.", path, exc)
                self._backup_corrupt_file(path)
                config = build_profile_config(self._profile)
                config, _ = self._hydrate_default_api_key(config)
                return self.save(config)

            config, hydrated = self._hydrate_default_api_key(config)
            config, stores_migrated = self._migrate_default_stores(config)
            config, transport_migrated = self._migrate_transport_config(config)
            config, model_migrated = self._migrate_gemini_model(config)
            config, matteo_migrated = self._migrate_matteo_profile(config)
            if hydrated or stores_migrated or transport_migrated or model_migrated or matteo_migrated:
                if hydrated:
                    logger.info("Clé API Gemini par défaut hydratée dans %s", path)
                if stores_migrated:
                    logger.info("Magasins Chemin Vert (Picard / E.Leclerc Express) mis à jour dans %s", path)
                if transport_migrated:
                    logger.info("Paramètres trajet Nungesser (9 min à pied) migrés dans %s", path)
                if model_migrated:
                    logger.info("Modèle Gemini migré vers gemini-3.5-flash-lite (Free Tier) dans %s", path)
                if matteo_migrated:
                    logger.info("Paramètres du profil Mattéo mis à jour dans %s", path)
                return self.save(config)

            self._cached_config = config.model_copy(deep=True)
            return config

    def save(self, config: AppConfig) -> AppConfig:
        """Valide et écrit `config.json` de manière atomique."""
        with self._lock:
            validated = AppConfig.model_validate(config.model_dump(mode="python"))
            path = self.config_path
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")

            payload = json.dumps(
                validated.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )

            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())

            os.replace(tmp_path, path)
            self._cached_config = validated.model_copy(deep=True)
            logger.debug("Configuration enregistrée dans %s", path)
            return validated.model_copy(deep=True)

    def update(self, **changes: Any) -> AppConfig:
        """Met à jour un ou plusieurs champs racine de la configuration et sauvegarde."""
        with self._lock:
            current = self.load()
            data = current.model_dump(mode="python")
            data.update(changes)
            updated = AppConfig.model_validate(data)
            return self.save(updated)

    def set_gemini_api_key(self, api_key: str) -> AppConfig:
        """Enregistre une clé API Gemini saisie par l'utilisatrice dans les Réglages.

        - Si une clé différente de la clé embarquée est saisie (ou si l'utilisatrice
          la vide volontairement), `gemini_api_key_overridden` passe à `True` afin
          de respecter son choix.
        """
        with self._lock:
            current = self.load()
            cleaned = api_key.strip()
            default_key = self._resolve_default_api_key()
            overridden = cleaned != default_key
            updated = current.model_copy(
                update={
                    "gemini_api_key": cleaned,
                    "gemini_api_key_overridden": overridden,
                }
            )
            return self.save(updated)

    def restore_default_gemini_api_key(self) -> AppConfig:
        """Réapplique la clé API Gemini par défaut (embarquée ou variable d'environnement)."""
        with self._lock:
            current = self.load()
            default_key = self._resolve_default_api_key()
            updated = current.model_copy(
                update={
                    "gemini_api_key": default_key,
                    "gemini_api_key_overridden": False,
                }
            )
            return self.save(updated)

    def get_effective_gemini_api_key(self, config: AppConfig | None = None) -> str:
        """Retourne la clé API Gemini effectivement utilisable au runtime."""
        cfg = config if config is not None else self.load()
        if not cfg.gemini_api_key_overridden:
            default_key = self._resolve_default_api_key()
            if default_key:
                return default_key
        return cfg.gemini_api_key

    def has_embedded_default_api_key(self) -> bool:
        """Indique si une clé Gemini par défaut est embarquée dans ce build/environnement."""
        return bool(self._resolve_default_api_key())

    def reset_to_defaults(self, *, preserve_api_key: bool = True) -> AppConfig:
        """Réinitialise la configuration aux valeurs par défaut du profil actif."""
        with self._lock:
            previous = self.load() if self.config_path.is_file() else None
            fresh = build_profile_config(self._profile)
            if preserve_api_key and previous is not None and previous.gemini_api_key:
                fresh = fresh.model_copy(
                    update={
                        "gemini_api_key": previous.gemini_api_key,
                        "gemini_api_key_overridden": previous.gemini_api_key_overridden,
                    }
                )
            else:
                fresh, _ = self._hydrate_default_api_key(fresh)
            return self.save(fresh)
