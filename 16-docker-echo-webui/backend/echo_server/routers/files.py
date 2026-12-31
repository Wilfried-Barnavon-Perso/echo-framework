# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Files Router (/api/v1/files)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 17 routes REST minces pour l'upload streamé, la lecture, le renommage, l'aperçu bureautique et la suppression de fichiers (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur files.py (17 routes, EchoStorageProvider + parse_staged_multipart).

from __future__ import annotations

import asyncio
import mimetypes
import os
import uuid
from typing import Any

from echo_host_store import HostAccessGrants, HostFiles
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse

from echo_server import env
from echo_server.auth import get_admin_user, get_verified_user
from echo_server.chats_service import dump_record
from echo_server.constants import ERROR_MESSAGES
from echo_server.echo.storage import EchoStorageProvider, parse_staged_multipart
from echo_server.workspace_service import render_office_preview

router = APIRouter()


async def _require_file(file_id: str, user: Any, permission: str = "read") -> Any:
    file_rec = await HostFiles.get_file_by_id(file_id)
    if file_rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    uid = str(getattr(user, "id", ""))
    owner_id = str(getattr(file_rec, "user_id", "") or "")
    if getattr(user, "role", None) == "admin" or owner_id == uid:
        return file_rec
    if permission == "read" and await HostAccessGrants.has_access(uid, "file", file_id, "read"):
        return file_rec
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)


def _resolve_disk_path(file_rec: Any) -> str:
    raw_path = str(getattr(file_rec, "path", "") or "")
    if not raw_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    resolved = EchoStorageProvider.get_file(raw_path)
    if not resolved or not os.path.isfile(resolved):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return resolved


