# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression Lot V7-03 (D1 / SD1.2b) : DAOs echo_host_store, quotas et SSO."""

from __future__ import annotations

import ast
import datetime
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

from cryptography.fernet import Fernet

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_host_store as ehs  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()

_ENV_KEYS = (
    "ECHO_WEBUI_DB_PATH",
    "WEBUI_SECRET_KEY",
    "ENABLE_VALVE_ENCRYPTION",
    "ECHO_MAX_USERS",
    "OAUTH_SESSION_TOKEN_ENCRYPTION_KEY",
    "ENABLE_PERSISTENT_CONFIG",
    "ENABLE_OAUTH_PERSISTENT_CONFIG",
)

_NS_PER_SECOND = 1_000_000_000


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _HostStoreSD12bBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "webui.db")
        self._saved_env = {k: os.environ.get(k) for k in _ENV_KEYS}

        os.environ["ECHO_WEBUI_DB_PATH"] = self.db_path
        os.environ["WEBUI_SECRET_KEY"] = "unit-test-secret-key-placeholder"
        os.environ["ENABLE_VALVE_ENCRYPTION"] = "true"
        os.environ.pop("OAUTH_SESSION_TOKEN_ENCRYPTION_KEY", None)
        os.environ.pop("ENABLE_PERSISTENT_CONFIG", None)
        os.environ.pop("ENABLE_OAUTH_PERSISTENT_CONFIG", None)

        ehs.HostRuntime.reset()
        ehs.ensure_webui_db_schema(self.db_path)

    def tearDown(self) -> None:
        ehs.HostRuntime.reset()
        for k, val in self._saved_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        self._tmp.cleanup()

    def _exec_sql(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def _fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(sql, params).fetchone()

    def _fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(sql, params).fetchall()

    def _seed_user(self, user_id: str, name: str = "User", email: str | None = None, timezone: str = "UTC") -> None:
        now = int(time.time())
        self._exec_sql(
            'INSERT OR IGNORE INTO "user" (id, email, name, role, timezone, settings, created_at, updated_at) '
            "VALUES (?, ?, ?, 'user', ?, '{}', ?, ?)",
            (user_id, email or f"{user_id}@example.test", name, timezone, now, now),
        )


def _extract_function_namespace(
    source_path: Path,
    func_names: set[str],
    initial_ns: dict[str, Any],
) -> dict[str, Any]:
    """Compile et exécute de façon isolée des fonctions extraites par AST d'un fichier source."""
    src = source_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(source_path))
    selected = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in func_names
    ]
    missing = func_names - {n.name for n in selected}
    if missing:
        raise AssertionError(f"Functions missing in {source_path}: {sorted(missing)}")
    mod = ast.Module(body=selected, type_ignores=[])
    ns = dict(initial_ns)
    exec(compile(mod, str(source_path), "exec"), ns)
    return ns


class TestV7ValvesFernet(_HostStoreSD12bBase):
    """Test 1 : Valves Fernet SSOT (F-D1-21, F-D1-23)."""

    async def test_encrypt_decrypt_roundtrip_and_edge_cases(self) -> None:
        # Clé Fernet valide 44 chars
        fkey = Fernet.generate_key().decode("utf-8")
        os.environ["WEBUI_SECRET_KEY"] = fkey
        payload = {"api_key": "sk-test-123", "retries": 3, "enabled": True}
        token = ehs.encrypt_valves(payload)
        self.assertIsInstance(token, str)
        self.assertFalse(token.startswith("enc:"))
        self.assertEqual(ehs.decrypt_valves(token), payload)
        # Jeton Fernet JSONifié ("gAAAA...")
        self.assertEqual(ehs.decrypt_valves(json.dumps(token)), payload)

        # Clé arbitraire (dérivation SHA-256)
        os.environ["WEBUI_SECRET_KEY"] = "arbitrary-short-secret"
        token2 = ehs.encrypt_valves(payload)
        self.assertIsInstance(token2, str)
        self.assertFalse(token2.startswith("enc:"))
        self.assertEqual(ehs.decrypt_valves(token2), payload)

        # Mauvaise clé / InvalidToken / JSON corrompu -> {}
        os.environ["WEBUI_SECRET_KEY"] = "other-wrong-secret"
        self.assertEqual(ehs.decrypt_valves(token2), {})
        self.assertEqual(ehs.decrypt_valves("not-a-valid-fernet-token"), {})
        self.assertEqual(ehs.decrypt_valves("{broken-json"), {})
        self.assertEqual(ehs.decrypt_valves(None), {})
        self.assertEqual(ehs.decrypt_valves(""), {})

        # Mode désactivé
        os.environ["ENABLE_VALVE_ENCRYPTION"] = "false"
        plain = ehs.encrypt_valves(payload)
        self.assertEqual(plain, payload)
        self.assertEqual(ehs.decrypt_valves(json.dumps(payload)), payload)

    async def test_sqlite_encrypted_valves_and_user_valves(self) -> None:
        self._seed_user("u1", "Alice")
        await ehs.HostFunctions.insert_new_function(
            "u1",
            "filter",
            {"id": "fn1", "name": "Filter 1", "content": "pass", "valves": {"secret": "f-sec"}},
        )
        await ehs.HostTools.insert_new_tool(
            "u1",
            {"id": "tl1", "name": "Tool 1", "content": "pass", "valves": {"token": "t-sec"}},
            [],
        )

        # Vérification brute SQLite : pas de secret en clair
        fn_raw = self._fetch_one("SELECT valves FROM function WHERE id = 'fn1'")["valves"]
        tl_raw = self._fetch_one("SELECT valves FROM tool WHERE id = 'tl1'")["valves"]
        self.assertNotIn("f-sec", str(fn_raw))
        self.assertNotIn("t-sec", str(tl_raw))
        self.assertFalse(str(fn_raw).startswith("enc:"))
        self.assertFalse(str(tl_raw).startswith("enc:"))

        # Déchiffrement transparent via DAO
        self.assertEqual(await ehs.HostFunctions.get_function_valves_by_id("fn1"), {"secret": "f-sec"})
        self.assertEqual(await ehs.HostTools.get_tool_valves_by_id("tl1"), {"token": "t-sec"})

        # user_valves atomiques dans user.settings['functions']['valves'] et ['tools']['valves']
        await ehs.HostFunctions.update_user_valves_by_id_and_user_id("fn1", "u1", {"u_key": "fn-uval"})
        await ehs.HostTools.update_user_valves_by_id_and_user_id("tl1", "u1", {"u_key": "tl-uval"})
        raw_settings = json.loads(self._fetch_one('SELECT settings FROM "user" WHERE id = ?', ("u1",))["settings"])
        self.assertNotIn("fn-uval", str(raw_settings["functions"]["valves"]["fn1"]))
        self.assertNotIn("tl-uval", str(raw_settings["tools"]["valves"]["tl1"]))
        self.assertEqual(
            await ehs.HostFunctions.get_user_valves_by_id_and_user_id("fn1", "u1"),
            {"u_key": "fn-uval"},
        )
        self.assertEqual(
            await ehs.HostTools.get_user_valves_by_id_and_user_id("tl1", "u1"),
            {"u_key": "tl-uval"},
        )


