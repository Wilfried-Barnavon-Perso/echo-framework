# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Telemetry & Audit Admin Router
author: Wilfried BARNAVON
version: 7.0.0.1
description: Routeur FastAPI d'administration observabilité et audit (/echo/v1/admin/telemetry).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.68.21.1: Découplage de open_webui.models.config vers echo_host_store.HostConfig.
# 6.63.3.1: Détection des instances dérivées via is_known_engine_id() et plafonnement by_engine[:100].
# 6.63.1.2: Repli is_payg sur cost_usd > 0 uniquement pour les engine_id absents de discover_engines() dans get_telemetry_summary().
# 6.61.0.1: Ajout des routes admin /evals/bridge/sessions* pour le Bridge OpenAI Eval éphémère.

import asyncio
import contextlib
import inspect
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from echo_server.echo.http_utils import get_echo_verified_user, resolve_api_lang
from echo_server.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    from echo_audit import (  # type: ignore
        get_audit_db_path,
        iter_audit_jsonl_export,
        verify_audit_chain,
    )
    from echo_db_schema import open_db  # type: ignore
    from echo_eval_bridge import (  # type: ignore
        EvalBridgeConflictError,
        EvalBridgeNotFoundError,
        EvalBridgeValidationError,
        create_eval_bridge_session,
        list_eval_bridge_sessions,
        revoke_eval_bridge_session,
    )
    from echo_evals import (  # type: ignore
        EVAL_LOGICAL_MODELS,
        EvalRunConflictError,
        EvalValidationError,
        delete_eval_run,
        get_active_eval_run_id,
        get_eval_run,
        list_eval_eligible_engines,
        list_eval_runs,
        list_eval_scenarios,
        start_eval_run,
    )
    from echo_i18n import t  # type: ignore
    from echo_pricing import (  # type: ignore
        PRICING_CONFIG_KEY,
        SUPPORTED_CURRENCIES,
        invalidate_pricing_config_cache,
        is_payg_engine,
        load_pricing_config,
        normalize_currency,
        normalize_pricing_config,
        save_pricing_config,
        sync_pricing_and_fx,
    )
    from echo_telemetry import (  # type: ignore
        EVAL_CHAT_ID_PREFIX,
        get_telemetry_db_path,
        load_fx_rates_daily_series,
        resolve_fx_rate_from_series,
    )
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_audit import (  # type: ignore
        get_audit_db_path,
        iter_audit_jsonl_export,
        verify_audit_chain,
    )
    from echo_db_schema import open_db  # type: ignore
    from echo_eval_bridge import (  # type: ignore
        EvalBridgeConflictError,
        EvalBridgeNotFoundError,
        EvalBridgeValidationError,
        create_eval_bridge_session,
        list_eval_bridge_sessions,
        revoke_eval_bridge_session,
    )
    from echo_evals import (  # type: ignore
        EVAL_LOGICAL_MODELS,
        EvalRunConflictError,
        EvalValidationError,
        delete_eval_run,
        get_active_eval_run_id,
        get_eval_run,
        list_eval_eligible_engines,
        list_eval_runs,
        list_eval_scenarios,
        start_eval_run,
    )
    from echo_i18n import t  # type: ignore
    from echo_pricing import (  # type: ignore
        PRICING_CONFIG_KEY,
        SUPPORTED_CURRENCIES,
        invalidate_pricing_config_cache,
        is_payg_engine,
        load_pricing_config,
        normalize_currency,
        normalize_pricing_config,
        save_pricing_config,
        sync_pricing_and_fx,
    )
    from echo_telemetry import (  # type: ignore
        EVAL_CHAT_ID_PREFIX,
        get_telemetry_db_path,
        load_fx_rates_daily_series,
        resolve_fx_rate_from_series,
    )

router = APIRouter()

_EVAL_EXCLUDE_SQL = f"chat_id NOT LIKE '{EVAL_CHAT_ID_PREFIX}%'"

_KIND_TO_TOTAL_KEY = {
    "llm_turn": "llm_turns",
    "subagent_slice": "subagent_slices",
    "tool_call": "tool_calls",
    "cognitive_cascade": "cognitive_cascades",
    "compaction": "compactions",
}

_AUDIT_EVENT_COLUMNS = (
    "seq",
    "ts",
    "event_type",
    "service",
    "actor_id",
    "trace_id",
    "chat_id",
    "sub_sid",
    "resource",
    "action",
    "outcome",
    "meta_json",
    "prev_hash",
    "entry_hash",
)

_AUDIT_SEAL_COLUMNS = (
    "seal_id",
    "sealed_at",
    "first_seq",
    "last_seq",
    "event_count",
    "first_hash",
    "last_hash",
    "seal_hmac",
    "reason",
)

_RECENT_ERROR_COLUMNS = (
    "ts",
    "kind",
    "engine_id",
    "model_id",
    "thinking_level",
    "tool_name",
    "status",
    "error_code",
    "duration_ms",
    "trace_id",
    "chat_id",
)


def _require_admin(request: Optional[Request], user: Any) -> Optional[str]:
    lang = resolve_api_lang(request, user)
    if getattr(user, "role", "") != "admin":
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.models_admin.admin_required", lang),
        )
    return lang


