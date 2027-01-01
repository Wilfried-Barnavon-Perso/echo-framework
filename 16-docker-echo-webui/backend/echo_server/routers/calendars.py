# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Calendars Router (/api/v1/calendar)
author: Wilfried BARNAVON
version: 7.0.0.2
description: 14 routes REST minces calendriers, événements RRULE, recherche, RSVP et ACL (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-15 (fix(v7-smoke)) — Corrige l'ordre des arguments HostCalendarEvents.get_events_by_range.
# 7.0.0.1: Lot V7-10 — Création du routeur calendars.py (14 routes).

from __future__ import annotations

from typing import Any

from echo_host_store import (
    HostAccessGrants,
    HostCalendarEventAttendees,
    HostCalendarEvents,
    HostCalendars,
)
from fastapi import APIRouter, Depends, HTTPException, Query, status

from echo_server.auth import get_verified_user
from echo_server.chats_service import dump_record
from echo_server.constants import ERROR_MESSAGES
from echo_server.echo.runtime import ensure_echo_sys_path

router = APIRouter()


async def _require_calendar(calendar_id: str, user: Any, permission: str = "read") -> Any:
    cal = await HostCalendars.get_calendar_by_id(calendar_id)
    if cal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    uid = str(user.id)
    if getattr(user, "role", None) == "admin" or str(getattr(cal, "user_id", "")) == uid:
        return cal
    if await HostAccessGrants.has_access(uid, "calendar", calendar_id, permission):
        return cal
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)


async def _validate_event_rrule(form_data: dict[str, Any]) -> None:
    rrule = form_data.get("rrule") or form_data.get("recurrence")
    if not isinstance(rrule, str) or not rrule.strip():
        return
    ensure_echo_sys_path()
    from echo_scheduler import validate_rrule

    try:
        await validate_rrule(rrule.strip(), tz=form_data.get("timezone"))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid RRULE: {exc}") from exc


@router.get("/")
async def list_calendars(user: Any = Depends(get_verified_user)) -> list[dict[str, Any]]:
    await HostCalendars.get_or_create_defaults(str(user.id))
    rows = await HostCalendars.get_calendars_by_user(str(user.id))
    return [dump_record(r) for r in rows]


@router.post("/create")
async def create_calendar(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    created = await HostCalendars.insert_new_calendar(str(user.id), form_data)
    if created is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unable to create calendar.")
    return dump_record(created)


@router.get("/events")
async def list_calendar_events(
    start: int = Query(default=0),
    end: int = Query(default=0),
    calendar_ids: list[str] | None = Query(default=None),
    user: Any = Depends(get_verified_user),
) -> list[dict[str, Any]]:
    cals = await HostCalendars.get_calendars_by_user(str(user.id))
    allowed_ids = calendar_ids or [str(c.id) for c in cals]
    rows = await HostCalendarEvents.get_events_by_range(
        str(user.id), start, end, calendar_ids=allowed_ids
    )
    ensure_echo_sys_path()
    from echo_scheduler import expand_recurring_event

    expanded: list[dict[str, Any]] = []
    for row in rows:
        data = dump_record(row)
        if data.get("rrule") and end > start:
            expanded.extend(expand_recurring_event(data, start, end))
        else:
            expanded.append(data)
    return expanded


@router.post("/events/create")
async def create_calendar_event(form_data: dict[str, Any], user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    cal_id = str(form_data.get("calendar_id") or "")
    if cal_id:
        await _require_calendar(cal_id, user, permission="write")
    await _validate_event_rrule(form_data)
    created = await HostCalendarEvents.insert_new_event(str(user.id), form_data)
    if created is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unable to create event.")
    attendees = form_data.get("attendees")
    if isinstance(attendees, list):
        await HostCalendarEventAttendees.set_attendees(str(created.id), attendees)
    return dump_record(created)


@router.get("/events/search")
async def search_calendar_events(
    query: str | None = None,
    skip: int = 0,
    limit: int = Query(default=30, ge=1, le=200),
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    res = await HostCalendarEvents.search_events(str(user.id), query=query, skip=skip, limit=limit)
    items = [dump_record(it) for it in (res.get("items") or [])]
    return {"items": items, "total": int(res.get("total", len(items)))}


@router.get("/events/{event_id}")
async def get_calendar_event(event_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    ev = await HostCalendarEvents.get_event_by_id(event_id)
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    await _require_calendar(str(getattr(ev, "calendar_id", "")), user, permission="read")
    data = dump_record(ev)
    data["attendees"] = [dump_record(a) for a in await HostCalendarEventAttendees.get_attendees_by_event(event_id)]
    return data


@router.post("/events/{event_id}/update")
async def update_calendar_event(
    event_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    ev = await HostCalendarEvents.get_event_by_id(event_id)
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    await _require_calendar(str(getattr(ev, "calendar_id", "")), user, permission="write")
    await _validate_event_rrule(form_data)
    updated = await HostCalendarEvents.update_event_by_id(event_id, form_data)
    if isinstance(form_data.get("attendees"), list):
        await HostCalendarEventAttendees.set_attendees(event_id, form_data["attendees"])
    return dump_record(updated or ev)


@router.delete("/events/{event_id}/delete")
async def delete_calendar_event(event_id: str, user: Any = Depends(get_verified_user)) -> dict[str, bool]:
    ev = await HostCalendarEvents.get_event_by_id(event_id)
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    await _require_calendar(str(getattr(ev, "calendar_id", "")), user, permission="write")
    return {"ok": await HostCalendarEvents.delete_event_by_id(event_id)}


@router.post("/events/{event_id}/rsvp")
async def update_event_rsvp(
    event_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    rsvp_status = str(form_data.get("status") or "accepted")
    updated = await HostCalendarEventAttendees.update_rsvp(event_id, str(user.id), rsvp_status)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(updated)


@router.get("/{calendar_id}")
async def get_calendar_by_id(calendar_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    return dump_record(await _require_calendar(calendar_id, user, permission="read"))


@router.post("/{calendar_id}/update")
async def update_calendar_by_id(
    calendar_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    cal = await _require_calendar(calendar_id, user, permission="write")
    updated = await HostCalendars.update_calendar_by_id(calendar_id, form_data)
    return dump_record(updated or cal)


@router.post("/{calendar_id}/access/update")
async def update_calendar_access(
    calendar_id: str,
    form_data: dict[str, Any],
    user: Any = Depends(get_verified_user),
) -> dict[str, Any]:
    cal = await _require_calendar(calendar_id, user, permission="write")
    if getattr(user, "role", None) != "admin" and str(getattr(cal, "user_id", "")) != str(user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    grants = form_data.get("access_grants") if isinstance(form_data.get("access_grants"), list) else []
    await HostAccessGrants.set_access_grants("calendar", calendar_id, grants)
    return dump_record(await HostCalendars.get_calendar_by_id(calendar_id) or cal)


@router.delete("/{calendar_id}/delete")
async def delete_calendar_by_id(calendar_id: str, user: Any = Depends(get_verified_user)) -> dict[str, bool]:
    await _require_calendar(calendar_id, user, permission="write")
    await HostAccessGrants.revoke_all_access("calendar", calendar_id)
    return {"ok": await HostCalendars.delete_calendar_by_id(calendar_id)}


@router.post("/{calendar_id}/default")
async def set_default_calendar(calendar_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
    await _require_calendar(calendar_id, user, permission="write")
    updated = await HostCalendars.set_default_calendar(str(user.id), calendar_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(updated)
