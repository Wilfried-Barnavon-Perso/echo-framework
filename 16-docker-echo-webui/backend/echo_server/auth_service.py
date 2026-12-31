# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Auth, Sessions PKCE, MFA & Users Service
author: Wilfried BARNAVON
version: 7.0.0.1
description: Logique métier pure (Étage 2, zéro APIRouter) pour auths, sessions PKCE, MFA TOTP et users.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du service métier unifié auth_service.py (SSOT hors routeurs).

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import time
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

import pyotp
from echo_host_store import (
    HostApiKeys,
    HostAuthSessions,
    HostAuths,
    HostChats,
    HostConfig,
    HostUsers,
    decrypt_valves,
    encrypt_valves,
    validate_password,
)
from echo_turn_engine import get_turn_registry
from fastapi import HTTPException, Request, Response, status

from echo_server import env
from echo_server.auth import (
    clear_auth_cookie,
    create_token,
    decode_token,
    ensure_echo_user_cap,
    extract_bearer_or_cookie_token,
    get_password_hash,
    is_mfa_required,
    revoke_jti,
    set_auth_cookie,
    verify_password_async,
    verify_sso_secret,
)
from echo_server.constants import AUTH, ERROR_MESSAGES, USER_PERMISSIONS_DEFAULTS
from echo_server.echo.identity_bridge import (
    get_default_user_avatar_data_uri,
    is_default_echo_avatar_url,
    normalize_gender,
    resolve_canonical_user,
    resolve_profile_gender_and_avatar,
)

