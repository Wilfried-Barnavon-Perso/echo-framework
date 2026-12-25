# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
Tests unitaires ciblés pour la refonte des Méta-Artéfacts (3 registres,
sans distillation LLM lors de update_meta_artifact, ségrégation consolidation
et exemptions TTL) et intégrité XML / manuels tool_guides.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json as std_json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch


from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
OWUI_LIBS_DIR = str(REPO_ROOT / "14-owui-libs")
ADMIN_MANAGER_DIR = str(REPO_ROOT / "20-docker-admin-manager")
MEMORY_TOOL_PATH = REPO_ROOT / "12-owui-tools" / "memory_and_rag_tool.py"
SYSTEM_PROMPT_XML = REPO_ROOT / "01-config" / "system-prompt.xml"
SYSTEM_COMMANDS_XML = REPO_ROOT / "01-config" / "system-commands.xml"
MEMORY_GUIDE_MD = REPO_ROOT / "14-owui-libs" / "tool_guides" / "memory_and_rag.md"
ECHO_UI_GUIDE_MD = REPO_ROOT / "14-owui-libs" / "tool_guides" / "echo_ui_guide.md"

_ISOLATED_MEMORY_TOOL_MOD = "_isolated_memory_and_rag_tool"
_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _build_open_webui_stubs() -> dict:
    """Construit des stubs minimaux `open_webui.*` pour charger memory_and_rag_tool."""
    pkg_root = types.ModuleType("open_webui")
    pkg_models = types.ModuleType("open_webui.models")
    mod_chats = types.ModuleType("open_webui.models.chats")
    mod_chats.Chats = MagicMock(name="Chats")
    mod_chats.is_internal_chat = MagicMock(name="is_internal_chat", return_value=False)

    mod_users = types.ModuleType("open_webui.models.users")
    mod_users.Users = MagicMock(name="Users")

    mod_files = types.ModuleType("open_webui.models.files")
    mod_files.Files = MagicMock(name="Files")

    pkg_utils = types.ModuleType("open_webui.utils")
    mod_chat_id = types.ModuleType("open_webui.utils.chat_id")
    mod_chat_id.is_saved_chat_id = MagicMock(name="is_saved_chat_id", return_value=True)

    return {
        "open_webui": pkg_root,
        "open_webui.models": pkg_models,
        "open_webui.models.chats": mod_chats,
        "open_webui.models.users": mod_users,
        "open_webui.models.files": mod_files,
        "open_webui.utils": pkg_utils,
        "open_webui.utils.chat_id": mod_chat_id,
    }


def _build_admin_manager_stubs() -> dict:
    """Construit des stubs légers (flask, apscheduler) pour charger 20-docker-admin-manager."""
    flask_mod = types.ModuleType("flask")

    class _FakeFlask:
        def __init__(self, *args, **kwargs):
            self.config = {}
            self.secret_key = None

        def context_processor(self, fn):
            return fn

        def before_request(self, fn):
            return fn

        def route(self, *args, **kwargs):
            return lambda fn: fn

    flask_mod.Flask = _FakeFlask
    flask_mod.has_request_context = lambda: False
    flask_mod.request = MagicMock(name="request")
    flask_mod.session = {}
    flask_mod.flash = MagicMock(name="flash")
    flask_mod.redirect = MagicMock(name="redirect")
    flask_mod.url_for = MagicMock(name="url_for")
    flask_mod.jsonify = MagicMock(name="jsonify")
    flask_mod.render_template_string = MagicMock(name="render_template_string")

    apscheduler_mod = types.ModuleType("apscheduler")
    apscheduler_sched = types.ModuleType("apscheduler.schedulers")
    apscheduler_bg = types.ModuleType("apscheduler.schedulers.background")

    class _FakeScheduler:
        def start(self):
            pass

    apscheduler_bg.BackgroundScheduler = _FakeScheduler

    return {
        "flask": flask_mod,
        "apscheduler": apscheduler_mod,
        "apscheduler.schedulers": apscheduler_sched,
        "apscheduler.schedulers.background": apscheduler_bg,
    }


