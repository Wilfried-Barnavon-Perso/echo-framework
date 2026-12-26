# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires observabilité : logger, télémétrie, audit, Cortex, Compose et workers."""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import contextlib
import hashlib
import hmac
import json
import logging
import time
from unittest.mock import patch
import httpx
import ast
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
OWUI_LIBS_DIR = REPO_ROOT / "14-owui-libs"

if str(OWUI_LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(OWUI_LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_audit  # noqa: E402
import echo_crypto  # noqa: E402
import echo_http  # noqa: E402
import echo_logger  # noqa: E402
import echo_telemetry  # noqa: E402
from echo_constants import ECHO_SUBAGENT_CONTEXT, ECHO_TURN_CONTEXT  # noqa: E402
from echo_telemetry import EchoTraceASGIMiddleware  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


ENV_PY_PATH = REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "env.py"


ORCHESTRATOR_PATH = REPO_ROOT / "10-owui-pipes" / "echo_orchestrator.py"


SUBAGENT_HUB_PATH = OWUI_LIBS_DIR / "echo_subagent_hub.py"


MIDDLEWARE_PATH = (
    REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "utils" / "middleware.py"
)


def _extract_auto_otel_snippet() -> str:
    src = ENV_PY_PATH.read_text(encoding="utf-8")
    m = re.search(
        r"(OTEL_EXPORTER_OTLP_ENDPOINT\s*=.*?ENABLE_OTEL_LOGS\s*=[^\n]*)",
        src,
        re.DOTALL,
    )
    if not m:
        raise AssertionError("Bloc Auto-OTel introuvable dans env.py")
    return m.group(1)


def _eval_auto_otel(env_map: dict[str, str]) -> dict[str, object]:
    snippet = _extract_auto_otel_snippet()

    class _FakeOS:
        @staticmethod
        def getenv(key: str, default: str | None = None) -> str | None:
            return env_map.get(key, default)

    ns: dict[str, object] = {"os": _FakeOS}
    exec(compile(snippet, str(ENV_PY_PATH), "exec"), ns)
    return ns


class TestEnvAutoOtel(unittest.TestCase):
    def test_absent_disables_all(self) -> None:
        ns = _eval_auto_otel({})
        self.assertEqual(ns["OTEL_EXPORTER_OTLP_ENDPOINT"], "")
        self.assertFalse(ns["ENABLE_OTEL"])
        self.assertFalse(ns["ENABLE_OTEL_TRACES"])
        self.assertFalse(ns["ENABLE_OTEL_METRICS"])
        self.assertFalse(ns["ENABLE_OTEL_LOGS"])

    def test_empty_disables_all(self) -> None:
        ns = _eval_auto_otel({"OTEL_EXPORTER_OTLP_ENDPOINT": ""})
        self.assertFalse(ns["ENABLE_OTEL"])
        self.assertFalse(ns["ENABLE_OTEL_TRACES"])
        self.assertFalse(ns["ENABLE_OTEL_METRICS"])

    def test_whitespace_disables_all(self) -> None:
        ns = _eval_auto_otel({"OTEL_EXPORTER_OTLP_ENDPOINT": "   "})
        self.assertEqual(ns["OTEL_EXPORTER_OTLP_ENDPOINT"], "")
        self.assertFalse(ns["ENABLE_OTEL"])
        self.assertFalse(ns["ENABLE_OTEL_TRACES"])
        self.assertFalse(ns["ENABLE_OTEL_METRICS"])

    def test_endpoint_enables_traces_and_metrics_only(self) -> None:
        ns = _eval_auto_otel({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel:4317"})
        self.assertEqual(ns["OTEL_EXPORTER_OTLP_ENDPOINT"], "http://otel:4317")
        self.assertTrue(ns["ENABLE_OTEL"])
        self.assertTrue(ns["ENABLE_OTEL_TRACES"])
        self.assertTrue(ns["ENABLE_OTEL_METRICS"])
        self.assertFalse(ns["ENABLE_OTEL_LOGS"])

    def test_explicit_false_overrides_auto_otel(self) -> None:
        ns = _eval_auto_otel(
            {
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel:4317",
                "ENABLE_OTEL": "false",
            }
        )
        self.assertFalse(ns["ENABLE_OTEL"])
        self.assertTrue(ns["ENABLE_OTEL_TRACES"])
        self.assertTrue(ns["ENABLE_OTEL_METRICS"])


class TestEchoToolObservability(unittest.TestCase):
    def test_is_audit_sensitive_tool(self) -> None:
        from echo_constants import is_audit_sensitive_tool

        for name in (
            "run_shell_command",
            "terminal_foo",
            "sftp_put",
            "vault_read",
            "manage_sandbox",
            "manage_terminal",
            "manage_sftp",
            "manage_identity",
            "create_codex",
            "edit_codex",
            "delete_codex",
            "observe_desktop",
            "delegate_desktop_agent",
            "call_mcp_function",
            "call_api",
            "manage_n8n_workflow",
        ):
            self.assertTrue(is_audit_sensitive_tool(name), f"{name} devrait être sensible")
        for name in (
            "get_weather",
            "search_web",
            "",
            "read_codex",
            "list_codex",
            "list_identities",
        ):
            self.assertFalse(is_audit_sensitive_tool(name), f"{name} ne devrait pas être sensible")

    def test_tool_telemetry_and_audit_ledger(self) -> None:
        import echo_audit
        import echo_telemetry
        from echo_core import echo_tool

        with tempfile.TemporaryDirectory() as tmp_dir:
            tel_db = os.path.join(tmp_dir, "telemetry.db")
            aud_db = os.path.join(tmp_dir, "audit.db")

            with (
                mock.patch.object(echo_telemetry, "ECHO_BASE_DATA_DIR", tmp_dir),
                mock.patch.object(echo_audit, "ECHO_BASE_DATA_DIR", tmp_dir),
                mock.patch.dict(os.environ, {"ECHO_AUDIT_HMAC_KEY": "test-lot3-hmac-key"}, clear=False),
            ):
                echo_telemetry._INIT_PATHS.discard(os.path.abspath(tel_db))
                echo_audit._INIT_PATHS.discard(os.path.abspath(aud_db))

                @echo_tool
                def get_weather(city: str = "Paris") -> str:
                    return f"soleil à {city}"

                @echo_tool
                async def search_web(query: str = "echo") -> str:
                    return f"résultat:{query}"

                @echo_tool
                def run_shell_command(cmd: str = "") -> str:
                    return "ok"

                @echo_tool
                def boom_tool() -> str:
                    raise ValueError("échec simulé")

                self.assertEqual(get_weather(city="Lyon")["text"], "soleil à Lyon")
                self.assertEqual(asyncio.run(search_web(query="test"))["text"], "résultat:test")

                # Avant tout outil sensible : 0 entrée d'audit
                self.assertFalse(os.path.exists(aud_db))

                self.assertEqual(run_shell_command(cmd="echo SECRET_ARG_XYZ")["text"], "ok")

                with self.assertRaises(ValueError):
                    boom_tool()

                # Vérification telemetry_events
                conn_tel = sqlite3.connect(tel_db)
                try:
                    tel_rows = conn_tel.execute(
                        "SELECT kind, tool_name, status, error_code, duration_ms FROM telemetry_events ORDER BY id"
                    ).fetchall()
                finally:
                    conn_tel.close()

                by_tool = {r[1]: r for r in tel_rows}
                for name in ("get_weather", "search_web", "run_shell_command"):
                    self.assertIn(name, by_tool)
                    self.assertEqual(by_tool[name][0], "tool_call")
                    self.assertEqual(by_tool[name][2], "ok")
                    self.assertGreaterEqual(by_tool[name][4], 0)

                self.assertIn("boom_tool", by_tool)
                self.assertEqual(by_tool["boom_tool"][2], "error")
                self.assertEqual(by_tool["boom_tool"][3], "ValueError")

                # Vérification audit_events (1 seule ligne, zéro fuite argument secret)
                conn_aud = sqlite3.connect(aud_db)
                try:
                    aud_rows = conn_aud.execute(
                        "SELECT event_type, resource, outcome, meta_json FROM audit_events ORDER BY seq"
                    ).fetchall()
                finally:
                    conn_aud.close()

                self.assertEqual(len(aud_rows), 1)
                event_type, resource, outcome, meta_json = aud_rows[0]
                self.assertEqual(event_type, "tool.sensitive.exec")
                self.assertEqual(resource, "run_shell_command")
                self.assertEqual(outcome, "ok")
                self.assertNotIn("SECRET_ARG_XYZ", meta_json)


class TestOrchestratorContract(unittest.TestCase):
    def test_turn_context_usage_and_telemetry_anchors(self) -> None:
        src = ORCHESTRATOR_PATH.read_text(encoding="utf-8")
        self.assertIn("turn_token = ECHO_TURN_CONTEXT.set(", src)
        self.assertRegex(
            src,
            re.compile(r"finally:\s+.*?ECHO_TURN_CONTEXT\.reset\(turn_token\)", re.DOTALL),
        )
        self.assertIn("prompt_tokens_details", src)
        self.assertIn("cached_tokens", src)
        self.assertIn('kind="llm_turn"', src)
        self.assertIn('kind="cognitive_cascade"', src)


class TestSubagentHubObservability(unittest.TestCase):
    def test_dispatch_preserves_engine_id(self) -> None:
        import echo_subagent_hub
        import engines

        fake_result = ({"candidates": []}, "MODEL_ZEPHYR", "gemini-aistudio")
        fake_router = mock.MagicMock()
        fake_router.call_cascade = mock.AsyncMock(return_value=fake_result)

        with mock.patch.object(engines, "EchoEngineRouter", return_value=fake_router):
            res, model_used, eng_id = asyncio.run(
                echo_subagent_hub._dispatch_subagent_cascade(
                    "user-1",
                    "chat-1",
                    "MODEL_ZEPHYR",
                    {"contents": []},
                )
            )
        self.assertEqual(res, {"candidates": []})
        self.assertEqual(model_used, "MODEL_ZEPHYR")
        self.assertEqual(eng_id, "gemini-aistudio")

    def test_run_slice_structural_anchors(self) -> None:
        src = SUBAGENT_HUB_PATH.read_text(encoding="utf-8")
        self.assertIn("ECHO_TURN_CONTEXT.reset(sub_ctx_token)", src)
        self.assertIn('data.get("usageMetadata")', src)
        for field in (
            "promptTokenCount",
            "cachedContentTokenCount",
            "candidatesTokenCount",
            "thoughtsTokenCount",
        ):
            self.assertIn(field, src)
        self.assertIn('kind="subagent_slice"', src)


class TestMiddlewareResponseStartedAt(unittest.TestCase):
    def test_all_response_ended_at_meta_include_started_at(self) -> None:
        src = MIDDLEWARE_PATH.read_text(encoding="utf-8")
        matches = re.findall(r"'meta'\s*:\s*\{[^}]*'response_ended_at'[^}]*\}", src)
        self.assertEqual(len(matches), 3, f"3 blocs meta attendus, trouvé: {matches}")
        for block in matches:
            self.assertIn("'response_started_at': response_started_at", block)


_LIBS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "14-owui-libs"))


_TEST_ENV = {
    "ECHO_AUDIT_HMAC_KEY": "a" * 64,
    "ECHO_VAULT_ENCRYPTION_KEY": "b" * 64,
}


class TestTelemetryAndAuditCore(unittest.TestCase):
    def test_derive_audit_hmac_key_isolated_and_deterministic(self) -> None:
        with patch.dict(os.environ, _TEST_ENV, clear=False):
            k1 = echo_crypto.derive_audit_hmac_key()
            k2 = echo_crypto.derive_audit_hmac_key("global")
            u1 = echo_crypto.derive_user_key("u1")
        self.assertEqual(len(k1), 32)
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, u1)

    def test_traceparent_roundtrip_and_validation(self) -> None:
        tid = echo_telemetry.new_trace_id()
        sid = echo_telemetry.new_span_id()
        hdr = echo_telemetry.format_traceparent(tid, sid)
        self.assertEqual(echo_telemetry.parse_traceparent(hdr), (tid, sid))
        self.assertEqual(echo_telemetry.parse_traceparent(hdr.upper()), (tid, sid))
        self.assertIsNone(echo_telemetry.parse_traceparent(f"00-{'0' * 32}-{sid}-01"))
        self.assertIsNone(echo_telemetry.parse_traceparent(f"00-{tid}-{'0' * 16}-01"))
        self.assertIsNone(echo_telemetry.parse_traceparent("invalid-header"))

        t_turn = ECHO_TURN_CONTEXT.set({"trace_id": tid, "span_id": sid, "chat_id": "chat-42", "user_id": "u-1"})
        t_sub = ECHO_SUBAGENT_CONTEXT.set({"sub_sid": "sub-99"})
        try:
            prop = echo_telemetry.build_propagation_headers()
        finally:
            ECHO_SUBAGENT_CONTEXT.reset(t_sub)
            ECHO_TURN_CONTEXT.reset(t_turn)

        self.assertEqual(prop.get("traceparent"), hdr)
        self.assertEqual(prop.get("X-Echo-Chat-Id"), "chat-42")
        self.assertEqual(prop.get("X-Echo-Sub-Sid"), "sub-99")

        extracted = echo_telemetry.extract_incoming_trace_context({k.upper(): v for k, v in prop.items()})
        self.assertEqual(extracted, {"trace_id": tid, "span_id": sid, "chat_id": "chat-42", "sub_sid": "sub-99"})

    def test_internal_http_client_injects_trace_headers(self) -> None:
        tid = echo_telemetry.new_trace_id()
        sid = echo_telemetry.new_span_id()
        t_turn = ECHO_TURN_CONTEXT.set({"trace_id": tid, "span_id": sid, "chat_id": "chat-7"})
        t_sub = ECHO_SUBAGENT_CONTEXT.set({"sub_sid": "sub-3"})
        try:
            req = httpx.Request("GET", "http://internal.local/ping")
            asyncio.run(echo_http._inject_trace_headers(req))
            self.assertEqual(req.headers.get("traceparent"), echo_telemetry.format_traceparent(tid, sid))
            self.assertEqual(req.headers.get("X-Echo-Chat-Id"), "chat-7")
            self.assertEqual(req.headers.get("X-Echo-Sub-Sid"), "sub-3")

            existing_tp = echo_telemetry.format_traceparent("1" * 32, "2" * 16)
            req2 = httpx.Request("GET", "http://internal.local/ping", headers={"traceparent": existing_tp})
            asyncio.run(echo_http._inject_trace_headers(req2))
            self.assertEqual(req2.headers.get("traceparent"), existing_tp)
            self.assertEqual(req2.headers.get("X-Echo-Chat-Id"), "chat-7")

            async def _check_client() -> list:
                client = echo_http.get_internal_http_client()
                return list(client.event_hooks.get("request", []))

            hooks = asyncio.run(_check_client())
            self.assertIn(echo_http._inject_trace_headers, hooks)
        finally:
            ECHO_SUBAGENT_CONTEXT.reset(t_sub)
            ECHO_TURN_CONTEXT.reset(t_turn)

    def test_echo_json_formatter_escapes_and_includes_context(self) -> None:
        formatter = echo_telemetry.EchoJsonFormatter(service_name="echo-test")
        t_turn = ECHO_TURN_CONTEXT.set({"trace_id": "a" * 32, "span_id": "b" * 16, "chat_id": "c-1"})
        try:
            rec = logging.LogRecord(
                name="echo.unit", level=logging.INFO, pathname=__file__, lineno=1,
                msg='ligne "1"\nligne 2', args=(), exc_info=None,
            )
            rec.echo_channel = "audit"
            raw = formatter.format(rec)
        finally:
            ECHO_TURN_CONTEXT.reset(t_turn)

        data = json.loads(raw)
        for key in ("ts", "level", "service", "channel", "trace_id", "chat_id", "msg"):
            self.assertIn(key, data)
        self.assertEqual(data["service"], "echo-test")
        self.assertEqual(data["channel"], "audit")
        self.assertEqual(data["trace_id"], "a" * 32)
        self.assertEqual(data["chat_id"], "c-1")
        self.assertEqual(data["msg"], 'ligne "1"\nligne 2')

    def test_telemetry_record_rollup_and_prune(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            self.assertTrue(echo_telemetry.record_telemetry_event(
                kind="llm_call", engine_id="gemini", model_id="m1", user_id="u1",
                input_tokens=100, output_tokens=50, cost_usd=0.01, duration_ms=120,
                status="ok", ts=now - (20 * 86400), db_path=db_path,
            ))
            self.assertTrue(echo_telemetry.record_telemetry_event(
                kind="llm_call", engine_id="gemini", model_id="m1", user_id="u1",
                input_tokens=40, output_tokens=10, cost_usd=0.005, duration_ms=250,
                status="error", ts=now - (20 * 86400), db_path=db_path,
            ))
            self.assertTrue(echo_telemetry.record_telemetry_event(
                kind="llm_call", engine_id="gemini", model_id="m1", user_id="u1",
                input_tokens=10, output_tokens=5, duration_ms=80,
                status="ok", ts=now - 3600, db_path=db_path,
            ))
            res = echo_telemetry.rollup_and_prune_telemetry(retention_days=14, now_ts=now, db_path=db_path)
            self.assertEqual(res["deleted_ttl"], 2)

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                remaining = conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0]
                rollup = conn.execute(
                    "SELECT events_count, error_count, input_tokens, output_tokens, total_duration_ms, max_duration_ms "
                    "FROM telemetry_daily_rollups"
                ).fetchone()
            self.assertEqual(remaining, 1)
            self.assertEqual(rollup, (2, 1, 140, 60, 370, 250))

            # Purge quota avec un petit max_bytes
            blob = "x" * 2048
            for i in range(40):
                echo_telemetry.record_telemetry_event(
                    kind="tool_call", tool_name=f"t{i}_{blob}", user_id="u1",
                    duration_ms=10, ts=now - 10 + i * 0.01, db_path=db_path,
                )
            initial_size = os.path.getsize(db_path)
            self.assertGreater(initial_size, 1024)
            qres = echo_telemetry.rollup_and_prune_telemetry(
                retention_days=14, max_bytes=max(4096, initial_size // 2), now_ts=now, db_path=db_path,
            )
            self.assertGreater(qres["deleted_quota"], 0)

    def test_audit_chain_verify_tamper_seal_and_export(self) -> None:
        base_ts = 1_750_000_000.0
        with patch.dict(os.environ, _TEST_ENV, clear=False), tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "audit.db")
            echo_audit.record_audit_event(
                event_type="auth.login", service="auth", actor_id="u1", resource="session", action="login",
                meta={"password": "x", "api_key": "y", "prompt": "z", "ok_key": "val"},
                ts=base_ts - 40 * 86400, db_path=db_path, emit_stdout=False,
            )
            for i in range(2, 6):
                offset = (41 - i) * 86400 if i <= 3 else (6 - i) * 86400
                echo_audit.record_audit_event(
                    event_type="cfg.update", service="admin", actor_id="u1", resource=f"res-{i}",
                    action="write", ts=base_ts - offset, db_path=db_path, emit_stdout=False,
                )

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                meta_json = conn.execute("SELECT meta_json FROM audit_events WHERE seq=1").fetchone()[0]
            self.assertEqual(json.loads(meta_json), {"ok_key": "val"})

            ver = echo_audit.verify_audit_chain(db_path=db_path)
            self.assertTrue(ver["valid"])
            self.assertEqual(ver["hmac_mode"], "hmac-sha256")
            self.assertEqual(ver["events_checked"], 5)

            # Export JSONL + vérification digest et manifest_hmac
            lines = list(echo_audit.iter_audit_jsonl_export(db_path=db_path))
            self.assertEqual(len(lines), 6)
            expected_digest = hashlib.sha256("".join(lines[:-1]).encode("utf-8")).hexdigest()
            manifest = json.loads(lines[-1])
            self.assertEqual(manifest["_type"], "audit_export_manifest")
            self.assertEqual(manifest["count"], 5)
            self.assertEqual(manifest["sha256_digest"], expected_digest)
            manifest_hmac = manifest.pop("manifest_hmac")
            canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
            expected_hmac = hmac.new(
                echo_crypto.derive_audit_hmac_key(), canonical.encode("utf-8"), hashlib.sha256
            ).hexdigest()
            self.assertEqual(manifest_hmac, expected_hmac)

            # Scellement & purge des 3 premiers événements
            seal_res = echo_audit.seal_and_prune_audit(retention_days=30, now_ts=base_ts, db_path=db_path)
            self.assertTrue(seal_res["sealed"])
            self.assertEqual(seal_res["pruned_count"], 3)
            ev6 = echo_audit.record_audit_event(
                event_type="cfg.read", service="admin", actor_id="u1", resource="res-6",
                action="read", ts=base_ts + 10, db_path=db_path, emit_stdout=False,
            )
            self.assertEqual(ev6["seq"], 6)
            ver2 = echo_audit.verify_audit_chain(db_path=db_path)
            self.assertTrue(ver2["valid"])
            self.assertEqual(ver2["seals_checked"], 1)

            # Falsification 1 : UPDATE
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                conn.execute("UPDATE audit_events SET resource='hacked' WHERE seq=5")
                conn.commit()
            self.assertFalse(echo_audit.verify_audit_chain(db_path=db_path)["valid"])

            # Falsification 2 : DELETE sur DB fraîche de 3 lignes
            db_del = os.path.join(tmpdir, "audit_del.db")
            for i in range(1, 4):
                echo_audit.record_audit_event(
                    event_type="op", service="svc", actor_id="u1", resource=f"r{i}",
                    action="do", ts=base_ts + i, db_path=db_del, emit_stdout=False,
                )
            with contextlib.closing(sqlite3.connect(db_del)) as conn:
                conn.execute("DELETE FROM audit_events WHERE seq=2")
                conn.commit()
            self.assertFalse(echo_audit.verify_audit_chain(db_path=db_del)["valid"])

    def test_audit_unsigned_mode_when_key_missing(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "ECHO_AUDIT_HMAC_KEY"}
        with patch.dict(os.environ, env, clear=True), tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "audit_unsigned.db")
            ev = echo_audit.record_audit_event(
                event_type="evt", service="svc", actor_id="u1", db_path=db_path, emit_stdout=False,
            )
            self.assertEqual(ev["hmac_mode"], "unsigned")
            ver = echo_audit.verify_audit_chain(db_path=db_path)
            self.assertTrue(ver["valid"])
            self.assertEqual(ver["hmac_mode"], "unsigned")

    def test_debug_logger_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dbg = echo_logger.DebugLogger(tmpdir, "c1", max_bytes=300)
            for i in range(20):
                dbg.log("step", {"i": i, "payload": "x" * 100})
            with open(dbg.log_path, "r", encoding="utf-8") as fh:
                entries = [json.loads(line) for line in fh if line.strip()]
            capped = [e for e in entries if e.get("type") == "debug_log_capped"]
            self.assertEqual(len(capped), 1)
            size_after = os.path.getsize(dbg.log_path)
            dbg.log("after_cap", {"extra": "y" * 200})
            self.assertEqual(os.path.getsize(dbg.log_path), size_after)

    def test_start_echo_span_noop_safe(self) -> None:
        with echo_telemetry.start_echo_span("test_op", {"k": "v"}) as sp:
            self.assertTrue(sp is None or hasattr(sp, "set_attribute"))


