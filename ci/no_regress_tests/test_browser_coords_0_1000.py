# -*- coding: utf-8 -*-
"""Tests unitaires hors-prod : coordonnées normalisées 0..1000, zoom cumulatif, overlays cyan et contrats browser."""

import ast
import inspect
import math
import pathlib
import sys
import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

ROOT = next(p for p in pathlib.Path(__file__).resolve().parents if (p / "VERSION").is_file())
OWUI_LIBS = ROOT / "14-owui-libs"
if str(OWUI_LIBS) not in sys.path:
    sys.path.insert(0, str(OWUI_LIBS))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_browser_lib  # noqa: E402
import echo_prompts  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_browser_api_subset() -> dict[str, Any]:
    """Extrait les constantes et fonctions pures de 22-docker-browser-worker/browser_api.py via AST."""
    path = ROOT / "22-docker-browser-worker" / "browser_api.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    wanted_vars = {
        "MAX_ZOOM_SCALE",
        "ZOOM_TARGET_PX",
        "ZOOM_MIN_BOX",
        "COORD_SCALE",
        "CURSOR_OVERLAY_JS",
        "HIGHLIGHT_OVERLAY_JS",
    }
    wanted_funcs = {
        "_full_vp_box",
        "_normalize_point_to_css",
        "_project_zoom_box_to_css",
        "clamp_zoom_box",
    }

    selected_nodes = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id in wanted_vars for t in node.targets):
                selected_nodes.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            selected_nodes.append(node)

    mod = ast.Module(body=selected_nodes, type_ignores=[])
    ns: dict[str, Any] = {"Any": Any, "math": math}
    exec(compile(mod, str(path), "exec"), ns)
    return ns


BROWSER_API = _load_browser_api_subset()


class TestBrowserApiPureCoords(unittest.TestCase):
    """Validation des helpers purs de projection 0..1000 et de clamp dans browser_api.py."""

    def setUp(self) -> None:
        self.full_vp_box = BROWSER_API["_full_vp_box"]
        self.norm_pt = BROWSER_API["_normalize_point_to_css"]
        self.proj_box = BROWSER_API["_project_zoom_box_to_css"]
        self.desktop = {"width": 1280, "height": 800}
        self.mobile = {"width": 412, "height": 915}

    def test_full_vp_box_desktop_and_mobile(self) -> None:
        self.assertEqual(self.full_vp_box(self.desktop), {"x1": 0, "y1": 0, "x2": 1280, "y2": 800})
        self.assertEqual(self.full_vp_box(self.mobile), {"x1": 0, "y1": 0, "x2": 412, "y2": 915})

    def test_normalize_point_exact_corners_and_center(self) -> None:
        d_box = self.full_vp_box(self.desktop)
        self.assertEqual(self.norm_pt(0, 0, d_box), (0.0, 0.0))
        self.assertEqual(self.norm_pt(500, 500, d_box), (640.0, 400.0))
        self.assertEqual(self.norm_pt(1000, 1000, d_box), (1280.0, 800.0))

        m_box = self.full_vp_box(self.mobile)
        self.assertEqual(self.norm_pt(0, 0, m_box), (0.0, 0.0))
        self.assertEqual(self.norm_pt(500, 500, m_box), (206.0, 457.5))
        self.assertEqual(self.norm_pt(1000, 1000, m_box), (412.0, 915.0))

    def test_normalize_point_invalid_values(self) -> None:
        box = self.full_vp_box(self.desktop)
        invalid_cases = [
            (-1, 500),
            (500, -1),
            (1001, 500),
            (500, 1001),
            (True, 500),
            (500, False),
            (float("nan"), 500),
            (500, float("inf")),
            (float("-inf"), 500),
        ]
        for x, y in invalid_cases:
            with self.subTest(x=x, y=y):
                with self.assertRaises(ValueError):
                    self.norm_pt(x, y, box)

    def test_project_zoom_box_invalid_values(self) -> None:
        box = self.full_vp_box(self.desktop)
        invalid_boxes = [
            {"x1": -1, "y1": 0, "x2": 500, "y2": 500},
            {"x1": 0, "y1": -1, "x2": 500, "y2": 500},
            {"x1": 0, "y1": 0, "x2": 1001, "y2": 500},
            {"x1": 0, "y1": 0, "x2": 500, "y2": 1001},
            {"x1": True, "y1": 0, "x2": 500, "y2": 500},
            {"x1": 0, "y1": False, "x2": 500, "y2": 500},
            {"x1": float("nan"), "y1": 0, "x2": 500, "y2": 500},
            {"x1": 0, "y1": 0, "x2": float("inf"), "y2": 500},
            {"x1": 500, "y1": 0, "x2": 500, "y2": 500},
            {"x1": 600, "y1": 0, "x2": 500, "y2": 500},
            {"x1": 0, "y1": 500, "x2": 500, "y2": 500},
            {"x1": 0, "y1": 600, "x2": 500, "y2": 500},
            {"x1": 0, "y1": 0, "x2": 500},  # clé manquante y2
            {"y1": 0, "x2": 500, "y2": 500},  # clé manquante x1
        ]
        for zb in invalid_boxes:
            with self.subTest(zb=zb):
                with self.assertRaises(ValueError):
                    self.proj_box(zb, box, self.desktop)

    def test_project_zoom_box_cumulative_desktop(self) -> None:
        base0 = self.full_vp_box(self.desktop)
        z1 = self.proj_box({"x1": 200, "y1": 200, "x2": 600, "y2": 600}, base0, self.desktop)
        self.assertEqual(z1, {"x1": 256, "y1": 160, "x2": 768, "y2": 480})

        z2 = self.proj_box({"x1": 500, "y1": 500, "x2": 1000, "y2": 1000}, z1, self.desktop)
        self.assertEqual(z2, {"x1": 512, "y1": 320, "x2": 768, "y2": 480})

        # Point (500, 500) dans z2 -> centre exact de z2
        self.assertEqual(self.norm_pt(500, 500, z2), (640.0, 400.0))

    def test_project_zoom_box_mobile_full_and_half(self) -> None:
        base0 = self.full_vp_box(self.mobile)
        full = self.proj_box({"x1": 0, "y1": 0, "x2": 1000, "y2": 1000}, base0, self.mobile)
        self.assertEqual(full, {"x1": 0, "y1": 0, "x2": 412, "y2": 915})

        half = self.proj_box({"x1": 0, "y1": 500, "x2": 1000, "y2": 1000}, base0, self.mobile)
        self.assertEqual(half, {"x1": 0, "y1": 458, "x2": 412, "y2": 915})

    def test_overlays_cyan_ring_and_no_grid_or_red_crosshair(self) -> None:
        for name in ("CURSOR_OVERLAY_JS", "HIGHLIGHT_OVERLAY_JS"):
            js = BROWSER_API[name]
            with self.subTest(overlay=name):
                self.assertIn("#00ffff", js)
                self.assertIn("ctx.arc(", js)
                self.assertNotIn("#ff0000", js.lower())
                self.assertNotIn("red", js.lower())
                self.assertNotIn("grid", js.lower())
                self.assertNotIn("crénel", js.lower())
                self.assertNotIn("crenel", js.lower())


