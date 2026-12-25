# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Channels Service
author: Wilfried BARNAVON
version: 6.67.0.1
description: Service métier souverain des Canaux ECHO Multi-Utilisateurs (persistance Chat.meta['channel'] + AccessGrants, suture silencieuse, debounce dynamique, sentinelle Écho #0 et Partenaires privées Écho #k).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.67.0.1: Propagation de user_message dans le debounce autonome Écho #0 et journalisation des verdicts/erreurs sentinelle post-debounce.
# 6.65.3.1: Sentinelles agnostiques ROLE_DISTILL avec system_instruction <MPSI> (SYS_CHANNEL_*), qualification turn_status hors-bande et invalidation cache session.
# 6.65.2.1: Mutualisation de _purge_qdrant_chat_points sur echo_http.get_internal_http_client() (timeout=3.0) et retrait de import httpx.
# 6.51.3.3: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.
# 6.39.5.1: Propagation de user_message=persisted["user_message"] vers _trigger_echo0_turn dans post_human_channel_message (accès aux fichiers/images par new_context_filter).

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import shutil
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set

from fastapi import HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from starlette.datastructures import Headers

from open_webui.echo.http_utils import resolve_api_lang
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
    CHANNEL_MAX_DEBOUNCE_WAIT_SEC,
    CHANNEL_MAX_MEMBERS,
    ECHO_CHANNEL_CONTEXT,
    invalidate_channel_session_cache,
    load_channel_public_digest_for_partner,
    parse_channel_message_signals,
    seal_silent_channel_message,
)
from echo_constants import (  # type: ignore
    COLLECTION_SESSION_RAG,
    ECHO_QDRANT_URL,
)
from engines import dispatch_distillation  # type: ignore
from engines.specs import LANE_INTERACTIVE  # type: ignore
from echo_i18n import t  # type: ignore
from echo_http import get_internal_http_client  # type: ignore
from echo_paths import get_echo_session_db_path  # type: ignore
from echo_prompts import SYS_CHANNEL_PARTNER_WHISPER, SYS_CHANNEL_SENTINEL_ECHO0  # type: ignore
from echo_protocol import ChannelPartnerWhisperOutput, ChannelSentinelOutput  # type: ignore
from echo_state_manager import EchoStateManager  # type: ignore
from echo_window_manager import get_window_manager  # type: ignore

log = logging.getLogger("echo.channels_service")

_ALLOWED_MODES = {"mention", "autonomous"}
_ACTIVE_MEMBER_STATUSES = {"pending", "joined"}

# Registre mémoire des timers de debounce par channel_id
_CHANNEL_DEBOUNCE_STATES: Dict[str, Dict[str, Any]] = {}

# Verrous de sérialisation des tours Orchestrateur par conversation partenaire (partner_cid)
_PARTNER_TURN_LOCKS: Dict[str, asyncio.Lock] = {}


def _get_partner_turn_lock(partner_cid: str) -> asyncio.Lock:
    """Retourne le verrou asyncio sérialisant les tours Écho #k d'un même partner_cid."""
    lock = _PARTNER_TURN_LOCKS.get(partner_cid)
    if lock is None:
        lock = asyncio.Lock()
        _PARTNER_TURN_LOCKS[partner_cid] = lock
    return lock


def _build_internal_request(app: Any, token: Optional[str] = None) -> Request:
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
    req.state.token = (
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        if token
        else None
    )
    req.state.enable_api_keys = False
    return req


