# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
TESTS ANTI-REGRESSION : OBSERVABILITE & PRUNING ADMIN MANAGER (LOT 4)
VERSION : 6.56.1.1
AUTEUR : Wilfried BARNAVON
================================================================================
"""

from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, closing
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from _test_isolation import ModuleIsolationGuard

REPO_ROOT = Path(__file__).resolve().parents[2]
OWUI_LIBS_DIR = REPO_ROOT / "14-owui-libs"
ADMIN_DIR = REPO_ROOT / "20-docker-admin-manager"

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _AdminObservabilityTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._orig_sys_path = list(sys.path)
        cls._saved_mods = {
            k: sys.modules[k]
            for k in list(sys.modules)
            if k in ("core", "routes", "services", "templates")
            or k.startswith(("core.", "routes.", "services.", "templates."))
        }
        for k in cls._saved_mods:
            sys.modules.pop(k, None)

        for _p in (str(OWUI_LIBS_DIR), str(ADMIN_DIR)):
            if _p not in sys.path:
                sys.path.insert(0, _p)

        cls.echo_audit = importlib.import_module("echo_audit")
        cls.echo_telemetry = importlib.import_module("echo_telemetry")
        cls.admin_config = importlib.import_module("core.config")
        cls.admin_security = importlib.import_module("core.security")
        cls.admin_settings_io = importlib.import_module("core.settings_io")

        if importlib.util.find_spec("passlib") is None:
            _passlib_mod = types.ModuleType("passlib")
            _passlib_hash_mod = types.ModuleType("passlib.hash")
            _passlib_hash_mod.argon2 = types.SimpleNamespace(
                hash=lambda s: f"stub:{s}",
                verify=lambda s, h: False,
            )
            _passlib_mod.hash = _passlib_hash_mod
            with patch.dict(
                sys.modules,
                {"passlib": _passlib_mod, "passlib.hash": _passlib_hash_mod},
            ):
                cls.admin_routes = importlib.import_module("routes.routes")
        else:
            cls.admin_routes = importlib.import_module("routes.routes")

        cls.admin_pruning = importlib.import_module("services.semantic_pruning")
        cls.admin_templates = importlib.import_module("templates.templates")

    @classmethod
    def tearDownClass(cls) -> None:
        for k in list(sys.modules):
            if k in ("core", "routes", "services", "templates") or k.startswith(
                ("core.", "routes.", "services.", "templates.")
            ):
                sys.modules.pop(k, None)
        sys.modules.update(cls._saved_mods)
        sys.path[:] = cls._orig_sys_path


class TestAdminObservabilityConfig(_AdminObservabilityTestBase):
    def test_default_maint_config_has_economic_observability_profile(self) -> None:
        self.assertIn("observability", self.admin_config.DEFAULT_MAINT_CONFIG)
        self.assertEqual(
            self.admin_config.DEFAULT_MAINT_CONFIG["observability"]["profile"],
            "economic",
        )

    def test_normalize_observability_profile_name(self) -> None:
        cases = {
            "economic": "economic",
            "STANDARD": "standard",
            " Compliance ": "compliance",
            "unknown": "economic",
            "": "economic",
            None: "economic",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(
                    self.admin_config.normalize_observability_profile_name(raw),
                    expected,
                )


class TestAdminObservabilityPruning(_AdminObservabilityTestBase):
    def test_compact_sqlite_db_modes_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = os.path.join(tmpdir, "missing.db")
            self.assertFalse(
                self.admin_security.compact_sqlite_db(missing, mode="vacuum")
            )
            self.assertFalse(os.path.exists(missing))

            db_path = os.path.join(tmpdir, "sample.db")
            with self.assertRaises(ValueError):
                self.admin_security.compact_sqlite_db(db_path, mode="invalid")

            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, body TEXT)")
                conn.executemany(
                    "INSERT INTO items (body) VALUES (?)",
                    [("x" * 2048,) for _ in range(100)],
                )
                conn.execute("DELETE FROM items WHERE id > 10")
                conn.commit()

            self.assertTrue(
                self.admin_security.compact_sqlite_db(db_path, mode="checkpoint")
            )
            self.assertTrue(
                self.admin_security.compact_sqlite_db(db_path, mode="vacuum")
            )
            with closing(sqlite3.connect(db_path)) as conn:
                chk = conn.execute("PRAGMA integrity_check").fetchone()
            self.assertEqual(chk[0], "ok")

    def test_prune_observability_data_normal_and_emergency(self) -> None:
        now_ts = 1_770_000_000.0
        with tempfile.TemporaryDirectory() as tmpdir:
            tel_path = os.path.join(tmpdir, "telemetry.db")
            aud_path = os.path.join(tmpdir, "audit.db")
            auth_aud_path = os.path.join(tmpdir, "auth_audit.db")
            dl_dir = os.path.join(tmpdir, "debug_logs")
            os.makedirs(dl_dir, exist_ok=True)

            old_log = os.path.join(dl_dir, "old.log")
            new_log = os.path.join(dl_dir, "new.log")
            with open(old_log, "w", encoding="utf-8") as f:
                f.write("old log payload")
            with open(new_log, "w", encoding="utf-8") as f:
                f.write("new log payload")
            os.utime(old_log, (now_ts - 30 * 3600, now_ts - 30 * 3600))
            os.utime(new_log, (now_ts - 2 * 3600, now_ts - 2 * 3600))

            with patch.dict(os.environ, {"ECHO_AUDIT_HMAC_KEY": "test-hmac-key-lot4"}), \
                    patch.object(self.echo_telemetry, "get_telemetry_db_path", return_value=tel_path), \
                    patch.object(self.echo_audit, "get_audit_db_path", return_value=aud_path):
                self.echo_telemetry.ensure_telemetry_db(tel_path)
                self.echo_telemetry.record_telemetry_event(
                    kind="llm_call",
                    engine_id="gemini",
                    model_id="MODEL_APOLLO",
                    input_tokens=100,
                    output_tokens=50,
                    ts=now_ts - 20 * 86400,
                    db_path=tel_path,
                )
                self.echo_telemetry.record_telemetry_event(
                    kind="llm_call",
                    engine_id="gemini",
                    model_id="MODEL_APOLLO",
                    input_tokens=120,
                    output_tokens=60,
                    ts=now_ts - 2 * 86400,
                    db_path=tel_path,
                )

                for p_aud, svc in (
                    (aud_path, "echo-admin-manager"),
                    (auth_aud_path, "echo-auth-manager"),
                ):
                    self.echo_audit.ensure_audit_db(p_aud)
                    for age_days in (40, 10, 1):
                        self.echo_audit.record_audit_event(
                            event_type="auth.login",
                            service=svc,
                            actor_id="admin",
                            ts=now_ts - age_days * 86400,
                            db_path=p_aud,
                            emit_stdout=False,
                        )

                res = self.admin_pruning.prune_observability_data(
                    {"observability": {"profile": "economic"}},
                    data_dir=tmpdir,
                    debug_logs_dir=dl_dir,
                    auth_audit_db_path=auth_aud_path,
                    now_ts=now_ts,
                    emergency_free_bytes_threshold=0,
                )
                self.assertEqual(res["profile"], "economic")
                self.assertFalse(res["emergency"])
                self.assertGreaterEqual(res["telemetry"].get("rolled_up", 0), 1)
                tel_deleted = (
                    res["telemetry"].get("deleted_ttl", 0)
                    + res["telemetry"].get("deleted_quota", 0)
                )
                self.assertGreaterEqual(tel_deleted, 1)
                self.assertTrue(res["audit"].get("sealed"))
                self.assertGreaterEqual(res["audit"].get("pruned_count", 0), 1)
                self.assertEqual(res["audit"].get("reason"), "ttl_prune")
                self.assertTrue(self.echo_audit.verify_audit_chain(db_path=aud_path)["valid"])
                self.assertTrue(res["auth_audit"].get("sealed"))
                self.assertEqual(res["auth_audit"].get("reason"), "ttl_prune")
                self.assertTrue(
                    self.echo_audit.verify_audit_chain(db_path=auth_aud_path)["valid"]
                )
                self.assertEqual(res["debug_logs"]["c"], 1)
                self.assertFalse(os.path.exists(old_log))
                self.assertTrue(os.path.exists(new_log))

                # Mode urgence disque : raccourcit TTL et écrit reason="emergency_disk_prune"
                emerg_res = self.admin_pruning.prune_observability_data(
                    {"observability": {"profile": "economic"}},
                    data_dir=tmpdir,
                    debug_logs_dir=dl_dir,
                    auth_audit_db_path=auth_aud_path,
                    now_ts=now_ts,
                    emergency_free_bytes_threshold=10**18,
                )
                self.assertTrue(emerg_res["emergency"])
                self.assertTrue(emerg_res["audit"].get("sealed"))
                self.assertEqual(emerg_res["audit"].get("reason"), "emergency_disk_prune")
                self.assertEqual(
                    emerg_res["auth_audit"].get("reason"), "emergency_disk_prune"
                )
                self.assertIn(
                    os.path.abspath(auth_aud_path), emerg_res["vacuumed_paths"]
                )
                self.assertGreaterEqual(emerg_res["dbs_optimized"], 1)
                self.assertTrue(self.echo_audit.verify_audit_chain(db_path=aud_path)["valid"])
                self.assertTrue(
                    self.echo_audit.verify_audit_chain(db_path=auth_aud_path)["valid"]
                )

    def test_stage3_vacuum_covers_all_dbs_without_duplicates(self) -> None:
        now_ts = 1_770_000_000.0
        with tempfile.TemporaryDirectory() as tmpdir:
            owui_root = os.path.join(tmpdir, "owui")
            users_root = os.path.join(tmpdir, "users")
            dl_dir = os.path.join(tmpdir, "debug_logs")
            empty_dir = os.path.join(tmpdir, "empty")
            user_dir = os.path.join(users_root, "u1")
            chat_dir = os.path.join(user_dir, "chats", "c1")
            for d in (owui_root, chat_dir, dl_dir, empty_dir):
                os.makedirs(d, exist_ok=True)

            webui_db = os.path.join(owui_root, "webui.db")
            n8n_db = os.path.join(tmpdir, "database.sqlite")
            auth_db = os.path.join(tmpdir, "auth.db")
            auth_aud_db = os.path.join(tmpdir, "auth_audit.db")
            tel_db = os.path.join(owui_root, "telemetry.db")
            aud_db = os.path.join(owui_root, "audit.db")
            identity_db = os.path.join(user_dir, "identity.db")
            session_db = os.path.join(chat_dir, "session.db")

            with closing(sqlite3.connect(webui_db)) as conn:
                conn.execute("CREATE TABLE user (id TEXT PRIMARY KEY, email TEXT)")
                conn.execute(
                    "CREATE TABLE chat (id TEXT PRIMARY KEY, user_id TEXT, meta TEXT)"
                )
                conn.execute(
                    "CREATE TABLE file (id TEXT PRIMARY KEY, user_id TEXT, path TEXT)"
                )
                conn.execute(
                    "INSERT INTO user (id, email) VALUES (?, ?)",
                    ("u1", self.admin_pruning.SYSTEM_ADMIN_EMAIL),
                )
                conn.execute(
                    "INSERT INTO chat (id, user_id, meta) VALUES (?, ?, ?)",
                    ("c1", "u1", "{}"),
                )
                conn.commit()

            for plain_db in (n8n_db, auth_db, identity_db, session_db):
                with closing(sqlite3.connect(plain_db)) as conn:
                    conn.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
                    conn.commit()

            fake_resp = types.SimpleNamespace(
                status_code=200,
                json=lambda: {"token": "fake-jwt"},
            )
            fake_httpx = types.SimpleNamespace(
                get=lambda *a, **kw: fake_resp,
                post=lambda *a, **kw: fake_resp,
                delete=lambda *a, **kw: fake_resp,
            )
            cfg = {
                "observability": {"profile": "economic"},
                "purge_orphaned_chats": False,
                "purge_dead_branches": False,
                "purge_orphaned_users": False,
                "exempt_styles_ttl": True,
                "memory_ttl": {"lvl1": 30, "lvl2": 60, "lvl3": 180, "lvl4": 365, "lvl5": 540},
            }

            expected_dbs = {
                os.path.abspath(p)
                for p in (
                    webui_db,
                    n8n_db,
                    auth_db,
                    auth_aud_db,
                    tel_db,
                    aud_db,
                    identity_db,
                    session_db,
                )
            }
            fake_usage = types.SimpleNamespace(total=10000, used=9900, free=100)

            with ExitStack() as stack:
                stack.enter_context(
                    patch.dict(os.environ, {"ECHO_AUDIT_HMAC_KEY": "test-hmac-stage3"})
                )
                stack.enter_context(
                    patch.object(self.echo_telemetry, "get_telemetry_db_path", return_value=tel_db)
                )
                stack.enter_context(
                    patch.object(self.echo_audit, "get_audit_db_path", return_value=aud_db)
                )
                for attr, val in (
                    ("OWUI_DATA_ROOT", owui_root),
                    ("WEBUI_DB_PATH", webui_db),
                    ("ECHO_USERS_ROOT", users_root),
                    ("N8N_DB_PATH", n8n_db),
                    ("AUTH_DB_PATH", auth_db),
                    ("AUTH_AUDIT_DB_PATH", auth_aud_db),
                    ("MCP_CACHE_DIR", empty_dir),
                    ("DOWNLOADS_DIR", empty_dir),
                    ("TMP_UPLOADS_DIR", empty_dir),
                    ("UPLOADS_DIR", empty_dir),
                    ("HAS_HTTPX", True),
                    ("httpx", fake_httpx),
                ):
                    stack.enter_context(patch.object(self.admin_pruning, attr, val))
                stack.enter_context(
                    patch.dict(self.admin_pruning.DIRS, {"debug_logs": dl_dir})
                )
                stack.enter_context(
                    patch.object(self.admin_pruning, "get_instance_secret", return_value="pw")
                )
                stack.enter_context(
                    patch.object(self.admin_pruning, "load_maint_config", return_value=cfg)
                )
                stack.enter_context(patch.object(self.admin_pruning, "save_maint_config"))
                stack.enter_context(patch.object(self.admin_pruning, "save_maint_report"))
                stack.enter_context(
                    patch.object(
                        self.admin_pruning,
                        "consolidate_memories_for_user",
                        return_value={"points_promoted": 0},
                    )
                )
                stack.enter_context(patch("shutil.disk_usage", return_value=fake_usage))
                mock_compact = stack.enter_context(
                    patch.object(
                        self.admin_pruning,
                        "compact_sqlite_db",
                        wraps=self.admin_security.compact_sqlite_db,
                    )
                )

                self.echo_telemetry.ensure_telemetry_db(tel_db)
                self.echo_telemetry.record_telemetry_event(
                    kind="llm_call",
                    engine_id="gemini",
                    model_id="MODEL_APOLLO",
                    input_tokens=10,
                    output_tokens=5,
                    ts=now_ts - 40 * 86400,
                    db_path=tel_db,
                )
                for p_aud, svc in (
                    (aud_db, "echo-admin-manager"),
                    (auth_aud_db, "echo-auth-manager"),
                ):
                    self.echo_audit.ensure_audit_db(p_aud)
                    self.echo_audit.record_audit_event(
                        event_type="auth.login",
                        service=svc,
                        actor_id="admin",
                        ts=now_ts - 40 * 86400,
                        db_path=p_aud,
                        emit_stdout=False,
                    )

                _, stats = self.admin_pruning._run_semantic_pruning(silent=True)

            vacuum_calls = [
                os.path.abspath(call.args[0])
                for call in mock_compact.call_args_list
                if call.kwargs.get("mode", "vacuum") == "vacuum"
            ]
            counts = Counter(vacuum_calls)
            self.assertEqual(set(counts.keys()), expected_dbs)
            for db_p in expected_dbs:
                self.assertEqual(counts[db_p], 1, f"Doublon ou oubli VACUUM pour {db_p}")
            self.assertEqual(stats["sqlite_vacuumed"], len(expected_dbs))


class TestAdminObservabilityRoutesAndTemplate(_AdminObservabilityTestBase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmpdir.name
        self.tel_path = os.path.join(self.tmpdir, "telemetry.db")
        self.aud_path = os.path.join(self.tmpdir, "audit.db")
        self.dl_dir = os.path.join(self.tmpdir, "debug_logs")
        os.makedirs(self.dl_dir, exist_ok=True)
        self.client = self.admin_config.app.test_client()

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _login(self) -> None:
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

    def test_routes_require_authentication(self) -> None:
        self.assertEqual(self.client.get("/api/observability/status").status_code, 401)
        self.assertEqual(self.client.post("/api/observability/verify-audit").status_code, 401)
        self.assertEqual(self.client.get("/api/observability/export-audit").status_code, 401)

    def test_maintenance_profile_persistence_and_normalization(self) -> None:
        self._login()
        with patch.object(self.admin_settings_io, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.object(self.admin_routes, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.object(self.admin_routes, "update_system_schedules"):
            r1 = self.client.post(
                "/settings/maintenance",
                data={"cleanup_hour": "03:00", "observability_profile": "compliance"},
            )
            self.assertEqual(r1.status_code, 302)
            cfg1 = self.admin_settings_io.load_maint_config()
            self.assertEqual(cfg1["observability"]["profile"], "compliance")

            r2 = self.client.post(
                "/settings/maintenance",
                data={"cleanup_hour": "03:00", "observability_profile": "bogus"},
            )
            self.assertEqual(r2.status_code, 302)
            cfg2 = self.admin_settings_io.load_maint_config()
            self.assertEqual(cfg2["observability"]["profile"], "economic")

    def test_observability_api_endpoints_empty_and_populated(self) -> None:
        self._login()
        log_file = os.path.join(self.dl_dir, "sample.log")
        with open(log_file, "w", encoding="utf-8") as f:
            f.write("abc123")

        with patch.dict(os.environ, {"ECHO_AUDIT_HMAC_KEY": "test-hmac-key-routes"}), \
                patch.object(self.admin_settings_io, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.object(self.admin_routes, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.object(self.admin_pruning, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.dict(self.admin_config.DIRS, {"debug_logs": self.dl_dir}), \
                patch.object(
                    self.admin_routes,
                    "read_host_env_dict",
                    return_value={
                        "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318",
                        "ECHO_LOG_FORMAT": "json",
                    },
                ), \
                patch.object(self.echo_telemetry, "get_telemetry_db_path", return_value=self.tel_path), \
                patch.object(self.echo_audit, "get_audit_db_path", return_value=self.aud_path):
            # Cas audit.db absente
            rv_empty = self.client.post("/api/observability/verify-audit")
            self.assertEqual(rv_empty.status_code, 200)
            dv_empty = rv_empty.get_json()
            self.assertTrue(dv_empty["valid"])
            self.assertTrue(dv_empty["empty"])

            rx_empty = self.client.get("/api/observability/export-audit")
            self.assertEqual(rx_empty.status_code, 200)
            self.assertEqual(rx_empty.mimetype, "application/x-ndjson")
            self.assertIn("attachment", rx_empty.headers.get("Content-Disposition", ""))
            empty_lines = [ln for ln in rx_empty.get_data(as_text=True).splitlines() if ln.strip()]
            self.assertEqual(len(empty_lines), 1)
            self.assertEqual(json.loads(empty_lines[0])["_type"], "audit_export_manifest")
            self.assertFalse(os.path.exists(self.aud_path))

            # Paramètre timestamp invalide -> 400
            r_bad = self.client.get("/api/observability/export-audit?start_ts=invalid")
            self.assertEqual(r_bad.status_code, 400)

            # Bases peuplées
            self.echo_telemetry.record_telemetry_event(
                kind="tool_call",
                tool_name="search",
                duration_ms=42,
                db_path=self.tel_path,
            )
            self.echo_audit.record_audit_event(
                event_type="settings.update",
                service="echo-admin-manager",
                actor_id="admin",
                resource="maintenance",
                action="update",
                db_path=self.aud_path,
                emit_stdout=False,
            )

            rs = self.client.get("/api/observability/status")
            self.assertEqual(rs.status_code, 200)
            ds = rs.get_json()
            self.assertEqual(ds["profile"], "economic")
            self.assertIn("storage", ds)
            for key in (
                "telemetry_bytes",
                "audit_bytes",
                "debug_logs_bytes",
                "debug_logs_files",
                "total_bytes",
                "budget_bytes",
            ):
                self.assertIn(key, ds["storage"])
            self.assertEqual(ds["storage"]["debug_logs_files"], 1)
            self.assertEqual(ds["counts"]["telemetry_events"], 1)
            self.assertEqual(ds["counts"]["audit_events"], 1)
            self.assertTrue(ds["otel_enabled"])
            self.assertEqual(ds["log_format"], "json")
            self.assertIn("last_seal", ds)

            rv = self.client.post("/api/observability/verify-audit")
            self.assertEqual(rv.status_code, 200)
            dv = rv.get_json()
            self.assertTrue(dv["valid"])

            rx = self.client.get("/api/observability/export-audit")
            self.assertEqual(rx.status_code, 200)
            self.assertEqual(rx.mimetype, "application/x-ndjson")
            self.assertIn("attachment", rx.headers.get("Content-Disposition", ""))
            lines = [json.loads(ln) for ln in rx.get_data(as_text=True).splitlines() if ln.strip()]
            self.assertGreaterEqual(len(lines), 2)
            self.assertEqual(lines[-1]["_type"], "audit_export_manifest")
            self.assertIn("manifest_hmac", lines[-1])
            self.assertEqual(lines[-1]["count"], 1)

    def test_observability_api_includes_auth_audit(self) -> None:
        self._login()
        auth_aud_path = os.path.join(self.tmpdir, "auth_audit.db")
        with patch.dict(os.environ, {"ECHO_AUDIT_HMAC_KEY": "test-hmac-key-sso"}), \
                patch.object(self.admin_settings_io, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.object(self.admin_routes, "OWUI_DATA_ROOT", self.tmpdir), \
                patch.object(self.admin_routes, "AUTH_AUDIT_DB_PATH", auth_aud_path), \
                patch.dict(self.admin_config.DIRS, {"debug_logs": self.dl_dir}), \
                patch.object(self.admin_routes, "read_host_env_dict", return_value={}), \
                patch.object(self.echo_telemetry, "get_telemetry_db_path", return_value=self.tel_path), \
                patch.object(self.echo_audit, "get_audit_db_path", return_value=self.aud_path):
            self.echo_audit.record_audit_event(
                event_type="settings.update",
                service="echo-admin-manager",
                actor_id="admin",
                resource="maintenance",
                action="update",
                db_path=self.aud_path,
                emit_stdout=False,
            )
            self.echo_audit.record_audit_event(
                event_type="auth.login.succeeded",
                service="echo-auth-manager",
                actor_id="alice",
                resource="sso",
                action="login",
                db_path=auth_aud_path,
                emit_stdout=False,
            )

            rs = self.client.get("/api/observability/status")
            self.assertEqual(rs.status_code, 200)
            ds = rs.get_json()
            self.assertEqual(ds["counts"]["audit_events"], 2)
            self.assertEqual(ds["counts"]["auth_audit_events"], 1)
            self.assertGreater(ds["storage"]["auth_audit_bytes"], 0)
            self.assertGreater(
                ds["storage"]["audit_bytes"], ds["storage"]["auth_audit_bytes"]
            )

            rv = self.client.post("/api/observability/verify-audit")
            self.assertEqual(rv.status_code, 200)
            dv = rv.get_json()
            self.assertTrue(dv["valid"])
            self.assertEqual(dv["checked"], 2)
            self.assertIn("audit", dv["sources"])
            self.assertIn("auth_audit", dv["sources"])

            rx_all = self.client.get("/api/observability/export-audit?source=all")
            self.assertEqual(rx_all.status_code, 200)
            lines_all = [
                json.loads(ln)
                for ln in rx_all.get_data(as_text=True).splitlines()
                if ln.strip()
            ]
            self.assertEqual(len(lines_all), 4)
            manifests_all = [
                ln for ln in lines_all if ln.get("_type") == "audit_export_manifest"
            ]
            self.assertEqual(len(manifests_all), 2)

            rx_sso = self.client.get("/api/observability/export-audit?source=auth_audit")
            self.assertEqual(rx_sso.status_code, 200)
            lines_sso = [
                json.loads(ln)
                for ln in rx_sso.get_data(as_text=True).splitlines()
                if ln.strip()
            ]
            self.assertEqual(len(lines_sso), 2)
            self.assertEqual(lines_sso[0]["event_type"], "auth.login.succeeded")
            self.assertEqual(lines_sso[1]["_type"], "audit_export_manifest")

            rx_aud = self.client.get("/api/observability/export-audit?source=audit")
            self.assertEqual(rx_aud.status_code, 200)
            lines_aud = [
                json.loads(ln)
                for ln in rx_aud.get_data(as_text=True).splitlines()
                if ln.strip()
            ]
            self.assertEqual(len(lines_aud), 2)
            self.assertEqual(lines_aud[0]["event_type"], "settings.update")
            self.assertEqual(lines_aud[1]["_type"], "audit_export_manifest")

            r_bad_src = self.client.get("/api/observability/export-audit?source=bogus")
            self.assertEqual(r_bad_src.status_code, 400)

            with closing(sqlite3.connect(auth_aud_path)) as conn:
                conn.execute("UPDATE audit_events SET action = 'tampered'")
                conn.commit()

            rv_bad = self.client.post("/api/observability/verify-audit")
            self.assertEqual(rv_bad.status_code, 200)
            dv_bad = rv_bad.get_json()
            self.assertFalse(dv_bad["valid"])
            self.assertTrue(
                any(str(err).startswith("auth_audit:") for err in dv_bad["errors"])
            )

    def test_dashboard_template_contains_observability_controls(self) -> None:
        html_src = self.admin_templates.HTML_DASHBOARD
        self.assertIn('name="observability_profile"', html_src)
        self.assertIn('id="observabilityCard"', html_src)
        self.assertIn("refreshObservabilityStatus", html_src)
        self.assertIn("verifyAuditChain", html_src)
        self.assertIn("/api/observability/export-audit", html_src)


if __name__ == "__main__":
    unittest.main()
