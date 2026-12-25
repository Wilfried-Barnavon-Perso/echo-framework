# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Telemetry (W3C Trace, JSON Logging, OTel Bridge & telemetry.db)
author: Wilfried BARNAVON
version: 6.61.0.1
description: Socle SSOT de télémétrie locale, corrélation traceparent W3C et logs JSON structurés.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.0.1: Ajout de la table eval_bridge_tokens, index idx_eval_bridge_tokens_exp et purge prune_expired_eval_bridge_tokens.
# 6.57.3.1: Isolation local:eval_*, table eval_runs, index idx_eval_runs_ts et purge prune_eval_runs.
# 6.56.1.1: Ajout de la table fx_rates_daily et des helpers de résolution historique FX fail-safe.
# 6.54.1.1: Création du module SSOT echo_telemetry.py (telemetry.db, traceparent W3C, JSON logging, pont OTel opt-in).

from __future__ import annotations

from bisect import bisect_right
import contextlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Mapping, Optional, Sequence, Tuple

from echo_constants import ECHO_BASE_DATA_DIR, ECHO_SUBAGENT_CONTEXT, ECHO_TURN_CONTEXT
from echo_db_schema import open_db

logger = logging.getLogger("echo.telemetry")

# --- 1. Profils de rétention SSOT ---

DEFAULT_OBSERVABILITY_PROFILE = "economic"
OBSERVABILITY_PROFILES: Dict[str, Dict[str, int]] = {
    "economic": {"telemetry_days": 14, "audit_days": 30, "max_budget_mb": 500, "debug_log_hours": 24},
    "standard": {"telemetry_days": 30, "audit_days": 90, "max_budget_mb": 1024, "debug_log_hours": 24},
    "compliance": {"telemetry_days": 90, "audit_days": 180, "max_budget_mb": 2048, "debug_log_hours": 24},
}


def resolve_observability_profile(name: Optional[str]) -> Dict[str, int]:
    """Retourne une copie du profil de rétention demandé (repli: economic)."""
    key = str(name or "").strip().lower()
    return dict(OBSERVABILITY_PROFILES.get(key, OBSERVABILITY_PROFILES[DEFAULT_OBSERVABILITY_PROFILE]))


# --- 2. Trace Context W3C (traceparent) ---

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$", re.IGNORECASE)
_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def format_traceparent(trace_id: str, span_id: str, flags: str = "01") -> str:
    return f"00-{str(trace_id).lower()}-{str(span_id).lower()}-{str(flags).lower()}"


def parse_traceparent(header_val: Optional[str]) -> Optional[Tuple[str, str]]:
    """Valide et extrait (trace_id, span_id) en minuscules depuis un traceparent W3C."""
    if not header_val or not isinstance(header_val, str):
        return None
    m = _TRACEPARENT_RE.match(header_val.strip())
    if not m:
        return None
    tid, sid = m.group(1).lower(), m.group(2).lower()
    return None if (tid == _ZERO_TRACE_ID or sid == _ZERO_SPAN_ID) else (tid, sid)


def get_current_trace_context() -> Dict[str, str]:
    """Extrait la corrélation courante depuis les ContextVars ECHO ou OTel si actif."""
    turn_ctx = ECHO_TURN_CONTEXT.get() or {}
    sub_ctx = ECHO_SUBAGENT_CONTEXT.get() or {}
    result: Dict[str, str] = {}
    for key in ("trace_id", "span_id", "chat_id", "sub_sid", "user_id"):
        val = sub_ctx.get(key) or turn_ctx.get(key) or ""
        if val:
            result[key] = str(val)
    if not result.get("trace_id"):
        try:
            from opentelemetry import trace
            span = trace.get_current_span()
            span_ctx = span.get_span_context() if span is not None else None
            if span_ctx is not None and span_ctx.is_valid:
                result["trace_id"] = f"{span_ctx.trace_id:032x}"
                result.setdefault("span_id", f"{span_ctx.span_id:016x}")
        except Exception:
            pass
    return result


