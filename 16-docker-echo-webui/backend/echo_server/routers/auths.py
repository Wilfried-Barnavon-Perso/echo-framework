# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Auths Router (/api/v1/auths)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 23 routes REST minces d'authentification incluant les 8 verrous HTTP 403 SSO (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du routeur auths.py (8 verrous 403 SSO, /signout 200 sans cookie, délégation auth_service).

from __future__ import annotations

from typing import Any

from echo_host_store import HostApiKeys, HostConfig, HostOAuthSessions, HostUsers
from echo_i18n import resolve_request_lang, t
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from echo_server import env
from echo_server.auth import (
    check_api_key_permission,
    get_admin_user,
    get_current_user,
    get_verified_user,
)
from echo_server.auth_service import (
    add_user_by_admin,
    get_session_user_info,
    signin_user,
    signout_user,
    signup_user,
    update_user_profile,
    update_user_timezone,
)
from echo_server.config import update_runtime_config
from echo_server.constants import ERROR_MESSAGES, LOCKED_403_ROUTES

router = APIRouter()


def _raise_auth_managed_by_sso(request: Request) -> None:
    lang = resolve_request_lang(request)
    msg = t(LOCKED_403_ROUTES.auth_sso_i18n_key, lang)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)


class SigninForm(BaseModel):
    email: str = ""
    password: str = ""


class SignupForm(BaseModel):
    name: str = ""
    email: str
    password: str
    profile_image_url: str | None = "/user.png"


class AddUserForm(SignupForm):
    role: str = "user"


class UpdateProfileForm(BaseModel):
    name: str | None = None
    profile_image_url: str | None = None
    gender: str | None = None


class UpdateTimezoneForm(BaseModel):
    timezone: str


class UpdatePasswordForm(BaseModel):
    password: str = ""
    new_password: str = ""


class LdapForm(BaseModel):
    user: str = ""
    password: str = ""


class TokenExchangeForm(BaseModel):
    token: str


@router.get("/")
async def get_session_user(request: Request, response: Response, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await get_session_user_info(request, response, user)


@router.post("/update/profile")
async def post_update_profile(form_data: UpdateProfileForm, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await update_user_profile(user, form_data.name, form_data.profile_image_url, form_data.gender)


@router.post("/update/timezone")
async def post_update_timezone(form_data: UpdateTimezoneForm, user: Any = Depends(get_current_user)) -> dict[str, bool]:
    return await update_user_timezone(user, form_data.timezone)


@router.post("/update/password")
async def post_update_password(request: Request, form_data: UpdatePasswordForm, user: Any = Depends(get_current_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.post("/ldap")
async def post_ldap_auth(request: Request, form_data: LdapForm) -> None:
    _raise_auth_managed_by_sso(request)


@router.post("/signin")
async def post_signin(
    request: Request,
    response: Response,
    form_data: SigninForm | None = None,
) -> dict[str, Any]:
    email = form_data.email if form_data is not None else ""
    password = form_data.password if form_data is not None else ""
    return await signin_user(request, response, email, password)


@router.post("/signup")
async def post_signup(request: Request, response: Response, form_data: SignupForm) -> dict[str, Any]:
    return await signup_user(
        request,
        response,
        form_data.name,
        form_data.email,
        form_data.password,
        form_data.profile_image_url or "/user.png",
    )


@router.post("/signout")
async def post_signout(request: Request, response: Response) -> dict[str, bool]:
    return await signout_user(request, response)


@router.delete("/oauth/sessions/{provider:path}")
async def delete_oauth_session(provider: str, user: Any = Depends(get_verified_user)) -> bool:
    return bool(await HostOAuthSessions.delete_sessions_by_user_id_and_provider(str(user.id), provider))


@router.post("/add")
async def post_add_user(request: Request, form_data: AddUserForm, user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    return await add_user_by_admin(
        request,
        form_data.name,
        form_data.email,
        form_data.password,
        form_data.role,
        form_data.profile_image_url or "/user.png",
    )


@router.get("/admin/details")
async def get_admin_details(user: Any = Depends(get_current_user)) -> dict[str, Any]:
    admin = await HostUsers.get_super_admin_user()
    if admin is None:
        return {"name": None, "email": None}
    return {"name": admin.name, "email": admin.email}


@router.get("/admin/config")
async def get_admin_config(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    return {
        "SHOW_ADMIN_DETAILS": True,
        "ENABLE_SIGNUP": bool(await HostConfig.get("ui.enable_signup", env.ENABLE_SIGNUP)),
        "DEFAULT_USER_ROLE": await HostConfig.get("ui.default_user_role", "user"),
        "ENABLE_API_KEYS": bool(await HostConfig.get("auth.enable_api_keys", True)),
        "ENABLE_MFA": bool(await HostConfig.get("auth.mfa.enable", env.ENABLE_MFA)),
        "JWT_EXPIRES_IN": await HostConfig.get("auth.jwt_expiry", "7d"),
        "ECHO_MAX_USERS": env.ECHO_MAX_USERS,
    }


@router.post("/admin/config")
async def post_admin_config(request: Request, payload: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    mapping = {
        "ENABLE_SIGNUP": "ui.enable_signup",
        "DEFAULT_USER_ROLE": "ui.default_user_role",
        "ENABLE_API_KEYS": "auth.enable_api_keys",
        "ENABLE_MFA": "auth.mfa.enable",
        "JWT_EXPIRES_IN": "auth.jwt_expiry",
    }
    updates = {dest: payload[src] for src, dest in mapping.items() if src in payload}
    await update_runtime_config(updates, app=request.app)
    return await get_admin_config(user)


@router.get("/admin/config/ldap/server")
async def get_ldap_server_config(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.post("/admin/config/ldap/server")
async def post_ldap_server_config(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.get("/admin/config/ldap")
async def get_ldap_config(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.post("/admin/config/ldap")
async def post_ldap_config(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.get("/admin/config/oauth")
async def get_oauth_config(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    return {"ENABLE_OAUTH_PERSISTENT_CONFIG": False, "providers": list(env.OAUTH_PROVIDERS.keys())}


@router.post("/admin/config/oauth")
async def post_oauth_config(payload: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    return {"ENABLE_OAUTH_PERSISTENT_CONFIG": False, "providers": list(env.OAUTH_PROVIDERS.keys())}


@router.post("/api_key")
async def post_create_api_key(request: Request, user: Any = Depends(get_current_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.delete("/api_key")
async def delete_api_key(request: Request, user: Any = Depends(get_current_user)) -> None:
    _raise_auth_managed_by_sso(request)


@router.get("/api_key")
async def get_api_key(request: Request, user: Any = Depends(get_current_user)) -> dict[str, str]:
    await check_api_key_permission(request, user)
    api_key = await HostApiKeys.get_user_api_key_by_id(str(user.id))
    if not api_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return {"api_key": api_key}


@router.post("/oauth/{provider}/token/exchange")
async def post_oauth_token_exchange(provider: str, form_data: TokenExchangeForm) -> None:
    raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=f"OAuth provider '{provider}' disabled.")
