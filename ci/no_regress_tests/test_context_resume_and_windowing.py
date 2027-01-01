# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires reprise contexte/orjson/EngineDbStore et fenêtrage d'historique chat."""

from __future__ import annotations

import ast
import base64
import importlib.util
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
import orjson
import json

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
FILTERS_DIR = REPO_ROOT / "11-owui-filters"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_db_schema  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from echo_ui import EchoUI  # noqa: E402
from engines import get_engine_spec  # noqa: E402
from engines._gemini_shared import codec as gemini_codec  # noqa: E402
from engines.engine_db import EngineDbStore  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_isolated_module(mod_name: str, file_path: Path, stubs: dict[str, types.ModuleType]):
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return mod


def _make_owui_wm_stubs(user_obj: Any = None) -> dict[str, types.ModuleType]:
    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    models_pkg = types.ModuleType("open_webui.models")

    http_utils_mod = types.ModuleType("echo_server.echo.http_utils")
    http_utils_mod.get_echo_verified_user = lambda: user_obj
    http_utils_mod.resolve_api_lang = lambda *_a, **_kw: "fr"
    http_utils_mod.authenticate_echo_websocket = AsyncMock(return_value=None)
    http_utils_mod.resolve_authorized_chat_owner = AsyncMock(return_value=("u1", "u1", None))

    runtime_mod = types.ModuleType("echo_server.echo.runtime")
    runtime_mod.ensure_echo_sys_path = lambda: None

    chats_mod = types.ModuleType("open_webui.models.chats")
    chats_mod.Chats = MagicMock()
    chats_mod.is_channel_chat = lambda *_a, **_kw: False

    stubs: dict[str, types.ModuleType] = {
        "open_webui": owui_pkg,
        "echo_server.echo": echo_pkg,
        "echo_server.echo.http_utils": http_utils_mod,
        "echo_server.echo.runtime": runtime_mod,
        "open_webui.models": models_pkg,
        "open_webui.models.chats": chats_mod,
    }
    if "aiohttp" not in sys.modules:
        stubs["aiohttp"] = types.ModuleType("aiohttp")
    return stubs


