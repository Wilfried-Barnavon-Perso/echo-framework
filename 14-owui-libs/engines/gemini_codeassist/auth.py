# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Code Assist Auth
author: Wilfried BARNAVON
version: 6.67.2.1
description: Helpers OAuth2 (extraction, rafraîchissement, provisioning) et cache projet/quota dans EngineDbStore.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.67.2.1: Court-circuit immédiat sur VALIDATION_REQUIRED + action_url dans provision_google_account().
# 6.67.1.1: Retry 1x httpx.ProtocolError, extraction ineligibleTiers/validationUrl (https://), re-POST onboardUser sans name et continue miroir.
# 6.61.3.1: Extraction cohérente de log_ca_retry, build_next_auth_headers et try_refresh_oauth_401 depuis driver.py.
# 6.52.11.2: Autonomie sans echo_auth (fetch_google_user_info, provision_google_account, retrait repli RO auth_data).
# 6.52.11.1: Store OAuth2 unifié (zéro oauth_refresh_token dans engine_kv) et ré-export helpers depuis quota.py.

import asyncio
import time
import weakref
from typing import Any, Optional, Tuple

import httpx

from echo_constants import build_httpx_timeout, format_google_diag_headers
from echo_http import _get_global_client

from ..engine_db import EngineDbStore
from ..runtime import EngineResilienceRunner
from .constants import (
    AGY_BASE_URLS,
    ANTIGRAVITY_DESKTOP_CLIENT_ID, ANTIGRAVITY_DESKTOP_CLIENT_SECRET,
    ECHO_AGY_USER_AGENT, ECHO_CLIENT_METADATA, ECHO_GLOBAL_TENANT_PROJECT_ID,
    GOOGLE_OAUTH_TOKEN_LIFETIME, GOOGLE_OAUTH_TOKEN_URL,
    GOOGLE_USERINFO_URL,
)

KV_ACCESS_TOKEN = "oauth_access_token"
KV_REFRESH_TOKEN = "oauth_refresh_token"
KV_LAST_REFRESH = "oauth_last_refresh"
KV_PROJECT_ID = "project_id"
KV_USER_EMAIL = "user_email"
KV_USER_TIER = "user_tier"
KV_AUTH_MODE = "auth_mode"
KV_QUOTA_CACHE = "quota_cache_json"
KV_QUOTA_UPDATED_AT = "quota_updated_at"
KV_ENABLE_PAID_CREDITS = "enable_paid_credits"

_REFRESH_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()


def _get_refresh_lock(user_id: str) -> asyncio.Lock:
    """Retourne un verrou asyncio dédié à (event_loop, user_id) sans fuite mémoire."""
    loop_locks = _REFRESH_LOCKS.setdefault(asyncio.get_running_loop(), {})
    key = str(user_id or "")
    lock = loop_locks.get(key)
    if lock is None:
        lock = loop_locks[key] = asyncio.Lock()
    return lock


def save_oauth_tokens(
    db: EngineDbStore,
    user_id: str,
    access_token: str,
    refresh_token: Optional[str] = None,
    last_refresh: Optional[float] = None,
) -> None:
    """Persiste uniquement access_token et l'horodatage dans engine_kv (refresh_token est exclusif à AEAD)."""
    _ = refresh_token
    ts = time.time() if last_refresh is None else float(last_refresh)
    db.set_kv_many(user_id, {KV_ACCESS_TOKEN: access_token, KV_LAST_REFRESH: str(ts)})


def save_project_metadata(
    db: EngineDbStore,
    user_id: str,
    project_id: str,
    user_email: Optional[str] = None,
    user_tier: Optional[str] = None,
    auth_mode: Optional[str] = None,
) -> None:
    """Persiste les métadonnées projet Code Assist dans engine_kv."""
    payload: dict[str, Any] = {KV_PROJECT_ID: project_id}
    if user_email is not None:
        payload[KV_USER_EMAIL] = user_email
    if user_tier is not None:
        payload[KV_USER_TIER] = user_tier
    if auth_mode is not None:
        payload[KV_AUTH_MODE] = auth_mode
    db.set_kv_many(user_id, payload)


