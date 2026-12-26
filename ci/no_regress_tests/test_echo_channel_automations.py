# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration du Lot 1 — Automatisations sur Canaux ECHO (Règles 1A + 2A)."""

from __future__ import annotations

import asyncio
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
from typing import Any, Dict, List, Optional
from unittest import mock

from fastapi import HTTPException, Request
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
import echo_state_manager  # noqa: E402
import echo_window_manager  # noqa: E402


class _AutomationSQLiteStore:
    """Backend SQLite réel minimal pour user, chat, chat_message, access_grant, automation et automation_run."""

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
                profile_image_url TEXT,
                timezone TEXT,
                settings TEXT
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
            CREATE TABLE IF NOT EXISTS automation (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                folder_id TEXT,
                name TEXT NOT NULL,
                data TEXT NOT NULL,
                meta TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_run_at INTEGER,
                next_run_at INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS automation_run (
                id TEXT PRIMARY KEY,
                automation_id TEXT NOT NULL,
                chat_id TEXT,
                status TEXT NOT NULL,
                error TEXT,
                created_at INTEGER NOT NULL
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
        role: str = "user",
        gender: str = "M",
        timezone: str = "Europe/Paris",
    ) -> types.SimpleNamespace:
        email = f"{uid}@echo.local"
        self.conn.execute(
            """
            INSERT OR REPLACE INTO user
            (id, name, email, role, gender, profile_image_url, timezone, settings)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, name, email, role, gender, "", timezone, json.dumps({"ui": {}})),
        )
        self.conn.commit()
        return types.SimpleNamespace(
            id=uid,
            name=name,
            email=email,
            role=role,
            gender=gender,
            profile_image_url="",
            timezone=timezone,
            settings=types.SimpleNamespace(ui={}),
        )

    def seed_chat(
        self,
        chat_id: str,
        user_id: str,
        title: str,
        *,
        is_channel: bool = False,
        internal: bool = False,
        archived: bool = False,
        members: Optional[Dict[str, Any]] = None,
        messages: Optional[Dict[str, Any]] = None,
        current_id: Optional[str] = None,
    ) -> None:
        now = int(time.time())
        meta: Dict[str, Any] = {}
        if internal:
            meta["internal"] = True
        if is_channel:
            meta["is_channel"] = True
            meta["channel"] = {
                "id": chat_id,
                "master_uid": user_id,
                "members": members
                or {
                    user_id: {
                        "uid": user_id,
                        "echo_number": 1,
                        "status": "joined",
                        "is_echo_active": False,
                    }
                },
            }
        chat_payload = {
            "title": title,
            "history": {
                "messages": messages or {},
                "currentId": current_id,
            },
        }
        self.conn.execute(
            """
            INSERT OR REPLACE INTO chat
            (id, user_id, title, chat, meta, variables, folder_id, archived, pinned,
             share_id, current_message_id, created_at, updated_at, last_read_at, timer_at)
            VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 0, NULL, ?, ?, ?, NULL, NULL)
            """,
            (
                chat_id,
                user_id,
                title,
                json.dumps(chat_payload, ensure_ascii=False),
                json.dumps(meta, ensure_ascii=False),
                "{}",
                1 if archived else 0,
                current_id,
                now,
                now,
            ),
        )
        self.conn.commit()

    def delete_chat(self, chat_id: str) -> None:
        self.conn.execute("DELETE FROM chat WHERE id = ?", (chat_id,))
        self.conn.commit()

    def list_runs(self, automation_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM automation_run WHERE automation_id = ? ORDER BY created_at ASC",
            (automation_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def _build_sqlalchemy_stub() -> Dict[str, types.ModuleType]:
    """Stub SQLAlchemy avec AST inspectable pour exécuter get_chats_by_user_id_and_search_text."""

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

        def isnot(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.isnot({val!r})", op="is_not", target=self, args=val)

        def in_(self, vals: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.in_({vals!r})", op="in_", target=self, args=list(vals))

        def ilike(self, val: Any) -> "_Expr":
            return _Expr(f"{self.desc_str}.ilike({val!r})", op="ilike", target=self, args=val)

        def asc(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.asc()", op="asc", target=self)

        def desc(self) -> "_Expr":
            return _Expr(f"{self.desc_str}.desc()", op="desc", target=self)

        def params(self, **kwargs: Any) -> "_Expr":
            return self

        def __eq__(self, other: Any) -> "_Expr":  # type: ignore[override]
            return _Expr(f"({self.desc_str} == {other!r})", op="eq", target=self, args=other)

        def __gt__(self, other: Any) -> "_Expr":
            return _Expr(f"({self.desc_str} > {other!r})", op="gt", target=self, args=other)

        def __invert__(self) -> "_Expr":
            return _Expr(f"~({self.desc_str})", op="not", target=self)

        def exists(self) -> "_Expr":
            return _Expr(f"exists({self.desc_str})", op="exists", target=self)

    class _Column(_Expr):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__("Column", op="col")

        def __set_name__(self, owner: Any, name: str) -> None:
            self.desc_str = f"{owner.__name__}.{name}"
            self.op = "col"
            self.args = (owner.__name__, name)

    class _SelectStmt:
        def __init__(self, *cols: Any):
            self.cols = cols
            self.where_clauses: List[Any] = []
            self.order_clauses: List[Any] = []
            self.bound_params: Dict[str, Any] = {}

        def where(self, *args: Any) -> "_SelectStmt":
            self.where_clauses.extend(args)
            return self

        def filter(self, *args: Any) -> "_SelectStmt":
            self.where_clauses.extend(args)
            return self

        def filter_by(self, **kwargs: Any) -> "_SelectStmt":
            for k, v in kwargs.items():
                self.where_clauses.append(_Expr(f"{k} == {v!r}", op="eq", target=_Expr(k, op="col", args=("Chat", k)), args=v))
            return self

        def order_by(self, *args: Any) -> "_SelectStmt":
            self.order_clauses.extend(args)
            return self

        def offset(self, *args: Any) -> "_SelectStmt":
            return self

        def limit(self, *args: Any) -> "_SelectStmt":
            return self

        def params(self, **kwargs: Any) -> "_SelectStmt":
            self.bound_params.update(kwargs)
            return self

        def exists(self) -> "_Expr":
            return _Expr("select.exists()", op="exists")

    class _TextExpr(_Expr):
        def __init__(self, sql_text: str):
            super().__init__(sql_text, op="text", args=sql_text)

    sa_mod = types.ModuleType("sqlalchemy")
    for sym in ("JSON", "BigInteger", "Boolean", "Float", "Integer", "String", "Text"):
        setattr(sa_mod, sym, object)
    sa_mod.Column = _Column
    sa_mod.ForeignKey = lambda *a, **kw: None
    sa_mod.Index = lambda *a, **kw: None
    sa_mod.UniqueConstraint = lambda *a, **kw: None
    sa_mod.and_ = lambda *a: _Expr("and_", op="and", args=list(a))
    sa_mod.or_ = lambda *a: _Expr("or_", op="or", args=list(a))
    sa_mod.case = lambda *a, **kw: _Expr("case", op="case")
    sa_mod.cast = lambda *a, **kw: _Expr("cast", op="cast")
    sa_mod.delete = lambda *a, **kw: _SelectStmt(*a)
    sa_mod.distinct = lambda *a, **kw: _Expr("distinct")
    sa_mod.exists = lambda *a, **kw: _Expr("exists")
    sa_mod.func = types.SimpleNamespace(coalesce=lambda *a: _Expr("coalesce"))
    sa_mod.literal = lambda v: v
    sa_mod.select = lambda *a: _SelectStmt(*a)
    sa_mod.text = lambda s: _TextExpr(s)
    sa_mod.update = lambda *a, **kw: _SelectStmt(*a)

    sa_ext_mod = types.ModuleType("sqlalchemy.ext")
    sa_ext_async = types.ModuleType("sqlalchemy.ext.asyncio")
    sa_ext_async.AsyncSession = object

    sa_orm_mod = types.ModuleType("sqlalchemy.orm")
    sa_orm_attrs = types.ModuleType("sqlalchemy.orm.attributes")
    sa_orm_attrs.flag_modified = lambda *a, **kw: None

    sa_sql_mod = types.ModuleType("sqlalchemy.sql")
    sa_sql_mod.case = sa_mod.case
    sa_sql_mod.exists = sa_mod.exists
    sa_sql_expr = types.ModuleType("sqlalchemy.sql.expression")
    sa_sql_expr.bindparam = lambda name, *a, **kw: _Expr(f":{name}", op="bindparam", args=name)

    return {
        "sqlalchemy": sa_mod,
        "sqlalchemy.ext": sa_ext_mod,
        "sqlalchemy.ext.asyncio": sa_ext_async,
        "sqlalchemy.orm": sa_orm_mod,
        "sqlalchemy.orm.attributes": sa_orm_attrs,
        "sqlalchemy.sql": sa_sql_mod,
        "sqlalchemy.sql.expression": sa_sql_expr,
    }


def _eval_chat_expr(expr: Any, row_dict: Dict[str, Any], bound_params: Dict[str, Any]) -> Any:
    """Évalue une clause SQLAlchemy stubbée sur une ligne SQLite de la table chat."""
    if not hasattr(expr, "op"):
        return expr
    op = expr.op
    if op == "col":
        _, col_name = expr.args
        val = row_dict.get(col_name)
        if col_name in ("meta", "chat", "variables") and isinstance(val, str):
            return json.loads(val)
        if col_name in ("archived", "pinned") and isinstance(val, int):
            return bool(val)
        return val
    if op == "getitem":
        base = _eval_chat_expr(expr.target, row_dict, bound_params)
        if isinstance(base, dict):
            return base.get(expr.args)
        return None
    if op == "as_boolean":
        val = _eval_chat_expr(expr.target, row_dict, bound_params)
        return None if val is None else bool(val)
    if op == "is_not":
        return _eval_chat_expr(expr.target, row_dict, bound_params) is not expr.args
    if op == "is_":
        return _eval_chat_expr(expr.target, row_dict, bound_params) is expr.args
    if op == "eq":
        return _eval_chat_expr(expr.target, row_dict, bound_params) == expr.args
    if op == "bindparam":
        return bound_params.get(expr.args, "")
    if op == "ilike":
        left = str(_eval_chat_expr(expr.target, row_dict, bound_params) or "").lower()
        pattern = str(_eval_chat_expr(expr.args, row_dict, bound_params) or "").lower()
        needle = pattern.strip("%")
        return needle in left
    if op == "and":
        return all(bool(_eval_chat_expr(a, row_dict, bound_params)) for a in expr.args)
    if op == "or":
        return any(bool(_eval_chat_expr(a, row_dict, bound_params)) for a in expr.args)
    if op == "text":
        return False
    return True


def _load_lot1_modules(store: _AutomationSQLiteStore, *, sio_mock: Any):
    """Charge les vrais modules routers/automations, utils/automations, tools/builtin, models/chats et channels_service."""
    stubs = _build_sqlalchemy_stub()

    class AutomationTerminalConfig(BaseModel):
        server_id: str
        cwd: Optional[str] = None

    class AutomationTarget(BaseModel):
        type: str = "chat"
        channel_id: Optional[str] = None
        chat_id: Optional[str] = None

    class AutomationData(BaseModel):
        prompt: str
        model_id: str
        rrule: str
        terminal: Optional[AutomationTerminalConfig] = None
        target: Optional[AutomationTarget] = None

    class AutomationModel(BaseModel):
        model_config = ConfigDict(from_attributes=True)
        id: str
        user_id: str
        folder_id: Optional[str] = None
        name: str
        data: dict
        meta: Optional[dict] = None
        is_active: bool
        last_run_at: Optional[int] = None
        next_run_at: Optional[int] = None
        created_at: int
        updated_at: int

    class AutomationRunModel(BaseModel):
        model_config = ConfigDict(from_attributes=True)
        id: str
        automation_id: str
        chat_id: Optional[str] = None
        status: str
        error: Optional[str] = None
        created_at: int

    class AutomationForm(BaseModel):
        name: str
        folder_id: Optional[str] = None
        data: AutomationData
        meta: Optional[dict] = None
        is_active: Optional[bool] = True

    class AutomationResponse(AutomationModel):
        last_run: Optional[AutomationRunModel] = None
        next_runs: Optional[list[int]] = None
        target_chat_title: Optional[str] = None
        target_chat_exists: Optional[bool] = None

    class AutomationListResponse(BaseModel):
        items: list[AutomationModel]
        total: int

    def _row_to_automation(row: sqlite3.Row) -> AutomationModel:
        d = dict(row)
        return AutomationModel(
            id=d["id"],
            user_id=d["user_id"],
            folder_id=d.get("folder_id"),
            name=d["name"],
            data=json.loads(d["data"]),
            meta=json.loads(d["meta"]) if d.get("meta") else None,
            is_active=bool(d["is_active"]),
            last_run_at=d.get("last_run_at"),
            next_run_at=d.get("next_run_at"),
            created_at=int(d["created_at"]),
            updated_at=int(d["updated_at"]),
        )

    def _row_to_run(row: sqlite3.Row) -> AutomationRunModel:
        d = dict(row)
        return AutomationRunModel(**d)

    class _Automations:
        @staticmethod
        async def insert(user_id: str, form: AutomationForm, next_run_at: int, db=None) -> AutomationModel:
            now = int(time.time_ns())
            aid = str(uuid.uuid4())
            store.conn.execute(
                """
                INSERT INTO automation
                (id, user_id, folder_id, name, data, meta, is_active, last_run_at, next_run_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                """,
                (
                    aid,
                    user_id,
                    form.folder_id,
                    form.name,
                    json.dumps(form.data.model_dump(), ensure_ascii=False),
                    json.dumps(form.meta, ensure_ascii=False) if form.meta is not None else None,
                    1 if form.is_active is not False else 0,
                    next_run_at,
                    now,
                    now,
                ),
            )
            store.conn.commit()
            row = store.conn.execute("SELECT * FROM automation WHERE id = ?", (aid,)).fetchone()
            return _row_to_automation(row)

        @staticmethod
        async def get_by_id(aid: str, db=None) -> Optional[AutomationModel]:
            row = store.conn.execute("SELECT * FROM automation WHERE id = ?", (aid,)).fetchone()
            return _row_to_automation(row) if row else None

        @staticmethod
        async def update_by_id(aid: str, form: AutomationForm, next_run_at: int, db=None) -> Optional[AutomationModel]:
            now = int(time.time_ns())
            store.conn.execute(
                """
                UPDATE automation
                SET name = ?, folder_id = ?, data = ?, meta = ?, next_run_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    form.name,
                    form.folder_id,
                    json.dumps(form.data.model_dump(), ensure_ascii=False),
                    json.dumps(form.meta, ensure_ascii=False) if form.meta is not None else None,
                    next_run_at,
                    now,
                    aid,
                ),
            )
            store.conn.commit()
            return await _Automations.get_by_id(aid)

        @staticmethod
        async def search_automations(
            user_id: str,
            query: Optional[str] = None,
            status: Optional[str] = None,
            folder_id: Optional[str] = None,
            skip: int = 0,
            limit: int = 30,
            db=None,
        ) -> AutomationListResponse:
            rows = store.conn.execute(
                "SELECT * FROM automation WHERE user_id = ? ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
            items = [_row_to_automation(r) for r in rows]
            return AutomationListResponse(items=items[skip: skip + limit], total=len(items))

        @staticmethod
        async def count_by_user(user_id: str, db=None) -> int:
            return int(
                store.conn.execute(
                    "SELECT COUNT(*) FROM automation WHERE user_id = ?", (user_id,)
                ).fetchone()[0]
            )

        @staticmethod
        async def pause_by_id(aid: str, db=None) -> None:
            store.conn.execute("UPDATE automation SET is_active = 0 WHERE id = ?", (aid,))
            store.conn.commit()

        @staticmethod
        async def clear_folder_ids(user_id: str, folder_ids: List[str], db=None) -> None:
            pass

    class _AutomationRuns:
        @staticmethod
        async def insert(
            automation_id: str,
            status: str,
            chat_id: Optional[str] = None,
            error: Optional[str] = None,
            db=None,
        ) -> AutomationRunModel:
            rid = str(uuid.uuid4())
            now = int(time.time_ns())
            store.conn.execute(
                """
                INSERT INTO automation_run (id, automation_id, chat_id, status, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (rid, automation_id, chat_id, status, error, now),
            )
            store.conn.commit()
            row = store.conn.execute("SELECT * FROM automation_run WHERE id = ?", (rid,)).fetchone()
            return _row_to_run(row)

        @staticmethod
        async def has_inflight_run(automation_id: str) -> bool:
            row = store.conn.execute(
                "SELECT 1 FROM automation_run WHERE automation_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (automation_id,),
            ).fetchone()
            return row is not None

        @staticmethod
        async def get_next_queued_for_chat(chat_id: str) -> Optional[AutomationRunModel]:
            row = store.conn.execute(
                """
                SELECT * FROM automation_run
                WHERE chat_id = ? AND status = 'queued'
                ORDER BY created_at ASC LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
            return _row_to_run(row) if row else None

        @staticmethod
        async def update_status(
            run_id: str,
            status: str,
            chat_id: Optional[str] = None,
            error: Optional[str] = None,
            request: Any = None,
            event_actor: Any = None,
        ) -> None:
            store.conn.execute(
                "UPDATE automation_run SET status = ?, chat_id = COALESCE(?, chat_id), error = ? WHERE id = ?",
                (status, chat_id, error, run_id),
            )
            store.conn.commit()

        @staticmethod
        async def get_latest(automation_id: str, db=None) -> Optional[AutomationRunModel]:
            row = store.conn.execute(
                "SELECT * FROM automation_run WHERE automation_id = ? ORDER BY created_at DESC LIMIT 1",
                (automation_id,),
            ).fetchone()
            return _row_to_run(row) if row else None

        @staticmethod
        async def get_latest_batch(ids: List[str], db=None) -> Dict[str, AutomationRunModel]:
            out: Dict[str, AutomationRunModel] = {}
            for aid in ids:
                latest = await _AutomationRuns.get_latest(aid)
                if latest is not None:
                    out[aid] = latest
            return out

    class _QueryResult:
        def __init__(self, rows: List[Dict[str, Any]]):
            self._rows = rows

        def mappings(self) -> "_QueryResult":
            return self

        def all(self) -> List[Dict[str, Any]]:
            return self._rows

    class _AsyncSessionStub:
        async def connection(self):
            return types.SimpleNamespace(dialect=types.SimpleNamespace(name="sqlite"))

        async def execute(self, stmt):
            rows = store.conn.execute("SELECT * FROM chat ORDER BY updated_at DESC, id ASC").fetchall()
            matched: List[Dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                if all(_eval_chat_expr(clause, d, getattr(stmt, "bound_params", {})) for clause in stmt.where_clauses):
                    matched.append(
                        {
                            "id": d["id"],
                            "title": d["title"],
                            "updated_at": int(d["updated_at"]),
                            "created_at": int(d["created_at"]),
                            "last_read_at": d.get("last_read_at"),
                            "archived": bool(d.get("archived", 0)),
                        }
                    )
            return _QueryResult(matched)

        def add(self, obj: Any) -> None:
            pass

        async def commit(self) -> None:
            pass

        async def flush(self) -> None:
            pass

        async def refresh(self, obj: Any) -> None:
            pass

    @asynccontextmanager
    async def _get_async_db_context(db=None):
        yield _AsyncSessionStub()

    async def _get_async_session():
        yield _AsyncSessionStub()

    class _Users:
        @staticmethod
        async def get_user_by_id(uid: str):
            row = store.conn.execute("SELECT * FROM user WHERE id = ?", (uid,)).fetchone()
            if not row:
                return None
            d = dict(row)
            return types.SimpleNamespace(
                id=d["id"],
                name=d["name"],
                email=d["email"],
                role=d["role"],
                gender=d["gender"],
                profile_image_url=d["profile_image_url"],
                timezone=d["timezone"] or "Europe/Paris",
                settings=types.SimpleNamespace(ui=json.loads(d["settings"] or "{}").get("ui", {})),
            )

    class _Auths:
        @staticmethod
        async def get_auth_by_id(uid: str):
            return types.SimpleNamespace(id=uid, active=True, session_stamp="stamp-test")

    class _AccessGrants:
        @staticmethod
        async def has_access(user_id: str, resource_type: str, resource_id: str, permission: str = "read", db=None) -> bool:
            return False

    class _ChatMessages:
        @staticmethod
        async def upsert_message(message_id: str, chat_id: str, user_id: str, message: dict, db=None) -> None:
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
        async def get_messages_map_by_chat_id(chat_id: str, db=None) -> Optional[Dict[str, dict]]:
            rows = store.conn.execute("SELECT data FROM chat_message WHERE chat_id = ?", (chat_id,)).fetchall()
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
            chat_id: str, message_ids: List[str], db=None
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
        async def get_chat_ids_with_pending_approval(chat_ids: List[str]) -> List[str]:
            return []

    owui_pkg = types.ModuleType("open_webui")
    owui_pkg.__path__ = [str(BACKEND_DIR / "open_webui")]

    env_stub = types.ModuleType("open_webui.env")
    env_stub.ENABLE_ADMIN_CHAT_ACCESS = False
    env_stub.ENABLE_ADMIN_EXPORT = False
    env_stub.AIOHTTP_CLIENT_SESSION_SSL = False
    env_stub.WEBUI_AUTH_TRUSTED_EMAIL_HEADER = ""

    constants_stub = types.ModuleType("open_webui.constants")
    constants_stub.ERROR_MESSAGES = types.SimpleNamespace(
        ACCESS_PROHIBITED="Access prohibited",
        NOT_FOUND="Session introuvable.",
        UNAUTHORIZED="Unauthorized",
        DEFAULT=lambda e="": str(e),
        AUTOMATION_LIMIT_EXCEEDED=lambda n: f"Limit {n}",
        AUTOMATION_TOO_FREQUENT=lambda n: f"Frequent {n}",
    )

    class _EventsStub:
        AUTOMATION_CREATED = "automation_created"
        AUTOMATION_UPDATED = "automation_updated"
        AUTOMATION_ENABLED = "automation_enabled"
        AUTOMATION_DISABLED = "automation_disabled"
        AUTOMATION_RUN_COMPLETED = "automation_run_completed"
        AUTOMATION_DELETED = "automation_deleted"
        CALENDAR_ALERT = "calendar_alert"

        def __getattr__(self, name: str) -> str:
            return name.lower()

    events_stub = types.ModuleType("open_webui.events")
    events_stub.EVENTS = _EventsStub()
    events_stub.build_event = lambda *a, **kw: {}
    events_stub.publish_event = mock.AsyncMock(return_value=None)

    internal_pkg = types.ModuleType("open_webui.internal")
    db_stub = types.ModuleType("open_webui.internal.db")
    db_stub.Base = object
    db_stub.JSONField = object
    db_stub.async_engine = None
    db_stub.get_async_db = _get_async_db_context
    db_stub.get_async_db_context = _get_async_db_context
    db_stub.get_async_session = _get_async_session

    models_pkg = types.ModuleType("open_webui.models")
    models_pkg.__path__ = []

    automations_model_stub = types.ModuleType("open_webui.models.automations")
    automations_model_stub.AutomationRun = object
    automations_model_stub.AutomationTarget = AutomationTarget
    automations_model_stub.AutomationTerminalConfig = AutomationTerminalConfig
    automations_model_stub.AutomationData = AutomationData
    automations_model_stub.AutomationForm = AutomationForm
    automations_model_stub.AutomationModel = AutomationModel
    automations_model_stub.AutomationRunModel = AutomationRunModel
    automations_model_stub.AutomationResponse = AutomationResponse
    automations_model_stub.AutomationListResponse = AutomationListResponse
    automations_model_stub.Automations = _Automations
    automations_model_stub.AutomationRuns = _AutomationRuns

    access_grants_stub = types.ModuleType("open_webui.models.access_grants")
    access_grants_stub.AccessGrants = _AccessGrants
    auths_stub = types.ModuleType("open_webui.models.auths")
    auths_stub.Auths = _Auths
    chat_messages_stub = types.ModuleType("open_webui.models.chat_messages")
    chat_messages_stub.ChatMessage = object
    chat_messages_stub.ChatMessages = _ChatMessages
    chat_views_stub = types.ModuleType("open_webui.models.chat_views")
    chat_views_stub.ChatViewState = object
    comments_stub = types.ModuleType("open_webui.models.comments")
    comments_stub.delete_resource_comments = mock.AsyncMock(return_value=None)

    async def _config_get(key: str, default: Any = None):
        if key == "automations.enable":
            return True
        if key == "user.permissions":
            return {}
        return default

    config_model_stub = types.ModuleType("open_webui.models.config")
    config_model_stub.Config = types.SimpleNamespace(
        get=mock.AsyncMock(side_effect=_config_get),
        get_many=mock.AsyncMock(return_value={"automations.enable": True, "user.permissions": {}}),
    )

    folders_stub = types.ModuleType("open_webui.models.folders")
    folders_stub.Folders = types.SimpleNamespace(
        search_folders_by_names=mock.AsyncMock(return_value=[]),
        get_folder_by_id_and_user_id=mock.AsyncMock(return_value=None),
    )
    groups_stub = types.ModuleType("open_webui.models.groups")
    groups_stub.Groups = object
    notifications_stub = types.ModuleType("open_webui.models.notifications")
    notifications_stub.emit_changes = mock.AsyncMock(return_value=None)
    tags_stub = types.ModuleType("open_webui.models.tags")
    tags_stub.Tag = object
    tags_stub.TagModel = BaseModel
    tags_stub.Tags = object
    users_stub = types.ModuleType("open_webui.models.users")
    users_stub.User = object
    users_stub.Users = _Users

    tasks_stub = types.ModuleType("open_webui.tasks")
    tasks_stub.has_active_tasks = mock.AsyncMock(return_value=False)
    tasks_stub.stop_item_tasks = mock.AsyncMock(return_value=None)

    socket_pkg = types.ModuleType("open_webui.socket")
    socket_pkg.__path__ = []
    socket_main_stub = types.ModuleType("open_webui.socket.main")
    socket_main_stub.sio = sio_mock

    utils_pkg = types.ModuleType("open_webui.utils")
    utils_pkg.__path__ = [str(BACKEND_DIR / "open_webui" / "utils")]

    ac_pkg = types.ModuleType("open_webui.utils.access_control")
    ac_pkg.has_permission = mock.AsyncMock(return_value=True)

    auth_stub = types.ModuleType("open_webui.utils.auth")
    auth_stub.VERIFIED_USER_ROLES = {"user", "admin"}
    auth_stub.bearer_security = lambda *a, **kw: None
    auth_stub.create_token = lambda data, expires_delta=None: f"tok:{data.get('id')}"
    auth_stub.get_admin_user = lambda: None
    auth_stub.get_current_user = lambda: None
    auth_stub.get_verified_user = lambda: None
    auth_stub.get_verified_user_by_token = mock.AsyncMock(return_value=None)

    json_codec_stub = types.ModuleType("open_webui.utils.json_codec")
    json_codec_stub.JSONCodec = types.SimpleNamespace(dumps=json.dumps, loads=json.loads)

    misc_stub = types.ModuleType("open_webui.utils.misc")
    misc_stub.get_output_text = lambda *a, **kw: ""
    misc_stub.sanitize_data_for_db = lambda d: d
    misc_stub.sanitize_text_for_db = lambda s: s
    misc_stub.parse_duration = lambda s: None

    models_util_stub = types.ModuleType("open_webui.utils.models")
    models_util_stub.get_all_models = mock.AsyncMock(return_value=[])

    recurrence_stub = types.ModuleType("open_webui.utils.recurrence")
    recurrence_stub._resolve_tz = lambda tz=None: tz or "UTC"
    recurrence_stub.next_n_runs_ns = mock.AsyncMock(return_value=[1_700_000_000_000_000_000])
    recurrence_stub.next_run_ns = mock.AsyncMock(return_value=1_700_000_000_000_000_000)
    recurrence_stub.rrule_interval_seconds = mock.AsyncMock(return_value=3600)
    recurrence_stub.validate_rrule = mock.AsyncMock(return_value=None)

    task_stub = types.ModuleType("open_webui.utils.task")
    task_stub.prompt_template = mock.AsyncMock(side_effect=lambda p, u: p)

    tether_stub = types.ModuleType("open_webui.utils.tether")
    tether_stub.get_terminal_connections = lambda *a, **kw: []
    tether_stub.get_terminal_client = lambda *a, **kw: None
    terminals_stub = types.ModuleType("open_webui.utils.terminals")
    terminals_stub.get_terminal_server_url = lambda *a, **kw: ""

    echo_pkg = types.ModuleType("open_webui.echo")
    echo_pkg.__path__ = [str(BACKEND_DIR / "open_webui" / "echo")]
    runtime_stub = types.ModuleType("open_webui.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None
    chat_windowing_stub = types.ModuleType("open_webui.echo.chat_windowing")
    chat_windowing_stub.extract_full_message_details = lambda *a, **kw: {}
    chat_windowing_stub.extract_older_window_slice = lambda *a, **kw: {}

    routers_pkg = types.ModuleType("open_webui.routers")
    routers_pkg.__path__ = [str(BACKEND_DIR / "open_webui" / "routers")]

    stubs.update(
        {
            "open_webui": owui_pkg,
            "open_webui.env": env_stub,
            "open_webui.constants": constants_stub,
            "open_webui.events": events_stub,
            "open_webui.internal": internal_pkg,
            "open_webui.internal.db": db_stub,
            "open_webui.models": models_pkg,
            "open_webui.models.automations": automations_model_stub,
            "open_webui.models.access_grants": access_grants_stub,
            "open_webui.models.auths": auths_stub,
            "open_webui.models.chat_messages": chat_messages_stub,
            "open_webui.models.chat_views": chat_views_stub,
            "open_webui.models.comments": comments_stub,
            "open_webui.models.config": config_model_stub,
            "open_webui.models.folders": folders_stub,
            "open_webui.models.groups": groups_stub,
            "open_webui.models.notifications": notifications_stub,
            "open_webui.models.tags": tags_stub,
            "open_webui.models.users": users_stub,
            "open_webui.tasks": tasks_stub,
            "open_webui.socket": socket_pkg,
            "open_webui.socket.main": socket_main_stub,
            "open_webui.utils": utils_pkg,
            "open_webui.utils.access_control": ac_pkg,
            "open_webui.utils.auth": auth_stub,
            "open_webui.utils.json_codec": json_codec_stub,
            "open_webui.utils.misc": misc_stub,
            "open_webui.utils.models": models_util_stub,
            "open_webui.utils.recurrence": recurrence_stub,
            "open_webui.utils.task": task_stub,
            "open_webui.utils.tether": tether_stub,
            "open_webui.utils.terminals": terminals_stub,
            "open_webui.echo": echo_pkg,
            "open_webui.echo.runtime": runtime_stub,
            "open_webui.echo.chat_windowing": chat_windowing_stub,
            "open_webui.routers": routers_pkg,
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
        "open_webui.utils.chat_id",
        "open_webui.models.chats",
        "open_webui.echo.http_utils",
        "open_webui.echo.channels_service",
        "open_webui.utils.automations",
        "open_webui.routers.automations",
    ]

    def _exec(mod_name: str, file_path: Path):
        spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    try:
        _exec("open_webui.utils.chat_id", BACKEND_DIR / "open_webui" / "utils" / "chat_id.py")
        chats_mod = _exec("open_webui.models.chats", BACKEND_DIR / "open_webui" / "models" / "chats.py")

        # Relier Chats à notre SQLite réel pour les méthodes hors get_chats_by_user_id_and_search_text
        orig_search = chats_mod.Chats.get_chats_by_user_id_and_search_text

        class _ORMChatRow:
            def __init__(self, row_dict: Dict[str, Any]):
                self.id = row_dict["id"]
                self.user_id = row_dict["user_id"]
                self.title = row_dict["title"]
                self.chat = json.loads(row_dict["chat"])
                self.meta = json.loads(row_dict["meta"])
                self.variables = json.loads(row_dict["variables"])
                self.folder_id = row_dict.get("folder_id")
                self.archived = bool(row_dict.get("archived", 0))
                self.pinned = bool(row_dict.get("pinned", 0))
                self.share_id = row_dict.get("share_id")
                self.current_message_id = row_dict.get("current_message_id")
                self.created_at = int(row_dict["created_at"])
                self.updated_at = int(row_dict["updated_at"])

        def _row_to_chat_model(row: sqlite3.Row, include_messages: bool = True):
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
            return chats_mod.ChatModel(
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

        @asynccontextmanager
        async def _chat_transaction(chat_id: str):
            async with store._tx_lock:
                row = store.conn.execute("SELECT * FROM chat WHERE id = ?", (chat_id,)).fetchone()
                if row is None:
                    yield _AsyncSessionStub(), None
                    return
                orm_obj = _ORMChatRow(dict(row))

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

                yield _AsyncSessionStub(), orm_obj
                _persist()

        async def _get_chat_by_id(cid: str, db=None):
            row = store.conn.execute("SELECT * FROM chat WHERE id = ?", (cid,)).fetchone()
            return _row_to_chat_model(row) if row else None

        async def _get_chat_by_id_and_user_id(cid: str, uid: str, db=None):
            row = store.conn.execute("SELECT * FROM chat WHERE id = ? AND user_id = ?", (cid, uid)).fetchone()
            return _row_to_chat_model(row) if row else None

        async def _get_chat_titles_by_ids_and_user_id(cids: List[str], uid: str, db=None) -> Dict[str, str]:
            if not cids:
                return {}
            placeholders = ",".join("?" for _ in cids)
            rows = store.conn.execute(
                f"SELECT id, title FROM chat WHERE user_id = ? AND id IN ({placeholders})",
                (uid, *cids),
            ).fetchall()
            return {str(r["id"]): str(r["title"]) for r in rows}

        async def _get_chat_metadata_by_id(cid: str):
            row = store.conn.execute("SELECT * FROM chat WHERE id = ?", (cid,)).fetchone()
            return _row_to_chat_model(row, include_messages=False) if row else None

        async def _get_message_by_id_and_message_id(cid: str, mid: str, db=None) -> Optional[dict]:
            msg_row = store.conn.execute(
                "SELECT data FROM chat_message WHERE chat_id = ? AND id = ?",
                (cid, f"{cid}-{mid}"),
            ).fetchone()
            if msg_row:
                return json.loads(msg_row["data"])
            row = store.conn.execute("SELECT chat FROM chat WHERE id = ?", (cid,)).fetchone()
            if not row:
                return None
            c = json.loads(row["chat"])
            return ((c.get("history") or {}).get("messages") or {}).get(mid)

        chats_mod.Chats.get_chats_by_user_id_and_search_text = orig_search
        chats_mod.Chats._chat_transaction = staticmethod(_chat_transaction)
        chats_mod.Chats.get_chat_metadata_by_id = staticmethod(_get_chat_metadata_by_id)
        chats_mod.Chats.get_chat_by_id = staticmethod(_get_chat_by_id)
        chats_mod.Chats.get_chat_by_id_and_user_id = staticmethod(_get_chat_by_id_and_user_id)
        chats_mod.Chats.get_chat_titles_by_ids_and_user_id = staticmethod(_get_chat_titles_by_ids_and_user_id)
        chats_mod.Chats.get_message_by_id_and_message_id = staticmethod(_get_message_by_id_and_message_id)

        _exec("open_webui.echo.http_utils", BACKEND_DIR / "open_webui" / "echo" / "http_utils.py")
        channels_svc_mod = _exec(
            "open_webui.echo.channels_service",
            BACKEND_DIR / "open_webui" / "echo" / "channels_service.py",
        )
        utils_auto_mod = _exec(
            "open_webui.utils.automations",
            BACKEND_DIR / "open_webui" / "utils" / "automations.py",
        )
        routers_auto_mod = _exec(
            "open_webui.routers.automations",
            BACKEND_DIR / "open_webui" / "routers" / "automations.py",
        )
    except Exception:
        for name in reversed(loaded_names):
            sys.modules.pop(name, None)
        for k in missing:
            sys.modules.pop(k, None)
        for k, v in saved.items():
            sys.modules[k] = v
        raise

    def _cleanup() -> None:
        for name in reversed(loaded_names):
            sys.modules.pop(name, None)
        for k in missing:
            sys.modules.pop(k, None)
        for k, v in saved.items():
            sys.modules[k] = v

    return (
        types.SimpleNamespace(
            chats=chats_mod,
            chat_messages=chat_messages_stub,
            channels_service=channels_svc_mod,
            utils_automations=utils_auto_mod,
            routers_automations=routers_auto_mod,
            Automations=_Automations,
            AutomationRuns=_AutomationRuns,
            AutomationTarget=AutomationTarget,
            AutomationData=AutomationData,
            AutomationForm=AutomationForm,
            AutomationModel=AutomationModel,
        ),
        _cleanup,
    )


class TestEchoChannelAutomationsLot1(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)

        self.users_root = os.path.join(self._tmp_dir.name, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self.db_path = os.path.join(self._tmp_dir.name, "webui_test.db")
        self.store = _AutomationSQLiteStore(self.db_path)
        self.addCleanup(self.store.close)

        self.master = self.store.seed_user("uid_master", "Wil", role="admin", gender="M")
        self.guest = self.store.seed_user("uid_guest", "Marie", role="user", gender="F")

        self.sio_mock = types.SimpleNamespace(emit=mock.AsyncMock(return_value=None))
        self.wm = echo_window_manager.EchoWindowManager()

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

        self.mods, cleanup = _load_lot1_modules(self.store, sio_mock=self.sio_mock)
        self.addCleanup(cleanup)

        self.channel_id = str(uuid.uuid4())
        self.private_chat_id = str(uuid.uuid4())
        self.store.seed_chat(
            self.channel_id,
            self.master.id,
            "Canal Veille ECHO",
            is_channel=True,
            members={
                self.master.id: {
                    "uid": self.master.id,
                    "echo_number": 1,
                    "status": "joined",
                    "is_echo_active": False,
                },
                self.guest.id: {
                    "uid": self.guest.id,
                    "echo_number": 2,
                    "status": "joined",
                    "is_echo_active": True,
                },
            },
        )
        self.store.seed_chat(
            self.private_chat_id,
            self.master.id,
            "Discussion Veille Privée",
            is_channel=False,
        )

    async def test_router_channel_access_1a_master_only(self) -> None:
        router_mod = self.mods.routers_automations
        form_master = self.mods.AutomationForm(
            name="Auto Canal",
            folder_id="folder-to-clear",
            data=self.mods.AutomationData(
                prompt="Résumé quotidien",
                model_id="echo-orchestrator",
                rrule="RRULE:FREQ=DAILY",
                target=self.mods.AutomationTarget(
                    type="channel",
                    channel_id=self.channel_id,
                    chat_id="stale-chat-id",
                ),
            ),
        )
        await router_mod.check_automation_channel_access(form_master, self.master, None)
        self.assertIsNone(form_master.folder_id)
        self.assertIsNone(form_master.data.target.chat_id)

        # Invité (même membre joined) rejeté en HTTP 404 (Règle 1A)
        with self.assertRaises(HTTPException) as ctx_guest:
            await router_mod.check_automation_channel_access(form_master, self.guest, None)
        self.assertEqual(ctx_guest.exception.status_code, 404)

        # Canal inexistant rejeté en HTTP 404
        form_missing = self.mods.AutomationForm(
            name="Canal Inexistant",
            data=self.mods.AutomationData(
                prompt="Ping",
                model_id="echo-orchestrator",
                rrule="RRULE:FREQ=DAILY",
                target=self.mods.AutomationTarget(type="channel", channel_id=str(uuid.uuid4())),
            ),
        )
        with self.assertRaises(HTTPException) as ctx_missing:
            await router_mod.check_automation_channel_access(form_missing, self.master, None)
        self.assertEqual(ctx_missing.exception.status_code, 404)

        # existing_chat et persistent_chat ciblant un canal rejetés en HTTP 404
        for t_type in ("existing_chat", "persistent_chat"):
            form_bad = self.mods.AutomationForm(
                name=f"Bad {t_type}",
                data=self.mods.AutomationData(
                    prompt="Ping",
                    model_id="echo-orchestrator",
                    rrule="RRULE:FREQ=DAILY",
                    target=self.mods.AutomationTarget(type=t_type, chat_id=self.channel_id),
                ),
            )
            with self.assertRaises(HTTPException) as ctx_bad:
                await router_mod.check_automation_chat_access(form_bad, self.master, None)
            self.assertEqual(ctx_bad.exception.status_code, 404)

    async def test_router_enrichment_channel_title_and_exists(self) -> None:
        router_mod = self.mods.routers_automations
        form = self.mods.AutomationForm(
            name="Briefing Canal",
            data=self.mods.AutomationData(
                prompt="Synthèse",
                model_id="echo-orchestrator",
                rrule="RRULE:FREQ=DAILY",
                target=self.mods.AutomationTarget(type="channel", channel_id=self.channel_id),
            ),
        )
        auto = await self.mods.Automations.insert(self.master.id, form, 1_700_000_000_000_000_000)

        title, exists = router_mod._resolve_target_chat_info(auto, {self.channel_id: "Canal Veille ECHO"})
        self.assertEqual(title, "Canal Veille ECHO")
        self.assertTrue(exists)

        enriched = await router_mod.enrich_automation(auto, db=None, tz="Europe/Paris")
        self.assertEqual(enriched.target_chat_title, "Canal Veille ECHO")
        self.assertTrue(enriched.target_chat_exists)

        req = Request({"type": "http", "method": "GET", "path": "/api/v1/automations/list", "headers": []})
        listed = await router_mod.get_automation_items(req, user=self.master, db=None)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0].target_chat_title, "Canal Veille ECHO")
        self.assertTrue(listed["items"][0].target_chat_exists)

        # Suppression du canal -> target_chat_exists = False
        self.store.delete_chat(self.channel_id)
        enriched_deleted = await router_mod.enrich_automation(auto, db=None, tz="Europe/Paris")
        self.assertIsNone(enriched_deleted.target_chat_title)
        self.assertFalse(enriched_deleted.target_chat_exists)

        listed_deleted = await router_mod.get_automation_items(req, user=self.master, db=None)
        self.assertIsNone(listed_deleted["items"][0].target_chat_title)
        self.assertFalse(listed_deleted["items"][0].target_chat_exists)

    async def test_chats_search_excludes_echo_channels(self) -> None:
        results = await self.mods.chats.Chats.get_chats_by_user_id_and_search_text(
            user_id=self.master.id,
            search_text="Veille",
        )
        returned_ids = [c.id for c in results]
        self.assertIn(self.private_chat_id, returned_ids)
        self.assertNotIn(self.channel_id, returned_ids)

    async def test_builtin_auto_promotes_echo_channel_target(self) -> None:
        import echo_host_store

        req = Request({"type": "http", "method": "POST", "path": "/tool", "headers": []})
        user_ctx = {"id": self.master.id}
        meta_ctx = {"model_id": "echo-orchestrator", "chat_id": self.private_chat_id}

        db_path = Path(self._tmp_dir.name) / "webui_auto_promote.db"
        now_sec = int(time.time())
        conn = sqlite3.connect(str(db_path))
        try:
            conn.executescript(
                """
                CREATE TABLE "user" (
                    id TEXT PRIMARY KEY,
                    email TEXT,
                    role TEXT,
                    name TEXT,
                    timezone TEXT,
                    settings TEXT,
                    last_active_at INTEGER,
                    updated_at INTEGER,
                    created_at INTEGER
                );
                CREATE TABLE folder (
                    id TEXT PRIMARY KEY,
                    parent_id TEXT,
                    user_id TEXT,
                    name TEXT,
                    created_at INTEGER,
                    updated_at INTEGER
                );
                CREATE TABLE config (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at INTEGER
                );
                CREATE TABLE access_grant (
                    id TEXT PRIMARY KEY,
                    resource_type TEXT,
                    resource_id TEXT,
                    principal_type TEXT,
                    principal_id TEXT,
                    permission TEXT,
                    created_at INTEGER
                );
                CREATE TABLE chat (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    title TEXT,
                    chat TEXT,
                    meta TEXT,
                    folder_id TEXT,
                    archived INTEGER DEFAULT 0,
                    pinned INTEGER DEFAULT 0,
                    created_at INTEGER,
                    updated_at INTEGER
                );
                CREATE TABLE automation (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    folder_id TEXT,
                    name TEXT NOT NULL,
                    data TEXT NOT NULL,
                    meta TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    last_run_at INTEGER,
                    next_run_at INTEGER,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE automation_run (
                    id TEXT PRIMARY KEY,
                    automation_id TEXT NOT NULL,
                    chat_id TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                'INSERT INTO "user" (id, email, role, name, last_active_at, updated_at, created_at) '
                "VALUES (?, 'master@example.com', 'admin', 'Master', ?, ?, ?)",
                (self.master.id, now_sec, now_sec, now_sec),
            )
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat, meta, created_at, updated_at) "
                "VALUES (?, ?, 'Private', '{}', '{}', ?, ?)",
                (self.private_chat_id, self.master.id, now_sec, now_sec),
            )
            conn.execute(
                "INSERT INTO chat (id, user_id, title, chat, meta, created_at, updated_at) "
                "VALUES (?, ?, 'Channel', '{}', ?, ?, ?)",
                (self.channel_id, self.master.id, json.dumps({"is_channel": True}), now_sec, now_sec),
            )
            conn.commit()
        finally:
            conn.close()

        with mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(db_path)}):
            # create_automation avec existing_chat sur un channel_id -> auto-promotion en channel
            created_raw = await echo_host_store.create_automation(
                name="Veille Auto",
                prompt="Analyse du matin",
                rrule="RRULE:FREQ=DAILY",
                folder_id="ignored-folder",
                target_type="existing_chat",
                target_chat_id=self.channel_id,
                __request__=req,
                __user__=user_ctx,
                __metadata__=meta_ctx,
            )
            created = json.loads(created_raw)
            self.assertNotIn("error", created, created_raw)
            created_row = await echo_host_store.HostAutomations.get_by_id(created["id"])
            self.assertIsNotNone(created_row)
            self.assertIsNone(created_row.folder_id)
            self.assertEqual(created_row.data["target"]["type"], "channel")
            self.assertEqual(created_row.data["target"]["channel_id"], self.channel_id)
            self.assertIsNone(created_row.data["target"].get("chat_id"))

            # create_automation avec persistent_chat sur le canal -> erreur propre
            bad_create_raw = await echo_host_store.create_automation(
                name="Bad Persistent",
                prompt="Test",
                rrule="RRULE:FREQ=DAILY",
                target_type="persistent_chat",
                target_chat_id=self.channel_id,
                __request__=req,
                __user__=user_ctx,
                __metadata__=meta_ctx,
            )
            self.assertIn("error", json.loads(bad_create_raw))

            # update_automation avec existing_chat vers le canal -> auto-promotion en channel
            priv_raw = await echo_host_store.create_automation(
                name="Auto Privée",
                prompt="Init",
                rrule="RRULE:FREQ=DAILY",
                model_id="echo-orchestrator",
                target_type="existing_chat",
                target_chat_id=self.private_chat_id,
                __request__=req,
                __user__=user_ctx,
                __metadata__=meta_ctx,
            )
            priv_auto = json.loads(priv_raw)
            self.assertNotIn("error", priv_auto, priv_raw)

            updated_raw = await echo_host_store.update_automation(
                automation_id=priv_auto["id"],
                target_type="existing_chat",
                target_chat_id=self.channel_id,
                __request__=req,
                __user__=user_ctx,
            )
            updated = json.loads(updated_raw)
            self.assertNotIn("error", updated, updated_raw)
            updated_row = await echo_host_store.HostAutomations.get_by_id(priv_auto["id"])
            self.assertIsNone(updated_row.folder_id)
            self.assertEqual(updated_row.data["target"]["type"], "channel")
            self.assertEqual(updated_row.data["target"]["channel_id"], self.channel_id)

            # update_automation avec persistent_chat sur le canal -> erreur propre
            bad_update_raw = await echo_host_store.update_automation(
                automation_id=priv_auto["id"],
                target_type="persistent_chat",
                target_chat_id=self.channel_id,
                __request__=req,
                __user__=user_ctx,
            )
            self.assertIn("error", json.loads(bad_update_raw))

    async def test_execute_and_drain_channel_automation_2a_end_to_end(self) -> None:
        svc = self.mods.channels_service
        utils_auto = self.mods.utils_automations

        captured_calls: List[Dict[str, Any]] = []

        async def _fake_chat_completion_handler(req: Request, form_data: Dict[str, Any], user: Any):
            ctx_snapshot = echo_channels.ECHO_CHANNEL_CONTEXT.get()
            captured_calls.append(
                {
                    "req": req,
                    "form_data": form_data,
                    "user": user,
                    "ctx": dict(ctx_snapshot) if ctx_snapshot else None,
                }
            )
            asst_id = form_data["id"]
            existing = await self.mods.chat_messages.ChatMessages.get_messages_map_by_message_ids(
                form_data["chat_id"], [asst_id]
            )
            asst_msg = dict(existing.get(asst_id) or {"id": asst_id, "role": "assistant"})
            asst_msg["content"] = "Rapport automatisé publié."
            asst_msg["done"] = True
            await self.mods.chat_messages.ChatMessages.upsert_message(
                asst_id, form_data["chat_id"], user.id, asst_msg
            )

        app = types.SimpleNamespace(
            state=types.SimpleNamespace(
                MODELS={"echo-orchestrator": {"id": "echo-orchestrator"}},
                redis=None,
                CHAT_COMPLETION_HANDLER=_fake_chat_completion_handler,
            )
        )

        form = self.mods.AutomationForm(
            name="Rapport Hebdo",
            data=self.mods.AutomationData(
                prompt="Publie le rapport du canal.",
                model_id="echo-orchestrator",
                rrule="RRULE:FREQ=DAILY",
                target=self.mods.AutomationTarget(type="channel", channel_id=self.channel_id),
            ),
        )
        auto = await self.mods.Automations.insert(self.master.id, form, 1_700_000_000_000_000_000)

        spawned_tasks: List[asyncio.Task] = []
        orig_create_task = asyncio.create_task

        def _capture_task(coro):
            t = orig_create_task(coro)
            spawned_tasks.append(t)
            return t

        with (
            mock.patch.object(svc, "_cancel_channel_debounce", wraps=svc._cancel_channel_debounce) as cancel_spy,
            mock.patch.object(svc, "_arm_channel_debounce") as arm_spy,
            mock.patch.object(svc, "_evaluate_echo0_sentinel") as sentinel_spy,
            mock.patch.object(svc, "_evaluate_partner_whisper") as whisper_spy,
        ):
            with mock.patch.object(utils_auto.asyncio, "create_task", side_effect=_capture_task):
                await utils_auto.execute_automation(app, auto)

            self.assertEqual(len(spawned_tasks), 1)
            runs_before = self.store.list_runs(auto.id)
            self.assertEqual(len(runs_before), 1)
            self.assertEqual(runs_before[0]["status"], "queued")
            self.assertEqual(runs_before[0]["chat_id"], self.channel_id)

            await spawned_tasks[0]

            # Vérification 2A : aucun debounce, sentinelle ou whisper partenaire déclenché
            cancel_spy.assert_called_once_with(self.channel_id)
            arm_spy.assert_not_called()
            sentinel_spy.assert_not_called()
            whisper_spy.assert_not_called()

        runs_after = self.store.list_runs(auto.id)
        self.assertEqual(runs_after[0]["status"], "success")
        self.assertEqual(len(captured_calls), 1)

        call = captured_calls[0]
        self.assertEqual(call["user"].id, self.master.id)
        self.assertIsNotNone(call["ctx"])
        self.assertEqual(call["ctx"]["role"], "echo_0")
        self.assertEqual(call["ctx"]["channel_id"], self.channel_id)
        self.assertEqual(call["form_data"]["automation_id"], auto.id)
        self.assertEqual(call["form_data"]["session_id"], f"automation:{auto.id}")
        self.assertEqual(call["req"].state.token.credentials, f"tok:{self.master.id}")

        user_msg = call["form_data"]["user_message"]
        self.assertEqual(user_msg["meta"]["source"], "automation")
        self.assertEqual(user_msg["meta"]["automation_id"], auto.id)
        self.assertEqual(user_msg["meta"]["automation_name"], auto.name)

        # Vérification suture silencieuse dans session.db du Maître
        sm = echo_state_manager.EchoStateManager(user_id=self.master.id, chat_id=self.channel_id)
        lineage = sm.get_shadow_branch_lineage(user_msg["id"])
        self.assertEqual(len(lineage), 1)
        self.assertEqual(lineage[0]["message_id"], user_msg["id"])
        self.assertIn("Publie le rapport du canal.", lineage[0]["full_parts_json"])
        ctx_json = sm.get_session_setting("channel_ctx_json")
        self.assertIsNotNone(ctx_json)
        self.assertEqual(json.loads(ctx_json)["role"], "echo_0")

        # Vérification pause automatique en cas de mismatch is_channel (chat privé ciblé en type='channel')
        mismatch_form = self.mods.AutomationForm(
            name="Mismatch",
            data=self.mods.AutomationData(
                prompt="Test",
                model_id="echo-orchestrator",
                rrule="RRULE:FREQ=DAILY",
                target=self.mods.AutomationTarget(type="channel", channel_id=self.private_chat_id),
            ),
        )
        mismatch_auto = await self.mods.Automations.insert(
            self.master.id, mismatch_form, 1_700_000_000_000_000_000
        )
        await self.mods.AutomationRuns.insert(mismatch_auto.id, "queued", chat_id=self.private_chat_id)
        await utils_auto.drain_queued_automations_for_chat(app, self.private_chat_id)
        paused_mismatch = await self.mods.Automations.get_by_id(mismatch_auto.id)
        self.assertFalse(paused_mismatch.is_active)
        self.assertEqual(self.store.list_runs(mismatch_auto.id)[0]["status"], "error")

        # Vérification pause automatique en cas de canal supprimé
        deleted_channel_id = str(uuid.uuid4())
        del_form = self.mods.AutomationForm(
            name="Deleted Channel",
            data=self.mods.AutomationData(
                prompt="Test",
                model_id="echo-orchestrator",
                rrule="RRULE:FREQ=DAILY",
                target=self.mods.AutomationTarget(type="channel", channel_id=deleted_channel_id),
            ),
        )
        del_auto = await self.mods.Automations.insert(self.master.id, del_form, 1_700_000_000_000_000_000)
        await self.mods.AutomationRuns.insert(del_auto.id, "queued", chat_id=deleted_channel_id)
        await utils_auto.drain_queued_automations_for_chat(app, deleted_channel_id)
        paused_del = await self.mods.Automations.get_by_id(del_auto.id)
        self.assertFalse(paused_del.is_active)
        self.assertEqual(self.store.list_runs(del_auto.id)[0]["status"], "error")


if __name__ == "__main__":
    unittest.main()
