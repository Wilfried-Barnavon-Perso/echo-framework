# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Notifications Router (/api/v1/notifications)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 6 routes actives /inbox* avec pagination par curseur "{created_at_ns}:{uuid}" (zéro /events ni /targets*) (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur notifications.py (6 routes actives /inbox*).

from __future__ import annotations

from typing import Any
from uuid import UUID

from echo_host_store import HostNotifications
from fastapi import APIRouter, Depends, HTTPException, Query, status

from echo_server.auth import get_verified_user
from echo_server.constants import ERROR_MESSAGES

router = APIRouter()


def _validate_cursor(cursor: str | None) -> str | None:
    if not cursor:
        return None
    try:
        ts_str, id_str = cursor.split(":", 1)
        ts = int(ts_str)
        UUID(id_str)
        if not (0 <= ts <= 2**63 - 1):
            raise ValueError("out of range")
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid inbox cursor",
        ) from exc
    return cursor


@router.get("/inbox")
async def get_inbox(
    cursor: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=20, ge=1, le=50),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    validated = _validate_cursor(cursor)
    try:
        return await HostNotifications.list_inbox(
            str(user.id),
            user_role=str(getattr(user, "role", "user")),
            cursor=validated,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/inbox/count")
async def get_inbox_count(user: Any = Depends(get_verified_user)) -> dict[str, int]:
    count = await HostNotifications.count_unseen(
        str(user.id),
        user_role=str(getattr(user, "role", "user")),
    )
    return {"count": int(count)}


@router.post("/inbox/open")
async def open_inbox(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await HostNotifications.open_inbox(
        str(user.id),
        user_role=str(getattr(user, "role", "user")),
    )


@router.patch("/inbox/{id}")
async def mark_inbox_notification_read(
    id: str,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    updated = await HostNotifications.mark_read(
        id,
        str(user.id),
        user_role=str(getattr(user, "role", "user")),
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return updated


@router.delete("/inbox/{id}")
async def delete_inbox_notification(
    id: str,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    deleted = await HostNotifications.delete_notification(
        id,
        str(user.id),
        user_role=str(getattr(user, "role", "user")),
    )
    if deleted is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return deleted


@router.delete("/inbox")
async def clear_inbox(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await HostNotifications.clear_inbox(
        str(user.id),
        user_role=str(getattr(user, "role", "user")),
    )
