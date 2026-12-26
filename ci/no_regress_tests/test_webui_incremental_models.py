# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Lot 2 : models/chat_messages.py, models/chats.py et bootstrap._ensure_chat_message_schema sur SQLite isolée."""

from __future__ import annotations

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
from types import SimpleNamespace
from unittest import mock

from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
LIBS_DIR = REPO_ROOT / "14-owui-libs"

_CHAT_JSON_COLS = {"chat", "meta", "variables", "tasks"}
_CHAT_BOOL_COLS = {"archived", "pinned"}
_MSG_JSON_COLS = {"content", "output", "files", "sources", "embeds", "meta", "status_history", "error", "usage", "data"}
_MSG_BOOL_COLS = {"done"}


def _decode_col(col_name: str, val: object, json_cols: set[str], bool_cols: set[str]) -> object:
    if val is None:
        return None
    if col_name in json_cols and isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    if col_name in bool_cols:
        return bool(val)
    return val


def _encode_col(col_name: str, val: object, json_cols: set[str], bool_cols: set[str]) -> object:
    if val is None:
        return None
    if col_name in json_cols:
        return json.dumps(val, ensure_ascii=False)
    if col_name in bool_cols:
        return 1 if bool(val) else 0
    return val


class _Col:
    def __init__(self, col_type: object = None, *args, **kwargs) -> None:
        self.key = ""
        self.name = ""
        self.table_name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self.key = name
        self.name = name
        self.table_name = getattr(owner, "__tablename__", owner.__name__.lower())

    def __eq__(self, other: object):  # type: ignore[override]
        return ("eq", self.table_name, self.name, other)

    def in_(self, values):
        return ("in", self.table_name, self.name, list(values))

    def is_(self, value):
        return ("is", self.table_name, self.name, value)

    def is_not(self, value):
        return ("is_not", self.table_name, self.name, value)

    def isnot(self, value):
        return ("is_not", self.table_name, self.name, value)

    def desc(self):
        return ("desc", self.name)

    def asc(self):
        return ("asc", self.name)

    def __getitem__(self, key):
        return _Col()

    def as_boolean(self):
        return self

    def as_string(self):
        return self


class _TableMeta:
    def __init__(self, name: str, columns: list[_Col]) -> None:
        self.name = name
        self.columns = columns


class _SqliteRow:
    def __init__(self, mapping: dict[str, object], ordered_vals: list[object] | None = None) -> None:
        self._mapping = mapping
        self._ordered = ordered_vals if ordered_vals is not None else list(mapping.values())

    def __getitem__(self, idx_or_key):
        if isinstance(idx_or_key, int):
            return self._ordered[idx_or_key]
        return self._mapping[idx_or_key]

    def __getattr__(self, name: str):
        if name in self._mapping:
            return self._mapping[name]
        raise AttributeError(name)


class _SelectStmt:
    def __init__(self, *targets) -> None:
        self.targets = list(targets)
        self.conds: list[object] = []
        self.filter_by_kwargs: dict[str, object] = {}

    def where(self, *conds):
        self.conds.extend(conds)
        return self

    def filter(self, *conds):
        self.conds.extend(conds)
        return self

    def filter_by(self, **kwargs):
        self.filter_by_kwargs.update(kwargs)
        return self

    def order_by(self, *args):
        return self

    def offset(self, *args):
        return self

    def limit(self, *args):
        return self

    def join(self, *args, **kwargs):
        return self

    def outerjoin(self, *args, **kwargs):
        return self


class _DeleteStmt:
    def __init__(self, target) -> None:
        self.target = target
        self.conds: list[object] = []
        self.filter_by_kwargs: dict[str, object] = {}

    def where(self, *conds):
        self.conds.extend(conds)
        return self

    def filter(self, *conds):
        self.conds.extend(conds)
        return self

    def filter_by(self, **kwargs):
        self.filter_by_kwargs.update(kwargs)
        return self


class _TextClause:
    def __init__(self, sql: str) -> None:
        self.sql = sql


class _ResultWrapper:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)

    def fetchall(self) -> list[object]:
        return self.all()

    def first(self) -> object | None:
        return self._rows[0] if self._rows else None

    def fetchone(self) -> object | None:
        return self.first()

    def one_or_none(self) -> object | None:
        return self._rows[0] if self._rows else None

    def scalar(self) -> object | None:
        if not self._rows:
            return None
        row = self._rows[0]
        if isinstance(row, _SqliteRow):
            return row[0]
        return row

    def scalar_one_or_none(self) -> object | None:
        return self.scalar()

    def scalars(self):
        return self

    def mappings(self):
        return self


