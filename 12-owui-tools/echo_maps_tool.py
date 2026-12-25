# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Maps
author: Wilfried BARNAVON
version: 6.52.6.1
description: Composant système interne : ECHO Maps.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.52.6.1: Ajout avoid/route_preference/waypoints (max 10, ext_url Google api=1 max 9), multi-legs Valhalla, repli HTTP 400 OSRM et échantillonnage Haversine.
# 6.52.2.1: Waypoints (+to:) pour aligner Google Maps Embed sur Valhalla/OSRM (hors transit) et sélection alternates=2 la plus rapide/courte.
# 6.52.1.1: Ajout de UserValves.MAP_RENDERER ('google_embed' par défaut via EchoUI.map_viewer, 'maplibre' en option) pour lieux et itinéraires.
# 6.52.0.1: Remplacement de gemini_maps_grounding.py par echo_maps_tool.py 100% souverain (SearXNG map, Photon/Nominatim, Overpass par ID, Valhalla/OSRM, Transitous, MapLibre).
# 6.51.3.1: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.

import asyncio
import base64
import math
import re
import sys
import time
import weakref
from collections import OrderedDict
from typing import Any, Dict, List, Literal, Optional, Tuple, Union
from urllib.parse import quote

import httpx
import orjson
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, ValidationError

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")
from echo_constants import ECHO_SEARXNG_BASE_URL
from echo_core import echo_tool, wrap_tool_output
from echo_events import EchoEvents
import echo_i18n
from echo_ui import EchoUI


ECHO_TOOL_PACK = "maps"

# Politiques de cache TTL (secondes) et capacité LRU bornée
_CACHE_MAX_ENTRIES = 256
_TTL_STATIC_SEC = 86400
_TTL_ROUTE_SEC = 900
_TTL_TRANSIT_SEC = 300

# Hôtes publics soumis au fair-use (1 req/s minimum par hôte)
_PUBLIC_RATE_LIMIT_INTERVAL_SEC = 1.0
_OVERPASS_URL = "https://overpass-api.de/api/interpreter"
_PHOTON_URL = "https://photon.komoot.io/api/"
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
_VALHALLA_URL = "https://valhalla1.openstreetmap.de/route"
_OSRM_BASE_URL = "https://router.project-osrm.org/route/v1"
_TRANSITOUS_URL = "https://api.transitous.org/api/v1/plan"

_VALHALLA_COSTING = {
    "driving": "auto",
    "walking": "pedestrian",
    "bicycling": "bicycle",
}
_VALHALLA_LANG_MAP = {
    "fr": "fr-FR",
    "en": "en-US",
    "es": "es-ES",
    "de": "de-DE",
    "it": "it-IT",
    "pt": "pt-PT",
}
_OSRM_PROFILE = {
    "driving": "driving",
    "walking": "foot",
    "bicycling": "bike",
}
_ALLOWED_OSM_TYPES = {"node", "way", "relation"}
_ENRICHED_TAG_KEYS = ("opening_hours", "phone", "website", "cuisine", "wheelchair")
_MAX_PLACES = 8
_MAX_ROUTE_STEPS = 25
_MAX_EXPLICIT_WAYPOINTS = 10
_MAX_EXTERNAL_GOOGLE_WAYPOINTS = 9  # limite officielle Google Maps URLs api=1 desktop
_AVOID_OPTIONS = ("highways", "tolls", "ferries")
_OSRM_EXCLUDE_MAP = {"highways": "motorway", "tolls": "toll", "ferries": "ferry"}
_AVOID_LABELS_FR = {"highways": "autoroutes", "tolls": "péages", "ferries": "ferries"}
_SAMPLE_MIN_SPACING_KM = 0.8
_COORD_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$")

# État de cache LRU et verrous par boucle événementielle pour éviter les collisions inter-boucles
_MAPS_CACHE: "OrderedDict[str, Tuple[float, Any]]" = OrderedDict()
_LOOP_HOST_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)
_HOST_LAST_CALL: Dict[str, float] = {}


def _cache_get(key: str) -> Tuple[bool, Any]:
    """Lit une entrée non expirée dans le cache LRU et la promeut en fin de file."""
    entry = _MAPS_CACHE.get(key)
    if entry is None:
        return False, None
    expires_at, value = entry
    if time.monotonic() >= expires_at:
        _MAPS_CACHE.pop(key, None)
        return False, None
    _MAPS_CACHE.move_to_end(key)
    return True, value


def _cache_set(key: str, value: Any, ttl_sec: int) -> None:
    """Insère une entrée dans le cache LRU avec éviction des plus anciennes au-delà de la limite."""
    if ttl_sec <= 0:
        return
    expires_at = time.monotonic() + float(ttl_sec)
    if key in _MAPS_CACHE:
        _MAPS_CACHE.move_to_end(key)
    _MAPS_CACHE[key] = (expires_at, value)
    while len(_MAPS_CACHE) > _CACHE_MAX_ENTRIES:
        _MAPS_CACHE.popitem(last=False)


async def _rate_limit_host(
    host: str, min_interval: float = _PUBLIC_RATE_LIMIT_INTERVAL_SEC
) -> None:
    """Cadence les appels sortants vers un hôte public pour respecter les quotas fair-use."""
    loop = asyncio.get_running_loop()
    host_locks = _LOOP_HOST_LOCKS.get(loop)
    if host_locks is None:
        host_locks = {}
        _LOOP_HOST_LOCKS[loop] = host_locks
    lock = host_locks.get(host)
    if lock is None:
        lock = asyncio.Lock()
        host_locks[host] = lock

    async with lock:
        now = time.monotonic()
        last = _HOST_LAST_CALL.get(host, 0.0)
        wait_sec = min_interval - (now - last)
        if wait_sec > 0:
            await asyncio.sleep(wait_sec)
        _HOST_LAST_CALL[host] = time.monotonic()


def _build_headers(
    contact_info: str, extra: Optional[Dict[str, str]] = None
) -> Dict[str, str]:
    """Construit les en-têtes HTTP avec User-Agent fair-use conforme OSM/Transitous."""
    contact = (contact_info or "").strip() or "https://github.com/WilfriedBARNAVON/echo-framework"
    headers = {"User-Agent": f"ECHO-Framework/6 ({contact})"}
    if extra:
        headers.update(extra)
    return headers


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calcule la distance orthodromique en kilomètres entre deux coordonnées WGS84."""
    radius_km = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return radius_km * c


def _decode_polyline(encoded: str, precision: int = 6) -> List[List[float]]:
    """Décode une polyligne encodée (Valhalla precision 6, MOTIS/Transitous precision 7)."""
    if not encoded:
        return []
    factor = 10 ** precision
    coords: List[List[float]] = []
    index = 0
    lat = 0
    lng = 0
    length = len(encoded)

    while index < length:
        for is_lng in (False, True):
            shift = 0
            result = 0
            while index < length:
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            else:
                return coords
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lng:
                lng += delta
            else:
                lat += delta
        coords.append([lat / factor, lng / factor])

    return coords


def _coords_valid(points: List[List[float]]) -> bool:
    """Vérifie que les coordonnées décodées restent dans l'intervalle WGS84 valide."""
    return bool(points) and all(
        -90.0 <= p[0] <= 90.0 and -180.0 <= p[1] <= 180.0 for p in points
    )


