# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires consoles PTY PowerShell Windows, PanelTab et routeur /echo/v1/terminals."""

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
import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from pydantic import ValidationError

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_constants  # noqa: E402
import echo_desktop_hub  # noqa: E402
import echo_terminals  # noqa: E402
from echo_db_schema import DB_KIND_IDENTITY, DB_KIND_SESSION, ensure_db  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from _test_stubs import load_chat_views_module as _shared_load_chat_views_module, load_module_with_stubs as _load_module_with_stubs, load_terminals_router_module as _shared_load_terminals_router_module  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_chat_views_module():
    return _shared_load_chat_views_module("echo_test_lot2_chat_views")


def _load_terminals_router_module():
    return _shared_load_terminals_router_module("echo_test_lot2_terminals_router")


def _load_code_executor_tool():
    wm_stub = types.ModuleType("echo_window_manager")
    wm_stub.get_window_manager = lambda: mock.MagicMock(
        open_tab=mock.AsyncMock(),
        broadcast_terminal_state=mock.AsyncMock(),
    )
    events_stub = types.ModuleType("echo_events")
    events_stub.EchoEvents = lambda *a, **kw: types.SimpleNamespace(
        status=mock.AsyncMock(),
        running=mock.AsyncMock(),
        error=mock.AsyncMock(),
        major=mock.AsyncMock(),
        clear_running=mock.AsyncMock(),
    )
    return _load_module_with_stubs(
        "echo_test_lot2_code_executor_tool",
        TOOLS_DIR / "code_executor_tool.py",
        {
            "echo_window_manager": wm_stub,
            "echo_events": events_stub,
        },
    )


class _FakeAgentWebSocket:
    """Simule la WebSocket de l'agent Go connecté au Hub."""

    def __init__(self, hub: echo_desktop_hub.EchoDesktopHub, on_binary=None, on_rpc=None):
        self.hub = hub
        self.on_binary = on_binary
        self.on_rpc = on_rpc
        self.sent_json: list[dict] = []
        self.sent_binary: list[bytes] = []
        self.closed_calls: list[tuple] = []
        self.session = None

    async def send_text(self, raw: str) -> None:
        msg = json.loads(raw)
        self.sent_json.append(msg)
        if msg.get("type") == "rpc_req" and self.session is not None:
            req_id = msg["req_id"]
            action = msg.get("action")
            params = msg.get("params") or {}
            res = {"ok": True, "result": {}}
            if self.on_rpc is not None:
                res = self.on_rpc(action, params)
            reply = {"type": "rpc_res", "req_id": req_id, **res}
            asyncio.get_running_loop().call_soon(
                lambda r=reply: asyncio.create_task(self.hub.handle_agent_message(self.session, r))
            )

    async def send_bytes(self, data: bytes) -> None:
        self.sent_binary.append(data)
        if self.on_binary is not None and self.session is not None:
            sid, raw_bytes, ok = echo_desktop_hub.unpack_terminal_frame(data)
            if ok:
                await self.on_binary(sid, raw_bytes)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_calls.append((code, reason))


class _FakeSubscriberWebSocket:
    """Simule un client WS XTerminal abonné à une session Windows."""

    def __init__(self):
        self.texts: list[str] = []
        self.binaries: list[bytes] = []
        self.closed: list[tuple] = []

    async def send_text(self, raw: str) -> None:
        self.texts.append(raw)

    async def send_bytes(self, data: bytes) -> None:
        self.binaries.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append((code, reason))


class TestWindowsTerminalConstantsAndFraming(unittest.TestCase):
    def test_constants_and_binary_framing_roundtrip(self) -> None:
        self.assertEqual(echo_constants.TERMINAL_SESSION_PREFIX_WINDOWS, "wint_")
        self.assertEqual(echo_constants.TERMINAL_MAX_WINDOWS_PER_CHAT, 4)
        self.assertEqual(echo_constants.TERMINAL_WINDOWS_IDLE_TTL_SEC, 3600.0)
        self.assertEqual(echo_constants.DESKTOP_WS_CHAN_TERMINAL, 0x04)

        sid = "wint_abcdef012345"
        payload = b"Write-Output 'hello'\r\n"
        pkt = echo_desktop_hub.pack_terminal_frame(sid, payload)
        self.assertEqual(pkt[0], 0x04)
        self.assertEqual(pkt[1], len(sid))

        got_sid, got_data, ok = echo_desktop_hub.unpack_terminal_frame(pkt)
        self.assertTrue(ok)
        self.assertEqual(got_sid, sid)
        self.assertEqual(got_data, payload)

        # Trames invalides
        self.assertEqual(echo_desktop_hub.unpack_terminal_frame(b""), ("", b"", False))
        self.assertEqual(echo_desktop_hub.unpack_terminal_frame(b"\x01\x04test"), ("", b"", False))
        self.assertEqual(echo_desktop_hub.unpack_terminal_frame(b"\x04\x10short"), ("", b"", False))
        with self.assertRaises(ValueError):
            echo_desktop_hub.pack_terminal_frame("", b"abc")


