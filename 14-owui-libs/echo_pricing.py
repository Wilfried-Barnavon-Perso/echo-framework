# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Pricing & Multi-Currency FX Registry
author: Wilfried BARNAVON
version: 6.64.0.1
description: Synchronisation fail-safe des tarifs models.dev, taux FX multi-devises et calcul des coûts PAYG.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.64.0.1: Extraction limit.output -> max_output_tokens dans models_dev_cache et ajout resolve_model_max_output_tokens().
# 6.63.3.1: Résolution des tarifs et libellés via resolve_engine_spec() pour les instances dérivées multi-instances.
# 6.62.6.1: Mutualisation de sync_pricing_and_fx sur echo_http._get_global_client() avec follow_redirects=True et timeout=15.0 par requête.
# 6.59.5.1: Indexation dynamique models.dev (include_all_priced), extraction limit.context et resolve_model_context_window() avec lookup provider/model.
# 6.56.1.1: Création du module SSOT echo_pricing.py (tarifs models.dev, FX Frankfurter/ECB, calcul coût PAYG).

from __future__ import annotations

import contextlib
import copy
import logging
import math
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional

from echo_http import _get_global_client
import orjson

logger = logging.getLogger("echo.pricing")

# --- 1. Constantes SSOT ---

PRICING_CONFIG_KEY = "echo.pricing_config"
SUPPORTED_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "JPY", "CNY")
DEFAULT_CURRENCY = "USD"
DEFAULT_TTL_HOURS = 24
MODELS_DEV_API_URL = "https://models.dev/api.json"
FRANKFURTER_API_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR,GBP,JPY,CNY"
ECB_DAILY_XML_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"

_EFFORT_SUFFIX_RE = re.compile(r"-(?:minimal|low|medium|high|xhigh)$", re.IGNORECASE)
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CACHE_TTL_SEC = 10.0

_PRICING_CFG_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PRICING_CFG_LOCK = threading.Lock()


# --- 2. Helpers de validation et normalisation ---


def _coerce_float(value: Any, *, min_value: float = 0.0, strict_gt: bool = False) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    if strict_gt:
        return num if num > min_value else None
    return num if num >= min_value else None


def normalize_currency(value: Any, *, fallback: str = DEFAULT_CURRENCY) -> str:
    """Normalise un code devise vers SUPPORTED_CURRENCIES avec repli sécurisé."""
    fb = str(fallback or DEFAULT_CURRENCY).strip().upper()
    if fb not in SUPPORTED_CURRENCIES:
        fb = DEFAULT_CURRENCY
    cur = str(value or "").strip().upper()
    return cur if cur in SUPPORTED_CURRENCIES else fb


def _clean_model_price_entry(entry: Any) -> Optional[dict[str, Any]]:
    if not isinstance(entry, Mapping):
        return None
    inp = _coerce_float(entry.get("input_per_1m_usd"), min_value=0.0)
    cached = _coerce_float(entry.get("cached_per_1m_usd", 0.0), min_value=0.0)
    out = _coerce_float(entry.get("output_per_1m_usd"), min_value=0.0)
    if inp is None or cached is None or out is None:
        return None
    cleaned: dict[str, Any] = {
        "input_per_1m_usd": inp,
        "cached_per_1m_usd": cached,
        "output_per_1m_usd": out,
        "as_of": str(entry.get("as_of") or "").strip(),
        "source_id": str(entry.get("source_id") or "").strip(),
    }
    ctx = entry.get("context_window")
    if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
        cleaned["context_window"] = ctx
    out_lim = entry.get("max_output_tokens")
    if isinstance(out_lim, int) and not isinstance(out_lim, bool) and out_lim > 0:
        cleaned["max_output_tokens"] = out_lim
    return cleaned


