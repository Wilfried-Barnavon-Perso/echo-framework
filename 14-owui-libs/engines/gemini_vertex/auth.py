# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Vertex AI Auth
author: Wilfried BARNAVON
version: 6.68.29.1
description: Gestion des identifiants OAuth2 Vertex AI (AEAD + engine_kv), validation et rafraîchissement des jetons.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.29.1: Passage du dict interne de _REFRESH_LOCKS en WeakValueDictionary pour éviction automatique GC.
# 6.66.0.1: Création initiale du moteur Gemini Vertex AI (OAuth2 PKCE/SSH).

import asyncio
import logging
import re
import time
import weakref
from typing import Any, Optional

import httpx

from echo_constants import build_httpx_timeout
from echo_http import _get_global_client
from echo_paths import sanitize_echo_id

from ..engine_db import EngineDbStore
from .constants import (
    ECHO_AISTUDIO_API_CLIENT,
    GOOGLE_OAUTH_TOKEN_LIFETIME,
    GOOGLE_OAUTH_TOKEN_URL,
    GOOGLE_USERINFO_URL,
    VERTEX_CLIENT_ID_RE,
    VERTEX_LOCATION_RE,
    VERTEX_PROJECT_ID_RE,
    VERTEX_SERVICE_TIER_HEADER,
    normalize_vertex_location,
)

log = logging.getLogger(__name__)

# Clés non secrètes persistées dans engine_kv (jamais de refresh_token dans engine_kv)
KV_ACCESS_TOKEN = "oauth_access_token"
KV_LAST_REFRESH = "oauth_last_refresh"
KV_USER_EMAIL = "user_email"
KV_PROJECT_ID = "project_id"
KV_LOCATION = "location"

AUTH_MODE_VERTEX_OAUTH2 = "vertex_oauth2"

_CLIENT_ID_RE = re.compile(VERTEX_CLIENT_ID_RE)
_PROJECT_ID_RE = re.compile(VERTEX_PROJECT_ID_RE)
_LOCATION_RE = re.compile(VERTEX_LOCATION_RE)

# Verrous OAuth2 indexés par (event_loop, (safe_uid, engine_id)) sans fuite mémoire
_REFRESH_LOCKS: (
    "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock]]"
) = weakref.WeakKeyDictionary()


def _safe_uid(user_id: str) -> str:
    try:
        return sanitize_echo_id(user_id)
    except Exception:
        return str(user_id or "")


def _get_refresh_lock(user_id: str, engine_id: str) -> asyncio.Lock:
    loop_locks = _REFRESH_LOCKS.setdefault(asyncio.get_running_loop(), weakref.WeakValueDictionary())
    key = (_safe_uid(user_id), str(engine_id or ""))
    lock = loop_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        loop_locks[key] = lock
    return lock


def _t(key: str, lang: Optional[str] = None, fallback: str = "", **kwargs: Any) -> str:
    try:
        from echo_i18n import t

        val = t(key, lang, **kwargs)
        return val if val and val != key else (fallback or key)
    except Exception:
        return fallback or key


def load_vertex_credentials_record(
    user_id: str,
    engine_id: str,
    *,
    users_root: Optional[str] = None,
) -> tuple[dict[str, Any], bool]:
    """Lit les identifiants durables AEAD d'une instance Vertex AI dans identity.db."""
    if not user_id or not engine_id:
        return {}, False
    try:
        from echo_state_manager import EchoStateManager

        rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials(engine_id)
        if not rec:
            return {}, False
        enabled = bool(rec.get("enabled", True))
        creds = rec.get("credentials")
        return (dict(creds) if isinstance(creds, dict) else {}), enabled
    except Exception as exc:
        log.debug(f"[ECHO-VERTEX] Lecture credentials ({engine_id}): {exc}")
        return {}, False


def has_active_vertex_credentials(
    user_id: str,
    engine_id: str,
    *,
    users_root: Optional[str] = None,
) -> bool:
    """Indique si l'instance Vertex AI dispose des 4 champs requis et est activée."""
    creds, enabled = load_vertex_credentials_record(user_id, engine_id, users_root=users_root)
    if not enabled:
        return False
    return all(
        bool(str(creds.get(k) or "").strip())
        for k in ("client_id", "client_secret", "project_id", "refresh_token")
    )