def _build_internal_prompt_variables(user_name: Optional[str] = None) -> Dict[str, str]:
    """Construit les variables temporelles et identitaires pour CHAT_COMPLETION_HANDLER."""
    now_dt = datetime.now().astimezone()
    tz_name = os.environ.get("TZ") or str(now_dt.tzinfo or "UTC")
    return {
        "{{USER_NAME}}": (user_name or "Utilisateur").strip() or "Utilisateur",
        "{{CURRENT_DATETIME}}": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "{{CURRENT_DATE}}": now_dt.strftime("%Y-%m-%d"),
        "{{CURRENT_TIME}}": now_dt.strftime("%H:%M:%S"),
        "{{CURRENT_WEEKDAY}}": now_dt.strftime("%A"),
        "{{CURRENT_TIMEZONE}}": tz_name,
    }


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
    lang: Optional[str] = None,
) -> str:
    """Crée la conversation compagnon interne isolée sous member_user pour Écho #k."""
    eff_lang = lang or resolve_api_lang(None, member_user)
    partner_cid = str(uuid.uuid4())
    now = int(time.time())
    await Chats.insert_new_chat(
        partner_cid,
        member_user.id,
        ChatForm(
            chat={
                "id": partner_cid,
                "title": t(
                    "echo.be.channels.partner_chat_title",
                    eff_lang,
                    num=echo_number,
                    title=channel_title,
                ),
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
    client = get_internal_http_client()
    for collection in collections:
        try:
            await client.post(
                f"{base_url}/collections/{collection}/points/delete?wait=true",
                json=payload,
                timeout=3.0,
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
    _PARTNER_TURN_LOCKS.pop(partner_cid, None)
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
    invalidate_channel_session_cache(partner_cid)
    await _purge_qdrant_chat_points(target_uid, partner_cid, [COLLECTION_SESSION_RAG])


async def _require_channel_chat(
    channel_id: str,
    lang: Optional[str] = None,
) -> ChatModel:
    chat = await Chats.get_chat_by_id(channel_id)
    if not chat or not is_channel_chat(chat.meta):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=t("echo.be.channels.not_found", lang),
        )
    return chat


def _require_joined_member(
    chat: ChatModel,
    user_id: str,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    entry = members.get(user_id)
    if not isinstance(entry, dict) or entry.get("status") != "joined":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=t("echo.be.channels.active_members_only", lang),
        )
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


async def _get_user_channel_chats(user_id: str) -> List[ChatModel]:
    """Retourne les canaux ECHO accessibles (AccessGrants) ou possédés par user_id."""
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
        return []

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
        return []

    return await Chats.get_chat_list_by_chat_ids(all_ids, limit=200)


async def broadcast_member_profile_update(user_id: str) -> int:
    """Rediffuse echo_channel_state aux canaux actifs d'un utilisateur après mise à jour de son profil."""
    chats = await _get_user_channel_chats(user_id)
    notified = 0
    for chat in chats:
        if not is_channel_chat(chat.meta):
            continue
        ch = (chat.meta or {}).get("channel") or {}
        members = ch.get("members") or {}
        entry = members.get(user_id)
        if chat.user_id != user_id and (not isinstance(entry, dict) or entry.get("status") != "joined"):
            continue
        _sync_wm_members(chat.id, ch)
        await _broadcast_channel_state(chat)
        notified += 1
    return notified


async def list_user_channels_and_invites(user_id: str) -> Dict[str, Any]:
    """Liste les canaux rejoints et invitations pendantes via AccessGrants ('echo_channel')."""
    chats = await _get_user_channel_chats(user_id)
    if not chats:
        return {"channels": [], "invites": []}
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


async def get_channel_state(
    user: Any,
    channel_id: str,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    if not await Chats.has_chat_access(channel_id, user=user, permission="read", chat=chat):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=t("echo.be.channels.access_denied", eff_lang),
        )
    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    my_entry = members.get(user.id)
    if chat.user_id != user.id and (
        not isinstance(my_entry, dict) or my_entry.get("status") not in _ACTIVE_MEMBER_STATUSES
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=t("echo.be.channels.access_denied", eff_lang),
        )
    _sync_wm_members(channel_id, ch)
    users_map = await _load_users_map([chat.user_id, *list(members.keys())])
    return _build_channel_state_payload(chat, users_map, requester_uid=user.id)


async def mark_channel_read(
    user: Any,
    channel_id: str,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Avance le curseur de lecture serveur du membre (sans toucher Chat.updated_at)."""
    eff_lang = lang or resolve_api_lang(None, user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    _require_joined_member(chat, user.id, lang=eff_lang)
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
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, master_user)
    clean_title = (title or "").strip() or t("echo.be.channels.default_title", eff_lang)
    mode = (echo0_mode or "mention").strip().lower()
    if mode not in _ALLOWED_MODES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.channels.invalid_echo0_mode", eff_lang),
        )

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
            detail=t("echo.be.channels.max_members_limit", eff_lang, max=CHANNEL_MAX_MEMBERS),
        )

    channel_id = str(uuid.uuid4())
    now = int(time.time())
    partner_cid = await _create_partner_chat(
        master_user, channel_id, master_user.id, clean_title, echo_number=1, lang=eff_lang
    )

    channel_meta = {
        "echo0_mode": mode,
        "next_echo_number": 2,
        "members": {
            master_user.id: {
                "role": "master",
                "status": "joined",
                "echo_number": 1,
                "partner_chat_id": partner_cid,
                "is_echo_active": False,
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
    )
    EchoStateManager(user_id=master_user.id, chat_id=channel_id).save_session_setting(
        "channel_ctx_json", json.dumps(echo0_ctx, ensure_ascii=False)
    )

    await AccessGrants.grant_access("echo_channel", channel_id, "user", master_user.id, "read")
    await AccessGrants.grant_access("echo_channel", channel_id, "user", master_user.id, "write")
    _sync_wm_members(channel_id, channel_meta)

    if clean_invites:
        await invite_members(master_user, channel_id, clean_invites, lang=eff_lang)

    return await get_channel_state(master_user, channel_id, lang=eff_lang)


async def invite_members(
    master_user: Any,
    channel_id: str,
    user_ids: List[str],
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, master_user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    if chat.user_id != master_user.id:
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.channels.only_master_invite", eff_lang),
        )

    candidates = list(
        dict.fromkeys(
            str(uid).strip() for uid in (user_ids or []) if uid and str(uid).strip() != master_user.id
        )
    )
    users_map = await _load_users_map(candidates)
    valid_uids = [uid for uid in candidates if uid in users_map]
    if not valid_uids:
        return await get_channel_state(master_user, channel_id, lang=eff_lang)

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
                    detail=t("echo.be.channels.max_capacity_reached", eff_lang, max=CHANNEL_MAX_MEMBERS),
                )
            active_count += 1
            members[uid] = {
                "role": "member",
                "status": "pending",
                "echo_number": None,
                "partner_chat_id": None,
                "is_echo_active": False,
                "invited_at": now,
                "updated_at": now,
            }
            newly_invited.append(uid)
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _mutate)
    if updated_chat is None:
        raise HTTPException(status_code=404, detail=t("echo.be.channels.not_found", eff_lang))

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
    return await get_channel_state(master_user, channel_id, lang=eff_lang)


async def respond_to_invite(
    user: Any,
    channel_id: str,
    accept: bool,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    ch = (chat.meta or {}).get("channel") or {}
    members = ch.get("members") or {}
    my_entry = members.get(user.id)
    if not isinstance(my_entry, dict) or my_entry.get("status") != "pending":
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.channels.no_pending_invite", eff_lang),
        )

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
            raise HTTPException(
                status_code=409,
                detail=t("echo.be.channels.invite_expired_or_handled", eff_lang),
            )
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
        raise HTTPException(status_code=404, detail=t("echo.be.channels.not_found", eff_lang))

    echo_num = int(allocated["echo_number"])
    partner_cid = await _create_partner_chat(
        user, channel_id, chat.user_id, chat.title, echo_number=echo_num, lang=eff_lang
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
    return await get_channel_state(user, channel_id, lang=eff_lang)


async def update_channel_settings(
    actor: Any,
    channel_id: str,
    updates: Dict[str, Any],
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, actor)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    _require_joined_member(chat, actor.id, lang=eff_lang)

    master_keys = {"echo0_mode"}
    if any(k in updates and updates[k] is not None for k in master_keys) and actor.id != chat.user_id:
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.channels.only_master_echo0_settings", eff_lang),
        )

    if updates.get("echo0_mode") is not None and updates["echo0_mode"] not in _ALLOWED_MODES:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.channels.invalid_echo0_mode_short", eff_lang),
        )

    now = int(time.time())

    def _mutate(meta: dict) -> dict:
        ch = meta.setdefault("channel", {})
        if updates.get("echo0_mode") is not None:
            ch["echo0_mode"] = updates["echo0_mode"]

        entry = ch.setdefault("members", {}).get(actor.id)
        if isinstance(entry, dict):
            if updates.get("is_echo_active") is not None:
                entry["is_echo_active"] = bool(updates["is_echo_active"])
            entry["updated_at"] = now
        return meta

    updated_chat = await _update_chat_meta_atomic(channel_id, _mutate)
    if updated_chat is None:
        raise HTTPException(status_code=404, detail=t("echo.be.channels.not_found", eff_lang))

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
        )
        EchoStateManager(user_id=actor.id, chat_id=my_after["partner_chat_id"]).save_session_setting(
            "channel_ctx_json", json.dumps(p_ctx, ensure_ascii=False)
        )

    await _broadcast_channel_state(updated_chat)
    return await get_channel_state(actor, channel_id, lang=eff_lang)


async def remove_or_leave_member(
    actor: Any,
    channel_id: str,
    target_uid: str,
    redis_client: Any = None,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, actor)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    is_self_leave = actor.id == target_uid
    if is_self_leave:
        if target_uid == chat.user_id:
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.channels.master_cannot_leave", eff_lang),
            )
        _require_joined_member(chat, actor.id, lang=eff_lang)
    else:
        if actor.id != chat.user_id:
            raise HTTPException(
                status_code=403,
                detail=t("echo.be.channels.only_master_remove", eff_lang),
            )
        if target_uid == chat.user_id:
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.channels.master_cannot_self_evict", eff_lang),
            )

    removed: Dict[str, Any] = {}

    def _mutate(meta: dict) -> dict:
        members = meta.setdefault("channel", {}).setdefault("members", {})
        entry = members.pop(target_uid, None)
        if not isinstance(entry, dict):
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.channels.member_not_found", eff_lang),
            )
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
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, master_user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    if chat.user_id != master_user.id:
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.channels.only_master_delete", eff_lang),
        )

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
    invalidate_channel_session_cache(channel_id)

    await _purge_qdrant_chat_points(
        chat.user_id,
        channel_id,
        [COLLECTION_SESSION_RAG],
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
    user_message: Optional[Dict[str, Any]] = None,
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
        existing["last_user_message"] = user_message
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
            "last_user_message": user_message,
            "app": app,
        }
        delay = CHANNEL_DEBOUNCE_SEC

    _schedule_debounce_task(channel_id, delay)


async def _append_message_to_chat_history(
    channel_id: str,
    message_id: str,
    message_payload: Dict[str, Any],
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Ajoute atomiquement un message dans ChatMessage et met à jour les métadonnées de Chat."""
    async with Chats._chat_transaction(channel_id) as (session, chat_item):
        if chat_item is None:
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.common.conversation_not_found", lang),
            )

        requested_parent = message_payload.get("parentId")
        current_id = chat_item.current_message_id
        lookup_ids = list({x for x in (message_id, requested_parent, current_id) if x})
        existing_msgs = await ChatMessages.get_messages_map_by_message_ids(channel_id, lookup_ids, db=session) or {}
        history: Dict[str, Any] = {"currentId": current_id, "messages": dict(existing_msgs)}
        messages = history["messages"]

        parent_id = requested_parent
        if parent_id is None:
            if current_id and current_id in messages:
                parent_id = current_id
        elif parent_id not in messages:
            parent_id = current_id if current_id in messages else None

        msg = {**message_payload, "id": message_id, "parentId": parent_id}
        saved_msg = Chats.upsert_message_to_history(history, message_id, msg)
        await ChatMessages.upsert_message(
            message_id,
            channel_id,
            saved_msg.get("user_id") or chat_item.user_id,
            saved_msg,
            db=session,
        )
        if parent_id and parent_id in messages:
            parent_msg = messages[parent_id]
            await ChatMessages.upsert_message(
                parent_id,
                channel_id,
                parent_msg.get("user_id") or chat_item.user_id,
                parent_msg,
                db=session,
            )

        if isinstance(chat_item.chat, dict) and ("history" in chat_item.chat or "messages" in chat_item.chat):
            chat_item.chat = Chats._without_history(chat_item.chat)
            flag_modified(chat_item, "chat")
        chat_item.current_message_id = history.get("currentId")
        chat_item.updated_at = int(time.time())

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
    """Interroge la sentinelle ROLE_DISTILL (repli auto MODEL_ZEPHYR) sous le quota du Maître."""
    digest = load_channel_public_digest_for_partner(master_uid, channel_id, max_messages=15)
    prompt = (
        f"Contexte récent du canal :\n{digest or '(vide)'}\n\n"
        f"Dernier message humain :\n{last_content}"
    )
    res = await dispatch_distillation(
        prompt=prompt,
        __user__={"id": master_uid},
        __metadata__={"chat_id": channel_id},
        is_json=True,
        max_tokens=2048,
        system_instruction=SYS_CHANNEL_SENTINEL_ECHO0,
        response_schema=ChannelSentinelOutput,
        override_thinking="minimal",
        lane=LANE_INTERACTIVE,
    )
    if not isinstance(res, dict) or "speak" not in res:
        log.warning(f"[ECHO-CHANNELS] Sentinelle Écho #0 réponse vide ou invalide ({channel_id}).")
        return False
    should_speak = res.get("speak") is True
    reason = str(res.get("reason") or "").strip()
    log.info(
        f"[ECHO-CHANNELS] Sentinelle Écho #0 ({channel_id}): speak={should_speak}"
        + (f" reason={reason!r}" if reason else "")
    )
    return should_speak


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
    automation_id: Optional[str] = None,
    user_message: Optional[Dict[str, Any]] = None,
    request_token: Optional[str] = None,
) -> Optional[str]:
    """Invoque Écho #0 via CHAT_COMPLETION_HANDLER sous master_user avec ContextVar canal."""
    handler = getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None)
    if handler is None:
        log.warning("[ECHO-CHANNELS] CHAT_COMPLETION_HANDLER absent; tour Écho #0 ignoré.")
        return None
    master_user = await Users.get_user_by_id(chat.user_id)
    if master_user is None:
        return None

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
    )
    EchoStateManager(user_id=chat.user_id, chat_id=chat.id).save_session_setting(
        "channel_ctx_json", json.dumps(echo0_ctx, ensure_ascii=False)
    )

    model_id = _resolve_orchestrator_model_id(app)
    asst_msg_id = str(uuid.uuid4())
    asst_meta: Dict[str, Any] = {"is_echo0": True}
    if automation_id:
        asst_meta["automation_id"] = automation_id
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
            "meta": asst_meta,
        },
    )
    await _emit_chat_messages_to_room(chat.id, turn_data, user_id=master_user.id)

    form_data: Dict[str, Any] = {
        "model": model_id,
        "messages": [{"role": "user", "content": trigger_content}],
        "stream": True,
        "chat_id": chat.id,
        "session_id": (
            f"automation:{automation_id}"
            if automation_id
            else f"echo-channel:{chat.id}"
        ),
        "id": asst_msg_id,
        "assistant_message_id": asst_msg_id,
        "variables": _build_internal_prompt_variables(speaker_name),
    }
    if automation_id:
        form_data["automation_id"] = automation_id
    if user_message is not None:
        form_data["user_message"] = user_message
    req = _build_internal_request(app, token=request_token)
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
    return asst_msg_id if completed else None


