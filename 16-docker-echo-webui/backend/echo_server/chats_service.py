# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Chats & Folders Domain Service
author: Wilfried BARNAVON
version: 7.0.0.2
description: Logique métier chats/dossiers (vue bornée 1 MiB, filtre params, arrêt tâches, clone/fork bus, garde canal, ACL dossiers) (Étage 2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-16 — Garde HTTP 400 clone_or_fork_chat sur canal/partenaire (echo.be.owui.channel_clone_disabled).
# 7.0.0.1: Lot V7-10 — Création du service domaine chats_service.py sans SQL brut ni APIRouter.

from __future__ import annotations

import copy
import time
import uuid
from typing import Any

from echo_host_store import (
    HostAccessGrants,
    HostChats,
    HostChatViews,
    HostFolders,
    HostSharedChats,
    is_channel_chat,
    validate_chat_view_state,
)
from fastapi import HTTPException, Request, status

from echo_server.auth import resolve_request_lang
from echo_server.constants import ERROR_MESSAGES, LOCKED_403_ROUTES
from echo_server.echo.runtime import ensure_echo_sys_path

__all__ = [
    "ALLOWED_CHAT_PARAM_KEYS",
    "CHAT_VIEW_MAX_BYTES",
    "dump_record",
    "bounded_chat_view",
    "filter_chat_params",
    "get_chat_view_for_user",
    "update_chat_view_for_user",
    "require_chat_access",
    "update_chat_fields",
    "delete_all_user_chats",
    "delete_single_chat",
    "clone_or_fork_chat",
    "verify_folder_access_update",
    "delete_folder_with_tasks",
    "resolve_pending_tool_call",
]

CHAT_VIEW_MAX_BYTES = 1024 * 1024
ALLOWED_CHAT_PARAM_KEYS: frozenset[str] = frozenset({"tool_approval_mode"})


def dump_record(rec: Any) -> dict[str, Any]:
    """Convertit un HostRecord ou objet mapping en dictionnaire sérialisable."""
    if rec is None:
        return {}
    if hasattr(rec, "model_dump"):
        return rec.model_dump()
    if isinstance(rec, dict):
        return copy.deepcopy(rec)
    return dict(vars(rec))


def _get_turn_registry() -> Any:
    ensure_echo_sys_path()
    try:
        from echo_turn_engine import get_turn_registry

        return get_turn_registry()
    except Exception:
        return None


def _get_window_manager() -> Any:
    ensure_echo_sys_path()
    try:
        from echo_window_manager import get_window_manager

        return get_window_manager()
    except Exception:
        return None


def _get_system_event_bus() -> Any:
    ensure_echo_sys_path()
    try:
        from echo_turn_engine import get_system_event_bus

        return get_system_event_bus()
    except Exception:
        return None


async def _stop_chat_tasks_safe(chat_id: str) -> None:
    registry = _get_turn_registry()
    if registry is None or not chat_id:
        return
    try:
        await registry.stop_item_tasks(chat_id)
    except Exception:
        pass


async def _cleanup_canvas_safe(user_id: str, chat_id: str | None = None) -> None:
    wm = _get_window_manager()
    if wm is None or not user_id:
        return
    try:
        if chat_id is None:
            await wm.cleanup_user_canvas(user_id)
        else:
            await wm.cleanup_chat_canvas(user_id, chat_id)
    except Exception:
        pass


async def require_chat_access(chat_id: str, user: Any, permission: str = "read") -> Any:
    """Charge un chat si l'utilisateur possède le droit demandé, sinon lève HTTP 404."""
    chat = await HostChats.get_accessible_chat_by_id(chat_id, user, permission=permission)
    if chat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return chat


async def bounded_chat_view(request: Request) -> dict[str, Any]:
    """Lit et valide un état de vue de chat plafonné strictement à 1 MiB."""
    import json

    total = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        total += len(chunk)
        if total > CHAT_VIEW_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Chat view payload exceeds 1 MiB limit.")
        chunks.append(chunk)
    try:
        payload = json.loads(b"".join(chunks).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Invalid chat view JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Invalid chat view payload.")
    raw_state = payload.get("state") if "state" in payload else payload
    if not isinstance(raw_state, dict):
        raise HTTPException(status_code=422, detail="Invalid chat view state.")
    try:
        return validate_chat_view_state(raw_state)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def get_chat_view_for_user(chat_id: str, user: Any) -> dict[str, Any]:
    """Retourne la vue privée d'un chat après vérification d'accès en lecture."""
    await require_chat_access(chat_id, user, permission="read")
    return {"state": await HostChatViews.get(str(user.id), chat_id)}


async def update_chat_view_for_user(
    chat_id: str,
    user: Any,
    state: dict[str, Any],
) -> dict[str, int]:
    """Persiste la vue privée validée d'un chat après vérification d'accès en lecture."""
    await require_chat_access(chat_id, user, permission="read")
    return await HostChatViews.upsert(str(user.id), chat_id, state)


def filter_chat_params(raw_params: dict[str, Any] | None) -> dict[str, Any]:
    """Ne conserve que les clés de paramètres de chat autorisées par ECHO."""
    if not isinstance(raw_params, dict):
        return {}
    return {k: v for k, v in raw_params.items() if k in ALLOWED_CHAT_PARAM_KEYS}


async def update_chat_fields(
    chat_id: str,
    user: Any,
    *,
    chat_patch: dict[str, Any] | None = None,
    meta_patch: dict[str, Any] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Met à jour de façon atomique les champs JSON chat/meta d'une conversation."""
    existing = await require_chat_access(chat_id, user, permission="write")
    chat_data = copy.deepcopy(getattr(existing, "chat", None) or {})
    if isinstance(chat_patch, dict):
        chat_data.update(chat_patch)
    updated = await HostChats.update_chat_by_id(
        chat_id,
        chat_data,
        title=title,
        meta=meta_patch,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    return dump_record(updated)


async def delete_all_user_chats(user: Any) -> bool:
    """Arrête les tâches actives et nettoie les canvas avant suppression de tous les chats."""
    uid = str(user.id)
    chats = await HostChats.list_projected_user_chats(uid, include_archived=True)
    for item in chats:
        cid = str(item.get("id") or "")
        if not cid:
            continue
        await _stop_chat_tasks_safe(cid)
        for child_id in await HostChats.get_internal_chat_ids_by_parent_id(cid, uid):
            await _stop_chat_tasks_safe(child_id)
    await _cleanup_canvas_safe(uid, None)
    await HostSharedChats.delete_all_by_user_id(uid)
    await HostChats.delete_chats_by_user_id(uid)
    return True


async def delete_single_chat(chat_id: str, user: Any) -> bool:
    """Supprime un chat après arrêt des tâches parent/internes et nettoyage du canvas."""
    chat = await HostChats.get_chat_by_id(chat_id)
    if chat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    owner_id = str(getattr(chat, "user_id", "") or "")
    if owner_id != str(user.id) and getattr(user, "role", None) != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await _stop_chat_tasks_safe(chat_id)
    child_ids = await HostChats.get_internal_chat_ids_by_parent_id(chat_id, owner_id)
    for child_id in child_ids:
        await _stop_chat_tasks_safe(child_id)
        await HostChats.delete_chat_by_id(child_id)
    await _cleanup_canvas_safe(owner_id, chat_id)
    await HostSharedChats.delete_by_chat_id(chat_id)
    return await HostChats.delete_chat_by_id_and_user_id(chat_id, owner_id)


def _prune_messages_up_to(
    messages_map: dict[str, Any],
    message_id: str,
) -> tuple[dict[str, Any], str | None]:
    if not message_id or message_id not in messages_map:
        return copy.deepcopy(messages_map), message_id or None
    kept: dict[str, Any] = {}
    cursor: str | None = message_id
    visited: set[str] = set()
    while cursor and cursor in messages_map and cursor not in visited:
        visited.add(cursor)
        msg = copy.deepcopy(messages_map[cursor])
        msg["childrenIds"] = [c for c in (msg.get("childrenIds") or []) if c in visited]
        kept[cursor] = msg
        parent = msg.get("parentId")
        cursor = str(parent) if parent else None
    return kept, message_id


async def clone_or_fork_chat(
    chat_id: str,
    user: Any,
    *,
    title: str | None = None,
    message_id: str | None = None,
    from_shared: bool = False,
    request: Request | None = None,
) -> dict[str, Any]:
    """Clone ou fork un chat accessible et publie l'événement chat.cloned sur le bus."""
    if from_shared:
        shared = await HostSharedChats.get_by_id(chat_id)
        if shared is None:
            source = await require_chat_access(chat_id, user, permission="read")
        else:
            source = await HostChats.get_chat_by_id(str(getattr(shared, "chat_id", "")))
            if source is None:
                raise HTTPException(status_code=404, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    else:
        source = await require_chat_access(chat_id, user, permission="read")

    src_meta = copy.deepcopy(getattr(source, "meta", None) or {})
    if is_channel_chat(src_meta) or src_meta.get("is_channel_partner"):
        ensure_echo_sys_path()
        from echo_i18n import t

        lang = resolve_request_lang(request) if request is not None else "fr"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=t(LOCKED_403_ROUTES.channel_clone_disabled_i18n_key, lang),
        )
    src_chat = copy.deepcopy(getattr(source, "chat", None) or {})
    src_chat.pop("share_mode", None)
    history = src_chat.get("history") if isinstance(src_chat.get("history"), dict) else {}
    messages = history.get("messages") if isinstance(history.get("messages"), dict) else {}
    if message_id:
        kept_msgs, current_id = _prune_messages_up_to(messages, message_id)
        src_chat["history"] = {"messages": kept_msgs, "currentId": current_id}
    new_title = title or f"Clone of {getattr(source, 'title', None) or src_chat.get('title') or 'Chat'}"
    src_chat["title"] = new_title
    src_meta["cloned_from"] = str(getattr(source, "id", chat_id))

    new_id = str(uuid.uuid4())
    created = await HostChats.insert_new_chat(
        new_id, str(user.id), {"chat": src_chat, "folder_id": getattr(source, "folder_id", None), "meta": src_meta}
    )
    if created is None:
        raise HTTPException(status_code=500, detail=ERROR_MESSAGES.DEFAULT("Clone failed"))

    bus = _get_system_event_bus()
    if bus is not None:
        try:
            await bus.publish(
                "chat.cloned",
                {"source_chat_id": str(getattr(source, "id", chat_id)), "chat_id": new_id, "user_id": str(user.id), "forked_at_message_id": message_id, "timestamp": int(time.time())},
                request=request,
            )
        except Exception:
            pass
    return dump_record(created)


async def verify_folder_access_update(
    folder_id: str,
    user: Any,
    access_grants: list[dict[str, Any]],
    *,
    share_mode: str | None = None,
    update_share_mode: bool = False,
) -> dict[str, Any]:
    """Vérifie la propriété/admin avant mise à jour des ACL d'un dossier et share_mode."""
    folder = await HostFolders.get_folder_by_id(folder_id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    owner_id = str(getattr(folder, "user_id", "") or "")
    if getattr(user, "role", None) != "admin" and str(user.id) != owner_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await HostAccessGrants.set_access_grants("folder", folder_id, access_grants)
    if update_share_mode:
        data = copy.deepcopy(getattr(folder, "data", None) or {})
        data["share_mode"] = share_mode
        updated = await HostFolders.update_folder_by_id_and_user_id(
            folder_id, owner_id, {"data": data}
        )
        if updated is not None:
            folder = updated
    grants = await HostAccessGrants.get_grants_by_resource("folder", folder_id)
    payload = dump_record(folder)
    payload["access_grants"] = [dump_record(g) for g in grants]
    return payload


async def delete_folder_with_tasks(
    folder_id: str,
    user: Any,
    *,
    delete_contents: bool = True,
) -> bool:
    """Supprime un dossier et arrête les tâches des chats contenus (et enfants internes)."""
    owner_id = str(user.id)
    folder = await HostFolders.get_folder_by_id_and_user_id(folder_id, owner_id)
    if folder is None and getattr(user, "role", None) == "admin":
        folder = await HostFolders.get_folder_by_id(folder_id)
        if folder is not None:
            owner_id = str(getattr(folder, "user_id", owner_id))
    if folder is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )

    subtree_ids = await HostFolders.get_folder_ids_by_id_and_user_id_in_subtree(folder_id, owner_id)
    if not subtree_ids:
        subtree_ids = [folder_id]

    if delete_contents:
        for fid in subtree_ids:
            chats = await HostChats.get_chat_list_by_user_id(
                owner_id, include_archived=True, folder_id=fid, skip=0, limit=5000
            )
            for c in chats:
                cid = str(getattr(c, "id", "") or "")
                if not cid:
                    continue
                await _stop_chat_tasks_safe(cid)
                for child_id in await HostChats.get_internal_chat_ids_by_parent_id(cid, owner_id):
                    await _stop_chat_tasks_safe(child_id)
                    await HostChats.delete_chat_by_id(child_id)
                await _cleanup_canvas_safe(owner_id, cid)
                await HostSharedChats.delete_by_chat_id(cid)
                await HostChats.delete_chat_by_id_and_user_id(cid, owner_id)

    deleted_ids = await HostFolders.delete_folder_by_id_and_user_id(folder_id, owner_id)
    for did in deleted_ids or [folder_id]:
        await HostAccessGrants.revoke_all_access("folder", did)
    return True


async def resolve_pending_tool_call(
    chat_id: str,
    message_id: str,
    payload: dict[str, Any],
    user: Any,
) -> dict[str, Any]:
    """Applique une décision approve/reject/answer sur un appel d'outil en attente."""
    await require_chat_access(chat_id, user, permission="write")
    msg = await HostChats.get_message_by_id_and_message_id(chat_id, message_id)
    if msg is None:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.USER_NOT_FOUND)
    ensure_echo_sys_path()
    from echo_turn_engine import ResolveToolCallForm, resolve_tool_call_output

    form = ResolveToolCallForm.model_validate(payload)
    output_items = msg.get("output") if isinstance(msg.get("output"), list) else []
    resolved = resolve_tool_call_output(output_items, form)
    msg["output"] = resolved.get("output", output_items)
    await HostChats.upsert_message_to_chat_by_id_and_message_id(chat_id, message_id, msg)
    return resolved
