# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 HTTP, SSE & WebSocket Utilities
author: Wilfried BARNAVON
version: 6.68.14.1
description: Helpers centralisés pour l'authentification HTTP/WebSocket/SSE et les flux temps réel ECHO.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.14.1: Extraction de authenticate_echo_websocket_with_payload(reject_code=1008) ; authenticate_echo_websocket devient wrapper SSOT.  # noqa: E501
# 6.37.0.1: Ajout du helper SSOT resolve_api_lang et localisation i18n de resolve_authorized_chat_owner(..., request=None).  # noqa: E501
# 6.35.5.1: Résolution légère du propriétaire via Chats.get_chat_metadata_by_id dans resolve_authorized_chat_owner.
# 6.29.1.1: Ajout du helper factorisé multi-membres resolve_authorized_chat_owner (owner, AccessGrants echo_channel et contrôle require_owner).  # noqa: E501
# 6.16.0.1: Ajout de authenticate_echo_websocket (authentification WebSocket First-Message sans JWT en URL, contrôle SSO X-Webui-User et liaison resolve_canonical_user).  # noqa: E501

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import (
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials

from open_webui.constants import ERROR_MESSAGES
from open_webui.env import WEBUI_AUTH_TRUSTED_EMAIL_HEADER
from open_webui.utils.auth import (
    VERIFIED_USER_ROLES,
    bearer_security,
    get_current_user,
    get_verified_user,
    get_verified_user_by_token,
)

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

get_echo_verified_user = get_verified_user


async def get_echo_sse_user(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    auth_token: HTTPAuthorizationCredentials | None = Depends(bearer_security),
    token: str | None = Query(default=None),
):
    """Résout et valide l'utilisateur courant pour un flux SSE (Bearer, cookie ou query ?token=)."""
    effective_auth_token = auth_token
    if effective_auth_token is None and token:
        clean_token = token.strip().strip('"')
        if clean_token:
            effective_auth_token = HTTPAuthorizationCredentials(
                scheme="Bearer",
                credentials=clean_token,
            )

    user = await get_current_user(request, response, background_tasks, effective_auth_token)
    if user.role not in VERIFIED_USER_ROLES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    return user


def create_echo_sse_response(generator: AsyncIterator[str]) -> StreamingResponse:
    """Construit une StreamingResponse SSE normalisée avec en-têtes anti-buffering."""
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


async def authenticate_echo_websocket_with_payload(
    websocket: WebSocket,
    timeout_sec: float = 10.0,
    reject_code: int = 1008,
) -> tuple[Any, str, dict[str, Any]] | None:
    """Authentifie une connexion WebSocket ECHO via handshake First-Message et retourne aussi le payload auth."""
    async def _reject(reason: str | None = None) -> None:
        with contextlib.suppress(Exception):
            if reason:
                await websocket.close(code=reject_code, reason=reason)
            else:
                await websocket.close(code=reject_code)

    await websocket.accept()
    try:
        raw_msg = await asyncio.wait_for(websocket.receive_text(), timeout=timeout_sec)
        auth_data = json.loads(raw_msg)
    except (asyncio.TimeoutError, WebSocketDisconnect, json.JSONDecodeError, RuntimeError, TypeError):
        await _reject()
        return None

    if not (isinstance(auth_data, dict) and auth_data.get("type") == "auth"):
        await _reject()
        return None

    raw_token = str(auth_data.get("token") or websocket.cookies.get("token") or "").strip().strip('"')
    client_id = str(auth_data.get("client_id") or "").strip()
    if not raw_token:
        await _reject()
        return None

    state = getattr(getattr(websocket, "app", None), "state", None)
    redis_client = getattr(state, "redis", None) if state is not None else None
    user = await get_verified_user_by_token(raw_token, redis_client)
    if user is None:
        await _reject()
        return None

    if WEBUI_AUTH_TRUSTED_EMAIL_HEADER:
        trusted_email = (websocket.headers.get(WEBUI_AUTH_TRUSTED_EMAIL_HEADER) or "").strip().lower()
        if trusted_email and str(getattr(user, "email", "")).strip().lower() != trusted_email:
            await _reject(reason="User mismatch")
            return None

    from open_webui.echo.identity_bridge import resolve_canonical_user

    await resolve_canonical_user(websocket, user)
    return (user, client_id, auth_data)


async def authenticate_echo_websocket(
    websocket: WebSocket,
    timeout_sec: float = 10.0,
) -> tuple[Any, str] | None:
    """Authentifie une connexion WebSocket ECHO via handshake First-Message sans JWT en URL."""
    res = await authenticate_echo_websocket_with_payload(websocket, timeout_sec=timeout_sec, reject_code=1008)
    return (res[0], res[1]) if res is not None else None


def _load_echo_i18n():
    """Charge echo_i18n en injectant 14-owui-libs dans sys.path si nécessaire."""
    from open_webui.echo.runtime import ensure_echo_sys_path

    ensure_echo_sys_path()
    try:
        import echo_i18n  # type: ignore

        return echo_i18n
    except ImportError:
        import sys
        from pathlib import Path

        local_libs = Path(__file__).resolve().parents[4] / "14-owui-libs"
        if local_libs.is_dir() and str(local_libs) not in sys.path:
            sys.path.insert(0, str(local_libs))
        import echo_i18n  # type: ignore

        return echo_i18n


def resolve_api_lang(request: Any = None, user: Any = None) -> str:
    """Résout la langue API (cookie echo_locale > Accept-Language > profil utilisateur > défaut)."""
    i18n = _load_echo_i18n()
    if request is not None:
        cookies = getattr(request, "cookies", None) or {}
        headers = getattr(request, "headers", None) or {}
        cookie_val = (
            cookies.get(i18n.ECHO_LOCALE_COOKIE_NAME)
            if hasattr(cookies, "get")
            else None
        )
        has_cookie = isinstance(cookie_val, str) and bool(cookie_val.strip())
        has_accept = hasattr(headers, "items") and any(
            isinstance(k, str)
            and k.lower() == "accept-language"
            and isinstance(v, str)
            and v.strip()
            for k, v in headers.items()
        )
        if has_cookie or has_accept:
            return i18n.resolve_request_lang(headers, cookies)
    uid = getattr(user, "id", None) if user is not None else None
    if uid is None and isinstance(user, dict):
        uid = user.get("id")
    if uid:
        bcp47, _ = i18n.resolve_user_locale_tz(str(uid), None)
        return i18n.normalize_lang(bcp47)
    return i18n.normalize_lang(i18n.get_default_locale())


async def resolve_authorized_chat_owner(
    chat_id: str,
    user: Any,
    permission: str = "read",
    require_owner: bool = False,
    allow_unsaved_owner: bool = False,
    request: Any = None,
) -> tuple[str, str, Any]:
    """Résout (owner_uid, safe_owner_uid, chat) après contrôle d'accès Chat / Canal ECHO."""
    from open_webui.echo.runtime import ensure_echo_sys_path
    from open_webui.models.chats import Chats

    ensure_echo_sys_path()
    from echo_paths import sanitize_echo_id  # type: ignore

    if not user or not getattr(user, "id", None):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    if hasattr(Chats, "get_chat_metadata_by_id"):
        chat = await Chats.get_chat_metadata_by_id(chat_id)
    else:
        chat = await Chats.get_chat_by_id(chat_id)
    if chat is None:
        if allow_unsaved_owner:
            uid = str(user.id)
            return (uid, sanitize_echo_id(uid), None)
        i18n = _load_echo_i18n()
        lang = resolve_api_lang(request, user)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=i18n.t("echo.be.common.session_not_found", lang),
        )

    if require_owner and chat.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    if not await Chats.has_chat_access(
        chat_id, user=user, permission=permission, chat=chat
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    owner_uid = str(chat.user_id)
    return (owner_uid, sanitize_echo_id(owner_uid), chat)