def _format_address(addr: Any) -> str:
    """Normalise une adresse issue de SearXNG, Photon ou Nominatim en chaîne compacte."""
    if not addr:
        return ""
    if isinstance(addr, str):
        return addr.strip()
    if not isinstance(addr, dict):
        return ""

    # Format structuré Osm/Nominatim/SearXNG
    parts: List[str] = []
    house = str(addr.get("house_number") or addr.get("housenumber") or "").strip()
    road = str(addr.get("road") or addr.get("street") or "").strip()
    if house and road:
        parts.append(f"{house} {road}")
    elif road:
        parts.append(road)

    postcode = str(addr.get("postcode") or "").strip()
    locality = str(
        addr.get("city")
        or addr.get("town")
        or addr.get("village")
        or addr.get("municipality")
        or addr.get("hamlet")
        or ""
    ).strip()
    city_part = f"{postcode} {locality}".strip()
    if city_part:
        parts.append(city_part)

    country = str(addr.get("country") or "").strip()
    if country:
        parts.append(country)

    if parts:
        return ", ".join(parts)

    fallback = str(addr.get("display_name") or addr.get("name") or "").strip()
    return fallback


def _normalize_avoid(raw_avoid: Optional[List[str]]) -> Tuple[str, ...]:
    """Normalise, filtre et déduplique les options d'évitement selon l'ordre canonique."""
    if not raw_avoid:
        return ()
    requested = {str(opt).strip().lower() for opt in raw_avoid if opt is not None}
    return tuple(opt for opt in _AVOID_OPTIONS if opt in requested)


def _sample_route_waypoints(
    points: List[List[float]],
    distance_km: float,
    max_waypoints: int = 3,
) -> List[str]:
    """Échantillonne des points intermédiaires par distance cumulée Haversine."""
    if len(points) < 6 or distance_km < 2.0 or max_waypoints <= 0:
        return []
    cum_km: List[float] = [0.0]
    for i in range(1, len(points)):
        p_prev = points[i - 1]
        p_curr = points[i]
        cum_km.append(
            cum_km[-1] + _haversine_km(p_prev[0], p_prev[1], p_curr[0], p_curr[1])
        )
    total_km = cum_km[-1]
    if total_km < 2.0:
        return []
    fractions = (
        [0.25, 0.5, 0.75]
        if max_waypoints == 3
        else [i / (max_waypoints + 1) for i in range(1, max_waypoints + 1)]
    )
    sampled: List[str] = []
    seen = set()
    last_kept_km: Optional[float] = None
    last_idx = len(points) - 1
    for frac in fractions:
        target_km = frac * total_km
        best_idx = min(
            range(1, last_idx),
            key=lambda i: abs(cum_km[i] - target_km),
        )
        cur_km = cum_km[best_idx]
        if (
            cur_km < _SAMPLE_MIN_SPACING_KM
            or (total_km - cur_km) < _SAMPLE_MIN_SPACING_KM
        ):
            continue
        if (
            last_kept_km is not None
            and abs(cur_km - last_kept_km) < _SAMPLE_MIN_SPACING_KM
        ):
            continue
        pt = points[best_idx]
        coord = f"{pt[0]:.5f},{pt[1]:.5f}"
        if coord not in seen:
            seen.add(coord)
            sampled.append(coord)
            last_kept_km = cur_km
    return sampled


def _build_map_response(
    map_data: Dict[str, Any],
    title: str,
    lang: str,
    external_url: Optional[str] = None,
    external_label: str = "Google Maps",
) -> HTMLResponse:
    """Sérialise les données cartographiques et construit la réponse HTML MapLibre."""
    b64_payload = base64.b64encode(orjson.dumps(map_data)).decode("utf-8")
    html = EchoUI.build_rich_view_html(
        moteur="map",
        payload=b64_payload,
        title=title,
        lang=lang,
        external_url=external_url,
        external_label=external_label,
    )
    return HTMLResponse(content=html, headers={"Content-Disposition": "inline"})


class MapMarker(BaseModel):
    lat: float
    lng: float
    label: Optional[str] = None
    popup: Optional[str] = None
    color: Optional[str] = None


class MapPolyline(BaseModel):
    points: List[Tuple[float, float]]
    label: Optional[str] = None
    color: Optional[str] = None
    dashed: bool = False


