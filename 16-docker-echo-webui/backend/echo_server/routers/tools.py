# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Tools Router (/api/v1/tools)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 23 routes REST minces pour les outils, specs, MCP Apps RPC, valves, historique et validation d'avatar (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur tools.py (23 routes, httpx RPC, verify_profile_image_url, echo_tool_specs).

from __future__ import annotations

from typing import Any

from echo_host_store import HostAccessGrants, HostTools
from fastapi import APIRouter, Depends, HTTPException, Query, status

from echo_server.auth import get_admin_user, get_verified_user
from echo_server.chats_service import dump_record
from echo_server.constants import ERROR_MESSAGES
from echo_server.echo.runtime import ensure_echo_sys_path, load_echo_tool_from_disk
from echo_server.workspace_service import invoke_mcp_app_rpc, verify_profile_image_url

router = APIRouter()


async def _require_tool(tool_id: str, user: Any, permission: str = "read") -> Any:
    tool = await HostTools.get_tool_by_id(tool_id)
    if tool is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    uid = str(user.id)
    if getattr(user, "role", None) == "admin" or str(getattr(tool, "user_id", "")) == uid:
        return tool
    if await HostAccessGrants.has_access(uid, "tool", tool_id, permission):
        return tool
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)


async def _compute_tool_specs(tool_id: str, tool_rec: Any = None) -> list[dict[str, Any]]:
    loaded = await load_echo_tool_from_disk(tool_id)
    if loaded is not None:
        instance = loaded[0]
        ensure_echo_sys_path()
        from echo_tool_specs import get_tool_specs

        return get_tool_specs(instance)
    specs = getattr(tool_rec, "specs", None) if tool_rec is not None else None
    return list(specs) if isinstance(specs, list) else []


def _extract_valves_spec(instance: Any, attr_name: str) -> dict[str, Any] | None:
    cls = getattr(instance, attr_name, None)
    if cls is not None and hasattr(cls, "model_json_schema"):
        return cls.model_json_schema()
    return None


