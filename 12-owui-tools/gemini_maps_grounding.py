# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Maps Grounding
author: Wilfried BARNAVON
version: 6.47.4.1
description: Composant système interne : ECHO Maps Grounding.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.47.4.1: Renommage en search_show_maps unifié 3 modes (lieux + groundingChunks, itinéraires OSRM + MapLibre + lien Google Maps, carte custom markers/polylines).
# 6.37.0.1: Internationalisation echo_i18n des statuts et titre/lang EchoUI.map_viewer.
# 6.33.1.1: Migration de search_maps vers ECHO_THINKING_FAST_UTILITY (get_generation_config et call_cascade).
# 6.31.0.1: Normalisation error_code/warning dans wrap_tool_output de search_maps.
# 5.233.0.1: Décoration @echo_tool sur search_places_and_routes et simplification des retours wrap_tool_output.

import base64
import re
import sys
from typing import Any, Dict, List, Literal, Optional, Tuple, Union
from urllib.parse import quote
import httpx
import orjson
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, ValidationError

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")
from echo_events import EchoEvents
import echo_i18n
from echo_core import wrap_tool_output, echo_tool
from echo_gemini_client import EchoGeminiClient
from echo_ui import EchoUI
from echo_constants import (
    ECHO_API_KEY_RETRIES, ECHO_API_MAX_RETRIES, ECHO_THINKING_FAST_UTILITY, get_generation_config
)
from echo_prompts import SYS_MAPS_GROUNDING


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
        KEY_SWITCH_THRESHOLD: int = Field(
            default=ECHO_API_KEY_RETRIES,
            description="Nombre d'erreurs 429/503 avant de basculer sur la clé de secours."
        )
        MAX_RETRIES: int = Field(
            default=ECHO_API_MAX_RETRIES,
            description="Nombre de tentatives maximum."
        )
        MAPS_TIMEOUT: int = Field(
            default=120,
            description="Délai d'attente maximum (secondes) pour la recherche Maps."
        )

    def __init__(self):
        self.valves = self.Valves()

    @staticmethod
    def _extract_grounding_places(candidate: dict) -> List[Dict[str, str]]:
        """Extrait jusqu'à 8 lieux vérifiés ({title, uri}) depuis groundingMetadata.groundingChunks."""
        places: List[Dict[str, str]] = []
        seen_uris = set()
        chunks = (
            (candidate or {})
            .get("groundingMetadata", {})
            .get("groundingChunks", [])
        )
        if not isinstance(chunks, list):
            return places
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            maps_obj = chunk.get("maps")
            if not isinstance(maps_obj, dict):
                continue
            uri = str(maps_obj.get("uri") or "").strip()
            title = str(maps_obj.get("title") or "").strip()
            if not uri.startswith("https://") or not title or uri in seen_uris:
                continue
            seen_uris.add(uri)
            places.append({"title": title, "uri": uri})
            if len(places) >= 8:
                break
        return places

    @staticmethod
    async def _geocode_place(text: str) -> Optional[Tuple[float, float]]:
        """Résout un lieu ou couple 'lat, lng' en (lat, lng) via Photon puis Nominatim."""
        clean = (text or "").strip()
        if not clean:
            return None
        coord_match = re.match(
            r"^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$", clean
        )
        if coord_match:
            return float(coord_match.group(1)), float(coord_match.group(2))

        encoded = quote(clean)
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(
                    f"https://photon.komoot.io/api/?q={encoded}&limit=1"
                )
                if resp.status_code == 200:
                    pdata = resp.json()
                    feats = pdata.get("features") or []
                    if feats:
                        coords = (feats[0].get("geometry") or {}).get("coordinates")
                        if isinstance(coords, list) and len(coords) >= 2:
                            return float(coords[1]), float(coords[0])
        except Exception:
            pass

        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(
                    f"https://nominatim.openstreetmap.org/search?q={encoded}&format=json&limit=1",
                    headers={"User-Agent": "ECHO-Framework/6"},
                )
                if resp.status_code == 200:
                    ndata = resp.json()
                    if isinstance(ndata, list) and ndata:
                        return float(ndata[0]["lat"]), float(ndata[0]["lon"])
        except Exception:
            pass
        return None

    @staticmethod
    async def _fetch_osrm_route(
        orig: Tuple[float, float],
        dest: Tuple[float, float],
        travel_mode: str,
    ) -> Optional[Dict[str, Any]]:
        """Calcule un tracé routier/piéton/vélo via OSRM public (retourne None pour transit)."""
        profile_map = {
            "driving": "driving",
            "walking": "foot",
            "bicycling": "bike",
        }
        profile = profile_map.get(travel_mode)
        if not profile:
            return None
        url = (
            f"https://router.project-osrm.org/route/v1/{profile}/"
            f"{orig[1]},{orig[0]};{dest[1]},{dest[0]}"
            "?overview=full&geometries=geojson"
        )
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url)
                if resp.status_code != 200:
                    return None
                rdata = resp.json()
                routes = rdata.get("routes") or []
                if not routes:
                    return None
                r0 = routes[0]
                raw_coords = (r0.get("geometry") or {}).get("coordinates") or []
                points = [
                    [float(c[1]), float(c[0])]
                    for c in raw_coords
                    if isinstance(c, list) and len(c) >= 2
                ]
                if len(points) < 2:
                    return None
                dist = float(r0.get("distance") or 0.0)
                dur = float(r0.get("duration") or 0.0)
                return {
                    "points": points,
                    "distance_km": round(dist / 1000.0, 1),
                    "duration_min": round(dur / 60.0),
                }
        except Exception:
            return None

    @echo_tool
    async def search_show_maps(
        self,
        query: Optional[str] = None,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        origin: Optional[str] = None,
        destination: Optional[str] = None,
        travel_mode: Literal["driving", "walking", "bicycling", "transit"] = "driving",
        markers: Optional[List[Dict[str, Any]]] = None,
        polylines: Optional[List[Dict[str, Any]]] = None,
        title: Optional[str] = None,
        print_map: bool = True,
        __user__: dict = {},
        __metadata__: dict = None,
        __event_emitter__: Any = None,
        __event_call__: Any = None
    ) -> Union[dict, Tuple[Any, dict]]:
        """Recherche géospatiale Google Maps Grounding (lieux, itinéraires origin->destination avec travel_mode) et affichage de cartes interactives (lieux, itinéraires OSRM, ou marqueurs/polylignes custom)."""
        user_id = __user__.get("id", "system")
        chat_id = (__metadata__ or {}).get("chat_id")
        lang = echo_i18n.resolve_backend_lang(
            user_id=None if user_id == "system" else user_id,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        events = EchoEvents(__event_emitter__, __event_call__)
        suppress_ui = (__metadata__ or {}).get("_echo_suppress_map_ui", False)

        clean_query = (query or "").strip()
        clean_origin = (origin or "").strip()
        clean_dest = (destination or "").strip()
        has_route = bool(clean_origin and clean_dest)
        has_custom = bool(markers or polylines)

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
            if latitude is not None and longitude is not None:
                map_data["center"] = [float(latitude), float(longitude)]

            b64_payload = base64.b64encode(orjson.dumps(map_data)).decode("utf-8")

            ext_url: Optional[str] = None
            if valid_markers:
                ext_url = (
                    f"https://www.google.com/maps/search/?api=1&query="
                    f"{valid_markers[0]['lat']},{valid_markers[0]['lng']}"
                )
            elif valid_polylines and valid_polylines[0].get("points"):
                pt0 = valid_polylines[0]["points"][0]
                ext_url = (
                    f"https://www.google.com/maps/search/?api=1&query="
                    f"{pt0[0]},{pt0[1]}"
                )

            await events.status(
                echo_i18n.t("echo.tool.maps.ready", lang), done=True
            )
            summary_text = (
                f"Carte interactive personnalisée générée "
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
                html = EchoUI.build_rich_view_html(
                    moteur="map",
                    payload=b64_payload,
                    title=title or clean_query or "ECHO Map",
                    lang=lang,
                    external_url=ext_url,
                    external_label="Google Maps",
                )
                return (
                    HTMLResponse(
                        content=html,
                        headers={"Content-Disposition": "inline"},
                    ),
                    wrap_tool_output(text=summary_text, status=status_dict),
                )
            return wrap_tool_output(text=summary_text, status=status_dict)

        # 3. Mode Itinéraire (origin + destination) ou Recherche Lieu (query)
        if has_route:
            effective_query = (
                clean_query
                or f"Itinéraire de {clean_origin} à {clean_dest} ({travel_mode})"
            )
            grounding_prompt = (
                f"Itinéraire de {clean_origin} à {clean_dest} (mode de transport : {travel_mode})."
                + (f"\nPrécision utilisateur : {clean_query}" if clean_query else "")
            )
        else:
            effective_query = clean_query
            grounding_prompt = effective_query

        await events.status(
            echo_i18n.t("echo.tool.maps.exploring", lang, query=effective_query)
        )

        payload: Dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": grounding_prompt}]}],
            # Grounding natif Google Maps — active l'outil googleMaps du modèle Gemini
            "tools": [{"googleMaps": {"enableWidget": False}}],
            "generationConfig": get_generation_config(
                "MODEL_ZEPHYR", override_thinking=ECHO_THINKING_FAST_UTILITY
            ),
            "systemInstruction": {"parts": [{"text": SYS_MAPS_GROUNDING}]},
        }

        # Contextualisation géographique si les coordonnées sont fournies
        if latitude is not None and longitude is not None:
            payload["toolConfig"] = {
                "retrievalConfig": {
                    "latLng": {
                        "latitude": float(latitude),
                        "longitude": float(longitude),
                    }
                }
            }

        try:
            # call_cascade gère : clamping politique Pipe, thinkingConfig auto.
            # MODEL_ZEPHYR est le plancher de la cascade (PROMETHEUS→APOLLO→ZEPHYR) : aucun fallback
            # descendant possible depuis ce niveau. Si ZEPHYR est indisponible, la cascade
            # est épuisée immédiatement. Utiliser MODEL_APOLLO si un repli vers ZEPHYR est souhaité.
            data, model_used, _ = await EchoGeminiClient.call_cascade(
                target_model_key="MODEL_ZEPHYR",
                payload=payload,
                user_id=user_id,
                metadata=__metadata__,
                events=events,
                threshold=self.valves.KEY_SWITCH_THRESHOLD,
                max_retries=self.valves.MAX_RETRIES,
                timeout=self.valves.MAPS_TIMEOUT,
                chat_id=chat_id,
                override_thinking=ECHO_THINKING_FAST_UTILITY,
            )

            if data is None:
                # Cascade épuisée — tous les modèles en erreur
                return wrap_tool_output(
                    text="❌ Google Maps : aucun modèle disponible (cascade épuisée). "
                         "Le Modèle DOIT vérifier les quotas API.",
                    status={"status": "error", "error_code": "cascade_exhausted"},
                )

            candidates = data.get("candidates", [])
            if not candidates:
                return wrap_tool_output(
                    text=(
                        "⚠️ Google Maps n'a renvoyé aucun résultat. "
                        "Le Modèle DOIT demander à l'utilisateur de préciser sa recherche."
                    ),
                    status={"status": "warning", "reason": "no_results"},
                )

            # Extraction du texte enrichi retourné par le grounding Gemini
            cand = candidates[0]
            full_text = ""
            if "content" in cand:
                for p in cand["content"].get("parts", []):
                    if "text" in p:
                        full_text += p["text"]

            if not full_text:
                return wrap_tool_output(
                    text="⚠️ Recherche Maps complétée mais aucune information textuelle "
                         "n'a été fournie par l'API.",
                    status={"status": "error", "error_code": "empty_response"},
                )

            places = self._extract_grounding_places(cand)

            if has_route:
                ext_url = (
                    f"https://www.google.com/maps/dir/?api=1"
                    f"&origin={quote(clean_origin)}"
                    f"&destination={quote(clean_dest)}"
                    f"&travelmode={travel_mode}"
                )
                full_text += f"\n\n[Ouvrir l'itinéraire dans Google Maps]({ext_url})"
                if places:
                    full_text += "\n\n**Lieux Google Maps :**\n" + "\n".join(
                        f"- [{p['title']}]({p['uri']})" for p in places
                    )

                await events.status(
                    echo_i18n.t("echo.tool.maps.ready", lang), done=True
                )

                status_dict = {
                    "status": "success",
                    "mode": "route",
                    "origin": clean_origin,
                    "destination": clean_dest,
                    "travel_mode": travel_mode,
                    "query": effective_query,
                }
                if print_map and not suppress_ui:
                    orig_coords = await self._geocode_place(clean_origin)
                    dest_coords = await self._geocode_place(clean_dest)
                    resolved_title = title or f"{clean_origin} -> {clean_dest}"
                    if orig_coords and dest_coords:
                        route_info = await self._fetch_osrm_route(
                            orig_coords, dest_coords, travel_mode
                        )
                        if route_info:
                            route_label = (
                                f"{route_info['distance_km']} km "
                                f"({route_info['duration_min']} min)"
                            )
                            route_polyline = {
                                "points": route_info["points"],
                                "color": "#2563eb",
                                "label": route_label,
                                "dashed": False,
                            }
                        else:
                            route_polyline = {
                                "points": [
                                    [orig_coords[0], orig_coords[1]],
                                    [dest_coords[0], dest_coords[1]],
                                ],
                                "color": "#2563eb",
                                "label": f"{clean_origin} -> {clean_dest}",
                                "dashed": True,
                            }
                        route_map_data = {
                            "markers": [
                                {
                                    "lat": orig_coords[0],
                                    "lng": orig_coords[1],
                                    "label": clean_origin,
                                    "popup": f"Départ : {clean_origin}",
                                    "color": "#16a34a",
                                },
                                {
                                    "lat": dest_coords[0],
                                    "lng": dest_coords[1],
                                    "label": clean_dest,
                                    "popup": f"Arrivée : {clean_dest}",
                                    "color": "#dc2626",
                                },
                            ],
                            "polylines": [route_polyline],
                        }
                        b64_route = base64.b64encode(
                            orjson.dumps(route_map_data)
                        ).decode("utf-8")
                        html = EchoUI.build_rich_view_html(
                            moteur="map",
                            payload=b64_route,
                            title=resolved_title,
                            lang=lang,
                            external_url=ext_url,
                            external_label="Google Maps",
                        )
                        response = HTMLResponse(
                            content=html,
                            headers={"Content-Disposition": "inline"},
                        )
                    else:
                        response = EchoUI.map_viewer(
                            query=f"{clean_origin} {clean_dest}",
                            title=resolved_title,
                            lang=lang,
                            external_url=ext_url,
                            places=places,
                        )
                    return (
                        response,
                        wrap_tool_output(
                            text=full_text,
                            status=status_dict,
                            model_requested="MODEL_ZEPHYR",
                            model_used=model_used,
                        ),
                    )

                return wrap_tool_output(
                    text=full_text,
                    status=status_dict,
                    model_requested="MODEL_ZEPHYR",
                    model_used=model_used,
                )

            # Mode Lieu (query seul)
            if places:
                full_text += "\n\n**Sources Google Maps :**\n" + "\n".join(
                    f"- [{p['title']}]({p['uri']})" for p in places
                )

            await events.status(
                echo_i18n.t("echo.tool.maps.ready", lang), done=True
            )

            if print_map and not suppress_ui:
                response = EchoUI.map_viewer(
                    query=effective_query,
                    title=title
                    or echo_i18n.t(
                        "echo.tool.maps.viewer_title",
                        lang,
                        query=effective_query,
                    ),
                    lang=lang,
                    external_url=places[0]["uri"] if len(places) == 1 else None,
                    places=places,
                    latitude=latitude,
                    longitude=longitude,
                )
                return (
                    response,
                    wrap_tool_output(
                        text=full_text,
                        status={
                            "status": "success",
                            "mode": "place",
                            "query": effective_query,
                        },
                        model_requested="MODEL_ZEPHYR",
                        model_used=model_used,
                    ),
                )

            return wrap_tool_output(
                text=full_text,
                status={
                    "status": "success",
                    "mode": "place",
                    "query": effective_query,
                },
                model_requested="MODEL_ZEPHYR",
                model_used=model_used,
            )

        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur Maps: {str(e)}",
                status={"status": "error", "error_code": "maps_exception"},
            )
