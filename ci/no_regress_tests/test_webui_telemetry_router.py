# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires du routeur /echo/v1/admin/telemetry, drift et pruning eval_runs."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import HTTPException
import importlib

ROOT = Path(__file__).resolve().parents[2]
LIBS_DIR = ROOT / "14-owui-libs"
ROUTER_PATH = (
    ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "telemetry.py"
)
ADMIN_DIR = ROOT / "20-docker-admin-manager"

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import load_telemetry_router as _shared_load_telemetry_router  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


MAIN_PY_PATH = ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "main.py"


ADMIN_SETTINGS_PATH = (
    ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "admin" / "Settings.svelte"
)


DASHBOARD_PATH = (
    ROOT
    / "16-docker-echo-webui"
    / "src"
    / "lib"
    / "components"
    / "admin"
    / "Analytics"
    / "Dashboard.svelte"
)


ADMIN_ANALYTICS_PAGE_PATH = (
    ROOT
    / "16-docker-echo-webui"
    / "src"
    / "routes"
    / "(app)"
    / "admin"
    / "analytics"
    / "+page.svelte"
)


def _load_telemetry_router():
    """Charge telemetry.py en isolant strictement les stubs open_webui via _test_stubs."""
    return _shared_load_telemetry_router("echo_telemetry_router_under_test", restore_sys_path=True)


def _import_echo_lib(name: str):
    """Importe une bibliothèque 14-owui-libs sans mutation durable de sys.path."""
    orig_path = list(sys.path)
    try:
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))
        return importlib.import_module(name)
    finally:
        sys.path[:] = orig_path


async def _collect_stream_text(response) -> str:
    parts = []
    async for chunk in response.body_iterator:
        if isinstance(chunk, bytes):
            parts.append(chunk.decode("utf-8"))
        else:
            parts.append(str(chunk))
    return "".join(parts)


