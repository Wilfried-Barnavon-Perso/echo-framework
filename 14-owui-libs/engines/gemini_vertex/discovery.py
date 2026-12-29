# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Vertex AI Discovery
author: Wilfried BARNAVON
version: 6.69.15.1
description: Découverte best-effort des modèles publisher Vertex AI, cache TTL, ModelSpec dynamique et usage_ledger.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.15.1: Utilisation de maybe_strip_gemini_thinking() pour appliquer l'élagage unsupported_levels à la découverte.
# 6.68.29.1: Ajout du plafond _DISCOVERY_CACHE_MAX_ENTRIES (512) et purge passive TTL via _store_discovery_cache.
# 6.66.0.2: Prise en compte du cache persistant d'incompatibilité thinking (model_meta:<id>.thinking_supported=False).
# 6.66.0.1: Création initiale du moteur Gemini Vertex AI (OAuth2 PKCE/SSH).

import dataclasses
import logging
import threading
import time
from typing import Any, Optional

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
from .auth import build_vertex_headers, ensure_vertex_access_token, has_active_vertex_credentials
from .constants import ENGINE_SPEC, build_vertex_publisher_models_url, normalize_vertex_location

log = logging.getLogger(__name__)

_DISCOVERY_CACHE_TTL_SEC = 300.0
_DISCOVERY_CACHE_MAX_ENTRIES = 512
_MAX_DISCOVERY_PAGES = 3
_MODEL_INCLUDED_MARKERS = ("gemini", "imagen", "nano-banana")
_MODEL_EXCLUDED_MARKERS = ("embed", "aqa", "text-embedding", "gecko")
_IMAGE_MODEL_MARKERS = ("image", "imagen", "nano-banana")

_DISCOVERY_LOCK = threading.Lock()
_DISCOVERY_CACHE: dict[tuple[str, str, str, str], tuple[float, list[dict[str, Any]]]] = {}  # (safe_uid, engine_id, project_id, location)


def _store_discovery_cache(
    cache_key: tuple[str, str, str, str],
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
    """Vide le cache mémoire de découverte des modèles Vertex AI."""
    with _DISCOVERY_LOCK:
        _DISCOVERY_CACHE.clear()


def _safe_uid(user_id: str) -> str:
    try:
        return sanitize_echo_id(user_id)
    except Exception:
        return str(user_id or "")


def _parse_pos_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _classify_vertex_roles(spec: EngineSpec, mid: str) -> frozenset[str]:
    existing = spec.models.get(mid)
    if existing is not None and not existing.is_template:
        return existing.roles
    return frozenset({ROLE_IMAGE_GEN}) if any(m in mid.lower() for m in _IMAGE_MODEL_MARKERS) else frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT})


def _extract_publisher_model_id(raw_name: Any) -> str:
    name = str(raw_name or "").strip()
    return (name.rsplit("/models/", 1)[-1] if "/models/" in name else name).removeprefix("publishers/google/models/").strip()


async def probe_vertex_publisher_models(
    access_token: str, project_id: str, location: str, *,
    spec: EngineSpec = ENGINE_SPEC, client: Optional[httpx.AsyncClient] = None, timeout: float = 15.0,
) -> tuple[bool, int, list[dict[str, Any]]]:
    """Sonde best-effort GET v1beta1/publishers/google/models (max 3 pages)."""
    token, pid, loc = str(access_token or "").strip(), str(project_id or "").strip(), normalize_vertex_location(location)
    if not token or not pid:
        return False, 0, []

    http_client = client or await _get_global_client()
    headers, req_timeout = build_vertex_headers(token, pid), build_httpx_timeout(timeout)
    collected: dict[str, dict[str, Any]] = {}
    page_token = ""

    for page_idx in range(_MAX_DISCOVERY_PAGES):
        url = build_vertex_publisher_models_url(loc, page_size=100, page_token=page_token)
        try:
            resp = await http_client.get(url, headers=headers, timeout=req_timeout)
        except Exception as exc:
            log.debug(f"[ECHO-VERTEX] Sonde modèles impossible ({loc}): {exc}")
            return (False, 0, []) if page_idx == 0 else (True, 200, [collected[m] for m in sorted(collected)])
        if resp.status_code != 200:
            return (False, int(resp.status_code), []) if page_idx == 0 else (True, 200, [collected[m] for m in sorted(collected)])
        try:
            payload = resp.json()
        except Exception as exc:
            log.debug(f"[ECHO-VERTEX] JSON sonde modèles invalide ({loc}): {exc}")
            return (False, 0, []) if page_idx == 0 else (True, 200, [collected[m] for m in sorted(collected)])

        raw_list = (payload.get("publisherModels") or payload.get("models") or []) if isinstance(payload, dict) else []
        for raw in raw_list:
            if not isinstance(raw, dict):
                continue
            mid = _extract_publisher_model_id(raw.get("name"))
            low = mid.lower()
            if not mid or mid in collected or not any(m in low for m in _MODEL_INCLUDED_MARKERS) or any(m in low for m in _MODEL_EXCLUDED_MARKERS):
                continue
            collected[mid] = {
                "id": mid, "label": str(raw.get("displayName") or raw.get("display_name") or mid).strip() or mid,
                "roles": _classify_vertex_roles(spec, mid),
                "max_input_tokens": _parse_pos_int(raw.get("inputTokenLimit")),
                "max_output_tokens": _parse_pos_int(raw.get("outputTokenLimit")),
            }
        next_token = str(payload.get("nextPageToken") or "").strip() if isinstance(payload, dict) else ""
        if not next_token:
            break
        page_token = next_token

    return True, 200, [collected[mid] for mid in sorted(collected)]


