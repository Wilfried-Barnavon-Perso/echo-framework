# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Chats Router (/api/v1/chats)
author: Wilfried BARNAVON
version: 7.0.0.3
description: Routes REST minces chats, vues bornées, partages, clones/forks et approbation d'outils (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.3: Lot V7-14 (fix(v7-contract)) — windowed/limit sur GET /{id}; hydratation messages sur GET /share/{share_id}.
# 7.0.0.2: Lot V7-12 (fix(v7-contract)) — Persistance SQL de pinned, archived et folder_id via HostChats.
# 7.0.0.1: Lot V7-10 — Création du routeur chats.py (SD3.2b) sans SQL brut ni dépendance Open WebUI.

from __future__ import annotations

import asyncio
import copy
import time
import uuid
from typing import Any

from echo_host_store import (
    HostAccessGrants,
    HostChatMessages,
    HostChats,
    HostSharedChats,
    HostTags,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from echo_server.auth import get_admin_user, get_verified_user
from echo_server.chats_service import (
    bounded_chat_view,
    clone_or_fork_chat,
    delete_all_user_chats,
    delete_single_chat,
    dump_record,
    filter_chat_params,
    get_chat_view_for_user,
    require_chat_access,
    resolve_pending_tool_call,
    update_chat_fields,
    update_chat_view_for_user,
)
from echo_server.config import get_runtime_config, update_runtime_config
from echo_server.constants import ERROR_MESSAGES
from echo_server.echo.chat_windowing import build_windowed_chat_payload

router = APIRouter()


def _to_title_id(rec: Any) -> dict[str, Any]:
    d = dump_record(rec)
    return {
        "id": str(d.get("id") or ""),
        "title": str(d.get("title") or ""),
        "updated_at": d.get("updated_at"),
        "created_at": d.get("created_at"),
        "folder_id": d.get("folder_id"),
        "pinned": bool(d.get("pinned", False)),
        "archived": bool(d.get("archived", False)),
        "share_id": d.get("share_id"),
        "meta": d.get("meta") or {},
    }


def _extract_tags(rec: Any) -> list[dict[str, str]]:
    meta = getattr(rec, "meta", None) if not isinstance(rec, dict) else rec.get("meta")
    tags = meta.get("tags") if isinstance(meta, dict) else []
    out: list[dict[str, str]] = []
    for t in tags or []:
        name = t.get("name") if isinstance(t, dict) else str(t or "")
        if name:
            out.append({"id": HostTags.normalize_tag_id(name), "name": name})
    return out


@router.get("/")
@router.get("/list")
async def get_session_user_chat_list(
    page: int | None = Query(default=None, ge=1),
    include_archived: bool = False,
    include_pinned: bool = False,
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    limit = 60
    skip = ((page or 1) - 1) * limit if page is not None else 0
    filt_pinned = None if include_pinned else False
    rows = await HostChats.get_chat_list_by_user_id(
        str(user.id), include_archived=include_archived, filter_pinned=filt_pinned, skip=skip, limit=limit
    )
    return [_to_title_id(r) for r in rows]


@router.post("/read")
async def mark_chats_read(payload: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    now_sec = int(time.time())
    chat_ids = payload.get("chat_ids") or []
    for cid in chat_ids:
        if isinstance(cid, str) and cid:
            await HostChats.update_chat_last_read_at(cid, str(user.id), now_sec)
    return {"ok": True, "count": len(chat_ids)}


@router.get("/stats/usage")
async def get_chat_stats_usage(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    chats = await HostChats.list_projected_user_chats(str(user.id), include_archived=True)
    return {"items": [], "total_chats": len(chats)}


@router.get("/stats/export")
async def export_chat_stats(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    chats = await HostChats.list_projected_user_chats(str(user.id), include_archived=True)
    return {"items": [{"id": c.get("id"), "title": c.get("title")} for c in chats]}


@router.get("/stats/export/{chat_id}")
async def export_single_chat_stats(chat_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    chat = await require_chat_access(chat_id, user, permission="read")
    return {"id": str(chat.id), "title": str(getattr(chat, "title", "")), "meta": getattr(chat, "meta", {})}


@router.delete("/")
async def delete_all_chats(user: Any = Depends(get_verified_user)) -> bool:
    return await delete_all_user_chats(user)


@router.get("/list/user/{user_id}")
async def get_user_chat_list_by_user_id(
    user_id: str,
    page: int | None = Query(default=1, ge=1),
    user: Any = Depends(get_admin_user),
) -> list[dict[str, Any]]:
    _ = user
    skip = ((page or 1) - 1) * 60
    rows = await HostChats.get_chat_list_by_user_id(user_id, include_archived=True, skip=skip, limit=60)
    return [_to_title_id(r) for r in rows]


@router.post("/new")
async def create_new_chat(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    created = await HostChats.insert_new_chat(str(user.id), form_data)
    return dump_record(created) if created is not None else None


@router.post("/import")
async def import_chats(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    raw_items = form_data.get("chats") if isinstance(form_data.get("chats"), list) else [form_data]
    results: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        created = await HostChats.insert_new_chat(str(user.id), item)
        if created is not None:
            results.append(dump_record(created))
    return results


@router.get("/config")
async def get_chat_config(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    _ = user
    return {
        "ENABLE_CHAT_SHARING": bool(await get_runtime_config("chat.enable_sharing", True)),
        "ENABLE_MESSAGE_RATING": bool(await get_runtime_config("chat.enable_rating", True)),
    }


@router.post("/config")
async def update_chat_config(form_data: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    updates: dict[str, Any] = {}
    if "ENABLE_CHAT_SHARING" in form_data:
        updates["chat.enable_sharing"] = bool(form_data["ENABLE_CHAT_SHARING"])
    if "ENABLE_MESSAGE_RATING" in form_data:
        updates["chat.enable_rating"] = bool(form_data["ENABLE_MESSAGE_RATING"])
    if updates:
        await update_runtime_config(updates)
    return await get_chat_config(user)


@router.get("/search")
async def search_user_chats(
    text: str = "",
    page: int | None = Query(default=1, ge=1),
    include_archived: bool = False,
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    skip = ((page or 1) - 1) * 60
    rows = await HostChats.get_chats_by_user_id_and_search_text(
        str(user.id), text, include_archived=include_archived, skip=skip, limit=60
    )
    return [_to_title_id(r) for r in rows]


@router.get("/folder/{folder_id}")
async def get_chats_by_folder_id(folder_id: str, user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostChats.get_chat_list_by_user_id(str(user.id), folder_id=folder_id, include_archived=True, limit=500)
    return [dump_record(r) for r in rows]


@router.get("/folder/{folder_id}/list")
async def get_chat_list_by_folder_id(
    folder_id: str,
    page: int | None = Query(default=1, ge=1),
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    skip = ((page or 1) - 1) * 60
    rows = await HostChats.get_chat_list_by_user_id(str(user.id), folder_id=folder_id, skip=skip, limit=60)
    return [_to_title_id(r) for r in rows]


@router.get("/pinned")
async def get_user_pinned_chats(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostChats.get_pinned_chats_by_user_id(str(user.id), skip=0, limit=100)
    return [_to_title_id(r) for r in rows]


@router.get("/all")
async def get_user_chats(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostChats.get_chat_list_by_user_id(str(user.id), include_archived=True, limit=5000)
    return [dump_record(r) for r in rows]


@router.get("/all/archived")
async def get_user_archived_chats_full(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostChats.get_archived_chats_by_user_id(str(user.id), skip=0, limit=5000)
    return [dump_record(r) for r in rows]


@router.get("/all/tags")
async def get_all_user_tags(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostTags.get_tags_by_user_id(str(user.id))
    return [dump_record(r) for r in rows]


@router.get("/all/db")
async def get_all_user_chats_in_db(user: Any = Depends(get_admin_user)) -> list[dict[str, Any]]:
    rows = await HostChats.get_chat_list_by_user_id(str(user.id), include_archived=True, limit=5000)
    return [dump_record(r) for r in rows]


@router.get("/archived")
async def get_archived_chat_list(
    page: int | None = Query(default=1, ge=1),
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    skip = ((page or 1) - 1) * 60
    rows = await HostChats.get_archived_chats_by_user_id(str(user.id), skip=skip, limit=60)
    return [_to_title_id(r) for r in rows]


@router.get("/archived/count")
async def get_archived_chat_count(user: Any = Depends(get_verified_user)) -> int:
    rows = await HostChats.get_archived_chats_by_user_id(str(user.id), skip=0, limit=5000)
    return len(rows)


@router.post("/archive/all")
async def archive_all_chats(user: Any = Depends(get_verified_user)) -> bool:
    rows = await HostChats.get_chat_list_by_user_id(str(user.id), include_archived=False, limit=5000)
    for r in rows:
        await HostChats.set_chat_archived_by_id(str(r.id), True)
    return True


@router.post("/unarchive/all")
async def unarchive_all_chats(user: Any = Depends(get_verified_user)) -> bool:
    rows = await HostChats.get_archived_chats_by_user_id(str(user.id), skip=0, limit=5000)
    for r in rows:
        await HostChats.set_chat_archived_by_id(str(r.id), False)
    return True


@router.delete("/share/all")
async def delete_all_shared_chats(user: Any = Depends(get_verified_user)) -> bool:
    return await HostSharedChats.delete_all_by_user_id(str(user.id))


@router.get("/shared")
async def list_shared_chats(
    skip: int = 0,
    limit: int = 50,
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    rows = await HostSharedChats.get_by_user_id(str(user.id), skip=skip, limit=limit)
    return [dump_record(r) for r in rows]


@router.get("/share/{share_id}")
async def get_shared_chat_by_id(share_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    shared = await HostSharedChats.get_by_id(share_id)
    if shared is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    chat_id = str(getattr(shared, "chat_id", "") or "")
    if not await HostChats.has_chat_access(chat_id, user, permission="read"):
        if str(getattr(shared, "user_id", "")) != str(user.id) and getattr(user, "role", None) != "admin":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    data = dump_record(shared)
    chat_inner = data.get("chat") if isinstance(data.get("chat"), dict) else {}
    hist = chat_inner.get("history") if isinstance(chat_inner.get("history"), dict) else {}
    existing_msgs = hist.get("messages")
    if chat_id and not existing_msgs:
        src_chat = await HostChats.get_chat_by_id(chat_id)
        if src_chat is not None:
            src_data = dump_record(src_chat)
            src_inner = copy.deepcopy(src_data.get("chat")) if isinstance(src_data.get("chat"), dict) else {}
            if data.get("share_mode") is not None:
                src_inner["share_mode"] = data.get("share_mode")
            elif chat_inner.get("share_mode") is not None:
                src_inner["share_mode"] = chat_inner.get("share_mode")
            data["chat"] = src_inner
            if not data.get("title"):
                data["title"] = str(src_data.get("title") or "")
    elif isinstance(data.get("chat"), dict) and data.get("share_mode") is not None:
        data["chat"].setdefault("share_mode", data.get("share_mode"))
    return data


@router.post("/tags")
async def get_user_chat_list_by_tag_name(
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    name = str(form_data.get("name") or "")
    rows = await HostChats.get_chat_list_by_user_id_and_tag_name(str(user.id), name)
    return [_to_title_id(r) for r in rows]


@router.get("/shared/{id}/access")
async def get_shared_chat_access(id: str, user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    await require_chat_access(id, user, permission="read")
    grants = await HostAccessGrants.get_grants_by_resource("chat", id)
    return [dump_record(g) for g in grants]


@router.post("/shared/{id}/access/update")
async def update_shared_chat_access(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    chat = await require_chat_access(id, user, permission="write")
    grants = form_data.get("access_grants") if isinstance(form_data.get("access_grants"), list) else []
    await HostAccessGrants.set_access_grants("chat", id, grants)
    return dump_record(chat)


@router.get("/{id}/search/snippet")
async def get_chat_search_snippet(
    id: str,
    text: str = "",
    user: Any = Depends(get_verified_user),
) -> str | None:
    await require_chat_access(id, user, permission="read")
    snippets = await HostChats.get_chat_search_snippets([id], str(user.id), text)
    return snippets.get(id)


@router.get("/{id}/view")
async def get_chat_view(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await get_chat_view_for_user(id, user)


@router.post("/{id}/view")
async def update_chat_view(
    id: str,
    state: dict[str, Any] = Depends(bounded_chat_view),
    user: Any = Depends(get_verified_user),
) -> dict[str, int]:
    return await update_chat_view_for_user(id, user, state)


@router.get("/{id}")
async def get_chat_by_id(
    id: str,
    windowed: bool = False,
    limit: int | None = Query(default=None, ge=1, le=500),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any] | None:
    chat = await require_chat_access(id, user, permission="read")
    data = dump_record(chat)
    if windowed:
        data = await asyncio.to_thread(
            build_windowed_chat_payload,
            data,
            user_id=str(getattr(chat, "user_id", user.id)),
            chat_id=id,
            limit=limit,
        )
    return data


@router.post("/{id}")
async def update_chat_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    chat_patch = form_data.get("chat") if isinstance(form_data.get("chat"), dict) else form_data
    title = form_data.get("title") if isinstance(form_data.get("title"), str) else None
    meta = form_data.get("meta") if isinstance(form_data.get("meta"), dict) else None
    return await update_chat_fields(id, user, chat_patch=chat_patch, meta_patch=meta, title=title)


@router.patch("/{id}/params")
async def update_chat_params(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    existing = await require_chat_access(id, user, permission="write")
    chat_data = copy.deepcopy(getattr(existing, "chat", None) or {})
    params = dict(chat_data.get("params") or {}) if isinstance(chat_data.get("params"), dict) else {}
    params.update(filter_chat_params(form_data))
    chat_data["params"] = params
    await HostChats.update_chat_by_id(id, chat_data)
    return params


@router.post("/{id}/messages")
async def append_chat_messages(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> bool:
    await require_chat_access(id, user, permission="write")
    messages = form_data.get("messages") if isinstance(form_data.get("messages"), list) else []
    for msg in messages:
        if isinstance(msg, dict):
            mid = str(msg.get("id") or uuid.uuid4())
            await HostChatMessages.upsert_message(mid, id, str(user.id), msg)
    return True


@router.post("/{id}/messages/{message_id}")
async def update_chat_message_by_id(
    id: str,
    message_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any] | None:
    await require_chat_access(id, user, permission="write")
    await HostChats.upsert_message_to_chat_by_id_and_message_id(id, message_id, form_data)
    chat = await HostChats.get_chat_by_id(id)
    return dump_record(chat) if chat is not None else None


@router.post("/{id}/messages/{message_id}/resolve")
async def resolve_chat_message_tool_call(
    id: str,
    message_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    return await resolve_pending_tool_call(id, message_id, form_data, user)


@router.delete("/{id}/messages/{message_id}")
async def delete_chat_message_by_id(
    id: str,
    message_id: str,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any] | None:
    chat = await require_chat_access(id, user, permission="write")
    chat_data = copy.deepcopy(getattr(chat, "chat", None) or {})
    history = chat_data.get("history") if isinstance(chat_data.get("history"), dict) else {}
    msgs = history.get("messages") if isinstance(history.get("messages"), dict) else {}
    msgs.pop(message_id, None)
    history["messages"] = msgs
    chat_data["history"] = history
    updated = await HostChats.update_chat_by_id(id, chat_data)
    return dump_record(updated or chat)


@router.post("/{id}/messages/{message_id}/event")
async def emit_chat_message_event(
    id: str,
    message_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> bool:
    await require_chat_access(id, user, permission="write")
    _ = (message_id, form_data)
    return True


@router.delete("/{id}")
async def delete_chat_by_id(id: str, user: Any = Depends(get_verified_user)) -> bool:
    return await delete_single_chat(id, user)


@router.get("/{id}/pinned")
async def get_chat_pinned_status_by_id(id: str, user: Any = Depends(get_verified_user)) -> bool:
    chat = await require_chat_access(id, user, permission="read")
    return bool(getattr(chat, "pinned", False))


@router.post("/{id}/pin")
async def toggle_chat_pin_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    chat = await require_chat_access(id, user, permission="write")
    current = bool(getattr(chat, "pinned", False))
    updated = await HostChats.set_chat_pinned_by_id(id, not current)
    return dump_record(updated or chat)


@router.post("/{id}/fork")
async def fork_chat_by_id(
    id: str,
    request: Request,
    form_data: dict[str, Any] | None = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    body = form_data or {}
    return await clone_or_fork_chat(
        id,
        user,
        title=body.get("title"),
        message_id=body.get("message_id"),
        request=request,
    )


@router.post("/{id}/clone")
async def clone_chat_by_id(
    id: str,
    request: Request,
    form_data: dict[str, Any] | None = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    body = form_data or {}
    return await clone_or_fork_chat(id, user, title=body.get("title"), request=request)


@router.post("/{id}/clone/shared")
async def clone_shared_chat_by_id(
    id: str,
    request: Request,
    form_data: dict[str, Any] | None = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    body = form_data or {}
    return await clone_or_fork_chat(id, user, title=body.get("title"), from_shared=True, request=request)


@router.post("/{id}/archive")
async def toggle_chat_archive_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    chat = await require_chat_access(id, user, permission="write")
    current = bool(getattr(chat, "archived", False))
    updated = await HostChats.set_chat_archived_by_id(id, not current)
    return dump_record(updated or chat)


@router.get("/{id}/share")
async def get_chat_share_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    await require_chat_access(id, user, permission="read")
    shared = await HostSharedChats.get_by_chat_id(id)
    return dump_record(shared) if shared is not None else None


@router.post("/{id}/share")
async def share_chat_by_id(
    id: str,
    form_data: dict[str, Any] | None = None,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await require_chat_access(id, user, permission="write")
    body = form_data or {}
    share_mode = body.get("share_mode")
    existing = await HostSharedChats.get_by_chat_id(id)
    if existing is not None:
        preserve = share_mode is None
        updated = await HostSharedChats.update(str(existing.id), share_mode=share_mode, preserve_mode=preserve)
        return dump_record(updated or existing)
    created = await HostSharedChats.create(id, str(user.id), share_mode=share_mode)
    return dump_record(created)


@router.delete("/{id}/share")
async def delete_shared_chat_by_id(id: str, user: Any = Depends(get_verified_user)) -> bool:
    await require_chat_access(id, user, permission="write")
    return await HostSharedChats.delete_by_chat_id(id)


@router.post("/{id}/unread")
async def mark_chat_unread(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await require_chat_access(id, user, permission="read")
    await HostChats.update_chat_last_read_at(id, str(user.id), 0)
    return {"ok": True}


@router.post("/{id}/folder")
async def update_chat_folder_id_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    existing = await require_chat_access(id, user, permission="write")
    updated = await HostChats.update_chat_folder_id_by_id(id, form_data.get("folder_id"))
    return dump_record(updated or existing)


@router.get("/{id}/tags")
async def get_chat_tags_by_id(id: str, user: Any = Depends(get_verified_user)) -> list[dict[str, str]]:
    chat = await require_chat_access(id, user, permission="read")
    return _extract_tags(chat)


@router.post("/{id}/tags")
async def add_tag_by_id_and_tag_name(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> list[dict[str, str]]:
    chat = await require_chat_access(id, user, permission="write")
    name = str(form_data.get("name") or "").strip()
    meta = getattr(chat, "meta", None) or {}
    tags = list(meta.get("tags") or []) if isinstance(meta, dict) else []
    if name and name not in tags:
        tags.append(name)
    updated = await HostChats.update_chat_tags_by_id(id, tags, user)
    return _extract_tags(updated or chat)


@router.delete("/{id}/tags")
async def delete_tag_by_id_and_tag_name(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> list[dict[str, str]]:
    chat = await require_chat_access(id, user, permission="write")
    name = str(form_data.get("name") or "").strip()
    meta = getattr(chat, "meta", None) or {}
    tags = [t for t in (meta.get("tags") or []) if t != name] if isinstance(meta, dict) else []
    updated = await HostChats.update_chat_tags_by_id(id, tags, user)
    return _extract_tags(updated or chat)