class _RecordingConnProxy:
    """Proxy fin autour de sqlite3.Connection pour journaliser les PRAGMAs exécutés."""

    def __init__(self, real_conn: sqlite3.Connection, sql_log: list[str]) -> None:
        self._real = real_conn
        self._sql_log = sql_log

    def execute(self, sql: str, *args: Any, **kwargs: Any):
        self._sql_log.append(str(sql))
        return self._real.execute(sql, *args, **kwargs)

    def executemany(self, sql: str, *args: Any, **kwargs: Any):
        self._sql_log.append(str(sql))
        return self._real.executemany(sql, *args, **kwargs)

    def close(self) -> None:
        self._real.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class TestEngineDbStoreAndOrjson(unittest.TestCase):
    """Couvre EngineDbStore (RO, batch KV, continuité en 1 requête) et absence import json."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.users_root = str(Path(self._tmpdir.name) / "users")
        self.spec = get_engine_spec("gemini-codeassist")
        self.store = EngineDbStore(self.spec, users_root=self.users_root)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_read_conn_delegates_readonly_without_wal_or_fk(self) -> None:
        self.store.set_kv("u1", "k1", "v1")
        path = self.store._user_path("u1")
        assert path is not None

        recorded_sql: list[str] = []
        open_calls: list[dict[str, Any]] = []
        real_open_db = echo_db_schema.open_db
        real_connect = echo_db_schema.sqlite3.connect

        def spy_connect(*args: Any, **kwargs: Any):
            conn = real_connect(*args, **kwargs)
            return _RecordingConnProxy(conn, recorded_sql)

        def spy_open_db(db_path: str, **kwargs: Any):
            open_calls.append({"path": db_path, **kwargs})
            return real_open_db(db_path, **kwargs)

        with patch.object(echo_db_schema, "open_db", side_effect=spy_open_db), \
                patch.object(echo_db_schema.sqlite3, "connect", side_effect=spy_connect):
            with self.store._read_conn(path) as conn:
                assert conn is not None
                row = conn.execute("SELECT value FROM engine_kv WHERE key = ?", ("k1",)).fetchone()
                self.assertEqual(row[0], "v1")

        self.assertEqual(len(open_calls), 1)
        self.assertTrue(open_calls[0]["readonly"])
        self.assertFalse(open_calls[0]["create"])
        upper_sql = [s.upper() for s in recorded_sql]
        self.assertFalse(any("JOURNAL_MODE" in s and "WAL" in s for s in upper_sql))
        self.assertFalse(any("FOREIGN_KEYS" in s and "ON" in s for s in upper_sql))

    def test_set_kv_many_get_kv_many_and_chunking(self) -> None:
        items = {f"key_{i:04d}": f"val_{i}" for i in range(520)}
        self.store.set_kv_many("u1", items)

        # Clés dupliquées, absentes et volume > 500 clés
        query_keys = ["key_0000", "key_0000", "missing_a", "key_0499", "key_0500", "key_0519", "missing_b"]
        query_keys.extend(f"key_{i:04d}" for i in range(520))
        res = self.store.get_kv_many("u1", query_keys)
        self.assertEqual(len(res), 520)
        self.assertEqual(res["key_0000"], "val_0")
        self.assertEqual(res["key_0500"], "val_500")
        self.assertEqual(res["key_0519"], "val_519")
        self.assertNotIn("missing_a", res)
        self.assertNotIn("missing_b", res)
        self.assertEqual(self.store.get_kv_many("u1", []), {})

    def test_get_turn_continuity_map_single_query(self) -> None:
        for i in range(6):
            self.store.save_turn_continuity("u1", "c1", f"m{i}", {"sig": f"SIG_{i}"})

        read_conn_calls = 0
        orig_read_conn = self.store._read_conn

        def spy_read_conn(path: str):
            nonlocal read_conn_calls
            read_conn_calls += 1
            return orig_read_conn(path)

        with patch.object(self.store, "_read_conn", side_effect=spy_read_conn):
            self.assertEqual(self.store.get_turn_continuity_map("u1", "c1", []), {})
            self.assertEqual(read_conn_calls, 0)

            res = self.store.get_turn_continuity_map(
                "u1", "c1", ["m0", "m2", "m2", "m5", "absent"]
            )
            self.assertEqual(read_conn_calls, 1)

        self.assertEqual(set(res.keys()), {"m0", "m2", "m5"})
        self.assertEqual(res["m0"], {"sig": "SIG_0"})
        self.assertEqual(res["m2"], {"sig": "SIG_2"})
        self.assertEqual(res["m5"], {"sig": "SIG_5"})

    def test_no_import_json_in_six_engine_modules(self) -> None:
        targets = (
            LIBS_DIR / "engines" / "engine_db.py",
            LIBS_DIR / "engines" / "_gemini_shared" / "codec.py",
            LIBS_DIR / "engines" / "gemini_codeassist" / "driver.py",
            LIBS_DIR / "engines" / "gemini_aistudio" / "driver.py",
            LIBS_DIR / "engines" / "gemini_codeassist" / "auth.py",
            LIBS_DIR / "engines" / "helpers.py",
        )
        for file_path in targets:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(file_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(
                            alias.name, "json", f"import json interdit dans {file_path}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(
                        node.module, "json", f"from json import ... interdit dans {file_path}"
                    )


class TestZeroRamPayload(unittest.IsolatedAsyncioTestCase):
    """Couvre prepare_zero_ram_payload et la rétrocompatibilité de prepare_zero_ram_content."""

    async def test_nominal_single_orjson_dumps(self) -> None:
        payload = {"contents": [{"role": "user", "parts": [{"text": "bonjour"}]}]}
        orig_dumps = gemini_codec.orjson.dumps
        with patch.object(gemini_codec.orjson, "dumps", wraps=orig_dumps) as spy_dumps:
            gen, content_length, raw_bytes = gemini_codec.prepare_zero_ram_payload(payload)
            self.assertEqual(spy_dumps.call_count, 1)

        self.assertIsNone(gen)
        self.assertIsNone(content_length)
        self.assertIsInstance(raw_bytes, bytes)
        assert raw_bytes is not None
        self.assertEqual(orjson.loads(raw_bytes), payload)

    async def test_mem_stream_and_release(self) -> None:
        raw_blob = b"\x00\x01\x02ECHO_MEM_PAYLOAD" * 10
        marker = gemini_codec.register_memory_stream(raw_blob)
        try:
            payload = {"inlineData": {"mimeType": "application/octet-stream", "data": marker}}
            gen, content_length, raw_bytes = gemini_codec.prepare_zero_ram_payload(payload)
            self.assertIsNotNone(gen)
            self.assertIsNotNone(content_length)
            self.assertIsNone(raw_bytes)
            assert gen is not None and content_length is not None
            chunks = [chunk async for chunk in gen]
            body = b"".join(chunks)
            self.assertEqual(len(body), int(content_length))
            decoded = orjson.loads(body)
            self.assertEqual(base64.b64decode(decoded["inlineData"]["data"]), raw_blob)
        finally:
            gemini_codec.release_memory_stream(marker)

        with self.assertRaises(ValueError):
            gemini_codec.prepare_zero_ram_payload({"inlineData": {"data": marker}})

    async def test_file_stream(self) -> None:
        raw_blob = b"ECHO_FILE_STREAM_DATA_" * 15
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            fpath = os.path.join(tmpdir, "blob.bin")
            with open(fpath, "wb") as f:
                f.write(raw_blob)
            marker = f"___ECHO_STREAM_FILE___{fpath}___"
            payload = {"inlineData": {"mimeType": "application/octet-stream", "data": marker}}
            gen, content_length, raw_bytes = gemini_codec.prepare_zero_ram_payload(payload)
            self.assertIsNotNone(gen)
            self.assertIsNotNone(content_length)
            self.assertIsNone(raw_bytes)
            assert gen is not None and content_length is not None
            chunks = [chunk async for chunk in gen]
            body = b"".join(chunks)
            self.assertEqual(len(body), int(content_length))
            decoded = orjson.loads(body)
            self.assertEqual(base64.b64decode(decoded["inlineData"]["data"]), raw_blob)

    async def test_prepare_zero_ram_content_backcompat(self) -> None:
        nom = gemini_codec.prepare_zero_ram_content({"hello": "world"})
        self.assertEqual(nom, (None, None))

        raw_blob = b"abc123"
        marker = gemini_codec.register_memory_stream(raw_blob)
        try:
            res = gemini_codec.prepare_zero_ram_content({"inlineData": {"data": marker}})
            self.assertEqual(len(res), 2)
            gen, cl = res
            self.assertIsNotNone(gen)
            self.assertIsNotNone(cl)
            assert gen is not None and cl is not None
            body = b"".join([c async for c in gen])
            self.assertEqual(len(body), int(cl))
        finally:
            gemini_codec.release_memory_stream(marker)


class TestEchoStateManagerBatchAndSeal(unittest.TestCase):
    """Couvre le batching de continuité et la mémoïsation du scellement moteur dans EchoStateManager."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.users_root = str(Path(self._tmpdir.name) / "users")
        self.user_id = "u_perf"
        self.chat_id = "c_perf"
        self.sm = EchoStateManager(self.user_id, self.chat_id, db_root_dir=self.users_root)
        echo_db_schema.ensure_db(self.sm.db_path, echo_db_schema.DB_KIND_SESSION)
        self.sm.set_session_engine_id("gemini-codeassist")

        # 6 messages : 3 user + 3 assistant avec continuité de signature
        parent: str | None = None
        for idx in range(1, 4):
            u_id = f"u_{idx}"
            a_id = f"a_{idx}"
            self.sm.save_message_shadow(
                u_id, self.chat_id, "user", [{"text": f"question {idx}"}], parent_id=parent
            )
            self.sm.save_message_shadow(
                a_id,
                self.chat_id,
                "assistant",
                [{"text": f"reponse {idx}", "thoughtSignature": f"SIG_TURN_{idx}"}],
                parent_id=u_id,
            )
            parent = a_id

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_lineage_and_active_branch_single_batch_continuity_call(self) -> None:
        orig_get_map = EngineDbStore.get_turn_continuity_map

        with patch.object(EngineDbStore, "get_turn_continuity_map", autospec=True, side_effect=orig_get_map) as spy_map:
            lineage = self.sm.get_shadow_branch_lineage("a_3")
            self.assertEqual(spy_map.call_count, 1)

        self.assertEqual(len(lineage), 6)
        for idx in range(1, 4):
            node = next(n for n in lineage if n["message_id"] == f"a_{idx}")
            self.assertEqual(node["parts"][0].get("thoughtSignature"), f"SIG_TURN_{idx}")
            self.assertNotIn("thoughtSignature", node["full_parts_json"])
            self.assertNotIn(f"SIG_TURN_{idx}", node["full_parts_json"])

        ordered_ids = ["u_1", "a_1", "u_2", "a_2", "u_3", "a_3"]
        with patch.object(EngineDbStore, "get_turn_continuity_map", autospec=True, side_effect=orig_get_map) as spy_map:
            shadows = self.sm.get_active_branch_shadows(active_message_ids=ordered_ids)
            self.assertEqual(spy_map.call_count, 1)

        self.assertEqual(len(shadows), 6)
        for idx in range(1, 4):
            item = next(s for s in shadows if s["message_id"] == f"a_{idx}")
            self.assertEqual(item["parts"][0].get("thoughtSignature"), f"SIG_TURN_{idx}")

    def test_set_session_engine_id_skips_write_tx_when_already_sealed(self) -> None:
        # Nouvelle instance sans cache chaud : vérifie via RO puis mémoïse, sans _write_tx
        fresh_sm = EchoStateManager(self.user_id, self.chat_id, db_root_dir=self.users_root)
        with patch.object(fresh_sm, "_write_tx", side_effect=AssertionError("_write_tx ne doit pas être appelé")):
            eid_cold = fresh_sm.set_session_engine_id("gemini-codeassist", only_if_unset=True)
        self.assertEqual(eid_cold, "gemini-codeassist")

        # Cache désormais chaud : ni _write_tx ni _get_connection ne doivent être appelés
        with patch.object(fresh_sm, "_write_tx", side_effect=AssertionError("_write_tx ne doit pas être appelé")), \
                patch.object(fresh_sm, "_get_connection", side_effect=AssertionError("_get_connection ne doit pas être appelé")):
            eid_warm = fresh_sm.set_session_engine_id("gemini-codeassist", only_if_unset=True)
        self.assertEqual(eid_warm, "gemini-codeassist")


