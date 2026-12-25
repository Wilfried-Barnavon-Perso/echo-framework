# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires souverains de 12-owui-tools/echo_maps_tool.py (100 % mockés, zéro réseau)."""

from __future__ import annotations

import base64
import json
import re
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from fastapi.responses import HTMLResponse

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
TESTS_DIR = Path(__file__).resolve().parent

for _p in (str(LIBS_DIR), str(TOOLS_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_maps_tool as emt  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _encode_polyline(coords: List[List[float]], precision: int = 6) -> str:
    """Encode des coordonnées WGS84 en polyligne (helper local de test)."""
    factor = 10 ** precision
    out: List[str] = []
    prev_lat = 0
    prev_lng = 0
    for lat, lng in coords:
        lat_i = int(round(lat * factor))
        lng_i = int(round(lng * factor))
        for val in (lat_i - prev_lat, lng_i - prev_lng):
            val = ~(val << 1) if val < 0 else (val << 1)
            while val >= 0x20:
                out.append(chr((0x20 | (val & 0x1F)) + 63))
                val >>= 5
            out.append(chr(val + 63))
        prev_lat = lat_i
        prev_lng = lng_i
    return "".join(out)


def _extract_map_payload(html_resp: HTMLResponse) -> Dict[str, Any]:
    """Extrait le payload JSON base64 embarqué dans la vue MapLibre."""
    body = html_resp.body.decode("utf-8")
    # echo_visuals.py embarque le payload base64 dans <div id="visual-payload">
    div_match = re.search(
        r'id=["\']visual-payload["\'][^>]*>\s*([A-Za-z0-9+/=]+)\s*</div>', body
    )
    if div_match:
        return json.loads(base64.b64decode(div_match.group(1)).decode("utf-8"))
    # Fallback historique si le payload est injecté via atob(...)
    match = re.search(r"atob\(['\"]([A-Za-z0-9+/=]+)['\"]\)", body)
    if match:
        return json.loads(base64.b64decode(match.group(1)).decode("utf-8"))
    for candidate in re.findall(r"['\"]([A-Za-z0-9+/]{24,}={0,2})['\"]", body):
        try:
            decoded = json.loads(base64.b64decode(candidate).decode("utf-8"))
            if isinstance(decoded, dict) and ("markers" in decoded or "polylines" in decoded):
                return decoded
        except Exception:
            continue
    raise AssertionError("Payload cartographique base64 introuvable dans le HTML MapLibre")


class _FakeResponse:
    def __init__(self, status_code: int, payload: Optional[Any] = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self) -> Any:
        return self._payload


class _FakeAsyncClient:
    """Client httpx factice configurable par hook GET/POST."""

    def __init__(self, handler: Any, **_kwargs: Any) -> None:
        self._handler = handler

    async def __aenter__(self) -> "_FakeAsyncClient":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def get(self, url: str, params: Any = None, headers: Any = None) -> _FakeResponse:
        return self._handler("GET", url, params=params, headers=headers)

    async def post(
        self, url: str, data: Any = None, json: Any = None, headers: Any = None
    ) -> _FakeResponse:
        return self._handler("POST", url, data=data, json=json, headers=headers)


class TestEchoMapsTool(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        emt._MAPS_CACHE.clear()
        emt._HOST_LAST_CALL.clear()

    def tearDown(self) -> None:
        emt._MAPS_CACHE.clear()
        emt._HOST_LAST_CALL.clear()

    async def test_guard_empty_arguments(self) -> None:
        tools = emt.Tools()
        res = await tools.search_show_maps()
        self.assertIsInstance(res, dict)
        self.assertEqual(res["status"]["status"], "error")
        self.assertEqual(res["status"]["error_code"], "invalid_arguments")

    async def test_place_searxng_haversine_overpass_and_maplibre(self) -> None:
        calls: List[tuple[str, str, Dict[str, Any]]] = []

        def _handler(method: str, url: str, **kw: Any) -> _FakeResponse:
            calls.append((method, url, kw))
            if "/search" in url and method == "POST":
                data = kw["data"]
                self.assertEqual(data["categories"], "map")
                self.assertEqual(data["format"], "json")
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "title": "Lieu Loin",
                                "address": {"road": "Rue B", "city": "Lyon"},
                                "latitude": 45.8000,
                                "longitude": 4.9000,
                                "engine": "openstreetmap",
                                "osm": {"type": "node", "id": 101},
                            },
                            {
                                "title": "Lieu Proche",
                                "address": {"road": "Rue A", "city": "Lyon"},
                                "latitude": 45.7641,
                                "longitude": 4.8358,
                                "engine": "photon",
                                "osm": {"type": "way", "id": 202},
                            },
                        ]
                    },
                )
            if "overpass-api.de" in url and method == "POST":
                ql = kw["data"]["data"]
                self.assertIn("node(101);", ql)
                self.assertIn("way(202);", ql)
                return _FakeResponse(
                    200,
                    {
                        "elements": [
                            {
                                "type": "way",
                                "id": 202,
                                "tags": {
                                    "opening_hours": "Mo-Fr 09:00-18:00",
                                    "contact:phone": "+33 4 72 00 00 00",
                                    "website": "https://proche.example",
                                },
                            }
                        ]
                    },
                )
            return _FakeResponse(404)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res = await tools.search_show_maps(
                query="boulangerie",
                latitude=45.7640,
                longitude=4.8357,
                print_map=True,
            )

        self.assertIsInstance(res, tuple)
        html_resp, tool_out = res
        self.assertIsInstance(html_resp, HTMLResponse)
        body = html_resp.body.decode("utf-8")
        # Défaut google_embed : iframe Google Maps + puces compatibles allowlist
        self.assertIn("output=embed", body)
        self.assertIn("echo-map-places", body)
        self.assertIn("https://www.google.com/maps/search/?api=1&amp;query=", body)
        self.assertEqual(tool_out["status"]["status"], "success")
        self.assertEqual(tool_out["status"]["mode"], "place")
        text = tool_out["text"]
        # Tri Haversine : Lieu Proche doit apparaître avant Lieu Loin
        self.assertLess(text.index("Lieu Proche"), text.index("Lieu Loin"))
        # Enrichissement Overpass
        self.assertIn("Mo-Fr 09:00-18:00", text)
        self.assertIn("+33 4 72 00 00 00", text)
        self.assertIn("https://proche.example", text)

        # Bascule UserValve MAP_RENDERER="maplibre" -> vue MapLibre
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_ml = await tools.search_show_maps(
                query="boulangerie",
                latitude=45.7640,
                longitude=4.8357,
                print_map=True,
                __user__={"valves": emt.Tools.UserValves(MAP_RENDERER="maplibre")},
            )
        self.assertIn("maplibre-gl", res_ml[0].body.decode("utf-8"))

    async def test_place_fallback_photon_and_nominatim(self) -> None:
        # Cas 1 : SearXNG vide -> Photon répond
        def _handler_photon(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "/search" in url and method == "POST":
                return _FakeResponse(200, {"results": []})
            if "photon.komoot.io" in url:
                return _FakeResponse(
                    200,
                    {
                        "features": [
                            {
                                "geometry": {"coordinates": [2.3522, 48.8566]},
                                "properties": {
                                    "name": "Paris Photon",
                                    "city": "Paris",
                                    "country": "France",
                                    "osm_type": "N",
                                    "osm_id": 999,
                                },
                            }
                        ]
                    },
                )
            return _FakeResponse(404)

        tools = emt.Tools()
        tools.valves.ENABLE_OVERPASS_ENRICHMENT = False
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_photon, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_photon = await tools.search_show_maps(query="Paris", print_map=False)
        self.assertEqual(res_photon["status"]["status"], "success")
        self.assertIn("Paris Photon", res_photon["text"])
        self.assertEqual(res_photon["status"]["providers"], ["photon"])

        # Cas 2 : SearXNG et Photon vides -> Nominatim répond
        emt._MAPS_CACHE.clear()

        def _handler_nominatim(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "/search" in url and method == "POST":
                return _FakeResponse(200, {"results": []})
            if "photon.komoot.io" in url:
                return _FakeResponse(200, {"features": []})
            if "nominatim.openstreetmap.org" in url:
                return _FakeResponse(
                    200,
                    [
                        {
                            "name": "Marseille Nom",
                            "display_name": "Marseille, France",
                            "lat": "43.2965",
                            "lon": "5.3698",
                            "osm_type": "relation",
                            "osm_id": 76469,
                        }
                    ],
                )
            return _FakeResponse(404)

        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_nominatim, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_nom = await tools.search_show_maps(query="Marseille", print_map=False)
        self.assertEqual(res_nom["status"]["status"], "success")
        self.assertIn("Marseille Nom", res_nom["text"])
        self.assertEqual(res_nom["status"]["providers"], ["nominatim"])

    async def test_route_valhalla_primary_and_polyline6_decode(self) -> None:
        raw_pts = [[45.76404, 4.83566], [45.77000, 4.84000], [45.78000, 4.85000]]
        encoded = _encode_polyline(raw_pts, precision=6)
        decoded = emt._decode_polyline(encoded, precision=6)
        self.assertEqual(len(decoded), 3)
        self.assertAlmostEqual(decoded[0][0], raw_pts[0][0], places=5)
        self.assertAlmostEqual(decoded[2][1], raw_pts[2][1], places=5)

        def _handler(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url and method == "POST":
                return _FakeResponse(
                    200,
                    {
                        "trip": {
                            "summary": {"length": 12.4, "time": 900.0},
                            "legs": [
                                {
                                    "shape": encoded,
                                    "maneuvers": [
                                        {"instruction": "Partez vers le nord.", "length": 1.2}
                                    ],
                                }
                            ],
                        }
                    },
                )
            return _FakeResponse(500)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res = await tools.search_show_maps(
                origin="45.76404,4.83566",
                destination="45.78000,4.85000",
                travel_mode="driving",
                print_map=True,
                __user__={"valves": {"MAP_RENDERER": "maplibre"}},
            )

        self.assertIsInstance(res, tuple)
        html_resp, tool_out = res
        self.assertEqual(tool_out["status"]["status"], "success")
        self.assertEqual(tool_out["status"]["provider"], "valhalla")
        self.assertEqual(tool_out["status"]["distance_km"], 12.4)
        self.assertEqual(tool_out["status"]["duration_min"], 15)
        self.assertIn("Partez vers le nord.", tool_out["text"])
        self.assertIn("maplibre-gl", html_resp.body.decode("utf-8"))

        # Défaut google_embed : iframe saddr/daddr/dirflg=d
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_emb = await tools.search_show_maps(
                origin="45.76404,4.83566",
                destination="45.78000,4.85000",
                travel_mode="driving",
                print_map=True,
            )
        emb_body = res_emb[0].body.decode("utf-8")
        self.assertIn("saddr=", emb_body)
        self.assertIn("daddr=", emb_body)
        self.assertIn("dirflg=d", emb_body)
        self.assertIn("output=embed", emb_body)

        # Test _sample_route_waypoints (court -> vide, long -> 3 points 25/50/75%)
        long_pts = [[45.70 + i * 0.01, 4.80 + i * 0.01] for i in range(9)]
        self.assertEqual(emt._sample_route_waypoints(long_pts, 1.5), [])
        sampled_wps = emt._sample_route_waypoints(long_pts, 18.5)
        self.assertEqual(len(sampled_wps), 3)
        self.assertEqual(sampled_wps[0], f"{long_pts[2][0]:.5f},{long_pts[2][1]:.5f}")
        self.assertEqual(sampled_wps[1], f"{long_pts[4][0]:.5f},{long_pts[4][1]:.5f}")
        self.assertEqual(sampled_wps[2], f"{long_pts[6][0]:.5f},{long_pts[6][1]:.5f}")

        # Alternates Valhalla : sélectionne le trajet le plus rapide (N7) au lieu du détour principal (A7)
        alt_pts = [[45.70 + i * 0.01, 4.82 + i * 0.005] for i in range(9)]
        alt_encoded = _encode_polyline(alt_pts, precision=6)
        detour_encoded = _encode_polyline(long_pts, precision=6)

        def _handler_alt(method: str, url: str, **kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url and method == "POST":
                self.assertEqual(kw.get("json", {}).get("alternates"), 2)
                return _FakeResponse(
                    200,
                    {
                        "trip": {
                            "summary": {"length": 27.6, "time": 1500.0},
                            "legs": [{"shape": detour_encoded, "maneuvers": [{"instruction": "Prendre A7", "length": 18.0}]}],
                        },
                        "alternates": [
                            {
                                "trip": {
                                    "summary": {"length": 18.5, "time": 1140.0},
                                    "legs": [{"shape": alt_encoded, "maneuvers": [{"instruction": "Prendre N7", "length": 15.0}]}],
                                }
                            }
                        ],
                    },
                )
            return _FakeResponse(500)

        emt._MAPS_CACHE.clear()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_alt, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_alt = await tools.search_show_maps(
                origin="45.70,4.82",
                destination="45.78,4.86",
                travel_mode="driving",
                print_map=True,
            )
        alt_html, alt_out = res_alt
        self.assertEqual(alt_out["status"]["distance_km"], 18.5)
        self.assertEqual(alt_out["status"]["duration_min"], 19)
        self.assertIn("Prendre N7", alt_out["text"])
        self.assertIn("&waypoints=", alt_out["text"])
        alt_body = alt_html.body.decode("utf-8")
        self.assertIn("+to:", alt_body)
        self.assertIn("dirflg=d", alt_body)

    async def test_route_osrm_fallback_when_valhalla_fails(self) -> None:
        def _handler(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url:
                return _FakeResponse(503)
            if "router.project-osrm.org" in url and method == "GET":
                self.assertIn("steps=true", url)
                return _FakeResponse(
                    200,
                    {
                        "routes": [
                            {
                                "distance": 5400.0,
                                "duration": 660.0,
                                "geometry": {
                                    "coordinates": [[4.8357, 45.7640], [4.8500, 45.7800]]
                                },
                                "legs": [
                                    {
                                        "steps": [
                                            {
                                                "name": "Quai du Rhône",
                                                "distance": 800.0,
                                                "maneuver": {"type": "turn", "modifier": "left"},
                                            }
                                        ]
                                    }
                                ],
                            }
                        ]
                    },
                )
            return _FakeResponse(404)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res = await tools.search_show_maps(
                origin="45.7640,4.8357",
                destination="45.7800,4.8500",
                travel_mode="bicycling",
                print_map=False,
            )

        self.assertIsInstance(res, dict)
        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(res["status"]["provider"], "osrm")
        self.assertIn("Quai du Rhône", res["text"])

    async def test_route_transit_transitous_multileg_and_429_fallback(self) -> None:
        walk_poly = _encode_polyline([[45.7640, 4.8357], [45.7660, 4.8380]], precision=7)
        metro_poly = _encode_polyline([[45.7660, 4.8380], [45.7800, 4.8500]], precision=7)

        def _handler_ok(_method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "api.transitous.org" in url:
                return _FakeResponse(
                    200,
                    {
                        "plan": {
                            "itineraries": [
                                {
                                    "duration": 1200,
                                    "startTime": "2026-12-20T10:00:00Z",
                                    "endTime": "2026-12-20T10:20:00Z",
                                    "legs": [
                                        {
                                            "mode": "WALK",
                                            "duration": 300,
                                            "from": {"name": "Départ", "lat": 45.7640, "lon": 4.8357},
                                            "to": {"name": "Station A", "lat": 45.7660, "lon": 4.8380},
                                            "legGeometry": {"points": walk_poly, "precision": 7},
                                        },
                                        {
                                            "mode": "SUBWAY",
                                            "routeShortName": "M1",
                                            "duration": 900,
                                            "from": {"name": "Station A", "lat": 45.7660, "lon": 4.8380},
                                            "to": {"name": "Arrivée", "lat": 45.7800, "lon": 4.8500},
                                            "legGeometry": {"points": metro_poly, "precision": 7},
                                        },
                                    ],
                                }
                            ]
                        }
                    },
                )
            return _FakeResponse(404)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_ok, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res = await tools.search_show_maps(
                origin="45.7640,4.8357",
                destination="45.7800,4.8500",
                travel_mode="transit",
                print_map=True,
                __user__={"valves": emt.Tools.UserValves(MAP_RENDERER="maplibre")},
            )

        self.assertIsInstance(res, tuple)
        html_resp, tool_out = res
        self.assertEqual(tool_out["status"]["provider"], "transitous")
        self.assertEqual(tool_out["status"]["duration_min"], 20)
        payload = _extract_map_payload(html_resp)
        # 2 tronçons : marche pointillée grise, métro plein bleu
        self.assertEqual(len(payload["polylines"]), 2)
        self.assertTrue(payload["polylines"][0]["dashed"])
        self.assertEqual(payload["polylines"][0]["color"], "#64748b")
        self.assertFalse(payload["polylines"][1]["dashed"])
        self.assertEqual(payload["polylines"][1]["color"], "#2563eb")
        # 3 marqueurs : départ vert, arrivée rouge, correspondance orange
        colors = [m["color"] for m in payload["markers"]]
        self.assertIn("#16a34a", colors)
        self.assertIn("#dc2626", colors)
        self.assertIn("#f59e0b", colors)

        # Fallback 429 -> liaison pointillée + lien Google Maps
        emt._MAPS_CACHE.clear()

        def _handler_429(_method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "api.transitous.org" in url:
                return _FakeResponse(429)
            return _FakeResponse(404)

        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_429, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_fb = await tools.search_show_maps(
                origin="45.7640,4.8357",
                destination="45.7800,4.8500",
                travel_mode="transit",
                print_map=True,
                __user__={"valves": emt.Tools.UserValves(MAP_RENDERER="maplibre")},
            )

        fb_html, fb_out = res_fb
        self.assertEqual(fb_out["status"]["provider"], "fallback")
        self.assertIn("google.com/maps/dir", fb_out["text"])
        fb_payload = _extract_map_payload(fb_html)
        self.assertEqual(len(fb_payload["polylines"]), 1)
        self.assertTrue(fb_payload["polylines"][0]["dashed"])

        # Défaut google_embed en mode transit -> dirflg=r + output=embed
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_429, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_emb = await tools.search_show_maps(
                origin="45.7640,4.8357",
                destination="45.7800,4.8500",
                travel_mode="transit",
                print_map=True,
            )
        emb_body = res_emb[0].body.decode("utf-8")
        self.assertIn("saddr=", emb_body)
        self.assertIn("daddr=", emb_body)
        self.assertIn("dirflg=r", emb_body)
        self.assertIn("output=embed", emb_body)

    async def test_custom_map_validation_error_and_suppress_ui(self) -> None:
        tools = emt.Tools()
        # Marqueur invalide (lat manquante) -> invalid_arguments
        res_bad = await tools.search_show_maps(markers=[{"lng": 2.35}])
        self.assertIsInstance(res_bad, dict)
        self.assertEqual(res_bad["status"]["status"], "error")
        self.assertEqual(res_bad["status"]["error_code"], "invalid_arguments")

        # print_map=False -> dict seul
        res_no_ui = await tools.search_show_maps(
            markers=[{"lat": 48.8566, "lng": 2.3522, "label": "Paris"}],
            print_map=False,
        )
        self.assertIsInstance(res_no_ui, dict)
        self.assertEqual(res_no_ui["status"]["mode"], "custom_map")

        # _echo_suppress_map_ui=True -> dict seul
        res_sup = await tools.search_show_maps(
            markers=[{"lat": 48.8566, "lng": 2.3522, "label": "Paris"}],
            print_map=True,
            __metadata__={"_echo_suppress_map_ui": True},
        )
        self.assertIsInstance(res_sup, dict)
        self.assertEqual(res_sup["status"]["mode"], "custom_map")

    def test_cache_ttl_hit_expiration_and_lru_eviction(self) -> None:
        now = 1000.0
        with mock.patch.object(emt.time, "monotonic", side_effect=lambda: now):
            emt._cache_set("k1", {"v": 1}, ttl_sec=60)
            self.assertEqual(emt._cache_get("k1"), (True, {"v": 1}))

            now = 1061.0
            self.assertEqual(emt._cache_get("k1"), (False, None))

            # Éviction LRU : insère max+1 entrées après accès sur la plus ancienne
            for i in range(emt._CACHE_MAX_ENTRIES):
                emt._cache_set(f"item:{i}", i, ttl_sec=300)
            # Promouvoir item:0 pour que item:1 devienne LRU
            self.assertEqual(emt._cache_get("item:0"), (True, 0))
            emt._cache_set("item:extra", 999, ttl_sec=300)
            self.assertEqual(len(emt._MAPS_CACHE), emt._CACHE_MAX_ENTRIES)
            self.assertEqual(emt._cache_get("item:0"), (True, 0))
            self.assertEqual(emt._cache_get("item:1"), (False, None))

    async def test_route_valhalla_avoid_shortest_alternatives_and_cache_isolation(self) -> None:
        p_fast = [[44.78 + i * 0.01, 4.80 + i * 0.01] for i in range(6)]
        p_short = [[44.78 + i * 0.008, 4.81 + i * 0.005] for i in range(6)]
        enc_fast = _encode_polyline(p_fast, precision=6)
        enc_short = _encode_polyline(p_short, precision=6)
        recorded_bodies: List[Dict[str, Any]] = []

        def _handler(method: str, url: str, **kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url and method == "POST":
                body = kw.get("json") or {}
                recorded_bodies.append(body)
                return _FakeResponse(
                    200,
                    {
                        "trip": {
                            "summary": {"length": 25.0, "time": 1200.0},
                            "legs": [{"shape": enc_fast, "maneuvers": [{"instruction": "Via A7", "length": 20.0}]}],
                        },
                        "alternates": [
                            {
                                "trip": {
                                    "summary": {"length": 18.2, "time": 1500.0},
                                    "legs": [{"shape": enc_short, "maneuvers": [{"instruction": "Via N7", "length": 15.0}]}],
                                }
                            },
                            {
                                "trip": {
                                    "summary": {"length": 22.4, "time": 1620.0},
                                    "legs": [{"shape": enc_short, "maneuvers": [{"instruction": "Via D86", "length": 19.0}]}],
                                }
                            },
                        ],
                    },
                )
            return _FakeResponse(500)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            # 1) Requête standard (plus rapide)
            res_std = await tools.search_show_maps(
                origin="44.78,4.80",
                destination="44.93,4.89",
                travel_mode="driving",
                print_map=False,
            )
            # 2) Même couple A->B mais avoid + shortest -> ne doit PAS réutiliser le cache
            res_avoid = await tools.search_show_maps(
                origin="44.78,4.80",
                destination="44.93,4.89",
                travel_mode="driving",
                avoid=["highways", "tolls"],
                route_preference="shortest",
                print_map=False,
            )

        self.assertEqual(len(recorded_bodies), 2)
        self.assertNotIn("costing_options", recorded_bodies[0])
        self.assertEqual(res_std["status"]["distance_km"], 25.0)
        self.assertEqual(res_std["status"]["duration_min"], 20)
        self.assertEqual(res_std["status"]["route_preference"], "fastest")

        auto_opts = recorded_bodies[1].get("costing_options", {}).get("auto", {})
        self.assertEqual(auto_opts.get("use_highways"), 0.0)
        self.assertEqual(auto_opts.get("use_tolls"), 0.0)
        self.assertTrue(auto_opts.get("shortest"))
        self.assertEqual(res_avoid["status"]["distance_km"], 18.2)
        self.assertEqual(res_avoid["status"]["duration_min"], 25)
        self.assertEqual(res_avoid["status"]["route_preference"], "shortest")
        self.assertEqual(res_avoid["status"]["avoid"], ["highways", "tolls"])
        self.assertIn("Via N7", res_avoid["text"])
        alts = res_avoid["status"].get("alternatives") or []
        self.assertEqual(len(alts), 2)
        self.assertIn("Alternatives :", res_avoid["text"])

    async def test_route_valhalla_explicit_waypoints_multileg(self) -> None:
        leg1_pts = [[44.78, 4.80], [44.82, 4.83]]
        leg2_pts = [[44.82, 4.83], [44.88, 4.86], [44.93, 4.89]]
        enc_leg1 = _encode_polyline(leg1_pts, precision=6)
        enc_leg2 = _encode_polyline(leg2_pts, precision=6)
        seen_bodies: List[Dict[str, Any]] = []

        def _handler(method: str, url: str, **kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url and method == "POST":
                seen_bodies.append(kw.get("json") or {})
                return _FakeResponse(
                    200,
                    {
                        "trip": {
                            "summary": {"length": 21.0, "time": 1380.0},
                            "legs": [
                                {"shape": enc_leg1, "maneuvers": [{"instruction": "Quitter départ", "length": 6.0}]},
                                {"shape": enc_leg2, "maneuvers": [{"instruction": "Rejoindre arrivée", "length": 15.0}]},
                            ],
                        }
                    },
                )
            return _FakeResponse(500)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_ml = await tools.search_show_maps(
                origin="44.78,4.80",
                destination="44.93,4.89",
                waypoints=["44.82,4.83"],
                travel_mode="driving",
                print_map=True,
                __user__={"valves": {"MAP_RENDERER": "maplibre"}},
            )
            res_emb = await tools.search_show_maps(
                origin="44.78,4.80",
                destination="44.93,4.89",
                waypoints=["44.82,4.83"],
                travel_mode="driving",
                print_map=True,
            )

        self.assertGreaterEqual(len(seen_bodies), 1)
        body0 = seen_bodies[0]
        self.assertEqual(len(body0.get("locations") or []), 3)
        self.assertNotIn("alternates", body0)

        ml_html, ml_out = res_ml
        self.assertEqual(ml_out["status"]["waypoints_count"], 1)
        self.assertIn("Quitter départ", ml_out["text"])
        self.assertIn("Rejoindre arrivée", ml_out["text"])
        payload = _extract_map_payload(ml_html)
        # 4 points uniques (jonction [44.82, 4.83] non dupliquée)
        poly_pts = payload["polylines"][0]["points"]
        self.assertEqual(len(poly_pts), 4)
        # Marqueur étape ambre (#f59e0b)
        amber = [m for m in payload["markers"] if m.get("color") == "#f59e0b"]
        self.assertEqual(len(amber), 1)
        self.assertIn("Étape 1", amber[0]["popup"])

        emb_body = res_emb[0].body.decode("utf-8")
        self.assertIn("+to:", emb_body)

    async def test_route_waypoints_limits_10_ok_9_external_and_11_error(self) -> None:
        tools = emt.Tools()
        wps_11 = [f"{45.00 + i * 0.01:.2f},4.80" for i in range(11)]
        res_err = await tools.search_show_maps(
            origin="44.90,4.80",
            destination="45.20,4.80",
            waypoints=wps_11,
            print_map=False,
        )
        self.assertEqual(res_err["status"]["status"], "error")
        self.assertEqual(res_err["status"]["error_code"], "invalid_arguments")

        wps_10 = [f"{45.00 + i * 0.01:.2f},4.80" for i in range(10)]
        chain = [[44.90, 4.80], *[[45.00 + i * 0.01, 4.80] for i in range(10)], [45.20, 4.80]]
        legs = [
            {
                "shape": _encode_polyline([chain[i], chain[i + 1]], precision=6),
                "maneuvers": [{"instruction": f"Leg {i + 1}", "length": 1.0}],
            }
            for i in range(len(chain) - 1)
        ]

        def _handler(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url and method == "POST":
                return _FakeResponse(
                    200,
                    {"trip": {"summary": {"length": 35.0, "time": 2400.0}, "legs": legs}},
                )
            return _FakeResponse(500)

        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_10 = await tools.search_show_maps(
                origin="44.90,4.80",
                destination="45.20,4.80",
                waypoints=wps_10,
                print_map=True,
            )

        html_10, out_10 = res_10
        self.assertEqual(out_10["status"]["status"], "success")
        self.assertEqual(out_10["status"]["waypoints_count"], 10)
        # Embed Google Maps (+to:) conserve les 10 waypoints (10 occurrences "+to:")
        emb_body = html_10.body.decode("utf-8")
        self.assertEqual(emb_body.count("+to:"), 10)
        # Lien externe Google Maps api=1 plafonné à 9 waypoints
        wp_match = re.search(r"&waypoints=([^)\s&]+)", out_10["text"])
        self.assertIsNotNone(wp_match)
        ext_wps = wp_match.group(1).split("|")
        self.assertEqual(len(ext_wps), 9)
        self.assertIn("9 premières étapes", out_10["text"])

    async def test_route_osrm_exclude_400_fallbacks(self) -> None:
        osrm_ok_payload = {
            "routes": [
                {
                    "distance": 19200.0,
                    "duration": 1440.0,
                    "geometry": {"coordinates": [[4.80, 44.78], [4.89, 44.93]]},
                    "legs": [{"steps": [{"name": "N7", "distance": 1000.0, "maneuver": {"type": "continue"}}]}],
                }
            ]
        }

        # Cas 1 : exclude=motorway,toll -> 400, repli exclude=motorway -> 200
        seen_urls_1: List[str] = []

        def _handler_partial(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url:
                return _FakeResponse(503)
            if "router.project-osrm.org" in url and method == "GET":
                seen_urls_1.append(url)
                if "exclude=motorway,toll" in url:
                    return _FakeResponse(400)
                return _FakeResponse(200, osrm_ok_payload)
            return _FakeResponse(404)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_partial, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_p = await tools.search_show_maps(
                origin="44.78,4.80",
                destination="44.93,4.89",
                travel_mode="driving",
                avoid=["highways", "tolls"],
                print_map=False,
            )

        self.assertEqual(len(seen_urls_1), 2)
        self.assertIn("exclude=motorway,toll", seen_urls_1[0])
        self.assertIn("exclude=motorway", seen_urls_1[1])
        self.assertNotIn("toll", seen_urls_1[1])
        self.assertEqual(res_p["status"]["provider"], "osrm")
        self.assertIs(res_p["status"].get("avoid_applied"), False)
        self.assertIn("OSRM public", res_p["text"])
        self.assertIn("péages", res_p["text"])

        # Cas 2 : 400 sur exclude=motorway,toll ET exclude=motorway -> repli sans exclude
        emt._MAPS_CACHE.clear()
        seen_urls_2: List[str] = []

        def _handler_none(method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "valhalla1.openstreetmap.de" in url:
                return _FakeResponse(503)
            if "router.project-osrm.org" in url and method == "GET":
                seen_urls_2.append(url)
                if "exclude=" in url:
                    return _FakeResponse(400)
                return _FakeResponse(200, osrm_ok_payload)
            return _FakeResponse(404)

        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler_none, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res_n = await tools.search_show_maps(
                origin="44.78,4.80",
                destination="44.93,4.89",
                travel_mode="driving",
                avoid=["highways", "tolls"],
                print_map=False,
            )

        self.assertEqual(len(seen_urls_2), 3)
        self.assertNotIn("exclude=", seen_urls_2[2])
        self.assertIs(res_n["status"].get("avoid_applied"), False)
        self.assertIn("autoroutes", res_n["text"])
        self.assertIn("péages", res_n["text"])

    def test_sample_route_waypoints_haversine_dense_start(self) -> None:
        # 20 points serrés sur ~0.85 km au départ, puis 8 points espacés sur ~25 km
        dense_start = [[44.78 + i * 0.0004, 4.80] for i in range(20)]
        last_lat = dense_start[-1][0]
        sparse_tail = [[last_lat + j * 0.028, 4.80] for j in range(1, 9)]
        pts = dense_start + sparse_tail

        total_km = sum(
            emt._haversine_km(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
            for i in range(1, len(pts))
        )
        sampled = emt._sample_route_waypoints(pts, total_km)
        self.assertEqual(len(sampled), 3)
        start = pts[0]
        end = pts[-1]
        for wp in sampled:
            lat, lon = (float(x) for x in wp.split(","))
            d_start = emt._haversine_km(start[0], start[1], lat, lon)
            d_end = emt._haversine_km(end[0], end[1], lat, lon)
            self.assertGreaterEqual(d_start, 0.8)
            self.assertGreaterEqual(d_end, 0.8)
            # Aucun point échantillonné ne doit rester bloqué dans le 1er km dense
            self.assertGreater(d_start, 1.0)

    async def test_route_transit_ignores_avoid_and_waypoints_with_note(self) -> None:
        def _handler(_method: str, url: str, **_kw: Any) -> _FakeResponse:
            if "api.transitous.org" in url:
                return _FakeResponse(429)
            return _FakeResponse(404)

        tools = emt.Tools()
        with (
            mock.patch.object(emt.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_handler, **kw)),
            mock.patch.object(emt, "_rate_limit_host", new=mock.AsyncMock()),
        ):
            res = await tools.search_show_maps(
                origin="45.7640,4.8357",
                destination="45.7800,4.8500",
                travel_mode="transit",
                avoid=["highways", "tolls"],
                waypoints=["45.7700,4.8400"],
                print_map=False,
            )

        self.assertEqual(res["status"]["status"], "success")
        self.assertNotIn("avoid", res["status"])
        self.assertNotIn("waypoints_count", res["status"])
        self.assertIn("ignorés en mode transit", res["text"])
        self.assertIn("étape(s) ignorée(s) en mode transit", res["text"])


if __name__ == "__main__":
    unittest.main()
