# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Lot 2 SFTP & Permissions : chat_views, WindowManager, code_executor_tool et terminals router."""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi import FastAPI
from pydantic import ValidationError

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from echo_window_manager import EchoWindowManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from _test_stubs import (  # noqa: E402
    load_chat_views_module as _shared_load_chat_views_module,
    load_module_with_stubs as _load_module_with_stubs,
    load_terminals_router_module as _shared_load_terminals_router_module,
)


def _load_chat_views_module():
    return _shared_load_chat_views_module("echo_test_sftp_chat_views")


def _load_terminals_router_module():
    return _shared_load_terminals_router_module("echo_test_sftp_terminals_router")


def _load_code_executor_tool():
    """Charge 12-owui-tools/code_executor_tool.py avec stubs légers pour WM et Events."""
    mod_name = "echo_test_sftp_code_executor_tool"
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

    return _load_module_with_stubs(
        mod_name,
        TOOLS_DIR / "code_executor_tool.py",
        {
            "echo_window_manager": wm_stub,
            "echo_events": events_stub,
        },
    )


class TestPanelTabSftp(unittest.TestCase):
    """Vérifie l'acceptation du kind='echo-sftp' dans models/chat_views.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chat_views = _load_chat_views_module()

    def test_panel_tab_accepts_echo_sftp_kind(self) -> None:
        tab = self.chat_views.PanelTab(
            id="t1",
            kind="echo-sftp",
            label="SFTP",
            terminalAccountId="vps",
            terminalTarget="u@h:22",
        )
        self.assertEqual(tab.kind, "echo-sftp")
        self.assertEqual(tab.terminalAccountId, "vps")
        self.assertEqual(tab.terminalTarget, "u@h:22")

    def test_panel_tab_rejects_unknown_kind(self) -> None:
        with self.assertRaises(ValidationError):
            self.chat_views.PanelTab(
                id="t2",
                kind="echo-ftp",
                label="Bad",
            )


class TestWindowManagerRemotePermissions(unittest.IsolatedAsyncioTestCase):
    """Vérifie EchoWindowManager.broadcast_remote_permissions."""

    async def test_broadcast_remote_permissions_with_and_without_chat_id(self) -> None:
        wm = EchoWindowManager()
        perms_state = {
            "permissions": {"ssh_read": True, "ssh_exec": False, "sftp_ro": True, "sftp_rw": False},
            "defaults": {"ssh_read": True, "ssh_exec": False, "sftp_ro": True, "sftp_rw": False},
            "overridden": True,
        }
        with (
            mock.patch.object(wm, "broadcast_to_chat", mock.AsyncMock()) as m_chat,
            mock.patch.object(wm, "broadcast", mock.AsyncMock()) as m_user,
        ):
            await wm.broadcast_remote_permissions("u1", "c1", perms_state)
            expected_event = {
                "type": "echo_remote_permissions",
                "chat_id": "c1",
                "permissions": perms_state["permissions"],
                "defaults": perms_state["defaults"],
                "overridden": True,
            }
            m_chat.assert_awaited_once_with("u1", "c1", expected_event)
            m_user.assert_not_awaited()

            m_chat.reset_mock()
            await wm.broadcast_remote_permissions("u1", "", perms_state)
            m_user.assert_awaited_once_with(
                "u1",
                {
                    **expected_event,
                    "chat_id": "",
                },
            )
            m_chat.assert_not_awaited()


class TestCodeExecutorManageSftpAndTerminal(unittest.IsolatedAsyncioTestCase):
    """Vérifie Tools.manage_sftp et les mises à jour RBAC de Tools.manage_terminal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool_mod = _load_code_executor_tool()

    def setUp(self) -> None:
        self.tools = self.tool_mod.Tools()
        self.user = {"id": "u1"}
        self.meta = {"chat_id": "c1"}

    async def test_manage_sftp_headless_forbidden(self) -> None:
        res = await self.tools.manage_sftp(
            action="list",
            account_id="vps",
            __user__=self.user,
            __metadata__={"chat_id": "c1", "automation_id": "cron-1"},
        )
        self.assertEqual(res["status"]["status"], "error")
        self.assertEqual(res["status"]["error_code"], "headless_forbidden")

    async def test_manage_sftp_all_actions_and_zero_content_exposure(self) -> None:
        # 1. list
        list_ret = {
            "status": "success",
            "account_id": "vps",
            "target": "u@h:22",
            "path": "/home/u",
            "total": 2,
            "truncated": False,
            "entries": [
                {"name": "logs", "is_dir": True, "is_link": False, "size": None},
                {"name": "app.conf", "is_dir": False, "is_link": False, "size": 512},
            ],
        }
        with mock.patch.object(self.tool_mod, "sftp_list", mock.AsyncMock(return_value=list_ret)) as m_list:
            res_list = await self.tools.manage_sftp(
                action="list",
                account_id="vps",
                remote_path="/home/u",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_list["status"]["status"], "success")
            self.assertIn("Dossier | - | logs", res_list["text"])
            self.assertIn("Fichier | 512 o | app.conf", res_list["text"])
            self.assertEqual(m_list.await_args.kwargs["actor"], "agent")

        # 2. stat
        stat_ret = {
            "status": "success",
            "account_id": "vps",
            "target": "u@h:22",
            "path": "/home/u/app.conf",
            "is_dir": False,
            "is_link": False,
            "size": 512,
            "permissions": 0o644,
        }
        with mock.patch.object(self.tool_mod, "sftp_stat", mock.AsyncMock(return_value=stat_ret)) as m_stat:
            res_stat = await self.tools.manage_sftp(
                action="stat",
                account_id="vps",
                remote_path="/home/u/app.conf",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_stat["status"]["status"], "success")
            self.assertIn("/home/u/app.conf", res_stat["text"])
            self.assertEqual(m_stat.await_args.kwargs["actor"], "agent")

        # 3. download (aucun contenu binaire/texte du fichier ne doit transiter par le LLM)
        dl_ret = {
            "status": "success",
            "account_id": "vps",
            "target": "u@h:22",
            "remote_path": "/etc/secret.bin",
            "workspace": "sandbox",
            "local_path": "secret.bin",
            "size_bytes": 128,
            "commit_hash": None,
            "aec_event_id": "evt-dl-1",
        }
        with mock.patch.object(self.tool_mod, "sftp_download_to_codex", mock.AsyncMock(return_value=dl_ret)) as m_dl:
            res_dl = await self.tools.manage_sftp(
                action="download",
                account_id="vps",
                remote_path="/etc/secret.bin",
                workspace="sandbox",
                local_path="secret.bin",
                overwrite=True,
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_dl["status"]["status"], "success")
            self.assertEqual(res_dl["status"]["workspace"], "sandbox")
            self.assertEqual(res_dl["status"]["local_path"], "secret.bin")
            self.assertEqual(res_dl["status"]["size_bytes"], 128)
            self.assertEqual(res_dl["status"]["aec_event_id"], "evt-dl-1")
            self.assertNotIn("content", res_dl["status"])
            self.assertNotIn("data", res_dl["status"])
            self.assertIn("sandbox/secret.bin", res_dl["text"])
            self.assertEqual(m_dl.await_args.kwargs["actor"], "agent")

        # 4. upload
        up_ret = {
            "status": "success",
            "account_id": "vps",
            "target": "u@h:22",
            "workspace": "main",
            "local_path": "deploy.sh",
            "remote_path": "deploy.sh",
            "size_bytes": 256,
        }
        with mock.patch.object(self.tool_mod, "sftp_upload_from_codex", mock.AsyncMock(return_value=up_ret)) as m_up:
            res_up = await self.tools.manage_sftp(
                action="upload",
                account_id="vps",
                workspace="main",
                local_path="deploy.sh",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_up["status"]["status"], "success")
            self.assertEqual(res_up["status"]["remote_path"], "deploy.sh")
            self.assertEqual(m_up.await_args.kwargs["remote_path"], "")
            self.assertEqual(m_up.await_args.kwargs["actor"], "agent")

        # 5. mkdir
        with mock.patch.object(
            self.tool_mod,
            "sftp_mkdir",
            mock.AsyncMock(return_value={"status": "success", "path": "/tmp/sub"}),
        ) as m_mk:
            res_mk = await self.tools.manage_sftp(
                action="mkdir",
                account_id="vps",
                remote_path="/tmp/sub",
                parents=True,
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_mk["status"]["status"], "success")
            self.assertTrue(m_mk.await_args.kwargs["parents"])
            self.assertEqual(m_mk.await_args.kwargs["actor"], "agent")

        # 6. rename
        with mock.patch.object(
            self.tool_mod,
            "sftp_rename",
            mock.AsyncMock(return_value={"status": "success", "old_path": "/a", "new_path": "/b"}),
        ) as m_rn:
            res_rn = await self.tools.manage_sftp(
                action="rename",
                account_id="vps",
                remote_path="/a",
                new_remote_path="/b",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_rn["status"]["status"], "success")
            self.assertEqual(m_rn.await_args.kwargs["old_path"], "/a")
            self.assertEqual(m_rn.await_args.kwargs["new_path"], "/b")
            self.assertEqual(m_rn.await_args.kwargs["actor"], "agent")

        # 7. delete
        with mock.patch.object(
            self.tool_mod,
            "sftp_delete",
            mock.AsyncMock(return_value={"status": "success", "path": "/tmp/sub"}),
        ) as m_del:
            res_del = await self.tools.manage_sftp(
                action="delete",
                account_id="vps",
                remote_path="/tmp/sub",
                recursive=True,
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_del["status"]["status"], "success")
            self.assertTrue(m_del.await_args.kwargs["recursive"])
            self.assertEqual(m_del.await_args.kwargs["actor"], "agent")

    async def test_manage_sftp_propagates_remote_permission_denied_423(self) -> None:
        denied_payload = {
            "status": "error",
            "error_code": "remote_permission_denied",
            "http_status": 423,
            "permission": "sftp_ro",
            "error": "Droit sftp_ro désactivé pour ce chat.",
        }
        with mock.patch.object(self.tool_mod, "sftp_list", mock.AsyncMock(return_value=denied_payload)):
            res_ro = await self.tools.manage_sftp(
                action="list",
                account_id="vps",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_ro["status"]["status"], "error")
            self.assertEqual(res_ro["status"]["error_code"], "remote_permission_denied")
            self.assertEqual(res_ro["status"]["http_status"], 423)

        denied_rw = {
            "status": "error",
            "error_code": "remote_permission_denied",
            "http_status": 423,
            "permission": "sftp_rw",
            "error": "Droit sftp_rw désactivé pour ce chat.",
        }
        with mock.patch.object(self.tool_mod, "sftp_upload_from_codex", mock.AsyncMock(return_value=denied_rw)):
            res_rw = await self.tools.manage_sftp(
                action="upload",
                account_id="vps",
                local_path="f.txt",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_rw["status"]["status"], "error")
            self.assertEqual(res_rw["status"]["error_code"], "remote_permission_denied")
            self.assertEqual(res_rw["status"]["http_status"], 423)

    async def test_manage_sftp_recursive_download_and_upload(self) -> None:
        dl_dir_ret = {
            "status": "success",
            "recursive": True,
            "is_dir": True,
            "account_id": "vps",
            "target": "u@h:22",
            "remote_path": "/srv/app",
            "workspace": "main",
            "local_path": "app",
            "files_count": 4,
            "dirs_count": 2,
            "skipped_symlinks": 1,
            "size_bytes": 1024,
            "files": ["app/a.py"],
            "commit_hash": "abc123",
            "aec_event_id": "evt-dir-1",
        }
        with mock.patch.object(
            self.tool_mod, "sftp_download_to_codex", mock.AsyncMock(return_value=dl_dir_ret)
        ) as m_dl:
            res_dl = await self.tools.manage_sftp(
                action="download",
                account_id="vps",
                remote_path="/srv/app",
                workspace="main",
                recursive=True,
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertTrue(m_dl.await_args.kwargs["recursive"])
            self.assertEqual(res_dl["status"]["status"], "success")
            self.assertTrue(res_dl["status"]["is_dir"])
            self.assertTrue(res_dl["status"]["recursive"])
            self.assertEqual(res_dl["status"]["files_count"], 4)
            self.assertEqual(res_dl["status"]["dirs_count"], 2)
            self.assertEqual(res_dl["status"]["skipped_symlinks"], 1)
            self.assertIn("4 fichier(s)", res_dl["text"])
            self.assertIn("2 dossier(s)", res_dl["text"])
            self.assertIn("1 lien(s) symbolique(s) ignoré(s)", res_dl["text"])

        up_dir_ret = {
            "status": "success",
            "recursive": True,
            "is_dir": True,
            "account_id": "vps",
            "target": "u@h:22",
            "workspace": "sandbox",
            "local_path": "pkg",
            "remote_path": "/srv/pkg",
            "files_count": 3,
            "dirs_count": 2,
            "skipped_symlinks": 0,
            "size_bytes": 512,
            "files": ["a.txt"],
        }
        with mock.patch.object(
            self.tool_mod, "sftp_upload_from_codex", mock.AsyncMock(return_value=up_dir_ret)
        ) as m_up:
            res_up = await self.tools.manage_sftp(
                action="upload",
                account_id="vps",
                workspace="sandbox",
                local_path="pkg",
                remote_path="/srv/pkg",
                recursive=True,
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertTrue(m_up.await_args.kwargs["recursive"])
            self.assertEqual(res_up["status"]["status"], "success")
            self.assertTrue(res_up["status"]["is_dir"])
            self.assertEqual(res_up["status"]["files_count"], 3)
            self.assertEqual(res_up["status"]["dirs_count"], 2)
            self.assertIn("3 fichier(s)", res_up["text"])

    async def test_manage_terminal_read_and_write_pass_uid_cid_and_handle_locked(self) -> None:
        with mock.patch.object(
            self.tool_mod,
            "worker_read_terminal",
            mock.AsyncMock(return_value={"status": "success", "text": "hello", "cursor": 5}),
        ) as m_read:
            res_ok = await self.tools.manage_terminal(
                action="read",
                session_id="ssht_1",
                tail_lines=50,
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_ok["status"]["status"], "success")
            self.assertEqual(m_read.await_args.kwargs["user_id"], "u1")
            self.assertEqual(m_read.await_args.kwargs["chat_id"], "c1")
            self.assertEqual(m_read.await_args.kwargs["actor"], "agent")

        with mock.patch.object(
            self.tool_mod,
            "worker_read_terminal",
            mock.AsyncMock(return_value={
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "error": "Lecture SSH bloquée par verrou.",
            }),
        ):
            res_locked = await self.tools.manage_terminal(
                action="read",
                session_id="ssht_1",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_locked["status"]["status"], "error")
            self.assertEqual(res_locked["status"]["error_code"], "terminal_locked")
            self.assertTrue(res_locked["status"]["agent_locked"])

        with mock.patch.object(
            self.tool_mod,
            "worker_write_terminal",
            mock.AsyncMock(return_value={"status": "success", "text": "out", "cursor": 3}),
        ) as m_write:
            res_write = await self.tools.manage_terminal(
                action="write",
                session_id="ssht_1",
                command="ls",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res_write["status"]["status"], "success")
            self.assertEqual(m_write.await_args.kwargs["user_id"], "u1")
            self.assertEqual(m_write.await_args.kwargs["chat_id"], "c1")
            self.assertEqual(m_write.await_args.kwargs["actor"], "agent")

    async def test_manage_terminal_list_exposes_ssh_targets_and_capabilities(
        self,
    ) -> None:
        fake_targets = [
            {
                "account_id": "pc-test",
                "host": "10.0.0.5",
                "port": 22,
                "user": "u",
                "description": "",
                "has_certificate": False,
                "capabilities": {
                    "ssh": False,
                    "sftp": True,
                    "ssh_error": "PTY disabled",
                    "sftp_error": None,
                    "checked_at": 1700000000.0,
                },
            },
            {
                "account_id": "unprobed",
                "host": "10.0.0.6",
                "port": 22,
                "user": "root",
                "description": "",
                "has_certificate": False,
                "capabilities": None,
            },
        ]
        with (
            mock.patch.object(
                self.tool_mod,
                "worker_list_terminals",
                mock.AsyncMock(return_value={"status": "success", "items": []}),
            ),
            mock.patch.object(
                self.tool_mod,
                "list_user_ssh_vault_targets_sync",
                return_value=fake_targets,
            ),
        ):
            res = await self.tools.manage_terminal(
                action="list",
                __user__=self.user,
                __metadata__=self.meta,
            )
            self.assertEqual(res["status"]["status"], "success")
            self.assertEqual(res["status"]["ssh_targets"], fake_targets)
            self.assertIn("Cibles SSH configurées", res["text"])
            self.assertIn("`pc-test` (u@10.0.0.5:22) : SSH=non, SFTP=oui", res["text"])
            self.assertIn("`unprobed` (root@10.0.0.6:22) : non sondé", res["text"])


class TestWebuiTerminalsSftpAndPermissionsRouter(unittest.IsolatedAsyncioTestCase):
    """Vérifie les routes permissions SSH/SFTP et les 7 routes SFTP dans terminals.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.router_mod = _load_terminals_router_module()

    def setUp(self) -> None:
        self.user = types.SimpleNamespace(id="user-1", role="user")
        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/echo/v1/terminals")
        self.app.dependency_overrides[self.router_mod.get_echo_verified_user] = lambda: self.user
        self.router_mod.Chats.has_chat_access = mock.AsyncMock(return_value=True)

    async def test_permissions_defaults_and_chat_routes(self) -> None:
        fake_wm = types.SimpleNamespace(
            broadcast_terminal_state=mock.AsyncMock(),
            broadcast_remote_permissions=mock.AsyncMock(),
        )
        default_perms = {"ssh_read": True, "ssh_exec": False, "sftp_ro": True, "sftp_rw": False}
        updated_defaults = {"ssh_read": True, "ssh_exec": True, "sftp_ro": True, "sftp_rw": False}
        chat_state = {"permissions": updated_defaults, "defaults": default_perms, "overridden": True}
        reset_state = {"permissions": default_perms, "defaults": default_perms, "overridden": False}

        with (
            mock.patch.object(self.router_mod, "get_window_manager", return_value=fake_wm),
            mock.patch.object(self.router_mod, "get_default_remote_permissions_sync", return_value=default_perms),
            mock.patch.object(self.router_mod, "set_default_remote_permissions_sync", return_value=updated_defaults) as m_set_def,
            mock.patch.object(self.router_mod, "get_effective_remote_permissions_sync", return_value=chat_state),
            mock.patch.object(self.router_mod, "set_chat_remote_permissions_sync", return_value=chat_state) as m_set_chat,
            mock.patch.object(self.router_mod, "reset_chat_remote_permissions_sync", return_value=reset_state) as m_rst_chat,
            mock.patch.object(self.router_mod, "worker_list_terminals", mock.AsyncMock(return_value={"status": "success", "items": []})) as m_wlist,
            mock.patch.object(self.router_mod, "worker_set_terminal_lock", mock.AsyncMock(return_value={"status": "success", "session": {"id": "ssht_1", "agent_locked": False}})),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://test",
            ) as client:
                r_get_def = await client.get("/echo/v1/terminals/permissions/defaults")
                self.assertEqual(r_get_def.status_code, 200)
                self.assertEqual(r_get_def.json(), {"permissions": default_perms})

                r_put_empty = await client.put("/echo/v1/terminals/permissions/defaults", json={})
                self.assertEqual(r_put_empty.status_code, 400)

                r_put_def = await client.put("/echo/v1/terminals/permissions/defaults", json={"ssh_exec": True})
                self.assertEqual(r_put_def.status_code, 200)
                self.assertEqual(r_put_def.json(), {"permissions": updated_defaults})
                m_set_def.assert_called_once_with("user-1", {"ssh_exec": True})

                r_get_chat = await client.get("/echo/v1/terminals/chat-1/permissions")
                self.assertEqual(r_get_chat.status_code, 200)
                self.assertEqual(r_get_chat.json()["chat_id"], "chat-1")
                self.assertTrue(r_get_chat.json()["overridden"])

                r_patch_empty = await client.patch("/echo/v1/terminals/chat-1/permissions", json={})
                self.assertEqual(r_patch_empty.status_code, 400)

                r_patch = await client.patch("/echo/v1/terminals/chat-1/permissions", json={"ssh_exec": True})
                self.assertEqual(r_patch.status_code, 200)
                m_set_chat.assert_called_once_with("user-1", "chat-1", {"ssh_exec": True})
                fake_wm.broadcast_remote_permissions.assert_awaited_with("user-1", "chat-1", chat_state)
                self.assertTrue(m_wlist.await_count >= 1)
                self.assertEqual(m_wlist.await_args.kwargs.get("mode"), "ssh")

                fake_wm.broadcast_remote_permissions.reset_mock()
                r_del = await client.delete("/echo/v1/terminals/chat-1/permissions")
                self.assertEqual(r_del.status_code, 200)
                self.assertFalse(r_del.json()["overridden"])
                m_rst_chat.assert_called_once_with("user-1", "chat-1")
                fake_wm.broadcast_remote_permissions.assert_awaited_once_with("user-1", "chat-1", reset_state)

                fake_wm.broadcast_remote_permissions.reset_mock()
                r_lock = await client.patch("/echo/v1/terminals/chat-1/ssht_1/lock", json={"agent_locked": False})
                self.assertEqual(r_lock.status_code, 200)
                fake_wm.broadcast_terminal_state.assert_awaited_once()
                fake_wm.broadcast_remote_permissions.assert_awaited_once_with("user-1", "chat-1", chat_state)

    async def test_sftp_routes_actor_user_access_and_error_mappings(self) -> None:
        routes_and_mocks = [
            ("list", "sftp_list", {"account_id": "vps", "remote_path": "/"}, "read"),
            ("stat", "sftp_stat", {"account_id": "vps", "remote_path": "/a"}, "read"),
            ("download", "sftp_download_to_codex", {"account_id": "vps", "remote_path": "/a", "workspace": "sandbox"}, "write"),
            ("upload", "sftp_upload_from_codex", {"account_id": "vps", "workspace": "sandbox", "local_path": "a"}, "write"),
            ("mkdir", "sftp_mkdir", {"account_id": "vps", "remote_path": "/dir", "parents": True}, "write"),
            ("rename", "sftp_rename", {"account_id": "vps", "old_path": "/a", "new_path": "/b"}, "write"),
            ("delete", "sftp_delete", {"account_id": "vps", "remote_path": "/b", "recursive": False}, "write"),
        ]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            for endpoint, fn_name, payload, expected_perm in routes_and_mocks:
                self.router_mod.Chats.has_chat_access.reset_mock()
                with mock.patch.object(
                    self.router_mod,
                    fn_name,
                    mock.AsyncMock(return_value={"status": "success", "op": endpoint}),
                ) as m_fn:
                    resp = await client.post(f"/echo/v1/terminals/chat-1/sftp/{endpoint}", json=payload)
                    self.assertEqual(resp.status_code, 200, msg=f"Failed {endpoint}: {resp.text}")
                    self.assertEqual(m_fn.await_args.kwargs["actor"], "user")
                    self.assertEqual(
                        self.router_mod.Chats.has_chat_access.await_args.kwargs["permission"],
                        expected_perm,
                    )

            error_cases = [
                ("sftp_not_found", 404),
                ("sftp_already_exists", 409),
                ("file_too_large", 413),
                ("remote_permission_denied", 423),
            ]
            for err_code, expected_http in error_cases:
                with mock.patch.object(
                    self.router_mod,
                    "sftp_download_to_codex",
                    mock.AsyncMock(return_value={"status": "error", "error_code": err_code, "error": err_code}),
                ):
                    resp = await client.post(
                        "/echo/v1/terminals/chat-1/sftp/download",
                        json={"account_id": "vps", "remote_path": "/f"},
                    )
                    self.assertEqual(resp.status_code, expected_http, msg=f"Error code {err_code}")

    async def test_probe_ssh_target_route_and_409_mapping(self) -> None:
        probe_ok = {
            "status": "success",
            "account_id": "vps",
            "target": "u@h:22",
            "capabilities": {
                "ssh": False,
                "sftp": True,
                "ssh_error": "no shell",
                "sftp_error": None,
                "checked_at": 1700000000.0,
            },
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            with mock.patch.object(
                self.router_mod,
                "worker_probe_ssh_host",
                mock.AsyncMock(return_value=probe_ok),
            ) as m_probe:
                r1 = await client.post("/echo/v1/terminals/ssh-targets/vps/probe")
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.json()["account_id"], "vps")
                self.assertFalse(r1.json()["capabilities"]["ssh"])
                self.assertTrue(r1.json()["capabilities"]["sftp"])
                self.router_mod.Chats.has_chat_access.assert_not_awaited()
                self.assertEqual(m_probe.await_args.kwargs["chat_id"], "")

                r2 = await client.post(
                    "/echo/v1/terminals/ssh-targets/vps/probe",
                    params={"chat_id": "chat-1"},
                )
                self.assertEqual(r2.status_code, 200)
                self.router_mod.Chats.has_chat_access.assert_awaited_once()
                self.assertEqual(m_probe.await_args.kwargs["chat_id"], "chat-1")

            for code in ("sftp_unsupported", "ssh_shell_unsupported"):
                with mock.patch.object(
                    self.router_mod,
                    "sftp_list",
                    mock.AsyncMock(
                        return_value={
                            "status": "error",
                            "error_code": code,
                            "error": code,
                        }
                    ),
                ):
                    r_err = await client.post(
                        "/echo/v1/terminals/chat-1/sftp/list",
                        json={"account_id": "vps", "remote_path": "/"},
                    )
                    self.assertEqual(r_err.status_code, 409)

    async def test_sftp_download_and_upload_routes_propagate_recursive(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            with mock.patch.object(
                self.router_mod,
                "sftp_download_to_codex",
                mock.AsyncMock(return_value={"status": "success", "is_dir": True}),
            ) as m_dl:
                r_dl = await client.post(
                    "/echo/v1/terminals/chat-1/sftp/download",
                    json={
                        "account_id": "vps",
                        "remote_path": "/srv/app",
                        "workspace": "sandbox",
                        "recursive": True,
                    },
                )
                self.assertEqual(r_dl.status_code, 200)
                self.assertTrue(m_dl.await_args.kwargs["recursive"])

            with mock.patch.object(
                self.router_mod,
                "sftp_upload_from_codex",
                mock.AsyncMock(return_value={"status": "success", "is_dir": True}),
            ) as m_up:
                r_up = await client.post(
                    "/echo/v1/terminals/chat-1/sftp/upload",
                    json={
                        "account_id": "vps",
                        "workspace": "sandbox",
                        "local_path": "app",
                        "remote_path": "/srv/app",
                        "recursive": True,
                    },
                )
                self.assertEqual(r_up.status_code, 200)
                self.assertTrue(m_up.await_args.kwargs["recursive"])
