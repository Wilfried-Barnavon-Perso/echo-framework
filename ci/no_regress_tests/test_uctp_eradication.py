# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression pour l'éradication d'UCTP et de window.EchoWM (Chantier P1)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_constants  # noqa: E402
import echo_events  # noqa: E402
import echo_ui  # noqa: E402
import echo_window_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from _test_stubs import load_module_from_path as _shared_load_module_from_path  # noqa: E402


def _load_module_from_path(name: str, file_path: Path):
    return _shared_load_module_from_path(name, file_path, cache=False)


class TestUctpEradicationStatic(unittest.TestCase):
    """Vérifications statiques et d'introspection sur la suppression d'UCTP."""

    def test_echo_events_uctp_methods_removed(self) -> None:
        removed = (
            "emit_execute",
            "call_execute",
            "_wrap_wm_js",
            "_build_uctp_frames",
            "_call_via_socket_caller",
            "_reassemble_uctp_payload",
        )
        for attr in removed:
            self.assertFalse(
                hasattr(echo_events.EchoEvents, attr),
                f"EchoEvents.{attr} devrait avoir été supprimé",
            )

    def test_echo_window_manager_uctp_removed(self) -> None:
        wm = echo_window_manager.EchoWindowManager()
        for attr in (
            "register_exec",
            "_broadcast_execute",
            "emit_js",
            "call_js",
            "_pending_calls",
            "_recent_execs",
        ):
            self.assertFalse(
                hasattr(wm, attr),
                f"EchoWindowManager.{attr} devrait avoir été supprimé",
            )

    def test_echo_constants_uctp_chunk_size_removed(self) -> None:
        self.assertFalse(hasattr(echo_constants, "ECHO_UCTP_CHUNK_SIZE"))

    def test_echo_ui_print_isolation_and_window_echowm_removed(self) -> None:
        self.assertFalse(hasattr(echo_ui.EchoUI, "get_print_isolation_js"))
        media_js = echo_ui.EchoUI.get_media_export_js()
        self.assertNotIn("window.EchoWM", media_js)

    def test_chat_svelte_no_execute_no_new_function(self) -> None:
        chat_svelte = (
            REPO_ROOT
            / "16-docker-echo-webui"
            / "src"
            / "lib"
            / "components"
            / "chat"
            / "Chat.svelte"
        )
        content = chat_svelte.read_text(encoding="utf-8")
        self.assertNotIn("type === 'execute'", content)
        self.assertNotIn("new Function(", content)
        self.assertIn("type === 'echo:print_message'", content)


