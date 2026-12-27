# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires et d'intégration Lot 1 — i18n, AEC, Méta-Artéfacts."""

from __future__ import annotations

import asyncio
import contextvars
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Literal, get_args, get_type_hints
from unittest import mock

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
ROUTERS_DIR = (
    REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui"
    / "echo" / "routers"
)
BROWSER_DIR = REPO_ROOT / "22-docker-browser-worker"
MCP_MODULES_DIR = REPO_ROOT / "23-docker-mcp-broker" / "modules"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_aec  # noqa: E402
import echo_constants  # noqa: E402
import echo_http  # noqa: E402
import echo_i18n  # noqa: E402
import echo_migrations  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    echo_i18n.reload_catalogs()
    _ISOLATION_GUARD.restore()


def _load_module(mod_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {file_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_fake_open_webui() -> dict[str, types.ModuleType]:
    mod_root = types.ModuleType("open_webui")
    mod_root.__path__ = []
    mod_models = types.ModuleType("open_webui.models")
    mod_models.__path__ = []
    mod_chats = types.ModuleType("open_webui.models.chats")

    class _DummyChats:
        @staticmethod
        async def get_chat_by_id_and_user_id(*args: Any, **kwargs: Any) -> Any:
            return None

        @staticmethod
        async def get_chat_list_by_user_id_and_tag_name(
            *args: Any, **kwargs: Any
        ) -> list[Any]:
            return []

    mod_chats.Chats = _DummyChats
    mod_tags = types.ModuleType("open_webui.models.tags")
    mod_tags.Tags = object
    mod_utils = types.ModuleType("open_webui.utils")
    mod_utils.__path__ = []
    mod_channels = types.ModuleType("open_webui.utils.channels")
    mod_channels.extract_mentions = lambda content: []
    mod_channels.replace_mentions = lambda content: content
    mod_auth = types.ModuleType("open_webui.utils.auth")
    mod_auth.get_verified_user = lambda: None
    mod_echo = types.ModuleType("open_webui.echo")
    mod_echo.__path__ = []
    mod_runtime = types.ModuleType("open_webui.echo.runtime")
    mod_runtime.ensure_echo_sys_path = lambda: None

    return {
        "open_webui": mod_root,
        "open_webui.models": mod_models,
        "open_webui.models.chats": mod_chats,
        "open_webui.models.tags": mod_tags,
        "open_webui.utils": mod_utils,
        "open_webui.utils.channels": mod_channels,
        "open_webui.utils.auth": mod_auth,
        "open_webui.echo": mod_echo,
        "open_webui.echo.runtime": mod_runtime,
    }


class TestEchoAecIdentity(unittest.TestCase):
    """Axe 1 : EchoAEC.render_identity_context."""

    def test_render_identity_without_language_backward_compat(self) -> None:
        xml_out = echo_aec.EchoAEC.render_identity_context("Alice", gender="F")
        self.assertIn("<utilisateur>Alice</utilisateur>", xml_out)
        self.assertIn("<genre>Femme</genre>", xml_out)
        self.assertNotIn("<langue>", xml_out)

        xml_empty = echo_aec.EchoAEC.render_identity_context(
            "Bob", gender=None, language="   "
        )
        self.assertNotIn("<langue>", xml_empty)

    def test_render_identity_with_language(self) -> None:
        xml_out = echo_aec.EchoAEC.render_identity_context(
            "Carlos", gender="M", language="es-ES"
        )
        self.assertIn("  <utilisateur>Carlos</utilisateur>\n", xml_out)
        self.assertIn("  <genre>Homme</genre>\n", xml_out)
        self.assertIn("  <langue>es-ES</langue>\n", xml_out)
        self.assertLess(
            xml_out.index("<genre>"), xml_out.index("<langue>")
        )


class TestNewContextFilterI18n(unittest.IsolatedAsyncioTestCase):
    """Axe 2 : new_context_filter.inlet et persistance différentielle."""

    async def test_inlet_persists_locale_tz_and_no_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            ow_stubs = _make_fake_open_webui()
            with (
                mock.patch.dict(sys.modules, ow_stubs),
                mock.patch.object(
                    echo_constants, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_paths, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_state_manager, "ECHO_USERS_ROOT", users_root
                ),
            ):
                ncf_mod = _load_module(
                    "echo_test_ncf_lot1",
                    FILTERS_DIR / "new_context_filter.py",
                )
                with (
                    mock.patch.object(
                        ncf_mod, "wait_for_chat_clone",
                        new=mock.AsyncMock(return_value=None),
                    ),
                    mock.patch.object(
                        ncf_mod.EchoCompactionEngine,
                        "load_active_branch_messages",
                        new=mock.AsyncMock(return_value=[]),
                    ),
                ):
                    flt = ncf_mod.Filter()
                    body1 = {
                        "messages": [
                            {"role": "user", "content": "Hola", "id": "m1"}
                        ],
                        "metadata": {"chat_id": "c_i18n_1"},
                    }
                    meta1 = {
                        "chat_id": "c_i18n_1",
                        "user_message_id": "m1",
                        "variables": {
                            "{{USER_LANGUAGE}}": "es-ES",
                            "{{CURRENT_TIMEZONE}}": "Europe/Madrid",
                            "{{CURRENT_DATETIME}}": "2026-12-07 10:00:00",
                        },
                    }
                    user1 = {"id": "u_i18n_1", "name": "Carlos"}
                    res1 = await flt.inlet(
                        body1, __user__=user1, __metadata__=meta1
                    )

                    env_info = res1["metadata"]["_echo_env_info"]
                    self.assertEqual(env_info["langue"], "es-ES")
                    self.assertEqual(env_info["timezone"], "Europe/Madrid")

                    draft_txt = "\n".join(
                        p.get("text", "")
                        for p in res1["metadata"]["_echo_user_parts_draft"]
                    )
                    self.assertIn("<langue>es-ES</langue>", draft_txt)
                    self.assertIn('fuseau="Europe/Madrid"', draft_txt)

                    mgr = echo_state_manager.EchoStateManager(
                        user_id="u_i18n_1", chat_id=None
                    )
                    self.assertEqual(mgr.get_setting("user_locale"), "es-ES")
                    self.assertEqual(
                        mgr.get_setting("user_timezone"), "Europe/Madrid"
                    )

                    body2 = {
                        "messages": [
                            {"role": "user", "content": "Hola 2", "id": "m2"}
                        ],
                        "metadata": {"chat_id": "c_i18n_1"},
                    }
                    meta2 = {
                        "chat_id": "c_i18n_1",
                        "user_message_id": "m2",
                        "variables": {},
                    }
                    await flt.inlet(
                        body2, __user__=user1, __metadata__=meta2
                    )
                    self.assertEqual(
                        mgr.get_setting("user_timezone"), "Europe/Madrid"
                    )
                    self.assertEqual(mgr.get_setting("user_locale"), "es-ES")


class TestMigration007MetaArtifactNames(unittest.TestCase):
    """Axe 3 : 007_migrate_meta_artifact_names.run et découverte."""

    def setUp(self) -> None:
        self.mig_mod = _load_module(
            "echo_test_mig007",
            LIBS_DIR / "migrations" / "007_migrate_meta_artifact_names.py",
        )

    def test_discover_migrations_includes_007(self) -> None:
        discovered = dict(echo_migrations.discover_migrations())
        self.assertIn("007_migrate_meta_artifact_names", discovered)

    def test_dry_run_and_apply_and_idempotent(self) -> None:
        points_store = [
            {
                "id": "pt-1",
                "payload": {"artifact_name": "Profil d'Alignement"},
            },
            {
                "id": "pt-2",
                "payload": {"artifact_name": "Hypothèses d'Apprentissage"},
            },
            {
                "id": "pt-3",
                "payload": {"artifact_name": "alignment_profile"},
            },
        ]
        calls: list[tuple[str, str, Any]] = []

        class _FakeResp:
            def __init__(self, status: int, body: dict[str, Any]) -> None:
                self.status = status
                self._raw = json.dumps(body).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        def _fake_urlopen(req: Any, timeout: float = 15.0) -> _FakeResp:
            url = req.full_url
            method = req.get_method()
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            calls.append((method, url, body))
            if (
                method == "GET"
                and url.endswith("/collections/echo_meta_artifacts")
            ):
                return _FakeResp(200, {"status": "ok"})
            if method == "POST" and url.endswith("/points/scroll"):
                return _FakeResp(
                    200,
                    {
                        "result": {
                            "points": points_store,
                            "next_page_offset": None,
                        }
                    },
                )
            if method == "POST" and "/points/payload" in url:
                target_val = body["payload"]["artifact_name"]
                target_ids = set(body["points"])
                for pt in points_store:
                    if pt["id"] in target_ids:
                        pt["payload"]["artifact_name"] = target_val
                return _FakeResp(200, {"status": "ok"})
            raise AssertionError(f"Unexpected call: {method} {url}")

        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            res_dry = self.mig_mod.run(dry_run=True)
            self.assertTrue(res_dry["dry_run"])
            self.assertFalse(res_dry["skipped"])
            self.assertEqual(res_dry["points_scanned"], 3)
            self.assertEqual(res_dry["points_matched"], 2)
            self.assertEqual(res_dry["points_updated"], 0)
            self.assertFalse(
                any("/points/payload" in u for _, u, _ in calls)
            )

            calls.clear()
            res_apply = self.mig_mod.run(dry_run=False)
            self.assertFalse(res_apply["dry_run"])
            self.assertEqual(res_apply["points_matched"], 2)
            self.assertEqual(res_apply["points_updated"], 2)
            self.assertEqual(
                res_apply["by_target"],
                {"alignment_profile": 1, "learning_hypotheses": 1},
            )
            payload_calls = [c for c in calls if "/points/payload" in c[1]]
            self.assertEqual(len(payload_calls), 2)

            calls.clear()
            res_second = self.mig_mod.run(dry_run=False)
            self.assertEqual(res_second["points_matched"], 0)
            self.assertEqual(res_second["points_updated"], 0)

    def test_collection_not_found_404(self) -> None:
        err_404 = urllib.error.HTTPError(
            url="http://qdrant/collections/echo_meta_artifacts",
            code=404,
            msg="Not Found",
            hdrs=None,
            fp=io.BytesIO(b""),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err_404):
            res = self.mig_mod.run(dry_run=True)
        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "collection_not_found")

    def test_network_error_dry_run_skips_and_apply_raises(self) -> None:
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            res_dry = self.mig_mod.run(dry_run=True)
            self.assertTrue(res_dry["skipped"])
            self.assertEqual(res_dry["reason"], "qdrant_unreachable")
            with self.assertRaises(RuntimeError):
                self.mig_mod.run(dry_run=False)


class TestMetaArtifactsCanonicalSwitch(unittest.TestCase):
    """Axe 4 : Bascule Méta-Artéfacts & Conservation TTS."""

    def test_constants_and_tts_preserved(self) -> None:
        self.assertEqual(
            echo_constants.META_ARTIFACT_NAMES,
            ("alignment_profile", "learning_hypotheses", "writing_styles"),
        )
        self.assertEqual(
            echo_constants.ECHO_AUDIO_DEFAULT_TTS_VOICE,
            "en-US-AvaMultilingualNeural",
        )

    def test_memory_and_rag_tool_annotations(self) -> None:
        ow_stubs = _make_fake_open_webui()
        with mock.patch.dict(sys.modules, ow_stubs):
            rag_mod = _load_module(
                "echo_test_rag_tool_lot1",
                TOOLS_DIR / "memory_and_rag_tool.py",
            )
        hints_upd = get_type_hints(rag_mod.Tools.update_meta_artifact)
        self.assertEqual(
            set(get_args(hints_upd["artifact_name"])),
            {"alignment_profile", "learning_hypotheses", "writing_styles"},
        )
        hints_srch = get_type_hints(rag_mod.Tools.search_meta_artifacts)
        opt_args = get_args(hints_srch["artifact_name"])
        lit_type = next(
            a for a in opt_args if getattr(a, "__origin__", None) is Literal
        )
        self.assertEqual(
            set(get_args(lit_type)),
            {"alignment_profile", "learning_hypotheses", "writing_styles"},
        )

    def test_meta_artifacts_router_valid_names(self) -> None:
        ow_stubs = _make_fake_open_webui()
        fake_fastapi = types.ModuleType("fastapi")

        class _DummyRouter:
            def get(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

            def post(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

            def patch(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

            def delete(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

        fake_fastapi.APIRouter = _DummyRouter
        fake_fastapi.Depends = lambda x: x
        fake_fastapi.HTTPException = Exception
        fake_fastapi.Query = lambda *a, **kw: None
        ow_stubs["fastapi"] = fake_fastapi

        with mock.patch.dict(sys.modules, ow_stubs):
            router_mod = _load_module(
                "echo_test_meta_router_lot1",
                ROUTERS_DIR / "meta_artifacts.py",
            )
        self.assertEqual(
            router_mod._VALID_ARTIFACT_NAMES,
            ("alignment_profile", "learning_hypotheses", "writing_styles"),
        )

    def test_svelte_meta_artifacts_purged_legacy_values(self) -> None:
        svelte_path = (
            REPO_ROOT / "16-docker-echo-webui" / "src" / "lib"
            / "components" / "echo" / "EchoMetaArtifacts.svelte"
        )
        content = svelte_path.read_text(encoding="utf-8")
        self.assertNotIn("Profil d'Alignement", content)
        self.assertNotIn("Hypothèses d'Apprentissage", content)
        self.assertIn("alignment_profile", content)
        self.assertIn("learning_hypotheses", content)


class TestHttpAndWebSearchLocale(unittest.IsolatedAsyncioTestCase):
    """Axe 5 : echo_http.get_stealth_headers & sovereign_web_search."""

    def test_get_stealth_headers_locale(self) -> None:
        hdrs = echo_http.get_stealth_headers(locale="de-DE")
        self.assertTrue(hdrs["Accept-Language"].startswith("de-DE,de;q=0.9"))

    async def test_search_web_dynamic_and_explicit_locales(self) -> None:
        sws_mod = _load_module(
            "echo_test_sws_lot1", TOOLS_DIR / "sovereign_web_search.py"
        )
        tools = sws_mod.Tools()
        posted_params: list[dict[str, Any]] = []

        class _FakeResp:
            status_code = 200

            def json(self) -> dict[str, Any]:
                return {
                    "results": [
                        {
                            "title": "Result",
                            "url": "https://example.org",
                            "content": "Snippet",
                        }
                    ]
                }

        class _FakeAsyncClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def __aenter__(self) -> "_FakeAsyncClient":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def post(
                self, url: str, data: dict[str, Any], headers: dict[str, Any]
            ) -> _FakeResp:
                posted_params.append(dict(data))
                return _FakeResp()

        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            with (
                mock.patch.object(
                    echo_constants, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_paths, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_state_manager, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    sws_mod.httpx, "AsyncClient", _FakeAsyncClient
                ),
            ):
                mgr = echo_state_manager.EchoStateManager(
                    user_id="u_sws_1", chat_id=None
                )
                mgr.save_setting("user_locale", "pt-PT")

                res_dyn = await tools.search_web(
                    query="python",
                    __user__={"id": "u_sws_1"},
                    __metadata__={},
                )
                self.assertEqual(res_dyn["status"]["status"], "success")
                self.assertEqual(posted_params[-1]["language"], "pt-PT")

                res_mv = await tools.search_web(
                    query="python",
                    __user__={"id": "u_sws_none"},
                    __metadata__={"variables": {"{{USER_LANGUAGE}}": "it-IT"}},
                )
                self.assertEqual(res_mv["status"]["status"], "success")
                self.assertEqual(posted_params[-1]["language"], "it-IT")

                for loc in (
                    "fr-FR", "en-US", "es-ES", "de-DE", "it-IT", "pt-PT", "all"
                ):
                    res_exp = await tools.search_web(
                        query="python",
                        language=loc,
                        __user__={"id": "u_sws_1"},
                        __metadata__={},
                    )
                    self.assertEqual(res_exp["status"]["status"], "success")
                    self.assertEqual(posted_params[-1]["language"], loc)


class TestBrowserWorkerAndCallers(unittest.IsolatedAsyncioTestCase):
    """Axe 6 : browser_api.py, EchoBrowserLib et navigation_engine_tool."""

    def _build_browser_api_stubs(self) -> dict[str, types.ModuleType]:
        mod_b64 = types.ModuleType("pybase64")
        mod_orjson = types.ModuleType("orjson")
        mod_orjson.loads = json.loads
        mod_orjson.dumps = lambda obj, **kw: json.dumps(obj).encode("utf-8")
        mod_h2t = types.ModuleType("html2text")
        mod_h2t.HTML2Text = object
        mod_pil = types.ModuleType("PIL")
        mod_pil.__path__ = []
        mod_pil_img = types.ModuleType("PIL.Image")
        mod_pil_draw = types.ModuleType("PIL.ImageDraw")
        mod_pil.Image = mod_pil_img
        mod_pil.ImageDraw = mod_pil_draw

        mod_fa = types.ModuleType("fastapi")

        class _FakeFastAPI:
            def __init__(self, *a: Any, **kw: Any) -> None:
                pass

            def add_middleware(self, *a: Any, **kw: Any) -> None:
                pass

            def post(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

            def get(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

            def websocket(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

        mod_fa.FastAPI = _FakeFastAPI
        mod_fa.Request = object
        mod_fa.WebSocket = object
        mod_fa.WebSocketDisconnect = Exception
        mod_fa_mw = types.ModuleType("fastapi.middleware")
        mod_fa_mw.__path__ = []
        mod_fa_cors = types.ModuleType("fastapi.middleware.cors")
        mod_fa_cors.CORSMiddleware = object

        mod_pw = types.ModuleType("playwright")
        mod_pw.__path__ = []
        mod_pw_async = types.ModuleType("playwright.async_api")
        mod_pw_async.TimeoutError = TimeoutError
        mod_pw_async.async_playwright = lambda: None

        return {
            "pybase64": mod_b64,
            "orjson": mod_orjson,
            "html2text": mod_h2t,
            "PIL": mod_pil,
            "PIL.Image": mod_pil_img,
            "PIL.ImageDraw": mod_pil_draw,
            "fastapi": mod_fa,
            "fastapi.middleware": mod_fa_mw,
            "fastapi.middleware.cors": mod_fa_cors,
            "playwright": mod_pw,
            "playwright.async_api": mod_pw_async,
        }

    def test_stealth_context_args_and_init_script(self) -> None:
        stubs = self._build_browser_api_stubs()
        with mock.patch.dict(sys.modules, stubs):
            b_mod = _load_module(
                "echo_test_browser_api_lot1",
                BROWSER_DIR / "browser_api.py",
            )
        ctx = b_mod.build_stealth_context_args(
            "desktop", "132.0.0.0", locale="es-ES", timezone_id="Europe/Madrid"
        )
        self.assertEqual(ctx["locale"], "es-ES")
        self.assertEqual(ctx["timezone_id"], "Europe/Madrid")
        self.assertTrue(
            ctx["extra_http_headers"]["Accept-Language"].startswith(
                "es-ES,es;q=0.9"
            )
        )

        script = b_mod.build_stealth_init_script("desktop", locale="es-ES")
        lang_lines = [
            ln for ln in script.splitlines()
            if "Navigator.prototype, 'languages'" in ln
        ]
        self.assertEqual(len(lang_lines), 1)
        self.assertNotIn("b'", lang_lines[0])
        self.assertIn("['es-ES', 'es', 'en-US', 'en']", lang_lines[0])

    async def test_start_session_recreates_on_locale_or_tz_change(
        self,
    ) -> None:
        stubs = self._build_browser_api_stubs()
        with mock.patch.dict(sys.modules, stubs):
            b_mod = _load_module(
                "echo_test_browser_api_sess_lot1",
                BROWSER_DIR / "browser_api.py",
            )
        b_mod.SESSIONS.clear()
        b_mod.SESSIONS_LOCK = asyncio.Lock()

        closed_contexts: list[Any] = []

        class _FakeContext:
            def __init__(self, kwargs: dict[str, Any]) -> None:
                self.kwargs = kwargs
                self.init_scripts: list[str] = []

            async def add_init_script(self, script: str) -> None:
                self.init_scripts.append(script)

            def on(self, event: str, cb: Any) -> None:
                pass

            async def close(self) -> None:
                closed_contexts.append(self)

        class _FakeBrowser:
            version = "132.0.0.0"

            async def new_context(self, **kwargs: Any) -> _FakeContext:
                return _FakeContext(kwargs)

        b_mod.state.browser = _FakeBrowser()

        class _FakeReq:
            def __init__(self, payload: dict[str, Any]) -> None:
                self._payload = payload
                self.headers = {"X-OpenWebUI-User-Id": "u_br_1"}

            async def json(self) -> dict[str, Any]:
                return self._payload

        res1 = await b_mod.start_session(_FakeReq({
            "session_id": "sid_1", "mode": "desktop",
            "locale": "fr-FR", "timezone_id": "Europe/Paris",
        }))
        self.assertEqual(res1["status"], "success")
        sess1 = b_mod.SESSIONS["sid_1"]
        self.assertEqual(sess1.locale, "fr-FR")
        self.assertEqual(sess1.timezone_id, "Europe/Paris")

        res2 = await b_mod.start_session(_FakeReq({
            "session_id": "sid_1", "mode": "desktop",
            "locale": "de-DE", "timezone_id": "Europe/Paris",
        }))
        self.assertEqual(res2["status"], "success")
        sess2 = b_mod.SESSIONS["sid_1"]
        self.assertIsNot(sess2, sess1)
        self.assertEqual(len(closed_contexts), 1)
        self.assertEqual(sess2.locale, "de-DE")

        res3 = await b_mod.start_session(_FakeReq({
            "session_id": "sid_1", "mode": "desktop",
            "locale": "de-DE", "timezone_id": "Europe/Berlin",
        }))
        self.assertEqual(res3["status"], "success")
        sess3 = b_mod.SESSIONS["sid_1"]
        self.assertIsNot(sess3, sess2)
        self.assertEqual(len(closed_contexts), 2)
        self.assertEqual(sess3.timezone_id, "Europe/Berlin")
        b_mod.SESSIONS.clear()

    async def test_callers_inject_locale_and_timezone_id(self) -> None:
        import echo_browser_lib

        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            ow_stubs = _make_fake_open_webui()
            with (
                mock.patch.dict(sys.modules, ow_stubs),
                mock.patch.object(
                    echo_constants, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_paths, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_state_manager, "ECHO_USERS_ROOT", users_root
                ),
            ):
                mgr = echo_state_manager.EchoStateManager(
                    user_id="u_nav_1", chat_id=None
                )
                mgr.save_setting("user_locale", "es-ES")
                mgr.save_setting("user_timezone", "Europe/Madrid")

                sent_lib: list[tuple[str, dict[str, Any]]] = []

                async def _fake_req_lib(
                    timeout: int, ep: str, data: dict[str, Any], uid: str
                ) -> dict[str, Any]:
                    sent_lib.append((ep, data))
                    return {"status": "success"}

                with mock.patch.object(
                    echo_browser_lib, "req_to_browser",
                    side_effect=_fake_req_lib,
                ):
                    lib = echo_browser_lib.EchoBrowserLib(
                        10, "sid_lib", "u_nav_1"
                    )
                    await lib.start_session(900, "desktop")

                self.assertEqual(sent_lib[-1][0], "/start_session")
                self.assertEqual(sent_lib[-1][1]["locale"], "es-ES")
                self.assertEqual(
                    sent_lib[-1][1]["timezone_id"], "Europe/Madrid"
                )

                nav_mod = _load_module(
                    "echo_test_nav_tool_lot1",
                    TOOLS_DIR / "navigation_engine_tool.py",
                )
                sent_nav: list[tuple[str, dict[str, Any]]] = []

                async def _fake_req_nav(
                    timeout: int, ep: str, data: dict[str, Any], uid: str
                ) -> dict[str, Any]:
                    sent_nav.append((ep, data))
                    if ep == "/action":
                        return {"message": "RESTART_REQUIRED"}
                    return {"status": "success"}

                fake_events = mock.MagicMock()
                fake_events.running = mock.AsyncMock(return_value=None)
                with mock.patch.object(
                    nav_mod, "req_to_browser", side_effect=_fake_req_nav
                ):
                    ok = await nav_mod._verify_engine_status(
                        10, "sid_nav", "u_nav_1",
                        nav_mod.Tools.UserValves(), fake_events, "chat_1"
                    )
                self.assertTrue(ok)
                self.assertEqual(sent_nav[-1][0], "/start_session")
                self.assertEqual(sent_nav[-1][1]["locale"], "es-ES")
                self.assertEqual(
                    sent_nav[-1][1]["timezone_id"], "Europe/Madrid"
                )


class TestJobsMcpAndInfraStatic(unittest.TestCase):
    """Axe 7 : m2_jobs_omnisearch._get_headers et assertions statiques."""

    def test_m2_jobs_get_headers_user_locale(self) -> None:
        uid_var: contextvars.ContextVar[Any] = contextvars.ContextVar(
            "user_id", default=None
        )
        cred_var: contextvars.ContextVar[Any] = contextvars.ContextVar(
            "credentials", default={}
        )
        core_pkg = types.ModuleType("core")
        core_pkg.__path__ = []
        core_sec = types.ModuleType("core.security")
        core_sec.user_id_var = uid_var
        core_sec.credentials_var = cred_var

        mcp_pkg = types.ModuleType("mcp")
        mcp_pkg.__path__ = []
        mcp_srv = types.ModuleType("mcp.server")

        class _DummyMCP:
            def __init__(self, *a: Any, **kw: Any) -> None:
                pass

            def tool(self, *a: Any, **kw: Any) -> Any:
                return lambda fn: fn

        mcp_srv.MCPServer = _DummyMCP

        stubs = {
            "core": core_pkg,
            "core.security": core_sec,
            "mcp": mcp_pkg,
            "mcp.server": mcp_srv,
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            with (
                mock.patch.dict(sys.modules, stubs),
                mock.patch.object(
                    echo_constants, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_paths, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_state_manager, "ECHO_USERS_ROOT", users_root
                ),
            ):
                mgr = echo_state_manager.EchoStateManager(
                    user_id="u_jobs_it", chat_id=None
                )
                mgr.save_setting("user_locale", "it-IT")

                jobs_mod = _load_module(
                    "echo_test_m2_jobs_lot1",
                    MCP_MODULES_DIR / "m2_jobs_omnisearch.py",
                )
                token = uid_var.set("u_jobs_it")
                try:
                    hdrs = jobs_mod._get_headers()
                finally:
                    uid_var.reset(token)

                self.assertTrue(
                    hdrs["Accept-Language"].startswith("it-IT,it;q=0.9")
                )

    def test_no_tz_europe_paris_in_infra(self) -> None:
        targets = [
            REPO_ROOT / "01-config" / "stack-echo.yml",
            REPO_ROOT / "01-config" / "bunkerweb-stack.yml",
            REPO_ROOT / "00-echo-scripts" / "enable-bunkerweb.sh",
            REPO_ROOT / "20-docker-admin-manager" / "Dockerfile",
            REPO_ROOT / "21-docker-coding-worker" / "Dockerfile",
            REPO_ROOT / "24-docker-echo-auth-manager" / "Dockerfile",
            REPO_ROOT / "27-docker-user-manager" / "Dockerfile",
            REPO_ROOT / "28-docker-client" / "Dockerfile",
            REPO_ROOT / "30-docker-embedding-worker" / "Dockerfile",
        ]
        for path in targets:
            self.assertTrue(path.is_file(), f"Missing file: {path}")
            txt = path.read_text(encoding="utf-8")
            self.assertNotIn(
                "TZ=Europe/Paris",
                txt,
                f"Found TZ=Europe/Paris in {path}",
            )

    def test_xml_configs_and_searxng_locale(self) -> None:
        prompt_path = REPO_ROOT / "01-config" / "system-prompt.xml"
        cmd_path = REPO_ROOT / "01-config" / "system-commands.xml"
        ET.parse(str(prompt_path))
        cmd_tree = ET.parse(str(cmd_path))
        aliases_by_id = {
            el.attrib.get("id"): el.attrib.get("aliases", "")
            for el in cmd_tree.getroot().findall(".//command")
        }
        self.assertIn("summary", aliases_by_id.get("resume", "").split(","))
        self.assertIn("writer", aliases_by_id.get("redacteur", "").split(","))
        self.assertIn("teacher", aliases_by_id.get("prof", "").split(","))

        sx_path = REPO_ROOT / "01-config" / "searxng-settings.yml"
        sx_txt = sx_path.read_text(encoding="utf-8")
        self.assertIn('default_locale: ""', sx_txt)
        self.assertNotIn('default_locale: "auto"', sx_txt)
