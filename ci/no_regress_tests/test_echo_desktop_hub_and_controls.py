# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires : UIPI blocking, statut injected, screen_changed et thinking desktop."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import time
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_desktop_hub  # noqa: E402
import echo_desktop_lib  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeRpcWebSocket:
    """WebSocket simulé qui répond aux rpc_req via EchoDesktopHub."""

    def __init__(
        self,
        hub: echo_desktop_hub.EchoDesktopHub,
        user_id: str,
        device_id: str,
        responder,
    ) -> None:
        self._hub = hub
        self._user_id = user_id
        self._device_id = device_id
        self._responder = responder
        self.rpc_requests: List[tuple[str, Dict[str, Any]]] = []

    async def send_text(self, data: str) -> None:
        msg = json.loads(data)
        if msg.get("type") == "rpc_req":
            action = str(msg.get("action") or "")
            params = dict(msg.get("params") or {})
            self.rpc_requests.append((action, params))
            session = self._hub.get_session(self._user_id, self._device_id)
            if session is not None:
                res_payload = self._responder(action, params, session)
                res_msg = {"type": "rpc_res", "req_id": msg["req_id"], **res_payload}

                async def _send_reply() -> None:
                    await self._hub.handle_agent_message(session, res_msg)

                asyncio.get_running_loop().create_task(_send_reply())

    async def send_bytes(self, _data: bytes) -> None:
        return None

    async def close(self, _code: int = 1000, _reason: str = "") -> None:
        return None


class _IsolatedDesktopEnv:
    """Environnement temporaire isolé pour identity.db et EchoDesktopHub."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.users_root = os.path.join(self._tmp.name, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", self.users_root),
        ]

    def __enter__(self) -> "_IsolatedDesktopEnv":
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        echo_desktop_hub.reset_desktop_hub()
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        for p in reversed(self._patches):
            p.stop()
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self._tmp.cleanup()

    @staticmethod
    def pair_device(user_id: str, name: str) -> str:
        sm = echo_state_manager.EchoStateManager(user_id=user_id, chat_id=None)
        pairing = sm.create_desktop_device_pairing(name)
        exchanged = sm.exchange_desktop_pairing_code(
            pairing["pairing_code"], os_info="Windows 11 Pro"
        )
        assert exchanged is not None
        return str(exchanged["device_id"])


class TestDesktopThinkingLevel(unittest.TestCase):
    """Vérifie le niveau de réflexion d'action Desktop et get_thinking_override."""

    def test_act_thinking_level_and_override(self) -> None:
        self.assertEqual(echo_constants.ECHO_DESKTOP_ACT_THINKING_LEVEL, "medium")
        self.assertEqual(echo_constants.ECHO_DESKTOP_INSPECT_THINKING_LEVEL, "high")

        dispatcher = echo_desktop_lib.DesktopToolDispatcher(
            sid="thread_desktop_think",
            device_id="dev_1",
            chat_id="chat_think",
            user_id="u_think",
        )
        # Après initialisation (_last_was_inspect=False), hors fin de tranche -> medium
        self.assertEqual(
            dispatcher.get_thinking_override(is_slice_exhausted=False, last_fn_name="desktop_click"),
            "medium",
        )
        # En fin de tranche -> high
        self.assertEqual(
            dispatcher.get_thinking_override(is_slice_exhausted=True, last_fn_name="desktop_click"),
            "high",
        )
        # Après inspection -> high
        dispatcher._last_was_inspect = True
        self.assertEqual(
            dispatcher.get_thinking_override(is_slice_exhausted=False, last_fn_name="desktop_screenshot"),
            "high",
        )