class TestV7HostFunctions(_HostStoreSD12bBase):
    """Test 2 : HostFunctions & function_history (F-D1-21, F-D1-22)."""

    async def test_functions_crud_queries_and_v6_history_hook(self) -> None:
        self._seed_user("u1", "Alice")
        await ehs.HostFunctions.insert_new_function(
            "u1", "filter",
            {"id": "f_glob", "name": "Global Filter", "content": "SECRET_CODE_1", "is_active": True, "is_global": True, "valves": {"k": 1}},
        )
        await ehs.HostFunctions.insert_new_function(
            "u1", "filter",
            {"id": "f_loc", "name": "Local Filter", "content": "SECRET_CODE_2", "is_active": True, "is_global": False, "valves": {"k": 2}},
        )
        await ehs.HostFunctions.insert_new_function(
            "u1", "action",
            {"id": "a_glob", "name": "Global Action", "content": "SECRET_CODE_3", "is_active": True, "is_global": True},
        )
        await ehs.HostFunctions.insert_new_function(
            "u1", "pipe",
            {"id": "p_off", "name": "Off Pipe", "content": "SECRET_CODE_4", "is_active": False, "is_global": False},
        )

        # Mise à jour : zéro écriture function_history (# [ECHO-V6-HOOK])
        await ehs.HostFunctions.update_function_by_id("f_glob", {"name": "Global Filter v2"})
        await ehs.HostFunctions.update_function_metadata_by_id("f_glob", {"description": "Desc v2"})
        self.assertEqual(len(self._fetch_all("SELECT id FROM function_history")), 0)

        rec = await ehs.HostFunctions.get_function_by_id("f_glob")
        self.assertIsNotNone(rec)
        self.assertEqual(rec.name, "Global Filter v2")
        self.assertEqual(rec.meta.get("description"), "Desc v2")

        # Ordre strict préservé sur get_functions_by_ids
        ordered = await ehs.HostFunctions.get_functions_by_ids(["p_off", "f_glob", "missing", "f_loc"])
        self.assertEqual([f.id for f in ordered], ["p_off", "f_glob", "f_loc"])

        # get_function_list : sans content + user joint
        flist = await ehs.HostFunctions.get_function_list()
        self.assertEqual(len(flist), 4)
        for item in flist:
            self.assertEqual(item.content, "")
            self.assertEqual(item.user["id"], "u1")

        # Filtres par type / global / actif
        self.assertEqual(len(await ehs.HostFunctions.get_functions_by_type("filter", active_only=True)), 2)
        self.assertEqual([f.id for f in await ehs.HostFunctions.get_global_filter_functions()], ["f_glob"])
        self.assertEqual([f.id for f in await ehs.HostFunctions.get_global_action_functions()], ["a_glob"])
        self.assertEqual(
            await ehs.HostFunctions.get_active_function_ids_by_type("filter"),
            [("f_glob", True), ("f_loc", False)],
        )
        self.assertEqual(await ehs.HostFunctions.get_active_filter_ids(), [("f_glob", True), ("f_loc", False)])

        # Valves batch
        vmap = await ehs.HostFunctions.get_function_valves_by_ids(["f_glob", "f_loc"])
        self.assertEqual(vmap, {"f_glob": {"k": 1}, "f_loc": {"k": 2}})

        # Purge cascade function_history sur delete_function_by_id
        self._exec_sql(
            "INSERT INTO function_history (id, function_id, parent_id, snapshot, user_id, commit_message, created_at) "
            "VALUES ('fh1', 'f_glob', NULL, '{}', 'u1', 'legacy', ?)",
            (int(time.time()),),
        )
        self.assertTrue(await ehs.HostFunctions.delete_function_by_id("f_glob"))
        self.assertEqual(len(self._fetch_all("SELECT id FROM function_history WHERE function_id = 'f_glob'")), 0)


