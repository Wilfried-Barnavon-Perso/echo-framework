# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Chat Actions Router
author: Wilfried BARNAVON
version: 6.37.0.1
description: Routeur FastAPI pour les actions souveraines sur les conversations (/echo/v1/chats).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Localisation i18n via resolve_api_lang(request, user) et propagation conditionnelle lang à resume_chat_in_new_session.  # noqa: E501
# 6.35.5.1: Endpoint post_chat_message_details unifié en O(k) sur ChatMessages.get_messages_map_by_message_ids.
# 6.29.1.1: Blocage de POST /{chat_id}/resume sur les canaux multi-utilisateurs (is_channel) et chats partenaires (is_channel_partner).
# 6.22.0.1: Exécution to_thread sur window et requête O(k) directe ChatMessage sur messages/details.
# 6.21.12.1: Ajout des endpoints GET /{chat_id}/window et POST /{chat_id}/messages/details pour le fenêtrage UI.

import asyncio
import inspect
import logging
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.echo.chat_windowing import extract_older_window_slice
from open_webui.echo.http_utils import get_echo_verified_user, resolve_api_lang
from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.internal.db import get_async_session
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.chats import Chats, is_channel_chat

ensure_echo_sys_path()
try:
    from echo_i18n import t  # type: ignore
    from echo_session_resume import ResumeSessionError, resume_chat_in_new_session  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_i18n import t  # type: ignore
    from echo_session_resume import ResumeSessionError, resume_chat_in_new_session  # type: ignore

log = logging.getLogger(__name__)

router = APIRouter()

_RESUME_ACCEPTS_LANG = "lang" in inspect.signature(resume_chat_in_new_session).parameters


@router.post("/{chat_id}/resume")
async def post_resume_chat(
    chat_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    chat = await Chats.get_chat_by_id(chat_id)
    chat_meta = (chat.meta or {}) if chat else {}
    if chat and (is_channel_chat(chat_meta) or chat_meta.get("is_channel_partner")):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.chat_actions.resume_channel_unsupported", lang),
        )
    try:
        resume_kwargs: dict[str, Any] = {
            "user_id": user.id,
            "old_chat_id": chat_id,
            "user_name": getattr(user, "name", "") or "",
            "user_email": getattr(user, "email", "") or "",
        }
        if _RESUME_ACCEPTS_LANG:
            resume_kwargs["lang"] = lang
        return await resume_chat_in_new_session(**resume_kwargs)
    except ResumeSessionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:
        log.error(f"[ECHO-CHAT-ACTIONS] Erreur inattendue resume ({chat_id}): {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=t("echo.be.chat_actions.resume_internal_error", lang, error=str(exc)),
        ) from exc


class MessageDetailsRequest(BaseModel):
    message_ids: list[str]


@router.get("/{chat_id}/window")
async def get_chat_window_slice(
    chat_id: str,
    before_id: str | None = None,
    to_checkpoint_id: str | None = None,
    target_id: str | None = None,
    limit: int | None = None,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    chat = await Chats.get_accessible_chat_by_id(chat_id, user, db=db)
    if not chat:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.chat_actions.chat_not_found", lang),
        )
    return await asyncio.to_thread(
        extract_older_window_slice,
        chat.chat or {},
        user_id=chat.user_id,
        chat_id=chat_id,
        before_id=before_id,
        to_checkpoint_id=to_checkpoint_id,
        target_id=target_id,
        limit=limit,
    )


@router.post("/{chat_id}/messages/details")
async def post_chat_message_details(
    chat_id: str,
    form_data: MessageDetailsRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    if not await Chats.has_chat_access(chat_id, user, db=db):
        raise HTTPException(
            status_code=401,
            detail=t("echo.be.common.unauthorized", lang),
        )

    clean_ids = list(dict.fromkeys(str(mid) for mid in (form_data.message_ids or [])[:50] if mid))
    if not clean_ids:
        return {"messages": {}}

    fetched = await ChatMessages.get_messages_map_by_message_ids(chat_id, clean_ids, db=db) or {}
    messages_out: dict[str, dict[str, Any]] = {}
    for mid in clean_ids:
        row_dict = fetched.get(mid)
        if isinstance(row_dict, dict):
            messages_out[mid] = {k: v for k, v in row_dict.items() if k != "_echoLazyDetails"}

    return {"messages": messages_out}
