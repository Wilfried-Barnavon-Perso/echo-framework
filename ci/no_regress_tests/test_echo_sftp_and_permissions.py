# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires Lot 1 : Matrice droits SSH/SFTP, ASGI SFTP et echo_sftp."""

from __future__ import annotations

import importlib.util
import json
import os
import posixpath
import stat
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx
from dulwich.repo import Repo

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file()
)
LIBS_DIR = REPO_ROOT / "14-owui-libs"
CLIENT_WORKER_DIR = REPO_ROOT / "28-docker-client"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_codex_git  # noqa: E402
import echo_constants  # noqa: E402
import echo_paths  # noqa: E402
import echo_sftp  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_terminals  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_client_worker_api():
    """Charge 28-docker-client/worker_api.py dans un module isolé."""
    mod_name = "echo_test_sftp_client_worker_api"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(
        mod_name, CLIENT_WORKER_DIR / "worker_api.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


class _FakeError(Exception):
    pass


class _FakePermissionDenied(_FakeError):
    pass


class _FakeSFTPError(_FakeError):
    pass


class _FakeSFTPNoSuchFile(_FakeSFTPError):
    pass


class _FakeSFTPPermissionDenied(_FakeSFTPError):
    pass


class _FakeSFTPFileAlreadyExists(_FakeSFTPError):
    pass


class _FakeSFTPFailure(_FakeSFTPError):
    pass


class _FakeChannelOpenError(_FakeError):
    pass


class _FakeSftpFs:
    """Système de fichiers POSIX simulé en mémoire pour asyncssh SFTP."""

    def __init__(self, home: str = "/home/ubuntu"):
        self.home = home
        self.dirs: dict[str, float] = {
            "/": 1700000000.0,
            "/home": 1700000000.0,
            home: 1700000000.0,
        }
        self.files: dict[str, dict] = {}
        self.hide_file_size_stat = False

    def norm(self, path: str) -> str:
        raw = path.strip()
        if raw == "~":
            return self.home
        if raw.startswith("~/"):
            raw = posixpath.join(self.home, raw[2:])
        if not raw.startswith("/"):
            raw = posixpath.join(self.home, raw)
        return posixpath.normpath(raw)

    def add_file(self, path: str, data: bytes, mtime: float = 1700000100.0):
        norm_p = self.norm(path)
        parent = posixpath.dirname(norm_p)
        cur = ""
        for part in parent.strip("/").split("/"):
            if not part:
                continue
            cur += "/" + part
            self.dirs.setdefault(cur, mtime)
        self.files[norm_p] = {
            "data": data,
            "mtime": mtime,
            "permissions": stat.S_IFREG | 0o644,
        }

    def get_attrs(self, norm_p: str):
        if norm_p in self.dirs:
            return types.SimpleNamespace(
                permissions=stat.S_IFDIR | 0o755,
                type=2,
                size=0,
                mtime=self.dirs[norm_p],
            )
        if norm_p in self.files:
            entry = self.files[norm_p]
            return types.SimpleNamespace(
                permissions=entry["permissions"],
                type=1,
                size=len(entry["data"]),
                mtime=entry["mtime"],
            )
        raise _FakeSFTPNoSuchFile(f"No such file: {norm_p}")


class _FakeRemoteReadFile:
    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0
        self.closed = False

    async def read(self, size: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    async def close(self) -> None:
        self.closed = True


class _FakeRemoteWriteFile:
    def __init__(self, fs: _FakeSftpFs, norm_p: str):
        self._fs = fs
        self._norm_p = norm_p
        self._buf = bytearray()
        self.closed = False

    async def write(self, data: bytes) -> int:
        self._buf.extend(data)
        return len(data)

    async def close(self) -> None:
        self.closed = True
        self._fs.add_file(self._norm_p, bytes(self._buf))


class _FakeSftpClient:
    def __init__(self, fs: _FakeSftpFs):
        self._fs = fs
        self.closed = False

    async def realpath(self, path: str) -> str:
        return self._fs.norm(path)

    async def stat(self, path: str):
        norm_p = self._fs.norm(path)
        attrs = self._fs.get_attrs(norm_p)
        if self._fs.hide_file_size_stat and norm_p in self._fs.files:
            attrs.size = None
        return attrs

    async def lstat(self, path: str):
        return self._fs.get_attrs(self._fs.norm(path))

    async def exists(self, path: str) -> bool:
        norm_p = self._fs.norm(path)
        return norm_p in self._fs.dirs or norm_p in self._fs.files

    async def readdir(self, path: str):
        norm_p = self._fs.norm(path)
        if norm_p not in self._fs.dirs:
            raise _FakeSFTPNoSuchFile(f"No such dir: {norm_p}")
        entries = [
            types.SimpleNamespace(
                filename=".",
                attrs=self._fs.get_attrs(norm_p),
            ),
            types.SimpleNamespace(
                filename="..",
                attrs=self._fs.get_attrs(posixpath.dirname(norm_p) or "/"),
            ),
        ]
        prefix = "/" if norm_p == "/" else norm_p + "/"
        for d_path in self._fs.dirs:
            if d_path != norm_p and d_path.startswith(prefix):
                rel = d_path[len(prefix):]
                if "/" not in rel:
                    entries.append(
                        types.SimpleNamespace(
                            filename=rel,
                            attrs=self._fs.get_attrs(d_path),
                        )
                    )
        for f_path in self._fs.files:
            if f_path.startswith(prefix):
                rel = f_path[len(prefix):]
                if "/" not in rel:
                    entries.append(
                        types.SimpleNamespace(
                            filename=rel,
                            attrs=self._fs.get_attrs(f_path),
                        )
                    )
        return entries

    async def mkdir(self, path: str) -> None:
        norm_p = self._fs.norm(path)
        if norm_p in self._fs.dirs or norm_p in self._fs.files:
            raise _FakeSFTPFileAlreadyExists(f"Exists: {norm_p}")
        parent = posixpath.dirname(norm_p)
        if parent not in self._fs.dirs:
            raise _FakeSFTPNoSuchFile(f"Missing parent: {parent}")
        self._fs.dirs[norm_p] = time.time()

    async def makedirs(self, path: str, exist_ok: bool = True) -> None:
        norm_p = self._fs.norm(path)
        if norm_p in self._fs.files:
            raise _FakeSFTPFileAlreadyExists(f"File exists: {norm_p}")
        if norm_p in self._fs.dirs and not exist_ok:
            raise _FakeSFTPFileAlreadyExists(f"Dir exists: {norm_p}")
        cur = ""
        for part in norm_p.strip("/").split("/"):
            if not part:
                continue
            cur += "/" + part
            self._fs.dirs.setdefault(cur, time.time())

    async def rename(self, old_path: str, new_path: str) -> None:
        old_n = self._fs.norm(old_path)
        new_n = self._fs.norm(new_path)
        if old_n in self._fs.files:
            self._fs.files[new_n] = self._fs.files.pop(old_n)
            return
        if old_n in self._fs.dirs:
            self._fs.dirs[new_n] = self._fs.dirs.pop(old_n)
            return
        raise _FakeSFTPNoSuchFile(f"Missing: {old_n}")

    async def remove(self, path: str) -> None:
        norm_p = self._fs.norm(path)
        if norm_p in self._fs.dirs:
            raise _FakeSFTPFailure(f"Is a directory: {norm_p}")
        if norm_p not in self._fs.files:
            raise _FakeSFTPNoSuchFile(f"Missing: {norm_p}")
        del self._fs.files[norm_p]

    async def rmdir(self, path: str) -> None:
        norm_p = self._fs.norm(path)
        if norm_p not in self._fs.dirs:
            raise _FakeSFTPNoSuchFile(f"Missing dir: {norm_p}")
        prefix = norm_p + "/"
        has_children = any(
            p.startswith(prefix) for p in self._fs.dirs
        ) or any(p.startswith(prefix) for p in self._fs.files)
        if has_children:
            raise _FakeSFTPFailure(f"Directory not empty: {norm_p}")
        del self._fs.dirs[norm_p]

    async def rmtree(self, path: str) -> None:
        norm_p = self._fs.norm(path)
        if norm_p not in self._fs.dirs and norm_p not in self._fs.files:
            raise _FakeSFTPNoSuchFile(f"Missing: {norm_p}")
        prefix = norm_p + "/"
        for f_p in [
            k for k in self._fs.files if k == norm_p or k.startswith(prefix)
        ]:
            del self._fs.files[f_p]
        for d_p in [
            k for k in self._fs.dirs if k == norm_p or k.startswith(prefix)
        ]:
            del self._fs.dirs[d_p]

    async def open(self, path: str, mode: str = "rb"):
        norm_p = self._fs.norm(path)
        if "r" in mode:
            if norm_p not in self._fs.files:
                raise _FakeSFTPNoSuchFile(f"Missing file: {norm_p}")
            return _FakeRemoteReadFile(self._fs.files[norm_p]["data"])
        parent = posixpath.dirname(norm_p)
        if parent not in self._fs.dirs:
            raise _FakeSFTPNoSuchFile(f"Missing parent: {parent}")
        return _FakeRemoteWriteFile(self._fs, norm_p)

    def exit(self) -> None:
        self.closed = True


class _FakeSshProcess:
    def __init__(self, exit_status=None):
        self.exit_status = exit_status
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeSshConnection:
    def __init__(
        self,
        fs: _FakeSftpFs,
        sftp_open_error: Exception | None = None,
        shell_open_error: Exception | None = None,
        shell_exit_status: int | None = None,
    ):
        self._fs = fs
        self._sftp_open_error = sftp_open_error
        self._shell_open_error = shell_open_error
        self._shell_exit_status = shell_exit_status
        self._closed = False

    def is_closed(self) -> bool:
        return self._closed

    def get_server_host_key(self):
        return types.SimpleNamespace(
            export_public_key=lambda: "ssh-ed25519 AAAAFAKEHOSTKEY"
        )

    async def start_sftp_client(self):
        if self._sftp_open_error is not None:
            raise self._sftp_open_error
        return _FakeSftpClient(self._fs)

    async def create_process(self, **kwargs):
        if self._shell_open_error is not None:
            raise self._shell_open_error
        return _FakeSshProcess(exit_status=self._shell_exit_status)

    def close(self) -> None:
        self._closed = True

    async def wait_closed(self) -> None:
        pass


class _FakeAsyncSshModule:
    Error = _FakeError
    PermissionDenied = _FakePermissionDenied
    ChannelOpenError = _FakeChannelOpenError
    SFTPError = _FakeSFTPError
    SFTPNoSuchFile = _FakeSFTPNoSuchFile
    SFTPPermissionDenied = _FakeSFTPPermissionDenied
    SFTPFileAlreadyExists = _FakeSFTPFileAlreadyExists
    SFTPFailure = _FakeSFTPFailure
    FILEXFER_TYPE_DIRECTORY = 2
    FILEXFER_TYPE_SYMLINK = 3

    def __init__(self, fs: _FakeSftpFs):
        self.fs = fs
        self.connect_calls: list[dict] = []
        self.sftp_open_error: Exception | None = None
        self.shell_open_error: Exception | None = None
        self.shell_exit_status: int | None = None
        self.connect_error: Exception | None = None

    def import_private_key(self, raw: str, passphrase=None):
        return ("key", raw, passphrase)

    def import_certificate(self, raw: str):
        return ("cert", raw)

    async def connect(self, **kwargs):
        self.connect_calls.append(kwargs)
        if self.connect_error is not None:
            raise self.connect_error
        return _FakeSshConnection(
            self.fs,
            sftp_open_error=self.sftp_open_error,
            shell_open_error=self.shell_open_error,
            shell_exit_status=self.shell_exit_status,
        )


class _UsersIsolationMixin:
    def _start_users_isolation(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_root = self._tmp_dir.name
        self.users_root = os.path.join(self.tmp_root, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self._patches = [
            mock.patch.object(
                echo_constants, "ECHO_USERS_ROOT", self.users_root
            ),
            mock.patch.object(
                echo_paths, "ECHO_USERS_ROOT", self.users_root
            ),
            mock.patch.object(
                echo_state_manager, "ECHO_USERS_ROOT", self.users_root
            ),
            mock.patch.object(
                echo_codex_git, "ECHO_USERS_ROOT", self.users_root
            ),
        ]
        for p in self._patches:
            p.start()

    def _stop_users_isolation(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp_dir.cleanup()


class TestRemotePermissionsMatrix(
    _UsersIsolationMixin, unittest.IsolatedAsyncioTestCase
):
    def setUp(self) -> None:
        self._start_users_isolation()

    def tearDown(self) -> None:
        self._stop_users_isolation()

    def test_defaults_inherit_override_and_reset(self) -> None:
        eff_init = echo_terminals.get_effective_remote_permissions_sync(
            "u1", "c1"
        )
        self.assertFalse(eff_init["overridden"])
        self.assertEqual(
            eff_init["permissions"],
            {
                "ssh_read": True,
                "ssh_exec": False,
                "sftp_ro": True,
                "sftp_rw": False,
            },
        )

        # Mise à jour défaut utilisateur -> identity.db
        updated_def = echo_terminals.set_default_remote_permissions_sync(
            "u1", {"ssh_exec": True, "sftp_rw": True}
        )
        self.assertTrue(updated_def["ssh_exec"])
        self.assertTrue(updated_def["sftp_rw"])

        # Un chat neuf hérite automatiquement des défauts utilisateur
        eff_new = echo_terminals.get_effective_remote_permissions_sync(
            "u1", "c_new"
        )
        self.assertFalse(eff_new["overridden"])
        self.assertEqual(eff_new["permissions"], updated_def)

        # Surcharge locale sur c1 -> n'impacte pas c_new
        ov_c1 = echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"ssh_exec": False, "sftp_ro": False}
        )
        self.assertTrue(ov_c1["overridden"])
        self.assertFalse(ov_c1["permissions"]["ssh_exec"])
        self.assertFalse(ov_c1["permissions"]["sftp_ro"])
        self.assertTrue(ov_c1["permissions"]["sftp_rw"])

        eff_new_after = echo_terminals.get_effective_remote_permissions_sync(
            "u1", "c_new"
        )
        self.assertFalse(eff_new_after["overridden"])
        self.assertTrue(eff_new_after["permissions"]["ssh_exec"])

        # Reset c1 -> suppression clé session.db et retour aux défauts
        rst = echo_terminals.reset_chat_remote_permissions_sync("u1", "c1")
        self.assertFalse(rst["overridden"])
        self.assertEqual(rst["permissions"], updated_def)

    def test_check_remote_permission_actor_agent_vs_user(self) -> None:
        echo_terminals.set_chat_remote_permissions_sync(
            "u1",
            "c1",
            {
                "ssh_read": False,
                "ssh_exec": False,
                "sftp_ro": False,
                "sftp_rw": False,
            },
        )
        for perm_key, expected_code in (
            ("ssh_read", "terminal_locked"),
            ("ssh_exec", "terminal_locked"),
            ("sftp_ro", "remote_permission_denied"),
            ("sftp_rw", "remote_permission_denied"),
        ):
            denied = echo_terminals.check_remote_permission_sync(
                "u1",
                "c1",
                perm_key,
                actor="agent",
                session_id="ssht_1",
                name="prod",
            )
            assert denied is not None
            self.assertEqual(denied["status"], "error")
            self.assertEqual(denied["http_status"], 423)
            self.assertEqual(denied["error_code"], expected_code)
            self.assertIn("🔒", denied["error"])

            # actor="user" contourne toujours les droits agent
            self.assertIsNone(
                echo_terminals.check_remote_permission_sync(
                    "u1",
                    "c1",
                    perm_key,
                    actor="user",
                    session_id="ssht_1",
                    name="prod",
                )
            )

    async def test_ssh_terminal_ops_enforce_ssh_read_and_ssh_exec(
        self,
    ) -> None:
        calls: list[tuple[str, str]] = []

        class _FakeResp:
            def __init__(self, payload: dict):
                self.status_code = 200
                self._payload = payload
                self.text = ""

            def json(self):
                return self._payload

        class _FakeClient:
            async def get(self, url, params=None, headers=None, timeout=None):
                calls.append(("GET", url))
                return _FakeResp(
                    {"text": "ok", "cursor": 2, "truncated": False}
                )

            async def post(self, url, json=None, headers=None, timeout=None):
                calls.append(("POST", url))
                return _FakeResp(
                    {"status": "success", "exit_code": 0, "output": "ok"}
                )

            async def delete(
                self, url, params=None, headers=None, timeout=None
            ):
                calls.append(("DELETE", url))
                return _FakeResp(
                    {"status": "terminated", "id": "ssht_1"}
                )

        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"ssh_read": False, "ssh_exec": False}
        )
        with (
            mock.patch.object(
                echo_terminals,
                "get_internal_http_client",
                return_value=_FakeClient(),
            ),
            mock.patch.object(
                echo_terminals, "mark_terminal_resource_closed_sync"
            ),
        ):
            r_rd = await echo_terminals.worker_read_terminal(
                "ssht_1", user_id="u1", chat_id="c1", actor="agent"
            )
            r_ex = await echo_terminals.worker_exec_in_terminal(
                "u1", "c1", "ssht_1", "id"
            )
            r_wr = await echo_terminals.worker_write_terminal(
                "ssht_1",
                input_text="id",
                actor="agent",
                user_id="u1",
                chat_id="c1",
            )
            r_cl = await echo_terminals.worker_close_terminal(
                "u1", "c1", "ssht_1", actor="agent"
            )
            self.assertEqual(r_rd["http_status"], 423)
            self.assertEqual(r_ex["http_status"], 423)
            self.assertEqual(r_wr["http_status"], 423)
            self.assertEqual(r_cl["http_status"], 423)
            self.assertEqual(calls, [])

            # Activation ssh_read uniquement -> read passe, exec reste bloqué
            echo_terminals.set_chat_remote_permissions_sync(
                "u1", "c1", {"ssh_read": True, "ssh_exec": False}
            )
            r_rd2 = await echo_terminals.worker_read_terminal(
                "ssht_1", user_id="u1", chat_id="c1", actor="agent"
            )
            r_ex2 = await echo_terminals.worker_exec_in_terminal(
                "u1", "c1", "ssht_1", "id"
            )
            self.assertEqual(r_rd2["status"], "success")
            self.assertEqual(r_ex2["http_status"], 423)
            self.assertEqual(len(calls), 1)

            # Activation ssh_exec -> exec, write et close passent
            echo_terminals.set_chat_remote_permissions_sync(
                "u1", "c1", {"ssh_exec": True}
            )
            r_ex3 = await echo_terminals.worker_exec_in_terminal(
                "u1", "c1", "ssht_1", "id"
            )
            r_wr3 = await echo_terminals.worker_write_terminal(
                "ssht_1",
                input_text="id",
                actor="agent",
                user_id="u1",
                chat_id="c1",
            )
            r_cl3 = await echo_terminals.worker_close_terminal(
                "u1", "c1", "ssht_1", actor="agent"
            )
            self.assertEqual(r_ex3["status"], "success")
            self.assertEqual(r_wr3["status"], "success")
            self.assertEqual(r_cl3["status"], "terminated")
            self.assertEqual(len(calls), 4)


class TestWorkerApiSftpAsgi(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.worker_api = _load_client_worker_api()

    def setUp(self) -> None:
        self.fs = _FakeSftpFs()
        self.fake_asyncssh = _FakeAsyncSshModule(self.fs)
        self.worker_api.SFTP_MANAGER._sessions.clear()
        self._asyncssh_patch = mock.patch.object(
            self.worker_api, "asyncssh", self.fake_asyncssh
        )
        self._asyncssh_patch.start()

    async def asyncTearDown(self) -> None:
        for sid in list(self.worker_api.SFTP_MANAGER._sessions.keys()):
            await self.worker_api.SFTP_MANAGER.close_session(sid)
        self._asyncssh_patch.stop()

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.worker_api.asgi_app),
            base_url="http://test",
        )

    def _headers(self, uid: str = "u1", cid: str = "c1") -> dict[str, str]:
        return {"X-User-Id": uid, "X-Session-Id": cid}

    async def _connect(self, ac: httpx.AsyncClient, uid="u1", cid="c1"):
        return await ac.post(
            "/api/sftp/connect",
            json={
                "account_id": "prod-vps",
                "ssh_config": {
                    "host": "10.0.0.5",
                    "port": 22,
                    "user": "ubuntu",
                    "password": "secret",
                },
            },
            headers=self._headers(uid, cid),
        )

    async def test_config_exposes_sftp_feature(self) -> None:
        async with self._client() as ac:
            r_cfg = await ac.get("/api/config")
            self.assertEqual(r_cfg.status_code, 200)
            self.assertTrue(r_cfg.json()["features"]["sftp"])

            r_oa = await ac.get("/openapi.json")
            self.assertEqual(r_oa.status_code, 200)
            self.assertRegex(r_oa.json()["info"]["version"], r"^\d+\.\d+\.\d+\.\d+$")

    async def test_connect_reuse_and_ownership_isolation(self) -> None:
        async with self._client() as ac:
            r1 = await self._connect(ac, "u1", "c1")
            self.assertEqual(r1.status_code, 200)
            sid1 = r1.json()["id"]
            self.assertTrue(sid1.startswith("sftp_"))
            self.assertEqual(len(self.fake_asyncssh.connect_calls), 1)

            r2 = await self._connect(ac, "u1", "c1")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["id"], sid1)
            self.assertEqual(len(self.fake_asyncssh.connect_calls), 1)

            # Autre propriétaire -> 403 forbidden
            r_forb = await ac.post(
                f"/api/sftp/{sid1}/list",
                json={"path": "."},
                headers=self._headers("u2", "c1"),
            )
            self.assertEqual(r_forb.status_code, 403)
            self.assertEqual(r_forb.json()["error_code"], "forbidden")

            r_del_forb = await ac.delete(
                f"/api/sftp/{sid1}",
                headers=self._headers("u1", "c2"),
            )
            self.assertEqual(r_del_forb.status_code, 403)
            self.assertEqual(r_del_forb.json()["error_code"], "forbidden")

    async def test_list_stat_mkdir_rename_delete(self) -> None:
        async with self._client() as ac:
            sid = (await self._connect(ac)).json()["id"]
            hdr = self._headers()

            # mkdir sans parents avec parent manquant -> 404
            r_mk_fail = await ac.post(
                f"/api/sftp/{sid}/mkdir",
                json={"path": "/home/ubuntu/a/b", "parents": False},
                headers=hdr,
            )
            self.assertEqual(r_mk_fail.status_code, 404)

            # mkdir avec parents=True -> 200
            r_mk_ok = await ac.post(
                f"/api/sftp/{sid}/mkdir",
                json={"path": "/home/ubuntu/a/b", "parents": True},
                headers=hdr,
            )
            self.assertEqual(r_mk_ok.status_code, 200)

            self.fs.add_file("/home/ubuntu/a/z_file.txt", b"hello")
            r_list = await ac.post(
                f"/api/sftp/{sid}/list",
                json={"path": "/home/ubuntu/a"},
                headers=hdr,
            )
            self.assertEqual(r_list.status_code, 200)
            names = [e["name"] for e in r_list.json()["entries"]]
            self.assertEqual(names, ["b", "z_file.txt"])

            r_stat = await ac.post(
                f"/api/sftp/{sid}/stat",
                json={"path": "/home/ubuntu/a/z_file.txt"},
                headers=hdr,
            )
            self.assertEqual(r_stat.status_code, 200)
            self.assertEqual(r_stat.json()["size"], 5)
            self.assertFalse(r_stat.json()["is_dir"])

            r_ren = await ac.post(
                f"/api/sftp/{sid}/rename",
                json={
                    "old_path": "/home/ubuntu/a/z_file.txt",
                    "new_path": "/home/ubuntu/a/b/moved.txt",
                },
                headers=hdr,
            )
            self.assertEqual(r_ren.status_code, 200)

            # delete non-récursif sur dossier non vide -> 409
            r_del_fail = await ac.post(
                f"/api/sftp/{sid}/delete",
                json={"path": "/home/ubuntu/a", "recursive": False},
                headers=hdr,
            )
            self.assertEqual(r_del_fail.status_code, 409)

            # delete récursif -> 200
            r_del_ok = await ac.post(
                f"/api/sftp/{sid}/delete",
                json={"path": "/home/ubuntu/a", "recursive": True},
                headers=hdr,
            )
            self.assertEqual(r_del_ok.status_code, 200)

    async def test_download_streaming_large_and_errors(self) -> None:
        payload = os.urandom(150 * 1024)
        self.fs.add_file("/home/ubuntu/big.bin", payload)
        async with self._client() as ac:
            sid = (await self._connect(ac)).json()["id"]
            hdr = self._headers()

            r_dl = await ac.get(
                f"/api/sftp/{sid}/download",
                params={"path": "/home/ubuntu/big.bin"},
                headers=hdr,
            )
            self.assertEqual(r_dl.status_code, 200)
            self.assertEqual(r_dl.content, payload)
            self.assertEqual(
                r_dl.headers.get("X-File-Size"), str(len(payload))
            )
            self.assertEqual(
                r_dl.headers.get("X-Remote-Path"), "/home/ubuntu/big.bin"
            )
            self.assertIsNotNone(r_dl.headers.get("X-Remote-Mtime"))

            r_miss = await ac.get(
                f"/api/sftp/{sid}/download",
                params={"path": "/home/ubuntu/nope.bin"},
                headers=hdr,
            )
            self.assertEqual(r_miss.status_code, 404)

            r_dir = await ac.get(
                f"/api/sftp/{sid}/download",
                params={"path": "/home/ubuntu"},
                headers=hdr,
            )
            self.assertEqual(r_dir.status_code, 409)
            self.assertEqual(r_dir.json()["error_code"], "sftp_is_directory")

    async def test_upload_streaming_large_and_overwrite(self) -> None:
        payload1 = os.urandom(150 * 1024)
        payload2 = b"replaced-content"
        async with self._client() as ac:
            sid = (await self._connect(ac)).json()["id"]
            hdr = self._headers()

            r_up1 = await ac.put(
                f"/api/sftp/{sid}/upload",
                params={"path": "/home/ubuntu/up.bin", "overwrite": "false"},
                content=payload1,
                headers=hdr,
            )
            self.assertEqual(r_up1.status_code, 200)
            self.assertEqual(r_up1.json()["size"], len(payload1))
            self.assertEqual(
                self.fs.files["/home/ubuntu/up.bin"]["data"], payload1
            )

            # overwrite=false sur fichier existant -> 409
            r_up_dup = await ac.put(
                f"/api/sftp/{sid}/upload",
                params={"path": "/home/ubuntu/up.bin", "overwrite": "false"},
                content=payload2,
                headers=hdr,
            )
            self.assertEqual(r_up_dup.status_code, 409)
            self.assertEqual(
                r_up_dup.json()["error_code"], "sftp_already_exists"
            )

            # overwrite=true -> 200
            r_up2 = await ac.put(
                f"/api/sftp/{sid}/upload",
                params={"path": "/home/ubuntu/up.bin", "overwrite": "true"},
                content=payload2,
                headers=hdr,
            )
            self.assertEqual(r_up2.status_code, 200)
            self.assertEqual(
                self.fs.files["/home/ubuntu/up.bin"]["data"], payload2
            )

    async def test_active_ops_prevents_idle_ttl_pruning(self) -> None:
        async with self._client() as ac:
            sid = (await self._connect(ac)).json()["id"]
            sess = self.worker_api.SFTP_MANAGER._sessions[sid]
            sess.begin_op()
            sess.last_activity_at = time.time() - 99999.0
            pruned_busy = self.worker_api.SFTP_MANAGER._prune_expired_locked()
            self.assertEqual(pruned_busy, [])
            self.assertIn(sid, self.worker_api.SFTP_MANAGER._sessions)

            sess.end_op()
            sess.last_activity_at = time.time() - 99999.0
            pruned_idle = self.worker_api.SFTP_MANAGER._prune_expired_locked()
            self.assertEqual([s.id for s in pruned_idle], [sid])
            for s in pruned_idle:
                await s.close()

    async def test_client_worker_upload_rebuffers_small_stream_chunks(
        self,
    ) -> None:
        chunk_unit = 200
        chunk_count = 20
        expected = bytes(range(256))[:chunk_unit] * chunk_count
        write_sizes: list[int] = []
        orig_write = _FakeRemoteWriteFile.write

        async def _spy_write(wf_self, data: bytes) -> int:
            write_sizes.append(len(data))
            return await orig_write(wf_self, data)

        async def _stream_gen():
            for idx in range(chunk_count):
                start = idx * chunk_unit
                yield expected[start:start + chunk_unit]

        async with self._client() as ac:
            sid = (await self._connect(ac)).json()["id"]
            with (
                mock.patch.object(
                    self.worker_api, "SFTP_CHUNK_BYTES", 1024
                ),
                mock.patch.object(
                    _FakeRemoteWriteFile, "write", _spy_write
                ),
            ):
                resp = await ac.put(
                    f"/api/sftp/{sid}/upload",
                    params={
                        "path": "/home/ubuntu/rebuf.bin",
                        "overwrite": "true",
                    },
                    content=_stream_gen(),
                    headers=self._headers(),
                )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["size"], len(expected))
        self.assertEqual(write_sizes, [1024, 1024, 1024, 928])
        self.assertEqual(
            self.fs.files["/home/ubuntu/rebuf.bin"]["data"], expected
        )


