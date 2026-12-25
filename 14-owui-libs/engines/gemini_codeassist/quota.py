# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Code Assist Quota
author: Wilfried BARNAVON
version: 6.52.11.2
description: Cache et interrogation distante des quotas Code Assist (windows_5h_weekly) avec endpoint_lock unifié.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.52.11.2: Remplacement de EchoAuth.format_quota_reset_time par engines.helpers.format_quota_reset_time.
# 6.52.11.1: Extraction depuis auth.py et unification endpoint_lock/unlock Auto-Heal.

import orjson
import time
from typing import Any, Optional

import httpx

from echo_constants import build_httpx_timeout
from echo_http import _get_global_client

from ..engine_db import EngineDbStore
from .constants import (
    AGY_BASE_URLS, ECHO_CLIENT_METADATA, ECHO_GLOBAL_TENANT_PROJECT_ID, ECHO_QUOTA_REFRESH_THROTTLE_SEC, MODELS,
)

KV_QUOTA_CACHE = "quota_cache_json"
KV_QUOTA_UPDATED_AT = "quota_updated_at"


def get_quota_cache(db: EngineDbStore, user_id: str) -> Optional[dict[str, Any]]:
    """Lit le dernier instantané de quota mis en cache dans engine_kv."""
    raw = db.get_kv(user_id, KV_QUOTA_CACHE)
    if not raw:
        return None
    try:
        data = orjson.loads(raw)
        return data if isinstance(data, dict) else None
    except (orjson.JSONDecodeError, TypeError):
        return None


def save_quota_cache(db: EngineDbStore, user_id: str, snapshot: dict[str, Any]) -> None:
    """Enregistre un instantané de quota et son horodatage dans engine_kv."""
    now = time.time()
    db.set_kv_many(user_id, {KV_QUOTA_CACHE: orjson.dumps(snapshot).decode("utf-8"), KV_QUOTA_UPDATED_AT: str(now)})


async def _post_with_401_retry(
    http_client: httpx.AsyncClient, url: str, payload: dict[str, Any], headers: dict[str, str],
    db: EngineDbStore, user_id: str, refresh_token: str, token: str, refreshed: bool,
) -> tuple[httpx.Response, str, bool]:
    """Exécute un POST Code Assist et renouvelle une fois le token OAuth2 sur HTTP 401."""
    from .auth import refresh_oauth_token_if_needed

    resp = await http_client.post(url, json=payload, headers=headers, timeout=build_httpx_timeout(15.0))
    if resp.status_code == 401 and not refreshed and refresh_token:
        try:
            new_tok = await refresh_oauth_token_if_needed(
                db, user_id, refresh_token, failed_token=token, client=http_client
            )
        except httpx.RequestError as exc:
            print(f"[ECHO-CA] Échec refresh OAuth2 ({type(exc).__name__}): {exc}", flush=True)
            raise
        refreshed = True
        if new_tok:
            token = new_tok
            headers["Authorization"] = f"Bearer {token}"
            resp = await http_client.post(url, json=payload, headers=headers, timeout=build_httpx_timeout(15.0))
    return resp, token, refreshed


def _extract_rem_frac(obj: dict[str, Any], *, bucket_mode: bool = True) -> float:
    rem = obj.get("remaining")
    if isinstance(rem, dict) and rem.get("case") == "remainingFraction":
        return float(rem.get("value", 0.0 if bucket_mode else 1.0))
    if isinstance(rem, (int, float)):
        return float(rem)
    if "remainingFraction" in obj:
        return float(obj.get("remainingFraction", 0.0 if bucket_mode else 1.0))
    return (0.0 if obj.get("resetTime") else 1.0) if bucket_mode else 1.0


def _parse_quota_summary(groups: list[Any]) -> dict[str, dict[str, Any]]:
    """Parse les buckets Gemini 5h/weekly de retrieveUserQuotaSummary."""
    buckets_map: dict[str, dict[str, Any]] = {}
    for g in groups:
        if not isinstance(g, dict) or any(t in str(g.get("displayName") or "").lower() for t in ("claude", "gpt")):
            continue
        buckets = g.get("buckets") or []
        if buckets:
            for b in buckets:
                if not isinstance(b, dict):
                    continue
                bid, win = str(b.get("bucketId") or "").lower(), str(b.get("window") or "").lower()
                w_key = "5h" if (win == "5h" or "5h" in bid) else "weekly"
                buckets_map[w_key] = {
                    "remainingFraction": _extract_rem_frac(b, bucket_mode=True),
                    "resetTime": str(b.get("resetTime", "N/A")),
                    "disabled": bool(b.get("disabled", False)),
                }
        else:
            buckets_map["weekly"] = {
                "remainingFraction": _extract_rem_frac(g, bucket_mode=False),
                "resetTime": str(g.get("resetTime") or g.get("description") or "N/A"),
                "disabled": bool(g.get("disabled", False)),
            }
    return buckets_map


