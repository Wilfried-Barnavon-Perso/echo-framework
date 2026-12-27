# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires : codec SSOT echo_terminal_codec, propagation Vault shell et worker_api."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
CLIENT_WORKER_DIR = REPO_ROOT / "28-docker-client"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_constants  # noqa: E402
import echo_crypto  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_terminals  # noqa: E402
from echo_db_schema import DB_KIND_IDENTITY, DB_KIND_SESSION, ensure_db  # noqa: E402
from echo_state_manager import EchoStateManager, SAFE_PUBLIC_VAULT_FIELD_IDS  # noqa: E402
from echo_terminal_codec import (  # noqa: E402
    build_exec_payload,
    clean_exec_output,
    detect_shell_profile,
    looks_like_prompt_tail,
    normalize_pty_input,
    normalize_shell_profile,
    strip_exec_sentinels,
)

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_client_worker_api():
    """Charge 28-docker-client/worker_api.py dans un module isolé."""
    mod_name = "echo_test_codec_client_worker_api"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, CLIENT_WORKER_DIR / "worker_api.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


class _FakePtyStdin:
    """Stub stdin capturant les octets écrits et déclenchant un callback optionnel."""

    def __init__(self, on_write=None) -> None:
        self._on_write = on_write
        self.written: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written.append(data)
        if self._on_write is not None:
            self._on_write(data)
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakePtyStdout:
    """Stub stdout alimenté par un buffer pipe asynchrone."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._chunks: list[bytes] = []
        self._closed = False

    def push(self, data: bytes) -> None:
        with self._cond:
            self._chunks.append(data)
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def read(self, _n: int = 4096) -> bytes:
        with self._cond:
            while not self._chunks and not self._closed:
                self._cond.wait(timeout=0.05)
            if self._chunks:
                return self._chunks.pop(0)
            return b""


class _FakePtyPopen:
    """Simule un processus PTY (stdin/stdout) pour TerminalSession."""

    def __init__(self, on_input=None, initial_bytes: bytes = b"") -> None:
        self.pid = 42424
        self.stdout = _FakePtyStdout()
        self.stdin = _FakePtyStdin(on_write=lambda b: on_input(b, self) if on_input else None)
        self._rc = None
        if initial_bytes:
            self.stdout.push(initial_bytes)

    def emit_output(self, data: bytes) -> None:
        self.stdout.push(data)

    def poll(self):
        return self._rc

    def terminate_proc(self, rc: int = 0) -> None:
        self._rc = rc
        self.stdout.close()


class TestEchoTerminalCodecUnit(unittest.TestCase):
    """Tests unitaires purs de echo_terminal_codec.py."""

    def test_normalize_pty_input(self) -> None:
        self.assertEqual(normalize_pty_input("ls -la"), "ls -la\r")
        self.assertEqual(normalize_pty_input("ls -la\n"), "ls -la\r")
        self.assertEqual(normalize_pty_input("ls -la\r\n"), "ls -la\r")
        self.assertEqual(normalize_pty_input("ls -la\r"), "ls -la\r")
        self.assertEqual(normalize_pty_input("ls -la\n", append_newline=False), "ls -la\n")
        self.assertEqual(normalize_pty_input("ls -la\r\n", eol="\n"), "ls -la\n")

    def test_normalize_shell_profile(self) -> None:
        self.assertEqual(normalize_shell_profile(" CMD "), "cmd")
        self.assertEqual(normalize_shell_profile("AUTO", allow_auto=True), "auto")
        self.assertEqual(normalize_shell_profile("auto", allow_auto=False), "posix")
        self.assertEqual(normalize_shell_profile("auto", allow_auto=False, default=""), "")
        self.assertEqual(normalize_shell_profile("unknown", allow_auto=False), "posix")

    def test_detect_shell_profile(self) -> None:
        cmd_banner = (
            "Microsoft Windows [Version 10.0.26100.9711]\r\n"
            "(c) Microsoft Corporation.\r\n\r\n"
            "wilfr@WILZIC11 C:\\Users\\wilfr>"
        )
        self.assertEqual(detect_shell_profile(cmd_banner), "cmd")

        ps_banner = "Windows PowerShell\r\nCopyright (C) Microsoft.\r\n\r\nPS C:\\Users\\wilfr> "
        self.assertEqual(detect_shell_profile(ps_banner), "powershell")

        posix_banner = "Welcome to Ubuntu 24.04.1 LTS (GNU/Linux)\r\n\r\nubuntu@srv:~$ "
        self.assertEqual(detect_shell_profile(posix_banner), "posix")
        self.assertEqual(detect_shell_profile("root@srv:/etc# "), "posix")

        self.assertEqual(detect_shell_profile("Router>"), "raw")
        self.assertEqual(detect_shell_profile("Switch#"), "raw")
        self.assertEqual(detect_shell_profile(""), "posix")
        self.assertEqual(detect_shell_profile("\x1b[2J\x1b[H"), "posix")

    def test_build_and_clean_posix(self) -> None:
        tok = "a1b2c3d4"
        payload, marker_re = build_exec_payload("echo hello", tok, "posix")
        self.assertIsNotNone(marker_re)
        assert marker_re is not None
        self.assertIn("__echo_rc=$?", payload)
        self.assertTrue(payload.endswith("\r"))

        raw = (
            "ubuntu@srv:~$ {\r\n"
            "> echo hello\r\n"
            "> }; __echo_rc=$?; printf '\\033]777;echo_done;a1b2c3d4;%d\\007' $__echo_rc\r\n"
            "hello\r\n"
            "\x1b]777;echo_done;a1b2c3d4;0\x07"
        )
        m = marker_re.search(raw)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(clean_exec_output(raw, m.start(), "echo hello", tok, "posix"), "hello")

    def test_build_and_clean_cmd_errorlevel_not_matched_in_echo(self) -> None:
        tok = "cmd9988"
        payload, marker_re = build_exec_payload("ver", tok, "cmd")
        self.assertIsNotNone(marker_re)
        assert marker_re is not None
        self.assertEqual(payload, "ver\recho __ECHO_DONE_cmd9988_%ERRORLEVEL%__\r")

        # L'écho de la commande contenant %ERRORLEVEL% ne doit pas matcher marker_re
        echo_only = (
            "C:\\Users\\wilfr>ver\r\n"
            "Microsoft Windows [Version 10.0.26100.9711]\r\n"
            "C:\\Users\\wilfr>echo __ECHO_DONE_cmd9988_%ERRORLEVEL%__\r\n"
        )
        self.assertIsNone(marker_re.search(echo_only))

        full_0 = echo_only + "__ECHO_DONE_cmd9988_0__\r\nC:\\Users\\wilfr>"
        m0 = marker_re.search(full_0)
        self.assertIsNotNone(m0)
        assert m0 is not None
        self.assertEqual(m0.group(1), "0")
        self.assertEqual(
            clean_exec_output(full_0, m0.start(), "ver", tok, "cmd"),
            "Microsoft Windows [Version 10.0.26100.9711]",
        )

        full_1 = (
            "C:\\Users\\wilfr>badcmd\r\n"
            "'badcmd' is not recognized\r\n"
            "C:\\Users\\wilfr>echo __ECHO_DONE_cmd9988_%ERRORLEVEL%__\r\n"
            "__ECHO_DONE_cmd9988_1__\r\n"
        )
        m1 = marker_re.search(full_1)
        self.assertIsNotNone(m1)
        assert m1 is not None
        self.assertEqual(m1.group(1), "1")
        self.assertEqual(
            clean_exec_output(full_1, m1.start(), "badcmd", tok, "cmd"),
            "'badcmd' is not recognized",
        )

    def test_clean_cmd_output_conpty_and_glued_prompts(self) -> None:
        tok = "cpty1234"
        _, marker_re = build_exec_payload("hostname", tok, "cmd")
        assert marker_re is not None

        # 1. ConPTY mono-ligne : \r\x1b[6;1H suivi du prompt + sentinelle
        raw_conpty = (
            "wilfr@WILZIC11 C:\\Users\\wilfr>hostname\r\n"
            "WilZic11\r\x1b[6;1Hwilfr@WILZIC11 C:\\Users\\wilfr>echo __ECHO_DONE_cpty1234_%ERRORLEVEL%__\r\n"
            "__ECHO_DONE_cpty1234_0__\r\n"
            "wilfr@WILZIC11 C:\\Users\\wilfr>"
        )
        m_conpty = marker_re.search(raw_conpty)
        self.assertIsNotNone(m_conpty)
        assert m_conpty is not None
        self.assertEqual(
            clean_exec_output(raw_conpty, m_conpty.start(), "hostname", tok, "cmd"),
            "WilZic11",
        )

        # 2. Mono-ligne collée avec espace devant le prompt + sentinelle (sans saut de ligne)
        raw_glued = (
            "wilfr@WILZIC11 C:\\Users\\wilfr>hostname\r\n"
            "WilZic11 wilfr@WILZIC11 C:\\Users\\wilfr>echo __ECHO_DONE_cpty1234_%ERRORLEVEL%__\r\n"
            "__ECHO_DONE_cpty1234_0__"
        )
        m_glued = marker_re.search(raw_glued)
        self.assertIsNotNone(m_glued)
        assert m_glued is not None
        self.assertEqual(
            clean_exec_output(raw_glued, m_glued.start(), "hostname", tok, "cmd"),
            "WilZic11",
        )

        # 3. Sortie multi-lignes avec dernière ligne collée au prompt Windows
        _, dir_re = build_exec_payload("dir Contacts", "dir5678", "cmd")
        assert dir_re is not None
        raw_dir = (
            "wilfr@WILZIC11 C:\\Users\\wilfr>dir Contacts\r\n"
            " Répertoire de C:\\Users\\wilfr\\Contacts\r\n"
            "               0 fichier(s)                0 octets\r\n"
            "               2 Rép(s)  120 000 000 000 octets libres wilfr@WILZIC11 C:\\Users\\wilfr>echo __ECHO_DONE_dir5678_%ERRORLEVEL%__\r\n"
            "__ECHO_DONE_dir5678_0__\r\n"
        )
        m_dir = dir_re.search(raw_dir)
        self.assertIsNotNone(m_dir)
        assert m_dir is not None
        cleaned_dir = clean_exec_output(raw_dir, m_dir.start(), "dir Contacts", "dir5678", "cmd")
        self.assertIn("Répertoire de C:\\Users\\wilfr\\Contacts", cleaned_dir)
        self.assertIn("2 Rép(s)  120 000 000 000 octets libres", cleaned_dir)
        self.assertNotIn("wilfr@WILZIC11", cleaned_dir)

        # 4. Titre OSC ConPTY (conhost.exe - echo __ECHO_DONE_..._0__) ignoré par marker_re et purgé
        raw_osc_title = (
            "wilfr@WILZIC11 C:\\Users\\wilfr>dir Contacts\r\n"
            " Répertoire de C:\\Users\\wilfr\\Contacts\r\n"
            "               2 Rép(s)  90 020 929 536 octets libres\r\n"
            "wilfr@WILZIC11 C:\\Users\\wilfr>echo __ECHO_DONE_dir5678_%ERRORLEVEL%__\r\n"
            "\x1b]0;Administrateur : C:\\WINDOWS\\system32\\conhost.exe - echo __ECHO_DONE_dir5678_0__\x07"
            "__ECHO_DONE_dir5678_0__\r\n"
        )
        m_osc = dir_re.search(raw_osc_title)
        self.assertIsNotNone(m_osc)
        assert m_osc is not None
        self.assertGreater(m_osc.start(), raw_osc_title.index("\x07"))
        cleaned_osc = clean_exec_output(
            raw_osc_title, m_osc.start(), "dir Contacts", "dir5678", "cmd"
        )
        self.assertNotIn("conhost.exe", cleaned_osc)
        self.assertIn("2 Rép(s)  90 020 929 536 octets libres", cleaned_osc)
        # Vérifie aussi qu'un OSC tronqué est nettoyé par strip_ansi_and_cr
        from echo_terminal_codec import strip_ansi_and_cr

        self.assertEqual(
            strip_ansi_and_cr("ok\x1b]0;Administrateur : C:\\WINDOWS\\system32\\conhost.exe"),
            "ok",
        )

    def test_build_and_clean_powershell(self) -> None:
        tok = "ps1234"
        payload, marker_re = build_exec_payload("Write-Output 'ok'", tok, "powershell")
        self.assertIsNotNone(marker_re)
        assert marker_re is not None
        self.assertIn("$LASTEXITCODE", payload)

        raw = (
            "PS C:\\Users\\wilfr> $__echo_ec = 0; $global:LASTEXITCODE = 0\r\n"
            "PS C:\\Users\\wilfr> Write-Output 'ok'\r\n"
            "ok\r\n"
            "PS C:\\Users\\wilfr> if ($LASTEXITCODE -is [int] ...\r\n"
            "\x1b]777;echo_done;ps1234;0\x07\r\n"
        )
        m = marker_re.search(raw)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(
            clean_exec_output(raw, m.start(), "Write-Output 'ok'", tok, "powershell"),
            "ok",
        )

    def test_raw_mode_and_looks_like_prompt_tail(self) -> None:
        payload, marker_re = build_exec_payload("show version", "raw1", "raw")
        self.assertEqual(payload, "show version\r")
        self.assertIsNone(marker_re)

        raw = "Router>show version\r\nCisco IOS Software, Version 15.2\r\nRouter>"
        self.assertTrue(looks_like_prompt_tail(raw))
        cleaned = clean_exec_output(raw, None, "show version", "raw1", "raw")
        self.assertEqual(cleaned, "Cisco IOS Software, Version 15.2")

        self.assertTrue(looks_like_prompt_tail("ubuntu@srv:~$ "))
        self.assertTrue(looks_like_prompt_tail("PS C:\\Users\\wilfr> "))
        self.assertTrue(looks_like_prompt_tail("C:\\Users\\wilfr>"))
        self.assertFalse(looks_like_prompt_tail("line without prompt"))
        self.assertFalse(looks_like_prompt_tail("<html>"))

    def test_strip_exec_sentinels_all_profiles(self) -> None:
        """Purge agnostique de profil des sentinelles exec internes sans altérer les vraies sorties."""
        self.assertEqual(strip_exec_sentinels(""), "")

        ps_text = "\n".join(
            [
                "$__echo_ec = 0; $global:LASTEXITCODE = 0",
                "PS C:\\WINDOWS\\system32> $__echo_ec = 0; $global:LASTEXITCODE = 0",
                "ok_win_pty",
                (
                    "PS C:\\WINDOWS\\system32> if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) "
                    "{ $__echo_ec = $LASTEXITCODE } else { $__echo_ec = 0 }; "
                    '[Console]::Out.Write("`n$([char]27)]777;echo_done;abcd1234;$__echo_ec$([char]7)`n")'
                ),
                "echo_done;abcd1234;0 echo_done;abcd1234;$__echo_ec",
                "PS C:\\WINDOWS\\system32>",
            ]
        )
        ps_clean = strip_exec_sentinels(ps_text)
        self.assertEqual(ps_clean, "ok_win_pty\nPS C:\\WINDOWS\\system32>")
        self.assertNotIn("echo_done", ps_clean)
        self.assertNotIn("$__echo_ec", ps_clean)

        # Sortie utile collée avant la sentinelle PS
        self.assertEqual(
            strip_exec_sentinels("ok_win_pty PS C:\\> echo_done;abcd1234;0"),
            "ok_win_pty",
        )

        # Texte utilisateur légitime contenant echo_done; sans token hex8 ni 777; : préservé
        self.assertEqual(
            strip_exec_sentinels("log: echo_done;custom"),
            "log: echo_done;custom",
        )

        # Profil POSIX
        posix_text = (
            "hello posix\n"
            "}; __echo_rc=$?; printf '\\033]777;echo_done;abcd1234;%d\\007' $__echo_rc\n"
            "after posix"
        )
        self.assertEqual(strip_exec_sentinels(posix_text), "hello posix\nafter posix")

        # Profil CMD
        cmd_text = "\n".join(
            [
                "hello cmd",
                "C:\\>echo __ECHO_DONE_abcd1234_%ERRORLEVEL%__",
                "call echo __ECHO_DONE_abcd1234_%ERRORLEVEL%__",
                "__ECHO_DONE_abcd1234_0__",
                "after cmd",
            ]
        )
        self.assertEqual(strip_exec_sentinels(cmd_text), "hello cmd\nafter cmd")


class TestVaultAndTerminalsShellPropagation(unittest.TestCase):
    """Vérifie l'exposition et la propagation du champ 'shell' dans le Vault et echo_terminals."""

    def setUp(self) -> None:
        self._tmpdir_obj = tempfile.TemporaryDirectory()
        self.users_root = self._tmpdir_obj.name
        self._old_key = os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
        os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = "test-vault-master-key-32-bytes-ok!"
        echo_crypto._SCOPED_KEY_CACHE.clear()
        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        echo_crypto._SCOPED_KEY_CACHE.clear()
        if self._old_key is None:
            os.environ.pop("ECHO_VAULT_ENCRYPTION_KEY", None)
        else:
            os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = self._old_key
        self._tmpdir_obj.cleanup()

    def test_safe_public_vault_field_ids_and_propagation(self) -> None:
        self.assertIn("shell", SAFE_PUBLIC_VAULT_FIELD_IDS)

        uid = "u_shell_1"
        cid = "c_shell_1"
        ensure_db(echo_paths.get_echo_identity_db_path(uid), DB_KIND_IDENTITY)
        ensure_db(echo_paths.get_echo_session_path(uid, cid, "db"), DB_KIND_SESSION)

        mgr = EchoStateManager(user_id=uid, chat_id=cid)
        mgr.save_vault_credential(
            "ssh",
            "win-cmd",
            json.dumps(
                {
                    "host": "192.168.1.50",
                    "port": 22,
                    "user": "wilfr",
                    "password": "secret",
                    "shell": "cmd",
                }
            ),
            raise_on_error=True,
        )

        targets = echo_terminals.list_user_ssh_vault_targets_sync(uid)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["account_id"], "win-cmd")
        self.assertEqual(targets[0]["shell"], "cmd")

        captured_payloads = []

        class _FakeResp:
            status_code = 200

            def json(self):
                return {
                    "status": "success",
                    "session": {
                        "id": "ssht_abc123",
                        "user_id": uid,
                        "chat_id": cid,
                        "mode": "ssh",
                        "name": "win-cmd",
                        "account_id": "win-cmd",
                        "target": "wilfr@192.168.1.50:22",
                        "shell_profile": "cmd",
                        "alive": True,
                    },
                }

        class _FakeClient:
            async def post(self, url, json=None, headers=None, timeout=None):
                captured_payloads.append((url, json))
                return _FakeResp()

        with mock.patch.object(echo_terminals, "get_internal_http_client", return_value=_FakeClient()):
            res = asyncio.run(
                echo_terminals.worker_open_terminal(
                    uid, cid, mode="ssh", account_id="win-cmd"
                )
            )
        self.assertEqual(res["status"], "success")
        self.assertEqual(len(captured_payloads), 1)
        self.assertEqual(captured_payloads[0][1]["ssh_config"]["shell"], "cmd")


