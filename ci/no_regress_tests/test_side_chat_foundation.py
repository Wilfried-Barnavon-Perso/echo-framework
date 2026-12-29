# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression Lot 1 — Fondations ECHO Side-Chat Éphémère."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from pydantic import ValidationError  # noqa: E402
from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import load_chat_views_module  # noqa: E402

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_prompts  # noqa: E402
import echo_session_clone  # noqa: E402
import echo_session_gc  # noqa: E402
import echo_state_manager  # noqa: E402
from echo_aec import EchoAEC  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines.engine_db import get_session_engine_db_path  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class TestSideChatFoundation(unittest.TestCase):
    """Couvre les 7 groupes d'invariants Lot 1 (constantes, prompt, schéma, CRUD, AEC, clone/fork, TTL GC)."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.users_root = Path(self._tmpdir.name) / "users"
        self.users_root.mkdir(parents=True, exist_ok=True)
        self._stack = contextlib.ExitStack()
        self._stack.enter_context(
            mock.patch.dict(os.environ, {"ECHO_USERS_ROOT": str(self.users_root)})
        )
        for mod in (
            echo_constants,
            echo_paths,
            echo_db_schema,
            echo_session_gc,
            echo_session_clone,
            echo_state_manager,
        ):
            if hasattr(mod, "ECHO_USERS_ROOT"):
                self._stack.enter_context(
                    mock.patch.object(mod, "ECHO_USERS_ROOT", str(self.users_root))
                )
        self._stack.enter_context(
            mock.patch.object(
                echo_state_manager.EchoStateManager, "_VERIFIED_IDENTITY_DBS", set()
            )
        )
        self._stack.enter_context(
            mock.patch.object(
                echo_state_manager.EchoStateManager,
                "_VERIFIED_SESSION_DBS",
                set(),
            )
        )

    def tearDown(self) -> None:
        self._stack.close()
        self._tmpdir.cleanup()

    def _make_sm(self, user_id: str = "u_side", chat_id: str = "c_parent_1") -> EchoStateManager:
        return EchoStateManager(
            user_id=user_id,
            chat_id=chat_id,
            db_root_dir=str(self.users_root),
        )

    # 1. Whitelist outils Side-Chat
    def test_side_chat_allowed_tools_strict_readonly(self) -> None:
        expected = frozenset({
            "read_ui_chat_transcript",
            "list_ui_chats",
            "query_registry",
            "consult_plan",
            "delegate_to_new_chat",
            "search_sessions_context",
            "search_meta_artifacts",
            "search_web",
            "search_instant_answer",
            "analyze_web_page",
            "read_tool_output",
            "read_codex",
            "list_codex",
            "search_codex",
            "read_raw_file_content",
            "consult_multimedia_file",
        })
        self.assertEqual(echo_constants.ECHO_SIDE_CHAT_ALLOWED_TOOLS, expected)

        forbidden_tools = {
            "create_codex",
            "edit_codex",
            "delete_codex",
            "save_session_context",
            "update_meta_artifact",
            "manage_plan",
            "manage_tasks",
            "manage_sandbox",
            "manage_terminal",
            "manage_identity",
            "call_mcp_function",
            "tool_advisor",
            "adapt_cognition",
        }
        self.assertTrue(
            echo_constants.ECHO_SIDE_CHAT_ALLOWED_TOOLS.isdisjoint(forbidden_tools)
        )
        self.assertIsNot(
            echo_constants.ECHO_SIDE_CHAT_ALLOWED_TOOLS,
            echo_constants.ECHO_LOWEST_TIER_ALLOWED_TOOLS,
        )
        self.assertNotIn(
            "tool_advisor", echo_constants.ECHO_SIDE_CHAT_ALLOWED_TOOLS
        )
        self.assertIn(
            "tool_advisor", echo_constants.ECHO_LOWEST_TIER_ALLOWED_TOOLS
        )

    # 2. Prompt système stable
    def test_build_side_chat_system_prompt_deterministic_and_flags(self) -> None:
        p1 = echo_prompts.build_side_chat_system_prompt("chat_abc_123")
        p2 = echo_prompts.build_side_chat_system_prompt("chat_abc_123")
        self.assertEqual(p1, p2)
        self.assertIn(echo_prompts.ECHO_FOUNDATION_KERNEL, p1)
        self.assertIn("chat_abc_123", p1)
        self.assertIn("read_ui_chat_transcript", p1)
        self.assertIn("delegate_to_new_chat", p1)
        self.assertIn("search_meta_artifacts", p1)
        self.assertNotIn("adapt_cognition", p1)

        p_pcd = echo_prompts.build_side_chat_system_prompt(
            "chat_abc_123", allow_cognition_adapt=True, lang="fr"
        )
        self.assertIn("adapt_cognition", p_pcd)
        self.assertIn("fr", p_pcd)

    # 3. Migration incrémentale ensure_db sur session.db v5 à 6 tables
    def test_ensure_db_adds_side_chat_threads_to_v5_session_db(self) -> None:
        db_path = self.users_root / "u_mig" / "chats" / "c_mig" / "session.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)

        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            conn.executescript(
                """
                CREATE TABLE message_shadows (
                    message_id TEXT PRIMARY KEY,
                    parent_id TEXT,
                    role TEXT,
                    full_parts_json TEXT,
                    model_id TEXT,
                    updated_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE rag_index_state (
                    message_id TEXT PRIMARY KEY,
                    embedded_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE tool_calls (
                    call_id TEXT PRIMARY KEY,
                    message_id TEXT,
                    function_name TEXT,
                    args_json TEXT,
                    timestamp INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE cognitive_threads (
                    sub_sid TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    role_id TEXT,
                    role TEXT,
                    content_json TEXT,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (sub_sid, step_index)
                );
                CREATE TABLE echo_resources (
                    id TEXT PRIMARY KEY,
                    name TEXT,
                    resource_type TEXT,
                    status TEXT,
                    mime TEXT,
                    summary TEXT,
                    storage_path TEXT,
                    git_tracked INTEGER DEFAULT 0,
                    message_id TEXT,
                    created_at REAL,
                    updated_at REAL,
                    content TEXT,
                    metadata TEXT
                );
                CREATE TABLE echo_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at INTEGER NOT NULL DEFAULT 0
                );
                INSERT INTO echo_settings (key, value, updated_at)
                VALUES ('engine_id', 'gemini-codeassist', 1700000000);
                PRAGMA user_version = 5;
                """
            )
            conn.commit()

        echo_db_schema.ensure_db(str(db_path), echo_db_schema.DB_KIND_SESSION)

        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            user_ver = conn.execute("PRAGMA user_version").fetchone()[0]
            tbls = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            idxs = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            eng_row = conn.execute(
                "SELECT value FROM echo_settings WHERE key = 'engine_id'"
            ).fetchone()

        self.assertEqual(user_ver, 5)
        self.assertIn("side_chat_threads", tbls)
        self.assertIn("idx_side_chat_updated_at", idxs)
        self.assertIsNotNone(eng_row)
        self.assertEqual(eng_row[0], "gemini-codeassist")

    # 4. CRUD EchoStateManager & étanchéité cognitive_threads
    def test_state_manager_side_chat_crud_and_isolation(self) -> None:
        sm = self._make_sm()
        side_a = "side_alpha"
        side_b = "side_beta"
        t0 = int(time.time()) - 100

        self.assertTrue(
            sm.save_side_chat_meta(
                side_a,
                {
                    "title": "Aparté Alpha",
                    "created_at": t0,
                    "updated_at": t0,
                    "active_model": "MODEL_ZEPHYR",
                    "model_policy": "auto",
                },
            )
        )
        self.assertTrue(
            sm.save_side_chat_meta(
                side_b,
                {
                    "title": "Aparté Beta",
                    "created_at": t0 + 10,
                    "updated_at": t0 + 10,
                    "active_model": "MODEL_APOLLO",
                    "model_policy": "manual",
                },
            )
        )
        meta_a = sm.get_side_chat_meta(side_a)
        self.assertIsNotNone(meta_a)
        self.assertEqual(meta_a["title"], "Aparté Alpha")

        sm.save_side_chat_step(
            side_a,
            0,
            "user",
            [{"text": "Question A0"}],
            model_id="MODEL_ZEPHYR",
        )
        sm.save_side_chat_step(
            side_a,
            1,
            "model",
            [{"text": "Réponse A1"}],
            model_id="MODEL_APOLLO",
            signature="sig_test_123",
            engine_id="gemini-codeassist",
        )

        # Vérification persistance continuité moteur
        eng_db = get_session_engine_db_path(
            "u_side", "c_parent_1", "gemini-codeassist", users_root=str(self.users_root)
        )
        self.assertTrue(os.path.isfile(eng_db))
        with contextlib.closing(sqlite3.connect(eng_db)) as econn:
            row = econn.execute(
                "SELECT state_json FROM thread_continuity WHERE sub_sid = ? AND step_index = 1",
                (side_a,),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row[0]).get("thought_signature"), "sig_test_123")

        # Réhydratation
        steps = sm.get_side_chat_steps(side_a)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["parts"], [{"text": "Question A0"}])
        self.assertIsNone(steps[0]["thought_signature"])
        self.assertEqual(steps[1]["thought_signature"], "sig_test_123")
        self.assertEqual(steps[1]["model_id"], "MODEL_APOLLO")

        # Coexistence cognitive_threads et étanchéité list_threads()
        sm.save_thread_step("sub_real_1", "c_parent_1", "researcher", 0, "user", [{"text": "hi"}])
        cog_threads = sm.list_threads()
        cog_ids = [t["sub_sid"] for t in cog_threads]
        self.assertIn("sub_real_1", cog_ids)
        self.assertFalse(any(str(sid).startswith("side_") for sid in cog_ids))

        # list_side_chats trié par updated_at DESC (side_a a été mis à jour lors de save_side_chat_step)
        listed = sm.list_side_chats()
        self.assertEqual(len(listed), 2)
        self.assertEqual(listed[0]["side_id"], side_a)
        self.assertEqual(listed[0]["step_count"], 2)
        self.assertEqual(listed[1]["side_id"], side_b)
        self.assertEqual(listed[1]["step_count"], 0)

        # delete_side_chat
        self.assertTrue(sm.delete_side_chat(side_a))
        self.assertIsNone(sm.get_side_chat_meta(side_a))
        self.assertEqual(sm.get_side_chat_steps(side_a), [])
        with contextlib.closing(sqlite3.connect(eng_db)) as econn:
            rem = econn.execute(
                "SELECT COUNT(*) FROM thread_continuity WHERE sub_sid = ?",
                (side_a,),
            ).fetchone()[0]
        self.assertEqual(rem, 0)

    # 5. EchoAEC.record_side_chat_merge & drain_pending_directives
    def test_aec_record_side_chat_merge_and_drain(self) -> None:
        sm = self._make_sm(chat_id="c_aec_1")
        with self.assertRaises(ValueError):
            EchoAEC.record_side_chat_merge(sm, "side_empty", "   ")

        EchoAEC.record_side_chat_merge(
            sm, "side_merge_1", "Point clé validé", title="Analyse", mode="summary"
        )
        EchoAEC.record_event(sm, "classic_evt", summary="Événement standard")

        xml_out, raw_events = EchoAEC.drain_pending_directives(sm)
        self.assertIn('<artifact id="AEC_evenement_systeme" source="utilisateur">', xml_out)
        self.assertIn("MPSI", xml_out)
        self.assertIn("Point clé validé", xml_out)
        self.assertNotIn("AEC_directive", xml_out)
        self.assertIn('<artifact id="AEC_evenement_systeme" source="Système">', xml_out)
        self.assertEqual(len(raw_events), 2)

    # 6. echo_session_clone (clone complet, fork partiel, resume)
    def test_session_clone_fork_and_resume_side_chats(self) -> None:
        user_id = "u_clone"
        orig_cid = "chat_orig_111"
        sm = self._make_sm(user_id=user_id, chat_id=orig_cid)

        t_early = 1700000100
        t_cut = 1700000200
        t_late = 1700000300

        sm.save_message_shadow("msg_1", None, "user", [{"text": "M1"}], "MODEL_APOLLO")
        sm.save_message_shadow("msg_2", "msg_1", "model", [{"text": "M2"}], "MODEL_APOLLO")
        with contextlib.closing(
            sqlite3.connect(echo_paths.get_echo_session_path(user_id, orig_cid, "db"))
        ) as conn:
            conn.execute(
                "UPDATE message_shadows SET updated_at = ? WHERE message_id = 'msg_1'",
                (t_early,),
            )
            conn.execute(
                "UPDATE message_shadows SET updated_at = ? WHERE message_id = 'msg_2'",
                (t_late,),
            )
            conn.commit()

        # Side-chat pré-cutoff avec référence marqueur composite dans content_json et meta
        sm.save_side_chat_meta(
            "side_early",
            {
                "title": f"Ref _C_{orig_cid}_T_1",
                "created_at": t_early,
                "updated_at": t_early,
            },
        )
        sm.save_side_chat_step(
            "side_early",
            0,
            "model",
            [{"text": f"Lien _C_{orig_cid}_T_1"}],
            signature="sig_early",
            engine_id="gemini-codeassist",
        )
        # Side-chat post-cutoff
        sm.save_side_chat_meta(
            "side_late",
            {
                "title": "Post cutoff",
                "created_at": t_late,
                "updated_at": t_late,
            },
        )
        sm.save_side_chat_step("side_late", 0, "user", [{"text": "Late"}])

        # Forcer les updated_at exacts pour tester le fork partiel déterministe
        with contextlib.closing(
            sqlite3.connect(echo_paths.get_echo_session_path(user_id, orig_cid, "db"))
        ) as conn:
            conn.execute(
                "UPDATE side_chat_threads SET updated_at = ? WHERE side_id = 'side_early'",
                (t_early,),
            )
            conn.execute(
                "UPDATE side_chat_threads SET updated_at = ? WHERE side_id = 'side_late'",
                (t_late,),
            )
            conn.execute(
                "UPDATE echo_settings SET updated_at = ? WHERE key = 'side_meta:side_early'",
                (t_early,),
            )
            conn.execute(
                "UPDATE echo_settings SET updated_at = ? WHERE key = 'side_meta:side_late'",
                (t_late,),
            )
            conn.commit()

        # 6a. Clone complet
        new_full = "chat_clone_full"
        echo_session_clone.sync_cloned_session(user_id, orig_cid, new_full)
        sm_full = self._make_sm(user_id=user_id, chat_id=new_full)
        steps_full = sm_full.get_side_chat_steps("side_early")
        self.assertEqual(len(steps_full), 1)
        self.assertIn(f"_C_{new_full}_T_1", steps_full[0]["parts"][0]["text"])
        self.assertEqual(steps_full[0]["thought_signature"], "sig_early")
        meta_full = sm_full.get_side_chat_meta("side_early")
        self.assertIsNotNone(meta_full)
        self.assertIn(f"_C_{new_full}_T_1", meta_full["title"])
        self.assertEqual(len(sm_full.list_side_chats()), 2)

        # 6b. Fork partiel (msg_1 uniquement -> cutoff_ts = t_early < t_late)
        new_fork = "chat_clone_fork"
        echo_session_clone.sync_cloned_session(
            user_id,
            orig_cid,
            new_fork,
            forked_msg_id="msg_1",
            live_msg_ids={"msg_1"},
        )
        sm_fork = self._make_sm(user_id=user_id, chat_id=new_fork)
        fork_ids = {s["side_id"] for s in sm_fork.list_side_chats()}
        self.assertIn("side_early", fork_ids)
        self.assertNotIn("side_late", fork_ids)
        self.assertIsNone(sm_fork.get_side_chat_meta("side_late"))
        self.assertLessEqual(t_early, t_cut)

        # 6c. Resume (purge état conversationnel y compris side_chat_threads & side_meta:*)
        new_resumed = "chat_resumed_1"
        echo_session_clone.sync_resumed_session(user_id, orig_cid, new_resumed)
        sm_res = self._make_sm(user_id=user_id, chat_id=new_resumed)
        self.assertEqual(sm_res.list_side_chats(), [])

    # 7. Purge TTL via EchoStateManager et gc_session_db
    def test_ttl_purge_state_manager_and_gc_session_db(self) -> None:
        user_id = "u_ttl"
        chat_id = "c_ttl_1"
        sm = self._make_sm(user_id=user_id, chat_id=chat_id)
        sm.save_message_shadow("msg_live_1", None, "user", [{"text": "live"}], "MODEL_APOLLO")

        now_ts = int(time.time()) + 20 * 86400
        old_ts = now_ts - (10 * 86400)
        fresh_ts = now_ts - 3600

        def _force_side_ts(conn: sqlite3.Connection, sid: str, ts: int) -> None:
            conn.execute(
                "UPDATE side_chat_threads SET updated_at = ? WHERE side_id = ?",
                (ts, sid),
            )
            key = f"side_meta:{sid}"
            row = conn.execute(
                "SELECT value FROM echo_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row and row[0]:
                meta_obj = json.loads(row[0])
                meta_obj["updated_at"] = ts
                conn.execute(
                    "UPDATE echo_settings SET value = ?, updated_at = ? WHERE key = ?",
                    (json.dumps(meta_obj), ts, key),
                )

        sm.save_side_chat_meta("side_old_1", {"title": "Old1", "updated_at": old_ts})
        sm.save_side_chat_step(
            "side_old_1", 0, "model", [{"text": "old"}], signature="sig_old", engine_id="gemini-codeassist"
        )
        sm.save_side_chat_meta("side_fresh_1", {"title": "Fresh1", "updated_at": fresh_ts})
        sm.save_side_chat_step(
            "side_fresh_1", 0, "model", [{"text": "fresh"}], signature="sig_fresh", engine_id="gemini-codeassist"
        )

        db_path = echo_paths.get_echo_session_path(user_id, chat_id, "db")
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            _force_side_ts(conn, "side_old_1", old_ts)
            _force_side_ts(conn, "side_fresh_1", fresh_ts)
            conn.commit()

        # 7a. EchoStateManager.purge_expired_side_chats
        purged = sm.purge_expired_side_chats(ttl_sec=7 * 86400, now_ts=now_ts)
        self.assertEqual(purged, 1)
        self.assertEqual([s["side_id"] for s in sm.list_side_chats()], ["side_fresh_1"])
        self.assertEqual(sm.get_side_chat_steps("side_fresh_1")[0]["thought_signature"], "sig_fresh")

        # 7b. gc_session_db avec dead.is_empty == True
        sm.save_side_chat_meta("side_old_2", {"title": "Old2", "updated_at": old_ts})
        sm.save_side_chat_step(
            "side_old_2", 0, "model", [{"text": "old2"}], signature="sig_old2", engine_id="gemini-codeassist"
        )
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            _force_side_ts(conn, "side_old_2", old_ts)
            conn.commit()

        webui_conn = sqlite3.connect(":memory:")
        try:
            webui_conn.execute("CREATE TABLE chat (id TEXT PRIMARY KEY, chat TEXT)")
            webui_conn.execute(
                "CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT, parent_id TEXT)"
            )
            webui_conn.execute("INSERT INTO chat (id, chat) VALUES (?, '{}')", (chat_id,))
            webui_conn.execute(
                "INSERT INTO chat_message (id, chat_id, parent_id) VALUES (?, ?, NULL)",
                ("msg_live_1", chat_id),
            )
            webui_conn.commit()

            with mock.patch("echo_session_gc.time.time", return_value=float(now_ts)):
                res = echo_session_gc.gc_session_db(
                    db_path, webui_conn, chat_id, grace_ts=float(now_ts - 60), dry_run=False
                )
        finally:
            webui_conn.close()

        self.assertEqual(res["status"], "purged")
        self.assertGreater(res["rows_deleted"], 0)
        self.assertEqual([s["side_id"] for s in sm.list_side_chats()], ["side_fresh_1"])
        eng_db = get_session_engine_db_path(
            user_id, chat_id, "gemini-codeassist", users_root=str(self.users_root)
        )
        with contextlib.closing(sqlite3.connect(eng_db)) as econn:
            old2_cnt = econn.execute(
                "SELECT COUNT(*) FROM thread_continuity WHERE sub_sid = 'side_old_2'"
            ).fetchone()[0]
            fresh_cnt = econn.execute(
                "SELECT COUNT(*) FROM thread_continuity WHERE sub_sid = 'side_fresh_1'"
            ).fetchone()[0]
        self.assertEqual(old2_cnt, 0)
        self.assertEqual(fresh_cnt, 1)

    # 8. Validation Pydantic ChatViewStateForm (echo-side-chat & sideChatId)
    def test_chat_view_state_form_echo_side_chat_and_extra_forbid(
        self,
    ) -> None:
        chat_views = load_chat_views_module("echo_test_side_chat_views")
        base_payload = {
            "state": {
                "schemaVersion": 1,
                "selectedTerminalId": None,
                "panels": {
                    "tabs": [
                        {
                            "id": "tab-side-1",
                            "kind": "echo-side-chat",
                            "label": "Aparté",
                            "chatId": "chat_parent_1",
                            "sideChatId": "sc-123",
                        }
                    ],
                    "activeId": "tab-side-1",
                    "history": ["tab-side-1"],
                    "groups": [
                        {
                            "id": "grp-1",
                            "tabIds": ["tab-side-1"],
                            "activeId": "tab-side-1",
                        }
                    ],
                    "activeGroupId": "grp-1",
                    "layout": {"type": "group", "groupId": "grp-1"},
                },
            }
        }

        parsed = chat_views.ChatViewStateForm.model_validate_json(
            json.dumps(base_payload)
        )
        tab = parsed.state.panels.tabs[0]
        self.assertEqual(tab.kind, "echo-side-chat")
        self.assertEqual(tab.chatId, "chat_parent_1")
        self.assertEqual(tab.sideChatId, "sc-123")

        bad_payload = json.loads(json.dumps(base_payload))
        bad_payload["state"]["panels"]["tabs"][0]["unexpectedField"] = "nope"
        with self.assertRaises(ValidationError):
            chat_views.ChatViewStateForm.model_validate_json(
                json.dumps(bad_payload)
            )


if __name__ == "__main__":
    unittest.main()