def _load_isolated_module(module_name: str, file_path: Path):
    """Charge un module Python depuis son chemin sous un nom privé isolé."""
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Impossible de charger le module isolé : {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class _FakeHttpResponse:
    def __init__(self, status_code: int = 200, json_data: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._json = json_data or {}
        self.text = text

    def json(self) -> dict:
        return self._json


class TestMetaArtifactsSSOTAndGeminiClient(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._added_libs_path = OWUI_LIBS_DIR not in sys.path
        if cls._added_libs_path:
            sys.path.insert(0, OWUI_LIBS_DIR)
        cls._modules_patcher = patch.dict(sys.modules, _build_open_webui_stubs())
        cls._modules_patcher.start()
        cls.echo_constants = importlib.import_module("echo_constants")
        cls.echo_gemini_client = importlib.import_module("echo_gemini_client")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._modules_patcher.stop()
        if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
            sys.path.remove(OWUI_LIBS_DIR)

    def test_ssot_three_registries_and_id_helpers(self) -> None:
        ec = self.echo_constants
        self.assertEqual(
            ec.META_ARTIFACT_NAMES,
            ("alignment_profile", "learning_hypotheses", "writing_styles"),
        )
        expected_uid = str(uuid.uuid5(uuid.NAMESPACE_DNS, "user-42_pref_tone"))
        self.assertEqual(ec.build_meta_artifact_point_id("user-42", "pref_tone"), expected_uid)
        self.assertNotEqual(
            ec.build_meta_artifact_point_id("user-42", "pref_tone"),
            ec.build_meta_artifact_point_id("user-99", "pref_tone"),
        )

        self.assertEqual(ec.normalize_meta_memory_id("pref_Concise-1"), "pref_Concise-1")
        self.assertEqual(ec.normalize_meta_memory_id("  Mon Style: Pro!  "), "Mon_Style_Pro")

        slug_pref = ec.normalize_meta_memory_id("", ec.META_ARTIFACT_ALIGNMENT_PROFILE, "Aime le style direct")
        self.assertTrue(slug_pref.startswith("pref_"))
        self.assertRegex(slug_pref, ec.META_MEMORY_ID_RE)

        slug_learn = ec.normalize_meta_memory_id(None, ec.META_ARTIFACT_LEARNING_HYPOTHESES, "Verifier les logs")
        self.assertTrue(slug_learn.startswith("learn_"))
        self.assertRegex(slug_learn, ec.META_MEMORY_ID_RE)

        slug_style = ec.normalize_meta_memory_id("!!!", ec.META_ARTIFACT_WRITING_STYLES, "Mail client formel")
        self.assertTrue(slug_style.startswith("style_"))
        self.assertRegex(slug_style, ec.META_MEMORY_ID_RE)

        slug_rand = ec.normalize_meta_memory_id("", ec.META_ARTIFACT_WRITING_STYLES, "")
        self.assertTrue(slug_rand.startswith("style_"))
        self.assertRegex(slug_rand, ec.META_MEMORY_ID_RE)

        slug_accent = ec.normalize_meta_memory_id(
            "",
            ec.META_ARTIFACT_ALIGNMENT_PROFILE,
            "Statut contractuel souhaité par Wilfried BARNAVON",
        )
        self.assertTrue(slug_accent.startswith("pref_"))
        self.assertIn("statut", slug_accent)
        self.assertFalse(slug_accent.endswith("_"))
        self.assertTrue(slug_accent.isascii())
        self.assertRegex(slug_accent, ec.META_MEMORY_ID_RE)

        for ok_id in ("pref_a", "learn_b", "style_c"):
            val, err = ec.validate_meta_memory_id_prefixed(ok_id)
            self.assertEqual(val, ok_id)
            self.assertIsNone(err)
        for bad_id in ("", "mem_redis", "pref_", "pref_a !"):
            val, err = ec.validate_meta_memory_id_prefixed(bad_id)
            self.assertIsNone(val)
            self.assertTrue(err)

        gen_none, err_none = ec.resolve_meta_memory_id(
            None, ec.META_ARTIFACT_ALIGNMENT_PROFILE, fallback_text="Préférence claire"
        )
        self.assertIsNone(err_none)
        self.assertTrue((gen_none or "").startswith("pref_"))
        gen_empty, err_empty = ec.resolve_meta_memory_id(
            "", ec.META_ARTIFACT_LEARNING_HYPOTHESES, fallback_text="Tactique outil"
        )
        self.assertIsNone(err_empty)
        self.assertTrue((gen_empty or "").startswith("learn_"))

        prefixed_val, prefixed_err = ec.resolve_meta_memory_id(
            "statut_cdi", ec.META_ARTIFACT_ALIGNMENT_PROFILE
        )
        self.assertEqual((prefixed_val, prefixed_err), ("pref_statut_cdi", None))

        bad_prefix_val, bad_prefix_err = ec.resolve_meta_memory_id(
            "learn_x", ec.META_ARTIFACT_ALIGNMENT_PROFILE
        )
        self.assertIsNone(bad_prefix_val)
        self.assertIn("learn_x", bad_prefix_err or "")

        too_long_val, too_long_err = ec.resolve_meta_memory_id(
            "pref_" + "x" * 80, ec.META_ARTIFACT_ALIGNMENT_PROFILE
        )
        self.assertIsNone(too_long_val)
        self.assertTrue(too_long_err)

    async def test_ensure_meta_artifacts_collection_creates_indexes_and_caches(self) -> None:
        egc = self.echo_gemini_client
        egc._META_ARTIFACTS_ENSURED_BASES.clear()

        put_calls: list[tuple[str, dict]] = []
        get_calls: list[str] = []

        async def _fake_get(url: str, **_kwargs):
            get_calls.append(url)
            return _FakeHttpResponse(status_code=404)

        async def _fake_put(url: str, json: dict | None = None, **_kwargs):
            put_calls.append((url, json or {}))
            if url.endswith(f"/collections/{self.echo_constants.COLLECTION_META_ARTIFACTS}"):
                return _FakeHttpResponse(status_code=201)
            return _FakeHttpResponse(status_code=200)

        fake_client = SimpleNamespace(get=AsyncMock(side_effect=_fake_get), put=AsyncMock(side_effect=_fake_put))
        base = "http://mock-qdrant:6333"

        ok, err = await egc.EchoGeminiClient.ensure_meta_artifacts_collection(fake_client, qdrant_base=base)
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertIn(base, egc._META_ARTIFACTS_ENSURED_BASES)
        self.assertEqual(len(get_calls), 1)
        self.assertEqual(len(put_calls), 5)  # 1 collection + 4 index payload

        coll_url, coll_body = put_calls[0]
        self.assertEqual(coll_url, f"{base}/collections/{self.echo_constants.COLLECTION_META_ARTIFACTS}")
        self.assertEqual(
            coll_body,
            {"vectors": {"size": self.echo_constants.EMBEDDING_DIM, "distance": "Cosine"}},
        )

        indexed_fields = [(body["field_name"], body["field_schema"]) for _, body in put_calls[1:]]
        self.assertEqual(
            indexed_fields,
            [
                ("user_id", "keyword"),
                ("artifact_name", "keyword"),
                ("memory_importance", "integer"),
                ("timestamp", "integer"),
            ],
        )

        # Deuxième appel : cache chaud, zéro appel HTTP
        ok2, err2 = await egc.EchoGeminiClient.ensure_meta_artifacts_collection(fake_client, qdrant_base=base)
        self.assertTrue(ok2)
        self.assertEqual(err2, "")
        self.assertEqual(len(get_calls), 1)
        self.assertEqual(len(put_calls), 5)

    async def test_ensure_meta_artifacts_collection_concurrent_cold_start(self) -> None:
        egc = self.echo_gemini_client
        egc._META_ARTIFACTS_ENSURED_BASES.clear()

        get_calls: list[str] = []
        put_calls: list[tuple[str, dict]] = []

        async def _fake_get(url: str, **_kwargs):
            get_calls.append(url)
            await asyncio.sleep(0.01)
            return _FakeHttpResponse(status_code=404)

        async def _fake_put(url: str, json: dict | None = None, **_kwargs):
            put_calls.append((url, json or {}))
            await asyncio.sleep(0.01)
            if url.endswith(f"/collections/{self.echo_constants.COLLECTION_META_ARTIFACTS}"):
                return _FakeHttpResponse(status_code=201)
            return _FakeHttpResponse(status_code=200)

        fake_client = SimpleNamespace(get=AsyncMock(side_effect=_fake_get), put=AsyncMock(side_effect=_fake_put))
        base = "http://mock-qdrant-concurrent:6333"

        results = await asyncio.gather(
            *(egc.EchoGeminiClient.ensure_meta_artifacts_collection(fake_client, base) for _ in range(3))
        )

        self.assertEqual(results, [(True, ""), (True, ""), (True, "")])
        self.assertEqual(len(get_calls), 1)
        coll_puts = [
            url for url, _ in put_calls
            if url == f"{base}/collections/{self.echo_constants.COLLECTION_META_ARTIFACTS}"
        ]
        self.assertEqual(len(coll_puts), 1)


class TestMemoryAndRagToolMetaArtifacts(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._added_libs_path = OWUI_LIBS_DIR not in sys.path
        if cls._added_libs_path:
            sys.path.insert(0, OWUI_LIBS_DIR)
        cls._modules_patcher = patch.dict(sys.modules, _build_open_webui_stubs())
        cls._modules_patcher.start()
        cls.echo_constants = importlib.import_module("echo_constants")
        cls.memory_tool_mod = _load_isolated_module(_ISOLATED_MEMORY_TOOL_MOD, MEMORY_TOOL_PATH)

    @classmethod
    def tearDownClass(cls) -> None:
        sys.modules.pop(_ISOLATED_MEMORY_TOOL_MOD, None)
        cls._modules_patcher.stop()
        if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
            sys.path.remove(OWUI_LIBS_DIR)

    async def test_update_meta_artifact_no_distillation_preserves_max_imp_and_tags(self) -> None:
        tools = self.memory_tool_mod.Tools()
        upserts: list[dict] = []

        async def _fake_get(url: str, **_kwargs):
            return _FakeHttpResponse(
                status_code=200,
                json_data={
                    "result": {
                        "payload": {
                            "memory_importance": 4,
                            "tags": ["existing_tag", "style_core"],
                        }
                    }
                },
            )

        async def _fake_put(url: str, json: dict | None = None, **_kwargs):
            std_json.dumps(json or {})
            upserts.append(json or {})
            return _FakeHttpResponse(status_code=200)

        fake_client = SimpleNamespace(
            get=AsyncMock(side_effect=_fake_get),
            put=AsyncMock(side_effect=_fake_put),
        )
        emitter = AsyncMock()

        with patch.object(
            self.memory_tool_mod.echo_rag,
            "call_distillation",
            new=AsyncMock(),
            create=True,
        ) as mock_distill, patch.object(
            self.memory_tool_mod.echo_rag,
            "generate_embedding",
            new=AsyncMock(return_value=[0.25] * 1024),
        ), patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client,
        ):
            res = await tools.update_meta_artifact(
                artifact_name="alignment_profile",
                memory_id="pref_tone",
                fact="Préfère les réponses directes et structurées.",
                importance="2",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
                __event_emitter__=emitter,
            )

            mock_distill.assert_not_awaited()
            self.assertEqual(res["status"]["status"], "success")
            self.assertEqual(res["status"]["memory_id"], "pref_tone")
            self.assertEqual(res["status"]["importance"], 4)

            status_events = [
                call.args[0] for call in emitter.await_args_list
                if call.args and isinstance(call.args[0], dict) and call.args[0].get("type") == "status"
            ]
            self.assertTrue(status_events)
            self.assertIs(status_events[-1]["data"]["done"], True)

            self.assertEqual(len(upserts), 1)
            pt = upserts[0]["points"][0]
            self.assertEqual(
                pt["id"],
                self.echo_constants.build_meta_artifact_point_id("user-1", "pref_tone"),
            )
            self.assertEqual(pt["payload"]["memory_importance"], 4)
            self.assertEqual(pt["payload"]["tags"], ["existing_tag", "style_core"])

            # Écriture dans writing_styles avec tags explicites
            res_ws = await tools.update_meta_artifact(
                artifact_name="writing_styles",
                memory_id="style_dg",
                fact="Cible DG : phrases courtes, ton factuel.",
                importance="5",
                tags=["formel", "email"],
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
            )
            self.assertEqual(res_ws["status"]["status"], "success")
            pt_ws = upserts[1]["points"][0]
            self.assertEqual(pt_ws["payload"]["artifact_name"], "writing_styles")
            self.assertEqual(pt_ws["payload"]["memory_id"], "style_dg")
            self.assertEqual(pt_ws["payload"]["tags"], ["formel", "email"])

    async def test_update_meta_artifact_optional_id_schema_and_auto_prefix(self) -> None:
        import inspect
        from typing import Any
        from pydantic import create_model

        tools = self.memory_tool_mod.Tools()
        sig = inspect.signature(tools.update_meta_artifact)
        model_fields: dict[str, Any] = {}
        for pname, p in sig.parameters.items():
            if pname.startswith("__"):
                continue
            model_fields[pname] = (
                p.annotation if p.annotation is not inspect.Parameter.empty else Any,
                p.default if p.default is not inspect.Parameter.empty else ...,
            )
        schema = create_model("UpdateMetaArgs", **model_fields).model_json_schema()
        self.assertNotIn("memory_id", schema.get("required", []))

        get_urls: list[str] = []
        upserts: list[dict] = []

        async def _fake_get_404(url: str, **_kwargs):
            get_urls.append(url)
            return _FakeHttpResponse(status_code=404)

        async def _fake_put(url: str, json: dict | None = None, **_kwargs):
            upserts.append(json or {})
            return _FakeHttpResponse(status_code=200)

        fake_client_404 = SimpleNamespace(
            get=AsyncMock(side_effect=_fake_get_404),
            put=AsyncMock(side_effect=_fake_put),
        )
        with patch.object(
            self.memory_tool_mod.echo_rag,
            "generate_embedding",
            new=AsyncMock(return_value=[0.1] * 1024),
        ), patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client_404,
        ):
            res_auto = await tools.update_meta_artifact(
                artifact_name="alignment_profile",
                fact="Souhaite des réponses synthétiques en français.",
                importance="3",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
            )
            self.assertEqual(res_auto["status"]["status"], "success")
            self.assertTrue(res_auto["status"]["memory_id"].startswith("pref_"))
            self.assertEqual(res_auto["status"]["artifact_name"], "alignment_profile")
            self.assertIs(res_auto["status"]["created"], True)

        # Slug nu préfixé automatiquement + conservation max(imp)/tags si déjà présent
        get_urls.clear()
        upserts.clear()
        expected_pid = self.echo_constants.build_meta_artifact_point_id("user-1", "pref_statut_cdi")

        async def _fake_get_200(url: str, **_kwargs):
            get_urls.append(url)
            return _FakeHttpResponse(
                status_code=200,
                json_data={"result": {"payload": {"memory_importance": 4, "tags": ["rh"]}}},
            )

        fake_client_200 = SimpleNamespace(
            get=AsyncMock(side_effect=_fake_get_200),
            put=AsyncMock(side_effect=_fake_put),
        )
        with patch.object(
            self.memory_tool_mod.echo_rag,
            "generate_embedding",
            new=AsyncMock(return_value=[0.2] * 1024),
        ), patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client_200,
        ):
            res_bare = await tools.update_meta_artifact(
                artifact_name="alignment_profile",
                memory_id="statut_cdi",
                fact="En CDI depuis 2024.",
                importance="2",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
            )

        self.assertEqual(res_bare["status"]["status"], "success")
        self.assertEqual(res_bare["status"]["memory_id"], "pref_statut_cdi")
        self.assertEqual(res_bare["status"]["importance"], 4)
        self.assertIs(res_bare["status"]["created"], False)
        self.assertTrue(any(u.endswith(f"/points/{expected_pid}") for u in get_urls))
        self.assertEqual(upserts[0]["points"][0]["payload"]["tags"], ["rh"])

    async def test_update_meta_artifact_rejects_invalid_memory_id_before_embedding(self) -> None:
        tools = self.memory_tool_mod.Tools()
        embed_mock = AsyncMock(return_value=[0.1] * 1024)
        with patch.object(
            self.memory_tool_mod.echo_rag,
            "generate_embedding",
            new=embed_mock,
        ):
            res_foreign = await tools.update_meta_artifact(
                artifact_name="alignment_profile",
                memory_id="learn_foo",
                fact="Fait quelconque.",
                importance="3",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
            )
            res_bad_chars = await tools.update_meta_artifact(
                artifact_name="alignment_profile",
                memory_id="mon id !",
                fact="Fait quelconque.",
                importance="3",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
            )

        self.assertEqual(res_foreign["status"]["error_code"], "invalid_memory_id")
        self.assertEqual(res_bad_chars["status"]["error_code"], "invalid_memory_id")
        embed_mock.assert_not_awaited()

    async def test_delete_meta_artifact_item_requires_prefixed_id_and_required_hint(self) -> None:
        tools = self.memory_tool_mod.Tools()
        post_calls: list[tuple[str, dict]] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            post_calls.append((url, json or {}))
            return _FakeHttpResponse(status_code=200)

        fake_client = SimpleNamespace(post=AsyncMock(side_effect=_fake_post))
        ensure_mock = AsyncMock(return_value=(True, ""))

        with patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=ensure_mock,
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client,
        ):
            res_unprefixed = await tools.delete_meta_artifact_item(
                memory_id="mem_redis",
                __user__={"id": "user-1"},
            )
            res_empty = await tools.delete_meta_artifact_item(
                memory_id="",
                __user__={"id": "user-1"},
            )
            self.assertEqual(res_unprefixed["status"]["error_code"], "invalid_memory_id")
            self.assertEqual(res_empty["status"]["error_code"], "invalid_memory_id")
            ensure_mock.assert_not_awaited()
            self.assertEqual(post_calls, [])

            res_ok = await tools.delete_meta_artifact_item(
                memory_id="pref_tone",
                __user__={"id": "user-1"},
            )
            self.assertEqual(res_ok["status"]["status"], "success")
            self.assertEqual(res_ok["status"]["memory_id"], "pref_tone")
            self.assertEqual(len(post_calls), 1)
            self.assertEqual(
                post_calls[0][1]["points"],
                [self.echo_constants.build_meta_artifact_point_id("user-1", "pref_tone")],
            )

        with self.assertRaises(TypeError) as ctx:
            await tools.delete_meta_artifact_item(__user__={"id": "user-1"})
        self.assertIn("OBLIGATOIRE", str(ctx.exception))
        self.assertIn("pref_*", str(ctx.exception))

    async def test_search_meta_artifacts_global_sorts_by_importance_and_timestamp(self) -> None:
        tools = self.memory_tool_mod.Tools()
        scroll_requests: list[dict] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            std_json.dumps(json or {})
            scroll_requests.append(json or {})
            return _FakeHttpResponse(
                status_code=200,
                json_data={
                    "result": {
                        "points": [
                            {
                                "id": "p1",
                                "payload": {
                                    "memory_id": "pref_low_recent",
                                    "artifact_name": "alignment_profile",
                                    "memory_importance": 1,
                                    "timestamp": 300,
                                    "summary": "Faible importance récente",
                                },
                            },
                            {
                                "id": "p2",
                                "payload": {
                                    "memory_id": "pref_high_older",
                                    "artifact_name": "alignment_profile",
                                    "memory_importance": 5,
                                    "timestamp": 100,
                                    "summary": "Axiome ancien",
                                },
                            },
                            {
                                "id": "p3",
                                "payload": {
                                    "memory_id": "style_high_newer",
                                    "artifact_name": "writing_styles",
                                    "memory_importance": 5,
                                    "timestamp": 250,
                                    "summary": "Axiome récent",
                                },
                            },
                        ]
                    }
                },
            )

        fake_client = SimpleNamespace(post=AsyncMock(side_effect=_fake_post))
        emitter = AsyncMock()

        with patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client,
        ):
            res = await tools.search_meta_artifacts(
                limit=2,
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
                __event_emitter__=emitter,
            )

        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(res["status"]["count"], 2)
        results = res["status"]["results"]
        self.assertEqual(len(results), 2)
        for item in results:
            self.assertEqual(set(item), {"memory_id", "artifact_name", "importance"})
            self.assertTrue(item["memory_id"])
        self.assertEqual(scroll_requests[0]["filter"], {"must": [{"key": "user_id", "match": {"value": "user-1"}}]})
        self.assertGreaterEqual(scroll_requests[0]["limit"], 200)
        self.assertFalse(scroll_requests[0]["with_vector"])
        status_events = [
            call.args[0] for call in emitter.await_args_list
            if call.args and isinstance(call.args[0], dict) and call.args[0].get("type") == "status"
        ]
        self.assertTrue(status_events)
        self.assertIs(status_events[-1]["data"]["done"], True)

        text = res["text"]
        pos_newer = text.find("style_high_newer")
        pos_older = text.find("pref_high_older")
        self.assertNotEqual(pos_newer, -1)
        self.assertNotEqual(pos_older, -1)
        self.assertLess(pos_newer, pos_older)
        self.assertNotIn("pref_low_recent", text)

    async def test_search_meta_artifacts_closes_status_on_empty_and_embedding_failed(self) -> None:
        tools = self.memory_tool_mod.Tools()
        fake_client = SimpleNamespace(
            post=AsyncMock(return_value=_FakeHttpResponse(status_code=200, json_data={"result": {"points": []}}))
        )

        emitter_empty = AsyncMock()
        with patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client,
        ):
            res_empty = await tools.search_meta_artifacts(
                query="   ",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
                __event_emitter__=emitter_empty,
            )

        self.assertEqual(res_empty["status"]["status"], "success")
        self.assertEqual(res_empty["status"]["results"], [])
        empty_statuses = [
            call.args[0] for call in emitter_empty.await_args_list
            if call.args and isinstance(call.args[0], dict) and call.args[0].get("type") == "status"
        ]
        self.assertTrue(empty_statuses)
        self.assertIs(empty_statuses[-1]["data"]["done"], True)

        emitter_embed = AsyncMock()
        with patch.object(
            self.memory_tool_mod.echo_rag,
            "ensure_meta_artifacts_collection",
            new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            self.memory_tool_mod.echo_rag,
            "generate_embedding",
            new=AsyncMock(return_value=[]),
        ), patch.object(
            self.memory_tool_mod,
            "get_internal_http_client",
            return_value=fake_client,
        ):
            res_embed = await tools.search_meta_artifacts(
                query="préférences utilisateur",
                __user__={"id": "user-1"},
                __metadata__={"chat_id": "chat-1"},
                __event_emitter__=emitter_embed,
            )

        self.assertEqual(res_embed["status"]["error_code"], "embedding_failed")
        embed_statuses = [
            call.args[0] for call in emitter_embed.await_args_list
            if call.args and isinstance(call.args[0], dict) and call.args[0].get("type") == "status"
        ]
        self.assertTrue(embed_statuses)
        self.assertIs(embed_statuses[-1]["data"]["done"], True)

    async def test_echo_tool_unwraps_field_info_defaults_and_checks_required(self) -> None:
        from pydantic import Field
        from echo_core import echo_tool

        async_calls: list[tuple[str, Optional[str], list]] = []
        sync_calls: list[tuple[str, Optional[str], list]] = []

        class _DummyTools:
            @echo_tool
            async def async_fn(
                self,
                req: str = Field(..., description="Desc requise"),
                opt: Optional[str] = Field(default=None),
                items: list = Field(default_factory=list),
            ) -> dict:
                async_calls.append((req, opt, items))
                return {"status": {"status": "success"}}

            @echo_tool
            def sync_fn(
                self,
                req: str = Field(..., description="Desc requise"),
                opt: Optional[str] = Field(default=None),
                items: list = Field(default_factory=list),
            ) -> dict:
                sync_calls.append((req, opt, items))
                return {"status": {"status": "success"}}

        dummy = _DummyTools()

        await dummy.async_fn(req="alpha")
        await dummy.async_fn(req="beta")
        await dummy.async_fn("gamma", "custom", [1])
        self.assertEqual(async_calls[0], ("alpha", None, []))
        self.assertEqual(async_calls[1], ("beta", None, []))
        self.assertIsNot(async_calls[0][2], async_calls[1][2])
        self.assertEqual(async_calls[2], ("gamma", "custom", [1]))
        with self.assertRaises(TypeError) as async_exc:
            await dummy.async_fn()
        self.assertIn("Desc requise", str(async_exc.exception))

        dummy.sync_fn(req="alpha")
        dummy.sync_fn(req="beta")
        dummy.sync_fn("gamma", "custom", [2])
        self.assertEqual(sync_calls[0], ("alpha", None, []))
        self.assertEqual(sync_calls[1], ("beta", None, []))
        self.assertIsNot(sync_calls[0][2], sync_calls[1][2])
        self.assertEqual(sync_calls[2], ("gamma", "custom", [2]))
        with self.assertRaises(TypeError) as sync_exc:
            dummy.sync_fn()
        self.assertIn("Desc requise", str(sync_exc.exception))


