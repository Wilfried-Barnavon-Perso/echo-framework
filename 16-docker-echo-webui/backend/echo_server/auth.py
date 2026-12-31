# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Authentication & Identity Dependencies
author: Wilfried BARNAVON
version: 7.0.0.1
description: SSO Forward Auth (X-Echo-Sso-Secret HMAC), JWT HS256 (delegated_chat), JTI cache, API Keys et quota ECHO_MAX_USERS (Étage 2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du module auth.py sans Redis ni Open WebUI.

from __future__ import annotations

import asyncio
import hmac
import os
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from echo_host_store import (
    HostApiKeys,
    HostAuthSessions,
    HostAuths,
    HostConfig,
    HostUsers,
    hash_password,
    verify_password,
)
from echo_i18n import resolve_request_lang, t
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from echo_server import env
from echo_server.constants import AUTH, ERROR_MESSAGES, USER_PERMISSIONS_DEFAULTS, VERIFIED_USER_ROLES
from echo_server.telemetry_otel import tag_span_user

__all__ = [
    "VERIFIED_USER_ROLES",
    "bearer_security",
    "get_password_hash",
    "verify_password",
    "create_token",
    "decode_token",
    "is_valid_token",
    "revoke_jti",
    "is_jti_revoked",
    "clear_revoked_jti_cache",
    "verify_sso_secret",
    "ensure_echo_user_cap",
    "is_mfa_required",
    "set_auth_cookie",
    "clear_auth_cookie",
    "extract_bearer_or_cookie_token",
    "get_http_authorization_cred",
    "check_api_key_permission",
    "get_current_user",
    "get_user_for_mfa_verification",
    "get_verified_user",
    "get_admin_user",
    "get_verified_user_by_token",
    "get_current_user_by_api_key",
    "get_optional_user",
]

bearer_security = HTTPBearer(auto_error=False)
_REVOKED_JTI_CACHE: OrderedDict[str, float] = OrderedDict()


def _jwt_secret() -> str:
    secret = os.getenv("WEBUI_SECRET_KEY", env.WEBUI_SECRET_KEY).strip()
    if not secret:
        raise RuntimeError("WEBUI_SECRET_KEY is required when WEBUI_AUTH is enabled.")
    return secret


def get_password_hash(password: str) -> str:
    """Hache un mot de passe via argon2/bcrypt (délégué à echo_host_store)."""
    return hash_password(password)


async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    return await asyncio.to_thread(verify_password, plain_password, hashed_password)


def _prune_revoked_jti(now: float) -> None:
    expired = [jti for jti, exp in _REVOKED_JTI_CACHE.items() if exp <= now]
    for jti in expired:
        _REVOKED_JTI_CACHE.pop(jti, None)
    while len(_REVOKED_JTI_CACHE) > AUTH.revoked_jti_max_entries:
        _REVOKED_JTI_CACHE.popitem(last=False)


def revoke_jti(jti: str, exp: float | int | None = None) -> None:
    """Révoque un JTI en mémoire in-process jusqu'à son expiration."""
    if not jti:
        return
    now = time.time()
    _prune_revoked_jti(now)
    ttl_exp = float(exp) if exp else (now + AUTH.session_jwt_ttl_sec)
    if ttl_exp <= now:
        return
    _REVOKED_JTI_CACHE[jti] = ttl_exp
    _REVOKED_JTI_CACHE.move_to_end(jti)


def is_jti_revoked(jti: str) -> bool:
    if not jti:
        return False
    now = time.time()
    exp = _REVOKED_JTI_CACHE.get(jti)
    if exp is None:
        return False
    if exp <= now:
        _REVOKED_JTI_CACHE.pop(jti, None)
        return False
    return True


def clear_revoked_jti_cache() -> None:
    """Purge le registre de JTI révoqués (tests unitaires)."""
    _REVOKED_JTI_CACHE.clear()


def create_token(
    data: dict[str, Any],
    expires_delta: timedelta | None = None,
    *,
    token_type: str | None = None,
) -> str:
    """Émet un JWT HS256 souverain ECHO (session, automation, subagent, delegated_chat)."""
    now_dt = datetime.now(timezone.utc)
    delta = expires_delta or timedelta(seconds=AUTH.session_jwt_ttl_sec)
    payload = dict(data)
    typ = str(token_type or payload.get("typ") or "session")
    payload.setdefault("jti", str(uuid.uuid4()))
    payload["typ"] = typ
    payload.setdefault("auth_method", "password")
    payload.setdefault("auth_time", int(now_dt.timestamp()))
    payload.setdefault("mfa_verified", False)
    payload["iat"] = int(now_dt.timestamp())
    payload["exp"] = int((now_dt + delta).timestamp())
    return jwt.encode(payload, _jwt_secret(), algorithm=AUTH.jwt_algorithm)


def decode_token(token: str) -> dict[str, Any] | None:
    """Décode et valide la signature HS256 et l'expiration d'un JWT."""
    if not token:
        return None
    try:
        decoded = jwt.decode(
            token,
            _jwt_secret(),
            algorithms=[AUTH.jwt_algorithm],
            options={"require": ["exp"]},
        )
        return decoded if isinstance(decoded, dict) else None
    except Exception:
        return None


async def is_mfa_required(auth_method: str | None = None) -> bool:
    """Indique si la politique MFA locale impose mfa_verified=True pour la session."""
    if auth_method == "trusted_header":
        return False
    return bool(await HostConfig.get("auth.mfa.enable", env.ENABLE_MFA))


async def is_valid_token(
    token: str | dict[str, Any],
    decoded: dict[str, Any] | None = None,
    *,
    require_mfa: bool = True,
) -> bool:
    """Contrôle complet sans Redis : signature, typ, JTI, session_stamp, sid et MFA."""
    if isinstance(token, dict) and decoded is None:
        data = token
    else:
        data = decoded if isinstance(decoded, dict) else decode_token(str(token or ""))
    if not data:
        return False

    typ = str(data.get("typ") or "session")
    if typ not in AUTH.allowed_token_types:
        return False
    jti = str(data.get("jti") or "")
    if jti and is_jti_revoked(jti):
        return False

    uid = str(data.get("id") or "")
    if not uid:
        return False
    auth_rec = await HostAuths.get_auth_by_id(uid)
    if auth_rec is None or not bool(getattr(auth_rec, "active", False)):
        return False

    token_stamp = data.get("session_stamp")
    expected_stamp = getattr(auth_rec, "session_stamp", None)
    if expected_stamp and token_stamp != expected_stamp:
        return False

    sid = data.get("sid")
    if sid:
        sess = await HostAuthSessions.get(str(sid))
        now = int(time.time())
        if sess is None or getattr(sess, "refresh_token_id", None) is None:
            return False
        if int(getattr(sess, "expires_at", 0) or 0) <= now:
            return False

    if require_mfa and typ == "session" and await is_mfa_required(data.get("auth_method")):
        mfa_data = getattr(auth_rec, "mfa", None)
        if isinstance(mfa_data, dict) and mfa_data.get("enabled") and not data.get("mfa_verified"):
            return False

    return True


def verify_sso_secret(request: Request) -> None:
    """Rejette en HTTP 401 tout appel Forward Auth dépourvu du secret HMAC valide."""
    if not env.is_sso_secret_enforced():
        return
    expected = os.getenv("ECHO_SSO_SECRET", env.ECHO_SSO_SECRET).strip()
    provided = request.headers.get(AUTH.sso_secret_header, "")
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )


def _current_max_users() -> int:
    raw = os.getenv("ECHO_MAX_USERS")
    if raw is not None and raw.strip():
        try:
            return int(raw.strip())
        except ValueError:
            pass
    return env.ECHO_MAX_USERS


async def ensure_echo_user_cap(request: Request | None = None) -> None:
    """Applique ECHO_MAX_USERS (> 0) en excluant les comptes éphémères eval_tmp_*."""
    max_users = _current_max_users()
    if max_users <= 0:
        return
    listing = await HostUsers.get_users()
    users = listing.get("users") or [] if isinstance(listing, dict) else []
    real_count = sum(1 for u in users if not str(getattr(u, "id", "") or "").startswith("eval_tmp_"))
    if real_count >= max_users:
        lang = resolve_request_lang(request) if request is not None else "fr"
        msg = t("echo.be.owui.user_cap_reached", lang, max_users=max_users)
        if msg == "echo.be.owui.user_cap_reached":
            msg = f"Maximum number of users reached ({max_users})."
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)


def set_auth_cookie(response: Response, token: str) -> None:
    """Positionne le cookie de session JWT avec les drapeaux Secure/SameSite adaptés."""
    response.set_cookie(
        key=AUTH.cookie_name,
        value=token,
        httponly=True,
        samesite=env.WEBUI_AUTH_COOKIE_SAME_SITE,
        secure=env.WEBUI_AUTH_COOKIE_SECURE,
        max_age=AUTH.session_jwt_ttl_sec,
        path="/",
    )


def clear_auth_cookie(response: Response) -> None:
    """Supprime le cookie de session JWT."""
    response.delete_cookie(key=AUTH.cookie_name, path="/")


def extract_bearer_or_cookie_token(request: Request) -> str:
    """Extrait le jeton depuis Authorization Bearer, cookie token ou header API key."""
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    cookie_tok = request.cookies.get(AUTH.cookie_name) or ""
    if cookie_tok:
        return cookie_tok.strip()
    api_hdr = request.headers.get(env.CUSTOM_API_KEY_HEADER) or ""
    return api_hdr.strip()


def get_http_authorization_cred(
    auth_header: HTTPAuthorizationCredentials | None = Depends(bearer_security),
) -> HTTPAuthorizationCredentials | None:
    return auth_header