async def _handle_upload(request: Request, user: Any) -> dict[str, Any]:
    max_bytes = max(1, int(env.ECHO_MAX_FILE_UPLOAD_MB)) * 1024 * 1024
    try:
        form, staged_paths = await parse_staged_multipart(request, max_bytes=max_bytes)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File too large.")
    upload = form.get("file")
    if upload is None or not hasattr(upload, "filename"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing uploaded file.")
    file_id = str(uuid.uuid4())
    orig_name = os.path.basename(str(upload.filename or "file"))
    mime = getattr(upload, "content_type", None) or mimetypes.guess_type(orig_name)[0] or "application/octet-stream"
    tags = {
        "OpenWebUI-User-Id": str(user.id),
        "OpenWebUI-File-Id": file_id,
        "Echo-Original-Name": orig_name,
        "Echo-Mime-Type": mime,
        "Echo-Chat-Id": str(form.get("chat_id") or ""),
    }
    staged = staged_paths[0] if staged_paths else getattr(upload, "_echo_staged_path", None)
    size, path, digest = await asyncio.to_thread(
        EchoStorageProvider.upload_file_streamed,
        upload.file,
        f"{file_id}_{orig_name}",
        tags,
        max_bytes=max_bytes,
        compute_hash=True,
        staged_path=staged,
    )
    meta = {"name": orig_name, "content_type": mime, "size": size}
    rec = await HostFiles.insert_new_file(
        str(user.id),
        {"id": file_id, "filename": orig_name, "path": path, "hash": digest, "data": {"status": "completed"}, "meta": meta},
    )
    return dump_record(rec) if rec is not None else {"id": file_id, "filename": orig_name, "path": path, "meta": meta}


@router.post("/")
async def upload_file(request: Request, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await _handle_upload(request, user)


@router.get("/")
async def list_files(
    content: bool = True,
    skip: int = 0,
    limit: int = Query(default=50, ge=1, le=500),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    uid = None if getattr(user, "role", None) == "admin" else str(user.id)
    res = await HostFiles.get_file_list(user_id=uid, skip=skip, limit=limit, content=content)
    data = dump_record(res)
    items = [dump_record(it) for it in (data.get("items") or [])]
    return {"items": items, "total": int(data.get("total", len(items)))}


@router.get("/search")
async def search_files(
    filename: str = "*",
    skip: int = 0,
    limit: int = Query(default=100, ge=1, le=500),
    content: bool = True,
    user: Any = Depends(get_admin_user),
) -> list[dict[str, Any]]:
    _ = user
    rows = await HostFiles.search_files(user_id=None, filename=filename, skip=skip, limit=limit, content=content)
    return [dump_record(r) for r in rows]


@router.get("/user/search")
async def search_user_files(
    filename: str = "*",
    skip: int = 0,
    limit: int = Query(default=100, ge=1, le=500),
    content: bool = True,
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    rows = await HostFiles.search_files(user_id=str(user.id), filename=filename, skip=skip, limit=limit, content=content)
    return [dump_record(r) for r in rows]


@router.get("/count")
async def count_all_files(user: Any = Depends(get_admin_user)) -> int:
    _ = user
    return await HostFiles.count_files_by_user_id(None)


@router.get("/user/count")
async def count_user_files(user: Any = Depends(get_verified_user)) -> int:
    return await HostFiles.count_files_by_user_id(str(user.id))


@router.delete("/all")
async def delete_all_files(user: Any = Depends(get_admin_user)) -> dict[str, str]:
    _ = user
    await asyncio.to_thread(EchoStorageProvider.delete_all_files)
    await HostFiles.delete_all_files()
    return {"message": "All files deleted successfully"}


@router.get("/{id}")
async def get_file_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return dump_record(await _require_file(id, user, permission="read"))


@router.get("/{id}/process/status")
async def get_file_process_status(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    file_rec = await _require_file(id, user, permission="read")
    data = getattr(file_rec, "data", None) or {}
    return {"status": data.get("status", "completed"), "error": data.get("error")}


@router.get("/{id}/data/content")
async def get_file_data_content_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    file_rec = await _require_file(id, user, permission="read")
    data = getattr(file_rec, "data", None) or {}
    return {"content": data.get("content", "")}


@router.post("/{id}/data/content/update")
async def update_file_data_content_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    file_rec = await _require_file(id, user, permission="write")
    data = dict(getattr(file_rec, "data", None) or {})
    data["content"] = str(form_data.get("content") or "")
    updated = await HostFiles.update_file_data_by_id(id, data)
    return {"content": ((getattr(updated, "data", None) or {}).get("content", ""))}


@router.get("/{id}/content")
async def get_file_content_by_id(id: str, user: Any = Depends(get_verified_user)) -> FileResponse:
    file_rec = await _require_file(id, user, permission="read")
    disk_path = _resolve_disk_path(file_rec)
    meta = getattr(file_rec, "meta", None) or {}
    media_type = str(meta.get("content_type") or mimetypes.guess_type(disk_path)[0] or "application/octet-stream")
    return FileResponse(disk_path, media_type=media_type, filename=str(getattr(file_rec, "filename", os.path.basename(disk_path))))


@router.get("/{id}/content/html")
async def get_html_file_content_by_id(id: str, user: Any = Depends(get_verified_user)) -> HTMLResponse:
    file_rec = await _require_file(id, user, permission="read")
    disk_path = _resolve_disk_path(file_rec)
    text = await asyncio.to_thread(lambda: open(disk_path, "r", encoding="utf-8", errors="replace").read())
    return HTMLResponse(content=text)


@router.get("/{id}/office-preview")
async def get_file_office_preview_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    file_rec = await _require_file(id, user, permission="read")
    disk_path = _resolve_disk_path(file_rec)
    meta = getattr(file_rec, "meta", None) or {}
    mime = str(meta.get("content_type") or "")
    return await render_office_preview(disk_path, mime)


@router.get("/{id}/content/{file_name}")
async def get_file_content_by_id_and_name(
    id: str,
    file_name: str,
    user: Any = Depends(get_verified_user),
) -> FileResponse:
    _ = file_name
    return await get_file_content_by_id(id, user)


@router.post("/{id}/rename")
async def rename_file_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_file(id, user, permission="write")
    new_name = os.path.basename(str(form_data.get("name") or "").strip())
    if not new_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File name is required.")
    updated = await HostFiles.update_file_name_by_id(id, new_name)
    return dump_record(updated)


@router.delete("/{id}")
async def delete_file_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, str]:
    file_rec = await _require_file(id, user, permission="write")
    await EchoStorageProvider.finalize_file_deletion(
        id,
        getattr(file_rec, "path", None),
        user_id=str(getattr(file_rec, "user_id", user.id)),
        filename=str(getattr(file_rec, "filename", "")),
    )
    await HostFiles.delete_file_by_id(id)
    return {"message": "File deleted successfully"}