class TestDesktopHubWindowsTerminals(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        self.hub = echo_desktop_hub.get_desktop_hub()

    def tearDown(self) -> None:
        echo_desktop_hub.reset_desktop_hub()

    async def _register_online_pc(
        self,
        user_id: str = "u1",
        device_id: str = "desk_win1",
        mode: str = echo_constants.DESKTOP_MODE_REMOTE_CONSOLE,
        on_binary=None,
        on_rpc=None,
    ):
        ws = _FakeAgentWebSocket(self.hub, on_binary=on_binary, on_rpc=on_rpc)
        sess = await self.hub.register_agent(
            user_id=user_id,
            device_id=device_id,
            name="Workstation-Win11",
            os_info="Windows 11 Pro",
            ws=ws,
            agent_version="6.42.4.2",
        )
        ws.session = sess
        if mode != echo_constants.DESKTOP_MODE_LOCAL_ONLY:
            await self.hub.set_mode(user_id, device_id, mode)
        return sess, ws

    async def test_open_terminal_mode_and_session_lock_guards(self) -> None:
        await self._register_online_pc(mode=echo_constants.DESKTOP_MODE_LOCAL_ONLY)
        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_local:
            await self.hub.open_terminal("u1", "c1", "desk_win1")
        self.assertEqual(ctx_local.exception.status_code, 423)
        self.assertEqual(ctx_local.exception.error_code, "desktop_local_only")

        await self.hub.set_mode("u1", "desk_win1", echo_constants.DESKTOP_MODE_REMOTE_CONSOLE)
        sess = self.hub.get_session("u1", "desk_win1")
        assert sess is not None
        sess.session_locked = True
        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_locked:
            await self.hub.open_terminal("u1", "c1", "desk_win1")
        self.assertEqual(ctx_locked.exception.status_code, 423)
        self.assertEqual(ctx_locked.exception.error_code, "desktop_session_locked")

        sess.session_locked = False
        term = await self.hub.open_terminal("u1", "c1", "desk_win1", name="Admin PS")
        self.assertTrue(term["id"].startswith("wint_"))
        self.assertEqual(term["mode"], "windows")
        self.assertEqual(term["account_id"], "desk_win1")
        self.assertEqual(term["target"], "Workstation-Win11 (PowerShell)")
        self.assertTrue(term["agent_locked"])
        self.assertTrue(term["alive"])

        # Quota par chat = 4
        for idx in range(3):
            await self.hub.open_terminal("u1", "c1", "desk_win1", name=f"PS {idx + 2}")
        with self.assertRaises(echo_desktop_hub.DesktopTerminalQuotaError) as ctx_q:
            await self.hub.open_terminal("u1", "c1", "desk_win1")
        self.assertEqual(ctx_q.exception.status_code, 429)

    async def test_agent_lock_exec_osc777_write_ctrl_c_and_read(self) -> None:
        agent_sess, _ = await self._register_online_pc()

        async def _fake_ps_pty(sid: str, raw_bytes: bytes) -> None:
            txt = raw_bytes.decode("utf-8", errors="replace")
            if "777;echo_done;" in txt:
                # Extraire le token envoyé dans la sentinelle PowerShell 5.1
                import re

                m = re.search(r"777;echo_done;([0-9a-f]+);\$__echo_ec", txt)
                assert m is not None
                token = m.group(1)
                self.assertNotIn("`e", txt)
                self.assertIn("[char]27", txt)
                self.assertIn("[char]7", txt)
                self.assertNotIn("\n", txt)
                self.assertIn("\r", txt)
                if "exit-fail" in txt:
                    out = (
                        f"$__echo_ec = 0; $global:LASTEXITCODE = 0\r\n"
                        f"exit-fail\r\n"
                        f"\x1b[31mboom\x1b[0m\r\n"
                        f"\x1b]777;echo_done;{token};5\x07\r\n"
                    )
                else:
                    out = (
                        f"$__echo_ec = 0; $global:LASTEXITCODE = 0\r\n"
                        f"Get-Date\r\n"
                        f"\x1b[32m2026-12-09 OK\x1b[0m\r\n"
                        f"\x1b]777;echo_done;{token};0\x07\r\n"
                    )
                pkt = echo_desktop_hub.pack_terminal_frame(sid, out.encode("utf-8"))
                await self.hub.handle_agent_binary(agent_sess, pkt)
            elif raw_bytes == b"\x03":
                pkt = echo_desktop_hub.pack_terminal_frame(sid, b"^C\r\nPS C:\\> ")
                await self.hub.handle_agent_binary(agent_sess, pkt)

        agent_sess.ws.on_binary = _fake_ps_pty

        term = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sid = term["id"]

        # Verrouillé par défaut -> 423 sur exec, write(actor="agent"), close(actor="agent")
        res_exec_locked = await self.hub.exec_in_terminal("u1", "c1", sid, "Get-Date")
        self.assertEqual(res_exec_locked["error_code"], "terminal_locked")
        self.assertEqual(res_exec_locked["http_status"], 423)

        res_write_locked = await self.hub.write_terminal_input(sid, signal="ctrl_c", actor="agent")
        self.assertEqual(res_write_locked["error_code"], "terminal_locked")
        self.assertEqual(res_write_locked["http_status"], 423)

        res_close_locked = await self.hub.close_terminal("u1", "c1", sid, actor="agent")
        self.assertEqual(res_close_locked["error_code"], "terminal_locked")
        self.assertEqual(res_close_locked["http_status"], 423)

        # Déverrouillage utilisateur
        unlocked = await self.hub.set_terminal_lock("u1", "c1", sid, False)
        self.assertFalse(unlocked["agent_locked"])

        # Exécution réussie OSC 777
        res_ok = await self.hub.exec_in_terminal("u1", "c1", sid, "Get-Date", timeout_sec=5)
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["exit_code"], 0)
        self.assertFalse(res_ok["timed_out"])
        self.assertEqual(res_ok["output"], "2026-12-09 OK")

        # Exécution avec exit_code != 0
        res_fail = await self.hub.exec_in_terminal("u1", "c1", sid, "exit-fail", timeout_sec=5)
        self.assertEqual(res_fail["status"], "error")
        self.assertEqual(res_fail["exit_code"], 5)
        self.assertEqual(res_fail["output"], "boom")

        # write_terminal_input signal ctrl_c
        res_sig = await self.hub.write_terminal_input(
            sid, actor="agent", signal="ctrl_c", wait_ms=50
        )
        self.assertTrue(res_sig["ok"])
        self.assertIn("^C", res_sig["output"])

        # Lecture sans ANSI
        buf_res = self.hub.read_terminal_buffer(sid, tail_lines=50)
        self.assertTrue(buf_res["ok"])
        self.assertNotIn("\x1b[", buf_res["text"])

    async def test_read_terminal_buffer_strips_exec_sentinels_before_tail_lines(self) -> None:
        agent_sess, _ = await self._register_online_pc()
        term_info = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sid = term_info["id"]
        raw_stream = (
            "$__echo_ec = 0; $global:LASTEXITCODE = 0\r\n"
            "ligne_1\r\n"
            "ligne_2\r\n"
            "echo_done;deadbeef;$__echo_ec echo_done;deadbeef;$__echo_ec\r\n"
            "\x1b]777;echo_done;deadbeef;0\x07\r\n"
            "PS C:\\WINDOWS\\system32>\r\n"
        )
        await self.hub.handle_agent_binary(
            agent_sess, echo_desktop_hub.pack_terminal_frame(sid, raw_stream.encode("utf-8"))
        )
        buf_res = self.hub.read_terminal_buffer(sid, tail_lines=3)
        self.assertTrue(buf_res["ok"])
        text = buf_res["text"]
        self.assertIn("ligne_1", text)
        self.assertIn("ligne_2", text)
        self.assertIn("PS C:\\WINDOWS\\system32>", text)
        self.assertNotIn("echo_done", text)
        self.assertNotIn("$__echo_ec", text)

    async def test_terminal_lifecycle_on_local_only_disconnect_and_term_exit(self) -> None:
        agent_sess, _ = await self._register_online_pc()
        exited: list[str] = []
        self.hub.set_terminal_exit_hook(lambda t: exited.append(t.session_id))

        t1 = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sub1 = _FakeSubscriberWebSocket()
        self.hub.subscribe_terminal_ws(t1["id"], "sub1", sub1)

        # Bascule local_only -> ferme les terminaux
        await self.hub.set_mode("u1", "desk_win1", echo_constants.DESKTOP_MODE_LOCAL_ONLY)
        self.assertFalse(self.hub.get_terminal(t1["id"]).alive)
        self.assertIn(t1["id"], exited)
        self.assertEqual(sub1.closed[0][0], 1000)

        # Réouverture et fermeture via term_exit
        await self.hub.set_mode("u1", "desk_win1", echo_constants.DESKTOP_MODE_REMOTE_CONSOLE)
        t2 = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sub2 = _FakeSubscriberWebSocket()
        self.hub.subscribe_terminal_ws(t2["id"], "sub2", sub2)
        await self.hub.handle_agent_message(
            agent_sess, {"type": "term_exit", "session_id": t2["id"], "exit_code": 0}
        )
        term2_obj = self.hub.get_terminal(t2["id"])
        assert term2_obj is not None
        self.assertFalse(term2_obj.alive)
        self.assertEqual(term2_obj.exit_code, 0)
        self.assertIn(t2["id"], exited)
        self.assertEqual(sub2.closed[0][0], 1000)

        # Réouverture et déconnexion agent
        t3 = await self.hub.open_terminal("u1", "c1", "desk_win1")
        await self.hub.unregister_agent("u1", "desk_win1", ws=agent_sess.ws)
        self.assertFalse(self.hub.get_terminal(t3["id"]).alive)

    async def test_multiline_powershell_exec_cr_and_glued_prompt_cleanup(self) -> None:
        agent_sess, _ = await self._register_online_pc()
        captured_frames: list[str] = []
        mode_case = {"step": "pscustom"}

        async def _fake_ps_multiline(sid: str, raw_bytes: bytes) -> None:
            txt = raw_bytes.decode("utf-8", errors="replace")
            captured_frames.append(txt)
            if "777;echo_done;" in txt:
                import re

                m = re.search(r"777;echo_done;([0-9a-f]+);\$__echo_ec", txt)
                assert m is not None
                token = m.group(1)
                self.assertNotIn("\n", txt)
                self.assertIn("\r\r", txt)
                if mode_case["step"] == "pscustom":
                    out = (
                        "PS C:\\Users\\Marie\\Desktop> $__echo_ec = 0; $global:LASTEXITCODE = 0\r\n"
                        "[PSCustomObject]@{\r\n"
                        ">>     Name = 'Echo'\r\n"
                        ">>     Port = 8080\r\n"
                        ">> } | Format-List\r\n"
                        ">> \r\n"
                        "\r\n"
                        "Name : Echo\r\n"
                        "Port : 8080PS C:\\Users\\Marie\\Desktop> > if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) "
                        "{ $__echo_ec = $LASTEXITCODE } elseif (-not $?) { $__echo_ec = 1 } else { $__echo_ec = 0 }; "
                        f'[Console]::Out.Write("`n$([char]27)]777;echo_done;{token};$__echo_ec$([char]7)`n")\r\n'
                        f"\x1b]777;echo_done;{token};0\x07\r\n"
                    )
                else:
                    out = (
                        "$__echo_ec = 0; $global:LASTEXITCODE = 0\r\n"
                        "if ($true) {\r\n"
                        ">>     foreach ($i in 1..2) {\r\n"
                        ">>         Write-Output $i\r\n"
                        ">>     }\r\n"
                        ">> }\r\n"
                        ">> \r\n"
                        "1\r\n"
                        "2PS C:\\Users\\Marie\\Desktop> \r\n"
                        f"\x1b]777;echo_done;{token};0\x07\r\n"
                    )
                await self.hub.handle_agent_binary(
                    agent_sess, echo_desktop_hub.pack_terminal_frame(sid, out.encode("utf-8"))
                )

        agent_sess.ws.on_binary = _fake_ps_multiline
        term = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sid = term["id"]
        await self.hub.set_terminal_lock("u1", "c1", sid, False)

        cmd1 = "[PSCustomObject]@{\n    Name = 'Echo'\n    Port = 8080\n} | Format-List"
        res1 = await self.hub.exec_in_terminal("u1", "c1", sid, cmd1, timeout_sec=5)
        self.assertEqual(res1["status"], "ok")
        self.assertEqual(res1["output"], "Name : Echo\nPort : 8080")
        self.assertIn("} | Format-List\r\rif ($LASTEXITCODE", captured_frames[-1])

        mode_case["step"] = "nested"
        cmd2 = "if ($true) {\n    foreach ($i in 1..2) {\n        Write-Output $i\n    }\n}"
        res2 = await self.hub.exec_in_terminal("u1", "c1", sid, cmd2, timeout_sec=5)
        self.assertEqual(res2["status"], "ok")
        self.assertEqual(res2["output"], "1\n2")

    async def test_exec_timeout_sends_ctrl_c_on_powershell(self) -> None:
        agent_sess, ws = await self._register_online_pc()
        term = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sid = term["id"]
        await self.hub.set_terminal_lock("u1", "c1", sid, False)

        res = await self.hub.exec_in_terminal("u1", "c1", sid, "Start-Sleep 10", timeout_sec=1)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "timeout")
        self.assertTrue(res["timed_out"])
        unpacked = [echo_desktop_hub.unpack_terminal_frame(pkt) for pkt in ws.sent_binary]
        self.assertTrue(any(f_sid == sid and f_data == b"\x03" for f_sid, f_data, ok in unpacked if ok))

    async def test_write_terminal_input_normalizes_trailing_newline_for_powershell(self) -> None:
        agent_sess, ws = await self._register_online_pc()
        term = await self.hub.open_terminal("u1", "c1", "desk_win1")
        sid = term["id"]
        await self.hub.set_terminal_lock("u1", "c1", sid, False)

        await self.hub.write_terminal_input(sid, input_text="Get-Date\n", append_newline=True, wait_ms=0, actor="agent")
        await self.hub.write_terminal_input(sid, input_text="hostname\r\n", append_newline=True, wait_ms=0, actor="agent")
        await self.hub.write_terminal_input(sid, input_text="whoami", append_newline=True, wait_ms=0, actor="agent")

        sent_payloads = [
            echo_desktop_hub.unpack_terminal_frame(pkt)[1]
            for pkt in ws.sent_binary
            if echo_desktop_hub.unpack_terminal_frame(pkt)[0] == sid
        ]
        self.assertEqual(sent_payloads, [b"Get-Date\r", b"hostname\r", b"whoami\r"])

    async def test_open_terminal_and_exec_posix_bash_branch(self) -> None:
        rpc_calls: list[tuple[str, dict]] = []

        def _on_rpc(action: str, params: dict) -> dict:
            rpc_calls.append((action, params))
            return {"ok": True, "result": {}}

        agent_sess, _ = await self._register_online_pc(on_rpc=_on_rpc)
        captured_posix: list[str] = []

        async def _fake_bash_pty(sid: str, raw_bytes: bytes) -> None:
            txt = raw_bytes.decode("utf-8", errors="replace")
            captured_posix.append(txt)
            if "777;echo_done;" in txt:
                import re

                m = re.search(r"777;echo_done;([0-9a-f]+);%d", txt)
                assert m is not None
                token = m.group(1)
                out = f"linux-ok\r\n\x1b]777;echo_done;{token};0\x07\r\n"
                await self.hub.handle_agent_binary(
                    agent_sess, echo_desktop_hub.pack_terminal_frame(sid, out.encode("utf-8"))
                )

        agent_sess.ws.on_binary = _fake_bash_pty
        term = await self.hub.open_terminal("u1", "c1", "desk_win1", shell="bash")
        sid = term["id"]
        self.assertTrue(any(act == "term_open" and prm.get("shell") == "bash" for act, prm in rpc_calls))

        await self.hub.set_terminal_lock("u1", "c1", sid, False)
        res = await self.hub.exec_in_terminal("u1", "c1", sid, "echo line1\necho line2", timeout_sec=5)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["output"], "linux-ok")
        self.assertTrue(captured_posix)
        sent = captured_posix[-1]
        self.assertTrue(sent.startswith("{\necho line1\necho line2\n}; __echo_rc=$?; printf '\\033]777;echo_done;"))
        self.assertIn("\n", sent)


