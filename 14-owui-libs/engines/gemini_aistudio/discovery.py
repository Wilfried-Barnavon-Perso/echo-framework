# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini AI Studio Discovery
author: Wilfried BARNAVON
version: 6.69.15.1
description: Découverte paginée des modèles AI Studio (/models), cache TTL, construction ModelSpec et suivi d'usage.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.15.1: Utilisation de maybe_strip_gemini_thinking() pour appliquer l'élagage unsupported_levels à la découverte.
# 6.68.29.1: Ajout du plafond _DISCOVERY_CACHE_MAX_ENTRIES (512) et purge passive TTL via _store_discovery_cache.
# 6.64.1.2: Exposition thinking_supported depuis /models et prise en compte du cache persistant d'incompatibilité thinking.
# 6.64.1.1: Création du module autonome de découverte AI Studio, cache TTL et résolution dynamique ModelSpec.

import dataclasses
import hashlib
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx

from echo_constants import build_httpx_timeout
from echo_http import _get_global_client
from echo_paths import sanitize_echo_id

from .._gemini_shared import maybe_strip_gemini_thinking, normalize_gemini_usage
from ..engine_db import EngineDbStore
from ..specs import (
    EngineRoleUnavailableError, EngineSpec, ModelSpec,
    ROLE_CHAT, ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT,
)
from .auth import build_aistudio_headers, resolve_aistudio_keys
from .constants import ENGINE_SPEC, GOOGLE_API_BASE_URL

_DISCOVERY_CACHE_TTL_SEC = 300.0
_DISCOVERY_CACHE_MAX_ENTRIES = 512
_MAX_DISCOVERY_PAGES = 5
_IMAGE_MODEL_MARKERS = ("image", "imagen", "nano-banana")
_EXCLUDED_MODEL_MARKERS = ("embed", "aqa")

_DISCOVERY_LOCK = threading.Lock()
_DISCOVERY_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}


def _store_discovery_cache(
    cache_key: tuple[str, str],
    now: float,
    entries: list[dict[str, Any]],
) -> None:
    """Insère une entrée dans _DISCOVERY_CACHE après purge TTL et plafonnement (sous _DISCOVERY_LOCK)."""
    expired = [k for k, (ts, _) in _DISCOVERY_CACHE.items() if (now - ts) >= _DISCOVERY_CACHE_TTL_SEC]
    for k in expired:
        _DISCOVERY_CACHE.pop(k, None)
    _DISCOVERY_CACHE.pop(cache_key, None)
    while len(_DISCOVERY_CACHE) >= _DISCOVERY_CACHE_MAX_ENTRIES:
        oldest_key = min(_DISCOVERY_CACHE.items(), key=lambda item: item[1][0])[0]
        _DISCOVERY_CACHE.pop(oldest_key, None)
    _DISCOVERY_CACHE[cache_key] = (now, list(entries))


def clear_discovery_cache() -> None:
    """Vide le cache mémoire de découverte des modèles AI Studio."""
    with _DISCOVERY_LOCK:
        _DISCOVERY_CACHE.clear()


def _parse_pos_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _key_cache_id(api_key: str) -> str:
    return hashlib.sha256(str(api_key or "").encode("utf-8")).hexdigest()[:12]


def _classify_aistudio_roles(spec: EngineSpec, mid: str) -> frozenset[str]:
    existing = spec.models.get(mid)
    if existing is not None and not existing.is_template:
        return existing.roles
    low = mid.lower()
    if any(marker in low for marker in _IMAGE_MODEL_MARKERS):
        return frozenset({ROLE_IMAGE_GEN})
    return frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT})