class TestWebuiTelemetryRouter(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_telemetry_router()
        cls.echo_telemetry = _import_echo_lib("echo_telemetry")
        cls.echo_audit = _import_echo_lib("echo_audit")
        cls.admin_user = SimpleNamespace(role="admin", id="admin-1")
        cls.regular_user = SimpleNamespace(role="user", id="user-1")

    def _call_all_endpoints(self, user):
        mod = self.mod
        return (
            asyncio.run(mod.get_telemetry_summary(request=None, days=14, user=user)),
            asyncio.run(mod.get_telemetry_tools(request=None, days=14, limit=50, user=user)),
            asyncio.run(mod.get_telemetry_cascades(request=None, days=14, limit=50, user=user)),
            asyncio.run(
                mod.get_audit_events(
                    request=None,
                    limit=50,
                    offset=0,
                    event_type=None,
                    outcome=None,
                    actor_id=None,
                    since_ts=None,
                    until_ts=None,
                    user=user,
                )
            ),
            asyncio.run(mod.get_audit_verify(request=None, user=user)),
            asyncio.run(
                mod.export_audit_jsonl(
                    request=None,
                    start_ts=None,
                    end_ts=None,
                    event_type=None,
                    user=user,
                )
            ),
        )

    def test_01_admin_guard_rejects_user_and_allows_admin(self) -> None:
        mod = self.mod
        calls = [
            lambda: mod.get_telemetry_summary(request=None, days=14, user=self.regular_user),
            lambda: mod.get_telemetry_tools(
                request=None, days=14, limit=50, user=self.regular_user
            ),
            lambda: mod.get_telemetry_cascades(
                request=None, days=14, limit=50, user=self.regular_user
            ),
            lambda: mod.get_audit_events(
                request=None,
                limit=50,
                offset=0,
                event_type=None,
                outcome=None,
                actor_id=None,
                since_ts=None,
                until_ts=None,
                user=self.regular_user,
            ),
            lambda: mod.get_audit_verify(request=None, user=self.regular_user),
            lambda: mod.export_audit_jsonl(
                request=None,
                start_ts=None,
                end_ts=None,
                event_type=None,
                user=self.regular_user,
            ),
        ]
        for factory in calls:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(factory())
            self.assertEqual(ctx.exception.status_code, 403)

        with tempfile.TemporaryDirectory() as tmpdir:
            tel_path = os.path.join(tmpdir, "telemetry.db")
            aud_path = os.path.join(tmpdir, "audit.db")
            with (
                patch.object(mod, "get_telemetry_db_path", return_value=tel_path),
                patch.object(mod, "get_audit_db_path", return_value=aud_path),
            ):
                results = self._call_all_endpoints(self.admin_user)
                self.assertEqual(results[0]["window_days"], 14)
                self.assertFalse(results[0]["db_exists"])

    def test_02_missing_databases_do_not_create_files(self) -> None:
        mod = self.mod
        with tempfile.TemporaryDirectory() as tmpdir:
            tel_path = os.path.join(tmpdir, "telemetry.db")
            aud_path = os.path.join(tmpdir, "audit.db")
            with (
                patch.dict(os.environ, {"ECHO_BASE_DATA_DIR": tmpdir}, clear=False),
                patch.object(mod, "get_telemetry_db_path", return_value=tel_path),
                patch.object(mod, "get_audit_db_path", return_value=aud_path),
            ):
                summary, tools, cascades, audit, verify, export_resp = self._call_all_endpoints(
                    self.admin_user
                )
                export_text = asyncio.run(_collect_stream_text(export_resp))

            self.assertFalse(summary["db_exists"])
            self.assertEqual(summary["db_size_bytes"], 0)
            self.assertFalse(tools["db_exists"])
            self.assertEqual(tools["tools"], [])
            self.assertFalse(cascades["db_exists"])
            self.assertEqual(cascades["cascades"], [])
            self.assertEqual(cascades["recent_errors"], [])
            self.assertFalse(audit["db_exists"])
            self.assertEqual(audit["total"], 0)
            self.assertEqual(audit["events"], [])
            self.assertEqual(audit["seals"], [])
            self.assertFalse(verify["db_exists"])
            self.assertTrue(verify["valid"])
            self.assertEqual(verify["hmac_mode"], "absent")
            self.assertEqual(verify["seals_checked"], 0)
            self.assertEqual(verify["events_checked"], 0)
            self.assertEqual(verify["errors"], [])

            lines = [line for line in export_text.splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            manifest = json.loads(lines[0])
            self.assertEqual(manifest["_type"], "audit_export_manifest")
            self.assertEqual(manifest["count"], 0)
            self.assertIsNone(manifest["first_seq"])
            self.assertIsNone(manifest["last_seq"])
            self.assertTrue(manifest["empty"])

            self.assertFalse(os.path.exists(tel_path))
            self.assertFalse(os.path.exists(aud_path))

    def test_03_populated_telemetry_summary_tools_and_cascades(self) -> None:
        mod = self.mod
        et = self.echo_telemetry
        with tempfile.TemporaryDirectory() as tmpdir:
            tel_path = os.path.join(tmpdir, "telemetry.db")
            et.ensure_telemetry_db(tel_path)
            now = time.time()
            today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")

            self.assertTrue(
                et.record_telemetry_event(
                    kind="llm_turn",
                    engine_id="gemini_codeassist",
                    model_id="gemini-4-neon",
                    thinking_level="medium",
                    input_tokens=1000,
                    cached_tokens=400,
                    output_tokens=200,
                    reasoning_tokens=50,
                    cost_usd=0.01,
                    duration_ms=1200,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )
            self.assertTrue(
                et.record_telemetry_event(
                    kind="subagent_slice",
                    engine_id="gemini_codeassist",
                    model_id="gemini-helium",
                    thinking_level="high",
                    input_tokens=500,
                    cached_tokens=0,
                    output_tokens=100,
                    reasoning_tokens=0,
                    cost_usd=0.005,
                    duration_ms=800,
                    status="error",
                    error_code="RATE_LIMIT",
                    ts=now,
                    db_path=tel_path,
                )
            )
            self.assertTrue(
                et.record_telemetry_event(
                    kind="tool_call",
                    tool_name="read_file",
                    duration_ms=100,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )
            self.assertTrue(
                et.record_telemetry_event(
                    kind="tool_call",
                    tool_name="run_cmd",
                    duration_ms=300,
                    status="error",
                    error_code="TIMEOUT",
                    ts=now,
                    db_path=tel_path,
                )
            )
            self.assertTrue(
                et.record_telemetry_event(
                    kind="cognitive_cascade",
                    engine_id="gemini_codeassist",
                    model_id="gemini-4-neon",
                    thinking_level="high",
                    duration_ms=50,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )
            self.assertTrue(
                et.record_telemetry_event(
                    kind="compaction",
                    duration_ms=150,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )

            with contextlib.closing(sqlite3.connect(tel_path)) as conn:
                conn.execute(
                    "INSERT INTO telemetry_daily_rollups ("
                    "day, kind, engine_id, model_id, tool_name, user_id, events_count, "
                    "error_count, input_tokens, cached_tokens, output_tokens, reasoning_tokens, "
                    "cost_usd, total_duration_ms, max_duration_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (today, "tool_call", "", "", "read_file", "u1", 3, 1, 0, 0, 0, 0, 0.0, 600, 350),
                )
                conn.execute(
                    "INSERT INTO telemetry_daily_rollups ("
                    "day, kind, engine_id, model_id, tool_name, user_id, events_count, "
                    "error_count, input_tokens, cached_tokens, output_tokens, reasoning_tokens, "
                    "cost_usd, total_duration_ms, max_duration_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        today,
                        "llm_turn",
                        "gemini_codeassist",
                        "gemini-4-neon",
                        "",
                        "u1",
                        1,
                        0,
                        1000,
                        600,
                        300,
                        50,
                        0.02,
                        1000,
                        1000,
                    ),
                )
                conn.commit()

            with (
                patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel:4317"}, clear=False),
                patch.object(mod, "get_telemetry_db_path", return_value=tel_path),
            ):
                summary = asyncio.run(
                    mod.get_telemetry_summary(request=None, days=14, user=self.admin_user)
                )
                tools = asyncio.run(
                    mod.get_telemetry_tools(request=None, days=14, limit=50, user=self.admin_user)
                )
                cascades = asyncio.run(
                    mod.get_telemetry_cascades(request=None, days=14, limit=50, user=self.admin_user)
                )

            self.assertTrue(summary["db_exists"])
            self.assertGreater(summary["db_size_bytes"], 0)
            self.assertTrue(summary["otel_enabled"])
            t = summary["totals"]
            self.assertEqual(t["events_count"], 10)
            self.assertEqual(t["error_count"], 3)
            self.assertEqual(t["llm_turns"], 2)
            self.assertEqual(t["subagent_slices"], 1)
            self.assertEqual(t["tool_calls"], 5)
            self.assertEqual(t["cognitive_cascades"], 1)
            self.assertEqual(t["compactions"], 1)
            self.assertEqual(t["input_tokens"], 2500)
            self.assertEqual(t["cached_tokens"], 1000)
            self.assertEqual(t["cache_hit_rate"], 0.4)
            self.assertEqual(t["output_tokens"], 600)
            self.assertEqual(t["reasoning_tokens"], 100)
            self.assertEqual(t["cost_usd"], 0.035)
            self.assertEqual(t["avg_duration_ms"], 420.0)

            self.assertEqual(len(summary["by_engine"]), 2)
            top_eng = summary["by_engine"][0]
            self.assertEqual(top_eng["model_id"], "gemini-4-neon")
            self.assertEqual(top_eng["events_count"], 2)
            self.assertEqual(top_eng["input_tokens"], 2000)
            self.assertEqual(top_eng["cached_tokens"], 1000)
            self.assertEqual(top_eng["cost_usd"], 0.03)
            self.assertEqual(top_eng["avg_duration_ms"], 1100.0)

            tools_by_name = {item["tool_name"]: item for item in tools["tools"]}
            self.assertEqual(tools_by_name["read_file"]["calls"], 4)
            self.assertEqual(tools_by_name["read_file"]["errors"], 1)
            self.assertEqual(tools_by_name["read_file"]["error_rate"], 0.25)
            self.assertEqual(tools_by_name["read_file"]["avg_duration_ms"], 175.0)
            self.assertEqual(tools_by_name["read_file"]["max_duration_ms"], 350)
            self.assertEqual(tools_by_name["run_cmd"]["calls"], 1)
            self.assertEqual(tools_by_name["run_cmd"]["errors"], 1)
            self.assertEqual(tools_by_name["run_cmd"]["error_rate"], 1.0)

            self.assertEqual(len(cascades["cascades"]), 2)
            self.assertEqual(len(cascades["recent_errors"]), 2)
            error_codes = {err["error_code"] for err in cascades["recent_errors"]}
            self.assertEqual(error_codes, {"RATE_LIMIT", "TIMEOUT"})

    def test_04_populated_audit_list_verify_and_export(self) -> None:
        mod = self.mod
        ea = self.echo_audit
        with tempfile.TemporaryDirectory() as tmpdir:
            aud_path = os.path.join(tmpdir, "audit.db")
            base_ts = time.time() - 60.0
            ea.record_audit_event(
                event_type="auth.login",
                service="auth-manager",
                actor_id="alice",
                action="login",
                outcome="ok",
                ts=base_ts,
                db_path=aud_path,
                emit_stdout=False,
            )
            ea.record_audit_event(
                event_type="admin.config",
                service="echo-webui",
                actor_id="bob",
                action="update",
                outcome="denied",
                ts=base_ts + 10.0,
                db_path=aud_path,
                emit_stdout=False,
            )
            ea.record_audit_event(
                event_type="auth.logout",
                service="auth-manager",
                actor_id="alice",
                action="logout",
                outcome="ok",
                ts=base_ts + 20.0,
                db_path=aud_path,
                emit_stdout=False,
            )

            with patch.object(mod, "get_audit_db_path", return_value=aud_path):
                verify = asyncio.run(mod.get_audit_verify(request=None, user=self.admin_user))
                self.assertTrue(verify["db_exists"])
                self.assertTrue(verify["valid"])
                self.assertGreaterEqual(verify["events_checked"], 3)

                page1 = asyncio.run(
                    mod.get_audit_events(
                        request=None,
                        limit=2,
                        offset=0,
                        event_type=None,
                        outcome=None,
                        actor_id=None,
                        since_ts=None,
                        until_ts=None,
                        user=self.admin_user,
                    )
                )
                self.assertTrue(page1["db_exists"])
                self.assertEqual(page1["total"], 3)
                self.assertEqual(len(page1["events"]), 2)
                self.assertGreater(page1["events"][0]["seq"], page1["events"][1]["seq"])

                page2 = asyncio.run(
                    mod.get_audit_events(
                        request=None,
                        limit=2,
                        offset=2,
                        event_type=None,
                        outcome=None,
                        actor_id=None,
                        since_ts=None,
                        until_ts=None,
                        user=self.admin_user,
                    )
                )
                self.assertEqual(len(page2["events"]), 1)

                filtered = asyncio.run(
                    mod.get_audit_events(
                        request=None,
                        limit=50,
                        offset=0,
                        event_type="admin.config",
                        outcome="denied",
                        actor_id=None,
                        since_ts=None,
                        until_ts=None,
                        user=self.admin_user,
                    )
                )
                self.assertEqual(filtered["total"], 1)
                self.assertEqual(filtered["events"][0]["actor_id"], "bob")

                export_resp = asyncio.run(
                    mod.export_audit_jsonl(
                        request=None,
                        start_ts=None,
                        end_ts=None,
                        event_type=None,
                        user=self.admin_user,
                    )
                )
                self.assertEqual(export_resp.media_type, "application/x-ndjson")
                self.assertIn(
                    "echo-audit-export.jsonl", export_resp.headers.get("Content-Disposition", "")
                )
                self.assertEqual(export_resp.headers.get("Cache-Control"), "no-store")
                export_text = asyncio.run(_collect_stream_text(export_resp))
                records = [json.loads(line) for line in export_text.splitlines() if line.strip()]
                self.assertEqual(len(records), 4)
                self.assertEqual(records[-1]["_type"], "audit_export_manifest")
                self.assertEqual(records[-1]["count"], 3)

                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(
                        mod.export_audit_jsonl(
                            request=None,
                            start_ts=200.0,
                            end_ts=100.0,
                            event_type=None,
                            user=self.admin_user,
                        )
                    )
                self.assertEqual(ctx.exception.status_code, 400)

                # Vérifie l'exposition de audit_seals
                with contextlib.closing(sqlite3.connect(aud_path)) as conn:
                    conn.execute(
                        "INSERT INTO audit_seals (sealed_at, first_seq, last_seq, event_count, "
                        "first_hash, last_hash, seal_hmac, reason) VALUES (?,?,?,?,?,?,?,?)",
                        (base_ts + 30.0, 1, 1, 1, "a" * 64, "b" * 64, "c" * 64, "test_seal"),
                    )
                    conn.commit()
                with_seals = asyncio.run(
                    mod.get_audit_events(
                        request=None,
                        limit=50,
                        offset=0,
                        event_type=None,
                        outcome=None,
                        actor_id=None,
                        since_ts=None,
                        until_ts=None,
                        user=self.admin_user,
                    )
                )
                self.assertEqual(len(with_seals["seals"]), 1)
                self.assertEqual(with_seals["seals"][0]["reason"], "test_seal")

    def test_05_static_webui_wiring(self) -> None:
        main_src = MAIN_PY_PATH.read_text(encoding="utf-8")
        self.assertIn("telemetry as echo_telemetry_router", main_src)
        self.assertIn("prefix='/echo/v1/admin/telemetry'", main_src)

        dashboard_src = DASHBOARD_PATH.read_text(encoding="utf-8")
        self.assertIn("EchoCortexAuditPanel", dashboard_src)
        self.assertIn("analyticsView === 'cortex'", dashboard_src)

        settings_src = ADMIN_SETTINGS_PATH.read_text(encoding="utf-8")
        self.assertIn("import Analytics from './Analytics.svelte';", settings_src)
        self.assertIn("<Analytics />", settings_src)
        self.assertIn("<EchoCortexAuditPanel />", settings_src)
        self.assertIn('href="/admin/settings/observability"', settings_src)
        self.assertIn("'observability'", settings_src)

        analytics_page_src = ADMIN_ANALYTICS_PAGE_PATH.read_text(encoding="utf-8")
        self.assertIn("'/admin/settings/observability'", analytics_page_src)

        route_paths = {route.path for route in self.mod.router.routes}
        self.assertEqual(
            route_paths,
            {
                "/summary",
                "/tools",
                "/cascades",
                "/drift",
                "/audit",
                "/audit/verify",
                "/audit/export",
                "/pricing",
                "/pricing/sync",
                "/evals/scenarios",
                "/evals/run",
                "/evals/runs",
                "/evals/runs/{run_id}",
                "/evals/bridge/sessions",
                "/evals/bridge/sessions/{token_id}",
            },
        )

    def test_06_by_engine_marks_unknown_engine_with_positive_cost_as_payg(self) -> None:
        mod = self.mod
        et = self.echo_telemetry
        with tempfile.TemporaryDirectory() as tmpdir:
            tel_path = os.path.join(tmpdir, "telemetry.db")
            et.ensure_telemetry_db(tel_path)
            now = time.time()
            self.assertTrue(
                et.record_telemetry_event(
                    kind="llm_turn",
                    engine_id="legacy-unknown-payg",
                    model_id="custom-paid-model",
                    input_tokens=100,
                    output_tokens=50,
                    cost_usd=0.05,
                    duration_ms=250,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )
            self.assertTrue(
                et.record_telemetry_event(
                    kind="llm_turn",
                    engine_id="legacy-unknown-free",
                    model_id="custom-free-model",
                    input_tokens=100,
                    output_tokens=50,
                    cost_usd=0.0,
                    duration_ms=150,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )
            with patch.object(mod, "get_telemetry_db_path", return_value=tel_path):
                summary = asyncio.run(
                    mod.get_telemetry_summary(request=None, days=14, user=self.admin_user)
                )
            by_eid = {item["engine_id"]: item for item in summary["by_engine"]}
            self.assertTrue(by_eid["legacy-unknown-payg"]["is_payg"])
            self.assertFalse(by_eid["legacy-unknown-free"]["is_payg"])


def _insert_eval_run(db_path: str, run_id: str, created_at: float) -> None:
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO eval_runs (run_id, created_at, engine_id, logical_model) "
            "VALUES (?, ?, ?, ?)",
            (run_id, created_at, "gemini", "MODEL_APOLLO"),
        )
        conn.commit()


class TestTelemetryDriftAndEvalPruning(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Maintient 14-owui-libs dans sys.path pour les imports lazy (ex: echo_pkce_server).
        cls._orig_sys_path = list(sys.path)
        cls._saved_admin_mods = {
            k: sys.modules[k]
            for k in list(sys.modules)
            if k in ("core", "routes", "services", "templates") or
            k.startswith(("core.", "routes.", "services.", "templates."))
        }
        for k in cls._saved_admin_mods:
            sys.modules.pop(k, None)

        for p in (str(LIBS_DIR), str(ADMIN_DIR)):
            if p not in sys.path:
                sys.path.insert(0, p)

        cls.echo_telemetry = importlib.import_module("echo_telemetry")
        cls.admin_pruning = importlib.import_module("services.semantic_pruning")
        cls.router_mod = _load_telemetry_router()
        cls.admin_user = SimpleNamespace(role="admin", id="admin-1")
        cls.regular_user = SimpleNamespace(role="user", id="user-1")

    @classmethod
    def tearDownClass(cls) -> None:
        for k in list(sys.modules):
            if k in ("core", "routes", "services", "templates") or k.startswith(
                ("core.", "routes.", "services.", "templates.")
            ):
                sys.modules.pop(k, None)
        sys.modules.update(cls._saved_admin_mods)
        sys.path[:] = cls._orig_sys_path

    def test_01_ensure_db_creates_eval_runs_and_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            self.echo_telemetry.ensure_telemetry_db(db_path)
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                indexes = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    )
                }
            self.assertIn("eval_runs", tables)
            self.assertIn("idx_eval_runs_ts", indexes)
            self.assertTrue(self.echo_telemetry.is_eval_chat_id("local:eval_run123"))
            self.assertFalse(self.echo_telemetry.is_eval_chat_id("chat-normal-1"))

    def test_02_rollup_excludes_eval_events_but_ttl_purges_them(self) -> None:
        now_ts = 1_770_000_000.0
        old_ts = now_ts - 20 * 86400.0
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            self.echo_telemetry.ensure_telemetry_db(db_path)
            self.echo_telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini",
                model_id="MODEL_APOLLO",
                chat_id="prod-chat-1",
                input_tokens=100,
                output_tokens=20,
                ts=old_ts,
                db_path=db_path,
            )
            self.echo_telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini",
                model_id="MODEL_APOLLO",
                chat_id="local:eval_run_1",
                input_tokens=999,
                output_tokens=99,
                ts=old_ts,
                db_path=db_path,
            )

            res = self.echo_telemetry.rollup_and_prune_telemetry(
                retention_days=14, db_path=db_path, now_ts=now_ts
            )
            self.assertEqual(res["deleted_ttl"], 2)
            self.assertIn("eval_runs_deleted", res)

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                remaining = conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0]
                rollup_row = conn.execute(
                    "SELECT SUM(events_count), SUM(input_tokens) FROM telemetry_daily_rollups"
                ).fetchone()
            self.assertEqual(remaining, 0)
            self.assertEqual(rollup_row, (1, 100))

    def test_03_prune_eval_runs_ttl_and_fifo_cap(self) -> None:
        now_ts = 1_770_000_000.0
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            self.echo_telemetry.ensure_telemetry_db(db_path)
            _insert_eval_run(db_path, "expired", now_ts - 40 * 86400.0)
            for idx in range(5):
                _insert_eval_run(db_path, f"run_{idx}", now_ts - (5 - idx) * 3600.0)

            deleted = self.echo_telemetry.prune_eval_runs(
                retention_days=30, max_runs=3, db_path=db_path, now_ts=now_ts
            )
            self.assertEqual(deleted, 3)

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                kept = [
                    r[0]
                    for r in conn.execute(
                        "SELECT run_id FROM eval_runs ORDER BY created_at DESC"
                    )
                ]
            self.assertEqual(kept, ["run_4", "run_3", "run_2"])

            deleted_all = self.echo_telemetry.prune_eval_runs(
                retention_days=30, max_runs=0, db_path=db_path, now_ts=now_ts
            )
            self.assertEqual(deleted_all, 3)

    def test_04_prune_orphaned_eval_chat_dirs(self) -> None:
        now_ts = 1_770_000_000.0
        with tempfile.TemporaryDirectory() as tmpdir:
            chats_dir = os.path.join(tmpdir, "u1", "chats")
            old_eval = os.path.join(chats_dir, "localeval_old")
            fresh_eval = os.path.join(chats_dir, "localeval_fresh")
            normal_chat = os.path.join(chats_dir, "normal_chat_1")
            for p in (old_eval, fresh_eval, normal_chat):
                os.makedirs(p, exist_ok=True)
            os.utime(old_eval, (now_ts - 90000.0, now_ts - 90000.0))
            os.utime(fresh_eval, (now_ts - 3600.0, now_ts - 3600.0))
            os.utime(normal_chat, (now_ts - 90000.0, now_ts - 90000.0))

            res = self.admin_pruning.prune_orphaned_eval_chat_dirs(
                users_root=tmpdir, max_age_sec=86400.0, now_ts=now_ts
            )
            self.assertEqual(res, {"deleted_dirs": 1})
            self.assertFalse(os.path.exists(old_eval))
            self.assertTrue(os.path.exists(fresh_eval))
            self.assertTrue(os.path.exists(normal_chat))

    def test_05_summary_tools_cascades_exclude_eval_events(self) -> None:
        now_ts = time.time()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            self.echo_telemetry.ensure_telemetry_db(db_path)
            # Evénements prod
            self.echo_telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini",
                model_id="MODEL_APOLLO",
                chat_id="prod-1",
                input_tokens=50,
                output_tokens=10,
                ts=now_ts - 60,
                db_path=db_path,
            )
            self.echo_telemetry.record_telemetry_event(
                kind="tool_call",
                tool_name="read_file",
                chat_id="prod-1",
                status="error",
                error_code="ENOENT",
                ts=now_ts - 50,
                db_path=db_path,
            )
            # Evénements eval (à exclure)
            self.echo_telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini",
                model_id="MODEL_APOLLO",
                chat_id="local:eval_abc",
                input_tokens=5000,
                output_tokens=500,
                ts=now_ts - 40,
                db_path=db_path,
            )
            self.echo_telemetry.record_telemetry_event(
                kind="tool_call",
                tool_name="eval_only_tool",
                chat_id="local:eval_abc",
                status="error",
                error_code="EVAL_ERR",
                ts=now_ts - 30,
                db_path=db_path,
            )

            with patch.object(self.router_mod, "get_telemetry_db_path", return_value=db_path):
                summary = asyncio.run(
                    self.router_mod.get_telemetry_summary(
                        request=None, days=7, currency="USD", user=self.admin_user
                    )
                )
                tools = asyncio.run(
                    self.router_mod.get_telemetry_tools(
                        request=None, days=7, limit=50, user=self.admin_user
                    )
                )
                cascades = asyncio.run(
                    self.router_mod.get_telemetry_cascades(
                        request=None, days=7, limit=50, user=self.admin_user
                    )
                )

            self.assertEqual(summary["totals"]["llm_turns"], 1)
            self.assertEqual(summary["totals"]["input_tokens"], 50)
            self.assertEqual([t["tool_name"] for t in tools["tools"]], ["read_file"])
            self.assertEqual(len(cascades["cascades"]), 1)
            self.assertEqual(len(cascades["recent_errors"]), 1)
            self.assertEqual(cascades["recent_errors"][0]["chat_id"], "prod-1")

    def test_06_drift_endpoint_metrics_alerts_and_reasoning(self) -> None:
        now_ts = time.time()
        cur_ts = now_ts - 3600.0
        prev_ts = now_ts - 9 * 86400.0
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            self.echo_telemetry.ensure_telemetry_db(db_path)

            # Fenêtre précédente (10 tours, 10 appels outils ok, 0 cascades, ratio raisonnement 0.2)
            for idx in range(10):
                self.echo_telemetry.record_telemetry_event(
                    kind="llm_turn",
                    engine_id="gemini",
                    model_id="MODEL_APOLLO",
                    chat_id="prod-prev",
                    output_tokens=100,
                    reasoning_tokens=20,
                    ts=prev_ts + idx,
                    db_path=db_path,
                )
                self.echo_telemetry.record_telemetry_event(
                    kind="tool_call",
                    tool_name="search",
                    chat_id="prod-prev",
                    trace_id=f"prev_t_{idx}",
                    status="ok",
                    ts=prev_ts + idx,
                    db_path=db_path,
                )

            # Fenêtre courante : 10 tours (ratio 0.5 -> delta +150% -> alert=True),
            # 20 outils dont 4 erreurs (taux 0.2 -> alert=True, outils/tour 2.0 -> delta +100% -> alert=True),
            # 3 erreurs sur trace_id "loop_1" -> loop_traces_count=1 -> alert=True,
            # 4 cascades (taux 0.4 -> alert=True).
            for idx in range(10):
                self.echo_telemetry.record_telemetry_event(
                    kind="llm_turn",
                    engine_id="gemini",
                    model_id="MODEL_APOLLO",
                    chat_id="prod-cur",
                    output_tokens=100,
                    reasoning_tokens=50,
                    ts=cur_ts + idx,
                    db_path=db_path,
                )
            for idx in range(16):
                self.echo_telemetry.record_telemetry_event(
                    kind="tool_call",
                    tool_name="search",
                    chat_id="prod-cur",
                    trace_id=f"cur_ok_{idx}",
                    status="ok",
                    ts=cur_ts + idx,
                    db_path=db_path,
                )
            for idx in range(3):
                self.echo_telemetry.record_telemetry_event(
                    kind="tool_call",
                    tool_name="search",
                    chat_id="prod-cur",
                    trace_id="loop_1",
                    status="error",
                    ts=cur_ts + 20 + idx,
                    db_path=db_path,
                )
            self.echo_telemetry.record_telemetry_event(
                kind="tool_call",
                tool_name="search",
                chat_id="prod-cur",
                trace_id="single_err",
                status="error",
                ts=cur_ts + 30,
                db_path=db_path,
            )
            for idx in range(4):
                self.echo_telemetry.record_telemetry_event(
                    kind="cognitive_cascade",
                    engine_id="gemini",
                    model_id="MODEL_APOLLO",
                    chat_id="prod-cur",
                    ts=cur_ts + 40 + idx,
                    db_path=db_path,
                )
            # Evénement eval ignoré
            self.echo_telemetry.record_telemetry_event(
                kind="tool_call",
                tool_name="search",
                chat_id="local:eval_xyz",
                trace_id="eval_loop",
                status="error",
                ts=cur_ts + 50,
                db_path=db_path,
            )

            with patch.object(self.router_mod, "get_telemetry_db_path", return_value=db_path):
                drift = asyncio.run(
                    self.router_mod.get_telemetry_drift(
                        request=None, days=7, user=self.admin_user
                    )
                )

            self.assertTrue(drift["db_exists"])
            self.assertEqual(drift["window_days"], 7)
            self.assertEqual(drift["current"]["llm_turns"], 10)
            self.assertEqual(drift["current"]["tool_calls"], 20)
            self.assertEqual(drift["current"]["tool_errors"], 4)
            self.assertEqual(drift["current"]["loop_traces"], 1)
            self.assertEqual(drift["previous"]["llm_turns"], 10)
            self.assertEqual(drift["previous"]["tool_calls"], 10)

            metrics = drift["metrics"]
            self.assertEqual(metrics["tool_error_rate"]["current"], 0.2)
            self.assertEqual(metrics["tool_error_rate"]["previous"], 0.0)
            self.assertIsNone(metrics["tool_error_rate"]["delta_pct"])
            self.assertTrue(metrics["tool_error_rate"]["alert"])

            self.assertEqual(metrics["loop_traces_count"]["current"], 1)
            self.assertTrue(metrics["loop_traces_count"]["alert"])

            self.assertEqual(metrics["tools_per_turn"]["current"], 2.0)
            self.assertEqual(metrics["tools_per_turn"]["previous"], 1.0)
            self.assertEqual(metrics["tools_per_turn"]["delta_pct"], 100.0)
            self.assertTrue(metrics["tools_per_turn"]["alert"])

            self.assertEqual(metrics["subagents_per_turn"]["current"], 0.0)
            self.assertFalse(metrics["subagents_per_turn"]["alert"])

            self.assertEqual(metrics["cascade_rate"]["current"], 0.4)
            self.assertTrue(metrics["cascade_rate"]["alert"])

            self.assertEqual(len(drift["reasoning_by_model"]), 1)
            r0 = drift["reasoning_by_model"][0]
            self.assertEqual(r0["engine_id"], "gemini")
            self.assertEqual(r0["model_id"], "MODEL_APOLLO")
            self.assertEqual(r0["current_ratio"], 0.5)
            self.assertEqual(r0["previous_ratio"], 0.2)
            self.assertEqual(r0["delta_pct"], 150.0)
            self.assertTrue(r0["alert"])

    def test_07_drift_admin_guard_rejects_regular_user_and_handles_missing_db(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                self.router_mod.get_telemetry_drift(
                    request=None, days=7, user=self.regular_user
                )
            )
        self.assertEqual(ctx.exception.status_code, 403)

        with tempfile.TemporaryDirectory() as tmpdir:
            missing = os.path.join(tmpdir, "telemetry.db")
            with patch.object(self.router_mod, "get_telemetry_db_path", return_value=missing):
                drift = asyncio.run(
                    self.router_mod.get_telemetry_drift(
                        request=None, days=7, user=self.admin_user
                    )
                )
            self.assertFalse(drift["db_exists"])
            self.assertEqual(drift["reasoning_by_model"], [])
            self.assertEqual(drift["metrics"]["loop_traces_count"]["current"], 0)
            self.assertFalse(os.path.exists(missing))


if __name__ == "__main__":
    unittest.main()