class TestEchoTerminalsRouterAndToolWindows(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.chat_views = _load_chat_views_module()
        cls.router_mod = _load_terminals_router_module()
        cls.tool_mod = _load_code_executor_tool()

    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        self.hub = echo_desktop_hub.get_desktop_hub()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.identity_db = os.path.join(self.tmp_dir.name, "identity.db")
        self.session_db = os.path.join(self.tmp_dir.name, "session.db")
        ensure_db(self.identity_db, DB_KIND_IDENTITY)
        ensure_db(self.session_db, DB_KIND_SESSION)

    def tearDown(self) -> None:
        echo_desktop_hub.reset_desktop_hub()

    def test_chat_views_accepts_windows_terminal_mode(self) -> None:
        tab = self.chat_views.PanelTab(
            id="tab-wint-1",
            kind="terminal",
            label="Win11",
            terminalId="wint_1234567890ab",
            terminalMode="windows",
            terminalAccountId="desk_win1",
            terminalDeviceId="desk_win1",
            terminalTarget="Workstation (PowerShell)",
            agentLocked=True,
        )
        self.assertEqual(tab.terminalMode, "windows")
        self.assertEqual(tab.terminalDeviceId, "desk_win1")

    async def test_echo_terminals_wint_lifecycle_and_reconcile(self) -> None:
        ws = _FakeAgentWebSocket(self.hub)
        sess = await self.hub.register_agent("u1", "desk_win1", "WinPC", "Windows 11", ws)
        ws.session = sess
        await self.hub.set_mode("u1", "desk_win1", echo_constants.DESKTOP_MODE_REMOTE_CONSOLE)

        with (
            mock.patch.object(echo_terminals, "get_echo_identity_db_path", return_value=self.identity_db),
            mock.patch.object(echo_terminals, "get_echo_session_path", return_value=self.session_db),
            mock.patch("echo_state_manager.get_echo_identity_db_path", return_value=self.identity_db),
            mock.patch("echo_state_manager.get_echo_session_path", return_value=self.session_db),
            mock.patch.object(echo_terminals, "ensure_echo_session_environment"),
            mock.patch.object(
                EchoStateManager,
                "get_desktop_device",
                return_value={"device_id": "desk_win1", "name": "WinPC", "revoked_at": None},
            ),
        ):
            open_res = await echo_terminals.worker_open_terminal(
                "u1", "c1", mode="windows", account_id="desk_win1"
            )
            self.assertEqual(open_res["status"], "success")
            sid = open_res["session"]["id"]
            self.assertTrue(sid.startswith("wint_"))
            self.assertTrue(open_res["session"]["agent_locked"])

            # Réconciliation via worker_list_terminals (workers HTTP simulés en échec, hub Windows actif)
            with mock.patch.object(
                echo_terminals,
                "_fetch_single_worker_terminals",
                side_effect=[([], False, "down"), ([], False, "down")],
            ):
                list_res = await echo_terminals.worker_list_terminals("u1", "c1")
            self.assertEqual(list_res["status"], "success")
            self.assertEqual(list_res["count"], 1)
            self.assertEqual(list_res["items"][0]["id"], sid)

            # Ligne echo_resources toujours active
            res_row = EchoStateManager(user_id="u1", chat_id="c1").get_resource(sid)
            self.assertIsNotNone(res_row)
            self.assertEqual(res_row["status"], "active_locked")
            self.assertEqual(res_row["storage_path"], "windows://desk_win1")

            # Déverrouillage puis écriture & lecture
            lock_res = await echo_terminals.worker_set_terminal_lock("u1", "c1", sid, False)
            self.assertEqual(lock_res["status"], "success")
            self.assertFalse(lock_res["session"]["agent_locked"])

            write_res = await echo_terminals.worker_write_terminal(
                sid, input_text="echo ok", wait_ms=0
            )
            self.assertEqual(write_res["status"], "success")
            self.assertTrue(len(ws.sent_binary) >= 1)

            read_res = await echo_terminals.worker_read_terminal(sid)
            self.assertEqual(read_res["status"], "success")

            close_res = await echo_terminals.worker_close_terminal("u1", "c1", sid, actor="agent")
            self.assertEqual(close_res["status"], "terminated")

    async def test_router_get_and_websocket_windows_terminal(self) -> None:
        ws = _FakeAgentWebSocket(self.hub)
        sess = await self.hub.register_agent("user-1", "desk_win1", "WinPC", "Windows 11", ws)
        ws.session = sess
        await self.hub.set_mode("user-1", "desk_win1", echo_constants.DESKTOP_MODE_REMOTE_CONSOLE)
        term = await self.hub.open_terminal("user-1", "chat-1", "desk_win1")
        sid = term["id"]

        # Injecter un flux initial dans le tampon
        await self.hub.handle_agent_binary(
            sess, echo_desktop_hub.pack_terminal_frame(sid, b"PS C:\\> ")
        )

        app = FastAPI()
        app.include_router(self.router_mod.router, prefix="/echo/v1/terminals")
        current_user = types.SimpleNamespace(id="user-1", role="user")
        app.dependency_overrides[self.router_mod.get_echo_verified_user] = lambda: current_user
        self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/echo/v1/terminals/api/terminals/{sid}")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["id"], sid)

            resp_404 = await client.get("/echo/v1/terminals/api/terminals/unknown_123")
            self.assertEqual(resp_404.status_code, 404)

        auth_user = types.SimpleNamespace(id="user-1", role="user")

        async def _accept_auth_win(websocket, reject_code=1008):
            await websocket.accept()
            return (auth_user, "jwt-ok", {"type": "auth", "chat_id": "chat-1", "resume": True, "cursor": 0})

        auth_mock = mock.AsyncMock(side_effect=_accept_auth_win)
        with mock.patch.object(self.router_mod, "authenticate_echo_websocket_with_payload", auth_mock):
            with TestClient(app) as tc:
                with tc.websocket_connect(f"/echo/v1/terminals/api/terminals/{sid}") as ws_cli:
                    chat_msg = json.loads(ws_cli.receive_text())
                    self.assertEqual(chat_msg, {"type": "chat", "chat_id": "chat-1"})

                    out_meta = json.loads(ws_cli.receive_text())
                    self.assertEqual(out_meta["type"], "output")
                    out_bytes = ws_cli.receive_bytes()
                    self.assertEqual(out_bytes, b"PS C:\\> ")

                    ws_cli.send_text(json.dumps({"type": "ping"}))
                    self.assertEqual(json.loads(ws_cli.receive_text()), {"type": "pong"})

                    ws_cli.send_text(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
                    ws_cli.send_bytes(b"dir\r")
                    # Laisser l'event loop traiter la trame envoyée vers l'agent
                    ws_cli.send_text(json.dumps({"type": "ping"}))
                    self.assertEqual(json.loads(ws_cli.receive_text()), {"type": "pong"})

        self.assertTrue(auth_mock.await_count >= 1)
        self.assertEqual(auth_mock.call_args.kwargs.get("reject_code"), 4001)
        self.assertTrue(any(echo_desktop_hub.unpack_terminal_frame(p)[1] == b"dir\r" for p in ws.sent_binary))

    async def test_router_get_and_websocket_worker_terminals_sovereignty(self) -> None:
        app = FastAPI()
        app.include_router(self.router_mod.router, prefix="/echo/v1/terminals")
        current_user = types.SimpleNamespace(id="user-1", role="user")
        app.dependency_overrides[self.router_mod.get_echo_verified_user] = lambda: current_user

        # 1. GET souverain pour term_* et ssht_*
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            for sid in ("term_abc", "ssht_xyz"):
                self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)
                with mock.patch.object(
                    self.router_mod,
                    "worker_get_terminal",
                    mock.AsyncMock(return_value=({"id": sid, "user_id": "user-1", "chat_id": "chat-1"}, None)),
                ):
                    ok = await client.get(f"/echo/v1/terminals/api/terminals/{sid}")
                    self.assertEqual(ok.status_code, 200)
                    self.assertEqual(ok.json()["id"], sid)

                # Anti-IDOR autre utilisateur -> 404
                with mock.patch.object(
                    self.router_mod,
                    "worker_get_terminal",
                    mock.AsyncMock(return_value=({"id": sid, "user_id": "other-user", "chat_id": "chat-1"}, None)),
                ):
                    idor = await client.get(f"/echo/v1/terminals/api/terminals/{sid}")
                    self.assertEqual(idor.status_code, 404)

                # has_chat_access faux -> 404
                self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=False)
                with mock.patch.object(
                    self.router_mod,
                    "worker_get_terminal",
                    mock.AsyncMock(return_value=({"id": sid, "user_id": "user-1", "chat_id": "chat-1"}, None)),
                ):
                    denied = await client.get(f"/echo/v1/terminals/api/terminals/{sid}")
                    self.assertEqual(denied.status_code, 404)

                # worker_unreachable -> 502
                self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)
                with mock.patch.object(
                    self.router_mod,
                    "worker_get_terminal",
                    mock.AsyncMock(return_value=(None, "worker_unreachable")),
                ):
                    unreach = await client.get(f"/echo/v1/terminals/api/terminals/{sid}")
                    self.assertEqual(unreach.status_code, 502)

        # 2. WS rejet auth (4001), préfixe inconnu / absent (4004), anti-IDOR / chat refusé (4003), worker down (1011)
        async def _reject_auth_4001(websocket, reject_code=1008):
            await websocket.close(code=reject_code)
            return None

        with TestClient(app) as tc:
            with mock.patch.object(
                self.router_mod, "authenticate_echo_websocket_with_payload", side_effect=_reject_auth_4001
            ):
                with self.assertRaises(WebSocketDisconnect) as ctx:
                    with tc.websocket_connect("/echo/v1/terminals/api/terminals/term_abc") as ws_cli:
                        ws_cli.receive_text()
                self.assertEqual(ctx.exception.code, 4001)
                self.assertNotEqual(ctx.exception.code, 1008)

            async def _accept_auth_worker(websocket, reject_code=1008):
                await websocket.accept()
                return (
                    current_user,
                    "secret-jwt",
                    {"type": "auth", "token": "secret-jwt", "chat_id": "spoofed-chat", "resume": True, "cursor": 42},
                )

            auth_ok = mock.AsyncMock(side_effect=_accept_auth_worker)
            with mock.patch.object(self.router_mod, "authenticate_echo_websocket_with_payload", auth_ok):
                # Préfixe inconnu -> 4004
                with self.assertRaises(WebSocketDisconnect) as ctx_prefix:
                    with tc.websocket_connect("/echo/v1/terminals/api/terminals/unknown_999") as ws_cli:
                        ws_cli.receive_text()
                self.assertEqual(ctx_prefix.exception.code, 4004)

                for sid in ("term_abc", "ssht_xyz"):
                    # Session absente -> 4004
                    with mock.patch.object(
                        self.router_mod,
                        "worker_get_terminal",
                        mock.AsyncMock(return_value=(None, "not_found")),
                    ):
                        with self.assertRaises(WebSocketDisconnect) as ctx_nf:
                            with tc.websocket_connect(f"/echo/v1/terminals/api/terminals/{sid}") as ws_cli:
                                ws_cli.receive_text()
                        self.assertEqual(ctx_nf.exception.code, 4004)

                    # worker_unreachable -> 1011
                    with mock.patch.object(
                        self.router_mod,
                        "worker_get_terminal",
                        mock.AsyncMock(return_value=(None, "worker_unreachable")),
                    ):
                        with self.assertRaises(WebSocketDisconnect) as ctx_down:
                            with tc.websocket_connect(f"/echo/v1/terminals/api/terminals/{sid}") as ws_cli:
                                ws_cli.receive_text()
                        self.assertEqual(ctx_down.exception.code, 1011)

                    # Anti-IDOR autre utilisateur -> 4003
                    with mock.patch.object(
                        self.router_mod,
                        "worker_get_terminal",
                        mock.AsyncMock(return_value=({"id": sid, "user_id": "other-user", "chat_id": "chat-1"}, None)),
                    ):
                        with self.assertRaises(WebSocketDisconnect) as ctx_idor:
                            with tc.websocket_connect(f"/echo/v1/terminals/api/terminals/{sid}") as ws_cli:
                                ws_cli.receive_text()
                        self.assertEqual(ctx_idor.exception.code, 4003)

                    # Chat refusé -> 4003
                    self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=False)
                    with mock.patch.object(
                        self.router_mod,
                        "worker_get_terminal",
                        mock.AsyncMock(return_value=({"id": sid, "user_id": "user-1", "chat_id": "chat-1"}, None)),
                    ):
                        with self.assertRaises(WebSocketDisconnect) as ctx_chat:
                            with tc.websocket_connect(f"/echo/v1/terminals/api/terminals/{sid}") as ws_cli:
                                ws_cli.receive_text()
                        self.assertEqual(ctx_chat.exception.code, 4003)

        # 3. Handshake reconstruit sans JWT (chat_id vérifié, resume/cursor préservés) + blocage mutation type=="chat"
        sent_to_upstream: list[str] = []
        ws_msg_type_text = self.router_mod.aiohttp.WSMsgType.TEXT

        class _FakeUpstreamWS:
            def __init__(self) -> None:
                self.closed = False
                self.close_code = 1000
                self._queue: asyncio.Queue = asyncio.Queue()

            async def send_str(self, data: str) -> None:
                sent_to_upstream.append(data)
                try:
                    parsed = json.loads(data)
                except (json.JSONDecodeError, TypeError):
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("type") == "ping":
                    await self._queue.put(
                        types.SimpleNamespace(type=ws_msg_type_text, data=json.dumps({"type": "pong"}))
                    )

            async def send_bytes(self, data: bytes) -> None:
                pass

            def __aiter__(self):
                return self

            async def __anext__(self):
                item = await self._queue.get()
                if item is None:
                    raise StopAsyncIteration
                return item

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                self.closed = True
                return False

        class _FakeAiohttpSession:
            def __init__(self, timeout=None):
                self.upstream = _FakeUpstreamWS()

            def ws_connect(self, url, heartbeat=30.0):
                return self.upstream

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)
        with (
            mock.patch.object(self.router_mod, "authenticate_echo_websocket_with_payload", auth_ok),
            mock.patch.object(
                self.router_mod,
                "worker_get_terminal",
                mock.AsyncMock(return_value=({"id": "term_abc", "user_id": "user-1", "chat_id": "chat-1"}, None)),
            ),
            mock.patch.object(self.router_mod.aiohttp, "ClientSession", _FakeAiohttpSession),
        ):
            with TestClient(app) as tc:
                with tc.websocket_connect("/echo/v1/terminals/api/terminals/term_abc") as ws_cli:
                    # Tentative de mutation chat_id alors que sess_cid == "chat-1"
                    ws_cli.send_text(json.dumps({"type": "chat", "chat_id": "evil-chat"}))
                    resp_chat = json.loads(ws_cli.receive_text())
                    self.assertEqual(resp_chat, {"type": "chat", "chat_id": "chat-1"})
                    # Un message légitime doit passer vers l'upstream et revenir via le relais
                    ws_cli.send_text(json.dumps({"type": "ping"}))
                    self.assertEqual(json.loads(ws_cli.receive_text()), {"type": "pong"})

        self.assertGreaterEqual(len(sent_to_upstream), 1)
        init_payload = json.loads(sent_to_upstream[0])
        self.assertEqual(init_payload, {"type": "auth", "chat_id": "chat-1", "resume": True, "cursor": 42})
        self.assertNotIn("token", init_payload)
        self.assertFalse(any("evil-chat" in s for s in sent_to_upstream))

    async def test_manage_terminal_windows_auto_select_and_double_lock(self) -> None:
        tools = self.tool_mod.Tools()
        meta = {"chat_id": "chat-1", "message_id": "msg-1"}
        user = {"id": "u1"}

        ws = _FakeAgentWebSocket(self.hub)
        sess = await self.hub.register_agent("u1", "desk_win1", "WinPC", "Windows 11", ws)
        ws.session = sess
        await self.hub.set_mode("u1", "desk_win1", echo_constants.DESKTOP_MODE_REMOTE_CONSOLE)

        async def _fake_ps(sid: str, raw_bytes: bytes) -> None:
            txt = raw_bytes.decode("utf-8", errors="replace")
            if "777;echo_done;" in txt:
                import re

                m = re.search(r"777;echo_done;([0-9a-f]+);\$__echo_ec", txt)
                if m:
                    tok = m.group(1)
                    out = f"win-ok\r\n\x1b]777;echo_done;{tok};0\x07\r\n"
                    await self.hub.handle_agent_binary(
                        sess, echo_desktop_hub.pack_terminal_frame(sid, out.encode("utf-8"))
                    )

        ws.on_binary = _fake_ps

        with (
            mock.patch.object(
                self.tool_mod,
                "list_user_desktops",
                return_value=[
                    {
                        "device_id": "desk_win1",
                        "name": "WinPC",
                        "online": True,
                        "mode": echo_constants.DESKTOP_MODE_REMOTE_CONSOLE,
                        "session_locked": False,
                    }
                ],
            ),
            mock.patch.object(echo_terminals, "get_echo_identity_db_path", return_value=self.identity_db),
            mock.patch.object(echo_terminals, "get_echo_session_path", return_value=self.session_db),
            mock.patch("echo_state_manager.get_echo_identity_db_path", return_value=self.identity_db),
            mock.patch("echo_state_manager.get_echo_session_path", return_value=self.session_db),
            mock.patch.object(echo_terminals, "ensure_echo_session_environment"),
            mock.patch.object(
                EchoStateManager,
                "get_desktop_device",
                return_value={"device_id": "desk_win1", "name": "WinPC", "revoked_at": None},
            ),
            mock.patch.object(
                echo_terminals,
                "_fetch_single_worker_terminals",
                side_effect=lambda *a, **kw: ([], False, "down"),
            ),
        ):
            # 1. exec sans device_id -> auto-sélection, auto-ouverture verrouillée -> terminal_locked PAS
            res_locked = await tools.manage_terminal(
                action="exec",
                mode="windows",
                command="Write-Output 'win-ok'",
                __user__=user,
                __metadata__=meta,
            )
            self.assertEqual(res_locked["status"]["error_code"], "terminal_locked")
            sid = res_locked["status"]["session_id"]
            self.assertTrue(sid.startswith("wint_"))
            self.assertIn("verrouillée en lecture seule", res_locked["text"])

            # 2. Déverrouillage -> exec réussit
            await echo_terminals.worker_set_terminal_lock("u1", "chat-1", sid, False)
            res_ok = await tools.manage_terminal(
                action="exec",
                mode="windows",
                session_id=sid,
                command="Write-Output 'win-ok'",
                __user__=user,
                __metadata__=meta,
            )
            self.assertEqual(res_ok["status"]["status"], "success")
            self.assertEqual(res_ok["status"]["exit_code"], 0)
            self.assertEqual(res_ok["text"], "win-ok")


