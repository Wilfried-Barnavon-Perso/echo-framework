# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Models Registry Service
author: Wilfried BARNAVON
version: 7.0.0.1
description: Résolution souveraine de app.state.MODELS depuis HostModels et HostFunctions (Étage 2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du registre modèles léger pour HostRuntime et app.state.MODELS.

from __future__ import annotations

import logging
from typing import Any

from echo_host_store import HostFunctions, HostModels

log = logging.getLogger(__name__)

__all__ = ["get_all_base_models", "get_all_models", "unload_model"]


def _record_to_model_entry(rec: Any, *, owned_by: str = "echo") -> dict[str, Any]:
    meta = getattr(rec, "meta", None)
    meta_dict = meta if isinstance(meta, dict) else (meta.model_dump() if hasattr(meta, "model_dump") else {})
    params = getattr(rec, "params", None)
    params_dict = params if isinstance(params, dict) else (params.model_dump() if hasattr(params, "model_dump") else {})
    model_id = str(getattr(rec, "id", "") or "")
    return {
        "id": model_id,
        "name": str(getattr(rec, "name", "") or model_id),
        "object": "model",
        "owned_by": owned_by,
        "info": {
            "id": model_id,
            "name": str(getattr(rec, "name", "") or model_id),
            "base_model_id": getattr(rec, "base_model_id", None),
            "meta": meta_dict,
            "params": params_dict,
            "is_active": bool(getattr(rec, "is_active", True)),
        },
        "meta": meta_dict,
        "is_active": bool(getattr(rec, "is_active", True)),
    }


async def get_all_base_models(request: Any, user: Any = None) -> list[dict[str, Any]]:
    """Retourne les modèles pipes actifs déclarés dans HostFunctions."""
    try:
        pipes = await HostFunctions.get_functions_by_type("pipe", active_only=True)
    except Exception as exc:
        log.debug("[ECHO-MODELS] Lecture pipes ignorée: %s", exc)
        return []
    items: list[dict[str, Any]] = []
    for pipe in pipes or []:
        if not getattr(pipe, "id", None):
            continue
        items.append(
            {
                "id": str(pipe.id),
                "name": str(getattr(pipe, "name", None) or pipe.id),
                "object": "model",
                "owned_by": "pipe",
                "pipe": {"type": "pipe"},
            }
        )
    return items


async def get_all_models(
    request: Any,
    user: Any = None,
    refresh: bool = False,
) -> list[dict[str, Any]]:
    """Assemble et met en cache app.state.MODELS depuis HostFunctions et HostModels."""
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    if not refresh and state is not None:
        cached = getattr(state, "MODELS", None)
        if isinstance(cached, dict) and cached:
            return list(cached.values())

    registry: dict[str, dict[str, Any]] = {}
    for base in await get_all_base_models(request, user=user):
        registry[base["id"]] = base

    try:
        uid = str(user.id) if (user is not None and getattr(user, "role", None) != "admin" and getattr(user, "id", None)) else None
        records = await HostModels.get_models(user_id=uid, permission="read")
    except Exception as exc:
        log.debug("[ECHO-MODELS] Lecture HostModels ignorée: %s", exc)
        records = []

    for rec in records or []:
        if not getattr(rec, "is_active", True):
            continue
        entry = _record_to_model_entry(rec)
        if entry["id"]:
            registry[entry["id"]] = entry

    if state is not None:
        state.MODELS = registry
    return list(registry.values())


async def unload_model(request: Any, model_id: str) -> dict[str, Any]:
    """Retire un modèle du cache runtime app.state.MODELS."""
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    removed = False
    if state is not None and isinstance(getattr(state, "MODELS", None), dict):
        removed = state.MODELS.pop(model_id, None) is not None
    return {"status": True, "model_id": model_id, "unloaded": removed}
