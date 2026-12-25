# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Lot 1 : migration 006 chat_message, libs SSoT et sidecars admin/user."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
MIGRATION_006_PATH = LIBS_DIR / "migrations" / "006_move_chat_history_to_chat_message.py"
SEMANTIC_PRUNING_PATH = REPO_ROOT / "20-docker-admin-manager" / "services" / "semantic_pruning.py"
EXPORT_SERVICE_PATH = REPO_ROOT / "27-docker-user-manager" / "services" / "export_service.py"


from _test_stubs import load_module_from_path as _shared_load_module_from_path  # noqa: E402


def _load_module_from_path(module_name: str, file_path: Path):
    return _shared_load_module_from_path(module_name, file_path, cache=False)


def _create_owui_schema(conn: sqlite3.Connection, include_data_col: bool = False) -> None:
    """Crée un schéma minimal Open WebUI (user, chat, chat_message, chat_file, chat_view_state, file)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS user ("
        "id TEXT PRIMARY KEY, "
        "email TEXT, "
        "name TEXT, "
        "role TEXT, "
        "info JSON, "
        "settings JSON, "
        "oauth JSON)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat ("
        "id TEXT PRIMARY KEY, "
        "user_id TEXT, "
        "title TEXT, "
        "chat JSON, "
        "meta JSON, "
        "current_message_id TEXT, "
        "created_at INTEGER, "
        "updated_at INTEGER)"
    )
    data_ddl = ", data JSON" if include_data_col else ""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_message ("
        "id TEXT PRIMARY KEY, "
        "chat_id TEXT NOT NULL, "
        "user_id TEXT, "
        "role TEXT, "
        "parent_id TEXT, "
        "content JSON, "
        "output JSON, "
        "model_id TEXT, "
        "files JSON, "
        "sources JSON, "
        "embeds JSON, "
        "meta JSON, "
        "done BOOLEAN, "
        "status_history JSON, "
        "error JSON, "
        "usage JSON, "
        "context_summary TEXT"
        f"{data_ddl}, "
        "created_at INTEGER, "
        "updated_at INTEGER)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_file ("
        "id TEXT PRIMARY KEY, "
        "chat_id TEXT NOT NULL, "
        "file_id TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_view_state ("
        "user_id TEXT NOT NULL, "
        "chat_id TEXT NOT NULL, "
        "state TEXT, "
        "updated_at INTEGER, "
        "PRIMARY KEY (user_id, chat_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS file ("
        "id TEXT PRIMARY KEY, "
        "user_id TEXT, "
        "filename TEXT, "
        "path TEXT)"
    )


class TestMigration006MoveChatHistory(unittest.TestCase):
    """Tests unitaires de 006_move_chat_history_to_chat_message.py."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.db_path = self.data_dir / "webui.db"
        self._old_echo_data_dir = os.environ.get("ECHO_DATA_DIR")
        self._old_data_dir = os.environ.get("DATA_DIR")
        os.environ["ECHO_DATA_DIR"] = str(self.data_dir)
        os.environ["DATA_DIR"] = str(self.data_dir)
        self.mig006 = _load_module_from_path("test_mig_006", MIGRATION_006_PATH)

    def tearDown(self) -> None:
        if self._old_echo_data_dir is None:
            os.environ.pop("ECHO_DATA_DIR", None)
        else:
            os.environ["ECHO_DATA_DIR"] = self._old_echo_data_dir
        if self._old_data_dir is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_skipped_when_db_or_tables_missing(self) -> None:
        res_missing = self.mig006.run(dry_run=True)
        self.assertTrue(res_missing["skipped"])
        self.assertEqual(res_missing["reason"], "tables_missing")

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
            conn.commit()
        finally:
            conn.close()

        res_no_tables = self.mig006.run(dry_run=False)
        self.assertTrue(res_no_tables["skipped"])
        self.assertEqual(res_no_tables["reason"], "tables_missing")

    def test_dry_run_apply_idempotence_and_rollback(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            _create_owui_schema(conn, include_data_col=False)

            # 1. Chat standard avec childrenIds, usage, annotation et ligne existante à préserver
            std_blob = {
                "title": "Chat standard",
                "models": ["model-a"],
                "history": {
                    "currentId": "m2",
                    "messages": {
                        "m1": {
                            "id": "m1",
                            "role": "user",
                            "content": "Bonjour",
                            "parentId": None,
                            "childrenIds": ["m2"],
                            "timestamp": 1710000100,
                        },
                        "m2": {
                            "id": "m2",
                            "role": "assistant",
                            "content": "Salut",
                            "parentId": "m1",
                            "childrenIds": [],
                            "model": "echo-athena",
                            "done": True,
                            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
                            "annotation": {"rating": 1},
                            "timestamp": 1710000200,
                        },
                    },
                },
            }
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat, current_message_id) VALUES (?, ?, ?, ?, ?)",
                ("c_std", "u1", "Chat standard", json.dumps(std_blob), None),
            )
            # Ligne existante m2 avec output/usage déjà enregistrés + ligne m_deleted à supprimer (#34995)
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, parent_id, content, output, usage, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "c_std-m2",
                    "c_std",
                    "u1",
                    "assistant",
                    "m1",
                    json.dumps("Ancien"),
                    json.dumps([{"type": "text", "text": "Output préservé"}]),
                    json.dumps({"total_tokens": 20}),
                    1710000200,
                    1710000200,
                ),
            )
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, content, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("c_std-m_deleted", "c_std", "u1", "user", json.dumps("Orphelin"), 1710000050, 1710000050),
            )

            # 2. Chat encodé deux fois en str JSON (#34988)
            str_blob = json.dumps({
                "history": {
                    "currentId": "s1",
                    "messages": {
                        "s1": {"id": "s1", "role": "user", "content": "Double JSON", "timestamp": 1710000300}
                    },
                }
            })
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat) VALUES (?, ?, ?, ?)",
                ("c_str", "u1", "Chat str", json.dumps(str_blob)),
            )

            # 3. Chat avec history.messages = None (#34995) : ne doit pas crasher ni supprimer les lignes existantes
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat) VALUES (?, ?, ?, ?)",
                ("c_none", "u1", "Chat None", json.dumps({"history": {"messages": None, "currentId": None}})),
            )
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, content, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("c_none-keep1", "c_none", "u1", "user", json.dumps("Conservé"), 1710000350, 1710000350),
            )

            # 4. Chat liste plate sans 'id' (#35012) : dédoublonnage avec ligne existante + réadressage parentId
            list_blob = {
                "messages": [
                    {"role": "user", "content": "Question plate"},
                    {"role": "assistant", "content": "Réponse plate"},
                ]
            }
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat) VALUES (?, ?, ?, ?)",
                ("c_list", "u1", "Chat liste", json.dumps(list_blob)),
            )
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, content, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("c_list-existing_u", "c_list", "u1", "user", json.dumps("Question plate"), 1710000400, 1710000400),
            )

            # 5. Chat corrompu (JSON invalide)
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat) VALUES (?, ?, ?, ?)",
                ("c_bad", "u1", "Corrompu", "{invalid-json"),
            )
            conn.commit()
        finally:
            conn.close()

        # Simulation dry_run=True : aucune écriture
        dry_res = self.mig006.run(dry_run=True)
        self.assertFalse(dry_res["skipped"])
        self.assertTrue(dry_res["dry_run"])
        self.assertEqual(dry_res["chats_scanned"], 5)
        self.assertEqual(dry_res["chats_migrated"], 4)
        self.assertEqual(dry_res["messages_deleted"], 1)
        self.assertEqual(dry_res["corrupted_chats"], 1)

        conn = sqlite3.connect(str(self.db_path))
        try:
            cols_before = {r[1] for r in conn.execute("PRAGMA table_info(chat_message)").fetchall()}
            self.assertNotIn("data", cols_before)
            raw_std = json.loads(conn.execute("SELECT chat FROM chat WHERE id='c_std'").fetchone()[0])
            self.assertIn("history", raw_std)
        finally:
            conn.close()

        # Exécution réelle dry_run=False
        apply_res = self.mig006.run(dry_run=False)
        self.assertFalse(apply_res["dry_run"])
        self.assertEqual(apply_res["chats_migrated"], 4)
        self.assertEqual(apply_res["messages_deleted"], 1)
        self.assertEqual(apply_res["corrupted_chats"], 1)

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.row_factory = sqlite3.Row
            cols_after = {r[1] for r in conn.execute("PRAGMA table_info(chat_message)").fetchall()}
            self.assertIn("data", cols_after)

            # Vérification c_std
            c_std_row = conn.execute("SELECT chat, current_message_id FROM chat WHERE id='c_std'").fetchone()
            c_std_blob = json.loads(c_std_row["chat"])
            self.assertNotIn("history", c_std_blob)
            self.assertNotIn("messages", c_std_blob)
            self.assertEqual(c_std_blob["title"], "Chat standard")
            self.assertEqual(c_std_row["current_message_id"], "m2")

            self.assertIsNone(
                conn.execute("SELECT 1 FROM chat_message WHERE id='c_std-m_deleted'").fetchone()
            )
            m2_row = conn.execute("SELECT * FROM chat_message WHERE id='c_std-m2'").fetchone()
            self.assertEqual(json.loads(m2_row["output"]), [{"type": "text", "text": "Output préservé"}])
            self.assertEqual(json.loads(m2_row["usage"]), {"total_tokens": 20})
            m2_data = json.loads(m2_row["data"])
            self.assertEqual(m2_data["annotation"], {"rating": 1})
            self.assertEqual(m2_data["usage"], {"prompt_tokens": 12, "completion_tokens": 8})
            self.assertEqual(m2_data["childrenIds"], [])
            self.assertEqual(bool(m2_row["done"]), True)

            # Vérification c_none (#34995) : ligne existante conservée
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM chat_message WHERE id='c_none-keep1'").fetchone()
            )

            # Vérification c_list (#35012) : parentId ré-adressé sur existing_u
            c_list_rows = conn.execute(
                "SELECT id, role, parent_id FROM chat_message WHERE chat_id='c_list' ORDER BY id"
            ).fetchall()
            self.assertEqual(len(c_list_rows), 2)
            assistant_row = next(r for r in c_list_rows if r["role"] == "assistant")
            self.assertEqual(assistant_row["parent_id"], "existing_u")
        finally:
            conn.close()

        # Idempotence 2e exécution
        idem_res = self.mig006.run(dry_run=False)
        self.assertEqual(idem_res["chats_migrated"], 0)
        self.assertEqual(idem_res["messages_upserted"], 0)
        self.assertEqual(idem_res["messages_deleted"], 0)

        # Rollback vers chat.chat['history']
        rb_res = self.mig006.rollback_to_chat_blob(data_dir=str(self.data_dir))
        self.assertFalse(rb_res["skipped"])
        self.assertGreaterEqual(rb_res["chats_restored"], 4)

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.row_factory = sqlite3.Row
            c_std_restored = json.loads(
                conn.execute("SELECT chat FROM chat WHERE id='c_std'").fetchone()["chat"]
            )
            self.assertEqual(c_std_restored["history"]["currentId"], "m2")
            msgs = c_std_restored["history"]["messages"]
            self.assertIn("m1", msgs)
            self.assertIn("m2", msgs)
            self.assertEqual(msgs["m1"]["childrenIds"], ["m2"])
            self.assertEqual(msgs["m2"]["annotation"], {"rating": 1})
            null_done = conn.execute("SELECT COUNT(*) FROM chat_message WHERE done IS NULL").fetchone()[0]
            self.assertEqual(null_done, 0)
        finally:
            conn.close()


