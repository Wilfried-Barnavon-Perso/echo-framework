# -*- coding: utf-8 -*-
# Copyright (c) 2026 ECHO Framework Contributors
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests des gardes AST d'architecture V7 (V7-08b)
author: ECHO Framework Contributors
version: 7.0.0.2
description: Validation fonctionnelle sans mock des 6 passes AST V7 (#11..#16), is_chat_clone_locked et signature HostRuntime.link_existing_file_to_chat.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-16 — Bascule STORAGE_PATH vers echo_server/echo/storage.py et ajout du test de la passe #16 audit_zero_open_webui_references.
# 7.0.0.1: Lot V7-08b — Couverture complète passante/bloquante des gardes AST #11..#15, verrou clone public et alignement signature storage.

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import sys
import tempfile
import unittest
from pathlib import Path

from _test_isolation import ModuleIsolationGuard

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = ROOT / "14-owui-libs"
AUDIT_PATH = ROOT / "ci" / "audit_kiss_ssot.py"
STORAGE_PATH = ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "storage.py"


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("audit_kiss_ssot_v7_08b_test", str(AUDIT_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


class TestV7ArchitectureGuards(unittest.TestCase):
    """Tests passants et bloquants des 5 nouvelles gardes AST (#11..#15)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.audit = _load_audit_module()
        cls.guard = ModuleIsolationGuard()
        cls.guard.snapshot()
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))
        import echo_paths  # type: ignore[import-not-found]
        import echo_host_store  # type: ignore[import-not-found]

        cls.echo_paths = echo_paths
        cls.echo_host_store = echo_host_store

    @classmethod
    def tearDownClass(cls) -> None:
        cls.guard.restore()

    def test_pass11_layered_architecture_rejects_and_accepts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "14-owui-libs" / "bad_srv.py", "import echo_server\n")
            _write(root / "14-owui-libs" / "bad_router.py", "from fastapi import APIRouter\n")
            _write(
                root / "16-docker-echo-webui" / "backend" / "echo_server" / "bad_db.py",
                "import sqlite3\nfrom echo_host_store import open_webui_db\nx = open_webui_db()\n",
            )
            _write(
                root / "16-docker-echo-webui" / "src" / "Bad.svelte",
                "<script>\n  const res = fetch('/api/x');\n</script>\n",
            )
            _write(
                root / "16-docker-echo-webui" / "src" / "Ok.svelte",
                "<script>\n  // fetch('/ignored')\n  const label = 'fetch(/in-string)';\n</script>\n",
            )
            _write(
                root / "16-docker-echo-webui" / "src" / "lib" / "apis" / "ok.ts",
                "export const call = () => fetch('/api/ok');\n",
            )
            errors: list[str] = []
            self.audit.audit_v7_layered_architecture(root, errors)
            joined = "\n".join(errors)
            self.assertIn("V7_LAYER_LIBS_ECHO_SERVER_IMPORT", joined)
            self.assertIn("V7_LAYER_LIBS_APIROUTER_FORBIDDEN", joined)
            self.assertIn("V7_LAYER_SERVER_SQLITE3_FORBIDDEN", joined)
            self.assertIn("V7_LAYER_SERVER_OPEN_WEBUI_DB_FORBIDDEN", joined)
            self.assertIn("V7_LAYER_SVELTE_DIRECT_FETCH_FORBIDDEN", joined)
            self.assertNotIn("Ok.svelte", joined)
            self.assertNotIn("ok.ts", joined)

    def test_pass12_no_private_cross_module_access(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root / "14-owui-libs" / "bad_priv.py",
                '"""\nversion: 7.0.0.1\n"""\n'
                "import echo_paths\n"
                "from echo_host_store import HostUsers\n"
                "a = echo_paths._CHAT_CLONE_LOCKS\n"
                "b = HostUsers._get_user_by_email_sync('x')\n",
            )
            _write(
                root / "14-owui-libs" / "ok_priv.py",
                '"""\nversion: 7.0.0.1\n"""\n'
                "import httpx\n"
                "class Local:\n"
                "    def f(self):\n"
                "        return self._x\n"
                "    @classmethod\n"
                "    def g(cls):\n"
                "        return cls._y\n"
                "c = httpx._pool\n",
            )
            errors: list[str] = []
            self.audit.audit_v7_no_private_cross_module_access(root, errors)
            joined = "\n".join(errors)
            self.assertIn("echo_paths._CHAT_CLONE_LOCKS", joined)
            self.assertIn("HostUsers._get_user_by_email_sync", joined)
            self.assertNotIn("ok_priv.py", joined)

    def test_pass13_modularity_loc_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root / "16-docker-echo-webui" / "backend" / "echo_server" / "ok.py",
                "\n".join(["x = 1"] * 900) + "\n",
            )
            _write(
                root / "16-docker-echo-webui" / "backend" / "echo_server" / "too_big.py",
                "\n".join(["x = 1"] * 901) + "\n",
            )
            _write(
                root / "16-docker-echo-webui" / "src" / "Ok.svelte",
                "\n".join(["<div/>"] * 600) + "\n",
            )
            _write(
                root / "16-docker-echo-webui" / "src" / "TooBig.svelte",
                "\n".join(["<div/>"] * 601) + "\n",
            )
            errors: list[str] = []
            self.audit.audit_v7_modularity_loc_budget(root, errors)
            joined = "\n".join(errors)
            self.assertIn("too_big.py", joined)
            self.assertIn("TooBig.svelte", joined)
            self.assertNotIn("ok.py", joined)
            self.assertNotIn("Ok.svelte", joined)

    def test_pass14_no_single_use_default_constants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root / "14-owui-libs" / "bad_def.py",
                '"""\nversion: 7.0.0.1\n"""\n'
                "DEFAULT_FOO = 10\n"
                "x = DEFAULT_FOO\n",
            )
            _write(
                root / "14-owui-libs" / "ok_def.py",
                '"""\nversion: 7.0.0.1\n"""\n'
                '__all__ = ["DEFAULT_EXPORTED"]\n'
                "DEFAULT_EXPORTED = 5\n"
                "DEFAULT_REUSED = 2\n"
                "y = DEFAULT_REUSED + DEFAULT_REUSED\n",
            )
            errors: list[str] = []
            self.audit.audit_v7_no_single_use_default_constants(root, errors)
            joined = "\n".join(errors)
            self.assertIn("DEFAULT_FOO", joined)
            self.assertNotIn("ok_def.py", joined)

    def test_pass15_docs_version_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "14-owui-libs" / "echo_alpha.py", '"""\nversion: 7.0.0.2\n"""\n')
            _write(root / "14-owui-libs" / "echo_beta.py", '"""\nversion: 7.0.0.3\n"""\n')
            _write(
                root / "14-owui-libs" / "AGENTS.md",
                "- `echo_alpha.py` (`v7.0.0.2`)\n- `echo_beta.py` (`v7.0.0.1`)\n",
            )
            errors: list[str] = []
            self.audit.audit_v7_docs_version_parity(root, errors)
            joined = "\n".join(errors)
            self.assertIn("echo_beta.py", joined)
            self.assertNotIn("echo_alpha.py", joined)

    def test_is_chat_clone_locked_public_helper(self) -> None:
        async def _run() -> None:
            cid = "chat-clone-lock-public-test"
            self.assertFalse(self.echo_paths.is_chat_clone_locked(""))
            self.assertFalse(self.echo_paths.is_chat_clone_locked(cid))
            lock = self.echo_paths.get_chat_clone_lock(cid)
            async with lock:
                self.assertTrue(self.echo_paths.is_chat_clone_locked(cid))
            self.assertFalse(self.echo_paths.is_chat_clone_locked(cid))

        asyncio.run(_run())

    def test_host_runtime_link_existing_file_matches_storage_signature(self) -> None:
        # Parse statique de storage.py (zéro import open_webui requis).
        import ast

        tree = ast.parse(STORAGE_PATH.read_text(encoding="utf-8"))
        storage_args: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "link_existing_file_to_chat":
                storage_args = {a.arg for a in node.args.args}
                break
        self.assertTrue(storage_args, "Signature EchoStorageProvider.link_existing_file_to_chat introuvable")
        hr_sig = inspect.signature(self.echo_host_store.HostRuntime.link_existing_file_to_chat)
        hr_params = {p.name for p in hr_sig.parameters.values() if p.name != "cls"}
        self.assertTrue(hr_params.issubset(storage_args), f"Écart signature: {hr_params - storage_args}")
        self.assertEqual(
            hr_params,
            {"user_id", "chat_id", "file_id", "file_path", "orig_name", "mime", "message_id"},
        )

    def test_pass16_zero_open_webui_references(self) -> None:
        owui_tok = "open_" + "webui"
        owui_pkg = "open-" + "webui"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "14-owui-libs" / "bad_imp.py", f"import {owui_tok}.models\n")
            _write(root / "14-owui-libs" / "bad_orm.py", "from sqlalchemy import text\n")
            _write(
                root / "14-owui-libs" / "bad_path.py",
                f'P = "/app/backend/{owui_tok}/static"\n',
            )
            _write(
                root / "14-owui-libs" / "ok_db.py",
                f'"""Docstring mention /{owui_tok}/ is ignored."""\n'
                f"def {owui_tok}_db():\n"
                "    return None\n"
                f"# 6.68.20: removed {owui_tok}.socket\n",
            )
            _write(root / "16-docker-echo-webui" / "package.json", f'{{"name": "{owui_pkg}"}}\n')
            _write(root / "16-docker-echo-webui" / "UPSTREAM_LOCK.json", "{}\n")
            errors: list[str] = []
            self.audit.audit_zero_open_webui_references(root, errors)
            joined = "\n".join(errors)
            self.assertIn("ZERO_OWUI_IMPORT_FORBIDDEN", joined)
            self.assertIn("ZERO_OWUI_ORM_IMPORT_FORBIDDEN", joined)
            self.assertIn("ZERO_OWUI_PATH_LITERAL_FORBIDDEN", joined)
            self.assertIn("OPEN_WEBUI_PACKAGE_JSON_LEAK", joined)
            self.assertIn("OPEN_WEBUI_LEGACY_PATH_PRESENT", joined)
            self.assertNotIn("ok_db.py", joined)


if __name__ == "__main__":
    unittest.main()
