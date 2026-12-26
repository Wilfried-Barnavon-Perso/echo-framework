# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression ciblés pour les backports critiques OWUI (Lot 2 Final Condensé)."""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
WEBUI_ROOT = REPO_ROOT / "16-docker-echo-webui"
BACKEND = WEBUI_ROOT / "backend" / "open_webui"
SRC = WEBUI_ROOT / "src"

CLIPBOARD_MIGRATED_COMPONENTS = (
    SRC / "lib" / "components" / "admin" / "Settings" / "EchoAdminModels.svelte",
    SRC / "lib" / "components" / "chat" / "Settings" / "LlmAuth.svelte",
    SRC / "lib" / "components" / "echo" / "EchoDesktopWorkspace.svelte",
    SRC / "lib" / "components" / "echo" / "EchoEvalBridgePanel.svelte",
    SRC / "lib" / "components" / "echo" / "EchoTerminalHeader.svelte",
    SRC / "lib" / "components" / "chat" / "ShareChatModal.svelte",
    SRC / "lib" / "components" / "layout" / "ChatsModal.svelte",
    SRC / "lib" / "components" / "layout" / "SearchModal.svelte",
    SRC / "lib" / "components" / "comments" / "CommentItem.svelte",
    SRC / "lib" / "components" / "chat" / "ChatTabs" / "GitBar.svelte",
)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _parse_ast(path: Path) -> ast.Module:
    return ast.parse(_read_text(path), filename=str(path))


