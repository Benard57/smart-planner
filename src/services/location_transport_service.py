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
import os
import re
import time as _time
import unicodedata
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Literal

import requests
from pydantic import BaseModel, Field

from src.paths import get_cache_dir, get_resource_path
from src.version import APP_VERSION

logger = logging.getLogger("smartplanner.location_transport")

BAN_SEARCH_URL = "https://api-adresse.data.gouv.fr/search/"
PHOTON_SEARCH_URL = "https://photon.komoot.io/api/"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_INTERPRETER_URL = "https://overpass-api.de/api/interpreter"
TRANSPORT_DATA_GOUV_DATASETS_URL = "https://transport.data.gouv.fr/api/datasets"
DEFAULT_CAMPUS_PACK_ID = "insa_hdf_valenciennes"
DEFAULT_HTTP_TIMEOUT = 8.0
DEFAULT_OVERPASS_TIMEOUT = 8.0
NEARBY_STOPS_CACHE_FILENAME = "nearby_stops_cache.json"
TRAVEL_CACHE_FILENAME = "travel_minutes_cache.json"
TRAVEL_CACHE_TTL_SECONDS = 20 * 60  # 20 minutes par couple origine/destination + tranche horaire
TRAVEL_TIME_BUCKET_MINUTES = 15
DEFAULT_USER_AGENT = f"SmartPlanner/{APP_VERSION}"

StopMode = Literal["tram", "metro", "rer", "train", "bus"]
TravelMode = Literal["drive", "transit", "walk", "bike"]

DEFAULT_TRAVEL_FALLBACK_MINUTES: dict[str, int] = {
    "drive": 15,
    "transit": 25,
    "walk": 20,
    "bike": 12,
}

_TRAVEL_MEMORY_CACHE: dict[str, tuple[float, int]] = {}

_EXCLUDED_TRANSIT_OPERATOR_RE = re.compile(
    r"\b("
    r"air\s+france|klm|airlines?|airways?|aviation|aerien(?:ne|s)?|aeroport|airport|"
    r"programme\s+des\s+vols|flight(?:s|\s+schedule)?|"
    r"vols?\s+(?:air|commerciaux|internationaux|nationaux|charter|aeriens?)|"
    r"easyjet|ryanair|lufthansa|transavia|vueling|volotea|british\s+airways|"
    r"delta\s+air|united\s+air|american\s+airlines|swiss\s+international|"
    r"iberia|emirates|qatar\s+airways|corsair|french\s+bee"
    r")\b",
    re.IGNORECASE,
)


def is_excluded_transit_operator(label: str | None) -> bool:
    """Retourne True si l'opérateur/réseau est aérien ou hors-sujet pour le transit local."""
    cleaned = normalize_place_text(str(label or ""))
    if not cleaned:
        return False
    return bool(_EXCLUDED_TRANSIT_OPERATOR_RE.search(cleaned))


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


class PlaceSuggestion(BaseModel):
    """Proposition de lieu structurée et désambiguïsée (adresse BAN ou établissement OSM/Photon)."""

    id: str = ""
    name: str = ""
    label: str
    secondary_label: str = ""
    address: str = ""
    city: str = ""
    postcode: str = ""
    context: str = ""
    lat: float
    lon: float
    source: Literal["ban", "photon", "nominatim"] = "ban"
    category: str = "Adresse"
    score: float = 0.0
    distance_km: float | None = None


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


def search_addresses_ban(
    query: str,
    *,
    limit: int = 5,
    near_lat: float | None = None,
    near_lon: float | None = None,
    timeout: float = 6.0,
) -> list[GeocodedAddress]:
    """Auto-complétion d'adresses françaises via l'API publique BAN (`api-adresse.data.gouv.fr`)."""
    suggestions, _ok = _search_places_ban_with_status(
        query,
        limit=limit,
        near_lat=near_lat,
        near_lon=near_lon,
        timeout=timeout,
    )
    return [
        GeocodedAddress(
            label=s.label,
            lat=s.lat,
            lon=s.lon,
            city=s.city,
            postcode=s.postcode,
            score=s.score,
        )
        for s in suggestions
    ]


def _ban_type_label(raw_type: str) -> str:
    mapping = {
        "housenumber": "Adresse",
        "street": "Rue",
        "locality": "Lieu-dit",
        "municipality": "Commune",
    }
    return mapping.get(str(raw_type or "").strip().lower(), "Adresse")


