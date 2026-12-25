# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
VERSION : 6.65.1.1
Tests anti-régression PRA : chiffrement EBKP1, backup maintenance,
upload/restauration admin et labels BunkerWeb streaming/upload.
"""

from __future__ import annotations

from contextlib import closing
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import types
import unittest
from unittest import mock

import yaml

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
OWUI_LIBS_DIR = REPO_ROOT / "14-owui-libs"
ADMIN_DIR = REPO_ROOT / "20-docker-admin-manager"
STACK_ECHO_PATH = REPO_ROOT / "01-config" / "stack-echo.yml"

if str(OWUI_LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(OWUI_LIBS_DIR))


def _reset_maint_state(state: dict) -> None:
    state.update(
        {
            "is_running": False,
            "task_type": "",
            "status": "",
            "percent": 0,
            "start_time": None,
        }
    )


def _build_tar_xz_bytes(members: dict[str, bytes]) -> bytes:
    """Construit une archive .tar.xz en mémoire via stdlib tarfile (portable Windows/Linux)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_encrypted_backup_file(path: str, payload: bytes, key: str, crypto_mod) -> None:
    with open(path, "wb") as f_out:
        crypto_mod.encrypt_backup_stream(io.BytesIO(payload), f_out, key)


def _import_admin_modules():
    """Charge core.config, services.maintenance_backup et routes.routes avec isolation passlib."""
    for k in list(sys.modules):
        if k in ("core", "routes", "services", "templates") or k.startswith(
            ("core.", "routes.", "services.", "templates.")
        ):
            sys.modules.pop(k, None)

    for p in (str(OWUI_LIBS_DIR), str(ADMIN_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)

    cfg = importlib.import_module("core.config")
    maint = importlib.import_module("services.maintenance_backup")
    if importlib.util.find_spec("passlib") is None:
        passlib_mod = types.ModuleType("passlib")
        passlib_hash_mod = types.ModuleType("passlib.hash")
        passlib_hash_mod.argon2 = types.SimpleNamespace(
            hash=lambda s: f"stub:{s}",
            verify=lambda s, h: False,
        )
        passlib_mod.hash = passlib_hash_mod
        with mock.patch.dict(
            sys.modules,
            {"passlib": passlib_mod, "passlib.hash": passlib_hash_mod},
        ):
            routes = importlib.import_module("routes.routes")
    else:
        routes = importlib.import_module("routes.routes")
    return cfg, maint, routes


class _FakeDockerContainer:
    def __init__(self, name: str, event_log: list[tuple[str, str]]) -> None:
        self.name = name
        self._event_log = event_log
        self.status = "running"
        self.attrs = {"Config": {"Env": []}}

    def stop(self) -> None:
        self._event_log.append(("stop", self.name))
        self.status = "exited"

    def start(self) -> None:
        self._event_log.append(("start", self.name))
        self.status = "running"

    def restart(self, timeout: int = 10) -> None:
        self._event_log.append(("restart", self.name))
        self.status = "running"


class TestEchoCryptoBackupEBKP1(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.crypto = importlib.import_module("echo_crypto")
        cls.raw_key = "test-ebkp1-master-key-0123456789abcdef"

    def _roundtrip(self, payload: bytes, chunk_size: int = 65536) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            enc_path = os.path.join(tmpdir, "archive.tar.xz.enc")
            dec_path = os.path.join(tmpdir, "archive.tar.xz")
            with open(enc_path, "wb") as f_out:
                self.crypto.encrypt_backup_stream(
                    io.BytesIO(payload),
                    f_out,
                    self.raw_key,
                    chunk_size=chunk_size,
                )
            self.assertTrue(self.crypto.is_encrypted_backup_file(enc_path))
            self.assertTrue(self.crypto.verify_backup_key_file(enc_path, self.raw_key))
            written = self.crypto.decrypt_backup_file_to_path(enc_path, dec_path, self.raw_key)
            self.assertEqual(written, len(payload))
            with open(dec_path, "rb") as f_in:
                self.assertEqual(f_in.read(), payload)

    def test_roundtrip_empty_small_multiblock(self) -> None:
        self._roundtrip(b"", chunk_size=65536)
        self._roundtrip(b"ECHO backup small payload", chunk_size=65536)
        self._roundtrip(os.urandom(65536 * 2 + 12345), chunk_size=65536)

    def test_detection_and_key_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            enc_path = os.path.join(tmpdir, "valid.tar.xz.enc")
            plain_path = os.path.join(tmpdir, "plain.tar.xz")
            trunc_path = os.path.join(tmpdir, "trunc.tar.xz.enc")
            missing_path = os.path.join(tmpdir, "absent.tar.xz.enc")

            _make_encrypted_backup_file(enc_path, b"payload-123", self.raw_key, self.crypto)
            with open(plain_path, "wb") as fh:
                fh.write(b"\xfd7zXZ\x00plain-data")
            with open(enc_path, "rb") as fh:
                data = fh.read()
            with open(trunc_path, "wb") as fh:
                fh.write(data[:20])

            self.assertTrue(self.crypto.is_encrypted_backup_file(enc_path))
            self.assertFalse(self.crypto.is_encrypted_backup_file(plain_path))
            self.assertFalse(self.crypto.is_encrypted_backup_file(missing_path))

            self.assertTrue(self.crypto.verify_backup_key_file(enc_path, self.raw_key))
            self.assertFalse(self.crypto.verify_backup_key_file(enc_path, "wrong-key"))
            self.assertFalse(self.crypto.verify_backup_key_file(enc_path, ""))
            self.assertFalse(self.crypto.verify_backup_key_file(enc_path, "   "))
            self.assertFalse(self.crypto.verify_backup_key_file(trunc_path, self.raw_key))

    def test_corruptions_raise_and_delete_destination(self) -> None:
        payload = os.urandom(65536 + 500)
        with tempfile.TemporaryDirectory() as tmpdir:
            good_path = os.path.join(tmpdir, "good.tar.xz.enc")
            _make_encrypted_backup_file(good_path, payload, self.raw_key, self.crypto)
            with open(good_path, "rb") as fh:
                good_bytes = fh.read()

            # 1. Corruption d'en-tête (dernier octet du header EBKP1)
            hdr_corrupt = bytearray(good_bytes)
            hdr_corrupt[60] ^= 0xFF
            # 2. Corruption d'un octet dans un bloc chiffré
            blk_corrupt = bytearray(good_bytes)
            blk_corrupt[90] ^= 0x01
            # 3. Troncature avant EOF
            truncated = good_bytes[:-5]
            # 4. Octets parasites après le bloc terminal
            trailing = good_bytes + b"\x00\x01"

            cases = (
                ("hdr_corrupt", bytes(hdr_corrupt)),
                ("blk_corrupt", bytes(blk_corrupt)),
                ("truncated", truncated),
                ("trailing", trailing),
            )
            for label, bad_data in cases:
                with self.subTest(case=label):
                    bad_path = os.path.join(tmpdir, f"{label}.enc")
                    dst_path = os.path.join(tmpdir, f"{label}.tar.xz")
                    with open(bad_path, "wb") as fh:
                        fh.write(bad_data)
                    with self.assertRaises(ValueError):
                        self.crypto.decrypt_backup_file_to_path(bad_path, dst_path, self.raw_key)
                    self.assertFalse(
                        os.path.exists(dst_path),
                        f"Le fichier déchiffré partiel doit être supprimé ({label}).",
                    )


class TestMaintenanceBackup(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._guard = ModuleIsolationGuard()
        cls._guard.snapshot()
        cls.crypto = importlib.import_module("echo_crypto")
        cls.cfg, cls.maint, _ = _import_admin_modules()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._guard.restore()

    def setUp(self) -> None:
        _reset_maint_state(self.maint.MAINTENANCE_STATE)

    def tearDown(self) -> None:
        _reset_maint_state(self.maint.MAINTENANCE_STATE)

    def test_snapshot_auth_data_dir_wal_consistent_no_wal_shm(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            src_dir = os.path.join(tmpdir, "src_auth")
            dst_dir = os.path.join(tmpdir, "dst_auth")
            os.makedirs(src_dir, exist_ok=True)

            auth_db = os.path.join(src_dir, "auth.db")
            audit_db = os.path.join(src_dir, "auth_audit.db")
            settings_path = os.path.join(src_dir, "auth-settings.json")

            with closing(sqlite3.connect(auth_db)) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT)")
                conn.execute("INSERT INTO users (id, email) VALUES ('u1', 'alice@echo.local')")
                conn.commit()
                with closing(sqlite3.connect(audit_db)) as audit_conn:
                    audit_conn.execute("CREATE TABLE logs (id INTEGER PRIMARY KEY, msg TEXT)")
                    audit_conn.execute("INSERT INTO logs (msg) VALUES ('login_ok')")
                    audit_conn.commit()

                with open(settings_path, "w", encoding="utf-8") as fh:
                    json.dump({"pwd_min_length": 14}, fh)
                # Fichiers -wal/-shm factices à exclure explicitement
                with open(os.path.join(src_dir, "fake.db-wal"), "wb") as fh:
                    fh.write(b"wal")
                with open(os.path.join(src_dir, "fake.db-shm"), "wb") as fh:
                    fh.write(b"shm")

                # Snapshot alors que la connexion WAL source est encore ouverte
                self.maint._snapshot_auth_data_dir(src_dir, dst_dir)

            entries = os.listdir(dst_dir)
            self.assertFalse(any(name.endswith(("-wal", "-shm")) for name in entries))
            self.assertIn("auth.db", entries)
            self.assertIn("auth_audit.db", entries)
            self.assertIn("auth-settings.json", entries)

            with closing(sqlite3.connect(os.path.join(dst_dir, "auth.db"))) as snap_conn:
                self.assertEqual(snap_conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                rows = snap_conn.execute("SELECT id, email FROM users").fetchall()
                self.assertEqual(rows, [("u1", "alice@echo.local")])

            with closing(sqlite3.connect(os.path.join(dst_dir, "auth_audit.db"))) as snap_audit:
                self.assertEqual(snap_audit.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(
                    snap_audit.execute("SELECT msg FROM logs").fetchall(),
                    [("login_ok",)],
                )

            with open(os.path.join(dst_dir, "auth-settings.json"), "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"pwd_min_length": 14})

    def test_perform_backup_task_fail_closed_missing_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                mock.patch.object(self.maint, "DOCKER_AVAILABLE", True),
                mock.patch.object(self.maint, "BACKUP_DIR", tmpdir),
                mock.patch.object(self.maint, "get_instance_secret", return_value=""),
            ):
                with self.assertRaises(RuntimeError):
                    self.maint.perform_backup_task(record_report=False, lang="fr")

            self.assertFalse(self.maint.MAINTENANCE_STATE["is_running"])
            self.assertFalse(any(name.endswith(".part") for name in os.listdir(tmpdir)))

    def test_perform_backup_task_nominal_and_cleanup_snapshot(self) -> None:
        raw_key = "nominal-backup-key-0123456789abcdef"
        tar_payload = _build_tar_xz_bytes(
            {
                "app/backend/data/webui.db": b"fake-webui",
                "app/auth-data/auth.db": b"fake-auth",
            }
        )
        events: list[tuple[str, str]] = []
        containers = {
            name: _FakeDockerContainer(name, events)
            for name in (self.maint.TARGET_CONTAINER, *self.maint.BACKUP_AUX_CONTAINERS)
        }
        fake_docker = mock.MagicMock()
        fake_docker.from_env.return_value.containers.get.side_effect = lambda n: containers[n]

        captured_cmds: list[list[str]] = []
        captured_snap_roots: list[str] = []

        def _fake_popen(cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            proc = mock.MagicMock()
            proc.pid = 12345
            proc.stdout = io.BytesIO(tar_payload)
            proc.stderr = io.BytesIO(b"")
            proc.poll.return_value = 0
            proc.returncode = 0
            return proc

        def _fake_snapshot(_src_dir: str, dst_dir: str) -> None:
            os.makedirs(dst_dir, exist_ok=True)
            # dst_dir = <auth_snap_root>/app/auth-data
            captured_snap_roots.append(str(Path(dst_dir).parents[1]))

        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = os.path.join(tmpdir, "backups")
            n8n_dir = os.path.join(tmpdir, "n8n")
            mcp_dir = os.path.join(tmpdir, "mcp")
            rclone_dir = os.path.join(tmpdir, "rclone")
            secrets_dir = os.path.join(tmpdir, "secrets")
            settings_file = os.path.join(backup_dir, "settings.json")
            for d in (backup_dir, n8n_dir, mcp_dir, rclone_dir, secrets_dir):
                os.makedirs(d, exist_ok=True)
            with open(settings_file, "w", encoding="utf-8") as fh:
                json.dump({"ext_mode": "local", "auto_cleanup": False}, fh)

            orig_isdir = os.path.isdir

            def _fake_isdir(path):
                if path == "/app/auth-data":
                    return True
                return orig_isdir(path)

            with (
                mock.patch.object(self.maint, "DOCKER_AVAILABLE", True),
                mock.patch.object(self.maint, "HAS_PSUTIL", False),
                mock.patch.object(self.maint, "docker", fake_docker),
                mock.patch.object(self.maint, "BACKUP_DIR", backup_dir),
                mock.patch.object(self.maint, "AUTH_DATA_DIR", "/app/auth-data"),
                mock.patch.object(self.maint, "N8N_DATA_DIR", n8n_dir),
                mock.patch.object(self.maint, "MCP_CACHE_DIR", mcp_dir),
                mock.patch.object(self.maint, "RCLONE_CONF_DIR", rclone_dir),
                mock.patch.object(self.maint, "SETTINGS_FILE", settings_file),
                mock.patch.object(self.maint, "SECRETS_DIR", secrets_dir),
                mock.patch.object(self.maint, "HOST_ENV_FILE", os.path.join(secrets_dir, ".env")),
                mock.patch.object(self.maint, "LEGACY_HOST_ENV_FILE", os.path.join(tmpdir, "legacy.env")),
                mock.patch.object(self.maint, "get_instance_secret", return_value=raw_key),
                mock.patch.object(self.maint, "load_settings", return_value={"ext_mode": "local", "auto_cleanup": False}),
                mock.patch.object(self.maint, "_get_tree_size", return_value=1024),
                mock.patch.object(self.maint, "_snapshot_auth_data_dir", side_effect=_fake_snapshot),
                mock.patch.object(self.maint.os.path, "isdir", side_effect=_fake_isdir),
                mock.patch.object(self.maint.subprocess, "Popen", side_effect=_fake_popen),
                mock.patch.object(self.maint.time, "sleep", return_value=None),
            ):
                info = self.maint.perform_backup_task(record_report=False, lang="fr")

            self.assertIsInstance(info, dict)
            self.assertEqual(len(captured_cmds), 1)
            self.assertEqual(len(captured_snap_roots), 1)
            tar_cmd = captured_cmds[0]
            snap_root = captured_snap_roots[0]

            # Vérifie -C / et -C <auth_snap_root> app/auth-data
            c_indices = [i for i, tok in enumerate(tar_cmd) if tok == "-C"]
            self.assertEqual(len(c_indices), 2)
            self.assertEqual(tar_cmd[c_indices[0] + 1], "/")
            self.assertEqual(tar_cmd[c_indices[1] + 1], snap_root)
            self.assertEqual(tar_cmd[c_indices[1] + 2], "app/auth-data")

            # Le répertoire d'instantané temporaire doit être supprimé
            self.assertFalse(os.path.exists(snap_root))

            # Archive résultante déchiffrable et conforme
            arch_path = os.path.join(backup_dir, info["archive_name"])
            self.assertTrue(os.path.isfile(arch_path))
            dec_path = os.path.join(tmpdir, "decoded.tar.xz")
            self.crypto.decrypt_backup_file_to_path(arch_path, dec_path, raw_key)
            with open(dec_path, "rb") as fh:
                self.assertEqual(fh.read(), tar_payload)

            # Conteneurs stoppés puis redémarrés
            expected_names = {self.maint.TARGET_CONTAINER, *self.maint.BACKUP_AUX_CONTAINERS}
            self.assertEqual({n for act, n in events if act == "stop"}, expected_names)
            self.assertEqual({n for act, n in events if act == "start"}, expected_names)
            self.assertFalse(self.maint.MAINTENANCE_STATE["is_running"])

    def _run_backup_with_settings(self, backup_dir: str, settings: dict, *, popen_side_effect=None, subp_run_mock=None, paramiko_mock=None) -> dict:
        raw_key = "retention-ext-key-0123456789abcdef"
        tar_payload = _build_tar_xz_bytes({"app/backend/data/webui.db": b"ok"})
        fake_docker = mock.MagicMock()
        fake_docker.from_env.return_value.containers.get.side_effect = lambda n: _FakeDockerContainer(n, [])

        def _default_popen(cmd, **_kwargs):
            proc = mock.MagicMock()
            proc.pid = 23456
            if cmd and cmd[0] == "rclone":
                proc.stderr = io.StringIO("")
                proc.poll.return_value = 0
                proc.returncode = 0
            else:
                proc.stdout = io.BytesIO(tar_payload)
                proc.stderr = io.BytesIO(b"")
                proc.poll.return_value = 0
                proc.returncode = 0
            return proc

        rclone_conf = os.path.join(backup_dir, "rclone.conf")
        with open(rclone_conf, "w", encoding="utf-8") as fh:
            fh.write("[remote]\ntype = local\n")

        with (
            mock.patch.object(self.maint, "DOCKER_AVAILABLE", True),
            mock.patch.object(self.maint, "HAS_PSUTIL", False),
            mock.patch.object(self.maint, "docker", fake_docker),
            mock.patch.object(self.maint, "BACKUP_DIR", backup_dir),
            mock.patch.object(self.maint, "AUTH_DATA_DIR", os.path.join(backup_dir, "no_auth_dir")),
            mock.patch.object(self.maint, "RCLONE_CONF_PATH", rclone_conf),
            mock.patch.object(self.maint, "get_instance_secret", return_value=raw_key),
            mock.patch.object(self.maint, "load_settings", return_value=settings),
            mock.patch.object(self.maint, "_get_tree_size", return_value=1024),
            mock.patch.object(self.maint.subprocess, "Popen", side_effect=popen_side_effect or _default_popen),
            mock.patch.object(self.maint.subprocess, "run", subp_run_mock or mock.MagicMock()),
            mock.patch.object(self.maint, "paramiko", paramiko_mock or mock.MagicMock()),
            mock.patch.object(self.maint.time, "sleep", return_value=None),
        ):
            return self.maint.perform_backup_task(record_report=False, lang="fr")

    def test_local_retention_count_and_days(self) -> None:
        now = time.time()
        # Mode count=2
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, age_h in enumerate((72, 48, 24)):
                p = os.path.join(tmpdir, f"echo_backup_2025010{idx}_000000.tar.xz.enc")
                with open(p, "wb") as fh:
                    fh.write(b"old")
                ts = now - age_h * 3600
                os.utime(p, (ts, ts))
            self._run_backup_with_settings(
                tmpdir,
                {"ext_mode": "local", "auto_cleanup": True, "cleanup_mode": "count", "cleanup_value": 2},
            )
            remaining = [n for n in os.listdir(tmpdir) if n.startswith("echo_backup_")]
            self.assertEqual(len(remaining), 2)

        # Mode days=7
        with tempfile.TemporaryDirectory() as tmpdir:
            old_p = os.path.join(tmpdir, "echo_backup_20240101_000000.tar.xz.enc")
            recent_p = os.path.join(tmpdir, "echo_backup_20251201_000000.tar.xz.enc")
            for p, age_d in ((old_p, 10), (recent_p, 2)):
                with open(p, "wb") as fh:
                    fh.write(b"x")
                ts = now - age_d * 86400
                os.utime(p, (ts, ts))
            self._run_backup_with_settings(
                tmpdir,
                {"ext_mode": "local", "auto_cleanup": True, "cleanup_mode": "days", "cleanup_value": 7},
            )
            self.assertFalse(os.path.exists(old_p))
            self.assertTrue(os.path.exists(recent_p))

    def test_rclone_days_filters_and_drains_large_stderr(self) -> None:
        tar_payload = _build_tar_xz_bytes({"app/backend/data/webui.db": b"ok"})
        stderr_state = {"drained": False, "bytes_read": 0}
        large_stderr = "E" * (128 * 1024) + "\n"

        class _LargeStderrStream:
            def __init__(self, content: str) -> None:
                self._content = content
                self._sent = False

            def read(self) -> str:
                if self._sent:
                    return ""
                self._sent = True
                stderr_state["bytes_read"] = len(self._content)
                stderr_state["drained"] = True
                return self._content

            def close(self) -> None:
                pass

        def _popen_rclone_large(cmd, **_kwargs):
            proc = mock.MagicMock()
            proc.pid = 34567
            if cmd and cmd[0] == "rclone":
                proc.stderr = _LargeStderrStream(large_stderr)
                # Simule un processus qui ne se termine qu'une fois stderr drainé par le thread
                proc.poll.side_effect = lambda: 0 if stderr_state["drained"] else None
                proc.returncode = 0
            else:
                proc.stdout = io.BytesIO(tar_payload)
                proc.stderr = io.BytesIO(b"")
                proc.poll.return_value = 0
                proc.returncode = 0
            return proc

        subp_run_mock = mock.MagicMock()
        with tempfile.TemporaryDirectory() as tmpdir:
            info = self._run_backup_with_settings(
                tmpdir,
                {
                    "ext_mode": "rclone",
                    "auto_cleanup": False,
                    "rclone_remote": "gdrive:echo-backups",
                    "ext_cleanup_mode": "days",
                    "ext_cleanup_value": 14,
                },
                popen_side_effect=_popen_rclone_large,
                subp_run_mock=subp_run_mock,
            )

        self.assertIsNone(info["ext_error"])
        self.assertTrue(stderr_state["drained"])
        self.assertGreater(stderr_state["bytes_read"], 100_000)

        self.assertTrue(subp_run_mock.called)
        delete_cmd = subp_run_mock.call_args[0][0]
        for token in ("delete", "gdrive:echo-backups", "--min-age", "14d", "--max-depth", "1", "--include", "echo_backup_*.tar.*"):
            self.assertIn(token, delete_cmd)

    def test_sftp_empty_port_defaults_to_22(self) -> None:
        mock_paramiko = mock.MagicMock()
        mock_transport = mock.MagicMock()
        mock_sftp = mock.MagicMock()
        mock_sftp.listdir_attr.return_value = []
        mock_paramiko.Transport.return_value = mock_transport
        mock_paramiko.SFTPClient.from_transport.return_value = mock_sftp

        with tempfile.TemporaryDirectory() as tmpdir:
            info = self._run_backup_with_settings(
                tmpdir,
                {
                    "ext_mode": "sftp",
                    "auto_cleanup": False,
                    "sftp_host": "nas.local",
                    "sftp_port": "",
                    "sftp_user": "echo",
                    "sftp_pass": "secret",
                    "sftp_path": "/backups/echo",
                    "ext_cleanup_mode": "count",
                    "ext_cleanup_value": 5,
                },
                paramiko_mock=mock_paramiko,
            )

        self.assertIsNone(info["ext_error"])
        mock_paramiko.Transport.assert_called_once_with(("nas.local", 22))


class TestBackupUploadAndRestoreRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._guard = ModuleIsolationGuard()
        cls._guard.snapshot()
        cls.crypto = importlib.import_module("echo_crypto")
        cls.cfg, cls.maint, cls.routes = _import_admin_modules()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._guard.restore()

    def setUp(self) -> None:
        _reset_maint_state(self.routes.MAINTENANCE_STATE)

    def tearDown(self) -> None:
        _reset_maint_state(self.routes.MAINTENANCE_STATE)

    def _logged_in_client(self):
        client = self.routes.app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True
        return client

    def test_upload_backup_validations_and_valid_ebkp1_rename(self) -> None:
        client = self._logged_in_client()
        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                mock.patch.object(self.routes, "BACKUP_DIR", tmpdir),
                mock.patch.object(self.routes, "t", side_effect=lambda k, *_a, **_kw: k),
            ):
                # Verrou actif
                self.routes.MAINTENANCE_STATE["is_running"] = True
                resp = client.post(
                    "/action/backup/upload",
                    data={"backup_file": (io.BytesIO(b"EBKP1data"), "sample.tar.xz.enc")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(os.listdir(tmpdir), [])
                self.routes.MAINTENANCE_STATE["is_running"] = False

                # Extension refusée
                resp = client.post(
                    "/action/backup/upload",
                    data={"backup_file": (io.BytesIO(b"EBKP1data"), "bad.zip")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(os.listdir(tmpdir), [])

                # Mauvaise signature EBKP1
                resp = client.post(
                    "/action/backup/upload",
                    data={"backup_file": (io.BytesIO(b"NOT_EBKP1"), "bad.tar.xz.enc")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(os.listdir(tmpdir), [])

                # Mauvaise signature XZ
                resp = client.post(
                    "/action/backup/upload",
                    data={"backup_file": (io.BytesIO(b"NOT_XZ"), "bad.tar.xz")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(os.listdir(tmpdir), [])

                # Upload EBKP1 valide renommé echo_backup_imported_*.tar.xz.enc
                resp = client.post(
                    "/action/backup/upload",
                    data={"backup_file": (io.BytesIO(b"EBKP1_VALID_BODY"), "my_dump.tar.xz.enc")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(os.listdir(tmpdir), ["echo_backup_imported_my_dump.tar.xz.enc"])

    def test_restore_locked_and_barriers_1_2_3(self) -> None:
        client = self._logged_in_client()
        raw_key = "restore-barrier-key-0123456789abcdef"
        tar_payload = _build_tar_xz_bytes({"app/backend/data/webui.db": b"ok"})

        with tempfile.TemporaryDirectory() as tmpdir:
            enc_ok = os.path.join(tmpdir, "echo_backup_ok.tar.xz.enc")
            enc_corrupt = os.path.join(tmpdir, "echo_backup_corrupt.tar.xz.enc")
            _make_encrypted_backup_file(enc_ok, tar_payload, raw_key, self.crypto)
            with open(enc_ok, "rb") as fh:
                corrupt_bytes = bytearray(fh.read())
            corrupt_bytes[-2] ^= 0xAA
            with open(enc_corrupt, "wb") as fh:
                fh.write(corrupt_bytes)

            events: list[tuple[str, str]] = []
            fake_docker = mock.MagicMock()
            fake_docker.from_env.return_value.containers.get.side_effect = lambda n: _FakeDockerContainer(n, events)
            rmtree_mock = mock.MagicMock()

            with (
                mock.patch.object(self.routes, "BACKUP_DIR", tmpdir),
                mock.patch.object(self.routes, "DOCKER_AVAILABLE", True),
                mock.patch.object(self.routes, "docker", fake_docker),
                mock.patch.object(self.routes.shutil, "rmtree", rmtree_mock),
                mock.patch.object(self.routes, "save_maint_report", mock.MagicMock()),
                mock.patch.object(self.routes, "t", side_effect=lambda k, *_a, **_kw: k),
            ):
                # Verrou actif
                self.routes.MAINTENANCE_STATE["is_running"] = True
                client.post("/action/restore", data={"filename": "echo_backup_ok.tar.xz.enc", "backup_key": raw_key})
                self.assertEqual(events, [])
                self.routes.MAINTENANCE_STATE["is_running"] = False

                # Barrière 1 : clé absente
                client.post("/action/restore", data={"filename": "echo_backup_ok.tar.xz.enc", "backup_key": ""})
                self.assertEqual(events, [])
                self.assertFalse(rmtree_mock.called)
                self.assertFalse(self.routes.MAINTENANCE_STATE["is_running"])

                # Barrière 2 : mauvaise clé
                client.post("/action/restore", data={"filename": "echo_backup_ok.tar.xz.enc", "backup_key": "bad-key"})
                self.assertEqual(events, [])
                self.assertFalse(rmtree_mock.called)
                self.assertFalse(self.routes.MAINTENANCE_STATE["is_running"])

                # Barrière 3 : bloc AEAD corrompu
                client.post("/action/restore", data={"filename": "echo_backup_corrupt.tar.xz.enc", "backup_key": raw_key})
                self.assertEqual(events, [])
                self.assertFalse(rmtree_mock.called)
                self.assertFalse(self.routes.MAINTENANCE_STATE["is_running"])

    def test_restore_barrier_4_full_flow_and_restart_order(self) -> None:
        client = self._logged_in_client()
        raw_key = "restore-full-key-0123456789abcdef"
        archive_env = (
            "ECHO_AUDIT_HMAC_KEY=hmac-from-backup\n"
            "ECHO_VAULT_ENCRYPTION_KEY=vault-same\n"
        ).encode("utf-8")
        tar_payload = _build_tar_xz_bytes(
            {
                "app/backend/data/webui.db": b"sqlite-placeholder",
                "app/secrets/.env": archive_env,
            }
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = os.path.join(tmpdir, "backups")
            secrets_dir = os.path.join(tmpdir, "secrets")
            env_file = os.path.join(secrets_dir, ".env")
            n8n_dir = os.path.join(tmpdir, "n8n")
            mcp_dir = os.path.join(tmpdir, "mcp")
            rclone_dir = os.path.join(tmpdir, "rclone")
            for d in (backup_dir, secrets_dir, n8n_dir, mcp_dir, rclone_dir):
                os.makedirs(d, exist_ok=True)
            with open(env_file, "w", encoding="utf-8") as fh:
                fh.write("ECHO_AUDIT_HMAC_KEY=hmac-current\n")

            arch_name = "echo_backup_20261225_000000.tar.xz.enc"
            arch_path = os.path.join(backup_dir, arch_name)
            _make_encrypted_backup_file(arch_path, tar_payload, raw_key, self.crypto)

            events: list[tuple[str, str]] = []
            expected_containers = (
                self.routes.TARGET_CONTAINER,
                *self.routes.BACKUP_AUX_CONTAINERS,
                *self.routes.RESTORE_EXTRA_CONTAINERS,
            )
            containers = {n: _FakeDockerContainer(n, events) for n in expected_containers}
            containers["echo-auth-manager"].attrs = {
                "Config": {"Env": ["ECHO_AUDIT_HMAC_KEY=hmac-current"]}
            }
            fake_docker = mock.MagicMock()
            fake_docker.from_env.return_value.containers.get.side_effect = lambda n: containers[n]
            fake_docker.from_env.return_value.containers.list.return_value = []

            orig_rmtree = shutil.rmtree
            orig_makedirs = os.makedirs

            def _safe_rmtree(path, *args, **kwargs):
                if str(path).startswith(("/app/", "/qdrant/")):
                    return None
                return orig_rmtree(path, *args, **kwargs)

            def _safe_makedirs(path, *args, **kwargs):
                if str(path).startswith(("/app/", "/qdrant/")):
                    return None
                return orig_makedirs(path, *args, **kwargs)

            def _fake_subp_run(cmd, **_kwargs):
                if cmd[:2] == ["tar", "-tf"]:
                    with tarfile.open(cmd[2], "r:xz") as tf:
                        return mock.MagicMock(returncode=0, stdout="\n".join(tf.getnames()) + "\n")
                if cmd[:2] == ["tar", "-xOf"]:
                    with tarfile.open(cmd[2], "r:xz") as tf:
                        member = tf.extractfile(cmd[3])
                        data = member.read() if member else b""
                        return mock.MagicMock(returncode=0, stdout=data)
                if cmd[:2] == ["tar", "-xf"]:
                    return mock.MagicMock(returncode=0, stdout=b"")
                raise AssertionError(f"Commande subprocess inattendue : {cmd}")

            update_sched_mock = mock.MagicMock()
            save_report_mock = mock.MagicMock()
            wait_ready_mock = mock.MagicMock(return_value=True)
            chmod_mock = mock.MagicMock()

            with (
                mock.patch.object(self.routes, "BACKUP_DIR", backup_dir),
                mock.patch.object(self.routes, "SECRETS_DIR", secrets_dir),
                mock.patch.object(self.routes, "HOST_ENV_FILE", env_file),
                mock.patch.object(self.routes, "N8N_DATA_DIR", n8n_dir),
                mock.patch.object(self.routes, "MCP_CACHE_DIR", mcp_dir),
                mock.patch.object(self.routes, "RCLONE_CONF_DIR", rclone_dir),
                mock.patch.object(self.routes, "read_host_env_dict", return_value={"ECHO_AUDIT_HMAC_KEY": "hmac-current"}),
                mock.patch.object(self.routes, "DOCKER_AVAILABLE", True),
                mock.patch.object(self.routes, "docker", fake_docker),
                mock.patch.object(self.routes.shutil, "rmtree", side_effect=_safe_rmtree),
                mock.patch.object(self.routes.os, "makedirs", side_effect=_safe_makedirs),
                mock.patch.object(self.routes.os, "chmod", chmod_mock),
                mock.patch.object(self.routes.subprocess, "run", side_effect=_fake_subp_run),
                mock.patch.object(self.routes, "update_system_schedules", update_sched_mock),
                mock.patch.object(self.routes, "save_maint_report", save_report_mock),
                mock.patch.object(self.routes, "_wait_container_http_ready", wait_ready_mock),
                mock.patch.object(self.routes, "t", side_effect=lambda k, *_a, **_kw: k),
            ):
                resp = client.post(
                    "/action/restore",
                    data={"filename": arch_name, "backup_key": raw_key},
                )
                self.assertEqual(resp.status_code, 302)
                with client.session_transaction() as sess:
                    flashes = sess.get("_flashes", [])

            self.assertIn(("warning", "echo.portal.admin.flash.restore_env_changed"), flashes)
            with open(env_file, "r", encoding="utf-8") as fh:
                self.assertIn("ECHO_AUDIT_HMAC_KEY=hmac-from-backup", fh.read())

            stopped = [n for act, n in events if act == "stop"]
            started = [n for act, n in events if act == "start"]
            self.assertEqual(set(stopped), set(expected_containers))
            self.assertEqual(set(started), set(expected_containers))
            self.assertLess(
                started.index("echo-auth-manager"),
                started.index(self.routes.TARGET_CONTAINER),
            )

            update_sched_mock.assert_called_once()
            save_report_mock.assert_called_once()
            wait_ready_mock.assert_called_once_with(
                "http://echo-auth-manager:8000/login",
                timeout_sec=15.0,
            )
            self.assertFalse(self.routes.MAINTENANCE_STATE["is_running"])

    def test_stack_echo_admin_manager_bunkerweb_labels(self) -> None:
        with open(STACK_ECHO_PATH, "r", encoding="utf-8") as fh:
            manifest = yaml.safe_load(fh)
        labels = set(manifest["services"]["echo-admin-manager"]["labels"])
        expected_labels = (
            "bunkerweb.MAX_CLIENT_SIZE=4096m",
            "bunkerweb.USE_MODSECURITY=no",
            "bunkerweb.REVERSE_PROXY_BUFFERING=no",
            "bunkerweb.REVERSE_PROXY_REQUEST_BUFFERING=no",
            "bunkerweb.REVERSE_PROXY_READ_TIMEOUT=600s",
            "bunkerweb.REVERSE_PROXY_SEND_TIMEOUT=600s",
            "bunkerweb.REVERSE_PROXY_CONNECT_TIMEOUT=60s",
        )
        for lbl in expected_labels:
            self.assertIn(lbl, labels)
