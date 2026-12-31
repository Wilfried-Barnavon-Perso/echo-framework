# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Configs Router (/api/v1/configs)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Routes actives de configuration (import/export, namespace, visibility, connections, models, suggestions, banners) (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur configs.py (routes actives uniquement, sans tool_servers/terminal_servers/code_execution/subagents).

from __future__ import annotations

from typing import Any

from echo_host_store import HostConfig
from fastapi import APIRouter, Depends, Request

from echo_server.auth import get_admin_user, get_verified_user
from echo_server.config import get_runtime_config, update_runtime_config

router = APIRouter()


@router.post("/import")
async def import_config(request: Request, form_data: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    raw = form_data.get("config") if isinstance(form_data.get("config"), dict) else form_data
    await update_runtime_config(raw, app=request.app)
    return await HostConfig.get_all()


@router.get("/export")
async def export_config(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    return await HostConfig.get_all()


@router.get("/namespace/{namespace}")
async def get_config_namespace(namespace: str, user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    return await HostConfig.get_namespace(namespace)


@router.post("/interface/visibility")
async def set_interface_visibility(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    _ = user
    vis = form_data.get("visibility") if isinstance(form_data.get("visibility"), dict) else form_data
    await update_runtime_config({"interface.visibility": vis}, app=request.app)
    return {"visibility": vis}


@router.get("/connections")
async def get_connections_config(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    return {
        "ENABLE_DIRECT_CONNECTIONS": bool(await get_runtime_config("connections.direct.enable", False)),
        "ENABLE_BASE_MODELS_CACHE": bool(await get_runtime_config("models.base_models_cache", False)),
    }


@router.post("/connections")
async def set_connections_config(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    _ = user
    updates: dict[str, Any] = {}
    if "ENABLE_DIRECT_CONNECTIONS" in form_data:
        updates["connections.direct.enable"] = bool(form_data["ENABLE_DIRECT_CONNECTIONS"])
    if "ENABLE_BASE_MODELS_CACHE" in form_data:
        updates["models.base_models_cache"] = bool(form_data["ENABLE_BASE_MODELS_CACHE"])
    if updates:
        await update_runtime_config(updates, app=request.app)
    return await get_connections_config(user)


@router.get("/models/defaults")
async def get_models_defaults(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    _ = user
    return {
        "DEFAULT_MODELS": await get_runtime_config("ui.default_models", None),
        "DEFAULT_PINNED_MODELS": await get_runtime_config("ui.default_pinned_models", None),
    }


@router.get("/models")
async def get_models_config(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    return {
        "DEFAULT_MODELS": await get_runtime_config("ui.default_models", None),
        "DEFAULT_PINNED_MODELS": await get_runtime_config("ui.default_pinned_models", None),
        "MODEL_ORDER_LIST": await get_runtime_config("ui.model_order_list", []),
    }


@router.post("/models")
async def set_models_config(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    _ = user
    mapping = {
        "DEFAULT_MODELS": "ui.default_models",
        "DEFAULT_PINNED_MODELS": "ui.default_pinned_models",
        "MODEL_ORDER_LIST": "ui.model_order_list",
    }
    updates = {cfg_k: form_data[key] for key, cfg_k in mapping.items() if key in form_data}
    if updates:
        await update_runtime_config(updates, app=request.app)
    return await get_models_config(user)


@router.post("/suggestions")
async def set_prompt_suggestions(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    _ = user
    suggestions = form_data.get("suggestions") if isinstance(form_data.get("suggestions"), list) else []
    await update_runtime_config({"webui.prompt_suggestions": suggestions}, app=request.app)
    return {"suggestions": suggestions}


@router.get("/banners")
async def get_banners(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    _ = user
    banners = await get_runtime_config("webui.banners", [])
    return list(banners) if isinstance(banners, list) else []


@router.post("/banners")
async def set_banners(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> list[dict[str, Any]]:
    _ = user
    banners = form_data.get("banners") if isinstance(form_data.get("banners"), list) else []
    await update_runtime_config({"webui.banners": banners}, app=request.app)
    return banners