def _open_ro(db_path: str):
    return contextlib.closing(
        open_db(db_path, create=False, readonly=True, require_version=False)
    )


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _window_bounds(days: int) -> tuple[float, str]:
    since_ts = time.time() - days * 86400.0
    since_day = datetime.fromtimestamp(since_ts, timezone.utc).strftime("%Y-%m-%d")
    return since_ts, since_day


def _merge_engine_bucket(
    buckets: dict[tuple[str, str], dict[str, Any]],
    engine_id: str,
    model_id: str,
    events_count: int,
    error_count: int,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    reasoning_tokens: int,
    cost_usd: float,
    total_duration_ms: int,
) -> None:
    key = (str(engine_id or ""), str(model_id or ""))
    entry = buckets.get(key)
    if entry is None:
        entry = {
            "engine_id": key[0],
            "model_id": key[1],
            "events_count": 0,
            "error_count": 0,
            "input_tokens": 0,
            "cached_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0.0,
            "total_duration_ms": 0,
        }
        buckets[key] = entry
    entry["events_count"] += int(events_count or 0)
    entry["error_count"] += int(error_count or 0)
    entry["input_tokens"] += int(input_tokens or 0)
    entry["cached_tokens"] += int(cached_tokens or 0)
    entry["output_tokens"] += int(output_tokens or 0)
    entry["reasoning_tokens"] += int(reasoning_tokens or 0)
    entry["cost_usd"] += float(cost_usd or 0.0)
    entry["total_duration_ms"] += int(total_duration_ms or 0)