class TestDesktopUipiAndScreenDiff(unittest.IsolatedAsyncioTestCase):
    """Vérifie statuts injected/success, screen_changed, unchanged_streak et desktop_uipi_blocked."""

    async def _setup_dispatcher(
        self, env: _IsolatedDesktopEnv, uid: str, responder
    ) -> tuple[echo_desktop_lib.DesktopToolDispatcher, _FakeRpcWebSocket]:
        dev_id = env.pair_device(uid, "PC-Test")
        hub = echo_desktop_hub.get_desktop_hub()
        ws = _FakeRpcWebSocket(hub, uid, dev_id, responder)
        await hub.register_agent(
            uid,
            dev_id,
            "PC-Test",
            "Windows 11 Pro",
            ws,
            monitors=[{"id": 0, "name": "Display1", "width": 1920, "height": 1080, "primary": True}],
        )
        await hub.set_mode(uid, dev_id, "agent_control")
        dispatcher = echo_desktop_lib.DesktopToolDispatcher(
            sid="thread_desktop_test",
            device_id=dev_id,
            chat_id="chat_test",
            user_id=uid,
            lang="fr",
        )
        ready = await dispatcher.ensure_engine_ready(open_tab=False)
        self.assertTrue(ready["ok"])
        return dispatcher, ws

    async def test_injected_vs_success_and_screen_changed_true(self) -> None:
        uid = "u_desktop_injected"
        screen_seq = ["SCREEN_INIT", "SCREEN_AFTER_MUTATION", "SCREEN_MANUAL"]
        shot_idx = {"value": 0}

        def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
            if action == "screenshot":
                idx = min(shot_idx["value"], len(screen_seq) - 1)
                shot_idx["value"] += 1
                return {
                    "ok": True,
                    "mime_type": "image/jpeg",
                    "image_base64": screen_seq[idx],
                    "width": 1920,
                    "height": 1080,
                }
            return {"ok": True, "action": action}

        with _IsolatedDesktopEnv() as env:
            dispatcher, _ws = await self._setup_dispatcher(env, uid, _responder)
            dispatcher._unchanged_streak = 1

            parts, used, err_streak, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_click", "args": {"x": 100, "y": 200}, "id": "c1"},
                    {"name": "desktop_type_text", "args": {"text": "hello"}, "id": "c2"},
                    {"name": "desktop_press_key", "args": {"combo": "enter", "return_screenshot": True}, "id": "c3"},
                    {"name": "desktop_wait", "args": {"ms": 100}, "id": "c4"},
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used, 4)
            self.assertEqual(err_streak, 0)
            self.assertEqual(dispatcher._unchanged_streak, 0)

            frs = [p["functionResponse"] for p in parts if "functionResponse" in p]
            self.assertEqual([fr["name"] for fr in frs], [
                "desktop_click",
                "desktop_type_text",
                "desktop_press_key",
                "desktop_wait",
            ])
            for fr in frs[:3]:
                self.assertEqual(fr["response"]["status"], "injected")
                self.assertTrue(fr["response"]["screen_changed"])
                self.assertNotIn("warning", fr["response"])
            self.assertEqual(frs[3]["response"]["status"], "success")
            self.assertNotIn("screen_changed", frs[3]["response"])

            # desktop_screenshot retourne "success" et réinitialise aussi le hash/streak
            dispatcher._unchanged_streak = 2
            parts_shot, used_shot, err_shot, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_screenshot", "args": {}, "id": "s1"},
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used_shot, 1)
            self.assertEqual(err_shot, 0)
            self.assertEqual(dispatcher._unchanged_streak, 0)
            self.assertEqual(
                parts_shot[0]["functionResponse"]["response"]["status"],
                "success",
            )

    async def test_screen_unchanged_streak_escalates_and_resets(self) -> None:
        uid = "u_desktop_unchanged"
        current_screen = {"b64": "SCREEN_STATIC"}

        def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
            if action == "screenshot":
                return {
                    "ok": True,
                    "mime_type": "image/jpeg",
                    "image_base64": current_screen["b64"],
                    "width": 1920,
                    "height": 1080,
                }
            return {"ok": True, "action": action}

        with _IsolatedDesktopEnv() as env:
            dispatcher, _ws = await self._setup_dispatcher(env, uid, _responder)

            # Tour 1 : écran inchangé -> warning présent, _unchanged_streak=1, err_streak=0
            parts1, used1, err1, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_click", "args": {"x": 50, "y": 50, "return_screenshot": True}, "id": "t1_1"},
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used1, 1)
            self.assertEqual(err1, 0)
            self.assertEqual(dispatcher._unchanged_streak, 1)
            resp1 = parts1[0]["functionResponse"]["response"]
            self.assertEqual(resp1["status"], "injected")
            self.assertFalse(resp1["screen_changed"])
            self.assertIn("warning", resp1)
            self.assertNotIn("unchanged_streak", resp1)

            # Tour 2 : écran toujours inchangé avec 2 actions mutantes -> err_streak == len(allowed_calls) == 2
            parts2, used2, err2, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_click", "args": {"x": 60, "y": 60}, "id": "t2_1"},
                    {"name": "desktop_press_key", "args": {"combo": "esc", "return_screenshot": True}, "id": "t2_2"},
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used2, 2)
            self.assertEqual(err2, 2)
            self.assertEqual(dispatcher._unchanged_streak, 2)
            frs2 = [p["functionResponse"] for p in parts2 if "functionResponse" in p]
            self.assertFalse(frs2[0]["response"]["screen_changed"])
            self.assertNotIn("warning", frs2[0]["response"])
            self.assertFalse(frs2[1]["response"]["screen_changed"])
            self.assertIn("warning", frs2[1]["response"])
            self.assertEqual(frs2[1]["response"]["unchanged_streak"], 2)

            # Tour 3 : l'écran change -> _unchanged_streak reset à 0 et err_streak == 0
            current_screen["b64"] = "SCREEN_CHANGED"
            parts3, used3, err3, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_click", "args": {"x": 70, "y": 70, "return_screenshot": True}, "id": "t3_1"},
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used3, 1)
            self.assertEqual(err3, 0)
            self.assertEqual(dispatcher._unchanged_streak, 0)
            resp3 = parts3[0]["functionResponse"]["response"]
            self.assertTrue(resp3["screen_changed"])
            self.assertNotIn("warning", resp3)

    async def test_uipi_blocked_error_mapping(self) -> None:
        uid = "u_desktop_uipi"

        def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
            if action == "screenshot":
                return {
                    "ok": True,
                    "mime_type": "image/jpeg",
                    "image_base64": "SCREEN_UIPI",
                    "width": 1920,
                    "height": 1080,
                }
            return {
                "ok": False,
                "error_code": "desktop_uipi_blocked",
                "error": "raw agent error",
            }

        with _IsolatedDesktopEnv() as env:
            dispatcher, _ws = await self._setup_dispatcher(env, uid, _responder)
            parts, used, err_streak, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_click", "args": {"x": 400, "y": 400}, "id": "u1"},
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used, 1)
            self.assertGreaterEqual(err_streak, 1)
            self.assertIsNone(dispatcher.abort_reason)
            resp = parts[0]["functionResponse"]["response"]
            self.assertEqual(resp["status"], "error")
            self.assertEqual(resp["error_code"], "desktop_uipi_blocked")
            self.assertIn("UIPI", resp["message"])

    async def test_no_automatic_screenshot_without_return_screenshot(self) -> None:
        uid = "u_desktop_no_auto_shot"

        def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
            if action == "screenshot":
                return {
                    "ok": True,
                    "mime_type": "image/jpeg",
                    "image_base64": "INIT_SCREEN",
                    "width": 1920,
                    "height": 1080,
                }
            return {"ok": True, "action": action}

        with _IsolatedDesktopEnv() as env:
            dispatcher, ws = await self._setup_dispatcher(env, uid, _responder)
            ws.rpc_requests.clear()
            dispatcher._unchanged_streak = 1

            parts, used, err_streak, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {"name": "desktop_click", "args": {"x": 120, "y": 240}, "id": "na1"},
                    {"name": "desktop_type_text", "args": {"text": "echo"}, "id": "na2"},
                    {
                        "name": "desktop_press_key",
                        "args": {"combo": "tab", "return_screenshot": False},
                        "id": "na3",
                    },
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used, 3)
            self.assertEqual(err_streak, 0)
            self.assertEqual([act for act, _ in ws.rpc_requests], ["click", "type_text", "press_key"])
            for _act, params in ws.rpc_requests:
                self.assertNotIn("return_screenshot", params)
            self.assertFalse(any("inlineData" in p for p in parts))
            frs = [p["functionResponse"] for p in parts if "functionResponse" in p]
            for fr in frs:
                self.assertNotIn("screen_changed", fr["response"])
            self.assertEqual(dispatcher._unchanged_streak, 1)
            self.assertFalse(dispatcher._last_was_inspect)
            self.assertEqual(
                dispatcher.get_thinking_override(is_slice_exhausted=False, last_fn_name="desktop_click"),
                "medium",
            )

    async def test_return_screenshot_schema_and_opt_in_behavior(self) -> None:
        self.assertEqual(len(echo_desktop_lib.DESKTOP_CONTROL_TOOLS_SCHEMA), 9)  # Inclut desktop_clipboard_read
        for schema in echo_desktop_lib.DESKTOP_CONTROL_TOOLS_SCHEMA:
            props = schema["parameters"]["properties"]
            self.assertIn("return_screenshot", props, schema["name"])
            self.assertEqual(props["return_screenshot"]["type"], "boolean")

        select_mon = next(
            s
            for s in echo_desktop_lib.DESKTOP_OBSERVE_TOOLS_SCHEMA
            if s["name"] == "desktop_select_monitor"
        )
        self.assertIn("return_screenshot", select_mon["parameters"]["properties"])
        self.assertEqual(select_mon["parameters"]["properties"]["return_screenshot"]["type"], "boolean")

        uid = "u_desktop_opt_in_shot"

        def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
            if action == "screenshot":
                return {
                    "ok": True,
                    "mime_type": "image/jpeg",
                    "image_base64": "SCREEN_OPT_IN",
                    "width": 1920,
                    "height": 1080,
                }
            return {"ok": True, "action": action}

        with _IsolatedDesktopEnv() as env:
            dispatcher, ws = await self._setup_dispatcher(env, uid, _responder)
            ws.rpc_requests.clear()
            parts, used, err_streak, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[
                    {
                        "name": "desktop_click",
                        "args": {"x": 300, "y": 400, "return_screenshot": True},
                        "id": "oi1",
                    },
                    {
                        "name": "desktop_wait",
                        "args": {"ms": 50, "return_screenshot": False},
                        "id": "oi2",
                    },
                ],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used, 2)
            self.assertEqual(err_streak, 0)
            self.assertEqual([act for act, _ in ws.rpc_requests], ["click", "wait", "screenshot"])
            for _act, params in ws.rpc_requests:
                self.assertNotIn("return_screenshot", params)
            inline_parts = [p["inlineData"] for p in parts if "inlineData" in p]
            self.assertEqual([ip["mimeType"] for ip in inline_parts], ["image/jpeg"])
            self.assertTrue(dispatcher._last_was_inspect)
            self.assertEqual(
                dispatcher.get_thinking_override(is_slice_exhausted=False, last_fn_name="desktop_click"),
                "high",
            )