_REASONING_DETAILS_RE = re.compile(
    r"<details\b[^>]*\btype=[\"']reasoning[\"'][^>]*>.*?</details>",
    re.DOTALL | re.IGNORECASE,
)
_THINK_TAG_RE = re.compile(
    r"<(?:think|thought)\b[^>]*>.*?</(?:think|thought)>",
    re.DOTALL | re.IGNORECASE,
)


def _extract_assistant_message_text(msg: Optional[dict]) -> str:
    """Extrait le texte public propre d'un message assistant Open WebUI (sans blocs de raisonnement)."""
    if not isinstance(msg, dict):
        return ""

    raw_text = ""
    content = msg.get("content")
    if isinstance(content, str):
        raw_text = content
    elif isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                t = part.get("text")
                if isinstance(t, str):
                    chunks.append(t)
        raw_text = "\n".join(chunks)

    if not raw_text.strip():
        output = msg.get("output")
        if isinstance(output, list):
            out_chunks: List[str] = []
            for item in output:
                if not isinstance(item, dict) or item.get("type") != "message":
                    continue
                parts = item.get("content")
                if not isinstance(parts, list):
                    continue
                for part in parts:
                    if not isinstance(part, dict):
                        continue
                    ptype = part.get("type")
                    if ptype in ("output_text", "text"):
                        t = part.get("text")
                        if isinstance(t, str):
                            out_chunks.append(t)
            raw_text = "\n".join(out_chunks)

    cleaned = _REASONING_DETAILS_RE.sub("", raw_text)
    cleaned = _THINK_TAG_RE.sub("", cleaned)
    return cleaned.strip()