@router.get("/summary")
async def get_telemetry_summary(
    request: Request,
    days: int = Query(14, ge=1, le=365),
    currency: Optional[str] = Query(None),
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    since_ts, since_day = _window_bounds(days)
    pricing_cfg = load_pricing_config()
    raw_cur = str(currency or "").strip().upper()
    requested = raw_cur if raw_cur in SUPPORTED_CURRENCIES else ""
    eff_currency = requested or normalize_currency(pricing_cfg.get("default_currency"), fallback="USD")
    fx_series = load_fx_rates_daily_series(eff_currency)
    fallback_rate = (pricing_cfg.get("fx_rates") or {}).get(eff_currency)
    if eff_currency != "USD" and not fx_series and (
        isinstance(fallback_rate, bool) or not isinstance(fallback_rate, (int, float)) or fallback_rate <= 0
    ):
        eff_currency = "USD"

    def _fx_rate_for(day_str: str) -> float:
        if eff_currency == "USD":
            return 1.0
        return resolve_fx_rate_from_series(day_str, eff_currency, fx_series, fallback_rate=fallback_rate)

    otel_enabled = bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip())
    log_format = os.getenv("ECHO_LOG_FORMAT", "json").strip().lower() or "json"
    tel_path = get_telemetry_db_path()
    db_exists = bool(tel_path and os.path.isfile(tel_path))
    db_size_bytes = os.path.getsize(tel_path) if db_exists else 0

    totals: dict[str, Any] = {
        "events_count": 0,
        "error_count": 0,
        "llm_turns": 0,
        "subagent_slices": 0,
        "tool_calls": 0,
        "cognitive_cascades": 0,
        "compactions": 0,
        "input_tokens": 0,
        "cached_tokens": 0,
        "cache_hit_rate": 0.0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "cost_converted": 0.0,
        "avg_duration_ms": 0.0,
    }
    total_duration_ms = 0
    total_cost_converted = 0.0
    engine_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    converted_by_engine: dict[tuple[str, str], float] = {}

    if db_exists:
        with _open_ro(tel_path) as conn:
            # Les lignes agrégées dans telemetry_daily_rollups sont purgées de
            # telemetry_events par rollup_and_prune_telemetry : pas de double compte.
            if _table_exists(conn, "telemetry_events"):
                for row in conn.execute(
                    "SELECT kind, COUNT(*), "
                    "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(input_tokens), 0), "
                    "COALESCE(SUM(cached_tokens), 0), "
                    "COALESCE(SUM(output_tokens), 0), "
                    "COALESCE(SUM(reasoning_tokens), 0), "
                    "COALESCE(SUM(cost_usd), 0.0), "
                    "COALESCE(SUM(duration_ms), 0) "
                    f"FROM telemetry_events WHERE ts >= ? AND {_EVAL_EXCLUDE_SQL} GROUP BY kind",
                    (since_ts,),
                ):
                    kind, count, errors, in_tok, cached_tok, out_tok, reas_tok, cost, dur = row
                    count_i = int(count or 0)
                    totals["events_count"] += count_i
                    totals["error_count"] += int(errors or 0)
                    totals["input_tokens"] += int(in_tok or 0)
                    totals["cached_tokens"] += int(cached_tok or 0)
                    totals["output_tokens"] += int(out_tok or 0)
                    totals["reasoning_tokens"] += int(reas_tok or 0)
                    totals["cost_usd"] += float(cost or 0.0)
                    total_duration_ms += int(dur or 0)
                    total_key = _KIND_TO_TOTAL_KEY.get(str(kind or ""))
                    if total_key:
                        totals[total_key] += count_i

                for row in conn.execute(
                    "SELECT engine_id, model_id, COUNT(*), "
                    "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(input_tokens), 0), "
                    "COALESCE(SUM(cached_tokens), 0), "
                    "COALESCE(SUM(output_tokens), 0), "
                    "COALESCE(SUM(reasoning_tokens), 0), "
                    "COALESCE(SUM(cost_usd), 0.0), "
                    "COALESCE(SUM(duration_ms), 0) "
                    "FROM telemetry_events "
                    f"WHERE ts >= ? AND kind IN ('llm_turn', 'subagent_slice') AND {_EVAL_EXCLUDE_SQL} "
                    "GROUP BY engine_id, model_id",
                    (since_ts,),
                ):
                    _merge_engine_bucket(engine_buckets, *row)

                for d, kind, eid, mid, cost_day in conn.execute(
                    "SELECT strftime('%Y-%m-%d', ts, 'unixepoch'), kind, engine_id, model_id, "
                    "COALESCE(SUM(cost_usd), 0.0) "
                    f"FROM telemetry_events WHERE ts >= ? AND {_EVAL_EXCLUDE_SQL} "
                    "GROUP BY strftime('%Y-%m-%d', ts, 'unixepoch'), kind, engine_id, model_id",
                    (since_ts,),
                ):
                    cost_f = float(cost_day or 0.0)
                    if cost_f == 0.0:
                        continue
                    converted = cost_f * _fx_rate_for(str(d or ""))
                    total_cost_converted += converted
                    if str(kind or "") in ("llm_turn", "subagent_slice"):
                        ekey = (str(eid or ""), str(mid or ""))
                        converted_by_engine[ekey] = converted_by_engine.get(ekey, 0.0) + converted

            if _table_exists(conn, "telemetry_daily_rollups"):
                for row in conn.execute(
                    "SELECT kind, COALESCE(SUM(events_count), 0), "
                    "COALESCE(SUM(error_count), 0), "
                    "COALESCE(SUM(input_tokens), 0), "
                    "COALESCE(SUM(cached_tokens), 0), "
                    "COALESCE(SUM(output_tokens), 0), "
                    "COALESCE(SUM(reasoning_tokens), 0), "
                    "COALESCE(SUM(cost_usd), 0.0), "
                    "COALESCE(SUM(total_duration_ms), 0) "
                    "FROM telemetry_daily_rollups WHERE day >= ? GROUP BY kind",
                    (since_day,),
                ):
                    kind, count, errors, in_tok, cached_tok, out_tok, reas_tok, cost, dur = row
                    count_i = int(count or 0)
                    totals["events_count"] += count_i
                    totals["error_count"] += int(errors or 0)
                    totals["input_tokens"] += int(in_tok or 0)
                    totals["cached_tokens"] += int(cached_tok or 0)
                    totals["output_tokens"] += int(out_tok or 0)
                    totals["reasoning_tokens"] += int(reas_tok or 0)
                    totals["cost_usd"] += float(cost or 0.0)
                    total_duration_ms += int(dur or 0)
                    total_key = _KIND_TO_TOTAL_KEY.get(str(kind or ""))
                    if total_key:
                        totals[total_key] += count_i

                for row in conn.execute(
                    "SELECT engine_id, model_id, COALESCE(SUM(events_count), 0), "
                    "COALESCE(SUM(error_count), 0), "
                    "COALESCE(SUM(input_tokens), 0), "
                    "COALESCE(SUM(cached_tokens), 0), "
                    "COALESCE(SUM(output_tokens), 0), "
                    "COALESCE(SUM(reasoning_tokens), 0), "
                    "COALESCE(SUM(cost_usd), 0.0), "
                    "COALESCE(SUM(total_duration_ms), 0) "
                    "FROM telemetry_daily_rollups "
                    "WHERE day >= ? AND kind IN ('llm_turn', 'subagent_slice') "
                    "GROUP BY engine_id, model_id",
                    (since_day,),
                ):
                    _merge_engine_bucket(engine_buckets, *row)

                for d, kind, eid, mid, cost_day in conn.execute(
                    "SELECT day, kind, engine_id, model_id, COALESCE(SUM(cost_usd), 0.0) "
                    "FROM telemetry_daily_rollups WHERE day >= ? "
                    "GROUP BY day, kind, engine_id, model_id",
                    (since_day,),
                ):
                    cost_f = float(cost_day or 0.0)
                    if cost_f == 0.0:
                        continue
                    converted = cost_f * _fx_rate_for(str(d or ""))
                    total_cost_converted += converted
                    if str(kind or "") in ("llm_turn", "subagent_slice"):
                        ekey = (str(eid or ""), str(mid or ""))
                        converted_by_engine[ekey] = converted_by_engine.get(ekey, 0.0) + converted

    if totals["input_tokens"] > 0:
        totals["cache_hit_rate"] = round(
            totals["cached_tokens"] / totals["input_tokens"], 4
        )
    totals["cost_usd"] = round(totals["cost_usd"], 6)
    totals["cost_converted"] = round(total_cost_converted, 6)
    if totals["events_count"] > 0:
        totals["avg_duration_ms"] = round(
            total_duration_ms / totals["events_count"], 2
        )

    base_specs: Optional[dict[str, Any]] = None
    _is_known_engine_id = None
    try:
        from engines import (
            discover_engines as _discover_engines,
            is_known_engine_id as _is_known_engine_id,
        )

        base_specs = _discover_engines()
    except Exception:
        base_specs = None
        _is_known_engine_id = None

    by_engine = []
    for entry in engine_buckets.values():
        count = entry["events_count"]
        eid = entry["engine_id"]
        ekey = (eid, entry["model_id"])
        is_known = (
            bool(_is_known_engine_id(eid, base_specs))
            if (base_specs is not None and _is_known_engine_id is not None)
            else True
        )
        is_payg = bool(
            is_payg_engine(eid)
            or (base_specs is not None and not is_known and entry["cost_usd"] > 0)
        )
        by_engine.append(
            {
                "engine_id": eid,
                "model_id": entry["model_id"],
                "events_count": count,
                "error_count": entry["error_count"],
                "input_tokens": entry["input_tokens"],
                "cached_tokens": entry["cached_tokens"],
                "output_tokens": entry["output_tokens"],
                "reasoning_tokens": entry["reasoning_tokens"],
                "cost_usd": round(entry["cost_usd"], 6),
                "cost_converted": round(converted_by_engine.get(ekey, 0.0), 6),
                "is_payg": is_payg,
                "avg_duration_ms": (
                    round(entry["total_duration_ms"] / count, 2) if count > 0 else 0.0
                ),
            }
        )
    by_engine.sort(
        key=lambda item: (-item["events_count"], item["engine_id"], item["model_id"])
    )

    return {
        "window_days": days,
        "currency": eff_currency,
        "db_exists": db_exists,
        "db_size_bytes": db_size_bytes,
        "otel_enabled": otel_enabled,
        "log_format": log_format,
        "totals": totals,
        "by_engine": by_engine[:100],
    }