def validate_vertex_fields(
    credentials: dict[str, Any],
    *,
    partial: bool = False,
) -> tuple[bool, str]:
    """Valide les champs de configuration Vertex AI (regex et présence)."""
    if not isinstance(credentials, dict):
        return False, _t(
            "echo.engines.gemini_vertex.invalid_payload",
            fallback="Données d'identifiants Vertex AI invalides.",
        )

    cid = str(credentials.get("client_id") or "").strip() if "client_id" in credentials else ""
    csec = str(credentials.get("client_secret") or "").strip() if "client_secret" in credentials else ""
    pid = str(credentials.get("project_id") or "").strip() if "project_id" in credentials else ""
    loc_raw = str(credentials.get("location") or "").strip().lower() if "location" in credentials else ""

    if cid:
        if not _CLIENT_ID_RE.fullmatch(cid):
            return False, _t(
                "echo.engines.gemini_vertex.invalid_client_id",
                fallback="Format client_id OAuth2 invalide (attendu : *.apps.googleusercontent.com).",
            )
    elif not partial:
        return False, _t(
            "echo.engines.gemini_vertex.missing_client_id",
            fallback="Le champ client_id OAuth2 est requis.",
        )

    if not csec and not partial:
        return False, _t(
            "echo.engines.gemini_vertex.missing_client_secret",
            fallback="Le champ client_secret OAuth2 est requis.",
        )

    if pid:
        if not _PROJECT_ID_RE.fullmatch(pid):
            return False, _t(
                "echo.engines.gemini_vertex.invalid_project_id",
                fallback="Format project_id GCP invalide (6-30 caractères, minuscules/chiffres/tirets).",
            )
    elif not partial:
        return False, _t(
            "echo.engines.gemini_vertex.missing_project_id",
            fallback="Le champ project_id GCP est requis.",
        )

    if loc_raw and not _LOCATION_RE.fullmatch(loc_raw):
        return False, _t(
            "echo.engines.gemini_vertex.invalid_location",
            fallback="Format de région Vertex AI invalide (ex: global, us-central1, europe-west1).",
        )

    return True, "ok"


def build_vertex_headers(
    access_token: str,
    project_id: str,
    *,
    wire_tier: Optional[str] = None,
) -> dict[str, str]:
    """Construit les en-têtes HTTP standards Vertex AI (OAuth2 + quota project + tier optionnel)."""
    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-goog-user-project": str(project_id or "").strip(),
        "Content-Type": "application/json",
        "User-Agent": ECHO_AISTUDIO_API_CLIENT,
        "x-goog-api-client": ECHO_AISTUDIO_API_CLIENT,
    }
    if wire_tier is not None and str(wire_tier).strip():
        headers[VERTEX_SERVICE_TIER_HEADER] = str(wire_tier).strip()
    return headers


async def fetch_google_user_email(
    access_token: str,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Récupère l'adresse email du compte Google lié (best-effort)."""
    token = str(access_token or "").strip()
    if not token:
        return ""
    try:
        http_client = client or await _get_global_client()
        resp = await http_client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=build_httpx_timeout(10.0),
        )
        if resp.status_code == 200:
            return str(resp.json().get("email") or "").strip()
    except Exception as exc:
        log.debug(f"[ECHO-VERTEX] Erreur UserInfo: {exc}")
    return ""


def save_vertex_kv_runtime(
    db: EngineDbStore,
    user_id: str,
    *,
    access_token: str = "",
    last_refresh: float = 0.0,
    user_email: Optional[str] = None,
    project_id: Optional[str] = None,
    location: Optional[str] = None,
) -> None:
    """Persiste l'état runtime non durable (access_token et métadonnées) dans engine_kv."""
    payload: dict[str, Any] = {}
    tok = str(access_token or "").strip()
    if tok:
        payload[KV_ACCESS_TOKEN] = tok
        payload[KV_LAST_REFRESH] = str(float(last_refresh) if last_refresh > 0 else time.time())
    elif last_refresh > 0:
        payload[KV_LAST_REFRESH] = str(float(last_refresh))
    if user_email is not None:
        payload[KV_USER_EMAIL] = str(user_email).strip()
    if project_id is not None:
        payload[KV_PROJECT_ID] = str(project_id).strip()
    if location is not None:
        payload[KV_LOCATION] = normalize_vertex_location(location)
    if payload:
        db.set_kv_many(user_id, payload)


def clear_vertex_kv_tokens(db: EngineDbStore, user_id: str) -> None:
    """Purge les jetons d'accès et l'email runtime dans engine_kv."""
    for key in (KV_ACCESS_TOKEN, KV_LAST_REFRESH, KV_USER_EMAIL):
        db.delete_kv(user_id, key)


def _read_kv_token_state(db: EngineDbStore, user_id: str) -> tuple[str, float]:
    kv = db.get_kv_many(user_id, (KV_ACCESS_TOKEN, KV_LAST_REFRESH))
    token = str(kv.get(KV_ACCESS_TOKEN) or "").strip()
    try:
        last_refresh = float(kv.get(KV_LAST_REFRESH) or 0.0)
    except (TypeError, ValueError):
        last_refresh = 0.0
    return token, last_refresh