async def check_api_key_permission(request: Request, user: Any) -> None:
    """Vérifie l'activation globale et les droits utilisateur pour l'usage des clés API."""
    if not await HostConfig.get("auth.enable_api_keys", True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    if getattr(user, "role", None) == "admin":
        return
    perms = await HostConfig.get("user.permissions", USER_PERMISSIONS_DEFAULTS)
    features = perms.get("features", {}) if isinstance(perms, dict) else {}
    if not features.get("api_keys", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )


def _is_endpoint_allowed_for_api_key(path: str, allowed_raw: str) -> bool:
    allowed = [p.strip() for p in (allowed_raw or "").split(",") if p.strip()]
    if not allowed:
        return True
    return any(path == prefix or path.startswith(prefix.rstrip("/") + "/") for prefix in allowed)


async def get_current_user_by_api_key(request: Request, api_key: str) -> Any:
    """Résout et valide l'utilisateur associé à une clé API sk-*."""
    if not await HostConfig.get("auth.enable_api_keys", True):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    user = await HostApiKeys.get_user_by_api_key(api_key)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    await check_api_key_permission(request, user)
    if await HostConfig.get("auth.api_key.endpoint_restrictions", False):
        allowed = str(await HostConfig.get("auth.api_key.allowed_endpoints", "") or "")
        if not _is_endpoint_allowed_for_api_key(str(request.scope.get("path", "")), allowed):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await HostApiKeys.touch_api_key_last_used(api_key)
    tag_span_user(user, auth_type="api_key")
    return user


async def get_verified_user_by_token(token: str) -> Any:
    """Résout un utilisateur vérifié à partir d'un JWT (HTTP ou WebSocket)."""
    decoded = decode_token(token)
    if not decoded or not await is_valid_token(token, decoded=decoded):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    user = await HostUsers.get_user_by_id(str(decoded.get("id") or ""))
    if user is None or getattr(user, "role", None) not in VERIFIED_USER_ROLES:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.UNAUTHORIZED)
    return user


async def get_current_user(
    request: Request,
    auth_token: HTTPAuthorizationCredentials | None = Depends(bearer_security),
) -> Any:
    """Résout l'utilisateur courant via Bearer, cookie token, API key ou Forward Auth SSO."""
    token = ""
    if auth_token is not None and auth_token.credentials:
        token = auth_token.credentials.strip()
    if not token:
        token = extract_bearer_or_cookie_token(request)

    if token:
        if token.startswith(AUTH.api_key_prefix):
            return await get_current_user_by_api_key(request, token)
        decoded = decode_token(token)
        if not decoded or not await is_valid_token(token, decoded=decoded):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
        user = await HostUsers.get_user_by_id(str(decoded.get("id") or ""))
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.UNAUTHORIZED)
        request.state.token_payload = decoded
        tag_span_user(user, auth_type="jwt")
        return user

    trusted_hdr = os.getenv(
        "WEBUI_AUTH_TRUSTED_EMAIL_HEADER", env.WEBUI_AUTH_TRUSTED_EMAIL_HEADER
    ).strip()
    if trusted_hdr:
        email = (request.headers.get(trusted_hdr) or "").strip().lower()
        if email:
            verify_sso_secret(request)
            user = await HostUsers.get_user_by_email(email)
            if user is not None:
                tag_span_user(user, auth_type="trusted_header")
                return user

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.UNAUTHORIZED)


async def get_user_for_mfa_verification(
    request: Request,
    auth_token: HTTPAuthorizationCredentials | None = Depends(bearer_security),
) -> Any:
    """Valide le JWT de session sans exiger mfa_verified=True (réservé à /mfa/verify et /mfa/recover)."""
    token = auth_token.credentials.strip() if (auth_token and auth_token.credentials) else ""
    if not token:
        token = extract_bearer_or_cookie_token(request)
    if not token or token.startswith(AUTH.api_key_prefix):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.UNAUTHORIZED)
    decoded = decode_token(token)
    if not decoded or not await is_valid_token(token, decoded=decoded, require_mfa=False):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    user = await HostUsers.get_user_by_id(str(decoded.get("id") or ""))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.UNAUTHORIZED)
    request.state.token_payload = decoded
    tag_span_user(user, auth_type="jwt_mfa_pending")
    return user


async def get_optional_user(request: Request) -> Any | None:
    """Retourne l'utilisateur si authentifié, None si absent, 401 si jeton invalide."""
    token = extract_bearer_or_cookie_token(request)
    if not token:
        return None
    if token.startswith(AUTH.api_key_prefix):
        return await get_current_user_by_api_key(request, token)
    decoded = decode_token(token)
    if not decoded or not await is_valid_token(token, decoded=decoded):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    return await HostUsers.get_user_by_id(str(decoded.get("id") or ""))


async def get_verified_user(user: Any = Depends(get_current_user)) -> Any:
    if getattr(user, "role", None) not in VERIFIED_USER_ROLES:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return user


async def get_admin_user(user: Any = Depends(get_current_user)) -> Any:
    if getattr(user, "role", None) != "admin":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return user