class _FakeWebSocket:
    def __init__(self, delay_sec: float = 0.0, fail: bool = False) -> None:
        self.delay_sec = delay_sec
        self.fail = fail
        self.sent_texts: list[str] = []
        self.sent_bytes: list[bytes] = []
        self.closed_calls: list[tuple[int, str]] = []

    async def send_text(self, data: str) -> None:
        self.sent_texts.append(data)

    async def send_bytes(self, data: bytes) -> None:
        if self.delay_sec > 0:
            await asyncio.sleep(self.delay_sec)
        if self.fail:
            raise RuntimeError("ws_send_failed")
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_calls.append((code, reason))


class TestEchoDesktopHubAudio(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()

    async def test_webm_init_capture_late_replay_and_cluster_alignment(self) -> None:
        hub = echo_desktop_hub.get_desktop_hub()
        agent_ws = _FakeWebSocket()
        sub1 = _FakeWebSocket()
        sub2 = _FakeWebSocket()

        session = await hub.register_agent("u1", "dev1", "PC", "Win11", agent_ws)
        await hub.set_mode("u1", "dev1", "user_view")
        await hub.subscribe_audio("u1", "dev1", "s1", sub1)

        ebml_part1 = b"\x1a\x45\xdf\xa3" + (b"H" * 36)
        ebml_part2 = b"TRACKS_META"
        cluster1 = b"\x1f\x43\xb6\x75" + b"AUDIO_CLUSTER_1"

        await hub.handle_agent_binary(session, b"\x02" + ebml_part1)
        self.assertIsNone(session.audio_init_segment)

        await hub.handle_agent_binary(session, b"\x02" + ebml_part2 + cluster1)
        self.assertEqual(session.audio_init_segment, ebml_part1 + ebml_part2)
        self.assertEqual(sub1.sent_bytes, [ebml_part1, ebml_part2 + cluster1])

        # Un 2e abonné reçoit l'en-tête WebM en différé et attend le prochain Cluster.
        await hub.subscribe_audio("u1", "dev1", "s2", sub2)
        self.assertEqual(sub2.sent_bytes, [ebml_part1 + ebml_part2])
        self.assertIn("s2", session._audio_awaiting_cluster)

        # Fragment sans début de Cluster : ignoré uniquement pour s2.
        await hub.handle_agent_binary(session, b"\x02CONT_TAIL")
        self.assertEqual(len(sub1.sent_bytes), 3)
        self.assertEqual(len(sub2.sent_bytes), 1)

        # Fragment contenant un nouveau Cluster : s2 reçoit à partir du tag Cluster.
        cluster2 = b"\x1f\x43\xb6\x75" + b"AUDIO_CLUSTER_2"
        await hub.handle_agent_binary(session, b"\x02OLD_TAIL" + cluster2)
        self.assertNotIn("s2", session._audio_awaiting_cluster)
        self.assertEqual(sub2.sent_bytes[1], cluster2)

        # Désabonnement complet : reset du cache d'en-tête.
        await hub.unsubscribe_audio("u1", "dev1", "s1")
        self.assertIsNotNone(session.audio_init_segment)
        await hub.unsubscribe_audio("u1", "dev1", "s2")
        self.assertIsNone(session.audio_init_segment)
        self.assertEqual(session._audio_awaiting_cluster, set())

    async def test_parallel_audio_broadcast_does_not_stall_fast_listener(self) -> None:
        hub = echo_desktop_hub.get_desktop_hub()
        agent_ws = _FakeWebSocket()
        fast_ws = _FakeWebSocket()
        slow_ws = _FakeWebSocket(delay_sec=0.35)

        session = await hub.register_agent("u2", "dev2", "PC2", "Win11", agent_ws)
        await hub.set_mode("u2", "dev2", "user_view")
        await hub.subscribe_audio("u2", "dev2", "fast", fast_ws)
        await hub.subscribe_audio("u2", "dev2", "slow", slow_ws)

        with mock.patch.object(echo_desktop_hub, "DESKTOP_AUDIO_SEND_TIMEOUT_SEC", 0.1):
            t0 = time.monotonic()
            await hub.handle_agent_binary(session, b"\x02OPUS_FRAME")
            elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 0.25)
        self.assertEqual(fast_ws.sent_bytes, [b"OPUS_FRAME"])
        self.assertIn("fast", session.audio_subscribers)
        self.assertNotIn("slow", session.audio_subscribers)
        self.assertIn((1011, "slow_listener"), slow_ws.closed_calls)

    async def test_state_sync_audio_error_and_confirmed_stop_close_subscribers(self) -> None:
        hub = echo_desktop_hub.get_desktop_hub()
        agent_ws = _FakeWebSocket()
        sub_ws = _FakeWebSocket()

        session = await hub.register_agent("u3", "dev3", "PC3", "Win11", agent_ws)
        await hub.set_mode("u3", "dev3", "user_view")
        await hub.subscribe_audio("u3", "dev3", "s1", sub_ws)

        # Faux positif évité : state_sync intermédiaire sans audio_error ni confirmation préalable.
        await hub.handle_agent_message(session, {"type": "state_sync", "audio_active": False})
        self.assertIn("s1", session.audio_subscribers)
        self.assertEqual(sub_ws.closed_calls, [])

        # Avec audio_error explicite : fermeture immédiate 1011.
        await hub.handle_agent_message(
            session,
            {"type": "state_sync", "audio_active": False, "audio_error": "wasapi_init_failed"},
        )
        self.assertEqual(session.audio_subscribers, {})
        self.assertEqual(sub_ws.closed_calls, [(1011, "audio_unavailable")])

        # Après confirmation audio_active=True, un arrêt ultérieur audio_active=False ferme aussi les abonnés.
        sub_ws2 = _FakeWebSocket()
        await hub.subscribe_audio("u3", "dev3", "s2", sub_ws2)
        await hub.handle_agent_message(session, {"type": "state_sync", "audio_active": True})
        self.assertTrue(session._audio_confirmed_active)
        await hub.handle_agent_message(session, {"type": "state_sync", "audio_active": False})
        self.assertEqual(session.audio_subscribers, {})
        self.assertEqual(sub_ws2.closed_calls, [(1011, "audio_unavailable")])