async def refresh_vertex_access_token(
    user_id: str,
    engine_id: str,
    db: EngineDbStore,
    *,
    users_root: Optional[str] = None,
    force: bool = False,
    failed_token: str = "",
    client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Rafraîchit l'access_token OAuth2 Vertex AI sous verrou avec double-check et rotation AEAD."""
    root = users_root or getattr(db, "_users_root", None)
    async with _get_refresh_lock(user_id, engine_id):
        cur_tok, last_refresh = _read_kv_token_state(db, user_id)
        is_fresh = bool(cur_tok) and ((time.time() - last_refresh) < GOOGLE_OAUTH_TOKEN_LIFETIME)
        if is_fresh and (not force or (failed_token and cur_tok != failed_token)):
            return cur_tok

        creds, enabled = load_vertex_credentials_record(user_id, engine_id, users_root=root)
        if not enabled:
            raise RuntimeError(f"Moteur Vertex AI '{engine_id}' désactivé.")
        client_id = str(creds.get("client_id") or "").strip()
        client_secret = str(creds.get("client_secret") or "").strip()
        refresh_token = str(creds.get("refresh_token") or "").strip()
        if not (client_id and client_secret and refresh_token):
            raise ValueError(f"Identifiants OAuth2 Vertex AI incomplets pour '{engine_id}'.")

        http_client = client or await _get_global_client()
        resp = await http_client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=build_httpx_timeout(30.0),
        )
        resp.raise_for_status()
        data = resp.json()
        new_token = str(data.get("access_token") or "").strip()
        if not new_token:
            raise RuntimeError("Réponse OAuth2 Vertex AI dépourvue d'access_token.")

        save_vertex_kv_runtime(db, user_id, access_token=new_token, last_refresh=time.time())

        # Persistance de rotation refresh_token en AEAD sans écraser les autres champs
        rotated_rt = str(data.get("refresh_token") or "").strip()
        if rotated_rt and rotated_rt != refresh_token:
            from echo_state_manager import EchoStateManager

            fresh_creds, fresh_enabled = load_vertex_credentials_record(user_id, engine_id, users_root=root)
            fresh_creds["refresh_token"] = rotated_rt
            fresh_creds.pop("access_token", None)
            fresh_creds.pop("token", None)
            EchoStateManager(user_id=user_id, db_root_dir=root).save_engine_credentials(
                engine_id, "pkce_ssh", fresh_creds, enabled=fresh_enabled
            )
        return new_token


async def ensure_vertex_access_token(
    user_id: str,
    engine_id: str,
    db: EngineDbStore,
    *,
    users_root: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[str, str, str]:
    """Retourne (access_token, project_id, location) en rafraîchissant le jeton si nécessaire."""
    root = users_root or getattr(db, "_users_root", None)
    creds, enabled = load_vertex_credentials_record(user_id, engine_id, users_root=root)
    if not enabled:
        raise RuntimeError(f"Moteur Vertex AI '{engine_id}' désactivé.")
    project_id = str(creds.get("project_id") or "").strip()
    if not all(
        bool(str(creds.get(k) or "").strip())
        for k in ("client_id", "client_secret", "project_id", "refresh_token")
    ):
        raise RuntimeError(f"Authentification OAuth2 Vertex AI requise pour '{engine_id}'.")

    location = normalize_vertex_location(creds.get("location"))
    token, last_refresh = _read_kv_token_state(db, user_id)
    if token and ((time.time() - last_refresh) < GOOGLE_OAUTH_TOKEN_LIFETIME):
        return token, project_id, location

    new_token = await refresh_vertex_access_token(
        user_id, engine_id, db, users_root=root, force=False, client=client
    )
    return new_token, project_id, location


async def try_refresh_vertex_401(
    user_id: str,
    engine_id: str,
    db: EngineDbStore,
    *,
    users_root: Optional[str] = None,
    failed_token: str = "",
    client: Optional[httpx.AsyncClient] = None,
) -> Optional[str]:
    """Tente un rafraîchissement OAuth2 suite à un HTTP 401 si le jeton courant n'a pas déjà tourné."""
    root = users_root or getattr(db, "_users_root", None)
    try:
        return await refresh_vertex_access_token(
            user_id,
            engine_id,
            db,
            users_root=root,
            force=True,
            failed_token=failed_token,
            client=client,
        )
    except Exception as exc:
        log.warning(f"[ECHO-VERTEX] Échec refresh 401 ({engine_id}): {type(exc).__name__}: {exc}")
        return None


__all__ = [
    "AUTH_MODE_VERTEX_OAUTH2",
    "KV_ACCESS_TOKEN",
    "KV_LAST_REFRESH",
    "KV_LOCATION",
    "KV_PROJECT_ID",
    "KV_USER_EMAIL",
    "build_vertex_headers",
    "clear_vertex_kv_tokens",
    "ensure_vertex_access_token",
    "fetch_google_user_email",
    "has_active_vertex_credentials",
    "load_vertex_credentials_record",
    "refresh_vertex_access_token",
    "save_vertex_kv_runtime",
    "try_refresh_vertex_401",
    "validate_vertex_fields",
]