@router.get("/")
async def get_tools(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = (
        await HostTools.get_tools()
        if getattr(user, "role", None) == "admin"
        else await HostTools.get_tools_by_user_id(str(user.id), permission="read")
    )
    return [dump_record(r) for r in rows]


@router.get("/id/{id}/specs")
async def get_tool_specs_by_id(id: str, user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    tool = await _require_tool(id, user, permission="read")
    return await _compute_tool_specs(id, tool)


@router.post("/id/{id}/mcp/app/rpc")
async def mcp_app_rpc(id: str, form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return await invoke_mcp_app_rpc(id, form_data, user)


@router.get("/list")
async def get_tool_list(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    rows = await HostTools.get_tools_by_user_id(str(user.id), permission="write")
    return [dump_record(r) for r in rows]


@router.post("/id/{id}/toggle")
async def toggle_tool_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_tool(id, user, permission="write")
    updated = await HostTools.toggle_tool_by_id(id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(updated)


@router.post("/load/url")
async def load_tool_from_url(form_data: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = (form_data, user)
    raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="Remote tool loading is disabled.")


@router.get("/export")
async def export_tools(user: Any = Depends(get_admin_user)) -> list[dict[str, Any]]:
    _ = user
    rows = await HostTools.get_tools()
    return [dump_record(r) for r in rows]


@router.post("/create")
async def create_new_tool(form_data: dict[str, Any], user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    meta = form_data.get("meta") if isinstance(form_data.get("meta"), dict) else {}
    await verify_profile_image_url(meta, user)
    tool_id = str(form_data.get("id") or "")
    specs = form_data.get("specs") if isinstance(form_data.get("specs"), list) else await _compute_tool_specs(tool_id)
    created = await HostTools.insert_new_tool(str(user.id), form_data, specs)
    if created is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unable to create tool.")
    return dump_record(created)


@router.get("/id/{id}")
async def get_tool_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    tool = await _require_tool(id, user, permission="read")
    data = dump_record(tool)
    data["write_access"] = (
        getattr(user, "role", None) == "admin"
        or str(getattr(tool, "user_id", "")) == str(user.id)
        or await HostAccessGrants.has_access(str(user.id), "tool", id, "write")
    )
    return data


@router.post("/id/{id}/update")
async def update_tool_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    tool = await _require_tool(id, user, permission="write")
    new_meta = form_data.get("meta") if isinstance(form_data.get("meta"), dict) else None
    if new_meta is not None:
        await verify_profile_image_url(new_meta, user, previous=getattr(tool, "meta", None))
    updated = await HostTools.update_tool_by_id(id, form_data, user_id=str(user.id))
    return dump_record(updated or tool)


@router.post("/id/{id}/access/update")
async def update_tool_access_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    tool = await _require_tool(id, user, permission="write")
    if getattr(user, "role", None) != "admin" and str(getattr(tool, "user_id", "")) != str(user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    grants = form_data.get("access_grants") if isinstance(form_data.get("access_grants"), list) else []
    await HostAccessGrants.set_access_grants("tool", id, grants)
    return dump_record(await HostTools.get_tool_by_id(id) or tool)


@router.delete("/id/{id}/delete")
async def delete_tool_by_id(id: str, user: Any = Depends(get_verified_user)) -> bool:
    await _require_tool(id, user, permission="write")
    await HostAccessGrants.revoke_all_access("tool", id)
    return await HostTools.delete_tool_by_id(id)


@router.get("/id/{id}/valves")
async def get_tool_valves_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    await _require_tool(id, user, permission="write")
    return await HostTools.get_tool_valves_by_id(id)


@router.get("/id/{id}/valves/spec")
async def get_tool_valves_spec_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    await _require_tool(id, user, permission="write")
    loaded = await load_echo_tool_from_disk(id)
    return _extract_valves_spec(loaded[0], "Valves") if loaded is not None else None


@router.post("/id/{id}/valves/update")
async def update_tool_valves_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any] | None:
    await _require_tool(id, user, permission="write")
    return await HostTools.update_tool_valves_by_id(id, form_data)


@router.get("/id/{id}/valves/user")
async def get_tool_user_valves_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_tool(id, user, permission="read")
    return await HostTools.get_user_valves_by_id_and_user_id(id, str(user.id))


@router.get("/id/{id}/valves/user/spec")
async def get_tool_user_valves_spec_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any] | None:
    await _require_tool(id, user, permission="read")
    loaded = await load_echo_tool_from_disk(id)
    return _extract_valves_spec(loaded[0], "UserValves") if loaded is not None else None


@router.post("/id/{id}/valves/user/update")
async def update_tool_user_valves_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_tool(id, user, permission="read")
    return await HostTools.update_user_valves_by_id_and_user_id(id, str(user.id), form_data)


@router.get("/id/{id}/history")
async def get_tool_history(
    id: str,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    await _require_tool(id, user, permission="write")
    rows = await HostTools.get_history_by_tool_id(id, skip=(page - 1) * limit, limit=limit)
    return [dump_record(r) for r in rows]


@router.get("/id/{id}/history/diff")
async def get_tool_history_diff(
    id: str,
    from_id: str,
    to_id: str,
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_tool(id, user, permission="write")
    before = await HostTools.get_history_entry_by_id(id, from_id)
    after = await HostTools.get_history_entry_by_id(id, to_id)
    if before is None or after is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return HostTools.diff_history_entries(dump_record(before), dump_record(after))


@router.get("/id/{id}/history/{history_id}")
async def get_tool_history_entry(id: str, history_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_tool(id, user, permission="write")
    entry = await HostTools.get_history_entry_by_id(id, history_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(entry)


@router.delete("/id/{id}/history/{history_id}")
async def delete_tool_history_entry(id: str, history_id: str, user: Any = Depends(get_verified_user)) -> bool:
    await _require_tool(id, user, permission="write")
    return await HostTools.delete_history_entry(id, history_id)


@router.post("/id/{id}/update/version")
async def update_tool_version(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    await _require_tool(id, user, permission="write")
    entry = await HostTools.get_history_entry_by_id(id, str(form_data.get("version_id") or ""))
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    snap = getattr(entry, "snapshot", None) or {}
    updated = await HostTools.update_tool_by_id(id, dict(snap), user_id=str(user.id))
    return dump_record(updated)
