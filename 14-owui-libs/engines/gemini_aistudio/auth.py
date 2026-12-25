# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini AI Studio Auth
author: Wilfried BARNAVON
version: 6.64.1.1
description: Construction des en-têtes API Key et validation distante via /models?pageSize=1000.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.64.1.1: En-têtes minimalistes build_aistudio_headers() (3 headers) réutilisés dans validate_api_key().
# 6.52.11.2: Retrait du repli RO auth_data et de cleanup_legacy_aistudio_auth_data (autonomie AEAD).
# 6.52.11.1: Canonisation secret_slots, load_aistudio_key_map() et purge legacy auth_data sans nouvelle écriture.
# 6.51.3.2: Resolution credentials AI Studio depuis engine_credentials AEAD.

import re
from typing import Any, Optional

import httpx

from echo_constants import build_httpx_timeout
from echo_http import _get_global_client

from .constants import (
    ECHO_AISTUDIO_API_CLIENT,
    GOOGLE_API_BASE_URL,
    GOOGLE_API_KEY_REGEX,
    KV_PRIMARY_KEY,
    KV_SECONDARY_KEY,
)

_API_KEY_RE = re.compile(f"^{GOOGLE_API_KEY_REGEX}$")
_PRIMARY_ALIASES = (KV_PRIMARY_KEY, "api_key_primary", "primary", "key", "api_key")
_SECONDARY_ALIASES = (KV_SECONDARY_KEY, "api_key_secondary", "secondary")


def normalize_aistudio_credentials(raw: dict[str, Any]) -> dict[str, str]:
    """Normalise les alias de clés API AI Studio vers les clés canoniques (préserve '' explicite)."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for canon, aliases in ((KV_PRIMARY_KEY, _PRIMARY_ALIASES), (KV_SECONDARY_KEY, _SECONDARY_ALIASES)):
        present = [(k, str(raw[k]).strip()) for k in aliases if k in raw and raw[k] is not None]
        if not present:
            continue
        canon_val = next((v for k, v in present if k == canon and v), "")
        first_non_empty = next((v for _, v in present if v), "")
        out[canon] = canon_val or first_non_empty
    return out


def load_aistudio_key_map(user_id: str, users_root: Optional[str] = None) -> dict[str, str]:
    """Charge les slots canoniques AI Studio depuis engine_credentials."""
    result: dict[str, str] = {}
    if not user_id:
        return result
    try:
        from echo_state_manager import EchoStateManager

        rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials("gemini-aistudio")
        if rec and rec.get("enabled", True) and isinstance(creds := rec.get("credentials"), dict):
            norm = normalize_aistudio_credentials(creds)
            for k in (KV_PRIMARY_KEY, KV_SECONDARY_KEY):
                if norm.get(k):
                    result[k] = norm[k]
    except Exception:
        pass
    return result


def build_aistudio_headers(api_key: str) -> dict[str, str]:
    """Construit les en-têtes HTTP standards AI Studio (x-goog-api-key + x-goog-api-client)."""
    return {
        "User-Agent": ECHO_AISTUDIO_API_CLIENT,
        "x-goog-api-client": ECHO_AISTUDIO_API_CLIENT,
        "x-goog-api-key": str(api_key or "").strip(),
    }


def extract_api_keys(
    providers: Optional[list[dict[str, Any]]] = None,
    credentials: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Extrait les clés API ordonnées et dédupliquées depuis les fournisseurs ou slots."""
    keys: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        key = str(val or "").strip()
        if key and key not in seen:
            seen.add(key)
            keys.append(key)

    for prov in providers or []:
        if isinstance(prov, dict):
            if prov.get("type") == "google_oauth2_refresh_token":
                continue
            _add(prov.get("key") or prov.get(KV_PRIMARY_KEY))
            _add(prov.get(KV_SECONDARY_KEY))

    if isinstance(credentials, dict):
        norm = normalize_aistudio_credentials(credentials)
        _add(norm.get(KV_PRIMARY_KEY))
        _add(norm.get(KV_SECONDARY_KEY))

    return keys


def resolve_aistudio_keys(
    user_id: str,
    providers: Optional[list[dict[str, Any]]] = None,
    credentials: Optional[dict[str, Any]] = None,
    users_root: Optional[str] = None,
) -> list[str]:
    """Résout les clés API AI Studio depuis providers ou engine_credentials."""
    keys = extract_api_keys(providers=providers, credentials=credentials)
    if keys or not user_id:
        return keys
    return extract_api_keys(credentials=load_aistudio_key_map(user_id, users_root=users_root))


async def validate_api_key(
    api_key: str,
    *,
    client: Optional[httpx.AsyncClient] = None,
    timeout: float = 15.0,
) -> tuple[bool, str]:
    """Valide une clé API AI Studio via GET /models?pageSize=1000."""
    key = str(api_key or "").strip()
    if not key:
        return False, "missing_api_key"
    if not _API_KEY_RE.fullmatch(key):
        return False, "invalid_api_key_format"

    try:
        http_client = client or await _get_global_client()
        resp = await http_client.get(
            f"{GOOGLE_API_BASE_URL}/models?pageSize=1000",
            headers=build_aistudio_headers(key),
            timeout=build_httpx_timeout(timeout),
        )
        if resp.status_code == 200:
            return True, "ok"
        return False, f"http_{resp.status_code}"
    except Exception as exc:
        return False, str(exc)