def load_oauth_credentials(db: EngineDbStore, user_id: str) -> dict[str, Any]:
    """Charge la fiche OAuth2/projet courante depuis engine_kv."""
    kv = db.get_kv_many(
        user_id,
        (
            KV_LAST_REFRESH,
            KV_ACCESS_TOKEN,
            KV_REFRESH_TOKEN,
            KV_PROJECT_ID,
            KV_USER_EMAIL,
            KV_USER_TIER,
            KV_AUTH_MODE,
        ),
    )
    last_raw = kv.get(KV_LAST_REFRESH) or "0"
    try:
        last_refresh = float(last_raw)
    except (TypeError, ValueError):
        last_refresh = 0.0
    return {
        "user_id": user_id,
        "token": kv.get(KV_ACCESS_TOKEN) or "",
        "refresh_token": kv.get(KV_REFRESH_TOKEN) or "",
        "last_refresh": last_refresh,
        "project_id": kv.get(KV_PROJECT_ID) or "",
        "user_email": kv.get(KV_USER_EMAIL) or "",
        "user_tier": kv.get(KV_USER_TIER) or "",
        "auth_mode": kv.get(KV_AUTH_MODE) or "",
    }


def resolve_oauth_providers(
    db: EngineDbStore,
    user_id: str,
    providers: Optional[list[dict[str, Any]]] = None,
    users_root: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Résout les fournisseurs OAuth2 (AEAD prioritaire, engine_kv runtime)."""
    if providers is not None:
        return [
            p for p in providers
            if isinstance(p, dict) and (
                p.get("token") or p.get("refresh_token") or p.get("type") == "google_oauth2_refresh_token"
            )
        ]
    stored = load_oauth_credentials(db, user_id)
    rec_creds: dict[str, Any] = {}
    if user_id:
        try:
            from echo_state_manager import EchoStateManager

            rec = EchoStateManager(user_id=user_id, db_root_dir=users_root or db._users_root).get_engine_credentials("gemini-codeassist")
            if rec and rec.get("enabled", True) and isinstance(rec.get("credentials"), dict):
                rec_creds = rec["credentials"]
        except Exception:
            rec_creds = {}

    refresh_token = str(rec_creds.get("refresh_token") or stored.get("refresh_token") or "").strip()
    token = str(stored.get("token") or rec_creds.get("token") or rec_creds.get("access_token") or "").strip()
    project_id = str(rec_creds.get("project_id") or stored.get("project_id") or "").strip()
    user_email = str(rec_creds.get("user_email") or stored.get("user_email") or "").strip()
    user_tier = str(rec_creds.get("user_tier") or stored.get("user_tier") or "").strip()
    auth_mode = str(rec_creds.get("auth_mode") or stored.get("auth_mode") or "").strip()
    try:
        last_refresh = float(stored["last_refresh"]) if stored.get("token") else float(rec_creds.get("last_refresh") or stored.get("last_refresh") or 0.0)
    except (TypeError, ValueError):
        last_refresh = 0.0

    if token or refresh_token:
        return [{
            "user_id": user_id,
            "token": token,
            "refresh_token": refresh_token,
            "last_refresh": last_refresh,
            "project_id": project_id,
            "user_email": user_email,
            "user_tier": user_tier,
            "auth_mode": auth_mode,
        }]
    return []


async def refresh_oauth_access_token(
    refresh_token: str,
    *,
    db: Optional[EngineDbStore] = None,
    user_id: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Échange un refresh_token Antigravity Desktop contre un nouveau access_token."""
    if not refresh_token:
        raise ValueError("refresh_token OAuth2 manquant.")
    http_client = client or await _get_global_client()
    resp = await http_client.post(
        GOOGLE_OAUTH_TOKEN_URL,
        data={
            "client_id": ANTIGRAVITY_DESKTOP_CLIENT_ID,
            "client_secret": ANTIGRAVITY_DESKTOP_CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=build_httpx_timeout(30.0),
    )
    resp.raise_for_status()
    payload = resp.json()
    new_token = str(payload.get("access_token") or "").strip()
    if not new_token:
        raise RuntimeError("Réponse OAuth2 dépourvue d'access_token.")
    if db is not None and user_id:
        save_oauth_tokens(db, user_id, new_token, refresh_token=refresh_token)
    return new_token


async def refresh_oauth_token_if_needed(
    db: EngineDbStore,
    user_id: str,
    refresh_token: str,
    *,
    failed_token: str = "",
    client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Rafraîchit l'access_token sous verrou avec double-check anti-course concurrente."""
    async with _get_refresh_lock(user_id):
        stored = load_oauth_credentials(db, user_id)
        cur_tok = str(stored.get("token") or "").strip()
        last_refresh = float(stored.get("last_refresh") or 0.0)
        expired = (not cur_tok) or ((time.time() - last_refresh) > GOOGLE_OAUTH_TOKEN_LIFETIME)
        if cur_tok and not expired and (not failed_token or cur_tok != failed_token):
            return cur_tok
        rt = str(refresh_token or stored.get("refresh_token") or "").strip()
        if not rt and user_id:
            try:
                from echo_state_manager import EchoStateManager

                rec = EchoStateManager(user_id=user_id, db_root_dir=db._users_root).get_engine_credentials("gemini-codeassist")
                if rec and rec.get("enabled", True) and isinstance(rec.get("credentials"), dict):
                    rt = str(rec["credentials"].get("refresh_token") or "").strip()
            except Exception:
                pass
        if not rt:
            raise ValueError("refresh_token OAuth2 manquant.")
        return await refresh_oauth_access_token(rt, db=db, user_id=user_id, client=client)


async def ensure_access_token(
    db: EngineDbStore,
    user_id: str,
    provider: Optional[dict[str, Any]] = None,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Retourne un access_token valide, avec rafraîchissement proactif si expiré."""
    src = provider if isinstance(provider, dict) else {}
    direct_token = str(src.get("token") or "").strip()
    refresh_token = str(src.get("refresh_token") or "").strip()
    if direct_token and not refresh_token:
        return direct_token

    if direct_token and "last_refresh" in src:
        token = direct_token
        try:
            last_refresh = float(src.get("last_refresh") or 0.0)
        except (TypeError, ValueError):
            last_refresh = 0.0
    else:
        stored = load_oauth_credentials(db, user_id)
        token = stored["token"]
        last_refresh = stored["last_refresh"]
        refresh_token = str(refresh_token or stored["refresh_token"] or "").strip()

    is_expired = (not token) or ((time.time() - last_refresh) > GOOGLE_OAUTH_TOKEN_LIFETIME)
    if refresh_token and is_expired:
        return await refresh_oauth_token_if_needed(
            db,
            user_id,
            refresh_token,
            failed_token=token,
            client=client,
        )
    if token:
        return token
    raise RuntimeError("Aucun jeton d'accès OAuth2 Code Assist disponible.")


def build_ca_headers(
    token: str,
    project_id: Optional[str] = None,
    auth_mode: Optional[str] = None,
) -> dict[str, str]:
    """Construit les en-têtes HTTP standards du protocole Code Assist v1internal."""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": ECHO_AGY_USER_AGENT,
        "Authorization": f"Bearer {token}",
    }
    if auth_mode in ("business_agent_platform_paygo", "business_licensed_enterprise") and project_id:
        headers["x-goog-user-project"] = str(project_id)
    return headers


async def validate_oauth_credentials(
    credentials: dict[str, Any],
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[bool, str]:
    """Vérifie la validité d'un access_token ou refresh_token OAuth2."""
    http_client = client or await _get_global_client()
    token = str(credentials.get("token") or credentials.get("access_token") or "").strip()
    refresh_token = str(credentials.get("refresh_token") or "").strip()
    try:
        if not token and refresh_token:
            token = await refresh_oauth_access_token(refresh_token, client=http_client)
        if not token:
            return False, "missing_oauth_token"
        resp = await http_client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=build_httpx_timeout(15.0),
        )
        if resp.status_code == 200:
            return True, "ok"
        return False, f"http_{resp.status_code}"
    except Exception as exc:
        return False, str(exc)


async def fetch_google_user_info(
    access_token: str,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> Optional[str]:
    """Récupère l'adresse email du compte Google lié."""
    http_client = client or await _get_global_client()
    try:
        resp = await http_client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=build_httpx_timeout(10.0),
        )
        if resp.status_code == 200:
            return resp.json().get("email")
    except Exception as exc:
        print(f"[ECHO-CA] Erreur UserInfo: {exc}", flush=True)
    return None


def _extract_project_id(data: dict[str, Any]) -> Optional[str]:
    raw = data.get("cloudaicompanionProject")
    return raw.get("id") if isinstance(raw, dict) else raw


def _extract_tier_and_credits(data: dict[str, Any]) -> Tuple[Optional[str], float]:
    t_obj = data.get("paidTier") or data.get("paid_tier") or data.get("currentTier") or data.get("current_tier")
    if not isinstance(t_obj, dict):
        return None, 0.0
    t_id, t_name = t_obj.get("id"), t_obj.get("name")
    tier_id = f"{t_name} ({t_id})" if (t_name and t_id and str(t_name).lower() != str(t_id).lower()) else (t_id or t_name)
    credits = 0.0
    for item in (t_obj.get("availableCredits") or t_obj.get("available_credits") or []):
        if isinstance(item, dict) and item.get("creditType") == "GOOGLE_ONE_AI":
            try:
                credits += float(item.get("creditAmount", 0))
            except (TypeError, ValueError):
                pass
    return (str(tier_id) if tier_id else None), credits


def _extract_ineligible_diag(data: dict[str, Any]) -> dict[str, str]:
    items = [it for it in (data.get("ineligibleTiers") or data.get("ineligible_tiers") or []) if isinstance(it, dict)]
    if not items:
        return {}
    item = next((it for it in items if it.get("validationUrl") or it.get("reasonCode") == "VALIDATION_REQUIRED"), items[0])
    raw_url = item.get("validationUrl") or item.get("validationLearnMoreUrl")
    url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip().startswith("https://") else ""
    out = {
        "reason_code": str(item.get("reasonCode") or item.get("reason_code") or "").strip(),
        "reason_message": str(item.get("reasonMessage") or item.get("reason_message") or item.get("validationErrorMessage") or "").strip(),
        "action_url": url,
        "action_label": str(item.get("validationUrlLinkText") or item.get("validationLearnMoreLinkText") or "").strip() if url else "",
    }
    return {k: v for k, v in out.items() if v}


async def provision_google_account(
    db: EngineDbStore,
    access_token: str,
    user_id: str = "",
    *,
    client: Optional[httpx.AsyncClient] = None,
    diag_out: Optional[dict[str, Any]] = None,
) -> Tuple[Optional[str], Optional[str], Optional[float]]:
    """Découvre le tier, provisionne le projet Code Assist (onboardUser/LRO) et retourne (project_id, tier_id, g1_credits)."""
    http_client = client or await _get_global_client()
    headers = build_ca_headers(access_token)
    norm_mirrors = [u.rstrip("/") for u in AGY_BASE_URLS]
    if not norm_mirrors:
        return None, None, None
    resilience = getattr(getattr(db, "spec", None), "resilience", None)
    lock_min = int(getattr(resilience, "endpoint_lock_min", None) or getattr(resilience, "lock_endpoint_min", None) or 15)
    start_idx = max(0, db.pick_unlocked_endpoint_url(user_id, len(norm_mirrors))) if user_id else 0
    ordered_indices = [(start_idx + i) % len(norm_mirrors) for i in range(len(norm_mirrors))]
    project_id: Optional[str] = None
    tier_id: Optional[str] = None
    g1_credits = 0.0
    for url_idx in ordered_indices:
        base_url = norm_mirrors[url_idx]
        proto_retried = False
        while True:
            try:
                load_payload = {"metadata": {**ECHO_CLIENT_METADATA, "duetProject": None}}
                resp = await http_client.post(f"{base_url}:loadCodeAssist", json=load_payload, headers=headers, timeout=build_httpx_timeout(20.0))
                if resp.status_code != 200:
                    if user_id and resp.status_code in (429, 500, 503):
                        db.lock_endpoint_url(user_id, url_idx, lock_min)
                    print(f"[ECHO-CA] loadCodeAssist HTTP {resp.status_code} ({base_url}){format_google_diag_headers(resp.headers)}", flush=True)
                    break
                data = resp.json()
                if user_id:
                    db.unlock_endpoint_url(user_id, url_idx)
                project_id = _extract_project_id(data)
                tier_id, g1_credits = _extract_tier_and_credits(data)
                credits_out: Optional[float] = g1_credits if g1_credits > 0 else None
                if project_id:
                    return project_id, (tier_id or "standard-tier"), credits_out
                inelig = _extract_ineligible_diag(data)
                if diag_out is not None and inelig:
                    for k, v in inelig.items():
                        diag_out.setdefault(k, v)
                allowed = data.get("allowedTiers") or data.get("allowed_tiers") or []
                allowed_ids = [t.get("id") for t in allowed if isinstance(t, dict) and t.get("id")]
                print(f"[ECHO-CA] loadCodeAssist sans project_id ({base_url}): allowed={allowed_ids}, ineligible={inelig or None}", flush=True)
                if inelig.get("reason_code") == "VALIDATION_REQUIRED" and inelig.get("action_url"):
                    return None, tier_id, credits_out
                selected = next((t.get("id") for t in allowed if isinstance(t, dict) and (t.get("isDefault") or t.get("is_default"))), None)
                tier_id = str(selected or "free-tier")
                onboard_payload: dict[str, Any] = {"tierId": tier_id, "metadata": {**ECHO_CLIENT_METADATA, "duetProject": project_id}}
                if tier_id != "free-tier":
                    onboard_payload["cloudaicompanionProject"] = None
                ob_resp = await http_client.post(f"{base_url}:onboardUser", json=onboard_payload, headers=headers, timeout=build_httpx_timeout(20.0))
                if ob_resp.status_code == 200:
                    lro = ob_resp.json()
                    op_name = lro.get("name")
                    if not lro.get("done") and not op_name:
                        for _ in range(6):
                            await asyncio.sleep(3)
                            re_resp = await http_client.post(f"{base_url}:onboardUser", json=onboard_payload, headers=headers, timeout=build_httpx_timeout(20.0))
                            if re_resp.status_code != 200:
                                print(f"[ECHO-CA] onboardUser retry HTTP {re_resp.status_code} ({base_url}){format_google_diag_headers(re_resp.headers)}", flush=True)
                                break
                            lro = re_resp.json()
                            op_name = lro.get("name")
                            if lro.get("done") or op_name or (isinstance(lro.get("response"), dict) and _extract_project_id(lro["response"])):
                                break
                    if not lro.get("done") and op_name and not (isinstance(lro.get("response"), dict) and _extract_project_id(lro["response"])):
                        for _ in range(12):
                            await asyncio.sleep(5)
                            op_resp = await http_client.get(f"{base_url}/{op_name}", headers=headers, timeout=build_httpx_timeout(10.0))
                            if op_resp.status_code == 200:
                                lro = op_resp.json()
                                if lro.get("done"):
                                    break
                            else:
                                print(f"[ECHO-CA] onboardUser LRO HTTP {op_resp.status_code} ({base_url}){format_google_diag_headers(op_resp.headers)}", flush=True)
                    res_obj = lro.get("response") if isinstance(lro.get("response"), dict) else {}
                    if pid := _extract_project_id(res_obj):
                        final_tier, final_credits = _extract_tier_and_credits(res_obj)
                        return pid, (final_tier or tier_id), (final_credits if final_credits > 0 else credits_out)
                    if lro.get("done") and isinstance(lro.get("error"), dict):
                        err_msg = str(lro["error"].get("message") or lro["error"]).strip()
                        print(f"[ECHO-CA] onboardUser error ({base_url}): {err_msg}", flush=True)
                        if diag_out is not None and err_msg:
                            diag_out.setdefault("reason_message", err_msg)
                    print(f"[ECHO-CA] onboardUser sans project_id ({base_url}): done={lro.get('done')}, keys={sorted(lro.keys())}", flush=True)
                else:
                    print(f"[ECHO-CA] onboardUser HTTP {ob_resp.status_code} ({base_url}){format_google_diag_headers(ob_resp.headers)}", flush=True)
                break
            except httpx.ProtocolError as exc:
                if not proto_retried:
                    proto_retried = True
                    print(f"[ECHO-CA] ProtocolError ({base_url}), retry immédiat: {type(exc).__name__}: {exc}", flush=True)
                    continue
                if user_id:
                    db.lock_endpoint_url(user_id, url_idx, lock_min)
                print(f"[ECHO-CA] Erreur Provisioning ({base_url}): {type(exc).__name__}: {exc}", flush=True)
                break
            except httpx.RequestError as exc:
                if user_id:
                    db.lock_endpoint_url(user_id, url_idx, lock_min)
                print(f"[ECHO-CA] Erreur Provisioning ({base_url}): {type(exc).__name__}: {exc}", flush=True)
                break
            except Exception as exc:
                print(f"[ECHO-CA] Erreur Provisioning Critique ({base_url}): {type(exc).__name__}: {exc}", flush=True)
                break
    return project_id, tier_id, (g1_credits if g1_credits > 0 else None)


def log_ca_retry(mode: str, reason: str, action: str, wait_sec: float, target_url: str, diag: str = "") -> None:
    detail = f" dans {wait_sec:.1f}s" if wait_sec > 0.0 else ""
    print(f"[ECHO-RETRY] ({mode}) {reason} -> {action}{detail} ({target_url}){diag}", flush=True)


async def build_next_auth_headers(
    prov_list: list[dict[str, Any]],
    runner: EngineResilienceRunner,
    cred_user_id: str,
    client: httpx.AsyncClient,
    db: EngineDbStore,
) -> Optional[dict[str, str]]:
    """Prépare les en-têtes OAuth2 du fournisseur actif ou bascule si project_id absent."""
    provider = prov_list[runner.cred_idx]
    project_id = str(provider.get("project_id") or "").strip()
    if not project_id:
        if provider.get("refresh_token") or provider.get("token"):
            project_id = ECHO_GLOBAL_TENANT_PROJECT_ID
        elif runner.try_switch_cred():
            return None
        else:
            raise RuntimeError("Configuration OAuth2 Code Assist invalide (project_id manquant).")
    token = await ensure_access_token(db, cred_user_id, provider, client=client)
    return build_ca_headers(token, project_id=project_id, auth_mode=provider.get("auth_mode"))


async def try_refresh_oauth_401(
    prov_list: list[dict[str, Any]],
    runner: EngineResilienceRunner,
    cred_user_id: str,
    failed_tok: str,
    refreshed_creds: set[int],
    mode: str,
    reason: str,
    client: httpx.AsyncClient,
    db: EngineDbStore,
) -> bool:
    """Tente un refresh OAuth2 unique suite à une réponse 401."""
    if runner.cred_idx in refreshed_creds:
        return False
    provider = prov_list[runner.cred_idx]
    rt = str(provider.get("refresh_token") or "").strip()
    try:
        new_tok = await refresh_oauth_token_if_needed(db, cred_user_id, rt, failed_token=failed_tok, client=client)
    except Exception as exc:
        print(f"[ECHO-CA] Échec refresh OAuth2 ({type(exc).__name__}): {exc}", flush=True)
        return False
    refreshed_creds.add(runner.cred_idx)
    prov_list[runner.cred_idx] = {**provider, "token": new_tok, "last_refresh": time.time()}
    log_ca_retry(mode, reason, "refresh_oauth", 0.0, AGY_BASE_URLS[runner.url_idx])
    return True


# Ré-exports rétrocompatibles depuis le module quota dédié
from .quota import (  # noqa: E402,F401
    KV_QUOTA_CACHE,
    KV_QUOTA_UPDATED_AT,
    fetch_quota_snapshot,
    get_quota_cache,
    save_quota_cache,
)
