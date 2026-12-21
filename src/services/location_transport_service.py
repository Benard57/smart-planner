"""Géocodage d'adresse (API BAN), découverte des transports à proximité et packs campus optionnels.

Permet à n'importe quel utilisateur en France de saisir son adresse locale (stockée uniquement
dans `config.json` / `profile.local.json`, jamais dans Git) pour :
1. Géocoder l'adresse en `(lat, lon, ville, code_postal)` via l'API publique BAN
   (`https://api-adresse.data.gouv.fr/search/`).
2. Détecter les arrêts de transport en commun à proximité (bus, tram, métro, RER, train)
   via OpenStreetMap Overpass API.
3. Identifier les jeux de données / réseaux locaux sur `transport.data.gouv.fr`.
4. Activer automatiquement un pack campus optionnel (`data/campus_packs/*.json`)
   uniquement si la ville détectée correspond (ou sur choix explicite de l'utilisateur).
"""

from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import requests
from pydantic import BaseModel, Field

from src.paths import get_resource_path
from src.version import APP_VERSION

logger = logging.getLogger("smartplanner.location_transport")

BAN_SEARCH_URL = "https://api-adresse.data.gouv.fr/search/"
OVERPASS_INTERPRETER_URL = "https://overpass-api.de/api/interpreter"
TRANSPORT_DATA_GOUV_DATASETS_URL = "https://transport.data.gouv.fr/api/datasets"
DEFAULT_CAMPUS_PACK_ID = "insa_hdf_valenciennes"
DEFAULT_HTTP_TIMEOUT = 10.0
DEFAULT_USER_AGENT = f"SmartPlanner/{APP_VERSION} (+https://github.com/Benard57/smart-planner)"

StopMode = Literal["tram", "metro", "rer", "train", "bus"]


class LocationTransportError(RuntimeError):
    """Erreur réseau ou métier lors du géocodage ou de la recherche de transports."""


class GeocodedAddress(BaseModel):
    """Résultat normalisé d'un géocodage BAN."""

    label: str
    lat: float
    lon: float
    city: str = ""
    postcode: str = ""
    score: float = 0.0


class NearbyStop(BaseModel):
    """Arrêt de transport en commun détecté autour des coordonnées utilisateur."""

    name: str
    mode: StopMode = "bus"
    lat: float
    lon: float
    distance_m: int
    walk_minutes: int
    lines: list[str] = Field(default_factory=list)
    operator: str = ""


class TransitProvider(BaseModel):
    """Réseau / jeu de données public identifié via transport.data.gouv.fr."""

    title: str
    type: str = "public-transit"
    gtfs_url: str = ""
    page_url: str = ""


def normalize_place_text(text: str | None) -> str:
    """Normalise un nom de ville/bâtiment/arrêt (minuscules, sans accents, espaces normalisés)."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    decomposed = unicodedata.normalize("NFKD", raw)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped.lower()).strip()


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance approximative en mètres entre deux points WGS84."""
    r = 6_371_000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def geocode_address_ban(address: str, *, timeout: float = DEFAULT_HTTP_TIMEOUT) -> GeocodedAddress:
    """Géocode une adresse française via l'API publique BAN (`api-adresse.data.gouv.fr`)."""
    cleaned = str(address or "").strip()
    if len(cleaned) < 3:
        raise LocationTransportError("Saisis une adresse complète (au moins 3 caractères).")

    try:
        resp = requests.get(
            BAN_SEARCH_URL,
            params={"q": cleaned, "limit": 1},
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as exc:
        raise LocationTransportError(
            "Impossible de contacter l'API Adresse (BAN). Vérifie ta connexion Internet."
        ) from exc
    except ValueError as exc:
        raise LocationTransportError("Réponse JSON invalide reçue de l'API Adresse (BAN).") from exc

    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list) or not features:
        raise LocationTransportError(f"Aucune adresse trouvée pour « {cleaned} ».")

    feat = features[0]
    geom = feat.get("geometry") or {}
    coords = geom.get("coordinates") or []
    props = feat.get("properties") or {}
    if not isinstance(coords, list) or len(coords) < 2:
        raise LocationTransportError("Coordonnées géographiques absentes dans la réponse BAN.")

    lon = float(coords[0])
    lat = float(coords[1])
    return GeocodedAddress(
        label=str(props.get("label") or cleaned).strip(),
        lat=round(lat, 6),
        lon=round(lon, 6),
        city=str(props.get("city") or "").strip(),
        postcode=str(props.get("postcode") or "").strip(),
        score=round(float(props.get("score") or 0.0), 3),
    )