class TestGaugeFilterAndWmSnapshot(unittest.IsolatedAsyncioTestCase):
    """Couvre inlet non bloquant, garde outlet à 0.0 et wm_get_chat_snapshot(refresh=False)."""

    async def test_inlet_no_sync_http_and_schedules_bg(self) -> None:
        cg_mod = _load_isolated_module(
            "test_context_gauge_filter_mod", FILTERS_DIR / "context_gauge_filter.py", {}
        )
        flt = cg_mod.Filter()

        fake_snap = {
            "engine_id": "gemini-codeassist",
            "engine_label": "Gemini Code Assist",
            "quota_mode": "windows_5h_weekly",
            "max_tokens": 1048576,
            "quota_5h_fraction": 0.75,
            "quota_weekly_fraction": 0.50,
            "quota_payload": {},
        }
        fake_sm = MagicMock()
        fake_sm.get_last_context_stats.return_value = None
        fake_sm.get_previous_context_stats.return_value = None
        fake_sm.get_last_active_model.return_value = "MODEL_APOLLO"

        body = {"chat_id": "c1", "messages": [{"role": "user", "content": "hi"}], "metadata": {"chat_id": "c1"}}

        with patch.object(cg_mod, "EchoStateManager", return_value=fake_sm), \
                patch.object(cg_mod, "extract_closure_context", return_value={"user_id": "u1", "chat_id": "c1"}), \
                patch.object(
                    EchoUI,
                    "resolve_engine_gauge_snapshot",
                    new=AsyncMock(side_effect=AssertionError("resolve_engine_gauge_snapshot interdit dans inlet")),
                ), \
                patch.object(EchoUI, "resolve_engine_gauge_snapshot_sync", return_value=fake_snap) as spy_sync, \
                patch.object(EchoUI, "schedule_engine_quota_refresh_background", return_value=True) as spy_bg, \
                patch.object(EchoUI, "deploy_context_gauge", new=AsyncMock()):
            await flt.inlet(body, __user__={"id": "u1"}, __metadata__={"chat_id": "c1"}, __event_emitter__=AsyncMock())

        self.assertEqual(spy_sync.call_count, 1)
        self.assertEqual(spy_bg.call_count, 1)
        fake_sm.init_session_context_baseline.assert_called_once_with(
            quota_5h_fraction=0.75, quota_weekly_fraction=0.50
        )

    async def test_outlet_zero_fraction_no_forced_refresh(self) -> None:
        cg_mod = _load_isolated_module(
            "test_context_gauge_filter_outlet_mod", FILTERS_DIR / "context_gauge_filter.py", {}
        )
        flt = cg_mod.Filter()

        zero_snap = {
            "engine_id": "gemini-codeassist",
            "engine_label": "Gemini Code Assist",
            "quota_mode": "windows_5h_weekly",
            "max_tokens": 1048576,
            "quota_5h_fraction": 0.0,
            "quota_weekly_fraction": 0.25,
            "quota_payload": {},
        }
        fake_sm = MagicMock()
        fake_sm.get_last_context_stats.return_value = {
            "totalTokenCount": 100,
            "promptTokenCount": 80,
            "candidatesTokenCount": 20,
            "cachedContentTokenCount": 0,
        }
        fake_sm.get_previous_context_stats.return_value = None
        fake_sm.get_last_active_model.return_value = "MODEL_APOLLO"

        body = {"chat_id": "c1", "messages": [], "metadata": {"chat_id": "c1"}}

        with patch.object(cg_mod, "EchoStateManager", return_value=fake_sm), \
                patch.object(cg_mod, "extract_closure_context", return_value={"user_id": "u1", "chat_id": "c1"}), \
                patch.object(
                    EchoUI,
                    "resolve_engine_gauge_snapshot",
                    new=AsyncMock(return_value=zero_snap),
                ) as spy_async, \
                patch.object(EchoUI, "deploy_context_gauge", new=AsyncMock()):
            await flt.outlet(body, __user__={"id": "u1"}, __metadata__={"chat_id": "c1"}, __event_emitter__=AsyncMock())

        self.assertEqual(spy_async.call_count, 1)
        self.assertEqual(spy_async.call_args.kwargs.get("force_refresh"), False)

    async def test_wm_get_chat_snapshot_no_refresh_schedules_bg(self) -> None:
        user_obj = SimpleNamespace(id="u1")
        wm_path = BACKEND_DIR / "echo_server" / "echo" / "routers" / "wm.py"
        wm_mod = _load_isolated_module("test_wm_router_perf_mod", wm_path, _make_owui_wm_stubs(user_obj))

        fake_wm = MagicMock()
        fake_wm._resolve_owner_uid.return_value = "u1"
        fake_wm.reconcile_canvas_frames = AsyncMock()
        fake_wm.get_chat_snapshot.return_value = {"chat_id": "c1", "context_stats": {}}

        with patch.object(wm_mod, "get_window_manager", return_value=fake_wm), \
                patch.object(
                    wm_mod, "resolve_authorized_chat_owner", new=AsyncMock(return_value=("u1", "u1", None))
                ), \
                patch.object(
                    wm_mod.EchoUI,
                    "resolve_engine_gauge_snapshot",
                    new=AsyncMock(side_effect=AssertionError("refresh bloquant interdit quand refresh=False")),
                ), \
                patch.object(
                    wm_mod.EchoUI,
                    "schedule_engine_quota_refresh_background",
                    return_value=True,
                ) as spy_bg:
            resp = await wm_mod.wm_get_chat_snapshot("c1", refresh=False, request=None, user=user_obj)

        self.assertEqual(resp.status_code, 200)
        spy_bg.assert_called_once_with("u1", "c1")


