# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Chat Actions Router
author: Wilfried BARNAVON
version: 6.61.3.1
description: Routeur FastAPI pour les actions souveraines sur les conversations (/echo/v1/chats).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.3.1: Calcul current_pct sur EchoCompactionEngine.resolve_max_context_tokens() (fenêtre dynamique Panthéon v2).
# 6.45.2.1: Attente wait_for_chat_clone et migration ensure_echo_session_environment avant compaction manuelle.
# 6.44.6.1: Ajout de POST /{chat_id}/compact pour la compaction manuelle sur seuil > 20% avec verrou anti-concurrence.
# 6.37.0.1: Localisation i18n via resolve_api_lang(request, user) et propagation conditionnelle lang à resume_chat_in_new_session.  # noqa: E501
# 6.35.5.1: Endpoint post_chat_message_details unifié en O(k) sur ChatMessages.get_messages_map_by_message_ids.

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
from open_webui.echo.http_utils import (
    get_echo_verified_user,
    resolve_api_lang,
    resolve_authorized_chat_owner,
)
from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.internal.db import get_async_session
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.chats import Chats, is_channel_chat

ensure_echo_sys_path()
try:
    from echo_constants import (  # type: ignore
        COMPACTION_COMPRESSED_SHARE_PCT,
        COMPACTION_MIN_TURNS_REQUIRED,
        COMPACTION_TARGET_CONTEXT_PCT,
        ECHO_MAX_CONTEXT_SIZE,
        get_compaction_shares,
    )
    from echo_core import EchoCompactionEngine, clamp_model  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import wait_for_chat_clone  # type: ignore
    from echo_session_resume import ResumeSessionError, resume_chat_in_new_session  # type: ignore
    from echo_terminals import ensure_echo_session_environment  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import (  # type: ignore
        COMPACTION_COMPRESSED_SHARE_PCT,
        COMPACTION_MIN_TURNS_REQUIRED,
        COMPACTION_TARGET_CONTEXT_PCT,
        ECHO_MAX_CONTEXT_SIZE,
        get_compaction_shares,
    )
    from echo_core import EchoCompactionEngine, clamp_model  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import wait_for_chat_clone  # type: ignore
    from echo_session_resume import ResumeSessionError, resume_chat_in_new_session  # type: ignore
    from echo_terminals import ensure_echo_session_environment  # type: ignore

log = logging.getLogger(__name__)

router = APIRouter()

_COMPACT_CHAT_LOCKS: dict[str, asyncio.Lock] = {}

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


@router.post("/{chat_id}/compact")
async def post_compact_chat(
    chat_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    if not chat_id or str(chat_id).startswith("local:"):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.chat_actions.compact_temporary_unsupported", lang),
        )
    owner_uid, _, chat = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        request=request,
    )
    chat_meta = (getattr(chat, "meta", None) or {}) if chat else {}
    if is_channel_chat(chat_meta) or chat_meta.get("is_channel_partner"):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.chat_actions.compact_channel_unsupported", lang),
        )
    lock = _COMPACT_CHAT_LOCKS.setdefault(chat_id, asyncio.Lock())
    if lock.locked():
        raise HTTPException(
            status_code=409,
            detail=t("echo.be.chat_actions.compact_in_progress", lang),
        )
    try:
        async with lock:
            await wait_for_chat_clone(chat_id)
            await asyncio.to_thread(ensure_echo_session_environment, owner_uid, chat_id)
            threshold_pct_display = round(COMPACTION_TARGET_CONTEXT_PCT * 100, 1)
            prep = await EchoCompactionEngine.prepare_compaction_context(
                user_id=owner_uid,
                chat_id=chat_id,
                trigger_pct=COMPACTION_TARGET_CONTEXT_PCT,
                strict_above=True,
                messages=None,
            )
            current_tokens = int(prep.get("current_tokens") or 0)
            max_ctx = max(
                1,
                int(EchoCompactionEngine.resolve_max_context_tokens(owner_uid, chat_id) or ECHO_MAX_CONTEXT_SIZE),
            )
            current_pct = round((current_tokens / max_ctx) * 100, 1)
            if not prep.get("eligible"):
                return {
                    "ok": False,
                    "reason": t(
                        "echo.be.chat_actions.compact_below_threshold",
                        lang,
                        pct=current_pct,
                        threshold=threshold_pct_display,
                    ),
                    "current_pct": current_pct,
                    "threshold_pct": threshold_pct_display,
                }
            compressed_share, kept_share = get_compaction_shares(
                COMPACTION_COMPRESSED_SHARE_PCT
            )
            target_model_hint = clamp_model("MODEL_PROMETHEUS", {}, user_id=owner_uid)
            result = await EchoCompactionEngine.execute_compaction(
                user_id=owner_uid,
                chat_id=chat_id,
                past_messages=prep["past_messages"],
                incoming_user_msg=None,
                metadata={"chat_id": chat_id},
                events=None,
                target_context_pct=COMPACTION_TARGET_CONTEXT_PCT,
                compressed_share_pct=compressed_share,
                kept_share_pct=kept_share,
                min_turns_required=COMPACTION_MIN_TURNS_REQUIRED,
                target_model=target_model_hint,
                lang=lang,
            )
            return {
                **result,
                "current_pct": current_pct,
                "threshold_pct": threshold_pct_display,
            }
    except HTTPException:
        raise
    except Exception as exc:
        log.error(f"[ECHO-CHAT-ACTIONS] Erreur inattendue compact ({chat_id}): {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=t("echo.be.chat_actions.compact_internal_error", lang, error=str(exc)),
        ) from exc
    finally:
        if not lock.locked():
            _COMPACT_CHAT_LOCKS.pop(chat_id, None)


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