def _extract_models_quota(raw: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Extrait quotaInfo par modèle et métriques RPD/RPM depuis fetchAvailableModels."""
    models_raw = raw.get("models") or raw.get("availableModels") or {}
    if not isinstance(models_raw, dict):
        return {}, {}
    quota_map: dict[str, dict[str, Any]] = {}
    rates: dict[str, str] = {}
    for mid, mdata in models_raw.items():
        if mid not in MODELS or not isinstance(mdata, dict) or not isinstance(mdata.get("quotaInfo"), dict):
            continue
        qi = mdata["quotaInfo"]
        frac = float(qi["remainingFraction"]) if "remainingFraction" in qi else (0.0 if qi.get("resetTime") else 1.0)
        quota_map[mid] = {"remainingFraction": frac, "resetTime": str(qi.get("resetTime", "N/A"))}
        if not rates or mid == "gemini-4-carbon-high":
            rates = {
                "rpd_rem": str(qi.get("requestsPerDayRemaining", "N/A")), "rpd_lim": str(qi.get("requestsPerDayLimit", "N/A")),
                "rpm_rem": str(qi.get("requestsPerMinuteRemaining", "N/A")), "rpm_lim": str(qi.get("requestsPerMinuteLimit", "N/A")),
            }
    return quota_map, rates


def _fmt_reset(raw_iso: str, frac: Optional[float]) -> str:
    if not raw_iso or raw_iso == "N/A":
        return "N/A"
    try:
        from ..helpers import format_quota_reset_time
        return format_quota_reset_time(raw_iso, remaining_fraction=frac)
    except Exception:
        return raw_iso


def _ordered_mirror_entries(db: EngineDbStore, user_id: str, base_url: Optional[str]) -> list[tuple[Optional[int], str]]:
    norm_mirrors = [u.rstrip("/") for u in AGY_BASE_URLS]
    if base_url:
        custom = base_url.rstrip("/")
        entries: list[tuple[Optional[int], str]] = [
            (norm_mirrors.index(custom) if custom in norm_mirrors else None, custom)
        ]
        entries.extend((i, u) for i, u in enumerate(norm_mirrors) if u != custom)
        return entries
    if not norm_mirrors:
        return []
    start_idx = max(0, db.pick_unlocked_endpoint_url(user_id, len(norm_mirrors)))
    ordered_indices = [(start_idx + i) % len(norm_mirrors) for i in range(len(norm_mirrors))]
    return [(idx, norm_mirrors[idx]) for idx in ordered_indices]


async def fetch_quota_snapshot(
    db: EngineDbStore, user_id: str, provider: Optional[dict[str, Any]] = None, *,
    base_url: Optional[str] = None, force_refresh: bool = False, client: Optional[httpx.AsyncClient] = None,
) -> dict[str, Any]:
    """Récupère et met en cache le quota windows_5h_weekly complet avec endpoint_lock unifié."""
    from .auth import (
        KV_AUTH_MODE, KV_PROJECT_ID, KV_REFRESH_TOKEN, KV_USER_EMAIL, KV_USER_TIER,
        build_ca_headers, ensure_access_token, resolve_oauth_providers,
    )

    src = (resolve_oauth_providers(db, user_id) or [None])[0] if provider is None else (provider if isinstance(provider, dict) else {})
    if src is None:
        return {"mode": "windows_5h_weekly", "configured": False, "auth_sources": [], "quota_type": "NONE", "updated_at": time.time()}

    kv = db.get_kv_many(
        user_id,
        (KV_QUOTA_CACHE, KV_QUOTA_UPDATED_AT, KV_PROJECT_ID, KV_AUTH_MODE, KV_USER_EMAIL, KV_USER_TIER, KV_REFRESH_TOKEN),
    )
    cached: Optional[dict[str, Any]] = None
    if raw_cache := kv.get(KV_QUOTA_CACHE):
        try:
            parsed_cache = orjson.loads(raw_cache)
            if isinstance(parsed_cache, dict):
                cached = parsed_cache
        except (orjson.JSONDecodeError, TypeError):
            cached = None
    try:
        updated_at = float(kv.get(KV_QUOTA_UPDATED_AT) or "0")
    except (TypeError, ValueError):
        updated_at = 0.0
    has_valid_cache = isinstance(cached, dict) and not cached.get("error") and cached.get("quota_type") == "CODE_ASSIST"
    if not force_refresh and has_valid_cache and (time.time() - updated_at) < ECHO_QUOTA_REFRESH_THROTTLE_SEC:
        return cached

    try:
        http_client = client or await _get_global_client()
        token = await ensure_access_token(db, user_id, src, client=http_client)
        project_id = str(src.get("project_id") or kv.get(KV_PROJECT_ID) or ECHO_GLOBAL_TENANT_PROJECT_ID)
        auth_mode = str(src.get("auth_mode") or kv.get(KV_AUTH_MODE) or "")
        user_email = str(src.get("user_email") or kv.get(KV_USER_EMAIL) or "")
        user_tier = str(src.get("user_tier") or kv.get(KV_USER_TIER) or "")
        refresh_token = str(src.get("refresh_token") or kv.get(KV_REFRESH_TOKEN) or "").strip()

        resilience = getattr(getattr(db, "spec", None), "resilience", None)
        lock_min = int(getattr(resilience, "endpoint_lock_min", None) or getattr(resilience, "lock_endpoint_min", None) or 15)
        url_entries = _ordered_mirror_entries(db, user_id, base_url)
        headers = build_ca_headers(token, project_id=project_id, auth_mode=auth_mode)
        token_refreshed, credits_val, ok, last_err = False, "0", False, "Quota fetch failed"
        buckets_map, models_quota, rates = {}, {}, {}

        for url_idx, url_root in url_entries:
            try:
                h_payload = {
                    "cloudaicompanionProject": project_id,
                    "metadata": {**ECHO_CLIENT_METADATA, "duetProject": project_id},
                    "mode": "HEALTH_CHECK",
                }
                h_resp, token, token_refreshed = await _post_with_401_retry(
                    http_client, f"{url_root}:loadCodeAssist", h_payload, headers, db, user_id, refresh_token, token, token_refreshed
                )
                if h_resp.status_code in (429, 500, 503):
                    if url_idx is not None:
                        db.lock_endpoint_url(user_id, url_idx, lock_min)
                    last_err = f"loadCodeAssist HTTP {h_resp.status_code}"
                    continue
                if h_resp.status_code == 200:
                    h_data = h_resp.json()
                    t_obj = h_data.get("paidTier") or h_data.get("paid_tier") or h_data.get("currentTier") or h_data.get("current_tier")
                    if isinstance(t_obj, dict):
                        t_id, t_name = t_obj.get("id"), t_obj.get("name")
                        if tier_label := (f"{t_name} ({t_id})" if t_name and t_id and str(t_name).lower() != str(t_id).lower() else (t_id or t_name)):
                            user_tier = str(tier_label)
                            db.set_kv(user_id, KV_USER_TIER, user_tier)
                        avail = t_obj.get("availableCredits") or t_obj.get("available_credits") or []
                        credits_val = str(sum(int(c.get("creditAmount", 0)) for c in avail if c.get("creditAmount")))

                q_resp, token, token_refreshed = await _post_with_401_retry(
                    http_client, f"{url_root}:retrieveUserQuotaSummary", {"project": project_id}, headers, db, user_id, refresh_token, token, token_refreshed
                )
                if q_resp.status_code in (429, 500, 503):
                    if url_idx is not None:
                        db.lock_endpoint_url(user_id, url_idx, lock_min)
                    last_err = f"retrieveUserQuotaSummary HTTP {q_resp.status_code}"
                    continue
                if q_resp.status_code == 200:
                    groups = (q_resp.json().get("response") or q_resp.json()).get("groups", [])
                    buckets_map = _parse_quota_summary(groups if isinstance(groups, list) else [])
                    ok = True
                else:
                    last_err = f"retrieveUserQuotaSummary HTTP {q_resp.status_code}"

                m_resp, token, token_refreshed = await _post_with_401_retry(
                    http_client, f"{url_root}:fetchAvailableModels", {"project": project_id}, headers, db, user_id, refresh_token, token, token_refreshed
                )
                if m_resp.status_code == 200:
                    models_quota, rates = _extract_models_quota(m_resp.json())
                    ok = True
                elif not ok:
                    last_err = f"fetchAvailableModels HTTP {m_resp.status_code}"
                    if m_resp.status_code in (429, 500, 503):
                        if url_idx is not None:
                            db.lock_endpoint_url(user_id, url_idx, lock_min)
                        continue
                if ok:
                    if url_idx is not None:
                        db.unlock_endpoint_url(user_id, url_idx)
                    break
            except httpx.RequestError as exc:
                last_err = str(exc) or type(exc).__name__
                print(f"[ECHO-CA] Erreur réseau quota ({url_root}): {type(exc).__name__}: {exc}", flush=True)

        if not ok:
            if has_valid_cache:
                return {**cached, "stale": True, "error": last_err}
            return {
                "mode": "windows_5h_weekly", "configured": True, "auth_sources": ["OAUTH2"],
                "quota_type": "CODE_ASSIST", "updated_at": updated_at, "error": last_err,
            }

        q5_info, qw_info = buckets_map.get("5h") or {}, buckets_map.get("weekly") or {}
        q5_disabled = bool(q5_info.get("disabled", False))
        q5_frac, q5_reset_iso = (float(q5_info.get("remainingFraction", 1.0)), str(q5_info.get("resetTime", "N/A"))) if q5_info else (None, "N/A")
        qw_frac, qw_reset_iso = (float(qw_info.get("remainingFraction", 1.0)), str(qw_info.get("resetTime", "N/A"))) if qw_info else (None, "N/A")
        active = ([(q5_frac, q5_reset_iso)] if (q5_frac is not None and not q5_disabled) else []) + ([(qw_frac, qw_reset_iso)] if qw_frac is not None else [])
        if active:
            quota_fraction, quota_reset_iso = min(active, key=lambda x: x[0])
        elif models_quota:
            first_mq = models_quota.get("gemini-4-carbon-high") or next(iter(models_quota.values()))
            quota_fraction, quota_reset_iso = float(first_mq.get("remainingFraction", 1.0)), str(first_mq.get("resetTime", "N/A"))
        else:
            quota_fraction, quota_reset_iso = 1.0, "N/A"

        snapshot: dict[str, Any] = {
            "mode": "windows_5h_weekly", "updated_at": time.time(), "configured": True, "auth_sources": ["OAUTH2"],
            "quota_type": "CODE_ASSIST", "user_email": user_email or None, "user_tier": user_tier or None,
            "project_id": project_id, "tenant_id": ECHO_GLOBAL_TENANT_PROJECT_ID, "credits_val": credits_val,
            "quota_fraction": quota_fraction, "quota_reset_iso": quota_reset_iso,
            "quota_reset": _fmt_reset(quota_reset_iso, quota_fraction),
            "quota_5h_fraction": q5_frac, "quota_5h_reset_iso": q5_reset_iso,
            "quota_5h_reset": _fmt_reset(q5_reset_iso, q5_frac) if q5_info else "N/A",
            "quota_5h_disabled": q5_disabled,
            "quota_weekly_fraction": qw_frac, "quota_weekly_reset_iso": qw_reset_iso,
            "quota_weekly_reset": _fmt_reset(qw_reset_iso, qw_frac) if qw_info else "N/A",
            "quota_rpd_rem": rates.get("rpd_rem", "N/A"), "quota_rpd_lim": rates.get("rpd_lim", "N/A"),
            "quota_rpm_rem": rates.get("rpm_rem", "N/A"), "quota_rpm_lim": rates.get("rpm_lim", "N/A"),
        }
        save_quota_cache(db, user_id, snapshot)
        return snapshot
    except Exception as exc:
        if has_valid_cache:
            return {**cached, "stale": True, "error": str(exc)}
        return {
            "mode": "windows_5h_weekly", "configured": True, "auth_sources": ["OAUTH2"],
            "quota_type": "NONE", "updated_at": updated_at, "error": str(exc),
        }
