# -*- coding: utf-8 -*-
"""Tests unitaires Lot 1 : Worker PTY/SSH unifié, certificats OpenSSH, verrou serveur et schéma Broker."""

from __future__ import annotations

import errno
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx
from starlette.testclient import TestClient

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'VERSION').is_file())
WORKER_DIR = REPO_ROOT / "21-docker-coding-worker"
CLIENT_WORKER_DIR = REPO_ROOT / "28-docker-client"

_ISOLATION_GUARD = ModuleIsolationGuard()
_GO_DEPS_TMPDIR: tempfile.TemporaryDirectory | None = None
_PTY_DETACH_LOCK = threading.Lock()
_REAL_OS_CLOSE = os.close


def _ensure_go_deps_tmpdir() -> str:
    global _GO_DEPS_TMPDIR
    if _GO_DEPS_TMPDIR is None:
        _GO_DEPS_TMPDIR = tempfile.TemporaryDirectory(prefix="echo_test_go_deps_")
    return _GO_DEPS_TMPDIR.name


def _redirect_app_path(path: str | None) -> str | None:
    if isinstance(path, str):
        norm = path.replace("\\", "/")
        if norm.startswith("/app/"):
            rel = norm[len("/app/"):].lstrip("/")
            return os.path.join(_ensure_go_deps_tmpdir(), rel)
    return path


def _detach_os_pty(session_self) -> None:
    with _PTY_DETACH_LOCK:
        if isinstance(getattr(session_self, "proc", None), _FakePopen):
            master_fd = getattr(session_self, "master_fd", None)
            if master_fd is not None:
                try:
                    os.close(master_fd)
                except OSError:
                    pass
                session_self.master_fd = None


def _wrap_terminal_session_for_fake_popen(module) -> None:
    cls = module.TerminalSession
    orig_reader_loop = cls._reader_loop
    orig_write_input = cls.write_input

    def _wrapped_reader_loop(session_self, *args, **kwargs):
        _detach_os_pty(session_self)
        return orig_reader_loop(session_self, *args, **kwargs)

    def _wrapped_write_input(session_self, *args, **kwargs):
        _detach_os_pty(session_self)
        return orig_write_input(session_self, *args, **kwargs)

    cls._reader_loop = _wrapped_reader_loop
    cls.write_input = _wrapped_write_input


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    global _GO_DEPS_TMPDIR
    if _GO_DEPS_TMPDIR is not None:
        _GO_DEPS_TMPDIR.cleanup()
        _GO_DEPS_TMPDIR = None
    _ISOLATION_GUARD.restore()


def _load_worker_api():
    """Charge 21-docker-coding-worker/worker_api.py dans un module isolé."""
    mod_name = "echo_test_worker_api"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    if str(WORKER_DIR) not in sys.path:
        sys.path.insert(0, str(WORKER_DIR))
    spec = importlib.util.spec_from_file_location(mod_name, WORKER_DIR / "worker_api.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    _orig_prepare_go_deps = module._prepare_go_deps_dirs

    def _safe_prepare_go_deps(deps_dir: str | None) -> dict[str, str]:
        return _orig_prepare_go_deps(_redirect_app_path(deps_dir))

    module._prepare_go_deps_dirs = _safe_prepare_go_deps

    _orig_start_sandbox_job = module._start_sandbox_job

    def _safe_start_sandbox_job(*args, **kwargs):
        if len(args) > 8:
            args = (*args[:8], _redirect_app_path(args[8]), *args[9:])
        elif "deps_dir" in kwargs:
            kwargs["deps_dir"] = _redirect_app_path(kwargs["deps_dir"])
        return _orig_start_sandbox_job(*args, **kwargs)

    module._start_sandbox_job = _safe_start_sandbox_job
    _wrap_terminal_session_for_fake_popen(module)
    return module


def _load_client_worker_api():
    """Charge 28-docker-client/worker_api.py dans un module isolé."""
    mod_name = "echo_test_client_worker_api"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, CLIENT_WORKER_DIR / "worker_api.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    _wrap_terminal_session_for_fake_popen(module)
    return module


class _FakeStdin:
    def __init__(self, popen: "_FakePopen"):
        self._popen = popen

    def write(self, data: bytes):
        self._popen.written_inputs.append(data)
        if self._popen.on_input:
            self._popen.on_input(data)

    def flush(self):
        pass


class _FakePopen:
    """Sous-processus factice portable utilisant os.pipe() pour simuler stdout/stdin."""

    def __init__(self, on_input=None, initial_bytes: bytes = b""):
        r_fd, w_fd = os.pipe()
        self._w_fd = w_fd
        self._w_closed = False
        self._stdout_closed = False
        self.stdout = os.fdopen(r_fd, "rb", buffering=0)
        self.written_inputs: list[bytes] = []
        self.on_input = on_input
        self.stdin = _FakeStdin(self)
        self.pid = 999999
        self._rc = None
        self.wait_calls = 0
        if initial_bytes:
            self.emit_output(initial_bytes)

    def emit_output(self, data: bytes):
        if not self._w_closed:
            os.write(self._w_fd, data)

    def poll(self):
        return self._rc

    def wait(self, timeout=None):
        self.wait_calls += 1
        return self._rc

    def close(self):
        if not self._w_closed:
            self._w_closed = True
            try:
                _REAL_OS_CLOSE(self._w_fd)
            except OSError:
                pass
        if not self._stdout_closed:
            self._stdout_closed = True
            try:
                self.stdout.close()
            except Exception:
                pass

    def terminate(self):
        self.kill()

    def kill(self):
        self._rc = 0
        self.close()


class TestPrepareSshAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_worker_api = _load_client_worker_api()

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="echo_test_ssh_auth_")
        self.addCleanup(lambda: shutil.rmtree(self.tmp_dir, ignore_errors=True))

    def test_private_key_only_creates_id_key_and_batch_mode(self):
        raw_key = "-----BEGIN OPENSSH PRIVATE KEY-----\\nAAAA\\nBBBB\\n-----END OPENSSH PRIVATE KEY-----"
        ssh_args, env_overrides = self.client_worker_api._prepare_ssh_auth(
            ssh_tmp_dir=self.tmp_dir,
            host="192.168.1.50",
            port=2222,
            user="ubuntu",
            private_key=raw_key,
        )
        key_path = os.path.join(self.tmp_dir, "id_key")
        known_hosts_path = os.path.join(self.tmp_dir, "known_hosts")
        self.assertTrue(os.path.isfile(key_path))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(key_path).st_mode), 0o600)
        with open(key_path, "r", encoding="utf-8") as kf:
            content = kf.read()
        self.assertTrue(content.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n"))
        self.assertTrue(content.endswith("-----END OPENSSH PRIVATE KEY-----\n"))

        self.assertEqual(env_overrides, {"HOME": self.tmp_dir, "TERM": "xterm-256color"})
        self.assertEqual(ssh_args[0], "ssh")
        self.assertIn("-tt", ssh_args)
        self.assertIn("StrictHostKeyChecking=accept-new", ssh_args)
        self.assertIn(f"UserKnownHostsFile={known_hosts_path}", ssh_args)
        self.assertIn("ServerAliveCountMax=3", ssh_args)
        self.assertIn("-i", ssh_args)
        self.assertIn(key_path, ssh_args)
        self.assertIn("IdentitiesOnly=yes", ssh_args)
        self.assertIn("BatchMode=yes", ssh_args)
        self.assertEqual(ssh_args[-1], "ubuntu@192.168.1.50")

    def test_private_key_with_certificate(self):
        ssh_args, env_overrides = self.client_worker_api._prepare_ssh_auth(
            ssh_tmp_dir=self.tmp_dir,
            host="srv.example.org",
            port=22,
            user="deploy",
            private_key="-----BEGIN PRIVATE KEY-----\r\nMIIE\r\n-----END PRIVATE KEY-----",
            certificate="ssh-ed25519-cert-v01@openssh.com AAAAcertpayload\\n",
        )
        cert_path = os.path.join(self.tmp_dir, "id_key-cert.pub")
        known_hosts_path = os.path.join(self.tmp_dir, "known_hosts")
        self.assertTrue(os.path.isfile(cert_path))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(cert_path).st_mode), 0o600)
        with open(cert_path, "r", encoding="utf-8") as cf:
            cert_content = cf.read()
        self.assertEqual(cert_content, "ssh-ed25519-cert-v01@openssh.com AAAAcertpayload\n")

        self.assertEqual(env_overrides["HOME"], self.tmp_dir)
        self.assertIn("StrictHostKeyChecking=accept-new", ssh_args)
        self.assertIn(f"UserKnownHostsFile={known_hosts_path}", ssh_args)
        self.assertIn(f"CertificateFile={cert_path}", ssh_args)
        self.assertIn("BatchMode=yes", ssh_args)

    def test_private_key_with_passphrase_uses_sshpass_prompt(self):
        ssh_args, env_overrides = self.client_worker_api._prepare_ssh_auth(
            ssh_tmp_dir=self.tmp_dir,
            host="10.0.0.2",
            port=22,
            user="admin",
            password="secret-passphrase",
            private_key="-----BEGIN PRIVATE KEY-----\nABCD\n-----END PRIVATE KEY-----",
        )
        known_hosts_path = os.path.join(self.tmp_dir, "known_hosts")
        self.assertEqual(env_overrides.get("SSHPASS"), "secret-passphrase")
        self.assertEqual(env_overrides.get("HOME"), self.tmp_dir)
        self.assertEqual(ssh_args[:5], ["sshpass", "-e", "-P", "assphrase", "ssh"])
        self.assertIn("StrictHostKeyChecking=accept-new", ssh_args)
        self.assertIn(f"UserKnownHostsFile={known_hosts_path}", ssh_args)
        self.assertNotIn("BatchMode=yes", ssh_args)

    def test_password_only_uses_sshpass_and_disables_pubkey(self):
        ssh_args, env_overrides = self.client_worker_api._prepare_ssh_auth(
            ssh_tmp_dir=self.tmp_dir,
            host="10.0.0.3",
            port=22,
            user="ops",
            password="pw-only",
        )
        known_hosts_path = os.path.join(self.tmp_dir, "known_hosts")
        self.assertEqual(
            env_overrides,
            {"HOME": self.tmp_dir, "TERM": "xterm-256color", "SSHPASS": "pw-only"},
        )
        self.assertEqual(ssh_args[:3], ["sshpass", "-e", "ssh"])
        self.assertIn("-tt", ssh_args)
        self.assertIn("StrictHostKeyChecking=accept-new", ssh_args)
        self.assertIn(f"UserKnownHostsFile={known_hosts_path}", ssh_args)
        self.assertIn("PreferredAuthentications=password,keyboard-interactive", ssh_args)
        self.assertIn("PubkeyAuthentication=no", ssh_args)
        self.assertFalse(os.path.exists(os.path.join(self.tmp_dir, "id_key")))

    def test_validation_rejections(self):
        # Certificat sans clé privée
        with self.assertRaises(ValueError):
            self.client_worker_api._prepare_ssh_auth(
                ssh_tmp_dir=self.tmp_dir,
                host="10.0.0.1",
                port=22,
                user="ubuntu",
                password="pw",
                certificate="ssh-ed25519-cert-v01@openssh.com AAAA",
            )

        # Host ou user commençant par '-'
        with self.assertRaises(ValueError):
            self.client_worker_api._prepare_ssh_auth(
                ssh_tmp_dir=self.tmp_dir,
                host="-oProxyCommand=id",
                port=22,
                user="ubuntu",
                password="pw",
            )
        with self.assertRaises(ValueError):
            self.client_worker_api._prepare_ssh_auth(
                ssh_tmp_dir=self.tmp_dir,
                host="10.0.0.1",
                port=22,
                user="-root",
                password="pw",
            )

        # Port hors plage ou invalide
        for bad_port in (0, 65536, "notaport"):
            with self.assertRaises(ValueError):
                self.client_worker_api._prepare_ssh_auth(
                    ssh_tmp_dir=self.tmp_dir,
                    host="10.0.0.1",
                    port=bad_port,
                    user="ubuntu",
                    password="pw",
                )

        # Absence totale d'auth
        with self.assertRaises(ValueError):
            self.client_worker_api._prepare_ssh_auth(
                ssh_tmp_dir=self.tmp_dir,
                host="10.0.0.1",
                port=22,
                user="ubuntu",
            )


class TestPurgedOneshotEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_api = _load_worker_api()

    def setUp(self):
        self.sandbox_root = tempfile.mkdtemp(prefix="echo_test_purged_")
        self.addCleanup(lambda: shutil.rmtree(self.sandbox_root, ignore_errors=True))
        self.client = self.worker_api.app.test_client()

    def test_post_ssh_endpoint_removed(self):
        resp = self.client.post("/ssh", json={
            "host": "10.0.0.5",
            "port": 22,
            "user": "ubuntu",
            "command": "id",
            "password": "pw",
        })
        self.assertIn(resp.status_code, (404, 405))

    def test_post_execute_without_file_path_fails(self):
        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.subprocess, "Popen") as popen_mock:
            resp = self.client.post("/execute", json={
                "user_id": "u_inline",
                "chat_id": "c_inline",
                "command": "echo ok_inline",
                "background": False,
            })

        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertEqual(payload["status"], "error")
        popen_mock.assert_not_called()


class TestUnifiedTerminalsLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_api = _load_worker_api()
        cls.client_worker_api = _load_client_worker_api()

    def setUp(self):
        self.sandbox_root = tempfile.mkdtemp(prefix="echo_test_term_")
        self.addCleanup(lambda: shutil.rmtree(self.sandbox_root, ignore_errors=True))
        self.client = self.worker_api.app.test_client()
        self.ssh_client = self.client_worker_api.app.test_client()
        self._created_ids: list[str] = []
        self._created_ssh_ids: list[str] = []

    def tearDown(self):
        for sid in list(self._created_ids):
            self.worker_api.TERMINAL_MANAGER.terminate_session(sid)
        self._created_ids.clear()
        for sid in list(self._created_ssh_ids):
            self.client_worker_api.TERMINAL_MANAGER.terminate_session(sid)
        self._created_ssh_ids.clear()

    def test_local_session_autonaming_ansi_strip_and_input(self):
        popens: list[_FakePopen] = []

        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            def on_in(data: bytes):
                # Simule une sortie avec séquences ANSI, OSC et retours chariot
                popen.emit_output(
                    b"\x1b]0;bash\x07\x1b[32mhello\x1b[0m\r\n10%\r50%\r100%\r\n"
                )

            popen = _FakePopen(on_input=on_in, initial_bytes=b"\x1b[36msandbox:~$ \x1b[0m")
            popens.append(popen)
            return popen

        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            r1 = self.client.post("/api/terminals", json={"user_id": "u1", "chat_id": "c1"})
            self.assertEqual(r1.status_code, 200)
            s1 = r1.get_json()
            self._created_ids.append(s1["id"])
            self.assertTrue(s1["id"].startswith("term_"))
            self.assertEqual(s1["mode"], "local")
            self.assertEqual(s1["account_id"], "")
            self.assertEqual(s1["target"], "local:/sandbox")
            self.assertEqual(s1["name"], "Terminal")
            self.assertFalse(s1["agent_locked"])

            r2 = self.client.post("/api/terminals", json={"user_id": "u1", "chat_id": "c1"})
            self.assertEqual(r2.status_code, 200)
            s2 = r2.get_json()
            self._created_ids.append(s2["id"])
            self.assertEqual(s2["name"], "Terminal #2")

            # Listing filtré
            lst = self.client.get("/api/terminals?user_id=u1&chat_id=c1")
            self.assertEqual(lst.status_code, 200)
            self.assertEqual(lst.get_json()["count"], 2)

            # Envoi d'une commande par l'agent (déverrouillé par défaut en local)
            inp = self.client.post(f"/api/terminals/{s1['id']}/input", json={
                "actor": "agent",
                "input": "echo hello",
                "wait_ms": 100,
            })
            self.assertEqual(inp.status_code, 200)
            inp_json = inp.get_json()
            self.assertEqual(inp_json["status"], "success")
            self.assertIn("hello", inp_json["text"])
            self.assertIn("100%", inp_json["text"])
            self.assertNotIn("10%\r", inp_json["text"])
            self.assertNotIn("\x1b", inp_json["text"])

            # Lecture buffer complet et contrôle de nettoyage ANSI/CR
            buf = self.client.get(f"/api/terminals/{s1['id']}/buffer?tail_lines=50")
            self.assertEqual(buf.status_code, 200)
            buf_json = buf.get_json()
            self.assertIn("hello", buf_json["text"])
            self.assertNotIn("\x1b", buf_json["text"])

    def test_ssh_session_lifecycle_and_cleans_tmp_dir(self):
        import asyncio

        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            def on_in(data: bytes):
                text = data.decode("utf-8", errors="replace")
                m = re.search(r"echo_done;([0-9a-f]+);", text)
                if m:
                    tok = m.group(1)
                    out = f"root@vps:~# ok\n\x1b]777;echo_done;{tok};0\x07"
                    popen.emit_output(out.encode("utf-8"))
                else:
                    popen.emit_output(b"root@vps:~# ok\n")

            popen = _FakePopen(
                on_input=on_in, initial_bytes=b"Welcome to Ubuntu\r\n"
            )
            return popen

        ssh_payload = {
            "user_id": "u2",
            "chat_id": "c2",
            "mode": "ssh",
            "account_id": "vps-prod",
            "agent_locked": True,  # Ignoré par le worker pur
            "ssh_config": {
                "host": "192.168.1.50",
                "port": 22,
                "user": "ubuntu",
                "private_key": (
                    "-----BEGIN PRIVATE KEY-----\n"
                    "MIIE\n-----END PRIVATE KEY-----"
                ),
                "certificate": "ssh-ed25519-cert-v01@openssh.com AAAACERT",
            },
        }

        with mock.patch.object(
            self.client_worker_api.TerminalSession,
            "_spawn_session_process",
            new=fake_spawn,
        ):
            r = self.ssh_client.post("/api/terminals", json=ssh_payload)
            self.assertEqual(r.status_code, 200)
            sess_json = r.get_json()
            sid = sess_json["id"]
            self._created_ssh_ids.append(sid)

            self.assertTrue(sid.startswith("ssht_"))
            self.assertEqual(sess_json["mode"], "ssh")
            self.assertEqual(sess_json["name"], "vps-prod")
            self.assertEqual(sess_json["account_id"], "vps-prod")
            self.assertEqual(sess_json["target"], "ubuntu@192.168.1.50:22")
            self.assertNotIn("agent_locked", sess_json)

            sess_obj = self.client_worker_api.TERMINAL_MANAGER.get_session(sid)
            assert sess_obj is not None
            ssh_tmp_dir = sess_obj._ssh_tmp_dir
            self.assertIsNotNone(ssh_tmp_dir)
            self.assertTrue(os.path.isdir(ssh_tmp_dir))
            self.assertTrue(
                os.path.isfile(os.path.join(ssh_tmp_dir, "id_key-cert.pub"))
            )

            # Lecture buffer autorisée
            time.sleep(0.05)
            buf = self.ssh_client.get(f"/api/terminals/{sid}/buffer")
            self.assertEqual(buf.status_code, 200)
            self.assertIn("Welcome to Ubuntu", buf.get_json()["text"])

            # Écriture via /input réussit directement sur le worker pur
            inp_ok = self.ssh_client.post(
                f"/api/terminals/{sid}/input",
                json={"actor": "agent", "input": "id", "wait_ms": 100},
            )
            self.assertEqual(inp_ok.status_code, 200)
            self.assertIn("ok", inp_ok.get_json()["text"])

            # Exécution ASGI /exec réussit directement sur le worker pur
            async def _asgi_exec_ok():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(
                        app=self.client_worker_api.asgi_app
                    ),
                    base_url="http://test",
                ) as ac:
                    return await ac.post(
                        f"/api/terminals/{sid}/exec",
                        json={"actor": "agent", "command": "id"},
                    )

            exec_ok = asyncio.run(_asgi_exec_ok())
            self.assertEqual(exec_ok.status_code, 200)
            exec_json = exec_ok.json()
            self.assertEqual(exec_json["status"], "success")
            self.assertEqual(exec_json["exit_code"], 0)
            self.assertIn("ok", exec_json["output"])

            # Route PATCH /lock supprimée côté echo-client (404/405)
            lock_resp = self.ssh_client.patch(
                f"/api/terminals/{sid}/lock",
                json={"agent_locked": False},
            )
            self.assertIn(lock_resp.status_code, (404, 405))

            # Fermeture et nettoyage du répertoire temporaire SSH
            del_user = self.ssh_client.delete(
                f"/api/terminals/{sid}?actor=user"
            )
            self.assertEqual(del_user.status_code, 200)
            self.assertEqual(del_user.get_json()["status"], "terminated")
            self.assertFalse(os.path.exists(ssh_tmp_dir))

    def test_idle_ttl_pruning_terminates_expired_ssh_session(self):
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen()

        with mock.patch.object(self.client_worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            r = self.ssh_client.post("/api/terminals", json={
                "user_id": "u3",
                "chat_id": "c3",
                "mode": "ssh",
                "account_id": "ttl-box",
                "ssh_config": {
                    "host": "10.0.0.9",
                    "port": 22,
                    "user": "ubuntu",
                    "password": "pw",
                },
            })
            self.assertEqual(r.status_code, 200)
            sid = r.get_json()["id"]
            self._created_ssh_ids.append(sid)
            self.assertTrue(sid.startswith("ssht_"))
            sess_obj = self.client_worker_api.TERMINAL_MANAGER.get_session(sid)
            assert sess_obj is not None
            tmp_dir = sess_obj._ssh_tmp_dir
            assert tmp_dir is not None

            sess_obj.last_activity_at = time.time() - (self.client_worker_api.TERMINAL_SSH_IDLE_TTL_SEC + 10.0)
            remaining = self.client_worker_api.TERMINAL_MANAGER.list_sessions(user_id="u3", chat_id="c3")
            self.assertEqual(remaining, [])
            self.assertIsNone(self.client_worker_api.TERMINAL_MANAGER.get_session(sid))
            self.assertFalse(os.path.exists(tmp_dir))

    def test_terminal_quotas_local_ssh_and_global(self):
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen()

        ssh_cfg = {"host": "10.0.0.9", "port": 22, "user": "ubuntu", "password": "pw"}

        # 1. Quota local par conversation (TERMINAL_MAX_LOCAL_PER_CHAT = 2) + global sur 21-docker-coding-worker
        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            for _ in range(self.worker_api.TERMINAL_MAX_LOCAL_PER_CHAT):
                r = self.client.post("/api/terminals", json={"user_id": "uq", "chat_id": "cq1", "mode": "local"})
                self.assertEqual(r.status_code, 200)
                self._created_ids.append(r.get_json()["id"])

            r_local_3 = self.client.post("/api/terminals", json={"user_id": "uq", "chat_id": "cq1", "mode": "local"})
            self.assertEqual(r_local_3.status_code, 429)
            self.assertEqual(r_local_3.get_json()["error_code"], "terminal_quota_exceeded")

            # Un autre chat_id passe
            r_other_chat = self.client.post("/api/terminals", json={"user_id": "uq", "chat_id": "cq2", "mode": "local"})
            self.assertEqual(r_other_chat.status_code, 200)
            self._created_ids.append(r_other_chat.get_json()["id"])

            # Purge pour tester le quota global local (TERMINAL_MAX_GLOBAL = 3)
            for sid in list(self._created_ids):
                self.worker_api.TERMINAL_MANAGER.terminate_session(sid)
            self._created_ids.clear()

            with mock.patch.object(self.worker_api, "TERMINAL_MAX_GLOBAL", 3):
                for idx in range(3):
                    rg = self.client.post("/api/terminals", json={
                        "user_id": "uq",
                        "chat_id": f"cg_loc_{idx}",
                        "mode": "local",
                    })
                    self.assertEqual(rg.status_code, 200)
                    self._created_ids.append(rg.get_json()["id"])

                rg_4 = self.client.post("/api/terminals", json={
                    "user_id": "uq",
                    "chat_id": "cg_loc_3",
                    "mode": "local",
                })
                self.assertEqual(rg_4.status_code, 429)
                self.assertEqual(rg_4.get_json()["error_code"], "terminal_quota_exceeded")

        # 2. Quota SSH par conversation (TERMINAL_MAX_SSH_PER_CHAT = 8) + global sur 28-docker-client
        with mock.patch.object(self.client_worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            for idx in range(self.client_worker_api.TERMINAL_MAX_SSH_PER_CHAT):
                r_ssh = self.ssh_client.post("/api/terminals", json={
                    "user_id": "uq",
                    "chat_id": "cq1",
                    "mode": "ssh",
                    "account_id": f"host-{idx}",
                    "ssh_config": ssh_cfg,
                })
                self.assertEqual(r_ssh.status_code, 200)
                self._created_ssh_ids.append(r_ssh.get_json()["id"])

            r_ssh_9 = self.ssh_client.post("/api/terminals", json={
                "user_id": "uq",
                "chat_id": "cq1",
                "mode": "ssh",
                "account_id": "host-8",
                "ssh_config": ssh_cfg,
            })
            self.assertEqual(r_ssh_9.status_code, 429)
            self.assertEqual(r_ssh_9.get_json()["error_code"], "terminal_quota_exceeded")

            # Un autre chat_id passe
            r_ssh_other = self.ssh_client.post("/api/terminals", json={
                "user_id": "uq",
                "chat_id": "cq2",
                "mode": "ssh",
                "account_id": "host-other",
                "ssh_config": ssh_cfg,
            })
            self.assertEqual(r_ssh_other.status_code, 200)
            self._created_ssh_ids.append(r_ssh_other.get_json()["id"])

            # Purge pour tester le quota global SSH (TERMINAL_MAX_GLOBAL = 3)
            for sid in list(self._created_ssh_ids):
                self.client_worker_api.TERMINAL_MANAGER.terminate_session(sid)
            self._created_ssh_ids.clear()

            with mock.patch.object(self.client_worker_api, "TERMINAL_MAX_GLOBAL", 3):
                for idx in range(3):
                    rg_ssh = self.ssh_client.post("/api/terminals", json={
                        "user_id": "uq",
                        "chat_id": f"cg_ssh_{idx}",
                        "mode": "ssh",
                        "account_id": f"g-host-{idx}",
                        "ssh_config": ssh_cfg,
                    })
                    self.assertEqual(rg_ssh.status_code, 200)
                    self._created_ssh_ids.append(rg_ssh.get_json()["id"])

                rg_ssh_4 = self.ssh_client.post("/api/terminals", json={
                    "user_id": "uq",
                    "chat_id": "cg_ssh_3",
                    "mode": "ssh",
                    "account_id": "g-host-3",
                    "ssh_config": ssh_cfg,
                })
                self.assertEqual(rg_ssh_4.status_code, 429)
                self.assertEqual(rg_ssh_4.get_json()["error_code"], "terminal_quota_exceeded")

    def test_workers_enforce_strict_mode_separation(self):
        ssh_cfg = {"host": "10.0.0.9", "port": 22, "user": "ubuntu", "password": "pw"}

        resp_coding_ssh = self.client.post("/api/terminals", json={
            "user_id": "u_sep",
            "chat_id": "c_sep",
            "mode": "ssh",
            "account_id": "box",
            "ssh_config": ssh_cfg,
        })
        self.assertEqual(resp_coding_ssh.status_code, 400)
        self.assertEqual(resp_coding_ssh.get_json()["status"], "error")

        resp_client_local = self.ssh_client.post("/api/terminals", json={
            "user_id": "u_sep",
            "chat_id": "c_sep",
            "mode": "local",
        })
        self.assertEqual(resp_client_local.status_code, 400)
        self.assertEqual(resp_client_local.get_json()["status"], "error")


class TestTerminalExecAsgiEndpoint(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_api = _load_worker_api()

    def setUp(self):
        self.sandbox_root = tempfile.mkdtemp(prefix="echo_test_asgi_exec_")
        self.addCleanup(lambda: shutil.rmtree(self.sandbox_root, ignore_errors=True))
        self._created_ids: list[str] = []

    def tearDown(self):
        for sid in list(self._created_ids):
            self.worker_api.TERMINAL_MANAGER.terminate_session(sid)
        self._created_ids.clear()

    async def test_asgi_exec_success_error_timeout_and_locked(self):
        popens: list[_FakePopen] = []

        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            def on_in(data: bytes):
                text_in = data.decode("utf-8", errors="replace")
                m_tok = re.search(r"(?:echo_done;|__ECHO_DONE_)([0-9a-f]{8})", text_in)
                if not m_tok:
                    return
                tok = m_tok.group(1)
                if "SLOW_TIMEOUT" in text_in:
                    return
                rc = 2 if "FAIL_CMD" in text_in else 0
                out_line = "err_line\r\n" if rc != 0 else "ok_line\r\n"
                if os.name == "nt" and not session_self.is_pty and session_self.mode == "local":
                    marker = f"__ECHO_DONE_{tok}_{rc}__\r\n"
                    echo = f"C:\\sandbox>{text_in.splitlines()[0]}\r\nC:\\sandbox>call echo __ECHO_DONE_{tok}_%ERRORLEVEL%__\r\n"
                    popen.emit_output((echo + out_line + marker).encode("utf-8"))
                else:
                    marker = f"\x1b]777;echo_done;{tok};{rc}\x07"
                    echo = f"sandbox:/sandbox$ {{\r\n> {text_in.splitlines()[1]}\r\n> }}; __echo_rc=$?; printf '\\033]777;echo_done;{tok};%d\\007' $__echo_rc\r\n"
                    popen.emit_output((echo + out_line + marker).encode("utf-8"))

            popen = _FakePopen(on_input=on_in, initial_bytes=b"sandbox:/sandbox$ ")
            popens.append(popen)
            return popen

        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            sess = self.worker_api.TERMINAL_MANAGER.create_session("u_asgi", "c_asgi", mode="local")
            self._created_ids.append(sess.id)

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.worker_api.asgi_app),
                base_url="http://test",
            ) as client:
                # 1. Succès exit_code=0, sortie nettoyée, alive=True
                r_ok = await client.post(
                    f"/api/terminals/{sess.id}/exec",
                    json={"command": "echo ok_line", "timeout": 5},
                )
                self.assertEqual(r_ok.status_code, 200)
                ok_json = r_ok.json()
                self.assertEqual(ok_json["status"], "success")
                self.assertEqual(ok_json["exit_code"], 0)
                self.assertEqual(ok_json["output"], "ok_line")
                self.assertNotIn("echo_done", ok_json["output"])
                self.assertNotIn("__ECHO_DONE_", ok_json["output"])
                self.assertTrue(ok_json["session"]["alive"])

                # 2. Erreur exit_code=2, alive=True
                r_err = await client.post(
                    f"/api/terminals/{sess.id}/exec",
                    json={"command": "FAIL_CMD", "timeout": 5},
                )
                self.assertEqual(r_err.status_code, 200)
                err_json = r_err.json()
                self.assertEqual(err_json["status"], "error")
                self.assertEqual(err_json["error_code"], "execution_failed")
                self.assertEqual(err_json["exit_code"], 2)
                self.assertEqual(err_json["output"], "err_line")
                self.assertTrue(err_json["session"]["alive"])

                # 3. Timeout -> execution_timeout + envoi Ctrl+C (\x03)
                r_to = await client.post(
                    f"/api/terminals/{sess.id}/exec",
                    json={"command": "SLOW_TIMEOUT", "timeout": 1},
                )
                self.assertEqual(r_to.status_code, 200)
                to_json = r_to.json()
                self.assertEqual(to_json["status"], "error")
                self.assertEqual(to_json["error_code"], "execution_timeout")
                self.assertEqual(to_json["exit_code"], -1)
                self.assertIn(b"\x03", popens[0].written_inputs)

                # 4. Terminal verrouillé -> 423 terminal_locked
                sess.set_agent_locked(True)
                r_locked = await client.post(
                    f"/api/terminals/{sess.id}/exec",
                    json={"command": "pwd", "actor": "agent"},
                )
                self.assertEqual(r_locked.status_code, 423)
                self.assertEqual(r_locked.json()["error_code"], "terminal_locked")

                # 5. Plafond timeout_sec à 3600s (clamping de 5000 -> 3600) et défaut 900s
                sess.set_agent_locked(False)
                for req_body, expected_sec in (
                    ({"command": "SLOW_TIMEOUT", "timeout": 5000}, "3600s"),
                    ({"command": "SLOW_TIMEOUT"}, "900s"),
                ):
                    jumped = False
                    seen_cmd = False
                    mono_t = 1000.0
                    orig_write = sess.write_input

                    def _write_and_arm(data, _orig=orig_write):
                        nonlocal seen_cmd
                        _orig(data)
                        raw_b = data if isinstance(data, bytes) else data.encode("utf-8")
                        if b"SLOW_TIMEOUT" in raw_b:
                            seen_cmd = True

                    def _adv_mono():
                        nonlocal mono_t, jumped
                        if seen_cmd and not jumped:
                            jumped = True
                            mono_t += 5000.0
                        else:
                            mono_t += 0.2
                        return mono_t

                    with mock.patch.object(sess, "write_input", side_effect=_write_and_arm), \
                         mock.patch.object(self.worker_api.time, "monotonic", side_effect=_adv_mono):
                        r_to_check = await client.post(
                            f"/api/terminals/{sess.id}/exec",
                            json=req_body,
                        )
                    self.assertEqual(r_to_check.status_code, 200)
                    self.assertIn(expected_sec, r_to_check.json()["error"])


class TestTerminalSsotAndResilience(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_api = _load_worker_api()
        cls.client_worker_api = _load_client_worker_api()
        libs_dir = str(REPO_ROOT / "14-owui-libs")
        if libs_dir not in sys.path:
            sys.path.insert(0, libs_dir)
        import echo_constants
        cls.echo_constants = echo_constants

    def setUp(self):
        self.sandbox_root = tempfile.mkdtemp(prefix="echo_test_resilience_")
        self.addCleanup(lambda: shutil.rmtree(self.sandbox_root, ignore_errors=True))
        self._created_ids: list[str] = []
        self._created_ssh_ids: list[str] = []

    def tearDown(self):
        for sid in list(self._created_ids):
            self.worker_api.TERMINAL_MANAGER.terminate_session(sid)
        self._created_ids.clear()
        for sid in list(self._created_ssh_ids):
            self.client_worker_api.TERMINAL_MANAGER.terminate_session(sid)
        self._created_ssh_ids.clear()

    def test_ssot_constants_parity(self):
        shared_expected = {
            "TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC": 900,
            "TERMINAL_MAX_EXEC_TIMEOUT_SEC": 3600,
            "TERMINAL_DEFAULT_READ_LINES": 100,
            "TERMINAL_MAX_READ_LINES": 500,
            "TERMINAL_DEFAULT_WAIT_MS": 400,
            "TERMINAL_MAX_WAIT_MS": 5000,
            "TERMINAL_MAX_BUFFER_BYTES": 262144,
            "TERMINAL_DEAD_RETENTION_SEC": 300.0,
            "TERMINAL_MAX_GLOBAL": 64,
        }
        for name, val in shared_expected.items():
            self.assertEqual(getattr(self.echo_constants, name), val)
            self.assertEqual(getattr(self.worker_api, name), val)
            self.assertEqual(getattr(self.client_worker_api, name), val)

        local_expected = {
            "TERMINAL_LOCAL_IDLE_TTL_SEC": 7200.0,
            "TERMINAL_MAX_LOCAL_PER_CHAT": 2,
        }
        for name, val in local_expected.items():
            self.assertEqual(getattr(self.echo_constants, name), val)
            self.assertEqual(getattr(self.worker_api, name), val)

        ssh_expected = {
            "TERMINAL_SSH_IDLE_TTL_SEC": 1800.0,
            "TERMINAL_MAX_SSH_PER_CHAT": 8,
            "TERMINAL_SESSION_PREFIX_SSH": "ssht_",
        }
        for name, val in ssh_expected.items():
            self.assertEqual(getattr(self.echo_constants, name), val)
            self.assertEqual(getattr(self.client_worker_api, name), val)

        self.assertEqual(self.echo_constants.TERMINAL_SESSION_PREFIX_LOCAL, "term_")

    def test_reader_loop_resilient_to_eagain_and_eintr(self):
        with mock.patch.object(self.worker_api.TerminalSession, "_start", lambda s: None):
            sess = self.worker_api.TerminalSession(
                session_id="term_pty_resil",
                user_id="u_res",
                chat_id="c_res",
                sandbox_dir=self.sandbox_root,
                name="Resil",
                mode="local",
            )

        fake_proc = types.SimpleNamespace(poll=lambda: None, pid=12345, kill=lambda: None, terminate=lambda: None)
        sess.is_pty = True
        sess.master_fd = 999
        sess.proc = fake_proc
        sess.alive = True

        read_seq = iter([
            OSError(errno.EAGAIN, "Resource temporarily unavailable"),
            OSError(errno.EINTR, "Interrupted system call"),
            b"survivor_output\n",
            b"",
        ])
        alive_snapshots: list[bool] = []

        def fake_read(fd, size):
            nxt = next(read_seq)
            if isinstance(nxt, BaseException):
                alive_snapshots.append(sess.alive)
                raise nxt
            alive_snapshots.append(sess.alive)
            return nxt

        fake_select = types.SimpleNamespace(select=lambda r, w, x, t: ([999], [], []))
        with mock.patch.dict(sys.modules, {"select": fake_select}), \
             mock.patch.object(self.worker_api.os, "read", side_effect=fake_read), \
             mock.patch.object(self.worker_api.os, "close", lambda fd: None):
            sess._reader_loop()

        self.assertEqual(alive_snapshots, [True, True, True, True])
        self.assertFalse(sess.alive)
        self.assertIn(b"survivor_output\n", bytes(sess.buffer))

    def test_prune_sessions_skips_exec_in_progress_and_uses_dead_retention(self):
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen()

        # 1. Côté 28-docker-client (mode='ssh')
        with mock.patch.object(self.client_worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            ssh_sess = self.client_worker_api.TERMINAL_MANAGER.create_session(
                user_id="u_prune",
                chat_id="c_prune",
                mode="ssh",
                account_id="long-exec",
                ssh_config={"host": "10.0.0.10", "port": 22, "user": "ubuntu", "password": "pw"},
            )
            self._created_ssh_ids.append(ssh_sess.id)

            ssh_sess.last_activity_at = time.time() - (self.client_worker_api.TERMINAL_SSH_IDLE_TTL_SEC + 120.0)
            ssh_sess.exec_in_progress = True
            kept = self.client_worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune")
            self.assertEqual(len(kept), 1)
            self.assertIsNotNone(self.client_worker_api.TERMINAL_MANAGER.get_session(ssh_sess.id))

            ssh_sess.exec_in_progress = False
            pruned = self.client_worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune")
            self.assertEqual(pruned, [])
            self.assertIsNone(self.client_worker_api.TERMINAL_MANAGER.get_session(ssh_sess.id))

            dead_ssh = self.client_worker_api.TERMINAL_MANAGER.create_session(
                user_id="u_prune",
                chat_id="c_prune",
                mode="ssh",
                account_id="dead-ssh",
                ssh_config={"host": "10.0.0.10", "port": 22, "user": "ubuntu", "password": "pw"},
            )
            self._created_ssh_ids.append(dead_ssh.id)
            dead_ssh.alive = False
            dead_ssh.created_at = time.time() - 30.0
            self.assertEqual(
                len(self.client_worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune")),
                1,
            )

            dead_ssh.created_at = time.time() - (self.client_worker_api.TERMINAL_DEAD_RETENTION_SEC + 5.0)
            self.assertEqual(
                self.client_worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune"),
                [],
            )

        # 2. Côté 21-docker-coding-worker (mode='local')
        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            local_sess = self.worker_api.TERMINAL_MANAGER.create_session(
                user_id="u_prune",
                chat_id="c_prune",
                mode="local",
            )
            self._created_ids.append(local_sess.id)

            local_sess.last_activity_at = time.time() - (self.worker_api.TERMINAL_LOCAL_IDLE_TTL_SEC + 120.0)
            local_sess.exec_in_progress = True
            kept_local = self.worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune")
            self.assertEqual(len(kept_local), 1)
            self.assertIsNotNone(self.worker_api.TERMINAL_MANAGER.get_session(local_sess.id))

            local_sess.exec_in_progress = False
            pruned_local = self.worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune")
            self.assertEqual(pruned_local, [])
            self.assertIsNone(self.worker_api.TERMINAL_MANAGER.get_session(local_sess.id))

            dead_local = self.worker_api.TERMINAL_MANAGER.create_session(
                user_id="u_prune",
                chat_id="c_prune",
                mode="local",
            )
            self._created_ids.append(dead_local.id)
            dead_local.alive = False
            dead_local.created_at = time.time() - 30.0
            self.assertEqual(len(self.worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune")), 1)

            dead_local.created_at = time.time() - (self.worker_api.TERMINAL_DEAD_RETENTION_SEC + 5.0)
            self.assertEqual(self.worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_prune", chat_id="c_prune"), [])

    def test_condition_multi_reader_and_ws_streaming(self):
        with mock.patch.object(self.worker_api.TerminalSession, "_start", lambda s: None):
            sess = self.worker_api.TerminalSession(
                session_id="term_cond_multi",
                user_id="u_cond",
                chat_id="c_cond",
                sandbox_dir=self.sandbox_root,
                name="Multi",
                mode="local",
            )
        sess.proc = _FakePopen()
        self.addCleanup(sess.proc.close)
        sess.alive = True

        # 1. Deux lecteurs indépendants sur Condition reçoivent chacun la sortie sans perte
        results: dict[str, bytes] = {}
        ready_ev = threading.Barrier(3)

        def reader_worker(key: str):
            cur = 0
            ready_ev.wait(timeout=2.0)
            with sess.cond:
                while sess.cursor <= cur and sess.alive:
                    if not sess.cond.wait(timeout=1.0):
                        break
                delta = sess.cursor - cur
                results[key] = bytes(sess.buffer[-delta:]) if delta > 0 else b""

        t1 = threading.Thread(target=reader_worker, args=("r1",))
        t2 = threading.Thread(target=reader_worker, args=("r2",))
        t1.start()
        t2.start()
        ready_ev.wait(timeout=2.0)
        time.sleep(0.02)
        sess._handle_output(b"broadcast-chunk")
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)
        self.assertEqual(results["r1"], b"broadcast-chunk")
        self.assertEqual(results["r2"], b"broadcast-chunk")

        # 2. Endpoint WS : code=4004 sur session inexistante + streaming multi-clients & activity
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen(initial_bytes=b"init-banner\n")

        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            live_sess = self.worker_api.TERMINAL_MANAGER.create_session("u_ws", "c_ws", mode="local")
            self._created_ids.append(live_sess.id)
            tc = TestClient(self.worker_api.asgi_app)

            with tc.websocket_connect("/api/terminals/missing_term_id") as ws_missing:
                msg = ws_missing.receive()
                self.assertEqual(msg["type"], "websocket.close")
                self.assertEqual(msg["code"], 4004)

            with tc.websocket_connect(f"/api/terminals/{live_sess.id}") as ws1, \
                 tc.websocket_connect(f"/api/terminals/{live_sess.id}") as ws2:
                ws1.send_text(json.dumps({"chat_id": "c_ws"}))
                ws2.send_text(json.dumps({"chat_id": "c_ws"}))
                chat1 = json.loads(ws1.receive_text())
                chat2 = json.loads(ws2.receive_text())
                self.assertEqual(chat1["type"], "chat")
                self.assertEqual(chat2["type"], "chat")

                # Drain éventuel banner initial
                hdr1 = json.loads(ws1.receive_text())
                data1 = ws1.receive_bytes()
                hdr2 = json.loads(ws2.receive_text())
                data2 = ws2.receive_bytes()
                self.assertEqual(hdr1["type"], "output")
                self.assertEqual(hdr2["type"], "output")
                self.assertIn(b"init-banner", data1)
                self.assertIn(b"init-banner", data2)

                # Nouvel output diffusé aux 2 clients WebSocket simultanément
                live_sess._handle_output(b"multi-ws-line\n")
                h1_live = json.loads(ws1.receive_text())
                b1_live = ws1.receive_bytes()
                h2_live = json.loads(ws2.receive_text())
                b2_live = ws2.receive_bytes()
                self.assertEqual(h1_live["type"], "output")
                self.assertEqual(h2_live["type"], "output")
                self.assertEqual(b1_live, b"multi-ws-line\n")
                self.assertEqual(b2_live, b"multi-ws-line\n")

                # Maintien d'activité WS via {"type": "activity"}
                live_sess.last_activity_at = 1.0
                ws1.send_text(json.dumps({"type": "activity"}))
                time.sleep(0.05)
                self.assertGreater(live_sess.last_activity_at, 100.0)

    def test_spawn_on_immortal_thread_from_ephemeral_thread(self):
        observed_threads: list[threading.Thread] = []

        def _caller():
            res = self.worker_api._spawn_on_immortal_thread(
                lambda: (observed_threads.append(threading.current_thread()), "spawned")[1]
            )
            self.assertEqual(res, "spawned")

        ephemeral = threading.Thread(target=_caller, name="ephemeral-anyio-worker")
        ephemeral.start()
        ephemeral.join(timeout=2.0)
        self.assertFalse(ephemeral.is_alive())
        self.assertEqual(len(observed_threads), 1)
        self.assertIs(observed_threads[0], self.worker_api._IMMORTAL_SPAWN_THREAD)

    def test_dead_sessions_do_not_block_quota_or_autonaming(self):
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen()

        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            s1 = self.worker_api.TERMINAL_MANAGER.create_session("u_dead_q", "c_dead_q", mode="local")
            s2 = self.worker_api.TERMINAL_MANAGER.create_session("u_dead_q", "c_dead_q", mode="local")
            self._created_ids.extend([s1.id, s2.id])
            self.assertEqual(s1.name, "Terminal")
            self.assertEqual(s2.name, "Terminal #2")

            # Passage à alive=False sans attendre la purge de 300s
            s1.alive = False
            s2.alive = False

            s3 = self.worker_api.TERMINAL_MANAGER.create_session("u_dead_q", "c_dead_q", mode="local")
            self._created_ids.append(s3.id)
            self.assertEqual(s3.name, "Terminal")
            self.assertTrue(s3.is_alive())

    def test_dead_locked_terminal_returns_409_before_423_on_input_and_exec(self):
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen()

        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            sess = self.worker_api.TERMINAL_MANAGER.create_session("u_dead_lock", "c_dead_lock", mode="local")
            self._created_ids.append(sess.id)
            sess.set_agent_locked(True)
            sess.alive = False

            flask_client = self.worker_api.app.test_client()
            r_inp = flask_client.post(
                f"/api/terminals/{sess.id}/input",
                json={"actor": "agent", "input": "echo hi"},
            )
            self.assertEqual(r_inp.status_code, 409)
            self.assertEqual(r_inp.get_json()["error_code"], "terminal_closed")

            async def _call_exec():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.worker_api.asgi_app),
                    base_url="http://test",
                ) as client:
                    return await client.post(
                        f"/api/terminals/{sess.id}/exec",
                        json={"actor": "agent", "command": "pwd"},
                    )

            import asyncio
            r_exec = asyncio.run(_call_exec())
            self.assertEqual(r_exec.status_code, 409)
            self.assertEqual(r_exec.json()["error_code"], "terminal_closed")


class TestChatPidNamespaceIsolationAndReaping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_api = _load_worker_api()
        cls.client_worker_api = _load_client_worker_api()

    def setUp(self):
        self.sandbox_root = tempfile.mkdtemp(prefix="echo_test_chat_ns_")
        self.addCleanup(lambda: shutil.rmtree(self.sandbox_root, ignore_errors=True))
        self.addCleanup(self._cleanup_managers)

    def _cleanup_managers(self):
        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        with mgr._lock:
            mgr._namespaces.clear()
        with self.worker_api.TERMINAL_MANAGER._lock:
            self.worker_api.TERMINAL_MANAGER._sessions.clear()
        with self.client_worker_api.TERMINAL_MANAGER._lock:
            self.client_worker_api.TERMINAL_MANAGER._sessions.clear()
        with self.worker_api._JOBS_LOCK:
            self.worker_api._JOBS_REGISTRY.clear()

    def _make_fake_ns(self, key: str, uid: str, cid: str, pid: int):
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        return self.worker_api._ChatPidNamespace(
            key=key,
            user_id=uid,
            chat_id=cid,
            proc=fake_proc,
            reaper_host_pid=pid,
        )

    def test_chat_namespace_shared_within_chat_and_isolated_across_chats_and_users(self):
        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        spawn_counter = {"n": 0}

        def fake_spawn(key, safe_uid, safe_cid):
            spawn_counter["n"] += 1
            return self._make_fake_ns(key, safe_uid, safe_cid, 5000 + spawn_counter["n"])

        with mock.patch.object(mgr, "_is_supported_runtime", return_value=True), \
             mock.patch.object(self.worker_api.os.path, "exists", return_value=True), \
             mock.patch.object(mgr, "_spawn_chat_namespace", side_effect=fake_spawn):
            ns_a = mgr.acquire("u1", "c1")
            ns_b = mgr.acquire("u1", "c1")
            ns_other_chat = mgr.acquire("u1", "c2")
            ns_other_user = mgr.acquire("u2", "c1")

        self.assertIsNotNone(ns_a)
        self.assertIs(ns_a, ns_b)
        self.assertEqual(ns_a.reaper_host_pid, ns_b.reaper_host_pid)
        self.assertEqual(ns_a.in_flight, 2)

        self.assertIsNot(ns_a, ns_other_chat)
        self.assertIsNot(ns_a, ns_other_user)
        self.assertIsNot(ns_other_chat, ns_other_user)
        self.assertEqual(
            len({ns_a.reaper_host_pid, ns_other_chat.reaper_host_pid, ns_other_user.reaper_host_pid}),
            3,
        )
        self.assertEqual(spawn_counter["n"], 3)

    def test_bwrap_wrapping_and_pty_setsid_injection_local_ssh_and_batch(self):
        import io

        expected_shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
        base_cmd = self.worker_api._build_base_bwrap_cmd(
            safe_uid="u1",
            safe_cid="c1",
            sandbox_dir=self.sandbox_root,
            sandbox_tmp=os.path.join(self.sandbox_root, ".tmp"),
        )
        self.assertTrue(
            any(
                base_cmd[i:i + 3] == ["--ro-bind-try", "/etc/fonts", "/etc/fonts"]
                for i in range(len(base_cmd) - 2)
            )
        )
        self.assertTrue(
            any(
                base_cmd[i:i + 3] == ["--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig"]
                for i in range(len(base_cmd) - 2)
            )
        )
        base_home_indices = [
            i for i in range(len(base_cmd) - 2)
            if base_cmd[i:i + 3] == ["--setenv", "HOME", "/sandbox"]
        ]
        self.assertEqual(len(base_home_indices), 1)
        with mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/setsid"):
            interactive_cmd = self.worker_api._build_interactive_bwrap_cmd(
                "u1",
                "c1",
                self.sandbox_root,
                use_chat_ns=True,
            )
        interactive_home_indices = [
            i for i in range(len(interactive_cmd) - 2)
            if interactive_cmd[i:i + 3] == ["--setenv", "HOME", "/sandbox"]
        ]
        self.assertEqual(len(interactive_home_indices), 1)
        ro_idx = interactive_cmd.index("--ro-bind")
        proc_idx = interactive_cmd.index("/proc")
        self.assertEqual(interactive_cmd[proc_idx - 1:proc_idx + 2], ["--ro-bind", "/proc", "/proc"])
        cap_idx = interactive_cmd.index("--cap-drop")
        self.assertEqual(interactive_cmd[cap_idx:cap_idx + 2], ["--cap-drop", "ALL"])
        self.assertGreaterEqual(ro_idx, 0)
        self.assertEqual(interactive_cmd[-5:], ["setsid", "-c", expected_shell, "--norc", "-i"])

        ns = self._make_fake_ns("u1_c1", "u1", "c1", 4242)
        captured_cmds: list[list[str]] = []

        def fake_spawn_session(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            captured_cmds.append(list(cmd))
            return _FakePopen()

        def fake_openpty():
            return os.pipe()

        fake_pty = types.ModuleType("pty")
        fake_pty.openpty = fake_openpty
        fake_fcntl = types.ModuleType("fcntl")
        fake_fcntl.F_GETFL = 3
        fake_fcntl.F_SETFL = 4
        fake_fcntl.fcntl = lambda *args, **kwargs: 0
        fake_fcntl.ioctl = lambda *args, **kwargs: 0
        fake_termios = types.ModuleType("termios")
        fake_termios.TIOCSWINSZ = 0x5413
        fake_termios.TIOCSCTTY = 0x540E

        def fake_which(bin_name):
            if bin_name in ("bwrap", "setsid"):
                return f"/usr/bin/{bin_name}"
            return None

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        with mock.patch.dict(sys.modules, {"pty": fake_pty, "fcntl": fake_fcntl, "termios": fake_termios}), \
             mock.patch.object(self.worker_api.os, "fork", create=True, return_value=1), \
             mock.patch.object(self.worker_api.os, "O_NONBLOCK", 0x800, create=True), \
             mock.patch.object(self.worker_api.shutil, "which", side_effect=fake_which), \
             mock.patch.object(mgr, "acquire", return_value=ns), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn_session):
            local_sess = self.worker_api.TerminalSession(
                session_id="term_local_ns",
                user_id="u1",
                chat_id="c1",
                sandbox_dir=self.sandbox_root,
                mode="local",
            )
        local_sess.terminate()

        self.assertEqual(len(captured_cmds), 1)
        expected_prefix = [
            "nsenter",
            "--mount=/proc/4242/ns/mnt",
            "--pid=/proc/4242/ns/pid",
            "--",
            "bwrap",
            "--ro-bind",
        ]
        for cmd in captured_cmds:
            self.assertEqual(cmd[:6], expected_prefix)
            p_idx = cmd.index("/proc")
            self.assertEqual(cmd[p_idx - 1:p_idx + 2], ["--ro-bind", "/proc", "/proc"])
            c_idx = cmd.index("--cap-drop")
            self.assertEqual(cmd[c_idx:c_idx + 2], ["--cap-drop", "ALL"])
            self.assertIn("setsid", cmd)
            s_idx = cmd.index("setsid")
            self.assertEqual(cmd[s_idx + 1], "-c")

        # SSH sur 28-docker-client/worker_api.py : lance ssh sans bwrap/nsenter (PTY setsid + fallback multi-plateforme)
        ssh_popen_calls: list[dict] = []
        setsid_calls: list[int] = []
        ioctl_calls: list[tuple] = []

        fake_client_fcntl = types.ModuleType("fcntl")
        fake_client_fcntl.F_GETFL = 3
        fake_client_fcntl.F_SETFL = 4
        fake_client_fcntl.fcntl = lambda *args, **kwargs: 0
        fake_client_fcntl.ioctl = lambda *args, **kwargs: (ioctl_calls.append(args), 0)[1]

        def fake_client_popen(cmd, **kwargs):
            ssh_popen_calls.append({"cmd": list(cmd), "kwargs": kwargs})
            if kwargs.get("preexec_fn"):
                kwargs["preexec_fn"]()
            return _FakePopen()

        with mock.patch.dict(sys.modules, {"pty": fake_pty, "fcntl": fake_client_fcntl, "termios": fake_termios}), \
             mock.patch.object(self.client_worker_api.os, "fork", create=True, return_value=1), \
             mock.patch.object(self.client_worker_api.os, "setsid", create=True, side_effect=lambda: setsid_calls.append(1)), \
             mock.patch.object(self.client_worker_api.os, "O_NONBLOCK", 0x800, create=True), \
             mock.patch.object(self.client_worker_api.subprocess, "Popen", side_effect=fake_client_popen):
            ssh_pty_sess = self.client_worker_api.TerminalSession(
                session_id="ssht_pty_direct",
                user_id="u1",
                chat_id="c1",
                mode="ssh",
                ssh_config={"host": "10.0.0.10", "port": 22, "user": "ubuntu", "password": "pw"},
            )
        ssh_pty_sess.terminate()

        self.assertEqual(len(ssh_popen_calls), 1)
        ssh_pty_cmd = ssh_popen_calls[0]["cmd"]
        ssh_pty_kwargs = ssh_popen_calls[0]["kwargs"]
        self.assertNotIn("bwrap", ssh_pty_cmd)
        self.assertNotIn("nsenter", ssh_pty_cmd)
        self.assertEqual(ssh_pty_cmd[:3], ["sshpass", "-e", "ssh"])
        self.assertEqual(ssh_pty_cmd[-1], "ubuntu@10.0.0.10")
        self.assertIsNotNone(ssh_pty_kwargs.get("preexec_fn"))
        self.assertEqual(setsid_calls, [1])
        self.assertIn((0, fake_termios.TIOCSCTTY, 0), ioctl_calls)
        self.assertEqual(ssh_pty_kwargs["env"].get("SSHPASS"), "pw")

        # Fallback multi-plateforme sans PTY sur 28-docker-client/worker_api.py
        no_pty_mod = types.ModuleType("pty")
        fallback_calls: list[tuple[list[str], bool]] = []

        def fake_client_fallback_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            fallback_calls.append((list(cmd), use_pty))
            return _FakePopen()

        def fake_which_ssh(bin_name):
            return "/usr/bin/ssh" if bin_name == "ssh" else None

        with mock.patch.dict(sys.modules, {"pty": no_pty_mod}), \
             mock.patch.object(self.client_worker_api.shutil, "which", side_effect=fake_which_ssh), \
             mock.patch.object(
                 self.client_worker_api.TerminalSession,
                 "_spawn_session_process",
                 new=fake_client_fallback_spawn,
             ):
            ssh_fb_sess = self.client_worker_api.TerminalSession(
                session_id="ssht_fallback_direct",
                user_id="u1",
                chat_id="c1",
                mode="ssh",
                ssh_config={"host": "10.0.0.10", "port": 22, "user": "ubuntu", "password": "pw"},
            )
        ssh_fb_sess.terminate()

        self.assertEqual(len(fallback_calls), 1)
        fb_cmd, fb_use_pty = fallback_calls[0]
        self.assertFalse(fb_use_pty)
        self.assertNotIn("bwrap", fb_cmd)
        self.assertNotIn("nsenter", fb_cmd)
        self.assertEqual(fb_cmd[0], "ssh")
        self.assertEqual(fb_cmd[-1], "ubuntu@10.0.0.10")

        script_path = os.path.join(self.sandbox_root, "hello.py")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write("print('ok')\n")

        batch_cmds: list[list[str]] = []

        def fake_batch_popen(cmd, **kwargs):
            batch_cmds.append(list(cmd))
            proc_mock = mock.Mock()
            proc_mock.pid = 7777
            proc_mock.stdout = io.StringIO("")
            proc_mock.stderr = io.StringIO("")
            proc_mock.poll.return_value = 0
            proc_mock.wait.return_value = 0
            return proc_mock

        with (
            mock.patch.object(self.worker_api.shutil, "which", side_effect=fake_which),
            mock.patch.object(mgr, "acquire", return_value=ns),
            mock.patch.object(
                self.worker_api.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ),
            mock.patch.object(self.worker_api.subprocess, "Popen", side_effect=fake_batch_popen),
        ):
            job, err = self.worker_api._start_sandbox_job(
                safe_uid="u1",
                safe_cid="c1",
                run_id="run_batch_ns",
                file_path="hello.py",
                dependencies=[],
                sandbox_dir=self.sandbox_root,
                files_dir=None,
                global_files_dir=None,
                deps_dir=None,
                timeout_sec=10,
                max_output_length=4096,
            )
        self.assertIsNone(err)
        self.assertIsNotNone(job)
        job["done_event"].wait(timeout=2.0)

        self.assertEqual(len(batch_cmds), 1)
        b_cmd = batch_cmds[0]
        self.assertEqual(b_cmd[:6], expected_prefix)
        bp_idx = b_cmd.index("/proc")
        self.assertEqual(b_cmd[bp_idx - 1:bp_idx + 2], ["--ro-bind", "/proc", "/proc"])
        bc_idx = b_cmd.index("--cap-drop")
        self.assertEqual(b_cmd[bc_idx:bc_idx + 2], ["--cap-drop", "ALL"])
        self.assertNotIn("setsid", b_cmd)

    def test_kill_process_group_and_terminal_terminate_reap_process(self):
        popen = _FakePopen(initial_bytes=b"ready\n")

        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return popen

        with mock.patch.object(self.worker_api.shutil, "which", return_value=None), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            sess = self.worker_api.TerminalSession(
                session_id="term_reap",
                user_id="u1",
                chat_id="c1",
                sandbox_dir=self.sandbox_root,
                mode="local",
            )
        sess.terminate()
        self.assertGreaterEqual(popen.wait_calls, 1)

    def test_prune_idle_namespaces_respects_active_terminals_jobs_and_in_flight(self):
        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        ns = self._make_fake_ns("u1_c1", "u1", "c1", 6161)
        ns.in_flight = 1
        ns.last_used_at = time.time() - (self.worker_api._CHAT_NS_IDLE_GRACE_SEC + 5.0)
        with mgr._lock:
            mgr._namespaces[ns.key] = ns

        fake_term = mock.Mock()
        fake_term.user_id = "u1"
        fake_term.chat_id = "c1"
        fake_term.is_alive.return_value = True
        with self.worker_api.TERMINAL_MANAGER._lock:
            self.worker_api.TERMINAL_MANAGER._sessions["t1"] = fake_term

        fake_job = {"user_id": "u1", "chat_id": "c1", "state": "running"}
        with self.worker_api._JOBS_LOCK:
            self.worker_api._JOBS_REGISTRY["u1:c1:r1"] = fake_job

        with mock.patch.object(self.worker_api.os.path, "exists", return_value=True), \
             mock.patch.object(mgr, "_teardown_raw") as teardown_mock:
            # 1) in_flight > 0 conserve le namespace
            self.assertEqual(mgr.prune_idle_namespaces(), 0)
            teardown_mock.assert_not_called()

            # 2) in_flight == 0 mais terminal actif
            ns.in_flight = 0
            self.assertEqual(mgr.prune_idle_namespaces(), 0)
            teardown_mock.assert_not_called()

            # 3) terminal mort mais job actif
            fake_term.is_alive.return_value = False
            self.assertEqual(mgr.prune_idle_namespaces(), 0)
            teardown_mock.assert_not_called()

            # 4) job terminé mais délai de grâce non écoulé
            fake_job["state"] = "completed"
            ns.last_used_at = time.time()
            self.assertEqual(mgr.prune_idle_namespaces(), 0)
            teardown_mock.assert_not_called()

            # 5) tout inactif + délai de grâce expiré -> teardown
            ns.last_used_at = time.time() - (self.worker_api._CHAT_NS_IDLE_GRACE_SEC + 1.0)
            self.assertEqual(mgr.prune_idle_namespaces(), 1)
            teardown_mock.assert_called_once_with(ns.proc)
            with mgr._lock:
                self.assertNotIn(ns.key, mgr._namespaces)

    def test_immediate_startup_crash_raises_error_on_create_terminal(self):
        fake_pty = types.ModuleType("pty")
        fake_pty.openpty = os.pipe
        fake_fcntl = types.ModuleType("fcntl")
        fake_fcntl.F_GETFL = 3
        fake_fcntl.F_SETFL = 4
        fake_fcntl.fcntl = lambda *args, **kwargs: 0
        fake_fcntl.ioctl = lambda *args, **kwargs: 0
        fake_termios = types.ModuleType("termios")
        fake_termios.TIOCSWINSZ = 0x5413
        fake_termios.TIOCSCTTY = 0x540E
        fake_select = types.SimpleNamespace(select=lambda r, w, x, t: (r, [], []))

        def fake_spawn_crash(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            if slave_fd is not None:
                os.write(slave_fd, b"bwrap: fatal error\r\n")
            popen = _FakePopen(initial_bytes=b"bwrap: fatal error\r\n")
            self.addCleanup(popen.close)
            popen._rc = 1
            return popen

        def fake_which(bin_name):
            return "/usr/bin/bwrap" if bin_name == "bwrap" else None

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        client = self.worker_api.app.test_client()
        with (
            mock.patch.dict(
                sys.modules,
                {"pty": fake_pty, "fcntl": fake_fcntl, "termios": fake_termios, "select": fake_select},
            ),
            mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root),
            mock.patch.object(self.worker_api.os, "fork", create=True, return_value=1),
            mock.patch.object(self.worker_api.os, "O_NONBLOCK", 0x800, create=True),
            mock.patch.object(self.worker_api.shutil, "which", side_effect=fake_which),
            mock.patch.object(mgr, "acquire", return_value=None),
            mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn_crash),
        ):
            resp = client.post("/api/terminals", json={"user_id": "u_crash", "chat_id": "c_crash"})

        self.assertEqual(resp.status_code, 500)
        payload = resp.get_json()
        self.assertIn("bwrap: fatal error", payload.get("error", ""))
        self.assertEqual(
            self.worker_api.TERMINAL_MANAGER.list_sessions(user_id="u_crash", chat_id="c_crash"),
            [],
        )

    def test_ws_replays_buffer_and_closes_1000_on_retained_dead_session(self):
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            return _FakePopen(initial_bytes=b"last_words\n")

        with mock.patch.object(self.worker_api, "_get_sandbox_dir", return_value=self.sandbox_root), \
             mock.patch.object(self.worker_api.shutil, "which", return_value=None), \
             mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn):
            sess = self.worker_api.TERMINAL_MANAGER.create_session("u_ws_dead", "c_ws_dead", mode="local")
            deadline = time.time() + 2.0
            while time.time() < deadline:
                with sess.lock:
                    if b"last_words\n" in bytes(sess.buffer):
                        break
                time.sleep(0.01)
            with sess.lock:
                self.assertIn(b"last_words\n", bytes(sess.buffer))

            sess.alive = False
            tc = TestClient(self.worker_api.asgi_app)

            with tc.websocket_connect("/api/terminals/absent_ws_session") as ws_missing:
                msg = ws_missing.receive()
                self.assertEqual(msg["type"], "websocket.close")
                self.assertEqual(msg["code"], 4004)

            with tc.websocket_connect(f"/api/terminals/{sess.id}") as ws_dead:
                ws_dead.send_text(json.dumps({"chat_id": "c_ws_dead"}))
                chat_frame = json.loads(ws_dead.receive_text())
                self.assertEqual(chat_frame, {"type": "chat", "chat_id": "c_ws_dead"})
                out_frame = json.loads(ws_dead.receive_text())
                self.assertEqual(out_frame["type"], "output")
                out_bytes = ws_dead.receive_bytes()
                self.assertEqual(out_bytes, b"last_words\n")
                close_msg = ws_dead.receive()
                self.assertEqual(close_msg["type"], "websocket.close")
                self.assertEqual(close_msg["code"], 1000)


class TestBwrapSeccompAndCgroupTry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_api = _load_worker_api()

    def setUp(self):
        self.sandbox_root = tempfile.mkdtemp(prefix="echo_test_seccomp_")
        self.addCleanup(lambda: shutil.rmtree(self.sandbox_root, ignore_errors=True))
        self.addCleanup(self._cleanup_state)

    def _cleanup_state(self):
        with self.worker_api._JOBS_LOCK:
            self.worker_api._JOBS_REGISTRY.clear()
        with self.worker_api.TERMINAL_MANAGER._lock:
            self.worker_api.TERMINAL_MANAGER._sessions.clear()

    @staticmethod
    def _eval_seccomp_bpf(bpf: bytes, arch: int, syscall_nr: int, arg0: int = 0) -> int:
        insns = list(struct.iter_unpack("HBBI", bpf))
        pc = 0
        acc = 0
        while 0 <= pc < len(insns):
            code, jt, jf, k = insns[pc]
            if code == 0x20:
                if k == 0:
                    acc = syscall_nr & 0xFFFFFFFF
                elif k == 4:
                    acc = arch & 0xFFFFFFFF
                elif k == 16:
                    acc = arg0 & 0xFFFFFFFF
                else:
                    raise AssertionError(f"Offset seccomp_data inattendu: {k}")
                pc += 1
            elif code == 0x15:
                pc += 1 + (jt if acc == k else jf)
            elif code == 0x45:
                pc += 1 + (jt if (acc & k) != 0 else jf)
            elif code == 0x06:
                return k
            else:
                raise AssertionError(f"Opcode cBPF inattendu: {hex(code)}")
        raise AssertionError("Sortie hors programme cBPF")

    @staticmethod
    def _make_fake_pty_modules():
        fake_pty = types.ModuleType("pty")
        fake_pty.openpty = lambda: (1001, 1002)
        fake_fcntl = types.ModuleType("fcntl")
        fake_fcntl.F_GETFL = 3
        fake_fcntl.F_SETFL = 4
        fake_fcntl.fcntl = lambda *args, **kwargs: 0
        fake_fcntl.ioctl = lambda *args, **kwargs: 0
        fake_termios = types.ModuleType("termios")
        fake_termios.TIOCSWINSZ = 0x5413
        fake_termios.TIOCSCTTY = 0x540E
        return {"pty": fake_pty, "fcntl": fake_fcntl, "termios": fake_termios}

    def test_seccomp_bpf_structure_aliases_and_simulation(self):
        kill_ret = 0x80000000
        eperm_ret = 0x00050001
        enosys_ret = 0x00050026
        allow_ret = 0x7FFF0000
        clone_new_mask = 0x7E020000

        cases = (
            ("x86_64", "amd64", 0xC000003E, (272, 321, 425), 435, 56),
            ("aarch64", "arm64", 0xC00000B7, (97,), 435, 220),
        )
        for arch_name, alias_name, audit_arch, eperm_nrs, clone3_nr, clone_nr in cases:
            bpf = self.worker_api._build_bwrap_seccomp_bpf(arch_name)
            self.assertIsInstance(bpf, bytes)
            self.assertGreater(len(bpf), 0)
            self.assertEqual(len(bpf) % 8, 0)
            self.assertEqual(self.worker_api._build_bwrap_seccomp_bpf(alias_name), bpf)

            insns = list(struct.iter_unpack("HBBI", bpf))
            self.assertEqual(insns[0], (0x20, 0, 0, 4))
            self.assertEqual(insns[1], (0x15, 1, 0, audit_arch))
            self.assertEqual(insns[2], (0x06, 0, 0, kill_ret))

            for nr in eperm_nrs:
                matches = [
                    idx for idx, ins in enumerate(insns)
                    if ins[0] == 0x15 and ins[3] == nr and insns[idx + 1 + ins[1]] == (0x06, 0, 0, eperm_ret)
                ]
                self.assertEqual(len(matches), 1, f"{arch_name} syscall {nr} doit sauter vers EPERM")

            clone3_matches = [
                idx for idx, ins in enumerate(insns)
                if ins[0] == 0x15 and ins[3] == clone3_nr and insns[idx + 1 + ins[1]] == (0x06, 0, 0, enosys_ret)
            ]
            self.assertEqual(len(clone3_matches), 1, f"{arch_name} clone3 doit sauter vers ENOSYS")

            clone_matches = [idx for idx, ins in enumerate(insns) if ins[0] == 0x15 and ins[3] == clone_nr]
            self.assertEqual(len(clone_matches), 1)
            c_idx = clone_matches[0]
            self.assertEqual(insns[c_idx + 1], (0x20, 0, 0, 16))
            self.assertEqual(insns[c_idx + 2][0], 0x45)
            self.assertEqual(insns[c_idx + 2][3], clone_new_mask)

        bpf_x86 = self.worker_api._build_bwrap_seccomp_bpf("x86_64")
        self.assertEqual(self._eval_seccomp_bpf(bpf_x86, 0xC00000B7, 0), kill_ret)
        self.assertEqual(self._eval_seccomp_bpf(bpf_x86, 0xC000003E, 272), eperm_ret)
        self.assertEqual(self._eval_seccomp_bpf(bpf_x86, 0xC000003E, 435), enosys_ret)
        self.assertEqual(self._eval_seccomp_bpf(bpf_x86, 0xC000003E, 56, 0x10000000), eperm_ret)
        self.assertEqual(self._eval_seccomp_bpf(bpf_x86, 0xC000003E, 56, 0x00010000), allow_ret)
        self.assertEqual(self._eval_seccomp_bpf(bpf_x86, 0xC000003E, 0), allow_ret)

        self.assertIsNone(self.worker_api._build_bwrap_seccomp_bpf("riscv64"))
        with mock.patch.dict(os.environ, {"ECHO_BWRAP_SECCOMP": "0"}):
            self.assertIsNone(self.worker_api._build_bwrap_seccomp_bpf("x86_64"))

    def test_base_bwrap_cmd_uses_cgroup_try_and_seccomp_fd(self):
        cmd = self.worker_api._build_base_bwrap_cmd(
            safe_uid="u_sec",
            safe_cid="c_sec",
            sandbox_dir=self.sandbox_root,
            sandbox_tmp=os.path.join(self.sandbox_root, ".tmp"),
            seccomp_fd=99,
        )
        self.assertIn("--unshare-cgroup-try", cmd)
        self.assertNotIn("--unshare-cgroup", cmd)
        sec_idx = cmd.index("--seccomp")
        self.assertEqual(cmd[sec_idx:sec_idx + 2], ["--seccomp", "99"])

    def test_start_sandbox_job_seccomp_fd_nominal_and_errors(self):
        script_path = os.path.join(self.sandbox_root, "hello.py")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write("print('ok')\n")

        popen_calls: list[tuple[list[str], dict]] = []

        def fake_popen(cmd, **kwargs):
            popen_calls.append((list(cmd), dict(kwargs)))
            proc_mock = mock.Mock()
            proc_mock.pid = 8888
            proc_mock.stdout = io.StringIO("")
            proc_mock.stderr = io.StringIO("")
            proc_mock.poll.return_value = 0
            proc_mock.wait.return_value = 0
            return proc_mock

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        with (
            mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=77),
            mock.patch.object(self.worker_api.os, "close") as close_mock,
            mock.patch.object(mgr, "acquire", return_value=None),
            mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
            mock.patch.object(
                self.worker_api.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ),
            mock.patch.object(self.worker_api.subprocess, "Popen", side_effect=fake_popen),
        ):
            job, err = self.worker_api._start_sandbox_job(
                safe_uid="u_sec",
                safe_cid="c_sec",
                run_id="run_sec_ok",
                file_path="hello.py",
                dependencies=[],
                sandbox_dir=self.sandbox_root,
                files_dir=None,
                global_files_dir=None,
                deps_dir=None,
                timeout_sec=10,
                max_output_length=4096,
            )
            self.assertIsNone(err)
            self.assertIsNotNone(job)
            job["done_event"].wait(timeout=2.0)

        self.assertEqual(len(popen_calls), 1)
        cmd, kwargs = popen_calls[0]
        self.assertEqual(kwargs.get("pass_fds"), (77,))
        sec_idx = cmd.index("--seccomp")
        self.assertEqual(cmd[sec_idx:sec_idx + 2], ["--seccomp", "77"])
        close_mock.assert_any_call(77)

        # Erreur Popen -> fermeture garantie de seccomp_fd
        with (
            mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=77),
            mock.patch.object(self.worker_api.os, "close") as close_err_mock,
            mock.patch.object(mgr, "acquire", return_value=None),
            mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
            mock.patch.object(
                self.worker_api.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ),
            mock.patch.object(self.worker_api.subprocess, "Popen", side_effect=RuntimeError("popen boom")),
        ):
            with self.assertRaisesRegex(RuntimeError, "popen boom"):
                self.worker_api._start_sandbox_job(
                    safe_uid="u_sec",
                    safe_cid="c_sec",
                    run_id="run_sec_err",
                    file_path="hello.py",
                    dependencies=[],
                    sandbox_dir=self.sandbox_root,
                    files_dir=None,
                    global_files_dir=None,
                    deps_dir=None,
                    timeout_sec=10,
                    max_output_length=4096,
                )
        close_err_mock.assert_any_call(77)

        # Quota dépassé -> fermeture garantie de seccomp_fd
        with self.worker_api._JOBS_LOCK:
            for i in range(self.worker_api.MAX_CONCURRENT_JOBS_PER_CHAT):
                self.worker_api._JOBS_REGISTRY[f"u_sec:c_sec:busy_{i}"] = {"state": "running"}

        with (
            mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=77),
            mock.patch.object(self.worker_api.os, "close") as close_quota_mock,
            mock.patch.object(mgr, "acquire", return_value=None),
            mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
            mock.patch.object(
                self.worker_api.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ),
        ):
            job_q, err_q = self.worker_api._start_sandbox_job(
                safe_uid="u_sec",
                safe_cid="c_sec",
                run_id="run_sec_quota",
                file_path="hello.py",
                dependencies=[],
                sandbox_dir=self.sandbox_root,
                files_dir=None,
                global_files_dir=None,
                deps_dir=None,
                timeout_sec=10,
                max_output_length=4096,
            )
        self.assertIsNone(job_q)
        self.assertIsNotNone(err_q)
        self.assertIn("Quota", err_q["error"])
        close_quota_mock.assert_any_call(77)

    def test_terminal_session_start_seccomp_fd_nominal_and_error(self):
        fake_mods = self._make_fake_pty_modules()
        spawn_calls: list[tuple[list[str], dict]] = []

        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            spawn_calls.append((list(cmd), {"use_pty": use_pty, "slave_fd": slave_fd, "pass_fds": pass_fds}))
            return _FakePopen()

        def fake_which(bin_name):
            return f"/usr/bin/{bin_name}" if bin_name == "bwrap" else None

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        with (
            mock.patch.dict(sys.modules, fake_mods),
            mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=88),
            mock.patch.object(self.worker_api.os, "fork", create=True, return_value=1),
            mock.patch.object(self.worker_api.os, "O_NONBLOCK", 0x800, create=True),
            mock.patch.object(self.worker_api.os, "close") as close_mock,
            mock.patch.object(self.worker_api.shutil, "which", side_effect=fake_which),
            mock.patch.object(mgr, "acquire", return_value=None),
            mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn),
        ):
            sess = self.worker_api.TerminalSession(
                session_id="term_sec_ok",
                user_id="u_sec",
                chat_id="c_sec",
                sandbox_dir=self.sandbox_root,
                mode="local",
            )
            sess.terminate()

        self.assertEqual(len(spawn_calls), 1)
        cmd, info = spawn_calls[0]
        self.assertEqual(info["pass_fds"], (88,))
        sec_idx = cmd.index("--seccomp")
        self.assertEqual(cmd[sec_idx:sec_idx + 2], ["--seccomp", "88"])
        close_mock.assert_any_call(88)

        # Exception dans _spawn_session_process -> fermeture garantie de seccomp_fd
        def fake_spawn_fail(session_self, cmd, use_pty, slave_fd=None, env=None, pass_fds=()):
            raise RuntimeError("spawn fail")

        with (
            mock.patch.dict(sys.modules, fake_mods),
            mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=88),
            mock.patch.object(self.worker_api.os, "fork", create=True, return_value=1),
            mock.patch.object(self.worker_api.os, "O_NONBLOCK", 0x800, create=True),
            mock.patch.object(self.worker_api.os, "close") as close_err_mock,
            mock.patch.object(self.worker_api.shutil, "which", side_effect=fake_which),
            mock.patch.object(mgr, "acquire", return_value=None),
            mock.patch.object(self.worker_api.TerminalSession, "_spawn_session_process", new=fake_spawn_fail),
        ):
            with self.assertRaisesRegex(RuntimeError, "spawn fail"):
                self.worker_api.TerminalSession(
                    session_id="term_sec_err",
                    user_id="u_sec",
                    chat_id="c_sec",
                    sandbox_dir=self.sandbox_root,
                    mode="local",
                )
        close_err_mock.assert_any_call(88)

    def _make_fake_popen_recorder(self, popen_calls: list[tuple[list[str], dict]]):
        def fake_popen(cmd, **kwargs):
            popen_calls.append((list(cmd), dict(kwargs)))
            proc_mock = mock.Mock()
            proc_mock.pid = 8899
            proc_mock.stdout = io.StringIO("")
            proc_mock.stderr = io.StringIO("")
            proc_mock.poll.return_value = 0
            proc_mock.wait.return_value = 0
            return proc_mock
        return fake_popen

    def _cleanup_job(self, uid: str, cid: str, run_id: str) -> None:
        with self.worker_api._JOBS_LOCK:
            self.worker_api._JOBS_REGISTRY.pop(f"{uid}:{cid}:{run_id}", None)

    def test_start_sandbox_job_rejects_unsupported_ext_and_flag_dependencies(self):
        bad_path = os.path.join(self.sandbox_root, "bad.rb")
        with open(bad_path, "w", encoding="utf-8") as f:
            f.write("puts 'hi'\n")

        job, resp = self.worker_api._start_sandbox_job(
            safe_uid="u_ext",
            safe_cid="c_ext",
            run_id="run_bad_ext",
            file_path="bad.rb",
            dependencies=[],
            sandbox_dir=self.sandbox_root,
            files_dir=None,
            global_files_dir=None,
            deps_dir=None,
            timeout_sec=10,
            max_output_length=4096,
        )
        self.assertIsNone(job)
        self.assertEqual(resp["status"], "error")
        self.assertIn(".py, .js, .ts, .go et .sh", resp["error"])

        ok_go_path = os.path.join(self.sandbox_root, "ok.go")
        with open(ok_go_path, "w", encoding="utf-8") as f:
            f.write("package main\nfunc main() {}\n")

        run_calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            run_calls.append(list(cmd))
            return mock.Mock(returncode=0, stdout="", stderr="")

        deps_dir = os.path.join(self.sandbox_root, "_deps")
        with mock.patch.object(self.worker_api.subprocess, "run", side_effect=fake_run):
            job, resp = self.worker_api._start_sandbox_job(
                safe_uid="u_ext",
                safe_cid="c_ext",
                run_id="run_bad_flag",
                file_path="ok.go",
                dependencies=["-toolexec=/bin/sh"],
                sandbox_dir=self.sandbox_root,
                files_dir=None,
                global_files_dir=None,
                deps_dir=deps_dir,
                timeout_sec=10,
                max_output_length=4096,
            )

        self.assertIsNone(job)
        self.assertEqual(resp["status"], "error")
        self.assertEqual(resp["error_code"], "dependency_install_failed")
        self.assertEqual(len(run_calls), 1)
        self.assertEqual(run_calls[0][0], "gofmt")

    def test_start_sandbox_job_typescript_lint_deps_and_tsx_bwrap(self):
        ts_path = os.path.join(self.sandbox_root, "app.ts")
        with open(ts_path, "w", encoding="utf-8") as f:
            f.write("const x: number = 1; console.log(x);\n")

        deps_dir = os.path.join(self.sandbox_root, "_deps_ts")
        run_calls: list[tuple[list[str], dict]] = []
        popen_calls: list[tuple[list[str], dict]] = []

        def fake_run(cmd, **kwargs):
            run_calls.append((list(cmd), dict(kwargs)))
            return mock.Mock(returncode=0, stdout="", stderr="")

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        uid, cid, run_id = "u_ts", "c_ts", "run_ts_ok"
        try:
            with (
                mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=None),
                mock.patch.object(mgr, "acquire", return_value=None),
                mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
                mock.patch.object(self.worker_api.subprocess, "run", side_effect=fake_run),
                mock.patch.object(
                    self.worker_api.subprocess,
                    "Popen",
                    side_effect=self._make_fake_popen_recorder(popen_calls),
                ),
            ):
                job, err = self.worker_api._start_sandbox_job(
                    safe_uid=uid,
                    safe_cid=cid,
                    run_id=run_id,
                    file_path="app.ts",
                    dependencies=["zod"],
                    sandbox_dir=self.sandbox_root,
                    files_dir=None,
                    global_files_dir=None,
                    deps_dir=deps_dir,
                    timeout_sec=10,
                    max_output_length=4096,
                )
                self.assertIsNone(err)
                self.assertIsNotNone(job)
                job["done_event"].wait(timeout=2.0)
        finally:
            self._cleanup_job(uid, cid, run_id)

        self.assertEqual(len(run_calls), 2)
        lint_cmd, lint_kwargs = run_calls[0]
        install_cmd, _ = run_calls[1]
        self.assertEqual(
            lint_cmd,
            ["esbuild", "--loader:.ts=ts", "--log-level=error", os.path.abspath(ts_path)],
        )
        self.assertEqual(lint_kwargs.get("stdout"), self.worker_api.subprocess.DEVNULL)
        self.assertEqual(lint_kwargs.get("stderr"), self.worker_api.subprocess.PIPE)
        expected_node_deps = os.path.join(deps_dir, "node")
        self.assertEqual(
            install_cmd,
            ["npm", "install", "--no-audit", "--no-fund", "--prefix", expected_node_deps, "--", "zod"],
        )

        self.assertEqual(len(popen_calls), 1)
        launch_cmd, _ = popen_calls[0]
        self.assertIn("NODE_PATH", launch_cmd)
        node_path_idx = launch_cmd.index("NODE_PATH")
        self.assertEqual(launch_cmd[node_path_idx - 1], "--setenv")
        path_idx = launch_cmd.index("PATH")
        self.assertEqual(launch_cmd[path_idx - 1], "--setenv")
        self.assertIn(self.worker_api._SANDBOX_EXTRA_BINS, launch_cmd[path_idx + 1])
        self.assertEqual(launch_cmd[-2:], ["tsx", "/sandbox/app.ts"])

    def test_start_sandbox_job_golang_subdir_gomod_deps_and_bwrap(self):
        cli_dir = os.path.join(self.sandbox_root, "cli")
        os.makedirs(cli_dir, exist_ok=True)
        main_go = os.path.join(cli_dir, "main.go")
        abs_main_go = os.path.abspath(main_go)
        abs_cli_dir = os.path.dirname(abs_main_go)
        with open(main_go, "w", encoding="utf-8") as f:
            f.write("package main\nfunc main() {}\n")

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        deps_dir = os.path.join(self.sandbox_root, "_deps_go")

        def _invoke(run_id: str, dependencies: list[str], target_deps_dir: str | None):
            run_calls: list[tuple[list[str], dict]] = []
            popen_calls: list[tuple[list[str], dict]] = []

            def fake_run(cmd, **kwargs):
                run_calls.append((list(cmd), dict(kwargs)))
                return mock.Mock(returncode=0, stdout="", stderr="")

            uid, cid = "u_go", "c_go"
            try:
                with (
                    mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=None),
                    mock.patch.object(mgr, "acquire", return_value=None),
                    mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
                    mock.patch.object(self.worker_api.subprocess, "run", side_effect=fake_run),
                    mock.patch.object(
                        self.worker_api.subprocess,
                        "Popen",
                        side_effect=self._make_fake_popen_recorder(popen_calls),
                    ),
                ):
                    job, err = self.worker_api._start_sandbox_job(
                        safe_uid=uid,
                        safe_cid=cid,
                        run_id=run_id,
                        file_path="cli/main.go",
                        dependencies=dependencies,
                        sandbox_dir=self.sandbox_root,
                        files_dir=None,
                        global_files_dir=None,
                        deps_dir=target_deps_dir,
                        timeout_sec=10,
                        max_output_length=4096,
                    )
                    self.assertIsNone(err)
                    self.assertIsNotNone(job)
                    job["done_event"].wait(timeout=2.0)
            finally:
                self._cleanup_job(uid, cid, run_id)
            return run_calls, popen_calls

        # (a) Sans dependencies ni go.mod
        run_calls_a, popen_calls_a = _invoke("run_go_a", [], None)
        self.assertEqual(len(run_calls_a), 1)
        lint_cmd_a, lint_kwargs_a = run_calls_a[0]
        self.assertEqual(lint_cmd_a, ["gofmt", "-e", abs_main_go])
        self.assertEqual(lint_kwargs_a.get("stdout"), self.worker_api.subprocess.DEVNULL)
        self.assertEqual(popen_calls_a[0][0][-5:], ["go", "-C", "/sandbox/cli", "run", "./main.go"])

        # (b) Avec dependencies et deps_dir (pas de go.mod préexistant)
        dep_pkg = "github.com/fatih/color@v1.18.0"
        run_calls_b, _ = _invoke("run_go_b", [dep_pkg], deps_dir)
        self.assertEqual(len(run_calls_b), 3)
        init_cmd, init_kwargs = run_calls_b[1]
        get_cmd, get_kwargs = run_calls_b[2]
        self.assertEqual(init_cmd, ["go", "mod", "init", "sandbox"])
        self.assertEqual(get_cmd, ["go", "get", "--", dep_pkg])
        for kw in (init_kwargs, get_kwargs):
            self.assertEqual(kw.get("cwd"), abs_cli_dir)
            self.assertEqual(kw["env"].get("GOFLAGS"), "-modcacherw")
            self.assertEqual(kw["env"].get("GOTOOLCHAIN"), "local")

        # (c) Avec cli/go.mod présent et sans dependencies
        with open(os.path.join(cli_dir, "go.mod"), "w", encoding="utf-8") as f:
            f.write("module sandbox\n\ngo 1.27\n")
        _, popen_calls_c = _invoke("run_go_c", [], None)
        self.assertEqual(popen_calls_c[0][0][-6:], ["go", "-C", "/sandbox/cli", "run", "-mod=mod", "./main.go"])

    def test_interactive_bwrap_cmd_injects_go_env_and_extra_bins(self):
        deps_dir = os.path.join(self.sandbox_root, "_deps_pty")
        cmd = self.worker_api._build_interactive_bwrap_cmd(
            "u1",
            "c1",
            self.sandbox_root,
            deps_dir=deps_dir,
        )

        def _assert_setenv(key: str, value: str) -> None:
            for i in range(len(cmd) - 2):
                if cmd[i] == "--setenv" and cmd[i + 1] == key and cmd[i + 2] == value:
                    return
            self.fail(f"Paire --setenv {key} {value} introuvable dans {cmd}")

        _assert_setenv("GOPATH", "/.deps/go")
        _assert_setenv("GOMODCACHE", "/.deps/go/pkg/mod")
        _assert_setenv("GOCACHE", "/.deps/go/cache")
        _assert_setenv("GOTOOLCHAIN", "local")
        _assert_setenv("GOFLAGS", "-modcacherw")

        path_idx = next(i for i in range(len(cmd) - 2) if cmd[i] == "--setenv" and cmd[i + 1] == "PATH")
        path_val = cmd[path_idx + 2]
        self.assertIn("/.deps/go/bin", path_val)
        self.assertIn("/.deps/node/node_modules/.bin", path_val)

    def test_start_sandbox_job_golang_echomonitor_auto_gomod(self):
        mgr = self.worker_api.CHAT_PID_NS_MANAGER

        def _invoke(rel_path: str, run_id: str):
            run_calls: list[tuple[list[str], dict]] = []
            popen_calls: list[tuple[list[str], dict]] = []

            def fake_run(cmd, **kwargs):
                run_calls.append((list(cmd), dict(kwargs)))
                return mock.Mock(returncode=0, stdout="", stderr="")

            uid, cid = "u_go_mon", "c_go_mon"
            try:
                with (
                    mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=None),
                    mock.patch.object(mgr, "acquire", return_value=None),
                    mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
                    mock.patch.object(self.worker_api.subprocess, "run", side_effect=fake_run),
                    mock.patch.object(
                        self.worker_api.subprocess,
                        "Popen",
                        side_effect=self._make_fake_popen_recorder(popen_calls),
                    ),
                ):
                    job, err = self.worker_api._start_sandbox_job(
                        safe_uid=uid,
                        safe_cid=cid,
                        run_id=run_id,
                        file_path=rel_path,
                        dependencies=[],
                        sandbox_dir=self.sandbox_root,
                        files_dir=None,
                        global_files_dir=None,
                        deps_dir=None,
                        timeout_sec=10,
                        max_output_length=4096,
                    )
                    self.assertIsNone(err)
                    self.assertIsNotNone(job)
                    job["done_event"].wait(timeout=2.0)
            finally:
                self._cleanup_job(uid, cid, run_id)
            return run_calls, popen_calls

        # (a) Import réel sans go.mod -> création auto go.mod + -mod=mod
        dir_a = os.path.join(self.sandbox_root, "go_mon_a")
        os.makedirs(dir_a, exist_ok=True)
        with open(os.path.join(dir_a, "main.go"), "w", encoding="utf-8", newline="\n") as f:
            f.write('package main\n\nimport "echo/echomonitor"\n\nfunc main() { _ = echomonitor.GetAppPort() }\n')
        _, popen_a = _invoke("go_mon_a/main.go", "run_go_mon_a")
        mod_a = Path(dir_a) / "go.mod"
        self.assertTrue(mod_a.is_file())
        content_a = mod_a.read_text(encoding="utf-8")
        self.assertIn("go 1.26", content_a)
        self.assertIn("require echo/echomonitor v0.0.0", content_a)
        self.assertIn("replace echo/echomonitor => /echo_libs_sandbox/go/echomonitor", content_a)
        self.assertEqual(popen_a[0][0][-6:], ["go", "-C", "/sandbox/go_mon_a", "run", "-mod=mod", "./main.go"])

        # (b) go.mod existant sans replace -> complété sans écraser module myapp + idempotent
        dir_b = os.path.join(self.sandbox_root, "go_mon_b")
        os.makedirs(dir_b, exist_ok=True)
        with open(os.path.join(dir_b, "main.go"), "w", encoding="utf-8", newline="\n") as f:
            f.write('package main\n\nimport "echo/echomonitor"\n\nfunc main() { _ = echomonitor.GetAppUDS() }\n')
        mod_b = Path(dir_b) / "go.mod"
        mod_b.write_text("module myapp\n\ngo 1.26\n", encoding="utf-8")
        _invoke("go_mon_b/main.go", "run_go_mon_b1")
        _invoke("go_mon_b/main.go", "run_go_mon_b2")
        content_b = mod_b.read_text(encoding="utf-8")
        self.assertIn("module myapp", content_b)
        self.assertIn("require echo/echomonitor v0.0.0", content_b)
        self.assertEqual(content_b.count("replace echo/echomonitor"), 1)

        # (c) Import uniquement en commentaire -> aucun go.mod créé
        dir_c = os.path.join(self.sandbox_root, "go_mon_c")
        os.makedirs(dir_c, exist_ok=True)
        with open(os.path.join(dir_c, "main.go"), "w", encoding="utf-8", newline="\n") as f:
            f.write('package main\n// import "echo/echomonitor"\nfunc main() {}\n')
        _invoke("go_mon_c/main.go", "run_go_mon_c")
        self.assertFalse((Path(dir_c) / "go.mod").exists())

    def test_inspect_sandbox_script_detects_go_expose_app(self):
        mod_name = "echo_test_code_executor_tool"
        if mod_name in sys.modules:
            tool_mod = sys.modules[mod_name]
        else:
            libs_dir = str(REPO_ROOT / "14-owui-libs")
            added_path = libs_dir not in sys.path
            if added_path:
                sys.path.insert(0, libs_dir)
            wm_stub = types.ModuleType("echo_window_manager")
            wm_stub.get_window_manager = lambda: mock.MagicMock()
            events_stub = types.ModuleType("echo_events")
            events_stub.EchoEvents = lambda *a, **kw: types.SimpleNamespace(status=mock.AsyncMock())
            saved = sys.modules.get("echo_window_manager"), sys.modules.get("echo_events")
            sys.modules["echo_window_manager"] = wm_stub
            sys.modules["echo_events"] = events_stub
            try:
                spec = importlib.util.spec_from_file_location(
                    mod_name,
                    REPO_ROOT / "12-owui-tools" / "code_executor_tool.py",
                )
                assert spec and spec.loader
                tool_mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = tool_mod
                spec.loader.exec_module(tool_mod)
            finally:
                for name, orig in zip(("echo_window_manager", "echo_events"), saved):
                    if orig is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = orig
                if added_path and libs_dir in sys.path:
                    sys.path.remove(libs_dir)

        with tempfile.TemporaryDirectory(prefix="echo_inspect_go_") as tmpdir:
            (Path(tmpdir) / "expose.go").write_text(
                'package main\nimport "echo/echomonitor"\nfunc main() { echomonitor.ExposeApp() }\n',
                encoding="utf-8",
            )
            (Path(tmpdir) / "display.go").write_text(
                'package main\nimport "echo/echomonitor"\nfunc main() { echomonitor.Display("<p>ok</p>") }\n',
                encoding="utf-8",
            )
            (Path(tmpdir) / "commented.go").write_text(
                'package main\n// echomonitor.ExposeApp()\n/* echomonitor.ExposeApp() */\nfunc main() {}\n',
                encoding="utf-8",
            )
            with (
                mock.patch.object(tool_mod, "_get_sandbox_dir", return_value=tmpdir),
                mock.patch.object(tool_mod, "_resolve_sandbox_file_path", side_effect=lambda u, c, s, p: p),
            ):
                self.assertEqual(tool_mod._inspect_sandbox_script("u", "c", "expose.go"), (True, True))
                self.assertEqual(tool_mod._inspect_sandbox_script("u", "c", "display.go"), (True, False))
                self.assertEqual(tool_mod._inspect_sandbox_script("u", "c", "commented.go"), (False, False))

    def test_go_echomonitor_module_files_present_and_complete(self):
        mod_dir = REPO_ROOT / "21-docker-coding-worker" / "echo_libs_sandbox" / "go" / "echomonitor"
        go_mod = mod_dir / "go.mod"
        go_src = mod_dir / "echomonitor.go"
        self.assertTrue(go_mod.is_file())
        self.assertTrue(go_src.is_file())

        go_mod_text = go_mod.read_text(encoding="utf-8")
        self.assertIn("module echo/echomonitor", go_mod_text)
        self.assertIn("go 1.26", go_mod_text)

        go_src_text = go_src.read_text(encoding="utf-8")
        self.assertIn("package echomonitor", go_src_text)
        for signature in (
            "func Display(",
            "func ExposeApp(",
            "func GetAppUDS(",
            "func GetAppPort(",
            "func WaitUntilClosed(",
            "func IsWindowClosed(",
            "func SendIPCFrame(",
        ):
            self.assertIn(signature, go_src_text)

    def test_start_sandbox_job_shell_inherits_pythonpath_and_nodepath(self):
        sh_path = os.path.join(self.sandbox_root, "run.sh")
        with open(sh_path, "w", encoding="utf-8") as f:
            f.write("echo ok\n")

        deps_dir = os.path.join(self.sandbox_root, "_deps_sh")
        run_calls: list[tuple[list[str], dict]] = []
        popen_calls: list[tuple[list[str], dict]] = []

        def fake_run(cmd, **kwargs):
            run_calls.append((list(cmd), dict(kwargs)))
            return mock.Mock(returncode=0, stdout="", stderr="")

        mgr = self.worker_api.CHAT_PID_NS_MANAGER
        uid, cid, run_id = "u_sh", "c_sh", "run_sh_ok"
        try:
            with (
                mock.patch.object(self.worker_api, "_open_bwrap_seccomp_fd", return_value=None),
                mock.patch.object(mgr, "acquire", return_value=None),
                mock.patch.object(self.worker_api.shutil, "which", return_value="/usr/bin/bwrap"),
                mock.patch.object(self.worker_api.subprocess, "run", side_effect=fake_run),
                mock.patch.object(
                    self.worker_api.subprocess,
                    "Popen",
                    side_effect=self._make_fake_popen_recorder(popen_calls),
                ),
            ):
                job, err = self.worker_api._start_sandbox_job(
                    safe_uid=uid,
                    safe_cid=cid,
                    run_id=run_id,
                    file_path="run.sh",
                    dependencies=[],
                    sandbox_dir=self.sandbox_root,
                    files_dir=None,
                    global_files_dir=None,
                    deps_dir=deps_dir,
                    timeout_sec=10,
                    max_output_length=4096,
                )
                self.assertIsNone(err)
                self.assertIsNotNone(job)
                job["done_event"].wait(timeout=2.0)
        finally:
            self._cleanup_job(uid, cid, run_id)

        self.assertEqual(len(run_calls), 1)
        lint_cmd, _ = run_calls[0]
        self.assertEqual(lint_cmd, ["/bin/bash", "-n", os.path.abspath(sh_path)])

        self.assertEqual(len(popen_calls), 1)
        launch_cmd, _ = popen_calls[0]
        py_idx = launch_cmd.index("PYTHONPATH")
        self.assertEqual(launch_cmd[py_idx - 1], "--setenv")
        py_val = launch_cmd[py_idx + 1]
        self.assertIn("/echo_libs_sandbox", py_val)
        self.assertIn("/.deps/python", py_val)

        node_idx = launch_cmd.index("NODE_PATH")
        self.assertEqual(launch_cmd[node_idx - 1], "--setenv")
        node_val = launch_cmd[node_idx + 1]
        self.assertIn("/echo_libs_sandbox", node_val)
        self.assertIn("/.deps/node/node_modules", node_val)
        self.assertEqual(launch_cmd[-2:], ["/bin/bash", "/sandbox/run.sh"])

    def test_canvas_ready_timeout_ssot_and_wait_ready_default(self):
        import echo_constants

        self.assertEqual(echo_constants.ECHO_CANVAS_READY_TIMEOUT_SEC, 15.0)
        self.assertEqual(self.worker_api.ECHO_CANVAS_READY_TIMEOUT_SEC, 15.0)

        uid, cid, run_id = "u_wr", "c_wr", "run_wr_1"
        spy_event = mock.Mock()
        spy_event.wait.return_value = False
        fake_hub = mock.Mock()
        fake_hub.ready_or_display_event = spy_event
        fake_hub.get_frames_list.return_value = []
        fake_job = {
            "user_id": uid,
            "chat_id": cid,
            "state": "running",
            "exit_code": None,
            "lock": threading.Lock(),
            "canvas_hub": fake_hub,
        }

        client = self.worker_api.app.test_client()
        try:
            with self.worker_api._JOBS_LOCK:
                self.worker_api._JOBS_REGISTRY[f"{uid}:{cid}:{run_id}"] = fake_job

            cases = [
                (f"/wait_ready?user_id={uid}&chat_id={cid}&run_id={run_id}", 15.0),
                (f"/wait_ready?user_id={uid}&chat_id={cid}&run_id={run_id}&timeout=invalide", 15.0),
                (f"/wait_ready?user_id={uid}&chat_id={cid}&run_id={run_id}&timeout=3.0", 3.0),
            ]
            for url, expected_timeout in cases:
                spy_event.wait.reset_mock()
                resp = client.get(url)
                self.assertEqual(resp.status_code, 200)
                spy_event.wait.assert_called_once_with(timeout=expected_timeout)
        finally:
            self._cleanup_job(uid, cid, run_id)


if __name__ == "__main__":
    unittest.main()
