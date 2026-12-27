# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires multi-moteurs Cortex, outils et bibliothèques satellites."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import ast
import tokenize
import types
from io import StringIO
from unittest import mock
from pydantic import BaseModel

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
REPO_ROOT = ROOT
LIBS_DIR = ROOT / "14-owui-libs"
PIPES_DIR = ROOT / "10-owui-pipes"
FILTERS_DIR = ROOT / "11-owui-filters"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"

for _p in (str(LIBS_DIR), str(PIPES_DIR), str(FILTERS_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import memory_and_rag_tool as mrt  # noqa: E402
import universal_visual_generator as uvg  # noqa: E402

from _test_stubs import fake_google_key as _fake_google_key  # noqa: E402
from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_desktop_lib  # noqa: E402
import echo_ingestion  # noqa: E402
import echo_paths  # noqa: E402
import echo_rag  # noqa: E402
import echo_session_resume  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_subagent_hub  # noqa: E402
import engines  # noqa: E402
from engines._gemini_shared import GeminiPromptBlockedError, codec as gemini_codec  # noqa: E402
from engines.specs import LANE_BACKGROUND, LANE_INTERACTIVE, LANE_SUBAGENT, ModelSpec  # noqa: E402
from echo_http import FatalAPIError  # noqa: E402
import echo_maps_tool as emt  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


SIG_FIELD = "thought" + "Signature"


class _FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Any = None, text: str = "", chunks: Optional[list[bytes]] = None) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._json_data = json_data
        self.text = text
        self._chunks = chunks or []

    def json(self) -> Any:
        return self._json_data

    async def aread(self) -> bytes:
        return self.text.encode("utf-8")

    async def aiter_lines(self) -> AsyncIterator[str]:
        for ch in self._chunks:
            for line in ch.decode("utf-8").splitlines():
                yield line

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        for ch in self._chunks:
            yield ch

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text}")


class _FakeStreamCtx:
    def __init__(self, resp: _FakeResponse) -> None:
        self._resp = resp

    async def __aenter__(self) -> _FakeResponse:
        return self._resp

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _sse_bytes(events: list[dict[str, Any]]) -> list[bytes]:
    return [f"data: {json.dumps(ev)}\n\n".encode("utf-8") for ev in events]


