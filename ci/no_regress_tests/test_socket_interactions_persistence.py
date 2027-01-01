# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires du protocole EchoEvents (3 clés) et statuts major sous-agents/RAG.
Note V7-16 : TestSocketInteractionsPersistence (ancien open_webui/socket/main.py supprimé) est couvert par test_v7_wm_streaming_bus.py.
"""

from __future__ import annotations

import ast
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
MIDDLEWARE_PATH = LIBS_DIR / "echo_turn_engine.py"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_constants  # noqa: E402
import echo_events  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _subtree_emits_running_clear(stmts: list[ast.stmt]) -> bool:
    """Retourne True si l'un des statements contient un appel `.clear_running()`."""
    for stmt in stmts:
        for node in ast.walk(stmt):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "clear_running"
            ):
                return True
    return False


class TestEchoEventsStatusProtocol(unittest.TestCase):
    """Couvre EchoEvents (3 cles), normalisation, persistence et finally."""

    def _collect_events(self, coro_factory):
        captured = []

        async def _emitter(payload):
            captured.append(payload)

        async def _runner():
            events = echo_events.EchoEvents(emitter=_emitter)
            await coro_factory(events)

        asyncio.run(_runner())
        return captured

    def test_major_running_error_clear_running(self) -> None:
        async def _run(events):
            await events.major("Etape   majeure....")
            await events.running("Traitement   en cours......")
            await events.error("Echec   reseau....")
            await events.clear_running()

        emitted = self._collect_events(_run)
        self.assertEqual(len(emitted), 4)
        self.assertEqual(
            emitted[0],
            {
                "type": "status",
                "data": {
                    "description": "Etape majeure...",
                    "done": True,
                    "hidden": False,
                    "kind": "major",
                },
            },
        )
        self.assertEqual(
            emitted[1],
            {
                "type": "status",
                "data": {
                    "description": "Traitement en cours...",
                    "done": False,
                    "hidden": False,
                    "kind": "running",
                },
            },
        )
        self.assertEqual(
            emitted[2],
            {
                "type": "status",
                "data": {
                    "description": "Echec reseau...",
                    "done": True,
                    "hidden": False,
                    "kind": "error",
                },
            },
        )
        self.assertEqual(
            emitted[3],
            {
                "type": "status",
                "data": {
                    "description": "",
                    "done": True,
                    "hidden": False,
                    "kind": "running_clear",
                },
            },
        )

    def test_status_backward_compatibility(self) -> None:
        async def _run(events):
            await events.status("Message   legacy....")
            await events.status("Avec kind", done=True, kind="major")

        emitted = self._collect_events(_run)
        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[0]["type"], "status")
        self.assertNotIn("kind", emitted[0]["data"])
        self.assertEqual(
            emitted[0]["data"]["description"], "Message legacy..."
        )
        self.assertEqual(emitted[1]["data"].get("kind"), "major")

    def test_normalize_status_description(self) -> None:
        norm = echo_events._normalize_status_description
        self.assertEqual(norm("Test...."), "Test...")
        self.assertEqual(norm("Test......"), "Test...")
        self.assertEqual(norm("🚀  Démarrage   rapide"), "🚀 Démarrage rapide")
        self.assertEqual(norm("Déjà propre..."), "Déjà propre...")
        self.assertEqual(norm(""), "")
        self.assertEqual(norm("   "), "")

    def test_middleware_emits_running_clear_in_finally_blocks(self) -> None:
        tree = ast.parse(MIDDLEWARE_PATH.read_text(encoding="utf-8"))

        resume_fn = next(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "resume_tool_calls"
            ),
            None,
        )
        self.assertIsNotNone(resume_fn, "resume_tool_calls introuvable")
        assert resume_fn is not None
        resume_has_finally_clear = any(
            isinstance(n, ast.Try)
            and _subtree_emits_running_clear(n.finalbody)
            for n in ast.walk(resume_fn)
        )
        self.assertTrue(
            resume_has_finally_clear,
            "finally running_clear absent dans resume_tool_calls",
        )

        gather_has_finally_clear = False
        for n in ast.walk(tree):
            if not isinstance(n, ast.Try):
                continue
            calls_gather = any(
                isinstance(c, ast.Call)
                and isinstance(c.func, ast.Attribute)
                and c.func.attr == "gather"
                and isinstance(c.func.value, ast.Name)
                and c.func.value.id == "asyncio"
                for stmt in n.body
                for c in ast.walk(stmt)
            )
            if calls_gather and _subtree_emits_running_clear(n.finalbody):
                gather_has_finally_clear = True
                break
        self.assertTrue(
            gather_has_finally_clear,
            "finally running_clear absent autour de asyncio.gather",
        )