def build_propagation_headers() -> Dict[str, str]:
    """Construit les en-têtes HTTP de propagation W3C et corrélation ECHO."""
    ctx = get_current_trace_context()
    headers: Dict[str, str] = {}
    if ctx.get("trace_id"):
        headers["traceparent"] = format_traceparent(ctx["trace_id"], ctx.get("span_id") or new_span_id())
    if ctx.get("chat_id"):
        headers["X-Echo-Chat-Id"] = ctx["chat_id"]
    if ctx.get("sub_sid"):
        headers["X-Echo-Sub-Sid"] = ctx["sub_sid"]
    return headers


def extract_incoming_trace_context(headers: Mapping[str, str]) -> Dict[str, str]:
    """Extrait le contexte de trace entrant (lookup insensible à la casse)."""
    if not headers:
        return {}
    low = {str(k).lower(): str(v) for k, v in headers.items() if v is not None}
    ctx: Dict[str, str] = {}
    parsed = parse_traceparent(low.get("traceparent"))
    if parsed:
        ctx["trace_id"], ctx["span_id"] = parsed
    for hdr, key in (("x-echo-chat-id", "chat_id"), ("x-echo-sub-sid", "sub_sid")):
        val = low.get(hdr, "").strip()
        if val:
            ctx[key] = val
    return ctx


class EchoTraceASGIMiddleware:
    """Middleware ASGI pur de corrélation W3C traceparent et contexte ECHO."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Mapping[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers: Dict[str, str] = {}
        for raw_k, raw_v in (scope.get("headers") or ()):
            k = (raw_k.decode("latin-1") if isinstance(raw_k, (bytes, bytearray)) else str(raw_k)).lower()
            v = raw_v.decode("latin-1") if isinstance(raw_v, (bytes, bytearray)) else str(raw_v)
            headers[k] = v

        incoming = extract_incoming_trace_context(headers)
        ctx = dict(ECHO_TURN_CONTEXT.get() or {})
        ctx["trace_id"] = incoming.get("trace_id") or ctx.get("trace_id") or new_trace_id()
        if incoming.get("span_id"):
            ctx["parent_span_id"] = incoming["span_id"]
        ctx["span_id"] = new_span_id()

        trace_flags = incoming.get("trace_flags")
        if not trace_flags and incoming.get("span_id") and "traceparent" in headers:
            parts = headers["traceparent"].strip().split("-")
            if len(parts) == 4 and len(parts[3]) == 2:
                trace_flags = parts[3].lower()
        if trace_flags:
            ctx["trace_flags"] = trace_flags

        chat_id = (incoming.get("chat_id") or headers.get("x-echo-chat-id", "")).strip()
        if chat_id:
            ctx["chat_id"] = chat_id
        sub_sid = (incoming.get("sub_sid") or headers.get("x-echo-sub-sid", "")).strip()
        if sub_sid:
            ctx["sub_sid"] = sub_sid

        token = ECHO_TURN_CONTEXT.set(ctx)
        try:
            await self.app(scope, receive, send)
        finally:
            ECHO_TURN_CONTEXT.reset(token)


# --- 3. JSON Stdout Logging ---

_MANAGED_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "werkzeug")


class EchoJsonFormatter(logging.Formatter):
    """Formateur de logs JSON structurés avec corrélation de trace automatique."""

    def __init__(self, service_name: str = "echo") -> None:
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "channel": getattr(record, "echo_channel", "app"),
            "msg": record.getMessage(),
        }
        ctx = get_current_trace_context()
        for key in ("trace_id", "span_id", "chat_id", "sub_sid"):
            val = getattr(record, key, None) or ctx.get(key)
            if val:
                payload[key] = str(val)
        fields = getattr(record, "echo_fields", None)
        if isinstance(fields, dict):
            payload["fields"] = fields
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_echo_logging(service_name: str, level: Optional[str] = None) -> None:
    """Configure la sortie stdout en JSON structuré (sauf ECHO_LOG_FORMAT=text)."""
    log_level = (level or os.getenv("ECHO_LOG_LEVEL", "INFO")).strip().upper()
    if os.getenv("ECHO_LOG_FORMAT", "json").strip().lower() == "text":
        logging.getLogger().setLevel(log_level)
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(EchoJsonFormatter(service_name))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(log_level)
    for name in _MANAGED_LOGGERS:
        sub = logging.getLogger(name)
        sub.handlers.clear()
        sub.addHandler(handler)
        sub.setLevel(log_level)
        sub.propagate = False


# --- 4. Pont OpenTelemetry optionnel ---


@contextmanager
def start_echo_span(name: str, attributes: Optional[Dict[str, Any]] = None) -> Iterator[Any]:
    """Ouvre un span OpenTelemetry si le SDK est installé et réellement configuré."""
    try:
        from opentelemetry import trace
    except ImportError:
        yield None
        return
    provider = trace.get_tracer_provider()
    if type(provider).__name__ in ("NoOpTracerProvider", "ProxyTracerProvider"):
        yield None
        return
    clean_attrs = {str(k): v for k, v in (attributes or {}).items() if isinstance(v, (str, int, float, bool))}
    with trace.get_tracer("echo").start_as_current_span(name, attributes=clean_attrs) as span:
        yield span


# --- 5. SQLite telemetry.db (Contrat C1) ---

EVAL_CHAT_ID_PREFIX = "local:eval_"
EVAL_CHAT_DIR_PREFIX = "localeval_"
EVAL_RUNS_MAX_HISTORY = 100


def is_eval_chat_id(chat_id: Optional[str]) -> bool:
    """Retourne True si chat_id appartient à un run d'évaluation isolé."""
    return str(chat_id or "").startswith(EVAL_CHAT_ID_PREFIX)