def _env_to_dict(env_cfg) -> dict[str, str]:
    if isinstance(env_cfg, dict):
        return {str(k): "" if v is None else str(v) for k, v in env_cfg.items()}
    result: dict[str, str] = {}
    for item in (env_cfg or []):
        text = str(item)
        if "=" in text:
            k, v = text.split("=", 1)
            result[k] = v
        else:
            result[text] = ""
    return result


class TestComposeLoggingAndIsolation(unittest.TestCase):
    """Volets 1 & 2 : Rotation logs unifiee, flags env et isolation DMZ."""

    def test_all_compose_services_have_json_file_rotation(self) -> None:
        expected_counts = {
            "01-config/stack-echo.yml": 12,
            "01-config/bunkerweb-stack.yml": 8,
        }
        for rel_path, expected_count in expected_counts.items():
            data = yaml.safe_load((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
            services = data["services"]
            self.assertGreaterEqual(len(services), expected_count, f"Unexpected service count in {rel_path}")
            for svc_name, cfg in services.items():
                lg = cfg.get("logging") or {}
                self.assertEqual(lg.get("driver"), "json-file", f"{rel_path}:{svc_name} driver != json-file")
                opts = lg.get("options") or {}
                self.assertEqual(opts.get("max-size"), "10m", f"{rel_path}:{svc_name} max-size != 10m")
                self.assertEqual(opts.get("max-file"), "3", f"{rel_path}:{svc_name} max-file != 3")

    def test_stack_echo_observability_env_and_mounts(self) -> None:
        services = yaml.safe_load((REPO_ROOT / "01-config/stack-echo.yml").read_text(encoding="utf-8"))["services"]

        webui_env = _env_to_dict(services["echo-webui"].get("environment"))
        for key in ("OTEL_EXPORTER_OTLP_ENDPOINT", "ECHO_LOG_FORMAT", "LOG_FORMAT", "ECHO_AUDIT_HMAC_KEY"):
            self.assertIn(key, webui_env)
        self.assertEqual(webui_env.get("ENABLE_AUDIT_LOGS_FILE"), "false")
        self.assertEqual(webui_env.get("AUDIT_LOG_LEVEL"), "NONE")

        admin_env = _env_to_dict(services["echo-admin-manager"].get("environment"))
        self.assertIn("ECHO_AUDIT_HMAC_KEY", admin_env)
        self.assertIn("ECHO_LOG_FORMAT", admin_env)

        for worker in ("echo-coding-worker", "echo-mcp-broker", "echo-browser-worker"):
            w_env = _env_to_dict(services[worker].get("environment"))
            self.assertIn("ECHO_LOG_FORMAT", w_env, f"Missing ECHO_LOG_FORMAT on {worker}")

        browser_vols = services["echo-browser-worker"].get("volumes") or []
        self.assertIn("/opt/ECHO/owui-libs:/app/echo_libs:ro", browser_vols)

    def test_bunkerweb_auth_manager_env_and_dmz_isolation(self) -> None:
        services = yaml.safe_load((REPO_ROOT / "01-config/bunkerweb-stack.yml").read_text(encoding="utf-8"))["services"]
        auth_cfg = services["echo-auth-manager"]
        auth_env = _env_to_dict(auth_cfg.get("environment"))
        self.assertIn("ECHO_AUDIT_HMAC_KEY", auth_env)
        self.assertIn("ECHO_LOG_FORMAT", auth_env)

        auth_vols = " ".join(str(v) for v in (auth_cfg.get("volumes") or []))
        self.assertNotIn("echo-webui-data", auth_vols)


class TestShellObservabilityScripts(unittest.TestCase):
    """Volet 3 : Scripts shell LF/sans BOM et directives attendues."""

    def test_scripts_exist_lf_no_bom(self) -> None:
        scripts = (
            "00-echo-scripts/echo-globals.sh",
            "00-echo-scripts/echo-set-otel-exp.sh",
            "00-echo-scripts/echo-logs.sh",
        )
        for rel_path in scripts:
            path = REPO_ROOT / rel_path
            self.assertTrue(path.is_file(), f"Missing script: {rel_path}")
            raw = path.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"CRLF detected in {rel_path}")
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM detected in {rel_path}")

    def test_scripts_expected_contents(self) -> None:
        globals_txt = (REPO_ROOT / "00-echo-scripts/echo-globals.sh").read_text(encoding="utf-8")
        self.assertIn('generate_secret "ECHO_AUDIT_HMAC_KEY" 64', globals_txt)
        self.assertIn('OTEL_EXPORTER_OTLP_ENDPOINT=""', globals_txt)
        self.assertIn('ECHO_LOG_FORMAT="json"', globals_txt)

        otel_txt = (REPO_ROOT / "00-echo-scripts/echo-set-otel-exp.sh").read_text(encoding="utf-8")
        self.assertIn("^https?://", otel_txt)
        for token in ("--status", "--disable", "--no-restart", "--no-deps --force-recreate echo-webui"):
            self.assertIn(token, otel_txt)

        logs_txt = (REPO_ROOT / "00-echo-scripts/echo-logs.sh").read_text(encoding="utf-8")
        self.assertIn("--pretty", logs_txt)
        self.assertIn("jq", logs_txt)


class TestEchoTraceASGIMiddleware(unittest.TestCase):
    """Volet 4 : Comportement ASGI reel de EchoTraceASGIMiddleware."""

    def test_http_traceparent_propagation_and_reset(self) -> None:
        trace_id = "0123456789abcdef0123456789abcdef"
        parent_span = "1122334455667788"
        captured: dict[str, object] = {}

        async def downstream(scope, receive, send):
            captured["ctx"] = dict(ECHO_TURN_CONTEXT.get() or {})

        app = EchoTraceASGIMiddleware(downstream)
        scope = {
            "type": "http",
            "headers": [
                (b"traceparent", f"00-{trace_id}-{parent_span}-01".encode("latin-1")),
                (b"X-Echo-Chat-Id", b"chat-abc"),
                (b"x-echo-sub-sid", b"sub-xyz"),
            ],
        }

        async def _run() -> None:
            sentinel_tok = ECHO_TURN_CONTEXT.set({"existing": "1"})
            try:
                before = ECHO_TURN_CONTEXT.get()
                await app(scope, None, None)
                after = ECHO_TURN_CONTEXT.get()
                self.assertEqual(before, after)
            finally:
                ECHO_TURN_CONTEXT.reset(sentinel_tok)

        asyncio.run(_run())

        ctx = captured["ctx"]
        self.assertEqual(ctx["trace_id"], trace_id)
        self.assertEqual(ctx["parent_span_id"], parent_span)
        self.assertNotEqual(ctx["span_id"], parent_span)
        self.assertEqual(len(str(ctx["span_id"])), 16)
        self.assertEqual(ctx["trace_flags"], "01")
        self.assertEqual(ctx["chat_id"], "chat-abc")
        self.assertEqual(ctx["sub_sid"], "sub-xyz")

    def test_context_reset_on_downstream_exception(self) -> None:
        async def failing_app(scope, receive, send):
            raise RuntimeError("boom")

        app = EchoTraceASGIMiddleware(failing_app)
        scope = {"type": "websocket", "headers": []}

        async def _run() -> None:
            sentinel_tok = ECHO_TURN_CONTEXT.set({"baseline": "ok"})
            try:
                with self.assertRaises(RuntimeError):
                    await app(scope, None, None)
                self.assertEqual(ECHO_TURN_CONTEXT.get(), {"baseline": "ok"})
            finally:
                ECHO_TURN_CONTEXT.reset(sentinel_tok)

        asyncio.run(_run())

    def test_lifespan_passthrough(self) -> None:
        seen: dict[str, object] = {}

        async def lifespan_app(scope, receive, send):
            seen["scope_type"] = scope.get("type")
            seen["ctx"] = ECHO_TURN_CONTEXT.get()

        app = EchoTraceASGIMiddleware(lifespan_app)

        async def _run() -> None:
            sentinel_tok = ECHO_TURN_CONTEXT.set({"baseline": "lifespan"})
            try:
                await app({"type": "lifespan"}, None, None)
                self.assertEqual(ECHO_TURN_CONTEXT.get(), {"baseline": "lifespan"})
            finally:
                ECHO_TURN_CONTEXT.reset(sentinel_tok)

        asyncio.run(_run())
        self.assertEqual(seen["scope_type"], "lifespan")
        self.assertEqual(seen["ctx"], {"baseline": "lifespan"})


class TestWorkerInstrumentationAnchors(unittest.TestCase):
    """Volet 5 : Ancrage AST/texte des 4 workers critiques."""

    def test_workers_import_logging_and_middleware(self) -> None:
        workers = (
            "21-docker-coding-worker/worker_api.py",
            "22-docker-browser-worker/browser_api.py",
            "23-docker-mcp-broker/server.py",
            "24-docker-echo-auth-manager/auth_server.py",
        )
        for rel_path in workers:
            src = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel_path)

            imported_from_tel = set()
            called_configure = False
            attached_middleware = False

            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "echo_telemetry":
                    imported_from_tel.update(alias.name for alias in node.names)
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id == "configure_echo_logging":
                        called_configure = True
                    elif isinstance(node.func, ast.Attribute) and node.func.attr == "add_middleware":
                        if any(isinstance(arg, ast.Name) and arg.id == "EchoTraceASGIMiddleware" for arg in node.args):
                            attached_middleware = True

            self.assertIn("configure_echo_logging", imported_from_tel, f"{rel_path} missing configure_echo_logging import")
            self.assertIn("EchoTraceASGIMiddleware", imported_from_tel, f"{rel_path} missing EchoTraceASGIMiddleware import")
            self.assertTrue(called_configure, f"{rel_path} does not call configure_echo_logging")
            self.assertTrue(attached_middleware, f"{rel_path} does not attach EchoTraceASGIMiddleware")

    def test_auth_manager_audit_hooks(self) -> None:
        rel_path = "24-docker-echo-auth-manager/auth_server.py"
        src = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel_path)

        has_helper = False
        audit_actions: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_emit_auth_audit":
                has_helper = True
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_emit_auth_audit":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    audit_actions.add(node.args[0].value)

        self.assertTrue(has_helper, "Missing _emit_auth_audit helper in auth_server.py")
        self.assertTrue(
            {"auth.login.failed", "auth.login.succeeded", "auth.logout"}.issubset(audit_actions),
            f"Missing expected auth audit actions, got {sorted(audit_actions)}",
        )


