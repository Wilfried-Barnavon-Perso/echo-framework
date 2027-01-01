# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Users Router (/api/v1/users)
author: Wilfried BARNAVON
version: 7.0.0.3
description: 29 routes REST minces utilisateurs sans groups, avec arrêt des tâches sur DELETE (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.3: Lot V7-15 (fix(v7-contract)) — Avatars genrés ECHO PNG réels, data-URI base64 et repli PNG 32x32 valide.
# 7.0.0.2: Porte #3 smoke fix — Conversion HostRecord -> dict sur /user/{settings,info,variables} et fallback avatar.
# 7.0.0.1: Lot V7-09 — Création du routeur users.py (29 routes, groups=[], DELETE avec stop_item_tasks).

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path
from typing import Any

from echo_host_store import HostApiKeys, HostAuths, HostConfig, HostOAuthSessions, HostUsers
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from echo_server import env
from echo_server.auth import get_admin_user, get_password_hash, get_verified_user
from echo_server.auth_service import delete_user_with_task_stop, get_user_permissions, rotate_user_api_key
from echo_server.config import update_runtime_config
from echo_server.constants import ERROR_MESSAGES, PROFILE_IMAGE_ALLOWED_MIME_TYPES, USER_PERMISSIONS_DEFAULTS
from echo_server.echo.identity_bridge import GENDER_AVATAR_FILES, normalize_gender
from echo_server.echo.runtime import get_echo_plugin_root

router = APIRouter()


class UserUpdateForm(BaseModel):
    name: str | None = None
    email: str | None = None
    role: str | None = None
    password: str | None = None
    profile_image_url: str | None = None
    gender: str | None = None


class UserVariablesForm(BaseModel):
    variables: dict[str, Any] = Field(default_factory=dict)


def _dump_user(rec: Any, *, include_email: bool = True) -> dict[str, Any]:
    if hasattr(rec, "model_dump"):
        data = rec.model_dump()
    elif isinstance(rec, dict):
        data = dict(rec)
    else:
        fields = (
            "id", "name", "email", "role", "profile_image_url",
            "gender", "last_active_at", "created_at", "updated_at",
        )
        data = {k: getattr(rec, k, None) for k in fields}
    if not include_email:
        data.pop("email", None)
    return data


@router.get("/")
async def get_users(
    query: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    page: int | None = Query(default=1, ge=1),
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    filt = {"query": query} if query else None
    sort = {"order_by": order_by, "direction": direction} if order_by else None
    limit = 30
    skip = ((page or 1) - 1) * limit
    res = await HostUsers.get_users(filter=filt, sort=sort, skip=skip, limit=limit)
    items = [_dump_user(u) for u in (res.get("users") or [])]
    return {"users": items, "total": int(res.get("total", len(items)))}


@router.get("/all")
async def get_all_users(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    res = await HostUsers.get_users()
    items = [_dump_user(u) for u in (res.get("users") or [])]
    return {"users": items, "total": int(res.get("total", len(items)))}


@router.get("/search")
async def search_users(
    query: str = "",
    skip: int = 0,
    limit: int = 30,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    res = await HostUsers.get_users(filter={"query": query} if query else None, skip=skip, limit=limit)
    include_email = getattr(user, "role", None) == "admin"
    items = [_dump_user(u, include_email=include_email) for u in (res.get("users") or [])]
    return {"users": items, "total": int(res.get("total", len(items)))}


@router.get("/groups")
async def get_user_groups(user: Any = Depends(get_verified_user)) -> list[Any]:
    return []


@router.get("/permissions")
async def get_current_permissions(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await get_user_permissions(str(user.id), str(getattr(user, "role", "user")))


@router.get("/default/permissions")
async def get_default_permissions(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    return await HostConfig.get("user.permissions", USER_PERMISSIONS_DEFAULTS)


@router.post("/default/permissions")
async def post_default_permissions(payload: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    await update_runtime_config({"user.permissions": payload})
    return payload


@router.get("/default/permissions/defaults")
async def get_default_permissions_schema(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    return USER_PERMISSIONS_DEFAULTS


def _to_plain_dict(val: Any) -> dict[str, Any]:
    if val is None:
        return {}
    if hasattr(val, "model_dump"):
        return val.model_dump()
    if isinstance(val, dict):
        return dict(val)
    return {}


@router.get("/user/settings")
async def get_user_settings(user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    rec = await HostUsers.get_user_by_id(str(user.id))
    return _to_plain_dict(getattr(rec, "settings", None)) if rec else None


@router.post("/user/settings/update")
async def post_user_settings(payload: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await HostUsers.update_user_settings_by_id(str(user.id), payload)
    return _to_plain_dict(getattr(rec, "settings", payload)) if rec else payload


@router.get("/user/status")
async def get_user_status(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await HostUsers.get_user_by_id(str(user.id))
    return {
        "status_emoji": getattr(rec, "status_emoji", None),
        "status_message": getattr(rec, "status_message", None),
        "status_expires_at": getattr(rec, "status_expires_at", None),
    }


@router.post("/user/status/update")
async def post_user_status(payload: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await HostUsers.update_user_status_by_id(
        str(user.id),
        status_emoji=payload.get("status_emoji"),
        status_message=payload.get("status_message"),
        status_expires_at=payload.get("status_expires_at"),
    )
    return payload


@router.get("/user/info")
async def get_user_info(user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    rec = await HostUsers.get_user_by_id(str(user.id))
    return _to_plain_dict(getattr(rec, "info", None)) if rec else None


@router.post("/user/info/update")
async def post_user_info(payload: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    rec = await HostUsers.update_user_by_id(str(user.id), {"info": payload})
    return _to_plain_dict(getattr(rec, "info", payload)) if rec else payload


@router.get("/user/variables")
async def get_user_variables(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await HostUsers.get_user_by_id(str(user.id))
    info = _to_plain_dict(getattr(rec, "info", None))
    return {"variables": info.get("variables", {}) if isinstance(info.get("variables"), dict) else {}}


@router.post("/user/variables/update")
async def post_user_variables(form_data: UserVariablesForm, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await HostUsers.get_user_by_id(str(user.id))
    info = _to_plain_dict(getattr(rec, "info", None)) if rec else {}
    info["variables"] = {str(k): str(v) for k, v in form_data.variables.items()}
    await HostUsers.update_user_by_id(str(user.id), {"info": info})
    return {"variables": info["variables"]}


@router.get("/usage")
async def get_user_usage(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return {
        "totals": {"lifetime_tokens": 0, "input_tokens": 0, "output_tokens": 0},
        "heatmap": [],
        "models": [],
        "tools": [],
        "insights": {"most_used_model": None, "average_tokens_per_chat": 0},
        "period": {"start_date": 0, "end_date": 0},
    }


@router.get("/{user_id}")
async def get_user_by_id(user_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await HostUsers.get_user_by_id(user_id)
    if rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return _dump_user(rec, include_email=(getattr(user, "role", None) == "admin" or str(user.id) == user_id))


@router.get("/{user_id}/info")
async def get_user_info_by_id(user_id: str, user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    rec = await HostUsers.get_user_by_id(user_id)
    if rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return _dump_user(rec)


@router.get("/{user_id}/oauth/sessions")
async def get_user_oauth_sessions(user_id: str, user: Any = Depends(get_admin_user)) -> list[dict[str, Any]]:
    sessions = await HostOAuthSessions.get_sessions_by_user_id(user_id)
    return [{"id": s.id, "provider": s.provider, "expires_at": s.expires_at} for s in (sessions or [])]


_FALLBACK_AVATAR_PNG: bytes | None = None


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _build_fallback_avatar_png() -> bytes:
    """Génère un PNG 32x32 RGBA valide (cercle neutre indigo) mis en cache en mémoire."""
    global _FALLBACK_AVATAR_PNG
    if _FALLBACK_AVATAR_PNG is not None:
        return _FALLBACK_AVATAR_PNG
    size = 32
    center = (size - 1) / 2.0
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            dist = ((x - center) ** 2 + (y - center) ** 2) ** 0.5
            if dist <= 14.0:
                rows.extend((99, 102, 241, 255))
            else:
                rows.extend((0, 0, 0, 0))
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    _FALLBACK_AVATAR_PNG = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    return _FALLBACK_AVATAR_PNG


def _decode_avatar_data_uri(url: str) -> tuple[bytes, str] | None:
    if not url.startswith("data:image/") or ";base64," not in url:
        return None
    header, b64_part = url.split(",", 1)
    mime = header[5:].split(";", 1)[0].strip().lower()
    if mime not in PROFILE_IMAGE_ALLOWED_MIME_TYPES:
        return None
    try:
        raw = base64.b64decode(b64_part, validate=True)
        return (raw, mime) if raw else None
    except Exception:
        return None


@router.get("/{user_id}/profile/image")
async def get_user_profile_image(user_id: str) -> Response:
    rec = await HostUsers.get_user_by_id(user_id)
    profile_url = str(getattr(rec, "profile_image_url", "") or "").strip() if rec is not None else ""
    decoded = _decode_avatar_data_uri(profile_url)
    if decoded is not None:
        return Response(content=decoded[0], media_type=decoded[1])

    avatar_name = GENDER_AVATAR_FILES[normalize_gender(getattr(rec, "gender", None) if rec is not None else None)]
    plugin_root = get_echo_plugin_root()
    repo_root = Path(__file__).resolve().parents[4]
    candidates = (
        env.STATIC_DIR / avatar_name,
        env.FRONTEND_BUILD_DIR / "static" / avatar_name,
        plugin_root / "echo-images" / avatar_name,
        plugin_root / "_assets" / "images" / avatar_name,
        repo_root / "_assets" / "images" / avatar_name,
        env.STATIC_DIR / "user.png",
        env.FRONTEND_BUILD_DIR / "static" / "user.png",
        env.FRONTEND_BUILD_DIR / "static" / "favicon.png",
        env.STATIC_DIR / "favicon.png",
    )
    for candidate in candidates:
        if candidate.is_file():
            return FileResponse(candidate, media_type="image/png")
    return Response(content=_build_fallback_avatar_png(), media_type="image/png")


@router.get("/{user_id}/active")
async def get_user_active(user_id: str, user: Any = Depends(get_verified_user)) -> dict[str, bool]:
    return {"active": bool(await HostUsers.is_user_active(user_id))}


@router.post("/{user_id}/sessions/revoke")
async def post_revoke_user_sessions(user_id: str, user: Any = Depends(get_admin_user)) -> bool:
    return bool(await HostAuths.revoke_sessions_by_user_id(user_id))


@router.post("/{user_id}/api_key/rotate")
async def post_rotate_api_key(user_id: str, user: Any = Depends(get_admin_user)) -> dict[str, str]:
    return await rotate_user_api_key(user_id)


@router.delete("/{user_id}/api_key")
async def delete_user_api_key(user_id: str, user: Any = Depends(get_admin_user)) -> bool:
    return bool(await HostApiKeys.delete_user_api_key_by_id(user_id))


@router.post("/{user_id}/update")
async def post_update_user(
    user_id: str,
    form_data: UserUpdateForm,
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    target = await HostUsers.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    updates = {k: v for k, v in form_data.model_dump(exclude_none=True).items() if k not in ("password", "email")}
    if form_data.email:
        await HostAuths.update_email_by_id(user_id, form_data.email.strip().lower())
        updates["email"] = form_data.email.strip().lower()
    if form_data.password:
        await HostAuths.update_user_password_by_id(user_id, get_password_hash(form_data.password))
    updated = await HostUsers.update_user_by_id(user_id, updates) or target
    return _dump_user(updated)


@router.delete("/{user_id}")
async def delete_user(user_id: str, user: Any = Depends(get_admin_user)) -> bool:
    return await delete_user_with_task_stop(user_id, user)


@router.get("/{user_id}/groups")
async def get_user_groups_by_id(user_id: str, user: Any = Depends(get_admin_user)) -> list[Any]:
    return []


@router.get("/{user_id}/preview")
async def get_user_preview(user_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await HostUsers.get_user_by_id(user_id)
    if rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return _dump_user(rec, include_email=False)