def normalize_pricing_config(raw: Any) -> dict[str, Any]:
    """Normalise la configuration `echo.pricing_config` selon le schéma canonique."""
    src = raw if isinstance(raw, Mapping) else {}

    default_currency = normalize_currency(src.get("default_currency"), fallback=DEFAULT_CURRENCY)
    auto_sync = src.get("auto_sync_enabled")
    auto_sync_enabled = auto_sync if isinstance(auto_sync, bool) else True

    raw_ttl = src.get("ttl_hours")
    ttl_hours = DEFAULT_TTL_HOURS
    if not isinstance(raw_ttl, bool) and raw_ttl is not None:
        try:
            ttl_hours = max(1, min(168, int(raw_ttl)))
        except (TypeError, ValueError):
            ttl_hours = DEFAULT_TTL_HOURS

    fx_rates: dict[str, float] = {"USD": 1.0}
    raw_fx = src.get("fx_rates")
    if isinstance(raw_fx, Mapping):
        for raw_cur, raw_rate in raw_fx.items():
            cur = str(raw_cur or "").strip().upper()
            if cur in SUPPORTED_CURRENCIES and cur != "USD":
                rate = _coerce_float(raw_rate, min_value=0.0, strict_gt=True)
                if rate is not None:
                    fx_rates[cur] = rate

    models_dev_cache: dict[str, dict[str, Any]] = {}
    raw_models = src.get("models_dev_cache")
    if isinstance(raw_models, Mapping):
        for raw_mid, raw_entry in raw_models.items():
            mid = str(raw_mid or "").strip()
            if not mid:
                continue
            cleaned = _clean_model_price_entry(raw_entry)
            if cleaned is not None:
                models_dev_cache[mid] = cleaned

    last_models_sync_at = _coerce_float(src.get("last_models_sync_at"), min_value=0.0) or 0.0
    last_fx_sync_at = _coerce_float(src.get("last_fx_sync_at"), min_value=0.0) or 0.0

    return {
        "default_currency": default_currency,
        "auto_sync_enabled": auto_sync_enabled,
        "ttl_hours": ttl_hours,
        "fx_rates": fx_rates,
        "fx_as_of": str(src.get("fx_as_of") or "").strip(),
        "fx_source": str(src.get("fx_source") or "").strip(),
        "models_dev_cache": models_dev_cache,
        "last_models_sync_at": last_models_sync_at,
        "last_fx_sync_at": last_fx_sync_at,
        "last_error": str(src.get("last_error") or "").strip(),
    }


# --- 3. Persistance webui.db & cache mémoire ---


def invalidate_pricing_config_cache() -> None:
    """Vide le cache mémoire de la configuration tarifaire."""
    with _PRICING_CFG_LOCK:
        _PRICING_CFG_CACHE.clear()


def _resolve_db_path(webui_db_path: Optional[str] = None) -> str:
    if webui_db_path:
        return str(webui_db_path)
    from engines.helpers import _resolve_webui_db_path
    return _resolve_webui_db_path()


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {str(r[1]) for r in rows}
    except sqlite3.OperationalError:
        return set()


def _decode_json_value(raw_val: Any) -> Any:
    if isinstance(raw_val, (str, bytes)):
        return orjson.loads(raw_val)
    return raw_val