class TestPanelTabValidation(unittest.TestCase):
    """Vérifie la validation Pydantic stricte (extra='forbid', strict=True) de PanelTab."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chat_views = _load_chat_views_module()

    def test_panel_tab_accepts_terminal_ssh_metadata(self) -> None:
        tab = self.chat_views.PanelTab(
            id="tab-term-1",
            kind="terminal",
            label="VPS Prod",
            terminalId="term_123",
            terminalMode="ssh",
            terminalAccountId="vps",
            terminalTarget="root@1.2.3.4:22",
            agentLocked=True,
        )
        self.assertEqual(tab.terminalMode, "ssh")
        self.assertEqual(tab.terminalAccountId, "vps")
        self.assertEqual(tab.terminalTarget, "root@1.2.3.4:22")
        self.assertTrue(tab.agentLocked)

    def test_panel_tab_rejects_invalid_terminal_mode(self) -> None:
        with self.assertRaises(ValidationError):
            self.chat_views.PanelTab(
                id="tab-term-2",
                kind="terminal",
                label="Bad Mode",
                terminalMode="rdp",
            )

    def test_panel_tab_rejects_extra_field_and_non_strict_bool(self) -> None:
        with self.assertRaises(ValidationError):
            self.chat_views.PanelTab(
                id="tab-term-3",
                kind="terminal",
                label="Extra",
                unknownField="nope",
            )

        with self.assertRaises(ValidationError):
            self.chat_views.PanelTab(
                id="tab-term-4",
                kind="terminal",
                label="NonStrict",
                agentLocked="true",
            )


class TestWebuiTerminalsRouter(unittest.IsolatedAsyncioTestCase):
    """Vérifie les 5 endpoints de echo/routers/terminals.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.router_mod = _load_terminals_router_module()

    def setUp(self) -> None:
        self.user = types.SimpleNamespace(id="user-1", role="user")
        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/echo/v1/terminals")
        self.app.dependency_overrides[self.router_mod.get_echo_verified_user] = lambda: self.user
        self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)

    async def test_ssh_targets_no_ghost_db_and_no_secrets(self) -> None:
        import echo_terminals
        from echo_db_schema import DB_KIND_IDENTITY, ensure_db
        from echo_state_manager import EchoStateManager

        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_identity_db = os.path.join(tmp_dir, "identity.db")
            with (
                mock.patch.dict(
                    os.environ,
                    {"ECHO_VAULT_ENCRYPTION_KEY": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"},
                ),
                mock.patch.object(echo_terminals, "get_echo_identity_db_path", return_value=fake_identity_db),
                mock.patch("echo_state_manager.get_echo_identity_db_path", return_value=fake_identity_db),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.app),
                    base_url="http://test",
                ) as client:
                    # 1. Absence de BDD -> liste vide, zéro BDD fantôme créée
                    resp_empty = await client.get("/echo/v1/terminals/ssh-targets")
                    self.assertEqual(resp_empty.status_code, 200)
                    self.assertEqual(resp_empty.json(), {"items": [], "count": 0})
                    self.assertFalse(os.path.exists(fake_identity_db))

                    # 2. BDD présente avec secrets -> aucun secret exposé
                    ensure_db(fake_identity_db, DB_KIND_IDENTITY)
                    EchoStateManager(user_id=self.user.id).save_vault_credential(
                        "ssh",
                        "vps-prod",
                        json.dumps({
                            "host": "10.0.0.42",
                            "port": 2222,
                            "user": "deploy",
                            "password": "super-secret-password",
                            "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET",
                            "certificate": "ssh-ed25519-cert-v01@openssh.com CERTDATA",
                            "description": "Production VPS",
                        }),
                    )

                    resp_targets = await client.get("/echo/v1/terminals/ssh-targets")
                    self.assertEqual(resp_targets.status_code, 200)
                    body = resp_targets.json()
                    self.assertEqual(body["count"], 1)
                    item = body["items"][0]
                    self.assertEqual(item["account_id"], "vps-prod")
                    self.assertEqual(item["host"], "10.0.0.42")
                    self.assertEqual(item["port"], 2222)
                    self.assertEqual(item["user"], "deploy")
                    self.assertTrue(item["has_certificate"])
                    self.assertNotIn("password", item)
                    self.assertNotIn("private_key", item)
                    self.assertNotIn("certificate", item)

    async def test_get_chat_terminals_access_control(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            resp_local = await client.get("/echo/v1/terminals/local:unsaved")
            self.assertEqual(resp_local.status_code, 400)

            self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=False)
            resp_forbidden = await client.get("/echo/v1/terminals/chat-other")
            self.assertEqual(resp_forbidden.status_code, 404)

            self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)
            with mock.patch.object(
                self.router_mod,
                "worker_list_terminals",
                mock.AsyncMock(return_value={"status": "success", "items": [{"id": "term_1"}], "count": 1}),
            ):
                resp_ok = await client.get("/echo/v1/terminals/chat-1")
                self.assertEqual(resp_ok.status_code, 200)
                self.assertEqual(resp_ok.json(), {"items": [{"id": "term_1"}], "count": 1})

    async def test_open_lock_and_delete_broadcasts(self) -> None:
        fake_wm = types.SimpleNamespace(broadcast_terminal_state=mock.AsyncMock())

        local_session = {
            "id": "term_local",
            "mode": "local",
            "name": "Terminal",
            "agent_locked": False,
            "alive": True,
        }
        ssh_session = {
            "id": "term_ssh",
            "mode": "ssh",
            "account_id": "vps",
            "name": "vps",
            "agent_locked": True,
            "alive": True,
        }
        unlocked_ssh = {**ssh_session, "agent_locked": False}

        with (
            mock.patch.object(self.router_mod, "get_window_manager", return_value=fake_wm),
            mock.patch.object(
                self.router_mod,
                "worker_open_terminal",
                mock.AsyncMock(side_effect=[
                    {"status": "success", "session": local_session},
                    {"status": "success", "session": ssh_session},
                ]),
            ) as open_mock,
            mock.patch.object(
                self.router_mod,
                "worker_set_terminal_lock",
                mock.AsyncMock(side_effect=[
                    {"status": "success", "session": unlocked_ssh},
                    {"status": "error", "error_code": "not_found", "error": "absent"},
                ]),
            ) as lock_mock,
            mock.patch.object(
                self.router_mod,
                "worker_close_terminal",
                mock.AsyncMock(return_value={"status": "terminated", "id": "term_ssh"}),
            ) as close_mock,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://test",
            ) as client:
                r_local = await client.post("/echo/v1/terminals/chat-1/open", json={"mode": "local"})
                self.assertEqual(r_local.status_code, 200)
                self.assertEqual(r_local.json()["name"], "Terminal")
                self.assertFalse(r_local.json()["agent_locked"])

                r_ssh = await client.post(
                    "/echo/v1/terminals/chat-1/open",
                    json={"mode": "ssh", "account_id": "vps"},
                )
                self.assertEqual(r_ssh.status_code, 200)
                self.assertTrue(r_ssh.json()["agent_locked"])

                r_lock = await client.patch(
                    "/echo/v1/terminals/chat-1/term_ssh/lock",
                    json={"agent_locked": False},
                )
                self.assertEqual(r_lock.status_code, 200)
                self.assertFalse(r_lock.json()["agent_locked"])

                r_lock_missing = await client.patch(
                    "/echo/v1/terminals/chat-1/term_missing/lock",
                    json={"agent_locked": True},
                )
                self.assertEqual(r_lock_missing.status_code, 404)

                r_del = await client.delete("/echo/v1/terminals/chat-1/term_ssh")
                self.assertEqual(r_del.status_code, 200)
                self.assertEqual(r_del.json(), {"status": "terminated", "id": "term_ssh"})

        self.assertEqual(open_mock.await_count, 2)
        lock_mock.assert_any_await("user-1", "chat-1", "term_ssh", False)
        close_mock.assert_awaited_once_with("user-1", "chat-1", "term_ssh", actor="user")
        self.assertEqual(
            fake_wm.broadcast_terminal_state.await_args_list,
            [
                mock.call("user-1", "chat-1", local_session, "opened"),
                mock.call("user-1", "chat-1", ssh_session, "opened"),
                mock.call("user-1", "chat-1", unlocked_ssh, "lock_changed"),
                mock.call("user-1", "chat-1", {"id": "term_ssh"}, "closed"),
            ],
        )

    async def test_open_terminal_quota_exceeded_returns_429(self) -> None:
        with mock.patch.object(
            self.router_mod,
            "worker_open_terminal",
            mock.AsyncMock(return_value={
                "status": "error",
                "error_code": "terminal_quota_exceeded",
                "error": "❌ Quota atteint : maximum 2 terminaux locaux simultanés.",
            }),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://test",
            ) as client:
                resp = await client.post("/echo/v1/terminals/chat-1/open", json={"mode": "local"})
                self.assertEqual(resp.status_code, 429)
                self.assertIn("Quota atteint", resp.json()["detail"])


if __name__ == "__main__":
    unittest.main()