class TestEchoSftpIntegration(
    _UsersIsolationMixin, unittest.IsolatedAsyncioTestCase
):
    @classmethod
    def setUpClass(cls) -> None:
        cls.worker_api = _load_client_worker_api()

    def setUp(self) -> None:
        self._start_users_isolation()
        self.fs = _FakeSftpFs()
        self.fake_asyncssh = _FakeAsyncSshModule(self.fs)
        self.worker_api.SFTP_MANAGER._sessions.clear()
        self.asgi_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.worker_api.asgi_app),
            base_url=echo_constants.ECHO_CLIENT_WORKER_BASE_URL,
        )
        self.creds = {
            "account_id": "prod-vps",
            "host": "10.0.0.5",
            "port": 22,
            "user": "ubuntu",
            "password": "secret",
            "private_key": "",
            "certificate": "",
            "description": "",
        }
        self._extra_patches = [
            mock.patch.object(
                self.worker_api, "asyncssh", self.fake_asyncssh
            ),
            mock.patch.object(
                echo_sftp,
                "get_internal_http_client",
                return_value=self.asgi_client,
            ),
            mock.patch.object(
                echo_sftp,
                "_load_and_validate_ssh_vault_account_with_code",
                return_value=(self.creds, None, None),
            ),
        ]
        for p in self._extra_patches:
            p.start()

    async def asyncTearDown(self) -> None:
        await self.asgi_client.aclose()
        for sid in list(self.worker_api.SFTP_MANAGER._sessions.keys()):
            await self.worker_api.SFTP_MANAGER.close_session(sid)
        for p in reversed(self._extra_patches):
            p.stop()
        self._stop_users_isolation()

    async def test_download_to_main_commits_registers_and_records_aec(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        data = b"Ligne 1\nLigne 2\n" + (b"X" * (140 * 1024))
        self.fs.add_file("/home/ubuntu/report.txt", data)

        res = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="/home/ubuntu/report.txt",
            workspace="main",
            actor="agent",
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["local_path"], "report.txt")
        self.assertEqual(res["size_bytes"], len(data))
        self.assertTrue(res["commit_hash"])
        self.assertTrue(res["aec_event_id"])

        main_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "main"
        )
        disk_path = os.path.join(main_dir, "report.txt")
        with open(disk_path, "rb") as f:
            self.assertEqual(f.read(), data)

        repo = Repo(main_dir)
        head_hex = repo.head().decode("ascii")
        self.assertEqual(head_hex, res["commit_hash"])

        sm = echo_state_manager.EchoStateManager(user_id="u1", chat_id="c1")
        row = sm.get_resource("report.txt")
        assert row is not None
        self.assertEqual(
            row["status"],
            echo_constants.FILE_INGESTION_STATUS["PUT_IN_CONTEXT"],
        )
        events = sm.get_resources(resource_type="aec_event")
        self.assertTrue(
            any(e.get("name") == "codex_file_imported" for e in events)
        )
        self.assertTrue(sm.has_pending_directive("codex_urn_directive"))

    async def test_download_to_sandbox_isolated_and_subagent_scoped(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        data = b"sandbox payload\n"
        self.fs.add_file("/home/ubuntu/notes.txt", data)

        res = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="/home/ubuntu/notes.txt",
            workspace="sandbox",
            actor="agent",
            sub_sid="sub_abc123",
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["local_path"], "sub_abc123/notes.txt")
        self.assertIsNone(res["commit_hash"])

        sb_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "sandbox"
        )
        self.assertFalse(os.path.exists(os.path.join(sb_dir, ".git")))
        with open(os.path.join(sb_dir, "sub_abc123", "notes.txt"), "rb") as f:
            self.assertEqual(f.read(), data)

        sm = echo_state_manager.EchoStateManager(user_id="u1", chat_id="c1")
        self.assertEqual(sm.get_resources(resource_type="codex"), [])
        events = sm.get_resources(resource_type="aec_event")
        self.assertTrue(
            any(e.get("name") == "sandbox_file_imported" for e in events)
        )
        self.assertFalse(sm.has_pending_directive("codex_urn_directive"))

    async def test_download_max_size_rejected_and_cleans_tmp_files(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        self.fs.add_file("/home/ubuntu/too_big.bin", b"A" * 256)
        self.fs.hide_file_size_stat = True
        main_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "main"
        )

        with mock.patch.dict(
            echo_constants.CODEX_TRANSFER_LIMITS["main"],
            {"max_file_bytes": 128},
        ):
            res = await echo_sftp.sftp_download_to_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                remote_path="/home/ubuntu/too_big.bin",
                workspace="main",
                actor="agent",
            )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "file_too_large")
        self.assertEqual(res["http_status"], 413)
        self.assertFalse(os.path.exists(os.path.join(main_dir, "too_big.bin")))
        leftovers = [
            n for n in os.listdir(main_dir) if n.startswith(".sftp_tmp_")
        ]
        self.assertEqual(leftovers, [])

    async def test_anti_traversal_and_anti_symlink(self) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        self.fs.add_file("/home/ubuntu/safe.txt", b"ok")

        r_dl_trav = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="/home/ubuntu/safe.txt",
            workspace="sandbox",
            local_path="../../evil.txt",
        )
        self.assertEqual(r_dl_trav["status"], "error")
        self.assertEqual(r_dl_trav["error_code"], "invalid_path")

        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"sftp_rw": True}
        )
        r_up_trav = await echo_sftp.sftp_upload_from_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            workspace="sandbox",
            local_path="../../etc/passwd",
            remote_path="/home/ubuntu/x",
        )
        self.assertEqual(r_up_trav["status"], "error")
        self.assertEqual(r_up_trav["error_code"], "invalid_path")

        # Anti-symlink en upload
        sb_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "sandbox"
        )
        os.makedirs(sb_dir, exist_ok=True)
        target_outside = os.path.join(self.tmp_root, "outside.txt")
        with open(target_outside, "wb") as f:
            f.write(b"secret")
        link_path = os.path.join(sb_dir, "link.txt")
        symlink_created = False
        try:
            os.symlink(target_outside, link_path)
            symlink_created = True
        except OSError:
            with open(link_path, "wb") as f:
                f.write(b"secret")

        if symlink_created:
            r_sym = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="sandbox",
                local_path="link.txt",
                remote_path="/home/ubuntu/link.txt",
            )
        else:
            norm_link = os.path.normcase(os.path.abspath(link_path))
            with mock.patch(
                "os.path.islink",
                side_effect=lambda p: (
                    os.path.normcase(os.path.abspath(str(p))) == norm_link
                ),
            ):
                r_sym = await echo_sftp.sftp_upload_from_codex(
                    user_id="u1",
                    chat_id="c1",
                    account_id="prod-vps",
                    workspace="sandbox",
                    local_path="link.txt",
                    remote_path="/home/ubuntu/link.txt",
                )
        self.assertEqual(r_sym["status"], "error")
        self.assertEqual(r_sym["error_code"], "invalid_path")

    async def test_upload_from_codex_main_and_sandbox_plus_404_retry(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"sftp_rw": True}
        )
        codex_dir = echo_paths.get_echo_session_path("u1", "c1", "codex")
        main_data = b"main-export-" + os.urandom(90 * 1024)
        sb_data = b"sandbox-export-123"
        with open(os.path.join(codex_dir, "main", "out.bin"), "wb") as f:
            f.write(main_data)
        with open(os.path.join(codex_dir, "sandbox", "s.txt"), "wb") as f:
            f.write(sb_data)

        r_main = await echo_sftp.sftp_upload_from_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            workspace="main",
            local_path="out.bin",
            remote_path="/home/ubuntu/out.bin",
        )
        self.assertEqual(r_main["status"], "success")
        self.assertEqual(
            self.fs.files["/home/ubuntu/out.bin"]["data"], main_data
        )

        # Simulation session expirée côté worker au 1er essai -> retry 404
        orig_ensure = echo_sftp._ensure_sftp_session
        call_idx = 0

        async def _flaky_ensure(uid, cid, acc, lang=None):
            nonlocal call_idx
            call_idx += 1
            if call_idx == 1:
                return "sftp_stale_000", acc, "ubuntu@10.0.0.5:22", None
            return await orig_ensure(uid, cid, acc, lang=lang)

        with mock.patch.object(
            echo_sftp, "_ensure_sftp_session", side_effect=_flaky_ensure
        ):
            r_sb = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="sandbox",
                local_path="s.txt",
                remote_path="/home/ubuntu/s.txt",
            )
        self.assertEqual(call_idx, 2)
        self.assertEqual(r_sb["status"], "success")
        self.assertEqual(
            self.fs.files["/home/ubuntu/s.txt"]["data"], sb_data
        )

    async def test_sftp_permissions_enforced_ro_and_rw(self) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        self.fs.add_file("/home/ubuntu/a.txt", b"hello")
        sb_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "sandbox"
        )
        with open(os.path.join(sb_dir, "local.txt"), "wb") as f:
            f.write(b"hi")

        # sftp_ro=False -> list & download bloqués pour agent, ok pour user
        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"sftp_ro": False, "sftp_rw": False}
        )
        r_ls_blk = await echo_sftp.sftp_list(
            "u1", "c1", "prod-vps", ".", actor="agent"
        )
        r_dl_blk = await echo_sftp.sftp_download_to_codex(
            "u1",
            "c1",
            "prod-vps",
            "/home/ubuntu/a.txt",
            workspace="sandbox",
            actor="agent",
        )
        self.assertEqual(r_ls_blk["error_code"], "remote_permission_denied")
        self.assertEqual(r_dl_blk["error_code"], "remote_permission_denied")

        r_ls_usr = await echo_sftp.sftp_list(
            "u1", "c1", "prod-vps", ".", actor="user"
        )
        self.assertEqual(r_ls_usr["status"], "success")

        # sftp_ro=True, sftp_rw=False -> lecture ok, écriture bloquée agent
        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"sftp_ro": True, "sftp_rw": False}
        )
        r_ls_ok = await echo_sftp.sftp_list(
            "u1", "c1", "prod-vps", ".", actor="agent"
        )
        self.assertEqual(r_ls_ok["status"], "success")

        for coro in (
            echo_sftp.sftp_mkdir(
                "u1", "c1", "prod-vps", "/home/ubuntu/newd", actor="agent"
            ),
            echo_sftp.sftp_rename(
                "u1",
                "c1",
                "prod-vps",
                "/home/ubuntu/a.txt",
                "/home/ubuntu/b.txt",
                actor="agent",
            ),
            echo_sftp.sftp_delete(
                "u1", "c1", "prod-vps", "/home/ubuntu/a.txt", actor="agent"
            ),
            echo_sftp.sftp_upload_from_codex(
                "u1",
                "c1",
                "prod-vps",
                "sandbox",
                "local.txt",
                "/home/ubuntu/local.txt",
                actor="agent",
            ),
        ):
            r_rw_blk = await coro
            self.assertEqual(
                r_rw_blk["error_code"], "remote_permission_denied"
            )

        r_mk_usr = await echo_sftp.sftp_mkdir(
            "u1", "c1", "prod-vps", "/home/ubuntu/newd", actor="user"
        )
        self.assertEqual(r_mk_usr["status"], "success")

    async def test_download_directory_without_recursive_returns_is_directory(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        self.fs.dirs["/home/ubuntu/IntelGraphicsProfiles"] = 1700000100.0
        self.fs.add_file("/home/ubuntu/IntelGraphicsProfiles/a.txt", b"ok")

        res = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="IntelGraphicsProfiles",
            workspace="sandbox",
            recursive=False,
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["http_status"], 409)
        self.assertEqual(res["error_code"], "sftp_is_directory")

    async def test_download_directory_recursive_sandbox_and_main(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        self.fs.add_file("/home/ubuntu/IntelGraphicsProfiles/a.txt", b"hello")
        self.fs.add_file(
            "/home/ubuntu/IntelGraphicsProfiles/sub/b.bin", b"world123"
        )
        self.fs.dirs["/home/ubuntu/IntelGraphicsProfiles/empty_sub"] = (
            1700000100.0
        )
        self.fs.files["/home/ubuntu/IntelGraphicsProfiles/sym.txt"] = {
            "data": b"ignored",
            "mtime": 1700000100.0,
            "permissions": stat.S_IFLNK | 0o777,
        }

        res_sb = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="IntelGraphicsProfiles",
            workspace="sandbox",
            local_path="",
            recursive=True,
            actor="agent",
        )
        self.assertEqual(res_sb["status"], "success")
        self.assertTrue(res_sb["recursive"])
        self.assertTrue(res_sb["is_dir"])
        self.assertEqual(res_sb["local_path"], "IntelGraphicsProfiles")
        self.assertEqual(res_sb["files_count"], 2)
        self.assertEqual(res_sb["dirs_count"], 3)
        self.assertEqual(res_sb["skipped_symlinks"], 1)
        self.assertEqual(res_sb["size_bytes"], 13)
        self.assertIsNone(res_sb["commit_hash"])

        sb_root = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"),
            "sandbox",
            "IntelGraphicsProfiles",
        )
        self.assertTrue(os.path.isdir(os.path.join(sb_root, "empty_sub")))
        self.assertFalse(os.path.exists(os.path.join(sb_root, "sym.txt")))
        with open(os.path.join(sb_root, "sub", "b.bin"), "rb") as f:
            self.assertEqual(f.read(), b"world123")

        res_main = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="IntelGraphicsProfiles",
            workspace="main",
            local_path="",
            recursive=True,
            actor="agent",
        )
        self.assertEqual(res_main["status"], "success")
        self.assertTrue(res_main["recursive"])
        self.assertTrue(res_main["is_dir"])
        self.assertEqual(res_main["files_count"], 2)
        self.assertEqual(res_main["dirs_count"], 3)
        self.assertEqual(res_main["skipped_symlinks"], 1)
        self.assertTrue(res_main["commit_hash"])
        self.assertTrue(res_main["aec_event_id"])

        main_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "main"
        )
        repo = Repo(main_dir)
        self.assertEqual(repo.head().decode("ascii"), res_main["commit_hash"])

        sm = echo_state_manager.EchoStateManager(user_id="u1", chat_id="c1")
        self.assertIsNotNone(sm.get_resource("IntelGraphicsProfiles/a.txt"))
        self.assertIsNotNone(
            sm.get_resource("IntelGraphicsProfiles/sub/b.bin")
        )
        self.assertTrue(sm.has_pending_directive("codex_urn_directive"))

        # Ré-download sur même nom existant avec overwrite=True -> mise à jour en place
        sb_dir = os.path.dirname(sb_root)
        res_inplace = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="IntelGraphicsProfiles",
            workspace="sandbox",
            local_path="IntelGraphicsProfiles",
            overwrite=True,
            recursive=True,
        )
        self.assertEqual(res_inplace["status"], "success")
        self.assertEqual(res_inplace["local_path"], "IntelGraphicsProfiles")
        self.assertFalse(
            os.path.exists(
                os.path.join(
                    sb_dir, "IntelGraphicsProfiles", "IntelGraphicsProfiles"
                )
            )
        )

        # Download vers un répertoire parent existant de nom différent -> sous-dossier créé
        parent_local = os.path.join(sb_dir, "tmp_imports")
        os.makedirs(parent_local, exist_ok=True)
        res_nested = await echo_sftp.sftp_download_to_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            remote_path="IntelGraphicsProfiles",
            workspace="sandbox",
            local_path="tmp_imports",
            recursive=True,
        )
        self.assertEqual(res_nested["status"], "success")
        self.assertEqual(
            res_nested["local_path"], "tmp_imports/IntelGraphicsProfiles"
        )
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    parent_local, "IntelGraphicsProfiles", "a.txt"
                )
            )
        )

    async def test_download_directory_recursive_limits_and_truncated(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        for idx in range(3):
            self.fs.add_file(f"/home/ubuntu/many/f{idx}.txt", b"data")

        with mock.patch.dict(
            echo_constants.CODEX_TRANSFER_LIMITS["sandbox"],
            {"max_files": 2},
        ):
            res_lim = await echo_sftp.sftp_download_to_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                remote_path="/home/ubuntu/many",
                workspace="sandbox",
                recursive=True,
            )
        self.assertEqual(res_lim["status"], "error")
        self.assertEqual(res_lim["http_status"], 413)
        self.assertEqual(res_lim["error_code"], "too_many_files")

        with mock.patch.object(
            echo_sftp,
            "sftp_list",
            mock.AsyncMock(
                return_value={
                    "status": "success",
                    "entries": [],
                    "truncated": True,
                }
            ),
        ):
            res_trunc = await echo_sftp.sftp_download_to_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                remote_path="/home/ubuntu/many",
                workspace="sandbox",
                recursive=True,
            )
        self.assertEqual(res_trunc["status"], "error")
        self.assertEqual(res_trunc["http_status"], 413)
        self.assertEqual(res_trunc["error_code"], "too_many_files")

    async def test_upload_directory_without_recursive_and_with_recursive(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"sftp_rw": True}
        )
        sb_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "sandbox"
        )
        app_dir = os.path.join(sb_dir, "app")
        os.makedirs(os.path.join(app_dir, "nested"), exist_ok=True)
        os.makedirs(os.path.join(app_dir, ".git"), exist_ok=True)
        with open(os.path.join(app_dir, "index.py"), "wb") as f:
            f.write(b"print('ok')\n")
        with open(os.path.join(app_dir, "nested", "cfg.json"), "wb") as f:
            f.write(b'{"a":1}')
        with open(os.path.join(app_dir, ".git", "HEAD"), "wb") as f:
            f.write(b"ref: refs/heads/main\n")

        outside_f = os.path.join(self.tmp_root, "outside_dir_test.txt")
        with open(outside_f, "wb") as f:
            f.write(b"secret")
        sym_f = os.path.join(app_dir, "sym_link.txt")
        symlink_created = False
        try:
            os.symlink(outside_f, sym_f)
            symlink_created = True
        except OSError:
            with open(sym_f, "wb") as f:
                f.write(b"secret")

        r_no_rec = await echo_sftp.sftp_upload_from_codex(
            user_id="u1",
            chat_id="c1",
            account_id="prod-vps",
            workspace="sandbox",
            local_path="app",
            remote_path="/home/ubuntu/remote_app",
            recursive=False,
        )
        self.assertEqual(r_no_rec["status"], "error")
        self.assertEqual(r_no_rec["http_status"], 409)
        self.assertEqual(r_no_rec["error_code"], "sftp_is_directory")

        if symlink_created:
            r_rec = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="sandbox",
                local_path="app",
                remote_path="/home/ubuntu/remote_app",
                recursive=True,
            )
        else:
            norm_sym = os.path.normcase(os.path.abspath(sym_f))
            orig_islink = os.path.islink
            with mock.patch(
                "os.path.islink",
                side_effect=lambda p: (
                    os.path.normcase(os.path.abspath(str(p))) == norm_sym
                    or orig_islink(p)
                ),
            ):
                r_rec = await echo_sftp.sftp_upload_from_codex(
                    user_id="u1",
                    chat_id="c1",
                    account_id="prod-vps",
                    workspace="sandbox",
                    local_path="app",
                    remote_path="/home/ubuntu/remote_app",
                    recursive=True,
                )

        self.assertEqual(r_rec["status"], "success")
        self.assertTrue(r_rec["recursive"])
        self.assertTrue(r_rec["is_dir"])
        self.assertEqual(r_rec["files_count"], 2)
        self.assertEqual(r_rec["dirs_count"], 2)
        self.assertEqual(r_rec["skipped_symlinks"], 1)
        self.assertIn("/home/ubuntu/remote_app/nested", self.fs.dirs)
        self.assertEqual(
            self.fs.files["/home/ubuntu/remote_app/index.py"]["data"],
            b"print('ok')\n",
        )
        self.assertEqual(
            self.fs.files["/home/ubuntu/remote_app/nested/cfg.json"]["data"],
            b'{"a":1}',
        )
        self.assertNotIn(
            "/home/ubuntu/remote_app/.git/HEAD", self.fs.files
        )
        self.assertNotIn(
            "/home/ubuntu/remote_app/sym_link.txt", self.fs.files
        )

        # Upload vers un dossier parent existant de nom différent -> sous-dossier /home/ubuntu/echo_sftp_test/app
        self.fs.dirs["/home/ubuntu/echo_sftp_test"] = 1700000100.0
        if symlink_created:
            r_into_parent = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="sandbox",
                local_path="app",
                remote_path="/home/ubuntu/echo_sftp_test",
                recursive=True,
            )
        else:
            norm_sym = os.path.normcase(os.path.abspath(sym_f))
            orig_islink = os.path.islink
            with mock.patch(
                "os.path.islink",
                side_effect=lambda p: (
                    os.path.normcase(os.path.abspath(str(p))) == norm_sym
                    or orig_islink(p)
                ),
            ):
                r_into_parent = await echo_sftp.sftp_upload_from_codex(
                    user_id="u1",
                    chat_id="c1",
                    account_id="prod-vps",
                    workspace="sandbox",
                    local_path="app",
                    remote_path="/home/ubuntu/echo_sftp_test",
                    recursive=True,
                )
        self.assertEqual(r_into_parent["status"], "success")
        self.assertEqual(
            r_into_parent["remote_path"], "/home/ubuntu/echo_sftp_test/app"
        )
        self.assertIn(
            "/home/ubuntu/echo_sftp_test/app/index.py", self.fs.files
        )
        self.assertNotIn("/home/ubuntu/echo_sftp_test/index.py", self.fs.files)

        # Ré-upload sur /home/ubuntu/echo_sftp_test/app existant (même nom) -> mise à jour en place
        if symlink_created:
            r_inplace = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="sandbox",
                local_path="app",
                remote_path="/home/ubuntu/echo_sftp_test/app",
                overwrite=True,
                recursive=True,
            )
        else:
            norm_sym = os.path.normcase(os.path.abspath(sym_f))
            orig_islink = os.path.islink
            with mock.patch(
                "os.path.islink",
                side_effect=lambda p: (
                    os.path.normcase(os.path.abspath(str(p))) == norm_sym
                    or orig_islink(p)
                ),
            ):
                r_inplace = await echo_sftp.sftp_upload_from_codex(
                    user_id="u1",
                    chat_id="c1",
                    account_id="prod-vps",
                    workspace="sandbox",
                    local_path="app",
                    remote_path="/home/ubuntu/echo_sftp_test/app",
                    overwrite=True,
                    recursive=True,
                )
        self.assertEqual(r_inplace["status"], "success")
        self.assertEqual(
            r_inplace["remote_path"], "/home/ubuntu/echo_sftp_test/app"
        )
        self.assertNotIn(
            "/home/ubuntu/echo_sftp_test/app/app", self.fs.dirs
        )

        # Conflit si la cible distante est un fichier existant -> 409 path_conflict
        self.fs.add_file("/home/ubuntu/existing_file.txt", b"busy")
        if symlink_created:
            r_conflict = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="sandbox",
                local_path="app",
                remote_path="/home/ubuntu/existing_file.txt",
                recursive=True,
            )
        else:
            norm_sym = os.path.normcase(os.path.abspath(sym_f))
            orig_islink = os.path.islink
            with mock.patch(
                "os.path.islink",
                side_effect=lambda p: (
                    os.path.normcase(os.path.abspath(str(p))) == norm_sym
                    or orig_islink(p)
                ),
            ):
                r_conflict = await echo_sftp.sftp_upload_from_codex(
                    user_id="u1",
                    chat_id="c1",
                    account_id="prod-vps",
                    workspace="sandbox",
                    local_path="app",
                    remote_path="/home/ubuntu/existing_file.txt",
                    recursive=True,
                )
        self.assertEqual(r_conflict["status"], "error")
        self.assertEqual(r_conflict["http_status"], 409)
        self.assertEqual(r_conflict["error_code"], "path_conflict")

    def test_codex_transfer_limits_ssot(self) -> None:
        self.assertEqual(
            echo_constants.get_codex_transfer_limits("main"),
            (500, 50 * 1024 * 1024, 256 * 1024 * 1024),
        )
        self.assertEqual(
            echo_constants.get_codex_transfer_limits("sandbox"),
            (500, 3 * 1024 ** 3, 3 * 1024 ** 3),
        )
        self.assertEqual(echo_constants.SFTP_CHUNK_BYTES, 262144)

    async def test_sftp_upload_single_file_enforces_workspace_max_file_bytes(
        self,
    ) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        echo_terminals.set_chat_remote_permissions_sync(
            "u1", "c1", {"sftp_rw": True}
        )
        main_dir = os.path.join(
            echo_paths.get_echo_session_path("u1", "c1", "codex"), "main"
        )
        with open(os.path.join(main_dir, "too_big_up.bin"), "wb") as f:
            f.write(b"B" * 256)

        with mock.patch.dict(
            echo_constants.CODEX_TRANSFER_LIMITS["main"],
            {"max_file_bytes": 128},
        ):
            res = await echo_sftp.sftp_upload_from_codex(
                user_id="u1",
                chat_id="c1",
                account_id="prod-vps",
                workspace="main",
                local_path="too_big_up.bin",
                remote_path="/home/ubuntu/too_big_up.bin",
                recursive=False,
            )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "file_too_large")
        self.assertEqual(res["http_status"], 413)
        self.assertNotIn("/home/ubuntu/too_big_up.bin", self.fs.files)