def _eval_cond(cond: object, row: dict[str, object]) -> bool:
    if cond is None:
        return True
    if isinstance(cond, tuple):
        op = cond[0]
        if op == "eq":
            return row.get(cond[2]) == cond[3]
        if op == "in":
            return row.get(cond[2]) in cond[3]
        if op == "is":
            return row.get(cond[2]) is cond[3]
        if op == "is_not":
            return row.get(cond[2]) is not cond[3]
        if op == "and":
            return all(_eval_cond(c, row) for c in cond[1])
        if op == "or":
            return any(_eval_cond(c, row) for c in cond[1])
    return True


class _SqliteAsyncSession:
    """Session async minimale adossée à sqlite3 pour Chat et ChatMessage."""

    def __init__(self, conn: sqlite3.Connection, chat_cls: type, msg_cls: type) -> None:
        self._conn = conn
        self._chat_cls = chat_cls
        self._msg_cls = msg_cls
        self._pending_add: list[object] = []
        self._tracked: list[tuple[object, dict[str, object]]] = []
        self.get_calls: dict[str, int] = {"chat": 0, "chat_message": 0}
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def _model_table_meta(self, cls_or_tbl) -> tuple[str, set[str], set[str], type]:
        if cls_or_tbl is self._msg_cls or cls_or_tbl is self._msg_cls.__table__:
            return "chat_message", _MSG_JSON_COLS, _MSG_BOOL_COLS, self._msg_cls
        return "chat", _CHAT_JSON_COLS, _CHAT_BOOL_COLS, self._chat_cls

    def _row_to_dict(self, table: str, raw_row: sqlite3.Row, json_cols: set[str], bool_cols: set[str]) -> dict[str, object]:
        return {
            key: _decode_col(key, raw_row[key], json_cols, bool_cols)
            for key in raw_row.keys()
        }

    def _row_to_orm(self, cls: type, data: dict[str, object]) -> object:
        obj = cls(**data)
        self._tracked.append((obj, dict(data)))
        return obj

    def _flush_orm(self) -> None:
        for obj in self._pending_add:
            table, json_cols, bool_cols, _cls = self._model_table_meta(type(obj))
            cols = [c.key for c in type(obj).__table__.columns]
            vals = [_encode_col(c, getattr(obj, c, None), json_cols, bool_cols) for c in cols]
            placeholders = ", ".join("?" for _ in cols)
            self._conn.execute(
                f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                vals,
            )
            self._tracked.append((obj, {c: getattr(obj, c, None) for c in cols}))
        self._pending_add.clear()

        for obj, snapshot in self._tracked:
            table, json_cols, bool_cols, _cls = self._model_table_meta(type(obj))
            cols = [c.key for c in type(obj).__table__.columns if c.key != "id"]
            updates = {}
            for c in cols:
                cur = getattr(obj, c, None)
                if cur != snapshot.get(c):
                    updates[c] = _encode_col(c, cur, json_cols, bool_cols)
                    snapshot[c] = cur
            if updates:
                set_sql = ", ".join(f"{k} = ?" for k in updates)
                self._conn.execute(
                    f"UPDATE {table} SET {set_sql} WHERE id = ?",
                    [*updates.values(), getattr(obj, "id")],
                )

    def add(self, obj: object) -> None:
        self._pending_add.append(obj)

    def add_all(self, objs) -> None:
        for obj in objs:
            self._pending_add.append(obj)

    async def flush(self) -> None:
        self._flush_orm()

    async def commit(self) -> None:
        self._flush_orm()
        self._conn.commit()

    async def get(self, cls: type, pk: str, with_for_update: bool = False):
        self._flush_orm()
        table, json_cols, bool_cols, model_cls = self._model_table_meta(cls)
        self.get_calls[table] = self.get_calls.get(table, 0) + 1
        prev = self._conn.row_factory
        self._conn.row_factory = sqlite3.Row
        try:
            raw = self._conn.execute(f"SELECT * FROM {table} WHERE id = ?", (pk,)).fetchone()
        finally:
            self._conn.row_factory = prev
        if raw is None:
            return None
        return self._row_to_orm(model_cls, self._row_to_dict(table, raw, json_cols, bool_cols))

    async def scalar(self, stmt):
        res = await self.execute(stmt)
        return res.scalar()

    async def execute(self, stmt):
        self._flush_orm()
        if isinstance(stmt, _TextClause):
            sql = stmt.sql.strip()
            if sql.upper().startswith("BEGIN"):
                return _ResultWrapper([])
            cur = self._conn.execute(sql)
            rows = cur.fetchall()
            return _ResultWrapper([_SqliteRow({}, list(r)) if isinstance(r, tuple) else r for r in rows])

        if isinstance(stmt, _DeleteStmt):
            table, json_cols, bool_cols, _cls = self._model_table_meta(stmt.target)
            prev = self._conn.row_factory
            self._conn.row_factory = sqlite3.Row
            try:
                raw_rows = self._conn.execute(f"SELECT * FROM {table}").fetchall()
            finally:
                self._conn.row_factory = prev
            conds = list(stmt.conds) + [("eq", table, k, v) for k, v in stmt.filter_by_kwargs.items()]
            to_del = []
            for raw in raw_rows:
                d = self._row_to_dict(table, raw, json_cols, bool_cols)
                if all(_eval_cond(c, d) for c in conds):
                    to_del.append((d["id"],))
            if to_del:
                self._conn.executemany(f"DELETE FROM {table} WHERE id = ?", to_del)
            return _ResultWrapper([])

        if isinstance(stmt, _SelectStmt):
            first_target = stmt.targets[0]
            if isinstance(first_target, _Col):
                table = first_target.table_name
                json_cols = _MSG_JSON_COLS if table == "chat_message" else _CHAT_JSON_COLS
                bool_cols = _MSG_BOOL_COLS if table == "chat_message" else _CHAT_BOOL_COLS
                model_cls = self._msg_cls if table == "chat_message" else self._chat_cls
            else:
                table, json_cols, bool_cols, model_cls = self._model_table_meta(first_target)

            prev = self._conn.row_factory
            self._conn.row_factory = sqlite3.Row
            try:
                raw_rows = self._conn.execute(f"SELECT * FROM {table}").fetchall()
            finally:
                self._conn.row_factory = prev
            conds = list(stmt.conds) + [("eq", table, k, v) for k, v in stmt.filter_by_kwargs.items()]
            matched_dicts = [
                d
                for raw in raw_rows
                for d in [self._row_to_dict(table, raw, json_cols, bool_cols)]
                if all(_eval_cond(c, d) for c in conds)
            ]

            if len(stmt.targets) == 1 and stmt.targets[0] is model_cls:
                return _ResultWrapper([self._row_to_orm(model_cls, d) for d in matched_dicts])
            if len(stmt.targets) == 1 and stmt.targets[0] is model_cls.__table__:
                return _ResultWrapper([_SqliteRow(d) for d in matched_dicts])

            proj_rows = []
            for d in matched_dicts:
                mapping = {}
                ordered = []
                for col in stmt.targets:
                    key = getattr(col, "name", "")
                    val = d.get(key)
                    mapping[key] = val
                    ordered.append(val)
                proj_rows.append(_SqliteRow(mapping, ordered))
            return _ResultWrapper(proj_rows)

        return _ResultWrapper([])


