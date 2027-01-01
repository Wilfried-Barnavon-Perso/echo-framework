# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Helpers SSOT de chargement isolé et stubs partagés pour ci/no_regress_tests/."""

from __future__ import annotations

import contextlib
import importlib.util
import os
import secrets
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Mapping
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"


def build_sqlalchemy_stubs(*, force: bool = False) -> dict[str, types.ModuleType]:
    """Construit des stubs légers sqlalchemy lorsque le paquet est absent (ou si force=True)."""
    if not force and importlib.util.find_spec("sqlalchemy") is not None:
        return {}

    _noop = lambda *args, **kwargs: None  # noqa: E731
    sa_mod = types.ModuleType("sqlalchemy")
    for _name in (
        "JSON",
        "BigInteger",
        "Boolean",
        "Column",
        "Date",
        "String",
        "Text",
        "case",
        "cast",
        "delete",
        "exists",
        "func",
        "or_",
        "select",
        "update",
    ):
        setattr(sa_mod, _name, _noop)

    sa_exc = types.ModuleType("sqlalchemy.exc")
    sa_exc.IntegrityError = Exception

    sa_ext = types.ModuleType("sqlalchemy.ext")
    sa_asyncio = types.ModuleType("sqlalchemy.ext.asyncio")
    sa_asyncio.AsyncSession = type("AsyncSession", (), {})

    sa_orm = types.ModuleType("sqlalchemy.orm")
    sa_orm.declarative_base = lambda: type("Base", (), {})

    return {
        "sqlalchemy": sa_mod,
        "sqlalchemy.exc": sa_exc,
        "sqlalchemy.ext": sa_ext,
        "sqlalchemy.ext.asyncio": sa_asyncio,
        "sqlalchemy.orm": sa_orm,
    }