__all__ = [
    "format_session_user",
    "get_session_user_info",
    "signin_user",
    "signup_user",
    "signout_user",
    "add_user_by_admin",
    "update_user_profile",
    "update_user_timezone",
    "create_pkce_session",
    "create_pkce_request",
    "exchange_pkce_code",
    "refresh_pkce_session",
    "authorize_pkce_request",
    "revoke_pkce_session",
    "mfa_get_status",
    "mfa_enroll_start",
    "mfa_enroll_confirm",
    "mfa_verify",
    "mfa_challenge",
    "mfa_replace",
    "mfa_regenerate_recovery_codes",
    "mfa_recover",
    "get_user_permissions",
    "rotate_user_api_key",
    "delete_user_with_task_stop",
]


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _verify_pkce_s256(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(computed, challenge)


def _is_loopback_redirect(redirect_uri: str) -> bool:
    parsed = urlparse(redirect_uri or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def _issue_session_token(
    user: Any,
    auth_rec: Any,
    *,
    auth_method: str = "password",
    mfa_verified: bool = False,
    sid: str | None = None,
) -> str:
    claims: dict[str, Any] = {
        "id": str(user.id),
        "auth_method": auth_method,
        "session_stamp": getattr(auth_rec, "session_stamp", None),
        "mfa_verified": mfa_verified,
    }
    if sid:
        claims["sid"] = sid
    return create_token(claims, expires_delta=timedelta(seconds=AUTH.session_jwt_ttl_sec), token_type="session")


async def get_user_permissions(user_id: str, role: str) -> dict[str, Any]:
    if role == "admin":
        return {
            section: {k: True for k in vals}
            for section, vals in USER_PERMISSIONS_DEFAULTS.items()
        }
    perms = await HostConfig.get("user.permissions", USER_PERMISSIONS_DEFAULTS)
    return perms if isinstance(perms, dict) else USER_PERMISSIONS_DEFAULTS


async def format_session_user(
    user: Any,
    *,
    token: str | None = None,
    permissions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    role = str(getattr(user, "role", "user") or "user")
    gender = normalize_gender(getattr(user, "gender", "X"))
    avatar = str(getattr(user, "profile_image_url", None) or "/user.png")
    payload: dict[str, Any] = {
        "id": str(user.id),
        "email": str(getattr(user, "email", "") or ""),
        "name": str(getattr(user, "name", "") or ""),
        "role": role,
        "profile_image_url": avatar,
        "gender": gender,
        "is_default_avatar": is_default_echo_avatar_url(avatar),
        "permissions": permissions if permissions is not None else await get_user_permissions(str(user.id), role),
    }
    if token is not None:
        payload["token"] = token
        payload["token_type"] = "Bearer"
        decoded = decode_token(token)
        if decoded and decoded.get("exp"):
            payload["expires_at"] = int(decoded["exp"])
    return payload


async def get_session_user_info(request: Request, response: Response, user: Any) -> dict[str, Any]:
    await resolve_canonical_user(request, user)
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    decoded = getattr(request.state, "token_payload", None)
    token = extract_bearer_or_cookie_token(request)
    if not token or token.startswith(AUTH.api_key_prefix):
        if auth_rec is not None:
            token = _issue_session_token(
                user,
                auth_rec,
                auth_method=str((decoded or {}).get("auth_method") or "password"),
                mfa_verified=bool((decoded or {}).get("mfa_verified", False)),
                sid=(decoded or {}).get("sid"),
            )
            set_auth_cookie(response, token)
    return await format_session_user(user, token=token or None)


async def _signin_via_trusted_header(request: Request, response: Response, trusted_hdr: str) -> dict[str, Any]:
    verify_sso_secret(request)
    email = (request.headers.get(trusted_hdr) or "").strip().lower()
    if not email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.UNAUTHORIZED)
    display_name = (
        request.headers.get(env.WEBUI_AUTH_TRUSTED_NAME_HEADER) or email.split("@", 1)[0]
    ).strip()
    gender = normalize_gender(request.headers.get(env.WEBUI_AUTH_TRUSTED_GENDER_HEADER) or "X")

    user = await HostUsers.get_user_by_email(email)
    if user is None:
        await ensure_echo_user_cap(request)
        role = "admin" if not await HostUsers.has_users() else str(
            await HostConfig.get("ui.default_user_role", "user") or "user"
        )
        rand_hash = await asyncio.to_thread(get_password_hash, secrets.token_urlsafe(24))
        avatar = get_default_user_avatar_data_uri(gender) or "/user.png"
        user = await HostAuths.insert_new_auth(
            email=email,
            password=rand_hash,
            name=display_name,
            profile_image_url=avatar,
            role=role,
        )
        if user is None:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())
        await HostUsers.update_user_by_id(str(user.id), {"gender": gender})
        user = await HostUsers.get_user_by_id(str(user.id)) or user
    else:
        await HostUsers.update_user_by_id(str(user.id), {"gender": gender})
        user = await HostUsers.get_user_by_id(str(user.id)) or user

    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    await resolve_canonical_user(request, user)
    token = _issue_session_token(user, auth_rec, auth_method="trusted_header", mfa_verified=True)
    set_auth_cookie(response, token)
    return await format_session_user(user, token=token)


async def signin_user(request: Request, response: Response, email: str, password: str) -> dict[str, Any]:
    trusted_hdr = os.getenv(
        "WEBUI_AUTH_TRUSTED_EMAIL_HEADER", env.WEBUI_AUTH_TRUSTED_EMAIL_HEADER
    ).strip()
    if trusted_hdr and request.headers.get(trusted_hdr):
        return await _signin_via_trusted_header(request, response, trusted_hdr)

    norm_email = (email or "").strip().lower()
    if not norm_email or not password:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.INVALID_CRED)

    async def _verify(stored_hash: str) -> bool:
        return await verify_password_async(password, stored_hash)

    pair = await HostAuths.authenticate_user(norm_email, _verify)
    if pair is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.INVALID_CRED)
    user, auth_rec = pair

    mfa_obj = getattr(auth_rec, "mfa", None)
    mfa_enabled = bool(isinstance(mfa_obj, dict) and mfa_obj.get("enabled"))
    if mfa_enabled and await is_mfa_required("password"):
        challenge_tok = create_token(
            {"id": str(user.id), "auth_method": "password", "session_stamp": auth_rec.session_stamp, "mfa_verified": False},
            expires_delta=timedelta(seconds=AUTH.mfa_challenge_ttl_sec),
            token_type="session",
        )
        return {"mfa_required": True, "challenge_token": challenge_tok, "id": str(user.id), "email": user.email}

    token = _issue_session_token(user, auth_rec, auth_method="password", mfa_verified=False)
    set_auth_cookie(response, token)
    await resolve_canonical_user(request, user)
    return await format_session_user(user, token=token)