def get_cached_vertex_model_meta(user_id: str, engine_id: str, model_id: str) -> Optional[dict[str, Any]]:
    """Retourne les métadonnées découvertes non expirées pour (user_id, engine_id, model_id)."""
    tid = str(model_id or "").strip()
    if not user_id or not engine_id or not tid:
        return None
    safe_uid, now, best_ts, best_entry = _safe_uid(user_id), time.monotonic(), -1.0, None
    with _DISCOVERY_LOCK:
        for (c_uid, c_eid, _, _), (ts, entries) in _DISCOVERY_CACHE.items():
            if c_uid != safe_uid or c_eid != engine_id or (now - ts) >= _DISCOVERY_CACHE_TTL_SEC or ts <= best_ts:
                continue
            match = next((e for e in entries if e.get("id") == tid), None)
            if match is not None:
                best_ts, best_entry = ts, dict(match)
    return best_entry


def _resolve_pricing_safe(engine_id: str, model_id: str) -> tuple[Optional[int], Optional[int], Any]:
    """Interroge echo_pricing de manière défensive pour contexte, sortie et tarif."""
    try:
        from echo_pricing import resolve_model_context_window, resolve_model_max_output_tokens, resolve_model_pricing

        return (
            _parse_pos_int(resolve_model_context_window(model_id)),
            _parse_pos_int(resolve_model_max_output_tokens(model_id)),
            resolve_model_pricing(engine_id, model_id),
        )
    except Exception:
        return None, None, None


def build_vertex_model_spec(
    spec: EngineSpec, tech_model_id: str, role: str, *, discovered_meta: Optional[dict[str, Any]] = None,
) -> tuple[ModelSpec, bool, bool]:
    """Construit (model_spec, input_is_authoritative, output_is_authoritative) pour Vertex AI."""
    tid = (tech_model_id or "").strip()
    if not tid or role not in spec.roles:
        raise EngineRoleUnavailableError(tech_model_id, role, spec.engine_id)
    existing = spec.models.get(tid)
    meta = discovered_meta if isinstance(discovered_meta, dict) else {}
    if existing is not None and not existing.is_template and role in existing.roles:
        if meta.get("thinking_supported") is False and existing.thinking is not None:
            return dataclasses.replace(existing, thinking=None), True, True
        return existing, True, True
    template = next((m for m in spec.models.values() if m.is_template and role in m.roles), None) or spec.models.get(
        "gemini-vertex-image_gen" if role == ROLE_IMAGE_GEN else "gemini-vertex-chat"
    )
    if template is None:
        raise EngineRoleUnavailableError(tech_model_id, role, spec.engine_id)

    label = str(meta.get("label") or tid).strip() or tid
    p_ctx, p_out, pricing = _resolve_pricing_safe(spec.engine_id, tid)
    disc_in, disc_out = _parse_pos_int(meta.get("max_input_tokens")), _parse_pos_int(meta.get("max_output_tokens"))
    in_lim, in_auth = (disc_in, True) if disc_in is not None else ((p_ctx, True) if p_ctx is not None else (template.max_input_tokens, False))
    if role == ROLE_IMAGE_GEN or template.max_output_tokens is None:
        out_lim, out_auth = None, True
    else:
        out_lim, out_auth = (disc_out, True) if disc_out is not None else ((p_out, True) if p_out is not None else (template.max_output_tokens, False))
    replace_kwargs: dict[str, Any] = {
        "id": tid, "label": label, "is_template": False,
        "max_input_tokens": in_lim, "max_output_tokens": out_lim, "pricing": pricing,
    }
    if meta.get("thinking_supported") is False:
        replace_kwargs["thinking"] = None
    return dataclasses.replace(template, **replace_kwargs), in_auth, out_auth


