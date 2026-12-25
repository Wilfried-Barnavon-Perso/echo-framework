# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires du journal unifié des appels d'outils dans cognition._read_cognition_snapshot."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any, Dict

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import asyncio
import gc
import threading
from unittest.mock import patch
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_db_schema  # noqa: E402
from echo_subagent_hub import SUBAGENT_META_PREFIX  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


import echo_paths  # noqa: E402
import echo_subagent_hub  # noqa: E402
import echo_window_manager  # noqa: E402
from echo_constants import (  # noqa: E402
    META_ARTIFACT_ALIGNMENT_PROFILE,
    META_ARTIFACT_LEARNING_HYPOTHESES,
)
from echo_db_schema import DB_KIND_SESSION, ensure_db  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from _test_stubs import load_module_with_stubs as _shared_load_module_with_stubs  # noqa: E402


def _load_module_with_stubs(
    mod_name: str,
    file_path: Path,
    stubs: Dict[str, types.ModuleType],
):
    """Charge un module Python depuis file_path en restaurant sys.modules après chargement."""
    return _shared_load_module_with_stubs(
        mod_name, file_path, stubs, include_sqlalchemy_stubs=False
    )


def _load_cognition_router_module():
    """Charge echo/routers/cognition.py avec des stubs minimaux hors conteneur Docker."""
    mod_name = "echo_test_cognition_tool_calls_router"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_default", role="user")

    async def _default_ws_auth(_websocket):
        return (types.SimpleNamespace(id="u_default", role="user"), "cid_default")

    async def _default_chat_owner(*_args, **_kwargs):
        return "u_default"

    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("open_webui.echo")
    models_pkg = types.ModuleType("open_webui.models")
    chats_stub = types.ModuleType("open_webui.models.chats")
    chats_stub.Chats = object

    http_utils_stub = types.ModuleType("open_webui.echo.http_utils")
    http_utils_stub.get_echo_verified_user = _default_user
    http_utils_stub.authenticate_echo_websocket = _default_ws_auth
    http_utils_stub.resolve_api_lang = lambda *_a, **_kw: "fr"
    http_utils_stub.resolve_authorized_chat_owner = _default_chat_owner

    runtime_stub = types.ModuleType("open_webui.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    stubs: Dict[str, types.ModuleType] = {
        "open_webui": owui_pkg,
        "open_webui.echo": echo_pkg,
        "open_webui.echo.http_utils": http_utils_stub,
        "open_webui.echo.runtime": runtime_stub,
        "open_webui.models": models_pkg,
        "open_webui.models.chats": chats_stub,
    }
    if importlib.util.find_spec("aiohttp") is None:
        stubs["aiohttp"] = types.ModuleType("aiohttp")

    return _load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "open_webui" / "echo" / "routers" / "cognition.py",
        stubs,
    )


