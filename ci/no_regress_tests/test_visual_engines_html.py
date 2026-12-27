# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires moteurs visuels, HTML/CSP, cartes, UI_VERSION et génération d'images."""

from __future__ import annotations

import ast
import asyncio
import base64
import inspect
import re
import sys
import typing
import unittest
from pathlib import Path
from typing import Literal, Union
from unittest import mock
from fastapi.responses import HTMLResponse
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import types
from typing import Any
from PIL import Image

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"

for _p in (str(LIBS_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import universal_visual_generator as uvg  # noqa: E402

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_constants  # noqa: E402
import echo_prompts  # noqa: E402
import echo_ui  # noqa: E402
from echo_visuals import VisualEngine  # noqa: E402
import echo_maps_tool as emt  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_migrations  # noqa: E402
import echo_protocol  # noqa: E402
import echo_state_manager  # noqa: E402
from engines._gemini_shared.codec import merge_gemini_gen_overrides  # noqa: E402
from engines.gemini_aistudio.driver import GeminiAiStudioEngine  # noqa: E402
from engines.gemini_codeassist.driver import GeminiCodeAssistEngine  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


EXPECTED_ENGINES = (
    "html",
    "echarts",
    "science",
    "mermaid",
    "markmap",
    "bio",
    "chem",
    "svg",
)


REMOVED_ENGINES = (
    "sketch",
    "timeline",
    "cytoscape",
    "gantt",
    "vega",
    "aframe",
    "astro",
    "bpmn",
    "wavedrom",
    "leaflet",
)


def _extract_literal_values(annotation: object) -> tuple[str, ...]:
    """Extrait les valeurs littérales depuis Literal[...] ou Optional[Literal[...]]."""
    origin = typing.get_origin(annotation)
    if origin is Literal:
        return tuple(str(v) for v in typing.get_args(annotation))
    if origin is Union:
        for arg in typing.get_args(annotation):
            if typing.get_origin(arg) is Literal:
                return tuple(str(v) for v in typing.get_args(arg))
    return ()


def _extract_all_engines_from_ast() -> list[str]:
    """Extrait la liste all_engines définie dans Tools.generate_rich_visualization."""
    src = (TOOLS_DIR / "universal_visual_generator.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "generate_rich_visualization":
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name) and target.id == "all_engines":
                            if isinstance(stmt.value, ast.List):
                                return [
                                    elt.value
                                    for elt in stmt.value.elts
                                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                                ]
    return []


class TestVisualEnginesRegistryAndSSOT(unittest.TestCase):
    """Axe 1 : cohérence SSOT des 8 moteurs, suppression des 10 obsolètes et alias map/leaflet."""

    def test_literal_signature_matches_expected_8_engines(self) -> None:
        hints = typing.get_type_hints(uvg.Tools.generate_rich_visualization)
        literal_engines = _extract_literal_values(hints["moteur"])
        self.assertEqual(len(literal_engines), 8)
        self.assertEqual(set(literal_engines), set(EXPECTED_ENGINES))
        for removed in REMOVED_ENGINES:
            self.assertNotIn(removed, literal_engines)

    def test_all_engines_list_matches_expected_8_engines(self) -> None:
        all_engines = _extract_all_engines_from_ast()
        self.assertEqual(len(all_engines), 8)
        self.assertEqual(set(all_engines), set(EXPECTED_ENGINES))
        for removed in REMOVED_ENGINES:
            self.assertNotIn(removed, all_engines)

    def test_visual_engine_has_dedicated_config_for_each_engine(self) -> None:
        payload = base64.b64encode(b"test").decode("ascii")
        mermaid_cfg = VisualEngine.get_config("mermaid", payload)
        for engine in EXPECTED_ENGINES:
            cfg = VisualEngine.get_config(engine, payload)
            self.assertIsInstance(cfg, dict)
            self.assertIn("scripts", cfg)
            self.assertIn("container", cfg)
            self.assertIn("init", cfg)
            if engine != "mermaid":
                self.assertNotEqual(
                    cfg,
                    mermaid_cfg,
                    f"Le moteur '{engine}' ne doit pas retomber sur le fallback mermaid.",
                )

        # Vérifie que map et son alias rétrocompatible leaflet retournent tous deux MapLibre GL + OpenFreeMap
        map_cfg = VisualEngine.get_config("map", payload)
        leaflet_alias_cfg = VisualEngine.get_config("leaflet", payload)
        self.assertEqual(map_cfg, leaflet_alias_cfg)
        self.assertIn("maplibre-gl", " ".join(map_cfg["scripts"]))
        self.assertIn("tiles.openfreemap.org/styles/", map_cfg["init"])

    def test_prompts_ssot_and_format_placeholders(self) -> None:
        rendered_gen = echo_prompts.SYS_VISUAL_GENERATE.format(
            directive_moteur="Utiliser 'html'."
        )
        for engine in EXPECTED_ENGINES:
            self.assertIn(f"'{engine}'", rendered_gen)

        manual_match = re.search(
            r"<technical_manual>([\s\S]*?)</technical_manual>", rendered_gen
        )
        self.assertIsNotNone(manual_match)
        manual_text = manual_match.group(1) if manual_match else ""
        for removed in REMOVED_ENGINES:
            self.assertNotIn(f"'{removed}'", manual_text)

        rendered_critic = echo_prompts.SYS_VISUAL_SCHEMA_CRITIC.format(
            moteur="html",
            intention="Tester le widget",
            donnees_contextuelles="Donnees test",
        )
        for removed in REMOVED_ENGINES:
            self.assertNotIn(f"`{removed}`", rendered_critic)

    def test_tool_guide_documents_8_engines_and_excludes_removed(self) -> None:
        guide_path = LIBS_DIR / "tool_guides" / "visual_and_system_metrics.md"
        content = guide_path.read_text(encoding="utf-8")
        self.assertIn("8 moteurs", content)
        self.assertIn("search_show_maps", content)
        for engine in EXPECTED_ENGINES:
            self.assertIn(f'"{engine}"', content)

        kw_match = re.search(r"^keywords:\s*\[([^\]]+)\]", content, re.MULTILINE)
        self.assertIsNotNone(kw_match)
        keywords_line = kw_match.group(1) if kw_match else ""
        for removed in REMOVED_ENGINES:
            self.assertNotIn(f'"{removed}"', content)
            self.assertNotIn(removed, [k.strip() for k in keywords_line.split(",")])


class TestHtmlEngineSecurityAndCSP(unittest.TestCase):
    """Axe 2 : CSP stricte, absence de sous-iframe et exécution script inline sécurisée."""

    def test_html_engine_config_csp_and_empty_scripts(self) -> None:
        payload = base64.b64encode(b"<div>Hello</div>").decode("ascii")
        cfg = VisualEngine.get_config("html", payload)
        self.assertEqual(cfg["scripts"], [])
        csp = cfg.get("csp", "")
        self.assertIn("default-src 'none'", csp)
        self.assertIn("connect-src 'none'", csp)
        self.assertIn("img-src data: blob:", csp)
        self.assertIn(
            "https://cdn.jsdelivr.net/npm/html-to-image@1.11.11/dist/html-to-image.js",
            csp,
        )

    def test_build_rich_view_html_injects_csp_in_head_before_scripts(self) -> None:
        payload = "<div>Widget</div><script>window.__ok = true;</script>"
        html_doc = echo_ui.EchoUI.build_rich_view_html("html", payload)
        lower = html_doc.lower()
        csp_marker = '<meta http-equiv="content-security-policy"'
        self.assertIn(csp_marker, lower)

        csp_idx = lower.index(csp_marker)
        head_end = lower.index("</head>")
        first_script_idx = lower.index("<script")
        self.assertLess(csp_idx, head_end)
        self.assertLess(csp_idx, first_script_idx)

        self.assertIn("securitypolicyviolation", html_doc)
        self.assertNotIn("echo-html-frame", html_doc)
        self.assertNotIn("<iframe", lower)
        self.assertIn("document.createElement('script')", html_doc)
        self.assertIn("External script blocked by ECHO html engine:", html_doc)
        self.assertIn("HTML Widget Error:", html_doc)

    def test_build_rich_view_html_does_not_inject_csp_for_echarts(self) -> None:
        payload = '{"xAxis": {"type": "category"}, "yAxis": {}, "series": []}'
        html_doc = echo_ui.EchoUI.build_rich_view_html("echarts", payload)
        self.assertNotIn('<meta http-equiv="Content-Security-Policy"', html_doc)


class TestExtractFencedBlockAndFallback(unittest.TestCase):
    """Axes 3 & 4 : extraction de blocs Markdown avec backticks internes et fallback."""

    def test_extract_simple_html_fence(self) -> None:
        raw = "```html\n<div>OK</div>\n```"
        lang, body = uvg.Tools._extract_fenced_block(raw)
        self.assertEqual(lang, "html")
        self.assertEqual(body, "<div>OK</div>")

    def test_extract_raw_html_without_fence(self) -> None:
        raw = "<div>Fragment brut</div>"
        lang, body = uvg.Tools._extract_fenced_block(raw)
        self.assertEqual(lang, "")
        self.assertEqual(body, "<div>Fragment brut</div>")

    def test_extract_html_fence_with_nested_triple_backticks(self) -> None:
        inner = '<div>\n<pre>```js\nconst a = 1;\n```</pre>\n</div>'
        raw = f"```html\n{inner}\n```"
        lang, body = uvg.Tools._extract_fenced_block(raw)
        self.assertEqual(lang, "html")
        self.assertIn("const a = 1;", body)
        self.assertIn("</div>", body)
        self.assertEqual(body, inner)

    def test_removed_engine_falls_back_to_mermaid_safely(self) -> None:
        payload = base64.b64encode(b"graph TD; A-->B;").decode("ascii")
        fallback_cfg = VisualEngine.get_config("sketch", payload)
        mermaid_cfg = VisualEngine.get_config("mermaid", payload)
        self.assertEqual(fallback_cfg, mermaid_cfg)


class TestVisualToCodexExport(unittest.TestCase):
    """Axe 5 : export visuel HUD vers Codex (main) sans violation CSP ni fetch(dataUrl)."""

    def test_build_rich_view_html_codex_button_and_protocol_fr_en(self) -> None:
        cases = (
            (
                "html",
                "<div>Widget</div>",
                "fr",
                "Envoyer la vue en cours (PNG) dans le Codex (main)",
                "Envoyé",
            ),
            (
                "echarts",
                '{"xAxis": {"type": "category"}, "yAxis": {}, "series": []}',
                "en",
                "Send current view (PNG) to Codex (main)",
                "Sent",
            ),
        )
        for engine, payload, lang, expected_title, expected_sent in cases:
            with self.subTest(engine=engine, lang=lang):
                html_doc = echo_ui.EchoUI.build_rich_view_html(engine, payload, lang=lang)
                self.assertIn('id="echo-iv-btn-codex"', html_doc)
                self.assertIn("window.echoSendToCodex", html_doc)
                self.assertIn("echo:save-to-codex", html_doc)
                self.assertIn("echo:codex-saved", html_doc)
                self.assertIn("echo:codex-error", html_doc)
                self.assertRegex(
                    html_doc,
                    r"postMessage\(\s*\{[\s\S]*?type:\s*'echo:save-to-codex'[\s\S]*?dataUrl:",
                )
                self.assertNotIn("dataUrlToBlob", html_doc)
                self.assertNotIn("fetch(dataUrl)", html_doc)
                self.assertIn("getFallbackCodexPayload", html_doc)
                self.assertIn(".svg", html_doc)
                self.assertIn(".html", html_doc)
                self.assertIn("html-to-image unavailable", html_doc)
                self.assertIn("opts.error", html_doc)
                self.assertIn(expected_title, html_doc)
                self.assertIn(expected_sent, html_doc)

    def test_frontend_codex_factorization_and_sso(self) -> None:
        webui_src = REPO_ROOT / "16-docker-echo-webui" / "src" / "lib"
        echo_api_src = (webui_src / "apis" / "echo" / "index.ts").read_text(encoding="utf-8")
        codeblock_src = (
            webui_src / "components" / "chat" / "Messages" / "CodeBlock.svelte"
        ).read_text(encoding="utf-8")
        iframe_src = (
            webui_src / "components" / "common" / "FullHeightIframe.svelte"
        ).read_text(encoding="utf-8")

        req_json_match = re.search(
            r"export async function echoRequestJson[\s\S]*?\n\}",
            echo_api_src,
        )
        self.assertIsNotNone(req_json_match)
        self.assertIn("credentials: init.credentials ?? 'include'", req_json_match.group(0))

        fetch_blob_match = re.search(
            r"export const echoFetchBlob[\s\S]*?\n\};",
            echo_api_src,
        )
        self.assertIsNotNone(fetch_blob_match)
        self.assertIn("credentials: 'include'", fetch_blob_match.group(0))

        for helper_name in (
            "resolveUniqueCodexMainPath",
            "decodeDataUrlToFile",
            "sendToEchoCodexMain",
        ):
            self.assertIn(f"export const {helper_name}", echo_api_src)

        send_helper_match = re.search(
            r"export const sendToEchoCodexMain[\s\S]*?\n\};",
            echo_api_src,
        )
        self.assertIsNotNone(send_helper_match)
        send_helper_body = send_helper_match.group(0)
        self.assertNotIn("|| !token", send_helper_body)
        self.assertNotIn("!opts.token", send_helper_body)

        self.assertRegex(codeblock_src, r"import\s*\{[^}]*sendToEchoCodexMain[^}]*\}")
        self.assertIn("sendToEchoCodexMain(", codeblock_src)
        send_to_codex_match = re.search(
            r"const sendToCodex = async \(\) => \{[\s\S]*?\n\t\};",
            codeblock_src,
        )
        self.assertIsNotNone(send_to_codex_match)
        self.assertNotIn("!echoToken", send_to_codex_match.group(0))
        self.assertNotIn("!token", send_to_codex_match.group(0))

        self.assertRegex(iframe_src, r"import\s*\{[^}]*sendToEchoCodexMain[^}]*\}")
        self.assertIn("sendToEchoCodexMain(", iframe_src)
        self.assertIn("handleSaveToCodex", iframe_src)
        self.assertIn("echo:save-to-codex", iframe_src)
        self.assertRegex(
            iframe_src,
            r"requestEchoTabOpen\([^)]*'echo-codex'",
        )
        handle_save_match = re.search(
            r"async function handleSaveToCodex[\s\S]*?\n\t\}",
            iframe_src,
        )
        self.assertIsNotNone(handle_save_match)
        self.assertNotIn("!token", handle_save_match.group(0))
        self.assertNotIn("!echoToken", handle_save_match.group(0))

    def test_ui_version_and_dockerfile_aligned(self) -> None:
        webui_dir = REPO_ROOT / "16-docker-echo-webui"
        ui_version = (webui_dir / "UI_VERSION").read_text(encoding="utf-8").strip()
        dockerfile_src = (webui_dir / "Dockerfile").read_text(encoding="utf-8")
        build_info_src = (webui_dir / "scripts" / "build-info.js").read_text(encoding="utf-8")
        svelte_cfg_src = (webui_dir / "svelte.config.js").read_text(encoding="utf-8")
        vite_cfg_src = (webui_dir / "vite.config.ts").read_text(encoding="utf-8")
        self.assertRegex(ui_version, r"^\d+\.\d+\.\d+\.\d+$")
        self.assertIn(f'LABEL version="{ui_version}"', dockerfile_src)
        self.assertIn("export function resolveUiVersion", build_info_src)
        self.assertIn("resolveUiVersion", svelte_cfg_src)
        self.assertIn("resolveUiVersion", vite_cfg_src)


class TestVisualReliabilityAndMapsV2(unittest.TestCase):
    """Axe 6 : fiabilité visuelle (retry 3 paliers, loading hooks, MapLibre, search_show_maps)."""

    def test_gen_schema_max_tries_is_3(self) -> None:
        self.assertEqual(echo_constants.GEN_SCHEMA_MAX_TRIES, 3)

    def test_echarts_keeps_animations_and_uses_loading_attribute(self) -> None:
        payload = base64.b64encode(b"{}").decode("ascii")
        cfg = VisualEngine.get_config("echarts", payload)
        init_js = cfg["init"]
        self.assertNotIn("animation = false", init_js)
        self.assertNotIn("animation: false", init_js)
        self.assertIn("target.setAttribute('data-echo-visual-loading', '1')", init_js)
        self.assertIn("target.removeAttribute('data-echo-visual-loading')", init_js)
        self.assertIn("chart.on('finished', markDone)", init_js)

    def test_bio_loading_watchdog_tolerant_pdb_and_browser_api_polling(self) -> None:
        payload = base64.b64encode(b"1BNA").decode("ascii")
        cfg = VisualEngine.get_config("bio", payload)
        init_js = cfg["init"]
        self.assertIn("target.setAttribute('data-echo-visual-loading', '1')", init_js)
        self.assertIn("target.removeAttribute('data-echo-visual-loading')", init_js)
        self.assertIn("8000", init_js)
        self.assertIn("rawData.length <= 160", init_js)

        browser_api_src = (
            REPO_ROOT / "22-docker-browser-worker" / "browser_api.py"
        ).read_text(encoding="utf-8")
        self.assertIn("data-echo-visual-loading", browser_api_src)
        self.assertIn(".maplibregl-canvas", browser_api_src)
        self.assertIn("max(settle_ms, 6000)", browser_api_src)

    def test_map_engine_maplibre_openfreemap_features(self) -> None:
        payload = base64.b64encode(b"{}").decode("ascii")
        cfg = VisualEngine.get_config("map", payload)
        init_js = cfg["init"]
        self.assertIn("tiles.openfreemap.org/styles/", init_js)
        self.assertIn("fitBounds", init_js)
        self.assertIn("polylines", init_js)
        self.assertIn("preserveDrawingBuffer: true", init_js)
        self.assertIn("data-echo-visual-loading", init_js)
        self.assertIn("map.once('idle'", init_js)

    def test_universal_visual_generator_retry_and_honest_rejection(self) -> None:
        src = (TOOLS_DIR / "universal_visual_generator.py").read_text(encoding="utf-8")
        self.assertIn("locked_first_engine", src)
        self.assertIn('no_fallback_engines = {"bio", "chem"}', src)
        self.assertIn('"error_code": "visual_quality_rejected"', src)
        self.assertIn('best_cand["score"] <= 3', src)
        self.assertIn('4 <= best_cand["score"] < 6', src)
        self.assertIn('"status": "warning"', src)
        self.assertNotIn("LeafletSchema", src)
        self.assertNotIn("LeafletMarker", src)

    def test_search_show_maps_signature_places_and_custom_mode(self) -> None:
        tools = emt.Tools()
        sig = inspect.signature(tools.search_show_maps)
        for param in ("query", "origin", "destination", "travel_mode", "markers", "polylines", "title", "print_map"):
            self.assertIn(param, sig.parameters)

        # Mode Lieu (place) souverain : mock _search_places + _enrich_overpass_tags -> HTML MapLibre
        fake_places = [
            {
                "title": "Lyon",
                "address": "Lyon, France",
                "latitude": 45.764,
                "longitude": 4.8357,
                "url": "https://www.openstreetmap.org/relation/120965",
                "engine": "openstreetmap",
                "osm": {"type": "relation", "id": 120965},
            }
        ]
        with (
            mock.patch.object(tools, "_search_places", new=mock.AsyncMock(return_value=fake_places)),
            mock.patch.object(tools, "_enrich_overpass_tags", new=mock.AsyncMock(return_value=fake_places)),
        ):
            res_place = asyncio.run(tools.search_show_maps(query="Lyon", print_map=True))
            res_place_ml = asyncio.run(
                tools.search_show_maps(
                    query="Lyon",
                    print_map=True,
                    __user__={"valves": emt.Tools.UserValves(MAP_RENDERER="maplibre")},
                )
            )
        self.assertIsInstance(res_place, tuple)
        place_html, place_out = res_place
        self.assertIsInstance(place_html, HTMLResponse)
        self.assertIn("output=embed", place_html.body.decode("utf-8"))
        self.assertIn("maplibre-gl", res_place_ml[0].body.decode("utf-8"))
        self.assertEqual(place_out["status"]["status"], "success")
        self.assertEqual(place_out["status"]["mode"], "place")

        # Mode Carte Custom : retourne (HTMLResponse, dict) avec MapLibre + echo:open-external-url
        res = asyncio.run(
            tools.search_show_maps(
                markers=[{"lat": 45.764, "lng": 4.8357, "label": "Lyon"}],
                polylines=[{"points": [(45.764, 4.8357), (48.8566, 2.3522)], "dashed": True}],
                title="Lyon -> Paris",
                print_map=True,
            )
        )
        self.assertIsInstance(res, tuple)
        html_resp, tool_out = res
        self.assertIsInstance(html_resp, HTMLResponse)
        html_body = html_resp.body.decode("utf-8")
        self.assertIn("maplibre-gl", html_body)
        self.assertIn("echo:open-external-url", html_body)
        self.assertEqual(tool_out["status"]["status"], "success")
        self.assertEqual(tool_out["status"]["mode"], "custom_map")

    def test_map_viewer_and_full_height_iframe_external_url_allowlist(self) -> None:
        resp = echo_ui.EchoUI.map_viewer(
            "Lyon",
            lang="fr",
            places=[{"title": "Bellecour", "uri": "https://maps.google.com/?cid=42"}],
            latitude=45.7578,
            longitude=4.832,
        )
        body = resp.body.decode("utf-8")
        self.assertIn("echo-map-places", body)
        self.assertIn("Bellecour", body)
        self.assertIn("echo:open-external-url", body)
        self.assertIn("&hl=fr", body)
        self.assertNotIn("&ll=", body)

        resp_coords = echo_ui.EchoUI.map_viewer("", lang="fr", latitude=45.7578, longitude=4.832)
        body_coords = resp_coords.body.decode("utf-8")
        self.assertIn("q=45.757800%2C4.832000&hl=fr&output=embed", body_coords)

        resp_route = echo_ui.EchoUI.map_viewer(
            "", lang="fr", origin="Lyon", destination="Valence", travel_mode="transit"
        )
        body_route = resp_route.body.decode("utf-8")
        self.assertIn("saddr=Lyon", body_route)
        self.assertIn("daddr=Valence", body_route)
        self.assertIn("dirflg=r", body_route)
        self.assertIn("output=embed", body_route)

        # Waypoints +to: actifs hors transit et ignorés en mode transit
        resp_wp = echo_ui.EchoUI.map_viewer(
            "",
            lang="fr",
            origin="Lyon",
            destination="Valence",
            travel_mode="driving",
            waypoints=["45.70000,4.85000", "45.50000,4.86000"],
        )
        body_wp = resp_wp.body.decode("utf-8")
        self.assertIn("+to:", body_wp)
        self.assertIn("dirflg=d", body_wp)

        resp_wp_transit = echo_ui.EchoUI.map_viewer(
            "",
            lang="fr",
            origin="Lyon",
            destination="Valence",
            travel_mode="transit",
            waypoints=["45.70000,4.85000"],
        )
        self.assertNotIn("+to:", resp_wp_transit.body.decode("utf-8"))

        iframe_src = (
            REPO_ROOT
            / "16-docker-echo-webui"
            / "src"
            / "lib"
            / "components"
            / "common"
            / "FullHeightIframe.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn("function handleOpenExternalUrl", iframe_src)
        self.assertIn("echo:open-external-url", iframe_src)
        self.assertIn("maps\\.app\\.goo\\.gl", iframe_src)


TESTS_DIR = Path(__file__).resolve().parent


def _load_visual_module() -> Any:
    """Charge le module universal_visual_generator.py avec stubs isolés des dépendances runtime."""
    stubs: dict[str, types.ModuleType] = {}

    def _stub(name: str, **attrs: Any) -> None:
        mod = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(mod, k, v)
        stubs[name] = mod

    _stub("echo_events", EchoEvents=object)
    _stub("echo_core", echo_tool=lambda *a, **kw: (lambda fn: fn), wrap_tool_output=lambda **kw: kw, split_thought_process=lambda t: ("", t))
    _stub("echo_http", load_image_as_base64=lambda *a, **kw: None)
    _stub("echo_browser_lib", render_ephemeral_html=lambda *a, **kw: None)
    _stub("echo_ui", EchoUI=object)
    _stub("echo_codex_git", CodexRepo=object)
    _stub(
        "echo_subagent_hub",
        close_subagent_session=lambda *a, **kw: None,
        extract_response_parts_and_text=lambda *a, **kw: ([], ""),
        get_subagent_meta=lambda *a, **kw: None,
        mark_subagent_running=lambda *a, **kw: None,
        save_subagent_meta=lambda *a, **kw: None,
    )

    tool_path = TOOLS_DIR / "universal_visual_generator.py"
    with mock.patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location("_echo_test_uvg", str(tool_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Impossible de charger {tool_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


def _load_visual_tools_class() -> Any:
    """Charge `Tools` depuis universal_visual_generator.py avec stubs isolés des dépendances runtime."""
    return _load_visual_module().Tools


class TestImageGenNanoBanana3(unittest.TestCase):
    """Vérifie la migration gemini-nano-banana-3, les helpers image, les threads et la migration 010."""

    def test_constants_nano_banana_3(self) -> None:
        cfg = echo_constants.ECHO_MODELS_REGISTRY["MODEL_IMAGE_GEN"]
        self.assertEqual(cfg["ai_studio_id"], "gemini-nano-banana-3")
        self.assertEqual(cfg["ca_model_id"], "gemini-nano-banana-3")
        self.assertNotIn("maxOutputTokens", cfg["generationConfig"])
        gen_cfg = echo_constants.get_generation_config("MODEL_IMAGE_GEN")
        self.assertNotIn("temperature", gen_cfg)
        self.assertNotIn("maxOutputTokens", gen_cfg)
        self.assertEqual(gen_cfg["thinkingConfig"]["thinkingLevel"], "medium")
        self.assertEqual(len(echo_constants.IMAGE_GEN_VALID_RATIOS), 14)
        self.assertEqual(
            set(echo_constants.IMAGE_GEN_INPUT_MIMES),
            {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"},
        )
        self.assertEqual(len(echo_constants.IMAGE_GEN_INPUT_MIMES), 5)
        self.assertFalse(
            any(item.startswith("MODEL_IMAGE_GEN") for item in echo_constants.ECHO_MODEL_THINKING_ENUM)
        )

    def test_prepare_request_context_deep_merges_image_config(self) -> None:
        payload = {
            "contents": [{"role": "user", "parts": [{"text": "cube"}]}],
            "generationConfig": {
                "responseModalities": ["TEXT", "IMAGE"],
                "imageConfig": {
                    "aspectRatio": "16:9",
                    "imageSize": "1K",
                    "background": "TRANSPARENT",
                },
            },
        }
        override = {"imageConfig": {"aspectRatio": "1:1"}}
        merged = merge_gemini_gen_overrides(payload["generationConfig"], override)
        self.assertEqual(
            merged["imageConfig"],
            {"aspectRatio": "1:1", "imageSize": "1K", "background": "TRANSPARENT"},
        )

        aistudio_eng = GeminiAiStudioEngine()
        aistudio_spec = aistudio_eng._resolve_model_spec(echo_constants.MODEL_HEPHAESTUS)
        aistudio_body = aistudio_eng._build_request_body(
            aistudio_spec,
            payload,
            wire_tier=None,
            gen_config_override=override,
        )
        self.assertEqual(
            aistudio_body["generationConfig"]["imageConfig"],
            {"aspectRatio": "1:1", "imageSize": "1K", "background": "TRANSPARENT"},
        )

        ca_eng = GeminiCodeAssistEngine()
        ca_spec = ca_eng._resolve_model_spec(echo_constants.MODEL_HEPHAESTUS)
        ca_env = ca_eng._build_envelope(
            ca_spec,
            payload,
            chat_id="c1",
            wire_tier=None,
            enable_paid_credits=False,
            gen_config_override=override,
        )
        self.assertEqual(
            ca_env["request"]["generationConfig"]["imageConfig"],
            {"aspectRatio": "1:1", "imageSize": "1K", "background": "TRANSPARENT"},
        )

    def test_sanitize_image_stem(self) -> None:
        tools_cls = _load_visual_tools_class()
        self.assertEqual(tools_cls._sanitize_image_stem("Logo Écho.PNG"), "logo_echo")
        long_stem = tools_cls._sanitize_image_stem("a" * 40)
        self.assertEqual(len(long_stem), 32)
        self.assertEqual(tools_cls._sanitize_image_stem("a"), "")

    def test_ensure_png_conversion_and_fallback(self) -> None:
        tools_cls = _load_visual_tools_class()
        buf_jpg = io.BytesIO()
        Image.new("RGB", (4, 4), color=(255, 0, 0)).save(buf_jpg, format="JPEG")
        jpg_bytes = buf_jpg.getvalue()

        out_bytes, out_mime = tools_cls._ensure_png(jpg_bytes, "image/jpeg")
        self.assertEqual(out_mime, "image/png")
        self.assertTrue(out_bytes.startswith(b"\x89PNG"))

        png_out, png_mime = tools_cls._ensure_png(out_bytes, "image/png")
        self.assertEqual(png_mime, "image/png")
        self.assertEqual(png_out, out_bytes)

        bad_bytes = b"not-an-image"
        fb_bytes, fb_mime = tools_cls._ensure_png(bad_bytes, "image/jpeg")
        self.assertEqual(fb_bytes, bad_bytes)
        self.assertEqual(fb_mime, "image/jpeg")

    def test_load_reference_images_converts_unsupported_formats(self) -> None:
        mod = _load_visual_module()
        tools = mod.Tools()

        class _StubEvents:
            async def status(self, *args: Any, **kwargs: Any) -> None:
                return None

            async def running(self, *args: Any, **kwargs: Any) -> None:
                return None

            async def error(self, *args: Any, **kwargs: Any) -> None:
                return None

            async def major(self, *args: Any, **kwargs: Any) -> None:
                return None

            async def clear_running(self, *args: Any, **kwargs: Any) -> None:
                return None

        buf_gif = io.BytesIO()
        Image.new("RGB", (4, 4), color=(0, 128, 255)).save(buf_gif, format="GIF")
        gif_bytes = buf_gif.getvalue()

        buf_png = io.BytesIO()
        Image.new("RGB", (4, 4), color=(10, 200, 30)).save(buf_png, format="PNG")
        png_bytes = buf_png.getvalue()

        responses = {
            "main/anim.gif": {
                "ok": True,
                "mime": "image/gif",
                "b64": base64.b64encode(gif_bytes).decode("ascii"),
                "raw_bytes": gif_bytes,
            },
            "main/ok.png": {
                "ok": True,
                "mime": "image/png",
                "b64": base64.b64encode(png_bytes).decode("ascii"),
                "raw_bytes": png_bytes,
            },
            "main/bad.bmp": {
                "ok": True,
                "mime": "image/bmp",
                "b64": base64.b64encode(b"invalid-bmp").decode("ascii"),
                "raw_bytes": b"invalid-bmp",
            },
        }

        async def _fake_loader(target: str, **kwargs: Any) -> dict[str, Any]:
            return responses[target]

        events = _StubEvents()
        with mock.patch.object(mod, "load_image_as_base64", new=_fake_loader):
            parts_gif, targets_gif, err_gif = asyncio.run(
                tools._load_reference_images(["main/anim.gif"], "u1", "c1", events, "dlg_img_1", lang="fr")
            )
            self.assertIsNone(err_gif)
            self.assertEqual(targets_gif, ["main/anim.gif"])
            self.assertEqual(parts_gif[0]["inlineData"]["mimeType"], "image/png")
            self.assertTrue(base64.b64decode(parts_gif[0]["inlineData"]["data"]).startswith(b"\x89PNG"))

            parts_png, targets_png, err_png = asyncio.run(
                tools._load_reference_images(["main/ok.png"], "u1", "c1", events, "dlg_img_2", lang="fr")
            )
            self.assertIsNone(err_png)
            self.assertEqual(targets_png, ["main/ok.png"])
            self.assertEqual(parts_png[0]["inlineData"]["mimeType"], "image/png")
            self.assertEqual(base64.b64decode(parts_png[0]["inlineData"]["data"]), png_bytes)

            parts_bmp, targets_bmp, err_bmp = asyncio.run(
                tools._load_reference_images(["main/bad.bmp"], "u1", "c1", events, "dlg_img_3", lang="fr")
            )
            self.assertEqual(parts_bmp, [])
            self.assertEqual(targets_bmp, [])
            self.assertTrue(bool(err_bmp))

    def test_save_thread_step_preserves_distinct_thought_signatures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            mgr = echo_state_manager.EchoStateManager(
                user_id="u_test",
                chat_id="c_test",
                db_root_dir=tmp_dir,
            )
            parts = [
                {"text": "first", "thoughtSignature": "sig_1"},
                {"inlineData": {"mimeType": "image/png", "data": "AAAA"}, "thoughtSignature": "sig_2"},
            ]
            mgr.save_thread_step("dlg_img_sig", "c_test", "image_gen", 0, "model", parts)
            history = mgr.get_thread_history("dlg_img_sig")
            self.assertEqual(len(history), 1)
            reloaded = history[0]["parts"]
            self.assertEqual(reloaded[0].get("thoughtSignature"), "sig_1")
            self.assertEqual(reloaded[1].get("thoughtSignature"), "sig_2")

    def test_prompts_and_critic_schema(self) -> None:
        gen_prompt = echo_prompts.SYS_VISUAL_IMAGE_GEN.format(
            aspect_ratio="1:1",
            image_size="1K",
            background="transparent",
        )
        critic_prompt = echo_prompts.SYS_VISUAL_IMAGE_CRITIC.format(
            original_prompt="x",
            aspect_ratio="1:1",
            background="transparent",
        )
        self.assertIn("1K", gen_prompt)
        self.assertIn("transparent", gen_prompt)
        self.assertIn("Fond attendu : transparent", critic_prompt)
        self.assertNotIn("short_name", echo_protocol.VisualCriticOutput.model_fields)

    def test_migration_010_close_legacy_image_sessions(self) -> None:
        mig_path = LIBS_DIR / "migrations" / "010_close_legacy_image_sessions.py"
        run_fn = echo_migrations._load_and_validate_migration("010_close_legacy_image_sessions", str(mig_path))

        with tempfile.TemporaryDirectory() as tmp_data:
            db_path = Path(tmp_data) / "users" / "u1" / "chats" / "c1" / "session.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            echo_db_schema.ensure_db(str(db_path), echo_db_schema.DB_KIND_SESSION)

            prefix = echo_constants.SUBAGENT_META_PREFIX
            rows = [
                (
                    f"{prefix}dlg_img_a",
                    json.dumps({"sub_sid": "dlg_img_a", "engine": "image_gen", "status": "running", "is_running": True}),
                    100,
                ),
                (
                    f"{prefix}dlg_img_b",
                    json.dumps({"sub_sid": "dlg_img_b", "engine": "image_gen", "status": "purged", "purge_expires_at": 999}),
                    100,
                ),
                (
                    f"{prefix}thread_x",
                    json.dumps({"sub_sid": "thread_x", "engine": "delegate", "status": "running"}),
                    100,
                ),
            ]
            conn = sqlite3.connect(str(db_path))
            try:
                conn.executemany(
                    "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    rows,
                )
                conn.commit()
            finally:
                conn.close()

            with mock.patch.dict(os.environ, {"ECHO_DATA_DIR": tmp_data}):
                dry_res = run_fn(dry_run=True)
                self.assertEqual(dry_res["sessions_found"], 1)
                self.assertEqual(dry_res["sessions_closed"], 0)

                conn = sqlite3.connect(str(db_path))
                try:
                    raw_a = conn.execute(
                        "SELECT value FROM echo_settings WHERE key = ?", (f"{prefix}dlg_img_a",)
                    ).fetchone()[0]
                    self.assertEqual(json.loads(raw_a)["status"], "running")
                finally:
                    conn.close()

                apply_res = run_fn(dry_run=False)
                self.assertEqual(apply_res["sessions_found"], 1)
                self.assertEqual(apply_res["sessions_closed"], 1)

                conn = sqlite3.connect(str(db_path))
                try:
                    meta_a = json.loads(
                        conn.execute("SELECT value FROM echo_settings WHERE key = ?", (f"{prefix}dlg_img_a",)).fetchone()[0]
                    )
                    meta_b = json.loads(
                        conn.execute("SELECT value FROM echo_settings WHERE key = ?", (f"{prefix}dlg_img_b",)).fetchone()[0]
                    )
                    meta_x = json.loads(
                        conn.execute("SELECT value FROM echo_settings WHERE key = ?", (f"{prefix}thread_x",)).fetchone()[0]
                    )
                finally:
                    conn.close()

                self.assertEqual(meta_a["status"], "purged")
                self.assertFalse(meta_a["is_running"])
                self.assertFalse(meta_a["is_addressable"])
                self.assertEqual(meta_a["checkpoint_reason"], "purged_model_migration")
                self.assertGreater(meta_a["purge_expires_at"], meta_a["purged_at"])
                self.assertEqual(meta_b["purge_expires_at"], 999)
                self.assertEqual(meta_x["status"], "running")

                rerun_res = run_fn(dry_run=False)
                self.assertEqual(rerun_res["sessions_found"], 0)
                self.assertEqual(rerun_res["sessions_closed"], 0)


if __name__ == "__main__":
    unittest.main()