async def discover_vertex_models(
    spec: EngineSpec, user_id: str, db: EngineDbStore, *,
    role: Optional[str] = None, users_root: Optional[str] = None,
    cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Catalogue statique Vertex AI enrichi par sonde publisher si connecté (repli gracieux sinon)."""
    eff_uid = cred_user_id or user_id
    eff_root = cred_users_root if cred_users_root is not None else users_root
    meta_db = EngineDbStore(spec, users_root=eff_root) if eff_root is not None else db
    merged: dict[str, dict[str, Any]] = {
        mid: {"id": mid, "label": mspec.label, "roles": mspec.roles, "static": True}
        for mid, mspec in spec.models.items() if not mspec.is_template
    }
    if has_active_vertex_credentials(eff_uid, spec.engine_id, users_root=eff_root):
        try:
            access_token, project_id, location = await ensure_vertex_access_token(eff_uid, spec.engine_id, meta_db, users_root=eff_root)
            cache_key, now, entries = (_safe_uid(eff_uid), spec.engine_id, project_id, location), time.monotonic(), None
            with _DISCOVERY_LOCK:
                cached = _DISCOVERY_CACHE.get(cache_key)
                if cached and (now - cached[0]) < _DISCOVERY_CACHE_TTL_SEC:
                    entries = list(cached[1])
            if entries is None:
                ok, _, probed = await probe_vertex_publisher_models(access_token, project_id, location, spec=spec)
                if ok:
                    entries = probed
                    with _DISCOVERY_LOCK:
                        _store_discovery_cache(cache_key, now, probed)
            for entry in entries or []:
                merged.setdefault(entry["id"], dict(entry))
        except Exception as exc:
            log.debug(f"[ECHO-VERTEX] Découverte distante ignorée ({spec.engine_id}): {exc}")

    results: list[dict[str, Any]] = []
    for mid in sorted(merged):
        entry = merged[mid]
        entry_roles: frozenset[str] = entry["roles"]
        if role and role not in entry_roles:
            continue
        eff_role = role or (ROLE_IMAGE_GEN if ROLE_IMAGE_GEN in entry_roles else next(iter(sorted(entry_roles)), ROLE_CHAT))
        base_meta = None if entry.get("static") else entry
        spec_item = build_vertex_model_spec(spec, mid, eff_role, discovered_meta=base_meta)[0]
        spec_item = maybe_strip_gemini_thinking(spec_item, db=meta_db, user_id=eff_uid, discovered_meta=base_meta)
        pub = spec_item.to_public_dict()
        if role is None:
            pub["roles"] = sorted(entry_roles)
        results.append(pub)
    return results


def record_vertex_usage(
    spec: EngineSpec, user_id: str, model_id: str, usage: Any, *,
    db: EngineDbStore, users_root: Optional[str] = None,
    cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
) -> None:
    """Enregistre la consommation normalisée dans usage_ledger (double écriture si mode forced)."""
    if not isinstance(usage, dict) or not usage:
        return
    try:
        from echo_pricing import resolve_model_pricing
        pricing = resolve_model_pricing(spec.engine_id, model_id)
    except Exception:
        pricing = None
    norm = normalize_gemini_usage(usage)
    db.record_usage(user_id, model_id, norm, pricing)
    eff_uid, eff_root = cred_user_id or user_id, cred_users_root if cred_users_root is not None else users_root
    if (eff_uid, eff_root) != (user_id, users_root):
        (EngineDbStore(spec, users_root=eff_root) if eff_root is not None else db).record_usage(eff_uid, model_id, norm, pricing)


__all__ = [
    "build_vertex_model_spec", "clear_discovery_cache", "discover_vertex_models",
    "get_cached_vertex_model_meta", "probe_vertex_publisher_models", "record_vertex_usage",
]