class TestCortexMultiEngineLot3(unittest.IsolatedAsyncioTestCase):
    """Suite de validation complète Lot 3 sans appel réseau réel."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root_dir = Path(self._tmp.name)
        self.users_root = str(self.root_dir / "users")
        self.data_dir = str(self.root_dir / "data")
        os.makedirs(self.users_root, exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)

        self._patches = [
            patch.dict(os.environ, {
                "DATA_DIR": self.data_dir,
                "ECHO_USERS_ROOT": self.users_root,
                "ECHO_VAULT_ENCRYPTION_KEY": "0123456789abcdef" * 4,
            }),
        ]
        for mod_name in ("echo_constants", "echo_paths", "echo_terminals", "echo_state_manager", "engines.engine_db", "echo_audio"):
            mod = __import__(mod_name, fromlist=["ECHO_USERS_ROOT"])
            if hasattr(mod, "ECHO_USERS_ROOT"):
                self._patches.append(patch.object(mod, "ECHO_USERS_ROOT", self.users_root))
        for p in self._patches:
            p.start()

        import engines
        import engines.engine_db as edb
        engines._ENGINE_INSTANCES.clear()
        engines._ADMIN_CFG_CACHE.clear()
        edb._VERIFIED_ENGINE_DBS.clear()

    def tearDown(self) -> None:
        import engines
        import engines.engine_db as edb
        engines._ENGINE_INSTANCES.clear()
        engines._ADMIN_CFG_CACHE.clear()
        edb._VERIFIED_ENGINE_DBS.clear()
        for p in reversed(self._patches):
            p.stop()
        gc.collect()
        self._tmp.cleanup()

    def _init_user_session(self, user_id: str, chat_id: str) -> None:
        from echo_terminals import ensure_echo_session_environment
        ensure_echo_session_environment(user_id, chat_id)

    async def test_t1_pipe_codeassist_credentials_and_continuity(self) -> None:
        from echo_orchestrator import Pipe
        from echo_state_manager import EchoStateManager

        uid, cid, u_mid, a_mid = "u_t1", "c_t1", "um_1", "am_1"
        self._init_user_session(uid, cid)
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-codeassist",
            "pkce_ssh",
            {"refresh_token": "rt-t1", "token": "tok-t1", "project_id": "proj-t1", "last_refresh": time.time()},
            enabled=True,
        )

        sse_events = _sse_bytes([
            {"response": {"candidates": [{"content": {"parts": [{"text": "Salut "}]}}]}},
            {"response": {"candidates": [{"content": {"parts": [
                {"functionCall": {"name": "demo_tool", "args": {"x": 1}}, SIG_FIELD: "sig-ca-1"}
            ]}, "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 10, "totalTokenCount": 60}}},
        ])
        fake_client = MagicMock()
        fake_client.stream = MagicMock(return_value=_FakeStreamCtx(_FakeResponse(200, chunks=sse_events)))

        body = {
            "messages": [{"role": "user", "content": "Go", "id": u_mid, "timestamp": 1000}],
            "metadata": {"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
        }
        with patch("engines.gemini_codeassist.driver._get_global_client", AsyncMock(return_value=fake_client)):
            out = [
                ch async for ch in Pipe().pipe(
                    body,
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
                )
            ]

        self.assertTrue(any(isinstance(x, str) and "Salut" in x for x in out))
        self.assertTrue(any(isinstance(x, dict) and "tool_calls" in str(x) for x in out))

        sm = EchoStateManager(user_id=uid, chat_id=cid)
        self.assertEqual(sm.get_session_engine_id(), "gemini-codeassist")

        with contextlib.closing(sqlite3.connect(sm.db_path)) as conn:
            sh_rows = conn.execute("SELECT full_parts_json FROM message_shadows").fetchall()
            tc_rows = conn.execute("SELECT call_id, function_name FROM tool_calls").fetchall()
        self.assertTrue(sh_rows)
        self.assertTrue(tc_rows)
        for (raw_json,) in sh_rows:
            self.assertNotIn(SIG_FIELD, raw_json)

        ca_db = Path(self.users_root) / uid / "chats" / cid / "engine-gemini-codeassist.db"
        self.assertTrue(ca_db.is_file())
        with contextlib.closing(sqlite3.connect(str(ca_db))) as conn:
            t_rows = conn.execute("SELECT state_json FROM turn_continuity").fetchall()
            c_rows = conn.execute("SELECT state_json FROM call_continuity").fetchall()
        self.assertTrue(t_rows and "sig-ca-1" in t_rows[0][0])
        self.assertTrue(c_rows and "sig-ca-1" in c_rows[0][0])

        lineage = sm.get_shadow_branch_lineage(a_mid)
        asst_nodes = [n for n in lineage if n.get("role") == "assistant"]
        self.assertTrue(asst_nodes)
        inner_parts = asst_nodes[0]["parts"]
        flat_parts = [
            p for item in inner_parts
            for p in (item.get("parts", []) if isinstance(item, dict) and "parts" in item else [item])
            if isinstance(p, dict)
        ]
        fc_parts = [p for p in flat_parts if "functionCall" in p]
        self.assertTrue(fc_parts)
        self.assertEqual(fc_parts[0].get(SIG_FIELD), "sig-ca-1")

    async def test_t2_pipe_aistudio_adapt_cognition_and_429_rotation(self) -> None:
        from echo_constants import ECHO_COGNITIVE_TOOL_NAME
        from echo_orchestrator import Pipe
        from echo_state_manager import EchoStateManager

        uid, cid, u_mid, a_mid = "u_t2", "c_t2", "um_2", "am_2"
        self._init_user_session(uid, cid)
        k1 = _fake_google_key("Primary")
        k2 = _fake_google_key("Second")
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-aistudio",
            "secret_slots",
            {"primary_api_key": k1, "secondary_api_key": k2},
            enabled=True,
        )

        used_keys: list[str] = []
        resp_queue = [
            _FakeResponse(429, text="rate limit 1"),
            _FakeResponse(429, text="rate limit 2"),
            _FakeResponse(429, text="rate limit 3"),
            _FakeResponse(429, text="rate limit 4"),
            _FakeResponse(200, chunks=_sse_bytes([
                {"candidates": [{"content": {"parts": [{
                    "functionCall": {
                        "name": ECHO_COGNITIVE_TOOL_NAME,
                        "args": {"target_model": "MODEL_ATHENA", "thinking": "boost", "transition_plan": "1) Go"},
                    },
                    SIG_FIELD: "sig-ai-1",
                }]}, "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 15}},
            ])),
            _FakeResponse(200, chunks=_sse_bytes([
                {"candidates": [{"content": {"parts": [{"text": "Réponse Athena"}]}, "finishReason": "STOP"}],
                 "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 50}},
            ])),
        ]

        def _fake_stream(method: str, url: str, headers: dict, **kwargs: Any) -> _FakeStreamCtx:
            used_keys.append(headers.get("x-goog-api-key", ""))
            return _FakeStreamCtx(resp_queue.pop(0))

        fake_client = MagicMock()
        fake_client.stream = MagicMock(side_effect=_fake_stream)

        body = {
            "messages": [{"role": "user", "content": "Analyse complexe", "id": u_mid, "timestamp": 1000}],
            "metadata": {"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
        }
        with patch("engines.gemini_aistudio.driver._get_global_client", AsyncMock(return_value=fake_client)), \
             patch("asyncio.sleep", AsyncMock(return_value=None)):
            out = [
                ch async for ch in Pipe().pipe(
                    body,
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
                )
            ]

        self.assertTrue(any(isinstance(x, str) and "Réponse Athena" in x for x in out))
        self.assertIn(k1, used_keys)
        self.assertIn(k2, used_keys)

        sm = EchoStateManager(user_id=uid, chat_id=cid)
        self.assertEqual(sm.get_session_engine_id(), "gemini-aistudio")

        user_ai_db = Path(self.users_root) / uid / "engine-gemini-aistudio.db"
        self.assertTrue(user_ai_db.is_file())
        with contextlib.closing(sqlite3.connect(str(user_ai_db))) as conn:
            rows = conn.execute("SELECT input_tokens, output_tokens, requests_count FROM usage_ledger").fetchall()
        self.assertTrue(rows)
        self.assertEqual(sum(r[2] for r in rows), 2)

    async def test_t3_strict_engine_isolation_no_cross_fallback(self) -> None:
        from echo_orchestrator import Pipe
        from echo_state_manager import EchoStateManager

        uid, cid, u_mid, a_mid = "u_t3", "c_t3", "um_3", "am_3"
        self._init_user_session(uid, cid)
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-aistudio",
            "secret_slots",
            {"primary_api_key": _fake_google_key("Fail")},
            enabled=True,
        )
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-codeassist",
            "pkce_ssh",
            {"refresh_token": "rt-valid", "token": "tok-valid", "project_id": "proj-valid"},
            enabled=True,
        )
        EchoStateManager(user_id=uid, chat_id=cid).set_session_engine_id("gemini-aistudio")

        called_urls: list[str] = []

        def _fail_stream(method: str, url: str, **kwargs: Any) -> _FakeStreamCtx:
            called_urls.append(url)
            return _FakeStreamCtx(_FakeResponse(500, text="aistudio down"))

        fake_client = MagicMock()
        fake_client.stream = MagicMock(side_effect=_fail_stream)

        body = {
            "messages": [{"role": "user", "content": "Test iso", "id": u_mid, "timestamp": 1000}],
            "metadata": {"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
        }
        with patch("engines.gemini_aistudio.driver._get_global_client", AsyncMock(return_value=fake_client)), \
             patch("engines.gemini_codeassist.driver._get_global_client", AsyncMock(return_value=fake_client)), \
             patch("asyncio.sleep", AsyncMock(return_value=None)):
            out = [
                ch async for ch in Pipe().pipe(
                    body,
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid, "_echo_user_msg_id": u_mid, "message_id": a_mid},
                )
            ]

        self.assertTrue(called_urls)
        self.assertFalse(any("v1internal" in u or "cloudcode" in u for u in called_urls))
        self.assertFalse(any(isinstance(x, str) and "Salut" in x for x in out))

    async def test_t4_manual_engine_switch_on_existing_chat(self) -> None:
        from echo_orchestrator import Pipe
        from echo_state_manager import EchoStateManager

        uid, cid = "u_t4", "c_t4"
        self._init_user_session(uid, cid)
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-codeassist", "pkce_ssh",
            {"refresh_token": "rt-4", "token": "tok-4", "project_id": "p-4", "last_refresh": time.time()}, enabled=True
        )
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-aistudio", "secret_slots", {"primary_api_key": _fake_google_key("Switch")}, enabled=True
        )

        ca_client = MagicMock()
        ca_client.stream = MagicMock(return_value=_FakeStreamCtx(_FakeResponse(200, chunks=_sse_bytes([
            {"response": {"candidates": [{"content": {"parts": [{"text": "Tour CA", SIG_FIELD: "sig-ca-t4"}]}, "finishReason": "STOP"}]}},
        ]))))
        with patch("engines.gemini_codeassist.driver._get_global_client", AsyncMock(return_value=ca_client)):
            _ = [
                ch async for ch in Pipe().pipe(
                    {"messages": [{"role": "user", "content": "Q1", "id": "u1", "timestamp": 100}]},
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid, "_echo_user_msg_id": "u1", "message_id": "a1"},
                )
            ]

        sm = EchoStateManager(user_id=uid, chat_id=cid)
        sm.set_session_engine_id("gemini-aistudio")
        lineage = sm.get_shadow_branch_lineage("a1")
        self.assertGreaterEqual(len(lineage), 1)

        ai_client = MagicMock()
        ai_client.stream = MagicMock(return_value=_FakeStreamCtx(_FakeResponse(200, chunks=_sse_bytes([
            {"candidates": [{"content": {"parts": [{"text": "Tour AI", SIG_FIELD: "sig-ai-t4"}]}, "finishReason": "STOP"}]},
        ]))))
        with patch("engines.gemini_aistudio.driver._get_global_client", AsyncMock(return_value=ai_client)):
            out2 = [
                ch async for ch in Pipe().pipe(
                    {"messages": [
                        {"role": "user", "content": "Q1", "id": "u1", "timestamp": 100},
                        {"role": "assistant", "content": "Tour CA", "id": "a1", "timestamp": 101},
                        {"role": "user", "content": "Q2", "id": "u2", "timestamp": 102},
                    ]},
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid, "_echo_user_msg_id": "u2", "message_id": "a2"},
                )
            ]

        self.assertTrue(any(isinstance(x, str) and "Tour AI" in x for x in out2))
        ai_db = Path(self.users_root) / uid / "chats" / cid / "engine-gemini-aistudio.db"
        self.assertTrue(ai_db.is_file())
        with contextlib.closing(sqlite3.connect(str(ai_db))) as conn:
            t_rows = conn.execute("SELECT state_json FROM turn_continuity WHERE message_id = 'a2'").fetchall()
        self.assertTrue(t_rows and "sig-ai-t4" in t_rows[0][0])

    async def test_t5_subagent_cascade_and_hard_delete_continuity(self) -> None:
        from echo_state_manager import EchoStateManager
        from echo_subagent_hub import EchoSubagentController, _hard_delete_subagents_sync

        uid, cid, sub_sid = "u_t5", "c_t5", "sub_t5_1"
        self._init_user_session(uid, cid)
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-aistudio", "secret_slots", {"primary_api_key": _fake_google_key("Sub")}, enabled=True
        )
        sm = EchoStateManager(user_id=uid, chat_id=cid)
        sm.set_session_engine_id("gemini-aistudio")

        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=_FakeResponse(200, json_data={
            "candidates": [{"content": {"parts": [{"text": "Sous-agent OK", SIG_FIELD: "sig-sub-1"}]}}]
        }))

        with patch("engines.gemini_aistudio.driver._get_global_client", AsyncMock(return_value=fake_client)):
            txt, used_model, _ = await EchoSubagentController.run_cognitive_step(
                user_id=uid,
                chat_id=cid,
                sub_sid=sub_sid,
                engine="delegate",
                role_name="analyst",
                target_model_key="MODEL_APOLLO",
                user_prompt="Analyse rapide",
            )

        self.assertEqual(txt, "Sous-agent OK")
        self.assertEqual(used_model, "MODEL_APOLLO")
        sm.save_thread_step(sub_sid, cid, "delegate", 99, "model", [{"text": "step", SIG_FIELD: "sig-sub-1"}])
        ai_db = Path(self.users_root) / uid / "chats" / cid / "engine-gemini-aistudio.db"
        with contextlib.closing(sqlite3.connect(str(ai_db))) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM thread_continuity WHERE sub_sid = ?", (sub_sid,)).fetchone()[0], 1)

        _hard_delete_subagents_sync(sm, [sub_sid])
        with contextlib.closing(sqlite3.connect(sm.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cognitive_threads WHERE sub_sid = ?", (sub_sid,)).fetchone()[0], 0)
        with contextlib.closing(sqlite3.connect(str(ai_db))) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM thread_continuity WHERE sub_sid = ?", (sub_sid,)).fetchone()[0], 0)

    async def test_t6_echo_audio_routes_no_edgetts_db(self) -> None:
        import echo_audio
        from echo_state_manager import EchoStateManager

        uid = "u_t6"
        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-aistudio", "secret_slots", {"primary_api_key": _fake_google_key("Audio")}, enabled=True
        )

        class _FakeComm:
            def __init__(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> None:
                pass

            async def stream(self) -> AsyncIterator[dict[str, Any]]:
                yield {"type": "audio", "data": b"MP3CHUNK"}

        fake_edge = MagicMock()
        fake_edge.Communicate = _FakeComm
        fake_edge.list_voices = AsyncMock(return_value=[{"ShortName": "en-US-AvaMultilingualNeural", "FriendlyName": "Ava", "Locale": "en-US", "Gender": "Female", "Status": "GA"}])

        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=_FakeResponse(200, json_data={
            "candidates": [{"content": {"parts": [{"text": "bonjour monde"}]}}]
        }))
        fake_client.build_request = MagicMock(return_value=MagicMock())
        fake_client.send = fake_client.post

        req = MagicMock()
        req.headers = {"x-user-id": uid}
        req.cookies = {}
        req.client = MagicMock(host="127.0.0.1")
        req.json = AsyncMock(return_value={"input": "Salut"})

        upload = MagicMock()
        upload.read = AsyncMock(return_value=b"RIFF" + b"\x00" * 200)

        with patch("engines.gemini_aistudio.driver._get_global_client", AsyncMock(return_value=fake_client)), \
             patch("engines.microsoft_edgetts.driver.edge_tts", fake_edge):
            stt_resp = await echo_audio.transcribe_audio(req, file=upload, language=None)
            tts_resp = await echo_audio.text_to_speech(req)
            voices_resp = await echo_audio.list_audio_voices(req)
            chunks = [c async for c in tts_resp.body_iterator]

        self.assertEqual(json.loads(stt_resp.body.decode("utf-8"))["text"], "bonjour monde")
        self.assertEqual(b"".join(chunks), b"MP3CHUNK")
        self.assertTrue(json.loads(voices_resp.body.decode("utf-8"))["voices"])
        self.assertFalse(list(self.root_dir.rglob("*microsoft-edgetts*.db")))

    async def test_t7_compaction_dynamic_context_and_router(self) -> None:
        import engines
        from engines.base import BaseEngine
        from engines.specs import EngineSpec, ModelSpec, ROLE_CHAT, ROLE_DISTILL
        from echo_core import EchoCompactionEngine
        from echo_state_manager import EchoStateManager

        temp_spec = EngineSpec(
            engine_id="temp-compact-200k",
            label="Temp 200k",
            short_name="Temp",
            roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
            models={
                "temp-m": ModelSpec(
                    id="temp-m", label="Temp M", roles=frozenset({ROLE_CHAT, ROLE_DISTILL}), max_input_tokens=200_000, max_output_tokens=8192
                )
            },
            default_role_models={"MODEL_PROMETHEUS": "temp-m", "MODEL_APOLLO": "temp-m", "MODEL_ZEPHYR": "temp-m"},
        )

        class _TempEngine(BaseEngine):
            async def call(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
                return {"candidates": [{"content": {"parts": [{"text": "Résumé compacté"}]}}]}

        engines.register_engine(temp_spec, _TempEngine)
        try:
            uid, cid = "u_t7", "c_t7"
            self._init_user_session(uid, cid)
            sm = EchoStateManager(user_id=uid, chat_id=cid)
            sm.set_session_engine_id("temp-compact-200k")
            sm.save_context_stats({"promptTokenCount": 160_000, "totalTokenCount": 160_000})

            self.assertEqual(EchoCompactionEngine.resolve_max_context_tokens(uid, cid), 200_000)
            prep = await EchoCompactionEngine.prepare_compaction_context(uid, cid, trigger_pct=0.75)
            self.assertTrue(prep["eligible"])
            self.assertEqual(prep["trigger_tokens"], 150_000)

            interleaved: list[dict[str, Any]] = []
            for i in range(1, 5):
                interleaved.append({"role": "user", "content": f"U{i} " + ("x" * 4000), "id": f"u{i}", "timestamp": i * 2})
                interleaved.append({"role": "assistant", "content": f"A{i} " + ("y" * 4000), "id": f"a{i}", "timestamp": i * 2 + 1})

            with patch.object(EchoCompactionEngine, "_broadcast_compaction_status", AsyncMock()):
                res = await EchoCompactionEngine.execute_compaction(
                    uid, cid, interleaved, target_context_pct=0.20, min_turns_required=2
                )
            self.assertTrue(res.get("ok"), res)
        finally:
            with engines._REGISTRY_LOCK:
                engines._ENGINE_SPECS.pop("temp-compact-200k", None)
                engines._ENGINE_CLASSES.pop("temp-compact-200k", None)
                engines._ENGINE_INSTANCES.pop("temp-compact-200k", None)

    async def test_t8_filters_and_gauge_polymorphic(self) -> None:
        import build_environment_domain
        import conversation_rag_filter
        import context_gauge_filter
        from echo_state_manager import EchoStateManager
        from echo_ui import EchoUI

        uid, cid = "u_t8", "c_t8"
        bed = build_environment_domain.Filter()
        await bed.inlet({"chat_id": cid, "echo_engine_id": "gemini-aistudio"}, __user__={"id": uid}, __metadata__={"chat_id": cid})
        sm = EchoStateManager(user_id=uid, chat_id=cid)
        self.assertEqual(sm.get_session_engine_id(), "gemini-aistudio")

        await bed.inlet({"chat_id": cid, "echo_engine_id": "gemini-codeassist"}, __user__={"id": uid}, __metadata__={"chat_id": cid})
        self.assertEqual(sm.get_session_engine_id(), "gemini-aistudio")

        rag_mock = AsyncMock(return_value=(1, None))
        with patch("echo_rag.index_text_in_ephemeral_rag", rag_mock):
            cf = conversation_rag_filter.Filter()
            await cf.outlet(
                {"chat_id": cid, "messages": [{"role": "user", "content": "hi", "id": "m1"}, {"role": "assistant", "content": "ok", "id": "m2"}]},
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            await asyncio.sleep(0.05)
        self.assertTrue(rag_mock.called)

        EchoStateManager(user_id=uid).save_engine_credentials(
            "gemini-aistudio", "secret_slots", {"primary_api_key": _fake_google_key("Gauge")}, enabled=True
        )
        broadcasts: list[dict[str, Any]] = []
        wm = MagicMock()
        wm.send_to_user = AsyncMock(side_effect=lambda _u, msg: broadcasts.append(msg))
        with patch("echo_window_manager.get_window_manager", return_value=wm):
            gf = context_gauge_filter.Filter()
            await gf._render_gauge(MagicMock(chat_id=cid, user_id=uid), uid, cid, {"promptTokenCount": 100, "totalTokenCount": 100}, is_pending=False)
        wm.broadcast.assert_not_called()
        self.assertTrue(broadcasts)
        pl = broadcasts[-1]["payload"]
        self.assertEqual(pl["engine_id"], "gemini-aistudio")
        self.assertEqual(pl["quota_mode"], "usage_ledger")

        snap_tts = await EchoUI.resolve_engine_gauge_snapshot(uid, cid, "MODEL_PEITHO")
        self.assertEqual(snap_tts["quota_mode"], "unmetered")

    def test_t9_echo_core_dynamic_continuity_keys(self) -> None:
        from echo_core import ensure_gemini_parts, estimate_token_size
        from engines import get_all_continuity_part_keys

        keys = get_all_continuity_part_keys()
        self.assertIn(SIG_FIELD, keys)
        part_with_sig = {"text": "hello", SIG_FIELD: "very-long-sig-" * 20}
        part_without_sig = {"text": "hello"}

        cleaned = ensure_gemini_parts([part_with_sig])
        self.assertEqual(cleaned[0].get(SIG_FIELD), part_with_sig[SIG_FIELD])
        self.assertEqual(estimate_token_size([part_with_sig]), estimate_token_size([part_without_sig]))


TESTS_DIR = Path(__file__).resolve().parent


os.environ.setdefault("ECHO_VAULT_ENCRYPTION_KEY", "test-lot4-vault-key-32bytes-0001")


_PNG_1X1_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class _DummyEvents:
    def __init__(self) -> None:
        self.statuses: list[str] = []
        self.toasts: list[tuple[str, str]] = []

    async def status(self, msg: str, done: bool = False, **_kw: Any) -> None:
        self.statuses.append(msg)

    async def major(self, msg: str, **_kw: Any) -> None:
        self.statuses.append(msg)

    async def running(self, msg: str, **_kw: Any) -> None:
        self.statuses.append(msg)

    async def error(self, msg: str, **_kw: Any) -> None:
        self.statuses.append(msg)

    async def clear_running(self) -> None:
        pass

    async def toast(self, msg: str, level: str = "info", **_kw: Any) -> None:
        self.toasts.append((msg, level))

    async def __call__(self, evt: Any) -> None:
        pass


class TestLot4MultiEngineToolsAndLibs(unittest.IsolatedAsyncioTestCase):
    """Couverture T1-T9 du Lot 4."""

    # T1 : Cycle de vie du buffer Zéro-RAM mémoire dans engines._gemini_shared.codec
    def test_t1_shared_memory_stream_buffer_lifecycle(self) -> None:
        marker = engines.register_memory_stream(b"echo-lot4-bytes")
        self.assertTrue(marker.startswith("___ECHO_STREAM_MEM___"))
        clean_id = marker.replace("___ECHO_STREAM_MEM___", "").replace("___", "")
        self.assertIn(clean_id, gemini_codec._MEM_STREAM_BUFFERS)
        engines.release_memory_stream(marker)
        self.assertNotIn(clean_id, gemini_codec._MEM_STREAM_BUFFERS)

    # T2 : dispatch_tool_cascade (clamping, override, blocked fallback, fatal, exhausted)
    async def test_t2_dispatch_tool_cascade_behaviors(self) -> None:
        events = _DummyEvents()
        calls: list[dict[str, Any]] = []

        async def _fake_router_call(_self: Any, user_id: str, model_key: str, payload: dict, **kw: Any) -> dict:
            calls.append({"model_key": model_key, **kw})
            if len(calls) == 1:
                raise GeminiPromptBlockedError("SAFETY", "blocked")
            return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

        with (
            mock.patch("echo_core.clamp_model", return_value="MODEL_PROMETHEUS"),
            mock.patch.object(engines.EchoEngineRouter, "call", new=_fake_router_call),
        ):
            data, used, reason = await engines.dispatch_tool_cascade(
                target_model_key="MODEL_ATHENA",
                payload={"contents": [], "generationConfig": {"maxOutputTokens": 2048}},
                user_id="u1",
                events=events,
            )
        self.assertIsNotNone(data)
        self.assertEqual(used, "MODEL_APOLLO")
        self.assertIn("blocked", reason or "")
        self.assertEqual(calls[0]["gen_config_override"], {"maxOutputTokens": 2048})

        # Fail-fast sur FatalAPIError
        async def _fatal_call(*_a: Any, **_kw: Any) -> dict:
            raise FatalAPIError("HTTP 400 invalid")

        with (
            mock.patch("echo_core.clamp_model", return_value="MODEL_APOLLO"),
            mock.patch.object(engines.EchoEngineRouter, "call", new=_fatal_call),
        ):
            with self.assertRaises(FatalAPIError):
                await engines.dispatch_tool_cascade(
                    target_model_key="MODEL_APOLLO", payload={"contents": []}, user_id="u1", events=events,
                )

        # Cascade épuisée -> (None, None, "... (cascade exhausted)")
        async def _err_call(*_a: Any, **_kw: Any) -> dict:
            raise RuntimeError("boom")

        with (
            mock.patch("echo_core.clamp_model", return_value="MODEL_ZEPHYR"),
            mock.patch.object(engines.EchoEngineRouter, "call", new=_err_call),
        ):
            data2, used2, reason2 = await engines.dispatch_tool_cascade(
                target_model_key="MODEL_ZEPHYR", payload={"contents": []}, user_id="u1", events=events,
            )
        self.assertIsNone(data2)
        self.assertIsNone(used2)
        self.assertIn("cascade exhausted", reason2 or "")

    # T3 : dispatch_distillation (MODEL_DIONYSOS, thought filtering, Pydantic, fallback)
    async def test_t3_dispatch_distillation(self) -> None:
        class _Out(BaseModel):
            answer: str

        seen: list[tuple[str, int]] = []

        async def _ok_call(_self: Any, _uid: str, model_key: str, _payload: dict, **kw: Any) -> dict:
            seen.append((model_key, kw.get("lane")))
            return {
                "candidates": [{
                    "content": {
                        "parts": [
                            {"thought": True, "text": "secret thought"},
                            {"text": '{"answer": "42"}'},
                        ]
                    }
                }]
            }

        with mock.patch.object(engines.EchoEngineRouter, "call", new=_ok_call):
            res = await engines.dispatch_distillation(
                "Q?", {"id": "u1"}, {"chat_id": "c1"}, response_schema=_Out,
            )
        self.assertEqual(res, {"answer": "42"})
        self.assertEqual(seen[0], (echo_constants.MODEL_DIONYSOS, LANE_BACKGROUND))

        async def _bad_call(*_a: Any, **_kw: Any) -> dict:
            raise RuntimeError("network down")

        with mock.patch.object(engines.EchoEngineRouter, "call", new=_bad_call):
            self.assertEqual(await engines.dispatch_distillation("Q?", is_json=True), {})
            self.assertEqual(await engines.dispatch_distillation("Q?", is_json=False), "")

    # T4 : EchoStateManager save_thread_step / get_thread_history avec engine_id explicite
    def test_t4_state_manager_explicit_engine_id_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = echo_state_manager.EchoStateManager(user_id="u_t4", chat_id="c_t4", db_root_dir=tmp)
            os.makedirs(os.path.dirname(mgr.db_path), exist_ok=True)
            echo_db_schema.ensure_db(mgr.db_path, echo_db_schema.DB_KIND_SESSION)
            mgr.set_session_engine_id("gemini-codeassist")

            parts_step = [
                {"text": "hello", "thoughtSignature": "sig_text_0"},
                {"inlineData": {"mimeType": "image/png", "data": "AA=="}, "thoughtSignature": "sig_img_1"},
            ]
            mgr.save_thread_step("sub_img_1", "c_t4", "image_gen", 0, "model", parts_step, engine_id="gemini-aistudio")

            # Le moteur de session reste gemini-codeassist
            self.assertEqual(mgr.get_session_engine_id(), "gemini-codeassist")

            # cognitive_threads ne contient aucune thoughtSignature
            sess_db = Path(tmp) / "u_t4" / "chats" / "c_t4" / "session.db"
            with contextlib.closing(sqlite3.connect(str(sess_db))) as conn:
                row = conn.execute("SELECT content_json FROM cognitive_threads WHERE sub_sid='sub_img_1'").fetchone()
            self.assertIsNotNone(row)
            self.assertNotIn("thoughtSignature", row[0])

            # engine-gemini-aistudio.db persiste et réhydrate les signatures multi-parts
            eng_db = Path(tmp) / "u_t4" / "chats" / "c_t4" / "engine-gemini-aistudio.db"
            self.assertTrue(eng_db.is_file())
            hist = mgr.get_thread_history("sub_img_1", engine_id="gemini-aistudio")
            self.assertEqual(hist[0]["parts"][0]["thoughtSignature"], "sig_text_0")
            self.assertEqual(hist[0]["parts"][1]["thoughtSignature"], "sig_img_1")

            mgr.delete_thread("sub_img_1")
            self.assertEqual(mgr.get_thread_history("sub_img_1", engine_id="gemini-aistudio"), [])

    # T5 : universal_visual_generator.generate_image sur MODEL_HEPHAESTUS + Git + subagent_meta
    async def test_t5_visual_generator_hephaestus_binding_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = echo_state_manager.EchoStateManager(user_id="u_t5", chat_id="c_t5", db_root_dir=tmp)
            os.makedirs(os.path.dirname(mgr.db_path), exist_ok=True)
            echo_db_schema.ensure_db(mgr.db_path, echo_db_schema.DB_KIND_SESSION)
            events = _DummyEvents()
            fake_engine = types.SimpleNamespace(spec=types.SimpleNamespace(engine_id="gemini-aistudio"))
            fake_spec = ModelSpec(id="gemini-nano-banana-3", label="Nano Banana 3", roles=("image_gen",), modalities=("text", "image"))
            dispatched: list[dict[str, Any]] = []

            async def _fake_dispatch(**kw: Any) -> dict:
                dispatched.append(kw)
                return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": _PNG_1X1_B64}}]}}]}

            tools = uvg.Tools()
            with (
                mock.patch.object(uvg, "EchoStateManager", return_value=mgr),
                mock.patch.object(uvg.EchoEngineRouter, "resolve_binding", return_value=(fake_engine, fake_spec, {})),
                mock.patch.object(uvg, "dispatch_engine_call", new=_fake_dispatch),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", tmp),
                mock.patch.object(echo_codex_git, "ECHO_USERS_ROOT", tmp),
                mock.patch.object(uvg, "save_embed_binary_asset", return_value="/echo/v1/assets/test.png"),
                mock.patch.object(uvg.EchoUI, "image_viewer", return_value="<html>ok</html>"),
            ):
                res = await tools.generate_image(
                    prompt="Un diagramme propre",
                    filename_no_ext="diagram_test",
                    review=False,
                    __user__={"id": "u_t5"},
                    __metadata__={"chat_id": "c_t5"},
                    __event_emitter__=events,
                )
            self.assertIsInstance(res, tuple)
            self.assertEqual(dispatched[0]["logical_model_key"], echo_constants.MODEL_HEPHAESTUS)
            self.assertEqual(dispatched[0]["lane"], LANE_INTERACTIVE)
            sid = res[1]["status"]["sub_sid"]
            meta = echo_subagent_hub.get_subagent_meta(mgr, sid)
            self.assertEqual(meta["backend_engine_id"], "gemini-aistudio")
            self.assertEqual(meta["model_key"], echo_constants.MODEL_HEPHAESTUS)
            res_rec = mgr.get_resource(sid)
            self.assertEqual(res_rec["author_model"], echo_constants.MODEL_HEPHAESTUS)
            self.assertTrue((Path(tmp) / "u_t5" / "chats" / "c_t5" / "codex" / "generated" / "diagram_test.png").is_file())

    # T6 : echo_maps_tool souverain (zéro dépendance LLM / EchoEngineRouter)
    async def test_t6_maps_sovereign_no_engine_router(self) -> None:
        self.assertFalse(hasattr(emt, "EchoEngineRouter"))
        self.assertFalse(hasattr(emt, "dispatch_tool_cascade"))
        self.assertFalse(hasattr(emt, "EchoGeminiClient"))
        src = (TOOLS_DIR / "echo_maps_tool.py").read_text(encoding="utf-8")
        self.assertNotIn("native_maps", src)

        tools = emt.Tools()
        events = _DummyEvents()

        # Mode markers custom reste fonctionnel sans LLM
        res_custom = await tools.search_show_maps(
            markers=[{"lat": 48.8584, "lng": 2.2945, "label": "Eiffel"}],
            __user__={"id": "u1"}, __metadata__={"chat_id": "c1"}, __event_emitter__=events,
        )
        self.assertIsInstance(res_custom, tuple)
        self.assertEqual(res_custom[1]["status"]["status"], "success")
        self.assertEqual(res_custom[1]["status"]["mode"], "custom_map")

        # Mode query fonctionne sans appel LLM (mocks locaux de recherche et Overpass)
        fake_places = [
            {
                "title": "Tour Eiffel",
                "address": "Champ de Mars, Paris",
                "latitude": 48.8584,
                "longitude": 2.2945,
                "url": "https://www.openstreetmap.org/way/5013364",
                "engine": "openstreetmap",
                "osm": {"type": "way", "id": 5013364},
            }
        ]
        with (
            mock.patch.object(tools, "_search_places", new=mock.AsyncMock(return_value=fake_places)),
            mock.patch.object(tools, "_enrich_overpass_tags", new=mock.AsyncMock(return_value=fake_places)),
        ):
            res_ok = await tools.search_show_maps(
                query="Tour Eiffel", __user__={"id": "u1"}, __metadata__={"chat_id": "c1"}, __event_emitter__=events,
            )
        self.assertIsInstance(res_ok, tuple)
        self.assertEqual(res_ok[1]["status"]["status"], "success")
        self.assertEqual(res_ok[1]["status"]["mode"], "place")
        self.assertIn("Tour Eiffel", res_ok[1]["text"])

    # T7 : memory_and_rag_tool délègue à echo_rag (0 EchoGeminiClient)
    async def test_t7_memory_tool_uses_echo_rag(self) -> None:
        self.assertFalse(hasattr(mrt, "EchoGeminiClient"))
        self.assertIs(mrt.echo_rag, echo_rag)
        fake_resp = types.SimpleNamespace(status_code=200, json=lambda: {"result": {"points": []}})
        fake_client = mock.AsyncMock()
        fake_client.post = mock.AsyncMock(return_value=fake_resp)
        with (
            mock.patch.object(mrt, "get_internal_http_client", return_value=fake_client),
            mock.patch.object(mrt.echo_rag, "ensure_meta_artifacts_collection", new=mock.AsyncMock(return_value=(True, ""))) as m_ens,
            mock.patch.object(mrt.echo_rag, "generate_embedding", new=mock.AsyncMock(return_value=[0.1, 0.2])) as m_emb,
        ):
            await mrt.Tools().search_meta_artifacts(
                query="préférences", __user__={"id": "u1"}, __metadata__={"chat_id": "c1"}, __event_emitter__=_DummyEvents(),
            )
        m_ens.assert_awaited_once()
        m_emb.assert_awaited_once()

    # T8 : Satellites (echo_ingestion, echo_session_resume, echo_desktop_lib)
    async def test_t8_satellite_libs_routing_and_lanes(self) -> None:
        # 8a. echo_desktop_lib.observe_desktop_clip -> LANE_SUBAGENT
        seen_desktop: list[dict[str, Any]] = []

        async def _fake_desktop_dispatch(**kw: Any) -> dict:
            seen_desktop.append(kw)
            return {"candidates": [{"content": {"parts": [{"text": "écran ok"}]}}]}

        with mock.patch.object(engines, "dispatch_engine_call", new=_fake_desktop_dispatch):
            obs = await echo_desktop_lib.observe_desktop_clip(
                video_bytes=b"\x00\x01", query="Analyse", user_id="u1", chat_id="c1",
            )
        self.assertTrue(obs["ok"])
        self.assertEqual(seen_desktop[0]["lane"], LANE_SUBAGENT)

        # 8b. echo_session_resume -> dispatch_distillation(MODEL_DIONYSOS, lane=LANE_INTERACTIVE)
        seen_resume: list[dict[str, Any]] = []

        async def _fake_resume_distill(*_a: Any, **kw: Any) -> str:
            seen_resume.append(kw)
            return "Résumé ok"

        fake_old_chat = types.SimpleNamespace(
            id="old_c", user_id="u1", title="Old",
            chat={"history": {"currentId": "m1", "messages": {"m1": {"id": "m1", "parentId": None, "role": "user", "content": "hi"}}}},
        )
        fake_new_chat = types.SimpleNamespace(id="new_c")
        fake_chats = types.SimpleNamespace(
            get_chat_by_id=lambda _cid: fake_old_chat,
            insert_new_chat=lambda uid, form: fake_new_chat,
        )
        fake_chat_form = lambda **kw: types.SimpleNamespace(**kw)  # noqa: E731
        with (
            mock.patch.object(echo_session_resume, "Chats", fake_chats),
            mock.patch.object(echo_session_resume, "ChatForm", fake_chat_form),
            mock.patch.object(echo_session_resume, "sync_resumed_session"),
            mock.patch.object(echo_session_resume, "duplicate_session_rag", new=mock.AsyncMock(return_value=types.SimpleNamespace(cloned=0, eligible=0, scanned=0, failed=0, complete=True, error=None))),
            mock.patch.object(echo_session_resume, "dispatch_distillation", new=_fake_resume_distill),
            mock.patch.object(echo_session_resume, "get_echo_session_path", return_value=tempfile.gettempdir()),
        ):
            res_resume = await echo_session_resume.resume_chat_in_new_session(user_id="u1", old_chat_id="old_c")
        self.assertEqual(res_resume["new_chat_id"], "new_c")
        self.assertEqual(seen_resume[0]["target_model"], echo_constants.MODEL_DIONYSOS)
        self.assertEqual(seen_resume[0]["lane"], LANE_INTERACTIVE)

        # 8c. echo_ingestion._index_and_summarize_streamed -> EchoEngineRouter.stream(MODEL_DIONYSOS, LANE_BACKGROUND)
        seen_ingest: list[tuple[str, int]] = []

        async def _fake_stream(_self: Any, _uid: str, model_key: str, _payload: dict, **kw: Any):
            seen_ingest.append((model_key, kw.get("lane")))
            yield {"candidates": [{"content": {"parts": [{"text": "chunk"}]}}]}

        with (
            mock.patch.object(echo_ingestion.EchoEngineRouter, "stream", new=_fake_stream),
            mock.patch.object(echo_ingestion.echo_rag, "generate_embedding", new=mock.AsyncMock(return_value=[0.1])),
            mock.patch.object(echo_ingestion.echo_rag, "ensure_session_rag_collection", new=mock.AsyncMock(return_value=(True, ""))),
            mock.patch.object(echo_ingestion, "dispatch_distillation", new=mock.AsyncMock(return_value="summary")),
            mock.patch("httpx.AsyncClient.put", new=mock.AsyncMock(return_value=types.SimpleNamespace(status_code=200, text=""))),
            mock.patch("httpx.AsyncClient.post", new=mock.AsyncMock(return_value=types.SimpleNamespace(status_code=200, json=lambda: {"result": [{"payload": {"text": "chunk"}}]}))),
        ):
            pipe = echo_ingestion.EchoIngestionPipeline(valves=types.SimpleNamespace(SMART_CONTEXT_CHUNK_LIMIT=3))
            summary = await pipe._index_and_summarize_streamed(
                file_id="f1", filename="doc.pdf", mime="application/pdf", user_id="u1", chat_id="c1",
                events=_DummyEvents(), filepath=__file__, is_text=False, lang="fr",
            )
        self.assertTrue(bool(summary))
        self.assertEqual(seen_ingest[0], (echo_constants.MODEL_DIONYSOS, LANE_BACKGROUND))

    # T9 : Audit statique sur les 19/19 outils de 12-owui-tools/*.py
    def test_t9_static_audit_all_19_tools(self) -> None:
        tool_files = sorted(TOOLS_DIR.glob("*.py"))
        self.assertEqual(len(tool_files), 19)
        forbidden_tokens = ("thoughtSignature", "MODEL_IMAGE_GEN", "MODEL_DISTILLATION")
        for tf in tool_files:
            text = tf.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(tf))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("echo_gemini_client", alias.name, tf.name)
                        self.assertNotIn("echo_auth", alias.name, tf.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertNotIn("echo_gemini_client", mod, tf.name)
                    self.assertNotIn("echo_auth", mod, tf.name)
            code_tokens = [
                tok.string
                for tok in tokenize.generate_tokens(StringIO(text).readline)
                if tok.type != tokenize.COMMENT
            ]
            code_view = " ".join(code_tokens)
            for tok in forbidden_tokens:
                self.assertNotIn(tok, code_view, f"{tok} trouvé dans {tf.name}")


if __name__ == "__main__":
    unittest.main()
