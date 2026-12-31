# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Tasks Router (/api/v1/tasks)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 10 routes REST minces de configuration et complétions Fast-Track déléguées à echo_turn_engine (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur tasks.py (10 routes).

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from echo_server.auth import get_admin_user, get_verified_user
from echo_server.config import get_runtime_config, update_runtime_config
from echo_server.workspace_service import run_fast_track_completion

router = APIRouter()

_TASK_CONFIG_MAP: dict[str, str] = {
    "TASK_MODEL": "task.model.default",
    "TASK_MODEL_EXTERNAL": "task.model.external",
    "TASK_MODEL_PARAMS": "task.model.params",
    "ENABLE_TITLE_GENERATION": "task.title.enable",
    "TITLE_GENERATION_PROMPT_TEMPLATE": "task.title.prompt_template",
    "ENABLE_TAGS_GENERATION": "task.tags.enable",
    "TAGS_GENERATION_PROMPT_TEMPLATE": "task.tags.prompt_template",
    "ENABLE_FOLLOW_UP_GENERATION": "task.follow_up.enable",
    "FOLLOW_UP_GENERATION_PROMPT_TEMPLATE": "task.follow_up.prompt_template",
    "IMAGE_PROMPT_GENERATION_PROMPT_TEMPLATE": "task.image.prompt_template",
    "ENABLE_AUTOCOMPLETE_GENERATION": "task.autocomplete.enable",
    "AUTOCOMPLETE_GENERATION_PROMPT_TEMPLATE": "task.autocomplete.prompt_template",
    "ENABLE_SEARCH_QUERY_GENERATION": "task.query.search.enable",
    "ENABLE_RETRIEVAL_QUERY_GENERATION": "task.query.retrieval.enable",
    "QUERY_GENERATION_PROMPT_TEMPLATE": "task.query.prompt_template",
}


async def _read_task_config() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for public_key, cfg_key in _TASK_CONFIG_MAP.items():
        fallback: Any = True if public_key.startswith("ENABLE_") else ""
        if public_key == "TASK_MODEL_PARAMS":
            fallback = {}
        out[public_key] = await get_runtime_config(cfg_key, fallback)
    return out


@router.get("/config")
async def get_task_config(user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    _ = user
    return await _read_task_config()


@router.post("/config/update")
async def update_task_config(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    _ = user
    updates = {cfg_k: form_data[pub_k] for pub_k, cfg_k in _TASK_CONFIG_MAP.items() if pub_k in form_data}
    if updates:
        await update_runtime_config(updates, app=request.app)
    return await _read_task_config()


@router.post("/title/completions")
async def generate_title(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("title", form_data, user, request)


@router.post("/follow_up/completions")
async def generate_follow_ups(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("follow_up", form_data, user, request)


@router.post("/tags/completions")
async def generate_tags(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("tags", form_data, user, request)


@router.post("/image_prompt/completions")
async def generate_image_prompt(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("image_prompt", form_data, user, request)


@router.post("/queries/completions")
async def generate_queries(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("queries", form_data, user, request)


@router.post("/auto/completions")
async def generate_autocomplete(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("auto", form_data, user, request)


@router.post("/emoji/completions")
async def generate_emoji(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("emoji", form_data, user, request)


@router.post("/moa/completions")
async def generate_moa(request: Request, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await run_fast_track_completion("moa", form_data, user, request)