async def signup_user(
    request: Request,
    response: Response,
    name: str,
    email: str,
    password: str,
    profile_image_url: str = "/user.png",
) -> dict[str, Any]:
    is_first = not await HostUsers.has_users()
    enable_signup = bool(await HostConfig.get("ui.enable_signup", env.ENABLE_SIGNUP))
    if not is_first and not enable_signup:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.SIGNUP_DISABLED)
    await ensure_echo_user_cap(request)

    norm_email = (email or "").strip().lower()
    if await HostUsers.get_user_by_email(norm_email) is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.EMAIL_TAKEN)
    try:
        validate_password(password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    role = "admin" if is_first else str(await HostConfig.get("ui.default_user_role", "user") or "user")
    hashed = await asyncio.to_thread(get_password_hash, password)
    user = await HostAuths.insert_new_auth(
        email=norm_email,
        password=hashed,
        name=(name or "").strip() or norm_email.split("@", 1)[0],
        profile_image_url=profile_image_url or "/user.png",
        role=role,
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    token = _issue_session_token(user, auth_rec, auth_method="password")
    set_auth_cookie(response, token)
    return await format_session_user(user, token=token)


async def signout_user(request: Request, response: Response) -> dict[str, bool]:
    """Révoque JTI et session si présents ; retourne toujours 200 {"status": true}."""
    token = extract_bearer_or_cookie_token(request)
    if token and not token.startswith(AUTH.api_key_prefix):
        decoded = decode_token(token)
        if decoded:
            revoke_jti(str(decoded.get("jti") or ""), decoded.get("exp"))
            sid = decoded.get("sid")
            uid = decoded.get("id")
            if sid and uid:
                await HostAuthSessions.revoke(str(sid), str(uid))
    clear_auth_cookie(response)
    return {"status": True}


async def add_user_by_admin(
    request: Request,
    name: str,
    email: str,
    password: str,
    role: str = "user",
    profile_image_url: str = "/user.png",
) -> dict[str, Any]:
    await ensure_echo_user_cap(request)
    norm_email = (email or "").strip().lower()
    if await HostUsers.get_user_by_email(norm_email) is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.EMAIL_TAKEN)
    hashed = await asyncio.to_thread(get_password_hash, password)
    user = await HostAuths.insert_new_auth(
        email=norm_email,
        password=hashed,
        name=(name or "").strip() or norm_email.split("@", 1)[0],
        profile_image_url=profile_image_url or "/user.png",
        role=role if role in ("admin", "user", "pending") else "user",
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())
    return await format_session_user(user)


async def update_user_profile(
    user: Any,
    name: str | None = None,
    profile_image_url: str | None = None,
    gender: str | None = None,
) -> dict[str, Any]:
    norm_gender, resolved_avatar = resolve_profile_gender_and_avatar(
        gender,
        profile_image_url if profile_image_url is not None else getattr(user, "profile_image_url", None),
        fallback_gender=getattr(user, "gender", "X"),
        user_id=str(user.id),
    )
    updates: dict[str, Any] = {"gender": norm_gender}
    if name is not None:
        updates["name"] = name.strip()
    if resolved_avatar is not None:
        updates["profile_image_url"] = resolved_avatar
    updated = await HostUsers.update_user_by_id(str(user.id), updates) or user
    return {
        "id": str(updated.id),
        "name": str(getattr(updated, "name", "") or ""),
        "profile_image_url": str(getattr(updated, "profile_image_url", None) or "/user.png"),
        "gender": normalize_gender(getattr(updated, "gender", "X")),
    }


async def update_user_timezone(user: Any, tz: str) -> dict[str, bool]:
    await HostUsers.update_user_by_id(str(user.id), {"timezone": str(tz or "UTC").strip()})
    return {"status": True}


# --- Sessions PKCE Loopback (HostAuthSessions) ---

async def create_pkce_session(user: Any, name: str | None = None) -> dict[str, Any]:
    now = int(time.time())
    refresh_id = str(uuid.uuid4())
    sess = await HostAuthSessions.create(
        user_id=str(user.id),
        expires_at=now + AUTH.pkce_session_ttl_sec,
        data={"name": (name or "session").strip(), "status": "active"},
        refresh_token_id=refresh_id,
    )
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    access_token = _issue_session_token(user, auth_rec, auth_method="session", mfa_verified=True, sid=sess.id)
    return {
        "id": sess.id,
        "access_token": access_token,
        "refresh_token": f"{sess.id}.{refresh_id}",
        "expires_at": sess.expires_at,
    }


async def create_pkce_request(
    redirect_uri: str,
    code_challenge: str,
    name: str | None = None,
) -> dict[str, Any]:
    if not _is_loopback_redirect(redirect_uri):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Redirect URI must be loopback.")
    if not code_challenge:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing code_challenge.")
    now = int(time.time())
    sess = await HostAuthSessions.create(
        user_id=None,
        expires_at=now + AUTH.pkce_request_ttl_sec,
        data={
            "name": (name or "native-client").strip(),
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "status": "pending",
        },
        refresh_token_id=None,
    )
    return {"id": sess.id, "expires_at": sess.expires_at, "redirect_uri": redirect_uri}


async def authorize_pkce_request(session_id: str, user: Any) -> dict[str, Any]:
    sess = await HostAuthSessions.get(session_id)
    now = int(time.time())
    if sess is None or int(sess.expires_at or 0) <= now:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    data = dict(sess.data or {})
    if data.get("status") != "pending":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Authorization request already processed.")
    code = secrets.token_urlsafe(32)
    data["status"] = "authorized"
    data["code_hash"] = _hash_code(code)
    ok = await HostAuthSessions.change(
        session_id,
        expected_user_id=None,
        user_id=str(user.id),
        data=data,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Session state conflict.")
    return {"id": session_id, "code": code, "redirect_uri": data.get("redirect_uri", "")}


async def exchange_pkce_code(
    session_id: str,
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> dict[str, Any]:
    sess = await HostAuthSessions.get(session_id)
    now = int(time.time())
    if sess is None or int(sess.expires_at or 0) <= now or not sess.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    data = dict(sess.data or {})
    if data.get("status") != "authorized":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    if data.get("redirect_uri") != redirect_uri:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Redirect URI mismatch.")
    if not hmac.compare_digest(_hash_code(code), str(data.get("code_hash") or "")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    if not _verify_pkce_s256(code_verifier, str(data.get("code_challenge") or "")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)

    refresh_id = str(uuid.uuid4())
    data.pop("code_hash", None)
    data.pop("code_challenge", None)
    data["status"] = "active"
    new_exp = now + AUTH.pkce_session_ttl_sec
    ok = await HostAuthSessions.change(
        session_id,
        expected_refresh_token_id=None,
        refresh_token_id=refresh_id,
        expires_at=new_exp,
        data=data,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Code already exchanged.")
    user = await HostUsers.get_user_by_id(str(sess.user_id))
    auth_rec = await HostAuths.get_auth_by_id(str(sess.user_id))
    token = _issue_session_token(user, auth_rec, auth_method="pkce", mfa_verified=True, sid=session_id)
    return {
        "id": session_id,
        "access_token": token,
        "refresh_token": f"{session_id}.{refresh_id}",
        "expires_at": new_exp,
    }


async def refresh_pkce_session(refresh_token: str) -> dict[str, Any]:
    if "." not in (refresh_token or ""):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    session_id, current_refresh = refresh_token.split(".", 1)
    sess = await HostAuthSessions.get(session_id)
    now = int(time.time())
    if sess is None or int(sess.expires_at or 0) <= now or not sess.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    if not hmac.compare_digest(str(sess.refresh_token_id or ""), current_refresh):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.INVALID_TOKEN)
    new_refresh = str(uuid.uuid4())
    new_exp = now + AUTH.pkce_session_ttl_sec
    ok = await HostAuthSessions.change(
        session_id,
        expected_refresh_token_id=current_refresh,
        refresh_token_id=new_refresh,
        expires_at=new_exp,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Refresh token rotated.")
    user = await HostUsers.get_user_by_id(str(sess.user_id))
    auth_rec = await HostAuths.get_auth_by_id(str(sess.user_id))
    token = _issue_session_token(user, auth_rec, auth_method="pkce", mfa_verified=True, sid=session_id)
    return {
        "id": session_id,
        "access_token": token,
        "refresh_token": f"{session_id}.{new_refresh}",
        "expires_at": new_exp,
    }


async def revoke_pkce_session(session_id: str, user_id: str) -> bool:
    return await HostAuthSessions.revoke(session_id, user_id)


# --- MFA TOTP local (ENABLE_MFA) ---

def _extract_mfa_secret(mfa_obj: dict[str, Any]) -> str:
    raw = mfa_obj.get("secret_enc")
    if isinstance(raw, dict):
        return str(raw.get("secret") or "")
    dec = decrypt_valves(raw)
    if isinstance(dec, dict):
        return str(dec.get("secret") or "")
    return str(raw or "")


def _generate_recovery_codes() -> tuple[list[str], list[str]]:
    plain = [secrets.token_hex(5).upper() for _ in range(AUTH.mfa_recovery_code_count)]
    hashed = [_hash_code(c) for c in plain]
    return plain, hashed


async def mfa_get_status(user: Any) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = getattr(auth_rec, "mfa", None) if auth_rec else None
    enabled = bool(isinstance(mfa_obj, dict) and mfa_obj.get("enabled"))
    codes = mfa_obj.get("recovery_codes", []) if isinstance(mfa_obj, dict) else []
    return {
        "enabled": enabled,
        "required": await is_mfa_required("password"),
        "recovery_codes_remaining": len(codes) if isinstance(codes, list) else 0,
    }


async def mfa_enroll_start(user: Any) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    if auth_rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    secret = pyotp.random_base32()
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {})
    mfa_obj["pending_secret_enc"] = encrypt_valves({"secret": secret})
    await HostAuths.update_mfa_by_id(auth_rec, mfa_obj)
    uri = pyotp.TOTP(secret).provisioning_uri(name=str(user.email), issuer_name=env.WEBUI_NAME)
    return {"secret": secret, "otpauth_url": uri}


async def mfa_enroll_confirm(user: Any, code: str) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {}) if auth_rec else {}
    pending = mfa_obj.get("pending_secret_enc")
    if auth_rec is None or not pending:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    dec = decrypt_valves(pending) if not isinstance(pending, dict) else pending
    secret = str((dec or {}).get("secret") or "")
    if not secret or not pyotp.TOTP(secret).verify(code.strip(), valid_window=AUTH.mfa_totp_valid_window):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    plain_codes, hashed_codes = _generate_recovery_codes()
    new_mfa = {
        "enabled": True,
        "secret_enc": encrypt_valves({"secret": secret}),
        "recovery_codes": hashed_codes,
    }
    await HostAuths.update_mfa_by_id(auth_rec, new_mfa)
    return {"enabled": True, "recovery_codes": plain_codes}


async def mfa_verify(response: Response, user: Any, code: str) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {}) if auth_rec else {}
    secret = _extract_mfa_secret(mfa_obj)
    if auth_rec is None or not mfa_obj.get("enabled") or not secret:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    if not pyotp.TOTP(secret).verify(code.strip(), valid_window=AUTH.mfa_totp_valid_window):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    token = _issue_session_token(user, auth_rec, auth_method="password", mfa_verified=True)
    set_auth_cookie(response, token)
    return await format_session_user(user, token=token)


async def mfa_challenge(user: Any) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {}) if auth_rec else {}
    cid = str(uuid.uuid4())
    return {"challenge_id": cid, "enabled": bool(mfa_obj.get("enabled"))}


async def mfa_replace(user: Any, code: str) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {}) if auth_rec else {}
    secret = _extract_mfa_secret(mfa_obj)
    if auth_rec is None or not secret or not pyotp.TOTP(secret).verify(code.strip(), valid_window=AUTH.mfa_totp_valid_window):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    return await mfa_enroll_start(user)


