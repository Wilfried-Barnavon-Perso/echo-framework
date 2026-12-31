# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Functions Router (/api/v1/functions)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 22 routes REST exactes : 10 lectures/valves actives + 7 mutations HTTP 403 lecture seule + 5 historiques HTTP 403 (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur functions.py (22 routes exactes avec verrous i18n LOCKED_403_ROUTES).

from __future__ import annotations

from typing import Any

from echo_host_store import HostFunctions
from echo_i18n import resolve_request_lang, t
from fastapi import APIRouter, Depends, HTTPException, Request, status

from echo_server.auth import get_admin_user, get_verified_user
from echo_server.chats_service import dump_record
from echo_server.constants import ERROR_MESSAGES, LOCKED_403_ROUTES
from echo_server.echo.runtime import load_echo_function_from_disk

router = APIRouter()


def _raise_functions_readonly(request: Request | None = None) -> None:
    lang = resolve_request_lang(request) if request is not None else "fr"
    key = LOCKED_403_ROUTES.functions_readonly_i18n_key
    msg = t(key, lang)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=msg if msg != key else "Functions are read-only on this instance.",
    )


def _raise_function_history_disabled(request: Request | None = None) -> None:
    lang = resolve_request_lang(request) if request is not None else "fr"
    key = LOCKED_403_ROUTES.function_history_i18n_key
    msg = t(key, lang)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=msg if msg != key else "Function history is disabled.",
    )


def _extract_valves_spec(instance: Any, attr_name: str) -> dict[str, Any] | None:
    cls = getattr(instance, attr_name, None)
    if cls is not None and hasattr(cls, "model_json_schema"):
        return cls.model_json_schema()
    return None


@router.get("/")
async def get_functions(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    _ = user
    return [dump_record(f) for f in await HostFunctions.get_functions()]


@router.get("/list")
async def get_function_list(user: Any = Depends(get_admin_user)) -> list[dict[str, Any]]:
    _ = user
    return [dump_record(f) for f in await HostFunctions.get_function_list()]


@router.get("/export")
async def export_functions(
    include_valves: bool = False,
    user: Any = Depends(get_admin_user),
) -> list[dict[str, Any]]:
    _ = user
    return [dump_record(f) for f in await HostFunctions.get_functions(include_valves=include_valves)]


@router.post("/load/url")
async def load_function_from_url(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = user
    _raise_functions_readonly(request)


@router.post("/sync")
async def sync_functions(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = user
    _raise_functions_readonly(request)


@router.post("/create")
async def create_new_function(request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = user
    _raise_functions_readonly(request)


@router.get("/id/{id}")
async def get_function_by_id(id: str, user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    func = await HostFunctions.get_function_by_id(id)
    if func is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(func)


@router.post("/id/{id}/toggle")
async def toggle_function_by_id(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_functions_readonly(request)


@router.post("/id/{id}/toggle/global")
async def toggle_global_by_id(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_functions_readonly(request)


@router.post("/id/{id}/update")
async def update_function_by_id(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_functions_readonly(request)


@router.delete("/id/{id}/delete")
async def delete_function_by_id(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_functions_readonly(request)


@router.get("/id/{id}/valves")
async def get_function_valves_by_id(id: str, user: Any = Depends(get_admin_user)) -> dict[str, Any] | None:
    _ = user
    return await HostFunctions.get_function_valves_by_id(id)


@router.get("/id/{id}/valves/spec")
async def get_function_valves_spec_by_id(id: str, user: Any = Depends(get_admin_user)) -> dict[str, Any] | None:
    _ = user
    loaded = await load_echo_function_from_disk(id)
    return _extract_valves_spec(loaded[0], "Valves") if loaded is not None else None


@router.post("/id/{id}/valves/update")
async def update_function_valves_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any] | None:
    _ = user
    return await HostFunctions.update_function_valves_by_id(id, form_data)


@router.get("/id/{id}/valves/user")
async def get_function_user_valves_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await HostFunctions.get_user_valves_by_id_and_user_id(id, str(user.id))


@router.get("/id/{id}/valves/user/spec")
async def get_function_user_valves_spec_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    _ = user
    loaded = await load_echo_function_from_disk(id)
    return _extract_valves_spec(loaded[0], "UserValves") if loaded is not None else None


@router.post("/id/{id}/valves/user/update")
async def update_function_user_valves_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    return await HostFunctions.update_user_valves_by_id_and_user_id(id, str(user.id), form_data)


@router.get("/id/{id}/history")
async def get_function_history(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_function_history_disabled(request)


@router.get("/id/{id}/history/diff")
async def get_function_history_diff(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_function_history_disabled(request)


@router.get("/id/{id}/history/{history_id}")
async def get_function_history_entry(
    id: str,
    history_id: str,
    request: Request,
    user: Any = Depends(get_admin_user),
) -> None:
    _ = (id, history_id, user)
    _raise_function_history_disabled(request)


@router.delete("/id/{id}/history/{history_id}")
async def delete_function_history_entry(
    id: str,
    history_id: str,
    request: Request,
    user: Any = Depends(get_admin_user),
) -> None:
    _ = (id, history_id, user)
    _raise_function_history_disabled(request)


@router.post("/id/{id}/update/version")
async def update_function_version(id: str, request: Request, user: Any = Depends(get_admin_user)) -> None:
    _ = (id, user)
    _raise_function_history_disabled(request)