class Tools:
    class Valves(BaseModel):
        MAPS_TIMEOUT: int = Field(
            default=30,
            description="Délai d'attente maximum (secondes) pour les requêtes cartographiques.",
        )
        CONTACT_INFO: str = Field(
            default="https://github.com/WilfriedBARNAVON/echo-framework",
            description="Contact inclus dans le User-Agent pour le fair-use OSM/Nominatim/Transitous.",
        )
        ENABLE_OVERPASS_ENRICHMENT: bool = Field(
            default=True,
            description="Enrichit les lieux avec horaires/téléphone/site web via Overpass (requête par ID OSM).",
        )

    class UserValves(BaseModel):
        MAP_RENDERER: Literal["google_embed", "maplibre"] = Field(
            default="google_embed",
            description="Moteur d'affichage de la carte pour lieux et itinéraires (google_embed ou maplibre).",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.user_valves = self.UserValves()

    @staticmethod
    def _extract_osm_ref(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Extrait la référence OSM (type, id) depuis un résultat SearXNG ou Nominatim."""
        osm_raw = item.get("osm")
        if isinstance(osm_raw, dict):
            osm_type = str(osm_raw.get("type") or "").strip().lower()
            osm_id = osm_raw.get("id")
            if osm_type in _ALLOWED_OSM_TYPES and str(osm_id or "").isdigit():
                return {"type": osm_type, "id": int(osm_id)}

        osm_type = str(item.get("osm_type") or "").strip().lower()
        osm_id = item.get("osm_id")
        if osm_type in _ALLOWED_OSM_TYPES and str(osm_id or "").isdigit():
            return {"type": osm_type, "id": int(osm_id)}
        return None

    @staticmethod
    def _parse_float(value: Any) -> Optional[float]:
        """Convertit une valeur en float fini, sinon retourne None."""
        if value is None or isinstance(value, bool):
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(parsed):
            return None
        return parsed

    @classmethod
    async def _search_searxng_places(
        cls,
        query: str,
        timeout: float,
        contact_info: str,
    ) -> List[Dict[str, Any]]:
        """Interroge SearXNG local en catégorie 'map' et retourne jusqu'à 8 lieux géolocalisés."""
        cache_key = f"searxng_map:{query.lower()}"
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        places: List[Dict[str, Any]] = []
        url = f"{ECHO_SEARXNG_BASE_URL.rstrip('/')}/search"
        try:
            async with httpx.AsyncClient(timeout=min(timeout, 15.0)) as client:
                resp = await client.post(
                    url,
                    data={"q": query, "categories": "map", "format": "json"},
                    headers=_build_headers(contact_info),
                )
            if resp.status_code != 200:
                return []
            payload = resp.json()
            for item in payload.get("results") or []:
                if not isinstance(item, dict):
                    continue
                lat = cls._parse_float(item.get("latitude"))
                lon = cls._parse_float(item.get("longitude"))
                if lat is None or lon is None:
                    continue
                title = str(item.get("title") or "").strip() or query
                address = _format_address(item.get("address"))
                place: Dict[str, Any] = {
                    "title": title,
                    "address": address,
                    "latitude": lat,
                    "longitude": lon,
                    "url": str(item.get("url") or "").strip(),
                    "engine": str(item.get("engine") or "searxng").strip() or "searxng",
                }
                osm_ref = cls._extract_osm_ref(item)
                if osm_ref:
                    place["osm"] = osm_ref
                places.append(place)
                if len(places) >= _MAX_PLACES:
                    break
        except Exception:
            return []

        if places:
            _cache_set(cache_key, places, _TTL_STATIC_SEC)
        return places

    @classmethod
    async def _search_photon_places(
        cls,
        query: str,
        latitude: Optional[float],
        longitude: Optional[float],
        limit: int,
        timeout: float,
        contact_info: str,
    ) -> List[Dict[str, Any]]:
        """Recherche des lieux via Photon (Komoot/OSM) avec biais géographique optionnel."""
        bias_key = (
            f"{round(latitude, 3)},{round(longitude, 3)}"
            if latitude is not None and longitude is not None
            else "none"
        )
        cache_key = f"photon:{limit}:{bias_key}:{query.lower()}"
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        params: Dict[str, Any] = {"q": query, "limit": limit}
        if latitude is not None and longitude is not None:
            params["lat"] = latitude
            params["lon"] = longitude

        places: List[Dict[str, Any]] = []
        try:
            async with httpx.AsyncClient(timeout=min(timeout, 10.0)) as client:
                resp = await client.get(
                    _PHOTON_URL,
                    params=params,
                    headers=_build_headers(contact_info),
                )
            if resp.status_code != 200:
                return []
            pdata = resp.json()
            for feat in pdata.get("features") or []:
                if not isinstance(feat, dict):
                    continue
                coords = (feat.get("geometry") or {}).get("coordinates")
                if not isinstance(coords, list) or len(coords) < 2:
                    continue
                lon = cls._parse_float(coords[0])
                lat = cls._parse_float(coords[1])
                if lat is None or lon is None:
                    continue
                props = feat.get("properties") or {}
                title = str(props.get("name") or props.get("street") or "").strip() or query
                address = _format_address(props)
                osm_type_short = str(props.get("osm_type") or "").strip().upper()
                osm_type_map = {"N": "node", "W": "way", "R": "relation"}
                osm_type = osm_type_map.get(osm_type_short, "")
                osm_id = props.get("osm_id")
                place: Dict[str, Any] = {
                    "title": title,
                    "address": address,
                    "latitude": lat,
                    "longitude": lon,
                    "url": "",
                    "engine": "photon",
                }
                if osm_type in _ALLOWED_OSM_TYPES and str(osm_id or "").isdigit():
                    place["osm"] = {"type": osm_type, "id": int(osm_id)}
                    place["url"] = f"https://www.openstreetmap.org/{osm_type}/{int(osm_id)}"
                places.append(place)
                if len(places) >= limit:
                    break
        except Exception:
            return []

        if places:
            _cache_set(cache_key, places, _TTL_STATIC_SEC)
        return places

    @classmethod
    async def _search_nominatim_places(
        cls,
        query: str,
        limit: int,
        timeout: float,
        contact_info: str,
    ) -> List[Dict[str, Any]]:
        """Recherche des lieux via Nominatim public avec rate-limiting fair-use."""
        cache_key = f"nominatim:{limit}:{query.lower()}"
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        places: List[Dict[str, Any]] = []
        params = {
            "q": query,
            "format": "json",
            "addressdetails": 1,
            "limit": limit,
        }
        try:
            await _rate_limit_host("nominatim.openstreetmap.org")
            async with httpx.AsyncClient(timeout=min(timeout, 10.0)) as client:
                resp = await client.get(
                    _NOMINATIM_URL,
                    params=params,
                    headers=_build_headers(contact_info),
                )
            if resp.status_code != 200:
                return []
            ndata = resp.json()
            if not isinstance(ndata, list):
                return []
            for item in ndata:
                if not isinstance(item, dict):
                    continue
                lat = cls._parse_float(item.get("lat"))
                lon = cls._parse_float(item.get("lon"))
                if lat is None or lon is None:
                    continue
                display = str(item.get("display_name") or "").strip()
                title = str(item.get("name") or "").strip() or (
                    display.split(",")[0].strip() if display else query
                )
                address = _format_address(item.get("address")) or display
                place: Dict[str, Any] = {
                    "title": title,
                    "address": address,
                    "latitude": lat,
                    "longitude": lon,
                    "url": "",
                    "engine": "nominatim",
                }
                osm_ref = cls._extract_osm_ref(item)
                if osm_ref:
                    place["osm"] = osm_ref
                    place["url"] = (
                        f"https://www.openstreetmap.org/{osm_ref['type']}/{osm_ref['id']}"
                    )
                places.append(place)
                if len(places) >= limit:
                    break
        except Exception:
            return []

        if places:
            _cache_set(cache_key, places, _TTL_STATIC_SEC)
        return places

    @classmethod
    async def _search_places(
        cls,
        query: str,
        latitude: Optional[float],
        longitude: Optional[float],
        lang: str,
        timeout: float,
        contact_info: str,
    ) -> List[Dict[str, Any]]:
        """Recherche jusqu'à 8 lieux via SearXNG map, puis fallback Photon et Nominatim."""
        del lang  # Réservé pour d'éventuels paramètres linguistiques locaux
        places = await cls._search_searxng_places(query, timeout, contact_info)
        if not places:
            places = await cls._search_photon_places(
                query, latitude, longitude, _MAX_PLACES, timeout, contact_info
            )
        if not places:
            places = await cls._search_nominatim_places(
                query, _MAX_PLACES, timeout, contact_info
            )

        if not places:
            return []

        # Clonage léger avant enrichissement/tri pour éviter de muter les entrées en cache
        enriched = [dict(p) for p in places]
        if latitude is not None and longitude is not None:
            for p in enriched:
                p["distance_km"] = round(
                    _haversine_km(latitude, longitude, p["latitude"], p["longitude"]),
                    2,
                )
            enriched.sort(key=lambda item: item.get("distance_km", float("inf")))
        return enriched[:_MAX_PLACES]

    @classmethod
    async def _geocode_place(
        cls,
        text: str,
        timeout: float,
        contact_info: str,
    ) -> Optional[Tuple[float, float]]:
        """Résout un lieu ou couple 'lat, lng' en (lat, lng) via SearXNG, Photon puis Nominatim."""
        clean = (text or "").strip()
        if not clean:
            return None
        coord_match = _COORD_RE.match(clean)
        if coord_match:
            lat = float(coord_match.group(1))
            lon = float(coord_match.group(2))
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return lat, lon
            return None

        cache_key = f"geocode:{clean.lower()}"
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        for fetcher in (
            lambda: cls._search_searxng_places(clean, timeout, contact_info),
            lambda: cls._search_photon_places(clean, None, None, 1, timeout, contact_info),
            lambda: cls._search_nominatim_places(clean, 1, timeout, contact_info),
        ):
            results = await fetcher()
            if results:
                coords = (results[0]["latitude"], results[0]["longitude"])
                _cache_set(cache_key, coords, _TTL_STATIC_SEC)
                return coords
        return None

    @classmethod
    async def _enrich_overpass_tags(
        cls,
        places: List[Dict[str, Any]],
        timeout: float,
        contact_info: str,
    ) -> List[Dict[str, Any]]:
        """Enrichit les lieux possédant un ID OSM via une requête Overpass unique groupée."""
        refs: List[Tuple[str, int]] = []
        seen = set()
        for place in places:
            osm = place.get("osm")
            if not isinstance(osm, dict):
                continue
            osm_type = str(osm.get("type") or "").strip().lower()
            osm_id = osm.get("id")
            if osm_type in _ALLOWED_OSM_TYPES and isinstance(osm_id, int):
                pair = (osm_type, osm_id)
                if pair not in seen:
                    seen.add(pair)
                    refs.append(pair)

        if not refs:
            return places

        cache_key = "overpass:" + ",".join(f"{t}:{i}" for t, i in sorted(refs))
        hit, tags_by_ref = _cache_get(cache_key)
        if not hit:
            statements = "".join(f"{osm_type}({osm_id});" for osm_type, osm_id in refs)
            ql = f"[out:json][timeout:6];({statements});out tags;"
            tags_by_ref = {}
            try:
                await _rate_limit_host("overpass-api.de")
                async with httpx.AsyncClient(timeout=min(timeout, 10.0)) as client:
                    resp = await client.post(
                        _OVERPASS_URL,
                        data={"data": ql},
                        headers=_build_headers(contact_info),
                    )
                if resp.status_code == 200:
                    odata = resp.json()
                    for elem in odata.get("elements") or []:
                        if not isinstance(elem, dict):
                            continue
                        etype = str(elem.get("type") or "").lower()
                        eid = elem.get("id")
                        raw_tags = elem.get("tags")
                        if (
                            etype in _ALLOWED_OSM_TYPES
                            and isinstance(eid, int)
                            and isinstance(raw_tags, dict)
                        ):
                            extracted: Dict[str, str] = {}
                            if raw_tags.get("opening_hours"):
                                extracted["opening_hours"] = str(raw_tags["opening_hours"]).strip()
                            phone = raw_tags.get("phone") or raw_tags.get("contact:phone")
                            if phone:
                                extracted["phone"] = str(phone).strip()
                            website = raw_tags.get("website") or raw_tags.get("contact:website")
                            if website:
                                extracted["website"] = str(website).strip()
                            if raw_tags.get("cuisine"):
                                extracted["cuisine"] = str(raw_tags["cuisine"]).strip()
                            if raw_tags.get("wheelchair"):
                                extracted["wheelchair"] = str(raw_tags["wheelchair"]).strip()
                            if extracted:
                                tags_by_ref[f"{etype}:{eid}"] = extracted
                    _cache_set(cache_key, tags_by_ref, _TTL_STATIC_SEC)
            except Exception:
                return places

        if not tags_by_ref:
            return places

        for place in places:
            osm = place.get("osm")
            if not isinstance(osm, dict):
                continue
            ref_key = f"{osm.get('type')}:{osm.get('id')}"
            if ref_key in tags_by_ref:
                place["tags"] = dict(tags_by_ref[ref_key])
        return places

    @classmethod
    async def _fetch_valhalla_route(
        cls,
        orig: Tuple[float, float],
        dest: Tuple[float, float],
        travel_mode: str,
        lang: str,
        timeout: float,
        contact_info: str,
        avoid: Tuple[str, ...] = (),
        route_preference: str = "fastest",
        waypoints: Optional[List[Tuple[float, float]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Calcule un itinéraire via Valhalla public (auto/piéton/vélo) avec instructions."""
        costing = _VALHALLA_COSTING.get(travel_mode)
        if not costing:
            return None
        base_lang = (lang or "en").split("-")[0].lower()
        valhalla_lang = _VALHALLA_LANG_MAP.get(base_lang, "en-US")
        wp_list = list(waypoints or [])
        wp_key = ";".join(f"{w[0]:.5f},{w[1]:.5f}" for w in wp_list)
        avoid_key = ",".join(avoid)
        cache_key = (
            f"valhalla:{costing}:{valhalla_lang}:{route_preference}:{avoid_key}:"
            f"{orig[0]:.5f},{orig[1]:.5f}|[{wp_key}]->{dest[0]:.5f},{dest[1]:.5f}"
        )
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        all_locations = [orig, *wp_list, dest]
        body: Dict[str, Any] = {
            "locations": [{"lat": p[0], "lon": p[1]} for p in all_locations],
            "costing": costing,
            "directions_options": {"units": "kilometers", "language": valhalla_lang},
        }
        if not wp_list:
            body["alternates"] = 2

        costing_opts: Dict[str, Any] = {}
        if costing == "auto":
            if "highways" in avoid:
                costing_opts["use_highways"] = 0.0
            if "tolls" in avoid:
                costing_opts["use_tolls"] = 0.0
            if "ferries" in avoid:
                costing_opts["use_ferry"] = 0.0
            if route_preference == "shortest":
                costing_opts["shortest"] = True
        elif costing in ("pedestrian", "bicycle"):
            if "ferries" in avoid:
                costing_opts["use_ferry"] = 0.0
            if route_preference == "shortest":
                costing_opts["shortest"] = True
        if costing_opts:
            body["costing_options"] = {costing: costing_opts}

        try:
            await _rate_limit_host("valhalla1.openstreetmap.de")
            async with httpx.AsyncClient(timeout=min(timeout, 12.0)) as client:
                resp = await client.post(
                    _VALHALLA_URL,
                    json=body,
                    headers=_build_headers(
                        contact_info, extra={"X-Client-Id": "ECHO-Framework"}
                    ),
                )
            if resp.status_code != 200:
                return None
            vdata = resp.json()
            candidate_trips: List[Dict[str, Any]] = []
            main_trip = vdata.get("trip")
            if isinstance(main_trip, dict):
                candidate_trips.append(main_trip)
            for alt in (vdata.get("alternates") or []):
                if isinstance(alt, dict) and isinstance(alt.get("trip"), dict):
                    candidate_trips.append(alt["trip"])
            if not candidate_trips:
                return None

            scored_candidates: List[Tuple[Tuple[float, float], Dict[str, Any]]] = []
            for trip in candidate_trips:
                legs = trip.get("legs") or []
                if not legs:
                    continue
                all_points: List[List[float]] = []
                valid_trip = True
                for leg in legs:
                    if not isinstance(leg, dict):
                        continue
                    leg_pts = _decode_polyline(leg.get("shape") or "", precision=6)
                    if not leg_pts or not _coords_valid(leg_pts):
                        valid_trip = False
                        break
                    if all_points and leg_pts[0] == all_points[-1]:
                        leg_pts = leg_pts[1:]
                    all_points.extend(leg_pts)
                if not valid_trip or len(all_points) < 2:
                    continue
                summary = trip.get("summary") or {}
                raw_time = float(summary.get("time") or float("inf"))
                raw_len = float(summary.get("length") or float("inf"))
                rank = (
                    (raw_len, raw_time)
                    if route_preference == "shortest"
                    else (raw_time, raw_len)
                )
                scored_candidates.append(
                    (
                        rank,
                        {
                            "legs": legs,
                            "points": all_points,
                            "distance_km": round(float(summary.get("length") or 0.0), 1),
                            "duration_min": round(float(summary.get("time") or 0.0) / 60.0),
                        },
                    )
                )

            if not scored_candidates:
                return None

            scored_candidates.sort(key=lambda item: item[0])
            chosen = scored_candidates[0][1]
            chosen_key = (chosen["distance_km"], chosen["duration_min"])
            alternatives: List[Dict[str, Any]] = []
            seen_alts = {chosen_key}
            for _, cand in scored_candidates[1:]:
                alt_key = (cand["distance_km"], cand["duration_min"])
                if alt_key in seen_alts:
                    continue
                seen_alts.add(alt_key)
                alternatives.append(
                    {
                        "distance_km": cand["distance_km"],
                        "duration_min": cand["duration_min"],
                    }
                )
                if len(alternatives) >= 2:
                    break

            steps: List[str] = []
            for leg in chosen["legs"]:
                if not isinstance(leg, dict):
                    continue
                for man in (leg.get("maneuvers") or []):
                    if len(steps) >= _MAX_ROUTE_STEPS:
                        break
                    if not isinstance(man, dict):
                        continue
                    instr = str(man.get("instruction") or "").strip()
                    length_km = float(man.get("length") or 0.0)
                    if instr:
                        if length_km >= 0.05:
                            steps.append(f"{instr} ({length_km:.1f} km)")
                        else:
                            steps.append(instr)
                if len(steps) >= _MAX_ROUTE_STEPS:
                    break

            result = {
                "points": chosen["points"],
                "distance_km": chosen["distance_km"],
                "duration_min": chosen["duration_min"],
                "steps": steps,
                "provider": "valhalla",
                "alternatives": alternatives,
                "avoid_applied": True,
            }
            _cache_set(cache_key, result, _TTL_ROUTE_SEC)
            return result
        except Exception:
            return None

    @classmethod
    async def _fetch_osrm_route(
        cls,
        orig: Tuple[float, float],
        dest: Tuple[float, float],
        travel_mode: str,
        timeout: float,
        contact_info: str,
        avoid: Tuple[str, ...] = (),
        route_preference: str = "fastest",
        waypoints: Optional[List[Tuple[float, float]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Calcule un tracé routier/piéton/vélo via OSRM public (fallback de Valhalla)."""
        profile = _OSRM_PROFILE.get(travel_mode)
        if not profile:
            return None
        wp_list = list(waypoints or [])
        wp_key = ";".join(f"{w[0]:.5f},{w[1]:.5f}" for w in wp_list)
        avoid_key = ",".join(avoid)
        cache_key = (
            f"osrm:{profile}:{route_preference}:{avoid_key}:"
            f"{orig[0]:.5f},{orig[1]:.5f}|[{wp_key}]->{dest[0]:.5f},{dest[1]:.5f}"
        )
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        all_coords = [orig, *wp_list, dest]
        coords_str = ";".join(f"{lon},{lat}" for lat, lon in all_coords)
        base_params = "overview=full&geometries=geojson&steps=true"
        if not wp_list:
            base_params += "&alternatives=true"

        attempts: List[Tuple[List[str], Tuple[str, ...]]] = []
        if travel_mode == "driving" and avoid:
            mapped = [_OSRM_EXCLUDE_MAP[a] for a in avoid if a in _OSRM_EXCLUDE_MAP]
            if mapped:
                attempts.append((mapped, avoid))
            if "highways" in avoid and len(avoid) > 1:
                attempts.append((["motorway"], ("highways",)))
            attempts.append(([], ()))
        else:
            attempts.append(([], ()))

        try:
            resp = None
            applied_avoid: Tuple[str, ...] = ()
            async with httpx.AsyncClient(timeout=min(timeout, 10.0)) as client:
                for idx, (excl_list, excl_avoid) in enumerate(attempts):
                    params = base_params
                    if excl_list:
                        params += f"&exclude={','.join(excl_list)}"
                    url = f"{_OSRM_BASE_URL}/{profile}/{coords_str}?{params}"
                    resp = await client.get(url, headers=_build_headers(contact_info))
                    if resp.status_code == 400 and idx < len(attempts) - 1:
                        continue
                    if resp.status_code != 200:
                        return None
                    applied_avoid = excl_avoid
                    break
            if resp is None or resp.status_code != 200:
                return None

            rdata = resp.json()
            routes = rdata.get("routes") or []
            if not routes:
                return None

            scored_routes: List[Tuple[Tuple[float, float], Dict[str, Any]]] = []
            for route in routes:
                if not isinstance(route, dict):
                    continue
                raw_coords = (route.get("geometry") or {}).get("coordinates") or []
                points = [
                    [float(c[1]), float(c[0])]
                    for c in raw_coords
                    if isinstance(c, list) and len(c) >= 2
                ]
                if len(points) < 2:
                    continue
                dist = float(route.get("distance") or 0.0)
                dur = float(route.get("duration") or 0.0)
                rank = (dist, dur) if route_preference == "shortest" else (dur, dist)
                scored_routes.append(
                    (
                        rank,
                        {
                            "route": route,
                            "points": points,
                            "distance_km": round(dist / 1000.0, 1),
                            "duration_min": round(dur / 60.0),
                        },
                    )
                )
            if not scored_routes:
                return None

            scored_routes.sort(key=lambda item: item[0])
            chosen = scored_routes[0][1]
            r0 = chosen["route"]
            chosen_key = (chosen["distance_km"], chosen["duration_min"])
            alternatives: List[Dict[str, Any]] = []
            seen_alts = {chosen_key}
            for _, cand in scored_routes[1:]:
                alt_key = (cand["distance_km"], cand["duration_min"])
                if alt_key in seen_alts:
                    continue
                seen_alts.add(alt_key)
                alternatives.append(
                    {
                        "distance_km": cand["distance_km"],
                        "duration_min": cand["duration_min"],
                    }
                )
                if len(alternatives) >= 2:
                    break

            avoid_applied = True
            avoid_warning: Optional[str] = None
            if avoid and len(applied_avoid) < len(avoid):
                avoid_applied = False
                unsupported = [
                    _AVOID_LABELS_FR.get(a, a) for a in avoid if a not in applied_avoid
                ]
                avoid_warning = (
                    "OSRM public n'a pas pu appliquer l'évitement : "
                    + ", ".join(unsupported)
                    + "."
                )

            steps: List[str] = []
            for leg in r0.get("legs") or []:
                for step in (leg.get("steps") or []):
                    if len(steps) >= _MAX_ROUTE_STEPS:
                        break
                    man = step.get("maneuver") or {}
                    m_type = str(man.get("type") or "").strip()
                    m_mod = str(man.get("modifier") or "").strip()
                    road_name = str(step.get("name") or "").strip()
                    dist_m = float(step.get("distance") or 0.0)
                    label = " ".join(part for part in (m_type, m_mod) if part)
                    if road_name:
                        label = f"{label} -> {road_name}" if label else road_name
                    if label:
                        if dist_m >= 50.0:
                            steps.append(f"{label} ({dist_m / 1000.0:.1f} km)")
                        else:
                            steps.append(label)
                if len(steps) >= _MAX_ROUTE_STEPS:
                    break

            result: Dict[str, Any] = {
                "points": chosen["points"],
                "distance_km": chosen["distance_km"],
                "duration_min": chosen["duration_min"],
                "steps": steps,
                "provider": "osrm",
                "alternatives": alternatives,
                "avoid_applied": avoid_applied,
            }
            if avoid_warning is not None:
                result["avoid_warning"] = avoid_warning
            _cache_set(cache_key, result, _TTL_ROUTE_SEC)
            return result
        except Exception:
            return None

    @classmethod
    async def _fetch_transitous_route(
        cls,
        orig: Tuple[float, float],
        dest: Tuple[float, float],
        timeout: float,
        contact_info: str,
    ) -> Optional[Dict[str, Any]]:
        """Calcule un itinéraire en transports en commun via Transitous (MOTIS v2)."""
        cache_key = (
            f"transitous:{orig[0]:.5f},{orig[1]:.5f}->{dest[0]:.5f},{dest[1]:.5f}"
        )
        hit, cached = _cache_get(cache_key)
        if hit:
            return cached

        params = {
            "fromPlace": f"{orig[0]},{orig[1]}",
            "toPlace": f"{dest[0]},{dest[1]}",
        }
        try:
            await _rate_limit_host("api.transitous.org")
            async with httpx.AsyncClient(timeout=min(timeout, 15.0)) as client:
                resp = await client.get(
                    _TRANSITOUS_URL,
                    params=params,
                    headers=_build_headers(contact_info),
                )
            if resp.status_code != 200:
                return None
            tdata = resp.json()
            itineraries = (tdata.get("plan") or {}).get("itineraries") or []
            if not itineraries:
                return None
            itin = itineraries[0]
            raw_legs = itin.get("legs") or []
            if not raw_legs:
                return None

            parsed_legs: List[Dict[str, Any]] = []
            for leg in raw_legs:
                if not isinstance(leg, dict):
                    continue
                geom = leg.get("legGeometry") or {}
                encoded = str(geom.get("points") or "")
                explicit_prec = geom.get("precision")
                if explicit_prec is not None:
                    prec = int(explicit_prec)
                    points = _decode_polyline(encoded, precision=prec)
                else:
                    # MOTIS v2 / Transitous encode généralement en précision 7 (fallback 6 si hors bornes)
                    points = _decode_polyline(encoded, precision=7)
                    if encoded and not _coords_valid(points):
                        alt_points = _decode_polyline(encoded, precision=6)
                        if _coords_valid(alt_points):
                            points = alt_points

                from_obj = leg.get("from") or {}
                to_obj = leg.get("to") or {}
                leg_dur_sec = float(leg.get("duration") or 0.0)
                parsed_legs.append(
                    {
                        "mode": str(leg.get("mode") or "WALK").upper(),
                        "route_name": str(
                            leg.get("routeShortName") or leg.get("routeLongName") or ""
                        ).strip(),
                        "from_name": str(from_obj.get("name") or "").strip(),
                        "to_name": str(to_obj.get("name") or "").strip(),
                        "from_lat": cls._parse_float(from_obj.get("lat")),
                        "from_lon": cls._parse_float(from_obj.get("lon")),
                        "to_lat": cls._parse_float(to_obj.get("lat")),
                        "to_lon": cls._parse_float(to_obj.get("lon")),
                        "duration_min": round(leg_dur_sec / 60.0),
                        "points": points if _coords_valid(points) else [],
                    }
                )

            if not parsed_legs:
                return None

            duration_min = round(float(itin.get("duration") or 0.0) / 60.0)
            result = {
                "duration_min": duration_min,
                "start_time": str(itin.get("startTime") or "").strip(),
                "end_time": str(itin.get("endTime") or "").strip(),
                "legs": parsed_legs,
                "provider": "transitous",
            }
            _cache_set(cache_key, result, _TTL_TRANSIT_SEC)
            return result
        except Exception:
            return None

    @staticmethod
    def _format_places_markdown(places: List[Dict[str, Any]], query: str) -> str:
        """Formate la liste des lieux et tags OSM enrichis en Markdown structuré."""
        lines = [f"**Résultats cartographiques pour « {query} » ({len(places)}) :**\n"]
        for idx, place in enumerate(places, start=1):
            title = place["title"]
            url = place.get("url") or ""
            header = f"{idx}. **[{title}]({url})**" if url else f"{idx}. **{title}**"
            lines.append(header)
            details: List[str] = []
            if place.get("address"):
                details.append(f"Adresse : {place['address']}")
            details.append(f"Coordonnées : `{place['latitude']:.5f}, {place['longitude']:.5f}`")
            if place.get("distance_km") is not None:
                details.append(f"Distance : {place['distance_km']:.2f} km")
            tags = place.get("tags") or {}
            for key in _ENRICHED_TAG_KEYS:
                if tags.get(key):
                    details.append(f"{key} : {tags[key]}")
            if place.get("engine"):
                details.append(f"Source : {place['engine']}")
            lines.append("   - " + " | ".join(details))
        lines.append(
            "\n*Note : Pour les avis utilisateurs ou horaires exceptionnels, compléter via `search_web`.*"
        )
        return "\n".join(lines)

    @echo_tool(on_demand=True)
    async def search_show_maps(
        self,
        query: Optional[str] = None,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        origin: Optional[str] = None,
        destination: Optional[str] = None,
        travel_mode: Literal["driving", "walking", "bicycling", "transit"] = "driving",
        avoid: Optional[List[Literal["tolls", "highways", "ferries"]]] = None,
        route_preference: Literal["fastest", "shortest"] = "fastest",
        waypoints: Optional[List[str]] = None,
        markers: Optional[List[Dict[str, Any]]] = None,
        polylines: Optional[List[Dict[str, Any]]] = None,
        title: Optional[str] = None,
        print_map: bool = True,
        __user__: dict = {},
        __metadata__: dict = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> Union[dict, Tuple[Any, dict]]:
        """Recherche des lieux, calcule des itinéraires (auto, pied, vélo, transports, étapes, évitements) et affiche une carte interactive."""
        user_id = __user__.get("id", "system")
        lang = echo_i18n.resolve_backend_lang(
            user_id=None if user_id == "system" else user_id,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        events = EchoEvents(__event_emitter__, __event_call__)
        suppress_ui = (__metadata__ or {}).get("_echo_suppress_map_ui", False)
        timeout = float(self.valves.MAPS_TIMEOUT)
        contact_info = self.valves.CONTACT_INFO
        raw_uv = (__user__ or {}).get("valves") if isinstance(__user__, dict) else None
        if isinstance(raw_uv, dict):
            uv_renderer = raw_uv.get("MAP_RENDERER")
        else:
            uv_renderer = getattr(raw_uv, "MAP_RENDERER", None)
        map_renderer = (
            uv_renderer
            if uv_renderer in ("google_embed", "maplibre")
            else self.user_valves.MAP_RENDERER
        )

        clean_query = (query or "").strip()
        clean_origin = (origin or "").strip()
        clean_dest = (destination or "").strip()
        has_route = bool(clean_origin and clean_dest)
        has_custom = bool(markers or polylines)
        # Biais géographique appliqué uniquement si latitude et longitude sont toutes deux fournies
        has_bias = latitude is not None and longitude is not None
        bias_lat = float(latitude) if has_bias else None
        bias_lon = float(longitude) if has_bias else None

        # 1. Garde d'entrée
        if not clean_query and not has_route and not has_custom:
            return wrap_tool_output(
                text=(
                    "❌ Paramètres insuffisants : fournir `query`, le couple `origin`+`destination`, "
                    "ou des données cartographiques `markers`/`polylines`."
                ),
                status={"status": "error", "error_code": "invalid_arguments"},
            )

        # 2. Mode Carte Custom (markers / polylines sans itinéraire)
        if has_custom and not has_route:
            try:
                valid_markers = [
                    MapMarker(**m).model_dump(exclude_none=True)
                    for m in (markers or [])
                ]
                valid_polylines = [
                    MapPolyline(**p).model_dump(exclude_none=True)
                    for p in (polylines or [])
                ]
            except (ValidationError, TypeError) as exc:
                return wrap_tool_output(
                    text=f"❌ Données cartographiques invalides : {exc}",
                    status={"status": "error", "error_code": "invalid_arguments"},
                )

            map_data: Dict[str, Any] = {
                "markers": valid_markers,
                "polylines": valid_polylines,
            }
            if has_bias:
                map_data["center"] = [bias_lat, bias_lon]

            ext_url: Optional[str] = None
            if valid_markers:
                ext_url = (
                    "https://www.google.com/maps/search/?api=1&query="
                    f"{valid_markers[0]['lat']},{valid_markers[0]['lng']}"
                )
            elif valid_polylines and valid_polylines[0].get("points"):
                pt0 = valid_polylines[0]["points"][0]
                ext_url = f"https://www.google.com/maps/search/?api=1&query={pt0[0]},{pt0[1]}"

            await events.status(echo_i18n.t("echo.tool.maps.ready", lang), done=True)
            summary_text = (
                "Carte interactive personnalisée générée "
                f"({len(valid_markers)} marqueur(s), {len(valid_polylines)} polyligne(s))."
            )
            if ext_url:
                summary_text += f"\n\n[Ouvrir dans Google Maps]({ext_url})"
            status_dict = {
                "status": "success",
                "mode": "custom_map",
                "markers_count": len(valid_markers),
                "polylines_count": len(valid_polylines),
            }
            if print_map and not suppress_ui:
                return (
                    _build_map_response(
                        map_data=map_data,
                        title=title or clean_query or "ECHO Map",
                        lang=lang,
                        external_url=ext_url,
                        external_label="Google Maps",
                    ),
                    wrap_tool_output(text=summary_text, status=status_dict),
                )
            return wrap_tool_output(text=summary_text, status=status_dict)

        try:
            # 3. Mode Itinéraire (origin + destination)
            if has_route:
                raw_waypoints = [
                    str(w).strip() for w in (waypoints or []) if str(w).strip()
                ]
                if len(raw_waypoints) > _MAX_EXPLICIT_WAYPOINTS:
                    return wrap_tool_output(
                        text=(
                            f"❌ Nombre d'étapes invalide : maximum {_MAX_EXPLICIT_WAYPOINTS} "
                            f"étapes autorisées ({len(raw_waypoints)} fournies)."
                        ),
                        status={"status": "error", "error_code": "invalid_arguments"},
                    )

                requested_avoid = _normalize_avoid(avoid)
                ignored_notes: List[str] = []
                if travel_mode == "transit":
                    effective_avoid: Tuple[str, ...] = ()
                    effective_waypoints: List[str] = []
                    if requested_avoid:
                        labels = ", ".join(
                            _AVOID_LABELS_FR.get(a, a) for a in requested_avoid
                        )
                        ignored_notes.append(
                            f"Évitements ignorés en mode transit : {labels}."
                        )
                    if raw_waypoints:
                        ignored_notes.append(
                            f"{len(raw_waypoints)} étape(s) ignorée(s) en mode transit."
                        )
                elif travel_mode in ("walking", "bicycling"):
                    effective_avoid = tuple(
                        a for a in requested_avoid if a == "ferries"
                    )
                    ignored_avoid = [a for a in requested_avoid if a != "ferries"]
                    if ignored_avoid:
                        labels = ", ".join(
                            _AVOID_LABELS_FR.get(a, a) for a in ignored_avoid
                        )
                        ignored_notes.append(
                            f"Évitements ignorés en mode {travel_mode} : {labels}."
                        )
                    effective_waypoints = raw_waypoints
                else:
                    effective_avoid = requested_avoid
                    effective_waypoints = raw_waypoints

                effective_query = (
                    clean_query
                    or f"Itinéraire de {clean_origin} à {clean_dest} ({travel_mode})"
                )
                await events.status(
                    echo_i18n.t("echo.tool.maps.exploring", lang, query=effective_query)
                )
                ext_url = (
                    "https://www.google.com/maps/dir/?api=1"
                    f"&origin={quote(clean_origin)}"
                    f"&destination={quote(clean_dest)}"
                    f"&travelmode={travel_mode}"
                )

                geocode_targets = [clean_origin, *effective_waypoints, clean_dest]
                geocode_results = await asyncio.gather(
                    *(
                        self._geocode_place(place, timeout, contact_info)
                        for place in geocode_targets
                    )
                )
                orig_coords = geocode_results[0]
                wp_results = geocode_results[1:-1]
                dest_coords = geocode_results[-1]

                missing = []
                if not orig_coords:
                    missing.append(f"départ ({clean_origin})")
                for idx, (wp_label, wp_c) in enumerate(
                    zip(effective_waypoints, wp_results), start=1
                ):
                    if not wp_c:
                        missing.append(f"étape {idx} ({wp_label})")
                if not dest_coords:
                    missing.append(f"arrivée ({clean_dest})")
                if missing:
                    return wrap_tool_output(
                        text=(
                            f"❌ Géocodage impossible pour : {', '.join(missing)}.\n\n"
                            f"[Ouvrir l'itinéraire dans Google Maps]({ext_url})"
                        ),
                        status={
                            "status": "error",
                            "error_code": "geocode_failed",
                            "mode": "route",
                            "origin": clean_origin,
                            "destination": clean_dest,
                            "travel_mode": travel_mode,
                        },
                    )
                wp_coords: List[Tuple[float, float]] = [
                    c for c in wp_results if c is not None
                ]

                route_markers: List[Dict[str, Any]] = [
                    {
                        "lat": orig_coords[0],
                        "lng": orig_coords[1],
                        "label": clean_origin,
                        "popup": f"Départ : {clean_origin}",
                        "color": "#16a34a",
                    },
                ]
                for idx, (wp_label, wp_c) in enumerate(
                    zip(effective_waypoints, wp_coords), start=1
                ):
                    route_markers.append(
                        {
                            "lat": wp_c[0],
                            "lng": wp_c[1],
                            "label": wp_label,
                            "popup": f"Étape {idx} : {wp_label}",
                            "color": "#f59e0b",
                        }
                    )
                route_markers.append(
                    {
                        "lat": dest_coords[0],
                        "lng": dest_coords[1],
                        "label": clean_dest,
                        "popup": f"Arrivée : {clean_dest}",
                        "color": "#dc2626",
                    }
                )
                route_polylines: List[Dict[str, Any]] = []
                route_waypoints: List[str] = []
                text_lines = [
                    f"**Itinéraire : {clean_origin} → {clean_dest} ({travel_mode})**"
                ]
                option_parts: List[str] = []
                if route_preference == "shortest":
                    option_parts.append("critère : plus court")
                if effective_avoid:
                    avoid_fr = ", ".join(
                        _AVOID_LABELS_FR.get(a, a) for a in effective_avoid
                    )
                    option_parts.append(f"évitements : {avoid_fr}")
                if effective_waypoints:
                    option_parts.append(
                        f"étapes : {' → '.join(effective_waypoints)}"
                    )
                if option_parts:
                    text_lines.append("Options : " + " | ".join(option_parts))
                for note in ignored_notes:
                    text_lines.append(f"ℹ️ {note}")

                status_dict: Dict[str, Any] = {
                    "status": "success",
                    "mode": "route",
                    "origin": clean_origin,
                    "destination": clean_dest,
                    "travel_mode": travel_mode,
                    "route_preference": route_preference,
                    "query": effective_query,
                }
                if effective_avoid:
                    status_dict["avoid"] = list(effective_avoid)
                if effective_waypoints:
                    status_dict["waypoints_count"] = len(effective_waypoints)

                if travel_mode == "transit":
                    transit = await self._fetch_transitous_route(
                        orig_coords, dest_coords, timeout, contact_info
                    )
                    if transit and transit.get("legs"):
                        status_dict["provider"] = "transitous"
                        status_dict["duration_min"] = transit["duration_min"]
                        header_parts = [f"Durée estimée : **{transit['duration_min']} min**"]
                        if transit.get("start_time") and transit.get("end_time"):
                            header_parts.append(
                                f"Horaire : {transit['start_time']} → {transit['end_time']}"
                            )
                        text_lines.append(" | ".join(header_parts) + " (source : Transitous/MOTIS)")
                        text_lines.append("")
                        seen_transfers = set()
                        for leg_idx, leg in enumerate(transit["legs"], start=1):
                            mode = leg["mode"]
                            is_walk = mode == "WALK"
                            route_name = leg["route_name"]
                            desc = f"{mode} {route_name}".strip()
                            from_name = leg["from_name"] or "Origine"
                            to_name = leg["to_name"] or "Destination"
                            text_lines.append(
                                f"{leg_idx}. **{desc}** : {from_name} → {to_name} "
                                f"({leg['duration_min']} min)"
                            )
                            leg_points = leg["points"]
                            if len(leg_points) >= 2:
                                route_polylines.append(
                                    {
                                        "points": leg_points,
                                        "color": "#64748b" if is_walk else "#2563eb",
                                        "label": desc,
                                        "dashed": is_walk,
                                    }
                                )
                            # Marqueur orange sur les points de correspondance intermédiaires
                            if (
                                leg_idx > 1
                                and leg.get("from_lat") is not None
                                and leg.get("from_lon") is not None
                            ):
                                key = (round(leg["from_lat"], 5), round(leg["from_lon"], 5))
                                if key not in seen_transfers:
                                    seen_transfers.add(key)
                                    route_markers.append(
                                        {
                                            "lat": leg["from_lat"],
                                            "lng": leg["from_lon"],
                                            "label": from_name,
                                            "popup": f"Correspondance : {from_name}",
                                            "color": "#f59e0b",
                                        }
                                    )
                        if not route_polylines:
                            route_polylines.append(
                                {
                                    "points": [list(orig_coords), list(dest_coords)],
                                    "color": "#2563eb",
                                    "label": f"{clean_origin} -> {clean_dest}",
                                    "dashed": True,
                                }
                            )
                    else:
                        status_dict["provider"] = "fallback"
                        text_lines.append(
                            "Transitous/MOTIS n'a renvoyé aucun itinéraire de transport en commun "
                            "(zone hors couverture, indisponibilité ou quota atteint). "
                            "Tracé indicatif direct affiché."
                        )
                        route_polylines.append(
                            {
                                "points": [list(orig_coords), list(dest_coords)],
                                "color": "#2563eb",
                                "label": f"{clean_origin} -> {clean_dest}",
                                "dashed": True,
                            }
                        )
                else:
                    route_info = await self._fetch_valhalla_route(
                        orig_coords,
                        dest_coords,
                        travel_mode,
                        lang,
                        timeout,
                        contact_info,
                        avoid=effective_avoid,
                        route_preference=route_preference,
                        waypoints=wp_coords or None,
                    )
                    if route_info is None:
                        route_info = await self._fetch_osrm_route(
                            orig_coords,
                            dest_coords,
                            travel_mode,
                            timeout,
                            contact_info,
                            avoid=effective_avoid,
                            route_preference=route_preference,
                            waypoints=wp_coords or None,
                        )
                    if route_info:
                        status_dict["provider"] = route_info["provider"]
                        status_dict["distance_km"] = route_info["distance_km"]
                        status_dict["duration_min"] = route_info["duration_min"]
                        if route_info.get("avoid_applied") is False:
                            status_dict["avoid_applied"] = False
                        alternatives = route_info.get("alternatives") or []
                        if alternatives:
                            status_dict["alternatives"] = alternatives
                        route_label = (
                            f"{route_info['distance_km']} km ({route_info['duration_min']} min)"
                        )
                        text_lines.append(
                            f"Distance : **{route_info['distance_km']} km** | "
                            f"Durée estimée : **{route_info['duration_min']} min** "
                            f"(source : {route_info['provider']})"
                        )
                        if route_info.get("avoid_warning"):
                            text_lines.append(f"⚠️ {route_info['avoid_warning']}")
                        if alternatives:
                            alt_summary = ", ".join(
                                f"{a['distance_km']} km ({a['duration_min']} min)"
                                for a in alternatives
                            )
                            text_lines.append(f"Alternatives : {alt_summary}")
                        if route_info.get("steps"):
                            text_lines.append("\n**Étapes :**")
                            for step_idx, step_txt in enumerate(route_info["steps"], start=1):
                                text_lines.append(f"{step_idx}. {step_txt}")
                        route_polylines.append(
                            {
                                "points": route_info["points"],
                                "color": "#2563eb",
                                "label": route_label,
                                "dashed": False,
                            }
                        )
                    else:
                        status_dict["provider"] = "fallback"
                        text_lines.append(
                            "Les moteurs d'itinéraire (Valhalla et OSRM) sont indisponibles "
                            "ou n'ont pas trouvé de tracé. Liaison directe indicative affichée."
                        )
                        route_polylines.append(
                            {
                                "points": [list(orig_coords), list(dest_coords)],
                                "color": "#2563eb",
                                "label": f"{clean_origin} -> {clean_dest}",
                                "dashed": True,
                            }
                        )

                    if wp_coords:
                        route_waypoints = [
                            f"{lat:.5f},{lon:.5f}" for lat, lon in wp_coords
                        ]
                    elif route_info:
                        route_waypoints = _sample_route_waypoints(
                            route_info["points"], route_info["distance_km"]
                        )
                    if route_waypoints:
                        ext_waypoints = route_waypoints[:_MAX_EXTERNAL_GOOGLE_WAYPOINTS]
                        wp_param = "|".join(quote(w) for w in ext_waypoints)
                        ext_url += f"&waypoints={wp_param}"
                        if len(route_waypoints) > _MAX_EXTERNAL_GOOGLE_WAYPOINTS:
                            text_lines.append(
                                "ℹ️ lien externe Google Maps limité aux 9 premières étapes."
                            )

                text_lines.append(f"\n[Ouvrir l'itinéraire dans Google Maps]({ext_url})")
                full_text = "\n".join(text_lines)

                await events.status(echo_i18n.t("echo.tool.maps.ready", lang), done=True)

                if print_map and not suppress_ui:
                    resolved_title = title or f"{clean_origin} -> {clean_dest}"
                    if map_renderer == "maplibre":
                        route_map_data = {
                            "markers": route_markers,
                            "polylines": route_polylines,
                        }
                        map_resp = _build_map_response(
                            map_data=route_map_data,
                            title=resolved_title,
                            lang=lang,
                            external_url=ext_url,
                            external_label="Google Maps",
                        )
                    else:
                        map_resp = EchoUI.map_viewer(
                            query="",
                            origin=clean_origin,
                            destination=clean_dest,
                            travel_mode=travel_mode,
                            title=resolved_title,
                            lang=lang,
                            external_url=ext_url,
                            waypoints=route_waypoints or None,
                        )
                    return (
                        map_resp,
                        wrap_tool_output(text=full_text, status=status_dict),
                    )
                return wrap_tool_output(text=full_text, status=status_dict)

            # 4. Mode Lieu (query seul)
            await events.status(
                echo_i18n.t("echo.tool.maps.exploring", lang, query=clean_query)
            )
            places = await self._search_places(
                clean_query, bias_lat, bias_lon, lang, timeout, contact_info
            )
            if not places:
                return wrap_tool_output(
                    text=(
                        f"⚠️ Aucun lieu géolocalisé trouvé pour « {clean_query} ». "
                        "Le Modèle DOIT demander à l'utilisateur de préciser sa recherche "
                        "ou utiliser `search_web`."
                    ),
                    status={
                        "status": "warning",
                        "reason": "no_results",
                        "mode": "place",
                        "query": clean_query,
                    },
                )

            if self.valves.ENABLE_OVERPASS_ENRICHMENT:
                places = await self._enrich_overpass_tags(places, timeout, contact_info)

            full_text = self._format_places_markdown(places, clean_query)
            providers = sorted({p.get("engine") or "unknown" for p in places})

            map_markers: List[Dict[str, Any]] = []
            for p in places:
                popup_parts: List[str] = []
                if p.get("address"):
                    popup_parts.append(p["address"])
                tags = p.get("tags") or {}
                for key in _ENRICHED_TAG_KEYS:
                    if tags.get(key):
                        popup_parts.append(f"{key}: {tags[key]}")
                marker: Dict[str, Any] = {
                    "lat": p["latitude"],
                    "lng": p["longitude"],
                    "label": p["title"],
                    "color": "#2563eb",
                }
                if popup_parts:
                    marker["popup"] = " | ".join(popup_parts)
                map_markers.append(marker)

            place_map_data: Dict[str, Any] = {
                "markers": map_markers,
                "polylines": [],
            }
            if has_bias:
                place_map_data["center"] = [bias_lat, bias_lon]

            ext_url = (
                places[0].get("url")
                if len(places) == 1 and places[0].get("url")
                else f"https://www.google.com/maps/search/?api=1&query={quote(clean_query)}"
            )
            ext_label = "OpenStreetMap" if (
                ext_url and "openstreetmap.org" in ext_url
            ) else "Google Maps"

            status_dict = {
                "status": "success",
                "mode": "place",
                "query": clean_query,
                "results_count": len(places),
                "providers": providers,
            }

            await events.status(echo_i18n.t("echo.tool.maps.ready", lang), done=True)

            if print_map and not suppress_ui:
                resolved_title = title or echo_i18n.t(
                    "echo.tool.maps.viewer_title", lang, query=clean_query
                )
                if map_renderer == "maplibre":
                    map_resp = _build_map_response(
                        map_data=place_map_data,
                        title=resolved_title,
                        lang=lang,
                        external_url=ext_url,
                        external_label=ext_label,
                    )
                else:
                    # Puces Google Maps compatibles avec l'allowlist FullHeightIframe.svelte
                    places_chips = [
                        {
                            "title": p["title"],
                            "uri": (
                                "https://www.google.com/maps/search/?api=1&query="
                                f"{p['latitude']},{p['longitude']}"
                            ),
                        }
                        for p in places[:_MAX_PLACES]
                    ]
                    map_resp = EchoUI.map_viewer(
                        query=clean_query,
                        title=resolved_title,
                        lang=lang,
                        external_url=ext_url,
                        places=places_chips,
                        latitude=bias_lat,
                        longitude=bias_lon,
                    )
                return (
                    map_resp,
                    wrap_tool_output(text=full_text, status=status_dict),
                )
            return wrap_tool_output(text=full_text, status=status_dict)

        except Exception as exc:
            return wrap_tool_output(
                text=f"❌ Erreur Maps: {exc}",
                status={"status": "error", "error_code": "maps_exception"},
            )
