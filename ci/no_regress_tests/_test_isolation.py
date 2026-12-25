# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Garde d'isolation sys.modules et sys.path pour les tests unittest discover."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Optional

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
_LIBS_SUBTREE = os.path.normcase(os.path.abspath(str(REPO_ROOT / "14-owui-libs")))
_ISOLATED_SUBTREES = tuple(
    os.path.normcase(os.path.abspath(str(REPO_ROOT / rel)))
    for rel in (
        "10-owui-pipes",
        "11-owui-filters",
        "12-owui-tools",
        "13-owui-actions",
        "15-owui-events",
        "16-docker-echo-webui",
        "20-docker-admin-manager",
        "21-docker-coding-worker",
        "22-docker-browser-worker",
        "23-docker-mcp-broker",
        "24-docker-echo-auth-manager",
        "25-docker-download-broker",
        "26-docker-n8n-worker",
        "27-docker-user-manager",
        "28-docker-client",
        "30-docker-embedding-worker",
    )
)

_PACKAGE_PREFIXES = (
    "open_webui",
    "sqlalchemy",
    "core",
    "modules",
    "server",
    "n8n_api",
    "worker_api",
    "echo_codex_tool",
    "strategic_planner",
)

_NAME_PREFIXES = (
    "tool_",
    "zone_a_",
    "echo_test_",
    "echo_e2e_",
    "echo_audit_",
)

_MANAGED_LOGGERS = (
    "",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "werkzeug",
)


def _matches_isolated_name(name: str) -> bool:
    for prefix in _PACKAGE_PREFIXES:
        if name == prefix or name.startswith(f"{prefix}."):
            return True
    return any(name.startswith(prefix) for prefix in _NAME_PREFIXES)


def _is_under_dir(file_path: str, directory: str) -> bool:
    norm_file = os.path.normcase(os.path.abspath(file_path))
    return norm_file == directory or norm_file.startswith(f"{directory}{os.sep}")


def _matches_isolated_subtree(mod: Optional[ModuleType]) -> bool:
    mod_file = getattr(mod, "__file__", None)
    if not mod_file or not isinstance(mod_file, str):
        return False
    if _is_under_dir(mod_file, _LIBS_SUBTREE):
        return False
    return any(_is_under_dir(mod_file, subtree) for subtree in _ISOLATED_SUBTREES)


class ModuleIsolationGuard:
    """Sauvegarde et restaure sys.path, sys.modules et logging entre fichiers de test."""

    def __init__(self) -> None:
        self._saved_sys_path: Optional[list[str]] = None
        self._saved_modules: Optional[dict[str, ModuleType]] = None
        self._saved_logging: Optional[dict[str, tuple[list[logging.Handler], int, bool]]] = None

    def snapshot(self) -> None:
        """Prend un instantané de sys.path, sys.modules et logging avant initialisation du module."""
        self._saved_sys_path = list(sys.path)
        self._saved_modules = dict(sys.modules)
        self._saved_logging = {
            name: (
                list(logging.getLogger(name).handlers),
                logging.getLogger(name).level,
                logging.getLogger(name).propagate,
            )
            for name in _MANAGED_LOGGERS
        }

    def restore(self) -> None:
        """Restaure sys.path, logging et nettoie/restaure les modules isolables dans sys.modules."""
        if self._saved_sys_path is not None:
            sys.path[:] = self._saved_sys_path

        if self._saved_logging is not None:
            protected_streams = (sys.stdout, sys.stderr)
            for name, (saved_handlers, saved_level, saved_propagate) in self._saved_logging.items():
                logger = logging.getLogger(name)
                saved_ids = {id(h) for h in saved_handlers}
                current_handlers = list(logger.handlers)
                logger.handlers[:] = saved_handlers
                logger.setLevel(saved_level)
                logger.propagate = saved_propagate
                # Ferme uniquement les handlers créés pendant le test qui ne ciblent pas stdout/stderr
                for handler in current_handlers:
                    if id(handler) in saved_ids:
                        continue
                    stream = getattr(handler, "stream", None)
                    if stream in protected_streams:
                        continue
                    try:
                        handler.close()
                    except Exception:
                        pass

        if self._saved_modules is None:
            return

        saved = self._saved_modules
        for name, mod in list(sys.modules.items()):
            is_new = name not in saved
            if _matches_isolated_name(name) or (is_new and _matches_isolated_subtree(mod)):
                if is_new:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = saved[name]

        for name, orig_mod in saved.items():
            if name not in sys.modules and _matches_isolated_name(name):
                sys.modules[name] = orig_mod