class TestCognitionToolCallsJournal(unittest.TestCase):
    """Couvre l'unification du journal tool_calls dans _read_cognition_snapshot."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self._tmpdir.name, "session.db")
        echo_db_schema.ensure_db(self.db_path, echo_db_schema.DB_KIND_SESSION)
        self.cognition = _load_cognition_router_module()

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _insert_tool_call(
        self,
        call_id: str,
        function_name: str,
        args: Any,
        timestamp: int,
        message_id: str = "msg_1",
    ) -> None:
        args_json = json.dumps(args) if args is not None else None
        with closing(echo_db_schema.open_db(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO tool_calls "
                "(call_id, message_id, function_name, args_json, timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (call_id, message_id, function_name, args_json, timestamp),
            )
            conn.commit()

    def _insert_subagent_meta(self, sub_sid: str, meta: Dict[str, Any], updated_at: int = 100) -> None:
        with closing(echo_db_schema.open_db(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (f"{SUBAGENT_META_PREFIX}{sub_sid}", json.dumps(meta), updated_at),
            )
            conn.commit()

    def _insert_thread_step(
        self,
        sub_sid: str,
        step_index: int,
        role_id: str,
        role: str,
        content: Any,
        updated_at: int,
    ) -> None:
        raw_content = content if isinstance(content, str) else json.dumps(content)
        with closing(echo_db_schema.open_db(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO cognitive_threads "
                "(sub_sid, step_index, role_id, role, content_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sub_sid, step_index, role_id, role, raw_content, updated_at),
            )
            conn.commit()

    def test_1_orchestrator_only(self) -> None:
        """Orchestrateur seul : tool_calls renseigné, cognitive_threads vide."""
        self._insert_tool_call(
            call_id="call_orch_1",
            function_name="search_web",
            args={"q": "echo framework"},
            timestamp=1700000100,
            message_id="msg_orch_1",
        )

        snap_fr = self.cognition._read_cognition_snapshot(self.db_path, "chat_1", lang="fr")
        calls_fr = snap_fr["tool_calls"]
        self.assertEqual(len(calls_fr), 1)
        entry = calls_fr[0]
        self.assertEqual(entry["entry_id"], "orch:call_orch_1")
        self.assertEqual(entry["source"], "orchestrator")
        self.assertEqual(entry["call_id"], "call_orch_1")
        self.assertIsNone(entry["signature"])
        self.assertEqual(entry["function_name"], "search_web")
        self.assertEqual(entry["args"], {"q": "echo framework"})
        self.assertIsNone(entry["sub_sid"])
        self.assertIsNone(entry["group_id"])
        self.assertIsNone(entry["group_label"])
        self.assertEqual(entry["actor_icon"], "🧠")
        self.assertEqual(entry["actor_color"], "indigo")
        self.assertEqual(entry["actor_label"], "Orchestrateur")

        snap_en = self.cognition._read_cognition_snapshot(self.db_path, "chat_1", lang="en")
        self.assertEqual(snap_en["tool_calls"][0]["actor_label"], "Orchestrator")

    def test_2_multi_source_fusion(self) -> None:
        """Fusion multi-sources : orchestrateur, delegate, conseil et phalange."""
        self._insert_tool_call("orch_c1", "fetch_url", {"url": "https://example.test"}, 1000)

        # Sous-agent unitaire (delegate)
        unit_sid = "dlg_unit_1"
        self._insert_subagent_meta(
            unit_sid,
            {"engine": "delegate", "role_name": "Analyste SQL", "status": "completed"},
            updated_at=1010,
        )
        self._insert_thread_step(
            unit_sid,
            0,
            "analyst",
            "model",
            [{"functionCall": {"id": "fc_dlg", "name": "run_sql", "args": {"sql": "SELECT 1"}}}],
            updated_at=1010,
        )

        # Conseil (2 membres)
        ccl_a = "thread_council_demo1_juriste"
        ccl_b = "thread_council_demo1_architecte"
        self._insert_subagent_meta(
            ccl_a,
            {"engine": "council", "group_id": "ccl_demo1", "role_name": "Juriste"},
            updated_at=1020,
        )
        self._insert_subagent_meta(
            ccl_b,
            {"engine": "council", "group_id": "ccl_demo1", "role_name": "Architecte"},
            updated_at=1030,
        )
        self._insert_thread_step(
            ccl_a,
            0,
            "juriste",
            "model",
            [{"functionCall": {"id": "fc_ccl_a", "name": "read_policy", "args": {"doc": "rgpd"}}}],
            updated_at=1020,
        )
        self._insert_thread_step(
            ccl_b,
            0,
            "architecte",
            "model",
            [{"functionCall": {"id": "fc_ccl_b", "name": "inspect_schema", "args": {"db": "session"}}}],
            updated_at=1030,
        )

        # Phalange
        phx_sid = "thread_phalanx_ops1_captain"
        self._insert_subagent_meta(
            phx_sid,
            {
                "engine": "phalanx",
                "group_id": "phx_ops1",
                "member_role": "captain",
                "role_name": "Capitaine Ops",
            },
            updated_at=1040,
        )
        self._insert_thread_step(
            phx_sid,
            0,
            "captain",
            "model",
            [{"functionCall": {"id": "fc_phx", "name": "run_terminal", "args": {"cmd": "ls"}}}],
            updated_at=1040,
        )

        snap = self.cognition._read_cognition_snapshot(self.db_path, "chat_2", lang="fr")
        calls = snap["tool_calls"]
        self.assertEqual(len(calls), 5)

        by_fn = {c["function_name"]: c for c in calls}
        self.assertEqual(by_fn["fetch_url"]["source"], "orchestrator")
        self.assertIsNone(by_fn["fetch_url"]["sub_sid"])
        self.assertIsNone(by_fn["fetch_url"]["group_id"])
        self.assertEqual(by_fn["fetch_url"]["actor_label"], "Orchestrateur")
        self.assertEqual(by_fn["fetch_url"]["actor_icon"], "🧠")
        self.assertEqual(by_fn["fetch_url"]["actor_color"], "indigo")

        self.assertEqual(by_fn["run_sql"]["source"], "subagent")
        self.assertEqual(by_fn["run_sql"]["sub_sid"], unit_sid)
        self.assertEqual(by_fn["run_sql"]["group_id"], unit_sid)
        self.assertEqual(by_fn["run_sql"]["group_label"], "Analyste SQL")
        self.assertEqual(by_fn["run_sql"]["actor_label"], "Analyste SQL")
        self.assertEqual(by_fn["run_sql"]["actor_icon"], "🎓")
        self.assertEqual(by_fn["run_sql"]["actor_color"], "emerald")

        for fn_name, sid, label in (
            ("read_policy", ccl_a, "Juriste"),
            ("inspect_schema", ccl_b, "Architecte"),
        ):
            self.assertEqual(by_fn[fn_name]["source"], "subagent")
            self.assertEqual(by_fn[fn_name]["sub_sid"], sid)
            self.assertEqual(by_fn[fn_name]["group_id"], "ccl_demo1")
            self.assertEqual(by_fn[fn_name]["group_label"], "Table Ronde (demo1)")
            self.assertEqual(by_fn[fn_name]["actor_label"], label)
            self.assertEqual(by_fn[fn_name]["actor_icon"], "🏛️")
            self.assertEqual(by_fn[fn_name]["actor_color"], "purple")

        self.assertEqual(by_fn["run_terminal"]["source"], "subagent")
        self.assertEqual(by_fn["run_terminal"]["sub_sid"], phx_sid)
        self.assertEqual(by_fn["run_terminal"]["group_id"], "phx_ops1")
        self.assertEqual(by_fn["run_terminal"]["group_label"], "Phalange (ops1)")
        self.assertEqual(by_fn["run_terminal"]["actor_label"], "Capitaine Ops")
        self.assertEqual(by_fn["run_terminal"]["actor_icon"], "⚔️")
        self.assertEqual(by_fn["run_terminal"]["actor_color"], "amber")

    def test_3_homonymous_function_names_not_confused(self) -> None:
        """Non-confusion par homonymie : même outil appelé par orchestrateur et 2 groupes distincts."""
        self._insert_tool_call("orch_rf", "read_file", {"path": "README.md"}, 2000)

        sid_g1 = "dlg_reader_1"
        sid_g2 = "thread_council_alpha_auditor"
        self._insert_subagent_meta(sid_g1, {"engine": "delegate", "role_name": "Lecteur 1"}, updated_at=2010)
        self._insert_subagent_meta(
            sid_g2,
            {"engine": "council", "group_id": "ccl_alpha", "role_name": "Auditeur"},
            updated_at=2020,
        )
        self._insert_thread_step(
            sid_g1,
            0,
            "reader",
            "model",
            [{"functionCall": {"id": "fc_rf_1", "name": "read_file", "args": {"path": "a.py"}}}],
            updated_at=2010,
        )
        self._insert_thread_step(
            sid_g2,
            0,
            "auditor",
            "model",
            [{"functionCall": {"id": "fc_rf_2", "name": "read_file", "args": {"path": "b.py"}}}],
            updated_at=2020,
        )

        snap = self.cognition._read_cognition_snapshot(self.db_path, "chat_3", lang="fr")
        calls = snap["tool_calls"]
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(c["function_name"] == "read_file" for c in calls))

        entry_ids = [c["entry_id"] for c in calls]
        self.assertEqual(len(set(entry_ids)), 3)

        by_source_sid = {(c["source"], c["sub_sid"]): c for c in calls}
        self.assertEqual(by_source_sid[("orchestrator", None)]["group_id"], None)
        self.assertEqual(by_source_sid[("subagent", sid_g1)]["group_id"], sid_g1)
        self.assertEqual(by_source_sid[("subagent", sid_g2)]["group_id"], "ccl_alpha")

    def test_4_parallel_calls_same_step_and_missing_id(self) -> None:
        """Appels parallèles sur un même step + absence de id + tri déterministe."""
        sid = "dlg_parallel"
        self._insert_subagent_meta(sid, {"engine": "delegate", "role_name": "Parallèle"}, updated_at=3000)
        self._insert_thread_step(
            sid,
            step_index=2,
            role_id="worker",
            role="model",
            content=[
                {"functionCall": {"id": "fc_1", "name": "first_tool", "args": {"n": 1}}},
                {"functionCall": {"name": "second_tool", "args": {"n": 2}}},
            ],
            updated_at=3000,
        )

        snap = self.cognition._read_cognition_snapshot(self.db_path, "chat_4", lang="fr")
        calls = snap["tool_calls"]
        self.assertEqual(len(calls), 2)

        # Tri décroissant : même timestamp et même step_index -> part_index DESC (1 puis 0)
        self.assertEqual(calls[0]["entry_id"], f"sub:{sid}:2:1")
        self.assertEqual(calls[0]["function_name"], "second_tool")
        self.assertIsNone(calls[0]["call_id"])
        self.assertEqual(calls[0]["part_index"], 1)

        self.assertEqual(calls[1]["entry_id"], f"sub:{sid}:2:0")
        self.assertEqual(calls[1]["function_name"], "first_tool")
        self.assertEqual(calls[1]["call_id"], "fc_1")
        self.assertEqual(calls[1]["part_index"], 0)

    def test_5_cap_limit_and_resilience(self) -> None:
        """Plafonnement à _MAX_SNAPSHOT_TOOL_CALLS (500) et tolérance aux entrées malformées."""
        max_cap = self.cognition._MAX_SNAPSHOT_TOOL_CALLS
        self.assertEqual(max_cap, 500)

        with closing(echo_db_schema.open_db(self.db_path)) as conn:
            for idx in range(300):
                conn.execute(
                    "INSERT INTO tool_calls "
                    "(call_id, message_id, function_name, args_json, timestamp) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (f"orch_{idx}", "m1", "orch_tool", "{}", 1000 + idx),
                )
            sid = "dlg_bulk"
            conn.execute(
                "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (
                    f"{SUBAGENT_META_PREFIX}{sid}",
                    json.dumps({"engine": "delegate", "role_name": "Bulk"}),
                    5000,
                ),
            )
            for idx in range(250):
                conn.execute(
                    "INSERT INTO cognitive_threads "
                    "(sub_sid, step_index, role_id, role, content_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        sid,
                        idx,
                        "bulk",
                        "model",
                        json.dumps([{"functionCall": {"id": f"sub_{idx}", "name": "sub_tool"}}]),
                        2000 + idx,
                    ),
                )
            # Entrées malformées / ignorables : JSON invalide, role="user", functionCall sans name
            conn.execute(
                "INSERT INTO cognitive_threads "
                "(sub_sid, step_index, role_id, role, content_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, 900, "bulk", "model", "{not-valid-json", 9999),
            )
            conn.execute(
                "INSERT INTO cognitive_threads "
                "(sub_sid, step_index, role_id, role, content_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    901,
                    "bulk",
                    "user",
                    json.dumps([{"functionCall": {"name": "should_be_ignored"}}]),
                    9999,
                ),
            )
            conn.execute(
                "INSERT INTO cognitive_threads "
                "(sub_sid, step_index, role_id, role, content_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    902,
                    "bulk",
                    "model",
                    json.dumps([
                        {"functionCall": {"name": "   ", "args": {"a": 1}}},
                        {"functionCall": {"name": "no_args_tool"}},
                    ]),
                    9999,
                ),
            )
            conn.commit()

        snap = self.cognition._read_cognition_snapshot(self.db_path, "chat_5", lang="fr")
        calls = snap["tool_calls"]
        self.assertEqual(len(calls), max_cap)

        # Le plus récent est no_args_tool (ts=9999) normalisé avec args == {}
        self.assertEqual(calls[0]["function_name"], "no_args_tool")
        self.assertEqual(calls[0]["args"], {})
        self.assertEqual(calls[0]["timestamp"], 9999)

        # Les entrées les plus anciennes (orch_0..orch_49, ts=1000..1049) ont été tronquées
        min_kept_ts = min(c["timestamp"] for c in calls)
        self.assertGreaterEqual(min_kept_ts, 1050)
        self.assertFalse(any(c["function_name"] == "should_be_ignored" for c in calls))

    def test_6_legacy_call_bridge_fallback(self) -> None:
        """Fallback lecture seule sur une base pré-v4 contenant uniquement call_bridge."""
        import sqlite3

        legacy_db = os.path.join(self._tmpdir.name, "legacy_session.db")
        with closing(sqlite3.connect(legacy_db)) as conn:
            conn.execute("PRAGMA user_version = 3")
            conn.execute(
                "CREATE TABLE cognitive_threads ("
                "sub_sid TEXT, step_index INTEGER, role_id TEXT, role TEXT, "
                "content_json TEXT, thought_signature TEXT, updated_at INTEGER)"
            )
            conn.execute(
                "CREATE TABLE echo_settings (key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER)"
            )
            conn.execute(
                "CREATE TABLE call_bridge ("
                "call_id TEXT, signature TEXT, function_name TEXT, args_json TEXT, "
                "message_id TEXT, timestamp INTEGER)"
            )
            conn.execute(
                "INSERT INTO call_bridge VALUES (?, ?, ?, ?, ?, ?)",
                ("legacy_c1", "legacy_sig", "legacy_fn", '{"x": 1}', "m_leg", 1700000200),
            )
            conn.commit()

        snap = self.cognition._read_cognition_snapshot(legacy_db, "chat_legacy", lang="fr")
        calls = snap["tool_calls"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["call_id"], "legacy_c1")
        self.assertEqual(calls[0]["function_name"], "legacy_fn")
        self.assertEqual(calls[0]["args"], {"x": 1})
        self.assertIsNone(calls[0]["signature"])


if LIBS_DIR not in sys.path:
    sys.path.insert(0, LIBS_DIR)


class TestCognitionPushAndLocks(unittest.IsolatedAsyncioTestCase):
    async def test_wm_cognition_push_and_closed_browser(self) -> None:
        wm = echo_window_manager.EchoWindowManager()
        # 1a. Navigateur fermé : aucun abonné -> 0 erreur, 0 allocation
        with patch.object(echo_window_manager, "get_window_manager", return_value=wm):
            seq0 = echo_subagent_hub.bump_cognition_seq("chat_closed_test")
            self.assertGreaterEqual(seq0, 1)
            self.assertFalse(wm._subscribers)

        # 1b. Abonnement navigateur + multi-thread safe push
        wm._chat_owner_cache["chat_live_test"] = "user_alpha"
        q_alpha = wm.subscribe("user_alpha", "tab_1")
        q_beta = wm.subscribe("user_beta", "tab_2")

        try:
            with patch.object(echo_window_manager, "get_window_manager", return_value=wm):
                seq1 = echo_subagent_hub.bump_cognition_seq("chat_live_test")
                ev1 = await asyncio.wait_for(q_alpha.get(), timeout=0.5)
                self.assertEqual(
                    ev1,
                    {"type": "echo_cognition_update", "chat_id": "chat_live_test", "seq": seq1},
                )
                self.assertTrue(q_beta.empty(), "Fuite inter-utilisateur détectée")

                err_holder: list[Exception] = []

                def worker() -> None:
                    try:
                        echo_subagent_hub.bump_cognition_seq("chat_live_test")
                    except Exception as exc:
                        err_holder.append(exc)

                t = threading.Thread(target=worker)
                t.start()
                t.join(timeout=2.0)
                self.assertFalse(err_holder, f"Erreur thread: {err_holder}")
                ev2 = await asyncio.wait_for(q_alpha.get(), timeout=0.5)
                self.assertEqual(ev2["type"], "echo_cognition_update")
                self.assertEqual(ev2["chat_id"], "chat_live_test")
                self.assertEqual(ev2["seq"], seq1 + 1)
        finally:
            wm.unsubscribe("user_alpha", "tab_1")
            wm.unsubscribe("user_beta", "tab_2")

        # 1c. Désabonnement propre et zéro erreur ensuite
        self.assertFalse(wm._subscribers)
        with patch.object(echo_window_manager, "get_window_manager", return_value=wm):
            echo_subagent_hub.bump_cognition_seq("chat_live_test")

    def test_delete_thread_bumps_cognition(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(echo_paths, "ECHO_USERS_ROOT", str(Path(tmpdir))):
                db_path = echo_paths.get_echo_session_path("u1", "chat_del_test", "db")
                ensure_db(db_path, DB_KIND_SESSION)
                sm = EchoStateManager(user_id="u1", chat_id="chat_del_test")
                before = echo_subagent_hub.get_cognition_seq("chat_del_test")
                sm.delete_thread("sub_inexistant")
                after = echo_subagent_hub.get_cognition_seq("chat_del_test")
                self.assertEqual(after, before + 1)

    async def test_weak_locks_gc_and_mutual_exclusion(self) -> None:
        echo_paths._CHAT_CLONE_LOCKS.clear()
        echo_paths._CODEX_LOCKS.clear()
        echo_paths._SKILL_LOCKS.clear()
        echo_subagent_hub._SUBAGENT_LOCKS.clear()

        l1 = echo_paths.get_codex_lock("u1", "c1")
        l2 = echo_paths.get_codex_lock("u1", "c1")
        self.assertIs(l1, l2)
        s1 = echo_subagent_hub.get_subagent_lock("c1", "sub1")
        s2 = echo_subagent_hub.get_subagent_lock("c1", "sub1")
        self.assertIs(s1, s2)
        del l1, l2, s1, s2

        for i in range(200):
            _a = echo_paths.get_codex_lock("u1", f"chat_{i}")
            _b = echo_paths.get_user_skill_lock(f"user_{i}")
            _c = echo_paths.get_chat_clone_lock(f"clone_{i}")
            _d = echo_subagent_hub.get_subagent_lock(f"chat_{i}", f"sub_{i}")
            del _a, _b, _c, _d

        gc.collect()
        self.assertEqual(len(echo_paths._CODEX_LOCKS), 0)
        self.assertEqual(len(echo_paths._SKILL_LOCKS), 0)
        self.assertEqual(len(echo_paths._CHAT_CLONE_LOCKS), 0)
        self.assertEqual(len(echo_subagent_hub._SUBAGENT_LOCKS), 0)

    async def test_meta_artifacts_pagination_and_shared_client(self) -> None:
        open_webui_mod = types.ModuleType("open_webui")
        echo_mod = types.ModuleType("open_webui.echo")
        runtime_mod = types.ModuleType("open_webui.echo.runtime")
        runtime_mod.ensure_echo_sys_path = lambda: None
        utils_mod = types.ModuleType("open_webui.utils")
        auth_mod = types.ModuleType("open_webui.utils.auth")
        auth_mod.get_verified_user = lambda: None

        fake_modules = {
            "open_webui": open_webui_mod,
            "open_webui.echo": echo_mod,
            "open_webui.echo.runtime": runtime_mod,
            "open_webui.utils": utils_mod,
            "open_webui.utils.auth": auth_mod,
        }

        router_path = (
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "meta_artifacts.py"
        )
        mod_name = "echo_test_cognition_meta_artifacts_router"
        spec = importlib.util.spec_from_file_location(mod_name, router_path)
        assert spec and spec.loader
        try:
            with patch.dict(sys.modules, fake_modules):
                meta_mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = meta_mod
                spec.loader.exec_module(meta_mod)
        finally:
            sys.modules.pop(mod_name, None)

        class FakeResp:
            def __init__(self, status_code: int, body: dict):
                self.status_code = status_code
                self._body = body
                self.text = str(body)

            def json(self) -> dict:
                return self._body

        class FakeClient:
            def __init__(self) -> None:
                self.is_closed = False
                self.scroll_calls = 0

            async def get(self, url: str, **kwargs) -> FakeResp:
                return FakeResp(200, {"result": {"status": "green"}})

            async def put(self, url: str, **kwargs) -> FakeResp:
                return FakeResp(200, {"result": True})

            async def post(self, url: str, json: dict | None = None, **kwargs) -> FakeResp:
                self.scroll_calls += 1
                offset = (json or {}).get("offset")
                assert (json or {}).get("limit") == 500
                if offset is None:
                    pts = [
                        {
                            "id": f"p-{i}",
                            "payload": {
                                "user_id": "u-pag",
                                "memory_id": f"m_{i}",
                                "summary": f"Fait {i}",
                                "artifact_name": META_ARTIFACT_ALIGNMENT_PROFILE,
                                "memory_importance": 3,
                                "tags": [],
                                "timestamp": 1700000000 + i,
                            },
                        }
                        for i in range(500)
                    ]
                    return FakeResp(200, {"result": {"points": pts, "next_page_offset": "page2"}})
                if offset == "page2":
                    pts = [
                        {
                            "id": f"p-{i}",
                            "payload": {
                                "user_id": "u-pag",
                                "memory_id": f"m_{i}",
                                "summary": f"Fait {i}",
                                "artifact_name": META_ARTIFACT_LEARNING_HYPOTHESES,
                                "memory_importance": 5,
                                "tags": ["t"],
                                "timestamp": 1700000000 + i,
                            },
                        }
                        for i in range(500, 1000)
                    ]
                    return FakeResp(200, {"result": {"points": pts, "next_page_offset": "page3"}})
                pts = [
                    {
                        "id": f"p-{i}",
                        "payload": {
                            "user_id": "u-pag",
                            "memory_id": f"m_{i}",
                            "summary": f"Fait {i}",
                            "artifact_name": META_ARTIFACT_ALIGNMENT_PROFILE,
                            "memory_importance": 2,
                            "tags": [],
                            "timestamp": 1700000000 + i,
                        },
                    }
                    for i in range(1000, 1250)
                ]
                return FakeResp(200, {"result": {"points": pts, "next_page_offset": None}})

            async def aclose(self) -> None:
                self.is_closed = True
                raise AssertionError("_get_global_client() ne doit jamais être fermé par un routeur !")

        fake_client = FakeClient()
        fake_user = types.SimpleNamespace(id="u-pag")

        async def fake_get_global_client():
            return fake_client

        with patch.object(meta_mod, "_get_global_client", side_effect=fake_get_global_client):
            res = await meta_mod.list_meta_artifacts(
                artifact_name=None, importance=None, tag=None, q=None, user=fake_user
            )

        self.assertEqual(res["total"], 1250)
        self.assertEqual(len(res["items"]), 1250)
        self.assertEqual(fake_client.scroll_calls, 3)
        self.assertFalse(fake_client.is_closed)
        self.assertEqual(res["counts"]["pacp"], 750)
        self.assertEqual(res["counts"]["prac"], 500)
        self.assertEqual(res["counts"]["axioms"], 500)

    def test_static_router_and_frontend_contracts(self) -> None:
        cognition_src = (
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "cognition.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("async def get_cognition_stream", cognition_src)
        self.assertNotIn("def _get_cognition_state_sig", cognition_src)
        self.assertNotIn('@router.get("/{chat_id}/stream")', cognition_src)
        self.assertIn('@router.get("/{chat_id}/snapshot")', cognition_src)

        store_src = (
            REPO_ROOT / "16-docker-echo-webui" / "src" / "lib" / "stores" / "echo" / "index.ts"
        ).read_text(encoding="utf-8")
        self.assertIn("echo_cognition_update", store_src)
        self.assertIn("scheduleCognitionRefresh", store_src)
        self.assertNotIn("EventSource", store_src)
        self.assertNotIn("/stream?token=", store_src)

        vault_src = (
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "vault.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("httpx.AsyncClient(", vault_src)
        self.assertIn("_get_global_client", vault_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)


if __name__ == "__main__":
    unittest.main()