def _build_env_and_load(conn: sqlite3.Connection):
    """Installe un shim SQLAlchemy adossé à sqlite3 et charge les vrais modules ECHO/OWUI."""

    class _BaseMeta(type):
        def __new__(mcs, name, bases, namespace):
            cls = super().__new__(mcs, name, bases, namespace)
            if name != "Base":
                cols = [v for v in namespace.values() if isinstance(v, _Col)]
                cls.__table__ = _TableMeta(namespace.get("__tablename__", name.lower()), cols)
            return cls

    class _Base(metaclass=_BaseMeta):
        def __init__(self, **kwargs) -> None:
            tbl = getattr(self.__class__, "__table__", None)
            if tbl is not None:
                for col in tbl.columns:
                    setattr(self, col.key, kwargs.get(col.key))
            for k, v in kwargs.items():
                setattr(self, k, v)

    sa_mod = types.ModuleType("sqlalchemy")
    for sym in ("JSON", "BigInteger", "Boolean", "Float", "Integer", "String", "Text", "Row", "ColumnElement"):
        setattr(sa_mod, sym, object)
    sa_mod.Column = _Col
    sa_mod.ForeignKey = lambda *a, **kw: None
    sa_mod.Index = lambda *a, **kw: None
    sa_mod.UniqueConstraint = lambda *a, **kw: None
    sa_mod.and_ = lambda *a: ("and", a)
    sa_mod.or_ = lambda *a: ("or", a)
    sa_mod.case = lambda *a, **kw: ("case", a)
    sa_mod.cast = lambda *a, **kw: ("cast", a)
    sa_mod.distinct = lambda *a: ("distinct", a)
    sa_mod.func = SimpleNamespace(
        count=lambda *a: None,
        coalesce=lambda *a: None,
        max=lambda *a: None,
        sum=lambda *a: None,
        min=lambda *a: None,
    )
    sa_mod.literal = lambda *a: None
    sa_mod.select = lambda *a: _SelectStmt(*a)
    sa_mod.delete = lambda target: _DeleteStmt(target)
    sa_mod.update = lambda *a: _SelectStmt(*a)
    sa_mod.text = lambda s: _TextClause(s)
    sa_mod.exists = lambda *a, **kw: ("exists", a)

    sa_ext = types.ModuleType("sqlalchemy.ext")
    sa_asyncio = types.ModuleType("sqlalchemy.ext.asyncio")
    sa_asyncio.AsyncSession = object
    sa_orm = types.ModuleType("sqlalchemy.orm")
    sa_orm_attrs = types.ModuleType("sqlalchemy.orm.attributes")
    sa_orm_attrs.flag_modified = lambda *a, **kw: None
    sa_sql = types.ModuleType("sqlalchemy.sql")
    sa_sql.case = sa_mod.case
    sa_sql.exists = sa_mod.exists
    sa_sql_expr = types.ModuleType("sqlalchemy.sql.expression")
    sa_sql_expr.bindparam = lambda *a, **kw: None

    owui_pkg = types.ModuleType("open_webui")
    owui_pkg.__path__ = [str(BACKEND_DIR / "open_webui")]
    env_stub = types.ModuleType("open_webui.env")
    env_stub.ENABLE_ADMIN_CHAT_ACCESS = False
    owui_config_stub = types.ModuleType("open_webui.config")
    owui_constants_stub = types.ModuleType("open_webui.constants")
    owui_constants_stub.ERROR_MESSAGES = SimpleNamespace(ACCESS_PROHIBITED="Access prohibited")

    session_holder: dict[str, object] = {"chat_cls": None, "msg_cls": None, "last_sessions": []}

    @asynccontextmanager
    async def _get_async_db_context(db=None):
        if db is not None:
            yield db
            return
        sess = _SqliteAsyncSession(conn, session_holder["chat_cls"], session_holder["msg_cls"])
        session_holder["last_sessions"].append(sess)
        yield sess

    @asynccontextmanager
    async def _get_async_db():
        sess = _SqliteAsyncSession(conn, session_holder["chat_cls"], session_holder["msg_cls"])
        session_holder["last_sessions"].append(sess)
        yield sess

    @asynccontextmanager
    async def _engine_begin():
        sess = _SqliteAsyncSession(conn, session_holder["chat_cls"], session_holder["msg_cls"])
        yield sess
        conn.commit()

    async_engine = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), begin=_engine_begin)

    internal_pkg = types.ModuleType("open_webui.internal")
    db_stub = types.ModuleType("open_webui.internal.db")
    db_stub.Base = _Base
    db_stub.JSONField = object
    db_stub.async_engine = async_engine
    db_stub.get_async_db = _get_async_db
    db_stub.get_async_db_context = _get_async_db_context

    utils_pkg = types.ModuleType("open_webui.utils")
    utils_pkg.__path__ = [str(BACKEND_DIR / "open_webui" / "utils")]
    misc_stub = types.ModuleType("open_webui.utils.misc")
    misc_stub.get_output_text = lambda out: ""
    misc_stub.sanitize_data_for_db = lambda d: d
    misc_stub.sanitize_text_for_db = lambda s: s
    response_stub = types.ModuleType("open_webui.utils.response")
    response_stub.normalize_usage = lambda u: dict(u) if isinstance(u, dict) else {}
    auth_stub = types.ModuleType("open_webui.utils.auth")
    auth_stub.get_password_hash = mock.AsyncMock(return_value="hash")
    access_control_stub = types.ModuleType("open_webui.utils.access_control")
    access_control_stub.get_permissions = mock.AsyncMock(
        return_value={"chat": {"create": True, "edit": True, "delete": True}}
    )
    access_control_stub.has_permission = mock.AsyncMock(return_value=True)
    tools_stub = types.ModuleType("open_webui.utils.tools")
    tools_stub.get_tool_specs = lambda *a: []

    models_pkg = types.ModuleType("open_webui.models")
    models_pkg.__path__ = [str(BACKEND_DIR / "open_webui" / "models")]
    chat_views_stub = types.ModuleType("open_webui.models.chat_views")
    chat_views_stub.ChatViewState = _Base
    notif_stub = types.ModuleType("open_webui.models.notifications")
    notif_stub.emit_changes = mock.AsyncMock()
    comments_stub = types.ModuleType("open_webui.models.comments")
    comments_stub.delete_resource_comments = mock.AsyncMock(return_value=set())
    grants_stub = types.ModuleType("open_webui.models.access_grants")
    grants_stub.AccessGrants = SimpleNamespace(has_access=mock.AsyncMock(return_value=False), set_access_grants=mock.AsyncMock())
    auto_stub = types.ModuleType("open_webui.models.automations")
    auto_stub.AutomationRun = _Base
    folders_stub = types.ModuleType("open_webui.models.folders")
    folders_stub.Folders = SimpleNamespace()
    tags_stub = types.ModuleType("open_webui.models.tags")
    tags_stub.Tag = _Base
    tags_stub.TagModel = object
    tags_stub.Tags = SimpleNamespace()
    auths_stub = types.ModuleType("open_webui.models.auths")
    auths_stub.Auths = SimpleNamespace()
    config_stub = types.ModuleType("open_webui.models.config")
    config_stub.Config = SimpleNamespace(get=mock.AsyncMock(return_value={}))
    funcs_stub = types.ModuleType("open_webui.models.functions")
    funcs_stub.FunctionForm = object
    funcs_stub.FunctionMeta = object
    funcs_stub.Functions = SimpleNamespace()
    models_stub = types.ModuleType("open_webui.models.models")
    models_stub.ModelMeta = object
    models_stub.ModelModel = object
    models_stub.ModelParams = object
    models_stub.Models = SimpleNamespace()
    tools_m_stub = types.ModuleType("open_webui.models.tools")
    tools_m_stub.ToolForm = object
    tools_m_stub.ToolMeta = object
    tools_m_stub.Tools = SimpleNamespace()
    users_stub = types.ModuleType("open_webui.models.users")
    users_stub.Users = SimpleNamespace(
        get_user_by_id=mock.AsyncMock(return_value=SimpleNamespace(id="u1", role="user", name="U1"))
    )

    echo_pkg = types.ModuleType("open_webui.echo")
    echo_pkg.__path__ = [str(BACKEND_DIR / "open_webui" / "echo")]
    id_bridge_stub = types.ModuleType("open_webui.echo.identity_bridge")
    id_bridge_stub.ensure_user_default_avatar = mock.AsyncMock()
    id_bridge_stub.get_default_user_avatar_data_uri = lambda **kw: ""
    runtime_stub = types.ModuleType("open_webui.echo.runtime")
    runtime_stub.FUNCTION_SUBDIRS = {}
    runtime_stub.TOOLS_SUBDIR = "tools"
    runtime_stub.ensure_echo_sys_path = lambda: None
    runtime_stub.get_echo_plugin_root = lambda: Path("/nonexistent")
    runtime_stub.load_echo_function_from_disk = mock.AsyncMock()
    runtime_stub.load_echo_tool_from_disk = mock.AsyncMock()

    stubs = {
        "sqlalchemy": sa_mod,
        "sqlalchemy.ext": sa_ext,
        "sqlalchemy.ext.asyncio": sa_asyncio,
        "sqlalchemy.orm": sa_orm,
        "sqlalchemy.orm.attributes": sa_orm_attrs,
        "sqlalchemy.sql": sa_sql,
        "sqlalchemy.sql.expression": sa_sql_expr,
        "open_webui": owui_pkg,
        "open_webui.env": env_stub,
        "open_webui.config": owui_config_stub,
        "open_webui.constants": owui_constants_stub,
        "open_webui.internal": internal_pkg,
        "open_webui.internal.db": db_stub,
        "open_webui.utils": utils_pkg,
        "open_webui.utils.misc": misc_stub,
        "open_webui.utils.response": response_stub,
        "open_webui.utils.auth": auth_stub,
        "open_webui.utils.access_control": access_control_stub,
        "open_webui.utils.tools": tools_stub,
        "open_webui.models": models_pkg,
        "open_webui.models.chat_views": chat_views_stub,
        "open_webui.models.notifications": notif_stub,
        "open_webui.models.comments": comments_stub,
        "open_webui.models.access_grants": grants_stub,
        "open_webui.models.automations": auto_stub,
        "open_webui.models.folders": folders_stub,
        "open_webui.models.tags": tags_stub,
        "open_webui.models.auths": auths_stub,
        "open_webui.models.config": config_stub,
        "open_webui.models.functions": funcs_stub,
        "open_webui.models.models": models_stub,
        "open_webui.models.tools": tools_m_stub,
        "open_webui.models.users": users_stub,
        "open_webui.echo": echo_pkg,
        "open_webui.echo.identity_bridge": id_bridge_stub,
        "open_webui.echo.runtime": runtime_stub,
    }
    sys.modules.update(stubs)
    if str(LIBS_DIR) not in sys.path:
        sys.path.insert(0, str(LIBS_DIR))

    def _exec(mod_name: str, file_path: Path):
        spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    _exec("open_webui.utils.session_records", BACKEND_DIR / "open_webui" / "utils" / "session_records.py")
    _exec("open_webui.echo.chat_windowing", BACKEND_DIR / "open_webui" / "echo" / "chat_windowing.py")
    cm_mod = _exec("open_webui.models.chat_messages", BACKEND_DIR / "open_webui" / "models" / "chat_messages.py")
    chats_mod = _exec("open_webui.models.chats", BACKEND_DIR / "open_webui" / "models" / "chats.py")
    boot_mod = _exec("open_webui.echo.bootstrap", BACKEND_DIR / "open_webui" / "echo" / "bootstrap.py")

    session_holder["chat_cls"] = chats_mod.Chat
    session_holder["msg_cls"] = cm_mod.ChatMessage
    return cm_mod, chats_mod, boot_mod, session_holder


