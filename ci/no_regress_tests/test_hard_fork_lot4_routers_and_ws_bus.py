# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Hard Fork Lot 4 — Routers, Host Store & Sovereign WS Bus Tests
author: Wilfried BARNAVON
version: 6.68.21.1
description: Suite anti-régression Lot 4 (AST Pass #8, echo_host_store, EchoWindowManager, EchoEvents, echo_tasks, print_pdf_action).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.21.1: Création de la suite complète Lot 4 (AST Pass #8, DAO echo_host_store, bus WS souverain, replay & timeout).

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = ROOT / "14-owui-libs"
ACTIONS_DIR = ROOT / "13-owui-actions"
ECHO_BACKEND_DIR = ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import init_host_webui_db, load_module_from_path  # noqa: E402
import echo_constants  # noqa: E402
import echo_events  # noqa: E402
import echo_host_store as hs  # noqa: E402
import echo_tasks  # noqa: E402
import echo_ui  # noqa: E402
import echo_window_manager as ewm  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    if str(ACTIONS_DIR) not in sys.path:
        sys.path.insert(0, str(ACTIONS_DIR))


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_audit_module():
    return load_module_from_path(
        "audit_kiss_ssot_lot4",
        ROOT / "ci" / "audit_kiss_ssot.py",
        cache=False,
    )


def _init_webui_schema(db_path: Path) -> None:
    init_host_webui_db(db_path, include_chat_message_data=False)


class TestLot4AstBoundary(unittest.TestCase):
    def test_echo_backend_has_zero_forbidden_imports(self) -> None:
        audit_mod = _load_audit_module()
        errs: list[str] = []
        scanned = audit_mod.audit_echo_backend_orm_boundary(ECHO_BACKEND_DIR, errs, base_root=ROOT)
        self.assertGreaterEqual(scanned, 28)
        self.assertEqual(errs, [])

    def test_pass8_detects_synthetic_violations(self) -> None:
        audit_mod = _load_audit_module()
        with tempfile.TemporaryDirectory() as tmp:
            fake_echo = Path(tmp) / "echo"
            fake_echo.mkdir()
            (fake_echo / "bad.py").write_text(
                "import importlib\n"
                "import open_webui.models.chats\n"
                "from sqlalchemy import select\n"
                "importlib.import_module('open_webui.config')\n",
                encoding="utf-8",
            )
            errs: list[str] = []
            audit_mod.audit_echo_backend_orm_boundary(fake_echo, errs, base_root=Path(tmp))
            self.assertEqual(len(errs), 3)
            self.assertTrue(all(e.startswith("ECHO_BACKEND_ORM_IMPORT_FORBIDDEN:") for e in errs))
            joined = "\n".join(errs)
            self.assertIn("open_webui.models.chats", joined)
            self.assertIn("sqlalchemy", joined)
            self.assertIn("open_webui.config", joined)


class TestLot4HostStoreExtensions(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "webui.db"
        _init_webui_schema(self.db_path)
        self._env = mock.patch.dict(
            os.environ,
            {
                "ECHO_WEBUI_DB_PATH": str(self.db_path),
                "ENABLE_PERSISTENT_CONFIG": "true",
                "ENABLE_OAUTH_PERSISTENT_CONFIG": "false",
                "ENABLE_ADMIN_CHAT_ACCESS": "false",
            },
            clear=False,
        )
        self._saved_defaults = dict(hs.HostConfig.DEFAULTS)
        self._saved_persistent = hs.HostConfig.PERSISTENT_ENABLED
        self._saved_oauth_persistent = hs.HostConfig.OAUTH_PERSISTENT_ENABLED
        hs.HostConfig.DEFAULTS = {}
        hs.HostConfig.PERSISTENT_ENABLED = None
        hs.HostConfig.OAUTH_PERSISTENT_ENABLED = None
        self._env.start()
        hs.reset_host_runtime()

    def tearDown(self) -> None:
        hs.reset_host_runtime()
        hs.HostConfig.DEFAULTS = self._saved_defaults
        hs.HostConfig.PERSISTENT_ENABLED = self._saved_persistent
        hs.HostConfig.OAUTH_PERSISTENT_ENABLED = self._saved_oauth_persistent
        self._env.stop()
        self._tmp.cleanup()

    async def test_config_upsert_and_oauth_flag(self) -> None:
        await hs.HostConfig.upsert({"ui.name": "ECHO", "oauth.client_secret": "secret"})
        self.assertEqual(await hs.HostConfig.get("ui.name"), "ECHO")
        # ENABLE_OAUTH_PERSISTENT_CONFIG=false -> en mémoire (DEFAULTS) uniquement, absent de SQLite
        self.assertEqual(await hs.HostConfig.get("oauth.client_secret"), "secret")
        with hs.open_webui_db(readonly=True) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key = ?", ("oauth.client_secret",)
            ).fetchone()
            self.assertIsNone(row)
        with mock.patch.dict(os.environ, {"ENABLE_OAUTH_PERSISTENT_CONFIG": "true"}):
            await hs.HostConfig.upsert({"oauth.client_secret": "ok"})
            self.assertEqual(await hs.HostConfig.get("oauth.client_secret"), "ok")
        with hs.open_webui_db(readonly=True) as conn:
            row = conn.execute(
                "SELECT value FROM config WHERE key = ?", ("oauth.client_secret",)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(hs.HostConfig._decode_config_value(row["value"]), "ok")

    async def test_auths_and_users_crud(self) -> None:
        u1 = await hs.HostAuths.insert_new_auth("alice@example.com", "pw1", "Alice", role="user")
        u2 = await hs.HostAuths.insert_new_auth("admin@example.com", "pw2", "Admin", role="admin")
        self.assertIsNotNone(u1)
        self.assertIsNotNone(u2)
        dup = await hs.HostAuths.insert_new_auth("alice@example.com", "pw3", "Dup", role="user")
        self.assertIsNone(dup)

        found = await hs.HostUsers.get_user_by_email("ALICE@EXAMPLE.COM")
        self.assertEqual(found.id, u1.id)
        admin = await hs.HostUsers.get_super_admin_user()
        self.assertEqual(admin.id, u2.id)

        await hs.HostUsers.update_user_role_by_id(u1.id, "admin")
        self.assertEqual((await hs.HostUsers.get_user_by_id(u1.id)).role, "admin")
        await hs.HostUsers.update_user_profile_image_url_by_id(u1.id, "javascript:alert(1)")
        self.assertEqual((await hs.HostUsers.get_user_by_id(u1.id)).profile_image_url, "/user.png")

        await hs.HostUsers.update_user_by_id(u1.id, {"email": "alice2@example.com"})
        self.assertEqual((await hs.HostAuths.get_auth_by_id(u1.id)).email, "alice2@example.com")
        by_ids = await hs.HostUsers.get_users_by_user_ids([u1.id, u2.id])
        self.assertEqual({u.id for u in by_ids}, {u1.id, u2.id})
        listed = await hs.HostUsers.list_users_by_roles(("admin",))
        self.assertEqual(len(listed), 2)

    async def test_access_grants_recursive_groups_and_anyone(self) -> None:
        with closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute('INSERT INTO "group" (id, name, parent_id) VALUES (?, ?, ?)', ("g_parent", "Parent", None))
            conn.execute('INSERT INTO "group" (id, name, parent_id) VALUES (?, ?, ?)', ("g_child", "Child", "g_parent"))
            conn.execute("INSERT INTO group_member (group_id, user_id) VALUES (?, ?)", ("g_child", "u1"))
            conn.commit()

        await hs.HostAccessGrants.grant_access("echo_channel", "c1", "group", "g_parent", "read")
        self.assertTrue(await hs.HostAccessGrants.has_access("u1", "echo_channel", "c1", "read"))
        self.assertEqual(
            await hs.HostAccessGrants.get_accessible_resource_ids("u1", "echo_channel", ["c1", "c2"], "read"),
            {"c1"},
        )
        await hs.HostAccessGrants.set_access_grants(
            "tool",
            "t1",
            [
                {"principal_type": "anyone", "principal_id": "*", "permission": "read"},
                {"principal_type": "user", "principal_id": "u1", "permission": "read"},
                {"principal_type": "user", "principal_id": "u1", "permission": "read"},
            ],
        )
        self.assertTrue(await hs.HostAccessGrants.has_access("u1", "tool", "t1", "read"))
        self.assertTrue(await hs.HostAccessGrants.revoke_access("tool", "t1", "user", "u1", "read"))
        self.assertEqual(await hs.HostAccessGrants.revoke_all_access("echo_channel", "c1"), 1)
        self.assertFalse(await hs.HostAccessGrants.has_access("u1", "echo_channel", "c1", "read"))

    async def test_tools_functions_models_crud(self) -> None:
        mod_stub = types.SimpleNamespace(valves=types.SimpleNamespace(model_dump=lambda: {"timeout": 10}))
        t_form = hs.HostToolForm(
            id="my_tool",
            name="My Tool",
            content="class Tools: pass",
            meta=hs.HostToolMeta(description="desc", has_user_valves=True),
            access_grants=[{"principal_type": "user", "principal_id": "*", "permission": "read"}],
        )
        inserted = await hs.HostTools.insert_new_tool("owner", t_form, [{"name": "run"}], module=mod_stub)
        self.assertEqual(inserted.id, "my_tool")
        self.assertEqual(inserted.valves, {"timeout": 10})
        self.assertEqual(len(await hs.HostTools.get_tools(user_id="guest", active_only=True)), 1)
        updated = await hs.HostTools.update_tool_by_id("my_tool", {"name": "Renamed"}, user_id="owner")
        self.assertEqual(updated.name, "Renamed")
        self.assertTrue(await hs.HostTools.delete_tool_by_id("my_tool"))
        self.assertIsNone(await hs.HostTools.get_tool_by_id("my_tool"))

        f_form = hs.HostFunctionForm(
            id="my_pipe",
            name="My Pipe",
            content="class Pipe: pass",
            meta=hs.HostFunctionMeta(description="pipe"),
        )
        fn = await hs.HostFunctions.insert_new_function("owner", "pipe", f_form, module=mod_stub)
        self.assertEqual(fn.type, "pipe")
        with closing(sqlite3.connect(str(self.db_path))) as conn:
            hist_cnt = conn.execute("SELECT COUNT(*) FROM function_history").fetchone()[0]
        self.assertEqual(hist_cnt, 0)
        await hs.HostFunctions.update_function_by_id("my_pipe", {"is_active": True})
        self.assertEqual(len(await hs.HostFunctions.get_functions(active_only=True)), 1)
        self.assertTrue(await hs.HostFunctions.delete_function_by_id("my_pipe"))

        m1 = hs.HostModelModel("m1", "owner", "base", "M1", {"temperature": 0.5}, {"tags": ["a"]})
        m2 = hs.HostModelModel("m2", "owner", "base", "M2", {}, {})
        await hs.HostModels.sync_models("owner", [m1, m2])
        m1_upd = hs.HostModelModel("m1", "owner", "base", "M1v2", {"temperature": 0.2}, {})
        synced = await hs.HostModels.sync_models("owner", [m1_upd])
        self.assertEqual([m.id for m in synced], ["m1"])
        self.assertEqual(synced[0].name, "M1v2")

    async def test_ddl_chat_messages_and_chats_atomic(self) -> None:
        self.assertTrue(hs.ensure_chat_message_data_column())
        self.assertFalse(hs.ensure_chat_message_data_column())

        with closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute(
                "INSERT INTO file (id, user_id, data, created_at, updated_at) VALUES (?, ?, ?, 1, 1)",
                ("f_keep", "u1", json.dumps({"content": "keep_me"})),
            )
            conn.execute(
                "INSERT INTO file (id, user_id, data, created_at, updated_at) VALUES (?, ?, ?, 2, 2)",
                ("f_drop", "u1", json.dumps({"content": "drop_me", "ok": 1})),
            )
            conn.execute("INSERT INTO knowledge_file (knowledge_id, file_id) VALUES (?, ?)", ("k1", "f_keep"))
            conn.commit()
        purged = hs.ensure_file_table_indexes_and_purge_legacy_content(
            ["CREATE INDEX IF NOT EXISTS ix_file_test ON file (created_at DESC)"],
            purge_content=True,
        )
        self.assertEqual(purged, 1)
        with closing(sqlite3.connect(str(self.db_path))) as conn:
            keep_data = json.loads(conn.execute("SELECT data FROM file WHERE id='f_keep'").fetchone()[0])
            drop_data = json.loads(conn.execute("SELECT data FROM file WHERE id='f_drop'").fetchone()[0])
        self.assertEqual(keep_data["content"], "keep_me")
        self.assertNotIn("content", drop_data)

        chat = await hs.HostChats.insert_new_chat(
            "c_chan",
            "owner",
            hs.HostChatForm(chat={"title": "Channel", "files": [{"id": "f1"}, {"id": "f2"}]}),
            internal_meta={"is_channel": True, "channel": {"members": {}}},
        )
        self.assertIsNotNone(chat)
        await hs.HostAccessGrants.grant_access("echo_channel", "c_chan", "user", "guest", "read")
        self.assertTrue(await hs.HostChats.has_chat_access("c_chan", {"id": "owner", "role": "user"}))
        self.assertTrue(await hs.HostChats.has_chat_access("c_chan", {"id": "guest", "role": "user"}))
        self.assertFalse(await hs.HostChats.has_chat_access("c_chan", {"id": "stranger", "role": "user"}))
        self.assertIsNotNone(await hs.HostChats.get_accessible_chat_by_id("c_chan", {"id": "guest", "role": "user"}))
        self.assertEqual([c.id for c in await hs.HostChats.list_user_channel_chats("guest")], ["c_chan"])

        with closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute("INSERT INTO chat_file (chat_id, file_id) VALUES (?, ?)", ("c_chan", "f1"))
            conn.commit()
        detached = await hs.HostChats.detach_files_from_chat("c_chan", ["f1"])
        self.assertEqual(detached, ["f1"])

        with closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.execute("UPDATE chat SET updated_at = 100 WHERE id = 'c_chan'")
            conn.commit()
        await hs.HostChats.update_chat_meta_atomic("c_chan", lambda m: {**m, "k": 1}, touch=False)
        self.assertEqual((await hs.HostChats.get_chat_metadata_by_id("c_chan")).updated_at, 100)
        await hs.HostChats.update_chat_meta_atomic("c_chan", lambda m: {**m, "k": 2}, touch=True)
        self.assertGreater((await hs.HostChats.get_chat_metadata_by_id("c_chan")).updated_at, 100)

        turn1 = await hs.HostChats.append_message_to_chat_history_atomic(
            "c_chan", "m1", {"role": "user", "content": "hi", "user_id": "owner"}
        )
        turn2 = await hs.HostChats.append_message_to_chat_history_atomic(
            "c_chan", "m2", {"role": "assistant", "content": "yo", "user_id": "owner"}
        )
        self.assertEqual(turn1["currentId"], "m1")
        self.assertEqual(turn2["parentId"], "m1")
        self.assertEqual(turn2["messages"]["m1"]["childrenIds"], ["m2"])

        with closing(sqlite3.connect(str(self.db_path))) as conn:
            raw_ids = {r[0] for r in conn.execute("SELECT id FROM chat_message WHERE chat_id='c_chan'").fetchall()}
        self.assertEqual(raw_ids, {"c_chan-m1", "c_chan-m2"})
        mapped = await hs.HostChatMessages.get_messages_map_by_message_ids("c_chan", ["m1"])
        self.assertEqual(mapped["m1"]["childrenIds"], ["m2"])
        await hs.HostChatMessages.upsert_message("m1", "c_chan", "owner", {"content": "edited"})
        self.assertEqual((await hs.HostChats.get_message_by_id_and_message_id("c_chan", "m1"))["content"], "edited")
        self.assertTrue(await hs.HostChats.delete_chat_by_id("c_chan"))


class TestLot4SovereignWsBus(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "webui.db"
        _init_webui_schema(self.db_path)
        self._env = mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(self.db_path)}, clear=False)
        self._env.start()
        self.wm = ewm.EchoWindowManager()
        hs.reset_host_runtime()

    def tearDown(self) -> None:
        hs.reset_host_runtime()
        self._env.stop()
        self._tmp.cleanup()

    async def test_toast_and_tasks_with_fallback(self) -> None:
        emitted = []

        async def _emitter(evt):
            emitted.append(evt)

        with mock.patch.object(echo_events, "get_window_manager", return_value=self.wm):
            ev = echo_events.EchoEvents(emitter=_emitter, user_id="u1", chat_id="c1")
            await ev.toast("fallback msg", level="warning")
            self.assertEqual(emitted[-1]["type"], "notification")

            q = self.wm.subscribe("u1", "tab1")
            await ev.toast("ws msg", level="success", title="OK")
            frame = q.get_nowait()
            self.assertEqual(frame["type"], "echo_toast")
            self.assertEqual(frame["level"], "success")
            self.assertEqual(frame["content"], "ws msg")

        with mock.patch.object(echo_tasks, "get_window_manager", return_value=self.wm):
            await echo_tasks.sync_tasks_to_ui("c1", [{"id": "1", "content": "t", "status": "pending"}], user_id="u1")
            t_frame = q.get_nowait()
            self.assertEqual(t_frame["type"], "echo_chat_tasks")
            self.assertEqual(t_frame["chat_id"], "c1")
            self.assertEqual(len(t_frame["tasks"]), 1)

            self.wm.unsubscribe("u1", "tab1")
            await echo_tasks.sync_tasks_to_ui(
                "c1", [{"id": "1", "content": "t2", "status": "done"}], event_emitter=_emitter, user_id="u1"
            )
            self.assertEqual(emitted[-1]["type"], "chat:message:tasks")

    async def test_interaction_lifecycle_replay_and_authz(self) -> None:
        q = self.wm.subscribe("u1", "tab1")
        with (
            mock.patch.object(echo_events, "get_window_manager", return_value=self.wm),
            mock.patch.object(ewm, "get_window_manager", return_value=self.wm),
        ):
            ev = echo_events.EchoEvents(user_id="u1", chat_id="c1", message_id="m1")
            task = asyncio.create_task(ev.confirm("Title", "Proceed?", timeout_seconds=15))
            await asyncio.sleep(0.05)

            ev_pending = q.get_nowait()
            self.assertEqual(ev_pending["type"], "echo_chat_pending_approval")
            self.assertTrue(ev_pending["pending_approval"])
            self.assertTrue(ev_pending["active"])

            ev_req = q.get_nowait()
            self.assertEqual(ev_req["type"], "echo_interaction_request")
            self.assertEqual(ev_req["interaction_type"], "confirmation")
            iid = ev_req["interaction_id"]

            self.assertEqual(self.wm.get_pending_interaction_chat_ids(["c1", "c2"]), {"c1"})
            self.assertEqual(await hs.HostChatMessages.get_chat_ids_with_pending_approval(["c1", "c2"]), {"c1"})

            q2 = self.wm.subscribe("u1", "tab2")
            replayed_count = self.wm.replay_pending_interactions_for_client("u1", "tab2")
            self.assertEqual(replayed_count, 1)
            replayed = q2.get_nowait()
            self.assertEqual(replayed["interaction_id"], iid)
            self.assertEqual(replayed["interaction_type"], "confirmation")
            self.assertTrue(replayed["replayed"])
            self.assertLessEqual(replayed["timeout_ms"], 15000)

            denied = await self.wm.handle_rpc(
                "other_user", {"action": "interaction_response", "interaction_id": iid, "result": True}
            )
            self.assertEqual(denied["status"], "not_found")
            self.assertFalse(task.done())

            ok = await self.wm.handle_rpc(
                "u1", {"action": "interaction_response", "interaction_id": iid, "result": True}
            )
            self.assertEqual(ok["status"], "ok")
            self.assertIs(await task, True)

            done_ev = q.get_nowait()
            self.assertEqual(done_ev["type"], "echo_interaction_done")
            done_pending = q.get_nowait()
            self.assertEqual(done_pending["type"], "echo_chat_pending_approval")
            self.assertFalse(done_pending["pending_approval"])
            self.assertFalse(done_pending["active"])

    async def test_pending_approval_clear_preserves_active_when_tasks_running(self) -> None:
        q = self.wm.subscribe("u1", "tab1")
        fake_app = types.SimpleNamespace(state=types.SimpleNamespace(redis=None))
        hs.HostRuntime.register(app=fake_app, has_active_tasks=mock.AsyncMock(return_value=True))
        try:
            with (
                mock.patch.object(echo_events, "get_window_manager", return_value=self.wm),
                mock.patch.object(ewm, "get_window_manager", return_value=self.wm),
            ):
                ev = echo_events.EchoEvents(user_id="u1", chat_id="c1", message_id="m1")
                task = asyncio.create_task(ev.confirm("Title", "Proceed?", timeout_seconds=15))
                await asyncio.sleep(0.05)

                ev_pending = q.get_nowait()
                self.assertEqual(ev_pending["type"], "echo_chat_pending_approval")
                self.assertTrue(ev_pending["pending_approval"])
                self.assertTrue(ev_pending["active"])

                ev_req = q.get_nowait()
                iid = ev_req["interaction_id"]

                ok = await self.wm.handle_rpc(
                    "u1", {"action": "interaction_response", "interaction_id": iid, "result": True}
                )
                self.assertEqual(ok["status"], "ok")
                self.assertIs(await task, True)

                done_ev = q.get_nowait()
                self.assertEqual(done_ev["type"], "echo_interaction_done")
                done_pending = q.get_nowait()
                self.assertEqual(done_pending["type"], "echo_chat_pending_approval")
                self.assertFalse(done_pending["pending_approval"])
                self.assertTrue(done_pending["active"])
        finally:
            hs.HostRuntime.reset()

    async def test_interaction_timeout_and_print_pdf_action(self) -> None:
        q = self.wm.subscribe("u1", "tab1")
        with mock.patch.object(echo_events, "get_window_manager", return_value=self.wm):
            ev = echo_events.EchoEvents(user_id="u1", chat_id="c1")
            res = await self.wm.request_user_interaction("u1", "confirmation", {}, chat_id="c1", timeout_ms=1000)
            self.assertEqual(res, {"error": "Interaction timeout"})
            self.assertEqual(self.wm.get_pending_interaction_chat_ids(["c1"]), set())
            drained = []
            while not q.empty():
                drained.append(q.get_nowait())
            self.assertTrue(any(e["type"] == "echo_interaction_done" for e in drained))

            # Vérifie que confirm() retourne False sur timeout
            with mock.patch.object(self.wm, "request_user_interaction", return_value={"error": "Interaction timeout"}):
                self.assertIs(await ev.confirm("T", "M"), False)

        # print_pdf_action fonctionne sans __event_call__ si abonné WS actif
        import print_pdf_action  # noqa: E402

        action = print_pdf_action.Action()
        with (
            mock.patch.object(print_pdf_action, "get_window_manager", return_value=self.wm),
            mock.patch.object(echo_events, "get_window_manager", return_value=self.wm),
        ):
            pdf_task = asyncio.create_task(
                action.action(
                    {"chat_id": "c1", "id": "msg_1"},
                    __user__={"id": "u1"},
                    __metadata__={"chat_id": "c1", "message_id": "msg_1"},
                    __event_emitter__=None,
                    __event_call__=None,
                )
            )
            req_frame = None
            for _ in range(40):
                await asyncio.sleep(0.02)
                while not q.empty():
                    item = q.get_nowait()
                    if item["type"] == "echo_interaction_request":
                        req_frame = item
                        break
                if req_frame is not None:
                    break
            self.assertIsNotNone(req_frame)
            self.assertEqual(req_frame["interaction_type"], "echo:print_message")
            self.assertEqual(req_frame["data"]["selector"], "#message-msg_1")
            await self.wm.handle_rpc(
                "u1",
                {
                    "action": "interaction_response",
                    "interaction_id": req_frame["interaction_id"],
                    "result": {"success": True},
                },
            )
            await pdf_task


class TestUctpEradicationStatic(unittest.TestCase):
    """Vérifications statiques et d'introspection sur la suppression d'UCTP."""

    def test_echo_events_uctp_methods_removed(self) -> None:
        removed = (
            "emit_execute",
            "call_execute",
            "_wrap_wm_js",
            "_build_uctp_frames",
            "_call_via_socket_caller",
            "_reassemble_uctp_payload",
        )
        for attr in removed:
            self.assertFalse(
                hasattr(echo_events.EchoEvents, attr),
                f"EchoEvents.{attr} devrait avoir été supprimé",
            )

    def test_echo_window_manager_uctp_removed(self) -> None:
        wm = ewm.EchoWindowManager()
        for attr in (
            "register_exec",
            "_broadcast_execute",
            "emit_js",
            "call_js",
            "_pending_calls",
            "_recent_execs",
        ):
            self.assertFalse(
                hasattr(wm, attr),
                f"EchoWindowManager.{attr} devrait avoir été supprimé",
            )

    def test_echo_constants_uctp_chunk_size_removed(self) -> None:
        self.assertFalse(hasattr(echo_constants, "ECHO_UCTP_CHUNK_SIZE"))

    def test_echo_ui_print_isolation_and_window_echowm_removed(self) -> None:
        self.assertFalse(hasattr(echo_ui.EchoUI, "get_print_isolation_js"))
        media_js = echo_ui.EchoUI.get_media_export_js()
        self.assertNotIn("window.EchoWM", media_js)

    def test_chat_svelte_no_execute_no_new_function(self) -> None:
        chat_svelte = (
            ROOT
            / "16-docker-echo-webui"
            / "src"
            / "lib"
            / "components"
            / "chat"
            / "Chat.svelte"
        )
        echo_store = (
            ROOT
            / "16-docker-echo-webui"
            / "src"
            / "lib"
            / "stores"
            / "echo"
            / "index.ts"
        )
        content = chat_svelte.read_text(encoding="utf-8")
        store_content = echo_store.read_text(encoding="utf-8")
        self.assertNotIn("type === 'execute'", content)
        self.assertNotIn("new Function(", content)
        self.assertIn("echo:print_message", store_content)


class TestUctpEradicationAsync(unittest.IsolatedAsyncioTestCase):
    """Tests unitaires asynchrones sur handle_rpc, print_pdf_action et echo_chat_cloned_event."""

    async def test_window_manager_handle_rpc_ignores_rpc_result(self) -> None:
        wm = ewm.EchoWindowManager()
        res = await wm.handle_rpc(
            user_id="u1",
            payload={"action": "rpc_result", "exec_id": "e1", "result": 1},
        )
        self.assertEqual(res, {"status": "ignored"})

    async def test_print_pdf_action_variants(self) -> None:
        mod = load_module_from_path(
            "test_print_pdf_action_mod",
            ROOT / "13-owui-actions" / "print_pdf_action.py",
            cache=False,
        )
        action = mod.Action()
        body = {"id": "msg_123", "chat_id": "chat_1"}
        meta = {"chat_id": "chat_1", "message_id": "msg_123"}
        user = {"id": "u1"}

        # 1. Succès
        emitted: list[dict] = []
        called: list[dict] = []

        async def emitter(evt: dict) -> None:
            emitted.append(evt)

        async def caller_ok(evt: dict) -> dict:
            called.append(evt)
            return {"success": True}

        await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter,
            __event_call__=caller_ok,
        )
        self.assertEqual(
            called,
            [
                {
                    "type": "echo:print_message",
                    "data": {"selector": "#message-msg_123"},
                }
            ],
        )
        self.assertTrue(
            any(
                e.get("type") == "status" and e.get("data", {}).get("kind") == "running"
                for e in emitted
            )
        )
        self.assertTrue(
            any(
                e.get("type") == "status" and e.get("data", {}).get("kind") == "running_clear"
                for e in emitted
            )
        )

        # 2. Échec explicite {"success": False, "error": "boom"}
        emitted_err: list[dict] = []

        async def emitter_err(evt: dict) -> None:
            emitted_err.append(evt)

        async def caller_fail(evt: dict) -> dict:
            return {"success": False, "error": "boom"}

        await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter_err,
            __event_call__=caller_fail,
        )
        self.assertTrue(
            any(
                e.get("type") == "status" and e.get("data", {}).get("kind") == "error"
                for e in emitted_err
            )
        )
        self.assertTrue(
            any(
                e.get("type") == "notification"
                and e.get("data", {}).get("type") == "error"
                and "boom" in str(e.get("data", {}).get("content", ""))
                for e in emitted_err
            )
        )

        # 3. Retour None
        emitted_none: list[dict] = []

        async def emitter_none(evt: dict) -> None:
            emitted_none.append(evt)

        async def caller_none(evt: dict) -> None:
            return None

        await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter_none,
            __event_call__=caller_none,
        )
        self.assertTrue(
            any(
                e.get("type") == "status" and e.get("data", {}).get("kind") == "error"
                for e in emitted_none
            )
        )
        self.assertTrue(
            any(
                e.get("type") == "notification"
                and e.get("data", {}).get("type") == "error"
                for e in emitted_none
            )
        )

        # 4. __event_call__=None
        emitted_no_call: list[dict] = []

        async def emitter_no_call(evt: dict) -> None:
            emitted_no_call.append(evt)

        res_no_call = await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter_no_call,
            __event_call__=None,
        )
        self.assertIsNone(res_no_call)
        self.assertTrue(
            any(
                e.get("type") == "notification"
                and e.get("data", {}).get("type") == "error"
                for e in emitted_no_call
            )
        )

    async def test_echo_chat_cloned_event_hud_sequence(self) -> None:
        mod = load_module_from_path(
            "test_echo_chat_cloned_event_mod",
            ROOT / "15-owui-events" / "echo_chat_cloned_event.py",
            cache=False,
        )
        sent_payloads: list[tuple[str, dict]] = []

        class _FakeWM:
            async def send_to_user(self, uid: str, payload: dict) -> None:
                sent_payloads.append((uid, payload))

        def _fake_sync(
            user_id,
            orig_chat_id,
            new_chat_id,
            forked_from_msg_id,
            progress_cb,
            live_ids,
            _unused,
            lang,
        ):
            return 0, False

        async def _fake_dup(*args, **kwargs):
            return None

        event_handler = mod.Event()
        payload = {
            "actor": {"id": "user_42"},
            "subject": {"id": "chat_new"},
            "data": {"original_chat_id": "chat_orig"},
        }

        with (
            mock.patch.object(mod, "get_window_manager", return_value=_FakeWM()),
            mock.patch.object(mod, "sync_cloned_session", side_effect=_fake_sync),
            mock.patch.object(mod, "duplicate_session_rag", side_effect=_fake_dup),
        ):
            await event_handler.event(payload, __event_name__="chat.cloned")

        self.assertGreaterEqual(len(sent_payloads), 3)
        self.assertTrue(all(uid == "user_42" for uid, _ in sent_payloads))
        hud_msgs = [p for _, p in sent_payloads]
        self.assertTrue(all(p.get("type") == "echo_clone_hud" for p in hud_msgs))
        actions = [p.get("action") for p in hud_msgs]
        self.assertEqual(actions[0], "mount")
        self.assertIn("update", actions[1:-1])
        self.assertEqual(actions[-1], "close")

    async def test_echo_chat_cloned_event_closes_hud_on_error(self) -> None:
        mod = load_module_from_path(
            "test_echo_chat_cloned_event_err_mod",
            ROOT / "15-owui-events" / "echo_chat_cloned_event.py",
            cache=False,
        )
        sent_payloads: list[tuple[str, dict]] = []

        class _FakeWM:
            async def send_to_user(self, uid: str, payload: dict) -> None:
                sent_payloads.append((uid, payload))

        def _failing_sync(*args, **kwargs):
            raise RuntimeError("sync boom")

        event_handler = mod.Event()
        payload = {
            "actor": {"id": "user_99"},
            "subject": {"id": "chat_new"},
            "data": {"original_chat_id": "chat_orig"},
        }

        with (
            mock.patch.object(mod, "get_window_manager", return_value=_FakeWM()),
            mock.patch.object(mod, "sync_cloned_session", side_effect=_failing_sync),
        ):
            await event_handler.event(payload, __event_name__="chat.cloned")

        actions = [p.get("action") for _, p in sent_payloads]
        self.assertEqual(actions, ["mount", "close"])
        self.assertTrue(all(uid == "user_99" for uid, _ in sent_payloads))


if __name__ == "__main__":
    unittest.main()
