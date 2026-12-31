# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 PKCE Loopback Sessions Router (/api/v1/auths/sessions)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 8 routes REST minces pour les sessions PKCE loopback 127.0.0.1 via HostAuthSessions (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du routeur sessions.py (délégation auth_service).

from __future__ import annotations

from typing import Any

from echo_host_store import HostAuthSessions
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from echo_server.auth import get_current_user
from echo_server.auth_service import (
    authorize_pkce_request,
    create_pkce_request,
    create_pkce_session,
    exchange_pkce_code,
    refresh_pkce_session,
    revoke_pkce_session,
)
from echo_server.constants import ERROR_MESSAGES

router = APIRouter()


class SessionForm(BaseModel):
    name: str | None = "session"


class AuthorizationRequestForm(SessionForm):
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str = "S256"


class ExchangeForm(BaseModel):
    session_id: str
    code: str
    code_verifier: str
    redirect_uri: str


class RefreshForm(BaseModel):
    refresh_token: str


@router.post("")
async def post_create_session(form_data: SessionForm, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await create_pkce_session(user, form_data.name)


@router.post("/requests")
async def post_create_request(form_data: AuthorizationRequestForm) -> dict[str, Any]:
    if form_data.code_challenge_method != "S256":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only S256 is supported.")
    return await create_pkce_request(form_data.redirect_uri, form_data.code_challenge, form_data.name)


@router.post("/exchange")
async def post_exchange_code(form_data: ExchangeForm) -> dict[str, Any]:
    return await exchange_pkce_code(
        form_data.session_id,
        form_data.code,
        form_data.code_verifier,
        form_data.redirect_uri,
    )


@router.post("/refresh")
async def post_refresh_session(form_data: RefreshForm) -> dict[str, Any]:
    return await refresh_pkce_session(form_data.refresh_token)


@router.get("")
async def get_sessions(user: Any = Depends(get_current_user)) -> list[dict[str, Any]]:
    return await HostAuthSessions.list(str(user.id))


@router.get("/{session_id}/request")
async def get_authorization_request(session_id: str, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    sess = await HostAuthSessions.get(session_id)
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    data = sess.data if isinstance(sess.data, dict) else {}
    return {
        "id": sess.id,
        "name": data.get("name", ""),
        "redirect_uri": data.get("redirect_uri", ""),
        "status": data.get("status", "pending"),
        "expires_at": sess.expires_at,
    }


@router.post("/{session_id}/authorize")
async def post_authorize_request(session_id: str, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await authorize_pkce_request(session_id, user)


@router.delete("/{session_id}")
async def delete_session(session_id: str, user: Any = Depends(get_current_user)) -> bool:
    return bool(await revoke_pkce_session(session_id, str(user.id)))