def _classify_overpass_mode(tags: dict[str, Any]) -> StopMode:
    railway = str(tags.get("railway") or "").lower()
    station = str(tags.get("station") or "").lower()
    tram = str(tags.get("tram") or "").lower()
    subway = str(tags.get("subway") or "").lower()
    train = str(tags.get("train") or "").lower()
    network = normalize_place_text(tags.get("network") or "")

    if station == "subway" or subway == "yes":
        return "metro"
    if "rer" in network or str(tags.get("rer") or "").lower() == "yes":
        return "rer"
    if railway == "tram_stop" or tram == "yes":
        return "tram"
    if railway in ("station", "halt") or train == "yes":
        return "train"
    return "bus"


def _extract_stop_lines(tags: dict[str, Any]) -> list[str]:
    raw = str(tags.get("route_ref") or tags.get("ref") or tags.get("lines") or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in re.split(r"[;,/|]+", raw) if p.strip()]
    deduped: list[str] = []
    for part in parts:
        if part not in deduped:
            deduped.append(part)
    return deduped[:8]


def fetch_nearby_stops_overpass(
    lat: float,
    lon: float,
    *,
    radius_m: int = 800,
    max_results: int = 12,
    timeout: float = 12.0,
) -> list[NearbyStop]:
    """Récupère les arrêts bus/tram/métro/RER/train autour de `(lat, lon)` via OSM Overpass."""
    radius = max(150, min(3000, int(radius_m)))
    query = (
        f"[out:json][timeout:10];"
        f"("
        f'node["highway"="bus_stop"](around:{radius},{lat},{lon});'
        f'node["railway"~"tram_stop|station|halt"](around:{radius},{lat},{lon});'
        f'node["public_transport"~"platform|stop_position"](around:{radius},{lat},{lon});'
        f'way["public_transport"="platform"](around:{radius},{lat},{lon});'
        f");"
        f"out center tags;"
    )

    try:
        resp = requests.post(
            OVERPASS_INTERPRETER_URL,
            data={"data": query},
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Overpass API indisponible : %s", exc)
        return []

    elements = payload.get("elements") if isinstance(payload, dict) else None
    if not isinstance(elements, list):
        return []

    mode_priority = {"tram": 0, "metro": 1, "rer": 2, "train": 3, "bus": 4}
    best_by_key: dict[tuple[str, StopMode], NearbyStop] = {}

    for el in elements:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") or {}
        if not isinstance(tags, dict):
            continue
        name = str(tags.get("name") or "").strip()
        if not name:
            continue

        el_lat = el.get("lat")
        el_lon = el.get("lon")
        if (el_lat is None or el_lon is None) and isinstance(el.get("center"), dict):
            el_lat = el["center"].get("lat")
            el_lon = el["center"].get("lon")
        if el_lat is None or el_lon is None:
            continue

        s_lat = float(el_lat)
        s_lon = float(el_lon)
        dist = int(round(haversine_meters(lat, lon, s_lat, s_lon)))
        walk_min = max(1, int(round(dist / 75.0)))  # ~4.5 km/h
        mode = _classify_overpass_mode(tags)
        lines = _extract_stop_lines(tags)
        operator = str(tags.get("network") or tags.get("operator") or "").strip()

        stop = NearbyStop(
            name=name,
            mode=mode,
            lat=round(s_lat, 6),
            lon=round(s_lon, 6),
            distance_m=dist,
            walk_minutes=walk_min,
            lines=lines,
            operator=operator,
        )
        key = (normalize_place_text(name), mode)
        existing = best_by_key.get(key)
        if existing is None or stop.distance_m < existing.distance_m:
            best_by_key[key] = stop

    ordered = sorted(
        best_by_key.values(),
        key=lambda s: (s.distance_m, mode_priority.get(s.mode, 9), s.name.lower()),
    )
    return ordered[:max_results]


def discover_transport_providers(
    city: str,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    max_results: int = 5,
) -> list[TransitProvider]:
    """Découvre les réseaux / flux GTFS associés à une ville via `transport.data.gouv.fr`."""
    cleaned_city = str(city or "").strip()
    if not cleaned_city:
        return []

    try:
        resp = requests.get(
            TRANSPORT_DATA_GOUV_DATASETS_URL,
            params={"q": cleaned_city},
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        datasets = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("transport.data.gouv.fr indisponible pour %s : %s", cleaned_city, exc)
        return []

    if not isinstance(datasets, list):
        return []

    providers: list[TransitProvider] = []
    seen_titles: set[str] = set()
    for ds in datasets:
        if not isinstance(ds, dict):
            continue
        ds_type = str(ds.get("type") or "").strip().lower()
        if ds_type and ds_type != "public-transit":
            continue
        title = str(ds.get("title") or "").strip()
        if not title or title.lower() in seen_titles:
            continue

        gtfs_url = ""
        for res in ds.get("resources") or []:
            if not isinstance(res, dict):
                continue
            fmt = str(res.get("format") or "").upper()
            url = str(res.get("original_url") or res.get("url") or "").strip()
            if fmt == "GTFS" and url:
                gtfs_url = url
                break

        seen_titles.add(title.lower())
        providers.append(
            TransitProvider(
                title=title,
                type=ds_type or "public-transit",
                gtfs_url=gtfs_url,
                page_url=str(ds.get("page_url") or "").strip(),
            )
        )
        if len(providers) >= max_results:
            break

    return providers


def _campus_packs_dir() -> Path:
    return get_resource_path("data", "campus_packs")


@lru_cache(maxsize=16)
def load_campus_pack(pack_id: str = DEFAULT_CAMPUS_PACK_ID) -> dict[str, Any] | None:
    """Charge un pack campus JSON depuis `data/campus_packs/<pack_id>.json`."""
    cleaned = re.sub(r"[^a-z0-9_-]+", "", str(pack_id or "").strip().lower())
    if not cleaned:
        return None
    pack_path = _campus_packs_dir() / f"{cleaned}.json"
    if not pack_path.is_file():
        return None
    try:
        data = json.loads(pack_path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Pack campus %s illisible : %s", pack_path, exc)
        return None


def list_available_campus_packs() -> list[dict[str, Any]]:
    """Retourne les métadonnées des packs campus installés dans `data/campus_packs/`."""
    packs_dir = _campus_packs_dir()
    if not packs_dir.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(packs_dir.glob("*.json")):
        pack = load_campus_pack(path.stem)
        if pack:
            result.append(
                {
                    "id": str(pack.get("id") or path.stem),
                    "name": str(pack.get("name") or path.stem),
                    "cities": list(pack.get("cities") or []),
                    "transit_network": str(pack.get("transit_network") or ""),
                }
            )
    return result


def detect_campus_pack_for_location(
    *,
    city: str = "",
    postcode: str = "",
    address: str = "",
) -> str | None:
    """Détecte automatiquement si un pack campus correspond à la ville/code postal/adresse."""
    norm_city = normalize_place_text(city)
    norm_addr = normalize_place_text(address)
    clean_pc = str(postcode or "").strip()

    for meta in list_available_campus_packs():
        pack = load_campus_pack(meta["id"])
        if not pack:
            continue
        cities = [normalize_place_text(c) for c in (pack.get("cities") or []) if c]
        postcodes = [str(p).strip() for p in (pack.get("postcodes") or []) if p]

        if norm_city and norm_city in cities:
            return str(pack.get("id") or meta["id"])
        if clean_pc and clean_pc in postcodes:
            return str(pack.get("id") or meta["id"])
        if norm_addr:
            for c in cities:
                if c and re.search(rf"\b{re.escape(c)}\b", norm_addr):
                    return str(pack.get("id") or meta["id"])
    return None


def is_campus_pack_active(transport: Any, pack_id: str = DEFAULT_CAMPUS_PACK_ID) -> bool:
    """Indique si le pack campus demandé est actif pour cette configuration `TransportConfig`."""
    if transport is None:
        return False

    pref = str(getattr(transport, "campus_pack", "auto") or "auto").strip().lower()
    if pref == "none":
        return False
    if pref == pack_id:
        return True

    # Mode auto : activation uniquement si la ville / code postal / adresse correspond au pack
    city = str(getattr(transport, "home_city", "") or "")
    postcode = str(getattr(transport, "home_postcode", "") or "")
    address = str(getattr(transport, "home_address", "") or "")
    detected = detect_campus_pack_for_location(city=city, postcode=postcode, address=address)
    return detected == pack_id


def resolve_campus_building(
    text: str | None,
    *,
    pack_id: str = DEFAULT_CAMPUS_PACK_ID,
) -> dict[str, Any] | None:
    """Identifie un bâtiment défini dans le pack campus à partir d'un lieu/titre."""
    norm = normalize_place_text(text)
    if not norm:
        return None
    pack = load_campus_pack(pack_id)
    if not pack:
        return None
    buildings = pack.get("buildings")
    if not isinstance(buildings, dict):
        return None

    for key, info in buildings.items():
        if not isinstance(info, dict):
            continue
        aliases = info.get("aliases") or []
        for alias in aliases:
            alias_norm = normalize_place_text(alias)
            if not alias_norm:
                continue
            if re.search(rf"\b{re.escape(alias_norm)}\b", norm) or (
                len(alias_norm) >= 6 and alias_norm in norm
            ):
                return {"key": key, **info}
    return None


def resolve_local_transport(
    address: str,
    *,
    campus_pack_pref: str = "auto",
    radius_m: int = 800,
) -> dict[str, Any]:
    """Pipeline complet : géocodage BAN -> arrêts Overpass -> réseaux transport.data.gouv.fr -> pack campus."""
    geocoded = geocode_address_ban(address)
    stops = fetch_nearby_stops_overpass(geocoded.lat, geocoded.lon, radius_m=radius_m)
    providers = discover_transport_providers(geocoded.city)

    detected_pack = detect_campus_pack_for_location(
        city=geocoded.city,
        postcode=geocoded.postcode,
        address=geocoded.label,
    )
    pref = str(campus_pack_pref or "auto").strip().lower()
    if pref == "none":
        active_pack = None
    elif pref != "auto":
        active_pack = pref
    else:
        active_pack = detected_pack

    nearest = stops[0] if stops else None
    provider_label = providers[0].title if providers else (nearest.operator if nearest else "")

    return {
        "geocoded": geocoded.model_dump(mode="json"),
        "nearby_stops": [s.model_dump(mode="json") for s in stops],
        "nearest_stop": nearest.model_dump(mode="json") if nearest else None,
        "providers": [p.model_dump(mode="json") for p in providers],
        "provider_label": provider_label,
        "detected_campus_pack": detected_pack or "",
        "active_campus_pack": active_pack or "",
        "campus_pack_active": bool(active_pack),
    }
