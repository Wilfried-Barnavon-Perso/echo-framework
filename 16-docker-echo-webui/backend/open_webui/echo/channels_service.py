# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Channels Service
author: Wilfried BARNAVON
version: 6.30.2.2
description: Service métier souverain des Canaux ECHO Multi-Utilisateurs (persistance Chat.meta['channel'] + AccessGrants, suture silencieuse, debounce dynamique, sentinelle Écho #0 et Partenaires privées Écho #k).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.30.2.2: Action partenaire draft (« Réponds pour moi » : brouillon Écho #k à la demande, sans garde is_echo_active) ; indicateurs non-lu/cité des canaux (curseur de lecture par membre last_read_at, last_message_at, last_mention_at, endpoint /read, push WS echo_channel_activity, _update_chat_meta_atomic touch=False).
# 6.30.1.1: Correction temps réel chat:messages (shared=True, user_id), linéarisation parentId en bout de fil et session_id synthétique dans _trigger_echo0_turn.
# 6.29.1.1: Création du service métier canaux (Contrats C1, C3, C5 : cycle de vie Chat.meta['channel'] + AccessGrants, sync WM RAM, suture silencieuse, debounce typing 4.5s/20s, sentinelle Zéphyr et Partenaires Écho #k).

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import shutil
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set

import httpx
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from starlette.datastructures import Headers

from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.internal.db import get_async_db_context
from open_webui.models.access_grants import AccessGrants
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.chats import Chat, ChatForm, ChatModel, Chats, is_channel_chat
from open_webui.models.users import User, Users
from open_webui.tasks import stop_item_tasks

ensure_echo_sys_path()
from echo_channels import (  # type: ignore
    CHANNEL_DEBOUNCE_SEC,
    CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
    CHANNEL_DEFAULT_THINKING_LEVEL,
    CHANNEL_MAX_DEBOUNCE_WAIT_SEC,
    CHANNEL_MAX_MEMBERS,
    CHANNEL_MAX_OUTPUT_TOKENS,
    CHANNEL_MIN_OUTPUT_TOKENS,
    ECHO_CHANNEL_CONTEXT,
    load_channel_public_digest_for_partner,
    parse_channel_message_signals,
    seal_silent_channel_message,
)
from echo_constants import (  # type: ignore
    COLLECTION_META_ARTIFACTS,
    COLLECTION_SESSION_RAG,
    ECHO_QDRANT_URL,
    MODEL_ZEPHYR,
    parse_model_policy,
)
from echo_gemini_client import EchoGeminiClient  # type: ignore
from echo_paths import get_echo_session_db_path  # type: ignore
from echo_protocol import ChannelPartnerWhisperOutput, ChannelSentinelOutput  # type: ignore
from echo_state_manager import EchoStateManager  # type: ignore
from echo_window_manager import get_window_manager  # type: ignore

log = logging.getLogger("echo.channels_service")

_ALLOWED_MODES = {"mention", "autonomous"}
_ALLOWED_THINKING = {"minimal", "low", "medium", "high"}
_ACTIVE_MEMBER_STATUSES = {"pending", "joined"}

# Registre mémoire des timers de debounce par channel_id
_CHANNEL_DEBOUNCE_STATES: Dict[str, Dict[str, Any]] = {}


def _build_internal_request(app: Any) -> Request:
    """Construit une requête ASGI minimale pour invoquer CHAT_COMPLETION_HANDLER."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "method": "POST",
        "path": "/echo/v1/channels/internal",
        "query_string": b"",
        "headers": Headers({}).raw,
        "client": ("127.0.0.1", 0),
        "server": ("127.0.0.1", 80),
        "scheme": "http",
        "app": app,
    }
    req = Request(scope)
    req.state.token = None
    req.state.enable_api_keys = False
    return req


def _resolve_orchestrator_model_id(app: Any) -> str:
    """Résout l'identifiant du modèle Orchestrateur ECHO enregistré dans app.state.MODELS."""
    models = getattr(getattr(app, "state", None), "MODELS", None)
    if isinstance(models, dict) and models:
        if "echo_orchestrator" in models:
            return "echo_orchestrator"
        for key in models:
            if "echo_orchestrator" in str(key).lower():
                return str(key)
    return "echo_orchestrator"


def _sync_wm_members(channel_id: str, channel_meta: Optional[dict]) -> Set[str]:
    """Synchronise en mémoire (O(1)) la liste des membres joined dans EchoWindowManager."""
    members = (channel_meta or {}).get("members") or {}
    joined_uids = {
        str(uid)
        for uid, entry in members.items()
        if isinstance(entry, dict) and entry.get("status") == "joined"
    }
    try:
        get_window_manager().set_channel_members(channel_id, joined_uids)
    except Exception as exc:
        log.debug(f"[ECHO-CHANNELS] Sync WM ignorée ({channel_id}): {exc}")
    return joined_uids


def _build_channel_ctx(
    *,
    role: str,
    channel_id: str,
    master_uid: str,
    echo_number: int,
    owner_uid: str,
    speaker_uid: str,
    speaker_name: str,
    speaker_gender: Optional[str],
    speaker_role_label: str,
    thinking_level: str = CHANNEL_DEFAULT_THINKING_LEVEL,
    max_output_tokens: int = CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
    model_policy: str = "AUTO:MODEL_ATHENA",
    partner_chat_id: Optional[str] = None,
) -> Dict[str, Any]:
    ctx: Dict[str, Any] = {
        "role": role,
        "channel_id": channel_id,
        "master_uid": master_uid,
        "echo_number": int(echo_number),
        "owner_uid": owner_uid,
        "speaker_uid": speaker_uid,
        "speaker_name": speaker_name or "Utilisateur",
        "speaker_gender": str(speaker_gender or "X").strip() or "X",
        "speaker_role_label": speaker_role_label,
        "thinking_level": thinking_level or CHANNEL_DEFAULT_THINKING_LEVEL,
        "max_output_tokens": int(max_output_tokens or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS),
        "model_policy": model_policy or "AUTO:MODEL_ATHENA",
    }
    if partner_chat_id:
        ctx["partner_chat_id"] = partner_chat_id
    return ctx


async def _update_chat_meta_atomic(
    channel_id: str,
    mutator: Callable[[dict], dict],
    touch: bool = True,
) -> Optional[ChatModel]:
    """Applique une mutation atomique sur Chat.meta sous verrou d'écriture SQLite.

    `touch=False` évite de modifier `updated_at` (ex. curseur de lecture).
    """
    async with Chats._chat_transaction(channel_id) as (session, chat_item):
        if chat_item is None:
            return None
        current_meta = copy.deepcopy(chat_item.meta) if isinstance(chat_item.meta, dict) else {}
        next_meta = mutator(current_meta)
        chat_item.meta = next_meta
        if touch:
            chat_item.updated_at = int(time.time())
        flag_modified(chat_item, "meta")
        await session.flush()
        return ChatModel.model_validate(chat_item)


async def _load_users_map(user_ids: List[str]) -> Dict[str, Any]:
    """Charge un mapping {user_id: user_obj} en une seule requête."""
    clean_ids = list({str(uid) for uid in user_ids if uid})
    if not clean_ids:
        return {}
    async with get_async_db_context() as session:
        rows = (
            await session.execute(select(User).where(User.id.in_(clean_ids)))
        ).scalars().all()
        return {str(u.id): u for u in rows}


def _build_channel_state_payload(
    chat: ChatModel,
    users_map: Dict[str, Any],
    requester_uid: Optional[str] = None,
) -> Dict[str, Any]:
    meta = chat.meta if isinstance(chat.meta, dict) else {}
    ch = meta.get("channel") if isinstance(meta.get("channel"), dict) else {}
    raw_members = ch.get("members") if isinstance(ch.get("members"), dict) else {}

    public_members: List[Dict[str, Any]] = []
    my_member: Optional[Dict[str, Any]] = None

    for uid, entry in raw_members.items():
        if not isinstance(entry, dict):
            continue
        user_obj = users_map.get(uid)
        name = getattr(user_obj, "name", None) or uid
        gender = getattr(user_obj, "gender", None) or "X"
        avatar = getattr(user_obj, "profile_image_url", None) or ""
        public_members.append(
            {
                "user_id": uid,
                "name": name,
                "gender": gender,
                "profile_image_url": avatar,
                "role": entry.get("role", "member"),
                "status": entry.get("status", "pending"),
                "echo_number": entry.get("echo_number"),
                "is_echo_active": bool(entry.get("is_echo_active", False)),
            }
        )
        if requester_uid and uid == requester_uid:
            my_member = {
                "user_id": uid,
                "role": entry.get("role", "member"),
                "status": entry.get("status", "pending"),
                "echo_number": entry.get("echo_number"),
                "partner_chat_id": entry.get("partner_chat_id"),
                "is_echo_active": bool(entry.get("is_echo_active", False)),
                "cognitive_policy": entry.get("cognitive_policy", "AUTO:MODEL_APOLLO"),
                "thinking_level": entry.get("thinking_level", CHANNEL_DEFAULT_THINKING_LEVEL),
                "max_output_tokens": int(
                    entry.get("max_output_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS
                ),
                "invited_at": entry.get("invited_at"),
                "updated_at": entry.get("updated_at"),
            }

    public_members.sort(key=lambda m: (0 if m["role"] == "master" else 1, m.get("echo_number") or 999))

    return {
        "channel_id": chat.id,
        "title": chat.title,
        "master_uid": chat.user_id,
        "created_at": chat.created_at,
        "updated_at": chat.updated_at,
        "echo0_config": {
            "echo0_mode": ch.get("echo0_mode", "mention"),
            "echo0_policy": ch.get("echo0_policy", "AUTO:MODEL_ATHENA"),
            "echo0_thinking": ch.get("echo0_thinking", CHANNEL_DEFAULT_THINKING_LEVEL),
            "echo0_max_tokens": int(ch.get("echo0_max_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS),
        },
        "members": public_members,
        "my_member": my_member,
    }


async def _broadcast_channel_state(chat: ChatModel) -> None:
    meta = chat.meta if isinstance(chat.meta, dict) else {}
    ch = meta.get("channel") if isinstance(meta.get("channel"), dict) else {}
    members = ch.get("members") if isinstance(ch.get("members"), dict) else {}
    users_map = await _load_users_map([chat.user_id, *list(members.keys())])
    payload = _build_channel_state_payload(chat, users_map, requester_uid=None)
    try:
        await get_window_manager().broadcast_to_chat(
            chat.user_id,
            chat.id,
            {"type": "echo_channel_state", "chat_id": chat.id, "state": payload},
        )
    except Exception as exc:
        log.debug(f"[ECHO-CHANNELS] Broadcast echo_channel_state ignoré ({chat.id}): {exc}")


async def _create_partner_chat(
    member_user: Any,
    channel_id: str,
    master_uid: str,
    channel_title: str,
    echo_number: int,
) -> str:
    """Crée la conversation compagnon interne isolée sous member_user pour Écho #k."""
    partner_cid = str(uuid.uuid4())
    now = int(time.time())
    await Chats.insert_new_chat(
        partner_cid,
        member_user.id,
        ChatForm(
            chat={
                "id": partner_cid,
                "title": f"Écho #{echo_number} — {channel_title}",
                "models": ["echo_orchestrator"],
                "history": {"currentId": None, "messages": {}},
                "timestamp": now * 1000,
            }
        ),
        internal_meta={
            "internal": True,
            "is_channel_partner": True,
            "channel_id": channel_id,
            "master_uid": master_uid,
            "echo_number": echo_number,
        },
    )
    role_label = "Maître (Écho #1)" if member_user.id == master_uid else f"Invité (Écho #{echo_number})"
    ctx = _build_partner_ctx(
        channel_id=channel_id,
        master_uid=master_uid,
        partner_cid=partner_cid,
        echo_number=echo_number,
        member_user=member_user,
        role_label=role_label,
    )
    state = EchoStateManager(user_id=member_user.id, chat_id=partner_cid)
    state.save_session_setting("channel_ctx_json", json.dumps(ctx, ensure_ascii=False))
    return partner_cid


def _build_partner_ctx(
    *,
    channel_id: str,
    master_uid: str,
    partner_cid: str,
    echo_number: int,
    member_user: Any,
    role_label: str,
    thinking_level: str = CHANNEL_DEFAULT_THINKING_LEVEL,
    max_output_tokens: int = CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
    model_policy: str = "AUTO:MODEL_APOLLO",
) -> Dict[str, Any]:
    return _build_channel_ctx(
        role="echo_partner",
        channel_id=channel_id,
        master_uid=master_uid,
        echo_number=echo_number,
        owner_uid=str(member_user.id),
        speaker_uid=str(member_user.id),
        speaker_name=getattr(member_user, "name", None) or str(member_user.id),
        speaker_gender=getattr(member_user, "gender", None) or "X",
        speaker_role_label=role_label,
        thinking_level=thinking_level,
        max_output_tokens=max_output_tokens,
        model_policy=model_policy,
        partner_chat_id=partner_cid,
    )


async def _purge_qdrant_chat_points(
    user_id: str,
    chat_id: str,
    collections: List[str],
) -> None:
    """Purge asynchrone best-effort des vecteurs Qdrant d'une session ou d'un canal."""
    payload = {
        "filter": {
            "must": [
                {"key": "user_id", "match": {"value": user_id}},
                {"key": "chat_id", "match": {"value": chat_id}},
            ]
        }
    }
    base_url = ECHO_QDRANT_URL.rstrip("/")
    async with httpx.AsyncClient(timeout=3.0) as client:
        for collection in collections:
            try:
                await client.post(
                    f"{base_url}/collections/{collection}/points/delete?wait=true",
                    json=payload,
                )
            except Exception:
                pass


async def _destroy_partner_instance(
    target_uid: str,
    partner_cid: Optional[str],
    redis_client: Any = None,
) -> None:
    """Détruit intégralement le chat compagnon Écho #k (DB + disque + Qdrant)."""
    if not partner_cid:
        return
    if redis_client is not None:
        try:
            await stop_item_tasks(redis_client, partner_cid)
        except Exception:
            pass
    await Chats.delete_chat_by_id(partner_cid)
    try:
        chat_dir = os.path.dirname(get_echo_session_db_path(target_uid, partner_cid))
        if os.path.isdir(chat_dir):
            await asyncio.to_thread(shutil.rmtree, chat_dir, True)
    except Exception:
        pass
    await _purge_qdrant_chat_points(target_uid, partner_cid, [COLLECTION_SESSION_RAG])


async def _require_channel_chat(channel_id: str) -> ChatModel:
    chat = await Chats.get_chat_by_id(channel_id)
    if not chat or not is_channel_chat(chat.meta):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Canal introuvable.")
    return chat


def _require_joined_member(chat: ChatModel, user_id: str) -> Dict[str, Any]:
    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    entry = members.get(user_id)
    if not isinstance(entry, dict) or entry.get("status") != "joined":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès réservé aux membres actifs du canal.")
    return entry


def _unread_flags(ch: dict, my_entry: dict, user_id: str) -> tuple[bool, bool]:
    """Calcule (non_lu, cité_non_lu) pour un membre à partir du curseur de lecture serveur (pur, sans I/O)."""
    lm = int(ch.get("last_message_at") or 0)
    lr = int(my_entry.get("last_read_at") or 0)
    unread = lm > lr and ch.get("last_message_uid") != user_id
    mention_unread = int(my_entry.get("last_mention_at") or 0) > lr
    return unread, mention_unread


async def _record_channel_activity(
    channel_id: str,
    author_uid: Optional[str],
    mentioned_uids: Set[str],
) -> None:
    """Enregistre l'activité d'un message public (last_message_*, last_mention_at) puis notifie les membres par WS.

    Ne lève jamais : le message est déjà persisté lorsque cette fonction est appelée.
    """
    try:
        now = int(time.time())

        def _mutate(meta: dict) -> dict:
            ch = meta.setdefault("channel", {})
            ch["last_message_at"] = now
            ch["last_message_uid"] = author_uid
            members = ch.get("members") or {}
            for uid in mentioned_uids:
                entry = members.get(uid)
                if uid != author_uid and isinstance(entry, dict) and entry.get("status") == "joined":
                    entry["last_mention_at"] = now
            return meta

        updated = await _update_chat_meta_atomic(channel_id, _mutate)
        if updated is None:
            return
        members = ((updated.meta or {}).get("channel") or {}).get("members") or {}
        wm = get_window_manager()
        for uid, entry in members.items():
            if uid == author_uid or not isinstance(entry, dict) or entry.get("status") != "joined":
                continue
            try:
                await wm.send_to_user(
                    uid,
                    {
                        "type": "echo_channel_activity",
                        "channel_id": channel_id,
                        "last_message_at": now,
                        "last_message_uid": author_uid,
                        "mentioned": uid in mentioned_uids,
                    },
                )
            except Exception as exc:
                log.debug(f"[ECHO-CHANNELS] Push echo_channel_activity ignoré ({channel_id}/{uid}): {exc}")
    except Exception as exc:
        log.debug(f"[ECHO-CHANNELS] Enregistrement d'activité ignoré ({channel_id}): {exc}")


# ==============================================================================
# API Métier — Discovery, Cycle de Vie & Gouvernance (Contrat C1 + C3)
# ==============================================================================
async def list_invitable_users(current_user_id: str, query: str = "") -> Dict[str, Any]:
    """Liste les utilisateurs locaux invitables sans dépendre de ChannelMember legacy."""
    q = (query or "").strip().lower()
    async with get_async_db_context() as session:
        stmt = select(User).where(User.role.in_(["user", "admin"])).order_by(User.name.asc())
        rows = (await session.execute(stmt)).scalars().all()

    users_list: List[Dict[str, Any]] = []
    for u in rows:
        if u.id == current_user_id:
            continue
        if q and q not in (u.name or "").lower() and q not in (u.email or "").lower():
            continue
        users_list.append(
            {
                "id": u.id,
                "name": u.name,
                "gender": getattr(u, "gender", None) or "X",
                "profile_image_url": getattr(u, "profile_image_url", None) or "",
            }
        )
    return {"users": users_list}


async def list_user_channels_and_invites(user_id: str) -> Dict[str, Any]:
    """Liste les canaux rejoints et invitations pendantes via AccessGrants ('echo_channel')."""
    async with get_async_db_context() as session:
        candidate_rows = (
            await session.execute(
                select(Chat.id).where(
                    Chat.meta["is_channel"].as_boolean().is_(True),
                    Chat.archived.is_(False),
                )
            )
        ).scalars().all()
        candidate_ids = [str(cid) for cid in candidate_rows if cid]

    if not candidate_ids:
        return {"channels": [], "invites": []}

    accessible_ids = await AccessGrants.get_accessible_resource_ids(
        user_id=user_id,
        resource_type="echo_channel",
        resource_ids=candidate_ids,
        permission="read",
    )

    # Inclure explicitement les canaux possédés par user_id même si un grant manquait
    async with get_async_db_context() as session:
        owned_rows = (
            await session.execute(
                select(Chat.id).where(
                    Chat.user_id == user_id,
                    Chat.meta["is_channel"].as_boolean().is_(True),
                    Chat.archived.is_(False),
                )
            )
        ).scalars().all()
        all_ids = list(accessible_ids | {str(cid) for cid in owned_rows if cid})

    if not all_ids:
        return {"channels": [], "invites": []}

    chats = await Chats.get_chat_list_by_chat_ids(all_ids, limit=200)
    master_uids = [c.user_id for c in chats]
    masters_map = await _load_users_map(master_uids)

    channels_out: List[Dict[str, Any]] = []
    invites_out: List[Dict[str, Any]] = []

    for chat in chats:
        if not is_channel_chat(chat.meta):
            continue
        ch = (chat.meta or {}).get("channel") or {}
        members = ch.get("members") or {}
        _sync_wm_members(chat.id, ch)

        my_entry = members.get(user_id)
        if not isinstance(my_entry, dict):
            if chat.user_id != user_id:
                continue
            my_status = "joined"
            my_entry = {"role": "master", "status": "joined", "echo_number": 1}
        else:
            my_status = my_entry.get("status")

        active_count = sum(
            1 for m in members.values() if isinstance(m, dict) and m.get("status") == "joined"
        )
        master_obj = masters_map.get(chat.user_id)
        master_name = getattr(master_obj, "name", None) or chat.user_id

        if my_status == "joined":
            unread, mention_unread = _unread_flags(ch, my_entry, user_id)
            channels_out.append(
                {
                    "channel_id": chat.id,
                    "title": chat.title,
                    "master_uid": chat.user_id,
                    "master_name": master_name,
                    "echo0_mode": ch.get("echo0_mode", "mention"),
                    "member_count": active_count,
                    "my_echo_number": my_entry.get("echo_number"),
                    "is_echo_active": bool(my_entry.get("is_echo_active", False)),
                    "unread": unread,
                    "mention_unread": mention_unread,
                    "last_message_at": ch.get("last_message_at"),
                    "updated_at": chat.updated_at,
                }
            )
        elif my_status == "pending":
            invites_out.append(
                {
                    "channel_id": chat.id,
                    "title": chat.title,
                    "master_uid": chat.user_id,
                    "master_name": master_name,
                    "invited_at": my_entry.get("invited_at"),
                    "member_count": active_count,
                }
            )

    return {"channels": channels_out, "invites": invites_out}


async def get_channel_state(user: Any, channel_id: str) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    if not await Chats.has_chat_access(channel_id, user=user, permission="read", chat=chat):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès au canal refusé.")
    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    my_entry = members.get(user.id)
    if chat.user_id != user.id and (
        not isinstance(my_entry, dict) or my_entry.get("status") not in _ACTIVE_MEMBER_STATUSES
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès au canal refusé.")
    _sync_wm_members(channel_id, ch)
    users_map = await _load_users_map([chat.user_id, *list(members.keys())])
    return _build_channel_state_payload(chat, users_map, requester_uid=user.id)


async def mark_channel_read(user: Any, channel_id: str) -> Dict[str, Any]:
    """Avance le curseur de lecture serveur du membre (sans toucher Chat.updated_at)."""
    chat = await _require_channel_chat(channel_id)
    _require_joined_member(chat, user.id)
    now = int(time.time())

    def _mutate(meta: dict) -> dict:
        members = (meta.get("channel") or {}).get("members") or {}
        entry = members.get(user.id)
        if isinstance(entry, dict):
            entry["last_read_at"] = now
        return meta

    await _update_chat_meta_atomic(channel_id, _mutate, touch=False)
    return {"status": "ok", "channel_id": channel_id, "last_read_at": now}


async def create_channel(
    master_user: Any,
    title: str,
    invite_user_ids: Optional[List[str]] = None,
    echo0_mode: str = "mention",
) -> Dict[str, Any]:
    clean_title = (title or "").strip() or "Nouveau Canal"
    mode = (echo0_mode or "mention").strip().lower()
    if mode not in _ALLOWED_MODES:
        raise HTTPException(status_code=400, detail="echo0_mode invalide ('mention' ou 'autonomous').")

    clean_invites = list(
        dict.fromkeys(
            str(uid).strip()
            for uid in (invite_user_ids or [])
            if uid and str(uid).strip() != master_user.id
        )
    )
    if 1 + len(clean_invites) > CHANNEL_MAX_MEMBERS:
        raise HTTPException(
            status_code=400,
            detail=f"Un canal est limité à {CHANNEL_MAX_MEMBERS} participants maximum.",
        )

    channel_id = str(uuid.uuid4())
    now = int(time.time())
    partner_cid = await _create_partner_chat(
        master_user, channel_id, master_user.id, clean_title, echo_number=1
    )

    channel_meta = {
        "echo0_mode": mode,
        "echo0_policy": "AUTO:MODEL_ATHENA",
        "echo0_thinking": CHANNEL_DEFAULT_THINKING_LEVEL,
        "echo0_max_tokens": CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
        "next_echo_number": 2,
        "members": {
            master_user.id: {
                "role": "master",
                "status": "joined",
                "echo_number": 1,
                "partner_chat_id": partner_cid,
                "is_echo_active": False,
                "cognitive_policy": "AUTO:MODEL_APOLLO",
                "thinking_level": CHANNEL_DEFAULT_THINKING_LEVEL,
                "max_output_tokens": CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
                "invited_at": now,
                "last_read_at": now,
                "updated_at": now,
            }
        },
    }

    await Chats.insert_new_chat(
        channel_id,
        master_user.id,
        ChatForm(
            chat={
                "id": channel_id,
                "title": clean_title,
                "models": ["echo_orchestrator"],
                "history": {"currentId": None, "messages": {}},
                "timestamp": now * 1000,
            }
        ),
        internal_meta={"is_channel": True, "channel": channel_meta},
    )

    echo0_ctx = _build_channel_ctx(
        role="echo_0",
        channel_id=channel_id,
        master_uid=master_user.id,
        echo_number=0,
        owner_uid=master_user.id,
        speaker_uid=master_user.id,
        speaker_name=getattr(master_user, "name", None) or master_user.id,
        speaker_gender=getattr(master_user, "gender", None) or "X",
        speaker_role_label="Maître (Écho #1)",
        thinking_level=CHANNEL_DEFAULT_THINKING_LEVEL,
        max_output_tokens=CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
        model_policy="AUTO:MODEL_ATHENA",
    )
    EchoStateManager(user_id=master_user.id, chat_id=channel_id).save_session_setting(
        "channel_ctx_json", json.dumps(echo0_ctx, ensure_ascii=False)
    )

    await AccessGrants.grant_access("echo_channel", channel_id, "user", master_user.id, "read")
    await AccessGrants.grant_access("echo_channel", channel_id, "user", master_user.id, "write")
    _sync_wm_members(channel_id, channel_meta)

    if clean_invites:
        await invite_members(master_user, channel_id, clean_invites)

    return await get_channel_state(master_user, channel_id)


async def invite_members(
    master_user: Any,
    channel_id: str,
    user_ids: List[str],
) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    if chat.user_id != master_user.id:
        raise HTTPException(status_code=403, detail="Seul le Maître du canal peut inviter des membres.")

    candidates = list(
        dict.fromkeys(
            str(uid).strip() for uid in (user_ids or []) if uid and str(uid).strip() != master_user.id
        )
    )
    users_map = await _load_users_map(candidates)
    valid_uids = [uid for uid in candidates if uid in users_map]
    if not valid_uids:
        return await get_channel_state(master_user, channel_id)

    newly_invited: List[str] = []
    now = int(time.time())

    def _mutate(meta: dict) -> dict:
        ch = meta.setdefault("channel", {})
        members = ch.setdefault("members", {})
        active_count = sum(
            1
            for entry in members.values()
            if isinstance(entry, dict) and entry.get("status") in _ACTIVE_MEMBER_STATUSES
        )
        for uid in valid_uids:
            existing = members.get(uid)
            if isinstance(existing, dict) and existing.get("status") in _ACTIVE_MEMBER_STATUSES:
                continue
            if active_count + 1 > CHANNEL_MAX_MEMBERS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Capacité maximale atteinte ({CHANNEL_MAX_MEMBERS} membres pending + joined).",
                )
            active_count += 1
            members[uid] = {
                "role": "member",
                "status": "pending",
                "echo_number": None,
                "partner_chat_id": None,
                "is_echo_active": False,
                "cognitive_policy": "AUTO:MODEL_APOLLO",
                "thinking_level": CHANNEL_DEFAULT_THINKING_LEVEL,
                "max_output_tokens": CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS,
                "invited_at": now,
                "updated_at": now,
            }
            newly_invited.append(uid)
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _mutate)
    if updated_chat is None:
        raise HTTPException(status_code=404, detail="Canal introuvable.")

    wm = get_window_manager()
    for uid in newly_invited:
        await AccessGrants.grant_access("echo_channel", channel_id, "user", uid, "read")
        try:
            await wm.send_to_user(
                uid,
                {
                    "type": "echo_channel_invite",
                    "channel_id": channel_id,
                    "title": updated_chat.title,
                    "invited_by_name": getattr(master_user, "name", None) or master_user.id,
                    "action": "invited",
                },
            )
        except Exception:
            pass

    await _broadcast_channel_state(updated_chat)
    return await get_channel_state(master_user, channel_id)


async def respond_to_invite(user: Any, channel_id: str, accept: bool) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    my_entry = members.get(user.id)
    if not isinstance(my_entry, dict) or my_entry.get("status") != "pending":
        raise HTTPException(status_code=400, detail="Aucune invitation en attente pour ce canal.")

    now = int(time.time())
    if not accept:
        def _decline(meta: dict) -> dict:
            m = meta.setdefault("channel", {}).setdefault("members", {})
            entry = m.get(user.id)
            if isinstance(entry, dict):
                entry["status"] = "declined"
                entry["updated_at"] = now
            return meta

        updated_chat = await _update_chat_meta_atomic(channel_id, _decline)
        await AccessGrants.revoke_access("echo_channel", channel_id, "user", user.id, "read")
        await AccessGrants.revoke_access("echo_channel", channel_id, "user", user.id, "write")
        try:
            await get_window_manager().send_to_user(
                chat.user_id,
                {
                    "type": "echo_channel_invite",
                    "channel_id": channel_id,
                    "title": chat.title,
                    "invited_by_name": getattr(user, "name", None) or user.id,
                    "action": "declined",
                },
            )
        except Exception:
            pass
        if updated_chat:
            await _broadcast_channel_state(updated_chat)
        return {"status": "declined", "channel_id": channel_id}

    allocated: Dict[str, Any] = {}

    def _reserve_slot(meta: dict) -> dict:
        ch_node = meta.setdefault("channel", {})
        m = ch_node.setdefault("members", {})
        entry = m.get(user.id)
        if not isinstance(entry, dict) or entry.get("status") != "pending":
            raise HTTPException(status_code=409, detail="Invitation expirée ou déjà traitée.")
        echo_num = int(ch_node.get("next_echo_number") or 2)
        ch_node["next_echo_number"] = echo_num + 1
        entry["status"] = "joined"
        entry["echo_number"] = echo_num
        entry["last_read_at"] = now
        entry["updated_at"] = now
        allocated["echo_number"] = echo_num
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _reserve_slot)
    if updated_chat is None:
        raise HTTPException(status_code=404, detail="Canal introuvable.")

    echo_num = int(allocated["echo_number"])
    partner_cid = await _create_partner_chat(
        user, channel_id, chat.user_id, chat.title, echo_number=echo_num
    )

    def _attach_partner(meta: dict) -> dict:
        entry = meta.setdefault("channel", {}).setdefault("members", {}).get(user.id)
        if isinstance(entry, dict):
            entry["partner_chat_id"] = partner_cid
            entry["updated_at"] = int(time.time())
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _attach_partner) or updated_chat
    await AccessGrants.grant_access("echo_channel", channel_id, "user", user.id, "read")
    await AccessGrants.grant_access("echo_channel", channel_id, "user", user.id, "write")
    _sync_wm_members(channel_id, (updated_chat.meta or {}).get("channel"))
    await _broadcast_channel_state(updated_chat)
    return await get_channel_state(user, channel_id)


async def update_channel_settings(
    actor: Any,
    channel_id: str,
    updates: Dict[str, Any],
) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    _require_joined_member(chat, actor.id)

    master_keys = {"echo0_mode", "echo0_policy", "echo0_thinking", "echo0_max_tokens"}
    if any(k in updates and updates[k] is not None for k in master_keys) and actor.id != chat.user_id:
        raise HTTPException(status_code=403, detail="Seul le Maître peut modifier les réglages d'Écho #0.")

    if updates.get("echo0_mode") is not None and updates["echo0_mode"] not in _ALLOWED_MODES:
        raise HTTPException(status_code=400, detail="echo0_mode invalide.")
    for t_key in ("echo0_thinking", "thinking_level"):
        if updates.get(t_key) is not None and updates[t_key] not in _ALLOWED_THINKING:
            raise HTTPException(status_code=400, detail=f"{t_key} invalide.")
    for tok_key in ("echo0_max_tokens", "max_output_tokens"):
        if updates.get(tok_key) is not None:
            val = int(updates[tok_key])
            if val < CHANNEL_MIN_OUTPUT_TOKENS or val > CHANNEL_MAX_OUTPUT_TOKENS:
                raise HTTPException(
                    status_code=400,
                    detail=f"{tok_key} hors bornes ({CHANNEL_MIN_OUTPUT_TOKENS}..{CHANNEL_MAX_OUTPUT_TOKENS}).",
                )

    now = int(time.time())

    def _mutate(meta: dict) -> dict:
        ch = meta.setdefault("channel", {})
        if updates.get("echo0_mode") is not None:
            ch["echo0_mode"] = updates["echo0_mode"]
        if updates.get("echo0_policy") is not None:
            ch["echo0_policy"] = str(updates["echo0_policy"])
        if updates.get("echo0_thinking") is not None:
            ch["echo0_thinking"] = updates["echo0_thinking"]
        if updates.get("echo0_max_tokens") is not None:
            ch["echo0_max_tokens"] = int(updates["echo0_max_tokens"])

        entry = ch.setdefault("members", {}).get(actor.id)
        if isinstance(entry, dict):
            if updates.get("is_echo_active") is not None:
                entry["is_echo_active"] = bool(updates["is_echo_active"])
            if updates.get("cognitive_policy") is not None:
                entry["cognitive_policy"] = str(updates["cognitive_policy"])
            if updates.get("thinking_level") is not None:
                entry["thinking_level"] = updates["thinking_level"]
            if updates.get("max_output_tokens") is not None:
                entry["max_output_tokens"] = int(updates["max_output_tokens"])
            entry["updated_at"] = now
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _mutate)
    if updated_chat is None:
        raise HTTPException(status_code=404, detail="Canal introuvable.")

    # Synchroniser les réglages contextuels dans session.db (Écho #0 et Partenaire)
    ch_after = (updated_chat.meta or {}).get("channel") or {}
    if actor.id == updated_chat.user_id and any(updates.get(k) is not None for k in master_keys):
        echo0_ctx = _build_channel_ctx(
            role="echo_0",
            channel_id=channel_id,
            master_uid=updated_chat.user_id,
            echo_number=0,
            owner_uid=updated_chat.user_id,
            speaker_uid=actor.id,
            speaker_name=getattr(actor, "name", None) or actor.id,
            speaker_gender=getattr(actor, "gender", None) or "X",
            speaker_role_label="Maître (Écho #1)",
            thinking_level=ch_after.get("echo0_thinking", CHANNEL_DEFAULT_THINKING_LEVEL),
            max_output_tokens=int(ch_after.get("echo0_max_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS),
            model_policy=ch_after.get("echo0_policy", "AUTO:MODEL_ATHENA"),
        )
        EchoStateManager(user_id=updated_chat.user_id, chat_id=channel_id).save_session_setting(
            "channel_ctx_json", json.dumps(echo0_ctx, ensure_ascii=False)
        )

    my_after = (ch_after.get("members") or {}).get(actor.id)
    if isinstance(my_after, dict) and my_after.get("partner_chat_id"):
        role_label = (
            "Maître (Écho #1)"
            if actor.id == updated_chat.user_id
            else f"Invité (Écho #{my_after.get('echo_number')})"
        )
        p_ctx = _build_partner_ctx(
            channel_id=channel_id,
            master_uid=updated_chat.user_id,
            partner_cid=my_after["partner_chat_id"],
            echo_number=int(my_after.get("echo_number") or 1),
            member_user=actor,
            role_label=role_label,
            thinking_level=my_after.get("thinking_level", CHANNEL_DEFAULT_THINKING_LEVEL),
            max_output_tokens=int(my_after.get("max_output_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS),
            model_policy=my_after.get("cognitive_policy", "AUTO:MODEL_APOLLO"),
        )
        EchoStateManager(user_id=actor.id, chat_id=my_after["partner_chat_id"]).save_session_setting(
            "channel_ctx_json", json.dumps(p_ctx, ensure_ascii=False)
        )

    await _broadcast_channel_state(updated_chat)
    return await get_channel_state(actor, channel_id)


async def remove_or_leave_member(
    actor: Any,
    channel_id: str,
    target_uid: str,
    redis_client: Any = None,
) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    is_self_leave = actor.id == target_uid
    if is_self_leave:
        if target_uid == chat.user_id:
            raise HTTPException(status_code=400, detail="Le Maître ne peut pas quitter son propre canal (utilisez DELETE).")
        _require_joined_member(chat, actor.id)
    else:
        if actor.id != chat.user_id:
            raise HTTPException(status_code=403, detail="Seul le Maître peut retirer un membre.")
        if target_uid == chat.user_id:
            raise HTTPException(status_code=400, detail="Le Maître ne peut pas s'auto-évincer.")

    removed: Dict[str, Any] = {}

    def _mutate(meta: dict) -> dict:
        members = meta.setdefault("channel", {}).setdefault("members", {})
        entry = members.pop(target_uid, None)
        if not isinstance(entry, dict):
            raise HTTPException(status_code=404, detail="Membre introuvable dans ce canal.")
        removed["partner_chat_id"] = entry.get("partner_chat_id")
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _mutate)
    await AccessGrants.revoke_access("echo_channel", channel_id, "user", target_uid, "read")
    await AccessGrants.revoke_access("echo_channel", channel_id, "user", target_uid, "write")
    if updated_chat:
        _sync_wm_members(channel_id, (updated_chat.meta or {}).get("channel"))

    await _destroy_partner_instance(target_uid, removed.get("partner_chat_id"), redis_client=redis_client)

    if not is_self_leave:
        try:
            await get_window_manager().send_to_user(
                target_uid,
                {
                    "type": "echo_channel_invite",
                    "channel_id": channel_id,
                    "title": chat.title,
                    "invited_by_name": getattr(actor, "name", None) or actor.id,
                    "action": "removed",
                },
            )
        except Exception:
            pass

    if updated_chat:
        await _broadcast_channel_state(updated_chat)
    return {"status": "removed", "channel_id": channel_id, "user_id": target_uid}


async def delete_channel_cascade(
    master_user: Any,
    channel_id: str,
    redis_client: Any = None,
) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    if chat.user_id != master_user.id:
        raise HTTPException(status_code=403, detail="Seul le Maître peut supprimer ce canal.")

    _cancel_channel_debounce(channel_id)

    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    member_entries = [(uid, entry) for uid, entry in members.items() if isinstance(entry, dict)]

    for uid, entry in member_entries:
        await _destroy_partner_instance(uid, entry.get("partner_chat_id"), redis_client=redis_client)

    if redis_client is not None:
        try:
            await stop_item_tasks(redis_client, channel_id)
        except Exception:
            pass

    await AccessGrants.revoke_all_access("echo_channel", channel_id)
    await Chats.delete_chat_by_id(channel_id)

    try:
        chan_dir = os.path.dirname(get_echo_session_db_path(chat.user_id, channel_id))
        if os.path.isdir(chan_dir):
            await asyncio.to_thread(shutil.rmtree, chan_dir, True)
    except Exception:
        pass

    await _purge_qdrant_chat_points(
        chat.user_id,
        channel_id,
        [COLLECTION_SESSION_RAG, COLLECTION_META_ARTIFACTS],
    )

    wm = get_window_manager()
    wm.set_channel_members(channel_id, set())
    for uid, _ in member_entries:
        if uid == master_user.id:
            continue
        try:
            await wm.send_to_user(
                uid,
                {
                    "type": "echo_channel_invite",
                    "channel_id": channel_id,
                    "title": chat.title,
                    "invited_by_name": getattr(master_user, "name", None) or master_user.id,
                    "action": "deleted",
                },
            )
        except Exception:
            pass

    return {"status": "deleted", "channel_id": channel_id}


# ==============================================================================
# Suture Silencieuse, Debounce Typing & Dispatcher d'Écoute (Contrat C5)
# ==============================================================================
def _cancel_channel_debounce(channel_id: str) -> None:
    state = _CHANNEL_DEBOUNCE_STATES.pop(channel_id, None)
    if state:
        task = state.get("task")
        if task and not task.done():
            task.cancel()


def _schedule_debounce_task(channel_id: str, delay_sec: float) -> None:
    state = _CHANNEL_DEBOUNCE_STATES.get(channel_id)
    if not state:
        return
    old_task = state.get("task")
    if old_task and not old_task.done():
        old_task.cancel()

    async def _runner() -> None:
        try:
            await asyncio.sleep(max(0.05, delay_sec))
            await _on_debounce_expired(channel_id)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            log.warning(f"[ECHO-CHANNELS] Erreur worker debounce ({channel_id}): {exc}")

    state["task"] = asyncio.create_task(_runner())


def notify_channel_typing(chat_id: str, user_id: str, is_typing: bool) -> None:
    """Repousse le timer de debounce d'un canal si un participant tape au clavier (plafond 20s)."""
    state = _CHANNEL_DEBOUNCE_STATES.get(chat_id)
    if not state:
        return
    now = time.monotonic()
    typing_map = state.setdefault("last_typing_by_uid", {})
    if is_typing:
        typing_map[user_id] = now
        first_armed = float(state.get("first_armed_at") or now)
        elapsed = now - first_armed
        if elapsed >= CHANNEL_MAX_DEBOUNCE_WAIT_SEC:
            return
        remaining = min(CHANNEL_DEBOUNCE_SEC, CHANNEL_MAX_DEBOUNCE_WAIT_SEC - elapsed)
        _schedule_debounce_task(chat_id, remaining)
    else:
        typing_map.pop(user_id, None)


def _arm_channel_debounce(
    app: Any,
    channel_id: str,
    *,
    speaker_uid: str,
    message_id: str,
    content: str,
    signals: Dict[str, Any],
    skip_echo0: bool = False,
) -> None:
    now = time.monotonic()
    existing = _CHANNEL_DEBOUNCE_STATES.get(channel_id)
    if existing:
        first_armed = float(existing.get("first_armed_at") or now)
        elapsed = now - first_armed
        existing["pending_msg_ids"].append(message_id)
        existing["last_speaker_uid"] = speaker_uid
        existing["last_message_id"] = message_id
        existing["last_content"] = content
        existing["last_signals"] = signals
        existing["skip_echo0"] = skip_echo0
        existing["app"] = app
        if elapsed >= CHANNEL_MAX_DEBOUNCE_WAIT_SEC:
            return
        delay = min(CHANNEL_DEBOUNCE_SEC, CHANNEL_MAX_DEBOUNCE_WAIT_SEC - elapsed)
    else:
        _CHANNEL_DEBOUNCE_STATES[channel_id] = {
            "task": None,
            "first_armed_at": now,
            "last_typing_by_uid": {},
            "pending_msg_ids": [message_id],
            "last_speaker_uid": speaker_uid,
            "last_message_id": message_id,
            "last_content": content,
            "last_signals": signals,
            "skip_echo0": skip_echo0,
            "app": app,
        }
        delay = CHANNEL_DEBOUNCE_SEC

    _schedule_debounce_task(channel_id, delay)


async def _append_message_to_chat_history(
    channel_id: str,
    message_id: str,
    message_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Ajoute atomiquement un message dans Chat.chat['history'] et ChatMessage."""
    async with Chats._chat_transaction(channel_id) as (session, chat_item):
        if chat_item is None:
            raise HTTPException(status_code=404, detail="Conversation introuvable.")
        chat_blob = copy.deepcopy(chat_item.chat) if isinstance(chat_item.chat, dict) else {}
        history = chat_blob.setdefault("history", {})
        messages = history.setdefault("messages", {})

        parent_id = message_payload.get("parentId")
        if parent_id is None:
            current_id = history.get("currentId")
            if current_id and current_id in messages:
                parent_id = current_id
        elif parent_id not in messages:
            parent_id = history.get("currentId") if history.get("currentId") in messages else None

        msg = {**message_payload, "id": message_id, "parentId": parent_id}
        saved_msg = Chats.upsert_message_to_history(history, message_id, msg)
        await ChatMessages.upsert_message(
            message_id,
            channel_id,
            saved_msg.get("user_id") or chat_item.user_id,
            saved_msg,
            db=session,
        )

        chat_blob["history"] = history
        chat_blob.pop("messages", None)
        chat_item.chat = chat_blob
        chat_item.current_message_id = history.get("currentId")
        chat_item.updated_at = int(time.time())
        flag_modified(chat_item, "chat")

        turn_messages = {message_id: dict(saved_msg)}
        if parent_id and parent_id in messages:
            turn_messages[parent_id] = dict(messages[parent_id])
        return {
            "currentId": history.get("currentId"),
            "messages": turn_messages,
            "parentId": parent_id,
            "saved_message": saved_msg,
        }


async def _emit_chat_messages_to_room(
    chat_id: str,
    turn_data: Dict[str, Any],
    *,
    user_id: Optional[str] = None,
) -> None:
    try:
        from open_webui.socket.main import sio

        saved_msg = turn_data.get("saved_message") if isinstance(turn_data, dict) else None
        actor_uid = user_id or (saved_msg.get("user_id") if isinstance(saved_msg, dict) else None)
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": turn_data.get("currentId"),
            "shared": True,
            "data": {
                "type": "chat:messages",
                "data": {
                    "currentId": turn_data.get("currentId"),
                    "messages": turn_data.get("messages") or {},
                },
            },
        }
        if actor_uid:
            payload["user_id"] = actor_uid
        await sio.emit(
            "events",
            payload,
            room=f"chat:{chat_id}",
        )
    except Exception as exc:
        log.debug(f"[ECHO-CHANNELS] Emit chat:messages ignoré ({chat_id}): {exc}")


async def _evaluate_echo0_sentinel(
    master_uid: str,
    channel_id: str,
    last_content: str,
) -> bool:
    """Interroge la sentinelle MODEL_ZEPHYR (thinkingLevel='minimal') sous le quota du Maître."""
    digest = load_channel_public_digest_for_partner(master_uid, channel_id, max_messages=15)
    prompt = (
        "Tu es la sentinelle silencieuse d'Écho #0 dans un salon multi-utilisateurs.\n"
        "Décide si Écho #0 DOIT intervenir publiquement maintenant (speak=true) ou se taire (speak=false).\n"
        "Règle : biais fort vers le silence (speak=false) sauf question adressée au groupe sans réponse humaine, "
        "demande d'analyse/recherche/action outillée, ou contradiction factuelle critique.\n\n"
        f"Contexte récent du canal :\n{digest or '(vide)'}\n\n"
        f"Dernier message humain :\n{last_content}"
    )
    res = await EchoGeminiClient.call_distillation(
        prompt=prompt,
        __user__={"id": master_uid},
        __metadata__={"chat_id": channel_id},
        is_json=True,
        max_tokens=1024,
        target_model=MODEL_ZEPHYR,
        response_schema=ChannelSentinelOutput,
        override_thinking="minimal",
    )
    return bool(isinstance(res, dict) and res.get("speak") is True)


async def _trigger_echo0_turn(
    app: Any,
    chat: ChatModel,
    *,
    speaker_uid: str,
    speaker_name: str,
    speaker_gender: str,
    speaker_role_label: str,
    trigger_message_id: str,
    trigger_content: str,
) -> None:
    """Invoque Écho #0 via CHAT_COMPLETION_HANDLER sous master_user avec ContextVar canal."""
    handler = getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None)
    if handler is None:
        log.warning("[ECHO-CHANNELS] CHAT_COMPLETION_HANDLER absent; tour Écho #0 ignoré.")
        return
    master_user = await Users.get_user_by_id(chat.user_id)
    if master_user is None:
        return

    ch = (chat.meta or {}).get("channel") or {}
    echo0_ctx = _build_channel_ctx(
        role="echo_0",
        channel_id=chat.id,
        master_uid=chat.user_id,
        echo_number=0,
        owner_uid=chat.user_id,
        speaker_uid=speaker_uid,
        speaker_name=speaker_name,
        speaker_gender=speaker_gender,
        speaker_role_label=speaker_role_label,
        thinking_level=ch.get("echo0_thinking", CHANNEL_DEFAULT_THINKING_LEVEL),
        max_output_tokens=int(ch.get("echo0_max_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS),
        model_policy=ch.get("echo0_policy", "AUTO:MODEL_ATHENA"),
    )
    EchoStateManager(user_id=chat.user_id, chat_id=chat.id).save_session_setting(
        "channel_ctx_json", json.dumps(echo0_ctx, ensure_ascii=False)
    )

    model_id = _resolve_orchestrator_model_id(app)
    asst_msg_id = str(uuid.uuid4())
    turn_data = await _append_message_to_chat_history(
        chat.id,
        asst_msg_id,
        {
            "id": asst_msg_id,
            "parentId": None,
            "childrenIds": [],
            "role": "assistant",
            "content": "",
            "done": False,
            "model": model_id,
            "timestamp": int(time.time()),
            "user_id": master_user.id,
            "meta": {"is_echo0": True},
        },
    )
    await _emit_chat_messages_to_room(chat.id, turn_data, user_id=master_user.id)

    form_data = {
        "model": model_id,
        "messages": [{"role": "user", "content": trigger_content}],
        "stream": True,
        "chat_id": chat.id,
        "session_id": f"echo-channel:{chat.id}",
        "id": asst_msg_id,
        "assistant_message_id": asst_msg_id,
    }
    req = _build_internal_request(app)
    token = ECHO_CHANNEL_CONTEXT.set(echo0_ctx)
    completed = False
    try:
        await handler(req, form_data, user=master_user)
        completed = True
    except Exception as exc:
        log.error(f"[ECHO-CHANNELS] Échec invocation Écho #0 ({chat.id}): {exc}", exc_info=True)
    finally:
        ECHO_CHANNEL_CONTEXT.reset(token)
        if completed:
            # Réponse publique d'Écho #0 terminée : non-lu pour tous les membres (aucune mention).
            await _record_channel_activity(chat.id, None, set())


async def _evaluate_partner_whisper(
    channel_id: str,
    master_uid: str,
    channel_title: str,
    member_uid: str,
    member_entry: Dict[str, Any],
) -> None:
    """Évalue silencieusement sous le quota de member_uid si sa Partenaire Écho #k doit chuchoter."""
    partner_cid = member_entry.get("partner_chat_id")
    if not partner_cid:
        return
    echo_number = int(member_entry.get("echo_number") or 1)
    digest = load_channel_public_digest_for_partner(master_uid, channel_id, max_messages=30)
    if not digest:
        return

    _, target_model = parse_model_policy(member_entry.get("cognitive_policy") or "AUTO:MODEL_APOLLO")
    thinking_level = member_entry.get("thinking_level") or CHANNEL_DEFAULT_THINKING_LEVEL
    max_tokens = int(member_entry.get("max_output_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS)

    prompt = (
        f"Tu es Écho #{echo_number}, partenaire privée de l'utilisateur dans le canal '{channel_title}'.\n"
        "Lis le condensé public ci-dessous. Si tu as une contribution précise à forte valeur ajoutée à lui proposer "
        "pour publication publique, passe should_whisper=true avec une justification brève et le texte proposé.\n"
        "Sinon, reste silencieuse (should_whisper=false).\n\n"
        f"Condensé public du canal :\n{digest}"
    )

    res = await EchoGeminiClient.call_distillation(
        prompt=prompt,
        __user__={"id": member_uid},
        __metadata__={"chat_id": partner_cid},
        is_json=True,
        max_tokens=max_tokens,
        target_model=target_model,
        response_schema=ChannelPartnerWhisperOutput,
        override_thinking=thinking_level,
    )
    if not (isinstance(res, dict) and res.get("should_whisper") is True):
        return
    proposed = str(res.get("proposed_public_message") or "").strip()
    if not proposed:
        return

    whisper = {
        "id": str(uuid.uuid4()),
        "rationale": str(res.get("rationale") or "").strip(),
        "proposed_message": proposed,
        "created_at": int(time.time()),
        "status": "pending",
    }
    EchoStateManager(user_id=member_uid, chat_id=partner_cid).save_session_setting(
        "active_whisper_json", json.dumps(whisper, ensure_ascii=False)
    )
    try:
        await get_window_manager().send_to_user(
            member_uid,
            {
                "type": "echo_channel_whisper",
                "channel_id": channel_id,
                "echo_number": echo_number,
                "whisper": whisper,
            },
        )
    except Exception as exc:
        log.debug(f"[ECHO-CHANNELS] Envoi whisper privé ignoré ({member_uid}): {exc}")


async def _on_debounce_expired(channel_id: str) -> None:
    state = _CHANNEL_DEBOUNCE_STATES.pop(channel_id, None)
    if not state:
        return
    chat = await Chats.get_chat_by_id(channel_id)
    if not chat or not is_channel_chat(chat.meta):
        return

    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    last_speaker_uid = str(state.get("last_speaker_uid") or "")
    last_message_id = str(state.get("last_message_id") or "")
    last_content = str(state.get("last_content") or "")
    signals = state.get("last_signals") or {}
    skip_echo0 = bool(state.get("skip_echo0"))
    app = state.get("app")

    tasks: List[Any] = []

    if (
        not skip_echo0
        and ch.get("echo0_mode") == "autonomous"
        and not signals.get("skip_sentinel_echo0")
        and not signals.get("direct_trigger_echo0")
    ):
        async def _run_echo0_if_needed() -> None:
            should_speak = await _evaluate_echo0_sentinel(chat.user_id, channel_id, last_content)
            if not should_speak:
                return
            speaker_obj = await Users.get_user_by_id(last_speaker_uid) if last_speaker_uid else None
            m_entry = members.get(last_speaker_uid) if isinstance(members.get(last_speaker_uid), dict) else {}
            echo_num = m_entry.get("echo_number") or 1
            role_label = (
                "Maître (Écho #1)"
                if last_speaker_uid == chat.user_id
                else f"Invité (Écho #{echo_num})"
            )
            await _trigger_echo0_turn(
                app,
                chat,
                speaker_uid=last_speaker_uid or chat.user_id,
                speaker_name=getattr(speaker_obj, "name", None) or last_speaker_uid or "Utilisateur",
                speaker_gender=getattr(speaker_obj, "gender", None) or "X",
                speaker_role_label=role_label,
                trigger_message_id=last_message_id,
                trigger_content=last_content,
            )

        tasks.append(_run_echo0_if_needed())

    for m_uid, m_entry in members.items():
        if not isinstance(m_entry, dict):
            continue
        if m_entry.get("status") != "joined" or not m_entry.get("is_echo_active"):
            continue
        if m_uid == last_speaker_uid or not m_entry.get("partner_chat_id"):
            continue
        tasks.append(
            _evaluate_partner_whisper(
                channel_id,
                chat.user_id,
                chat.title,
                m_uid,
                m_entry,
            )
        )

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def post_human_channel_message(
    request: Request,
    user: Any,
    channel_id: str,
    *,
    content: str,
    parent_id: Optional[str] = None,
    reply_to_id: Optional[str] = None,
    files: Optional[List[dict]] = None,
) -> Dict[str, Any]:
    """Persiste un message humain à identité forcée, applique la Suture Silencieuse et arme Écho."""
    chat = await _require_channel_chat(channel_id)
    member_entry = _require_joined_member(chat, user.id)
    ch = (chat.meta or {}).get("channel") or {}

    echo_num = int(member_entry.get("echo_number") or 1)
    gender = getattr(user, "gender", None) or "X"
    role_label = "Maître (Écho #1)" if user.id == chat.user_id else f"Invité (Écho #{echo_num})"
    now = int(time.time())
    msg_id = str(uuid.uuid4())

    reply_to_meta: Optional[dict] = None
    if reply_to_id:
        ref_msg = await Chats.get_message_by_id_and_message_id(channel_id, reply_to_id)
        if isinstance(ref_msg, dict):
            reply_to_meta = {
                "role": ref_msg.get("role"),
                **(ref_msg.get("meta") if isinstance(ref_msg.get("meta"), dict) else {}),
            }

    msg_meta = {
        "echo_number": echo_num,
        "speaker_gender": gender,
        "speaker_role_label": role_label,
    }
    if reply_to_id:
        msg_meta["reply_to_id"] = reply_to_id

    turn_data = await _append_message_to_chat_history(
        channel_id,
        msg_id,
        {
            "id": msg_id,
            "parentId": None,
            "childrenIds": [],
            "role": "user",
            "content": content,
            "files": files or [],
            "timestamp": now,
            "user_id": user.id,
            "user": {
                "id": user.id,
                "name": getattr(user, "name", None) or user.id,
                "gender": gender,
                "profile_image_url": getattr(user, "profile_image_url", None) or "",
            },
            "meta": msg_meta,
        },
    )

    echo0_ctx = _build_channel_ctx(
        role="echo_0",
        channel_id=channel_id,
        master_uid=chat.user_id,
        echo_number=0,
        owner_uid=chat.user_id,
        speaker_uid=user.id,
        speaker_name=getattr(user, "name", None) or user.id,
        speaker_gender=gender,
        speaker_role_label=role_label,
        thinking_level=ch.get("echo0_thinking", CHANNEL_DEFAULT_THINKING_LEVEL),
        max_output_tokens=int(ch.get("echo0_max_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS),
        model_policy=ch.get("echo0_policy", "AUTO:MODEL_ATHENA"),
    )

    seal_silent_channel_message(
        master_uid=chat.user_id,
        channel_id=channel_id,
        message_id=msg_id,
        text=content,
        speaker_name=getattr(user, "name", None) or user.id,
        speaker_gender=gender,
        role_label=role_label,
        parent_id=turn_data.get("parentId"),
        updated_at=now,
        is_partner_echo=False,
        channel_ctx=echo0_ctx,
    )

    await _emit_chat_messages_to_room(channel_id, turn_data, user_id=user.id)

    signals = parse_channel_message_signals(content, reply_to_meta=reply_to_meta)
    # Non-lu / cité : seules les mentions directes `@Nom` (id_type 'U') déclenchent le point « cité ».
    await _record_channel_activity(
        channel_id,
        user.id,
        {
            m.get("id")
            for m in signals.get("mentions", [])
            if str(m.get("id_type", "")).upper() == "U" and m.get("id")
        },
    )

    has_active_partners = any(
        isinstance(m, dict) and m.get("status") == "joined" and m.get("is_echo_active") and uid != user.id
        for uid, m in (ch.get("members") or {}).items()
    )

    if signals.get("direct_trigger_echo0"):
        _cancel_channel_debounce(channel_id)
        asyncio.create_task(
            _trigger_echo0_turn(
                request.app,
                chat,
                speaker_uid=user.id,
                speaker_name=getattr(user, "name", None) or user.id,
                speaker_gender=gender,
                speaker_role_label=role_label,
                trigger_message_id=msg_id,
                trigger_content=content,
            )
        )
        if has_active_partners:
            _arm_channel_debounce(
                request.app,
                channel_id,
                speaker_uid=user.id,
                message_id=msg_id,
                content=content,
                signals=signals,
                skip_echo0=True,
            )
    else:
        _arm_channel_debounce(
            request.app,
            channel_id,
            speaker_uid=user.id,
            message_id=msg_id,
            content=content,
            signals=signals,
            skip_echo0=False,
        )

    return {
        "status": "ok",
        "channel_id": channel_id,
        "message_id": msg_id,
        "direct_trigger_echo0": bool(signals.get("direct_trigger_echo0")),
    }


# ==============================================================================
# Partenaire Privée Écho #k — Historique & Publication 0-LLM (Contrat C3 + C5)
# ==============================================================================
async def get_partner_state(user: Any, channel_id: str) -> Dict[str, Any]:
    chat = await _require_channel_chat(channel_id)
    member_entry = _require_joined_member(chat, user.id)
    partner_cid = member_entry.get("partner_chat_id")
    echo_number = int(member_entry.get("echo_number") or 1)
    if not partner_cid:
        raise HTTPException(status_code=404, detail="Conversation partenaire introuvable.")

    partner_chat = await Chats.get_chat_by_id(partner_cid)
    messages_list: List[Dict[str, Any]] = []
    if partner_chat and isinstance(partner_chat.chat, dict):
        msgs_map = ((partner_chat.chat.get("history") or {}).get("messages") or {})
        messages_list = sorted(
            [m for m in msgs_map.values() if isinstance(m, dict)],
            key=lambda m: m.get("timestamp") or 0,
        )

    raw_whisper = EchoStateManager(user_id=user.id, chat_id=partner_cid).get_session_setting(
        "active_whisper_json"
    )
    active_whisper = None
    if raw_whisper:
        try:
            parsed = json.loads(raw_whisper)
            if isinstance(parsed, dict) and parsed.get("status") == "pending":
                active_whisper = parsed
        except Exception:
            pass

    return {
        "channel_id": channel_id,
        "partner_chat_id": partner_cid,
        "echo_number": echo_number,
        "messages": messages_list,
        "active_whisper": active_whisper,
    }


async def interact_with_partner_echo(
    request: Request,
    user: Any,
    channel_id: str,
    *,
    action: str,
    whisper_id: Optional[str] = None,
    content: Optional[str] = None,
) -> Dict[str, Any]:
    """Exécute publish (0-LLM, 0 boucle), dismiss, reply ou draft (« Réponds pour moi ») sur la Partenaire Écho #k."""
    act = (action or "").strip().lower()
    if act not in {"publish", "dismiss", "reply", "draft"}:
        raise HTTPException(status_code=400, detail="Action partenaire invalide ('publish'|'dismiss'|'reply'|'draft').")

    chat = await _require_channel_chat(channel_id)
    member_entry = _require_joined_member(chat, user.id)
    partner_cid = member_entry.get("partner_chat_id")
    echo_number = int(member_entry.get("echo_number") or 1)
    if not partner_cid:
        raise HTTPException(status_code=404, detail="Conversation partenaire introuvable.")

    state_mgr = EchoStateManager(user_id=user.id, chat_id=partner_cid)
    raw_whisper = state_mgr.get_session_setting("active_whisper_json")
    active_whisper: Optional[Dict[str, Any]] = None
    if raw_whisper:
        try:
            parsed = json.loads(raw_whisper)
            if isinstance(parsed, dict):
                active_whisper = parsed
        except Exception:
            pass

    if act == "dismiss":
        state_mgr.save_session_setting("active_whisper_json", "")
        return {"status": "dismissed", "channel_id": channel_id, "whisper_id": whisper_id}

    if act == "publish":
        pub_text = (content or "").strip()
        if not pub_text and active_whisper:
            pub_text = str(active_whisper.get("proposed_message") or "").strip()
        if not pub_text:
            raise HTTPException(status_code=400, detail="Aucun texte à publier.")

        state_mgr.save_session_setting("active_whisper_json", "")
        now = int(time.time())
        msg_id = str(uuid.uuid4())
        user_name = getattr(user, "name", None) or user.id
        gender = getattr(user, "gender", None) or "X"

        turn_data = await _append_message_to_chat_history(
            channel_id,
            msg_id,
            {
                "id": msg_id,
                "parentId": None,
                "childrenIds": [],
                "role": "assistant",
                "model": "echo_orchestrator",
                "modelName": f"Écho #{echo_number} (pour {user_name})",
                "content": pub_text,
                "done": True,
                "timestamp": now,
                "user_id": user.id,
                "meta": {
                    "is_partner_echo": True,
                    "echo_number": echo_number,
                    "partner_owner_id": user.id,
                    "partner_owner_name": user_name,
                },
            },
        )

        seal_silent_channel_message(
            master_uid=chat.user_id,
            channel_id=channel_id,
            message_id=msg_id,
            text=pub_text,
            speaker_name=user_name,
            speaker_gender=gender,
            role_label="",
            parent_id=turn_data.get("parentId"),
            updated_at=now,
            is_partner_echo=True,
            echo_number=echo_number,
        )

        await _emit_chat_messages_to_room(channel_id, turn_data, user_id=user.id)
        # Publication de Partenaire : non-lu pour les autres membres, sans mention.
        await _record_channel_activity(channel_id, user.id, set())
        return {
            "status": "published",
            "channel_id": channel_id,
            "message_id": msg_id,
            "echo_number": echo_number,
        }

    if act == "draft":
        # « Réponds pour moi » : Écho #k rédige une intervention publique soumise à validation Oui/Ignorer.
        # Aucune garde is_echo_active (veille autonome uniquement) ; aucun message écrit dans le chat compagnon.
        hint = (content or "").strip()
        digest = load_channel_public_digest_for_partner(chat.user_id, channel_id, max_messages=30)
        if not digest:
            raise HTTPException(status_code=400, detail="Aucun message public dans le canal à partir duquel rédiger.")

        _, target_model = parse_model_policy(member_entry.get("cognitive_policy") or "AUTO:MODEL_APOLLO")
        thinking_level = member_entry.get("thinking_level") or CHANNEL_DEFAULT_THINKING_LEVEL
        max_tokens = int(member_entry.get("max_output_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS)

        owner_name = getattr(user, "name", None) or user.id
        prompt = (
            f"Tu es Écho #{echo_number}, partenaire privée de {owner_name} "
            f"dans le canal '{chat.title}'.\n"
            f"Rédige l'intervention publique que {owner_name} postera dans le canal, "
            f"à la première personne de {owner_name}, concise, en Markdown simple, "
            "sans préambule ni méta-commentaire.\n\n"
            f"Condensé public du canal :\n{digest}"
        )
        if hint:
            prompt += f"\n\nConsigne de l'utilisateur : {hint}"

        ai_text = await EchoGeminiClient.call_distillation(
            prompt=prompt,
            __user__={"id": user.id},
            __metadata__={"chat_id": partner_cid},
            is_json=False,
            max_tokens=max_tokens,
            target_model=target_model,
            override_thinking=thinking_level,
        )
        proposed = str(ai_text or "").strip()
        if not proposed:
            raise HTTPException(status_code=502, detail="Écho n'a pas pu rédiger de brouillon.")

        whisper = {
            "id": str(uuid.uuid4()),
            "rationale": "Rédigé à votre demande",
            "proposed_message": proposed,
            "created_at": int(time.time()),
            "status": "pending",
            "source": "draft",
        }
        state_mgr.save_session_setting("active_whisper_json", json.dumps(whisper, ensure_ascii=False))
        try:
            await get_window_manager().send_to_user(
                user.id,
                {
                    "type": "echo_channel_whisper",
                    "channel_id": channel_id,
                    "echo_number": echo_number,
                    "whisper": whisper,
                },
            )
        except Exception as exc:
            log.debug(f"[ECHO-CHANNELS] Push echo_channel_whisper (draft) ignoré ({channel_id}): {exc}")
        return {
            "status": "drafted",
            "channel_id": channel_id,
            "echo_number": echo_number,
            "whisper": whisper,
        }

    # action == "reply" : dialogue privé avec Écho #k sous le quota de user
    reply_text = (content or "").strip()
    if not reply_text:
        raise HTTPException(status_code=400, detail="Le contenu du message privé est requis.")

    now = int(time.time())
    u_msg_id = str(uuid.uuid4())
    await _append_message_to_chat_history(
        partner_cid,
        u_msg_id,
        {
            "id": u_msg_id,
            "parentId": None,
            "childrenIds": [],
            "role": "user",
            "content": reply_text,
            "timestamp": now,
            "user_id": user.id,
        },
    )

    digest = load_channel_public_digest_for_partner(chat.user_id, channel_id, max_messages=30)
    _, target_model = parse_model_policy(member_entry.get("cognitive_policy") or "AUTO:MODEL_APOLLO")
    thinking_level = member_entry.get("thinking_level") or CHANNEL_DEFAULT_THINKING_LEVEL
    max_tokens = int(member_entry.get("max_output_tokens") or CHANNEL_DEFAULT_MAX_OUTPUT_TOKENS)

    prompt = (
        f"Tu es Écho #{echo_number}, partenaire privée de {getattr(user, 'name', None) or user.id} "
        f"dans le canal '{chat.title}'.\n"
        "Réponds directement en privé à son message en t'appuyant sur le condensé public du canal.\n\n"
        f"Condensé public du canal :\n{digest or '(aucun message public)'}\n\n"
        f"Message privé de l'utilisateur :\n{reply_text}"
    )

    ai_text = await EchoGeminiClient.call_distillation(
        prompt=prompt,
        __user__={"id": user.id},
        __metadata__={"chat_id": partner_cid},
        is_json=False,
        max_tokens=max_tokens,
        target_model=target_model,
        override_thinking=thinking_level,
    )
    answer = str(ai_text or "").strip() or "(Aucune réponse générée)"
    a_msg_id = str(uuid.uuid4())
    await _append_message_to_chat_history(
        partner_cid,
        a_msg_id,
        {
            "id": a_msg_id,
            "parentId": u_msg_id,
            "childrenIds": [],
            "role": "assistant",
            "model": "echo_orchestrator",
            "content": answer,
            "done": True,
            "timestamp": int(time.time()),
            "user_id": user.id,
        },
    )
    return {
        "status": "replied",
        "channel_id": channel_id,
        "partner_chat_id": partner_cid,
        "reply": answer,
        "message_id": a_msg_id,
    }