async def probe_aistudio_models(
    api_key: str,
    *,
    client: Optional[httpx.AsyncClient] = None,
    timeout: float = 15.0,
    spec: EngineSpec = ENGINE_SPEC,
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Interroge GET /models?pageSize=1000 (paginé) et filtre les modèles generateContent."""
    key = str(api_key or "").strip()
    if not key:
        return False, "missing_api_key", []

    http_client = client or await _get_global_client()
    headers, req_timeout = build_aistudio_headers(key), build_httpx_timeout(timeout)
    collected: dict[str, dict[str, Any]] = {}
    page_token = ""

    for page_idx in range(_MAX_DISCOVERY_PAGES):
        url = f"{GOOGLE_API_BASE_URL}/models?pageSize=1000" + (f"&pageToken={quote(page_token, safe='')}" if page_token else "")
        try:
            resp = await http_client.get(url, headers=headers, timeout=req_timeout)
        except Exception as exc:
            if page_idx == 0:
                return False, str(exc), []
            break
        if resp.status_code != 200:
            if page_idx == 0:
                return False, f"http_{resp.status_code}", []
            break
        try:
            payload = resp.json()
        except Exception as exc:
            if page_idx == 0:
                return False, str(exc), []
            break
        for raw in (payload.get("models") if isinstance(payload, dict) else None) or []:
            if not isinstance(raw, dict):
                continue
            mid = str(raw.get("name") or "").removeprefix("models/").strip()
            if not mid or mid in collected or "generateContent" not in (raw.get("supportedGenerationMethods") or []):
                continue
            if any(marker in mid.lower() for marker in _EXCLUDED_MODEL_MARKERS):
                continue
            collected[mid] = {
                "id": mid, "label": str(raw.get("displayName") or mid).strip() or mid,
                "roles": _classify_aistudio_roles(spec, mid),
                "max_input_tokens": _parse_pos_int(raw.get("inputTokenLimit")),
                "max_output_tokens": _parse_pos_int(raw.get("outputTokenLimit")),
                "thinking_supported": bool(raw.get("thinking")),
            }
        next_token = str(payload.get("nextPageToken") or "").strip() if isinstance(payload, dict) else ""
        if not next_token:
            break
        page_token = next_token

    return True, "", [collected[mid] for mid in sorted(collected)]


def get_cached_aistudio_model_meta(user_id: str, model_id: str) -> Optional[dict[str, Any]]:
    """Retourne les métadonnées découvertes non expirées pour (user_id, model_id)."""
    tid = str(model_id or "").strip()
    if not user_id or not tid:
        return None
    safe_uid = sanitize_echo_id(user_id)
    now = time.monotonic()
    best_ts = -1.0
    best_entry: Optional[dict[str, Any]] = None
    with _DISCOVERY_LOCK:
        for (c_uid, _), (ts, entries) in _DISCOVERY_CACHE.items():
            if c_uid != safe_uid or (now - ts) >= _DISCOVERY_CACHE_TTL_SEC:
                continue
            if ts > best_ts:
                match = next((e for e in entries if e.get("id") == tid), None)
                if match is not None:
                    best_ts = ts
                    best_entry = dict(match)
    return best_entry


def _resolve_pricing_safe(engine_id: str, model_id: str) -> tuple[Optional[int], Optional[int], Any]:
    """Interroge echo_pricing de manière défensive pour contexte, sortie et tarif."""
    ctx_lim: Optional[int] = None
    out_lim: Optional[int] = None
    pricing: Any = None
    try:
        from echo_pricing import resolve_model_context_window, resolve_model_max_output_tokens, resolve_model_pricing

        ctx_lim = _parse_pos_int(resolve_model_context_window(model_id))
        out_lim = _parse_pos_int(resolve_model_max_output_tokens(model_id))
        pricing = resolve_model_pricing(engine_id, model_id)
    except Exception:
        pass
    return ctx_lim, out_lim, pricing


def build_aistudio_model_spec(
    spec: EngineSpec, tech_model_id: str, role: str, *, discovered_meta: Optional[dict[str, Any]] = None,
) -> tuple[ModelSpec, bool, bool]:
    """Construit (model_spec, input_is_authoritative, output_is_authoritative) pour AI Studio."""
    tid = (tech_model_id or "").strip()
    if not tid or role not in spec.roles:
        raise EngineRoleUnavailableError(tech_model_id, role, spec.engine_id)
    existing = spec.models.get(tid)
    if existing is not None and not existing.is_template and role in existing.roles:
        return existing, True, True
    template = next((m for m in spec.models.values() if m.is_template and role in m.roles), None)
    if template is None:
        template = spec.models.get("gemini-aistudio-image_gen" if role == ROLE_IMAGE_GEN else "gemini-aistudio-chat")
    if template is None:
        raise EngineRoleUnavailableError(tech_model_id, role, spec.engine_id)

    meta = discovered_meta if isinstance(discovered_meta, dict) else {}
    label = str(meta.get("label") or tid).strip() or tid
    p_ctx, p_out, pricing = _resolve_pricing_safe(spec.engine_id, tid)
    disc_in = _parse_pos_int(meta.get("max_input_tokens"))
    in_lim, in_auth = (disc_in, True) if disc_in is not None else ((p_ctx, True) if p_ctx is not None else (template.max_input_tokens, False))
    if role == ROLE_IMAGE_GEN or template.max_output_tokens is None:
        out_lim, out_auth = None, True
    else:
        disc_out = _parse_pos_int(meta.get("max_output_tokens"))
        out_lim, out_auth = (disc_out, True) if disc_out is not None else ((p_out, True) if p_out is not None else (template.max_output_tokens, False))

    replace_kwargs: dict[str, Any] = {
        "id": tid, "label": label, "is_template": False,
        "max_input_tokens": in_lim, "max_output_tokens": out_lim, "pricing": pricing,
    }
    if meta.get("thinking_supported") is False:
        replace_kwargs["thinking"] = None
    model_spec = dataclasses.replace(template, **replace_kwargs)
    return model_spec, in_auth, out_auth


async def discover_aistudio_models(
    spec: EngineSpec, user_id: str, *, role: Optional[str] = None, users_root: Optional[str] = None,
    cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Découvre dynamiquement les modèles AI Studio accessibles avec la clé active."""
    eff_uid = cred_user_id or user_id
    eff_root = cred_users_root if cred_users_root is not None else users_root
    keys = resolve_aistudio_keys(eff_uid, users_root=eff_root)
    if not keys:
        return []
    ok, entries, used_key = False, [], ""
    for candidate_key in keys:
        ok, _, entries = await probe_aistudio_models(candidate_key, spec=spec)
        if ok:
            used_key = candidate_key
            break
    if not ok:
        return []
    with _DISCOVERY_LOCK:
        _store_discovery_cache((sanitize_echo_id(eff_uid), _key_cache_id(used_key)), time.monotonic(), entries)

    db = EngineDbStore(spec, users_root=eff_root)
    results: list[dict[str, Any]] = []
    for entry in entries:
        entry_roles: frozenset[str] = entry["roles"]
        if role and role not in entry_roles:
            continue
        eff_role = role or (ROLE_IMAGE_GEN if ROLE_IMAGE_GEN in entry_roles else next(iter(sorted(entry_roles)), ROLE_CHAT))
        spec_item = build_aistudio_model_spec(spec, entry["id"], eff_role, discovered_meta=entry)[0]
        spec_item = maybe_strip_gemini_thinking(spec_item, db=db, user_id=eff_uid, discovered_meta=entry)
        pub = spec_item.to_public_dict()
        if role is None:
            pub["roles"] = sorted(entry_roles)
        results.append(pub)
    return results


def record_aistudio_usage(
    resolve_db: Callable[[Optional[str]], EngineDbStore], engine_id: str, user_id: str,
    model_spec: ModelSpec, raw_usage: Any, *, users_root: Optional[str] = None,
    cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
) -> None:
    """Enregistre la consommation normalisée dans usage_ledger (et _admin en mode forced)."""
    if not isinstance(raw_usage, dict) or not raw_usage:
        return
    try:
        from echo_pricing import resolve_model_pricing
        pricing = resolve_model_pricing(engine_id, model_spec.id)
    except Exception:
        pricing = None
    usage = normalize_gemini_usage(raw_usage)
    resolve_db(users_root).record_usage(user_id, model_spec.id, usage, pricing)
    eff_uid, eff_root = cred_user_id or user_id, cred_users_root if cred_users_root is not None else users_root
    if (eff_uid, eff_root) != (user_id, users_root):
        resolve_db(eff_root).record_usage(eff_uid, model_spec.id, usage, pricing)