def _is_pipe_error_output(msg: Optional[dict], text: str) -> bool:
    """Qualifie une sortie d'erreur du Pipe ou d'Open WebUI (champ error, préfixe ❌ ou notice auth)."""
    if isinstance(msg, dict) and bool(msg.get("error")):
        return True
    clean_text = (text or "").lstrip()
    return clean_text.startswith(("❌", "🔐")) or ("Authentification LLM Requise" in (text or ""))


async def _run_partner_orchestrator_turn(
    app: Any,
    chat: ChatModel,
    member_user: Any,
    member_entry: Dict[str, Any],
    *,
    action: str,
    prompt_text: str,
    hidden_prompt: bool = False,
    display_label: str = "",
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Exécute un tour complet Écho #k via CHAT_COMPLETION_HANDLER sur le chat compagnon isolé."""
    eff_lang = lang or resolve_api_lang(None, member_user)
    handler = getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None)
    if handler is None:
        if action in ("reply", "draft"):
            raise HTTPException(
                status_code=503,
                detail=t("echo.be.channels.orchestrator_unavailable", eff_lang),
            )
        return {"text": "", "message_id": None, "has_error": True}

    partner_cid = member_entry.get("partner_chat_id")
    if not partner_cid:
        if action in ("reply", "draft"):
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.channels.partner_chat_not_found", eff_lang),
            )
        return {"text": "", "message_id": None, "has_error": True}

    echo_number = int(member_entry.get("echo_number") or 1)
    role_label = (
        "Maître (Écho #1)"
        if member_user.id == chat.user_id
        else f"Invité (Écho #{echo_number})"
    )

    async with _get_partner_turn_lock(partner_cid):
        partner_ctx = _build_partner_ctx(
            channel_id=chat.id,
            master_uid=chat.user_id,
            partner_cid=partner_cid,
            echo_number=echo_number,
            member_user=member_user,
            role_label=role_label,
        )
        EchoStateManager(user_id=member_user.id, chat_id=partner_cid).save_session_setting(
            "channel_ctx_json", json.dumps(partner_ctx, ensure_ascii=False)
        )

        model_id = _resolve_orchestrator_model_id(app)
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
                "content": prompt_text,
                "timestamp": now,
                "user_id": member_user.id,
                "meta": {
                    "partner_action": action,
                    "hidden_prompt": bool(hidden_prompt),
                    "display_label": display_label,
                },
            },
        )

        asst_msg_id = str(uuid.uuid4())
        await _append_message_to_chat_history(
            partner_cid,
            asst_msg_id,
            {
                "id": asst_msg_id,
                "parentId": u_msg_id,
                "childrenIds": [],
                "role": "assistant",
                "content": "",
                "done": False,
                "model": model_id,
                "timestamp": now,
                "user_id": member_user.id,
                "meta": {
                    "partner_action": action,
                    "is_partner_echo": True,
                    "echo_number": echo_number,
                },
            },
        )

        req = _build_internal_request(app)
        req.state.internal = True
        form_data = {
            "model": model_id,
            "messages": [{"role": "user", "content": prompt_text}],
            "stream": True,
            "chat_id": partner_cid,
            "session_id": f"echo-partner:{partner_cid}",
            "id": asst_msg_id,
            "assistant_message_id": asst_msg_id,
            "variables": _build_internal_prompt_variables(getattr(member_user, "name", None) or member_user.id),
        }

        token = ECHO_CHANNEL_CONTEXT.set(partner_ctx)
        try:
            await handler(req, form_data, user=member_user)
        finally:
            ECHO_CHANNEL_CONTEXT.reset(token)

        saved_msg = await Chats.get_message_by_id_and_message_id(partner_cid, asst_msg_id)
        extracted_text = _extract_assistant_message_text(saved_msg)
        turn_failed = partner_ctx.get("turn_status") == "error"
        if not turn_failed:
            try:
                turn_failed = EchoStateManager(member_user.id, partner_cid).get_session_setting("last_turn_status") == "error"
            except Exception:
                turn_failed = False
        has_error = turn_failed or _is_pipe_error_output(saved_msg, extracted_text)
        if isinstance(saved_msg, dict) and saved_msg.get("error") and action in ("draft", "whisper"):
            text = ""
        else:
            text = extracted_text

    return {
        "text": text,
        "message_id": asst_msg_id,
        "user_message_id": u_msg_id,
        "has_error": has_error,
    }