async def mfa_regenerate_recovery_codes(user: Any, code: str) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {}) if auth_rec else {}
    secret = _extract_mfa_secret(mfa_obj)
    if auth_rec is None or not secret or not pyotp.TOTP(secret).verify(code.strip(), valid_window=AUTH.mfa_totp_valid_window):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    plain_codes, hashed_codes = _generate_recovery_codes()
    mfa_obj["recovery_codes"] = hashed_codes
    await HostAuths.update_mfa_by_id(auth_rec, mfa_obj)
    return {"recovery_codes": plain_codes}


async def mfa_recover(response: Response, user: Any, recovery_code: str) -> dict[str, Any]:
    auth_rec = await HostAuths.get_auth_by_id(str(user.id))
    mfa_obj = dict(getattr(auth_rec, "mfa", None) or {}) if auth_rec else {}
    hashes = list(mfa_obj.get("recovery_codes") or [])
    candidate = _hash_code(recovery_code.strip().upper())
    matched = next((h for h in hashes if hmac.compare_digest(str(h), candidate)), None)
    if auth_rec is None or matched is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.MFA_INVALID)
    hashes.remove(matched)
    mfa_obj["recovery_codes"] = hashes
    await HostAuths.update_mfa_by_id(auth_rec, mfa_obj)
    token = _issue_session_token(user, auth_rec, auth_method="password", mfa_verified=True)
    set_auth_cookie(response, token)
    return {"recovered": True, "token": token, "recovery_codes_remaining": len(hashes)}


# --- Users ---

async def rotate_user_api_key(user_id: str) -> dict[str, str]:
    api_key = f"{AUTH.api_key_prefix}{secrets.token_urlsafe(24)}"
    await HostApiKeys.update_user_api_key_by_id(user_id, api_key)
    return {"api_key": api_key}


async def delete_user_with_task_stop(user_id: str, actor: Any) -> bool:
    """Supprime un utilisateur après blocage 1er admin / auto-suppression et arrêt des tâches actives."""
    if str(actor.id) == user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACTION_PROHIBITED)
    first_user = await HostUsers.get_first_user()
    if first_user is not None and str(first_user.id) == user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACTION_PROHIBITED)
    target = await HostUsers.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)

    chats = await HostChats.get_chat_list_by_user_id(user_id, include_archived=True, limit=10_000)
    registry = get_turn_registry()
    for chat in chats or []:
        cid = str(getattr(chat, "id", "") or "")
        if cid:
            await registry.stop_item_tasks(cid)

    await HostAuths.revoke_sessions_by_user_id(user_id)
    return bool(await HostUsers.delete_user_by_id(user_id))