_MOD_PATH = BACKEND_DIR / "echo_server" / "echo" / "chat_windowing.py"


_SPEC = importlib.util.spec_from_file_location("echo_chat_windowing", _MOD_PATH)


assert _SPEC and _SPEC.loader


chat_windowing = importlib.util.module_from_spec(_SPEC)


_SPEC.loader.exec_module(chat_windowing)


def _make_linear_messages(count: int) -> dict[str, dict]:
    msgs: dict[str, dict] = {}
    prev_id: str | None = None
    for idx in range(count):
        mid = f"m{idx}"
        role = "user" if idx % 2 == 0 else "assistant"
        msg: dict = {
            "id": mid,
            "parentId": prev_id,
            "childrenIds": [f"m{idx + 1}"] if idx + 1 < count else [],
            "role": role,
            "timestamp": 1000 + idx,
            "content": f"Message {idx}",
            "done": True,
        }
        if role == "assistant":
            heavy_reason = "R" * 700
            heavy_tool = "T" * 700
            heavy_args = "A" * 700
            msg["content"] = (
                f'<details type="reasoning" done="true"><summary>Thought</summary>\n{heavy_reason}\n</details>\n'
                f'<details type="tool_calls" arguments="{heavy_args}" done="true">'
                f"<summary>Tool</summary>\n{heavy_tool}\n</details>\n"
                f"Visible answer {idx}."
            )
            msg["output"] = [
                {
                    "type": "reasoning",
                    "id": f"rs_{idx}",
                    "summary": [{"type": "summary_text", "text": heavy_reason}],
                    "content": [{"type": "output_text", "text": heavy_reason}],
                },
                {
                    "type": "function_call",
                    "id": f"fc_{idx}",
                    "call_id": f"call_{idx}",
                    "name": "bash",
                    "status": "completed",
                    "arguments": heavy_args,
                },
                {
                    "type": "function_call_output",
                    "id": f"fco_{idx}",
                    "call_id": f"call_{idx}",
                    "name": "bash",
                    "status": "completed",
                    "output": [
                        {"type": "input_text", "text": "O" * 700},
                        {"type": "input_image", "image_url": "/api/v1/files/img-1/content"},
                    ],
                },
            ]
        msgs[mid] = msg
        prev_id = mid
    return msgs