class TestClientWorkerTerminalCodecIntegration(unittest.TestCase):
    """Vérifie le câblage de echo_terminal_codec dans 28-docker-client/worker_api.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client_worker = _load_client_worker_api()
        cls.flask_client = cls.client_worker.app.test_client()

    def setUp(self) -> None:
        self._created_sids: list[str] = []

    def tearDown(self) -> None:
        for sid in self._created_sids:
            try:
                self.client_worker.TERMINAL_MANAGER.close_session(sid)
            except Exception:
                pass

    def test_post_terminal_input_sends_cr_on_pty(self) -> None:
        popens: list[_FakePtyPopen] = []

        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None):
            if session_self.master_fd is not None:
                try:
                    os.close(session_self.master_fd)
                except OSError:
                    pass
                session_self.master_fd = None
            session_self.is_pty = True
            p = _FakePtyPopen(initial_bytes=b"ubuntu@srv:~$ ")
            popens.append(p)
            return p

        with mock.patch.object(
            self.client_worker.TerminalSession, "_spawn_session_process", new=fake_spawn
        ):
            r = self.flask_client.post(
                "/api/terminals",
                json={
                    "user_id": "u_pty",
                    "chat_id": "c_pty",
                    "mode": "ssh",
                    "account_id": "box1",
                    "ssh_config": {
                        "host": "10.0.0.1",
                        "port": 22,
                        "user": "ubuntu",
                        "password": "pw",
                    },
                },
            )
            self.assertEqual(r.status_code, 200)
            sid = r.get_json()["id"]
            self._created_sids.append(sid)

            resp = self.flask_client.post(
                f"/api/terminals/{sid}/input",
                json={"input": "whoami\n", "append_newline": True, "wait_ms": 10},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(popens[0].stdin.written[-1], b"whoami\r")

    def test_exec_cmd_and_raw_profiles(self) -> None:
        def fake_spawn(session_self, cmd, use_pty, slave_fd=None, env=None):
            if session_self.master_fd is not None:
                try:
                    os.close(session_self.master_fd)
                except OSError:
                    pass
                session_self.master_fd = None
            session_self.is_pty = True
            shell_cfg = session_self.ssh_config.get("shell")
            if shell_cfg == "raw":
                init_b = b"Router>"

                def on_in(data: bytes, popen: _FakePtyPopen) -> None:
                    txt = data.decode("utf-8", errors="replace")
                    if "show version" in txt:
                        popen.emit_output(
                            b"Router>show version\r\nIOS 15.2\r\nRouter>"
                        )
                    elif "long_silent" in txt:
                        popen.emit_output(b"Router>long_silent\r\npartial output")

                return _FakePtyPopen(on_input=on_in, initial_bytes=init_b)

            init_b = b"Microsoft Windows [Version 10.0.26100.9711]\r\nC:\\Users\\wilfr>"

            def on_cmd_in(data: bytes, popen: _FakePtyPopen) -> None:
                txt = data.decode("utf-8", errors="replace")
                m_tok = re.search(r"__ECHO_DONE_([0-9a-f]+)_%ERRORLEVEL%__", txt)
                if m_tok:
                    tok = m_tok.group(1)
                    popen.emit_output(
                        (
                            f"C:\\Users\\wilfr>ver\r\n"
                            f"Windows 11 Pro\r\n"
                            f"C:\\Users\\wilfr>echo __ECHO_DONE_{tok}_%ERRORLEVEL%__\r\n"
                            f"__ECHO_DONE_{tok}_0__\r\n"
                            f"C:\\Users\\wilfr>"
                        ).encode("utf-8")
                    )

            return _FakePtyPopen(on_input=on_cmd_in, initial_bytes=init_b)

        with mock.patch.object(
            self.client_worker.TerminalSession, "_spawn_session_process", new=fake_spawn
        ):
            # 1. Auto-détection CMD
            r_cmd = self.flask_client.post(
                "/api/terminals",
                json={
                    "user_id": "u_exec",
                    "chat_id": "c_exec",
                    "mode": "ssh",
                    "account_id": "win-auto",
                    "ssh_config": {
                        "host": "10.0.0.2",
                        "port": 22,
                        "user": "wilfr",
                        "password": "pw",
                        "shell": "auto",
                    },
                },
            )
            self.assertEqual(r_cmd.status_code, 200)
            sid_cmd = r_cmd.get_json()["id"]
            self._created_sids.append(sid_cmd)

            # 2. Profil explicite raw
            r_raw = self.flask_client.post(
                "/api/terminals",
                json={
                    "user_id": "u_exec",
                    "chat_id": "c_exec",
                    "mode": "ssh",
                    "account_id": "cisco-raw",
                    "ssh_config": {
                        "host": "10.0.0.3",
                        "port": 22,
                        "user": "admin",
                        "password": "pw",
                        "shell": "raw",
                    },
                },
            )
            self.assertEqual(r_raw.status_code, 200)
            sid_raw = r_raw.get_json()["id"]
            self._created_sids.append(sid_raw)

            async def _run_execs():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.client_worker.asgi_app),
                    base_url="http://test",
                ) as ac:
                    res_cmd = await ac.post(
                        f"/api/terminals/{sid_cmd}/exec",
                        json={"command": "ver", "timeout": 5},
                    )
                    res_raw_done = await ac.post(
                        f"/api/terminals/{sid_raw}/exec",
                        json={"command": "show version", "timeout": 5},
                    )
                    res_raw_quiet = await ac.post(
                        f"/api/terminals/{sid_raw}/exec",
                        json={"command": "long_silent", "timeout": 3},
                    )
                    return res_cmd.json(), res_raw_done.json(), res_raw_quiet.json()

            j_cmd, j_raw_done, j_raw_quiet = asyncio.run(_run_execs())
            self.assertEqual(j_cmd["status"], "success")
            self.assertEqual(j_cmd["exit_code"], 0)
            self.assertEqual(j_cmd["shell_profile"], "cmd")
            self.assertEqual(j_cmd["output"], "Windows 11 Pro")

            self.assertEqual(j_raw_done["status"], "success")
            self.assertIsNone(j_raw_done["exit_code"])
            self.assertFalse(j_raw_done["still_running"])
            self.assertEqual(j_raw_done["shell_profile"], "raw")
            self.assertEqual(j_raw_done["output"], "IOS 15.2")

            self.assertEqual(j_raw_quiet["status"], "success")
            self.assertIsNone(j_raw_quiet["exit_code"])
            self.assertTrue(j_raw_quiet["still_running"])
            self.assertEqual(j_raw_quiet["shell_profile"], "raw")
            self.assertIn("partial output", j_raw_quiet["output"])

    def test_api_ssh_probe_detects_and_returns_shell(self) -> None:
        class _FakeProbeStdout:
            def __init__(self, banner: bytes) -> None:
                self._banner = banner

            async def read(self, _n: int = 4096) -> bytes:
                return self._banner

        class _FakeProbeProc:
            def __init__(self, banner: bytes) -> None:
                self.exit_status = None
                self.stdout = _FakeProbeStdout(banner)

            async def close(self) -> None:
                return None

        class _FakeConn:
            def __init__(self, banner: bytes) -> None:
                self._banner = banner

            async def start_sftp_client(self):
                raise RuntimeError("sftp disabled")

            async def create_process(self, term_type: str = "xterm"):
                return _FakeProbeProc(self._banner)

            def close(self) -> None:
                return None

            async def wait_closed(self) -> None:
                return None

        fake_asyncssh = types.SimpleNamespace(
            connect=mock.AsyncMock(
                side_effect=[
                    _FakeConn(b"Windows PowerShell\r\nPS C:\\Users\\wilfr> "),
                    _FakeConn(b""),
                ]
            ),
            PermissionDenied=type("PermissionDenied", (Exception,), {}),
            Error=type("Error", (Exception,), {}),
        )

        async def _run_probes():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.client_worker.asgi_app),
                base_url="http://test",
            ) as ac:
                r_auto = await ac.post(
                    "/api/ssh/probe",
                    json={
                        "ssh_config": {
                            "host": "10.0.0.4",
                            "port": 22,
                            "user": "wilfr",
                            "password": "pw",
                            "shell": "auto",
                        }
                    },
                )
                r_forced = await ac.post(
                    "/api/ssh/probe",
                    json={
                        "ssh_config": {
                            "host": "10.0.0.4",
                            "port": 22,
                            "user": "wilfr",
                            "password": "pw",
                            "shell": "cmd",
                        }
                    },
                )
                return r_auto.json(), r_forced.json()

        with mock.patch.object(self.client_worker, "asyncssh", fake_asyncssh):
            p_auto, p_forced = asyncio.run(_run_probes())

        self.assertTrue(p_auto["ssh"])
        self.assertEqual(p_auto["shell"], "powershell")
        self.assertTrue(p_forced["ssh"])
        self.assertEqual(p_forced["shell"], "cmd")


if __name__ == "__main__":
    unittest.main()
