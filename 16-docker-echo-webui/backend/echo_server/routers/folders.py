# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Folders Router (/api/v1/folders)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 11 routes REST minces pour la hiérarchie des dossiers, le partage ACL/share_mode et la suppression avec arrêt des tâches (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur folders.py (11 routes).

from __future__ import annotations

import time
from typing import Any

from echo_host_store import HostAccessGrants, HostChats, HostFolders
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from echo_server.auth import get_verified_user
from echo_server.chats_service import (
    delete_folder_with_tasks,
    dump_record,
    verify_folder_access_update,
)
from echo_server.constants import ERROR_MESSAGES

router = APIRouter()


class FolderAccessGrantsForm(BaseModel):
    access_grants: list[dict[str, Any]]
    share_mode: str | None = None


async def _require_folder_owner(folder_id: str, user: Any) -> Any:
    folder = await HostFolders.get_folder_by_id(folder_id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    if getattr(user, "role", None) != "admin" and str(getattr(folder, "user_id", "")) != str(user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return folder


@router.get("/")
async def get_folders(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostFolders.get_folders_by_user_id(str(user.id))
    return [dump_record(r) for r in rows]


@router.post("/")
async def create_folder(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    created = await HostFolders.insert_new_folder(str(user.id), form_data)
    if created is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unable to create folder.")
    return dump_record(created)


@router.get("/shared")
async def get_shared_folders(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    shared_map = await HostFolders.get_shared_folder_ids_for_user(str(user.id))
    ids = list(shared_map.keys()) if isinstance(shared_map, dict) else []
    if not ids:
        return []
    rows = await HostFolders.get_folders_by_ids(ids)
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dump_record(r)
        item["permission"] = shared_map.get(str(r.id), "read")
        out.append(item)
    return out


@router.get("/{id}")
async def get_folder_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    folder = await HostFolders.get_folder_by_id(id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    uid = str(user.id)
    if (
        getattr(user, "role", None) != "admin"
        and str(getattr(folder, "user_id", "")) != uid
        and not await HostAccessGrants.has_access(uid, "folder", id, "read")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    grants = await HostAccessGrants.get_grants_by_resource("folder", id)
    data = dump_record(folder)
    data["access_grants"] = [dump_record(g) for g in grants]
    return data


@router.post("/{id}/update")
async def update_folder_name_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    folder = await _require_folder_owner(id, user)
    updated = await HostFolders.update_folder_by_id_and_user_id(id, str(folder.user_id), form_data)
    return dump_record(updated or folder)


@router.post("/{id}/update/parent")
async def update_folder_parent_id_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    folder = await _require_folder_owner(id, user)
    parent_id = form_data.get("parent_id")
    updated = await HostFolders.update_folder_parent_id_by_id_and_user_id(id, str(folder.user_id), parent_id)
    return dump_record(updated or folder)


@router.post("/{id}/update/expanded")
async def update_folder_is_expanded_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    folder = await _require_folder_owner(id, user)
    is_expanded = bool(form_data.get("is_expanded", False))
    updated = await HostFolders.update_folder_is_expanded_by_id_and_user_id(id, str(folder.user_id), is_expanded)
    return dump_record(updated or folder)


@router.post("/{id}/access/update")
async def update_folder_access_by_id(
    id: str,
    form_data: FolderAccessGrantsForm,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    return await verify_folder_access_update(
        id,
        user,
        form_data.access_grants,
        share_mode=form_data.share_mode,
        update_share_mode="share_mode" in form_data.model_fields_set,
    )


@router.get("/{id}/shared/chats")
async def get_shared_folder_chats(id: str, user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    folder = await HostFolders.get_folder_by_id(id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    uid = str(user.id)
    owner_id = str(getattr(folder, "user_id", ""))
    if getattr(user, "role", None) != "admin" and owner_id != uid:
        if not await HostAccessGrants.has_access(uid, "folder", id, "read"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    chats = await HostChats.get_chat_list_by_user_id(owner_id, folder_id=id, include_archived=True, limit=500)
    return [dump_record(c) for c in chats]


@router.post("/{id}/read")
async def mark_folder_read(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    folder = await HostFolders.get_folder_by_id(id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    now_sec = int(time.time())
    chats = await HostChats.get_chat_list_by_user_id(str(folder.user_id), folder_id=id, include_archived=True, limit=500)
    for c in chats:
        await HostChats.update_chat_last_read_at(str(c.id), str(user.id), now_sec)
    return {"ok": True, "count": len(chats)}


@router.delete("/{id}")
async def delete_folder_by_id(
    id: str,
    delete_contents: bool = Query(default=True),
    user: Any = Depends(get_verified_user),
) -> bool:
    return await delete_folder_with_tasks(id, user, delete_contents=delete_contents)