def load_module_with_stubs(
    mod_name: str,
    file_path: Path,
    stubs: Mapping[str, Any],
    *,
    include_sqlalchemy_stubs: bool = True,
) -> types.ModuleType:
    """Charge file_path sous mod_name en isolant temporairement stubs dans sys.modules."""
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    merged: dict[str, Any] = (
        {**build_sqlalchemy_stubs(), **stubs} if include_sqlalchemy_stubs else dict(stubs)
    )
    saved: dict[str, Any] = {}
    missing: list[str] = []
    for name, stub in merged.items():
        if name in sys.modules:
            saved[name] = sys.modules[name]
        else:
            missing.append(name)
        sys.modules[name] = stub

    try:
        spec = importlib.util.spec_from_file_location(mod_name, file_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    finally:
        for name in missing:
            sys.modules.pop(name, None)
        for name, orig in saved.items():
            sys.modules[name] = orig


def load_telemetry_router(
    mod_name: str = "echo_telemetry_router_under_test",
    *,
    router_path: Path | None = None,
    restore_sys_path: bool = False,
    return_user_dep: bool = False,
) -> Any:
    """Charge un routeur ECHO (par défaut telemetry.py) avec stubs echo_server isolés via patch.dict."""
    target_path = router_path or (BACKEND_DIR / "echo_server" / "echo" / "routers" / "telemetry.py")
    pkg_es = types.ModuleType("echo_server")
    pkg_es.__path__ = []  # type: ignore[attr-defined]
    pkg_echo = types.ModuleType("echo_server.echo")
    pkg_echo.__path__ = []  # type: ignore[attr-defined]
    mod_http = types.ModuleType("echo_server.echo.http_utils")
    mod_runtime = types.ModuleType("echo_server.echo.runtime")

    mod_http.get_echo_verified_user = lambda: None
    mod_http.resolve_api_lang = lambda request=None, user=None: "fr"

    def _ensure_echo_sys_path() -> None:
        libs_str = str(LIBS_DIR)
        if LIBS_DIR.is_dir() and libs_str not in sys.path:
            sys.path.insert(0, libs_str)

    mod_runtime.ensure_echo_sys_path = _ensure_echo_sys_path

    stubs = {
        "echo_server": pkg_es,
        "echo_server.echo": pkg_echo,
        "echo_server.echo.http_utils": mod_http,
        "echo_server.echo.runtime": mod_runtime,
    }
    orig_path = list(sys.path)
    try:
        with mock.patch.dict(sys.modules, stubs):
            spec = importlib.util.spec_from_file_location(mod_name, str(target_path))
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Impossible de charger {target_path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if return_user_dep:
                return module, mod_http.get_echo_verified_user
            return module
    finally:
        if restore_sys_path:
            sys.path[:] = orig_path


def load_chat_views_module(mod_name: str = "echo_test_chat_views") -> types.ModuleType:
    """Expose un proxy léger compat V7 sur echo_host_store.HostChatViews + schémas Pydantic stricts."""
    from typing import Any, Literal, Optional
    from pydantic import BaseModel, ConfigDict, model_validator

    libs_str = str(LIBS_DIR)
    if libs_str not in sys.path:
        sys.path.insert(0, libs_str)
    import echo_host_store

    class _PanelTab(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        id: str
        kind: Literal[
            "chat",
            "preview",
            "voice",
            "terminal",
            "echo-codex",
            "echo-browser",
            "echo-cognition",
            "echo-canvas",
            "echo-desktop",
            "echo-side-chat",
            "echo-sftp",
        ]
        label: str = ""
        chatId: Optional[str] = None
        sideChatId: Optional[str] = None
        desktopDeviceId: Optional[str] = None
        terminalId: Optional[str] = None
        terminalMode: Optional[Literal["local", "ssh", "windows"]] = None
        terminalAccountId: Optional[str] = None
        terminalDeviceId: Optional[str] = None
        terminalTarget: Optional[str] = None
        agentLocked: Optional[bool] = None

    class _PanelGroup(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        id: str
        tabIds: list[str]
        activeId: str

    class _Panels(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        tabs: list[_PanelTab]
        activeId: str
        history: list[str]
        groups: list[_PanelGroup]
        activeGroupId: str
        layout: dict[str, Any]

    class _ChatViewState(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        schemaVersion: int
        selectedTerminalId: Optional[str] = None
        panels: _Panels

        @model_validator(mode="after")
        def _validate_via_host_store(self) -> "_ChatViewState":
            echo_host_store.validate_chat_view_state(self.model_dump())
            return self

    class _ChatViewStateForm(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        state: _ChatViewState

    mod = types.ModuleType(mod_name)
    mod.HostChatViews = echo_host_store.HostChatViews
    mod.validate_chat_view_state = echo_host_store.validate_chat_view_state
    mod.PanelTab = _PanelTab
    mod.ChatViewStateForm = _ChatViewStateForm
    return mod


def load_terminals_router_module(
    mod_name: str = "echo_test_terminals_router",
    *,
    api_lang: str | None = None,
) -> types.ModuleType:
    """Charge echo_server/echo/routers/terminals.py avec stubs légers pour auth, DB et Chats."""
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_default", role="user")

    class _ChatsStub:
        has_chat_access = mock.AsyncMock(return_value=True)

    async def _default_ws_auth(websocket, reject_code: int = 1008):
        _ = (websocket, reject_code)
        return None

    pkg_es = types.ModuleType("echo_server")
    pkg_es.__path__ = []  # type: ignore[attr-defined]
    pkg_echo = types.ModuleType("echo_server.echo")
    pkg_echo.__path__ = []  # type: ignore[attr-defined]
    http_utils_stub = types.ModuleType("echo_server.echo.http_utils")
    http_utils_stub.get_echo_verified_user = _default_user
    http_utils_stub.authenticate_echo_websocket_with_payload = _default_ws_auth
    http_utils_stub.resolve_api_lang = lambda req=None, usr=None: api_lang or "fr"

    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    libs_str = str(LIBS_DIR)
    if libs_str not in sys.path:
        sys.path.insert(0, libs_str)
    import echo_host_store

    return load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "terminals.py",
        {
            "echo_server": pkg_es,
            "echo_server.echo": pkg_echo,
            "echo_server.echo.http_utils": http_utils_stub,
            "echo_server.echo.runtime": runtime_stub,
            "echo_host_store": echo_host_store,
        },
        include_sqlalchemy_stubs=False,
    )


def load_module_from_path(
    mod_name: str,
    file_path: Path,
    *,
    cache: bool = True,
    force_reload: bool = False,
) -> types.ModuleType:
    """Charge un module Python depuis file_path (avec option cache dans sys.modules)."""
    if cache and not force_reload and mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    if cache:
        sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def fake_google_key(tag: str = "Test") -> str:
    """Génère une fausse clé API Google synthétique (évite les littéraux anti-secret)."""
    return "AI" + "zaSy" + f"{tag:0<33}"[:33]


def patch_ephemeral_vault_key(test_case: unittest.TestCase) -> None:
    """Injecte une clé AEAD éphémère générée au runtime pour la durée du test."""
    import echo_crypto

    patcher = mock.patch.dict(os.environ, {"ECHO_VAULT_ENCRYPTION_KEY": secrets.token_hex(32)})
    patcher.start()
    echo_crypto._SCOPED_KEY_CACHE.clear()
    test_case.addCleanup(echo_crypto._SCOPED_KEY_CACHE.clear)
    test_case.addCleanup(patcher.stop)


def encrypt_legacy_auth_data(plaintext: str, safe_uid: str, key_name: str) -> str:
    """Chiffre un payload auth_data legacy compatible avec decrypt_auth_data_payload."""
    import echo_crypto

    uid = str(safe_uid)
    return echo_crypto._encrypt_scoped_payload(
        plaintext,
        echo_crypto.ENV_VAULT_KEY,
        uid,
        echo_crypto.HKDF_INFO_AUTH_DATA,
        f"{uid}:auth_data:{key_name}",
    )


def ensure_open_webui_stubs(
    *,
    pydantic_task_item: bool = False,
    include_channels: bool = False,
    async_builtin_noop: bool = False,
    saved_chat_id_checks_local: bool = False,
    extra_modules: Mapping[str, Any] | None = None,
) -> None:
    """No-op compat V7 (les tests V7 utilisent directement echo_host_store et echo_server)."""
    _ = (pydantic_task_item, include_channels, async_builtin_noop, saved_chat_id_checks_local)
    if extra_modules:
        sys.modules.update(extra_modules)


def init_host_webui_db(
    db_path: str | Path,
    *,
    include_chat_message_data: bool = True,
) -> None:
    """Initialise un webui.db SQLite de test (union complète des schémas Lot 3 & Lot 4).

    Note : Lot 4 teste l'ajout DDL de chat_message.data via ensure_chat_message_data_column()
    et passe include_chat_message_data=False.
    """
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    chat_msg_data_col = "    data TEXT,\n" if include_chat_message_data else ""
    schema_sql = f"""
CREATE TABLE config (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at INTEGER
);
CREATE TABLE "user" (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE,
    username TEXT,
    role TEXT DEFAULT 'user',
    name TEXT DEFAULT '',
    profile_image_url TEXT,
    timezone TEXT,
    info TEXT,
    variables TEXT,
    settings TEXT,
    oauth TEXT,
    gender TEXT,
    last_active_at INTEGER,
    updated_at INTEGER,
    created_at INTEGER
);
CREATE TABLE auth (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE,
    password TEXT,
    active INTEGER DEFAULT 1,
    session_stamp TEXT
);
CREATE TABLE "group" (
    id TEXT PRIMARY KEY,
    name TEXT,
    parent_id TEXT
);
CREATE TABLE group_member (
    id TEXT PRIMARY KEY,
    group_id TEXT,
    user_id TEXT
);
CREATE TABLE access_grant (
    id TEXT PRIMARY KEY,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    principal_type TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    permission TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE tag (
    id TEXT NOT NULL,
    name TEXT,
    user_id TEXT NOT NULL,
    meta TEXT,
    PRIMARY KEY (id, user_id)
);
CREATE TABLE tool (
    id TEXT PRIMARY KEY,
    version_id TEXT,
    user_id TEXT,
    name TEXT,
    content TEXT,
    specs TEXT,
    meta TEXT,
    valves TEXT,
    is_active INTEGER,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE tool_history (
    id TEXT PRIMARY KEY,
    tool_id TEXT,
    parent_id TEXT,
    snapshot TEXT,
    user_id TEXT,
    commit_message TEXT,
    created_at INTEGER
);
CREATE TABLE function (
    id TEXT PRIMARY KEY,
    version_id TEXT,
    user_id TEXT,
    name TEXT,
    type TEXT,
    content TEXT,
    meta TEXT,
    valves TEXT,
    is_active INTEGER,
    is_global INTEGER,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE function_history (
    id TEXT PRIMARY KEY,
    function_id TEXT,
    parent_id TEXT,
    snapshot TEXT,
    user_id TEXT,
    commit_message TEXT,
    created_at INTEGER
);
CREATE TABLE model (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    base_model_id TEXT,
    name TEXT,
    params TEXT,
    meta TEXT,
    version_id TEXT,
    is_active INTEGER,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE model_history (
    id TEXT PRIMARY KEY,
    model_id TEXT,
    parent_id TEXT,
    snapshot TEXT,
    user_id TEXT,
    commit_message TEXT,
    created_at INTEGER
);
CREATE TABLE folder (
    id TEXT PRIMARY KEY,
    parent_id TEXT,
    user_id TEXT,
    name TEXT,
    items TEXT,
    meta TEXT,
    data TEXT,
    is_expanded INTEGER DEFAULT 0,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE chat (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    title TEXT,
    chat TEXT,
    created_at INTEGER,
    updated_at INTEGER,
    share_id TEXT,
    archived INTEGER DEFAULT 0,
    pinned INTEGER DEFAULT 0,
    meta TEXT,
    variables TEXT,
    folder_id TEXT,
    tasks TEXT,
    summary TEXT,
    current_message_id TEXT,
    last_read_at INTEGER,
    timer_at INTEGER
);
CREATE TABLE chat_message (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    user_id TEXT,
    role TEXT NOT NULL,
    parent_id TEXT,
    content TEXT,
    output TEXT,
    model_id TEXT,
    files TEXT,
    sources TEXT,
    embeds TEXT,
    meta TEXT,
    done INTEGER,
    status_history TEXT,
    error TEXT,
    usage TEXT,
    context_summary TEXT,
{chat_msg_data_col}    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE chat_file (
    chat_id TEXT,
    file_id TEXT
);
CREATE TABLE chat_view_state (
    chat_id TEXT,
    user_id TEXT
);
CREATE TABLE comment (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    resource_type TEXT,
    resource_id TEXT
);
CREATE TABLE notification (
    id TEXT PRIMARY KEY,
    user_id TEXT
);
CREATE TABLE shared_chat (
    id TEXT PRIMARY KEY,
    chat_id TEXT,
    user_id TEXT,
    title TEXT,
    chat TEXT,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE calendar (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    color TEXT,
    is_default INTEGER NOT NULL DEFAULT 0,
    data TEXT,
    meta TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE calendar_event (
    id TEXT PRIMARY KEY,
    calendar_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    start_at INTEGER NOT NULL,
    end_at INTEGER,
    all_day INTEGER NOT NULL DEFAULT 0,
    rrule TEXT,
    color TEXT,
    location TEXT,
    data TEXT,
    meta TEXT,
    is_cancelled INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE calendar_event_attendee (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    meta TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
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
    automation_id TEXT,
    chat_id TEXT,
    status TEXT,
    error TEXT,
    created_at INTEGER
);
CREATE TABLE file (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    data TEXT,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE TABLE knowledge_file (
    knowledge_id TEXT,
    file_id TEXT
);
"""
    with contextlib.closing(sqlite3.connect(str(target))) as conn:
        conn.executescript(schema_sql)
        conn.commit()