class TestUctpEradicationAsync(unittest.IsolatedAsyncioTestCase):
    """Tests unitaires asynchrones sur handle_rpc, print_pdf_action et echo_chat_cloned_event."""

    async def test_window_manager_handle_rpc_ignores_rpc_result(self) -> None:
        wm = echo_window_manager.EchoWindowManager()
        res = await wm.handle_rpc(
            user_id="u1",
            payload={"action": "rpc_result", "exec_id": "e1", "result": 1},
        )
        self.assertEqual(res, {"status": "ignored"})

    async def test_print_pdf_action_variants(self) -> None:
        mod = _load_module_from_path(
            "test_print_pdf_action_mod",
            REPO_ROOT / "13-owui-actions" / "print_pdf_action.py",
        )
        action = mod.Action()
        body = {"id": "msg_123", "chat_id": "chat_1"}
        meta = {"chat_id": "chat_1", "message_id": "msg_123"}
        user = {"id": "u1"}

        # 1. Succès
        emitted: list[dict] = []
        called: list[dict] = []

        async def emitter(evt: dict) -> None:
            emitted.append(evt)

        async def caller_ok(evt: dict) -> dict:
            called.append(evt)
            return {"success": True}

        await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter,
            __event_call__=caller_ok,
        )
        self.assertEqual(
            called,
            [
                {
                    "type": "echo:print_message",
                    "data": {"selector": "#message-msg_123"},
                }
            ],
        )
        self.assertTrue(
            any(
                e.get("type") == "status" and e.get("data", {}).get("done") is True
                for e in emitted
            )
        )

        # 2. Échec explicite {"success": False, "error": "boom"}
        emitted_err: list[dict] = []

        async def emitter_err(evt: dict) -> None:
            emitted_err.append(evt)

        async def caller_fail(evt: dict) -> dict:
            return {"success": False, "error": "boom"}

        await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter_err,
            __event_call__=caller_fail,
        )
        self.assertTrue(
            any(
                e.get("type") == "notification"
                and e.get("data", {}).get("type") == "error"
                and "boom" in str(e.get("data", {}).get("content", ""))
                for e in emitted_err
            )
        )

        # 3. Retour None
        emitted_none: list[dict] = []

        async def emitter_none(evt: dict) -> None:
            emitted_none.append(evt)

        async def caller_none(evt: dict) -> None:
            return None

        await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter_none,
            __event_call__=caller_none,
        )
        self.assertTrue(
            any(
                e.get("type") == "notification"
                and e.get("data", {}).get("type") == "error"
                for e in emitted_none
            )
        )

        # 4. __event_call__=None
        emitted_no_call: list[dict] = []

        async def emitter_no_call(evt: dict) -> None:
            emitted_no_call.append(evt)

        res_no_call = await action.action(
            body,
            __user__=user,
            __metadata__=meta,
            __event_emitter__=emitter_no_call,
            __event_call__=None,
        )
        self.assertIsNone(res_no_call)
        self.assertTrue(
            any(
                e.get("type") == "notification"
                and e.get("data", {}).get("type") == "error"
                for e in emitted_no_call
            )
        )

    async def test_echo_chat_cloned_event_hud_sequence(self) -> None:
        mod = _load_module_from_path(
            "test_echo_chat_cloned_event_mod",
            REPO_ROOT / "15-owui-events" / "echo_chat_cloned_event.py",
        )
        sent_payloads: list[tuple[str, dict]] = []

        class _FakeWM:
            async def send_to_user(self, uid: str, payload: dict) -> None:
                sent_payloads.append((uid, payload))

        def _fake_sync(
            user_id,
            orig_chat_id,
            new_chat_id,
            forked_from_msg_id,
            progress_cb,
            live_ids,
            _unused,
            lang,
        ):
            return 0, False

        async def _fake_dup(*args, **kwargs):
            return None

        event_handler = mod.Event()
        payload = {
            "actor": {"id": "user_42"},
            "subject": {"id": "chat_new"},
            "data": {"original_chat_id": "chat_orig"},
        }

        with (
            mock.patch.object(mod, "get_window_manager", return_value=_FakeWM()),
            mock.patch.object(mod, "sync_cloned_session", side_effect=_fake_sync),
            mock.patch.object(mod, "duplicate_session_rag", side_effect=_fake_dup),
        ):
            await event_handler.event(payload, __event_name__="chat.cloned")

        self.assertGreaterEqual(len(sent_payloads), 3)
        self.assertTrue(all(uid == "user_42" for uid, _ in sent_payloads))
        hud_msgs = [p for _, p in sent_payloads]
        self.assertTrue(all(p.get("type") == "echo_clone_hud" for p in hud_msgs))
        actions = [p.get("action") for p in hud_msgs]
        self.assertEqual(actions[0], "mount")
        self.assertIn("update", actions[1:-1])
        self.assertEqual(actions[-1], "close")

    async def test_echo_chat_cloned_event_closes_hud_on_error(self) -> None:
        mod = _load_module_from_path(
            "test_echo_chat_cloned_event_err_mod",
            REPO_ROOT / "15-owui-events" / "echo_chat_cloned_event.py",
        )
        sent_payloads: list[tuple[str, dict]] = []

        class _FakeWM:
            async def send_to_user(self, uid: str, payload: dict) -> None:
                sent_payloads.append((uid, payload))

        def _failing_sync(*args, **kwargs):
            raise RuntimeError("sync boom")

        event_handler = mod.Event()
        payload = {
            "actor": {"id": "user_99"},
            "subject": {"id": "chat_new"},
            "data": {"original_chat_id": "chat_orig"},
        }

        with (
            mock.patch.object(mod, "get_window_manager", return_value=_FakeWM()),
            mock.patch.object(mod, "sync_cloned_session", side_effect=_failing_sync),
        ):
            await event_handler.event(payload, __event_name__="chat.cloned")

        actions = [p.get("action") for _, p in sent_payloads]
        self.assertEqual(actions, ["mount", "close"])
        self.assertTrue(all(uid == "user_99" for uid, _ in sent_payloads))


if __name__ == "__main__":
    unittest.main()