class TestV7HostTools(_HostStoreSD12bBase):
    """Test 3 : HostTools & tool_history (F-D1-23, F-D1-24)."""

    async def test_tools_crud_defer_content_and_history(self) -> None:
        self._seed_user("u1", "Alice")
        self._seed_user("u2", "Bob")
        await ehs.HostTools.insert_new_tool(
            "u1",
            {"id": "t1", "name": "Tool One", "content": "def run(): return 1\n", "commit_message": "init"},
            [],
        )
        await ehs.HostTools.update_tool_by_id(
            "t1",
            {"content": "def run(): return 2\n", "commit_message": "v2"},
            user_id="u1",
        )

        # get_tools_by_ids
        tmap = await ehs.HostTools.get_tools_by_ids(["t1", "missing"])
        self.assertEqual(list(tmap.keys()), ["t1"])

        # is_tool_active & toggle_tool_by_id
        self.assertTrue(await ehs.HostTools.is_tool_active("t1"))
        toggled = await ehs.HostTools.toggle_tool_by_id("t1")
        self.assertFalse(toggled.is_active)
        self.assertFalse(await ehs.HostTools.is_tool_active("t1"))

        # defer_content=True exclut content
        deferred = await ehs.HostTools.get_tools(defer_content=True)
        self.assertEqual(deferred[0].content, "")

        # ACL get_tools_by_user_id
        self.assertEqual(len(await ehs.HostTools.get_tools_by_user_id("u1")), 1)
        self.assertEqual(len(await ehs.HostTools.get_tools_by_user_id("u2")), 0)

        # tool_history : lecture, entry, diff, suppression
        hist = await ehs.HostTools.get_history_by_tool_id("t1")
        self.assertEqual(len(hist), 2)
        h_after, h_before = hist[0], hist[1]
        fetched = await ehs.HostTools.get_history_entry_by_id("t1", h_after.id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.commit_message, "v2")

        diff = ehs.HostTools.diff_history_entries(h_before.snapshot, h_after.snapshot)
        self.assertIn("content", diff["changed"])
        self.assertIn("-def run(): return 1", diff["unified_diffs"]["content"])
        self.assertIn("+def run(): return 2", diff["unified_diffs"]["content"])

        self.assertTrue(await ehs.HostTools.delete_history_entry("t1", h_before.id))
        self.assertEqual(len(await ehs.HostTools.get_history_by_tool_id("t1")), 1)


class TestV7HostModels(_HostStoreSD12bBase):
    """Test 4 : HostModels & model_history (F-D1-19, F-D1-20)."""

    async def test_models_crud_and_history(self) -> None:
        self._seed_user("u1", "Alice")
        m_base = await ehs.HostModels.insert_new_model(
            {"id": "m_base", "name": "Base", "base_model_id": None, "params": {"temp": 0.5}},
            "u1",
            commit_message="base init",
        )
        self.assertIsNotNone(m_base)
        await ehs.HostModels.insert_new_model(
            {"id": "m_child", "name": "Child", "base_model_id": "m_base", "params": {"temp": 0.7}},
            "u1",
            commit_message="child init",
        )
        self.assertEqual([m.id for m in await ehs.HostModels.get_base_models()], ["m_base"])
        self.assertEqual([m.id for m in await ehs.HostModels.get_models_by_ids(["m_child", "m_base"])], ["m_child", "m_base"])
        self.assertEqual(len(await ehs.HostModels.get_models()), 2)
        self.assertEqual(len(await ehs.HostModels.get_all_models()), 2)

        await ehs.HostModels.update_model_by_id("m_child", {"name": "Child v2"}, user_id="u1", commit_message="rename")
        toggled = await ehs.HostModels.toggle_model_by_id("m_child")
        self.assertFalse(toggled.is_active)

        hist = await ehs.HostModels.get_history_by_model_id("m_child")
        self.assertEqual(len(hist), 2)
        entry = await ehs.HostModels.get_history_entry_by_id("m_child", hist[0].id)
        self.assertEqual(entry.snapshot["name"], "Child v2")
        diff = ehs.HostModels.diff_history_entries(hist[1].snapshot, hist[0].snapshot)
        self.assertIn("name", diff["changed"])
        self.assertTrue(await ehs.HostModels.delete_history_entry("m_child", hist[1].id))

        # delete_model_by_id purge model_history
        self.assertTrue(await ehs.HostModels.delete_model_by_id("m_child"))
        self.assertIsNone(await ehs.HostModels.get_model_by_id("m_child"))
        self.assertEqual(len(await ehs.HostModels.get_history_by_model_id("m_child")), 0)


