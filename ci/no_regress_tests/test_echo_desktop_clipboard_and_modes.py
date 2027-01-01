# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Lot 1 : mode remote_console et switch Clipboard."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from _test_isolation import ModuleIsolationGuard  # noqa: E402


REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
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


from _test_stubs import load_module_with_stubs as _shared_load_module_with_stubs  # noqa: E402


def _load_module_with_stubs(
    mod_name: str,
    file_path: Path,
    stubs: dict[str, types.ModuleType],
):
    return _shared_load_module_with_stubs(
        mod_name, file_path, stubs, include_sqlalchemy_stubs=False
    )


def _load_desktop_router_module():
    mod_name = "echo_test_desktop_clipboard_router"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_default", role="user")

    async def _default_ws_auth(_websocket):
        return (types.SimpleNamespace(id="u_default", role="user"), "cid_def")

    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    http_utils_stub = types.ModuleType("echo_server.echo.http_utils")
    http_utils_stub.get_echo_verified_user = _default_user
    http_utils_stub.authenticate_echo_websocket = _default_ws_auth

    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    return _load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "desktop.py",
        {
            "open_webui": owui_pkg,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.http_utils": http_utils_stub,
            "echo_server.echo.runtime": runtime_stub,
        },
    )


def _load_desktop_engine_tool_module():
    mod_name = "echo_test_desktop_engine_tool"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    subagent_stub = types.ModuleType("echo_subagent_hub")
    subagent_stub.EchoSubagentController = object
    subagent_stub.validate_or_create_sub_sid = (
        lambda sub_sid=None, prefix="thread": sub_sid or f"{prefix}_1"
    )
    return _load_module_with_stubs(
        mod_name,
        TOOLS_DIR / "desktop_engine_tool.py",
        {"echo_subagent_hub": subagent_stub},
    )


class _FakeWebSocket:
    """WebSocket asynchrone minimal pour tester EchoDesktopHub."""

    def __init__(self) -> None:
        self.sent_texts: list[str] = []
        self.sent_bytes: list[bytes] = []
        self.closed_calls: list[tuple[int, str]] = []

    async def send_text(self, data: str) -> None:
        self.sent_texts.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_calls.append((code, reason))

    def json_messages(self) -> list[dict]:
        return [json.loads(raw) for raw in self.sent_texts]


class TestDesktopConstantsLot1(unittest.TestCase):
    """Vérifie les constantes 6 modes et clipboard_read."""

    def test_six_modes_and_mutating_actions(self) -> None:
        self.assertEqual(
            echo_constants.DESKTOP_MODE_REMOTE_CONSOLE,
            "remote_console",
        )
        self.assertEqual(
            echo_constants.DESKTOP_MODES,
            (
                "local_only",
                "remote_console",
                "user_view",
                "agent_view",
                "user_control",
                "agent_control",
            ),
        )
        self.assertEqual(
            echo_constants.DESKTOP_TERMINAL_ALLOWED_MODES,
            frozenset({
                "remote_console",
                "user_view",
                "agent_view",
                "user_control",
                "agent_control",
            }),
        )
        self.assertNotIn(
            "remote_console",
            echo_constants.DESKTOP_VIEWER_ALLOWED_MODES,
        )
        self.assertNotIn(
            "remote_console",
            echo_constants.DESKTOP_AI_OBSERVE_MODES,
        )
        self.assertIn(
            "clipboard_read", echo_constants.DESKTOP_MUTATING_ACTIONS
        )
        self.assertIn(
            "clipboard_write", echo_constants.DESKTOP_MUTATING_ACTIONS
        )