_INIT_PATHS: set[str] = set()
_INIT_LOCK = threading.Lock()
_SCHEMA_STMTS = (
    "CREATE TABLE IF NOT EXISTS telemetry_events ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, trace_id TEXT NOT NULL DEFAULT '', "
    "span_id TEXT NOT NULL DEFAULT '', parent_span_id TEXT NOT NULL DEFAULT '', "
    "chat_id TEXT NOT NULL DEFAULT '', sub_sid TEXT NOT NULL DEFAULT '', user_id TEXT NOT NULL DEFAULT '', "
    "kind TEXT NOT NULL, engine_id TEXT NOT NULL DEFAULT '', model_id TEXT NOT NULL DEFAULT '', "
    "thinking_level TEXT NOT NULL DEFAULT '', tool_name TEXT NOT NULL DEFAULT '', "
    "input_tokens INTEGER NOT NULL DEFAULT 0, cached_tokens INTEGER NOT NULL DEFAULT 0, "
    "output_tokens INTEGER NOT NULL DEFAULT 0, reasoning_tokens INTEGER NOT NULL DEFAULT 0, "
    "cost_usd REAL NOT NULL DEFAULT 0.0, duration_ms INTEGER NOT NULL DEFAULT 0, "
    "status TEXT NOT NULL DEFAULT 'ok', error_code TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS telemetry_daily_rollups ("
    "day TEXT NOT NULL, kind TEXT NOT NULL, engine_id TEXT NOT NULL, model_id TEXT NOT NULL, "
    "tool_name TEXT NOT NULL, user_id TEXT NOT NULL, events_count INTEGER NOT NULL DEFAULT 0, "
    "error_count INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0, "
    "cached_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0, "
    "reasoning_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL NOT NULL DEFAULT 0.0, "
    "total_duration_ms INTEGER NOT NULL DEFAULT 0, max_duration_ms INTEGER NOT NULL DEFAULT 0, "
    "PRIMARY KEY (day, kind, engine_id, model_id, tool_name, user_id))",
    "CREATE TABLE IF NOT EXISTS fx_rates_daily ("
    "day TEXT NOT NULL, currency TEXT NOT NULL, "
    "rate REAL NOT NULL, source TEXT NOT NULL DEFAULT '', "
    "PRIMARY KEY (day, currency))",
    "CREATE TABLE IF NOT EXISTS eval_runs ("
    "run_id TEXT PRIMARY KEY, created_at REAL NOT NULL, "
    "finished_at REAL NOT NULL DEFAULT 0.0, actor_id TEXT NOT NULL DEFAULT '', "
    "engine_id TEXT NOT NULL, logical_model TEXT NOT NULL, "
    "tech_model_id TEXT NOT NULL DEFAULT '', runs_per_scenario INTEGER NOT NULL DEFAULT 3, "
    "status TEXT NOT NULL DEFAULT 'running', passed_strict INTEGER NOT NULL DEFAULT 0, "
    "total_scenarios INTEGER NOT NULL DEFAULT 0, pass_rate_strict REAL NOT NULL DEFAULT 0.0, "
    "cost_usd REAL NOT NULL DEFAULT 0.0, duration_ms INTEGER NOT NULL DEFAULT 0, "
    "summary_json TEXT NOT NULL DEFAULT '{}')",
    "CREATE TABLE IF NOT EXISTS eval_bridge_tokens ("
    "token_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, "
    "actor_id TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'dry_run', "
    "temp_user_id TEXT NOT NULL DEFAULT '', allowed_engines_json TEXT NOT NULL DEFAULT '[]', "
    "ssh_port INTEGER NOT NULL DEFAULT 0, internal_port INTEGER NOT NULL DEFAULT 0, "
    "max_requests INTEGER NOT NULL DEFAULT 500, request_count INTEGER NOT NULL DEFAULT 0, "
    "created_at REAL NOT NULL, expires_at REAL NOT NULL, "
    "last_used_at REAL NOT NULL DEFAULT 0.0)",
    "CREATE INDEX IF NOT EXISTS idx_tel_ts ON telemetry_events(ts)",
    "CREATE INDEX IF NOT EXISTS idx_tel_chat ON telemetry_events(chat_id, ts)",
    "CREATE INDEX IF NOT EXISTS idx_tel_kind_ts ON telemetry_events(kind, ts)",
    "CREATE INDEX IF NOT EXISTS idx_tel_trace ON telemetry_events(trace_id)",
    "CREATE INDEX IF NOT EXISTS idx_eval_runs_ts ON eval_runs(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_eval_bridge_tokens_exp ON eval_bridge_tokens(expires_at)",
)