class TestV7HostFolders(_HostStoreSD12bBase):
    """Test 5 : HostFolders — 13 méthodes Clean Room (F-D1-16)."""

    async def test_folders_tree_cycles_sharing_and_delete(self) -> None:
        self._seed_user("u1", "Alice")
        self._seed_user("u2", "Bob")
        f_root = await ehs.HostFolders.insert_new_folder("u1", {"id": "f1", "name": "Root Project"})
        await ehs.HostFolders.insert_new_folder("u1", {"id": "f2", "name": "Sub_Folder", "parent_id": "f1"})
        await ehs.HostFolders.insert_new_folder("u1", {"id": "f3", "name": "Leaf", "parent_id": "f2"})
        await ehs.HostFolders.insert_new_folder("u1", {"id": "f_dup", "name": "Other Root"})

        self.assertEqual((await ehs.HostFolders.get_folder_by_id(f_root.id)).name, "Root Project")
        self.assertEqual(len(await ehs.HostFolders.get_folders_by_ids(["f1", "f3", "missing"])), 2)
        self.assertEqual([f.id for f in await ehs.HostFolders.get_folders_by_parent_id_and_user_id(None, "u1")], ["f_dup", "f1"])
        self.assertIsNotNone(await ehs.HostFolders.get_folder_by_parent_id_and_user_id_and_name("f1", "u1", "sub_folder"))

        # Partage : priorité write > read
        now = int(time.time())
        self._exec_sql(
            "INSERT INTO access_grant (id, resource_type, resource_id, principal_type, principal_id, permission, created_at) "
            "VALUES ('g1', 'folder', 'f1', 'user', 'u2', 'read', ?), ('g2', 'folder', 'f1', 'user', '*', 'write', ?)",
            (now, now),
        )
        self.assertEqual(await ehs.HostFolders.get_shared_folder_ids_for_user("u2"), {"f1": "write"})

        # Normalisation espaces/underscores
        self.assertEqual([f.id for f in await ehs.HostFolders.search_folders_by_names("u1", ["sub folder"])], ["f2"])
        self.assertEqual([f.id for f in await ehs.HostFolders.search_folders_by_name_contains("u1", "sub  folder")], ["f2"])

        # Anti-cycle direct & indirect et anti-doublon
        with self.assertRaises(ValueError):
            await ehs.HostFolders.update_folder_parent_id_by_id_and_user_id("f1", "u1", "f1")
        with self.assertRaises(ValueError):
            await ehs.HostFolders.update_folder_parent_id_by_id_and_user_id("f1", "u1", "f3")
        with self.assertRaises(ValueError):
            await ehs.HostFolders.update_folder_by_id_and_user_id("f_dup", "u1", {"name": "Root Project"})

        # Merge data/meta + is_expanded
        await ehs.HostFolders.update_folder_by_id_and_user_id("f1", "u1", {"data": {"a": 1}, "meta": {"m": 1}})
        upd = await ehs.HostFolders.update_folder_by_id_and_user_id("f1", "u1", {"data": {"b": 2}, "meta": {"n": 2}})
        self.assertEqual(upd.data, {"a": 1, "b": 2})
        self.assertEqual(upd.meta, {"m": 1, "n": 2})
        exp = await ehs.HostFolders.update_folder_is_expanded_by_id_and_user_id("f1", "u1", True)
        self.assertTrue(exp.is_expanded)

        # Injection d'un cycle SQL f1 -> f3 pour prouver la garde seen_ids
        self._exec_sql("UPDATE folder SET parent_id = 'f3' WHERE id = 'f1'")
        subtree = await ehs.HostFolders.get_folder_ids_by_id_and_user_id_in_subtree("f1", "u1")
        self.assertEqual(set(subtree), {"f1", "f2", "f3"})
        children = await ehs.HostFolders.get_children_folders_by_id_and_user_id("f1", "u1")
        self.assertEqual({c.id for c in children}, {"f2", "f3"})
        self.assertIsNone(await ehs.HostFolders.get_children_folders_by_id_and_user_id("missing", "u1"))
        self._exec_sql("UPDATE folder SET parent_id = NULL WHERE id = 'f1'")

        # Suppression récursive détache chat + automation et purge access_grant
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, folder_id, created_at, updated_at) "
            "VALUES ('c_in_f', 'u1', 'In Folder', '{}', 'f2', ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO automation (id, user_id, folder_id, name, data, is_active, created_at, updated_at) "
            "VALUES ('a_in_f', 'u1', 'f3', 'Auto', '{}', 1, ?, ?)",
            (now * _NS_PER_SECOND, now * _NS_PER_SECOND),
        )
        deleted = await ehs.HostFolders.delete_folder_by_id_and_user_id("f1", "u1")
        self.assertEqual(set(deleted), {"f1", "f2", "f3"})
        self.assertIsNone(self._fetch_one("SELECT folder_id FROM chat WHERE id = 'c_in_f'")["folder_id"])
        self.assertIsNone(self._fetch_one("SELECT folder_id FROM automation WHERE id = 'a_in_f'")["folder_id"])
        self.assertEqual(len(self._fetch_all("SELECT id FROM access_grant WHERE resource_type = 'folder'")), 0)