def _find_func(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


class TestOwuiLot2CriticalBackports(unittest.TestCase):
    """Vérifie par AST et inspection ciblée les backports critiques OWUI Lot 2."""

    def test_file_item_modal_process_false_preview(self) -> None:
        text = _read_text(SRC / "lib" / "components" / "common" / "FileItemModal.svelte")
        self.assertIn("let fileContent = '';", text)
        self.assertIn("getFileContentById", text)
        self.assertIn("TextDecoder", text)
        self.assertIn("item?.file?.data?.content || fileContent", text)

        m_load = re.search(r"const loadContent = async \(\) => \{(.*?)\n\s*\};", text, re.S)
        self.assertIsNotNone(m_load, "Fonction loadContent introuvable dans FileItemModal.svelte")
        self.assertIn("fileContent = '';", m_load.group(1))

    def test_middleware_finish_reason_error_and_echo_hooks(self) -> None:
        text = _read_text(BACKEND / "utils" / "middleware.py")

        # Détection non-streaming et streaming de finish_reason == 'error'
        self.assertRegex(text, r"if choices and choices\[0\]\.get\('finish_reason'\) == 'error':")
        self.assertIn("response_data.setdefault('error',", text)
        self.assertRegex(
            text,
            r"choices\s+and choices\[0\]\.get\('finish_reason'\) == 'error'\s+and finish_reason != 'failed'",
        )

        # flush_pending_delta_data() avant finish_reason = 'failed'
        m_flush_failed = re.search(
            r"if error:\s+await flush_pending_delta_data\(\)\s+finish_reason = 'failed'",
            text,
        )
        self.assertIsNotNone(
            m_flush_failed,
            "await flush_pending_delta_data() doit précéder finish_reason = 'failed' sur erreur streaming",
        )

        # finish_reason = 'failed' positionné aussi pour raw_error et response_metadata
        self.assertRegex(text, r"if raw_error:\s+finish_reason = 'failed'")
        self.assertRegex(text, r"if response_metadata\.get\('error'\):\s+finish_reason = 'failed'")

        # Sortie de boucle outils
        self.assertRegex(text, r"if finish_reason == 'failed':\s+break")

        # Hooks ECHO préservés
        for marker in ("sync_chat_blob=False", "_echo_turn_asst_id", "response_started_at"):
            self.assertIn(marker, text, f"Hook ECHO {marker} absent de middleware.py")

    def test_clipboard_http_lan_ssot(self) -> None:
        utils_text = _read_text(SRC / "lib" / "utils" / "index.ts")
        self.assertIn("copyWithExecCommand", utils_text)

        m_copy = re.search(r"export const copyToClipboard = async .*?\n\tif \(formatted\) \{(.*)", utils_text, re.S)
        self.assertIsNotNone(m_copy, "Fonction copyToClipboard introuvable dans src/lib/utils/index.ts")
        copy_body = m_copy.group(1)
        idx_end = copy_body.find("\n};\n")
        self.assertGreater(idx_end, 0, "Fin de copyToClipboard introuvable")
        copy_body = copy_body[:idx_end]
        idx_else = copy_body.find("\n\t} else {")
        self.assertGreater(idx_else, 0, "Branche else (formatted=false) introuvable dans copyToClipboard")
        formatted_branch = copy_body[:idx_else]
        plain_branch = copy_body[idx_else:]

        self.assertIn("if (!navigator.clipboard)", formatted_branch)
        self.assertIn("if (!navigator.clipboard)", plain_branch)
        self.assertIn("marked.use(", formatted_branch)
        self.assertIn("highlight:", formatted_branch)

        for comp_path in CLIPBOARD_MIGRATED_COMPONENTS:
            self.assertTrue(comp_path.is_file(), f"Composant introuvable: {comp_path}")
            comp_text = _read_text(comp_path)
            self.assertNotIn(
                "navigator.clipboard.writeText",
                comp_text,
                f"Appel direct navigator.clipboard.writeText résiduel dans {comp_path.name}",
            )

        iface_text = _read_text(SRC / "lib" / "components" / "common" / "InterfaceSettings.svelte")
        self.assertIn("!navigator.clipboard", iface_text)

    def test_malloc_trim_glibc_and_lot1_guards(self) -> None:
        cfg_text = _read_text(BACKEND / "config.py")
        self.assertIn("MALLOC_RELEASE_THRESHOLD", cfg_text)
        self.assertIn("MALLOC_TRIM_INTERVAL", cfg_text)

        main_path = BACKEND / "main.py"
        main_text = _read_text(main_path)
        tree = _parse_ast(main_path)
        self.assertIsNotNone(
            _find_func(tree, "periodic_malloc_trim"),
            "periodic_malloc_trim introuvable dans backend/open_webui/main.py",
        )
        self.assertIn("platform.libc_ver()[0] == 'glibc'", main_text)
        self.assertIn("mallopt", main_text)
        self.assertIn("app.state.periodic_malloc_trim.cancel()", main_text)

        # Gardes Lot 1 préservées
        self.assertIn("allow_credentials=CORS_ALLOW_ORIGIN != ['*']", main_text)
        lines = [ln.strip() for ln in main_text.splitlines() if "app.include_router(terminals.router" in ln]
        self.assertTrue(lines, "Ligne app.include_router(terminals.router introuvable dans main.py")
        for ln in lines:
            self.assertTrue(ln.startswith("#"), f"terminals.router doit rester commenté dans main.py: {ln}")

    def test_interval_leaks_fixed(self) -> None:
        layout_text = _read_text(SRC / "routes" / "+layout.svelte")
        self.assertRegex(
            layout_text,
            r"clearInterval\(heartbeatInterval\);?\s*\}\s*heartbeatInterval = setInterval\(",
        )
        idx_layout_destroy = layout_text.find("onDestroy(")
        self.assertGreaterEqual(idx_layout_destroy, 0, "onDestroy introuvable dans +layout.svelte")
        self.assertIn("clearInterval(heartbeatInterval)", layout_text[idx_layout_destroy:])

        resp_text = _read_text(SRC / "lib" / "components" / "chat" / "Messages" / "ResponseMessage.svelte")
        self.assertRegex(resp_text, r"\blet getVoicesLoop\s*:")

        m_stop = re.search(r"const stopAudio = \(\) => \{(.*?)\n\s*\};", resp_text, re.S)
        self.assertIsNotNone(m_stop, "stopAudio introuvable dans ResponseMessage.svelte")
        self.assertIn("clearInterval(getVoicesLoop)", m_stop.group(1))

        self.assertRegex(
            resp_text,
            r"clearInterval\(getVoicesLoop\);\s*getVoicesLoop = setInterval\(",
        )

        idx_resp_destroy = resp_text.find("onDestroy(")
        self.assertGreaterEqual(idx_resp_destroy, 0, "onDestroy introuvable dans ResponseMessage.svelte")
        self.assertIn("clearInterval(getVoicesLoop)", resp_text[idx_resp_destroy:])


if __name__ == "__main__":
    unittest.main()