def _init_sqlite_tables(conn: sqlite3.Connection, include_data: bool = True) -> None:
    conn.execute(
        "CREATE TABLE chat ("
        "id TEXT PRIMARY KEY, user_id TEXT, title TEXT, chat JSON, "
        "created_at INTEGER, updated_at INTEGER, share_id TEXT, "
        "archived BOOLEAN, pinned BOOLEAN, meta JSON, variables JSON, "
        "folder_id TEXT, tasks JSON, summary TEXT, current_message_id TEXT, "
        "last_read_at INTEGER, timer_at INTEGER)"
    )
    data_col = ", data JSON" if include_data else ""
    conn.execute(
        "CREATE TABLE chat_message ("
        "id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, user_id TEXT, role TEXT NOT NULL, "
        "parent_id TEXT, content JSON, output JSON, model_id TEXT, files JSON, "
        "sources JSON, embeds JSON, meta JSON, done BOOLEAN, status_history JSON, "
        f"error JSON, usage JSON, context_summary TEXT{data_col}, "
        "created_at INTEGER, updated_at INTEGER)"
    )
    conn.commit()


class TestWebuiIncrementalModels(unittest.TestCase):
    """Tests d'intégration SQLite isolée des modèles incrémentaux ChatMessages, Chats et Bootstrap."""

    def setUp(self) -> None:
        self._guard = ModuleIsolationGuard()
        self._guard.snapshot()
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "webui.db"
        self._env_patch = mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(self.db_path)})
        self._env_patch.start()
        self.conn = sqlite3.connect(str(self.db_path))
        _init_sqlite_tables(self.conn, include_data=True)
        self.cm_mod, self.chats_mod, self.boot_mod, self.session_holder = _build_env_and_load(self.conn)

    def tearDown(self) -> None:
        try:
            self.conn.close()
        finally:
            self._env_patch.stop()
            self._tmp.cleanup()
            self._guard.restore()

    def test_chat_message_model_done_none_normalizes_to_true(self) -> None:
        base = {
            "id": "c1-m1",
            "chat_id": "c1",
            "user_id": "u1",
            "role": "user",
            "created_at": 100,
            "updated_at": 100,
        }
        self.assertTrue(self.cm_mod.ChatMessageModel(**base, done=None).done)
        self.assertTrue(self.cm_mod.ChatMessageModel(**base, done=True).done)
        self.assertFalse(self.cm_mod.ChatMessageModel(**base, done=False).done)

    def test_insert_new_chat_without_history_and_preserve_usage_output_error(self) -> None:
        async def _scenario():
            form = self.chats_mod.ChatForm(
                chat={
                    "title": "Mon Chat",
                    "history": {
                        "currentId": "m2",
                        "messages": {
                            "m1": {
                                "id": "m1",
                                "role": "user",
                                "parentId": None,
                                "childrenIds": ["m2"],
                                "content": "Salut",
                                "timestamp": 1710000000,
                            },
                            "m2": {
                                "id": "m2",
                                "role": "assistant",
                                "parentId": "m1",
                                "childrenIds": [],
                                "content": "Réponse",
                                "model": "echo-athena",
                                "modelName": "Athena",
                                "done": True,
                                "output": [{"type": "text", "text": "Out"}],
                                "usage": {"input_tokens": 10, "output_tokens": 5},
                                "error": {"message": "warn"},
                                "annotation": {"rating": 1},
                                "timestamp": 1710000005,
                            },
                        },
                    },
                }
            )
            created = await self.chats_mod.Chats.insert_new_chat("c1", "u1", form)
            self.assertIsNotNone(created)
            self.assertIn("history", created.chat)
            self.assertEqual(created.chat["history"]["currentId"], "m2")

            # En BDD, chat.chat ne doit contenir ni history ni messages
            raw_blob = json.loads(self.conn.execute("SELECT chat FROM chat WHERE id='c1'").fetchone()[0])
            self.assertNotIn("history", raw_blob)
            self.assertNotIn("messages", raw_blob)

            # Upsert partiel sans usage/output/error -> préservation #35009
            await self.cm_mod.ChatMessages.upsert_message(
                "m2",
                "c1",
                "u1",
                {"id": "m2", "role": "assistant", "parentId": "m1", "content": "Réponse éditée", "annotation": {"rating": 1}},
            )
            row = self.conn.execute("SELECT content, output, usage, error, data FROM chat_message WHERE id='c1-m2'").fetchone()
            self.assertEqual(json.loads(row[0]), "Réponse éditée")
            self.assertEqual(json.loads(row[1]), [{"type": "text", "text": "Out"}])
            self.assertEqual(json.loads(row[2])["input_tokens"], 10)
            self.assertEqual(json.loads(row[3]), {"message": "warn"})
            self.assertEqual(json.loads(row[4])["annotation"], {"rating": 1})

            # get_chat_metadata_by_id projette les colonnes attendues sans messages
            meta_row = await self.chats_mod.Chats.get_chat_metadata_by_id("c1")
            self.assertIsNotNone(meta_row)
            self.assertEqual(meta_row.id, "c1")
            self.assertEqual(meta_row.current_message_id, "m2")
            self.assertNotIn("history", meta_row.chat)

        asyncio.run(_scenario())

    def test_update_chat_by_id_lazy_windowing_and_upsert_guards(self) -> None:
        async def _scenario():
            heavy_details = "<details><summary>Outil</summary>" + ("x" * 700) + "</details>"
            form = self.chats_mod.ChatForm(
                chat={
                    "title": "Lazy Chat",
                    "history": {
                        "currentId": "m2",
                        "messages": {
                            "m1": {
                                "id": "m1",
                                "role": "user",
                                "parentId": None,
                                "childrenIds": ["m2"],
                                "content": "Q1",
                                "timestamp": 1710000000,
                            },
                            "m2": {
                                "id": "m2",
                                "role": "assistant",
                                "parentId": "m1",
                                "childrenIds": [],
                                "content": f"{heavy_details}\nFinal",
                                "output": [{"type": "function_call", "call_id": "c1", "name": "read", "arguments": "{}"}],
                                "done": True,
                                "timestamp": 1710000010,
                            },
                        },
                    },
                }
            )
            await self.chats_mod.Chats.insert_new_chat("c_lazy", "u1", form)

            # Sauvegarde entrante allégée (_echoLazyDetails=True) : ne doit pas écraser les détails lourds
            updated = await self.chats_mod.Chats.update_chat_by_id(
                "c_lazy",
                {
                    "title": "Lazy Chat Maj",
                    "history": {
                        "currentId": "m2",
                        "messages": {
                            "m1": {"id": "m1", "role": "user", "parentId": None, "childrenIds": ["m2"], "content": "Q1"},
                            "m2": {
                                "id": "m2",
                                "role": "assistant",
                                "parentId": "m1",
                                "childrenIds": [],
                                "content": "Final",
                                "_echoLazyDetails": True,
                            },
                        },
                    },
                },
            )
            self.assertIsNotNone(updated)
            raw_lazy_blob = json.loads(self.conn.execute("SELECT chat FROM chat WHERE id='c_lazy'").fetchone()[0])
            self.assertNotIn("history", raw_lazy_blob)
            reloaded = await self.chats_mod.Chats.get_chat_by_id("c_lazy")
            self.assertIsNotNone(reloaded)
            m2_after = reloaded.chat["history"]["messages"]["m2"]
            self.assertIn(heavy_details, m2_after["content"])
            self.assertFalse(m2_after.get("_echoLazyDetails", False))

            # Anti-résurrection create_if_missing=False
            res_missing = await self.chats_mod.Chats.upsert_message_to_chat_by_id_and_message_id(
                "c_lazy", "m_ghost", {"role": "assistant", "content": "ghost"}, create_if_missing=False
            )
            self.assertIsNone(res_missing)
            self.assertIsNone(
                self.conn.execute("SELECT 1 FROM chat_message WHERE id='c_lazy-m_ghost'").fetchone()
            )

            # Création valide create_if_missing=True avec parent existant
            res_created = await self.chats_mod.Chats.upsert_message_to_chat_by_id_and_message_id(
                "c_lazy",
                "m3",
                {"role": "user", "parentId": "m2", "content": "Suite"},
                create_if_missing=True,
            )
            self.assertIsNotNone(res_created)
            reloaded_after_create = await self.chats_mod.Chats.get_chat_by_id("c_lazy")
            self.assertIsNotNone(reloaded_after_create)
            self.assertIn("m3", reloaded_after_create.chat["history"]["messages"])

            # touch=False doit utiliser _sqlite_message_tx() sans charger/verrouiller la ligne Chat
            self.session_holder["last_sessions"].clear()
            await self.chats_mod.Chats.upsert_message_to_chat_by_id_and_message_id(
                "c_lazy",
                "m3",
                {"role": "user", "parentId": "m2", "content": "Suite stream"},
                touch=False,
            )
            total_chat_gets = sum(s.get_calls.get("chat", 0) for s in self.session_holder["last_sessions"])
            self.assertEqual(total_chat_gets, 0)
            row_m3 = self.conn.execute("SELECT content FROM chat_message WHERE id='c_lazy-m3'").fetchone()
            self.assertEqual(json.loads(row_m3[0]), "Suite stream")

        asyncio.run(_scenario())

    def test_bootstrap_ensure_chat_message_schema_adds_data_column(self) -> None:
        # Recrée chat_message sans colonne `data`
        self.conn.execute("DROP TABLE chat_message")
        self.conn.commit()
        self.conn.execute(
            "CREATE TABLE chat_message ("
            "id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, user_id TEXT, role TEXT NOT NULL, "
            "parent_id TEXT, content JSON, created_at INTEGER, updated_at INTEGER)"
        )
        self.conn.commit()

        cols_before = {r[1] for r in self.conn.execute("PRAGMA table_info(chat_message)").fetchall()}
        self.assertNotIn("data", cols_before)

        added = asyncio.run(self.boot_mod._ensure_chat_message_schema())
        self.assertTrue(added)

        cols_after = {r[1] for r in self.conn.execute("PRAGMA table_info(chat_message)").fetchall()}
        self.assertIn("data", cols_after)

        # Idempotence au second appel
        added_again = asyncio.run(self.boot_mod._ensure_chat_message_schema())
        self.assertFalse(added_again)


if __name__ == "__main__":
    unittest.main()