class TestSshHostCapabilitiesProbe(
    _UsersIsolationMixin, unittest.IsolatedAsyncioTestCase
):
    @classmethod
    def setUpClass(cls) -> None:
        cls.worker_api = _load_client_worker_api()

    def setUp(self) -> None:
        self._start_users_isolation()
        self.fs = _FakeSftpFs()
        self.fake_asyncssh = _FakeAsyncSshModule(self.fs)
        self.asgi_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.worker_api.asgi_app),
            base_url=echo_constants.ECHO_CLIENT_WORKER_BASE_URL,
        )
        self._extra_patches = [
            mock.patch.dict(
                os.environ,
                {
                    "ECHO_VAULT_ENCRYPTION_KEY": (
                        "test-vault-master-key-32-bytes-ok!"
                    )
                },
            ),
            mock.patch.object(
                self.worker_api, "asyncssh", self.fake_asyncssh
            ),
            mock.patch.object(
                echo_terminals,
                "get_internal_http_client",
                return_value=self.asgi_client,
            ),
        ]
        for p in self._extra_patches:
            p.start()

    async def asyncTearDown(self) -> None:
        await self.asgi_client.aclose()
        for p in reversed(self._extra_patches):
            p.stop()
        self._stop_users_isolation()

    async def test_api_ssh_probe_full_sftp_only_and_cli_only(self) -> None:
        payload = {
            "ssh_config": {
                "host": "10.0.0.5",
                "port": 22,
                "user": "ubuntu",
                "password": "secret",
            }
        }
        # (a) ssh=True, sftp=True
        r_both = await self.asgi_client.post("/api/ssh/probe", json=payload)
        self.assertEqual(r_both.status_code, 200)
        d_both = r_both.json()
        self.assertTrue(d_both["ssh"])
        self.assertTrue(d_both["sftp"])
        self.assertIsNone(d_both["ssh_error"])
        self.assertIsNone(d_both["sftp_error"])

        # (b) SFTP-only (create_process lève ChannelOpenError -> ssh=False, sftp=True)
        self.fake_asyncssh.shell_open_error = _FakeChannelOpenError(
            1, "shell disabled"
        )
        r_sftp_only = await self.asgi_client.post(
            "/api/ssh/probe", json=payload
        )
        self.assertEqual(r_sftp_only.status_code, 200)
        d_sftp = r_sftp_only.json()
        self.assertFalse(d_sftp["ssh"])
        self.assertTrue(d_sftp["sftp"])
        self.assertTrue(d_sftp["ssh_error"])
        self.assertIsNone(d_sftp["sftp_error"])

        # (c) CLI-only (start_sftp_client échoue -> ssh=True, sftp=False)
        self.fake_asyncssh.shell_open_error = None
        self.fake_asyncssh.sftp_open_error = _FakeSFTPFailure(
            "subsystem request failed"
        )
        r_cli_only = await self.asgi_client.post(
            "/api/ssh/probe", json=payload
        )
        self.assertEqual(r_cli_only.status_code, 200)
        d_cli = r_cli_only.json()
        self.assertTrue(d_cli["ssh"])
        self.assertFalse(d_cli["sftp"])
        self.assertIsNone(d_cli["ssh_error"])
        self.assertIn("subsystem", d_cli["sftp_error"])

        # Erreur auth -> 403 sftp_auth_failed
        self.fake_asyncssh.sftp_open_error = None
        self.fake_asyncssh.connect_error = _FakePermissionDenied("auth failed")
        r_auth = await self.asgi_client.post("/api/ssh/probe", json=payload)
        self.assertEqual(r_auth.status_code, 403)
        self.assertEqual(r_auth.json()["error_code"], "sftp_auth_failed")

    async def test_worker_probe_persistence_registry_and_guards(self) -> None:
        echo_terminals.ensure_echo_session_environment("u1", "c1")
        sm_id = echo_state_manager.EchoStateManager(user_id="u1")
        sm_id.save_vault_credential(
            "ssh",
            "sftp-box",
            json.dumps(
                {
                    "host": "10.0.0.9",
                    "port": 2222,
                    "user": "sftpuser",
                    "password": "pw",
                }
            ),
        )

        # Sonde SFTP-only
        self.fake_asyncssh.shell_open_error = _FakeChannelOpenError(
            1, "PTY forbidden"
        )
        res_probe = await echo_terminals.worker_probe_ssh_host(
            "u1", "sftp-box", chat_id="c1"
        )
        self.assertEqual(res_probe["status"], "success")
        self.assertFalse(res_probe["capabilities"]["ssh"])
        self.assertTrue(res_probe["capabilities"]["sftp"])

        cached = echo_terminals.get_ssh_host_capabilities_sync(
            "u1", "sftp-box"
        )
        assert cached is not None
        self.assertFalse(cached["ssh"])
        self.assertTrue(cached["sftp"])

        targets = echo_terminals.list_user_ssh_vault_targets_sync("u1")
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["account_id"], "sftp-box")
        self.assertEqual(targets[0]["capabilities"], cached)

        # Ressource ssh_host:<account_id> présente dans echo_resources
        sm_sess = echo_state_manager.EchoStateManager(
            user_id="u1", chat_id="c1"
        )
        res_row = sm_sess.get_resource("ssh_host:sftp-box")
        assert res_row is not None
        self.assertEqual(res_row["resource_type"], "terminal")
        self.assertEqual(res_row["metadata"]["capabilities"], cached)

        # Garde worker_open_terminal quand ssh=False -> 409 ssh_shell_unsupported
        r_term = await echo_terminals.worker_open_terminal(
            "u1", "c1", mode="ssh", account_id="sftp-box"
        )
        self.assertEqual(r_term["status"], "error")
        self.assertEqual(r_term["error_code"], "ssh_shell_unsupported")
        self.assertEqual(r_term["http_status"], 409)

        # Bascule CLI-only -> garde sftp_list retourne 409 sftp_unsupported
        self.fake_asyncssh.shell_open_error = None
        self.fake_asyncssh.sftp_open_error = _FakeSFTPFailure("no sftp")
        res_probe2 = await echo_terminals.worker_probe_ssh_host(
            "u1", "sftp-box", chat_id="c1"
        )
        self.assertEqual(res_probe2["status"], "success")
        self.assertTrue(res_probe2["capabilities"]["ssh"])
        self.assertFalse(res_probe2["capabilities"]["sftp"])

        r_sftp = await echo_sftp.sftp_list("u1", "c1", "sftp-box", ".")
        self.assertEqual(r_sftp["status"], "error")
        self.assertEqual(r_sftp["error_code"], "sftp_unsupported")
        self.assertEqual(r_sftp["http_status"], 409)