class TestInternalHttpClient(unittest.TestCase):
    """Vérifie le cycle de vie et l'isolation par boucle asyncio de get_internal_http_client."""

    def tearDown(self) -> None:
        async def _close_all() -> None:
            for client in list(echo_http._INTERNAL_HTTP_CLIENTS.values()):
                try:
                    await client.aclose()
                except Exception:
                    pass
            echo_http._INTERNAL_HTTP_CLIENTS.clear()

        asyncio.run(_close_all())

    def test_same_instance_on_same_event_loop(self) -> None:
        async def _run() -> None:
            c1 = echo_http.get_internal_http_client()
            c2 = echo_http.get_internal_http_client()
            self.assertIs(c1, c2)
            self.assertFalse(c1.is_closed)

        asyncio.run(_run())

    def test_distinct_instances_across_sequential_event_loops(self) -> None:
        async def _acquire_and_probe() -> tuple[object, bool]:
            client = echo_http.get_internal_http_client()
            closed = client.is_closed
            await client.aclose()
            return client, closed

        async def _acquire_only() -> tuple[object, bool]:
            client = echo_http.get_internal_http_client()
            return client, client.is_closed

        c1, closed1 = asyncio.run(_acquire_only())
        c2, closed2 = asyncio.run(_acquire_only())
        self.assertFalse(closed1)
        self.assertFalse(closed2)
        self.assertIsNot(c1, c2)

        # Fermeture explicite des clients des deux boucles puis réacquisition propre
        # Conserve les références vivantes pour éviter la réutilisation d'adresse CPython après GC.
        c3, closed3 = asyncio.run(_acquire_and_probe())
        c4, closed4 = asyncio.run(_acquire_and_probe())
        self.assertFalse(closed3)
        self.assertFalse(closed4)
        self.assertIsNot(c3, c4)

    def test_http11_configuration_and_independence_from_global_h2_client(self) -> None:
        async def _run() -> None:
            internal_client = echo_http.get_internal_http_client()
            pool = getattr(getattr(internal_client, "_transport", None), "_pool", None)
            self.assertIsNotNone(pool)
            self.assertFalse(getattr(pool, "_http2", False))
            self.assertTrue(getattr(pool, "_http1", True))
            self.assertEqual(getattr(pool, "_keepalive_expiry", None), 30.0)
            self.assertIsNot(internal_client, echo_http._SHARED_ASYNC_CLIENT)

        asyncio.run(_run())

    def test_recreates_client_after_aclose(self) -> None:
        async def _run() -> None:
            first = echo_http.get_internal_http_client()
            self.assertFalse(first.is_closed)
            await first.aclose()
            self.assertTrue(first.is_closed)

            second = echo_http.get_internal_http_client()
            self.assertIsNot(first, second)
            self.assertFalse(second.is_closed)

        asyncio.run(_run())

    def test_global_client_event_loop_isolation_and_no_redirects(self) -> None:
        async def _check_same_loop_and_recreate() -> tuple[object, bool]:
            c1 = await echo_http._get_global_client()
            c2 = await echo_http._get_global_client()
            self.assertIs(c1, c2)
            self.assertFalse(c1.is_closed)
            self.assertIs(c1.follow_redirects, False)
            self.assertIs(echo_http._SHARED_ASYNC_CLIENT, c1)
            self.assertIsNot(echo_http._SHARED_ASYNC_CLIENT, echo_http.get_internal_http_client())

            await c1.aclose()
            self.assertTrue(c1.is_closed)

            c3 = await echo_http._get_global_client()
            self.assertIsNot(c1, c3)
            self.assertFalse(c3.is_closed)
            self.assertIs(c3.follow_redirects, False)
            self.assertIs(echo_http._SHARED_ASYNC_CLIENT, c3)
            self.assertIsNot(echo_http._SHARED_ASYNC_CLIENT, echo_http.get_internal_http_client())
            return c3, c3.is_closed

        async def _acquire_only() -> tuple[object, bool]:
            client = await echo_http._get_global_client()
            self.assertIs(client.follow_redirects, False)
            return client, client.is_closed

        # Conserve les références vivantes pour éviter la réutilisation d'adresse CPython après GC.
        l1_client, l1_closed = asyncio.run(_acquire_only())
        l2_client, l2_closed = asyncio.run(_acquire_only())
        self.assertFalse(l1_closed)
        self.assertFalse(l2_closed)
        self.assertIsNot(l1_client, l2_client)

        l3_client, l3_closed = asyncio.run(_check_same_loop_and_recreate())
        self.assertFalse(l3_closed)
        self.assertIsNot(l2_client, l3_client)


if __name__ == "__main__":
    unittest.main()
