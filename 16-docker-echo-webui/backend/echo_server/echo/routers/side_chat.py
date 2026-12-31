# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Side-Chat Router
author: Wilfried BARNAVON
version: 7.0.0.1
description: Routeur FastAPI pour les Side-Chats éphémères (/echo/v1/side-chat).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.68.21.1: Découplage de open_webui.models.tools vers echo_host_store.HostTools.
# 6.68.2.1: Déstructuration du tuple (owner_uid, safe_uid, chat) retourné par resolve_authorized_chat_owner sur les 7 endpoints.  # noqa: E501
# 6.65.4.1: Création du routeur FastAPI /echo/v1/side-chat (CRUD, streaming SSE, synthèse et fusion MPSI).

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from echo_server.echo.http_utils import (
    create_echo_sse_response,
    get_echo_verified_user,
    resolve_api_lang,
    resolve_authorized_chat_owner,
)
from echo_server.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    import echo_i18n  # type: ignore
    from echo_side_chat import (  # type: ignore
        SideChatBusyError,
        SideChatNotFoundError,
        create_side_chat,
        delete_side_chat,
        filter_side_chat_tools,
        get_side_chat_detail,
        get_side_chat_lock,
        list_side_chats,
        merge_side_chat,
        stream_side_chat_turn,
        summarize_side_chat,
        validate_side_chat_id,
    )
    from echo_subagent_hub import get_chat_tools  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    import echo_i18n  # type: ignore
    from echo_side_chat import (  # type: ignore
        SideChatBusyError,
        SideChatNotFoundError,
        create_side_chat,
        delete_side_chat,
        filter_side_chat_tools,
        get_side_chat_detail,
        get_side_chat_lock,
        list_side_chats,
        merge_side_chat,
        stream_side_chat_turn,
        summarize_side_chat,
        validate_side_chat_id,
    )
    from echo_subagent_hub import get_chat_tools  # type: ignore

log = logging.getLogger(__name__)
router = APIRouter()


class SideChatCreateRequest(BaseModel):
    title: Optional[str] = ""


class SideChatStreamRequest(BaseModel):
    message: str


class SideChatSummarizeRequest(BaseModel):
    step_indices: Optional[List[int]] = None


class SideChatMergeRequest(BaseModel):
    content: str
    mode: Literal["verbatim", "summary"] = "verbatim"
    title: Optional[str] = None


def _user_to_dict(user: Any, owner_uid: str) -> Dict[str, Any]:
    return {
        "id": owner_uid,
        "email": getattr(user, "email", "") or "",
        "name": getattr(user, "name", "") or "",
        "role": getattr(user, "role", "user") or "user",
    }


async def _resolve_side_chat_tools(
    request: Request,
    chat_id: str,
    user: Any,
) -> Dict[str, Any]:
    cached = get_chat_tools(chat_id)
    if cached:
        return filter_side_chat_tools(cached)

    try:
        ensure_echo_sys_path()
        from echo_host_store import HostTools as Tools  # type: ignore
        from echo_tool_specs import load_tools_for_turn  # type: ignore

        user_tools = await Tools.get_tools(user_id=user.id, active_only=True)
        tool_ids = [t.id for t in (user_tools or []) if getattr(t, "id", None)]
        if not tool_ids:
            return {}
        loaded = await load_tools_for_turn(
            tool_ids,
            user,
            {
                "__user__": _user_to_dict(user, str(user.id)),
                "__metadata__": {"chat_id": chat_id, "user_id": str(user.id)},
            },
            request=request,
        )
        return filter_side_chat_tools(loaded)
    except Exception:
        return {}