class TestEchoChatWindowing(unittest.TestCase):
    def test_build_tree_index_and_extract_branch_ids(self) -> None:
        msgs = {
            "m0": {"id": "m0", "parentId": None, "childrenIds": ["m1", "m2"], "role": "user", "timestamp": 1},
            "m1": {"id": "m1", "parentId": "m0", "childrenIds": [], "role": "assistant", "timestamp": 2},
            "m2": {"id": "m2", "parentId": "m0", "childrenIds": ["m3"], "role": "assistant", "timestamp": 3},
            "m3": {"id": "m3", "parentId": "m2", "childrenIds": [], "role": "user", "timestamp": 4},
        }
        idx = chat_windowing.build_tree_index(msgs)
        self.assertEqual(set(idx.keys()), {"m0", "m1", "m2", "m3"})
        self.assertEqual(idx["m0"]["childrenIds"], ["m1", "m2"])
        self.assertEqual(chat_windowing.extract_branch_ids(msgs, "m3"), ["m0", "m2", "m3"])

        # Anti-cycle guard
        cyclic = {
            "a": {"id": "a", "parentId": "b", "childrenIds": ["b"], "role": "user", "timestamp": 1},
            "b": {"id": "b", "parentId": "a", "childrenIds": ["a"], "role": "assistant", "timestamp": 2},
        }
        self.assertEqual(chat_windowing.extract_branch_ids(cyclic, "b"), ["a", "b"])

    def test_strip_heavy_message_details_preserves_list_schemas_and_images(self) -> None:
        msgs = _make_linear_messages(4)
        user_msg = msgs["m0"]
        self.assertIs(chat_windowing.strip_heavy_message_details(user_msg), user_msg)

        streaming_msg = {**msgs["m1"], "done": False}
        self.assertIs(chat_windowing.strip_heavy_message_details(streaming_msg), streaming_msg)

        stripped = chat_windowing.strip_heavy_message_details(msgs["m1"])
        self.assertTrue(stripped.get("_echoLazyDetails"))
        self.assertIn("Visible answer 1.", stripped["content"])
        self.assertIn('<details type="reasoning" done="true"><summary>Thought</summary>', stripped["content"])
        self.assertIn('arguments="<!-- echo-lazy -->"', stripped["content"])
        self.assertIn("<!-- echo-lazy -->", stripped["content"])
        self.assertNotIn("R" * 100, stripped["content"])
        self.assertNotIn("T" * 100, stripped["content"])
        self.assertNotIn("A" * 100, stripped["content"])

        # Reasoning preserves list[dict] for both summary and content
        self.assertEqual(
            stripped["output"][0]["summary"],
            [{"type": "summary_text", "text": "<!-- echo-lazy -->"}],
        )
        self.assertEqual(
            stripped["output"][0]["content"],
            [{"type": "output_text", "text": "<!-- echo-lazy -->"}],
        )

        # Function call & output preserve metadata, list[dict] structure, and input_image parts
        self.assertEqual(stripped["output"][1]["type"], "function_call")
        self.assertEqual(stripped["output"][1]["call_id"], "call_1")
        self.assertEqual(stripped["output"][1]["name"], "bash")
        self.assertEqual(stripped["output"][1]["arguments"], "<!-- echo-lazy -->")

        fco_out = stripped["output"][2]["output"]
        self.assertIsInstance(fco_out, list)
        self.assertEqual(
            fco_out,
            [
                {"type": "input_text", "text": "<!-- echo-lazy -->"},
                {"type": "input_image", "image_url": "/api/v1/files/img-1/content"},
            ],
        )

    def test_strip_heavy_details_nested_blocks_and_exemptions(self) -> None:
        nested_reason = (
            "Outer start\n"
            '<details><summary>Inner code note</summary>\nInner body\n</details>\n'
            + ("Z" * 700)
        )
        html_content = (
            f'<details type="reasoning" attr="a > b"><summary>Deep</summary>{nested_reason}</details>\n'
            f'<details type="tool_calls" name="display_file" arguments="{"D" * 650}">'
            f"<summary>File</summary>{'F' * 650}</details>\n"
            f'<details type="tool_calls" name="render_ui" embeds="echo-embed://abc?chat_id=1">'
            f"<summary>Embed</summary>{'E' * 650}</details>\n"
            "Final visible paragraph."
        )
        msg = {
            "id": "m_nested",
            "role": "assistant",
            "done": True,
            "content": html_content,
            "output": [
                {
                    "type": "function_call",
                    "id": "fc_disp",
                    "call_id": "call_disp",
                    "name": "display_file",
                    "status": "completed",
                    "arguments": json.dumps({"path": "/tmp/" + ("x" * 650)}),
                },
                {
                    "type": "function_call_output",
                    "id": "fco_disp",
                    "call_id": "call_disp",
                    "output": [{"type": "input_text", "text": json.dumps({"path": "/tmp/" + ("y" * 650)})}],
                },
                {
                    "type": "function_call",
                    "id": "fc_emb",
                    "call_id": "call_emb",
                    "name": "render_widget",
                    "status": "completed",
                    "arguments": "W" * 650,
                },
                {
                    "type": "function_call_output",
                    "id": "fco_emb",
                    "call_id": "call_emb",
                    "output": [{"type": "input_text", "text": "echo-embed://wid_1?chat_id=c1 " + ("M" * 650)}],
                },
            ],
        }
        stripped = chat_windowing.strip_heavy_message_details(msg)
        self.assertTrue(stripped.get("_echoLazyDetails"))
        # Nested </details> did not leak trailing ZZZ... outside the reasoning block
        self.assertNotIn("Z" * 50, stripped["content"])
        self.assertIn("Final visible paragraph.", stripped["content"])
        # display_file and echo-embed:// blocks are preserved verbatim in content and output
        self.assertIn("F" * 650, stripped["content"])
        self.assertIn("E" * 650, stripped["content"])
        self.assertEqual(stripped["output"], msg["output"])

    def test_restore_lazy_message_fields_and_missing_stored_purge(self) -> None:
        msgs = _make_linear_messages(2)
        stored = msgs["m1"]
        stripped = chat_windowing.strip_heavy_message_details(stored)
        edited_lazy = {**stripped, "timestamp": 9999}
        restored = chat_windowing.restore_lazy_message_fields(stored, edited_lazy)
        self.assertNotIn("_echoLazyDetails", restored)
        self.assertEqual(restored["content"], stored["content"])
        self.assertEqual(restored["output"], stored["output"])
        self.assertEqual(restored["timestamp"], 9999)

        # Fallback when stored_msg lacks "output" (or is None): never leak <!-- echo-lazy -->
        partial_stored = {"id": "m1", "role": "assistant", "content": "Clean content"}
        restored_partial = chat_windowing.restore_lazy_message_fields(partial_stored, stripped)
        self.assertNotIn("_echoLazyDetails", restored_partial)
        self.assertEqual(restored_partial["content"], "Clean content")
        self.assertNotIn("<!-- echo-lazy -->", json.dumps(restored_partial))

        restored_none = chat_windowing.restore_lazy_message_fields(None, stripped)
        self.assertNotIn("_echoLazyDetails", restored_none)
        self.assertNotIn("<!-- echo-lazy -->", json.dumps(restored_none))

    def test_build_windowed_chat_payload_without_db_creates_no_phantom_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_db = os.path.join(tmpdir, "nonexistent", "session.db")
            msgs = _make_linear_messages(14)
            payload = {
                "id": "chat-1",
                "user_id": "user-1",
                "chat": {
                    "messages": list(msgs.values()),
                    "history": {"messages": msgs, "currentId": "m13"},
                },
            }
            with patch.object(chat_windowing, "get_echo_db_path", return_value=missing_db):
                out = chat_windowing.build_windowed_chat_payload(
                    payload, user_id="user-1", chat_id="chat-1", limit=10
                )

            self.assertFalse(os.path.exists(missing_db))
            self.assertNotIn("messages", out["chat"])
            loaded = out["chat"]["history"]["messages"]
            self.assertEqual(len(loaded), 10)
            self.assertEqual(out["window_meta"]["has_older"], True)
            self.assertEqual(out["window_meta"]["oldest_loaded_id"], "m4")
            self.assertEqual(out["window_meta"]["total_branch_messages"], 14)
            self.assertEqual(out["window_meta"]["loaded_branch_messages"], 10)
            # Last ECHO_CHAT_EAGER_DETAILS_TAIL (8) messages [m6..m13] remain unstripped, m5 is stripped
            self.assertTrue(loaded["m5"].get("_echoLazyDetails"))
            self.assertNotIn("_echoLazyDetails", loaded["m7"])
            self.assertNotIn("_echoLazyDetails", loaded["m13"])

    def test_legacy_messages_list_and_orphan_current_id_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_db = os.path.join(tmpdir, "nonexistent", "session.db")
            legacy_list = [
                {"id": "u0", "role": "user", "content": "Hello", "timestamp": 100},
                {"id": "a1", "role": "assistant", "content": "Hi there", "timestamp": 200, "done": True},
            ]
            legacy_payload = {
                "id": "chat-legacy",
                "user_id": "user-1",
                "chat": {"history": None, "messages": legacy_list},
            }
            with patch.object(chat_windowing, "get_echo_db_path", return_value=missing_db):
                out = chat_windowing.build_windowed_chat_payload(
                    legacy_payload, user_id="user-1", chat_id="chat-legacy"
                )
            self.assertNotIn("messages", out["chat"])
            self.assertEqual(out["chat"]["history"]["currentId"], "a1")
            self.assertEqual(set(out["chat"]["history"]["messages"].keys()), {"u0", "a1"})

            # Orphan currentId falls back to message with max timestamp
            msgs = _make_linear_messages(4)
            orphan_payload = {
                "id": "chat-orphan",
                "user_id": "user-1",
                "current_message_id": "deleted_ghost_id",
                "chat": {"history": {"messages": msgs, "currentId": "deleted_ghost_id"}},
            }
            with patch.object(chat_windowing, "get_echo_db_path", return_value=missing_db):
                out_orphan = chat_windowing.build_windowed_chat_payload(
                    orphan_payload, user_id="user-1", chat_id="chat-orphan"
                )
            self.assertEqual(out_orphan["chat"]["history"]["currentId"], "m3")
            self.assertEqual(len(out_orphan["chat"]["history"]["messages"]), 4)

    def test_build_windowed_chat_payload_with_checkpoint_v2(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "session.db")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE echo_settings (key TEXT PRIMARY KEY, value TEXT)")
            ckpt_payload = {
                "version": 2,
                "checkpoints": [
                    {
                        "checkpoint_id": "ckpt_1",
                        "compaction_count": 1,
                        "pivot_msg_id": "m6",
                        "head_last_msg_id": "m5",
                        "created_at": 100,
                    },
                    {
                        "checkpoint_id": "ckpt_orphan",
                        "compaction_count": 2,
                        "pivot_msg_id": "missing_id",
                        "created_at": 200,
                    },
                ],
            }
            conn.execute(
                "INSERT INTO echo_settings (key, value) VALUES ('context_checkpoint', ?)",
                (json.dumps(ckpt_payload),),
            )
            conn.commit()
            conn.close()

            msgs = _make_linear_messages(16)
            payload = {
                "id": "chat-2",
                "user_id": "user-1",
                "chat": {"history": {"messages": msgs, "currentId": "m15"}},
            }
            with patch.object(chat_windowing, "get_echo_db_path", return_value=db_path):
                out = chat_windowing.build_windowed_chat_payload(
                    payload, user_id="user-1", chat_id="chat-2", limit=12
                )

            # Checkpoint at m6 (index 6) > 16 - 12 = 4 => starts at m6
            loaded = out["chat"]["history"]["messages"]
            self.assertEqual(out["window_meta"]["oldest_loaded_id"], "m6")
            self.assertEqual(len(loaded), 10)
            ckpts = out["window_meta"]["checkpoints"]
            self.assertEqual(len(ckpts), 2)
            self.assertEqual(ckpts[0]["branch_index"], 6)
            self.assertIsNone(ckpts[1]["branch_index"])

    def test_extract_older_window_slice_checkpoint_unknown_before_and_target_inclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "session.db")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE echo_settings (key TEXT PRIMARY KEY, value TEXT)")
            ckpt_payload = {
                "version": 2,
                "checkpoints": [
                    {
                        "checkpoint_id": "ckpt_early",
                        "compaction_count": 1,
                        "pivot_msg_id": "m2",
                        "created_at": 100,
                    }
                ],
            }
            conn.execute(
                "INSERT INTO echo_settings (key, value) VALUES ('context_checkpoint', ?)",
                (json.dumps(ckpt_payload),),
            )
            conn.commit()
            conn.close()

            msgs = _make_linear_messages(10)
            # Add sibling branch at m4 -> m4_alt -> m4_alt_reply -> m4_alt_a2 -> m4_alt_u3
            msgs["m4"]["childrenIds"].append("m4_alt")
            msgs["m4_alt"] = {
                "id": "m4_alt",
                "parentId": "m4",
                "childrenIds": ["m4_alt_reply"],
                "role": "assistant",
                "timestamp": 2000,
                "content": '<details type="reasoning"><summary>S</summary>' + ("X" * 700) + "</details>\nAlt reply",
                "done": True,
            }
            msgs["m4_alt_reply"] = {
                "id": "m4_alt_reply",
                "parentId": "m4_alt",
                "childrenIds": ["m4_alt_a2"],
                "role": "user",
                "timestamp": 2001,
                "content": "Follow-up",
                "done": True,
            }
            msgs["m4_alt_a2"] = {
                "id": "m4_alt_a2",
                "parentId": "m4_alt_reply",
                "childrenIds": ["m4_alt_u3"],
                "role": "assistant",
                "timestamp": 2002,
                "content": "Second alt reply",
                "done": True,
            }
            msgs["m4_alt_u3"] = {
                "id": "m4_alt_u3",
                "parentId": "m4_alt_a2",
                "childrenIds": [],
                "role": "user",
                "timestamp": 2003,
                "content": "Third follow-up",
                "done": True,
            }
            chat_dict = {"history": {"messages": msgs, "currentId": "m9"}}

            with patch.object(chat_windowing, "get_echo_db_path", return_value=db_path):
                unknown = chat_windowing.extract_older_window_slice(
                    chat_dict,
                    user_id="user-1",
                    chat_id="chat-3",
                    before_id="nonexistent_before_id",
                )
                self.assertEqual(unknown["messages"], {})
                self.assertFalse(unknown["has_older"])
                self.assertIsNone(unknown["oldest_loaded_id"])

                older = chat_windowing.extract_older_window_slice(
                    chat_dict,
                    user_id="user-1",
                    chat_id="chat-3",
                    before_id="m6",
                    to_checkpoint_id="ckpt_early",
                )
                self.assertEqual(list(older["messages"].keys()), ["m2", "m3", "m4", "m5"])
                self.assertTrue(older["has_older"])
                self.assertEqual(older["oldest_loaded_id"], "m2")

                # Small limit=2 on long sibling branch still explicitly includes target_id ("m4_alt")
                sibling = chat_windowing.extract_older_window_slice(
                    chat_dict,
                    user_id="user-1",
                    chat_id="chat-3",
                    target_id="m4_alt",
                    limit=2,
                )
                self.assertIn("m4_alt", sibling["messages"])
                self.assertIn("m4_alt_a2", sibling["messages"])
                self.assertIn("m4_alt_u3", sibling["messages"])
                self.assertTrue(sibling["has_older"])

    def test_extract_full_message_details(self) -> None:
        msgs = _make_linear_messages(3)
        msgs["m1"]["_echoLazyDetails"] = True
        details = chat_windowing.extract_full_message_details(
            {"history": {"messages": msgs}},
            ["m1", "missing_id"],
        )
        self.assertEqual(list(details.keys()), ["m1"])
        self.assertNotIn("_echoLazyDetails", details["m1"])


if __name__ == "__main__":
    unittest.main()
