# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration du Lot 3 — Cycle de vie Canaux, Debounce, Sentinelle & Partenaires."""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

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


import echo_channels  # noqa: E402
import echo_constants  # noqa: E402
import echo_paths  # noqa: E402
import echo_prompts  # noqa: E402
import echo_protocol  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_window_manager  # noqa: E402


def _drain_queue(q: asyncio.Queue) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    while not q.empty():
        items.append(q.get_nowait())
    return items


class _SQLiteChannelStore:
    """Backend SQLite réel minimal pour tables user, chat, chat_message et access_grant."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._tx_lock = asyncio.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                role TEXT NOT NULL,
                gender TEXT,
                profile_image_url TEXT
            );
            CREATE TABLE IF NOT EXISTS chat (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                chat TEXT NOT NULL,
                meta TEXT NOT NULL,
                variables TEXT NOT NULL,
                folder_id TEXT,
                archived INTEGER NOT NULL DEFAULT 0,
                pinned INTEGER NOT NULL DEFAULT 0,
                share_id TEXT,
                current_message_id TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                last_read_at INTEGER,
                timer_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS chat_message (
                id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                role TEXT,
                content TEXT,
                data TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS access_grant (
                id TEXT PRIMARY KEY,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                principal_type TEXT NOT NULL,
                principal_id TEXT NOT NULL,
                permission TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(resource_type, resource_id, principal_type, principal_id, permission)
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def seed_user(
        self,
        uid: str,
        name: str,
        *,
        email: Optional[str] = None,
        role: str = "user",
        gender: str = "X",
        profile_image_url: str = "",
    ) -> types.SimpleNamespace:
        em = email or f"{uid}@echo.local"
        self.conn.execute(
            """
            INSERT OR REPLACE INTO user (id, name, email, role, gender, profile_image_url)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uid, name, em, role, gender, profile_image_url),
        )
        self.conn.commit()
        return types.SimpleNamespace(
            id=uid,
            name=name,
            email=em,
            role=role,
            gender=gender,
            profile_image_url=profile_image_url,
        )

    def get_user(self, uid: str) -> Optional[types.SimpleNamespace]:
        row = self.conn.execute("SELECT * FROM user WHERE id = ?", (uid,)).fetchone()
        if not row:
            return None
        return types.SimpleNamespace(**dict(row))

    def list_users_by_ids(self, ids: List[str]) -> List[types.SimpleNamespace]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = self.conn.execute(
            f"SELECT * FROM user WHERE id IN ({placeholders})", tuple(ids)
        ).fetchall()
        return [types.SimpleNamespace(**dict(r)) for r in rows]

    def list_invitable_users(self, roles: List[str]) -> List[types.SimpleNamespace]:
        placeholders = ",".join("?" for _ in roles)
        rows = self.conn.execute(
            f"SELECT * FROM user WHERE role IN ({placeholders}) ORDER BY name ASC",
            tuple(roles),
        ).fetchall()
        return [types.SimpleNamespace(**dict(r)) for r in rows]

    def count_chats(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM chat").fetchone()[0])

    def count_chat_messages(self, chat_id: Optional[str] = None) -> int:
        if chat_id is None:
            return int(self.conn.execute("SELECT COUNT(*) FROM chat_message").fetchone()[0])
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM chat_message WHERE chat_id = ?", (chat_id,)
            ).fetchone()[0]
        )

    def count_grants(self, resource_type: str, resource_id: str) -> int:
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM access_grant WHERE resource_type = ? AND resource_id = ?",
                (resource_type, resource_id),
            ).fetchone()[0]
        )