@router.get("/tools")
async def get_telemetry_tools(
    request: Request,
    days: int = Query(14, ge=1, le=365),
    limit: int = Query(50, ge=1, le=200),
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    since_ts, since_day = _window_bounds(days)
    tel_path = get_telemetry_db_path()
    db_exists = bool(tel_path and os.path.isfile(tel_path))
    buckets: dict[str, dict[str, int]] = {}

    def _merge_tool(
        tool_name: str, calls: int, errors: int, total_dur: int, max_dur: int
    ) -> None:
        name = str(tool_name or "")
        entry = buckets.get(name)
        if entry is None:
            entry = {"calls": 0, "errors": 0, "total_dur": 0, "max_dur": 0}
            buckets[name] = entry
        entry["calls"] += int(calls or 0)
        entry["errors"] += int(errors or 0)
        entry["total_dur"] += int(total_dur or 0)
        entry["max_dur"] = max(entry["max_dur"], int(max_dur or 0))

    if db_exists:
        with _open_ro(tel_path) as conn:
            if _table_exists(conn, "telemetry_events"):
                for row in conn.execute(
                    "SELECT tool_name, COUNT(*), "
                    "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(duration_ms), 0), "
                    "COALESCE(MAX(duration_ms), 0) "
                    "FROM telemetry_events "
                    f"WHERE ts >= ? AND kind = 'tool_call' AND {_EVAL_EXCLUDE_SQL} "
                    "GROUP BY tool_name",
                    (since_ts,),
                ):
                    _merge_tool(*row)

            if _table_exists(conn, "telemetry_daily_rollups"):
                for row in conn.execute(
                    "SELECT tool_name, COALESCE(SUM(events_count), 0), "
                    "COALESCE(SUM(error_count), 0), "
                    "COALESCE(SUM(total_duration_ms), 0), "
                    "COALESCE(MAX(max_duration_ms), 0) "
                    "FROM telemetry_daily_rollups "
                    "WHERE day >= ? AND kind = 'tool_call' "
                    "GROUP BY tool_name",
                    (since_day,),
                ):
                    _merge_tool(*row)

    tools = []
    for tool_name, entry in buckets.items():
        calls = entry["calls"]
        errors = entry["errors"]
        tools.append(
            {
                "tool_name": tool_name,
                "calls": calls,
                "errors": errors,
                "error_rate": round(errors / calls, 4) if calls > 0 else 0.0,
                "avg_duration_ms": (
                    round(entry["total_dur"] / calls, 2) if calls > 0 else 0.0
                ),
                "max_duration_ms": entry["max_dur"],
            }
        )
    tools.sort(key=lambda item: (-item["calls"], -item["errors"], item["tool_name"]))

    return {
        "window_days": days,
        "db_exists": db_exists,
        "tools": tools[:limit],
    }


@router.get("/cascades")
async def get_telemetry_cascades(
    request: Request,
    days: int = Query(14, ge=1, le=365),
    limit: int = Query(50, ge=1, le=200),
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    since_ts, _ = _window_bounds(days)
    tel_path = get_telemetry_db_path()
    db_exists = bool(tel_path and os.path.isfile(tel_path))
    cascades: list[dict[str, Any]] = []
    recent_errors: list[dict[str, Any]] = []

    if db_exists:
        with _open_ro(tel_path) as conn:
            if _table_exists(conn, "telemetry_events"):
                for row in conn.execute(
                    "SELECT kind, engine_id, model_id, thinking_level, status, "
                    "error_code, COUNT(*) AS events_count, "
                    "COALESCE(SUM(duration_ms), 0), "
                    "COALESCE(SUM(input_tokens), 0), "
                    "COALESCE(SUM(output_tokens), 0), "
                    "COALESCE(SUM(cost_usd), 0.0) "
                    "FROM telemetry_events "
                    f"WHERE ts >= ? AND kind IN ('cognitive_cascade', 'llm_turn') AND {_EVAL_EXCLUDE_SQL} "
                    "GROUP BY kind, engine_id, model_id, thinking_level, status, error_code "
                    "ORDER BY events_count DESC LIMIT ?",
                    (since_ts, limit),
                ):
                    (
                        kind,
                        engine_id,
                        model_id,
                        thinking_level,
                        status,
                        error_code,
                        count,
                        total_dur,
                        in_tok,
                        out_tok,
                        cost,
                    ) = row
                    count_i = int(count or 0)
                    cascades.append(
                        {
                            "kind": str(kind or ""),
                            "engine_id": str(engine_id or ""),
                            "model_id": str(model_id or ""),
                            "thinking_level": str(thinking_level or ""),
                            "status": str(status or ""),
                            "error_code": str(error_code or ""),
                            "events_count": count_i,
                            "avg_duration_ms": (
                                round(int(total_dur or 0) / count_i, 2)
                                if count_i > 0
                                else 0.0
                            ),
                            "input_tokens": int(in_tok or 0),
                            "output_tokens": int(out_tok or 0),
                            "cost_usd": round(float(cost or 0.0), 6),
                        }
                    )

                for row in conn.execute(
                    f"SELECT {', '.join(_RECENT_ERROR_COLUMNS)} "
                    "FROM telemetry_events "
                    f"WHERE ts >= ? AND status != 'ok' AND {_EVAL_EXCLUDE_SQL} "
                    "ORDER BY ts DESC LIMIT 20",
                    (since_ts,),
                ):
                    recent_errors.append(dict(zip(_RECENT_ERROR_COLUMNS, row)))

    return {
        "window_days": days,
        "db_exists": db_exists,
        "cascades": cascades,
        "recent_errors": recent_errors,
    }


def _delta_pct(cur: float, prev: float) -> Optional[float]:
    if prev == 0:
        return None
    return round(((cur - prev) / prev) * 100.0, 1)


def _empty_drift_counts() -> dict[str, int]:
    return {
        "llm_turns": 0,
        "tool_calls": 0,
        "subagent_slices": 0,
        "cognitive_cascades": 0,
        "tool_errors": 0,
        "loop_traces": 0,
    }


def _query_drift_window(
    conn: sqlite3.Connection,
    start_ts: float,
    end_ts: float,
    *,
    inclusive_end: bool,
) -> tuple[dict[str, int], dict[tuple[str, str], tuple[int, int, int, float]]]:
    upper_op = "<=" if inclusive_end else "<"
    counts = _empty_drift_counts()
    for kind, cnt, errs in conn.execute(
        "SELECT kind, COUNT(*), "
        "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) "
        "FROM telemetry_events "
        f"WHERE ts >= ? AND ts {upper_op} ? AND {_EVAL_EXCLUDE_SQL} "
        "GROUP BY kind",
        (start_ts, end_ts),
    ):
        kind_s = str(kind or "")
        cnt_i = int(cnt or 0)
        if kind_s == "llm_turn":
            counts["llm_turns"] += cnt_i
        elif kind_s == "tool_call":
            counts["tool_calls"] += cnt_i
            counts["tool_errors"] += int(errs or 0)
        elif kind_s == "subagent_slice":
            counts["subagent_slices"] += cnt_i
        elif kind_s == "cognitive_cascade":
            counts["cognitive_cascades"] += cnt_i

    loop_row = conn.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT trace_id FROM telemetry_events "
        f"WHERE ts >= ? AND ts {upper_op} ? "
        "AND kind = 'tool_call' AND status != 'ok' "
        f"AND trace_id != '' AND {_EVAL_EXCLUDE_SQL} "
        "GROUP BY trace_id HAVING COUNT(*) >= 3"
        ")",
        (start_ts, end_ts),
    ).fetchone()
    counts["loop_traces"] = int(loop_row[0] or 0) if loop_row else 0

    reasoning: dict[tuple[str, str], tuple[int, int, int, float]] = {}
    for eid, mid, out_tok, reas_tok, ev_cnt, cost in conn.execute(
        "SELECT engine_id, model_id, "
        "COALESCE(SUM(output_tokens), 0), "
        "COALESCE(SUM(reasoning_tokens), 0), "
        "COUNT(*), "
        "COALESCE(SUM(cost_usd), 0.0) "
        "FROM telemetry_events "
        f"WHERE ts >= ? AND ts {upper_op} ? "
        "AND kind IN ('llm_turn', 'subagent_slice') "
        f"AND {_EVAL_EXCLUDE_SQL} "
        "GROUP BY engine_id, model_id",
        (start_ts, end_ts),
    ):
        key = (str(eid or ""), str(mid or ""))
        reasoning[key] = (
            int(out_tok or 0),
            int(reas_tok or 0),
            int(ev_cnt or 0),
            float(cost or 0.0),
        )
    return counts, reasoning


@router.get("/drift")
async def get_telemetry_drift(
    request: Request,
    days: int = Query(7, ge=1, le=90),
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    tel_path = get_telemetry_db_path()
    db_exists = bool(tel_path and os.path.isfile(tel_path))
    cur_counts = _empty_drift_counts()
    prev_counts = _empty_drift_counts()
    cur_reasoning: dict[tuple[str, str], tuple[int, int, int, float]] = {}
    prev_reasoning: dict[tuple[str, str], tuple[int, int, int, float]] = {}

    if db_exists:
        now = time.time()
        window_sec = days * 86400.0
        with _open_ro(tel_path) as conn:
            if _table_exists(conn, "telemetry_events"):
                cur_counts, cur_reasoning = _query_drift_window(
                    conn, now - window_sec, now, inclusive_end=True
                )
                prev_counts, prev_reasoning = _query_drift_window(
                    conn,
                    now - 2.0 * window_sec,
                    now - window_sec,
                    inclusive_end=False,
                )

    cur_tool_calls = cur_counts["tool_calls"]
    prev_tool_calls = prev_counts["tool_calls"]
    cur_turns = cur_counts["llm_turns"]
    prev_turns = prev_counts["llm_turns"]

    cur_err_rate = round(cur_counts["tool_errors"] / cur_tool_calls, 4) if cur_tool_calls > 0 else 0.0
    prev_err_rate = round(prev_counts["tool_errors"] / prev_tool_calls, 4) if prev_tool_calls > 0 else 0.0
    err_delta = _delta_pct(cur_err_rate, prev_err_rate)
    err_alert = (
        (cur_tool_calls >= 10 and cur_err_rate >= 0.15) or
        (cur_tool_calls >= 10 and err_delta is not None and err_delta >= 50.0 and cur_err_rate >= 0.05)
    )

    cur_loops = int(cur_counts["loop_traces"])
    prev_loops = int(prev_counts["loop_traces"])
    loops_delta = _delta_pct(cur_loops, prev_loops)

    cur_tpt = round(cur_tool_calls / cur_turns, 2) if cur_turns > 0 else 0.0
    prev_tpt = round(prev_tool_calls / prev_turns, 2) if prev_turns > 0 else 0.0
    tpt_delta = _delta_pct(cur_tpt, prev_tpt)

    cur_spt = round(cur_counts["subagent_slices"] / cur_turns, 2) if cur_turns > 0 else 0.0
    prev_spt = round(prev_counts["subagent_slices"] / prev_turns, 2) if prev_turns > 0 else 0.0
    spt_delta = _delta_pct(cur_spt, prev_spt)

    cur_cas = round(cur_counts["cognitive_cascades"] / cur_turns, 4) if cur_turns > 0 else 0.0
    prev_cas = round(prev_counts["cognitive_cascades"] / prev_turns, 4) if prev_turns > 0 else 0.0
    cas_delta = _delta_pct(cur_cas, prev_cas)
    cas_alert = cur_turns >= 10 and (
        cur_cas >= 0.30 or
        (cas_delta is not None and cas_delta >= 50.0 and cur_cas >= 0.10)
    )

    metrics = {
        "tool_error_rate": {
            "current": cur_err_rate,
            "previous": prev_err_rate,
            "delta_pct": err_delta,
            "alert": err_alert,
        },
        "loop_traces_count": {
            "current": cur_loops,
            "previous": prev_loops,
            "delta_pct": loops_delta,
            "alert": cur_loops >= 1,
        },
        "tools_per_turn": {
            "current": cur_tpt,
            "previous": prev_tpt,
            "delta_pct": tpt_delta,
            "alert": cur_turns >= 10 and tpt_delta is not None and tpt_delta >= 50.0,
        },
        "subagents_per_turn": {
            "current": cur_spt,
            "previous": prev_spt,
            "delta_pct": spt_delta,
            "alert": cur_turns >= 10 and spt_delta is not None and spt_delta >= 50.0,
        },
        "cascade_rate": {
            "current": cur_cas,
            "previous": prev_cas,
            "delta_pct": cas_delta,
            "alert": cas_alert,
        },
    }

    reasoning_by_model: list[dict[str, Any]] = []
    all_keys = set(cur_reasoning.keys()) | set(prev_reasoning.keys())
    ranked_keys = sorted(
        all_keys,
        key=lambda k: (-cur_reasoning.get(k, (0, 0, 0, 0.0))[2], k[0], k[1]),
    )[:10]
    for eid, mid in ranked_keys:
        cur_out, cur_reas, cur_ev, _ = cur_reasoning.get((eid, mid), (0, 0, 0, 0.0))
        prev_out, prev_reas, _, _ = prev_reasoning.get((eid, mid), (0, 0, 0, 0.0))
        cur_ratio = round(cur_reas / max(1, cur_out), 4)
        prev_ratio = round(prev_reas / max(1, prev_out), 4)
        r_delta = _delta_pct(cur_ratio, prev_ratio)
        reasoning_by_model.append(
            {
                "engine_id": eid,
                "model_id": mid,
                "current_ratio": cur_ratio,
                "previous_ratio": prev_ratio,
                "delta_pct": r_delta,
                "alert": cur_ev >= 5 and r_delta is not None and abs(r_delta) >= 50.0,
            }
        )

    return {
        "window_days": days,
        "db_exists": db_exists,
        "current": cur_counts,
        "previous": prev_counts,
        "metrics": metrics,
        "reasoning_by_model": reasoning_by_model,
    }


@router.get("/audit")
async def get_audit_events(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    event_type: Optional[str] = None,
    outcome: Optional[str] = None,
    actor_id: Optional[str] = None,
    since_ts: Optional[float] = None,
    until_ts: Optional[float] = None,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    audit_path = get_audit_db_path()
    db_exists = bool(audit_path and os.path.isfile(audit_path))
    db_size_bytes = os.path.getsize(audit_path) if db_exists else 0
    total = 0
    events: list[dict[str, Any]] = []
    seals: list[dict[str, Any]] = []

    if db_exists:
        clauses: list[str] = []
        params: list[Any] = []
        if event_type and event_type.strip():
            clauses.append("event_type = ?")
            params.append(event_type.strip())
        if outcome and outcome.strip():
            clauses.append("outcome = ?")
            params.append(outcome.strip())
        if actor_id and actor_id.strip():
            clauses.append("actor_id = ?")
            params.append(actor_id.strip())
        if since_ts is not None:
            clauses.append("ts >= ?")
            params.append(float(since_ts))
        if until_ts is not None:
            clauses.append("ts <= ?")
            params.append(float(until_ts))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with _open_ro(audit_path) as conn:
            if _table_exists(conn, "audit_events"):
                row = conn.execute(
                    f"SELECT COUNT(*) FROM audit_events {where_sql}",
                    tuple(params),
                ).fetchone()
                total = int(row[0] or 0) if row else 0
                for ev_row in conn.execute(
                    f"SELECT {', '.join(_AUDIT_EVENT_COLUMNS)} FROM audit_events "
                    f"{where_sql} ORDER BY seq DESC LIMIT ? OFFSET ?",
                    tuple(params) + (limit, offset),
                ):
                    events.append(dict(zip(_AUDIT_EVENT_COLUMNS, ev_row)))

            if _table_exists(conn, "audit_seals"):
                for seal_row in conn.execute(
                    f"SELECT {', '.join(_AUDIT_SEAL_COLUMNS)} FROM audit_seals "
                    "ORDER BY seal_id DESC LIMIT 20"
                ):
                    seals.append(dict(zip(_AUDIT_SEAL_COLUMNS, seal_row)))

    return {
        "db_exists": db_exists,
        "db_size_bytes": db_size_bytes,
        "total": total,
        "limit": limit,
        "offset": offset,
        "events": events,
        "seals": seals,
    }


@router.get("/audit/verify")
async def get_audit_verify(
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    audit_path = get_audit_db_path()
    if not audit_path or not os.path.isfile(audit_path):
        return {
            "db_exists": False,
            "valid": True,
            "hmac_mode": "absent",
            "seals_checked": 0,
            "events_checked": 0,
            "first_seq": None,
            "last_seq": None,
            "errors": [],
        }
    result = dict(verify_audit_chain(db_path=audit_path))
    result["db_exists"] = True
    return result


@router.get("/audit/export")
async def export_audit_jsonl(
    request: Request,
    start_ts: Optional[float] = None,
    end_ts: Optional[float] = None,
    event_type: Optional[str] = None,
    user: Any = Depends(get_echo_verified_user),
):
    lang = _require_admin(request, user)
    if start_ts is not None and end_ts is not None and start_ts > end_ts:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.telemetry.invalid_time_range", lang),
        )

    headers = {
        "Content-Disposition": 'attachment; filename="echo-audit-export.jsonl"',
        "Cache-Control": "no-store",
    }
    audit_path = get_audit_db_path()
    if not audit_path or not os.path.isfile(audit_path):
        def _empty_export() -> Iterator[str]:
            yield json.dumps(
                {
                    "_type": "audit_export_manifest",
                    "count": 0,
                    "first_seq": None,
                    "last_seq": None,
                    "empty": True,
                }
            ) + "\n"

        return StreamingResponse(
            _empty_export(),
            media_type="application/x-ndjson",
            headers=headers,
        )

    clean_event_type = (event_type.strip() if event_type else None) or None
    return StreamingResponse(
        iter_audit_jsonl_export(
            start_ts=start_ts,
            end_ts=end_ts,
            event_type=clean_event_type,
            db_path=audit_path,
        ),
        media_type="application/x-ndjson",
        headers=headers,
    )


class PricingConfigUpdatePayload(BaseModel):
    default_currency: Optional[str] = None
    auto_sync_enabled: Optional[bool] = None
    ttl_hours: Optional[int] = Field(None, ge=1, le=168)


def _emit_pricing_audit(actor_id: str, event_type: str, action: str, outcome: str = "ok") -> None:
    """Émet une trace d'audit fail-safe pour les actions tarifaires admin."""
    try:
        ensure_echo_sys_path()
        from echo_audit import record_audit_event  # type: ignore

        record_audit_event(
            event_type=event_type,
            service="echo-webui",
            actor_id=actor_id,
            resource=PRICING_CONFIG_KEY,
            action=action,
            outcome=outcome,
        )
    except Exception:
        pass


async def _write_pricing_config_to_store(normalized: dict[str, Any]) -> None:
    try:
        ensure_echo_sys_path()
        from echo_host_store import HostConfig as Config  # type: ignore

        res = Config.upsert({PRICING_CONFIG_KEY: normalized})
        if inspect.isawaitable(res):
            await res
        invalidate_pricing_config_cache()
        return
    except Exception:
        pass
    await asyncio.to_thread(save_pricing_config, normalized)
    invalidate_pricing_config_cache()


@router.get("/pricing")
async def get_admin_pricing(
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    cfg = load_pricing_config(force_refresh=True)
    return {**cfg, "supported_currencies": list(SUPPORTED_CURRENCIES)}


@router.put("/pricing")
async def put_admin_pricing(
    payload: PricingConfigUpdatePayload,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    current = load_pricing_config(force_refresh=True)
    merged = dict(current)

    if payload.default_currency is not None:
        cur = str(payload.default_currency).strip().upper()
        if cur not in SUPPORTED_CURRENCIES:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported currency: {payload.default_currency}",
            )
        merged["default_currency"] = cur
    if payload.auto_sync_enabled is not None:
        merged["auto_sync_enabled"] = payload.auto_sync_enabled
    if payload.ttl_hours is not None:
        merged["ttl_hours"] = payload.ttl_hours

    updated = normalize_pricing_config(merged)
    await _write_pricing_config_to_store(updated)
    await asyncio.to_thread(_emit_pricing_audit, str(user.id), "admin.pricing.update", "update", "ok")
    return {**updated, "supported_currencies": list(SUPPORTED_CURRENCIES)}


@router.post("/pricing/sync")
async def post_admin_pricing_sync(
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    res = await sync_pricing_and_fx(force=True)
    outcome = "ok" if res.get("ok") else "error"
    await asyncio.to_thread(_emit_pricing_audit, str(user.id), "admin.pricing.sync", "sync", outcome)
    return {**res, "supported_currencies": list(SUPPORTED_CURRENCIES)}


class EvalRunStartPayload(BaseModel):
    engine_id: str
    logical_model: str = "MODEL_APOLLO"
    tech_model_id: Optional[str] = None
    runs: int = Field(3, ge=1, le=5)
    scenario_ids: Optional[list[str]] = None


def _emit_eval_audit(
    actor_id: str,
    event_type: str,
    action: str,
    resource: str = "",
    outcome: str = "ok",
) -> None:
    """Émet une trace d'audit fail-safe pour les actions d'évaluation sémantique admin."""
    try:
        ensure_echo_sys_path()
        from echo_audit import record_audit_event  # type: ignore

        record_audit_event(
            event_type=event_type,
            service="echo-webui",
            actor_id=actor_id,
            resource=resource,
            action=action,
            outcome=outcome,
        )
    except Exception:
        pass


@router.get("/evals/scenarios")
async def get_eval_scenarios(
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    return {
        "scenarios": list_eval_scenarios(),
        "engines": list_eval_eligible_engines(user_id=str(user.id)),
        "logical_models": list(EVAL_LOGICAL_MODELS),
        "active_run_id": get_active_eval_run_id(),
    }


@router.post("/evals/run", status_code=202)
async def post_eval_run(
    payload: EvalRunStartPayload,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    try:
        created = start_eval_run(
            actor_id=str(user.id),
            engine_id=payload.engine_id,
            logical_model=payload.logical_model,
            tech_model_id=payload.tech_model_id,
            runs=payload.runs,
            scenario_ids=payload.scenario_ids,
        )
    except EvalValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except EvalRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    await asyncio.to_thread(
        _emit_eval_audit,
        str(user.id),
        "admin.eval.start",
        "start",
        str(created.get("run_id") or ""),
        "ok",
    )
    return created


@router.get("/evals/runs")
async def get_eval_runs_list(
    request: Request,
    limit: int = Query(30, ge=1, le=100),
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    return {
        "runs": list_eval_runs(limit=limit),
        "active_run_id": get_active_eval_run_id(),
    }


@router.get("/evals/runs/{run_id}")
async def get_eval_run_detail(
    run_id: str,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    lang = _require_admin(request, user)
    rec = get_eval_run(run_id)
    if rec is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.api.eval_run_not_found", lang),
        )
    return rec


@router.delete("/evals/runs/{run_id}")
async def delete_eval_run_by_id(
    run_id: str,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    lang = _require_admin(request, user)
    deleted = delete_eval_run(run_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=t("echo.api.eval_run_not_found", lang),
        )
    await asyncio.to_thread(
        _emit_eval_audit,
        str(user.id),
        "admin.eval.delete",
        "delete",
        run_id,
        "ok",
    )
    return {"deleted": True, "run_id": run_id}


class EvalBridgeCreatePayload(BaseModel):
    ttl_seconds: int = Field(3600, ge=300, le=86400)
    mode: str = "dry_run"
    allowed_engines: list[str]
    max_requests: int = Field(500, ge=1, le=10000)


@router.get("/evals/bridge/sessions")
async def get_eval_bridge_sessions_route(
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    return list_eval_bridge_sessions()


@router.post("/evals/bridge/sessions", status_code=201)
async def post_eval_bridge_session_route(
    payload: EvalBridgeCreatePayload,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    _require_admin(request, user)
    try:
        created = await create_eval_bridge_session(
            actor_id=str(user.id),
            ttl_seconds=payload.ttl_seconds,
            mode=payload.mode,
            allowed_engines=payload.allowed_engines,
            max_requests=payload.max_requests,
            request=request,
        )
    except EvalBridgeValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except EvalBridgeConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    await asyncio.to_thread(
        _emit_eval_audit,
        str(user.id),
        "admin.eval_bridge.create",
        "create",
        str(created.get("token_id") or ""),
        "ok",
    )
    return created


@router.delete("/evals/bridge/sessions/{token_id}")
async def delete_eval_bridge_session_route(
    token_id: str,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    lang = _require_admin(request, user)
    try:
        await revoke_eval_bridge_session(token_id)
    except EvalBridgeNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=t("echo.api.eval_bridge_session_not_found", lang),
        )
    await asyncio.to_thread(
        _emit_eval_audit,
        str(user.id),
        "admin.eval_bridge.revoke",
        "revoke",
        token_id,
        "ok",
    )
    return {"revoked": True, "token_id": token_id}