async def _evaluate_partner_whisper(
    app: Any,
    channel_id: str,
    master_uid: str,
    channel_title: str,
    member_uid: str,
    member_entry: Dict[str, Any],
) -> None:
    """Sentinelle rapide ROLE_DISTILL puis rédaction outillée sur le chat compagnon Écho #k."""
    partner_cid = member_entry.get("partner_chat_id")
    if not partner_cid:
        return
    echo_number = int(member_entry.get("echo_number") or 1)
    digest = load_channel_public_digest_for_partner(master_uid, channel_id, max_messages=30)
    if not digest:
        return

    member_user = await Users.get_user_by_id(member_uid)
    owner_name = (
        (getattr(member_user, "name", None) if member_user is not None else None)
        or str(member_entry.get("name") or member_uid)
    )
    sys_prompt = SYS_CHANNEL_PARTNER_WHISPER.format(
        echo_number=echo_number,
        owner_name=owner_name,
    )
    sentinel_prompt = f"Canal : '{channel_title}'\n\nCondensé public du canal :\n{digest}"

    res = await dispatch_distillation(
        prompt=sentinel_prompt,
        __user__={"id": member_uid},
        __metadata__={"chat_id": partner_cid},
        is_json=True,
        max_tokens=2048,
        system_instruction=sys_prompt,
        response_schema=ChannelPartnerWhisperOutput,
        override_thinking="minimal",
        lane=LANE_INTERACTIVE,
    )
    if not (isinstance(res, dict) and res.get("should_whisper") is True):
        return

    rationale = str(res.get("rationale") or "").strip()
    proposed = ""

    # Étape 2 : Rédaction outillée sur partner_cid via CHAT_COMPLETION_HANDLER
    if app is not None and getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None) is not None:
        try:
            chat = await Chats.get_chat_by_id(channel_id)
            if chat is not None and member_user is not None:
                draft_prompt = (
                    f"DIRECTIVE : La veille d'Écho #{echo_number} a détecté une opportunité d'intervention "
                    f"pertinente pour {owner_name} dans le canal '{channel_title}'"
                    + (f" ({rationale})" if rationale else "")
                    + ". Le Modèle PEUT consulter en lecture seule les Méta-Artéfacts, Skills, RAG personnel ou "
                    "du canal et la recherche Web pour vérifier les faits si nécessaire. "
                    f"Le Modèle DOIT formuler directement l'intervention publique concise prête à être publiée au nom "
                    f"de {owner_name}, en Markdown simple, sans aucun préambule ni méta-commentaire."
                )
                member_lang = resolve_api_lang(None, member_user)
                turn = await _run_partner_orchestrator_turn(
                    app,
                    chat,
                    member_user,
                    member_entry,
                    action="whisper",
                    prompt_text=draft_prompt,
                    hidden_prompt=True,
                    display_label=t("echo.be.channels.whisper_display_label", member_lang),
                    lang=member_lang,
                )
                if turn.get("text") and not turn.get("has_error"):
                    proposed = str(turn["text"]).strip()
        except Exception as exc:
            log.warning(f"[ECHO-CHANNELS] Rédaction outillée whisper échouée ({channel_id}/{member_uid}): {exc}")
    else:
        proposed = str(res.get("proposed_public_message") or "").strip()

    if not proposed or _is_pipe_error_output(None, proposed):
        return

    whisper = {
        "id": str(uuid.uuid4()),
        "rationale": rationale,
        "proposed_message": proposed,
        "created_at": int(time.time()),
        "status": "pending",
        "source": "whisper",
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
    last_user_message = state.get("last_user_message") if isinstance(state.get("last_user_message"), dict) else None
    app = state.get("app")

    tasks: List[Any] = []

    if (
        not skip_echo0
        and ch.get("echo0_mode") == "autonomous"
        and not signals.get("direct_trigger_echo0")
        and signals.get("skip_sentinel_echo0")
    ):
        log.debug(f"[ECHO-CHANNELS] Sentinelle Écho #0 court-circuitée 0-token ({channel_id}).")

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
                user_message=last_user_message,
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
                app,
                channel_id,
                chat.user_id,
                chat.title,
                m_uid,
                m_entry,
            )
        )

    if tasks:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for err in results:
            if isinstance(err, Exception):
                log.warning(
                    f"[ECHO-CHANNELS] Erreur tâche post-debounce ({channel_id}): {err}",
                    exc_info=err,
                )


