# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Harnais partagé pour les suites de tests unitaires Codex."""

from __future__ import annotations

import os
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"


def ensure_libs_sys_path() -> None:
    """Garantit que 14-owui-libs est présent dans sys.path."""
    libs_str = str(LIBS_DIR)
    if libs_str not in sys.path:
        sys.path.insert(0, libs_str)


ensure_libs_sys_path()

import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402


from _test_stubs import load_module_with_stubs as _shared_load_module_with_stubs  # noqa: E402


def load_module_with_stubs(
    mod_name: str,
    file_path: Path,
    stubs: dict[str, types.ModuleType],
):
    """Charge un module Python via spec_from_file_location en isolant sys.modules."""
    return _shared_load_module_with_stubs(
        mod_name, file_path, stubs, include_sqlalchemy_stubs=False
    )


def load_echo_storage_module(mod_name: str = "echo_test_storage_mod"):
    """Charge echo_server/echo/storage.py avec stubs légers echo_server.*."""
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    es_pkg = types.ModuleType("echo_server")
    es_pkg.__path__ = []  # type: ignore[attr-defined]
    constants_stub = types.ModuleType("echo_server.constants")
    constants_stub.ERROR_MESSAGES = types.SimpleNamespace(DEFAULT=lambda e="": str(e))
    echo_pkg = types.ModuleType("echo_server.echo")
    echo_pkg.__path__ = []  # type: ignore[attr-defined]
    id_bridge_stub = types.ModuleType("echo_server.echo.identity_bridge")
    id_bridge_stub.ensure_user_identity_db = lambda uid: None
    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    return load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "storage.py",
        {
            "echo_server": es_pkg,
            "echo_server.constants": constants_stub,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.identity_bridge": id_bridge_stub,
            "echo_server.echo.runtime": runtime_stub,
        },
    )


def load_codex_router_module(
    storage_mod,
    mod_name: str = "echo_test_codex_router",
    user_name: str = "Tester",
):
    """Charge echo_server/echo/routers/codex.py avec stubs légers echo_server.*."""
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_default", role="user", name=user_name)

    async def _resolve_authorized_chat_owner(
        chat_id: str,
        user,
        *,
        permission: str = "read",
        require_owner: bool = False,
        allow_unsaved_owner: bool = False,
    ):
        uid = str(getattr(user, "id", "") or "")
        return (uid, echo_paths.sanitize_echo_id(uid, fallback=""), None)

    es_pkg = types.ModuleType("echo_server")
    es_pkg.__path__ = []  # type: ignore[attr-defined]
    auth_stub = types.ModuleType("echo_server.auth")
    auth_stub.get_verified_user = _default_user
    echo_pkg = types.ModuleType("echo_server.echo")
    echo_pkg.__path__ = []  # type: ignore[attr-defined]
    http_utils_stub = types.ModuleType("echo_server.echo.http_utils")
    http_utils_stub.resolve_authorized_chat_owner = _resolve_authorized_chat_owner
    http_utils_stub.resolve_api_lang = lambda request=None, user=None: "fr"
    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None
    storage_stub = types.ModuleType("echo_server.echo.storage")
    storage_stub.EchoStorageProvider = storage_mod.EchoStorageProvider

    return load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "codex.py",
        {
            "echo_server": es_pkg,
            "echo_server.auth": auth_stub,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.http_utils": http_utils_stub,
            "echo_server.echo.runtime": runtime_stub,
            "echo_server.echo.storage": storage_stub,
        },
    )


def cleanup_loaded_modules(*mod_names: str) -> None:
    """Supprime les modules chargés dynamiquement de sys.modules."""
    for name in mod_names:
        sys.modules.pop(name, None)


class IsolatedCodexTestMixin:
    """Isole ECHO_USERS_ROOT dans un répertoire temporaire pour ne jamais toucher aux données réelles."""

    def _start_isolation(self, patch_codex_git: bool = True) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_root = self._tmp_dir.name
        self.users_root = os.path.join(self.tmp_root, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
        ]
        if patch_codex_git:
            self._patches.append(
                mock.patch.object(echo_codex_git, "ECHO_USERS_ROOT", self.users_root)
            )
        for p in self._patches:
            p.start()

    def _stop_isolation(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp_dir.cleanup()