def load_pricing_config(
    *,
    force_refresh: bool = False,
    webui_db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Charge et normalise `echo.pricing_config` depuis webui.db (cache TTL 10s)."""
    db_path = _resolve_db_path(webui_db_path)
    if not db_path:
        return normalize_pricing_config({})

    now = time.monotonic()
    if not force_refresh:
        with _PRICING_CFG_LOCK:
            cached = _PRICING_CFG_CACHE.get(db_path)
            if cached and (now - cached[0]) < _CACHE_TTL_SEC:
                return copy.deepcopy(cached[1])

    val: Any = None
    if os.path.isfile(db_path):
        uri_path = os.path.abspath(db_path).replace("\\", "/")
        try:
            with contextlib.closing(sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=2.0)) as conn:
                cols = _table_columns(conn, "config")
                if "key" in cols and "value" in cols:
                    row = conn.execute(
                        "SELECT value FROM config WHERE key = ? LIMIT 1",
                        (PRICING_CONFIG_KEY,),
                    ).fetchone()
                    if row is not None:
                        val = _decode_json_value(row[0])
                elif "data" in cols:
                    row = conn.execute("SELECT data FROM config LIMIT 1").fetchone()
                    if row is not None:
                        raw_blob = _decode_json_value(row[0])
                        if isinstance(raw_blob, dict):
                            echo_section = raw_blob.get("echo")
                            if isinstance(echo_section, dict) and "pricing_config" in echo_section:
                                val = echo_section.get("pricing_config")
                            else:
                                val = raw_blob.get(PRICING_CONFIG_KEY)
        except Exception as exc:
            logger.debug("Echec lecture pricing_config (%s): %s", db_path, exc)
            val = None

    cfg = normalize_pricing_config(val)
    with _PRICING_CFG_LOCK:
        _PRICING_CFG_CACHE[db_path] = (now, copy.deepcopy(cfg))
    return copy.deepcopy(cfg)


def save_pricing_config(
    cfg: Mapping[str, Any],
    *,
    webui_db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Normalise et persiste `echo.pricing_config` dans webui.db puis invalide le cache."""
    normalized = normalize_pricing_config(cfg)
    db_path = _resolve_db_path(webui_db_path)
    if db_path:
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        encoded = orjson.dumps(normalized).decode("utf-8")
        try:
            with contextlib.closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
                cols = _table_columns(conn, "config")
                if not cols:
                    conn.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)")
                    cols = {"key", "value"}
                if "key" in cols and "value" in cols:
                    cur = conn.execute(
                        "UPDATE config SET value = ? WHERE key = ?",
                        (encoded, PRICING_CONFIG_KEY),
                    )
                    if cur.rowcount == 0:
                        conn.execute(
                            "INSERT INTO config (key, value) VALUES (?, ?)",
                            (PRICING_CONFIG_KEY, encoded),
                        )
                elif "data" in cols:
                    row = conn.execute("SELECT rowid, data FROM config LIMIT 1").fetchone()
                    if row is not None:
                        rowid, raw_data = row[0], row[1]
                        blob = _decode_json_value(raw_data)
                        if not isinstance(blob, dict):
                            blob = {}
                        echo_section = blob.get("echo")
                        if not isinstance(echo_section, dict):
                            echo_section = {}
                            blob["echo"] = echo_section
                        echo_section["pricing_config"] = normalized
                        conn.execute(
                            "UPDATE config SET data = ? WHERE rowid = ?",
                            (orjson.dumps(blob).decode("utf-8"), rowid),
                        )
                    else:
                        blob = {"echo": {"pricing_config": normalized}}
                        conn.execute(
                            "INSERT INTO config (data) VALUES (?)",
                            (orjson.dumps(blob).decode("utf-8"),),
                        )
                conn.commit()
        except Exception as exc:
            logger.debug("Echec sauvegarde pricing_config (%s): %s", db_path, exc)
    invalidate_pricing_config_cache()
    return copy.deepcopy(normalized)


# --- 4. Parseurs models.dev et flux FX ---


def strip_effort_suffix(model_id: str) -> str:
    """Retire un éventuel suffixe d'effort (-minimal/-low/-medium/-high/-xhigh)."""
    return _EFFORT_SUFFIX_RE.sub("", str(model_id or "").strip())


def _build_model_candidates(model_id: str) -> list[str]:
    tid = str(model_id or "").strip()
    base = strip_effort_suffix(tid)
    candidates: list[str] = []
    for raw_c in (tid, base):
        if raw_c and raw_c not in candidates:
            candidates.append(raw_c)
    for raw_c in (tid, base):
        if not raw_c:
            continue
        alt = raw_c.removeprefix("google/") if raw_c.startswith("google/") else f"google/{raw_c}"
        if alt and alt not in candidates:
            candidates.append(alt)
    return candidates


def _extract_models_dev_cost(entry: Any) -> Optional[tuple[float, float, float]]:
    if not isinstance(entry, Mapping):
        return None
    cost = entry.get("cost")
    if not isinstance(cost, Mapping):
        return None
    inp = _coerce_float(cost.get("input", 0.0), min_value=0.0)
    cached_raw = cost.get("cache_read", 0.0)
    cached = _coerce_float(0.0 if cached_raw is None else cached_raw, min_value=0.0)
    out = _coerce_float(cost.get("output", 0.0), min_value=0.0)
    if inp is None or cached is None or out is None:
        return None
    return (inp, cached, out)


