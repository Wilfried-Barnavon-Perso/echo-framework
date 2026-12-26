# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Micro-Lot 1 & Micro-Lot 2 : Codex RO/Delete, AEC, Qdrant, Vault symlinks & Chats."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest import mock

import httpx
from fastapi import FastAPI

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _codex_test_helpers import (  # noqa: E402
    BACKEND_DIR,
    IsolatedCodexTestMixin,
    cleanup_loaded_modules,
    ensure_libs_sys_path,
    load_codex_router_module,
    load_echo_storage_module,
    load_module_with_stubs,
)

ensure_libs_sys_path()

import echo_aec  # noqa: E402
import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_gemini_client  # noqa: E402
import echo_rag  # noqa: E402
import echo_ingestion  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeCol:
    """Colonne SQLAlchemy factice supportant ==, .in_(), .isnot(), .desc(), .asc()."""

    def __init__(self, table: str, name: str):
        self.table = table
        self.name = name

    def __eq__(self, other):  # type: ignore[override]
        return ("eq", self.table, self.name, other)

    def in_(self, values):
        return ("in", self.table, self.name, list(values))

    def isnot(self, value):
        return ("isnot", self.table, self.name, value)

    def desc(self):
        return ("desc", self.table, self.name)

    def asc(self):
        return ("asc", self.table, self.name)


class _FakeQuery:
    """Requête SELECT/DELETE minimale pour capturer les filtres passés par ChatTable."""

    def __init__(self, kind: str, target):
        self.kind = kind
        self.target = target
        self.filters: tuple = ()

    def filter(self, *conds):
        self.filters = conds
        return self

    def filter_by(self, **kwargs):
        self.filters = tuple(kwargs.items())
        return self

    def order_by(self, *args):
        return self

    def join(self, *args, **kwargs):
        return self


def _load_chats_module():
    """Charge open_webui/models/chats.py avec stubs SQLAlchemy & open_webui.*."""
    mod_name = "echo_test_models_chats"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    class _BaseMeta(type):
        def __new__(mcs, name, bases, namespace):
            cls = super().__new__(mcs, name, bases, namespace)
            tbl = namespace.get("__tablename__", name.lower())
            for attr_name, attr_val in list(namespace.items()):
                if isinstance(attr_val, _FakeCol):
                    setattr(cls, attr_name, _FakeCol(tbl, attr_name))
            return cls

    Base = _BaseMeta("Base", (), {})

    sa_mod = types.ModuleType("sqlalchemy")
    sa_mod.JSON = object
    sa_mod.BigInteger = object
    sa_mod.Boolean = object
    sa_mod.String = object
    sa_mod.Text = object
    sa_mod.Column = lambda *args, **kwargs: _FakeCol("col", "col")
    sa_mod.ForeignKey = lambda *args, **kwargs: None
    sa_mod.Index = lambda *args, **kwargs: None
    sa_mod.UniqueConstraint = lambda *args, **kwargs: None
    sa_mod.and_ = lambda *args: ("and", args)
    sa_mod.or_ = lambda *args: ("or", args)
    sa_mod.func = types.SimpleNamespace(count=lambda *a: None)
    sa_mod.text = lambda s: ("text", s)
    sa_mod.select = lambda target: _FakeQuery("select", target)
    sa_mod.delete = lambda target: _FakeQuery("delete", target)
    sa_mod.update = lambda target: _FakeQuery("update", target)
    sa_mod.exists = lambda *a, **kw: ("exists", a)

    sa_ext = types.ModuleType("sqlalchemy.ext")
    sa_asyncio = types.ModuleType("sqlalchemy.ext.asyncio")
    sa_asyncio.AsyncSession = type("AsyncSession", (), {})

    sa_orm = types.ModuleType("sqlalchemy.orm")
    sa_orm_attrs = types.ModuleType("sqlalchemy.orm.attributes")
    sa_orm_attrs.flag_modified = mock.MagicMock()

    sa_sql = types.ModuleType("sqlalchemy.sql")
    sa_sql.case = lambda *a, **kw: ("case", a)
    sa_sql.exists = sa_mod.exists
    sa_sql_expr = types.ModuleType("sqlalchemy.sql.expression")
    sa_sql_expr.bindparam = lambda *a, **kw: None

    owui_pkg = types.ModuleType("open_webui")
    env_stub = types.ModuleType("open_webui.env")
    env_stub.ENABLE_ADMIN_CHAT_ACCESS = False

    internal_pkg = types.ModuleType("open_webui.internal")
    db_stub = types.ModuleType("open_webui.internal.db")
    db_stub.Base = Base
    db_stub.JSONField = object
    db_stub.async_engine = types.SimpleNamespace(dialect=types.SimpleNamespace(name="postgresql"))
    db_stub.get_async_db = mock.MagicMock()
    db_stub.get_async_db_context = mock.MagicMock()

    models_pkg = types.ModuleType("open_webui.models")
    chat_views_stub = types.ModuleType("open_webui.models.chat_views")
    chat_views_stub.ChatViewState = type("ChatViewState", (), {})
    notif_stub = types.ModuleType("open_webui.models.notifications")
    notif_stub.emit_changes = mock.AsyncMock()
    comments_stub = types.ModuleType("open_webui.models.comments")
    comments_stub.delete_resource_comments = mock.AsyncMock()
    grants_stub = types.ModuleType("open_webui.models.access_grants")
    grants_stub.AccessGrants = type("AccessGrants", (), {})
    auto_stub = types.ModuleType("open_webui.models.automations")
    auto_stub.AutomationRun = type("AutomationRun", (), {})
    cmsg_stub = types.ModuleType("open_webui.models.chat_messages")
    cmsg_stub.ChatMessage = type("ChatMessage", (), {})
    cmsg_stub.ChatMessages = type("ChatMessages", (), {})
    folders_stub = types.ModuleType("open_webui.models.folders")
    folders_stub.Folders = type("Folders", (), {})
    tags_stub = types.ModuleType("open_webui.models.tags")
    tags_stub.Tag = type("Tag", (), {})
    tags_stub.TagModel = type("TagModel", (), {})
    tags_stub.Tags = type("Tags", (), {})

    utils_pkg = types.ModuleType("open_webui.utils")
    misc_stub = types.ModuleType("open_webui.utils.misc")
    misc_stub.get_output_text = lambda *a, **kw: ""
    misc_stub.sanitize_data_for_db = lambda d: d
    misc_stub.sanitize_text_for_db = lambda s: s

    return load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "open_webui" / "models" / "chats.py",
        {
            "sqlalchemy": sa_mod,
            "sqlalchemy.ext": sa_ext,
            "sqlalchemy.ext.asyncio": sa_asyncio,
            "sqlalchemy.orm": sa_orm,
            "sqlalchemy.orm.attributes": sa_orm_attrs,
            "sqlalchemy.sql": sa_sql,
            "sqlalchemy.sql.expression": sa_sql_expr,
            "open_webui": owui_pkg,
            "open_webui.env": env_stub,
            "open_webui.internal": internal_pkg,
            "open_webui.internal.db": db_stub,
            "open_webui.models": models_pkg,
            "open_webui.models.chat_views": chat_views_stub,
            "open_webui.models.notifications": notif_stub,
            "open_webui.models.comments": comments_stub,
            "open_webui.models.access_grants": grants_stub,
            "open_webui.models.automations": auto_stub,
            "open_webui.models.chat_messages": cmsg_stub,
            "open_webui.models.folders": folders_stub,
            "open_webui.models.tags": tags_stub,
            "open_webui.utils": utils_pkg,
            "open_webui.utils.misc": misc_stub,
        },
    )