class TestEchoBrowserLibAndDispatcher(unittest.IsolatedAsyncioTestCase):
    """Validation des schémas, méthodes EchoBrowserLib et state machine zoom de BrowserToolDispatcher."""

    def test_schema_no_vision_grid_and_mentions_0_1000(self) -> None:
        schema_str = str(echo_browser_lib.BROWSER_TOOLS_SCHEMA)
        self.assertNotIn("vision_grid", schema_str)
        self.assertIn("0..1000", schema_str)

        by_name = {t["name"]: t for t in echo_browser_lib.BROWSER_TOOLS_SCHEMA}
        dom_props = by_name["action_interact_dom"]["parameters"]["properties"]
        self.assertIn("0..1000", dom_props["x"]["description"])
        self.assertIn("0..1000", dom_props["y"]["description"])
        self.assertIn("0..1000", by_name["action_zoom_in"]["description"])

    def test_echo_browser_lib_no_vision_grid_method_or_param(self) -> None:
        self.assertFalse(hasattr(echo_browser_lib.EchoBrowserLib, "vision_grid"))
        for name, member in inspect.getmembers(echo_browser_lib.EchoBrowserLib, predicate=inspect.isfunction):
            sig = inspect.signature(member)
            with self.subTest(method=name):
                self.assertNotIn("vision_grid_step", sig.parameters)

    def _make_dispatcher(self) -> echo_browser_lib.BrowserToolDispatcher:
        disp = echo_browser_lib.BrowserToolDispatcher(
            sid="sid_test",
            browser_session_id="bsid_test",
            chat_id="chat_test",
            user_id="user_test",
            events=None,
            http_timeout=10,
            browser_mode="desktop",
            show_browser_hud=False,
            use_multimodal_vision=True,
            prune_threshold=50000,
        )
        disp.browser.start_screencast = AsyncMock(return_value={"status": "success"})
        disp.browser.stop_screencast = AsyncMock(return_value={"status": "success"})
        disp.browser.highlight = AsyncMock(return_value={
            "status": "success",
            "screenshot_b64": "AAAA",
            "metadata": [],
            "url": "https://example.test",
        })
        disp.browser.vision_capture = AsyncMock(return_value={
            "status": "success",
            "screenshot_b64": "BBBB",
            "zoom": {"scale": 2.5},
            "url": "https://example.test",
        })
        disp.browser._action = AsyncMock(return_value={
            "status": "success",
            "screenshot_b64": "CCCC",
            "metadata": [],
            "url": "https://example.test",
        })
        return disp

    async def test_zoom_in_success_single_capture_and_preserves_message(self) -> None:
        disp = self._make_dispatcher()
        with patch.object(echo_browser_lib, "deploy_browser_navigation_monitor", new=AsyncMock()):
            parts, n_calls, err_streak, _, last_fn = await disp.execute_tool_calls(
                [{"name": "action_zoom_in", "args": {"x1": 200, "y1": 200, "x2": 600, "y2": 600}, "id": "c1"}],
                remaining_slice_calls=5,
                current_model_key="MODEL_TEST",
                history=[],
            )
        self.assertEqual(n_calls, 1)
        self.assertEqual(err_streak, 0)
        self.assertEqual(last_fn, "action_zoom_in")
        self.assertEqual(disp.browser.vision_capture.await_count, 1)
        disp.browser.vision_capture.assert_awaited_once_with(
            zoom_box={"x1": 200, "y1": 200, "x2": 600, "y2": 600}
        )
        self.assertTrue(disp.is_zooming)
        self.assertEqual(disp.zoom_attempts, 1)
        fr = parts[0]["functionResponse"]
        self.assertEqual(fr["response"]["status"], "success")
        self.assertIn("Zoom appliqué", fr["response"]["message"])
        self.assertIn("×2.5", fr["response"]["message"])
        self.assertNotIn("Capture d'écran disponible", fr["response"]["message"])
        self.assertEqual(parts[1]["inlineData"]["data"], "BBBB")

    async def test_zoom_in_error_resets_or_keeps_false_and_propagates(self) -> None:
        disp = self._make_dispatcher()
        disp.browser.vision_capture = AsyncMock(return_value={
            "status": "error",
            "message": "hors plage [0, 1000]",
        })
        with patch.object(echo_browser_lib, "deploy_browser_navigation_monitor", new=AsyncMock()):
            parts, n_calls, err_streak, _, _ = await disp.execute_tool_calls(
                [{"name": "action_zoom_in", "args": {"x1": -5, "y1": 0, "x2": 500, "y2": 500}, "id": "c2"}],
                remaining_slice_calls=5,
                current_model_key="MODEL_TEST",
                history=[],
            )
        self.assertEqual(n_calls, 1)
        self.assertEqual(err_streak, 1)
        self.assertFalse(disp.is_zooming)
        self.assertEqual(disp.zoom_attempts, 0)
        fr = parts[0]["functionResponse"]
        self.assertEqual(fr["response"]["status"], "error")
        self.assertIn("hors plage", fr["response"]["message"])
        self.assertEqual(len(parts), 1)

    async def test_zoom_out_preserves_message_and_resets_state(self) -> None:
        disp = self._make_dispatcher()
        disp.is_zooming = True
        disp.zoom_attempts = 2
        with patch.object(echo_browser_lib, "deploy_browser_navigation_monitor", new=AsyncMock()):
            parts, n_calls, err_streak, _, last_fn = await disp.execute_tool_calls(
                [{"name": "action_zoom_out", "args": {}, "id": "c3"}],
                remaining_slice_calls=5,
                current_model_key="MODEL_TEST",
                history=[],
            )
        self.assertEqual(n_calls, 1)
        self.assertEqual(err_streak, 0)
        self.assertEqual(last_fn, "action_zoom_out")
        disp.browser.vision_capture.assert_awaited_once_with(zoom_out=True)
        self.assertFalse(disp.is_zooming)
        self.assertEqual(disp.zoom_attempts, 0)
        fr = parts[0]["functionResponse"]
        self.assertIn("Zoom annulé", fr["response"]["message"])
        self.assertNotIn("Capture d'écran disponible", fr["response"]["message"])
        self.assertEqual(parts[1]["inlineData"]["data"], "BBBB")

    async def test_interact_dom_hover_preserves_zoom_and_click_resets_zoom(self) -> None:
        disp = self._make_dispatcher()
        disp.is_zooming = True
        disp.zoom_attempts = 2
        with patch.object(echo_browser_lib, "deploy_browser_navigation_monitor", new=AsyncMock()):
            await disp.execute_tool_calls(
                [{"name": "action_interact_dom", "args": {"action_type": "hover", "x": 500, "y": 500}, "id": "c4"}],
                remaining_slice_calls=5,
                current_model_key="MODEL_TEST",
                history=[],
            )
        self.assertTrue(disp.is_zooming)
        self.assertEqual(disp.zoom_attempts, 2)

        with patch.object(echo_browser_lib, "deploy_browser_navigation_monitor", new=AsyncMock()):
            await disp.execute_tool_calls(
                [{"name": "action_interact_dom", "args": {"action_type": "click", "x": 500, "y": 500}, "id": "c5"}],
                remaining_slice_calls=5,
                current_model_key="MODEL_TEST",
                history=[],
            )
        self.assertFalse(disp.is_zooming)
        self.assertEqual(disp.zoom_attempts, 0)


class TestSysNavBrowserPrompt(unittest.TestCase):
    """Vérification des directives visuelles 0..1000 dans echo_prompts.SYS_NAV_BROWSER."""

    def test_sys_nav_browser_directives(self) -> None:
        prompt = echo_prompts.SYS_NAV_BROWSER
        self.assertIn("0..1000", prompt)
        self.assertIn("anneau cyan", prompt)
        self.assertNotIn("48px", prompt)
        self.assertNotIn("crénelures", prompt)
        self.assertNotIn("vision_grid=True", prompt)


if __name__ == "__main__":
    unittest.main()