class TestEchoIncrementalLibsAndSidecars(unittest.TestCase):
    """Tests unitaires de echo_db_schema, echo_session_gc, echo_core, semantic_pruning et export_service."""

    def setUp(self) -> None:
        self._guard = ModuleIsolationGuard()
        self._guard.snapshot()
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))
        import echo_db_schema
        import echo_session_gc
        import echo_core

        self.echo_db_schema = echo_db_schema
        self.echo_session_gc = echo_session_gc
        self.echo_core = echo_core

    def tearDown(self) -> None:
        self._guard.restore()

    def test_backfill_session_shadows_from_chat_message_skeleton(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            session_db_path = Path(tmpdir) / "session.db"
            self.echo_db_schema.ensure_db(str(session_db_path), self.echo_db_schema.DB_KIND_SESSION)
            webui_conn = sqlite3.connect(":memory:")
            session_conn = sqlite3.connect(str(session_db_path))
            try:
                _create_owui_schema(webui_conn, include_data_col=True)

                chat_id = "chat-skel-1"
                webui_conn.execute(
                    "INSERT INTO chat (id, user_id, title, chat, current_message_id) VALUES (?, ?, ?, ?, ?)",
                    (chat_id, "u1", "Squelette", json.dumps({}), "m2"),
                )
                webui_conn.execute(
                    "INSERT INTO chat_message "
                    "(id, chat_id, user_id, role, parent_id, content, model_id, data, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"{chat_id}-m1",
                        chat_id,
                        "u1",
                        "user",
                        None,
                        json.dumps("Analyse le fichier"),
                        None,
                        json.dumps({"extra": True}),
                        1710001000,
                        1710001001,
                    ),
                )
                webui_conn.execute(
                    "INSERT INTO chat_message "
                    "(id, chat_id, user_id, role, parent_id, content, output, model_id, meta, data, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"{chat_id}-m2",
                        chat_id,
                        "u1",
                        "assistant",
                        f"{chat_id}-m1",
                        json.dumps("Réponse finale"),
                        json.dumps([
                            {"type": "function_call", "call_id": "call_1", "name": "read_file", "arguments": "{}"},
                            {"type": "function_call_output", "call_id": "call_1", "name": "read_file", "output": "{\"ok\": true}"},
                        ]),
                        "echo-apollo",
                        json.dumps({"source": "chat_message"}),
                        json.dumps({"childrenIds": []}),
                        1710001002,
                        1710001005,
                    ),
                )
                webui_conn.commit()

                converted = self.echo_db_schema.backfill_session_shadows_from_webui(
                    session_conn, chat_id, webui_conn
                )
                self.assertEqual(converted, 2)

                rows = session_conn.execute(
                    "SELECT message_id, parent_id, role, full_parts_json, model_id "
                    "FROM message_shadows ORDER BY message_id"
                ).fetchall()
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0][0], "m1")
                self.assertIsNone(rows[0][1])
                self.assertEqual(rows[0][2], "user")
                self.assertEqual(rows[1][0], "m2")
                self.assertEqual(rows[1][1], "m1")
                self.assertEqual(rows[1][2], "assistant")
                self.assertEqual(rows[1][4], "echo-apollo")
                parts_m2 = json.loads(rows[1][3])
                self.assertEqual(parts_m2[0]["role"], "model")
                self.assertIn("functionCall", parts_m2[0]["parts"][0])
            finally:
                session_conn.close()
                webui_conn.close()

    def test_echo_session_gc_priority_ssot_and_skeletons(self) -> None:
        conn = sqlite3.connect(":memory:")
        try:
            _create_owui_schema(conn, include_data_col=True)

            # 1. Chat squelette '{}' avec lignes dans chat_message
            conn.execute("INSERT INTO chat (id, user_id, chat) VALUES ('c_empty', 'u1', '{}')")
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, parent_id, content, created_at, updated_at) "
                "VALUES ('c_empty-a', 'c_empty', 'u1', 'user', NULL, '\"hi\"', 1, 1)"
            )
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, parent_id, content, created_at, updated_at) "
                "VALUES ('c_empty-b', 'c_empty', 'u1', 'assistant', 'c_empty-a', '\"ok\"', 2, 2)"
            )

            # 2. Chat avec chat=NULL et lignes dans chat_message
            conn.execute("INSERT INTO chat (id, user_id, chat) VALUES ('c_null', 'u1', NULL)")
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, parent_id, content, created_at, updated_at) "
                "VALUES ('c_null-x', 'c_null', 'u1', 'user', NULL, '\"x\"', 1, 1)"
            )

            # 3. Priorité SSoT chat_message sur résidu stale dans chat.chat
            stale_blob = {"history": {"messages": {"stale_only": {"id": "stale_only", "parentId": "wrong"}}}}
            conn.execute(
                "INSERT INTO chat (id, user_id, chat) VALUES ('c_prio', 'u1', ?)",
                (json.dumps(stale_blob),),
            )
            conn.execute(
                "INSERT INTO chat_message (id, chat_id, user_id, role, parent_id, content, created_at, updated_at) "
                "VALUES ('c_prio-live1', 'c_prio', 'u1', 'user', 'c_prio-root0', '\"live\"', 1, 1)"
            )

            # 4. Chat sans aucun message
            conn.execute("INSERT INTO chat (id, user_id, chat) VALUES ('c_zero', 'u1', '{}')")
            conn.commit()

            self.assertEqual(self.echo_session_gc.load_owui_live_message_ids(conn, "c_empty"), {"a", "b"})
            self.assertEqual(self.echo_session_gc.load_owui_live_parent_map(conn, "c_empty"), {"a": None, "b": "a"})
            self.assertEqual(self.echo_session_gc.load_owui_live_message_ids(conn, "c_null"), {"x"})
            self.assertEqual(self.echo_session_gc.load_owui_live_message_ids(conn, "c_prio"), {"live1"})
            self.assertEqual(self.echo_session_gc.load_owui_live_parent_map(conn, "c_prio"), {"live1": "root0"})
            self.assertIsNone(self.echo_session_gc.load_owui_live_message_ids(conn, "c_zero"))
        finally:
            conn.close()

    def test_compaction_load_active_branch_messages_priority_and_fallback(self) -> None:
        import asyncio

        owui_pkg = types.ModuleType("open_webui")
        models_pkg = types.ModuleType("open_webui.models")
        chats_mod = types.ModuleType("open_webui.models.chats")
        cm_mod = types.ModuleType("open_webui.models.chat_messages")

        class _ChatsPriority:
            @staticmethod
            async def get_chat_metadata_by_id(chat_id: str):
                return SimpleNamespace(id=chat_id, current_message_id="m2")

            @staticmethod
            async def get_chat_by_id(chat_id: str):
                raise AssertionError("get_chat_by_id ne doit pas être appelé si ChatMessages répond")

        class _ChatMessagesPriority:
            @staticmethod
            async def get_messages_map_by_chat_id(chat_id: str):
                return {
                    "m1": {"id": "m1", "role": "user", "parentId": None, "content": "Q1"},
                    "m2": {"id": "m2", "role": "assistant", "parentId": "m1", "content": "R1"},
                }

        chats_mod.Chats = _ChatsPriority
        cm_mod.ChatMessages = _ChatMessagesPriority

        with mock.patch.dict(
            sys.modules,
            {
                "open_webui": owui_pkg,
                "open_webui.models": models_pkg,
                "open_webui.models.chats": chats_mod,
                "open_webui.models.chat_messages": cm_mod,
            },
        ):
            branch = asyncio.run(self.echo_core.EchoCompactionEngine.load_active_branch_messages("c1"))
            self.assertIsNotNone(branch)
            self.assertEqual([m["id"] for m in branch], ["m1", "m2"])

        # Fallback vers Chats.get_chat_by_id si ChatMessages renvoie None / {}
        class _ChatsFallback:
            @staticmethod
            async def get_chat_metadata_by_id(chat_id: str):
                return SimpleNamespace(id=chat_id, current_message_id="fb2")

            @staticmethod
            async def get_chat_by_id(chat_id: str):
                if chat_id == "c_empty_dict":
                    return SimpleNamespace(id=chat_id, chat={}, current_message_id=None)
                return SimpleNamespace(
                    id=chat_id,
                    current_message_id="fb2",
                    chat={
                        "history": {
                            "currentId": "fb2",
                            "messages": {
                                "fb1": {"id": "fb1", "role": "user", "parentId": None, "content": "Q"},
                                "fb2": {"id": "fb2", "role": "assistant", "parentId": "fb1", "content": "R"},
                            },
                        }
                    },
                )

        class _ChatMessagesEmpty:
            @staticmethod
            async def get_messages_map_by_chat_id(chat_id: str):
                return {}

        chats_mod.Chats = _ChatsFallback
        cm_mod.ChatMessages = _ChatMessagesEmpty
        with mock.patch.dict(
            sys.modules,
            {
                "open_webui": owui_pkg,
                "open_webui.models": models_pkg,
                "open_webui.models.chats": chats_mod,
                "open_webui.models.chat_messages": cm_mod,
            },
        ):
            fb_branch = asyncio.run(self.echo_core.EchoCompactionEngine.load_active_branch_messages("c_fb"))
            self.assertIsNotNone(fb_branch)
            self.assertEqual([m["id"] for m in fb_branch], ["fb1", "fb2"])
            self.assertIsNone(
                asyncio.run(self.echo_core.EchoCompactionEngine.load_active_branch_messages("c_empty_dict"))
            )

    def test_semantic_pruning_and_export_service(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            webui_db = tmp_path / "webui.db"
            users_root = tmp_path / "users"
            users_root.mkdir()
            uploads_dir = tmp_path / "uploads"
            uploads_dir.mkdir()
            tmp_uploads_dir = tmp_path / ".tmp_uploads"
            tmp_uploads_dir.mkdir()
            downloads_dir = tmp_path / "downloads"
            downloads_dir.mkdir()
            mcp_cache_dir = tmp_path / "mcp_cache"
            mcp_cache_dir.mkdir()

            conn = sqlite3.connect(str(webui_db))
            try:
                _create_owui_schema(conn, include_data_col=True)
                conn.execute("INSERT INTO user (id, email, name, role) VALUES ('u1', 'u1@example.com', 'U1', 'user')")
                conn.execute("INSERT INTO user (id, email, name, role) VALUES ('u_admin', 'admin@echo.local', 'Admin', 'admin')")
                conn.execute("INSERT INTO chat (id, user_id, title, chat) VALUES ('c_live', 'u1', 'Live', '{}')")
                # Chat orphelin d'un utilisateur supprimé (doit être purgé par purge_orphaned_chats)
                conn.execute("INSERT INTO chat (id, user_id, title, chat) VALUES ('c_orphan', 'u_deleted', 'Orphan', '{}')")
                # Messages : un sur chat vivant (avec user_id différent pour tester export), un sur chat orphelin
                conn.execute(
                    "INSERT INTO chat_message (id, chat_id, user_id, role, content, output, usage, data, created_at, updated_at) "
                    "VALUES ('c_live-m1', 'c_live', 'assistant_sys', 'assistant', '\"Réponse\"', "
                    "'[{\"type\":\"text\"}]', '{\"tokens\":5}', '{\"annotation\":{\"ok\":true}}', 10, 10)"
                )
                conn.execute(
                    "INSERT INTO chat_message (id, chat_id, user_id, role, content, created_at, updated_at) "
                    "VALUES ('c_orphan-m1', 'c_orphan', 'u_deleted', 'user', '\"Orphelin\"', 10, 10)"
                )
                conn.execute("INSERT INTO chat_file (id, chat_id, file_id) VALUES ('cf1', 'c_orphan', 'f1')")
                conn.execute("INSERT INTO chat_view_state (user_id, chat_id, state, updated_at) VALUES ('u_deleted', 'c_orphan', '{}', 10)")
                conn.commit()
            finally:
                conn.close()

            # 1. Test export_service.export_webui_user_records
            core_pkg = types.ModuleType("core")
            cfg_mod = types.ModuleType("core.config")
            cfg_mod.COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
            cfg_mod.COLLECTION_SESSION_RAG = "echo_session_rag"
            cfg_mod.ECHO_SYNC_EXCLUDE_LIST = []
            cfg_mod.ECHO_USERS_ROOT = str(users_root)
            cfg_mod.HAS_HTTPX = False
            cfg_mod.QDRANT_URL = "http://localhost:6333"
            cfg_mod.WEBUI_DB_PATH = str(webui_db)
            cfg_mod.httpx = None
            cfg_mod.sanitize_echo_id = lambda x, *a, **kw: str(x)
            cfg_mod.echo_t = lambda k, *a, **kw: k
            cfg_mod.get_portal_lang = lambda: "fr"

            utils_mod = types.ModuleType("core.utils")
            utils_mod._format_bytes = lambda b, **_kw: f"{b} B"
            utils_mod._get_tree_size = lambda p: 0
            utils_mod.get_echo_version = lambda: "6.35.2.1"

            with mock.patch.dict(
                sys.modules,
                {
                    "core": core_pkg,
                    "core.config": cfg_mod,
                    "core.utils": utils_mod,
                },
            ):
                export_mod = _load_module_from_path("test_export_service", EXPORT_SERVICE_PATH)
                exported = export_mod.export_webui_user_records("u1", "u1@example.com")
                self.assertIn("chat_message", exported["tables"])
                exported_msgs = exported["tables"]["chat_message"]
                self.assertEqual(len(exported_msgs), 1)
                self.assertEqual(exported_msgs[0]["id"], "c_live-m1")
                self.assertEqual(exported_msgs[0]["output"], [{"type": "text"}])
                self.assertEqual(exported_msgs[0]["usage"], {"tokens": 5})
                self.assertEqual(exported_msgs[0]["data"], {"annotation": {"ok": True}})

            # 2. Test semantic_pruning._run_semantic_pruning purge orphelins chat_message/chat_file/chat_view_state
            class _FakeResp:
                def __init__(self, status_code: int, payload: object = None) -> None:
                    self.status_code = status_code
                    self._payload = payload if payload is not None else {}

                def json(self):
                    return self._payload

            fake_httpx = SimpleNamespace(
                get=lambda url, **kw: _FakeResp(
                    200,
                    {"result": {"points": []}}
                    if "points" in url
                    else ([{"id": "u1"}, {"id": "u_admin"}] if "users" in url else {}),
                ),
                post=lambda url, **kw: _FakeResp(
                    200,
                    {"token": "jwt"} if "signin" in url else {"result": {"points": []}},
                ),
            )

            admin_core_pkg = types.ModuleType("core")
            admin_cfg = types.ModuleType("core.config")
            admin_cfg.BROWSER_WORKER_URL = "http://localhost:9000"
            admin_cfg.COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
            admin_cfg.COLLECTION_SESSION_RAG = "echo_session_rag"
            admin_cfg.DEFAULT_MAINT_CONFIG = {
                "memory_ttl": {"1": 7, "2": 30, "3": 90, "4": 180, "5": 0},
                "exempt_styles_ttl": True,
            }
            admin_cfg.AUTH_DB_PATH = str(tmp_path / "auth.db")
            admin_cfg.AUTH_AUDIT_DB_PATH = str(tmp_path / "auth_audit.db")
            admin_cfg.DOWNLOADS_DIR = str(downloads_dir)
            admin_cfg.ECHO_GC_GRACE_PERIOD_SEC = 0
            admin_cfg.ECHO_USERS_ROOT = str(users_root)
            admin_cfg.HAS_ECHO_LIBS = False
            admin_cfg.HAS_HTTPX = True
            admin_cfg.MAINTENANCE_STATE = {"is_running": False, "task_type": "", "status": "", "percent": 0, "start_time": None}
            admin_cfg.MCP_CACHE_DIR = str(mcp_cache_dir)
            admin_cfg.META_ARTIFACT_WRITING_STYLES = "writing_styles"
            admin_cfg.N8N_DB_PATH = str(tmp_path / "n8n.sqlite")
            admin_cfg.N8N_WORKER_URL = "http://localhost:5678"
            admin_cfg.OWUI_DATA_ROOT = str(tmp_path)
            admin_cfg.QDRANT_URL = "http://localhost:6333"
            admin_cfg.SYSTEM_ADMIN_EMAIL = "admin@echo.local"
            admin_cfg.TMP_UPLOADS_DIR = str(tmp_uploads_dir)
            admin_cfg.UPLOADS_DIR = str(uploads_dir)
            admin_cfg.WEBUI_DB_PATH = str(webui_db)
            admin_cfg.WEBUI_URL = "http://localhost:8080"
            admin_cfg.httpx = fake_httpx
            admin_cfg.echo_t = lambda k, *a, **kw: k
            admin_cfg.get_portal_lang = lambda: "fr"
            admin_cfg.DIRS = {}
            admin_cfg.normalize_observability_profile_name = lambda p=None: "economic"
            admin_cfg.resolve_observability_profile = lambda c=None: {
                "profile": "economic",
                "telemetry_retention_days": 14,
                "audit_retention_days": 90,
                "debug_logs_retention_hours": 24,
            }

            admin_sec = types.ModuleType("core.security")
            admin_sec.get_instance_secret = lambda k: "secret" if k == "ECHO_ADMIN_PASSWORD" else ""

            @contextlib.contextmanager
            def _open_sqlite_db(path: str, timeout: float = 10.0, readonly: bool = False, auto_commit: bool = True):
                conn_db = (
                    sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
                    if readonly
                    else sqlite3.connect(path, timeout=timeout)
                )
                try:
                    yield conn_db
                    if auto_commit and not readonly:
                        conn_db.commit()
                finally:
                    conn_db.close()

            admin_sec.open_sqlite_db = _open_sqlite_db

            def _compact_sqlite_db(path: str, *, mode: str = "vacuum", timeout: float = 10.0) -> bool:
                if not path or not os.path.isfile(path):
                    return False
                with _open_sqlite_db(path, timeout=timeout, auto_commit=False) as conn_db:
                    if mode == "vacuum":
                        conn_db.execute("VACUUM;")
                    conn_db.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                return True

            admin_sec.compact_sqlite_db = _compact_sqlite_db

            admin_settings = types.ModuleType("core.settings_io")
            admin_settings.load_maint_config = lambda: {
                "purge_orphaned_users": False,
                "purge_orphaned_chats": True,
                "purge_dead_branches": False,
                "ttl_lvl1_days": 0,
                "ttl_lvl2_days": 0,
                "ttl_lvl3_days": 0,
                "ttl_lvl4_days": 0,
                "ttl_lvl5_days": 0,
            }
            admin_settings.save_maint_config = lambda c: None
            admin_settings.save_maint_report = lambda r: None

            services_pkg = types.ModuleType("services")
            mem_cons_mod = types.ModuleType("services.memory_consolidation")
            mem_cons_mod.consolidate_memories_for_user = lambda uid, cfg: {"points_promoted": 0}

            with mock.patch.dict(
                sys.modules,
                {
                    "core": admin_core_pkg,
                    "core.config": admin_cfg,
                    "core.utils": utils_mod,
                    "core.security": admin_sec,
                    "core.settings_io": admin_settings,
                    "services": services_pkg,
                    "services.memory_consolidation": mem_cons_mod,
                },
            ):
                pruning_mod = _load_module_from_path("test_semantic_pruning", SEMANTIC_PRUNING_PATH)
                _report, _stats = pruning_mod._run_semantic_pruning(silent=True)

            conn = sqlite3.connect(str(webui_db))
            try:
                self.assertIsNone(conn.execute("SELECT 1 FROM chat WHERE id='c_orphan'").fetchone())
                self.assertIsNone(conn.execute("SELECT 1 FROM chat_message WHERE id='c_orphan-m1'").fetchone())
                self.assertIsNone(conn.execute("SELECT 1 FROM chat_file WHERE id='cf1'").fetchone())
                self.assertIsNone(conn.execute("SELECT 1 FROM chat_view_state WHERE chat_id='c_orphan'").fetchone())
                self.assertIsNotNone(conn.execute("SELECT 1 FROM chat_message WHERE id='c_live-m1'").fetchone())
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
