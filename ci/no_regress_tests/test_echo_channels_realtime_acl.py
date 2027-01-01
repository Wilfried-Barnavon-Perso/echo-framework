# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration du Lot 2 — Bus temps réel WM, contrôle d'accès & masquage."""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


import echo_constants  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_window_manager  # noqa: E402


def _drain_queue(q: asyncio.Queue) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    while not q.empty():
        items.append(q.get_nowait())
    return items


def _build_sqlalchemy_stub() -> Dict[str, types.ModuleType]:
    """Construit un stub SQLAlchemy minimal permettant d'importer models/chats.py."""

    class _Expr:
        def __init__(self, desc_str: str):
            self.desc_str = desc_str

        def __getitem__(self, key: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}[{key!r}]")

        def as_boolean(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.as_boolean()")

        def is_not(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.is_not({val!r})")

        def is_(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.is_({val!r})")

        def asc(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.asc()")

        def desc(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.desc()")

        def ilike(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.ilike({val!r})")

        def __eq__(self, other: Any) -> "_Expr":  # type: ignore[override]
            return _Expr(f"({self.desc_str} == {other!r})")

        def __gt__(self, other: Any) -> "_Expr":
            return _Expr(f"({self.desc_str} > {other!r})")

        def __invert__(self) -> "_Expr":
            return _Expr(f"~({self.desc_str})")

        def exists(self) -> "_Expr":
            return _Expr(f"exists({self.desc_str})")

    class _Column(_Expr):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__("Column")

        def __set_name__(self, owner: Any, name: str) -> None:
            self.desc_str = f"{owner.__name__}.{name}"

    class _SelectStmt:
        def __init__(self, *cols: Any):
            self.cols = cols
            self.where_clauses: List[Any] = []
            self.filter_by_kwargs: List[Dict[str, Any]] = []

        def filter_by(self, **kwargs: Any) -> "_SelectStmt":
            self.filter_by_kwargs.append(kwargs)
            return self

        def filter(self, *args: Any) -> "_SelectStmt":
            self.where_clauses.extend(args)
            return self

        def where(self, *args: Any) -> "_SelectStmt":
            self.where_clauses.extend(args)
            return self

        def order_by(self, *args: Any) -> "_SelectStmt":
            return self

        def offset(self, *args: Any) -> "_SelectStmt":
            return self

        def limit(self, *args: Any) -> "_SelectStmt":
            return self

        def exists(self) -> "_Expr":
            return _Expr("select.exists()")

    sa_mod = types.ModuleType("sqlalchemy")
    for sym in ("JSON", "BigInteger", "Boolean", "String", "Text"):
        setattr(sa_mod, sym, object)
    sa_mod.Column = _Column
    sa_mod.ForeignKey = lambda *a, **kw: None
    sa_mod.Index = lambda *a, **kw: None
    sa_mod.UniqueConstraint = lambda *a, **kw: None
    sa_mod.and_ = lambda *a: _Expr("and_(" + ",".join(str(getattr(x, "desc_str", x)) for x in a) + ")")
    sa_mod.or_ = lambda *a: _Expr("or_(" + ",".join(str(getattr(x, "desc_str", x)) for x in a) + ")")
    sa_mod.delete = lambda *a, **kw: _SelectStmt(*a)
    sa_mod.exists = lambda *a, **kw: _Expr("exists")
    sa_mod.func = types.SimpleNamespace(coalesce=lambda *a: _Expr("coalesce"))
    sa_mod.select = lambda *a: _SelectStmt(*a)
    sa_mod.text = lambda s: s
    sa_mod.update = lambda *a, **kw: _SelectStmt(*a)

    sa_ext_mod = types.ModuleType("sqlalchemy.ext")
    sa_ext_async = types.ModuleType("sqlalchemy.ext.asyncio")
    sa_ext_async.AsyncSession = object

    sa_orm_mod = types.ModuleType("sqlalchemy.orm")
    sa_orm_attrs = types.ModuleType("sqlalchemy.orm.attributes")
    sa_orm_attrs.flag_modified = lambda *a, **kw: None

    sa_sql_mod = types.ModuleType("sqlalchemy.sql")
    sa_sql_mod.case = lambda *a, **kw: _Expr("case")
    sa_sql_mod.exists = lambda *a, **kw: _Expr("exists")
    sa_sql_expr = types.ModuleType("sqlalchemy.sql.expression")
    sa_sql_expr.bindparam = lambda *a, **kw: _Expr("bindparam")

    return {
        "sqlalchemy": sa_mod,
        "sqlalchemy.ext": sa_ext_mod,
        "sqlalchemy.ext.asyncio": sa_ext_async,
        "sqlalchemy.orm": sa_orm_mod,
        "sqlalchemy.orm.attributes": sa_orm_attrs,
        "sqlalchemy.sql": sa_sql_mod,
        "sqlalchemy.sql.expression": sa_sql_expr,
    }


def _load_lot2_modules(access_grants_cls: Any, auth_user_provider: Any = None):
    """Charge models/chats.py, echo/http_utils.py et echo/routers/wm.py avec stubs isolés."""
    stubs = _build_sqlalchemy_stub()

    owui_pkg = types.ModuleType("open_webui")
    owui_pkg.__path__ = []
    env_stub = types.ModuleType("echo_server.env")
    env_stub.ENABLE_ADMIN_CHAT_ACCESS = False
    env_stub.WEBUI_AUTH_TRUSTED_EMAIL_HEADER = ""

    constants_stub = types.ModuleType("echo_server.constants")
    constants_stub.ERROR_MESSAGES = types.SimpleNamespace(
        ACCESS_PROHIBITED="Access prohibited",
        NOT_FOUND="Session introuvable.",
        DEFAULT=lambda e="": str(e),
    )

    internal_pkg = types.ModuleType("open_webui.internal")
    db_stub = types.ModuleType("open_webui.internal.db")

    class _Base:
        pass

    @asynccontextmanager
    async def _get_async_db_context(db=None):
        yield db

    db_stub.Base = _Base
    db_stub.JSONField = object
    db_stub.async_engine = None
    db_stub.get_async_db = _get_async_db_context
    db_stub.get_async_db_context = _get_async_db_context

    models_pkg = types.ModuleType("open_webui.models")
    models_pkg.__path__ = []

    chat_views_stub = types.ModuleType("open_webui.models.chat_views")
    chat_views_stub.ChatViewState = object

    notifications_stub = types.ModuleType("open_webui.models.notifications")
    notifications_stub.emit_changes = lambda *a, **kw: None

    comments_stub = types.ModuleType("open_webui.models.comments")
    comments_stub.delete_resource_comments = lambda *a, **kw: None

    access_grants_stub = types.ModuleType("open_webui.models.access_grants")
    access_grants_stub.AccessGrants = access_grants_cls

    automations_stub = types.ModuleType("open_webui.models.automations")
    automations_stub.AutomationRun = object

    chat_messages_stub = types.ModuleType("open_webui.models.chat_messages")
    chat_messages_stub.ChatMessage = types.SimpleNamespace(
        id="ChatMessage.id",
        chat_id="ChatMessage.chat_id",
        role="ChatMessage.role",
        done=types.SimpleNamespace(is_=lambda v: None),
    )
    chat_messages_stub.ChatMessages = object

    folders_stub = types.ModuleType("open_webui.models.folders")
    folders_stub.Folders = types.SimpleNamespace(get_folder_by_id=mock.AsyncMock(return_value=None))

    tags_stub = types.ModuleType("open_webui.models.tags")
    tags_stub.Tag = object
    tags_stub.TagModel = object
    tags_stub.Tags = object

    shared_chats_stub = types.ModuleType("open_webui.models.shared_chats")
    shared_chats_stub.SharedChats = types.SimpleNamespace(
        get_by_chat_id=mock.AsyncMock(return_value=None)
    )

    utils_pkg = types.ModuleType("open_webui.utils")
    utils_pkg.__path__ = []
    misc_stub = types.ModuleType("open_webui.utils.misc")
    misc_stub.get_output_text = lambda *a, **kw: ""
    misc_stub.sanitize_data_for_db = lambda d: d
    misc_stub.sanitize_text_for_db = lambda s: s

    async def _default_user():
        if auth_user_provider:
            return await auth_user_provider()
        return types.SimpleNamespace(id="u_default", role="user", name="Default")

    auth_stub = types.ModuleType("echo_server.auth")
    auth_stub.VERIFIED_USER_ROLES = {"user", "admin"}
    auth_stub.bearer_security = lambda *a, **kw: None
    auth_stub.get_current_user = _default_user
    auth_stub.get_verified_user = _default_user
    auth_stub.get_verified_user_by_token = mock.AsyncMock(return_value=None)

    echo_pkg = types.ModuleType("echo_server.echo")
    echo_pkg.__path__ = []
    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    stubs.update(
        {
            "open_webui": owui_pkg,
            "echo_server.env": env_stub,
            "echo_server.constants": constants_stub,
            "open_webui.internal": internal_pkg,
            "open_webui.internal.db": db_stub,
            "open_webui.models": models_pkg,
            "open_webui.models.chat_views": chat_views_stub,
            "open_webui.models.notifications": notifications_stub,
            "open_webui.models.comments": comments_stub,
            "open_webui.models.access_grants": access_grants_stub,
            "open_webui.models.automations": automations_stub,
            "open_webui.models.chat_messages": chat_messages_stub,
            "open_webui.models.folders": folders_stub,
            "open_webui.models.tags": tags_stub,
            "open_webui.models.shared_chats": shared_chats_stub,
            "open_webui.utils": utils_pkg,
            "open_webui.utils.misc": misc_stub,
            "echo_server.auth": auth_stub,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.runtime": runtime_stub,
        }
    )

    saved: Dict[str, Any] = {}
    missing: List[str] = []
    for k, v in stubs.items():
        if k in sys.modules:
            saved[k] = sys.modules[k]
        else:
            missing.append(k)
        sys.modules[k] = v

    def _exec(mod_name: str, rel_path: Path):
        spec = importlib.util.spec_from_file_location(mod_name, rel_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    try:
        import echo_host_store

        chats_mod = types.SimpleNamespace(
            Chats=echo_host_store.HostChats,
            is_channel_chat=echo_host_store.is_channel_chat,
        )
        http_utils_mod = _exec(
            "echo_server.echo.http_utils",
            BACKEND_DIR / "echo_server" / "echo" / "http_utils.py",
        )
        wm_mod = _exec(
            "echo_server.echo.routers.wm",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "wm.py",
        )
    except Exception:
        for k in (
            "echo_server.echo.http_utils",
            "echo_server.echo.routers.wm",
        ):
            sys.modules.pop(k, None)
        for k in missing:
            sys.modules.pop(k, None)
        for k, orig in saved.items():
            sys.modules[k] = orig
        raise

    def _cleanup() -> None:
        for k in (
            "echo_server.echo.http_utils",
            "echo_server.echo.routers.wm",
        ):
            sys.modules.pop(k, None)
        for k in missing:
            sys.modules.pop(k, None)
        for k, orig in saved.items():
            sys.modules[k] = orig

    return chats_mod, http_utils_mod, wm_mod, _cleanup


# ==============================================================================
# (a) & (b) EchoWindowManager : send_to_user, broadcast_to_chat & zéro SQLite
# ==============================================================================
class TestEchoWindowManagerChannelRouting(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)
        self.users_root = os.path.join(self._tmp_dir.name, "users")
        os.makedirs(self.users_root, exist_ok=True)
        missing_db = os.path.join(self._tmp_dir.name, "missing_webui.db")
        for p in (
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_window_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_window_manager, "_OWUI_DB_PATH", missing_db),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_echo_window_manager_class_contains_no_sqlite_queries(self) -> None:
        src = (LIBS_DIR / "echo_window_manager.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        cls_node = next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "EchoWindowManager"
        )
        cls_src = ast.get_source_segment(src, cls_node) or ""
        self.assertNotIn("sqlite3", cls_src)
        self.assertNotIn("webui.db", cls_src)

    def test_send_to_user_strictly_private_to_target(self) -> None:
        async def _run() -> None:
            wm = echo_window_manager.EchoWindowManager()
            q_wil = wm.subscribe("uid_wil", "tab_wil")
            q_marie_1 = wm.subscribe("uid_marie", "tab_marie_1")
            q_marie_2 = wm.subscribe("uid_marie", "tab_marie_2")
            q_paul = wm.subscribe("uid_paul", "tab_paul")

            whisper_evt = {"type": "whisper", "from": "uid_wil", "msg": "Privé pour Marie"}
            delivered = await wm.send_to_user("uid_marie", whisper_evt)

            self.assertEqual(delivered, 2)
            self.assertEqual(_drain_queue(q_marie_1), [whisper_evt])
            self.assertEqual(_drain_queue(q_marie_2), [whisper_evt])
            self.assertEqual(_drain_queue(q_wil), [])
            self.assertEqual(_drain_queue(q_paul), [])

            delivered_excl = await wm.send_to_user(
                "uid_marie", whisper_evt, exclude_client_id="tab_marie_1"
            )
            self.assertEqual(delivered_excl, 1)
            self.assertEqual(_drain_queue(q_marie_1), [])
            self.assertEqual(_drain_queue(q_marie_2), [whisper_evt])
            self.assertEqual(_drain_queue(q_wil), [])

        asyncio.run(_run())

    def test_send_to_user_disconnected_no_fallback_broadcast(self) -> None:
        async def _run() -> None:
            wm = echo_window_manager.EchoWindowManager()
            q_wil = wm.subscribe("uid_wil", "tab_wil")
            q_paul = wm.subscribe("uid_paul", "tab_paul")

            whisper_evt = {"type": "whisper", "msg": "Marie absente"}
            delivered = await wm.send_to_user("uid_marie", whisper_evt)
            self.assertEqual(delivered, 0)
            self.assertEqual(_drain_queue(q_wil), [])
            self.assertEqual(_drain_queue(q_paul), [])

            delivered_empty = await wm.send_to_user("", whisper_evt)
            self.assertEqual(delivered_empty, 0)
            self.assertEqual(_drain_queue(q_wil), [])
            self.assertEqual(_drain_queue(q_paul), [])

        asyncio.run(_run())

    def test_broadcast_to_chat_targets_joined_members_only_and_zero_sqlite(self) -> None:
        async def _run() -> None:
            wm = echo_window_manager.EchoWindowManager()
            channel_cid = "chan_lot2_001"
            q_wil = wm.subscribe("uid_wil", "tab_wil")
            q_marie = wm.subscribe("uid_marie", "tab_marie")
            q_paul = wm.subscribe("uid_paul", "tab_paul")  # pending / declined
            q_intrus = wm.subscribe("uid_intrus", "tab_intrus")

            with mock.patch.object(
                sqlite3, "connect", side_effect=AssertionError("SQLite interdit dans EchoWindowManager")
            ):
                wm.set_channel_members(channel_cid, {"uid_wil", "uid_marie"})
                self.assertEqual(wm.get_channel_members(channel_cid), {"uid_wil", "uid_marie"})

                state_evt = {"type": "channel_state", "chat_id": channel_cid, "step": 1}
                delivered = await wm.broadcast_to_chat("uid_wil", channel_cid, state_evt)

                self.assertEqual(delivered, 2)
                self.assertEqual(_drain_queue(q_wil), [state_evt])
                self.assertEqual(_drain_queue(q_marie), [state_evt])
                self.assertEqual(_drain_queue(q_paul), [])
                self.assertEqual(_drain_queue(q_intrus), [])

                # Aucun fallback global si tous les destinataires du canal sont hors-ligne
                wm.unsubscribe("uid_wil", "tab_wil")
                wm.unsubscribe("uid_marie", "tab_marie")
                delivered_offline = await wm.broadcast_to_chat("uid_wil", channel_cid, state_evt)
                self.assertEqual(delivered_offline, 0)
                self.assertEqual(_drain_queue(q_paul), [])
                self.assertEqual(_drain_queue(q_intrus), [])

                wm.set_channel_members(channel_cid, set())
                self.assertEqual(wm.get_channel_members(channel_cid), set())

        asyncio.run(_run())

    def test_open_tab_canvas_frame_and_cognition_update_channel_fanout_without_sqlite(self) -> None:
        async def _run() -> None:
            wm = echo_window_manager.EchoWindowManager()
            channel_cid = "chan_lot2_events"
            q_wil = wm.subscribe("uid_wil", "tab_wil")
            q_marie = wm.subscribe("uid_marie", "tab_marie")
            q_paul = wm.subscribe("uid_paul", "tab_paul")  # pending / declined

            with mock.patch.object(
                sqlite3, "connect", side_effect=AssertionError("SQLite interdit dans EchoWindowManager")
            ):
                wm.set_channel_members(channel_cid, {"uid_wil", "uid_marie"})

                await wm.open_tab("uid_wil", channel_cid, "codex", {"path": "main.py"})
                await wm.broadcast_canvas_frame(
                    "uid_wil",
                    channel_cid,
                    {"id": "win_1", "html": "<div>Hello</div>", "title": "Preview"},
                )
                wm.notify_cognition_update(channel_cid, seq=9, user_id="uid_wil")

                # Canaux secondaires raccordés sur broadcast_to_chat
                await wm.broadcast_terminal_state("uid_wil", channel_cid, {"sid": "t1"}, action="opened")
                await wm.broadcast_browser_frame("uid_wil", channel_cid, {"url": "https://example.org"})
                await wm.broadcast_wait_timer("uid_wil", channel_cid, 15, active=True)
                await wm.broadcast_canvas_status("uid_wil", channel_cid, ["win_1"], "completed")
                await wm.broadcast_active_model("uid_wil", channel_cid, "MODEL_APOLLO")

            expected_types = [
                "echo_open_tab",
                "window_mounted",
                "echo_cognition_update",
                "echo_terminal_state",
                "echo_browser_frame",
                "echo_wait_timer",
                "echo_canvas_status",
                "echo_active_model",
            ]
            wil_events = _drain_queue(q_wil)
            marie_events = _drain_queue(q_marie)
            paul_events = _drain_queue(q_paul)

            self.assertEqual([e["type"] for e in wil_events], expected_types)
            self.assertEqual([e["type"] for e in marie_events], expected_types)
            self.assertEqual(paul_events, [])
            self.assertEqual(wil_events[2]["seq"], 9)
            self.assertEqual(marie_events[2]["seq"], 9)

        asyncio.run(_run())


# ==============================================================================
# (c) Chats (is_channel_chat, has_chat_access, filtres) & resolve_authorized_chat_owner
# ==============================================================================
class TestChatsAccessAndResolveAuthorizedOwner(unittest.TestCase):
    def setUp(self) -> None:
        self.grant_calls: List[Dict[str, Any]] = []
        self.grants: Dict[tuple, bool] = {}
        parent = self

        class _FakeAccessGrants:
            @staticmethod
            async def has_access(
                user_id: str,
                resource_type: str,
                resource_id: str,
                permission: str = "read",
                db: Any = None,
            ) -> bool:
                parent.grant_calls.append(
                    {
                        "user_id": user_id,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "permission": permission,
                    }
                )
                return bool(
                    parent.grants.get((user_id, resource_type, resource_id, permission), False)
                )

        self.grants_cls = _FakeAccessGrants
        self.chats_mod, self.http_utils_mod, self.wm_mod, cleanup = _load_lot2_modules(
            _FakeAccessGrants
        )
        self.addCleanup(cleanup)

    def test_is_channel_chat_and_sidebar_list_exclusion_filter(self) -> None:
        import echo_host_store as hs

        self.assertTrue(self.chats_mod.is_channel_chat({"is_channel": True}))
        self.assertFalse(self.chats_mod.is_channel_chat({"is_channel": False}))
        self.assertFalse(self.chats_mod.is_channel_chat({"is_channel": "true"}))
        self.assertFalse(self.chats_mod.is_channel_chat({}))
        self.assertFalse(self.chats_mod.is_channel_chat(None))

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / "webui.db"
                with mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(db_path)}, clear=False):
                    hs.ensure_webui_db_schema(db_path)
                    await hs.HostChats.insert_new_chat(
                        "priv_1", "uid_wil", hs.HostChatForm(chat={"title": "Privé"}), internal_meta={}
                    )
                    await hs.HostChats.insert_new_chat(
                        "chan_1",
                        "uid_wil",
                        hs.HostChatForm(chat={"title": "Canal"}),
                        internal_meta={"is_channel": True},
                    )
                    await hs.HostChats.insert_new_chat(
                        "int_1",
                        "uid_wil",
                        hs.HostChatForm(chat={"title": "Interne"}),
                        internal_meta={"internal": True},
                    )
                    rows = await hs.HostChats.get_chat_list_by_user_id("uid_wil")
                    self.assertEqual([r.id for r in rows], ["priv_1"])

        asyncio.run(_run())

    def test_has_chat_access_and_resolve_authorized_chat_owner(self) -> None:
        from fastapi import HTTPException

        channel_chat = types.SimpleNamespace(
            id="chan_1",
            user_id="uid_wil",
            meta={"is_channel": True},
            folder_id=None,
        )
        private_chat = types.SimpleNamespace(
            id="priv_1",
            user_id="uid_wil",
            meta={},
            folder_id=None,
        )

        self.grants[("uid_marie", "echo_channel", "chan_1", "read")] = True
        self.grants[("uid_marie", "echo_channel", "chan_1", "write")] = True
        self.grants[("uid_reader", "echo_channel", "chan_1", "read")] = True
        # uid_paul (pending/declined/intrus) n'a aucun grant

        async def _fake_get_chat_by_id(cid: str, db=None):
            if cid == "chan_1":
                return channel_chat
            if cid == "priv_1":
                return private_chat
            return None

        user_wil = types.SimpleNamespace(id="uid_wil", role="user")
        user_marie = types.SimpleNamespace(id="uid_marie", role="user")
        user_reader = types.SimpleNamespace(id="uid_reader", role="user")
        user_paul = types.SimpleNamespace(id="uid_paul", role="user")

        async def _run() -> None:
            import echo_host_store

            def _sync_has_access(conn, user_id, resource_type, resource_id, permission="read"):
                self.grant_calls.append(
                    {
                        "user_id": user_id,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "permission": permission,
                    }
                )
                return bool(
                    self.grants.get((user_id, resource_type, resource_id, permission), False)
                )

            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            db_path = Path(tmp.name) / "webui.db"
            echo_host_store.ensure_webui_db_schema(db_path)
            with mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(db_path)}, clear=False), mock.patch.object(
                echo_host_store.HostChats, "get_chat_by_id", side_effect=_fake_get_chat_by_id
            ), mock.patch.object(
                echo_host_store.HostChats, "get_chat_metadata_by_id", side_effect=_fake_get_chat_by_id
            ), mock.patch.object(
                echo_host_store.HostAccessGrants, "_has_access_conn", side_effect=_sync_has_access
            ):
                # Vérification directe Chats.has_chat_access
                self.assertTrue(
                    await self.chats_mod.Chats.has_chat_access(
                        "chan_1", user_wil, permission="write", chat=channel_chat
                    )
                )
                self.assertTrue(
                    await self.chats_mod.Chats.has_chat_access(
                        "chan_1", user_marie, permission="read", chat=channel_chat
                    )
                )
                self.assertTrue(
                    await self.chats_mod.Chats.has_chat_access(
                        "chan_1", user_marie, permission="write", chat=channel_chat
                    )
                )
                self.assertFalse(
                    await self.chats_mod.Chats.has_chat_access(
                        "chan_1", user_paul, permission="read", chat=channel_chat
                    )
                )
                # Un chat privé ne doit pas passer par echo_channel
                calls_before = len(self.grant_calls)
                self.assertFalse(
                    await self.chats_mod.Chats.has_chat_access(
                        "priv_1", user_marie, permission="read", chat=private_chat
                    )
                )
                new_calls = self.grant_calls[calls_before:]
                self.assertFalse(any(c["resource_type"] == "echo_channel" for c in new_calls))

                # resolve_authorized_chat_owner : 401 si non authentifié
                with self.assertRaises(HTTPException) as ctx_401:
                    await self.http_utils_mod.resolve_authorized_chat_owner("chan_1", None)
                self.assertEqual(ctx_401.exception.status_code, 401)

                # 404 si absent et allow_unsaved_owner=False
                with self.assertRaises(HTTPException) as ctx_404:
                    await self.http_utils_mod.resolve_authorized_chat_owner(
                        "unknown_cid", user_wil, allow_unsaved_owner=False
                    )
                self.assertEqual(ctx_404.exception.status_code, 404)

                # allow_unsaved_owner=True autorise le créateur courant
                owner_uid, safe_owner, chat_obj = await self.http_utils_mod.resolve_authorized_chat_owner(
                    "unsaved_cid", user_wil, allow_unsaved_owner=True
                )
                self.assertEqual((owner_uid, safe_owner, chat_obj), ("uid_wil", "uid_wil", None))

                # Owner autorisé même avec require_owner=True
                owner_uid, safe_owner, chat_obj = await self.http_utils_mod.resolve_authorized_chat_owner(
                    "chan_1", user_wil, permission="write", require_owner=True
                )
                self.assertEqual(owner_uid, "uid_wil")
                self.assertEqual(safe_owner, "uid_wil")
                self.assertIs(chat_obj, channel_chat)

                # Membre invité (Marie) autorisé en read et write avec owner_uid = uid_wil
                for perm in ("read", "write"):
                    o_uid, s_uid, c_obj = await self.http_utils_mod.resolve_authorized_chat_owner(
                        "chan_1", user_marie, permission=perm, require_owner=False
                    )
                    self.assertEqual((o_uid, s_uid, c_obj), ("uid_wil", "uid_wil", channel_chat))

                # Membre lecture seule bloqué sur write
                with self.assertRaises(HTTPException) as ctx_ro:
                    await self.http_utils_mod.resolve_authorized_chat_owner(
                        "chan_1", user_reader, permission="write"
                    )
                self.assertEqual(ctx_ro.exception.status_code, 403)

                # Membre invité (Marie) bloqué si require_owner=True
                with self.assertRaises(HTTPException) as ctx_owner:
                    await self.http_utils_mod.resolve_authorized_chat_owner(
                        "chan_1", user_marie, permission="read", require_owner=True
                    )
                self.assertEqual(ctx_owner.exception.status_code, 403)

                # Intrus / pending / declined (Paul) bloqué en 403
                with self.assertRaises(HTTPException) as ctx_intrus:
                    await self.http_utils_mod.resolve_authorized_chat_owner(
                        "chan_1", user_paul, permission="read"
                    )
                self.assertEqual(ctx_intrus.exception.status_code, 403)

        asyncio.run(_run())


# ==============================================================================
# (c) Masquage google_email & hydratation membres dans wm_get_chat_snapshot
# ==============================================================================
class TestWmGetChatSnapshotMaskingAndHydration(unittest.TestCase):
    def setUp(self) -> None:
        self.grants: Dict[tuple, bool] = {
            ("uid_marie", "echo_channel", "chan_snap_1", "read"): True,
        }
        parent = self

        class _FakeAccessGrants:
            @staticmethod
            async def has_access(
                user_id: str,
                resource_type: str,
                resource_id: str,
                permission: str = "read",
                db: Any = None,
            ) -> bool:
                return bool(
                    parent.grants.get((user_id, resource_type, resource_id, permission), False)
                )

        self.grants_cls = _FakeAccessGrants
        self.chats_mod, self.http_utils_mod, self.wm_mod, cleanup = _load_lot2_modules(
            _FakeAccessGrants
        )
        self.addCleanup(cleanup)

    def test_wm_get_chat_snapshot_masks_google_email_for_non_owner_and_hydrates_joined_only(self) -> None:
        from fastapi import HTTPException

        channel_chat = types.SimpleNamespace(
            id="chan_snap_1",
            user_id="uid_wil",
            meta={
                "is_channel": True,
                "channel": {
                    "members": {
                        "uid_marie": {"status": "joined", "echo_number": 2},
                        "uid_paul": {"status": "pending", "echo_number": 3},
                        "uid_alice": {"status": "declined", "echo_number": 4},
                    }
                },
            },
            folder_id=None,
        )

        wm = echo_window_manager.EchoWindowManager()
        snapshot_calls: List[tuple] = []

        def _fake_get_chat_snapshot(
            owner_uid: str, cid: str, gauge_override: Any = None
        ) -> Dict[str, Any]:
            snapshot_calls.append((owner_uid, cid))
            return {
                "chat_id": cid,
                "google_email": "wil.secret@gmail.com",
                "user_email": "wil.owner@example.com",
                "project_id": "proj-secret-42",
                "tenant_id": "tenant-secret-7",
                "user_tier": "ULTRA",
                "quota_payload": {"mode": "usage_ledger", "totals": {"estimated_cost_usd": 42.5}},
                "credits_val": 99.5,
                "active_model": "MODEL_APOLLO",
                "context_stats": {
                    "google_email": "wil.secret@gmail.com",
                    "user_email": "wil.owner@example.com",
                    "project_id": "proj-secret-42",
                    "tenant_id": "tenant-secret-7",
                    "user_tier": "ULTRA",
                    "quota_payload": {"mode": "usage_ledger", "totals": {"estimated_cost_usd": 42.5}},
                    "credits_val": 99.5,
                    "tokens": 1234,
                },
            }

        private_keys = (
            "google_email",
            "user_email",
            "project_id",
            "tenant_id",
            "user_tier",
            "quota_payload",
            "credits_val",
        )

        async def _fake_reconcile(owner_uid: str, cid: str) -> None:
            return None

        user_wil = types.SimpleNamespace(id="uid_wil", role="user")
        user_marie = types.SimpleNamespace(id="uid_marie", role="user")
        user_paul = types.SimpleNamespace(id="uid_paul", role="user")
        resolve_gauge_mock = mock.AsyncMock(return_value={"quota_model": "secret-m"})

        async def _run() -> None:
            import echo_host_store

            def _sync_has_access(conn, user_id, resource_type, resource_id, permission="read"):
                return bool(
                    self.grants.get((user_id, resource_type, resource_id, permission), False)
                )

            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            db_path = Path(tmp.name) / "webui.db"
            echo_host_store.ensure_webui_db_schema(db_path)
            with mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(db_path)}, clear=False), mock.patch.object(
                echo_host_store.HostChats, "get_chat_by_id", new=mock.AsyncMock(return_value=channel_chat)
            ), mock.patch.object(
                echo_host_store.HostChats, "get_chat_metadata_by_id", new=mock.AsyncMock(return_value=channel_chat)
            ), mock.patch.object(
                echo_host_store.HostAccessGrants, "_has_access_conn", side_effect=_sync_has_access
            ), mock.patch.object(
                self.wm_mod, "get_window_manager", return_value=wm
            ), mock.patch.object(
                wm, "reconcile_canvas_frames", side_effect=_fake_reconcile
            ), mock.patch.object(
                wm, "get_chat_snapshot", side_effect=_fake_get_chat_snapshot
            ), mock.patch.object(
                self.wm_mod.EchoUI, "resolve_engine_gauge_snapshot", new=resolve_gauge_mock
            ):
                # 1. Owner : clés privées multi-moteurs conservées + membres hydratés (joined + owner uniquement)
                resp_owner = await self.wm_mod.wm_get_chat_snapshot(
                    "chan_snap_1", refresh=False, user=user_wil
                )
                self.assertEqual(resp_owner.status_code, 200)
                body_owner = json.loads(resp_owner.body.decode("utf-8"))
                self.assertEqual(body_owner.get("google_email"), "wil.secret@gmail.com")
                self.assertEqual(body_owner.get("user_email"), "wil.owner@example.com")
                self.assertEqual(body_owner.get("project_id"), "proj-secret-42")
                self.assertEqual(body_owner.get("tenant_id"), "tenant-secret-7")
                self.assertEqual(body_owner.get("user_tier"), "ULTRA")
                self.assertEqual(body_owner.get("quota_payload", {}).get("totals", {}).get("estimated_cost_usd"), 42.5)
                self.assertEqual(body_owner.get("credits_val"), 99.5)
                for pkey in private_keys:
                    self.assertIn(pkey, body_owner.get("context_stats", {}))
                self.assertEqual(wm.get_channel_members("chan_snap_1"), {"uid_wil", "uid_marie"})

                # 2. Membre invité (Marie) avec refresh=True : aucune clé privée + aucun appel resolve_engine_gauge_snapshot
                resp_marie = await self.wm_mod.wm_get_chat_snapshot(
                    "chan_snap_1", refresh=True, user=user_marie
                )
                self.assertEqual(resp_marie.status_code, 200)
                resolve_gauge_mock.assert_not_awaited()
                body_marie = json.loads(resp_marie.body.decode("utf-8"))
                for pkey in private_keys:
                    self.assertNotIn(pkey, body_marie)
                    self.assertNotIn(pkey, body_marie.get("context_stats", {}))
                self.assertEqual(body_marie.get("context_stats", {}).get("tokens"), 1234)
                self.assertEqual(snapshot_calls, [("uid_wil", "chan_snap_1"), ("uid_wil", "chan_snap_1")])

                # 3. Non-membre / pending (Paul) : 403
                with self.assertRaises(HTTPException) as ctx_403:
                    await self.wm_mod.wm_get_chat_snapshot(
                        "chan_snap_1", refresh=False, user=user_paul
                    )
                self.assertEqual(ctx_403.exception.status_code, 403)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