class TestDesktopHubClipboardAndRemoteConsole(
    unittest.IsolatedAsyncioTestCase
):
    """Vérifie le Hub WSS sur remote_console et le switch clipboard."""

    async def test_remote_console_cuts_streams_and_blocks_rpc(
        self,
    ) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        agent_ws = _FakeWebSocket()
        v_ws = _FakeWebSocket()
        a_ws = _FakeWebSocket()

        session = await hub.register_agent(
            user_id="u_rc",
            device_id="desk_rc1",
            name="PC Remote",
            os_info="Windows 11",
            ws=agent_ws,
        )
        self.assertFalse(session.clipboard_enabled)
        self.assertFalse(session.to_live_dict()["clipboard_enabled"])

        await hub.set_mode("u_rc", "desk_rc1", "agent_view", chat_id="chat_1")
        await hub.set_clipboard_enabled("u_rc", "desk_rc1", True)
        await hub.subscribe_video("u_rc", "desk_rc1", "v1", v_ws)
        await hub.subscribe_audio("u_rc", "desk_rc1", "a1", a_ws)

        live = await hub.set_mode("u_rc", "desk_rc1", "remote_console")
        self.assertEqual(live["mode"], "remote_console")
        self.assertIsNone(session.bound_chat_id)
        self.assertFalse(session.clipboard_enabled)
        self.assertEqual(session.video_subscribers, {})
        self.assertEqual(session.audio_subscribers, {})
        self.assertFalse(session.audio_active)
        self.assertEqual(v_ws.closed_calls, [(4023, "desktop_remote_console")])
        self.assertEqual(a_ws.closed_calls, [(4023, "desktop_remote_console")])

        sent_types = [m["type"] for m in agent_ws.json_messages()]
        self.assertIn("stream_stop", sent_types)
        self.assertIn("audio_stop", sent_types)

        with self.assertRaises(
            echo_desktop_hub.DesktopAccessDeniedError
        ) as cv:
            await hub.subscribe_video(
                "u_rc", "desk_rc1", "v2", _FakeWebSocket()
            )
        self.assertEqual(cv.exception.status_code, 423)
        self.assertEqual(cv.exception.error_code, "desktop_remote_console")

        with self.assertRaises(
            echo_desktop_hub.DesktopAccessDeniedError
        ) as ca:
            await hub.subscribe_audio(
                "u_rc", "desk_rc1", "a2", _FakeWebSocket()
            )
        self.assertEqual(ca.exception.status_code, 423)
        self.assertEqual(ca.exception.error_code, "desktop_remote_console")

        with self.assertRaises(
            echo_desktop_hub.DesktopAccessDeniedError
        ) as cr:
            await hub.send_rpc("u_rc", "desk_rc1", "screenshot", {})
        self.assertEqual(cr.exception.status_code, 423)
        self.assertEqual(cr.exception.error_code, "desktop_remote_console")

        await hub.set_mode("u_rc", "desk_rc1", "local_only")
        self.assertFalse(session.clipboard_enabled)

    async def test_clipboard_toggle_paste_sync_and_rpc_gates(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()

        class _AutoReplyingWS(_FakeWebSocket):
            async def send_text(self, data: str) -> None:
                await super().send_text(data)
                msg = json.loads(data)
                if msg.get("type") == "rpc_req":
                    asyncio.get_running_loop().call_soon(
                        lambda m=msg: asyncio.create_task(
                            hub.handle_agent_message(
                                session,
                                {
                                    "type": "rpc_res",
                                    "req_id": m["req_id"],
                                    "ok": True,
                                    "result": {
                                        "action": m["action"],
                                        "text": "copied_val",
                                        "length": 10,
                                    },
                                },
                            )
                        )
                    )

        agent_ws = _AutoReplyingWS()
        viewer_ws = _FakeWebSocket()
        session = await hub.register_agent(
            user_id="u_cb",
            device_id="desk_cb1",
            name="PC Clip",
            os_info="Windows 11",
            ws=agent_ws,
        )

        # local_only refuse set_clipboard_enabled
        with self.assertRaises(
            echo_desktop_hub.DesktopAccessDeniedError
        ) as c0:
            await hub.set_clipboard_enabled("u_cb", "desk_cb1", True)
        self.assertEqual(c0.exception.status_code, 423)
        self.assertEqual(c0.exception.error_code, "desktop_local_only")

        await hub.set_mode("u_cb", "desk_cb1", "user_control")
        await hub.subscribe_video("u_cb", "desk_cb1", "v1", viewer_ws)

        # OFF par défaut : paste rejeté, text accepté, clipboard_sync ignoré
        self.assertFalse(
            await hub.forward_ui_input(
                "u_cb", "desk_cb1", {"type": "paste", "text": "secret"}
            )
        )
        self.assertTrue(
            await hub.forward_ui_input(
                "u_cb", "desk_cb1", {"type": "text", "text": "ê"}
            )
        )
        await hub.handle_agent_message(
            session, {"type": "clipboard_sync", "text": "ignored"}
        )
        self.assertEqual(viewer_ws.sent_texts, [])

        # Activation via set_clipboard_enabled(True)
        live_on = await hub.set_clipboard_enabled("u_cb", "desk_cb1", True)
        self.assertTrue(live_on["clipboard_enabled"])
        self.assertEqual(
            agent_ws.json_messages()[-1],
            {"type": "set_clipboard", "enabled": True},
        )
        self.assertTrue(
            await hub.forward_ui_input(
                "u_cb", "desk_cb1", {"type": "paste", "text": "hello"}
            )
        )

        # Relais clipboard_sync uniquement en user_control + clipboard_enabled
        oversized = "x" * 270000
        await hub.handle_agent_message(
            session, {"type": "clipboard_sync", "text": oversized}
        )
        self.assertEqual(len(viewer_ws.sent_texts), 1)
        relayed = json.loads(viewer_ws.sent_texts[0])
        self.assertEqual(relayed["type"], "clipboard_sync")
        self.assertEqual(len(relayed["text"]), 262144)

        # Hors user_control : pas de relais clipboard_sync
        await hub.set_mode("u_cb", "desk_cb1", "agent_view")
        await hub.handle_agent_message(
            session, {"type": "clipboard_sync", "text": "not_relayed"}
        )
        self.assertEqual(len(viewer_ws.sent_texts), 1)

        # agent_view + clipboard_enabled=True refuse clipboard_read
        with self.assertRaises(
            echo_desktop_hub.DesktopAccessDeniedError
        ) as av:
            await hub.send_rpc("u_cb", "desk_cb1", "clipboard_read", {})
        self.assertEqual(av.exception.status_code, 423)
        self.assertEqual(av.exception.error_code, "desktop_observe_only")

        # state_sync met à jour clipboard_enabled et reset bound_chat_id
        session.bound_chat_id = "chat_x"
        await hub.handle_agent_message(
            session,
            {
                "type": "state_sync",
                "mode": "remote_console",
                "clipboard_enabled": False,
            },
        )
        self.assertIsNone(session.bound_chat_id)
        self.assertFalse(session.clipboard_enabled)

        # remote_console refuse set_clipboard_enabled
        with self.assertRaises(
            echo_desktop_hub.DesktopAccessDeniedError
        ) as crc:
            await hub.set_clipboard_enabled("u_cb", "desk_cb1", True)
        self.assertEqual(crc.exception.status_code, 423)
        self.assertEqual(crc.exception.error_code, "desktop_remote_console")

        # agent_control + clipboard_enabled=False -> 423 disabled
        await hub.set_mode("u_cb", "desk_cb1", "agent_control")
        for act, params in (
            ("clipboard_write", {"text": "abc"}),
            ("clipboard_read", {}),
        ):
            with self.assertRaises(
                echo_desktop_hub.DesktopAccessDeniedError
            ) as c_dis:
                await hub.send_rpc("u_cb", "desk_cb1", act, params)
            self.assertEqual(c_dis.exception.status_code, 423)
            self.assertEqual(
                c_dis.exception.error_code, "desktop_clipboard_disabled"
            )

        # agent_control + clipboard_enabled=True -> succès
        await hub.set_clipboard_enabled("u_cb", "desk_cb1", True)
        r_w = await hub.send_rpc(
            "u_cb", "desk_cb1", "clipboard_write", {"text": "abc"}
        )
        r_r = await hub.send_rpc("u_cb", "desk_cb1", "clipboard_read", {})
        self.assertTrue(r_w["ok"])
        self.assertTrue(r_r["ok"])
        self.assertEqual(r_r["text"], "copied_val")


class TestDesktopLibAndToolClipboard(unittest.IsolatedAsyncioTestCase):
    """Vérifie echo_desktop_lib et desktop_engine_tool."""

    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()

    def tearDown(self) -> None:
        echo_desktop_hub.reset_desktop_hub()

    async def test_dispatcher_tool_filtering_and_resolve_remote_console(
        self,
    ) -> None:
        hub = echo_desktop_hub.get_desktop_hub()
        agent_ws = _FakeWebSocket()
        session = await hub.register_agent(
            user_id="u_lib",
            device_id="desk_lib1",
            name="PC Lib",
            os_info="Windows 11",
            ws=agent_ws,
        )
        fake_rows = [
            {
                "device_id": "desk_lib1",
                "name": "PC Lib",
                "os_info": "Windows 11",
                "agent_version": "6.42.4.1",
                "token_expired": False,
                "last_seen_at": 100,
                "revoked_at": 0,
            }
        ]
        sm_mock = mock.MagicMock()
        sm_mock.list_desktop_devices.return_value = fake_rows

        await hub.set_mode("u_lib", "desk_lib1", "remote_console")
        with mock.patch.object(
            echo_desktop_lib, "EchoStateManager", return_value=sm_mock
        ):
            listed = echo_desktop_lib.list_user_desktops("u_lib")
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["mode"], "remote_console")
            self.assertFalse(listed[0]["clipboard_enabled"])

            dev, err_c, err_m = echo_desktop_lib.resolve_target_desktop(
                "u_lib",
                require_online=True,
                require_ai_observe=True,
            )
            self.assertIsNone(dev)
            self.assertEqual(err_c, "desktop_remote_console")
            self.assertIn("Remote Console", err_m or "")

        await hub.set_mode("u_lib", "desk_lib1", "agent_control")
        disp = echo_desktop_lib.DesktopToolDispatcher(
            sid="thread_desktop_1",
            device_id="desk_lib1",
            chat_id="chat_1",
            user_id="u_lib",
            lang="fr",
            device_name="PC Lib",
        )
        names_off = {d["name"] for d in disp.get_tool_declarations()}
        self.assertNotIn("desktop_clipboard_write", names_off)
        self.assertNotIn("desktop_clipboard_read", names_off)
        self.assertIn("desktop_click", names_off)

        await hub.set_clipboard_enabled("u_lib", "desk_lib1", True)
        names_on = {d["name"] for d in disp.get_tool_declarations()}
        self.assertIn("desktop_clipboard_write", names_on)
        self.assertIn("desktop_clipboard_read", names_on)

        # Désactivation en vol : execute_tool_calls remonte
        # desktop_clipboard_disabled
        await hub.set_clipboard_enabled("u_lib", "desk_lib1", False)
        parts_err, _, streak, _, _ = await disp.execute_tool_calls(
            [{"name": "desktop_clipboard_read", "args": {}, "id": "c1"}],
            remaining_slice_calls=5,
            current_model_key="MODEL_APOLLO",
            history=[],
        )
        self.assertEqual(streak, 1)
        fr_err = parts_err[0]["functionResponse"]["response"]
        self.assertEqual(fr_err["status"], "error")
        self.assertEqual(fr_err["error_code"], "desktop_clipboard_disabled")

        # Réactivation + mock send_rpc -> desktop_clipboard_read retourne
        # status="success"
        await hub.set_clipboard_enabled("u_lib", "desk_lib1", True)
        with mock.patch.object(
            hub,
            "send_rpc",
            new=mock.AsyncMock(
                return_value={
                    "ok": True,
                    "action": "clipboard_read",
                    "text": "abc",
                    "length": 3,
                }
            ),
        ):
            parts_ok, _, streak_ok, _, _ = await disp.execute_tool_calls(
                [{"name": "desktop_clipboard_read", "args": {}, "id": "c2"}],
                remaining_slice_calls=5,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
        self.assertEqual(streak_ok, 0)
        fr_ok = parts_ok[0]["functionResponse"]["response"]
        self.assertEqual(fr_ok["status"], "success")
        self.assertEqual(fr_ok["text"], "abc")

        # Passage en remote_console durant execute_tool_calls -> abort_reason
        await hub.set_mode("u_lib", "desk_lib1", "remote_console")
        self.assertEqual(session.mode, "remote_console")
        parts_rc, _, _, _, _ = await disp.execute_tool_calls(
            [{"name": "desktop_screenshot", "args": {}, "id": "c3"}],
            remaining_slice_calls=5,
            current_model_key="MODEL_APOLLO",
            history=[],
        )
        self.assertEqual(disp.abort_reason, "desktop_remote_console")
        self.assertEqual(
            parts_rc[0]["functionResponse"]["response"]["error_code"],
            "desktop_remote_console",
        )

    async def test_desktop_engine_tool_list_exposes_clipboard_enabled(
        self,
    ) -> None:
        tool_mod = _load_desktop_engine_tool_module()
        tools_obj = tool_mod.Tools()
        fake_devs = [
            {
                "device_id": "desk_t1",
                "name": "PC Test",
                "os_info": "Windows 11",
                "online": True,
                "mode": "user_control",
                "ai_can_observe": True,
                "ai_can_control": False,
                "clipboard_enabled": True,
                "session_locked": False,
                "monitor_id": 0,
                "monitors": [{"id": 0, "primary": True}],
                "bound_chat_id": "",
                "token_expired": False,
            }
        ]
        with mock.patch.object(
            tool_mod, "list_user_desktops", return_value=fake_devs
        ):
            res = await tools_obj.list_desktop_devices(
                __user__={"id": "u_t"},
                __metadata__={"chat_id": "c_t"},
            )
        self.assertIn("clipboard_enabled=`True`", res["text"])
        self.assertTrue(res["status"]["devices"][0]["clipboard_enabled"])


class TestDesktopRouterClipboardAndRemoteConsole(unittest.TestCase):
    """Vérifie PATCH /mode (remote_console) et PATCH /clipboard."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.router_mod = _load_desktop_router_module()

    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self.current_user = types.SimpleNamespace(id="user_r1", role="user")
        self.wm_mock = mock.MagicMock()
        self.wm_mock.broadcast_desktop_state = mock.AsyncMock()

        self.app = FastAPI()
        self.app.include_router(
            self.router_mod.router, prefix="/echo/v1/desktop"
        )
        self.app.dependency_overrides[
            self.router_mod.get_echo_verified_user
        ] = lambda: self.current_user

    def tearDown(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()

    def test_merge_view_and_clipboard_and_remote_console_routes(self) -> None:
        offline = self.router_mod._merge_device_view(
            {"device_id": "desk_1", "default_mode": "local_only"}, None
        )
        self.assertFalse(offline["clipboard_enabled"])
        online = self.router_mod._merge_device_view(
            {"device_id": "desk_1", "default_mode": "local_only"},
            {"online": True, "mode": "user_control",
             "clipboard_enabled": True},
        )
        self.assertTrue(online["clipboard_enabled"])

        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            with (
                mock.patch.object(
                    echo_constants, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(
                    echo_state_manager, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    echo_db_schema, "ECHO_USERS_ROOT", users_root
                ),
                mock.patch.object(
                    self.router_mod,
                    "get_window_manager",
                    return_value=self.wm_mock,
                ),
            ):
                with TestClient(self.app) as client:
                    r_dev = client.post(
                        "/echo/v1/desktop/devices", json={"name": "PC Route"}
                    )
                    self.assertEqual(r_dev.status_code, 200)
                    code = r_dev.json()["pairing_code"]
                    dev_id = r_dev.json()["device_id"]

                    r_ex = client.post(
                        "/echo/v1/desktop/agent/exchange",
                        json={"pairing_code": code, "os_info": "Win11"},
                    )
                    self.assertEqual(r_ex.status_code, 200)
                    token = r_ex.json()["token"]

                    # Hors ligne -> 409
                    r_off = client.patch(
                        f"/echo/v1/desktop/devices/{dev_id}/clipboard",
                        json={"enabled": True},
                    )
                    self.assertEqual(r_off.status_code, 409)

                    with client.websocket_connect(
                        "/echo/v1/desktop/agent/connect"
                    ) as agent_ws:
                        agent_ws.send_text(
                            json.dumps({"type": "hello", "token": token})
                        )
                        ready = json.loads(agent_ws.receive_text())
                        self.assertEqual(ready["type"], "ready")

                        # En local_only -> 423
                        r_loc = client.patch(
                            f"/echo/v1/desktop/devices/{dev_id}/clipboard",
                            json={"enabled": True},
                        )
                        self.assertEqual(r_loc.status_code, 423)

                        # Passage en remote_console -> 200
                        r_rc = client.patch(
                            f"/echo/v1/desktop/devices/{dev_id}/mode",
                            json={"mode": "remote_console"},
                        )
                        self.assertEqual(r_rc.status_code, 200)
                        self.assertEqual(
                            r_rc.json()["device"]["mode"], "remote_console"
                        )
                        msg_mode = json.loads(agent_ws.receive_text())
                        self.assertEqual(msg_mode["type"], "set_mode")
                        self.assertEqual(msg_mode["mode"], "remote_console")

                        # Activation clipboard en remote_console -> 423
                        r_cb_rc = client.patch(
                            f"/echo/v1/desktop/devices/{dev_id}/clipboard",
                            json={"enabled": True},
                        )
                        self.assertEqual(r_cb_rc.status_code, 423)

                        # Passage en user_control -> 200
                        r_uc = client.patch(
                            f"/echo/v1/desktop/devices/{dev_id}/mode",
                            json={"mode": "user_control"},
                        )
                        self.assertEqual(r_uc.status_code, 200)
                        self.assertEqual(
                            r_uc.json()["device"]["mode"], "user_control"
                        )
                        msg_uc = json.loads(agent_ws.receive_text())
                        self.assertEqual(msg_uc["type"], "set_mode")
                        self.assertEqual(msg_uc["mode"], "user_control")

                        # Activation clipboard en user_control -> 200
                        r_cb = client.patch(
                            f"/echo/v1/desktop/devices/{dev_id}/clipboard",
                            json={"enabled": True},
                        )
                        self.assertEqual(r_cb.status_code, 200)
                        self.assertTrue(
                            r_cb.json()["device"]["clipboard_enabled"]
                        )
                        msg_cb = json.loads(agent_ws.receive_text())
                        self.assertEqual(
                            msg_cb, {"type": "set_clipboard", "enabled": True}
                        )

                        # Isolation autre utilisateur -> 404
                        self.current_user = types.SimpleNamespace(
                            id="user_other", role="user"
                        )
                        r_404 = client.patch(
                            f"/echo/v1/desktop/devices/{dev_id}/clipboard",
                            json={"enabled": False},
                        )
                        self.assertEqual(r_404.status_code, 404)


if __name__ == "__main__":
    unittest.main()
