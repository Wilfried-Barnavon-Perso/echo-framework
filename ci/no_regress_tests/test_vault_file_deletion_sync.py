# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires : synchronisation suppression fichiers Vault (AEC, EchoStorageProvider, Chats)."""

from __future__ import annotations

import os
import shutil
import sys
import types
import unittest
from contextlib import asynccontextmanager
from unittest import mock

from _codex_test_helpers import (  # noqa: E402
    BACKEND_DIR,
    IsolatedCodexTestMixin,
    cleanup_loaded_modules,
    ensure_libs_sys_path,
    load_echo_storage_module,
    load_module_with_stubs,
)

ensure_libs_sys_path()

import echo_aec  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402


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
    """Requête SELECT/DELETE minimale supportant .filter(), .distinct() et .join()."""

    def __init__(self, kind: str, target):
        self.kind = kind
        self.target = target
        self.filters: tuple = ()
        self.is_distinct = False

    def filter(self, *conds):
        self.filters = conds
        return self

    def filter_by(self, **kwargs):
        self.filters = tuple(kwargs.items())
        return self

    def distinct(self):
        self.is_distinct = True
        return self

    def order_by(self, *args):
        return self

    def join(self, *args, **kwargs):
        return self


def _load_chats_module():
    """Charge open_webui/models/chats.py avec stubs SQLAlchemy & open_webui.*."""
    mod_name = "echo_test_models_chats_vault_del"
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
    db_stub.async_engine = types.SimpleNamespace(
        dialect=types.SimpleNamespace(name="postgresql")
    )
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


def _init_user_dbs(uid: str, chat_ids: list[str]) -> None:
    """Initialise identity.db, dossiers files et session.db pour un utilisateur."""
    id_db = echo_paths.get_echo_identity_db_path(uid)
    os.makedirs(os.path.dirname(id_db), exist_ok=True)
    echo_db_schema.ensure_db(id_db, echo_db_schema.DB_KIND_IDENTITY)
    os.makedirs(echo_paths.get_echo_global_path(uid, "files"), exist_ok=True)
    for cid in chat_ids:
        sess_db = echo_paths.get_echo_db_path(uid, cid)
        os.makedirs(os.path.dirname(sess_db), exist_ok=True)
        echo_db_schema.ensure_db(sess_db, echo_db_schema.DB_KIND_SESSION)
        os.makedirs(echo_paths.get_echo_session_path(uid, cid, "files"), exist_ok=True)