class TestSubagentAndRagMajorStatus(unittest.TestCase):
    """Couvre thinking_level_override, jalon major sous-agent N1 et 4 mutations memoire/RAG."""

    @classmethod
    def setUpClass(cls) -> None:
        tools_dir = str(REPO_ROOT / "12-owui-tools")
        cls._added_tools_dir = False
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
            cls._added_tools_dir = True
        import echo_core
        import echo_subagent_hub
        import echo_state_manager
        import echo_i18n
        import engines
        from engines import helpers as engine_helpers
        from engines import specs as engine_specs
        import memory_and_rag_tool

        cls.echo_core = echo_core
        cls.hub = echo_subagent_hub
        cls.state_mod = echo_state_manager
        cls.echo_i18n = echo_i18n
        cls.engines = engines
        cls.engine_helpers = engine_helpers
        cls.engine_specs = engine_specs
        cls.rag_tool_mod = memory_and_rag_tool

    @classmethod
    def tearDownClass(cls) -> None:
        tools_dir = str(REPO_ROOT / "12-owui-tools")
        if cls._added_tools_dir and tools_dir in sys.path:
            sys.path.remove(tools_dir)

    def _make_fake_router(self, default_level: str = "low") -> Any:
        thinking = self.engine_specs.ThinkingSpec(
            mode="levels",
            mapping={"low": "LOW", "medium": "MEDIUM", "high": "HIGH"},
            default_level=default_level,
        )
        eng = SimpleNamespace(
            spec=SimpleNamespace(
                engine_id="custom-openai",
                short_name="TestEng",
                model_selection_mode="dynamic",
                service_tiers=None,
            )
        )
        m_spec = SimpleNamespace(id="model-test", thinking=thinking)

        class _FakeRouter:
            def resolve_binding(self, user_id, base_key, **kwargs):
                return eng, m_spec, {"thinking_level": default_level}

        return _FakeRouter

    def _make_qdrant_client(self, *, count: int = 2) -> Any:
        class _Resp:
            def __init__(self, status_code: int, data: dict[str, Any]) -> None:
                self.status_code = status_code
                self._data = data
                self.text = str(data)

            def json(self) -> dict[str, Any]:
                return self._data

        class _Client:
            async def get(self, url: str, **kwargs: Any) -> _Resp:
                return _Resp(404, {})

            async def put(self, url: str, **kwargs: Any) -> _Resp:
                return _Resp(200, {"status": "ok"})

            async def post(self, url: str, **kwargs: Any) -> _Resp:
                if url.endswith("/points/count"):
                    return _Resp(200, {"result": {"count": count}})
                if url.endswith("/points/delete"):
                    return _Resp(200, {"status": "ok"})
                if url.endswith("/points/scroll"):
                    return _Resp(200, {"result": {"points": [], "next_page_offset": None}})
                if url.endswith("/points/search"):
                    return _Resp(200, {"result": []})
                return _Resp(200, {"result": []})

        return _Client()

    def test_format_model_status_display_thinking_level_override(self) -> None:
        fake_router = self._make_fake_router(default_level="low")()
        base_disp = self.engine_helpers.format_model_status_display(
            fake_router, "u1", "MODEL_APOLLO", lang="fr"
        )
        override_disp = self.engine_helpers.format_model_status_display(
            fake_router,
            "u1",
            "MODEL_APOLLO",
            lang="fr",
            thinking_level_override="high",
        )
        self.assertIn(" - low", base_disp)
        self.assertIn(" - high", override_disp)
        self.assertIn("TestEng - model-test - high", override_disp)

    def _run_subagent_until_sem(
        self,
        *,
        engine: str = "delegate",
        depth: int = 1,
        parent_sid: str | None = None,
        role_name: str | None = "Chercheur",
        target_model_key: str = "MODEL_APOLLO:high",
        suppress_invoke_major: bool = False,
    ) -> list[dict[str, Any]]:
        captured: list[dict[str, Any]] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            captured.append(payload)

        class _StopAfterInvoke(Exception):
            pass

        class _FakeState:
            def __init__(self, user_id: str, chat_id: str) -> None:
                self.user_id = user_id
                self.chat_id = chat_id

        fake_router_cls = self._make_fake_router(default_level="low")

        async def _run() -> None:
            with (
                mock.patch.object(self.state_mod, "EchoStateManager", _FakeState),
                mock.patch.object(self.hub, "get_subagent_meta", return_value={}),
                mock.patch.object(self.hub, "get_subagent_system_prompt", return_value="sys"),
                mock.patch.object(self.hub, "save_subagent_system_prompt"),
                mock.patch.object(self.echo_core, "clamp_model", side_effect=lambda m, *_: m),
                mock.patch.object(self.engines, "EchoEngineRouter", fake_router_cls),
                mock.patch.object(
                    self.hub,
                    "get_chat_subagent_semaphore",
                    side_effect=_StopAfterInvoke,
                ),
            ):
                try:
                    await self.hub.EchoSubagentController.run_or_resume(
                        user_id="u1",
                        chat_id="c1",
                        task="Analyser",
                        sub_sid="dlg_test1",
                        target_model_key=target_model_key,
                        engine=engine,
                        role_name=role_name,
                        parent_sid=parent_sid,
                        depth=depth,
                        suppress_invoke_major=suppress_invoke_major,
                        __event_emitter__=_emitter,
                        lang="fr",
                    )
                except _StopAfterInvoke:
                    pass

        asyncio.run(_run())
        return captured

    def test_subagent_invoke_emits_major_only_at_depth_one(self) -> None:
        ev_with_role = self._run_subagent_until_sem(role_name="Chercheur")
        majors = [e for e in ev_with_role if e.get("type") == "status" and e["data"].get("kind") == "major"]
        self.assertEqual(len(majors), 1)
        data = majors[0]["data"]
        self.assertTrue(data["done"])
        self.assertNotIn("...", data["description"])
        self.assertIn("dlg_test1", data["description"])
        self.assertIn("Chercheur", data["description"])
        self.assertIn("high", data["description"])

        ev_no_role = self._run_subagent_until_sem(role_name=None)
        majors_no_role = [e for e in ev_no_role if e.get("type") == "status" and e["data"].get("kind") == "major"]
        self.assertEqual(len(majors_no_role), 1)
        self.assertIn("dlg_test1", majors_no_role[0]["data"]["description"])
        self.assertNotIn("...", majors_no_role[0]["data"]["description"])

        for kwargs in (
            {"depth": 2},
            {"engine": "council"},
            {"suppress_invoke_major": True},
        ):
            ev = self._run_subagent_until_sem(**kwargs)
            self.assertEqual(
                [e for e in ev if e.get("type") == "status" and e["data"].get("kind") == "major"],
                [],
                f"Jalon major inattendu pour {kwargs}",
            )

    def _run_rag_call(self, coro_factory, *, as_subagent: bool) -> list[dict[str, Any]]:
        captured: list[dict[str, Any]] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            captured.append(payload)

        async def _run() -> None:
            token = None
            if as_subagent:
                token = echo_constants.ECHO_SUBAGENT_CONTEXT.set(
                    {"is_subagent": True, "sub_sid": "dlg_sub1"}
                )
            try:
                fake_client = self._make_qdrant_client(count=3)
                with (
                    mock.patch.object(self.rag_tool_mod, "get_internal_http_client", return_value=fake_client),
                    mock.patch.object(
                        self.rag_tool_mod.echo_rag,
                        "ensure_meta_artifacts_collection",
                        new=mock.AsyncMock(return_value=(True, None)),
                    ),
                    mock.patch.object(
                        self.rag_tool_mod.echo_rag,
                        "generate_embedding",
                        new=mock.AsyncMock(return_value=[0.1, 0.2]),
                    ),
                    mock.patch.object(
                        self.rag_tool_mod.echo_rag,
                        "index_text_in_ephemeral_rag",
                        new=mock.AsyncMock(return_value=(4, None)),
                    ),
                    mock.patch.object(
                        self.rag_tool_mod.EchoCompactionEngine,
                        "load_active_branch_ids",
                        new=mock.AsyncMock(return_value=[]),
                    ),
                ):
                    await coro_factory(_emitter)
            finally:
                if token is not None:
                    echo_constants.ECHO_SUBAGENT_CONTEXT.reset(token)

        asyncio.run(_run())
        return captured

    def test_memory_and_rag_mutations_emit_major_and_reads_do_not(self) -> None:
        tools = self.rag_tool_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1", "variables": {"lang": "fr"}}

        for as_subagent in (False, True):
            ev_upd = self._run_rag_call(
                lambda em: tools.update_meta_artifact(
                    artifact_name="alignment_profile",
                    memory_id="pref_concise",
                    fact="Réponses concises.",
                    importance="4",
                    tags=None,
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            upd_maj = [e for e in ev_upd if e["data"].get("kind") == "major"]
            self.assertEqual(len(upd_maj), 1)
            self.assertTrue(upd_maj[0]["data"]["done"])
            self.assertNotIn("...", upd_maj[0]["data"]["description"])

            ev_del_mem = self._run_rag_call(
                lambda em: tools.delete_meta_artifact_item(
                    memory_id="pref_concise",
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            del_mem_maj = [e for e in ev_del_mem if e["data"].get("kind") == "major"]
            self.assertEqual(len(del_mem_maj), 1)
            self.assertTrue(del_mem_maj[0]["data"]["done"])
            self.assertNotIn("...", del_mem_maj[0]["data"]["description"])

            ev_del_src = self._run_rag_call(
                lambda em: tools.delete_session_context_source(
                    source_id="src_demo",
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            del_src_maj = [e for e in ev_del_src if e["data"].get("kind") == "major"]
            self.assertEqual(len(del_src_maj), 1)
            self.assertTrue(del_src_maj[0]["data"]["done"])
            self.assertNotIn("...", del_src_maj[0]["data"]["description"])

            ev_save_src = self._run_rag_call(
                lambda em: tools.save_session_context(
                    text="Contenu de test",
                    source_id="src_demo",
                    __user__=user,
                    __metadata__=meta,
                    __event_emitter__=em,
                ),
                as_subagent=as_subagent,
            )
            save_maj = [e for e in ev_save_src if e["data"].get("kind") == "major"]
            self.assertEqual(len(save_maj), 1)
            self.assertTrue(save_maj[0]["data"]["done"])
            self.assertNotIn("...", save_maj[0]["data"]["description"])
            eff_lang = tools._resolve_lang(user["id"], meta)
            expected_indexed = self.echo_i18n.t(
                "echo.tool.memory.source_indexed", eff_lang, source_id="src_demo", count=4
            )
            expected_deleted = self.echo_i18n.t(
                "echo.tool.memory.source_deleted", eff_lang, source_id="src_demo", count=3
            )
            self.assertEqual(save_maj[0]["data"]["description"], expected_indexed)
            self.assertNotEqual(save_maj[0]["data"]["description"], expected_deleted)

        ev_search_meta = self._run_rag_call(
            lambda em: tools.search_meta_artifacts(
                query="concise",
                artifact_name=None,
                __user__=user,
                __metadata__=meta,
                __event_emitter__=em,
            ),
            as_subagent=False,
        )
        self.assertEqual([e for e in ev_search_meta if e["data"].get("kind") == "major"], [])
        self.assertEqual(
            [e["data"].get("kind") for e in ev_search_meta],
            ["running", "running_clear"],
        )

        ev_search_meta_global = self._run_rag_call(
            lambda em: tools.search_meta_artifacts(
                query=None,
                artifact_name=None,
                __user__=user,
                __metadata__=meta,
                __event_emitter__=em,
            ),
            as_subagent=False,
        )
        self.assertEqual([e for e in ev_search_meta_global if e["data"].get("kind") == "major"], [])
        self.assertEqual(
            [e["data"].get("kind") for e in ev_search_meta_global],
            ["running", "running_clear"],
        )

        ev_search_rag = self._run_rag_call(
            lambda em: tools.search_sessions_context(
                mode="inventory",
                __user__=user,
                __metadata__=meta,
                __event_emitter__=em,
            ),
            as_subagent=False,
        )
        self.assertEqual([e for e in ev_search_rag if e["data"].get("kind") == "major"], [])
        self.assertTrue(any(e["data"].get("kind") == "running" for e in ev_search_rag))


if __name__ == "__main__":
    unittest.main()