def get_telemetry_db_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or ECHO_BASE_DATA_DIR, "telemetry.db")


def ensure_telemetry_db(db_path: Optional[str] = None) -> str:
    """Initialise de façon idempotente telemetry.db, ses tables et ses index."""
    abs_path = os.path.abspath(db_path or get_telemetry_db_path())
    if abs_path in _INIT_PATHS and os.path.exists(abs_path):
        return abs_path
    with _INIT_LOCK:
        if abs_path in _INIT_PATHS and os.path.exists(abs_path):
            return abs_path
        parent = os.path.dirname(abs_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with contextlib.closing(open_db(abs_path, create=True, require_version=False)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                # auto_vacuum=INCREMENTAL doit précéder la création des tables.
                conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
            for stmt in _SCHEMA_STMTS:
                conn.execute(stmt)
            conn.commit()
        _INIT_PATHS.add(abs_path)
    return abs_path


def record_telemetry_event(
    *, kind: str, engine_id: str = "", model_id: str = "", thinking_level: str = "",
    tool_name: str = "", chat_id: str = "", sub_sid: str = "", user_id: str = "",
    trace_id: str = "", span_id: str = "", parent_span_id: str = "",
    input_tokens: int = 0, cached_tokens: int = 0, output_tokens: int = 0,
    reasoning_tokens: int = 0, cost_usd: float = 0.0, duration_ms: int = 0,
    status: str = "ok", error_code: str = "", ts: Optional[float] = None,
    db_path: Optional[str] = None,
) -> bool:
    """Insère un événement de télémétrie en mode fail-safe (ne lève jamais)."""
    try:
        path = ensure_telemetry_db(db_path)
        ctx = get_current_trace_context()
        row = (
            float(ts) if ts is not None else time.time(),
            str(trace_id or ctx.get("trace_id", "")),
            str(span_id or ctx.get("span_id", "")),
            str(parent_span_id or ""),
            str(chat_id or ctx.get("chat_id", "")),
            str(sub_sid or ctx.get("sub_sid", "")),
            str(user_id or ctx.get("user_id", "")),
            str(kind), str(engine_id or ""), str(model_id or ""),
            str(thinking_level or ""), str(tool_name or ""),
            int(input_tokens or 0), int(cached_tokens or 0),
            int(output_tokens or 0), int(reasoning_tokens or 0),
            float(cost_usd or 0.0), int(duration_ms or 0),
            str(status or "ok"), str(error_code or ""),
        )
        with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
            conn.execute(
                "INSERT INTO telemetry_events (ts, trace_id, span_id, parent_span_id, "
                "chat_id, sub_sid, user_id, kind, engine_id, model_id, thinking_level, "
                "tool_name, input_tokens, cached_tokens, output_tokens, reasoning_tokens, "
                "cost_usd, duration_ms, status, error_code) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row,
            )
            conn.commit()
        return True
    except Exception as exc:
        logger.debug("Echec enregistrement télémétrie (%s): %s", kind, exc)
        return False


def _rollup_where(conn: sqlite3.Connection, where_sql: str, params: Sequence[Any]) -> int:
    """Agrège les événements filtrés dans telemetry_daily_rollups (upsert cumulatif)."""
    cur = conn.execute(
        "INSERT INTO telemetry_daily_rollups ("
        "day, kind, engine_id, model_id, tool_name, user_id, events_count, error_count, "
        "input_tokens, cached_tokens, output_tokens, reasoning_tokens, cost_usd, "
        "total_duration_ms, max_duration_ms) "
        "SELECT strftime('%Y-%m-%d', ts, 'unixepoch'), kind, engine_id, model_id, tool_name, user_id, "
        "COUNT(*), SUM(CASE WHEN status IN ('error','blocked') THEN 1 ELSE 0 END), "
        "SUM(input_tokens), SUM(cached_tokens), SUM(output_tokens), SUM(reasoning_tokens), "
        "SUM(cost_usd), SUM(duration_ms), MAX(duration_ms) "
        f"FROM telemetry_events WHERE ({where_sql}) AND chat_id NOT LIKE '{EVAL_CHAT_ID_PREFIX}%' "
        "GROUP BY strftime('%Y-%m-%d', ts, 'unixepoch'), kind, engine_id, model_id, tool_name, user_id "
        "ON CONFLICT(day, kind, engine_id, model_id, tool_name, user_id) DO UPDATE SET "
        "events_count=events_count+excluded.events_count, error_count=error_count+excluded.error_count, "
        "input_tokens=input_tokens+excluded.input_tokens, cached_tokens=cached_tokens+excluded.cached_tokens, "
        "output_tokens=output_tokens+excluded.output_tokens, reasoning_tokens=reasoning_tokens+excluded.reasoning_tokens, "
        "cost_usd=cost_usd+excluded.cost_usd, total_duration_ms=total_duration_ms+excluded.total_duration_ms, "
        "max_duration_ms=MAX(max_duration_ms, excluded.max_duration_ms)",
        tuple(params),
    )
    return max(0, int(cur.rowcount or 0))


def _file_size(path: str) -> int:
    return os.path.getsize(path) if os.path.exists(path) else 0


def prune_eval_runs(
    *,
    retention_days: int = 30,
    max_runs: int = EVAL_RUNS_MAX_HISTORY,
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> int:
    """Purge les runs d'évaluation expirés par TTL puis au-delà du plafond FIFO max_runs."""
    path = ensure_telemetry_db(db_path)
    now = float(now_ts) if now_ts is not None else time.time()
    cutoff = now - (max(0, int(retention_days)) * 86400.0)
    cap = max(0, int(max_runs))
    deleted = 0
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        deleted += max(
            0,
            int(conn.execute("DELETE FROM eval_runs WHERE created_at < ?", (cutoff,)).rowcount or 0),
        )
        if cap == 0:
            deleted += max(0, int(conn.execute("DELETE FROM eval_runs").rowcount or 0))
        else:
            deleted += max(
                0,
                int(
                    conn.execute(
                        "DELETE FROM eval_runs WHERE run_id NOT IN ("
                        "SELECT run_id FROM eval_runs ORDER BY created_at DESC LIMIT ?)",
                        (cap,),
                    ).rowcount or
                    0
                ),
            )
        conn.commit()
    return deleted


def prune_expired_eval_bridge_tokens(
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> int:
    """Purge les jetons expirés du Bridge OpenAI Eval dans telemetry.db."""
    path = ensure_telemetry_db(db_path)
    now = float(now_ts) if now_ts is not None else time.time()
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        cur = conn.execute("DELETE FROM eval_bridge_tokens WHERE expires_at <= ?", (now,))
        deleted = max(0, int(cur.rowcount or 0))
        conn.commit()
    return deleted


def rollup_and_prune_telemetry(
    *, retention_days: int = 14, max_bytes: int = 250 * 1024 * 1024,
    db_path: Optional[str] = None, now_ts: Optional[float] = None,
) -> Dict[str, int]:
    """Agrège puis purge telemetry_events par TTL et quota disque."""
    path = ensure_telemetry_db(db_path)
    cutoff = (float(now_ts) if now_ts is not None else time.time()) - (max(0, int(retention_days)) * 86400.0)
    rolled_up = deleted_ttl = deleted_quota = 0
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        rolled_up += _rollup_where(conn, "ts < ?", (cutoff,))
        deleted_ttl = max(0, int(conn.execute("DELETE FROM telemetry_events WHERE ts < ?", (cutoff,)).rowcount or 0))
        conn.commit()
        if deleted_ttl > 0:
            conn.execute("PRAGMA incremental_vacuum")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        target_bytes = int(max_bytes * 0.85)
        if _file_size(path) > max_bytes:
            while _file_size(path) > target_bytes:
                rows = conn.execute("SELECT id FROM telemetry_events ORDER BY id ASC LIMIT 500").fetchall()
                if not rows:
                    break
                ids = [r[0] for r in rows]
                ph = ",".join("?" for _ in ids)
                rolled_up += _rollup_where(conn, f"id IN ({ph})", ids)
                deleted_quota += max(0, int(conn.execute(f"DELETE FROM telemetry_events WHERE id IN ({ph})", ids).rowcount or 0))
                conn.commit()
                conn.execute("PRAGMA incremental_vacuum")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if _file_size(path) > max_bytes:
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    eval_runs_deleted = prune_eval_runs(
        retention_days=retention_days,
        max_runs=EVAL_RUNS_MAX_HISTORY,
        db_path=path,
        now_ts=now_ts,
    )
    bridge_tokens_deleted = prune_expired_eval_bridge_tokens(
        db_path=path,
        now_ts=now_ts,
    )
    return {
        "rolled_up": rolled_up,
        "deleted_ttl": deleted_ttl,
        "deleted_quota": deleted_quota,
        "eval_runs_deleted": eval_runs_deleted,
        "deleted_bridge_tokens": bridge_tokens_deleted,
        "size_bytes": _file_size(path),
    }


# --- 6. Taux de change journaliers FX (telemetry.db) ---

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _coerce_positive_rate(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    return rate if (math.isfinite(rate) and rate > 0.0) else None


def _is_valid_iso_day(day: Any) -> bool:
    if not isinstance(day, str) or not _DAY_RE.match(day.strip()):
        return False
    try:
        datetime.strptime(day.strip(), "%Y-%m-%d")
        return True
    except ValueError:
        return False


def upsert_fx_rates_daily(
    day: str,
    rates: Mapping[str, float],
    source: str = "",
    db_path: Optional[str] = None,
) -> int:
    """Enregistre ou met à jour les taux de change journaliers (base USD) en fail-safe."""
    if not _is_valid_iso_day(day) or not isinstance(rates, Mapping):
        return 0
    day_s = day.strip()
    src_s = str(source or "").strip()
    rows: list[Tuple[str, str, float, str]] = []
    for raw_cur, raw_rate in rates.items():
        cur = str(raw_cur or "").strip().upper()
        rate = _coerce_positive_rate(raw_rate)
        if cur and rate is not None:
            rows.append((day_s, cur, rate, src_s))
    if not rows:
        return 0
    try:
        path = ensure_telemetry_db(db_path)
        with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
            conn.executemany(
                "INSERT INTO fx_rates_daily (day, currency, rate, source) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(day, currency) DO UPDATE SET "
                "rate=excluded.rate, source=excluded.source",
                rows,
            )
            conn.commit()
        return len(rows)
    except Exception as exc:
        logger.debug("Echec upsert_fx_rates_daily (%s): %s", day_s, exc)
        return 0


def load_fx_rates_daily_series(
    currency: str,
    db_path: Optional[str] = None,
) -> list[Tuple[str, float]]:
    """Charge la série historique (day, rate) triée par date croissante pour une devise."""
    cur = str(currency or "").strip().upper()
    if not cur or cur == "USD":
        return []
    path = os.path.abspath(db_path or get_telemetry_db_path())
    if not os.path.exists(path):
        return []
    try:
        with contextlib.closing(open_db(path, readonly=True, create=False, require_version=False)) as conn:
            rows = conn.execute(
                "SELECT day, rate FROM fx_rates_daily WHERE currency = ? ORDER BY day ASC",
                (cur,),
            ).fetchall()
        out: list[Tuple[str, float]] = []
        for r_day, r_rate in rows:
            rate = _coerce_positive_rate(r_rate)
            if r_day and rate is not None:
                out.append((str(r_day), rate))
        return out
    except Exception as exc:
        logger.debug("Echec load_fx_rates_daily_series (%s): %s", cur, exc)
        return []


def resolve_fx_rate_from_series(
    day: str,
    currency: str,
    series: Sequence[Tuple[str, float]],
    *,
    fallback_rate: Optional[float] = None,
) -> float:
    """Résout le taux FX d'un jour depuis une série triée (<= day, sinon plus ancien connu)."""
    cur = str(currency or "").strip().upper()
    if cur == "USD":
        return 1.0
    if series:
        day_s = str(day or "").strip()
        days = [str(item[0]) for item in series]
        idx = bisect_right(days, day_s)
        chosen = series[idx - 1][1] if idx > 0 else series[0][1]
        rate = _coerce_positive_rate(chosen)
        if rate is not None:
            return rate
    fb = _coerce_positive_rate(fallback_rate)
    return fb if fb is not None else 1.0


def get_fx_rate_for_day(
    day: str,
    currency: str,
    *,
    fallback_rate: Optional[float] = None,
    db_path: Optional[str] = None,
) -> float:
    """Résout le taux FX d'un jour via requête SQLite ciblée (<= day, sinon plus ancien connu)."""
    cur = str(currency or "").strip().upper()
    if cur == "USD":
        return 1.0
    day_s = str(day or "").strip()
    path = os.path.abspath(db_path or get_telemetry_db_path())
    if os.path.exists(path):
        try:
            with contextlib.closing(open_db(path, readonly=True, create=False, require_version=False)) as conn:
                row = conn.execute(
                    "SELECT rate FROM fx_rates_daily WHERE currency = ? AND day <= ? ORDER BY day DESC LIMIT 1",
                    (cur, day_s),
                ).fetchone()
                if row is None:
                    row = conn.execute(
                        "SELECT rate FROM fx_rates_daily WHERE currency = ? ORDER BY day ASC LIMIT 1",
                        (cur,),
                    ).fetchone()
            if row is not None:
                rate = _coerce_positive_rate(row[0])
                if rate is not None:
                    return rate
        except Exception as exc:
            logger.debug("Echec get_fx_rate_for_day (%s, %s): %s", day_s, cur, exc)
    fb = _coerce_positive_rate(fallback_rate)
    return fb if fb is not None else 1.0