def _search_places_ban_with_status(
    query: str,
    *,
    limit: int = 5,
    near_lat: float | None = None,
    near_lon: float | None = None,
    timeout: float = 5.5,
) -> tuple[list[PlaceSuggestion], bool]:
    """Recherche d'adresses françaises via BAN avec statut réseau `(suggestions, ok)`."""
    cleaned = str(query or "").strip()
    if len(cleaned) < 3:
        return [], True
    safe_limit = max(1, min(10, int(limit)))
    params: dict[str, Any] = {"q": cleaned, "limit": safe_limit}
    if near_lat is not None and near_lon is not None:
        params["lat"] = round(float(near_lat), 6)
        params["lon"] = round(float(near_lon), 6)
    try:
        resp = requests.get(
            BAN_SEARCH_URL,
            params=params,
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Auto-complétion BAN indisponible : %s", exc)
        return [], False

    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        return [], True

    results: list[PlaceSuggestion] = []
    for idx, feat in enumerate(features):
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry") or {}
        coords = geom.get("coordinates") or []
        props = feat.get("properties") or {}
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        label = str(props.get("label") or "").strip()
        if not label:
            continue
        lat = round(float(coords[1]), 6)
        lon = round(float(coords[0]), 6)
        city = str(props.get("city") or "").strip()
        postcode = str(props.get("postcode") or "").strip()
        context = str(props.get("context") or "").strip()
        name = str(props.get("name") or label).strip()
        secondary_parts = [p for p in (" ".join(x for x in (postcode, city) if x).strip(), context) if p]
        secondary = " · ".join(secondary_parts)
        results.append(
            PlaceSuggestion(
                id=str(props.get("id") or f"ban-{idx}-{lat:.4f}-{lon:.4f}"),
                name=name,
                label=label,
                secondary_label=secondary,
                address=label,
                city=city,
                postcode=postcode,
                context=context,
                lat=lat,
                lon=lon,
                source="ban",
                category=_ban_type_label(str(props.get("type") or "")),
                score=round(float(props.get("score") or 0.0), 3),
            )
        )
    return results, True


def _photon_category_label(osm_key: str, osm_value: str) -> str:
    key = str(osm_key or "").strip().lower()
    val = str(osm_value or "").strip().lower()
    if val in ("university", "college"):
        return "Université / Campus"
    if val in ("school", "kindergarten", "language_school"):
        return "École / Lycée"
    if val in ("fitness_centre", "sports_centre", "swimming_pool", "stadium", "pitch"):
        return "Salle de sport"
    if key == "office" or val in ("company", "industrial", "commercial"):
        return "Travail / Entreprise"
    if key == "amenity":
        return "Établissement"
    if key == "leisure" or key == "sport":
        return "Sport / Loisir"
    if val in ("city", "town", "village", "municipality"):
        return "Commune"
    if key == "highway":
        return "Rue"
    return "Lieu"


def search_places_photon(
    query: str,
    *,
    limit: int = 6,
    near_lat: float | None = None,
    near_lon: float | None = None,
    timeout: float = 5.0,
) -> tuple[list[PlaceSuggestion], bool]:
    """Recherche de lieux & établissements (POI + adresses) via Photon (OpenStreetMap)."""
    cleaned = str(query or "").strip()
    if len(cleaned) < 3:
        return [], True
    safe_limit = max(1, min(10, int(limit)))
    params: dict[str, Any] = {"q": cleaned, "limit": safe_limit, "lang": "fr"}
    if near_lat is not None and near_lon is not None:
        params["lat"] = round(float(near_lat), 6)
        params["lon"] = round(float(near_lon), 6)

    try:
        resp = requests.get(
            PHOTON_SEARCH_URL,
            params=params,
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Recherche Photon indisponible : %s", exc)
        return [], False

    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        return [], True

    results: list[PlaceSuggestion] = []
    for idx, feat in enumerate(features):
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry") or {}
        coords = geom.get("coordinates") or []
        props = feat.get("properties") or {}
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        lat = round(float(coords[1]), 6)
        lon = round(float(coords[0]), 6)
        name = str(props.get("name") or "").strip()
        housenumber = str(props.get("housenumber") or "").strip()
        street = str(props.get("street") or "").strip()
        postcode = str(props.get("postcode") or "").strip()
        city = str(props.get("city") or props.get("town") or props.get("village") or props.get("locality") or "").strip()
        state = str(props.get("state") or props.get("county") or "").strip()
        country = str(props.get("country") or "").strip()

        street_part = " ".join(p for p in (housenumber, street) if p).strip()
        city_part = " ".join(p for p in (postcode, city) if p).strip()
        addr_parts = [p for p in (street_part, city_part) if p]
        address = ", ".join(addr_parts) if addr_parts else (name or city or state)
        if not address and not name:
            continue

        primary_name = name or street_part or city_part or address
        if name and address and normalize_place_text(name) not in normalize_place_text(address):
            full_label = f"{name}, {address}"
        else:
            full_label = address or primary_name

        sec_parts: list[str] = []
        if street_part and normalize_place_text(street_part) != normalize_place_text(primary_name):
            sec_parts.append(street_part)
        if city_part and normalize_place_text(city_part) != normalize_place_text(primary_name):
            sec_parts.append(city_part)
        if state and normalize_place_text(state) not in normalize_place_text(" ".join(sec_parts)):
            sec_parts.append(state)
        if country and normalize_place_text(country) != "france":
            sec_parts.append(country)
        secondary_label = " · ".join(sec_parts)

        osm_id = props.get("osm_id")
        results.append(
            PlaceSuggestion(
                id=f"photon-{osm_id or idx}-{lat:.4f}-{lon:.4f}",
                name=primary_name,
                label=full_label,
                secondary_label=secondary_label,
                address=address,
                city=city,
                postcode=postcode,
                context=state,
                lat=lat,
                lon=lon,
                source="photon",
                category=_photon_category_label(
                    str(props.get("osm_key") or ""),
                    str(props.get("osm_value") or ""),
                ),
                score=0.75,
            )
        )
    return results, True


def search_places_nominatim(
    query: str,
    *,
    limit: int = 5,
    near_lat: float | None = None,
    near_lon: float | None = None,
    timeout: float = 5.0,
) -> tuple[list[PlaceSuggestion], bool]:
    """Repli OpenStreetMap Nominatim lorsque Photon est indisponible ou sans résultat."""
    cleaned = str(query or "").strip()
    if len(cleaned) < 3:
        return [], True
    safe_limit = max(1, min(8, int(limit)))
    params: dict[str, Any] = {
        "q": cleaned,
        "format": "jsonv2",
        "addressdetails": 1,
        "limit": safe_limit,
        "accept-language": "fr",
    }
    if near_lat is not None and near_lon is not None:
        # Viewbox souple (~40 km) sans borner strictement (`bounded=0`)
        delta = 0.35
        params["viewbox"] = f"{near_lon - delta:.4f},{near_lat + delta:.4f},{near_lon + delta:.4f},{near_lat - delta:.4f}"

    try:
        resp = requests.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Recherche Nominatim indisponible : %s", exc)
        return [], False

    if not isinstance(payload, list):
        return [], True

    results: list[PlaceSuggestion] = []
    for idx, item in enumerate(payload):
        if not isinstance(item, dict):
            continue
        try:
            lat = round(float(item["lat"]), 6)
            lon = round(float(item["lon"]), 6)
        except (KeyError, TypeError, ValueError):
            continue
        addr_obj = item.get("address") if isinstance(item.get("address"), dict) else {}
        name = str(item.get("name") or "").strip()
        road = str(addr_obj.get("road") or addr_obj.get("pedestrian") or "").strip()
        house = str(addr_obj.get("house_number") or "").strip()
        postcode = str(addr_obj.get("postcode") or "").strip()
        city = str(
            addr_obj.get("city")
            or addr_obj.get("town")
            or addr_obj.get("village")
            or addr_obj.get("municipality")
            or ""
        ).strip()
        state = str(addr_obj.get("state") or addr_obj.get("county") or "").strip()
        display_name = str(item.get("display_name") or "").strip()

        street_part = " ".join(p for p in (house, road) if p).strip()
        city_part = " ".join(p for p in (postcode, city) if p).strip()
        addr_parts = [p for p in (street_part, city_part) if p]
        address = ", ".join(addr_parts) if addr_parts else display_name
        primary_name = name or street_part or city_part or display_name
        if not primary_name:
            continue
        full_label = (
            f"{name}, {address}"
            if (name and address and normalize_place_text(name) not in normalize_place_text(address))
            else (address or primary_name)
        )
        sec_parts = [p for p in (street_part, city_part, state) if p and normalize_place_text(p) != normalize_place_text(primary_name)]
        results.append(
            PlaceSuggestion(
                id=f"nom-{item.get('place_id') or idx}",
                name=primary_name,
                label=full_label,
                secondary_label=" · ".join(sec_parts),
                address=address,
                city=city,
                postcode=postcode,
                context=state,
                lat=lat,
                lon=lon,
                source="nominatim",
                category=_photon_category_label(
                    str(item.get("category") or item.get("class") or ""),
                    str(item.get("type") or ""),
                ),
                score=round(float(item.get("importance") or 0.5), 3),
            )
        )
    return results, True


def _deduplicate_place_suggestions(
    candidates: list[PlaceSuggestion],
    *,
    near_lat: float | None = None,
    near_lon: float | None = None,
    limit: int = 6,
) -> list[PlaceSuggestion]:
    """Déduplique les propositions redondantes (< 100 m & libellé proche) et enrichit la distance au domicile."""
    kept: list[PlaceSuggestion] = []
    for item in candidates:
        norm_key = normalize_place_text(f"{item.name} {item.city}")
        duplicate = False
        for existing in kept:
            dist_m = haversine_meters(item.lat, item.lon, existing.lat, existing.lon)
            if dist_m < 90.0 and (
                norm_key == normalize_place_text(f"{existing.name} {existing.city}")
                or normalize_place_text(item.address) == normalize_place_text(existing.address)
            ):
                duplicate = True
                break
        if duplicate:
            continue
        if near_lat is not None and near_lon is not None:
            dist_km = round(haversine_meters(near_lat, near_lon, item.lat, item.lon) / 1000.0, 1)
            item = item.model_copy(update={"distance_km": dist_km})
        kept.append(item)
        if len(kept) >= limit:
            break
    return kept


def search_places(
    query: str,
    *,
    kind: Literal["home", "work_or_school", "gym", "any"] = "any",
    near_lat: float | None = None,
    near_lon: float | None = None,
    limit: int = 6,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Recherche guidée multi-sources (BAN + Photon + repli Nominatim) sans rattachement silencieux.

    - `home` : privilégie BAN (précision postale France), complète avec Photon si < 2 résultats.
    - `work_or_school` / `gym` / `any` : privilégie Photon (établissements, campus, salles de sport)
      complété par BAN (adresses exactes) et repli Nominatim si Photon est vide/indisponible.
    """
    cleaned = str(query or "").strip()
    safe_limit = max(1, min(10, int(limit)))
    if len(cleaned) < 2:
        return {
            "query": cleaned,
            "kind": kind,
            "suggestions": [],
            "offline": False,
            "ambiguous": False,
            "error": "",
        }
    if len(cleaned) < 3:
        return {
            "query": cleaned,
            "kind": kind,
            "suggestions": [],
            "offline": False,
            "ambiguous": False,
            "error": "",
        }

    candidates: list[PlaceSuggestion] = []
    any_ok = False

    if kind == "home":
        ban_res, ban_ok = _search_places_ban_with_status(
            cleaned, limit=safe_limit, near_lat=near_lat, near_lon=near_lon, timeout=timeout
        )
        any_ok = any_ok or ban_ok
        candidates.extend(ban_res)
        if len(candidates) < 2:
            ph_res, ph_ok = search_places_photon(
                cleaned, limit=safe_limit, near_lat=near_lat, near_lon=near_lon, timeout=timeout
            )
            any_ok = any_ok or ph_ok
            candidates.extend(ph_res)
    else:
        ph_res, ph_ok = search_places_photon(
            cleaned, limit=safe_limit, near_lat=near_lat, near_lon=near_lon, timeout=timeout
        )
        any_ok = any_ok or ph_ok
        candidates.extend(ph_res)

        if not ph_res:
            nom_res, nom_ok = search_places_nominatim(
                cleaned, limit=safe_limit, near_lat=near_lat, near_lon=near_lon, timeout=timeout
            )
            any_ok = any_ok or nom_ok
            candidates.extend(nom_res)

        if len(candidates) < safe_limit:
            ban_res, ban_ok = _search_places_ban_with_status(
                cleaned, limit=min(4, safe_limit), near_lat=near_lat, near_lon=near_lon, timeout=timeout
            )
            any_ok = any_ok or ban_ok
            candidates.extend(ban_res)

    merged = _deduplicate_place_suggestions(
        candidates,
        near_lat=near_lat,
        near_lon=near_lon,
        limit=safe_limit,
    )
    offline = not any_ok and len(merged) == 0
    return {
        "query": cleaned,
        "kind": kind,
        "suggestions": [s.model_dump(mode="json") for s in merged],
        "offline": offline,
        "ambiguous": len(merged) > 1,
        "error": (
            "Recherche en ligne indisponible (hors ligne ou service injoignable). "
            "Tu peux saisir l'adresse à la main et la vérifier plus tard."
            if offline
            else ""
        ),
    }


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


def _nearby_stops_cache_path(data_dir: Path | None = None) -> Path:
    return get_cache_dir(data_dir) / NEARBY_STOPS_CACHE_FILENAME


def _stops_cache_key(lat: float, lon: float, radius_m: int) -> str:
    return f"{round(lat, 3):.3f},{round(lon, 3):.3f}:{int(radius_m)}"


def _load_cached_stops(lat: float, lon: float, radius_m: int, *, data_dir: Path | None = None) -> list[NearbyStop] | None:
    path = _nearby_stops_cache_path(data_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        entry = raw.get(_stops_cache_key(lat, lon, radius_m))
        if not isinstance(entry, list):
            return None
        stops = [NearbyStop.model_validate(item) for item in entry]
        return [
            s.model_copy(update={"operator": ""}) if is_excluded_transit_operator(s.operator) else s
            for s in stops
        ]
    except Exception:
        return None


def _save_cached_stops(
    lat: float,
    lon: float,
    radius_m: int,
    stops: list[NearbyStop],
    *,
    data_dir: Path | None = None,
) -> None:
    path = _nearby_stops_cache_path(data_dir)
    try:
        existing: dict[str, Any] = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        existing[_stops_cache_key(lat, lon, radius_m)] = [s.model_dump(mode="json") for s in stops]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        logger.debug("Impossible d'écrire le cache Overpass : %s", exc)


def fetch_nearby_stops_overpass(
    lat: float,
    lon: float,
    *,
    radius_m: int = 800,
    max_results: int = 12,
    timeout: float = DEFAULT_OVERPASS_TIMEOUT,
    data_dir: Path | None = None,
    use_cache: bool = True,
) -> list[NearbyStop]:
    """Récupère les arrêts bus/tram/métro/RER/train autour de `(lat, lon)` via OSM Overpass (avec cache local)."""
    stops, _from_cache, _err = fetch_nearby_stops_overpass_with_status(
        lat,
        lon,
        radius_m=radius_m,
        max_results=max_results,
        timeout=timeout,
        data_dir=data_dir,
        use_cache=use_cache,
    )
    return stops


def fetch_nearby_stops_overpass_with_status(
    lat: float,
    lon: float,
    *,
    radius_m: int = 800,
    max_results: int = 12,
    timeout: float = DEFAULT_OVERPASS_TIMEOUT,
    data_dir: Path | None = None,
    use_cache: bool = True,
) -> tuple[list[NearbyStop], bool, str]:
    """Retourne `(stops, from_cache, error_message)` avec cache local et gestion hors-ligne propre."""
    radius = max(150, min(3000, int(radius_m)))
    cached = _load_cached_stops(lat, lon, radius, data_dir=data_dir) if use_cache else None
    if cached is not None:
        return (cached[:max_results], True, "")

    query = (
        f"[out:json][timeout:8];"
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
        return (
            [],
            False,
            "Service OpenStreetMap Overpass temporairement indisponible ou hors ligne. Tu peux saisir ton arrêt manuellement.",
        )

    elements = payload.get("elements") if isinstance(payload, dict) else None
    if not isinstance(elements, list):
        return ([], False, "")

    mode_priority = {"tram": 0, "metro": 1, "rer": 2, "train": 3, "bus": 4}
    best_by_key: dict[tuple[str, StopMode], NearbyStop] = {}

    for el in elements:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") or {}
        if not isinstance(tags, dict):
            continue
        if tags.get("aeroway"):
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
        raw_operator = str(tags.get("network") or tags.get("operator") or "").strip()
        operator = "" if is_excluded_transit_operator(raw_operator) else raw_operator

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
    )[:max_results]
    if use_cache and ordered:
        _save_cached_stops(lat, lon, radius, ordered, data_dir=data_dir)
    return (ordered, False, "")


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
        ds_modes = ds.get("modes")
        if isinstance(ds_modes, list) and ds_modes:
            norm_modes = {str(m or "").strip().lower() for m in ds_modes if str(m or "").strip()}
            if norm_modes and norm_modes <= {"air", "plane", "flight", "aviation"}:
                continue
        title = str(ds.get("title") or "").strip()
        publisher = str(ds.get("publisher") or "").strip()
        if (
            not title
            or title.lower() in seen_titles
            or is_excluded_transit_operator(title)
            or is_excluded_transit_operator(publisher)
        ):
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
    data_dir: Path | None = None,
    commute_mode: str = "transit",
) -> dict[str, Any]:
    """Pipeline complet : géocodage BAN -> arrêts Overpass (hors mode voiture) -> réseaux transport.data.gouv.fr -> pack campus."""
    geocoded = geocode_address_ban(address)
    is_car_mode = normalize_travel_mode(commute_mode) == "drive"

    if is_car_mode:
        stops: list[NearbyStop] = []
        stops_from_cache = False
        overpass_error = ""
        providers: list[TransitProvider] = []
    else:
        stops, stops_from_cache, overpass_error = fetch_nearby_stops_overpass_with_status(
            geocoded.lat,
            geocoded.lon,
            radius_m=radius_m,
            data_dir=data_dir,
        )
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
    fallback_operator = ""
    if nearest and nearest.operator and not is_excluded_transit_operator(nearest.operator):
        fallback_operator = nearest.operator
    provider_label = providers[0].title if providers else fallback_operator

    return {
        "geocoded": geocoded.model_dump(mode="json"),
        "nearby_stops": [s.model_dump(mode="json") for s in stops],
        "stops_from_cache": stops_from_cache,
        "overpass_error": overpass_error,
        "nearest_stop": nearest.model_dump(mode="json") if nearest else None,
        "providers": [p.model_dump(mode="json") for p in providers],
        "provider_label": provider_label,
        "detected_campus_pack": detected_pack or "",
        "active_campus_pack": active_pack or "",
        "campus_pack_active": bool(active_pack),
    }


# ---------------------------------------------------------------------------
# Interface générique de calcul des temps de trajet (cache local + fallback)
# ---------------------------------------------------------------------------


def normalize_travel_mode(mode: str | None) -> TravelMode:
    """Normalise un mode de trajet vers `drive`, `transit`, `walk` ou `bike`."""
    raw = str(mode or "transit").strip().lower()
    if raw in ("drive", "car", "voiture", "driving"):
        return "drive"
    if raw in ("walk", "walking", "pied", "a_pied"):
        return "walk"
    if raw in ("bike", "bicycle", "bicycling", "velo", "vélo"):
        return "bike"
    return "transit"


def _extract_place_descriptor(place: Any) -> tuple[str, tuple[float, float] | None]:
    """Extrait `(texte_normalisé, (lat, lon) | None)` depuis une chaîne, un dict ou un `PlaceLocation`."""
    if place is None:
        return "", None
    if isinstance(place, str):
        return place.strip(), None
    if isinstance(place, dict):
        addr = str(place.get("address") or "").strip()
        city = str(place.get("city") or "").strip()
        label = str(place.get("label") or "").strip()
        text = addr or city or label
        if addr and city and city.lower() not in addr.lower():
            text = f"{addr}, {city}"
        lat = place.get("lat")
        lon = place.get("lon")
        coords = (float(lat), float(lon)) if (lat is not None and lon is not None) else None
        return text, coords
    # Objet Pydantic (`PlaceLocation` ou compatible)
    addr = str(getattr(place, "address", "") or "").strip()
    city = str(getattr(place, "city", "") or "").strip()
    label = str(getattr(place, "label", "") or "").strip()
    text = addr or city or label
    if addr and city and city.lower() not in addr.lower():
        text = f"{addr}, {city}"
    lat = getattr(place, "lat", None)
    lon = getattr(place, "lon", None)
    coords = (float(lat), float(lon)) if (lat is not None and lon is not None) else None
    return text, coords


def _travel_time_bucket(departure_time: datetime | None) -> str:
    if departure_time is None:
        return "any"
    bucket_min = (departure_time.minute // TRAVEL_TIME_BUCKET_MINUTES) * TRAVEL_TIME_BUCKET_MINUTES
    return f"d{departure_time.weekday()}-{departure_time.hour:02d}:{bucket_min:02d}"


def _travel_cache_key(
    origin_text: str,
    origin_coords: tuple[float, float] | None,
    dest_text: str,
    dest_coords: tuple[float, float] | None,
    mode: TravelMode,
    departure_time: datetime | None,
) -> str:
    o_key = (
        f"{origin_coords[0]:.4f},{origin_coords[1]:.4f}"
        if origin_coords is not None
        else normalize_place_text(origin_text) or "origin"
    )
    d_key = (
        f"{dest_coords[0]:.4f},{dest_coords[1]:.4f}"
        if dest_coords is not None
        else normalize_place_text(dest_text) or "dest"
    )
    return f"{o_key}|{d_key}|{mode}|{_travel_time_bucket(departure_time)}"


def clear_travel_minutes_cache(*, data_dir: Path | None = None) -> None:
    """Vide le cache mémoire (et le fichier cache disque si présent) de `travel_minutes`."""
    _TRAVEL_MEMORY_CACHE.clear()
    if data_dir is not None:
        cache_path = get_cache_dir(data_dir) / TRAVEL_CACHE_FILENAME
        if cache_path.is_file():
            try:
                cache_path.unlink()
            except OSError:
                pass


def _read_disk_travel_cache(cache_key: str, *, ttl_seconds: int, data_dir: Path | None) -> int | None:
    if data_dir is None:
        return None
    path = get_cache_dir(data_dir) / TRAVEL_CACHE_FILENAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        entry = raw.get(cache_key)
        if not isinstance(entry, dict):
            return None
        ts = float(entry.get("ts") or 0.0)
        if (_time.time() - ts) > ttl_seconds:
            return None
        return int(entry["minutes"])
    except Exception:
        return None


def _write_disk_travel_cache(cache_key: str, minutes: int, *, data_dir: Path | None) -> None:
    if data_dir is None:
        return
    path = get_cache_dir(data_dir) / TRAVEL_CACHE_FILENAME
    try:
        existing: dict[str, Any] = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        existing[cache_key] = {"ts": _time.time(), "minutes": int(minutes)}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        logger.debug("Impossible d'écrire le cache travel_minutes : %s", exc)


def _estimate_travel_from_coords(
    origin_coords: tuple[float, float],
    dest_coords: tuple[float, float],
    mode: TravelMode,
) -> int:
    dist_m = haversine_meters(origin_coords[0], origin_coords[1], dest_coords[0], dest_coords[1])
    if dist_m < 50.0:
        return 0
    # Facteur de détour urbain moyen ~1.25
    road_km = (dist_m * 1.25) / 1000.0
    if mode == "walk":
        mins = (road_km / 4.5) * 60.0
    elif mode == "bike":
        mins = (road_km / 15.0) * 60.0
    elif mode == "drive":
        mins = (road_km / 35.0) * 60.0 + 3.0
    else:  # transit
        mins = (road_km / 20.0) * 60.0 + 5.0
    return max(1, min(180, int(round(mins))))


def _normalize_proxy_url(raw: str) -> str:
    cleaned = str(raw or "").strip().rstrip("/")
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    return cleaned


def resolve_maps_proxy_url(
    *,
    proxy_url: str = "",
    config: Any = None,
    ai_proxy_url: str = "",
) -> str:
    """Résout l'URL du proxy Maps selon l'ordre de priorité :

    1. `proxy_url` explicite
    2. Variable d'environnement `SMARTPLANNER_MAPS_PROXY_URL`
    3. `ai_proxy_url` / `config.ai_proxy_url`
    4. Variable d'environnement `SMARTPLANNER_AI_PROXY_URL`
    """
    candidates = (
        proxy_url,
        os.environ.get("SMARTPLANNER_MAPS_PROXY_URL", ""),
        ai_proxy_url,
        getattr(config, "ai_proxy_url", "") if config is not None else "",
        os.environ.get("SMARTPLANNER_AI_PROXY_URL", ""),
    )
    for candidate in candidates:
        normalized = _normalize_proxy_url(candidate)
        if normalized:
            return normalized
    return ""


def resolve_maps_proxy_api_key(
    *,
    api_key: str = "",
    config: Any = None,
) -> str:
    """Résout le jeton client (`x-goog-api-key`) à transmettre au proxy Maps."""
    for candidate in (
        api_key,
        getattr(config, "gemini_api_key", "") if config is not None else "",
    ):
        cleaned = str(candidate or "").strip()
        if cleaned:
            return cleaned
    return ""


def travel_minutes(
    origin: Any,
    destination: Any,
    departure_time: datetime | None = None,
    mode: str = "transit",
    *,
    fallback_minutes: int | None = None,
    proxy_url: str = "",
    api_key: str = "",
    config: Any = None,
    cache_ttl_seconds: int = TRAVEL_CACHE_TTL_SECONDS,
    data_dir: Path | None = None,
    use_cache: bool = True,
    provider_fn: Callable[[str, str, datetime | None, TravelMode], int | None] | None = None,
) -> int:
    """Calcule le temps de trajet estimé en minutes entre `origin` et `destination`.

    - Modes supportés : `drive`, `transit`, `walk`, `bike` (alias `car`/`tram`/`auto` acceptés).
    - Utilise un cache local (par couple origine/destination + mode + tranche horaire de 15 min,
      TTL par défaut 20 min) pour éviter les appels répétés.
    - Peut interroger un proxy backend (sans jamais stocker de clé Google Maps côté client)
      via `proxy_url` ou `SMARTPLANNER_MAPS_PROXY_URL`, ou un `provider_fn` injecté.
    - Retombe proprement sur une estimation par coordonnées GPS (si disponibles) ou sur
      `fallback_minutes` / valeur par défaut configurable par mode.
    """
    norm_mode = normalize_travel_mode(mode)
    origin_text, origin_coords = _extract_place_descriptor(origin)
    dest_text, dest_coords = _extract_place_descriptor(destination)

    norm_o = normalize_place_text(origin_text)
    norm_d = normalize_place_text(dest_text)
    if norm_o and norm_d and norm_o == norm_d:
        return 0
    if origin_coords is not None and dest_coords is not None:
        if haversine_meters(origin_coords[0], origin_coords[1], dest_coords[0], dest_coords[1]) < 50.0:
            return 0

    ttl = max(60, int(cache_ttl_seconds))
    cache_key = _travel_cache_key(origin_text, origin_coords, dest_text, dest_coords, norm_mode, departure_time)

    if use_cache:
        mem_entry = _TRAVEL_MEMORY_CACHE.get(cache_key)
        if mem_entry is not None:
            ts, cached_val = mem_entry
            if (_time.time() - ts) <= ttl:
                return cached_val
        disk_val = _read_disk_travel_cache(cache_key, ttl_seconds=ttl, data_dir=data_dir)
        if disk_val is not None:
            _TRAVEL_MEMORY_CACHE[cache_key] = (_time.time(), disk_val)
            return disk_val

    computed: int | None = None

    if provider_fn is not None:
        try:
            raw_val = provider_fn(origin_text, dest_text, departure_time, norm_mode)
            if raw_val is not None:
                computed = max(0, min(360, int(raw_val)))
        except Exception as exc:
            logger.debug("provider_fn travel_minutes a échoué (fallback utilisé) : %s", exc)
    else:
        effective_proxy = resolve_maps_proxy_url(proxy_url=proxy_url, config=config)
        effective_api_key = resolve_maps_proxy_api_key(api_key=api_key, config=config)
        if effective_proxy and origin_text and dest_text:
            headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"}
            if effective_api_key:
                headers["x-goog-api-key"] = effective_api_key
            try:
                resp = requests.post(
                    f"{effective_proxy}/routes/travel-minutes",
                    json={
                        "origin": origin_text,
                        "destination": dest_text,
                        "departure_time_iso": departure_time.isoformat() if departure_time is not None else None,
                        "mode": norm_mode,
                    },
                    headers=headers,
                    timeout=5.0,
                )
                resp.raise_for_status()
                body = resp.json()
                if isinstance(body, dict) and body.get("duration_minutes") is not None:
                    computed = max(0, min(360, int(round(float(body["duration_minutes"])))))
            except (requests.RequestException, ValueError, TypeError) as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                logger.debug(
                    "Proxy trajets indisponible (fallback utilisé) : %s%s",
                    type(exc).__name__,
                    f" HTTP {status_code}" if status_code is not None else "",
                )

    if computed is None:
        if origin_coords is not None and dest_coords is not None:
            computed = _estimate_travel_from_coords(origin_coords, dest_coords, norm_mode)
        elif fallback_minutes is not None:
            computed = max(0, min(360, int(fallback_minutes)))
        else:
            computed = DEFAULT_TRAVEL_FALLBACK_MINUTES.get(norm_mode, 20)

    if use_cache:
        _TRAVEL_MEMORY_CACHE[cache_key] = (_time.time(), computed)
        _write_disk_travel_cache(cache_key, computed, data_dir=data_dir)

    return computed