class TestV7HostChatMessagesAndChats(_HostStoreSD12bBase):
    """Test 6 : HostChatMessages & HostChats (F-D1-11, F-D1-12, F-D1-13)."""

    async def test_chat_messages_lazy_guard_and_ebkp1_fallback(self) -> None:
        self._seed_user("u1", "Alice")
        now = int(time.time())
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, meta, created_at, updated_at) "
            "VALUES ('c1', 'u1', 'Test Chat', '{}', '{}', ?, ?)",
            (now, now),
        )
        # HostChatMessages CRUD + context_summary
        m1 = await ehs.HostChatMessages.insert_message(
            "c1",
            {
                "id": "m1",
                "role": "assistant",
                "content": "Full persisted answer",
                "output": [{"type": "text", "text": "out"}],
                "files": [{"id": "file1"}],
                "context_summary": "summary-v1",
            },
            user_id="u1",
        )
        self.assertIsNotNone(m1)
        self.assertEqual(m1.context_summary, "summary-v1")
        upd = await ehs.HostChatMessages.update_message_by_id("c1", "m1", {"context_summary": "summary-v2"})
        self.assertEqual(upd.context_summary, "summary-v2")
        self.assertEqual(len(await ehs.HostChatMessages.get_messages_by_chat_id("c1")), 1)

        # Garde _echoLazyDetails dans update_chat_by_id
        await ehs.HostChats.update_chat_by_id(
            "c1",
            {
                "history": {
                    "currentId": "m1",
                    "messages": {
                        "m1": {
                            "id": "m1",
                            "role": "assistant",
                            "content": "<!-- echo-lazy -->",
                            "_echoLazyDetails": True,
                        }
                    },
                }
            },
            title="Test Chat Updated",
        )
        reloaded = await ehs.HostChats.get_chat_by_id("c1")
        msg = reloaded.chat["history"]["messages"]["m1"]
        self.assertEqual(msg["content"], "Full persisted answer")
        self.assertEqual(msg["output"], [{"type": "text", "text": "out"}])
        self.assertEqual(msg["files"], [{"id": "file1"}])

        self.assertEqual(await ehs.HostChatMessages.delete_messages_by_chat_id("c1"), 1)

        # Fallback lecture EBKP1 (chat.chat.history.messages sans ligne chat_message)
        legacy_chat = {
            "history": {
                "currentId": "leg1",
                "messages": {
                    "leg1": {"id": "leg1", "role": "user", "content": "Legacy message", "timestamp": now}
                },
            }
        }
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) "
            "VALUES ('c_legacy', 'u1', 'Legacy', ?, ?, ?)",
            (json.dumps(legacy_chat), now, now),
        )
        leg_rec = await ehs.HostChats.get_chat_by_id("c_legacy")
        self.assertEqual(leg_rec.chat["history"]["messages"]["leg1"]["content"], "Legacy message")

    async def test_insert_chat_files_shared_internal_crud_and_search_workspace(self) -> None:
        self._seed_user("u1", "Alice")
        self._seed_user("u2", "Bob")
        now = int(time.time())
        self._exec_sql(
            "INSERT INTO file (id, user_id, filename, path, data, meta, created_at, updated_at) "
            "VALUES ('fil1', 'u1', 'doc.txt', '/tmp/doc.txt', '{\"content\":\"HUGE_BLOB\"}', '{}', ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, meta, share_id, pinned, archived, created_at, updated_at) "
            "VALUES ('c_own', 'u1', 'Alpha Quantum', '{}', '{\"tags\":[\"physics\"]}', 'sh_1', 1, 0, ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, meta, pinned, archived, created_at, updated_at) "
            "VALUES ('c_arch', 'u1', 'Archived Chat', '{}', '{}', 0, 1, ?, ?)",
            (now - 10, now - 10),
        )
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, meta, created_at, updated_at) "
            "VALUES ('c_int', 'u1', 'Internal', '{}', '{\"internal\":true,\"parent_chat_id\":\"c_own\"}', ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO chat (id, user_id, title, chat, share_id, created_at, updated_at) "
            "VALUES ('c_other', 'u2', 'Other User', '{}', 'sh_2', ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO folder (id, parent_id, user_id, name, created_at, updated_at) "
            "VALUES ('fld1', NULL, 'u1', 'Research', ?, ?)",
            (now, now),
        )
        self._exec_sql("UPDATE chat SET folder_id = 'fld1' WHERE id = 'c_own'")
        await ehs.HostChatMessages.insert_message(
            "c_own",
            {"id": "msg_q", "role": "user", "content": "Details about entanglement phenomenon"},
            user_id="u1",
        )

        # Callback DIP HostRuntime.link_existing_file_to_chat + spy zéro get_file_by_id
        linked_calls: list[dict[str, Any]] = []

        async def _fake_link(**kwargs: Any) -> str:
            linked_calls.append(kwargs)
            return "linked"

        ehs.HostRuntime.register(link_existing_file_to_chat=_fake_link)
        with mock.patch.object(
            ehs.HostFiles,
            "get_file_by_id",
            side_effect=AssertionError("get_file_by_id must NEVER be called"),
        ), mock.patch.object(
            ehs.HostFiles,
            "get_file_link_infos_by_ids",
            wraps=ehs.HostFiles.get_file_link_infos_by_ids,
        ) as spy_infos:
            cfs = await ehs.HostChats.insert_chat_files("c_own", "msg_q", ["fil1", "fil1"], "u1")
            self.assertEqual(spy_infos.call_count, 1)
        self.assertEqual(len(cfs), 1)
        self.assertEqual(len(linked_calls), 1)
        self.assertEqual(linked_calls[0]["file_id"], "fil1")
        self.assertEqual(linked_calls[0]["orig_name"], "doc.txt")
        self.assertIn("mime", linked_calls[0])
        self.assertEqual(linked_calls[0]["message_id"], "msg_q")

        # Partage cloisonné propriétaire
        await ehs.HostChats.insert_chat_files("c_other", None, ["fil1"], "u2")
        self.assertEqual(await ehs.HostChats.get_shared_chat_ids_by_file_id("fil1", "u1"), ["c_own"])

        # get_internal_chat_ids_by_parent_id
        self.assertEqual(await ehs.HostChats.get_internal_chat_ids_by_parent_id("c_own", "u1"), ["c_int"])

        # Listes épinglés / archivés / turn / timer / last_read
        self.assertEqual([c.id for c in await ehs.HostChats.get_pinned_chats_by_user_id("u1")], ["c_own"])
        self.assertEqual([c.id for c in await ehs.HostChats.get_archived_chats_by_user_id("u1")], ["c_arch"])
        self.assertEqual([c.id for c in await ehs.HostChats.get_chat_list_by_user_id("u1")], ["c_own"])
        turn_chat = await ehs.HostChats.insert_chat_turn(
            "c_own",
            {"id": "u_t1", "content": "hi"},
            {"id": "a_t1", "content": "hello"},
            user_id="u1",
        )
        self.assertEqual(turn_chat.current_message_id, "a_t1")
        self.assertTrue(await ehs.HostChats.update_chat_timer_at("c_own", now + 60))
        self.assertTrue(await ehs.HostChats.update_chat_last_read_at("c_own", "u1", now + 10))

        # Cycle SQL dans folder pour valider la CTE récursive search_folders
        self._exec_sql(
            "INSERT INTO folder (id, parent_id, user_id, name, created_at, updated_at) "
            "VALUES ('fld2', 'fld1', 'u1', 'Sub', ?, ?)",
            (now, now),
        )
        self._exec_sql("UPDATE folder SET parent_id = 'fld2' WHERE id = 'fld1'")

        res = await ehs.HostChats.search_workspace(
            "u1",
            query="entanglement tag:physics folder:Research pinned:true archived:false shared:true",
            sharing="all",
            scope="folder:fld1",
            page=1,
            page_size=1,
        )
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["id"], "c_own")
        self.assertEqual(res["items"][0]["url"], "/c/c_own?message=msg_q")
        self.assertIn("entanglement", res["items"][0]["snippet"].lower())
        self.assertFalse(res["has_more"])

        # Scope inconnu -> items == []
        res_unknown = await ehs.HostChats.search_workspace("u1", scope="folder:does-not-exist")
        self.assertEqual(res_unknown["items"], [])

        # shared_chat (avec test de la colonne optionnelle share_mode='continue')
        self._exec_sql("ALTER TABLE shared_chat ADD COLUMN share_mode TEXT")
        self._exec_sql(
            "INSERT INTO shared_chat (id, chat_id, user_id, title, chat, share_mode, created_at, updated_at) "
            "VALUES ('sc1', 'c_other', 'u2', 'Shared Quantum', '{}', 'continue', ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO shared_chat (id, chat_id, user_id, title, chat, share_mode, created_at, updated_at) "
            "VALUES ('sc_blocked', 'c_other', 'u2', 'Blocked Quantum', '{}', 'readonly', ?, ?)",
            (now, now),
        )
        self._exec_sql(
            "INSERT INTO access_grant (id, resource_type, resource_id, principal_type, principal_id, permission, created_at) "
            "VALUES ('sg1', 'shared_chat', 'sc1', 'user', 'u1', 'read', ?), "
            "('sg2', 'shared_chat', 'sc_blocked', 'user', 'u1', 'read', ?)",
            (now, now),
        )
        res_sh = await ehs.HostChats.search_workspace("u1", query="Quantum", sharing="shared")
        self.assertEqual([i["id"] for i in res_sh["items"]], ["sc1"])
        self.assertEqual(res_sh["items"][0]["url"], "/s/sc1")

        # Suppression de tous les chats de u1
        self.assertGreaterEqual(await ehs.HostChats.delete_chats_by_user_id("u1"), 2)
        self.assertEqual(await ehs.HostChats.get_chat_list_by_user_id("u1", include_archived=True), [])