class TestCodexConstantsAndAEC(unittest.TestCase, IsolatedCodexTestMixin):
    """Tests points 1 & 2 : echo_constants et echo_aec."""

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.uid = "user_aec"
        self.cid = "chat_aec"
        db_path = echo_paths.get_echo_db_path(self.uid, self.cid)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_SESSION)
        self.sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)

    def tearDown(self) -> None:
        self._stop_isolation()

    def test_echo_constants_files_label_and_deletable_domains(self) -> None:
        self.assertEqual(echo_constants.CODEX_FILES_LABEL, "Files")
        for dom in (
            "main",
            "sandbox",
            "plans",
            "generated",
            "files",
            " MAIN ",
            "  Files  ",
            "PlanS",
            "Generated",
            " SanDBox ",
        ):
            with self.subTest(domain=dom):
                self.assertTrue(echo_constants.is_codex_domain_user_deletable(dom))

        for dom in ("", "   ", "browserviews", "other"):
            with self.subTest(domain=dom):
                self.assertFalse(echo_constants.is_codex_domain_user_deletable(dom))

    def test_purge_orphaned_events_deletes_directives_only_after_pivot(self) -> None:
        t_pivot = 1000.0
        with mock.patch.object(echo_state_manager.time, "time", return_value=900.0):
            self.sm.save_resource(
                id="dir_old",
                name="old_dir",
                resource_type="aec_directive",
                summary="Keep old directive",
            )
        with mock.patch.object(echo_state_manager.time, "time", return_value=1100.0):
            self.sm.save_resource(
                id="dir_new",
                name="new_dir",
                resource_type="aec_directive",
                summary="Purge new directive",
            )
            self.sm.save_resource(
                id="evt_new",
                name="new_evt",
                resource_type="aec_event",
                summary="Preserve new event",
            )

        deleted_count = echo_aec.EchoAEC.purge_orphaned_events(self.sm, t_pivot)
        self.assertEqual(deleted_count, 1)
        self.assertIsNotNone(self.sm.get_resource("dir_old"))
        self.assertIsNone(self.sm.get_resource("dir_new"))
        self.assertIsNotNone(self.sm.get_resource("evt_new"))

    def test_record_resource_removal_event_files_and_workspaces(self) -> None:
        # workspace="files" avec media / binary / codex / None -> session_file_detached uniquement
        for rtype in ("media", "binary", "codex", None):
            eid = echo_aec.EchoAEC.record_resource_removal_event(
                self.sm,
                rtype,
                "doc.pdf",
                resource_id="f1",
                workspace="files",
            )
            self.assertIsNotNone(eid)
            row = self.sm.get_resource(eid)
            self.assertIsNotNone(row)
            self.assertEqual(row["resource_type"], "aec_event")
            self.assertEqual(row["name"], "session_file_detached")
            self.assertNotEqual(row["name"], "codex_deleted")

        # Drain vérifie la restitution XML attendue
        xml_out, raw_events = echo_aec.EchoAEC.drain_pending_directives(self.sm)
        self.assertEqual(len(raw_events), 4)
        self.assertIn('<artifact id="AEC_evenement_systeme" source="Système">', xml_out)
        xml_empty, raw_empty = echo_aec.EchoAEC.drain_pending_directives(self.sm)
        self.assertEqual(xml_empty, "")
        self.assertEqual(raw_empty, [])

        # codex + main: reverted_to_vault=False vs True
        eid_del = echo_aec.EchoAEC.record_resource_removal_event(
            self.sm, "codex", "app.py", workspace="main", reverted_to_vault=False
        )
        self.assertEqual(self.sm.get_resource(eid_del)["name"], "codex_deleted")

        eid_rev = echo_aec.EchoAEC.record_resource_removal_event(
            self.sm, "codex", "notes.txt", resource_id="r2", workspace="main", reverted_to_vault=True
        )
        self.assertEqual(self.sm.get_resource(eid_rev)["name"], "codex_reverted_to_files")

        # plan & generated & sandbox
        eid_plan = echo_aec.EchoAEC.record_resource_removal_event(
            self.sm, "plan", "plan_1.md", workspace="plans"
        )
        self.assertEqual(self.sm.get_resource(eid_plan)["name"], "plan_deleted")

        eid_gen = echo_aec.EchoAEC.record_resource_removal_event(
            self.sm, "generated", "chart.png", workspace="generated"
        )
        self.assertEqual(self.sm.get_resource(eid_gen)["name"], "generated_deleted")

        self.assertIsNone(
            echo_aec.EchoAEC.record_resource_removal_event(
                self.sm, "codex", "scratch.py", workspace="sandbox"
            )
        )
        self.assertIsNone(
            echo_aec.EchoAEC.record_resource_removal_event(
                self.sm, "sandbox", "scratch.py", workspace=None
            )
        )