def _write_text_file(path: str, content: str = "data") -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def _link_or_copy_session_file(src: str, dst: str) -> None:
    """Crée un symlink de session, avec repli fichier régulier si WinError 1314."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.symlink(src, dst)
    except OSError:
        if os.path.isfile(src):
            shutil.copy2(src, dst)
        else:
            _write_text_file(dst, "symlink-fallback")


class TestVaultFileDeletionAEC(unittest.TestCase, IsolatedCodexTestMixin):
    """Scénario 1 : EchoAEC.record_resource_removal_event(..., deleted_from_vault=...)."""

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.uid = "u_aec_vault"
        self.cid = "c_aec_vault"
        _init_user_dbs(self.uid, [self.cid])
        self.sm = echo_state_manager.EchoStateManager(
            user_id=self.uid, chat_id=self.cid
        )

    def tearDown(self) -> None:
        self._stop_isolation()

    def test_deleted_from_vault_true_emits_vault_file_deleted_without_codex_note(
        self,
    ) -> None:
        eid = echo_aec.EchoAEC.record_resource_removal_event(
            self.sm,
            "codex",
            "rapport.md",
            resource_id="fid_123",
            workspace="files",
            deleted_from_vault=True,
        )
        self.assertIsNotNone(eid)
        events = self.sm.get_resources(resource_type="aec_event")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["name"], "vault_file_deleted")
        summary = events[0]["summary"]
        self.assertIn("rapport.md", summary)
        self.assertIn("fid_123", summary)
        self.assertNotIn("codex/main/", summary)
        self.assertNotIn("Main", summary)

    def test_deleted_from_vault_default_false_preserves_session_file_detached(
        self,
    ) -> None:
        eid = echo_aec.EchoAEC.record_resource_removal_event(
            self.sm,
            "codex",
            "rapport.md",
            resource_id="fid_456",
            workspace="files",
        )
        self.assertIsNotNone(eid)
        events = self.sm.get_resources(resource_type="aec_event")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["name"], "session_file_detached")
        summary = events[0]["summary"]
        self.assertIn("rapport.md", summary)
        self.assertIn("fid_456", summary)
        self.assertIn("Main", summary)


class TestEchoStorageDeleteFile(unittest.TestCase, IsolatedCodexTestMixin):
    """Scénarios 2, 3 & 4 : EchoStorageProvider.delete_file."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_test_storage_vault_del")

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_storage_vault_del")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.upload_dir = os.path.join(self.tmp_root, "uploads")
        os.makedirs(self.upload_dir, exist_ok=True)

    def tearDown(self) -> None:
        self._stop_isolation()

    def test_delete_file_single_user_multi_chats_and_user_isolation(self) -> None:
        fid = "file-001"
        fname = "doc.docx"
        u_target = "u_target"
        u_other = "u_other"
        _init_user_dbs(u_target, ["chat_1", "chat_2"])
        _init_user_dbs(u_other, ["other_chat"])

        # Fichiers u_target (maître + compagnon + variante + UPLOAD_DIR + symlinks)
        t_files = echo_paths.get_echo_global_path(u_target, "files")
        t_master = _write_text_file(os.path.join(t_files, f"{fid}_{fname}"), "master")
        t_conv = _write_text_file(
            os.path.join(t_files, f"{fid}_doc_converted.md"), "conv"
        )
        t_extra = _write_text_file(
            os.path.join(t_files, f"{fid}_extra.bin"), "extra"
        )
        t_upload = _write_text_file(
            os.path.join(self.upload_dir, f"{fid}_{fname}"), "transit"
        )

        c1_files = echo_paths.get_echo_session_path(u_target, "chat_1", "files")
        c2_files = echo_paths.get_echo_session_path(u_target, "chat_2", "files")
        c1_link = os.path.join(c1_files, f"{fid}_{fname}")
        c1_conv_link = os.path.join(c1_files, f"{fid}_doc_converted.md")
        c2_link = os.path.join(c2_files, f"{fid}_{fname}")
        c2_extra_link = os.path.join(c2_files, f"{fid}_extra.bin")
        _link_or_copy_session_file(t_master, c1_link)
        _link_or_copy_session_file(t_conv, c1_conv_link)
        _link_or_copy_session_file(t_master, c2_link)
        _link_or_copy_session_file(t_extra, c2_extra_link)

        echo_state_manager.EchoStateManager(
            user_id=u_target, chat_id=None
        ).save_resource(
            id=fid,
            name=fname,
            resource_type="binary",
            storage_path=t_master,
        )
        for cid, sp in (("chat_1", c1_link), ("chat_2", c2_link)):
            echo_state_manager.EchoStateManager(
                user_id=u_target, chat_id=cid
            ).save_resource(
                id=fid,
                name=fname,
                resource_type="binary",
                storage_path=sp,
            )

        # Fichiers u_other (doivent rester 100% intacts)
        o_files = echo_paths.get_echo_global_path(u_other, "files")
        o_master = _write_text_file(os.path.join(o_files, f"{fid}_{fname}"), "other")
        o_conv = _write_text_file(
            os.path.join(o_files, f"{fid}_doc_converted.md"), "other_conv"
        )
        o_c_files = echo_paths.get_echo_session_path(u_other, "other_chat", "files")
        o_link = os.path.join(o_c_files, f"{fid}_{fname}")
        _link_or_copy_session_file(o_master, o_link)
        echo_state_manager.EchoStateManager(
            user_id=u_other, chat_id=None
        ).save_resource(
            id=fid,
            name=fname,
            resource_type="binary",
            storage_path=o_master,
        )
        echo_state_manager.EchoStateManager(
            user_id=u_other, chat_id="other_chat"
        ).save_resource(
            id=fid,
            name=fname,
            resource_type="binary",
            storage_path=o_link,
        )

        with (
            mock.patch.object(self.storage_mod, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(self.storage_mod, "_purge_file_rag_points") as purge_mock,
        ):
            res = self.storage_mod.EchoStorageProvider.delete_file(t_master)

        for p in (
            t_master,
            t_conv,
            t_extra,
            t_upload,
            c1_link,
            c1_conv_link,
            c2_link,
            c2_extra_link,
        ):
            self.assertFalse(os.path.lexists(p), f"{p} devrait être supprimé")

        self.assertIsNone(
            echo_state_manager.EchoStateManager(
                user_id=u_target, chat_id=None
            ).get_resource(fid)
        )
        self.assertIsNone(
            echo_state_manager.EchoStateManager(
                user_id=u_target, chat_id="chat_1"
            ).get_resource(fid)
        )
        self.assertIsNone(
            echo_state_manager.EchoStateManager(
                user_id=u_target, chat_id="chat_2"
            ).get_resource(fid)
        )

        # Isolation inter-utilisateurs
        self.assertTrue(os.path.isfile(o_master))
        self.assertTrue(os.path.isfile(o_conv))
        self.assertTrue(os.path.lexists(o_link))
        self.assertIsNotNone(
            echo_state_manager.EchoStateManager(
                user_id=u_other, chat_id=None
            ).get_resource(fid)
        )
        self.assertIsNotNone(
            echo_state_manager.EchoStateManager(
                user_id=u_other, chat_id="other_chat"
            ).get_resource(fid)
        )

        self.assertEqual(res["user_id"], u_target)
        self.assertEqual(res["file_id"], fid)
        self.assertEqual(res["filename"], fname)
        self.assertEqual(
            {c["chat_id"] for c in res["affected_chats"]}, {"chat_1", "chat_2"}
        )
        purge_mock.assert_called_once_with(u_target, fid)

    def test_delete_file_codex_guard_and_selective_qdrant(self) -> None:
        uid = "u_codex_guard"
        fid = "file-cdx-1"
        fname = "notes.md"
        _init_user_dbs(uid, ["chat_a", "chat_b"])

        u_files = echo_paths.get_echo_global_path(uid, "files")
        master_path = _write_text_file(os.path.join(u_files, f"{fid}_{fname}"), "md")

        ca_files = echo_paths.get_echo_session_path(uid, "chat_a", "files")
        cb_files = echo_paths.get_echo_session_path(uid, "chat_b", "files")
        ca_link = os.path.join(ca_files, f"{fid}_{fname}")
        cb_link = os.path.join(cb_files, f"{fid}_{fname}")
        _link_or_copy_session_file(master_path, ca_link)
        _link_or_copy_session_file(master_path, cb_link)

        echo_state_manager.EchoStateManager(
            user_id=uid, chat_id="chat_a"
        ).save_resource(
            id=fid,
            name=fname,
            resource_type="codex",
            storage_path="codex/main/notes.md",
        )
        echo_state_manager.EchoStateManager(
            user_id=uid, chat_id="chat_b"
        ).save_resource(
            id=fid,
            name=fname,
            resource_type="binary",
            storage_path=cb_link,
        )

        with (
            mock.patch.object(self.storage_mod, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(self.storage_mod, "_purge_file_rag_points") as purge_mock,
        ):
            res = self.storage_mod.EchoStorageProvider.delete_file(master_path)

        self.assertFalse(os.path.lexists(master_path))
        self.assertFalse(os.path.lexists(ca_link))
        self.assertFalse(os.path.lexists(cb_link))

        res_a = echo_state_manager.EchoStateManager(
            user_id=uid, chat_id="chat_a"
        ).get_resource(fid)
        self.assertIsNotNone(res_a)
        self.assertEqual(res_a["storage_path"], "codex/main/notes.md")

        res_b = echo_state_manager.EchoStateManager(
            user_id=uid, chat_id="chat_b"
        ).get_resource(fid)
        self.assertIsNone(res_b)

        by_cid = {c["chat_id"]: c for c in res["affected_chats"]}
        self.assertTrue(by_cid["chat_a"]["preserved_in_codex"])
        self.assertFalse(by_cid["chat_a"]["should_purge_qdrant"])
        self.assertFalse(by_cid["chat_b"]["preserved_in_codex"])
        self.assertTrue(by_cid["chat_b"]["should_purge_qdrant"])

        purge_mock.assert_called_once_with(uid, fid, chat_id="chat_b")

    def test_delete_file_legacy_upload_dir_fallback_user_id(self) -> None:
        uid = "u_legacy"
        fid = "file-leg-1"
        fname = "legacy.pdf"
        _init_user_dbs(uid, ["chat_leg"])

        legacy_path = _write_text_file(
            os.path.join(self.upload_dir, f"{fid}_{fname}"), "pdf"
        )
        u_files = echo_paths.get_echo_global_path(uid, "files")
        v_master = _write_text_file(os.path.join(u_files, f"{fid}_{fname}"), "pdf")
        c_files = echo_paths.get_echo_session_path(uid, "chat_leg", "files")
        c_link = os.path.join(c_files, f"{fid}_{fname}")
        _link_or_copy_session_file(v_master, c_link)

        echo_state_manager.EchoStateManager(user_id=uid, chat_id=None).save_resource(
            id=fid,
            name=fname,
            resource_type="media",
            storage_path=v_master,
        )
        echo_state_manager.EchoStateManager(
            user_id=uid, chat_id="chat_leg"
        ).save_resource(
            id=fid,
            name=fname,
            resource_type="media",
            storage_path=c_link,
        )

        with (
            mock.patch.object(self.storage_mod, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(self.storage_mod, "_purge_file_rag_points") as purge_mock,
        ):
            res = self.storage_mod.EchoStorageProvider.delete_file(
                legacy_path, user_id=uid
            )

        self.assertFalse(os.path.lexists(legacy_path))
        self.assertFalse(os.path.lexists(v_master))
        self.assertFalse(os.path.lexists(c_link))
        self.assertIsNone(
            echo_state_manager.EchoStateManager(
                user_id=uid, chat_id=None
            ).get_resource(fid)
        )
        self.assertIsNone(
            echo_state_manager.EchoStateManager(
                user_id=uid, chat_id="chat_leg"
            ).get_resource(fid)
        )
        self.assertEqual(res["user_id"], uid)
        purge_mock.assert_called_once_with(uid, fid)

    def test_delete_file_unlinks_broken_symlink_win1314_safe(self) -> None:
        uid = "u_broken_sym"
        cid = "chat_broken"
        fid = "f42"
        fname = "broken.txt"
        _init_user_dbs(uid, [cid])

        u_files = echo_paths.get_echo_global_path(uid, "files")
        master_path = os.path.join(u_files, f"{fid}_{fname}")
        c_files = echo_paths.get_echo_session_path(uid, cid, "files")
        broken_abs = os.path.abspath(os.path.join(c_files, f"{fid}_{fname}"))

        echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid).save_resource(
            id=fid,
            name=fname,
            resource_type="binary",
            storage_path=broken_abs,
        )

        unlinked_paths: list[str] = []
        orig_lexists = os.path.lexists
        orig_islink = os.path.islink
        orig_unlink = os.unlink

        def _fake_lexists(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                return True
            return orig_lexists(p)

        def _fake_islink(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                return True
            return orig_islink(p)

        def _fake_unlink(p):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(broken_abs):
                unlinked_paths.append(os.path.abspath(p))
                return
            return orig_unlink(p)

        with (
            mock.patch.object(self.storage_mod, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(self.storage_mod, "_purge_file_rag_points") as purge_mock,
            mock.patch("os.path.lexists", side_effect=_fake_lexists),
            mock.patch("os.path.islink", side_effect=_fake_islink),
            mock.patch("os.unlink", side_effect=_fake_unlink),
        ):
            res = self.storage_mod.EchoStorageProvider.delete_file(
                master_path, user_id=uid
            )

        self.assertEqual(unlinked_paths, [broken_abs])
        self.assertEqual([c["chat_id"] for c in res["affected_chats"]], [cid])
        self.assertIn(f"{fid}_{fname}", res["affected_chats"][0]["deleted"])
        self.assertIsNone(
            echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid).get_resource(
                fid
            )
        )
        purge_mock.assert_called_once_with(uid, fid)


class TestFinalizeFileDeletion(
    unittest.IsolatedAsyncioTestCase, IsolatedCodexTestMixin
):
    """Scénario 5 : EchoStorageProvider.finalize_file_deletion."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.storage_mod = load_echo_storage_module("echo_test_storage_finalize_del")

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_storage_finalize_del")

    def setUp(self) -> None:
        self._start_isolation(patch_codex_git=False)
        self.upload_dir = os.path.join(self.tmp_root, "uploads")
        os.makedirs(self.upload_dir, exist_ok=True)

    def tearDown(self) -> None:
        self._stop_isolation()

    async def test_finalize_file_deletion_with_echo_storage_provider(self) -> None:
        uid = "u_fin"
        u_other = "u_other_fin"
        fid = "file-fin-1"
        fname = "spec.md"
        _init_user_dbs(uid, ["chat_1", "chat_2", "chat_linked_only"])
        _init_user_dbs(u_other, ["chat_other"])

        u_files = echo_paths.get_echo_global_path(uid, "files")
        master_path = _write_text_file(os.path.join(u_files, f"{fid}_{fname}"), "spec")
        for cid in ("chat_1", "chat_2"):
            c_dir = echo_paths.get_echo_session_path(uid, cid, "files")
            link = os.path.join(c_dir, f"{fid}_{fname}")
            _link_or_copy_session_file(master_path, link)
            echo_state_manager.EchoStateManager(
                user_id=uid, chat_id=cid
            ).save_resource(
                id=fid,
                name=fname,
                resource_type="codex",
                storage_path=link,
            )

        detach_mock = mock.AsyncMock(return_value=[fid])
        chats_stub = types.ModuleType("open_webui.models.chats")
        chats_stub.Chats = types.SimpleNamespace(detach_files_from_chat=detach_mock)
        models_pkg = sys.modules.get("open_webui.models") or types.ModuleType(
            "open_webui.models"
        )

        locked_calls: list[tuple[str, str]] = []

        @asynccontextmanager
        async def _fake_lock(lock_uid: str, lock_cid: str):
            locked_calls.append((lock_uid, lock_cid))
            yield

        with (
            mock.patch.dict(
                sys.modules,
                {
                    "open_webui.models": models_pkg,
                    "open_webui.models.chats": chats_stub,
                },
            ),
            mock.patch.object(self.storage_mod, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(self.storage_mod, "_purge_file_rag_points"),
            mock.patch.object(echo_paths, "get_codex_lock", _fake_lock),
        ):
            res = await self.storage_mod.EchoStorageProvider.finalize_file_deletion(
                file_id=fid,
                file_path=master_path,
                user_id=uid,
                filename=fname,
                linked_chat_ids=["chat_linked_only", "chat_1"],
                storage=self.storage_mod.EchoStorageProvider,
            )

        self.assertEqual(res["user_id"], uid)
        detached_cids = [call.args[0] for call in detach_mock.await_args_list]
        self.assertEqual(set(detached_cids), {"chat_linked_only", "chat_1", "chat_2"})
        self.assertEqual(len(detached_cids), 3)
        for call in detach_mock.await_args_list:
            self.assertEqual(call.args[1], [fid])

        self.assertEqual(
            set(locked_calls),
            {(uid, "chat_linked_only"), (uid, "chat_1"), (uid, "chat_2")},
        )

        # AEC vault_file_deleted uniquement dans chat_1 et chat_2
        for cid in ("chat_1", "chat_2"):
            evts = echo_state_manager.EchoStateManager(
                user_id=uid, chat_id=cid
            ).get_resources(resource_type="aec_event")
            self.assertEqual(len(evts), 1)
            self.assertEqual(evts[0]["name"], "vault_file_deleted")
            self.assertIn(fname, evts[0]["summary"])

        self.assertEqual(
            echo_state_manager.EchoStateManager(
                user_id=uid, chat_id="chat_linked_only"
            ).get_resources(resource_type="aec_event"),
            [],
        )
        self.assertEqual(
            echo_state_manager.EchoStateManager(
                user_id=u_other, chat_id="chat_other"
            ).get_resources(resource_type="aec_event"),
            [],
        )

    async def test_finalize_file_deletion_with_third_party_storage_stub(self) -> None:
        third_party = types.SimpleNamespace(delete_file=mock.MagicMock())
        detach_mock = mock.AsyncMock(return_value=["f_ext"])
        chats_stub = types.ModuleType("open_webui.models.chats")
        chats_stub.Chats = types.SimpleNamespace(detach_files_from_chat=detach_mock)
        models_pkg = sys.modules.get("open_webui.models") or types.ModuleType(
            "open_webui.models"
        )

        @asynccontextmanager
        async def _fake_lock(lock_uid: str, lock_cid: str):
            yield

        with (
            mock.patch.dict(
                sys.modules,
                {
                    "open_webui.models": models_pkg,
                    "open_webui.models.chats": chats_stub,
                },
            ),
            mock.patch.object(echo_paths, "get_codex_lock", _fake_lock),
        ):
            res = await self.storage_mod.EchoStorageProvider.finalize_file_deletion(
                file_id="f_ext",
                file_path="/ext/path/doc.txt",
                user_id="u_ext",
                filename="doc.txt",
                linked_chat_ids=["c_ext_1", "c_ext_2"],
                storage=third_party,
            )

        third_party.delete_file.assert_called_once_with("/ext/path/doc.txt")
        self.assertEqual(res["affected_chats"], [])
        self.assertEqual(
            [c.args for c in detach_mock.await_args_list],
            [("c_ext_1", ["f_ext"]), ("c_ext_2", ["f_ext"])],
        )


class TestChatsGetChatIdsByFileId(unittest.IsolatedAsyncioTestCase):
    """Scénario 6 : models/chats.py ChatTable.get_chat_ids_by_file_id."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chats_mod = _load_chats_module()

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_loaded_modules("echo_test_models_chats_vault_del")

    async def test_get_chat_ids_by_file_id_returns_distinct_and_empty_guard(
        self,
    ) -> None:
        table = self.chats_mod.ChatTable()
        self.assertEqual(await table.get_chat_ids_by_file_id(""), [])

        executed_stmts = []

        class _FakeResult:
            def all(self):
                return [("c1",), ("c2",), (None,)]

        class _FakeSession:
            async def execute(self, stmt):
                executed_stmts.append(stmt)
                return _FakeResult()

        @asynccontextmanager
        async def _fake_db_ctx(db=None):
            yield _FakeSession()

        with mock.patch.object(
            self.chats_mod, "get_async_db_context", _fake_db_ctx
        ):
            chat_ids = await table.get_chat_ids_by_file_id("f1")

        self.assertEqual(chat_ids, ["c1", "c2"])
        self.assertEqual(len(executed_stmts), 1)
        self.assertTrue(executed_stmts[0].is_distinct)


if __name__ == "__main__":
    unittest.main()