class TestV7CalendarsAndAutomations(_HostStoreSD12bBase):
    """Tests 7 & 8 : Calendriers (F-D1-29) & Automations / Scheduler (F-D1-28)."""

    async def test_calendars_events_attendees_and_upcoming(self) -> None:
        self._seed_user("u1", "Alice", timezone="Europe/Paris")
        self._seed_user("u2", "Bob")

        defs = await ehs.HostCalendars.get_or_create_defaults("u1")
        self.assertEqual(len(defs), 1)
        self.assertTrue(defs[0].is_default)

        cal2 = await ehs.HostCalendars.insert_new_calendar("u1", {"name": "Work", "color": "#10b981"})
        self.assertEqual(len(await ehs.HostCalendars.get_calendars_by_user("u1")), 2)
        self.assertIsNotNone(await ehs.HostCalendars.get_calendar_by_id(cal2.id))
        await ehs.HostCalendars.update_calendar_by_id(cal2.id, {"name": "Work 2"})
        set_def = await ehs.HostCalendars.set_default_calendar("u1", cal2.id)
        self.assertTrue(set_def.is_default)

        now_ns = int(time.time_ns())
        ev_due = await ehs.HostCalendarEvents.insert_new_event(
            "u1",
            {
                "calendar_id": cal2.id,
                "title": "Standup",
                "start_at": now_ns + 10 * 60 * _NS_PER_SECOND,
                "meta": {"alert_minutes": 15},
            },
        )
        await ehs.HostCalendarEvents.insert_new_event(
            "u1",
            {
                "calendar_id": cal2.id,
                "title": "Muted",
                "start_at": now_ns + 5 * 60 * _NS_PER_SECOND,
                "meta": {"alert_minutes": -1},
            },
        )
        await ehs.HostCalendarEvents.insert_new_event(
            "u1",
            {
                "calendar_id": cal2.id,
                "title": "Cancelled",
                "start_at": now_ns + 5 * 60 * _NS_PER_SECOND,
                "is_cancelled": True,
            },
        )
        await ehs.HostCalendarEvents.insert_new_event(
            "u1",
            {
                "calendar_id": cal2.id,
                "title": "Later",
                "start_at": now_ns + 50 * 60 * _NS_PER_SECOND,
                "meta": {"alert_minutes": 5},
            },
        )

        # Attendees & RSVP
        atts = await ehs.HostCalendarEventAttendees.set_attendees(ev_due.id, [{"user_id": "u2", "status": "pending"}])
        self.assertEqual(len(atts), 1)
        rsvp = await ehs.HostCalendarEventAttendees.update_rsvp(ev_due.id, "u2", "accepted")
        self.assertEqual(rsvp.status, "accepted")
        self.assertEqual(await ehs.HostCalendarEventAttendees.get_events_by_attendee("u2"), [ev_due.id])
        self.assertEqual(len(await ehs.HostCalendarEventAttendees.get_attendees_by_event(ev_due.id)), 1)

        # get_upcoming_events
        upcoming = await ehs.HostCalendarEvents.get_upcoming_events(now_ns, lookahead_ns=10 * 60 * _NS_PER_SECOND, grace_ns=0)
        self.assertEqual([e.id for e in upcoming], [ev_due.id])
        self.assertEqual(upcoming[0].user_timezone, "Europe/Paris")

        # Range, search, update, delete
        rng = await ehs.HostCalendarEvents.get_events_by_range("u1", now_ns, now_ns + 60 * 60 * _NS_PER_SECOND, [cal2.id])
        self.assertEqual(len(rng), 4)
        srch = await ehs.HostCalendarEvents.search_events("u1", query="Standup")
        self.assertEqual(srch["total"], 1)
        await ehs.HostCalendarEvents.update_event_by_id(ev_due.id, {"title": "Daily Standup"})
        self.assertTrue(await ehs.HostCalendarEvents.delete_event_by_id(ev_due.id))
        self.assertTrue(await ehs.HostCalendars.delete_calendar_by_id(cal2.id))

    async def test_automations_crud_and_five_scheduler_methods(self) -> None:
        self._seed_user("u1", "Alice", timezone="UTC")
        now_ns = int(datetime.datetime(2026, 5, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp() * _NS_PER_SECOND)
        auto = await ehs.HostAutomations.insert(
            "u1",
            {
                "name": "Hourly Digest",
                "folder_id": "fld_a",
                "data": {"prompt": "digest", "rrule": "FREQ=HOURLY;INTERVAL=1", "target": {"type": "chat"}},
            },
            next_run_at=now_ns - 10 * _NS_PER_SECOND,
        )
        self.assertEqual(await ehs.HostAutomations.count_by_user("u1"), 1)
        self.assertEqual(len(await ehs.HostAutomations.get_active_by_user("u1")), 1)
        self.assertEqual(await ehs.HostAutomations.clear_folder_ids("u1", ["fld_a"]), 1)

        # Run stale -> fail_stale_inflight_on_startup
        stale = await ehs.HostAutomationRuns.insert(auto.id, "running", chat_id="chat_1")
        self.assertTrue(await ehs.HostAutomations.has_inflight_run(auto.id))
        self.assertEqual(await ehs.HostAutomations.fail_stale_inflight_on_startup(), 1)
        stale_after = await ehs.HostAutomationRuns.get_latest(auto.id)
        self.assertEqual(stale_after.id, stale.id)
        self.assertEqual(stale_after.status, "error")
        self.assertFalse(await ehs.HostAutomations.has_inflight_run(auto.id))

        # claim_due atomique + recalcul RRULE next_run_at
        claimed = await ehs.HostAutomations.claim_due(now_ns=now_ns, limit=10)
        self.assertEqual([a.id for a in claimed], [auto.id])
        self.assertIsNotNone(claimed[0].next_run_at)
        self.assertGreater(claimed[0].next_run_at, now_ns)
        # Second claim immédiat : rien à réclamer
        self.assertEqual(await ehs.HostAutomations.claim_due(now_ns=now_ns, limit=10), [])

        # set_target_chat_id
        self.assertTrue(await ehs.HostAutomations.set_target_chat_id(auto.id, "chat_target_9"))
        reloaded = await ehs.HostAutomations.get_by_id(auto.id)
        self.assertEqual(reloaded.data["target"]["chat_id"], "chat_target_9")

        # Queued runs + fail_queued_for_chat + batch + range
        qrun = await ehs.HostAutomationRuns.insert(auto.id, "queued", chat_id="chat_target_9")
        self.assertEqual(await ehs.HostAutomationRuns.list_queued_chat_ids(), ["chat_target_9"])
        self.assertEqual((await ehs.HostAutomationRuns.get_next_queued_for_chat("chat_target_9")).id, qrun.id)
        self.assertEqual((await ehs.HostAutomationRuns.get_latest_batch([auto.id]))[auto.id].id, qrun.id)
        self.assertEqual(len(await ehs.HostAutomationRuns.get_runs_by_user_range("u1", 0, int(time.time_ns()) + _NS_PER_SECOND)), 2)
        self.assertEqual(await ehs.HostAutomationRuns.fail_queued_for_chat("chat_target_9"), [qrun.id])

        # pause_by_id avec reason
        self.assertTrue(await ehs.HostAutomations.pause_by_id(auto.id, reason="Quota exhausted"))
        paused = await ehs.HostAutomations.get_by_id(auto.id)
        self.assertFalse(paused.is_active)
        self.assertEqual(paused.meta.get("pause_reason"), "Quota exhausted")

        # toggle / update / delete
        self.assertTrue((await ehs.HostAutomations.toggle(auto.id, next_run_at=now_ns + 60)).is_active)
        self.assertIsNotNone(await ehs.HostAutomations.update_last_run_at(auto.id, now_ns))
        self.assertTrue(await ehs.HostAutomations.delete(auto.id))


class TestV7QuotasAndSsoSecret(unittest.TestCase):
    """Test 9 : Quotas ECHO_MAX_USERS=0/>0 & X-Echo-Sso-Secret (F-D1-05, F-D1-42, F-D1-44)."""

    def test_auth_server_user_cap_unlimited_and_capped(self) -> None:
        auth_path = REPO_ROOT / "24-docker-echo-auth-manager" / "auth_server.py"
        src = auth_path.read_text(encoding="utf-8")
        self.assertIn('os.environ.get("ECHO_MAX_USERS", "0")', src)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "auth.db"
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute("CREATE TABLE users (email TEXT PRIMARY KEY)")
                conn.executemany(
                    "INSERT INTO users (email) VALUES (?)",
                    [(f"u{i}@example.test",) for i in range(1, 61)],
                )
                conn.commit()

            @contextmanager
            def _open_auth_db(readonly: bool = False):
                conn = sqlite3.connect(str(db_path))
                try:
                    yield conn
                finally:
                    conn.close()

            ns_unlim = _extract_function_namespace(
                auth_path,
                {"_is_within_user_cap"},
                {"MAX_ECHO_USERS": 0, "_open_auth_db": _open_auth_db},
            )
            self.assertTrue(ns_unlim["_is_within_user_cap"]("u100@example.test"))

            ns_cap = _extract_function_namespace(
                auth_path,
                {"_is_within_user_cap"},
                {"MAX_ECHO_USERS": 2, "_open_auth_db": _open_auth_db},
            )
            self.assertTrue(ns_cap["_is_within_user_cap"]("u1@example.test"))
            self.assertTrue(ns_cap["_is_within_user_cap"]("u2@example.test"))
            self.assertFalse(ns_cap["_is_within_user_cap"]("u3@example.test"))

    def test_admin_manager_quota_and_sso_secret(self) -> None:
        cfg_path = REPO_ROOT / "20-docker-admin-manager" / "core" / "config.py"
        routes_path = REPO_ROOT / "20-docker-admin-manager" / "routes" / "routes.py"
        prune_path = REPO_ROOT / "20-docker-admin-manager" / "services" / "semantic_pruning.py"

        self.assertIn('os.environ.get("ECHO_MAX_USERS", "0")', cfg_path.read_text(encoding="utf-8"))
        prune_src = prune_path.read_text(encoding="utf-8")
        self.assertIn("X-Echo-Sso-Secret", prune_src)
        self.assertIn('get_instance_secret("ECHO_SSO_SECRET")', prune_src)

        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE users (email TEXT PRIMARY KEY)")
            conn.executemany(
                "INSERT INTO users (email) VALUES (?)",
                [(f"u{i}@example.test",) for i in range(60)],
            )
            ns_unlim = _extract_function_namespace(routes_path, {"_get_auth_user_quota"}, {"MAX_ECHO_USERS": 0})
            self.assertEqual(ns_unlim["_get_auth_user_quota"](conn), (60, 0, False))

        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE users (email TEXT PRIMARY KEY)")
            conn.executemany(
                "INSERT INTO users (email) VALUES (?)",
                [("u1@example.test",), ("u2@example.test",)],
            )
            ns_cap = _extract_function_namespace(routes_path, {"_get_auth_user_quota"}, {"MAX_ECHO_USERS": 2})
            self.assertEqual(ns_cap["_get_auth_user_quota"](conn), (2, 2, True))

    def test_compose_and_globals_wire_max_users_and_sso_secret(self) -> None:
        stack_txt = (REPO_ROOT / "01-config" / "stack-echo.yml").read_text(encoding="utf-8")
        bw_txt = (REPO_ROOT / "01-config" / "bunkerweb-stack.yml").read_text(encoding="utf-8")
        globals_txt = (REPO_ROOT / "00-echo-scripts" / "echo-globals.sh").read_text(encoding="utf-8")

        self.assertIn("ECHO_MAX_USERS=${ECHO_MAX_USERS:-0}", stack_txt)
        self.assertIn("ECHO_SSO_SECRET=${ECHO_SSO_SECRET:-}", stack_txt)
        self.assertIn("X-Echo-Sso-Secret", stack_txt)
        self.assertIn("$$upstream_http_x_echo_sso_secret", stack_txt)
        self.assertIn("ECHO_MAX_USERS=${ECHO_MAX_USERS:-0}", bw_txt)
        self.assertIsNotNone(re.search(r'ECHO_MAX_USERS="0"', globals_txt))


if __name__ == "__main__":
    unittest.main()
