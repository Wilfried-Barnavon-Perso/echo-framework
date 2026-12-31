# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Search Router (/api/v1/search)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Route mince de recherche globale workspace déléguée à HostChats.search_workspace (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur search.py (1 route GET /).

from __future__ import annotations

from typing import Any

from echo_host_store import HostChats
from fastapi import APIRouter, Depends, Query

from echo_server.auth import get_verified_user

router = APIRouter()


@router.get("/")
async def search_workspace(
    query: str = "",
    sharing: str = "all",
    scope: str = "",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=100),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    return await HostChats.search_workspace(
        str(user.id),
        query=query,
        sharing=sharing,
        scope=scope,
        page=page,
        page_size=page_size,
    )
