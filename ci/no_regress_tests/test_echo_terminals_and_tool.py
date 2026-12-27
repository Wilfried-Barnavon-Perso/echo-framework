# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires SSOT pour echo_terminals et manage_terminal (timeouts 900s/3600s et défauts)."""

from __future__ import annotations

import importlib.util
import inspect
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

import ast
import asyncio
from typing import Dict, Set
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_constants  # noqa: E402
import echo_terminals  # noqa: E402
from _test_isolation import ModuleIsolationGuard  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_code_executor_tool():
    mod_name = "echo_test_code_executor_tool"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    wm_stub = types.ModuleType("echo_window_manager")
    wm_stub.get_window_manager = lambda: mock.MagicMock()

    events_stub = types.ModuleType("echo_events")
    events_stub.EchoEvents = lambda *a, **kw: types.SimpleNamespace(
        status=mock.AsyncMock(),
        running=mock.AsyncMock(),
        error=mock.AsyncMock(),
        major=mock.AsyncMock(),
        clear_running=mock.AsyncMock(),
    )

    saved = sys.modules.get("echo_window_manager"), sys.modules.get("echo_events")
    sys.modules["echo_window_manager"] = wm_stub
    sys.modules["echo_events"] = events_stub
    try:
        spec = importlib.util.spec_from_file_location(mod_name, TOOLS_DIR / "code_executor_tool.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        for name, orig in zip(("echo_window_manager", "echo_events"), saved):
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig


class TestEchoTerminalsAndToolSsot(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.exec_tool_mod = _load_code_executor_tool()

    def test_signatures_use_ssot_defaults(self) -> None:
        sig_exec = inspect.signature(echo_terminals.worker_exec_in_terminal)
        self.assertEqual(sig_exec.parameters["timeout_sec"].default, 900)
        self.assertEqual(sig_exec.parameters["timeout_sec"].default, echo_constants.TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC)

        sig_write = inspect.signature(echo_terminals.worker_write_terminal)
        self.assertEqual(sig_write.parameters["wait_ms"].default, 400)
        self.assertEqual(sig_write.parameters["wait_ms"].default, echo_constants.TERMINAL_DEFAULT_WAIT_MS)

        sig_manage = inspect.signature(self.exec_tool_mod.Tools.manage_terminal)
        self.assertEqual(sig_manage.parameters["tail_lines"].default, 100)
        self.assertEqual(sig_manage.parameters["wait_ms"].default, 400)
        self.assertEqual(sig_manage.parameters["timeout_sec"].default, 900)

    async def test_worker_exec_in_terminal_timeout_bounds(self) -> None:
        captured_calls: list[dict] = []

        class _FakeResp:
            status_code = 200

            def json(self):
                return {"status": "success", "exit_code": 0, "output": "ok"}

        class _FakeClient:
            async def post(self, url, json=None, headers=None, timeout=None):
                captured_calls.append({"url": url, "json": json, "timeout": timeout})
                return _FakeResp()

        with mock.patch.object(echo_terminals, "get_internal_http_client", return_value=_FakeClient()):
            res_default = await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_1", "echo hi")
            self.assertEqual(res_default["status"], "success")
            self.assertEqual(captured_calls[-1]["json"]["timeout"], 900)
            self.assertEqual(captured_calls[-1]["timeout"], 910.0)

            res_900 = await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_1", "echo hi", timeout_sec=900)
            self.assertEqual(res_900["status"], "success")

            res_3600 = await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_1", "echo hi", timeout_sec=3600)
            self.assertEqual(res_3600["status"], "success")
            self.assertEqual(captured_calls[-1]["json"]["timeout"], 3600)
            self.assertEqual(captured_calls[-1]["timeout"], 3610.0)

            res_3601 = await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_1", "echo hi", timeout_sec=3601)
            self.assertEqual(res_3601["status"], "error")
            self.assertEqual(res_3601["error_code"], "invalid_arguments")
            self.assertIn("3600s", res_3601["error"])

            res_0 = await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_1", "echo hi", timeout_sec=0)
            self.assertEqual(res_0["error_code"], "invalid_arguments")

            res_bad = await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_1", "echo hi", timeout_sec="abc")  # type: ignore[arg-type]
            self.assertEqual(res_bad["error_code"], "invalid_arguments")
            self.assertIn("3600s", res_bad["error"])

    async def test_manage_terminal_timeout_validation_3600(self) -> None:
        tools = self.exec_tool_mod.Tools()
        res_too_high = await tools.manage_terminal(
            action="exec",
            command="sleep 1",
            timeout_sec=3601,
            __user__={"id": "u1"},
            __metadata__={"chat_id": "c1"},
        )
        self.assertEqual(res_too_high["status"]["status"], "error")
        self.assertEqual(res_too_high["status"]["error_code"], "invalid_arguments")
        self.assertIn("3600s", res_too_high["text"])

        res_zero = await tools.manage_terminal(
            action="exec",
            command="sleep 1",
            timeout_sec=0,
            __user__={"id": "u1"},
            __metadata__={"chat_id": "c1"},
        )
        self.assertEqual(res_zero["status"]["error_code"], "invalid_arguments")

        # 3600s est accepté et transmis à worker_exec_in_terminal
        fake_wm = types.SimpleNamespace(
            open_tab=mock.AsyncMock(),
            broadcast_terminal_state=mock.AsyncMock(),
        )
        with (
            mock.patch.object(self.exec_tool_mod, "get_window_manager", return_value=fake_wm),
            mock.patch.object(
                self.exec_tool_mod,
                "worker_list_terminals",
                mock.AsyncMock(return_value={
                    "status": "success",
                    "items": [{"id": "term_1", "name": "Terminal", "mode": "local", "alive": True, "agent_locked": False}],
                }),
            ),
            mock.patch.object(
                self.exec_tool_mod,
                "worker_exec_in_terminal",
                mock.AsyncMock(return_value={"status": "success", "exit_code": 0, "output": "done"}),
            ) as exec_mock,
        ):
            res_max = await tools.manage_terminal(
                action="exec",
                command="long_cmd",
                timeout_sec=3600,
                __user__={"id": "u1"},
                __metadata__={"chat_id": "c1"},
            )
            self.assertEqual(res_max["status"]["status"], "success")
            exec_mock.assert_awaited_once_with("u1", "c1", "term_1", "long_cmd", timeout_sec=3600)

    async def test_manage_terminal_list_distinguishes_active_and_dead_sessions(self) -> None:
        tools = self.exec_tool_mod.Tools()
        dead_item = {
            "id": "term_dead_1",
            "name": "Terminal",
            "mode": "local",
            "target": "local:/sandbox",
            "alive": False,
            "agent_locked": False,
        }
        with mock.patch.object(
            self.exec_tool_mod,
            "worker_list_terminals",
            mock.AsyncMock(return_value={"status": "success", "items": [dead_item]}),
        ):
            res = await tools.manage_terminal(
                action="list",
                __user__={"id": "u1"},
                __metadata__={"chat_id": "c1"},
            )
        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(res["status"]["active_count"], 0)
        self.assertEqual(res["status"]["count"], 0)
        self.assertEqual(res["status"]["total_retained"], 1)
        self.assertIn("**0 session(s) terminale(s) active(s)** *(+ 1 terminée(s) récemment)*", res["text"])
        self.assertIn("| `term_dead_1` | Terminal | local | `local:/sandbox` | Terminé |", res["text"])


class TestEchoTerminalsWorkerRoutingAndAggregation(unittest.IsolatedAsyncioTestCase):
    def test_resolve_terminal_worker_base_url_routing(self) -> None:
        self.assertEqual(echo_constants.ECHO_CLIENT_WORKER_BASE_URL, "http://echo-client:5000")
        self.assertEqual(echo_constants.ECHO_CODING_WORKER_BASE_URL, "http://echo-coding-worker:5000")

        self.assertEqual(
            echo_terminals.resolve_terminal_worker_base_url(mode="ssh"),
            echo_constants.ECHO_CLIENT_WORKER_BASE_URL,
        )
        self.assertEqual(
            echo_terminals.resolve_terminal_worker_base_url(session_id="ssht_abc123"),
            echo_constants.ECHO_CLIENT_WORKER_BASE_URL,
        )
        self.assertEqual(
            echo_terminals.resolve_terminal_worker_base_url(mode="local"),
            echo_constants.ECHO_CODING_WORKER_BASE_URL,
        )
        self.assertEqual(
            echo_terminals.resolve_terminal_worker_base_url(session_id="term_abc123"),
            echo_constants.ECHO_CODING_WORKER_BASE_URL,
        )
        self.assertEqual(
            echo_terminals.resolve_terminal_worker_base_url(session_id="unknown_id"),
            echo_constants.ECHO_CODING_WORKER_BASE_URL,
        )

    async def test_worker_open_terminal_and_session_ops_route_by_mode_and_prefix(self) -> None:
        calls: list[dict] = []

        class _FakeResp:
            def __init__(self, payload: dict):
                self.status_code = 200
                self._payload = payload
                self.text = ""

            def json(self):
                return self._payload

        class _FakeClient:
            async def post(self, url, json=None, headers=None, timeout=None):
                calls.append({"method": "POST", "url": url, "json": json})
                if url.endswith("/api/terminals"):
                    mode = (json or {}).get("mode", "local")
                    sid = "ssht_open1" if mode == "ssh" else "term_open1"
                    return _FakeResp({
                        "id": sid,
                        "mode": mode,
                        "name": (json or {}).get("name") or "Terminal",
                        "account_id": (json or {}).get("account_id") or "",
                        "target": "ubuntu@10.0.0.5:22" if mode == "ssh" else "local:/sandbox",
                        "alive": True,
                        "agent_locked": mode == "ssh",
                    })
                if url.endswith("/exec"):
                    return _FakeResp({"status": "success", "exit_code": 0, "output": "ok"})
                return _FakeResp({"status": "success", "text": "out"})

            async def get(self, url, params=None, headers=None, timeout=None):
                calls.append({"method": "GET", "url": url, "params": params})
                return _FakeResp({"text": "buf", "cursor": 3, "truncated": False})

            async def patch(self, url, json=None, headers=None, timeout=None):
                calls.append({"method": "PATCH", "url": url, "json": json})
                return _FakeResp({
                    "id": url.split("/")[-2],
                    "mode": "ssh",
                    "name": "vps",
                    "alive": True,
                    "agent_locked": bool((json or {}).get("agent_locked")),
                })

            async def delete(self, url, params=None, headers=None, timeout=None):
                calls.append({"method": "DELETE", "url": url, "params": params})
                return _FakeResp({"status": "terminated", "id": url.split("/")[-1]})

        ssh_creds = {
            "account_id": "prod-vps",
            "host": "10.0.0.5",
            "port": 22,
            "user": "ubuntu",
            "password": "pw",
            "private_key": "",
            "certificate": "",
            "description": "",
        }

        ssh_perms_state = {
            "permissions": {
                "ssh_read": True,
                "ssh_exec": True,
                "sftp_ro": True,
                "sftp_rw": False,
            },
            "defaults": {
                "ssh_read": True,
                "ssh_exec": False,
                "sftp_ro": True,
                "sftp_rw": False,
            },
            "overridden": True,
        }

        with (
            mock.patch.object(
                echo_terminals,
                "get_internal_http_client",
                return_value=_FakeClient(),
            ),
            mock.patch.object(
                echo_terminals, "ensure_echo_session_environment"
            ),
            mock.patch.object(echo_terminals, "sync_terminal_resource_sync"),
            mock.patch.object(
                echo_terminals, "mark_terminal_resource_closed_sync"
            ),
            mock.patch.object(
                echo_terminals,
                "get_effective_remote_permissions_sync",
                return_value=ssh_perms_state,
            ),
            mock.patch.object(
                echo_terminals,
                "set_chat_remote_permissions_sync",
                return_value=ssh_perms_state,
            ),
            mock.patch.object(
                echo_terminals,
                "load_and_validate_ssh_vault_account",
                return_value=(ssh_creds, None),
            ),
        ):
            r_ssh = await echo_terminals.worker_open_terminal("u1", "c1", mode="ssh", account_id="prod-vps")
            self.assertEqual(r_ssh["status"], "success")
            self.assertEqual(r_ssh["session"]["id"], "ssht_open1")

            r_local = await echo_terminals.worker_open_terminal("u1", "c1", mode="local")
            self.assertEqual(r_local["status"], "success")
            self.assertEqual(r_local["session"]["id"], "term_open1")

            await echo_terminals.worker_exec_in_terminal("u1", "c1", "ssht_open1", "id")
            await echo_terminals.worker_exec_in_terminal("u1", "c1", "term_open1", "pwd")
            await echo_terminals.worker_read_terminal("ssht_open1")
            await echo_terminals.worker_read_terminal("term_open1")
            await echo_terminals.worker_write_terminal("ssht_open1", "ls")
            await echo_terminals.worker_write_terminal("term_open1", "ls")
            await echo_terminals.worker_set_terminal_lock("u1", "c1", "ssht_open1", False)
            await echo_terminals.worker_set_terminal_lock("u1", "c1", "term_open1", True)
            await echo_terminals.worker_close_terminal("u1", "c1", "ssht_open1", actor="user")
            await echo_terminals.worker_close_terminal("u1", "c1", "term_open1", actor="agent")

        expected_urls = [
            ("POST", "http://echo-client:5000/api/terminals"),
            ("POST", "http://echo-coding-worker:5000/api/terminals"),
            ("POST", "http://echo-client:5000/api/terminals/ssht_open1/exec"),
            ("POST", "http://echo-coding-worker:5000/api/terminals/term_open1/exec"),
            ("GET", "http://echo-client:5000/api/terminals/ssht_open1/buffer"),
            ("GET", "http://echo-coding-worker:5000/api/terminals/term_open1/buffer"),
            ("POST", "http://echo-client:5000/api/terminals/ssht_open1/input"),
            ("POST", "http://echo-coding-worker:5000/api/terminals/term_open1/input"),
            ("GET", "http://echo-client:5000/api/terminals/ssht_open1"),
            ("PATCH", "http://echo-coding-worker:5000/api/terminals/term_open1/lock"),
            ("DELETE", "http://echo-client:5000/api/terminals/ssht_open1"),
            ("DELETE", "http://echo-coding-worker:5000/api/terminals/term_open1"),
        ]
        self.assertEqual([(c["method"], c["url"]) for c in calls], expected_urls)

    async def test_worker_list_terminals_aggregation_and_partial_outage(self) -> None:
        class _FakeResp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload
                self.text = ""

            def json(self):
                return self._payload

        local_item = {"id": "term_1", "mode": "local", "created_at": 200.0, "alive": True}
        ssh_item = {"id": "ssht_1", "mode": "ssh", "created_at": 100.0, "alive": True}

        # 1. Les deux workers répondent -> fusion triée par created_at
        class _BothOkClient:
            async def get(self, url, params=None, headers=None, timeout=None):
                if url.startswith(echo_constants.ECHO_CLIENT_WORKER_BASE_URL):
                    return _FakeResp(200, {"items": [ssh_item]})
                return _FakeResp(200, {"items": [local_item]})

        with (
            mock.patch.object(echo_terminals, "get_internal_http_client", return_value=_BothOkClient()),
            mock.patch.object(echo_terminals, "_reconcile_terminal_db_sync") as rec_mock,
        ):
            res_both = await echo_terminals.worker_list_terminals("u1", "c1")

        self.assertEqual(res_both["status"], "success")
        self.assertEqual(res_both["count"], 2)
        self.assertEqual([i["id"] for i in res_both["items"]], ["ssht_1", "term_1"])
        self.assertNotIn("warning", res_both)
        self.assertEqual(
            rec_mock.call_args.args[4],
            {echo_constants.ECHO_CODING_WORKER_BASE_URL, echo_constants.ECHO_CLIENT_WORKER_BASE_URL},
        )

        # 2. echo-client injoignable, echo-coding-worker OK -> tolérance panne partielle + warning
        class _ClientDownClient:
            async def get(self, url, params=None, headers=None, timeout=None):
                if url.startswith(echo_constants.ECHO_CLIENT_WORKER_BASE_URL):
                    raise httpx.ConnectError("connection refused")
                return _FakeResp(200, {"items": [local_item]})

        with (
            mock.patch.object(echo_terminals, "get_internal_http_client", return_value=_ClientDownClient()),
            mock.patch.object(echo_terminals, "_reconcile_terminal_db_sync") as rec_partial,
        ):
            res_partial = await echo_terminals.worker_list_terminals("u1", "c1")

        self.assertEqual(res_partial["status"], "success")
        self.assertEqual(res_partial["count"], 1)
        self.assertEqual([i["id"] for i in res_partial["items"]], ["term_1"])
        self.assertIn("Client Worker", res_partial["warning"])
        self.assertEqual(rec_partial.call_args.args[4], {echo_constants.ECHO_CODING_WORKER_BASE_URL})

        # 3. Les deux workers en panne -> erreur worker_unreachable
        class _AllDownClient:
            async def get(self, url, params=None, headers=None, timeout=None):
                raise httpx.ConnectError("network down")

        with (
            mock.patch.object(echo_terminals, "get_internal_http_client", return_value=_AllDownClient()),
            mock.patch.object(echo_terminals, "_reconcile_terminal_db_sync"),
        ):
            res_down = await echo_terminals.worker_list_terminals("u1", "c1")

        self.assertEqual(res_down["status"], "error")
        self.assertEqual(res_down["error_code"], "worker_unreachable")
        self.assertEqual(res_down["items"], [])
        self.assertEqual(res_down["count"], 0)

    async def test_worker_get_terminal_routing_and_errors(self) -> None:
        calls: list[dict] = []

        class _FakeResp:
            def __init__(self, status_code: int, payload: dict | None = None):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        class _RoutingClient:
            async def get(self, url, headers=None, timeout=None):
                calls.append({"url": url, "headers": headers or {}})
                if "term_ok" in url:
                    return _FakeResp(200, {"id": "term_ok", "user_id": "u1", "chat_id": "c1", "alive": True})
                if "ssht_ok" in url:
                    return _FakeResp(200, {"id": "ssht_ok", "user_id": "u1", "chat_id": "c1", "alive": True})
                if "term_404" in url:
                    return _FakeResp(404, {"detail": "not found"})
                if "term_500" in url:
                    return _FakeResp(500, {"detail": "boom"})
                if "ssht_err" in url:
                    raise httpx.ConnectError("connection refused")
                return _FakeResp(404, {})

        with mock.patch.object(echo_terminals, "get_internal_http_client", return_value=_RoutingClient()):
            data_local, err_local = await echo_terminals.worker_get_terminal("term_ok", user_id="u1", chat_id="c1")
            self.assertIsNone(err_local)
            self.assertEqual(data_local["id"], "term_ok")
            self.assertEqual(calls[-1]["url"], "http://echo-coding-worker:5000/api/terminals/term_ok")
            self.assertEqual(calls[-1]["headers"], {"X-User-Id": "u1", "X-Session-Id": "c1"})

            data_ssh, err_ssh = await echo_terminals.worker_get_terminal("ssht_ok", user_id="u1")
            self.assertIsNone(err_ssh)
            self.assertEqual(data_ssh["id"], "ssht_ok")
            self.assertEqual(calls[-1]["url"], "http://echo-client:5000/api/terminals/ssht_ok")
            self.assertEqual(calls[-1]["headers"], {"X-User-Id": "u1"})

            data_bad, err_bad = await echo_terminals.worker_get_terminal("unknown_123", user_id="u1")
            self.assertIsNone(data_bad)
            self.assertEqual(err_bad, "invalid_prefix")

            data_404, err_404 = await echo_terminals.worker_get_terminal("term_404", user_id="u1")
            self.assertIsNone(data_404)
            self.assertEqual(err_404, "not_found")

            data_500, err_500 = await echo_terminals.worker_get_terminal("term_500", user_id="u1")
            self.assertIsNone(data_500)
            self.assertEqual(err_500, "worker_unreachable")

            data_net, err_net = await echo_terminals.worker_get_terminal("ssht_err", user_id="u1")
            self.assertIsNone(data_net)
            self.assertEqual(err_net, "worker_unreachable")

    def test_reconcile_terminal_db_sync_preserves_unreachable_worker_sessions(self) -> None:
        existing_rows = [
            {
                "id": "term_gone_local",
                "name": "Terminal",
                "status": "active_unlocked",
                "storage_path": "local:/sandbox",
                "metadata": {"mode": "local", "alive": True, "agent_locked": False},
            },
            {
                "id": "ssht_remote_unverified",
                "name": "vps-prod",
                "status": "active_locked",
                "storage_path": "ssh://vps-prod (ubuntu@10.0.0.5:22)",
                "metadata": {"mode": "ssh", "alive": True, "agent_locked": True},
            },
        ]
        fake_sm = mock.MagicMock()
        fake_sm.get_resources.return_value = existing_rows

        with (
            mock.patch.object(echo_terminals, "get_echo_session_path", return_value="/tmp/fake_session.db"),
            mock.patch.object(echo_terminals.os.path, "exists", return_value=True),
            mock.patch.object(echo_terminals, "EchoStateManager", return_value=fake_sm),
            mock.patch.object(echo_terminals, "mark_terminal_resource_closed_sync") as close_mock,
            mock.patch.object(echo_terminals, "sync_terminal_resource_sync") as sync_mock,
        ):
            # Seul echo-coding-worker est joignable -> term_gone_local fermé, ssht_remote_unverified préservé
            echo_terminals._reconcile_terminal_db_sync(
                user_id="u1",
                chat_id="c1",
                live_sessions=[],
                worker_reachable=True,
                reachable_workers={echo_constants.ECHO_CODING_WORKER_BASE_URL},
            )
            close_mock.assert_called_once_with("u1", "c1", "term_gone_local")
            sync_mock.assert_not_called()

            # Aucun worker joignable -> aucune clôture anticipée
            close_mock.reset_mock()
            echo_terminals._reconcile_terminal_db_sync(
                user_id="u1",
                chat_id="c1",
                live_sessions=[],
                worker_reachable=False,
                reachable_workers=set(),
            )
            close_mock.assert_not_called()

    async def test_manage_terminal_open_ssh_reports_real_lock_state(self) -> None:
        exec_tool_mod = _load_code_executor_tool()
        tools = exec_tool_mod.Tools()
        user = {"id": "u1"}
        meta = {"chat_id": "c1"}

        async def _fake_open_unlocked(*args, **kwargs):
            return {
                "status": "success",
                "session": {
                    "id": "ssht_u1",
                    "name": "PC Test Wil",
                    "mode": "ssh",
                    "target": "wilfr@192.168.1.50:22",
                    "agent_locked": False,
                },
            }

        async def _fake_open_locked(*args, **kwargs):
            return {
                "status": "success",
                "session": {
                    "id": "ssht_l1",
                    "name": "PC Test Wil",
                    "mode": "ssh",
                    "target": "wilfr@192.168.1.50:22",
                    "agent_locked": True,
                },
            }

        with (
            mock.patch.object(exec_tool_mod, "get_window_manager", return_value=mock.MagicMock()),
            mock.patch.object(exec_tool_mod.echo_i18n, "resolve_backend_lang", return_value="fr"),
            mock.patch.object(exec_tool_mod, "_ensure_terminal_tab_open", new=mock.AsyncMock()),
            mock.patch.object(exec_tool_mod, "_open_and_broadcast_terminal", side_effect=_fake_open_unlocked),
        ):
            res_u = await tools.manage_terminal(
                action="open",
                mode="ssh",
                account_id="PC Test Wil",
                __user__=user,
                __metadata__=meta,
            )
        self.assertEqual(res_u["status"]["status"], "success")
        self.assertIn("🔓 déverrouillée", res_u["text"])
        self.assertNotIn("verrouillée en lecture seule", res_u["text"])

        with (
            mock.patch.object(exec_tool_mod, "get_window_manager", return_value=mock.MagicMock()),
            mock.patch.object(exec_tool_mod.echo_i18n, "resolve_backend_lang", return_value="fr"),
            mock.patch.object(exec_tool_mod, "_ensure_terminal_tab_open", new=mock.AsyncMock()),
            mock.patch.object(exec_tool_mod, "_open_and_broadcast_terminal", side_effect=_fake_open_locked),
        ):
            res_l = await tools.manage_terminal(
                action="open",
                mode="ssh",
                account_id="PC Test Wil",
                __user__=user,
                __metadata__=meta,
            )
        self.assertEqual(res_l["status"]["status"], "success")
        self.assertIn("verrouillée en lecture seule", res_l["text"])
        self.assertNotIn("🔓 déverrouillée", res_l["text"])


CODING_WORKER_API = REPO_ROOT / "21-docker-coding-worker" / "worker_api.py"
CLIENT_WORKER_API = REPO_ROOT / "28-docker-client" / "worker_api.py"
ECHO_TERMINAL_CODEC = LIBS_DIR / "echo_terminal_codec.py"
ECHO_DESKTOP_HUB = LIBS_DIR / "echo_desktop_hub.py"
CODE_EXECUTOR_TOOL = TOOLS_DIR / "code_executor_tool.py"


def _extract_terminal_signal_map(file_path: Path, var_name: str = "_TERMINAL_SIGNAL_MAP") -> Dict[str, str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == var_name:
                    val = ast.literal_eval(node.value)
                    assert isinstance(val, dict)
                    return val
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == var_name and node.value is not None:
                val = ast.literal_eval(node.value)
                assert isinstance(val, dict)
                return val
    raise AssertionError(f"{var_name} introuvable dans {file_path}")


def _assert_reexports_terminal_signal_map(file_path: Path) -> None:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    imported_from_codec = False
    reexported_alias = False
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "echo_terminal_codec":
            if any(alias.name == "TERMINAL_SIGNAL_MAP" and alias.asname is None for alias in node.names):
                imported_from_codec = True
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_TERMINAL_SIGNAL_MAP":
                    if isinstance(node.value, ast.Name) and node.value.id == "TERMINAL_SIGNAL_MAP":
                        reexported_alias = True
        elif isinstance(node, ast.AnnAssign):
            if (
                isinstance(node.target, ast.Name)
                and node.target.id == "_TERMINAL_SIGNAL_MAP"
                and isinstance(node.value, ast.Name)
                and node.value.id == "TERMINAL_SIGNAL_MAP"
            ):
                reexported_alias = True
    assert imported_from_codec, f"Import TERMINAL_SIGNAL_MAP depuis echo_terminal_codec absent dans {file_path}"
    assert reexported_alias, f"Réexport _TERMINAL_SIGNAL_MAP = TERMINAL_SIGNAL_MAP absent dans {file_path}"


def _extract_signal_key_literal_values(file_path: Path) -> Set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "manage_terminal":
            for arg in node.args.args:
                if arg.arg == "signal_key" and arg.annotation is not None:
                    # Optional[Literal[...]] -> Subscript(Optional, Subscript(Literal, Tuple|Constant))
                    opt = arg.annotation
                    if isinstance(opt, ast.Subscript) and isinstance(opt.slice, ast.Subscript):
                        lit_slice = opt.slice.slice
                        if isinstance(lit_slice, ast.Tuple):
                            return {str(ast.literal_eval(elt)) for elt in lit_slice.elts}
    raise AssertionError(f"Annotation Literal de signal_key introuvable dans {file_path}")


class TestTerminalSignalKeys(unittest.TestCase):
    """Vérifie la parité SSOT des 23 touches et la validation de manage_terminal(action='write')."""

    def test_worker_signal_maps_identical_and_23_keys(self) -> None:
        map_coding = _extract_terminal_signal_map(CODING_WORKER_API)
        map_codec = _extract_terminal_signal_map(ECHO_TERMINAL_CODEC, var_name="TERMINAL_SIGNAL_MAP")
        self.assertEqual(len(map_codec), 23)
        self.assertEqual(len(map_coding), 23)
        self.assertEqual(map_coding, map_codec)
        _assert_reexports_terminal_signal_map(CLIENT_WORKER_API)
        _assert_reexports_terminal_signal_map(ECHO_DESKTOP_HUB)

    def test_code_executor_literal_matches_worker_map(self) -> None:
        map_coding = _extract_terminal_signal_map(CODING_WORKER_API)
        map_codec = _extract_terminal_signal_map(ECHO_TERMINAL_CODEC, var_name="TERMINAL_SIGNAL_MAP")
        literal_keys = _extract_signal_key_literal_values(CODE_EXECUTOR_TOOL)
        self.assertEqual(literal_keys, set(map_codec.keys()))
        self.assertEqual(literal_keys, set(map_coding.keys()))

    def test_manage_terminal_write_validation(self) -> None:
        mod = _load_code_executor_tool()
        tools = mod.Tools()
        user = {"id": "user-1"}
        meta = {"chat_id": "chat-1"}

        with mock.patch.object(mod.echo_i18n, "resolve_backend_lang", return_value="fr"):
            res_caret = asyncio.run(
                tools.manage_terminal(
                    action="write",
                    session_id="term_1",
                    command="^C",
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(res_caret["status"]["error_code"], "invalid_arguments")

            res_zero = asyncio.run(
                tools.manage_terminal(
                    action="write",
                    session_id="term_1",
                    signal_key="left",
                    signal_repeat=0,
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(res_zero["status"]["error_code"], "invalid_arguments")

            res_over = asyncio.run(
                tools.manage_terminal(
                    action="write",
                    session_id="term_1",
                    signal_key="left",
                    signal_repeat=101,
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(res_over["status"]["error_code"], "invalid_arguments")

            res_bool = asyncio.run(
                tools.manage_terminal(
                    action="write",
                    session_id="term_1",
                    signal_key="left",
                    signal_repeat=True,
                    __user__=user,
                    __metadata__=meta,
                )
            )
            self.assertEqual(res_bool["status"]["error_code"], "invalid_arguments")


if __name__ == "__main__":
    unittest.main()