def _build_sqlalchemy_stub() -> Dict[str, types.ModuleType]:
    class _Expr:
        def __init__(self, desc_str: str, op: str = "", target: Any = None, args: Any = None):
            self.desc_str = desc_str
            self.op = op
            self.target = target
            self.args = args

        def __getitem__(self, key: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}[{key!r}]", op="getitem", target=self, args=key)

        def as_boolean(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.as_boolean()", op="as_boolean", target=self)

        def is_not(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.is_not({val!r})", op="is_not", target=self, args=val)

        def is_(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.is_({val!r})", op="is_", target=self, args=val)

        def in_(self, vals: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.in_({vals!r})", op="in_", target=self, args=list(vals))

        def asc(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.asc()", op="asc", target=self)

        def desc(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.desc()", op="desc", target=self)

        def __eq__(self, other: Any) -> "_Expr":  # type: ignore[override]
            return _Expr(f"({self.desc_str} == {other!r})", op="eq", target=self, args=other)

    class _Column(_Expr):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__("Column")

        def __set_name__(self, owner: Any, name: str) -> None:
            self.desc_str = f"{owner.__name__}.{name}"

    class _SelectStmt:
        def __init__(self, *cols: Any):
            self.cols = cols
            self.where_clauses: List[Any] = []
            self.order_clauses: List[Any] = []

        def where(self, *args: Any) -> "_SelectStmt":
            self.where_clauses.extend(args)
            return self

        def filter(self, *args: Any) -> "_SelectStmt":
            self.where_clauses.extend(args)
            return self

        def filter_by(self, **kwargs: Any) -> "_SelectStmt":
            return self

        def order_by(self, *args: Any) -> "_SelectStmt":
            self.order_clauses.extend(args)
            return self

        def offset(self, *args: Any) -> "_SelectStmt":
            return self

        def limit(self, *args: Any) -> "_SelectStmt":
            return self

    sa_mod = types.ModuleType("sqlalchemy")
    for sym in ("JSON", "BigInteger", "Boolean", "Float", "Integer", "String", "Text"):
        setattr(sa_mod, sym, object)
    sa_mod.Column = _Column
    sa_mod.ForeignKey = lambda *a, **kw: None
    sa_mod.Index = lambda *a, **kw: None
    sa_mod.UniqueConstraint = lambda *a, **kw: None
    sa_mod.and_ = lambda *a: _Expr("and_")
    sa_mod.or_ = lambda *a: _Expr("or_")
    sa_mod.case = lambda *a, **kw: _Expr("case")
    sa_mod.cast = lambda *a, **kw: _Expr("cast")
    sa_mod.delete = lambda *a, **kw: _SelectStmt(*a)
    sa_mod.distinct = lambda *a, **kw: _Expr("distinct")
    sa_mod.exists = lambda *a, **kw: _Expr("exists")
    sa_mod.func = types.SimpleNamespace(coalesce=lambda *a: _Expr("coalesce"))
    sa_mod.literal = lambda v: v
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


def _load_lot3_modules(
    store: _SQLiteChannelStore,
    *,
    sio_mock: Any,
    stop_tasks_mock: Any,
    auth_user_getter: Any,
):
    """Charge channels_service, channels_echo, chat_actions et routers/chats sur backend SQLite réel."""
    stubs = _build_sqlalchemy_stub()

    class ChatModel(BaseModel):
        model_config = ConfigDict(from_attributes=True)
        id: str
        user_id: str
        title: str
        chat: dict
        created_at: int
        updated_at: int
        share_id: str | None = None
        archived: bool = False
        pinned: bool | None = False
        meta: dict = {}
        variables: dict = {}
        folder_id: str | None = None
        current_message_id: str | None = None

    class ChatForm(BaseModel):
        chat: dict
        meta: dict | None = None
        folder_id: str | None = None
        variables: dict | None = None

    class ChatImportForm(ChatForm):
        pinned: bool | None = False
        created_at: int | None = None
        updated_at: int | None = None

    class ChatResponse(ChatModel):
        pass

    class _OrmChatRow:
        def __init__(self, row_dict: Dict[str, Any]):
            self.id = row_dict["id"]
            self.user_id = row_dict["user_id"]
            self.title = row_dict["title"]
            self.chat = json.loads(row_dict["chat"]) if isinstance(row_dict["chat"], str) else dict(row_dict["chat"])
            self.meta = json.loads(row_dict["meta"]) if isinstance(row_dict["meta"], str) else dict(row_dict["meta"])
            self.variables = (
                json.loads(row_dict["variables"])
                if isinstance(row_dict["variables"], str)
                else dict(row_dict["variables"])
            )
            self.folder_id = row_dict.get("folder_id")
            self.archived = bool(row_dict.get("archived", 0))
            self.pinned = bool(row_dict.get("pinned", 0))
            self.share_id = row_dict.get("share_id")
            self.current_message_id = row_dict.get("current_message_id")
            self.created_at = int(row_dict["created_at"])
            self.updated_at = int(row_dict["updated_at"])

    def _row_to_chat_model(row: sqlite3.Row, include_messages: bool = True) -> ChatModel:
        d = dict(row)
        chat_dict = json.loads(d["chat"])
        if include_messages and isinstance(chat_dict, dict):
            msg_rows = store.conn.execute(
                "SELECT data FROM chat_message WHERE chat_id = ?", (d["id"],)
            ).fetchall()
            if msg_rows:
                msgs: Dict[str, dict] = {}
                for mr in msg_rows:
                    msg = json.loads(mr["data"])
                    if isinstance(msg, dict) and msg.get("id"):
                        msgs[str(msg["id"])] = msg
                hist = dict(chat_dict.get("history") or {})
                hist["messages"] = msgs
                if d.get("current_message_id") is not None:
                    hist["currentId"] = d.get("current_message_id")
                chat_dict["history"] = hist
        return ChatModel(
            id=d["id"],
            user_id=d["user_id"],
            title=d["title"],
            chat=chat_dict,
            meta=json.loads(d["meta"]),
            variables=json.loads(d["variables"]),
            folder_id=d.get("folder_id"),
            archived=bool(d.get("archived", 0)),
            pinned=bool(d.get("pinned", 0)),
            share_id=d.get("share_id"),
            current_message_id=d.get("current_message_id"),
            created_at=int(d["created_at"]),
            updated_at=int(d["updated_at"]),
        )

    class _ORMUser:
        id = _build_sqlalchemy_stub()["sqlalchemy"].Column()
        role = _build_sqlalchemy_stub()["sqlalchemy"].Column()
        name = _build_sqlalchemy_stub()["sqlalchemy"].Column()

    _ORMUser.id.desc_str = "User.id"
    _ORMUser.role.desc_str = "User.role"
    _ORMUser.name.desc_str = "User.name"

    class _ORMChat:
        id = _build_sqlalchemy_stub()["sqlalchemy"].Column()
        user_id = _build_sqlalchemy_stub()["sqlalchemy"].Column()
        meta = _build_sqlalchemy_stub()["sqlalchemy"].Column()
        archived = _build_sqlalchemy_stub()["sqlalchemy"].Column()

    _ORMChat.id.desc_str = "Chat.id"
    _ORMChat.user_id.desc_str = "Chat.user_id"
    _ORMChat.meta.desc_str = "Chat.meta"
    _ORMChat.archived.desc_str = "Chat.archived"

    class _ScalarList:
        def __init__(self, items: List[Any]):
            self._items = items

        def all(self) -> List[Any]:
            return list(self._items)

    class _ExecResult:
        def __init__(self, items: List[Any]):
            self._items = items

        def scalars(self) -> _ScalarList:
            return _ScalarList(self._items)

    class _AsyncSessionStub:
        def __init__(self, pending_flush_cb=None):
            self._pending_flush_cb = pending_flush_cb

        async def flush(self) -> None:
            if self._pending_flush_cb:
                self._pending_flush_cb()

        async def execute(self, stmt: Any) -> _ExecResult:
            cols = getattr(stmt, "cols", ())
            clauses = getattr(stmt, "where_clauses", [])
            if cols and cols[0] is _ORMUser:
                for cl in clauses:
                    if getattr(cl, "op", "") == "in_" and getattr(cl.target, "desc_str", "") == "User.id":
                        return _ExecResult(store.list_users_by_ids(list(cl.args)))
                    if getattr(cl, "op", "") == "in_" and getattr(cl.target, "desc_str", "") == "User.role":
                        return _ExecResult(store.list_invitable_users(list(cl.args)))
                return _ExecResult([])
            if cols and getattr(cols[0], "desc_str", "") == "Chat.id":
                owner_filter: Optional[str] = None
                for cl in clauses:
                    if getattr(cl, "op", "") == "eq" and getattr(cl.target, "desc_str", "") == "Chat.user_id":
                        owner_filter = str(cl.args)
                if owner_filter is not None:
                    rows = store.conn.execute(
                        "SELECT id, meta FROM chat WHERE user_id = ? AND archived = 0",
                        (owner_filter,),
                    ).fetchall()
                else:
                    rows = store.conn.execute(
                        "SELECT id, meta FROM chat WHERE archived = 0"
                    ).fetchall()
                matched = []
                for r in rows:
                    meta = json.loads(r["meta"])
                    if isinstance(meta, dict) and meta.get("is_channel") is True:
                        matched.append(r["id"])
                return _ExecResult(matched)
            return _ExecResult([])

    class _AccessGrants:
        @staticmethod
        async def grant_access(
            resource_type: str,
            resource_id: str,
            principal_type: str,
            principal_id: str,
            permission: str,
            db: Any = None,
        ) -> None:
            store.conn.execute(
                """
                INSERT OR IGNORE INTO access_grant
                (id, resource_type, resource_id, principal_type, principal_id, permission, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    resource_type,
                    resource_id,
                    principal_type,
                    principal_id,
                    permission,
                    int(time.time()),
                ),
            )
            store.conn.commit()

        @staticmethod
        async def revoke_access(
            resource_type: str,
            resource_id: str,
            principal_type: str,
            principal_id: str,
            permission: str,
            db: Any = None,
        ) -> None:
            store.conn.execute(
                """
                DELETE FROM access_grant
                WHERE resource_type = ? AND resource_id = ?
                  AND principal_type = ? AND principal_id = ? AND permission = ?
                """,
                (resource_type, resource_id, principal_type, principal_id, permission),
            )
            store.conn.commit()

        @staticmethod
        async def revoke_all_access(resource_type: str, resource_id: str, db: Any = None) -> None:
            store.conn.execute(
                "DELETE FROM access_grant WHERE resource_type = ? AND resource_id = ?",
                (resource_type, resource_id),
            )
            store.conn.commit()

        @staticmethod
        async def has_access(
            user_id: str,
            resource_type: str,
            resource_id: str,
            permission: str = "read",
            db: Any = None,
        ) -> bool:
            row = store.conn.execute(
                """
                SELECT 1 FROM access_grant
                WHERE resource_type = ? AND resource_id = ?
                  AND principal_type = 'user' AND principal_id = ? AND permission = ?
                LIMIT 1
                """,
                (resource_type, resource_id, user_id, permission),
            ).fetchone()
            return row is not None

        @staticmethod
        async def get_accessible_resource_ids(
            user_id: str,
            resource_type: str,
            resource_ids: List[str],
            permission: str = "read",
            db: Any = None,
        ) -> Set[str]:
            if not resource_ids:
                return set()
            placeholders = ",".join("?" for _ in resource_ids)
            rows = store.conn.execute(
                f"""
                SELECT resource_id FROM access_grant
                WHERE resource_type = ? AND principal_type = 'user'
                  AND principal_id = ? AND permission = ?
                  AND resource_id IN ({placeholders})
                """,
                (resource_type, user_id, permission, *resource_ids),
            ).fetchall()
            return {str(r["resource_id"]) for r in rows}

    class _ChatMessages:
        @staticmethod
        async def upsert_message(
            message_id: str,
            chat_id: str,
            user_id: str,
            message: dict,
            db: Any = None,
        ) -> None:
            now = int(message.get("timestamp") or time.time())
            store.conn.execute(
                """
                INSERT OR REPLACE INTO chat_message
                (id, chat_id, user_id, role, content, data, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{chat_id}-{message_id}",
                    chat_id,
                    user_id,
                    message.get("role"),
                    json.dumps(message.get("content", ""), ensure_ascii=False),
                    json.dumps(message, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            store.conn.commit()

        @staticmethod
        async def get_messages_map_by_chat_id(chat_id: str, db: Any = None) -> Optional[Dict[str, dict]]:
            rows = store.conn.execute(
                "SELECT data FROM chat_message WHERE chat_id = ?", (chat_id,)
            ).fetchall()
            if not rows:
                return None
            out: Dict[str, dict] = {}
            for r in rows:
                msg = json.loads(r["data"])
                if isinstance(msg, dict) and msg.get("id"):
                    out[str(msg["id"])] = msg
            return out

        @staticmethod
        async def get_messages_map_by_message_ids(
            chat_id: str, message_ids: List[str], db: Any = None
        ) -> Dict[str, dict]:
            if not message_ids:
                return {}
            placeholders = ",".join("?" for _ in message_ids)
            composite_ids = [f"{chat_id}-{mid}" for mid in message_ids]
            rows = store.conn.execute(
                f"SELECT data FROM chat_message WHERE chat_id = ? AND id IN ({placeholders})",
                (chat_id, *composite_ids),
            ).fetchall()
            out: Dict[str, dict] = {}
            for r in rows:
                msg = json.loads(r["data"])
                if isinstance(msg, dict) and msg.get("id"):
                    out[str(msg["id"])] = msg
            return out

        @staticmethod
        def row_to_message_dict(chat_id: str, row: Any) -> dict:
            return {}

    def _is_channel_chat(meta: dict | None) -> bool:
        return bool(meta and meta.get("is_channel") is True)

    class _Chats:
        @staticmethod
        @asynccontextmanager
        async def _chat_transaction(chat_id: str):
            async with store._tx_lock:
                row = store.conn.execute("SELECT * FROM chat WHERE id = ?", (chat_id,)).fetchone()
                if row is None:
                    yield _AsyncSessionStub(), None
                    return
                orm_obj = _OrmChatRow(dict(row))

                def _persist() -> None:
                    store.conn.execute(
                        """
                        UPDATE chat
                        SET title = ?, chat = ?, meta = ?, variables = ?,
                            current_message_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            orm_obj.title,
                            json.dumps(orm_obj.chat, ensure_ascii=False),
                            json.dumps(orm_obj.meta, ensure_ascii=False),
                            json.dumps(orm_obj.variables, ensure_ascii=False),
                            orm_obj.current_message_id,
                            int(orm_obj.updated_at),
                            orm_obj.id,
                        ),
                    )
                    store.conn.commit()

                sess = _AsyncSessionStub(pending_flush_cb=_persist)
                yield sess, orm_obj
                _persist()

        @staticmethod
        async def insert_new_chat(
            chat_id: str,
            user_id: str,
            form_data: ChatForm,
            db: Any = None,
            *,
            internal_meta: dict | None = None,
            timer_at: int | None = None,
        ) -> ChatModel:
            now = int(time.time())
            title = str(form_data.chat.get("title") or "New Chat")
            cur_id = (form_data.chat.get("history") or {}).get("currentId")
            store.conn.execute(
                """
                INSERT INTO chat
                (id, user_id, title, chat, meta, variables, folder_id, archived, pinned, current_message_id, created_at, updated_at, last_read_at, timer_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    user_id,
                    title,
                    json.dumps(form_data.chat, ensure_ascii=False),
                    json.dumps(internal_meta or {}, ensure_ascii=False),
                    json.dumps(form_data.variables or {}, ensure_ascii=False),
                    form_data.folder_id,
                    cur_id,
                    now,
                    now,
                    now,
                    timer_at,
                ),
            )
            store.conn.commit()
            return await _Chats.get_chat_by_id(chat_id)  # type: ignore[return-value]

        @staticmethod
        def _without_history(chat: Optional[dict]) -> dict:
            if not isinstance(chat, dict):
                return {}
            return {k: v for k, v in chat.items() if k not in ("history", "messages")}

        @staticmethod
        async def get_chat_metadata_by_id(chat_id: str) -> Optional[ChatModel]:
            row = store.conn.execute("SELECT * FROM chat WHERE id = ?", (chat_id,)).fetchone()
            return _row_to_chat_model(row, include_messages=False) if row else None

        @staticmethod
        async def get_chat_by_id(chat_id: str, db: Any = None) -> Optional[ChatModel]:
            row = store.conn.execute("SELECT * FROM chat WHERE id = ?", (chat_id,)).fetchone()
            return _row_to_chat_model(row) if row else None

        @staticmethod
        async def get_chat_by_id_and_user_id(
            chat_id: str, user_id: str, db: Any = None
        ) -> Optional[ChatModel]:
            row = store.conn.execute(
                "SELECT * FROM chat WHERE id = ? AND user_id = ?", (chat_id, user_id)
            ).fetchone()
            return _row_to_chat_model(row) if row else None

        @staticmethod
        async def get_chat_list_by_chat_ids(
            chat_ids: List[str], limit: int = 200
        ) -> List[ChatModel]:
            if not chat_ids:
                return []
            placeholders = ",".join("?" for _ in chat_ids)
            rows = store.conn.execute(
                f"SELECT * FROM chat WHERE id IN ({placeholders}) ORDER BY updated_at DESC LIMIT ?",
                (*chat_ids, limit),
            ).fetchall()
            return [_row_to_chat_model(r) for r in rows]

        @staticmethod
        async def delete_chat_by_id(chat_id: str, db: Any = None) -> bool:
            store.conn.execute("DELETE FROM chat_message WHERE chat_id = ?", (chat_id,))
            cur = store.conn.execute("DELETE FROM chat WHERE id = ?", (chat_id,))
            store.conn.commit()
            return cur.rowcount > 0

        @staticmethod
        def upsert_message_to_history(history: dict, message_id: str, message: dict) -> dict:
            messages = history.setdefault("messages", {})
            parent_id = message.get("parentId")
            saved = {
                **message,
                "id": message.get("id") or message_id,
                "parentId": parent_id,
                "childrenIds": list(message.get("childrenIds") or []),
                "timestamp": message.get("timestamp") or int(time.time()),
            }
            messages[message_id] = saved
            history["currentId"] = message_id
            if parent_id and parent_id in messages:
                children = messages[parent_id].setdefault("childrenIds", [])
                if message_id not in children:
                    children.append(message_id)
            return saved

        @staticmethod
        async def get_message_by_id_and_message_id(
            chat_id: str, message_id: str
        ) -> Optional[dict]:
            msgs = await _ChatMessages.get_messages_map_by_chat_id(chat_id)
            if msgs and message_id in msgs:
                return msgs[message_id]
            chat = await _Chats.get_chat_by_id(chat_id)
            if not chat:
                return None
            return (((chat.chat or {}).get("history") or {}).get("messages") or {}).get(message_id)

        @staticmethod
        async def has_chat_access(
            chat_id: str,
            user: Any,
            permission: str = "read",
            chat: Any = None,
            db: Any = None,
        ) -> bool:
            if chat is None:
                chat = await _Chats.get_chat_by_id(chat_id)
            if not chat:
                return False
            if chat.user_id == user.id:
                return True
            if _is_channel_chat(chat.meta):
                return await _AccessGrants.has_access(
                    user.id, "echo_channel", chat_id, permission
                )
            return False

        @staticmethod
        async def get_accessible_chat_by_id(chat_id: str, user: Any, permission: str = "read", db: Any = None):
            chat = await _Chats.get_chat_by_id(chat_id)
            if chat and await _Chats.has_chat_access(chat_id, user, permission, chat=chat):
                return chat
            return None

    class _Users:
        @staticmethod
        async def get_user_by_id(uid: str) -> Optional[types.SimpleNamespace]:
            return store.get_user(uid)

    owui_pkg = types.ModuleType("open_webui")
    owui_pkg.__path__ = []
    env_stub = types.ModuleType("echo_server.env")
    env_stub.ENABLE_ADMIN_CHAT_ACCESS = False
    env_stub.ENABLE_ADMIN_EXPORT = False
    env_stub.WEBUI_AUTH_TRUSTED_EMAIL_HEADER = ""

    config_stub = types.ModuleType("echo_server.config")
    config_stub.CONTEXT_COMPACTION_RETENTION_PERCENTAGE = 20
    config_stub.CONTEXT_COMPACTION_TOKEN_THRESHOLD = 0
    config_stub.ENABLE_ADMIN_CHAT_ACCESS = False
    config_stub.ENABLE_ADMIN_EXPORT = False

    constants_stub = types.ModuleType("echo_server.constants")
    constants_stub.ERROR_MESSAGES = types.SimpleNamespace(
        ACCESS_PROHIBITED="Access prohibited",
        NOT_FOUND="Session introuvable.",
        DEFAULT=lambda e="": str(e),
    )

    internal_pkg = types.ModuleType("open_webui.internal")
    db_stub = types.ModuleType("open_webui.internal.db")

    @asynccontextmanager
    async def _get_async_db_context(db=None):
        yield _AsyncSessionStub()

    async def _get_async_session():
        yield _AsyncSessionStub()

    db_stub.Base = object
    db_stub.JSONField = object
    db_stub.async_engine = None
    db_stub.get_async_db = _get_async_db_context
    db_stub.get_async_db_context = _get_async_db_context
    db_stub.get_async_session = _get_async_session

    models_pkg = types.ModuleType("open_webui.models")
    models_pkg.__path__ = []

    access_grants_stub = types.ModuleType("open_webui.models.access_grants")
    access_grants_stub.AccessGrants = _AccessGrants

    chat_messages_stub = types.ModuleType("open_webui.models.chat_messages")
    chat_messages_stub.ChatMessage = types.SimpleNamespace(id="ChatMessage.id", chat_id="ChatMessage.chat_id")
    chat_messages_stub.ChatMessages = _ChatMessages

    chats_stub = types.ModuleType("open_webui.models.chats")
    chats_stub.Chat = _ORMChat
    chats_stub.ChatForm = ChatForm
    chats_stub.ChatImportForm = ChatImportForm
    chats_stub.ChatModel = ChatModel
    chats_stub.ChatResponse = ChatResponse
    chats_stub.Chats = _Chats
    chats_stub.is_channel_chat = _is_channel_chat
    for dummy_name in (
        "AggregateChatStats",
        "ChatBody",
        "ChatHistoryStats",
        "ChatStatsExport",
        "ChatsImportForm",
        "ChatTitleIdResponse",
        "ChatUsageStatsListResponse",
        "MessageStats",
    ):
        setattr(chats_stub, dummy_name, BaseModel)

    users_stub = types.ModuleType("open_webui.models.users")
    users_stub.User = _ORMUser
    users_stub.Users = _Users
    users_stub.UserModel = BaseModel

    chat_views_stub = types.ModuleType("open_webui.models.chat_views")
    chat_views_stub.ChatViewStateForm = BaseModel
    chat_views_stub.ChatViewStates = object

    config_model_stub = types.ModuleType("open_webui.models.config")
    config_model_stub.Config = types.SimpleNamespace(get=mock.AsyncMock(return_value={}))

    folders_stub = types.ModuleType("open_webui.models.folders")
    folders_stub.Folders = object

    shared_chats_stub = types.ModuleType("open_webui.models.shared_chats")
    shared_chats_stub.ChatShareMode = object
    shared_chats_stub.ShareChatForm = BaseModel
    shared_chats_stub.SharedChatResponse = BaseModel
    shared_chats_stub.SharedChats = object

    tags_stub = types.ModuleType("open_webui.models.tags")
    tags_stub.TagModel = BaseModel
    tags_stub.Tags = object

    events_stub = types.ModuleType("open_webui.events")
    events_stub.EVENTS = types.SimpleNamespace(CHAT_CLONED="chat_cloned")
    events_stub.publish_event = mock.AsyncMock(return_value=None)

    tasks_stub = types.ModuleType("open_webui.tasks")
    tasks_stub.stop_item_tasks = stop_tasks_mock
    tasks_stub.get_response_streams_by_chat_id = mock.AsyncMock(return_value=[])
    tasks_stub.has_active_tasks = mock.AsyncMock(return_value=False)

    socket_pkg = types.ModuleType("open_webui.socket")
    socket_pkg.__path__ = []
    socket_main_stub = types.ModuleType("open_webui.socket.main")
    socket_main_stub.sio = sio_mock
    socket_main_stub.get_event_emitter = lambda *a, **kw: None

    utils_pkg = types.ModuleType("open_webui.utils")
    utils_pkg.__path__ = []
    auth_stub = types.ModuleType("echo_server.auth")
    auth_stub.VERIFIED_USER_ROLES = {"user", "admin"}
    auth_stub.bearer_security = lambda *a, **kw: None
    auth_stub.get_current_user = auth_user_getter
    auth_stub.get_verified_user = auth_user_getter
    auth_stub.get_admin_user = auth_user_getter
    auth_stub.get_verified_user_by_token = mock.AsyncMock(return_value=None)

    ac_pkg = types.ModuleType("open_webui.utils.access_control")
    ac_pkg.__path__ = []
    ac_pkg.has_permission = mock.AsyncMock(return_value=True)
    ac_pkg.validate_access_grants = lambda *a, **kw: None
    ac_folders = types.ModuleType("open_webui.utils.access_control.folders")
    ac_folders.has_chat_move_access = mock.AsyncMock(return_value=True)
    ac_folders.has_folder_write_access = mock.AsyncMock(return_value=True)

    chat_fork_stub = types.ModuleType("open_webui.utils.chat_fork")
    chat_fork_stub.build_fork_history = lambda *a, **kw: {}
    json_codec_stub = types.ModuleType("open_webui.utils.json_codec")
    json_codec_stub.JSONCodec = object
    misc_stub = types.ModuleType("open_webui.utils.misc")
    misc_stub.get_message_list = lambda *a, **kw: []
    models_util_stub = types.ModuleType("open_webui.utils.models")
    models_util_stub.get_all_models = mock.AsyncMock(return_value=[])
    tool_perm_stub = types.ModuleType("open_webui.utils.tool_permissions")
    tool_perm_stub.DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT = ""
    tool_perm_stub.get_tool_permissions_auto_config = lambda *a, **kw: {}
    tool_perm_stub.validate_decisions_config = lambda *a, **kw: None

    echo_pkg = types.ModuleType("echo_server.echo")
    echo_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo")]
    echo_routers_pkg = types.ModuleType("echo_server.echo.routers")
    echo_routers_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo" / "routers")]
    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None
    chat_windowing_stub = types.ModuleType("echo_server.echo.chat_windowing")
    chat_windowing_stub.extract_full_message_details = lambda *a, **kw: {}
    chat_windowing_stub.extract_older_window_slice = lambda *a, **kw: {}

    stubs.update(
        {
            "open_webui": owui_pkg,
            "echo_server.env": env_stub,
            "echo_server.config": config_stub,
            "echo_server.constants": constants_stub,
            "open_webui.internal": internal_pkg,
            "open_webui.internal.db": db_stub,
            "open_webui.models": models_pkg,
            "open_webui.models.access_grants": access_grants_stub,
            "open_webui.models.chat_messages": chat_messages_stub,
            "open_webui.models.chats": chats_stub,
            "open_webui.models.users": users_stub,
            "open_webui.models.chat_views": chat_views_stub,
            "open_webui.models.config": config_model_stub,
            "open_webui.models.folders": folders_stub,
            "open_webui.models.shared_chats": shared_chats_stub,
            "open_webui.models.tags": tags_stub,
            "open_webui.events": events_stub,
            "open_webui.tasks": tasks_stub,
            "open_webui.socket": socket_pkg,
            "open_webui.socket.main": socket_main_stub,
            "open_webui.utils": utils_pkg,
            "echo_server.auth": auth_stub,
            "open_webui.utils.access_control": ac_pkg,
            "open_webui.utils.access_control.folders": ac_folders,
            "open_webui.utils.chat_fork": chat_fork_stub,
            "open_webui.utils.json_codec": json_codec_stub,
            "open_webui.utils.misc": misc_stub,
            "open_webui.utils.models": models_util_stub,
            "open_webui.utils.tool_permissions": tool_perm_stub,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.routers": echo_routers_pkg,
            "echo_server.echo.runtime": runtime_stub,
            "echo_server.echo.chat_windowing": chat_windowing_stub,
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

    loaded_names = [
        "echo_server.echo.http_utils",
        "echo_server.echo.channels_service",
        "echo_server.echo.routers.channels_echo",
        "echo_server.echo.routers.chat_actions",
        "echo_server.chats_service",
    ]

    def _exec(mod_name: str, file_path: Path):
        spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    try:
        http_utils_mod = _exec(
            "echo_server.echo.http_utils",
            BACKEND_DIR / "echo_server" / "echo" / "http_utils.py",
        )
        svc_mod = _exec(
            "echo_server.echo.channels_service",
            BACKEND_DIR / "echo_server" / "echo" / "channels_service.py",
        )
        ch_router_mod = _exec(
            "echo_server.echo.routers.channels_echo",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "channels_echo.py",
        )
        actions_mod = _exec(
            "echo_server.echo.routers.chat_actions",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "chat_actions.py",
        )
        import echo_host_store as _hs

        _orig_hc = _hs.HostChats
        _orig_hsc = _hs.HostSharedChats
        _hs_saved = (_orig_hc, _orig_hsc)
        _chats_svc_stub_env = {
            "echo_server.auth": types.SimpleNamespace(resolve_request_lang=lambda req=None: "fr"),
            "echo_server.constants": types.SimpleNamespace(
                ERROR_MESSAGES=types.SimpleNamespace(
                    USER_NOT_FOUND="Not found",
                    ACCESS_PROHIBITED="Forbidden",
                    DEFAULT=lambda e="": e,
                ),
                LOCKED_403_ROUTES=types.SimpleNamespace(
                    channel_clone_disabled_i18n_key="echo.be.owui.channel_clone_disabled"
                ),
            ),
        }
        for _k, _v in _chats_svc_stub_env.items():
            if _k in sys.modules:
                saved.setdefault(_k, sys.modules[_k])
            sys.modules[_k] = _v
        chats_svc_mod = _exec(
            "echo_server.chats_service",
            BACKEND_DIR / "echo_server" / "chats_service.py",
        )
        chats_svc_mod.HostChats = _Chats
        chats_svc_mod.HostSharedChats = _hs_saved[1]

        class _CloneForm(BaseModel):
            title: Optional[str] = None

        async def _clone_chat_by_id(request=None, form_data=None, id="", user=None, db=None):
            _ = db
            return await chats_svc_mod.clone_or_fork_chat(
                id, user, title=getattr(form_data, "title", None), request=request
            )

        chats_router_mod = types.SimpleNamespace(
            CloneForm=_CloneForm,
            clone_chat_by_id=_clone_chat_by_id,
        )
    except Exception:
        for k in loaded_names:
            sys.modules.pop(k, None)
        for k in missing:
            sys.modules.pop(k, None)
        for k, orig in saved.items():
            sys.modules[k] = orig
        raise

    def _cleanup() -> None:
        for k in loaded_names:
            sys.modules.pop(k, None)
        for k in missing:
            sys.modules.pop(k, None)
        for k, orig in saved.items():
            sys.modules[k] = orig

    return (
        types.SimpleNamespace(
            http_utils=http_utils_mod,
            service=svc_mod,
            channels_router=ch_router_mod,
            chat_actions=actions_mod,
            chats_router=chats_router_mod,
            Chats=_Chats,
            AccessGrants=_AccessGrants,
            ChatMessages=_ChatMessages,
            CloneForm=chats_router_mod.CloneForm,
        ),
        _cleanup,
    )


class TestEchoChannelsLot3EndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)

        self.users_root = os.path.join(self._tmp_dir.name, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self.db_path = os.path.join(self._tmp_dir.name, "webui_test.db")
        self.store = _SQLiteChannelStore(self.db_path)
        self.addCleanup(self.store.close)

        self.wil = self.store.seed_user("uid_wil", "Wil", role="admin", gender="M")
        self.marie = self.store.seed_user("uid_marie", "Marie", role="user", gender="F")
        self.alice = self.store.seed_user("uid_alice", "Alice", role="user", gender="F")
        self.bob = self.store.seed_user("uid_bob", "Bob", role="user", gender="M")
        self.current_user = self.wil

        self.sio_mock = types.SimpleNamespace(emit=mock.AsyncMock(return_value=None))
        self.stop_tasks_mock = mock.AsyncMock(return_value=None)
        self.wm = echo_window_manager.EchoWindowManager()

        async def _auth_user():
            return self.current_user

        for p in (
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_window_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_window_manager, "_OWUI_DB_PATH", self.db_path),
            mock.patch.object(echo_window_manager, "get_window_manager", return_value=self.wm),
        ):
            p.start()
            self.addCleanup(p.stop)

        with echo_channels._CHANNEL_CTX_CACHE_LOCK:
            echo_channels._CHANNEL_SESSION_CTX_CACHE.clear()

        self.mods, cleanup = _load_lot3_modules(
            self.store,
            sio_mock=self.sio_mock,
            stop_tasks_mock=self.stop_tasks_mock,
            auth_user_getter=_auth_user,
        )
        self.addCleanup(cleanup)

        p_wm_svc = mock.patch.object(self.mods.service, "get_window_manager", return_value=self.wm)
        p_wm_svc.start()
        self.addCleanup(p_wm_svc.stop)

        # Garantir qu'aucun timer debounce ne survit entre deux tests
        def _cleanup_debounce() -> None:
            for cid in list(self.mods.service._CHANNEL_DEBOUNCE_STATES.keys()):
                self.mods.service._cancel_channel_debounce(cid)

        self.addCleanup(_cleanup_debounce)

        # Mock httpx.AsyncClient pour capturer les purges Qdrant sans latence réseau
        self.qdrant_deletes: List[Dict[str, Any]] = []
        parent = self

        class _FakeAsyncClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, url: str, json: Any = None, **kwargs: Any):
                parent.qdrant_deletes.append({"url": url, "json": json, "timeout": kwargs.get("timeout")})
                return types.SimpleNamespace(status_code=200)

        p_httpx = mock.patch.object(self.mods.service, "get_internal_http_client", return_value=_FakeAsyncClient())
        p_httpx.start()
        self.addCleanup(p_httpx.stop)

    def _make_request(self, handler: Any = None) -> Any:
        app = FastAPI()
        app.state.MODELS = {"echo_orchestrator": {"id": "echo_orchestrator"}}
        app.state.CHAT_COMPLETION_HANDLER = handler
        app.state.redis = object()
        return self.mods.service._build_internal_request(app)

    # --------------------------------------------------------------------------
    # (a) Création du canal par Wil
    # --------------------------------------------------------------------------
    def test_a_create_channel_by_wil_initializes_meta_grants_wm_and_session_db(self) -> None:
        async def _run() -> None:
            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Architecture ECHO",
                invite_user_ids=None,
                echo0_mode="mention",
            )
            channel_cid = state["channel_id"]
            self.assertEqual(state["title"], "Architecture ECHO")
            self.assertEqual(state["master_uid"], self.wil.id)
            self.assertEqual(state["echo0_config"]["echo0_mode"], "mention")
            self.assertEqual(state["my_member"]["echo_number"], 1)

            # 1. Chat.meta['channel'] + partner_cid en SQLite
            chan_chat = await self.mods.Chats.get_chat_by_id(channel_cid)
            self.assertIsNotNone(chan_chat)
            self.assertTrue(self.mods.service.is_channel_chat(chan_chat.meta))
            ch_meta = chan_chat.meta["channel"]
            self.assertEqual(ch_meta["next_echo_number"], 2)
            wil_entry = ch_meta["members"][self.wil.id]
            self.assertEqual(wil_entry["role"], "master")
            self.assertEqual(wil_entry["status"], "joined")
            self.assertEqual(wil_entry["echo_number"], 1)
            partner_cid = wil_entry["partner_chat_id"]
            self.assertTrue(partner_cid)

            partner_chat = await self.mods.Chats.get_chat_by_id(partner_cid)
            self.assertIsNotNone(partner_chat)
            self.assertEqual(partner_chat.user_id, self.wil.id)
            self.assertTrue(partner_chat.meta.get("internal"))
            self.assertTrue(partner_chat.meta.get("is_channel_partner"))
            self.assertEqual(partner_chat.meta.get("channel_id"), channel_cid)
            self.assertEqual(partner_chat.meta.get("echo_number"), 1)

            # 2. AccessGrant('read') + AccessGrant('write') pour Wil
            self.assertTrue(
                await self.mods.AccessGrants.has_access(
                    self.wil.id, "echo_channel", channel_cid, "read"
                )
            )
            self.assertTrue(
                await self.mods.AccessGrants.has_access(
                    self.wil.id, "echo_channel", channel_cid, "write"
                )
            )

            # 3. Synchro EchoWindowManager
            self.assertEqual(self.wm.get_channel_members(channel_cid), {self.wil.id})

            # 4. session.db initialisé pour Écho #0 et Partenaire Écho #1
            echo0_sm = echo_state_manager.EchoStateManager(user_id=self.wil.id, chat_id=channel_cid)
            echo0_ctx = json.loads(echo0_sm.get_session_setting("channel_ctx_json") or "{}")
            self.assertEqual(echo0_ctx.get("role"), "echo_0")
            self.assertEqual(echo0_ctx.get("echo_number"), 0)
            self.assertEqual(echo0_ctx.get("channel_id"), channel_cid)

            p_sm = echo_state_manager.EchoStateManager(user_id=self.wil.id, chat_id=partner_cid)
            p_ctx = json.loads(p_sm.get_session_setting("channel_ctx_json") or "{}")
            self.assertEqual(p_ctx.get("role"), "echo_partner")
            self.assertEqual(p_ctx.get("echo_number"), 1)
            self.assertEqual(p_ctx.get("partner_chat_id"), partner_cid)

        asyncio.run(_run())

    # --------------------------------------------------------------------------
    # (b) Invitations, refus, acceptations monotones & plafond CHANNEL_MAX_MEMBERS=8
    # --------------------------------------------------------------------------
    def test_b_invites_decline_monotonic_echo_numbers_and_max_members_limit(self) -> None:
        from fastapi import HTTPException

        async def _run() -> None:
            q_wil = self.wm.subscribe(self.wil.id, "tab_wil")
            q_marie = self.wm.subscribe(self.marie.id, "tab_marie")
            q_alice = self.wm.subscribe(self.alice.id, "tab_alice")

            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Salon Multi",
                invite_user_ids=None,
            )
            channel_cid = state["channel_id"]

            # Invitation Marie + Alice
            await self.mods.service.invite_members(
                self.wil, channel_cid, [self.marie.id, self.alice.id]
            )
            self.assertTrue(
                await self.mods.AccessGrants.has_access(self.marie.id, "echo_channel", channel_cid, "read")
            )
            self.assertFalse(
                await self.mods.AccessGrants.has_access(self.marie.id, "echo_channel", channel_cid, "write")
            )
            self.assertTrue(
                await self.mods.AccessGrants.has_access(self.alice.id, "echo_channel", channel_cid, "read")
            )
            marie_listing = await self.mods.service.list_user_channels_and_invites(self.marie.id)
            self.assertEqual(len(marie_listing["invites"]), 1)
            self.assertEqual(marie_listing["invites"][0]["channel_id"], channel_cid)

            marie_evts = _drain_queue(q_marie)
            alice_evts = _drain_queue(q_alice)
            self.assertTrue(
                any(e.get("type") == "echo_channel_invite" and e.get("action") == "invited" for e in marie_evts)
            )
            self.assertTrue(
                any(e.get("type") == "echo_channel_invite" and e.get("action") == "invited" for e in alice_evts)
            )
            _drain_queue(q_wil)

            # Refus d'Alice -> declined + révocation read
            res_decline = await self.mods.service.respond_to_invite(
                self.alice, channel_cid, accept=False
            )
            self.assertEqual(res_decline["status"], "declined")
            self.assertFalse(
                await self.mods.AccessGrants.has_access(self.alice.id, "echo_channel", channel_cid, "read")
            )
            with self.assertRaises(HTTPException) as ctx_alice:
                await self.mods.service.get_channel_state(self.alice, channel_cid)
            self.assertEqual(ctx_alice.exception.status_code, 403)
            wil_evts = _drain_queue(q_wil)
            self.assertTrue(
                any(e.get("type") == "echo_channel_invite" and e.get("action") == "declined" for e in wil_evts)
            )

            # Acceptation de Marie -> echo_number == 2, AccessGrant('write'), partner_cid
            st_marie = await self.mods.service.respond_to_invite(
                self.marie, channel_cid, accept=True
            )
            self.assertEqual(st_marie["my_member"]["status"], "joined")
            self.assertEqual(st_marie["my_member"]["echo_number"], 2)
            marie_partner_cid = st_marie["my_member"]["partner_chat_id"]
            self.assertTrue(marie_partner_cid)
            self.assertTrue(
                await self.mods.AccessGrants.has_access(self.marie.id, "echo_channel", channel_cid, "write")
            )
            self.assertEqual(self.wm.get_channel_members(channel_cid), {self.wil.id, self.marie.id})

            # Invitation et acceptation de Bob -> echo_number == 3 (monotone même après refus d'Alice)
            await self.mods.service.invite_members(self.wil, channel_cid, [self.bob.id])
            st_bob = await self.mods.service.respond_to_invite(self.bob, channel_cid, accept=True)
            self.assertEqual(st_bob["my_member"]["echo_number"], 3)
            self.assertEqual(
                self.wm.get_channel_members(channel_cid),
                {self.wil.id, self.marie.id, self.bob.id},
            )

            # Plafond CHANNEL_MAX_MEMBERS = 8 (3 joined actuels + 5 nouveaux pending = 8 ; le 9e échoue en 400)
            self.assertEqual(echo_channels.CHANNEL_MAX_MEMBERS, 8)
            extra_uids = []
            for idx in range(4, 10):
                u = self.store.seed_user(f"uid_u{idx}", f"User {idx}")
                extra_uids.append(u.id)

            # Ajouter 5 membres (u4..u8) -> 3 + 5 = 8 OK (Alice declined ne consomme pas de slot actif)
            await self.mods.service.invite_members(self.wil, channel_cid, extra_uids[:5])

            # 9e membre actif (u9) -> HTTP 400
            with self.assertRaises(HTTPException) as ctx_cap:
                await self.mods.service.invite_members(self.wil, channel_cid, [extra_uids[5]])
            self.assertEqual(ctx_cap.exception.status_code, 400)

            # create_channel avec > CHANNEL_MAX_MEMBERS (1 + 8 = 9) -> HTTP 400
            with self.assertRaises(HTTPException) as ctx_create_cap:
                await self.mods.service.create_channel(
                    master_user=self.wil,
                    title="Trop grand",
                    invite_user_ids=[self.marie.id, self.bob.id, *extra_uids],
                )
            self.assertEqual(ctx_create_cap.exception.status_code, 400)

        asyncio.run(_run())

    # --------------------------------------------------------------------------
    # (c) Blocage /clone et /resume (HTTP 400) sur channel_cid et partner_cid
    # --------------------------------------------------------------------------
    def test_c_clone_and_resume_blocked_with_http_400_on_channel_and_partner(self) -> None:
        from fastapi import HTTPException

        async def _run() -> None:
            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Blocage Clone/Resume",
            )
            channel_cid = state["channel_id"]
            wil_partner_cid = state["my_member"]["partner_chat_id"]

            await self.mods.service.invite_members(self.wil, channel_cid, [self.marie.id])
            marie_state = await self.mods.service.respond_to_invite(
                self.marie, channel_cid, accept=True
            )
            marie_partner_cid = marie_state["my_member"]["partner_chat_id"]

            req = self._make_request()

            # 1. /resume bloqué (HTTP 400) sur channel_cid et partner_cid
            for target_cid, actor in (
                (channel_cid, self.wil),
                (wil_partner_cid, self.wil),
                (marie_partner_cid, self.marie),
            ):
                with self.assertRaises(HTTPException) as exc_res:
                    await self.mods.chat_actions.post_resume_chat(target_cid, user=actor)
                self.assertEqual(exc_res.exception.status_code, 400)

            # 2. /clone (routers/chats.py clone_chat_by_id) bloqué (HTTP 400)
            clone_form = self.mods.CloneForm(title="Copie interdite")
            for target_cid, actor in (
                (channel_cid, self.wil),
                (wil_partner_cid, self.wil),
                (marie_partner_cid, self.marie),
            ):
                with self.assertRaises(HTTPException) as exc_clone:
                    await self.mods.chats_router.clone_chat_by_id(
                        request=req,
                        form_data=clone_form,
                        id=target_cid,
                        user=actor,
                        db=None,
                    )
                self.assertEqual(exc_clone.exception.status_code, 400)

        asyncio.run(_run())

    # --------------------------------------------------------------------------
    # (d) Messages humains, suture silencieuse, @Écho immédiat, debounce + typing sans boucle
    # --------------------------------------------------------------------------
    def test_d_human_messages_silent_seal_direct_mention_debounce_typing_no_loop(self) -> None:
        async def _run() -> None:
            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Salon Flux",
                echo0_mode="mention",
            )
            channel_cid = state["channel_id"]
            await self.mods.service.invite_members(self.wil, channel_cid, [self.marie.id])
            await self.mods.service.respond_to_invite(self.marie, channel_cid, accept=True)

            completion_calls: List[Dict[str, Any]] = []

            async def _fake_completion_handler(request, form_data, user=None):
                completion_calls.append(
                    {
                        "chat_id": form_data.get("chat_id"),
                        "user_id": getattr(user, "id", None),
                        "messages": form_data.get("messages"),
                        "ctx": echo_channels.ECHO_CHANNEL_CONTEXT.get(),
                    }
                )
                return {"ok": True}

            req = self._make_request(handler=_fake_completion_handler)

            # 1. Message humain sans @Écho -> suture silencieuse + debounce armé + sio.emit
            res_human = await self.mods.service.post_human_channel_message(
                req,
                self.marie,
                channel_cid,
                content="Bonjour l'équipe, avez-vous vérifié la latence ?",
            )
            self.assertEqual(res_human["status"], "ok")
            self.assertFalse(res_human["direct_trigger_echo0"])
            msg_id_1 = res_human["message_id"]

            # Suture silencieuse dans session.db du Maître (wil)
            sm_master = echo_state_manager.EchoStateManager(user_id=self.wil.id, chat_id=channel_cid)
            shadow_1 = sm_master.get_shadow(msg_id_1)
            self.assertIsNotNone(shadow_1)
            self.assertIn("[Locuteur : Marie | Genre : Femme | Rôle : Invité (Écho #2)]", shadow_1[0]["text"])
            self.assertIn("avez-vous vérifié la latence ?", shadow_1[0]["text"])

            # Message persisté dans chat & chat_message + broadcast bus WS souverain
            chan_chat = await self.mods.Chats.get_chat_by_id(channel_cid)
            hist_msgs = chan_chat.chat["history"]["messages"]
            self.assertEqual(hist_msgs[msg_id_1]["user_id"], self.marie.id)
            self.assertEqual(hist_msgs[msg_id_1]["meta"]["echo_number"], 2)
            self.assertIn(channel_cid, self.wm._channel_members if hasattr(self.wm, "_channel_members") else {channel_cid})

            # Debounce armé et repoussé par notify_channel_typing
            deb_state = self.mods.service._CHANNEL_DEBOUNCE_STATES.get(channel_cid)
            self.assertIsNotNone(deb_state)
            first_task = deb_state["task"]
            self.assertFalse(first_task.done())

            self.mods.service.notify_channel_typing(channel_cid, self.wil.id, True)
            await asyncio.sleep(0.01)
            self.assertTrue(first_task.cancelled() or first_task.done())
            second_task = self.mods.service._CHANNEL_DEBOUNCE_STATES[channel_cid]["task"]
            self.assertIsNot(second_task, first_task)
            self.assertFalse(second_task.done())
            self.assertIn(self.wil.id, self.mods.service._CHANNEL_DEBOUNCE_STATES[channel_cid]["last_typing_by_uid"])

            # 2. Message humain avec @Écho -> déclenchement immédiat sans attendre le debounce
            res_mention = await self.mods.service.post_human_channel_message(
                req,
                self.wil,
                channel_cid,
                content="@Écho fais la synthèse de ce point.",
            )
            self.assertTrue(res_mention["direct_trigger_echo0"])
            # Aucun partenaire actif -> le debounce précédent doit avoir été annulé
            self.assertNotIn(channel_cid, self.mods.service._CHANNEL_DEBOUNCE_STATES)

            await asyncio.sleep(0.05)
            self.assertEqual(len(completion_calls), 1)
            call_0 = completion_calls[0]
            self.assertEqual(call_0["chat_id"], channel_cid)
            self.assertEqual(call_0["user_id"], self.wil.id)  # exécuté sous quota du Maître
            self.assertEqual(call_0["ctx"]["role"], "echo_0")
            self.assertEqual(call_0["ctx"]["speaker_uid"], self.wil.id)
            # La réponse Écho #0 insérée dans l'historique ne ré-arme aucune boucle debounce
            self.assertNotIn(channel_cid, self.mods.service._CHANNEL_DEBOUNCE_STATES)

        asyncio.run(_run())

    # --------------------------------------------------------------------------
    # (e) Sentinelle Écho #0 + Chuchotement Écho #2 -> Publish 0-LLM & zéro boucle
    # --------------------------------------------------------------------------
    def test_e_sentinel_whisper_and_zero_llm_publish_without_loop(self) -> None:
        async def _run() -> None:
            q_wil = self.wm.subscribe(self.wil.id, "tab_wil")
            q_marie = self.wm.subscribe(self.marie.id, "tab_marie")
            q_bob = self.wm.subscribe(self.bob.id, "tab_bob")

            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Salon Autonome",
                echo0_mode="autonomous",
            )
            channel_cid = state["channel_id"]

            await self.mods.service.invite_members(self.wil, channel_cid, [self.marie.id, self.bob.id])
            st_marie = await self.mods.service.respond_to_invite(self.marie, channel_cid, accept=True)
            await self.mods.service.respond_to_invite(self.bob, channel_cid, accept=True)
            marie_partner_cid = st_marie["my_member"]["partner_chat_id"]

            # Marie active sa Partenaire Écho #2
            await self.mods.service.update_channel_settings(
                self.marie, channel_cid, {"is_echo_active": True}
            )

            completion_calls: List[Dict[str, Any]] = []

            async def _fake_completion_handler(request, form_data, user=None):
                ctx = echo_channels.ECHO_CHANNEL_CONTEXT.get()
                completion_calls.append(
                    {
                        "chat_id": form_data.get("chat_id"),
                        "user_id": getattr(user, "id", None),
                        "internal": getattr(getattr(request, "state", None), "internal", False),
                        "role": ctx.get("role") if isinstance(ctx, dict) else None,
                    }
                )
                if form_data.get("chat_id") == marie_partner_cid:
                    asst_id = form_data["assistant_message_id"]
                    await self.mods.ChatMessages.upsert_message(
                        asst_id,
                        marie_partner_cid,
                        self.marie.id,
                        {
                            "id": asst_id,
                            "role": "assistant",
                            "content": (
                                '<details type="reasoning">Vérification Méta-Artéfacts Marie...</details>\n'
                                "Marie suggère d'utiliser Redis Streams pour l'idempotence."
                            ),
                            "done": True,
                            "timestamp": int(time.time()),
                        },
                    )
                return {"ok": True}

            req = self._make_request(handler=_fake_completion_handler)

            # Réduire temporairement le délai debounce pour observer son expiration réelle
            with mock.patch.object(self.mods.service, "CHANNEL_DEBOUNCE_SEC", 0.06), mock.patch.object(
                self.mods.service, "CHANNEL_MAX_DEBOUNCE_WAIT_SEC", 0.3
            ):
                distillation_calls: List[Dict[str, Any]] = []

                async def _fake_call_distillation(**kwargs: Any):
                    distillation_calls.append(kwargs)
                    schema = kwargs.get("response_schema")
                    if schema is echo_protocol.ChannelSentinelOutput:
                        return {"speak": True, "reason": "Question technique adressée au groupe"}
                    if schema is echo_protocol.ChannelPartnerWhisperOutput:
                        return {
                            "should_whisper": True,
                            "rationale": "Complément utile sur Redis Streams",
                            "proposed_public_message": "Ébauche sentinelle.",
                        }
                    return {}

                with mock.patch.object(
                    self.mods.service,
                    "dispatch_distillation",
                    side_effect=_fake_call_distillation,
                ):
                    await self.mods.service.post_human_channel_message(
                        req,
                        self.wil,
                        channel_cid,
                        content="Quel mécanisme garantit l'idempotence de nos workers ?",
                    )
                    # Attendre l'expiration du debounce réel et la publication du whisper (marge runner CI)
                    deadline = asyncio.get_running_loop().time() + 2.0
                    while (
                        len(completion_calls) < 2
                        or not any(
                            isinstance(e, dict) and e.get("type") == "echo_channel_whisper"
                            for e in q_marie._queue
                        )
                    ) and asyncio.get_running_loop().time() < deadline:
                        await asyncio.sleep(0.05)

                # Vérifier appels Sentinelle Écho #0 + Sentinelle Zéphyr Écho #2 + Rédaction via CHAT_COMPLETION_HANDLER
                self.assertEqual(len(distillation_calls), 2)
                sentinel_call = next(
                    c for c in distillation_calls if c.get("response_schema") is echo_protocol.ChannelSentinelOutput
                )
                self.assertIsNone(sentinel_call.get("target_model"))
                self.assertEqual(sentinel_call["max_tokens"], 2048)
                self.assertEqual(sentinel_call["system_instruction"], echo_prompts.SYS_CHANNEL_SENTINEL_ECHO0)
                self.assertEqual(sentinel_call["override_thinking"], "minimal")
                self.assertEqual(sentinel_call["__user__"], {"id": self.wil.id})
                self.assertEqual(sentinel_call["__metadata__"], {"chat_id": channel_cid})

                whisper_call = next(
                    c
                    for c in distillation_calls
                    if c.get("response_schema") is echo_protocol.ChannelPartnerWhisperOutput
                )
                self.assertIsNone(whisper_call.get("target_model"))
                self.assertEqual(whisper_call["override_thinking"], "minimal")
                self.assertEqual(whisper_call["max_tokens"], 2048)
                self.assertIn("<MPSI", whisper_call["system_instruction"])
                self.assertIn("</MPSI>", whisper_call["system_instruction"])
                self.assertEqual(whisper_call["__user__"], {"id": self.marie.id})
                self.assertEqual(whisper_call["__metadata__"], {"chat_id": marie_partner_cid})
                self.assertIn("l'idempotence de nos workers", whisper_call["prompt"])

                # 2 appels CHAT_COMPLETION_HANDLER : Écho #0 sur channel_cid + Écho #2 sur marie_partner_cid (internal=True)
                self.assertEqual(len(completion_calls), 2)
                echo0_calls = [c for c in completion_calls if c["chat_id"] == channel_cid]
                partner_calls = [c for c in completion_calls if c["chat_id"] == marie_partner_cid]
                self.assertEqual(len(echo0_calls), 1)
                self.assertEqual(len(partner_calls), 1)
                self.assertEqual(partner_calls[0]["user_id"], self.marie.id)
                self.assertIs(partner_calls[0]["internal"], True)
                self.assertEqual(partner_calls[0]["role"], "echo_partner")

            # Vérifier livraison strictement privée du whisper à Marie uniquement
            marie_evts = _drain_queue(q_marie)
            wil_evts = _drain_queue(q_wil)
            bob_evts = _drain_queue(q_bob)
            whisper_evts = [e for e in marie_evts if e.get("type") == "echo_channel_whisper"]
            self.assertEqual(len(whisper_evts), 1)
            self.assertEqual(whisper_evts[0]["echo_number"], 2)
            self.assertFalse(any(e.get("type") == "echo_channel_whisper" for e in wil_evts))
            self.assertFalse(any(e.get("type") == "echo_channel_whisper" for e in bob_evts))

            whisper_id = whisper_evts[0]["whisper"]["id"]
            partner_state = await self.mods.service.get_partner_state(self.marie, channel_cid)
            self.assertIsNotNone(partner_state["active_whisper"])
            self.assertEqual(partner_state["active_whisper"]["id"], whisper_id)

            # Publication 0-LLM : interact_with_partner_echo(action="publish")
            completion_calls.clear()
            with mock.patch.object(
                self.mods.service,
                "dispatch_distillation",
                side_effect=AssertionError("Aucun appel LLM autorisé lors de publish"),
            ):
                pub_res = await self.mods.service.interact_with_partner_echo(
                    req,
                    self.marie,
                    channel_cid,
                    action="publish",
                    whisper_id=whisper_id,
                )

            self.assertEqual(pub_res["status"], "published")
            self.assertEqual(pub_res["echo_number"], 2)
            self.assertEqual(completion_calls, [])
            # Zéro boucle : aucun debounce réarmé
            self.assertNotIn(channel_cid, self.mods.service._CHANNEL_DEBOUNCE_STATES)

            chan_chat = await self.mods.Chats.get_chat_by_id(channel_cid)
            pub_msg = chan_chat.chat["history"]["messages"][pub_res["message_id"]]
            self.assertEqual(pub_msg["modelName"], "Écho #2 (pour Marie)")
            self.assertEqual(pub_msg["role"], "assistant")
            self.assertTrue(pub_msg["meta"]["is_partner_echo"])
            self.assertEqual(
                pub_msg["content"],
                "Marie suggère d'utiliser Redis Streams pour l'idempotence.",
            )

            # Suture silencieuse dans session.db du Maître + whisper consommé
            sm_master = echo_state_manager.EchoStateManager(user_id=self.wil.id, chat_id=channel_cid)
            pub_shadow = sm_master.get_shadow(pub_res["message_id"])
            self.assertIsNotNone(pub_shadow)
            self.assertIn("Écho #2", pub_shadow[0]["text"])
            partner_state_after = await self.mods.service.get_partner_state(self.marie, channel_cid)
            self.assertIsNone(partner_state_after["active_whisper"])

        asyncio.run(_run())

    # --------------------------------------------------------------------------
    # (f) Départ (leave), éviction par Maître, suppression cascade intégrale
    # --------------------------------------------------------------------------
    def test_f_leave_eviction_and_delete_channel_cascade(self) -> None:
        from fastapi import HTTPException

        async def _run() -> None:
            q_bob = self.wm.subscribe(self.bob.id, "tab_bob")
            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Salon Cascade",
            )
            channel_cid = state["channel_id"]
            wil_partner_cid = state["my_member"]["partner_chat_id"]

            await self.mods.service.invite_members(self.wil, channel_cid, [self.marie.id, self.bob.id])
            st_marie = await self.mods.service.respond_to_invite(self.marie, channel_cid, accept=True)
            st_bob = await self.mods.service.respond_to_invite(self.bob, channel_cid, accept=True)
            marie_partner_cid = st_marie["my_member"]["partner_chat_id"]
            bob_partner_cid = st_bob["my_member"]["partner_chat_id"]

            wil_partner_dir = os.path.dirname(
                echo_paths.get_echo_session_db_path(self.wil.id, wil_partner_cid)
            )
            marie_partner_dir = os.path.dirname(
                echo_paths.get_echo_session_db_path(self.marie.id, marie_partner_cid)
            )
            bob_partner_dir = os.path.dirname(
                echo_paths.get_echo_session_db_path(self.bob.id, bob_partner_cid)
            )
            channel_dir = os.path.dirname(
                echo_paths.get_echo_session_db_path(self.wil.id, channel_cid)
            )
            for d in (wil_partner_dir, marie_partner_dir, bob_partner_dir, channel_dir):
                self.assertTrue(os.path.isdir(d), f"Dossier manquant: {d}")

            fake_redis = object()

            # 1. Départ de Marie (leave)
            res_leave = await self.mods.service.remove_or_leave_member(
                self.marie, channel_cid, self.marie.id, redis_client=fake_redis
            )
            self.assertEqual(res_leave["status"], "removed")
            self.assertIsNone(await self.mods.Chats.get_chat_by_id(marie_partner_cid))
            self.assertFalse(os.path.exists(marie_partner_dir))
            self.assertFalse(
                await self.mods.AccessGrants.has_access(self.marie.id, "echo_channel", channel_cid, "read")
            )
            self.assertFalse(
                await self.mods.AccessGrants.has_access(self.marie.id, "echo_channel", channel_cid, "write")
            )
            self.assertEqual(self.wm.get_channel_members(channel_cid), {self.wil.id, self.bob.id})

            # Un non-maître ne peut pas évincer quelqu'un
            with self.assertRaises(HTTPException) as ctx_evict_forbidden:
                await self.mods.service.remove_or_leave_member(
                    self.bob, channel_cid, self.wil.id, redis_client=fake_redis
                )
            self.assertEqual(ctx_evict_forbidden.exception.status_code, 403)

            # 2. Éviction de Bob par Wil
            _drain_queue(q_bob)
            res_evict = await self.mods.service.remove_or_leave_member(
                self.wil, channel_cid, self.bob.id, redis_client=fake_redis
            )
            self.assertEqual(res_evict["status"], "removed")
            self.assertIsNone(await self.mods.Chats.get_chat_by_id(bob_partner_cid))
            self.assertFalse(os.path.exists(bob_partner_dir))
            self.assertFalse(
                await self.mods.AccessGrants.has_access(self.bob.id, "echo_channel", channel_cid, "read")
            )
            self.assertEqual(self.wm.get_channel_members(channel_cid), {self.wil.id})
            bob_evts = _drain_queue(q_bob)
            self.assertTrue(
                any(e.get("type") == "echo_channel_invite" and e.get("action") == "removed" for e in bob_evts)
            )

            # 3. Suppression intégrale du canal par Wil (et refus pour non-maître)
            with self.assertRaises(HTTPException) as ctx_del_forbidden:
                await self.mods.service.delete_channel_cascade(
                    self.bob, channel_cid, redis_client=fake_redis
                )
            self.assertEqual(ctx_del_forbidden.exception.status_code, 403)

            res_del = await self.mods.service.delete_channel_cascade(
                self.wil, channel_cid, redis_client=fake_redis
            )
            self.assertEqual(res_del["status"], "deleted")
            self.assertIsNone(await self.mods.Chats.get_chat_by_id(channel_cid))
            self.assertIsNone(await self.mods.Chats.get_chat_by_id(wil_partner_cid))
            self.assertEqual(self.store.count_chats(), 0)
            self.assertEqual(self.store.count_grants("echo_channel", channel_cid), 0)
            self.assertFalse(os.path.exists(channel_dir))
            self.assertFalse(os.path.exists(wil_partner_dir))
            self.assertEqual(self.wm.get_channel_members(channel_cid), set())
            self.assertEqual(len(self.qdrant_deletes), 4)
            self.assertTrue(all(d.get("timeout") == 3.0 for d in self.qdrant_deletes))
            for qdel in self.qdrant_deletes:
                self.assertIn(echo_constants.COLLECTION_SESSION_RAG, qdel["url"])
                self.assertNotIn(echo_constants.COLLECTION_META_ARTIFACTS, qdel["url"])

        asyncio.run(_run())

    # --------------------------------------------------------------------------
    # Vérification Routeur FastAPI (/echo/v1/channels & /echo/v1/chats) + Hooks main/socket
    # --------------------------------------------------------------------------
    def test_fastapi_router_endpoints_and_main_socket_hooks(self) -> None:
        app = FastAPI()
        app.state.MODELS = {"echo_orchestrator": {"id": "echo_orchestrator"}}
        app.state.CHAT_COMPLETION_HANDLER = None
        app.state.redis = object()
        app.include_router(
            self.mods.channels_router.router, prefix="/echo/v1/channels"
        )
        app.include_router(
            self.mods.chat_actions.router, prefix="/echo/v1/chats"
        )

        with TestClient(app) as client:
            # 1. Liste utilisateurs invitables
            self.current_user = self.wil
            r_users = client.get("/echo/v1/channels/users?q=mar")
            self.assertEqual(r_users.status_code, 200)
            self.assertEqual([u["id"] for u in r_users.json()["users"]], [self.marie.id])

            # 2. Création canal via POST /echo/v1/channels/create
            r_create = client.post(
                "/echo/v1/channels/create",
                json={"title": "HTTP Channel", "invite_user_ids": [self.marie.id], "echo0_mode": "mention"},
            )
            self.assertEqual(r_create.status_code, 200)
            cid = r_create.json()["channel_id"]

            # 3. Marie accepte via POST /respond
            self.current_user = self.marie
            r_list = client.get("/echo/v1/channels/")
            self.assertEqual(len(r_list.json()["invites"]), 1)
            r_acc = client.post(f"/echo/v1/channels/{cid}/respond", json={"accept": True})
            self.assertEqual(r_acc.status_code, 200)
            self.assertEqual(r_acc.json()["my_member"]["echo_number"], 2)

            # 4. PATCH /settings (Marie ne peut pas modifier echo0_mode -> 403, mais peut activer is_echo_active -> 200)
            r_bad_set = client.patch(
                f"/echo/v1/channels/{cid}/settings",
                json={"echo0_mode": "autonomous"},
            )
            self.assertEqual(r_bad_set.status_code, 403)
            r_good_set = client.patch(
                f"/echo/v1/channels/{cid}/settings",
                json={"is_echo_active": True},
            )
            self.assertEqual(r_good_set.status_code, 200)
            self.assertTrue(r_good_set.json()["my_member"]["is_echo_active"])

            # 5. /echo/v1/chats/{cid}/resume bloqué -> 400
            r_resume = client.post(f"/echo/v1/chats/{cid}/resume")
            self.assertEqual(r_resume.status_code, 400)

            # 6. Suppression par Wil -> 200
            self.current_user = self.wil
            r_del = client.delete(f"/echo/v1/channels/{cid}")
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["status"], "deleted")

        # Vérification AST du montage dans echo_server/echo_mount.py
        mount_src = (BACKEND_DIR / "echo_server" / "echo_mount.py").read_text(encoding="utf-8")
        self.assertIn('"/echo/v1/channels"', mount_src)
        self.assertIn("echo_channels_router.router", mount_src)

    # --------------------------------------------------------------------------
    # (g) Synchronisation temps réel : shared=True, user_id, parentId linéaire & session_id Écho #0
    # --------------------------------------------------------------------------
    def test_g_realtime_chat_messages_shared_user_id_linear_parent_and_echo0_session_id(self) -> None:
        async def _run() -> None:
            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Salon Temps Réel",
            )
            channel_cid = state["channel_id"]
            await self.mods.service.invite_members(self.wil, channel_cid, [self.marie.id])
            await self.mods.service.respond_to_invite(self.marie, channel_cid, accept=True)

            completion_payloads: List[Dict[str, Any]] = []

            async def _fake_completion_handler(request, form_data, user=None):
                completion_payloads.append(copy.deepcopy(form_data))
                return {"status": True}

            req = self._make_request(handler=_fake_completion_handler)
            emitted_wm: List[tuple] = []
            orig_broadcast = self.wm.broadcast_to_chat

            async def _spy_broadcast(actor_uid: str, cid: str, payload: Dict[str, Any]):
                emitted_wm.append((actor_uid, cid, copy.deepcopy(payload)))
                return await orig_broadcast(actor_uid, cid, payload)

            with mock.patch.object(self.wm, "broadcast_to_chat", side_effect=_spy_broadcast):
                # 1. Message humain Marie -> shared=True + user_id=marie.id
                res_1 = await self.mods.service.post_human_channel_message(
                    req,
                    self.marie,
                    channel_cid,
                    content="Premier message temps réel",
                )
                msg_1 = res_1["message_id"]
                _, cid_1, payload_1 = emitted_wm[-1]
                self.assertEqual(cid_1, channel_cid)
                self.assertEqual(payload_1.get("chat_id"), channel_cid)
                self.assertEqual(payload_1.get("message_id"), msg_1)
                self.assertIs(payload_1.get("shared"), True)
                self.assertEqual(payload_1.get("user_id"), self.marie.id)
                self.assertEqual(payload_1["data"]["type"], "chat:messages")
                self.assertEqual(payload_1["data"]["data"]["currentId"], msg_1)
                self.assertIn(msg_1, payload_1["data"]["data"]["messages"])

                # 2. Message humain concurrent avec parent_id client périmé -> linéarisé sur msg_1
                res_2 = await self.mods.service.post_human_channel_message(
                    req,
                    self.wil,
                    channel_cid,
                    content="Deuxième message concurrent",
                    parent_id="stale-client-parent-id",
                )
                msg_2 = res_2["message_id"]
                _, _, payload_2 = emitted_wm[-1]
                self.assertIs(payload_2.get("shared"), True)
                self.assertEqual(payload_2.get("user_id"), self.wil.id)
                self.assertEqual(payload_2["data"]["data"]["messages"][msg_2]["parentId"], msg_1)

                # 3. Mention @Écho -> placeholder shared=True + user_id=wil.id + session_id synthétique
                emitted_wm.clear()
                res_3 = await self.mods.service.post_human_channel_message(
                    req,
                    self.marie,
                    channel_cid,
                    content="@Écho résume",
                    parent_id=msg_1,  # volontairement périmé
                )
                msg_3 = res_3["message_id"]
                await asyncio.sleep(0.05)

                self.assertEqual(len(completion_payloads), 1)
                self.assertEqual(completion_payloads[0].get("session_id"), f"echo-channel:{channel_cid}")
                asst_id = completion_payloads[0].get("assistant_message_id")
                self.assertTrue(asst_id)

                # Vérifier les 2 émissions chat:messages : message Marie puis placeholder Écho #0
                emitted_events = [p for _, _, p in emitted_wm if p.get("data", {}).get("type") == "chat:messages"]
                self.assertEqual(len(emitted_events), 2)
                self.assertIs(emitted_events[0].get("shared"), True)
                self.assertEqual(emitted_events[0].get("user_id"), self.marie.id)
                self.assertEqual(emitted_events[0]["data"]["data"]["messages"][msg_3]["parentId"], msg_2)

                self.assertIs(emitted_events[1].get("shared"), True)
                self.assertEqual(emitted_events[1].get("user_id"), self.wil.id)
                self.assertEqual(emitted_events[1].get("message_id"), asst_id)
                self.assertEqual(emitted_events[1]["data"]["data"]["messages"][asst_id]["parentId"], msg_3)

                # 4. Publication partenaire Écho #2 -> shared=True + user_id=marie.id
                emitted_wm.clear()
                res_pub = await self.mods.service.interact_with_partner_echo(
                    req,
                    self.marie,
                    channel_cid,
                    action="publish",
                    content="Contribution publiée par Écho #2.",
                )
                pub_id = res_pub["message_id"]
                _, _, payload_pub = emitted_wm[-1]
                self.assertIs(payload_pub.get("shared"), True)
                self.assertEqual(payload_pub.get("user_id"), self.marie.id)
                self.assertEqual(payload_pub["data"]["type"], "chat:messages")
                self.assertEqual(payload_pub["data"]["data"]["messages"][pub_id]["parentId"], asst_id)

        asyncio.run(_run())

    def test_h_debounce_autonomous_echo0_propagates_user_message_with_files(self) -> None:
        async def _run() -> None:
            state = await self.mods.service.create_channel(
                master_user=self.wil,
                title="Salon Autonome Fichiers",
                echo0_mode="autonomous",
            )
            channel_cid = state["channel_id"]

            echo0_calls: List[Dict[str, Any]] = []

            async def _fake_completion_handler(request, form_data, user=None):
                echo0_calls.append(
                    {
                        "chat_id": form_data.get("chat_id"),
                        "user_message": form_data.get("user_message"),
                    }
                )
                return {"ok": True}

            req = self._make_request(handler=_fake_completion_handler)
            sample_files = [{"id": "file_deb_1", "name": "notes.md"}]

            with (
                mock.patch.object(self.mods.service, "CHANNEL_DEBOUNCE_SEC", 0.05),
                mock.patch.object(self.mods.service, "CHANNEL_MAX_DEBOUNCE_WAIT_SEC", 0.3),
                mock.patch.object(
                    self.mods.service,
                    "dispatch_distillation",
                    new=mock.AsyncMock(return_value={"speak": True, "reason": "ok"}),
                ),
            ):
                posted = await self.mods.service.post_human_channel_message(
                    req,
                    self.wil,
                    channel_cid,
                    content="Pouvez-vous relire ce fichier ?",
                    files=sample_files,
                )
                await asyncio.sleep(0.15)

            self.assertEqual(len(echo0_calls), 1)
            self.assertEqual(echo0_calls[0]["chat_id"], channel_cid)
            um = echo0_calls[0]["user_message"]
            self.assertIsInstance(um, dict)
            self.assertEqual(um.get("id"), posted["message_id"])
            self.assertEqual(um.get("files"), sample_files)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
