# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression ciblés pour les backports sécurité OWUI (Lot 1 & Option 2)."""

from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
WEBUI_ROOT = REPO_ROOT / "16-docker-echo-webui"
BACKEND = WEBUI_ROOT / "backend" / "open_webui"


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _parse_ast(path: Path) -> ast.Module:
    return ast.parse(_read_text(path), filename=str(path))


def _find_func(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


class TestOwuiSecurityBackports(unittest.TestCase):
    """Vérifie par AST et inspection ciblée les 14+ gardes sécurité OWUI Lot 1 & Option 2."""

    def test_main_disables_owui_terminals_router_and_cors_credentials(self) -> None:
        text = _read_text(BACKEND / "main.py")
        lines = [ln.strip() for ln in text.splitlines() if "app.include_router(terminals.router" in ln]
        self.assertTrue(lines, "Ligne app.include_router(terminals.router introuvable")
        for ln in lines:
            self.assertTrue(ln.startswith("#"), f"terminals.router doit être commenté dans main.py: {ln}")
        self.assertIn("allow_credentials=CORS_ALLOW_ORIGIN != ['*']", text)

    def test_webui_settings_terminal_server_connections_empty(self) -> None:
        cfg = json.loads(_read_text(REPO_ROOT / "01-config" / "webui-settings.json"))
        self.assertEqual(cfg.get("terminal_server.connections"), [])

    def test_owui_terminals_router_admin_paths_and_sanitize_proxy_path(self) -> None:
        path = BACKEND / "routers" / "terminals.py"
        text = _read_text(path)
        tree = _parse_ast(path)

        found_admin_paths = False
        for node in tree.body:
            if isinstance(node, ast.Assign):
                if any(isinstance(t, ast.Name) and t.id == "ADMIN_API_PATHS" for t in node.targets):
                    vals = ast.literal_eval(node.value)
                    self.assertIn("proxy", vals)
                    self.assertIn("p", vals)
                    found_admin_paths = True
        self.assertTrue(found_admin_paths, "ADMIN_API_PATHS introuvable dans routers/terminals.py")

        browser_fn = _find_func(tree, "browser_http")
        self.assertIsNotNone(browser_fn, "browser_http introuvable dans routers/terminals.py")
        browser_src = ast.get_source_segment(text, browser_fn) or ""
        idx_sanitize = browser_src.find("_sanitize_proxy_path")
        idx_proxy = browser_src.find("proxy_terminal")
        self.assertGreaterEqual(idx_sanitize, 0, "_sanitize_proxy_path absent de browser_http")
        self.assertGreater(idx_proxy, idx_sanitize, "_sanitize_proxy_path doit précéder proxy_terminal")

    def test_notifications_normalize_target_async_ssrf_guard(self) -> None:
        path = BACKEND / "utils" / "notifications.py"
        text = _read_text(path)
        tree = _parse_ast(path)

        norm_fn = _find_func(tree, "_normalize_target")
        self.assertIsInstance(norm_fn, ast.AsyncFunctionDef, "_normalize_target doit être async def")
        norm_src = ast.get_source_segment(text, norm_fn) or ""
        self.assertIn("asyncio.to_thread(validate_url", norm_src)

        call_lines = [
            ln.strip()
            for ln in text.splitlines()
            if "_normalize_target(" in ln and "def _normalize_target(" not in ln
        ]
        self.assertEqual(len(call_lines), 3, f"Attendu 3 appelants de _normalize_target, trouvé {len(call_lines)}")
        for ln in call_lines:
            self.assertIn("await _normalize_target(", ln, f"Appel non awaité: {ln}")

    def test_files_router_preserves_upload_limits(self) -> None:
        text = _read_text(BACKEND / "routers" / "files.py")
        self.assertIn("_resolve_upload_max_bytes", text)
        self.assertIn("get_max_file_size_bytes", text)

    def test_images_router_streaming_size_guard_413(self) -> None:
        text = _read_text(BACKEND / "routers" / "images.py")
        self.assertIn("ECHO_IMAGE_EDIT_FALLBACK_MAX_BYTES", text)
        self.assertIn("iter_chunked(64 * 1024)", text)
        self.assertIn("content_length", text)
        self.assertIn(".st_size", text)
        self.assertIn("413", text)

    def test_utils_download_db_async_backup(self) -> None:
        path = BACKEND / "routers" / "utils.py"
        text = _read_text(path)
        tree = _parse_ast(path)
        fn = _find_func(tree, "download_db")
        self.assertIsNotNone(fn, "download_db introuvable dans routers/utils.py")
        fn_src = ast.get_source_segment(text, fn) or ""
        for token in ("async_engine", "aiosqlite.connect", ".backup(", "BackgroundTask"):
            self.assertIn(token, fn_src, f"{token} absent de download_db")

    def test_shared_chat_files_owner_scope(self) -> None:
        access_text = _read_text(BACKEND / "utils" / "access_control" / "files.py")
        self.assertIn("get_shared_chat_ids_by_file_id", access_text)
        self.assertIn("owner_id=file_owner_id", access_text)

        chats_text = _read_text(BACKEND / "models" / "chats.py")
        self.assertIn("or_(", chats_text)
        self.assertIn("Chat.user_id == owner_id", chats_text)
        self.assertIn("ChatFile.user_id == owner_id", chats_text)

    def test_groups_share_false_filters_member_id(self) -> None:
        text = _read_text(BACKEND / "models" / "groups.py")
        self.assertRegex(text, r"share[^\n]*false|not share|share is False")
        self.assertIn("member_id", text)

    def test_auths_case_insensitive_email_and_active_guard(self) -> None:
        text = _read_text(BACKEND / "models" / "auths.py")
        self.assertIn("func.lower(User.email) == email.lower()", text)
        self.assertIn("Auth.active.is_(True)", text)

    def test_folders_share_mode_403_and_owner_accessible_files(self) -> None:
        text = _read_text(BACKEND / "routers" / "folders.py")
        self.assertIn("share_mode", text)
        self.assertIn("403", text)
        tree = _parse_ast(BACKEND / "routers" / "folders.py")
        get_folder = _find_func(tree, "get_folder_by_id")
        self.assertIsNotNone(get_folder)
        fn_src = ast.get_source_segment(text, get_folder) or ""
        self.assertIn("get_owner_accessible_folder_files", fn_src)

    def test_tools_profile_image_validation(self) -> None:
        models_text = _read_text(BACKEND / "models" / "tools.py")
        self.assertIn("_validate_profile_image_url", models_text)
        self.assertIn("validate_image_url", models_text)
        self.assertIn("file_only=", models_text)

        routers_path = BACKEND / "routers" / "tools.py"
        routers_text = _read_text(routers_path)
        tree = _parse_ast(routers_path)
        for fn_name in ("create_new_tools", "_update_tool"):
            fn = _find_func(tree, fn_name)
            self.assertIsNotNone(fn, f"{fn_name} introuvable dans routers/tools.py")
            src = ast.get_source_segment(routers_text, fn) or ""
            self.assertIn("_verify_profile_image", src, f"_verify_profile_image absent de {fn_name}")

    def test_users_router_and_model_delete_guards(self) -> None:
        router_text = _read_text(BACKEND / "routers" / "users.py")
        self.assertIn("validate_email_format", router_text)
        self.assertIn("from open_webui.tasks import", router_text)
        self.assertIn("stop_item_tasks", router_text)
        self.assertNotRegex(router_text, r"from\s+open_webui\.runs\s+import[^\n]*stop_item_tasks")

        idx_capture = router_text.find("chat_ids")
        idx_delete_auth = router_text.find("delete_auth_by_id")
        self.assertGreaterEqual(idx_capture, 0)
        self.assertGreater(idx_delete_auth, idx_capture)

        model_text = _read_text(BACKEND / "models" / "users.py")
        idx_grant = model_text.find("delete(AccessGrant)")
        idx_user = model_text.find("delete(User)")
        self.assertGreaterEqual(idx_grant, 0, "Purge AccessGrant introuvable dans models/users.py")
        self.assertGreater(idx_user, idx_grant, "AccessGrant doit être purgé avant delete(User)")

    def test_socket_main_security_and_echo_hooks(self) -> None:
        path = BACKEND / "socket" / "main.py"
        text = _read_text(path)
        tree = _parse_ast(path)

        self.assertNotIn("always_connect=True", text)

        join_user_fn = _find_func(tree, "join_user_channels")
        self.assertIsNotNone(join_user_fn)
        self.assertIn("channels.enable", ast.get_source_segment(text, join_user_fn) or "")

        for fn_name in ("join_channel", "join_note"):
            fn = _find_func(tree, fn_name)
            self.assertIsNotNone(fn, f"{fn_name} introuvable")
            self.assertIn("user_join", ast.get_source_segment(text, fn) or "")

        for fn_name in ("refresh_chat_access", "user_join"):
            fn = _find_func(tree, fn_name)
            self.assertIsNotNone(fn, f"{fn_name} introuvable")
            self.assertIn("SOCKET_EVENT_LOCKS", ast.get_source_segment(text, fn) or "")

        chat_events_fn = _find_func(tree, "chat_events")
        self.assertIsNotNone(chat_events_fn)
        chat_events_src = ast.get_source_segment(text, chat_events_fn) or ""
        self.assertIn("has_chat_access", chat_events_src)

        batches_fn = _find_func(tree, "get_session_pool_batches")
        self.assertIsInstance(batches_fn, ast.FunctionDef, "get_session_pool_batches doit être synchrone")

        self.assertIn("notify_channel_typing", text)
        self.assertIn("_notify_chat_view_transition", text)

    def test_task_generation_templates_order(self) -> None:
        path = BACKEND / "utils" / "task.py"
        text = _read_text(path)
        tree = _parse_ast(path)

        gen_funcs = [
            node
            for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name.endswith("_generation_template")
        ]
        self.assertEqual(len(gen_funcs), 7, f"Attendu 7 fonctions *_generation_template, trouvé {len(gen_funcs)}")

        for fn in gen_funcs:
            src = ast.get_source_segment(text, fn) or ""
            idx_prompt = src.find("await prompt_template(template, user)")
            self.assertGreaterEqual(idx_prompt, 0, f"await prompt_template absent dans {fn.name}")
            for marker in (
                "replace_prompt_variable",
                "replace_messages_variable",
                "template.replace('{{TYPE}}',",
            ):
                idx = src.find(marker)
                if idx != -1:
                    self.assertLess(
                        idx_prompt,
                        idx,
                        f"{fn.name}: prompt_template doit précéder {marker}",
                    )

    def test_csp_ts_prepends_tag_without_indexof_head(self) -> None:
        text = _read_text(WEBUI_ROOT / "src" / "lib" / "utils" / "csp.ts")
        self.assertIn("return tag + html;", text)
        self.assertNotIn("indexOf('<head>')", text)

    def test_workers_lock_chat_id_once_bound(self) -> None:
        for rel in ("21-docker-coding-worker/worker_api.py", "28-docker-client/worker_api.py"):
            text = _read_text(REPO_ROOT / rel)
            self.assertIn("not session.chat_id", text, f"Garde not session.chat_id absente de {rel}")
            self.assertTrue(
                'init_data.get("chat_id")' in text or "c_id" in text,
                f"Contrôle chat_id absent de {rel}",
            )

    def test_echo_http_utils_ws_reject_code_delegation(self) -> None:
        path = BACKEND / "echo" / "http_utils.py"
        text = _read_text(path)
        tree = _parse_ast(path)

        with_payload = _find_func(tree, "authenticate_echo_websocket_with_payload")
        self.assertIsNotNone(with_payload)
        arg_names = [a.arg for a in with_payload.args.args] + [a.arg for a in with_payload.args.kwonlyargs]
        self.assertIn("reject_code", arg_names)

        wrapper = _find_func(tree, "authenticate_echo_websocket")
        self.assertIsNotNone(wrapper)
        wrapper_src = ast.get_source_segment(text, wrapper) or ""
        self.assertIn("authenticate_echo_websocket_with_payload", wrapper_src)
        self.assertIn("reject_code=1008", wrapper_src)

    def test_frontend_terminal_sovereignty_and_chat_tabs(self) -> None:
        term_api = _read_text(WEBUI_ROOT / "src" / "lib" / "apis" / "terminal" / "index.ts")
        self.assertRegex(term_api, r"export\s+(?:async\s+)?function\s+createEchoTerminalConnection|export\s+const\s+createEchoTerminalConnection")

        chat_tabs = _read_text(WEBUI_ROOT / "src" / "lib" / "components" / "chat" / "ChatTabs.svelte")
        self.assertIn("parentModelId={modelId ?? ''}", chat_tabs)

        chat_views = _read_text(WEBUI_ROOT / "src" / "lib" / "stores" / "chatViewStates.ts")
        start = chat_views.find("else if (tab.kind === 'terminal')")
        self.assertGreaterEqual(start, 0, "Branche terminal introuvable dans chatViewStates.ts")
        end = chat_views.find("} else {", start)
        self.assertGreater(end, start, "Fin de branche terminal introuvable dans chatViewStates.ts")
        terminal_branch = chat_views[start:end]
        self.assertIn("throw new Error('Saved chat required to open a terminal')", terminal_branch)
        self.assertIsNone(
            re.search(r"/api/terminals\b", terminal_branch),
            "Fallback POST /api/terminals détecté dans la branche terminal de chatViewStates.ts",
        )


if __name__ == "__main__":
    unittest.main()