async def _persist_and_seal_channel_user_message(
    chat: ChatModel,
    user: Any,
    member_entry: Dict[str, Any],
    *,
    content: str,
    files: Optional[List[dict]] = None,
    reply_to_id: Optional[str] = None,
    extra_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persiste un message utilisateur canal, scelle la suture silencieuse et diffuse."""
    channel_id = chat.id
    echo_num = int(member_entry.get("echo_number") or 1)
    gender = getattr(user, "gender", None) or "X"
    role_label = (
        "Maître (Écho #1)" if user.id == chat.user_id else f"Invité (Écho #{echo_num})"
    )
    speaker_name = getattr(user, "name", None) or user.id
    now = int(time.time())
    msg_id = str(uuid.uuid4())

    msg_meta: Dict[str, Any] = {
        "echo_number": echo_num,
        "speaker_gender": gender,
        "speaker_role_label": role_label,
    }
    if reply_to_id:
        msg_meta["reply_to_id"] = reply_to_id
    if extra_meta:
        msg_meta.update(extra_meta)

    user_message_payload: Dict[str, Any] = {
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
            "name": speaker_name,
            "gender": gender,
            "profile_image_url": getattr(user, "profile_image_url", None) or "",
        },
        "meta": msg_meta,
    }

    turn_data = await _append_message_to_chat_history(
        channel_id,
        msg_id,
        user_message_payload,
    )

    echo0_ctx = _build_channel_ctx(
        role="echo_0",
        channel_id=channel_id,
        master_uid=chat.user_id,
        echo_number=0,
        owner_uid=chat.user_id,
        speaker_uid=user.id,
        speaker_name=speaker_name,
        speaker_gender=gender,
        speaker_role_label=role_label,
    )

    seal_silent_channel_message(
        master_uid=chat.user_id,
        channel_id=channel_id,
        message_id=msg_id,
        text=content,
        speaker_name=speaker_name,
        speaker_gender=gender,
        role_label=role_label,
        parent_id=turn_data.get("parentId"),
        updated_at=now,
        is_partner_echo=False,
        channel_ctx=echo0_ctx,
    )

    await _emit_chat_messages_to_room(channel_id, turn_data, user_id=user.id)
    user_message_payload["parentId"] = turn_data.get("parentId")
    return {
        "msg_id": msg_id,
        "gender": gender,
        "role_label": role_label,
        "speaker_name": speaker_name,
        "user_message": user_message_payload,
    }


async def post_human_channel_message(
    request: Request,
    user: Any,
    channel_id: str,
    *,
    content: str,
    parent_id: Optional[str] = None,
    reply_to_id: Optional[str] = None,
    files: Optional[List[dict]] = None,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Persiste un message humain à identité forcée, applique la Suture Silencieuse et arme Écho."""
    eff_lang = lang or resolve_api_lang(request, user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    member_entry = _require_joined_member(chat, user.id, lang=eff_lang)
    ch = (chat.meta or {}).get("channel") or {}

    reply_to_meta: Optional[dict] = None
    if reply_to_id:
        ref_msg = await Chats.get_message_by_id_and_message_id(channel_id, reply_to_id)
        if isinstance(ref_msg, dict):
            reply_to_meta = {
                "role": ref_msg.get("role"),
                **(ref_msg.get("meta") if isinstance(ref_msg.get("meta"), dict) else {}),
            }

    persisted = await _persist_and_seal_channel_user_message(
        chat,
        user,
        member_entry,
        content=content,
        files=files,
        reply_to_id=reply_to_id,
    )
    msg_id = persisted["msg_id"]
    gender = persisted["gender"]
    role_label = persisted["role_label"]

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
                speaker_name=persisted["speaker_name"],
                speaker_gender=gender,
                speaker_role_label=role_label,
                trigger_message_id=msg_id,
                trigger_content=content,
                user_message=persisted["user_message"],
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
                user_message=persisted["user_message"],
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
            user_message=persisted["user_message"],
        )

    return {
        "status": "ok",
        "channel_id": channel_id,
        "message_id": msg_id,
        "direct_trigger_echo0": bool(signals.get("direct_trigger_echo0")),
    }


async def execute_channel_automation_turn(
    app: Any,
    chat: ChatModel,
    *,
    automation: Any,
    actor_user: Any,
    prompt: str,
    token: Optional[str] = None,
) -> str:
    """Exécute une automatisation planifiée du Maître dans un Canal ECHO (1A + 2A)."""
    if not is_channel_chat(chat.meta) or chat.user_id != actor_user.id:
        raise ValueError("Channel automation restricted to channel master.")
    member_entry = _require_joined_member(chat, actor_user.id)
    persisted = await _persist_and_seal_channel_user_message(
        chat,
        actor_user,
        member_entry,
        content=prompt,
        extra_meta={
            "source": "automation",
            "automation_id": automation.id,
            "automation_name": automation.name,
        },
    )
    await _record_channel_activity(chat.id, actor_user.id, set())
    _cancel_channel_debounce(chat.id)
    asst_msg_id = await _trigger_echo0_turn(
        app,
        chat,
        speaker_uid=actor_user.id,
        speaker_name=persisted["speaker_name"],
        speaker_gender=persisted["gender"],
        speaker_role_label=persisted["role_label"],
        trigger_message_id=persisted["msg_id"],
        trigger_content=prompt,
        automation_id=automation.id,
        user_message=persisted["user_message"],
        request_token=token,
    )
    if not asst_msg_id:
        raise ValueError("Channel automation reply did not start")
    return asst_msg_id


# ==============================================================================
# Partenaire Privée Écho #k — Historique & Publication 0-LLM (Contrat C3 + C5)
# ==============================================================================
async def get_partner_state(
    user: Any,
    channel_id: str,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    eff_lang = lang or resolve_api_lang(None, user)
    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    member_entry = _require_joined_member(chat, user.id, lang=eff_lang)
    partner_cid = member_entry.get("partner_chat_id")
    echo_number = int(member_entry.get("echo_number") or 1)
    if not partner_cid:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.channels.partner_chat_not_found", eff_lang),
        )

    msgs_map = await ChatMessages.get_messages_map_by_chat_id(partner_cid) or {}
    messages_list: List[Dict[str, Any]] = sorted(
        [
            m
            for m in msgs_map.values()
            if isinstance(m, dict) and not (
                m.get("role") == "assistant" and
                m.get("done") is False and
                not _extract_assistant_message_text(m)
            )
        ],
        key=lambda m: (m.get("timestamp") or 0, 0 if m.get("role") == "user" else 1),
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
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """Exécute publish (0-LLM, 0 boucle), dismiss, reply ou draft (« Réponds pour moi ») sur la Partenaire Écho #k."""
    eff_lang = lang or resolve_api_lang(request, user)
    act = (action or "").strip().lower()
    if act not in {"publish", "dismiss", "reply", "draft"}:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.channels.invalid_partner_action", eff_lang),
        )

    chat = await _require_channel_chat(channel_id, lang=eff_lang)
    member_entry = _require_joined_member(chat, user.id, lang=eff_lang)
    partner_cid = member_entry.get("partner_chat_id")
    echo_number = int(member_entry.get("echo_number") or 1)
    if not partner_cid:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.channels.partner_chat_not_found", eff_lang),
        )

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
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.channels.no_text_to_publish", eff_lang),
            )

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
            lang=eff_lang,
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
        # « Réponds pour moi » : Écho #k rédige via l'Orchestrateur (outils lecture seule) une intervention soumise à validation.
        hint = (content or "").strip()
        digest = load_channel_public_digest_for_partner(chat.user_id, channel_id, max_messages=30)
        if not digest:
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.channels.no_public_messages_for_draft", eff_lang),
            )

        owner_name = getattr(user, "name", None) or user.id
        draft_prompt = (
            f"DIRECTIVE : Le Modèle DOIT rédiger l'intervention publique destinée à être publiée par {owner_name} "
            f"dans le canal '{chat.title}', à la première personne de {owner_name}, concise, en Markdown simple. "
            "Le Modèle PEUT consulter en lecture seule les Méta-Artéfacts, Skills, RAG (canal et personnel) et la "
            "recherche Web si pertinent. Tout préambule ou méta-commentaire est ABSOLUMENT INTERDIT."
        )
        if hint:
            draft_prompt += f"\n\nConsigne de l'utilisateur : {hint}"

        draft_lbl = t("echo.be.channels.draft_display_label", eff_lang)
        display_label = f"{draft_lbl} — {hint}" if hint else draft_lbl
        turn = await _run_partner_orchestrator_turn(
            request.app,
            chat,
            user,
            member_entry,
            action="draft",
            prompt_text=draft_prompt,
            hidden_prompt=True,
            display_label=display_label,
            lang=eff_lang,
        )
        proposed = str(turn.get("text") or "").strip()
        if turn.get("has_error") or not proposed:
            raise HTTPException(
                status_code=502,
                detail=t("echo.be.channels.draft_failed", eff_lang),
            )

        whisper = {
            "id": str(uuid.uuid4()),
            "rationale": t("echo.be.channels.draft_rationale", eff_lang),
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
            "message_id": turn["message_id"],
        }

    # action == "reply" : dialogue privé outillé avec Écho #k via CHAT_COMPLETION_HANDLER
    reply_text = (content or "").strip()
    if not reply_text:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.channels.private_reply_required", eff_lang),
        )

    turn = await _run_partner_orchestrator_turn(
        request.app,
        chat,
        user,
        member_entry,
        action="reply",
        prompt_text=reply_text,
        hidden_prompt=False,
        lang=eff_lang,
    )
    return {
        "status": "replied",
        "channel_id": channel_id,
        "partner_chat_id": partner_cid,
        "reply": turn["text"] or t("echo.be.channels.no_reply_generated", eff_lang),
        "message_id": turn["message_id"],
    }