class TestAdminManagerConsolidationAndPruning(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._added_libs_path = OWUI_LIBS_DIR not in sys.path
        if cls._added_libs_path:
            sys.path.insert(0, OWUI_LIBS_DIR)
        cls._added_admin_path = ADMIN_MANAGER_DIR not in sys.path
        if cls._added_admin_path:
            sys.path.insert(0, ADMIN_MANAGER_DIR)

        cls._saved_core_mods = {
            k: sys.modules[k]
            for k in list(sys.modules)
            if k == "core" or k.startswith("core.") or k == "services" or k.startswith("services.")
        }
        for k in cls._saved_core_mods:
            sys.modules.pop(k, None)

        import pydantic.fields  # noqa: F401
        cls._modules_patcher = patch.dict(sys.modules, _build_admin_manager_stubs())
        cls._modules_patcher.start()

        cls.echo_constants = importlib.import_module("echo_constants")
        cls.core_config = importlib.import_module("core.config")
        cls.consolidation_mod = importlib.import_module("services.memory_consolidation")
        cls.pruning_mod = importlib.import_module("services.semantic_pruning")

    @classmethod
    def tearDownClass(cls) -> None:
        for k in list(sys.modules):
            if k == "core" or k.startswith("core.") or k == "services" or k.startswith("services."):
                sys.modules.pop(k, None)
        sys.modules.update(cls._saved_core_mods)
        cls._modules_patcher.stop()
        if cls._added_admin_path and ADMIN_MANAGER_DIR in sys.path:
            sys.path.remove(ADMIN_MANAGER_DIR)
        if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
            sys.path.remove(OWUI_LIBS_DIR)

    def test_consolidation_segregates_registries_and_excludes_writing_styles(self) -> None:
        captured_posts: list[tuple[str, dict]] = []
        scroll_points = [
            {"id": "a1", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "alignment_profile", "summary": "a1", "tags": []}},
            {"id": "a2", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "alignment_profile", "summary": "a2", "tags": []}},
            {"id": "l1", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "learning_hypotheses", "summary": "l1", "tags": []}},
            {"id": "l2", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "learning_hypotheses", "summary": "l2", "tags": []}},
            {"id": "w1", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "writing_styles", "summary": "w1", "tags": []}},
            {"id": "w2", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "writing_styles", "summary": "w2", "tags": []}},
            {"id": "w3", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "writing_styles", "summary": "w3", "tags": []}},
        ]

        def _fake_post(url: str, json: dict | None = None, **_kwargs):
            captured_posts.append((url, json or {}))
            if url.endswith("/points/count"):
                return _FakeHttpResponse(200, {"result": {"count": 10}})
            if url.endswith("/points/scroll"):
                return _FakeHttpResponse(200, {"result": {"points": scroll_points}})
            return _FakeHttpResponse(200, {})

        fake_httpx = SimpleNamespace(post=MagicMock(side_effect=_fake_post), put=MagicMock())
        cfg = {
            "consolidation": {
                "enabled": True,
                "trigger_threshold": 1,
                "min_cluster_size": 3,
                "similarity_threshold": 0.75,
            }
        }
        with patch.object(self.consolidation_mod, "httpx", fake_httpx), patch.object(
            self.consolidation_mod, "HAS_HTTPX", True
        ):
            report = self.consolidation_mod.consolidate_memories_for_user("user-1", cfg)

        self.assertEqual(report["clusters_found"], 0)
        self.assertEqual(report["points_promoted"], 0)
        fake_httpx.put.assert_not_called()

        expected_must_not = [{"key": "artifact_name", "match": {"value": "writing_styles"}}]
        self.assertEqual(captured_posts[0][1]["filter"]["must_not"], expected_must_not)
        self.assertEqual(captured_posts[1][1]["filter"]["must_not"], expected_must_not)

    def test_consolidation_prefixes_and_point_id(self) -> None:
        upserts: list[dict] = []
        scroll_points = [
            {"id": "a1", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "alignment_profile", "summary": "a1", "tags": ["t1"]}},
            {"id": "a2", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "alignment_profile", "summary": "a2", "tags": ["t2"]}},
            {"id": "a3", "vector": [1.0, 0.0, 0.0], "payload": {"artifact_name": "alignment_profile", "summary": "a3", "tags": []}},
            {"id": "l1", "vector": [0.0, 1.0, 0.0], "payload": {"artifact_name": "learning_hypotheses", "summary": "l1", "tags": []}},
            {"id": "l2", "vector": [0.0, 1.0, 0.0], "payload": {"artifact_name": "learning_hypotheses", "summary": "l2", "tags": []}},
            {"id": "l3", "vector": [0.0, 1.0, 0.0], "payload": {"artifact_name": "learning_hypotheses", "summary": "l3", "tags": []}},
        ]

        def _fake_post(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/points/count"):
                return _FakeHttpResponse(200, {"result": {"count": 6}})
            if url.endswith("/points/scroll"):
                return _FakeHttpResponse(200, {"result": {"points": scroll_points}})
            return _FakeHttpResponse(200, {})

        def _fake_put(url: str, json: dict | None = None, **_kwargs):
            upserts.append(json or {})
            return _FakeHttpResponse(200, {})

        fake_httpx = SimpleNamespace(
            post=MagicMock(side_effect=_fake_post),
            put=MagicMock(side_effect=_fake_put),
        )
        cfg = {
            "consolidation": {
                "enabled": True,
                "trigger_threshold": 1,
                "min_cluster_size": 3,
                "similarity_threshold": 0.75,
            }
        }
        with patch.object(self.consolidation_mod, "httpx", fake_httpx), patch.object(
            self.consolidation_mod, "HAS_HTTPX", True
        ):
            report = self.consolidation_mod.consolidate_memories_for_user("user-1", cfg)

        self.assertEqual(report["clusters_found"], 2)
        self.assertEqual(report["points_promoted"], 2)
        self.assertEqual(len(upserts), 2)

        by_artifact = {u["points"][0]["payload"]["artifact_name"]: u["points"][0] for u in upserts}
        pref_pt = by_artifact["alignment_profile"]
        learn_pt = by_artifact["learning_hypotheses"]

        self.assertTrue(pref_pt["payload"]["memory_id"].startswith("pref_consolidated_"))
        self.assertEqual(
            pref_pt["id"],
            self.echo_constants.build_meta_artifact_point_id("user-1", pref_pt["payload"]["memory_id"]),
        )
        self.assertTrue(learn_pt["payload"]["memory_id"].startswith("learn_consolidated_"))
        self.assertEqual(
            learn_pt["id"],
            self.echo_constants.build_meta_artifact_point_id("user-1", learn_pt["payload"]["memory_id"]),
        )

    def test_semantic_pruning_protects_meta_artifacts_and_styles(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "webui.db")
            users_root = os.path.join(tmpdir, "users")
            os.makedirs(users_root, exist_ok=True)
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE user (id TEXT PRIMARY KEY, email TEXT)")
            conn.execute("CREATE TABLE chat (id TEXT PRIMARY KEY, user_id TEXT)")
            conn.execute("CREATE TABLE file (id TEXT PRIMARY KEY, user_id TEXT)")
            conn.execute(
                "INSERT INTO user (id, email) VALUES (?, ?)",
                ("u1", self.core_config.SYSTEM_ADMIN_EMAIL),
            )
            conn.execute("INSERT INTO chat (id, user_id) VALUES (?, ?)", ("c1", "u1"))
            conn.commit()
            conn.close()

            post_calls: list[tuple[str, dict]] = []

            def _fake_get(url: str, **_kwargs):
                return _FakeHttpResponse(200, {})

            def _fake_post(url: str, json: dict | None = None, **_kwargs):
                post_calls.append((url, json or {}))
                if url.endswith("/api/v1/auths/signin"):
                    return _FakeHttpResponse(200, {"token": "jwt-test"})
                return _FakeHttpResponse(200, {})

            fake_httpx = SimpleNamespace(
                get=MagicMock(side_effect=_fake_get),
                post=MagicMock(side_effect=_fake_post),
            )
            maint_cfg = {
                "purge_orphaned_chats": True,
                "purge_dead_branches": False,
                "purge_orphaned_users": False,
                "exempt_styles_ttl": True,
                "memory_ttl": {"lvl1": 30, "lvl2": 0, "lvl3": 0, "lvl4": 0, "lvl5": 0},
                "consolidation": {
                    "enabled": False,
                    "trigger_threshold": 999,
                    "min_cluster_size": 3,
                    "similarity_threshold": 0.75,
                },
            }

            with patch.object(self.pruning_mod, "WEBUI_DB_PATH", db_path), patch.object(
                self.pruning_mod, "OWUI_DB_PATH", db_path
            ), patch.object(
                self.pruning_mod, "ECHO_USERS_ROOT", users_root
            ), patch.object(
                self.pruning_mod, "MCP_CACHE_DIR", os.path.join(tmpdir, "mcp_cache")
            ), patch.object(
                self.pruning_mod, "httpx", fake_httpx
            ), patch.object(
                self.pruning_mod, "HAS_HTTPX", True
            ), patch.object(
                self.pruning_mod, "load_maint_config", return_value=maint_cfg
            ), patch.object(
                self.pruning_mod, "get_instance_secret", side_effect=lambda k: "pwd" if k == "ECHO_ADMIN_PASSWORD" else ""
            ), patch.object(
                self.pruning_mod, "consolidate_memories_for_user", return_value={"points_promoted": 0}
            ), patch.object(
                self.pruning_mod, "save_maint_report"
            ):
                self.pruning_mod.run_semantic_pruning(silent=True)

            meta_deletes = [
                body for url, body in post_calls
                if url.endswith("/collections/echo_meta_artifacts/points/delete")
            ]
            session_deletes = [
                body for url, body in post_calls
                if url.endswith("/collections/echo_session_rag/points/delete")
            ]

            # 1. purge_orphaned_chats touche uniquement echo_session_rag
            self.assertEqual(len(session_deletes), 1)
            self.assertIn("chat_id", str(session_deletes[0]))

            # 2. ttl_lvl2..5 == 0 ignorés : un seul decay TTL sur echo_meta_artifacts (lvl1)
            self.assertEqual(len(meta_deletes), 1)
            flt = meta_deletes[0]["filter"]
            must_items = flt["must"]
            self.assertIn({"key": "memory_importance", "match": {"value": 1}}, must_items)
            self.assertEqual(
                flt.get("must_not"),
                [{"key": "artifact_name", "match": {"value": "writing_styles"}}],
            )


class TestKernelXmlAndToolGuides(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._added_libs_path = OWUI_LIBS_DIR not in sys.path
        if cls._added_libs_path:
            sys.path.insert(0, OWUI_LIBS_DIR)
        cls.EchoToolGuidesManager = importlib.import_module("echo_tool_guides").EchoToolGuidesManager

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
            sys.path.remove(OWUI_LIBS_DIR)

    def test_kernel_xml_integrity_and_writing_styles_presence(self) -> None:
        prompt_root = ET.parse(str(SYSTEM_PROMPT_XML)).getroot()
        principles = prompt_root.findall(".//principles/principle")
        principle_ids = [p.attrib.get("id") for p in principles]
        self.assertEqual(principle_ids, ["PGCU", "PARE", "PRAF", "PACP", "PRAC"])
        self.assertNotIn("PRSE", principle_ids)

        by_id = {p.attrib.get("id"): "".join(p.itertext()) for p in principles}
        self.assertIn("writing_styles", by_id["PGCU"])
        self.assertIn("writing_styles", by_id["PACP"])

        efficiency = prompt_root.find(".//principle[@id='PARE']/efficiency")
        self.assertIsNotNone(efficiency)
        self.assertIn("writing_styles", "".join(efficiency.itertext()))

        redacteur = prompt_root.find(".//specialized_modes/mode[@id='Rédacteur']")
        self.assertIsNotNone(redacteur)
        self.assertIn("writing_styles", "".join(redacteur.itertext()))

        cmd_root = ET.parse(str(SYSTEM_COMMANDS_XML)).getroot()
        status_cmd = cmd_root.find(".//command[@id='status']")
        self.assertIsNotNone(status_cmd)
        self.assertIn("Styles d'écriture", "".join(status_cmd.itertext()))

    def test_tool_guides_matching_and_no_plumbing_terms(self) -> None:
        self.EchoToolGuidesManager._GUIDES_CACHE = None
        self.EchoToolGuidesManager._TOOL_TO_DOMAIN = None
        self.EchoToolGuidesManager._GUIDES_MTIME_SIG = None

        res_mem = self.EchoToolGuidesManager.resolve_guides(
            objective="Enregistrer dans writing_styles et style_ecriture"
        )
        self.assertIn('<operational_manual domain_id="memory_and_rag"', res_mem)

        res_ui = self.EchoToolGuidesManager.resolve_guides(
            objective="Où gérer mes styles et style_ecriture dans l'interface"
        )
        self.assertIn('<operational_manual domain_id="echo_ui_guide"', res_ui)

        forbidden = ("qdrant", "uuidv5", "scroll", "harrier")
        for guide_path in (MEMORY_GUIDE_MD, ECHO_UI_GUIDE_MD):
            content_low = guide_path.read_text(encoding="utf-8").lower()
            for word in forbidden:
                self.assertNotIn(word, content_low, f"Terme interne interdit '{word}' dans {guide_path.name}")


_META_ROUTER_PATH = REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "meta_artifacts.py"
_ISOLATED_META_ROUTER_MOD = "_isolated_meta_artifacts_router"


class TestMetaArtifactsRouter(unittest.IsolatedAsyncioTestCase):
    """Tests unitaires du routeur REST /echo/v1/meta-artifacts (Lot 2)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._added_libs_path = OWUI_LIBS_DIR not in sys.path
        if cls._added_libs_path:
            sys.path.insert(0, OWUI_LIBS_DIR)

        fastapi_mod = types.ModuleType("fastapi")

        class _FakeRouter:
            def _dec(self, *args, **kwargs):
                return lambda fn: fn

            get = post = patch = delete = _dec

        class _FakeHTTPException(Exception):
            def __init__(self, status_code: int, detail=None):
                self.status_code = status_code
                self.detail = detail
                super().__init__(detail)

        fastapi_mod.APIRouter = _FakeRouter
        fastapi_mod.Depends = lambda dep=None: dep
        fastapi_mod.HTTPException = _FakeHTTPException
        fastapi_mod.Query = lambda default=None, **kwargs: default
        fastapi_mod.Request = object

        owui_pkg = types.ModuleType("open_webui")
        owui_echo = types.ModuleType("open_webui.echo")
        owui_runtime = types.ModuleType("open_webui.echo.runtime")
        owui_runtime.ensure_echo_sys_path = lambda: None
        owui_http_utils = types.ModuleType("open_webui.echo.http_utils")
        owui_http_utils.resolve_api_lang = lambda request=None, user=None: "fr"
        owui_utils = types.ModuleType("open_webui.utils")
        owui_auth = types.ModuleType("open_webui.utils.auth")
        owui_auth.get_verified_user = lambda: None

        echo_http_mod = types.ModuleType("echo_http")
        echo_http_mod._get_global_client = AsyncMock()

        echo_rag_mod = types.ModuleType("echo_rag")
        echo_rag_mod.ensure_meta_artifacts_collection = AsyncMock(return_value=(True, None))
        echo_rag_mod.generate_embedding = AsyncMock(return_value=[0.1, 0.2, 0.3])

        stubs = {
            "fastapi": fastapi_mod,
            "open_webui": owui_pkg,
            "open_webui.echo": owui_echo,
            "open_webui.echo.runtime": owui_runtime,
            "open_webui.echo.http_utils": owui_http_utils,
            "open_webui.utils": owui_utils,
            "open_webui.utils.auth": owui_auth,
            "echo_http": echo_http_mod,
            "echo_rag": echo_rag_mod,
        }

        try:
            import httpx  # noqa: F401
        except ImportError:
            httpx_mod = types.ModuleType("httpx")
            httpx_mod.AsyncClient = object
            httpx_mod.RequestError = type("RequestError", (Exception,), {})
            stubs["httpx"] = httpx_mod

        try:
            import pydantic  # noqa: F401
        except ImportError:
            pydantic_mod = types.ModuleType("pydantic")

            class _FakeBaseModel:
                def __init__(self, **kwargs):
                    for k, v in kwargs.items():
                        setattr(self, k, v)

            pydantic_mod.BaseModel = _FakeBaseModel
            pydantic_mod.Field = lambda default=None, default_factory=None, **kwargs: (
                default_factory() if default_factory is not None else default
            )
            stubs["pydantic"] = pydantic_mod

        spec = importlib.util.spec_from_file_location(_ISOLATED_META_ROUTER_MOD, str(_META_ROUTER_PATH))
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, stubs):
            sys.modules[_ISOLATED_META_ROUTER_MOD] = mod
            assert spec and spec.loader
            spec.loader.exec_module(mod)
        cls.mod = mod

    @classmethod
    def tearDownClass(cls) -> None:
        sys.modules.pop(_ISOLATED_META_ROUTER_MOD, None)
        if cls._added_libs_path and OWUI_LIBS_DIR in sys.path:
            sys.path.remove(OWUI_LIBS_DIR)

    async def test_list_meta_artifacts_filters_styles_and_counts_all_tabs_in_single_scroll(self) -> None:
        scroll_resp = MagicMock(status_code=200)
        scroll_resp.json.return_value = {
            "result": {
                "points": [
                    {
                        "id": "p1",
                        "payload": {
                            "user_id": "u1",
                            "memory_id": "pacp_1",
                            "summary": "Préfère la concision",
                            "artifact_name": "alignment_profile",
                            "memory_importance": 5,
                            "tags": ["format"],
                            "timestamp": 100,
                        },
                    },
                    {
                        "id": "p2",
                        "payload": {
                            "user_id": "u1",
                            "memory_id": "prac_1",
                            "summary": "Toujours vérifier flake8",
                            "artifact_name": "learning_hypotheses",
                            "memory_importance": 3,
                            "tags": ["qa"],
                            "timestamp": 200,
                        },
                    },
                    {
                        "id": "p3",
                        "payload": {
                            "user_id": "u1",
                            "memory_id": "style_sec",
                            "summary": "Ton technique sec",
                            "artifact_name": "writing_styles",
                            "memory_importance": 5,
                            "tags": ["style"],
                            "timestamp": 300,
                        },
                    },
                    {
                        "id": "p4",
                        "payload": {
                            "user_id": "u1",
                            "memory_id": "style_mail",
                            "summary": "Mail structuré",
                            "artifact_name": "writing_styles",
                            "memory_importance": 4,
                            "tags": ["mail"],
                            "timestamp": 250,
                        },
                    },
                ],
                "next_page_offset": None,
            }
        }
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=scroll_resp)
        fake_rag = MagicMock()
        fake_rag.ensure_meta_artifacts_collection = AsyncMock(return_value=(True, None))

        with (
            patch.object(self.mod, "_get_global_client", AsyncMock(return_value=fake_client)),
            patch.object(self.mod, "echo_rag", fake_rag),
        ):
            res = await self.mod.list_meta_artifacts(
                artifact_name="writing_styles",
                importance=None,
                tag=None,
                q=None,
                request=None,
                user=SimpleNamespace(id="u1"),
            )

        self.assertEqual(fake_client.post.await_count, 1)
        sent_filter = fake_client.post.call_args.kwargs["json"]["filter"]
        self.assertEqual(sent_filter, {"must": [{"key": "user_id", "match": {"value": "u1"}}]})
        self.assertEqual(len(res["items"]), 2)
        self.assertTrue(all(item["artifact_name"] == "writing_styles" for item in res["items"]))
        self.assertEqual(res["counts"], {"pacp": 1, "prac": 1, "styles": 2, "axioms": 2})

    async def test_create_meta_artifact_writing_styles_generates_prefix_and_manual_chat_id(self) -> None:
        get_resp = MagicMock(status_code=404)
        put_resp = MagicMock(status_code=200)
        fake_client = MagicMock()
        fake_client.get = AsyncMock(return_value=get_resp)
        fake_client.put = AsyncMock(return_value=put_resp)
        fake_rag = MagicMock()
        fake_rag.ensure_meta_artifacts_collection = AsyncMock(return_value=(True, None))
        fake_rag.generate_embedding = AsyncMock(return_value=[0.1, 0.2, 0.3])

        payload = self.mod.CreateMetaArtifactPayload(
            memory_id="",
            summary="Style technique direct et factuel",
            artifact_name="writing_styles",
            memory_importance=3,
            tags=["style"],
        )

        with (
            patch.object(self.mod, "_get_global_client", AsyncMock(return_value=fake_client)),
            patch.object(self.mod, "echo_rag", fake_rag),
        ):
            res = await self.mod.create_meta_artifact(
                payload,
                request=None,
                user=SimpleNamespace(id="u1"),
            )

        self.assertTrue(res["memory_id"].startswith("style_"))
        written_payload = fake_client.put.call_args.kwargs["json"]["points"][0]["payload"]
        self.assertEqual(written_payload["memory_id"], res["memory_id"])
        self.assertEqual(written_payload["chat_id"], "manual")

    async def test_update_meta_artifact_preserves_existing_chat_id(self) -> None:
        exist_resp = MagicMock(status_code=200)
        exist_resp.json.return_value = {
            "result": {
                "payload": {
                    "user_id": "u1",
                    "memory_id": "style_demo",
                    "summary": "Ancien style",
                    "artifact_name": "writing_styles",
                    "memory_importance": 4,
                    "tags": ["ton"],
                    "chat_id": "chat_origin_42",
                }
            }
        }
        save_resp = MagicMock(status_code=200)
        fake_client = MagicMock()
        fake_client.get = AsyncMock(return_value=exist_resp)
        fake_client.put = AsyncMock(return_value=save_resp)
        fake_rag = MagicMock()
        fake_rag.ensure_meta_artifacts_collection = AsyncMock(return_value=(True, None))
        fake_rag.generate_embedding = AsyncMock(return_value=[0.4, 0.5, 0.6])

        payload = self.mod.UpdateMetaArtifactPayload(summary="Style révisé et précis")

        with (
            patch.object(self.mod, "_get_global_client", AsyncMock(return_value=fake_client)),
            patch.object(self.mod, "echo_rag", fake_rag),
        ):
            await self.mod.update_meta_artifact(
                "style_demo",
                payload,
                request=None,
                user=SimpleNamespace(id="u1"),
            )

        written_payload = fake_client.put.call_args.kwargs["json"]["points"][0]["payload"]
        self.assertEqual(written_payload["chat_id"], "chat_origin_42")