class TestEchoDesktopSessionLock(unittest.TestCase):
    """Vérifie session_locked, _apply_mode_abort, _is_forbidden_key_text et _build_rpc_params."""

    def _make_session(self) -> echo_desktop_hub.DesktopAgentSession:
        return echo_desktop_hub.DesktopAgentSession(
            device_id="dev-1",
            user_id="user-1",
            name="PC-Test",
            os_info="Windows 11",
            ws=mock.MagicMock(),
        )

    def _make_dispatcher(self) -> echo_desktop_lib.DesktopToolDispatcher:
        return echo_desktop_lib.DesktopToolDispatcher(
            sid="sub-1",
            device_id="dev-1",
            chat_id="chat-1",
            user_id="user-1",
            lang="fr",
        )

    def test_hub_state_sync_updates_session_locked_bool_only(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        session = self._make_session()
        self.assertFalse(session.session_locked)
        self.assertFalse(session.to_live_dict()["session_locked"])

        # Valeurs non booléennes ignorées (doit rester False)
        for invalid_val in ("true", 1, 0, None, []):
            asyncio.run(
                hub.handle_agent_message(
                    session,
                    {"type": "state_sync", "session_locked": invalid_val},
                )
            )
            self.assertFalse(session.session_locked)
            self.assertFalse(session.to_live_dict()["session_locked"])

        # Valeur booléenne True acceptée
        live = asyncio.run(
            hub.handle_agent_message(
                session,
                {"type": "state_sync", "session_locked": True},
            )
        )
        self.assertIsNotNone(live)
        self.assertTrue(session.session_locked)
        self.assertTrue(session.to_live_dict()["session_locked"])
        self.assertTrue(live["session_locked"])

        # Valeur booléenne False acceptée
        live = asyncio.run(
            hub.handle_agent_message(
                session,
                {"type": "state_sync", "session_locked": False},
            )
        )
        self.assertFalse(session.session_locked)
        self.assertFalse(live["session_locked"])

    def test_apply_mode_abort_session_locked(self) -> None:
        dispatcher = self._make_dispatcher()
        self.assertEqual(
            dispatcher._apply_mode_abort("desktop_session_locked"),
            "desktop_session_locked",
        )

    def test_is_forbidden_key_text(self) -> None:
        self.assertTrue(echo_desktop_lib._is_forbidden_key_text("^C"))
        self.assertTrue(echo_desktop_lib._is_forbidden_key_text("^M"))
        self.assertTrue(echo_desktop_lib._is_forbidden_key_text("\x1b[D"))
        self.assertFalse(echo_desktop_lib._is_forbidden_key_text("echo ^C"))
        self.assertFalse(echo_desktop_lib._is_forbidden_key_text("abc"))

    def test_build_rpc_params_press_key_repeat_clamping(self) -> None:
        dispatcher = self._make_dispatcher()
        params_max, _ = dispatcher._build_rpc_params(
            "desktop_press_key", {"combo": "left", "repeat": 99}
        )
        self.assertEqual(params_max["combo"], "left")
        self.assertEqual(params_max["repeat"], 50)

        params_min, _ = dispatcher._build_rpc_params(
            "desktop_press_key", {"combo": "left", "repeat": 0}
        )
        self.assertEqual(params_min["combo"], "left")
        self.assertEqual(params_min["repeat"], 1)


if __name__ == "__main__":
    unittest.main()
