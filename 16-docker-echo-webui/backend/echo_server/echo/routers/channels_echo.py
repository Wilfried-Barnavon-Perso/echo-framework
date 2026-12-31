# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Channels Router
author: Wilfried BARNAVON
version: 7.0.0.1
description: Routeur FastAPI souverain des Canaux ECHO Multi-Utilisateurs (/echo/v1/channels).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.37.0.1: Ajout de request: Request = None sur les 9 routes manquantes et propagation de lang via resolve_api_lang(request, user).  # noqa: E501
# 6.30.2.3: Suppression des champs echo0_policy et cognitive_policy de UpdateChannelSettingsRequest (héritage direct des UserValves).
# 6.30.2.2: Suppression des champs mutables echo0_thinking, echo0_max_tokens, thinking_level et max_output_tokens de UpdateChannelSettingsRequest (figés SSOT).
# 6.30.2.1: Endpoint POST /{channel_id}/read (curseur de lecture par membre, indicateurs non-lu/cité).

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from echo_server.echo.channels_service import (
    create_channel,
    delete_channel_cascade,
    get_channel_state,
    get_partner_state,
    interact_with_partner_echo,
    invite_members,
    list_invitable_users,
    list_user_channels_and_invites,
    mark_channel_read,
    post_human_channel_message,
    remove_or_leave_member,
    respond_to_invite,
    update_channel_settings,
)
from echo_server.echo.http_utils import get_echo_verified_user, resolve_api_lang

router = APIRouter()


class CreateChannelRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    invite_user_ids: Optional[List[str]] = None
    echo0_mode: str = "mention"


class InviteMembersRequest(BaseModel):
    user_ids: List[str] = Field(default_factory=list)


class RespondInviteRequest(BaseModel):
    accept: bool


class UpdateChannelSettingsRequest(BaseModel):
    echo0_mode: Optional[str] = None
    is_echo_active: Optional[bool] = None


class PostChannelMessageRequest(BaseModel):
    content: str = Field(..., min_length=1)
    parent_id: Optional[str] = None
    reply_to_id: Optional[str] = None
    files: Optional[List[Dict[str, Any]]] = None


class PartnerInteractRequest(BaseModel):
    action: str
    whisper_id: Optional[str] = None
    content: Optional[str] = None


@router.get("/")
async def route_list_channels(
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    _ = request
    return await list_user_channels_and_invites(user.id)


@router.get("/users")
async def route_list_invitable_users(
    q: str = Query(default=""),
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    _ = request
    return await list_invitable_users(user.id, query=q)


@router.post("/create")
async def route_create_channel(
    body: CreateChannelRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {}
    if request is not None:
        kwargs["lang"] = resolve_api_lang(request, user)
    return await create_channel(
        master_user=user,
        title=body.title,
        invite_user_ids=body.invite_user_ids,
        echo0_mode=body.echo0_mode,
        **kwargs,
    )


@router.get("/{channel_id}")
async def route_get_channel(
    channel_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    if request is not None:
        return await get_channel_state(
            user, channel_id, lang=resolve_api_lang(request, user)
        )
    return await get_channel_state(user, channel_id)


@router.post("/{channel_id}/invite")
async def route_invite_members(
    channel_id: str,
    body: InviteMembersRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    if request is not None:
        return await invite_members(
            user, channel_id, body.user_ids, lang=resolve_api_lang(request, user)
        )
    return await invite_members(user, channel_id, body.user_ids)


@router.post("/{channel_id}/respond")
async def route_respond_to_invite(
    channel_id: str,
    body: RespondInviteRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    if request is not None:
        return await respond_to_invite(
            user, channel_id, body.accept, lang=resolve_api_lang(request, user)
        )
    return await respond_to_invite(user, channel_id, body.accept)


@router.patch("/{channel_id}/settings")
async def route_update_settings(
    channel_id: str,
    body: UpdateChannelSettingsRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    if request is not None:
        return await update_channel_settings(
            user,
            channel_id,
            body.model_dump(exclude_unset=True),
            lang=resolve_api_lang(request, user),
        )
    return await update_channel_settings(
        user,
        channel_id,
        body.model_dump(exclude_unset=True),
    )


@router.post("/{channel_id}/leave")
async def route_leave_channel(
    request: Request,
    channel_id: str,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    redis_client = getattr(getattr(request.app, "state", None), "redis", None)
    return await remove_or_leave_member(
        user,
        channel_id,
        user.id,
        redis_client=redis_client,
        lang=resolve_api_lang(request, user),
    )


@router.delete("/{channel_id}/members/{uid}")
async def route_remove_member(
    request: Request,
    channel_id: str,
    uid: str,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    redis_client = getattr(getattr(request.app, "state", None), "redis", None)
    return await remove_or_leave_member(
        user,
        channel_id,
        uid,
        redis_client=redis_client,
        lang=resolve_api_lang(request, user),
    )


@router.delete("/{channel_id}")
async def route_delete_channel(
    request: Request,
    channel_id: str,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    redis_client = getattr(getattr(request.app, "state", None), "redis", None)
    return await delete_channel_cascade(
        user,
        channel_id,
        redis_client=redis_client,
        lang=resolve_api_lang(request, user),
    )


@router.post("/{channel_id}/messages")
async def route_post_channel_message(
    request: Request,
    channel_id: str,
    body: PostChannelMessageRequest,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    return await post_human_channel_message(
        request,
        user,
        channel_id,
        content=body.content,
        parent_id=body.parent_id,
        reply_to_id=body.reply_to_id,
        files=body.files,
        lang=resolve_api_lang(request, user),
    )


@router.get("/{channel_id}/partner")
async def route_get_partner(
    channel_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    if request is not None:
        return await get_partner_state(
            user, channel_id, lang=resolve_api_lang(request, user)
        )
    return await get_partner_state(user, channel_id)


@router.post("/{channel_id}/partner/interact")
async def route_interact_partner(
    request: Request,
    channel_id: str,
    body: PartnerInteractRequest,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    return await interact_with_partner_echo(
        request,
        user,
        channel_id,
        action=body.action,
        whisper_id=body.whisper_id,
        content=body.content,
        lang=resolve_api_lang(request, user),
    )


@router.post("/{channel_id}/read")
async def route_mark_read(
    channel_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> Dict[str, Any]:
    if request is not None:
        return await mark_channel_read(
            user, channel_id, lang=resolve_api_lang(request, user)
        )
    return await mark_channel_read(user, channel_id)