class TestQdrantAndVaultSync(unittest.TestCase):
    """Tests points 3 & 4 : delete_file_rag_points_sync, _sync_file_to_global_vault et _detach_or_delete_codex_rows."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = self._tmp.name
        self.users_root = os.path.join(self.tmp_root, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
        ]
        for p in self._patches:
            p.start()
        self.uid = "user_vault"
        self.cid = "chat_vault"

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_delete_file_rag_points_sync_chat_id_filter(self) -> None:
        fake_resp = types.SimpleNamespace(status_code=200)
        with mock.patch.object(echo_gemini_client.httpx, "post", return_value=fake_resp) as m_post:
            ok_with = echo_gemini_client.EchoGeminiClient.delete_file_rag_points_sync(
                "u1", "f1", qdrant_base="http://qdrant:6333", chat_id="c1"
            )
            self.assertTrue(ok_with)
            must_with = m_post.call_args.kwargs["json"]["filter"]["must"]
            self.assertIn({"key": "user_id", "match": {"value": "u1"}}, must_with)
            self.assertIn({"key": "source_id", "match": {"value": "f1"}}, must_with)
            self.assertIn({"key": "chat_id", "match": {"value": "c1"}}, must_with)

            m_post.reset_mock()
            ok_without = echo_gemini_client.EchoGeminiClient.delete_file_rag_points_sync(
                "u1", "f1", qdrant_base="http://qdrant:6333"
            )
            self.assertTrue(ok_without)
            must_without = m_post.call_args.kwargs["json"]["filter"]["must"]
            self.assertEqual(
                must_without,
                [
                    {"key": "user_id", "match": {"value": "u1"}},
                    {"key": "source_id", "match": {"value": "f1"}},
                ],
            )
            self.assertFalse(any(c.get("key") == "chat_id" for c in must_without))

    def test_sync_file_to_global_vault_uses_symlink_without_copy2(self) -> None:
        transit_dir = os.path.join(self.tmp_root, "transit")
        os.makedirs(transit_dir, exist_ok=True)
        src_file = os.path.join(transit_dir, "f99_rapport.txt")
        with open(src_file, "w", encoding="utf-8") as fp:
            fp.write("contenu vault")

        pipeline = echo_ingestion.EchoIngestionPipeline()
        with (
            mock.patch("os.symlink") as m_symlink,
            mock.patch("shutil.copy2") as m_copy2,
        ):
            global_path = pipeline._sync_file_to_global_vault(
                src_file, "rapport.txt", "f99", self.uid, self.cid
            )

        expected_global = os.path.join(
            echo_paths.get_echo_global_path(self.uid, "files"), "f99_rapport.txt"
        )
        expected_chat_link = os.path.join(
            echo_paths.get_echo_session_path(self.uid, self.cid, "files"),
            "f99_rapport.txt",
        )
        self.assertEqual(os.path.abspath(global_path), os.path.abspath(expected_global))
        self.assertTrue(os.path.isfile(expected_global))
        m_symlink.assert_called_once_with(expected_global, expected_chat_link)
        m_copy2.assert_not_called()

    def test_detach_or_delete_codex_rows_global_only_vs_chat_files(self) -> None:
        db_path = echo_paths.get_echo_db_path(self.uid, self.cid)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_SESSION)
        sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)

        # Cas 1 : présent uniquement dans /users/{uid}/files/{r_id}_doc.txt (absent de chats/{cid}/files/)
        global_files = echo_paths.get_echo_global_path(self.uid, "files")
        os.makedirs(global_files, exist_ok=True)
        with open(os.path.join(global_files, "r_global_only_doc.txt"), "w", encoding="utf-8") as fp:
            fp.write("global only")

        sm.save_resource(
            id="r_global_only",
            name="doc.txt",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path="codex/main/doc.txt",
            git_tracked=True,
        )
        sm.delete_codex_resource("main", "doc.txt")
        self.assertIsNone(sm.get_resource("r_global_only"))

        # Cas 2 : présent dans chats/{cid}/files/{r_id}_doc.txt -> rebascule git_tracked=0 vers chats/{cid}/files/...
        chat_files = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(chat_files, exist_ok=True)
        chat_file_path = os.path.join(chat_files, "r_in_chat_doc.txt")
        with open(chat_file_path, "w", encoding="utf-8") as fp:
            fp.write("in chat")

        sm.save_resource(
            id="r_in_chat",
            name="doc.txt",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path="codex/main/doc.txt",
            git_tracked=True,
        )
        sm.delete_codex_resource("main", "doc.txt")
        updated = sm.get_resource("r_in_chat")
        self.assertIsNotNone(updated)
        self.assertEqual(int(updated["git_tracked"]), 0)
        self.assertEqual(os.path.normpath(updated["storage_path"]), os.path.normpath(chat_file_path))


class TestEchoStorageProvider(unittest.TestCase, IsolatedCodexTestMixin):
    """Test point 5 : EchoStorageProvider (_create_vault_symlink, link_existing_file_to_chat, unlink_file_from_chat)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_test_storage_mod")

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_storage_mod")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.uid = "user_store"
        self.cid = "chat_store"

    def tearDown(self) -> None:
        self._stop_isolation()

    def test_create_vault_symlink_strict_no_copy2_and_propagates_error(self) -> None:
        src = os.path.join(self.tmp_root, "src.txt")
        dst = os.path.join(self.tmp_root, "sub", "dst.txt")
        with open(src, "w", encoding="utf-8") as fp:
            fp.write("data")

        with (
            mock.patch.object(self.storage_mod.os, "symlink") as m_sym,
            mock.patch.object(self.storage_mod.shutil, "copy2") as m_copy2,
        ):
            self.storage_mod._create_vault_symlink(src, dst)
            m_sym.assert_called_once_with(src, dst)
            m_copy2.assert_not_called()

        with (
            mock.patch.object(self.storage_mod.os, "symlink", side_effect=OSError(1314, "privilege missing")),
            mock.patch.object(self.storage_mod.shutil, "copy2") as m_copy2,
        ):
            with self.assertRaises(OSError):
                self.storage_mod._create_vault_symlink(src, dst)
            m_copy2.assert_not_called()

    def test_link_existing_file_to_chat_symlinks_and_preserves_existing_status(self) -> None:
        glob_dir = echo_paths.get_echo_global_path(self.uid, "files")
        os.makedirs(glob_dir, exist_ok=True)
        src_path = os.path.join(glob_dir, "f1_memo.docx")
        conv_src = os.path.join(glob_dir, "f1_memo_converted.md")
        with open(src_path, "wb") as fp:
            fp.write(b"PK")
        with open(conv_src, "w", encoding="utf-8") as fp:
            fp.write("# Converted")

        # 1. Indexation initiale dans session.db + symlinks original & _converted.md
        with mock.patch.object(self.storage_mod.os, "symlink") as m_sym:
            linked = self.storage_mod.EchoStorageProvider.link_existing_file_to_chat(
                self.uid,
                self.cid,
                "f1",
                file_path=src_path,
                orig_name="memo.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                message_id="m1",
            )

        chat_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        expected_chat_file = os.path.join(chat_dir, "f1_memo.docx")
        expected_chat_conv = os.path.join(chat_dir, "f1_memo_converted.md")
        self.assertEqual(os.path.normpath(linked), os.path.normpath(expected_chat_file))
        self.assertEqual(m_sym.call_count, 2)
        m_sym.assert_any_call(os.path.realpath(src_path), expected_chat_file)
        m_sym.assert_any_call(os.path.realpath(conv_src), expected_chat_conv)

        sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)
        res = sm.get_resource("f1")
        self.assertIsNotNone(res)
        self.assertEqual(res["name"], "memo.docx")

        # 2. Ne rétrograde pas un statut existant (ex: vectorized_sum_up)
        sm.save_resource(
            id="f1",
            name="memo.docx",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=expected_chat_file,
        )
        with mock.patch.object(self.storage_mod.os, "symlink"):
            self.storage_mod.EchoStorageProvider.link_existing_file_to_chat(
                self.uid, self.cid, "f1", file_path=src_path
            )
        self.assertEqual(sm.get_resource("f1")["status"], "vectorized_sum_up")

    def test_unlink_file_from_chat_broken_symlink_and_directory_error(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        glob_dir = echo_paths.get_echo_global_path(self.uid, "files")
        os.makedirs(files_dir, exist_ok=True)
        os.makedirs(glob_dir, exist_ok=True)

        # Répertoire réel -> ValueError
        real_subdir = os.path.join(files_dir, "subdir")
        os.makedirs(real_subdir, exist_ok=True)
        with self.assertRaises(ValueError):
            self.storage_mod.EchoStorageProvider.unlink_file_from_chat(
                self.uid, self.cid, "subdir"
            )

        # Symlink cassé simulé proprement (WinError 1314 safe)
        broken_rel = "f42_broken.txt"
        broken_abs = os.path.abspath(os.path.join(files_dir, broken_rel))
        broken_target = os.path.abspath(os.path.join(glob_dir, broken_rel))
        unlinked_paths: list[str] = []

        orig_lexists = os.path.lexists
        orig_islink = os.path.islink
        orig_realpath = os.path.realpath
        orig_unlink = os.unlink

        def _fake_lexists(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                return True
            return orig_lexists(p)

        def _fake_islink(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                return True
            return orig_islink(p)

        def _fake_realpath(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                return broken_target
            return orig_realpath(p)

        def _fake_unlink(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                unlinked_paths.append(p)
                return
            return orig_unlink(p)

        with (
            mock.patch("os.path.lexists", side_effect=_fake_lexists),
            mock.patch("os.path.islink", side_effect=_fake_islink),
            mock.patch("os.path.realpath", side_effect=_fake_realpath),
            mock.patch("os.unlink", side_effect=_fake_unlink),
            mock.patch.object(echo_rag, "delete_file_rag_points_sync", return_value=True) as m_qdrant,
        ):
            res = self.storage_mod.EchoStorageProvider.unlink_file_from_chat(
                self.uid, self.cid, broken_rel
            )

        self.assertTrue(res["found"])
        self.assertEqual(res["file_ids"], ["f42"])
        self.assertIn(broken_rel, res["deleted"])
        self.assertEqual(len(unlinked_paths), 1)
        m_qdrant.assert_called_once_with(self.uid, "f42", chat_id=self.cid)

    def test_unlink_file_from_chat_bidirectional_and_qdrant_vs_codex_preservation(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(files_dir, exist_ok=True)
        db_path = echo_paths.get_echo_db_path(self.uid, self.cid)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_SESSION)
        sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)

        # 1. Unlink original supprime *_converted.md, supprime session.db et purge Qdrant (storage_path hors codex/)
        orig_1 = os.path.join(files_dir, "f10_report.docx")
        conv_1 = os.path.join(files_dir, "f10_report_converted.md")
        with open(orig_1, "wb") as fp:
            fp.write(b"docx")
        with open(conv_1, "w", encoding="utf-8") as fp:
            fp.write("md")
        sm.save_resource(
            id="f10",
            name="report.docx",
            resource_type="binary",
            status="vectorized_sum_up",
            storage_path=orig_1,
        )

        with mock.patch.object(echo_rag, "delete_file_rag_points_sync", return_value=True) as m_qdrant:
            res1 = self.storage_mod.EchoStorageProvider.unlink_file_from_chat(
                self.uid, self.cid, "f10_report.docx"
            )

        self.assertTrue(res1["found"])
        self.assertFalse(os.path.exists(orig_1))
        self.assertFalse(os.path.exists(conv_1))
        self.assertIn("f10_report.docx", res1["deleted"])
        self.assertIn("f10_report_converted.md", res1["deleted"])
        self.assertIsNone(sm.get_resource("f10"))
        m_qdrant.assert_called_once_with(self.uid, "f10", chat_id=self.cid)

        # 2. Unlink depuis *_converted.md délie aussi le fichier original (bidirectionnel)
        orig_2 = os.path.join(files_dir, "f11_slides.pptx")
        conv_2 = os.path.join(files_dir, "f11_slides_converted.md")
        with open(orig_2, "wb") as fp:
            fp.write(b"pptx")
        with open(conv_2, "w", encoding="utf-8") as fp:
            fp.write("md2")
        sm.save_resource(
            id="f11",
            name="slides.pptx",
            resource_type="binary",
            status="ready",
            storage_path=orig_2,
        )

        with mock.patch.object(echo_rag, "delete_file_rag_points_sync", return_value=True) as m_qdrant:
            res2 = self.storage_mod.EchoStorageProvider.unlink_file_from_chat(
                self.uid, self.cid, "f11_slides_converted.md"
            )

        self.assertTrue(res2["found"])
        self.assertFalse(os.path.exists(orig_2))
        self.assertFalse(os.path.exists(conv_2))
        self.assertIn("f11_slides_converted.md", res2["deleted"])
        self.assertIn("f11_slides.pptx", res2["deleted"])
        self.assertIsNone(sm.get_resource("f11"))
        m_qdrant.assert_called_once_with(self.uid, "f11", chat_id=self.cid)

        # 3. storage_path commence par codex/ -> préserve la ligne session.db et ne purge pas Qdrant
        codex_link = os.path.join(files_dir, "f12_script.py")
        with open(codex_link, "w", encoding="utf-8") as fp:
            fp.write("print(1)")
        sm.save_resource(
            id="f12",
            name="script.py",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path="codex/main/script.py",
            git_tracked=True,
        )

        with mock.patch.object(echo_rag, "delete_file_rag_points_sync") as m_qdrant:
            res3 = self.storage_mod.EchoStorageProvider.unlink_file_from_chat(
                self.uid, self.cid, "f12_script.py"
            )

        self.assertTrue(res3["found"])
        self.assertFalse(os.path.exists(codex_link))
        m_qdrant.assert_not_called()
        self.assertIsNotNone(sm.get_resource("f12"))


class TestChatsDetachFilesFromChat(unittest.IsolatedAsyncioTestCase):
    """Test point 6 : models/chats.py ChatTable.detach_files_from_chat."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chats_mod = _load_chats_module()

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_models_chats")

    async def test_detach_files_from_chat_deletes_chat_files_and_updates_chat_json(self) -> None:
        executed_queries = []

        class _FakeResult:
            def __init__(self, ids):
                self._ids = ids

            def scalars(self):
                return types.SimpleNamespace(all=lambda: self._ids)

        class _FakeAsyncSession:
            def __init__(self, chat_obj):
                self.chat_obj = chat_obj
                self.committed = False
                self.bind = types.SimpleNamespace(
                    dialect=types.SimpleNamespace(name="postgresql")
                )

            async def execute(self, stmt):
                executed_queries.append(stmt)
                if getattr(stmt, "kind", None) == "select":
                    return _FakeResult(["f1"])
                return _FakeResult([])

            async def get(self, model, key, **kwargs):
                return self.chat_obj

            async def commit(self):
                self.committed = True

        fake_chat = types.SimpleNamespace(
            id="c1",
            chat={
                "history": {"messages": {"m1": {"content": "preserved"}}},
                "files": [
                    {"id": "f1", "name": "a.txt"},
                    {"type": "file", "file": {"id": "f2", "name": "b.txt"}},
                    {"id": "f3", "name": "keep.txt"},
                    "raw_entry",
                ],
            },
        )
        session_db_ctx = _FakeAsyncSession(fake_chat)
        session_tx = _FakeAsyncSession(fake_chat)

        @asynccontextmanager
        async def _fake_db_ctx(db=None):
            yield session_db_ctx

        @asynccontextmanager
        async def _fake_async_db():
            yield session_tx

        table = self.chats_mod.ChatTable()
        self.chats_mod.flag_modified.reset_mock()

        with (
            mock.patch.object(self.chats_mod, "get_async_db_context", _fake_db_ctx),
            mock.patch.object(self.chats_mod, "get_async_db", _fake_async_db),
        ):
            detached = await table.detach_files_from_chat("c1", ["f1", "f2", "f1", " "])

        self.assertEqual(detached, ["f1", "f2"])
        self.assertTrue(session_db_ctx.committed)
        self.assertTrue(session_tx.committed)
        delete_stmts = [q for q in executed_queries if getattr(q, "kind", None) == "delete"]
        self.assertEqual(len(delete_stmts), 1)
        self.assertIs(delete_stmts[0].target, self.chats_mod.ChatFile)
        self.assertEqual(
            fake_chat.chat["files"],
            [{"id": "f3", "name": "keep.txt"}, "raw_entry"],
        )
        self.assertEqual(fake_chat.chat["history"]["messages"]["m1"]["content"], "preserved")
        self.chats_mod.flag_modified.assert_called_once_with(fake_chat, "chat")


class TestCodexRouterHttp(unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin):
    """Tests HTTP FastAPI pour echo/routers/codex.py (DELETE /{chat_id}/file et routes RW)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_test_storage_mod")
        cls.router_mod = load_codex_router_module(cls.storage_mod, mod_name="echo_test_codex_router")

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_codex_router", "echo_test_storage_mod")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=True)

        self.uid = "user_router"
        self.cid = "chat_router"
        self.user = types.SimpleNamespace(id=self.uid, role="user", name="QA")
        echo_db_schema.ensure_db(
            echo_paths.get_echo_db_path(self.uid, self.cid),
            echo_db_schema.DB_KIND_SESSION,
        )
        self.sm = echo_state_manager.EchoStateManager(user_id=self.uid, chat_id=self.cid)

        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/echo/v1/codex")
        self.app.dependency_overrides[self.router_mod.get_verified_user] = lambda: self.user
        detach_patch = mock.patch.object(
            self.router_mod.Chats,
            "detach_files_from_chat",
            new=mock.AsyncMock(return_value=[]),
        )
        detach_patch.start()
        self.addCleanup(detach_patch.stop)

    def tearDown(self) -> None:
        self._stop_isolation()

    async def test_delete_files_detaches_chat_and_emits_session_file_detached(self) -> None:
        files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(files_dir, exist_ok=True)
        fpath = os.path.join(files_dir, "f77_notes.txt")
        with open(fpath, "w", encoding="utf-8") as fp:
            fp.write("migrated content")

        self.sm.save_resource(
            id="f77",
            name="notes.txt",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path=fpath,
        )
        self.router_mod.Chats.detach_files_from_chat.return_value = ["f77"]

        with mock.patch.object(
            echo_rag, "delete_file_rag_points_sync", return_value=True
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp = await client.delete(
                    f"/echo/v1/codex/{self.cid}/file",
                    params={"workspace": "files", "path": "f77_notes.txt"},
                )

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["detached_file_ids"], ["f77"])
        self.router_mod.Chats.detach_files_from_chat.assert_awaited_once_with(self.cid, ["f77"])
        self.assertFalse(os.path.exists(fpath))
        events = self.sm.get_resources(resource_type="aec_event")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["name"], "session_file_detached")

    async def test_delete_plans_directory_executing_body_proposed_and_orphan_tasks(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "plans")
        # 1. Dossier dans plans -> 400
        repo.commit_file("nested/item.md", "# nested", "Init nested")
        # 2. Plan executing dans frontmatter -> 409 (paire intacte)
        repo.commit_file(
            "plan-1_exec.md",
            "---\nplan_id: plan-1\nstatus: executing\n---\n# Exec\n",
            "Init exec",
        )
        repo.commit_file("tasks_plan-1_exec.md", "- [ ] step", "Init exec tasks")
        # 3. Plan avec status: executing uniquement dans le corps -> 200
        repo.commit_file(
            "plan-2_body.md",
            "---\nplan_id: plan-2\nstatus: proposed\n---\nstatus: executing\n",
            "Init body",
        )
        # 4. Plan proposed + paire tasks_ -> suppression paire + echo_resources + aec_event
        repo.commit_file(
            "plan-3_demo.md",
            "---\nplan_id: plan-3\nstatus: proposed\n---\n# Demo\n",
            "Init demo",
        )
        repo.commit_file("tasks_plan-3_demo.md", "- [ ] t1", "Init demo tasks")
        self.sm.save_resource(
            id="plan-3",
            name="plan-3_demo.md",
            resource_type="plan",
            status="proposed",
            storage_path="codex/plans/plan-3_demo.md",
            git_tracked=True,
        )
        # 5. tasks_<plan> orphelin seul -> 200
        repo.commit_file("tasks_plan-4_orphan.md", "- [ ] orphan", "Init orphan")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_dir = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "plans", "path": "nested"},
            )
            self.assertEqual(r_dir.status_code, 400)

            r_exec = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "plans", "path": "plan-1_exec.md"},
            )
            self.assertEqual(r_exec.status_code, 409)
            self.assertTrue(os.path.exists(os.path.join(repo.repo_path, "plan-1_exec.md")))
            self.assertTrue(os.path.exists(os.path.join(repo.repo_path, "tasks_plan-1_exec.md")))

            r_body = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "plans", "path": "plan-2_body.md"},
            )
            self.assertEqual(r_body.status_code, 200)
            self.assertFalse(os.path.exists(os.path.join(repo.repo_path, "plan-2_body.md")))

            r_prop = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "plans", "path": "plan-3_demo.md"},
            )
            self.assertEqual(r_prop.status_code, 200)
            self.assertFalse(os.path.exists(os.path.join(repo.repo_path, "plan-3_demo.md")))
            self.assertFalse(os.path.exists(os.path.join(repo.repo_path, "tasks_plan-3_demo.md")))
            self.assertIsNone(self.sm.get_resource("plan-3"))

            r_orphan = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "plans", "path": "tasks_plan-4_orphan.md"},
            )
            self.assertEqual(r_orphan.status_code, 200)
            self.assertFalse(os.path.exists(os.path.join(repo.repo_path, "tasks_plan-4_orphan.md")))

        plan_events = [
            e for e in self.sm.get_resources(resource_type="aec_event") if e["name"] == "plan_deleted"
        ]
        self.assertGreaterEqual(len(plan_events), 1)

    async def test_delete_generated_syncs_registry_and_records_aec(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "generated")
        repo.commit_file("chart.txt", "svg-data", "Init generated")
        self.sm.save_resource(
            id="gen1",
            name="chart.txt",
            resource_type="generated",
            status="ready",
            storage_path="codex/generated/chart.txt",
            git_tracked=True,
        )

        orig_sync_del = self.router_mod.sync_codex_registry_delete
        with mock.patch.object(
            self.router_mod, "sync_codex_registry_delete", wraps=orig_sync_del
        ) as m_sync_del:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://test"
            ) as client:
                resp = await client.delete(
                    f"/echo/v1/codex/{self.cid}/file",
                    params={"workspace": "generated", "path": "chart.txt"},
                )

        self.assertEqual(resp.status_code, 200)
        m_sync_del.assert_awaited_once()
        self.assertIsNone(self.sm.get_resource("gen1"))
        events = self.sm.get_resources(resource_type="aec_event")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["name"], "generated_deleted")

    async def test_delete_main_mixed_dir_records_reverted_and_deleted_preserved_by_purge(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "main")
        repo.commit_file("docs/readme.md", "# Readme", "Init readme")
        repo.commit_file("docs/spec.txt", "Spec text", "Init spec")

        chat_files_dir = echo_paths.get_echo_session_path(self.uid, self.cid, "files")
        os.makedirs(chat_files_dir, exist_ok=True)
        with open(os.path.join(chat_files_dir, "f88_spec.txt"), "w", encoding="utf-8") as fp:
            fp.write("Spec text")

        self.sm.save_resource(
            id="docs/readme.md",
            name="readme.md",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path="codex/main/docs/readme.md",
            git_tracked=True,
        )
        self.sm.save_resource(
            id="f88",
            name="spec.txt",
            resource_type="codex",
            status="vectorized_sum_up",
            storage_path="codex/main/docs/spec.txt",
            git_tracked=True,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "main", "path": "docs", "recursive": "true"},
            )

        self.assertEqual(resp.status_code, 200)
        events = self.sm.get_resources(resource_type="aec_event")
        event_names = sorted(e["name"] for e in events)
        self.assertEqual(event_names, ["codex_deleted", "codex_reverted_to_files"])

        purged = echo_aec.EchoAEC.purge_orphaned_events(self.sm, 0.0)
        self.assertEqual(purged, 0)
        self.assertEqual(len(self.sm.get_resources(resource_type="aec_event")), 2)

    async def test_delete_sandbox_no_resources_no_aec(self) -> None:
        repo = echo_codex_git.CodexRepo(self.uid, self.cid, "sandbox")
        repo.commit_file("tmp.py", "x = 1\n", "Init sandbox")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "sandbox", "path": "tmp.py"},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(os.path.exists(os.path.join(repo.repo_path, "tmp.py")))
        self.assertEqual(self.sm.get_resources(), [])

    async def test_forbidden_delete_domain_and_ro_put_upload_preserved(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            r_del = await client.delete(
                f"/echo/v1/codex/{self.cid}/file",
                params={"workspace": "browserviews", "path": "view.html"},
            )
            self.assertEqual(r_del.status_code, 403)

            for ro_ws in ("plans", "generated", "files"):
                r_put = await client.put(
                    f"/echo/v1/codex/{self.cid}/file",
                    json={"path": "a.txt", "content": "x", "workspace": ro_ws},
                )
                self.assertEqual(r_put.status_code, 403, f"PUT {ro_ws} devrait retourner 403")

                r_up = await client.post(
                    f"/echo/v1/codex/{self.cid}/upload",
                    data={"workspace": ro_ws, "path": ""},
                    files={"file": ("a.txt", b"hello", "text/plain")},
                )
                self.assertEqual(r_up.status_code, 403, f"POST upload {ro_ws} devrait retourner 403")


class TestTransferCodexMatrixAndCrossChat(
    unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin
):
    """Tests unitaires matrice transfer_codex (local & inter-chat source_chat_id)."""

    @classmethod
    def setUpClass(cls) -> None:
        repo_root = str(
            next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
        )
        tool_path = os.path.join(
            repo_root, "12-owui-tools", "echo_codex_tool.py"
        )
        spec = importlib.util.spec_from_file_location(
            "echo_test_codex_tool", tool_path
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["echo_test_codex_tool"] = mod
        spec.loader.exec_module(mod)
        cls.tool_mod = mod

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_codex_tool")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=True)
        self.uid = "user_transfer"
        self.cid_a = "chat_source_a"
        self.cid_b = "chat_dest_b"
        for cid in (self.cid_a, self.cid_b):
            echo_db_schema.ensure_db(
                echo_paths.get_echo_db_path(self.uid, cid),
                echo_db_schema.DB_KIND_SESSION,
            )
        self.sm_a = echo_state_manager.EchoStateManager(
            user_id=self.uid, chat_id=self.cid_a
        )
        self.sm_b = echo_state_manager.EchoStateManager(
            user_id=self.uid, chat_id=self.cid_b
        )
        self.tools = self.tool_mod.Tools()
        self.user_ctx = {"id": self.uid}
        self.meta_b = {"chat_id": self.cid_b}

    def tearDown(self) -> None:
        self._stop_isolation()

    def _create_vault_file(
        self, cid: str, sm: echo_state_manager.EchoStateManager,
        res_id: str, filename: str, content: bytes
    ) -> tuple[str, str]:
        """Crée un fichier Vault global et un symlink chat/files (ou repli session.db sous WinError 1314)."""
        glob_dir = echo_paths.get_echo_global_path(self.uid, "files")
        sess_dir = echo_paths.get_echo_session_path(self.uid, cid, "files")
        os.makedirs(glob_dir, exist_ok=True)
        os.makedirs(sess_dir, exist_ok=True)
        vault_name = f"{res_id}_{filename}"
        vault_abs = os.path.join(glob_dir, vault_name)
        with open(vault_abs, "wb") as fp:
            fp.write(content)
        link_abs = os.path.join(sess_dir, vault_name)
        try:
            os.symlink(vault_abs, link_abs)
        except OSError:
            sm.save_resource(
                id=res_id,
                name=filename,
                resource_type="binary",
                status="indexed",
                storage_path=vault_abs,
            )
            return res_id, vault_abs
        return vault_name, vault_abs

    async def test_reject_plans_and_browserviews_local_and_remote(self) -> None:
        self.assertNotIn("plans", echo_constants.CODEX_TRANSFER_SOURCES)
        self.assertNotIn("browserviews", echo_constants.CODEX_TRANSFER_SOURCES)
        for bad_ws in ("plans", "browserviews"):
            for dst_ws in ("main", "sandbox"):
                with self.assertRaises(ValueError):
                    echo_codex_git.transfer_codex_entries(
                        self.uid, self.cid_b, "doc.md", bad_ws, dst_ws
                    )
                with self.assertRaises(ValueError):
                    echo_codex_git.transfer_codex_entries(
                        self.uid,
                        self.cid_b,
                        "doc.md",
                        bad_ws,
                        dst_ws,
                        source_chat_id=self.cid_a,
                    )
            with mock.patch.object(
                echo_codex_git.CodexRepo, "validate_user_chat", return_value=True
            ):
                res_loc = await self.tools.transfer_codex(
                    source_path="doc.md",
                    source_workspace=bad_ws,
                    destination_workspace="main",
                    __user__=self.user_ctx,
                    __metadata__=self.meta_b,
                )
                self.assertEqual(res_loc["status"]["error_code"], "invalid_transfer")
                res_rem = await self.tools.transfer_codex(
                    source_path="doc.md",
                    source_workspace=bad_ws,
                    destination_workspace="sandbox",
                    source_chat_id=self.cid_a,
                    __user__=self.user_ctx,
                    __metadata__=self.meta_b,
                )
                self.assertEqual(res_rem["status"]["error_code"], "invalid_transfer")

    async def test_reject_move_main_to_sandbox_and_cross_chat(self) -> None:
        repo_b = echo_codex_git.CodexRepo(self.uid, self.cid_b, "main")
        repo_b.commit_file("a.txt", "hello", "Init a")
        with self.assertRaises(ValueError):
            echo_codex_git.transfer_codex_entries(
                self.uid, self.cid_b, "a.txt", "main", "sandbox", mode="move"
            )

        repo_a_sb = echo_codex_git.CodexRepo(self.uid, self.cid_a, "sandbox")
        repo_a_sb.commit_file("s.py", "print(1)\n", "Init s")
        with self.assertRaises(ValueError):
            echo_codex_git.transfer_codex_entries(
                self.uid,
                self.cid_b,
                "s.py",
                "sandbox",
                "main",
                mode="move",
                source_chat_id=self.cid_a,
            )

        with mock.patch.object(
            echo_codex_git.CodexRepo, "validate_user_chat", return_value=True
        ):
            res = await self.tools.transfer_codex(
                source_path="s.py",
                source_workspace="sandbox",
                destination_workspace="main",
                mode="move",
                source_chat_id=self.cid_a,
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
        self.assertEqual(res["status"]["error_code"], "invalid_transfer")
        self.assertTrue(os.path.exists(os.path.join(repo_a_sb.repo_path, "s.py")))

    async def test_local_copy_generated_and_files_to_main_and_sandbox(self) -> None:
        gen_repo = echo_codex_git.CodexRepo(self.uid, self.cid_b, "generated")
        gen_repo.commit_file("img.txt", "gen-bytes", "Init gen")

        res_gm = await self.tools.transfer_codex(
            source_path="img.txt",
            source_workspace="generated",
            destination_workspace="main",
            __user__=self.user_ctx,
            __metadata__=self.meta_b,
        )
        self.assertEqual(res_gm["status"]["status"], "success")
        self.assertFalse(res_gm["status"]["is_remote"])
        self.assertIsNone(res_gm["status"]["source_chat_id"])
        main_repo = echo_codex_git.CodexRepo(self.uid, self.cid_b, "main")
        self.assertTrue(os.path.isfile(os.path.join(main_repo.repo_path, "img.txt")))
        self.assertTrue(len(main_repo.get_log("img.txt")) >= 1)
        self.assertTrue(
            any(
                r.get("storage_path") == "codex/main/img.txt"
                for r in self.sm_b.get_resources(resource_type="codex")
            )
        )

        res_gs = await self.tools.transfer_codex(
            source_path="img.txt",
            source_workspace="generated",
            destination_workspace="sandbox",
            __user__=self.user_ctx,
            __metadata__=self.meta_b,
        )
        self.assertEqual(res_gs["status"]["status"], "success")
        sb_repo = echo_codex_git.CodexRepo(self.uid, self.cid_b, "sandbox")
        self.assertTrue(os.path.isfile(os.path.join(sb_repo.repo_path, "img.txt")))

        src_ref, _ = self._create_vault_file(
            self.cid_b, self.sm_b, "f100", "notes.txt", b"vault-local-data"
        )
        res_fm = await self.tools.transfer_codex(
            source_path=src_ref,
            source_workspace="files",
            destination_workspace="main",
            destination_path="imported_notes.txt",
            __user__=self.user_ctx,
            __metadata__=self.meta_b,
        )
        self.assertEqual(res_fm["status"]["status"], "success")
        dst_abs = os.path.join(main_repo.repo_path, "imported_notes.txt")
        self.assertTrue(os.path.isfile(dst_abs))
        self.assertFalse(os.path.islink(dst_abs))
        with open(dst_abs, "rb") as fp:
            self.assertEqual(fp.read(), b"vault-local-data")
        self.assertTrue(
            any(
                r.get("storage_path") == "codex/main/imported_notes.txt"
                for r in self.sm_b.get_resources(resource_type="codex")
            )
        )

    async def test_cross_chat_copies_and_subagent_scoping(self) -> None:
        repo_a_main = echo_codex_git.CodexRepo(self.uid, self.cid_a, "main")
        repo_a_main.commit_file("spec.md", "# Spec A\n", "Init spec A")
        repo_a_sb = echo_codex_git.CodexRepo(self.uid, self.cid_a, "sandbox")
        repo_a_sb.commit_file("tool.py", "x = 42\n", "Init tool A")
        src_files_ref, _ = self._create_vault_file(
            self.cid_a, self.sm_a, "f200", "data.csv", b"a,b\n1,2\n"
        )

        with mock.patch.object(
            echo_codex_git.CodexRepo, "validate_user_chat", return_value=True
        ):
            # 1. main (chat A) -> main (chat B)
            res_mm = await self.tools.transfer_codex(
                source_path="spec.md",
                source_workspace="main",
                destination_workspace="main",
                source_chat_id=self.cid_a,
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
            self.assertEqual(res_mm["status"]["status"], "success")
            self.assertTrue(res_mm["status"]["is_remote"])
            self.assertEqual(res_mm["status"]["source_chat_id"], self.cid_a)
            repo_b_main = echo_codex_git.CodexRepo(self.uid, self.cid_b, "main")
            self.assertEqual(repo_b_main.read_file("spec.md")["content"], "# Spec A\n")
            self.assertTrue(len(repo_b_main.get_log("spec.md")) >= 1)
            self.assertTrue(
                any(
                    r.get("storage_path") == "codex/main/spec.md"
                    for r in self.sm_b.get_resources(resource_type="codex")
                )
            )
            # Chat A intact
            self.assertEqual(repo_a_main.read_file("spec.md")["content"], "# Spec A\n")

            # 2. main (chat A) -> sandbox (chat B) sans indexation SQLite
            res_ms = await self.tools.transfer_codex(
                source_path="spec.md",
                source_workspace="main",
                destination_workspace="sandbox",
                source_chat_id=self.cid_a,
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
            self.assertEqual(res_ms["status"]["status"], "success")
            repo_b_sb = echo_codex_git.CodexRepo(self.uid, self.cid_b, "sandbox")
            self.assertTrue(os.path.isfile(os.path.join(repo_b_sb.repo_path, "spec.md")))
            self.assertFalse(
                any(
                    "sandbox" in (r.get("storage_path") or "")
                    for r in self.sm_b.get_resources()
                )
            )

            # 3. files (chat A, Vault global) -> main (chat B)
            res_fm = await self.tools.transfer_codex(
                source_path=src_files_ref,
                source_workspace="files",
                destination_workspace="main",
                destination_path="remote_data.csv",
                source_chat_id=self.cid_a,
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
            self.assertEqual(res_fm["status"]["status"], "success")
            dst_csv = os.path.join(repo_b_main.repo_path, "remote_data.csv")
            self.assertTrue(os.path.isfile(dst_csv))
            self.assertFalse(os.path.islink(dst_csv))
            with open(dst_csv, "rb") as fp:
                self.assertEqual(fp.read(), b"a,b\n1,2\n")

            # 4. Scoping sub_sid en inter-chat : source non scopée, destination sandbox scopée
            tok = echo_constants.ECHO_SUBAGENT_CONTEXT.set({"sub_sid": "sub_worker_1"})
            try:
                res_sub = await self.tools.transfer_codex(
                    source_path="tool.py",
                    source_workspace="sandbox",
                    destination_workspace="sandbox",
                    destination_path="copied_tool.py",
                    source_chat_id=self.cid_a,
                    __user__=self.user_ctx,
                    __metadata__=self.meta_b,
                )
            finally:
                echo_constants.ECHO_SUBAGENT_CONTEXT.reset(tok)
            self.assertEqual(res_sub["status"]["status"], "success")
            self.assertEqual(
                res_sub["status"]["destination_path"], "sub_worker_1/copied_tool.py"
            )
            self.assertTrue(
                os.path.isfile(
                    os.path.join(repo_b_sb.repo_path, "sub_worker_1", "copied_tool.py")
                )
            )

    async def test_anti_idor_and_overwrite_conflict(self) -> None:
        with mock.patch.object(
            echo_codex_git.CodexRepo, "validate_user_chat", return_value=False
        ):
            res_idor = await self.tools.transfer_codex(
                source_path="secret.md",
                source_workspace="main",
                destination_workspace="main",
                source_chat_id="other_user_chat",
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
        self.assertEqual(res_idor["status"]["error_code"], "invalid_or_forbidden_chat")
        self.assertEqual(res_idor["status"]["source_chat_id"], "other_user_chat")

        repo_a = echo_codex_git.CodexRepo(self.uid, self.cid_a, "main")
        repo_a.commit_file("dup.txt", "version-2", "Init dup A")
        repo_b = echo_codex_git.CodexRepo(self.uid, self.cid_b, "main")
        repo_b.commit_file("dup.txt", "version-1", "Init dup B")

        with mock.patch.object(
            echo_codex_git.CodexRepo, "validate_user_chat", return_value=True
        ):
            res_conf = await self.tools.transfer_codex(
                source_path="dup.txt",
                source_workspace="main",
                destination_workspace="main",
                overwrite=False,
                source_chat_id=self.cid_a,
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
            self.assertEqual(res_conf["status"]["error_code"], "destination_conflict")
            self.assertEqual(repo_b.read_file("dup.txt")["content"], "version-1")

            res_ov = await self.tools.transfer_codex(
                source_path="dup.txt",
                source_workspace="main",
                destination_workspace="main",
                overwrite=True,
                source_chat_id=self.cid_a,
                __user__=self.user_ctx,
                __metadata__=self.meta_b,
            )
            self.assertEqual(res_ov["status"]["status"], "success")
            self.assertEqual(repo_b.read_file("dup.txt")["content"], "version-2")


if __name__ == "__main__":
    unittest.main()
