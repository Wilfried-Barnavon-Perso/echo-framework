# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Automations Router (/api/v1/automations)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 9 routes REST minces pour la gestion et l'exécution des automatisations planifiées (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur automations.py (9 routes).

from __future__ import annotations

import asyncio
from typing import Any

from echo_host_store import HostAutomationRuns, HostAutomations
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from echo_server.auth import get_verified_user
from echo_server.chats_service import dump_record
from echo_server.constants import ERROR_MESSAGES
from echo_server.echo.runtime import ensure_echo_sys_path

router = APIRouter()


async def _require_automation(automation_id: str, user: Any) -> Any:
    rec = await HostAutomations.get_by_id(automation_id)
    if rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    if getattr(user, "role", None) != "admin" and str(getattr(rec, "user_id", "")) != str(user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return rec


async def _compute_next_run_ns(form_data: dict[str, Any]) -> int:
    schedule = form_data.get("schedule") or form_data.get("rrule") or ""
    tz = form_data.get("timezone") or form_data.get("tz")
    if not isinstance(schedule, str) or not schedule.strip():
        return 0
    ensure_echo_sys_path()
    from echo_scheduler import next_run_ns, validate_rrule

    try:
        await validate_rrule(schedule.strip(), tz=tz)
        return int(await next_run_ns(schedule.strip(), tz=tz) or 0)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid schedule: {exc}") from exc


@router.get("/list")
async def list_automations(
    query: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    res = await HostAutomations.search_automations(str(user.id), query=query, skip=(page - 1) * limit, limit=limit)
    data = dump_record(res)
    items = [dump_record(it) for it in (data.get("items") or [])]
    return {"items": items, "total": int(data.get("total", len(items)))}


@router.post("/create")
async def create_automation(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    next_run_at = await _compute_next_run_ns(form_data)
    created = await HostAutomations.insert(str(user.id), form_data, next_run_at)
    return dump_record(created)


@router.get("/{id}")
async def get_automation_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return dump_record(await _require_automation(id, user))


@router.post("/{id}/update")
async def update_automation_by_id(
    id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    rec = await _require_automation(id, user)
    next_run_at = await _compute_next_run_ns(form_data) if ("schedule" in form_data or "rrule" in form_data) else None
    updated = await HostAutomations.update_by_id(id, form_data, next_run_at=next_run_at)
    return dump_record(updated or rec)


@router.post("/{id}/toggle")
async def toggle_automation_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await _require_automation(id, user)
    next_run_at: int | None = None
    if not bool(getattr(rec, "enabled", False)):
        next_run_at = await _compute_next_run_ns(dump_record(rec))
    updated = await HostAutomations.toggle(id, next_run_at=next_run_at)
    return dump_record(updated or rec)


@router.post("/{id}/run")
async def run_automation_now(id: str, request: Request, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    rec = await _require_automation(id, user)
    ensure_echo_sys_path()
    from echo_scheduler import execute_automation

    asyncio.create_task(execute_automation(request.app, rec))
    return {"ok": True, "automation_id": id, "status": "queued"}


@router.delete("/{id}/delete")
async def delete_automation_by_id(id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_automation(id, user)
    await HostAutomationRuns.delete_by_automation(id)
    deleted = await HostAutomations.delete(id)
    return {"ok": deleted}


@router.get("/{id}/runs")
async def list_automation_runs(
    id: str,
    skip: int = 0,
    limit: int = Query(default=50, ge=1, le=200),
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    await _require_automation(id, user)
    rows = await HostAutomationRuns.get_by_automation(id, skip=skip, limit=limit)
    return [dump_record(r) for r in rows]


@router.get("/{id}/runs/{run_id}")
async def get_automation_run_by_id(id: str, run_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_automation(id, user)
    rows = await HostAutomationRuns.get_by_automation(id, skip=0, limit=200)
    for row in rows:
        if str(getattr(row, "id", "")) == run_id:
            return dump_record(row)
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