def _extract_models_dev_context_window(entry: Any) -> Optional[int]:
    if not isinstance(entry, Mapping):
        return None
    limit = entry.get("limit")
    if not isinstance(limit, Mapping):
        return None
    ctx = limit.get("context")
    if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
        return ctx
    return None


def _extract_models_dev_max_output_tokens(entry: Any) -> Optional[int]:
    if not isinstance(entry, Mapping):
        return None
    limit = entry.get("limit")
    if not isinstance(limit, Mapping):
        return None
    out = limit.get("output")
    if isinstance(out, int) and not isinstance(out, bool) and out > 0:
        return out
    return None


_MODELS_DEV_PROVIDER_PRIORITY: tuple[str, ...] = (
    "google",
    "openai",
    "anthropic",
    "deepseek",
    "mistral",
    "xai",
    "groq",
)


def parse_models_dev_payload(
    payload: Any,
    target_model_ids: Iterable[str],
    *,
    as_of: str = "",
    include_all_priced: bool = False,
) -> dict[str, dict[str, Any]]:
    """Extrait les tarifs USD / 1M jetons (et context_window si présent) depuis models.dev."""
    if not isinstance(payload, Mapping):
        return {}
    as_of_day = str(as_of or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    providers: list[tuple[str, Mapping[str, Any]]] = []
    seen_providers: set[str] = set()
    for pref_id in _MODELS_DEV_PROVIDER_PRIORITY:
        prov_entry = payload.get(pref_id)
        if isinstance(prov_entry, Mapping) and isinstance(prov_entry.get("models"), Mapping):
            providers.append((pref_id, prov_entry["models"]))
            seen_providers.add(pref_id)
    for prov_id, prov_entry in payload.items():
        pid = str(prov_id)
        if pid in seen_providers:
            continue
        if isinstance(prov_entry, Mapping) and isinstance(prov_entry.get("models"), Mapping):
            providers.append((pid, prov_entry["models"]))

    results: dict[str, dict[str, Any]] = {}
    for raw_tid in target_model_ids:
        tid = str(raw_tid or "").strip()
        if not tid or tid in results:
            continue
        candidates = _build_model_candidates(tid)
        matched: Optional[tuple[str, str, tuple[float, float, float], Optional[int], Optional[int]]] = None
        for prov_id, models_map in providers:
            for cand in candidates:
                if cand in models_map:
                    raw_entry = models_map[cand]
                    cost_tuple = _extract_models_dev_cost(raw_entry)
                    if cost_tuple is not None:
                        matched = (
                            prov_id,
                            cand,
                            cost_tuple,
                            _extract_models_dev_context_window(raw_entry),
                            _extract_models_dev_max_output_tokens(raw_entry),
                        )
                        break
            if matched is not None:
                break
        if matched is not None:
            prov_id, matched_key, (inp, cached, out), ctx_win, max_out = matched
            rec: dict[str, Any] = {
                "input_per_1m_usd": inp,
                "cached_per_1m_usd": cached,
                "output_per_1m_usd": out,
                "as_of": as_of_day,
                "source_id": f"{prov_id}/{matched_key}",
            }
            if ctx_win is not None:
                rec["context_window"] = ctx_win
            if max_out is not None:
                rec["max_output_tokens"] = max_out
            results[tid] = rec

    if include_all_priced:
        for prov_id, models_map in providers:
            for raw_mid, raw_entry in models_map.items():
                mid = str(raw_mid or "").strip()
                if not mid:
                    continue
                cost_tuple = _extract_models_dev_cost(raw_entry)
                if cost_tuple is None:
                    continue
                inp, cached, out = cost_tuple
                ctx_win = _extract_models_dev_context_window(raw_entry)
                max_out = _extract_models_dev_max_output_tokens(raw_entry)
                rec = {
                    "input_per_1m_usd": inp,
                    "cached_per_1m_usd": cached,
                    "output_per_1m_usd": out,
                    "as_of": as_of_day,
                    "source_id": f"{prov_id}/{mid}",
                }
                if ctx_win is not None:
                    rec["context_window"] = ctx_win
                if max_out is not None:
                    rec["max_output_tokens"] = max_out
                if mid not in results:
                    results[mid] = rec
                prefixed = f"{prov_id}/{mid}"
                if prefixed not in results:
                    results[prefixed] = dict(rec)
    return results


def parse_frankfurter_payload(payload: Any) -> tuple[str, dict[str, float]]:
    """Parse une réponse Frankfurter base USD vers (YYYY-MM-DD, {devise: taux})."""
    if not isinstance(payload, Mapping):
        return ("", {})
    raw_date = str(payload.get("date") or "").strip()
    day_str = raw_date if _DAY_RE.match(raw_date) else ""
    rates_out: dict[str, float] = {"USD": 1.0}
    raw_rates = payload.get("rates")
    if isinstance(raw_rates, Mapping):
        for raw_cur, raw_rate in raw_rates.items():
            cur = str(raw_cur or "").strip().upper()
            if cur in SUPPORTED_CURRENCIES and cur != "USD":
                rate = _coerce_float(raw_rate, min_value=0.0, strict_gt=True)
                if rate is not None:
                    rates_out[cur] = rate
    return (day_str, rates_out)


def parse_ecb_daily_xml(xml_text: str) -> tuple[str, dict[str, float]]:
    """Parse le flux XML quotidien BCE (base EUR) et convertit les taux vers la base USD."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        return ("", {})
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ("", {})

    day_str = ""
    eur_rates: dict[str, float] = {}
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag != "Cube":
            continue
        t_attr = elem.attrib.get("time")
        if t_attr and _DAY_RE.match(t_attr.strip()):
            day_str = t_attr.strip()
        c_attr = elem.attrib.get("currency")
        r_attr = elem.attrib.get("rate")
        if c_attr and r_attr:
            rate = _coerce_float(r_attr, min_value=0.0, strict_gt=True)
            if rate is not None:
                eur_rates[c_attr.strip().upper()] = rate

    eur_usd = eur_rates.get("USD")
    if eur_usd is None or eur_usd <= 0.0:
        return (day_str, {})

    out: dict[str, float] = {
        "USD": 1.0,
        "EUR": round(1.0 / eur_usd, 6),
    }
    for cur in ("GBP", "JPY", "CNY"):
        eur_cur = eur_rates.get(cur)
        if eur_cur is not None and eur_cur > 0.0:
            out[cur] = round(eur_cur / eur_usd, 6)
    return (day_str, out)


# --- 5. Synchronisation distante fail-safe ---


async def sync_pricing_and_fx(
    *,
    force: bool = False,
    db_path: Optional[str] = None,
    webui_db_path: Optional[str] = None,
    client: Optional[Any] = None,
) -> dict[str, Any]:
    """Synchronise les tarifs models.dev et taux FX (Frankfurter puis repli BCE) en fail-safe."""
    try:
        cfg = load_pricing_config(force_refresh=True, webui_db_path=webui_db_path)
        now = time.time()
        ttl_sec = max(1, int(cfg.get("ttl_hours", DEFAULT_TTL_HOURS))) * 3600.0
        models_fresh = (now - float(cfg.get("last_models_sync_at") or 0.0)) < ttl_sec and bool(cfg.get("models_dev_cache"))
        fx_fresh = (now - float(cfg.get("last_fx_sync_at") or 0.0)) < ttl_sec and len(cfg.get("fx_rates") or {}) > 1

        if not force:
            if not cfg.get("auto_sync_enabled", True) or (models_fresh and fx_fresh):
                return {"ok": True, "skipped": True, "models_synced": 0, "fx_synced": 0, "config": cfg}

        errors: list[str] = []
        models_synced = 0
        fx_synced = 0

        from engines import discover_engines
        import echo_telemetry

        target_ids: list[str] = []
        seen_ids: set[str] = set()
        for spec in discover_engines().values():
            for mid in spec.models:
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    target_ids.append(mid)

        http_client = client if client is not None else await _get_global_client()
        if force or not models_fresh:
            try:
                resp = await http_client.get(MODELS_DEV_API_URL, timeout=15.0, follow_redirects=True)
                resp.raise_for_status()
                payload = resp.json()
                parsed_models = parse_models_dev_payload(payload, target_ids, include_all_priced=True)
                if parsed_models:
                    merged = dict(cfg.get("models_dev_cache") or {})
                    merged.update(parsed_models)
                    cfg["models_dev_cache"] = merged
                    cfg["last_models_sync_at"] = now
                    models_synced = len(parsed_models)
                else:
                    errors.append("models.dev: no matching model pricing")
            except Exception as exc:
                errors.append(f"models.dev: {exc}")

        if force or not fx_fresh:
            fx_day = ""
            fx_rates: dict[str, float] = {}
            fx_source = ""
            frank_err = ""
            try:
                resp = await http_client.get(FRANKFURTER_API_URL, timeout=15.0, follow_redirects=True)
                resp.raise_for_status()
                fx_day, fx_rates = parse_frankfurter_payload(resp.json())
                if len(fx_rates) > 1:
                    fx_source = "frankfurter"
            except Exception as exc:
                frank_err = str(exc)

            if len(fx_rates) <= 1:
                try:
                    resp = await http_client.get(ECB_DAILY_XML_URL, timeout=15.0, follow_redirects=True)
                    resp.raise_for_status()
                    fx_day, fx_rates = parse_ecb_daily_xml(resp.text)
                    if len(fx_rates) > 1:
                        fx_source = "ecb"
                except Exception as exc:
                    detail = f"frankfurter={frank_err or 'empty'}; ecb={exc}"
                    errors.append(f"fx: {detail}")

            if len(fx_rates) > 1:
                as_of_day = fx_day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
                cfg["fx_rates"] = fx_rates
                cfg["fx_as_of"] = as_of_day
                cfg["fx_source"] = fx_source
                cfg["last_fx_sync_at"] = now
                fx_synced = echo_telemetry.upsert_fx_rates_daily(
                    as_of_day, fx_rates, fx_source, db_path=db_path,
                )
            elif not any(e.startswith("fx:") for e in errors):
                errors.append("fx: no usable exchange rates")

        cfg["last_error"] = "; ".join(errors)[:500]
        saved = save_pricing_config(cfg, webui_db_path=webui_db_path)
        return {
            "ok": not errors,
            "skipped": False,
            "models_synced": models_synced,
            "fx_synced": fx_synced,
            "errors": errors,
            "config": saved,
        }
    except Exception as exc:
        logger.debug("Echec sync_pricing_and_fx: %s", exc)
        return {
            "ok": False,
            "skipped": False,
            "models_synced": 0,
            "fx_synced": 0,
            "errors": [str(exc)],
            "config": normalize_pricing_config({}),
        }


# --- 6. Résolution tarifaire & calcul de coût PAYG ---


def is_payg_engine(engine_id: str) -> bool:
    """Retourne True uniquement pour les moteurs facturés à l'usage (quota_mode == 'usage_ledger')."""
    eid = str(engine_id or "").strip()
    if not eid:
        return False
    from engines import get_engine_spec
    try:
        spec = get_engine_spec(eid)
    except KeyError:
        spec = None
    return bool(spec is not None and spec.quota_mode == "usage_ledger")


def _lookup_cached_model_entry(tech_model_id: str) -> Optional[dict[str, Any]]:
    tid = str(tech_model_id or "").strip()
    if not tid:
        return None
    cache = load_pricing_config().get("models_dev_cache") or {}
    if not isinstance(cache, Mapping):
        return None
    base = strip_effort_suffix(tid)
    raw_candidates = [tid, base]
    if "/" in tid:
        raw_candidates.append(tid.split("/", 1)[1])
    if "/" in base:
        raw_candidates.append(base.split("/", 1)[1])
    seen: set[str] = set()
    for cand in raw_candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        if cand in cache:
            cleaned = _clean_model_price_entry(cache[cand])
            if cleaned is not None:
                return cleaned
    return None


def resolve_model_pricing(engine_id: str, tech_model_id: str) -> Optional[Any]:
    """Résout le PricingSpec depuis models_dev_cache pour un moteur PAYG."""
    if not is_payg_engine(engine_id):
        return None
    cleaned = _lookup_cached_model_entry(tech_model_id)
    if cleaned is None:
        return None
    from engines.specs import PricingSpec
    return PricingSpec(
        input_per_1m_usd=cleaned["input_per_1m_usd"],
        cached_per_1m_usd=cleaned["cached_per_1m_usd"],
        output_per_1m_usd=cleaned["output_per_1m_usd"],
    )


def resolve_model_context_window(tech_model_id: str) -> Optional[int]:
    """Résout la fenêtre de contexte (en jetons) depuis models_dev_cache, ou None si absente."""
    cleaned = _lookup_cached_model_entry(tech_model_id)
    if cleaned is None:
        return None
    ctx = cleaned.get("context_window")
    if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
        return ctx
    return None


def resolve_model_max_output_tokens(tech_model_id: str) -> Optional[int]:
    """Résout le plafond de jetons de sortie depuis models_dev_cache, ou None si absent."""
    cleaned = _lookup_cached_model_entry(tech_model_id)
    if cleaned is None:
        return None
    out = cleaned.get("max_output_tokens")
    if isinstance(out, int) and not isinstance(out, bool) and out > 0:
        return out
    return None


def resolve_tech_model_id(engine_id: str, model_id_or_role: str) -> str:
    """Résout un identifiant modèle technique ou un rôle logique vers un tech_model_id."""
    key = str(model_id_or_role or "").strip()
    eid = str(engine_id or "").strip()
    if not key or not eid:
        return key
    from engines import get_engine_spec
    try:
        spec = get_engine_spec(eid)
    except KeyError:
        spec = None
    if spec is None or key in spec.models:
        return key
    from engines.helpers import load_admin_models_config
    admin_cfg = load_admin_models_config()
    admin_erm = ((admin_cfg or {}).get("engine_role_models") or {}).get(eid) or {}
    if isinstance(admin_erm, Mapping):
        mapped = admin_erm.get(key)
        if isinstance(mapped, str) and mapped.strip():
            return mapped.strip()
    default_mapped = spec.default_role_models.get(key)
    if isinstance(default_mapped, str) and default_mapped.strip():
        return default_mapped.strip()
    return key


def compute_payg_cost_usd(
    engine_id: str,
    model_id_or_role: str,
    *,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    reasoning_tokens: int = 0,
) -> float:
    """Calcule le coût estimé en USD pour un appel d'un moteur PAYG."""
    if not is_payg_engine(engine_id):
        return 0.0
    tech_model_id = resolve_tech_model_id(engine_id, model_id_or_role)
    pricing = resolve_model_pricing(engine_id, tech_model_id)
    if pricing is None:
        return 0.0
    from engines.specs import UsageReport
    uncached = max(0, int(input_tokens or 0) - int(cached_tokens or 0))
    usage = UsageReport(
        uncached_input=uncached,
        cached_input=max(0, int(cached_tokens or 0)),
        output_text=max(0, int(output_tokens or 0)),
        output_reasoning=max(0, int(reasoning_tokens or 0)),
    )
    return round(float(pricing.estimate_cost_usd(usage)), 8)


__all__ = [
    "DEFAULT_CURRENCY",
    "DEFAULT_TTL_HOURS",
    "ECB_DAILY_XML_URL",
    "FRANKFURTER_API_URL",
    "MODELS_DEV_API_URL",
    "PRICING_CONFIG_KEY",
    "SUPPORTED_CURRENCIES",
    "compute_payg_cost_usd",
    "invalidate_pricing_config_cache",
    "is_payg_engine",
    "load_pricing_config",
    "normalize_currency",
    "normalize_pricing_config",
    "parse_ecb_daily_xml",
    "parse_frankfurter_payload",
    "parse_models_dev_payload",
    "resolve_model_context_window",
    "resolve_model_pricing",
    "resolve_tech_model_id",
    "save_pricing_config",
    "strip_effort_suffix",
    "sync_pricing_and_fx",
]
