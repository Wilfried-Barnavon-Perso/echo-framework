# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Prompts Router (/api/v1/prompts)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 15 routes REST minces pour les prompts, tags, historique, diff, toggle et contrôle d'accès (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur prompts.py (15 routes).

from __future__ import annotations

from typing import Any

from echo_host_store import HostAccessGrants, HostPrompts
from fastapi import APIRouter, Depends, HTTPException, Query, status

from echo_server.auth import get_verified_user
from echo_server.chats_service import dump_record
from echo_server.constants import ERROR_MESSAGES

router = APIRouter()


async def _require_prompt(prompt_id: str, user: Any, permission: str = "read") -> Any:
    prompt = await HostPrompts.get_prompt_by_id(prompt_id)
    if prompt is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    uid = str(user.id)
    owner_id = str(getattr(prompt, "user_id", "") or "")
    if getattr(user, "role", None) == "admin" or owner_id == uid:
        return prompt
    if await HostAccessGrants.has_access(uid, "prompt", prompt_id, permission):
        return prompt
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)


@router.get("/")
async def get_prompts(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = (
        await HostPrompts.get_prompts()
        if getattr(user, "role", None) == "admin"
        else await HostPrompts.get_prompts_by_user_id(str(user.id), permission="read")
    )
    return [dump_record(r) for r in rows]


@router.get("/tags")
async def get_prompt_tags(user: Any = Depends(get_verified_user)) -> list[str]:
    if getattr(user, "role", None) == "admin":
        return await HostPrompts.get_tags()
    return await HostPrompts.get_tags_by_user_id(str(user.id))


@router.get("/list")
async def get_prompt_list(
    query: str | None = None,
    view_option: str | None = None,
    tag: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    page: int = Query(default=1, ge=1),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    filt = {k: v for k, v in {"query": query, "view_option": view_option, "tag": tag, "order_by": order_by, "direction": direction}.items() if v}
    res = await HostPrompts.search_prompts(str(user.id), filter=filt, skip=(page - 1) * 30, limit=30)
    data = dump_record(res)
    data["items"] = [dump_record(it) for it in (data.get("items") or [])]
    return data


@router.post("/create")
async def create_new_prompt(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    created = await HostPrompts.insert_new_prompt(str(user.id), form_data)
    if created is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unable to create prompt.")
    return dump_record(created)


@router.get("/id/{prompt_id}")
async def get_prompt_by_id(prompt_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    prompt = await _require_prompt(prompt_id, user, permission="read")
    data = dump_record(prompt)
    data["write_access"] = (
        getattr(user, "role", None) == "admin"
        or str(getattr(prompt, "user_id", "")) == str(user.id)
        or await HostAccessGrants.has_access(str(user.id), "prompt", prompt_id, "write")
    )
    return data


@router.post("/id/{prompt_id}/update")
async def update_prompt_by_id(
    prompt_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_prompt(prompt_id, user, permission="write")
    updated = await HostPrompts.update_prompt_by_id(prompt_id, form_data, str(user.id))
    return dump_record(updated)


@router.post("/id/{prompt_id}/update/meta")
async def update_prompt_meta_by_id(
    prompt_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    prompt = await _require_prompt(prompt_id, user, permission="write")
    name = str(form_data.get("name") or getattr(prompt, "name", ""))
    command = str(form_data.get("command") or getattr(prompt, "command", ""))
    tags = form_data.get("tags") if isinstance(form_data.get("tags"), list) else None
    updated = await HostPrompts.update_prompt_metadata(prompt_id, name, command, tags)
    return dump_record(updated or prompt)


@router.post("/id/{prompt_id}/update/version")
async def update_prompt_version_by_id(
    prompt_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_prompt(prompt_id, user, permission="write")
    version_id = str(form_data.get("version_id") or "")
    updated = await HostPrompts.update_prompt_version(prompt_id, version_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(updated)


@router.post("/id/{prompt_id}/access/update")
async def update_prompt_access_by_id(
    prompt_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    prompt = await _require_prompt(prompt_id, user, permission="write")
    if getattr(user, "role", None) != "admin" and str(getattr(prompt, "user_id", "")) != str(user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    grants = form_data.get("access_grants") if isinstance(form_data.get("access_grants"), list) else []
    await HostAccessGrants.set_access_grants("prompt", prompt_id, grants)
    return dump_record(await HostPrompts.get_prompt_by_id(prompt_id) or prompt)


@router.post("/id/{prompt_id}/toggle")
async def toggle_prompt_active_by_id(prompt_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_prompt(prompt_id, user, permission="write")
    updated = await HostPrompts.toggle_prompt_active(prompt_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(updated)


@router.delete("/id/{prompt_id}/delete")
async def delete_prompt_by_id(prompt_id: str, user: Any = Depends(get_verified_user)) -> bool:
    await _require_prompt(prompt_id, user, permission="write")
    await HostAccessGrants.revoke_all_access("prompt", prompt_id)
    return await HostPrompts.delete_prompt_by_id(prompt_id)


@router.get("/id/{prompt_id}/history")
async def get_prompt_history(
    prompt_id: str,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    await _require_prompt(prompt_id, user, permission="read")
    rows = await HostPrompts.get_history_by_prompt_id(prompt_id, page=page, limit=limit)
    return [dump_record(r) for r in rows]


@router.get("/id/{prompt_id}/history/diff")
async def get_prompt_history_diff(
    prompt_id: str,
    from_id: str,
    to_id: str,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_prompt(prompt_id, user, permission="read")
    before = await HostPrompts.get_history_entry_by_id(from_id)
    after = await HostPrompts.get_history_entry_by_id(to_id)
    if before is None or after is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return HostPrompts.compute_diff(getattr(before, "snapshot", before), getattr(after, "snapshot", after))


@router.get("/id/{prompt_id}/history/{history_id}")
async def get_prompt_history_entry(
    prompt_id: str,
    history_id: str,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_prompt(prompt_id, user, permission="read")
    entry = await HostPrompts.get_history_entry_by_id(history_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(entry)


@router.delete("/id/{prompt_id}/history/{history_id}")
async def delete_prompt_history_entry(
    prompt_id: str,
    history_id: str,
    user: Any = Depends(get_verified_user),
) -> bool:
    await _require_prompt(prompt_id, user, permission="write")
    return await HostPrompts.delete_history_entry(prompt_id, history_id)