@router.get("/{chat_id}")
async def list_chat_side_chats(
    chat_id: str,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    items = list_side_chats(owner_uid, chat_id)
    return {"items": items}


@router.post("/{chat_id}")
async def create_chat_side_chat(
    chat_id: str,
    body: SideChatCreateRequest,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    return create_side_chat(owner_uid, chat_id, title=body.title or "")


@router.get("/{chat_id}/{side_id}")
async def get_chat_side_chat(
    chat_id: str,
    side_id: str,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    lang = resolve_api_lang(request, user)
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    try:
        clean_id = validate_side_chat_id(side_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.invalid_id", lang),
        )
    try:
        return get_side_chat_detail(owner_uid, chat_id, clean_id)
    except SideChatNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=echo_i18n.t("echo.be.side_chat.not_found", lang),
        )


@router.post("/{chat_id}/{side_id}/stream")
async def stream_chat_side_chat(
    chat_id: str,
    side_id: str,
    body: SideChatStreamRequest,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
):
    lang = resolve_api_lang(request, user)
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    try:
        clean_id = validate_side_chat_id(side_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.invalid_id", lang),
        )

    clean_msg = (body.message or "").strip()
    if not clean_msg:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.empty_message", lang),
        )

    try:
        get_side_chat_detail(owner_uid, chat_id, clean_id)
    except SideChatNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=echo_i18n.t("echo.be.side_chat.not_found", lang),
        )

    if get_side_chat_lock(chat_id, clean_id).locked():
        raise HTTPException(
            status_code=409,
            detail=echo_i18n.t("echo.be.side_chat.busy", lang),
        )

    tools_dict = await _resolve_side_chat_tools(request, chat_id, user)
    user_dict = _user_to_dict(user, owner_uid)

    async def event_gen() -> AsyncIterator[str]:
        cancel_event = asyncio.Event()
        try:
            async for evt in stream_side_chat_turn(
                owner_uid,
                chat_id,
                clean_id,
                clean_msg,
                tools_dict=tools_dict,
                user_dict=user_dict,
                lang=lang,
                cancel_event=cancel_event,
            ):
                if await request.is_disconnected():
                    cancel_event.set()
                    break
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                if await request.is_disconnected():
                    cancel_event.set()
                    break
        except SideChatBusyError:
            err_evt = {
                "type": "error",
                "error": echo_i18n.t("echo.be.side_chat.busy", lang),
            }
            yield f"data: {json.dumps(err_evt, ensure_ascii=False)}\n\n"
        except Exception as exc:
            log.warning("[SideChatRouter] Erreur streaming %s/%s: %s", chat_id, clean_id, exc)
            err_evt = {
                "type": "error",
                "error": echo_i18n.t("echo.be.side_chat.stream_error", lang, error=str(exc)),
            }
            yield f"data: {json.dumps(err_evt, ensure_ascii=False)}\n\n"

    return create_echo_sse_response(event_gen())


@router.post("/{chat_id}/{side_id}/summarize")
async def summarize_chat_side_chat(
    chat_id: str,
    side_id: str,
    body: SideChatSummarizeRequest,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    lang = resolve_api_lang(request, user)
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    try:
        clean_id = validate_side_chat_id(side_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.invalid_id", lang),
        )

    try:
        summary = await summarize_side_chat(
            owner_uid,
            chat_id,
            clean_id,
            step_indices=body.step_indices,
            lang=lang,
        )
        return {"summary": summary}
    except SideChatNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=echo_i18n.t("echo.be.side_chat.not_found", lang),
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.empty_history", lang),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=echo_i18n.t("echo.be.side_chat.summarize_error", lang, error=str(exc)),
        )


@router.post("/{chat_id}/{side_id}/merge")
async def merge_chat_side_chat(
    chat_id: str,
    side_id: str,
    body: SideChatMergeRequest,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    lang = resolve_api_lang(request, user)
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    try:
        clean_id = validate_side_chat_id(side_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.invalid_id", lang),
        )

    clean_content = (body.content or "").strip()
    if not clean_content:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.empty_merge", lang),
        )

    try:
        return merge_side_chat(
            owner_uid,
            chat_id,
            clean_id,
            clean_content,
            mode=body.mode,
            title=body.title,
        )
    except SideChatNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=echo_i18n.t("echo.be.side_chat.not_found", lang),
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.empty_merge", lang),
        )


@router.delete("/{chat_id}/{side_id}")
async def delete_chat_side_chat(
    chat_id: str,
    side_id: str,
    request: Request,
    user: Any = Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    lang = resolve_api_lang(request, user)
    owner_uid, _, _ = await resolve_authorized_chat_owner(
        chat_id,
        user,
        permission="write",
        require_owner=True,
        allow_unsaved_owner=True,
        request=request,
    )
    try:
        clean_id = validate_side_chat_id(side_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=echo_i18n.t("echo.be.side_chat.invalid_id", lang),
        )

    deleted = delete_side_chat(owner_uid, chat_id, clean_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=echo_i18n.t("echo.be.side_chat.not_found", lang),
        )
    return {"status": "deleted", "side_id": clean_id, "deleted": True}
