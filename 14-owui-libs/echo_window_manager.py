# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Window Manager
author: Wilfried BARNAVON
version: 7.0.0.2
description: Gestionnaire de fenêtres et d'exécutions JS agnostique, multi-chats et multi-navigateurs.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-08b — Remplacement des appels privés inter-modules HostUsers/HostChats par leurs façades sync publiques et renommage ECHO_WM_APP_TICKET_TTL_SEC.
# 7.0.0.1: Lot V7-06 (SD2.3) — Bus WS protocol_version 2, 10 trames streaming V7, 4 RPC chat_*, request:elicitation résumable, clamp 10s..600s, chats temporaires isolés et retrait sqlite3 RO direct.
# 6.68.27.1: Garde isolation broadcast(), gauge_override, fusion SSOT et max_context_size dans get_chat_snapshot().
# 6.68.24.1: Préservation de l'état active (HostRuntime.has_active_tasks) lors des notifications echo_chat_pending_approval.
# 6.68.21.1: Interactions utilisateur souveraines (toast, chat_tasks, pending_approval, interaction_request/response, replay).

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import hmac
import inspect
import json
import os
import secrets
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from echo_constants import (
    ECHO_BASE_DATA_DIR,
    ECHO_INTERACTION_DEFAULT_TIMEOUT_SEC,
    ECHO_INTERACTION_MAX_TIMEOUT_SEC,
    ECHO_INTERACTION_MIN_TIMEOUT_SEC,
    ECHO_MAX_CONTEXT_SIZE,
    ECHO_USERS_ROOT,
    get_model_identity,
)
try:
    from echo_constants import ECHO_CODING_WORKER_BASE_URL, ECHO_CODING_WORKER_URL
except ImportError:
    ECHO_CODING_WORKER_URL = "http://echo-coding-worker:5000/execute"
    ECHO_CODING_WORKER_BASE_URL = "http://echo-coding-worker:5000"
from echo_host_store import HostChats, HostRuntime, HostUsers
from echo_http import get_internal_http_client
from echo_paths import sanitize_echo_id
from echo_state_manager import EchoStateManager

# Attribut dynamique de compatibilité lu par echo_host_store.resolve_webui_db_path() (aucun appel sqlite3 ici).
_OWUI_DB_PATH = os.path.join(ECHO_BASE_DATA_DIR, "webui.db")
_EMAIL_TO_UID_CACHE: Dict[str, str] = {}

ECHO_WM_PROTOCOL_VERSION = 2
ECHO_WM_CLIENT_QUEUE_MAXSIZE = 256
ECHO_WM_PING_INTERVAL_SEC = 20
ECHO_WM_INTERACTION_DEFAULT_TIMEOUT_MS = ECHO_INTERACTION_DEFAULT_TIMEOUT_SEC * 1000
ECHO_WM_INTERACTION_MIN_TIMEOUT_MS = ECHO_INTERACTION_MIN_TIMEOUT_SEC * 1000
ECHO_WM_INTERACTION_MAX_TIMEOUT_MS = ECHO_INTERACTION_MAX_TIMEOUT_SEC * 1000
ECHO_WM_INTERACTION_REPLAY_MIN_MS = 1000
ECHO_WM_TEMP_CHAT_TTL_SEC = 86400
ECHO_WM_TEMP_CHAT_MAX_ENTRIES = 1024
ECHO_WM_TEMP_CHAT_PREFIXES: Tuple[str, ...] = ("temporary:", "local:")
ECHO_WM_SAVED_CHAT_EXCLUDED_PREFIXES: Tuple[str, ...] = ("temporary:", "local:", "channel:")
ECHO_WM_APP_TICKET_TTL_SEC = 14400
ECHO_WM_REVOKED_RUNS_MAX_ENTRIES = 5000
ECHO_WM_SANDBOX_OWNERS_MAX_ENTRIES = 1000
ECHO_WM_SANDBOX_OFFSETS_MAX_ENTRIES = 1000
ECHO_WM_CHAT_OWNER_CACHE_MAX_ENTRIES = 256
ECHO_WM_TURN_SEQ_MAX_ENTRIES = 2048

ECHO_WM_TURN_DELTA_KINDS: frozenset[str] = frozenset({"text", "output", "replace", "completion"})
ECHO_WM_TURN_STATUS_KINDS: frozenset[str] = frozenset({"major", "running", "running_clear", "error"})
ECHO_WM_TURN_STATUS_KIND_ALIASES: Dict[str, str] = {"clear_running": "running_clear"}
ECHO_WM_TURN_META_SUBTYPES: frozenset[str] = frozenset({
    "files",
    "embeds",
    "source",
    "citation",
    "code_execution",
    "voice",
    "follow_ups",
    "title",
    "tags",
    "outlet",
    "messages",
    "list",
    "reload",
    "error",
    "cancel",
})
ECHO_WM_V7_EVENT_TYPES: frozenset[str] = frozenset({
    "echo_turn_delta",
    "echo_turn_status",
    "echo_turn_meta",
    "echo_chat_active",
    "echo_channel_message",
    "echo_channel_typing",
    "echo_chat_presence",
    "echo_notifications_changed",
    "echo_access_updated",
    "echo_calendar_alert",
})
ECHO_WM_PROTECTED_CONTROL_TYPES: frozenset[str] = frozenset({
    "wm_connected",
    "rpc_ack",
    "echo_turn_meta",
    "echo_turn_status",
    "echo_interaction_request",
    "echo_interaction_done",
    "echo_chat_active",
    "echo_chat_pending_approval",
})
ECHO_WM_V7_RPC_ACTIONS: frozenset[str] = frozenset({
    "chat_join",
    "chat_leave",
    "chat_typing",
    "chat_read",
})
_RESUMABLE_INTERACTION_TYPES = frozenset({
    "confirmation",
    "input",
    "request:user_input",
    "request:elicitation",
})


def build_wm_connected_event(client_id: str, user_id: str) -> Dict[str, Any]:
    """Construit la trame inaugurale wm_connected (contrat protocol_version 2)."""
    return {
        "type": "wm_connected",
        "client_id": str(client_id or ""),
        "user_id": str(user_id or ""),
        "protocol_version": ECHO_WM_PROTOCOL_VERSION,
    }


@dataclass
class _PendingInteraction:
    interaction_id: str
    user_id: str
    chat_id: str
    message_id: str
    interaction_type: str
    data: Dict[str, Any]
    deadline_mono: float
    timeout_ms: int
    future: asyncio.Future
    resumable: bool


def extract_closure_context(fn: Any) -> Dict[str, str]:
    """Extrait automatiquement (user_id, chat_id, message_id, session_id) depuis la closure Open WebUI."""
    if not fn:
        return {}
    closure = getattr(fn, "__closure__", None)
    code_obj = getattr(fn, "__code__", None)
    if not closure or not code_obj:
        return {}
    freevars = getattr(code_obj, "co_freevars", ())
    result: Dict[str, str] = {}
    for idx, cell in enumerate(closure):
        try:
            val = cell.cell_contents
        except ValueError:
            continue
        var_name = freevars[idx] if idx < len(freevars) else ""
        if isinstance(val, dict):
            for k in ("user_id", "chat_id", "message_id", "session_id"):
                if k in val and val[k] is not None and not result.get(k):
                    result[k] = str(val[k])
        elif isinstance(val, str) and var_name in ("user_id", "chat_id", "message_id", "session_id"):
            if val and not result.get(var_name):
                result[var_name] = val
    return result


def _resolve_user_id_by_email(email: str) -> Optional[str]:
    """Résout un email (ex: X-Webui-User) en UUID utilisateur via HostUsers."""
    clean_email = (email or "").strip().lower()
    if not clean_email or "@" not in clean_email:
        return None
    cached = _EMAIL_TO_UID_CACHE.get(clean_email)
    if cached:
        return cached
    try:
        user_rec = HostUsers.get_user_by_email_sync(clean_email)
        uid_val = getattr(user_rec, "id", None) if user_rec is not None else None
        if uid_val:
            uid = str(uid_val)
            _EMAIL_TO_UID_CACHE[clean_email] = uid
            return uid
    except Exception:
        pass
    return None


def _find_existing_chat_owner(chat_id: str) -> Optional[str]:
    """Recherche l'identifiant utilisateur possédant déjà la session.db sur disque ou via HostChats."""
    safe_cid = sanitize_echo_id(chat_id)
    if not safe_cid or safe_cid == "default":
        return None
    try:
        if os.path.exists(ECHO_USERS_ROOT):
            for d in os.listdir(ECHO_USERS_ROOT):
                if d.startswith(".") or d == "system":
                    continue
                if os.path.isfile(os.path.join(ECHO_USERS_ROOT, d, "chats", safe_cid, "session.db")):
                    return d
    except Exception:
        pass
    try:
        chat_rec = HostChats.get_chat_metadata_by_id_sync(chat_id)
        owner_val = getattr(chat_rec, "user_id", None) if chat_rec is not None else None
        if owner_val:
            return str(owner_val)
    except Exception:
        pass
    return None


class EchoWindowManager:
    """Orchestrateur serveur agnostique des fenêtres et exécutions JS multi-chats et multi-navigateurs."""

    def __init__(self):
        # user_id -> { client_id: asyncio.Queue }
        self._subscribers: Dict[str, Dict[str, asyncio.Queue]] = {}
        # safe_chat_id -> { joined_user_id } (registre mémoire sans SQLite pour Canaux ECHO)
        self._channel_members: Dict[str, Set[str]] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._chat_owner_cache: Dict[str, str] = {}
        # Etat Canvas bidirectionnel par (user_id, chat_id)
        self._canvas_ui_state: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # Sessions navigateur actives par (user_id, chat_id) -> session_id
        self._active_browser_sessions: Dict[Tuple[str, str], str] = {}
        self._browser_session_events: Dict[Tuple[str, str], asyncio.Event] = {}
        # Propriétaires & offsets de lecture stdout/stderr Sandbox par f"{uid}:{cid}:{run_id}"
        self._sandbox_run_owners: Dict[str, str] = {}
        self._sandbox_stream_offsets: Dict[str, Tuple[int, int]] = {}
        self._revoked_app_runs: Set[str] = set()
        self._pending_interactions: Dict[str, _PendingInteraction] = {}
        # Registres V7 : séquences streaming, présence salles, chats temporaires et hooks découplés
        self._turn_seq_counters: Dict[Tuple[str, str], int] = {}
        self._client_chat_rooms: Dict[Tuple[str, str], Set[str]] = {}
        self._chat_room_clients: Dict[str, Dict[Tuple[str, str], Dict[str, str]]] = {}
        self._user_display_names: Dict[str, str] = {}
        self._temporary_chats: Dict[str, Dict[str, Any]] = {}
        self._live_streams_provider: Optional[Callable[[str], Any]] = None
        self._typing_notifier: Optional[Callable[[str, str, bool], Any]] = None
        self._folder_unread_provider: Optional[Callable[[str], Any]] = None
        raw_secret = (
            os.environ.get("WEBUI_SECRET_KEY")
            or os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
            or secrets.token_hex(32)
        )
        self._app_ticket_secret: bytes = hashlib.sha256(str(raw_secret).encode("utf-8")).digest()

    def build_connected_event(self, user_id: str, client_id: str) -> Dict[str, Any]:
        """Retourne la trame inaugurale wm_connected (protocol_version 2)."""
        return build_wm_connected_event(client_id, user_id)

    def issue_app_capability_ticket(
        self,
        user_id: str,
        chat_id: str,
        run_id: str,
        window_id: str = "default",
        ttl_sec: int = ECHO_WM_APP_TICKET_TTL_SEC,
    ) -> str:
        """Émet un capability ticket HMAC-SHA256 sans cookie pour /echo/v1/wm/app/{ticket}."""
        owner_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        rid = str(run_id or "")
        wid = str(window_id or "default")
        if rid:
            self._revoked_app_runs.discard(rid)
        payload = {
            "u": owner_uid,
            "c": chat_id or "",
            "r": rid,
            "w": wid,
            "e": int(time.time() + ttl_sec),
        }
        payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        payload_b64 = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")
        sig_bytes = hmac.new(self._app_ticket_secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = base64.urlsafe_b64encode(sig_bytes).decode("ascii").rstrip("=")
        return f"v1.{payload_b64}.{sig_b64}"

    def verify_app_capability_ticket(self, ticket: str) -> Optional[Dict[str, str]]:
        """Vérifie la signature HMAC, l'expiration et la non-révocation d'un ticket app_proxy."""
        if not isinstance(ticket, str) or not ticket:
            return None
        parts = ticket.split(".")
        if len(parts) != 3 or parts[0] != "v1":
            return None
        _, payload_b64, sig_b64 = parts
        if not payload_b64 or not sig_b64:
            return None
        try:
            expected_bytes = hmac.new(self._app_ticket_secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        except Exception:
            return None
        expected_b64 = base64.urlsafe_b64encode(expected_bytes).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig_b64, expected_b64):
            return None
        try:
            padded = payload_b64 + ("=" * (-len(payload_b64) % 4))
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        exp = data.get("e")
        if not isinstance(exp, (int, float)) or exp <= time.time():
            return None
        uid = str(data.get("u") or "")
        cid = str(data.get("c") or "")
        rid = str(data.get("r") or "")
        wid = str(data.get("w") or "default")
        if not rid or rid in self._revoked_app_runs:
            return None
        cstate = self._canvas_ui_state.get((uid, cid))
        if cstate and isinstance(cstate.get("closed"), dict) and cstate["closed"].get(wid):
            return None
        return {"user_id": uid, "chat_id": cid, "run_id": rid, "window_id": wid}

    def revoke_app_run_tickets(self, run_id: str) -> None:
        """Révoque immédiatement tous les capability tickets associés à un run_id."""
        rid = str(run_id or "")
        if not rid:
            return
        if len(self._revoked_app_runs) >= ECHO_WM_REVOKED_RUNS_MAX_ENTRIES:
            self._revoked_app_runs.pop()
        self._revoked_app_runs.add(rid)

    def _sandbox_callback_digest(self, user_id: str, chat_id: str) -> str:
        """Calcule la signature HMAC-SHA256 base64url authentifiant un callback worker -> WebUI."""
        owner_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        safe_uid = sanitize_echo_id(owner_uid, fallback="system")
        safe_cid = sanitize_echo_id(chat_id, fallback="")
        msg = f"cb:{safe_uid}:{safe_cid}".encode("utf-8")
        sig = hmac.new(self._app_ticket_secret, msg, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")

    def issue_sandbox_callback_token(self, user_id: str, chat_id: str) -> str:
        """Émet un jeton HMAC-SHA256 pour authentifier POST /echo/v1/wm/internal/sandbox_event."""
        return self._sandbox_callback_digest(user_id, chat_id)

    def verify_sandbox_callback_token(self, token: str, user_id: str, chat_id: str) -> bool:
        """Vérifie en temps constant le jeton HMAC-SHA256 d'un webhook sandbox."""
        if not isinstance(token, str) or not token:
            return False
        expected = self._sandbox_callback_digest(user_id, chat_id)
        return hmac.compare_digest(token.strip(), expected)

    def _get_canvas_state(self, user_id: str, chat_id: str) -> Dict[str, Any]:
        """Retourne ou initialise le registre d'état Canvas pour (user_id, chat_id)."""
        uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        key = (uid, chat_id or "")
        state = self._canvas_ui_state.get(key)
        if state is None:
            state = {"frames": {}, "closed": {}}
            self._canvas_ui_state[key] = state
        return state

    def has_active_clients(self, user_id: str = "") -> bool:
        """Indique si au moins un navigateur SSE est connecté pour l'utilisateur (ou globalement)."""
        if user_id and user_id in self._subscribers and len(self._subscribers[user_id]) > 0:
            return True
        for subs in self._subscribers.values():
            if len(subs) > 0:
                return True
        return False

    def has_user_subscribers(self, user_id: str) -> bool:
        """Indique si l'utilisateur dispose d'au moins un abonné SSE actif (sans fallback global)."""
        uid = str(user_id or "").strip()
        if not uid:
            return False
        subs = self._subscribers.get(uid)
        return bool(subs)

    def get_pending_interaction_chat_ids(self, chat_ids: Optional[Iterable[str]] = None) -> Set[str]:
        """Retourne l'ensemble des chat_id ayant une interaction utilisateur résumable en attente."""
        filter_set: Optional[Set[str]] = None
        if chat_ids is not None:
            filter_set = {str(cid) for cid in chat_ids if cid}
            if not filter_set:
                return set()
        pending: Set[str] = set()
        for entry in list(self._pending_interactions.values()):
            if not entry.resumable or entry.future.done():
                continue
            cid = str(entry.chat_id or "")
            if not cid:
                continue
            if filter_set is None or cid in filter_set:
                pending.add(cid)
        return pending

    @staticmethod
    def _is_saved_cid(chat_id: str) -> bool:
        cid = str(chat_id or "")
        return bool(cid) and not cid.startswith(ECHO_WM_SAVED_CHAT_EXCLUDED_PREFIXES)

    @staticmethod
    def is_temporary_chat_id(chat_id: str) -> bool:
        """Indique si chat_id désigne un chat éphémère/local isolé par client_id."""
        return str(chat_id or "").startswith(ECHO_WM_TEMP_CHAT_PREFIXES)

    @staticmethod
    def _is_evictable_text_delta(event: Any) -> bool:
        """Vrai uniquement pour un delta texte streaming non terminal éligible à l'éviction."""
        return (
            isinstance(event, dict)
            and event.get("type") == "echo_turn_delta"
            and event.get("delta_kind") == "text"
            and not bool(event.get("done"))
        )

    @staticmethod
    def _is_protected_control_event(event: Any) -> bool:
        """Vrai pour les trames de contrôle à préserver face aux deltas texte."""
        return isinstance(event, dict) and event.get("type") in ECHO_WM_PROTECTED_CONTROL_TYPES

    @staticmethod
    def _enqueue_event_to_queue(q: asyncio.Queue, event: Dict[str, Any]) -> bool:
        """Enfile un événement avec éviction FIFO sélective (deltas texte avant contrôle)."""
        try:
            if not q.full():
                q.put_nowait(event)
                return True
            dq = getattr(q, "_queue", None)
            if dq is not None:
                # 1. Sacrifier le plus ancien delta texte non terminal présent dans la file.
                for idx, item in enumerate(dq):
                    if EchoWindowManager._is_evictable_text_delta(item):
                        del dq[idx]
                        q.put_nowait(event)
                        return True
                # 2. Aucun delta texte évictable : ne jamais sacrifier une trame protégée pour un delta texte.
                if EchoWindowManager._is_evictable_text_delta(event):
                    return False
                # 3. Sacrifier le plus ancien événement non protégé.
                for idx, item in enumerate(dq):
                    if not EchoWindowManager._is_protected_control_event(item):
                        del dq[idx]
                        q.put_nowait(event)
                        return True
            elif EchoWindowManager._is_evictable_text_delta(event):
                return False
            # 4. Dernier recours : éviction FIFO brute (file 100 % protégée, nouvel événement non-delta-texte).
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
            q.put_nowait(event)
            return True
        except Exception:
            return False

    def _prune_expired_temporary_chats(self, now_mono: Optional[float] = None) -> int:
        """Purge les chats temporaires expirés du registre mémoire."""
        now = time.monotonic() if now_mono is None else now_mono
        expired = [
            cid for cid, entry in self._temporary_chats.items()
            if entry.get("expires_at_mono", 0.0) <= now
        ]
        for cid in expired:
            self._temporary_chats.pop(cid, None)
        return len(expired)

    def register_temporary_chat(
        self,
        user_id: str,
        client_id: str,
        chat_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
        ttl_sec: int = ECHO_WM_TEMP_CHAT_TTL_SEC,
    ) -> Dict[str, Any]:
        """Enregistre un chat temporaire isolé par (user_id, client_id) avec TTL mémoire."""
        now_mono = time.monotonic()
        self._prune_expired_temporary_chats(now_mono)
        clean_uid = str(user_id or "").strip()
        clean_client_id = str(client_id or "").strip()
        cid = str(chat_id or "").strip()
        if not cid:
            cid = f"temporary:{clean_client_id}:{secrets.token_hex(12)}"
        if cid not in self._temporary_chats and len(self._temporary_chats) >= ECHO_WM_TEMP_CHAT_MAX_ENTRIES:
            self._temporary_chats.pop(next(iter(self._temporary_chats)), None)
        entry: Dict[str, Any] = {
            "chat_id": cid,
            "user_id": clean_uid,
            "client_id": clean_client_id,
            "data": dict(data or {}),
            "created_at_mono": now_mono,
            "expires_at_mono": now_mono + max(1, int(ttl_sec)),
        }
        self._temporary_chats[cid] = entry
        return dict(entry)

    def get_temporary_chat(
        self,
        chat_id: str,
        user_id: str = "",
        client_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Retourne une copie du chat temporaire si actif et autorisé pour (user_id, client_id)."""
        self._prune_expired_temporary_chats()
        cid = str(chat_id or "").strip()
        entry = self._temporary_chats.get(cid)
        if entry is None:
            return None
        clean_uid = str(user_id or "").strip()
        clean_client_id = str(client_id or "").strip()
        if clean_uid and entry.get("user_id") != clean_uid:
            return None
        if clean_client_id and entry.get("client_id") != clean_client_id:
            return None
        return dict(entry)

    def get_temporary_chat_client_id(self, chat_id: str) -> Optional[str]:
        """Résout le client_id propriétaire d'un chat temporaire (registre ou préfixe temporary:<cid>:...)."""
        self._prune_expired_temporary_chats()
        cid = str(chat_id or "").strip()
        entry = self._temporary_chats.get(cid)
        if entry is not None:
            return str(entry.get("client_id") or "") or None
        if cid.startswith("temporary:"):
            parts = cid.split(":", 2)
            if len(parts) == 3 and parts[1].strip():
                return parts[1].strip()
        return None

    def delete_temporary_chat(self, chat_id: str) -> bool:
        """Supprime immédiatement un chat temporaire du registre mémoire."""
        return self._temporary_chats.pop(str(chat_id or "").strip(), None) is not None

    def next_turn_seq(self, chat_id: str, message_id: str) -> int:
        """Retourne le prochain numéro de séquence monotone (1, 2, ...) pour (chat_id, message_id)."""
        key = (str(chat_id or ""), str(message_id or ""))
        if key not in self._turn_seq_counters and len(self._turn_seq_counters) >= ECHO_WM_TURN_SEQ_MAX_ENTRIES:
            self._turn_seq_counters.pop(next(iter(self._turn_seq_counters)), None)
        nxt = self._turn_seq_counters.get(key, 0) + 1
        self._turn_seq_counters[key] = nxt
        return nxt

    def reset_turn_seq(self, chat_id: str, message_id: str = "") -> None:
        """Réinitialise le compteur de séquence d'un message ou de tout un chat."""
        cid = str(chat_id or "")
        if message_id:
            self._turn_seq_counters.pop((cid, str(message_id)), None)
            return
        for key in [k for k in list(self._turn_seq_counters.keys()) if k[0] == cid]:
            self._turn_seq_counters.pop(key, None)

    def set_live_streams_provider(self, provider: Optional[Callable[[str], Any]]) -> None:
        """Enregistre le hook découplé fournissant les flux actifs d'un chat pour chat_join."""
        self._live_streams_provider = provider

    def set_typing_notifier(self, notifier: Optional[Callable[[str, str, bool], Any]]) -> None:
        """Enregistre le hook découplé notifiant un état typing (sync ou async)."""
        self._typing_notifier = notifier

    def set_folder_unread_provider(self, provider: Optional[Callable[[str], Any]]) -> None:
        """Enregistre le hook découplé calculant les compteurs non-lus par dossier pour chat_read."""
        self._folder_unread_provider = provider

    def get_chat_participants(self, chat_id: str) -> List[Dict[str, str]]:
        """Retourne les participants présents dans une salle de chat (dédupliqués et triés par id)."""
        cid = str(chat_id or "").strip()
        room = self._chat_room_clients.get(cid)
        if not room:
            return []
        by_uid: Dict[str, str] = {}
        for (uid, _), info in room.items():
            if not uid:
                continue
            name = str((info or {}).get("name") or self._user_display_names.get(uid) or uid)
            if uid not in by_uid or (by_uid[uid] == uid and name != uid):
                by_uid[uid] = name
        return [{"id": uid, "name": by_uid[uid]} for uid in sorted(by_uid.keys())]

    async def send_toast(
        self,
        user_id: str,
        content: str,
        level: str = "info",
        title: str = "ECHO",
        chat_id: str = "",
    ) -> int:
        """Diffuse une notification toast native typée sur le bus WM (strictement privée)."""
        event = {
            "type": "echo_toast",
            "chat_id": chat_id or "",
            "level": level or "info",
            "title": title or "ECHO",
            "content": content or "",
        }
        return await self.send_to_user(user_id, event)

    async def broadcast_chat_tasks(
        self,
        user_id: str,
        chat_id: str,
        tasks: Any,
    ) -> int:
        """Diffuse la checklist de tâches d'un chat aux abonnés concernés."""
        event = {
            "type": "echo_chat_tasks",
            "chat_id": chat_id or "",
            "tasks": list(tasks) if isinstance(tasks, (list, tuple)) else [],
        }
        if chat_id:
            return await self.broadcast_to_chat(user_id, chat_id, event)
        return await self.send_to_user(user_id, event)

    async def _notify_pending_approval_change(self, user_id: str, chat_id: str) -> None:
        """Notifie le changement d'état d'approbation en attente pour un chat persisté."""
        if not self._is_saved_cid(chat_id):
            return
        has_pending = chat_id in self.get_pending_interaction_chat_ids([chat_id])
        if not has_pending:
            try:
                socket_pending = await HostRuntime.get_pending_socket_interaction_chat_ids([chat_id])
                has_pending = chat_id in socket_pending
            except Exception:
                pass
        is_active = has_pending
        if not is_active:
            try:
                app = HostRuntime.get_app()
                redis = getattr(getattr(app, "state", None), "redis", None) if app is not None else None
                is_active = bool(await HostRuntime.has_active_tasks(redis, chat_id))
            except Exception:
                is_active = False
        event = {
            "type": "echo_chat_pending_approval",
            "chat_id": chat_id,
            "pending_approval": has_pending,
            "active": is_active,
        }
        await self.broadcast_to_chat(user_id, chat_id, event)

    def replay_pending_interactions_for_client(
        self,
        user_id: str,
        client_id: str,
        chat_id: Optional[str] = None,
    ) -> int:
        """Rejoue les interactions résumables en attente dans la queue d'un client reconnecté."""
        uid = str(user_id or "").strip()
        if not uid:
            return 0
        sub_map = self._subscribers.get(uid)
        if not sub_map or client_id not in sub_map:
            return 0
        clean_cid = str(chat_id or "").strip()
        q = sub_map[client_id]
        now_mono = time.monotonic()
        replayed = 0
        for entry in list(self._pending_interactions.values()):
            if entry.user_id != uid or not entry.resumable or entry.future.done():
                continue
            if clean_cid and entry.chat_id != clean_cid:
                continue
            remaining_ms = max(ECHO_WM_INTERACTION_REPLAY_MIN_MS, int((entry.deadline_mono - now_mono) * 1000))
            payload_data = dict(entry.data)
            payload_data["timeout_ms"] = remaining_ms
            event = {
                "type": "echo_interaction_request",
                "interaction_id": entry.interaction_id,
                "chat_id": entry.chat_id,
                "message_id": entry.message_id,
                "interaction_type": entry.interaction_type,
                "data": payload_data,
                "timeout_ms": remaining_ms,
                "resumable": entry.resumable,
                "replayed": True,
            }
            if self._enqueue_event_to_queue(q, event):
                replayed += 1
        return replayed

    async def request_user_interaction(
        self,
        user_id: str,
        event_type: str,
        data: Optional[Dict[str, Any]] = None,
        chat_id: str = "",
        message_id: str = "",
        timeout_ms: int = ECHO_WM_INTERACTION_DEFAULT_TIMEOUT_MS,
    ) -> Any:
        """Sollicite une interaction utilisateur typée via WS/SSE + RPC interaction_response."""
        uid = str(user_id or "").strip()
        if not uid:
            return {"error": "Missing user_id"}
        loop = asyncio.get_running_loop()
        raw_ms = ECHO_WM_INTERACTION_DEFAULT_TIMEOUT_MS if timeout_ms is None else int(timeout_ms)
        if raw_ms <= 0:
            raw_ms = ECHO_WM_INTERACTION_DEFAULT_TIMEOUT_MS
        clamped_ms = max(
            ECHO_WM_INTERACTION_MIN_TIMEOUT_MS,
            min(raw_ms, ECHO_WM_INTERACTION_MAX_TIMEOUT_MS),
        )
        interaction_id = secrets.token_hex(16)
        payload_data = dict(data) if isinstance(data, dict) else {}
        payload_data["timeout_ms"] = clamped_ms
        resumable = event_type in _RESUMABLE_INTERACTION_TYPES
        fut: asyncio.Future = loop.create_future()
        entry = _PendingInteraction(
            interaction_id=interaction_id,
            user_id=uid,
            chat_id=str(chat_id or ""),
            message_id=str(message_id or ""),
            interaction_type=str(event_type or ""),
            data=payload_data,
            deadline_mono=time.monotonic() + (clamped_ms / 1000.0),
            timeout_ms=clamped_ms,
            future=fut,
            resumable=resumable,
        )
        self._pending_interactions[interaction_id] = entry
        try:
            if resumable and entry.chat_id:
                await self._notify_pending_approval_change(uid, entry.chat_id)
            req_event = {
                "type": "echo_interaction_request",
                "interaction_id": interaction_id,
                "chat_id": entry.chat_id,
                "message_id": entry.message_id,
                "interaction_type": entry.interaction_type,
                "data": payload_data,
                "timeout_ms": clamped_ms,
                "resumable": resumable,
            }
            await self.send_to_user(uid, req_event)
            try:
                return await asyncio.wait_for(fut, timeout=clamped_ms / 1000.0)
            except asyncio.TimeoutError:
                return {"error": "Interaction timeout"}
        finally:
            self._pending_interactions.pop(interaction_id, None)
            try:
                await self.send_to_user(
                    uid,
                    {
                        "type": "echo_interaction_done",
                        "interaction_id": interaction_id,
                        "chat_id": entry.chat_id,
                        "message_id": entry.message_id,
                    },
                )
            except Exception:
                pass
            if resumable and entry.chat_id:
                try:
                    await self._notify_pending_approval_change(uid, entry.chat_id)
                except Exception:
                    pass

    def subscribe(self, user_id: str, client_id: str) -> asyncio.Queue:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        uid = user_id or "system"
        if uid not in self._subscribers:
            self._subscribers[uid] = {}
        q: asyncio.Queue = asyncio.Queue(maxsize=ECHO_WM_CLIENT_QUEUE_MAXSIZE)
        self._subscribers[uid][client_id] = q
        return q

    def unsubscribe(self, user_id: str, client_id: str) -> None:
        uid = user_id or "system"
        if uid in self._subscribers:
            self._subscribers[uid].pop(client_id, None)
            if not self._subscribers[uid]:
                self._subscribers.pop(uid, None)
        client_key = (uid, client_id)
        joined_rooms = self._client_chat_rooms.pop(client_key, set())
        affected_cids: List[str] = []
        for cid in joined_rooms:
            room = self._chat_room_clients.get(cid)
            if room is not None:
                room.pop(client_key, None)
                if not room:
                    self._chat_room_clients.pop(cid, None)
            if self._chat_room_clients.get(cid) or self.get_channel_members(cid):
                affected_cids.append(cid)
        if affected_cids:
            try:
                loop = asyncio.get_running_loop()
                for cid in affected_cids:
                    loop.create_task(self.emit_chat_presence(uid, cid))
            except RuntimeError:
                pass

    def _enqueue_to_sub_map(
        self,
        sub_map: Dict[str, asyncio.Queue],
        event: Dict[str, Any],
        exclude_client_id: str = "",
    ) -> int:
        """Pousse un événement dans une map {client_id: Queue} avec éviction FIFO sélective."""
        delivered = 0
        for cid, q in list(sub_map.items()):
            if exclude_client_id and cid == exclude_client_id:
                continue
            if self._enqueue_event_to_queue(q, event):
                delivered += 1
        return delivered

    async def send_to_client(
        self,
        target_user_id: str,
        target_client_id: str,
        event: Dict[str, Any],
    ) -> int:
        """Envoie un événement strictement vers un unique client (user_id, client_id)."""
        uid = str(target_user_id or "").strip()
        cid = str(target_client_id or "").strip()
        if not uid or not cid:
            return 0
        sub_map = self._subscribers.get(uid)
        if not sub_map:
            return 0
        q = sub_map.get(cid)
        if q is None:
            return 0
        return 1 if self._enqueue_event_to_queue(q, event) else 0

    def set_channel_members(self, chat_id: str, member_uids: Optional[Set[str]]) -> None:
        """Met à jour ou purge en mémoire (O(1), zéro SQLite) les membres actifs d'un canal."""
        safe_cid = sanitize_echo_id(chat_id)
        if not safe_cid or safe_cid == "default":
            return
        if member_uids:
            cleaned = {str(u).strip() for u in member_uids if str(u).strip()}
            if cleaned:
                self._channel_members[safe_cid] = cleaned
                return
        self._channel_members.pop(safe_cid, None)

    def get_channel_members(self, chat_id: str) -> Set[str]:
        """Retourne une copie des identifiants membres enregistrés en mémoire pour un canal."""
        safe_cid = sanitize_echo_id(chat_id)
        if not safe_cid or safe_cid == "default":
            return set()
        return set(self._channel_members.get(safe_cid, set()))

    async def send_to_user(
        self,
        target_user_id: str,
        event: Dict[str, Any],
        exclude_client_id: str = "",
    ) -> int:
        """Pousse un événement privé exclusivement vers target_user_id (aucun fallback global)."""
        uid = str(target_user_id or "").strip()
        if not uid:
            return 0
        sub_map = self._subscribers.get(uid)
        if not sub_map:
            return 0
        return self._enqueue_to_sub_map(sub_map, event, exclude_client_id=exclude_client_id)

    async def broadcast_to_chat(
        self,
        owner_uid: str,
        chat_id: str,
        event: Dict[str, Any],
        exclude_client_id: str = "",
        target_client_id: str = "",
    ) -> int:
        """Diffuse un événement vers un client ciblé, un chat temporaire isolé ou {owner_uid} | membres canal."""
        clean_target_cid = str(target_client_id or "").strip()
        if clean_target_cid:
            if exclude_client_id and exclude_client_id == clean_target_cid:
                return 0
            return await self.send_to_client(owner_uid, clean_target_cid, event)
        if chat_id and self.is_temporary_chat_id(chat_id):
            scoped_cid = self.get_temporary_chat_client_id(chat_id)
            if scoped_cid:
                if exclude_client_id and exclude_client_id == scoped_cid:
                    return 0
                return await self.send_to_client(owner_uid, scoped_cid, event)
        targets: Set[str] = set()
        clean_owner = str(owner_uid or "").strip()
        if clean_owner:
            targets.add(clean_owner)
        if chat_id:
            targets |= self.get_channel_members(chat_id)
        if not targets:
            return 0
        delivered = 0
        for uid in targets:
            sub_map = self._subscribers.get(uid)
            if sub_map:
                delivered += self._enqueue_to_sub_map(
                    sub_map, event, exclude_client_id=exclude_client_id
                )
        return delivered

    async def emit_turn_delta(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        *,
        delta_kind: str = "text",
        content: Optional[str] = None,
        choices: Optional[List[Any]] = None,
        output: Optional[List[Any]] = None,
        usage: Optional[Dict[str, Any]] = None,
        selected_model_id: Optional[str] = None,
        sources: Optional[List[Any]] = None,
        done: bool = False,
        finish_reason: Optional[str] = None,
        error: Optional[Dict[str, Any]] = None,
        seq: Optional[int] = None,
        target_client_id: str = "",
    ) -> int:
        """Émet une trame typée echo_turn_delta avec séquence monotone."""
        if delta_kind not in ECHO_WM_TURN_DELTA_KINDS:
            raise ValueError(f"Unsupported delta_kind: {delta_kind!r}")
        seq_val = int(seq) if seq is not None else self.next_turn_seq(chat_id, message_id)
        event: Dict[str, Any] = {
            "type": "echo_turn_delta",
            "chat_id": str(chat_id or ""),
            "message_id": str(message_id or ""),
            "seq": seq_val,
            "delta_kind": delta_kind,
            "done": bool(done),
        }
        if content is not None:
            event["content"] = content
        if choices is not None:
            event["choices"] = choices
        if output is not None:
            event["output"] = output
        if usage is not None:
            event["usage"] = usage
        if selected_model_id is not None:
            event["selected_model_id"] = selected_model_id
        if sources is not None:
            event["sources"] = sources
        if finish_reason is not None:
            event["finish_reason"] = finish_reason
        if error is not None:
            event["error"] = error
        return await self.broadcast_to_chat(user_id, chat_id, event, target_client_id=target_client_id)

    async def emit_turn_status(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        *,
        description: str = "",
        done: bool = False,
        hidden: bool = False,
        kind: str = "running",
        seq: Optional[int] = None,
        target_client_id: str = "",
    ) -> int:
        """Émet une trame typée echo_turn_status normalisée (major/running/running_clear/error)."""
        norm_kind = ECHO_WM_TURN_STATUS_KIND_ALIASES.get(kind, kind)
        if norm_kind not in ECHO_WM_TURN_STATUS_KINDS:
            raise ValueError(f"Unsupported turn status kind: {kind!r}")
        seq_val = int(seq) if seq is not None else self.next_turn_seq(chat_id, message_id)
        event: Dict[str, Any] = {
            "type": "echo_turn_status",
            "chat_id": str(chat_id or ""),
            "message_id": str(message_id or ""),
            "seq": seq_val,
            "status": {
                "description": str(description or ""),
                "done": bool(done),
                "hidden": bool(hidden),
                "kind": norm_kind,
            },
        }
        return await self.broadcast_to_chat(user_id, chat_id, event, target_client_id=target_client_id)

    async def emit_turn_meta(
        self,
        user_id: str,
        chat_id: str,
        sub_type: str,
        data: Optional[Dict[str, Any]] = None,
        *,
        message_id: Optional[str] = None,
        scope: Optional[str] = None,
        target_client_id: str = "",
    ) -> int:
        """Émet une trame typée echo_turn_meta (portée utilisateur ou salle de chat)."""
        if sub_type not in ECHO_WM_TURN_META_SUBTYPES:
            raise ValueError(f"Unsupported turn meta sub_type: {sub_type!r}")
        event: Dict[str, Any] = {
            "type": "echo_turn_meta",
            "chat_id": str(chat_id or ""),
            "sub_type": sub_type,
            "data": dict(data) if isinstance(data, dict) else {},
        }
        if message_id:
            event["message_id"] = str(message_id)
        if scope == "user" or (scope is None and sub_type == "list"):
            return await self.send_to_user(user_id, event)
        return await self.broadcast_to_chat(user_id, chat_id, event, target_client_id=target_client_id)

    async def emit_chat_active(
        self,
        user_id: str,
        chat_id: str,
        *,
        active: bool,
        pending_approval: bool = False,
        message_id: Optional[str] = None,
        task_ids: Optional[List[str]] = None,
        folder_id: Optional[str] = None,
        include_folder_id: bool = False,
    ) -> int:
        """Émet l'état d'activité d'un chat (active / pending_approval)."""
        event: Dict[str, Any] = {
            "type": "echo_chat_active",
            "chat_id": str(chat_id or ""),
            "active": bool(active),
            "pending_approval": bool(pending_approval),
        }
        if message_id:
            event["message_id"] = str(message_id)
        if task_ids is not None:
            event["task_ids"] = list(task_ids)
        if folder_id is not None or include_folder_id:
            event["folder_id"] = folder_id
        return await self.broadcast_to_chat(user_id, chat_id, event)

    async def emit_channel_message(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        messages: Dict[str, Any],
        *,
        current_id: Optional[str] = None,
        author_user_id: Optional[str] = None,
    ) -> int:
        """Diffuse un message de canal partagé echo_channel_message."""
        event: Dict[str, Any] = {
            "type": "echo_channel_message",
            "chat_id": str(chat_id or ""),
            "message_id": str(message_id or ""),
            "user_id": str(author_user_id or user_id or ""),
            "currentId": str(current_id or message_id or ""),
            "messages": dict(messages or {}),
        }
        return await self.broadcast_to_chat(user_id, chat_id, event)

    async def emit_channel_typing(
        self,
        owner_uid: str,
        chat_id: str,
        typing_user_id: str,
        typing: bool,
        *,
        user_name: str = "",
        exclude_client_id: str = "",
    ) -> int:
        """Diffuse l'état de saisie echo_channel_typing aux membres du chat et de la salle."""
        clean_typing_uid = str(typing_user_id or "")
        name = user_name or self._user_display_names.get(clean_typing_uid) or clean_typing_uid
        event: Dict[str, Any] = {
            "type": "echo_channel_typing",
            "chat_id": str(chat_id or ""),
            "user": {"id": clean_typing_uid, "name": str(name)},
            "typing": bool(typing),
        }
        delivered = await self.broadcast_to_chat(
            owner_uid, chat_id, event, exclude_client_id=exclude_client_id
        )
        if not self.is_temporary_chat_id(chat_id):
            base_targets: Set[str] = set()
            clean_owner = str(owner_uid or "").strip()
            if clean_owner:
                base_targets.add(clean_owner)
            if chat_id:
                base_targets |= self.get_channel_members(chat_id)
            extra_uids = {
                uid for (uid, _) in self._chat_room_clients.get(str(chat_id or ""), {}).keys()
                if uid and uid not in base_targets
            }
            for uid in extra_uids:
                sub_map = self._subscribers.get(uid)
                if sub_map:
                    delivered += self._enqueue_to_sub_map(
                        sub_map, event, exclude_client_id=exclude_client_id
                    )
        return delivered

    async def emit_chat_presence(
        self,
        owner_uid: str,
        chat_id: str,
        participants: Optional[List[Dict[str, str]]] = None,
    ) -> int:
        """Diffuse la liste des participants présents echo_chat_presence sans doublon d'envoi."""
        cid = str(chat_id or "")
        plist = list(participants) if participants is not None else self.get_chat_participants(cid)
        event: Dict[str, Any] = {
            "type": "echo_chat_presence",
            "chat_id": cid,
            "participants": plist,
        }
        targets: Set[str] = set()
        clean_owner = str(owner_uid or "").strip()
        if clean_owner:
            targets.add(clean_owner)
        if cid:
            targets |= self.get_channel_members(cid)
            for (uid, _) in self._chat_room_clients.get(cid, {}).keys():
                if uid:
                    targets.add(uid)
        delivered = 0
        for uid in targets:
            sub_map = self._subscribers.get(uid)
            if sub_map:
                delivered += self._enqueue_to_sub_map(sub_map, event)
        return delivered

    async def emit_notifications_changed(self, user_id: str) -> int:
        """Notifie un utilisateur d'un changement dans ses notifications."""
        return await self.send_to_user(user_id, {"type": "echo_notifications_changed"})

    async def emit_access_updated(self, user_id: str = "") -> int:
        """Notifie un utilisateur (ou tous) d'une mise à jour des droits d'accès."""
        event = {"type": "echo_access_updated"}
        if str(user_id or "").strip():
            return await self.send_to_user(user_id, event)
        return await self.broadcast("", event)

    async def emit_calendar_alert(
        self,
        user_id: str,
        *,
        event_id: str,
        title: str,
        start_at: int,
        minutes_until: int,
        calendar_id: str,
        description: str = "",
        location: str = "",
    ) -> int:
        """Notifie un utilisateur d'une alerte calendrier imminente."""
        return await self.send_to_user(
            user_id,
            {
                "type": "echo_calendar_alert",
                "event_id": str(event_id or ""),
                "title": str(title or ""),
                "description": str(description or ""),
                "start_at": int(start_at),
                "minutes_until": int(minutes_until),
                "calendar_id": str(calendar_id or ""),
                "location": str(location or ""),
            },
        )

    async def broadcast(self, user_id: str, event: Dict[str, Any], exclude_client_id: str = "") -> int:
        """Diffuse un événement SSE à tous les navigateurs connectés de l'utilisateur."""
        delivered = 0
        target_maps = []
        clean_uid = str(user_id or "").strip()
        if clean_uid:
            sub_map = self._subscribers.get(clean_uid)
            if sub_map:
                target_maps.append(sub_map)
        else:
            target_maps.extend(self._subscribers.values())

        for sub_map in target_maps:
            delivered += self._enqueue_to_sub_map(
                sub_map, event, exclude_client_id=exclude_client_id
            )
        return delivered

    async def open_tab(
        self,
        user_id: str,
        chat_id: str,
        kind: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Demande l'ouverture ou l'activation d'un onglet ECHO côté client via SSE."""
        event = {
            "type": "echo_open_tab",
            "chat_id": chat_id,
            "kind": kind,
            "payload": payload or {},
        }
        if chat_id:
            await self.broadcast_to_chat(user_id, chat_id, event)
        else:
            await self.broadcast(user_id, event)

    async def broadcast_terminal_state(
        self,
        user_id: str,
        chat_id: str,
        terminal_data: Dict[str, Any],
        action: str = "updated",
    ) -> None:
        """Diffuse en temps réel sur le bus WM l'état d'une session terminale (opened, lock_changed, closed)."""
        event = {
            "type": "echo_terminal_state",
            "chat_id": chat_id,
            "action": action,
            "terminal": terminal_data or {},
        }
        if chat_id:
            await self.broadcast_to_chat(user_id, chat_id, event)
        else:
            await self.broadcast(user_id, event)

    async def broadcast_remote_permissions(
        self,
        user_id: str,
        chat_id: str,
        permissions_state: Dict[str, Any],
    ) -> None:
        """Diffuse en temps réel la matrice de droits SSH/SFTP du chat."""
        event = {
            "type": "echo_remote_permissions",
            "chat_id": chat_id,
            "permissions": (permissions_state or {}).get("permissions") or {},
            "defaults": (permissions_state or {}).get("defaults") or {},
            "overridden": bool(
                (permissions_state or {}).get("overridden", False)
            ),
        }
        if chat_id:
            await self.broadcast_to_chat(user_id, chat_id, event)
        else:
            await self.broadcast(user_id, event)

    async def broadcast_desktop_state(
        self,
        user_id: str,
        device_data: Dict[str, Any],
        action: str = "updated",
    ) -> int:
        """Diffuse en temps réel sur le bus WM l'état d'un PC Desktop (strictement privé à user_id)."""
        event = {
            "type": "echo_desktop_state",
            "action": action,
            "device": device_data or {},
        }
        return await self.send_to_user(user_id, event)

    async def broadcast_browser_frame(
        self,
        user_id: str,
        chat_id: str,
        frame_data: Dict[str, Any],
    ) -> None:
        """Diffuse une capture ou trame live du navigateur Playwright côté client via SSE."""
        event = {
            "type": "echo_browser_frame",
            "chat_id": chat_id,
            **frame_data,
        }
        if chat_id:
            await self.broadcast_to_chat(user_id, chat_id, event)
        else:
            await self.broadcast(user_id, event)

    async def broadcast_wait_timer(
        self,
        user_id: str,
        chat_id: str,
        duration_sec: int,
        active: bool = True,
    ) -> None:
        """Diffuse l'état d'un temporisateur wait_timer côté client via le bus WM."""
        event = {
            "type": "echo_wait_timer",
            "chat_id": chat_id,
            "duration_sec": max(0, int(duration_sec)),
            "started_at_ms": int(time.time() * 1000),
            "active": bool(active),
        }
        if chat_id:
            await self.broadcast_to_chat(user_id, chat_id, event)
        else:
            await self.broadcast(user_id, event)

    def notify_cognition_update(self, chat_id: str, seq: int = 0, user_id: str = "") -> None:
        """Notifie de manière thread-safe les navigateurs abonnés d'une mise à jour cognitive."""
        if not self._subscribers:
            return
        safe_cid = sanitize_echo_id(chat_id)
        if not safe_cid or safe_cid == "default":
            return
        owner_uid = user_id or self._chat_owner_cache.get(safe_cid) or ""
        if not owner_uid:
            owner_uid = _find_existing_chat_owner(chat_id) or ""
            if owner_uid:
                if len(self._chat_owner_cache) > ECHO_WM_CHAT_OWNER_CACHE_MAX_ENTRIES:
                    self._chat_owner_cache.pop(next(iter(self._chat_owner_cache)), None)
                self._chat_owner_cache[safe_cid] = owner_uid
        target_uids: Set[str] = set()
        if owner_uid:
            target_uids.add(owner_uid)
        target_uids |= self.get_channel_members(safe_cid)

        sub_maps = [self._subscribers[uid] for uid in target_uids if uid in self._subscribers and self._subscribers[uid]]
        if not sub_maps and not target_uids and len(self._subscribers) == 1:
            sub_maps.append(next(iter(self._subscribers.values())))
        if not sub_maps:
            return
        event = {"type": "echo_cognition_update", "chat_id": safe_cid, "seq": int(seq)}

        def _push() -> None:
            for sub_map in sub_maps:
                self._enqueue_to_sub_map(sub_map, event)

        if self._loop is not None and not self._loop.is_closed():
            try:
                curr_loop = asyncio.get_running_loop()
            except RuntimeError:
                curr_loop = None
            if curr_loop is self._loop:
                _push()
            else:
                self._loop.call_soon_threadsafe(_push)
        else:
            try:
                _push()
            except Exception:
                pass

    def register_browser_session(self, user_id: str, chat_id: str, session_id: str) -> None:
        """Enregistre la session Playwright active pour (user_id, chat_id) et réveille les attentes."""
        raw_uid = user_id or "system"
        cid = chat_id or ""
        owner_uid = self._resolve_owner_uid(raw_uid, cid) if cid else raw_uid
        keys = [(owner_uid, cid)]
        if (raw_uid, cid) not in keys:
            keys.append((raw_uid, cid))
        for key in keys:
            self._active_browser_sessions[key] = session_id
            ev = self._browser_session_events.get(key)
            if ev is None:
                ev = asyncio.Event()
                self._browser_session_events[key] = ev
            ev.set()

    def unregister_browser_session(self, user_id: str, chat_id: str, session_id: str = "") -> None:
        """Désinscrit la session Playwright active pour (user_id, chat_id)."""
        raw_uid = user_id or "system"
        cid = chat_id or ""
        owner_uid = self._resolve_owner_uid(raw_uid, cid) if cid else raw_uid
        keys = [(owner_uid, cid)]
        if (raw_uid, cid) not in keys:
            keys.append((raw_uid, cid))
        for key in keys:
            current = self._active_browser_sessions.get(key)
            if not session_id or current == session_id:
                self._active_browser_sessions.pop(key, None)
                ev = self._browser_session_events.get(key)
                if ev is not None:
                    ev.clear()

    def get_active_browser_session(self, user_id: str, chat_id: str) -> Optional[str]:
        """Retourne le session_id navigateur enregistré pour (user_id, chat_id) ou par chat_id."""
        raw_uid = user_id or "system"
        cid = chat_id or ""
        sid = self._active_browser_sessions.get((raw_uid, cid))
        if sid:
            return sid
        if cid:
            owner_uid = self._resolve_owner_uid(raw_uid, cid)
            sid = self._active_browser_sessions.get((owner_uid, cid))
            if sid:
                return sid
            for (_, k_cid), val in self._active_browser_sessions.items():
                if k_cid == cid and val:
                    return val
        return None

    async def wait_for_browser_session(
        self,
        user_id: str,
        chat_id: str,
        timeout: float = 15.0,
    ) -> Optional[str]:
        """Attend l'enregistrement d'une session navigateur active pour (user_id, chat_id)."""
        sid = self.get_active_browser_session(user_id, chat_id)
        if sid:
            return sid
        key = (user_id or "system", chat_id or "")
        ev = self._browser_session_events.get(key)
        if ev is None:
            ev = asyncio.Event()
            self._browser_session_events[key] = ev
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        return self.get_active_browser_session(user_id, chat_id)

    async def _fire_and_forget_sandbox_kill(self, uid: str, cid: str, run_id: str) -> None:
        """Envoie un /kill asynchrone sans bloquer lors du remplacement d'une frame Canvas."""
        try:
            client = get_internal_http_client()
            await client.post(
                f"{ECHO_CODING_WORKER_BASE_URL}/kill",
                json={"user_id": uid, "chat_id": cid, "run_id": run_id},
                timeout=3.0,
            )
        except Exception:
            pass

    async def _fire_and_forget_canvas_signal(self, uid: str, cid: str, run_id: str, body: Dict[str, Any]) -> None:
        """Pousse un signal Canvas (/canvas_signal) vers CanvasRunHub sans bloquer le routeur RPC."""
        try:
            payload = {"user_id": uid, "chat_id": cid, "run_id": run_id, **body}
            client = get_internal_http_client()
            await client.post(f"{ECHO_CODING_WORKER_BASE_URL}/canvas_signal", json=payload, timeout=3.0)
        except Exception:
            pass

    def set_sandbox_run_owner(self, uid: str, cid: str, run_id: str, sub_sid: str) -> None:
        """Enregistre le propriétaire sub_sid d'un run_id Sandbox (FIFO borné)."""
        key = f"{uid}:{cid}:{run_id}"
        while len(self._sandbox_run_owners) >= ECHO_WM_SANDBOX_OWNERS_MAX_ENTRIES:
            self._sandbox_run_owners.pop(next(iter(self._sandbox_run_owners)))
        self._sandbox_run_owners[key] = sub_sid

    def pop_sandbox_run_owner(self, uid: str, cid: str, run_id: Optional[str] = None) -> None:
        """Supprime l'enregistrement de propriété d'un ou de tous les runs d'une session."""
        if run_id:
            self._sandbox_run_owners.pop(f"{uid}:{cid}:{run_id}", None)
            return
        prefix = f"{uid}:{cid}:"
        for k in [k for k in list(self._sandbox_run_owners.keys()) if k.startswith(prefix)]:
            self._sandbox_run_owners.pop(k, None)

    def is_run_owned_by_subagent(self, uid: str, cid: str, run_id: str, sub_sid: str) -> bool:
        """Vérifie si un run_id appartient au sous-agent sub_sid."""
        if not sub_sid:
            return True
        return self._sandbox_run_owners.get(f"{uid}:{cid}:{run_id}") == sub_sid

    def get_sandbox_stream_offsets(self, uid: str, cid: str, run_id: str) -> Tuple[int, int]:
        """Retourne les offsets (stdout_offset, stderr_offset) mémorisés pour un run Sandbox."""
        return self._sandbox_stream_offsets.get(f"{uid}:{cid}:{run_id}", (0, 0))

    def set_sandbox_stream_offsets(self, uid: str, cid: str, run_id: str, out_off: int, err_off: int) -> None:
        """Mémorise les offsets (stdout_offset, stderr_offset) pour manage_sandbox(action='listen')."""
        key = f"{uid}:{cid}:{run_id}"
        while len(self._sandbox_stream_offsets) >= ECHO_WM_SANDBOX_OFFSETS_MAX_ENTRIES:
            self._sandbox_stream_offsets.pop(next(iter(self._sandbox_stream_offsets)))
        self._sandbox_stream_offsets[key] = (int(out_off), int(err_off))

    def clear_sandbox_stream_offsets(self, uid: str, cid: str, run_id: Optional[str] = None) -> None:
        """Supprime les offsets mémorisés d'un ou de tous les runs d'une session."""
        if run_id:
            self._sandbox_stream_offsets.pop(f"{uid}:{cid}:{run_id}", None)
            return
        prefix = f"{uid}:{cid}:"
        for k in [k for k in list(self._sandbox_stream_offsets.keys()) if k.startswith(prefix)]:
            self._sandbox_stream_offsets.pop(k, None)

    def upsert_canvas_frame(
        self,
        user_id: str,
        chat_id: str,
        frame_data: Any = None,
        run_id: str = "",
        *,
        frame_id: Optional[str] = None,
        html: Optional[str] = None,
        title: Optional[str] = None,
        width: Optional[str] = None,
        height: Optional[str] = None,
        src: Optional[str] = None,
        server_status: Optional[str] = None,
        mode: Optional[str] = None,
        exit_code: Any = None,
        ready: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Insère ou met à jour de manière idempotente une frame Canvas dans _canvas_ui_state (Contrat C3)."""
        if isinstance(frame_data, dict):
            data = dict(frame_data)
        elif isinstance(frame_data, str) and frame_data:
            data = {"id": frame_data}
        else:
            data = {}

        if frame_id is not None:
            data["id"] = frame_id
        if html is not None:
            data["html"] = html
        if title is not None:
            data["title"] = title
        if width is not None:
            data["width"] = width
        if height is not None:
            data["height"] = height
        if src is not None:
            data["src"] = src
        if server_status is not None:
            data["server_status"] = server_status
        if mode is not None and mode != "":
            data["mode"] = mode
        if exit_code is not None:
            data["exit_code"] = exit_code
        if ready is not None:
            data["ready"] = ready

        owner_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        cstate = self._get_canvas_state(user_id, chat_id)
        wid = str(data.get("id") or data.get("window_id") or "default")
        prev = cstate["frames"].get(wid) if isinstance(cstate.get("frames"), dict) else None
        new_rid = str(run_id or data.get("run_id") or (prev or {}).get("run_id") or "")

        terminal_states = ("completed", "killed", "error", "timeout")
        if isinstance(prev, dict):
            prev_rid = str(prev.get("run_id") or "")
            if (
                prev_rid
                and new_rid
                and prev_rid != new_rid
                and prev.get("server_status") not in terminal_states
            ):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self._fire_and_forget_sandbox_kill(owner_uid, chat_id, prev_rid))
                except RuntimeError:
                    pass

        resolved_status = str(data.get("server_status") or (prev or {}).get("server_status") or "running")
        is_active = resolved_status not in terminal_states
        if is_active:
            cstate["closed"].pop(wid, None)

        resolved_mode = str(data.get("mode") or (prev or {}).get("mode") or "")
        if "html" in data and data["html"] is not None:
            html_val = str(data["html"])
        else:
            html_val = str((prev or {}).get("html") or "")

        src_val = ""
        if resolved_mode == "app_proxy":
            prev_src = str((prev or {}).get("src") or "")
            if is_active and new_rid:
                reused = False
                prefix = "/echo/v1/wm/app/"
                if prev_src.startswith(prefix):
                    existing_ticket = prev_src[len(prefix):].split("/", 1)[0]
                    claims = self.verify_app_capability_ticket(existing_ticket)
                    if (
                        claims is not None
                        and claims.get("run_id") == new_rid
                        and claims.get("window_id") == wid
                    ):
                        src_val = prev_src
                        reused = True
                if not reused:
                    ticket = self.issue_app_capability_ticket(owner_uid, chat_id, new_rid, wid)
                    src_val = f"/echo/v1/wm/app/{ticket}/"
                html_val = ""
            else:
                src_val = str(data.get("src") or prev_src or "")
                html_val = ""
        else:
            src_val = ""

        resolved_exit = data["exit_code"] if "exit_code" in data else (prev or {}).get("exit_code")
        resolved_ready = bool(data.get("ready", (prev or {}).get("ready", False)))
        frame_entry = {
            "id": wid,
            "title": str(data.get("title") or (prev or {}).get("title") or "Monitor"),
            "html": html_val,
            "src": src_val,
            "mode": resolved_mode,
            "width": str(data.get("width") or (prev or {}).get("width") or "100%"),
            "height": str(data.get("height") or (prev or {}).get("height") or "400px"),
            "run_id": new_rid,
            "server_status": resolved_status,
            "exit_code": resolved_exit,
            "ready": resolved_ready,
            "updated_at": time.time(),
        }
        cstate["frames"][wid] = frame_entry
        return frame_entry

    async def reconcile_canvas_frames(self, user_id: str, chat_id: str) -> None:
        """Réconcilie l'état des frames Canvas actives avec le Worker Sandbox."""
        try:
            owner_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
            cstate = self._canvas_ui_state.get((owner_uid, chat_id or ""))
            if not cstate or not isinstance(cstate.get("frames"), dict):
                return
            terminal_states = ("completed", "killed", "error", "timeout")
            active_frames = [
                dict(f) for f in cstate["frames"].values()
                if isinstance(f, dict)
                and f.get("run_id")
                and f.get("server_status") not in terminal_states
            ]
            if not active_frames:
                return

            client = get_internal_http_client()
            res = await client.get(
                f"{ECHO_CODING_WORKER_BASE_URL}/status",
                params={"user_id": owner_uid, "chat_id": chat_id},
                timeout=1.5,
            )
            if res.status_code != 200:
                return
            jobs = res.json().get("jobs", [])
            jobs_by_id = {str(j.get("run_id")): j for j in jobs if isinstance(j, dict) and j.get("run_id")}
            for entry in active_frames:
                rid = str(entry.get("run_id") or "")
                if not rid:
                    continue
                job = jobs_by_id.get(rid)
                if job is None:
                    self.revoke_app_run_tickets(rid)
                    self.upsert_canvas_frame(owner_uid, chat_id, entry, run_id=rid, server_status="error")
                elif job.get("state") not in ("running", "unknown"):
                    self.revoke_app_run_tickets(rid)
                    self.upsert_canvas_frame(
                        owner_uid,
                        chat_id,
                        entry,
                        run_id=rid,
                        server_status=str(job.get("state") or "completed"),
                        exit_code=job.get("exit_code"),
                    )
                elif entry.get("mode") == "app_proxy":
                    self.upsert_canvas_frame(owner_uid, chat_id, entry, run_id=rid)
        except Exception:
            pass

    async def broadcast_canvas_frame(
        self,
        user_id: str,
        chat_id: str,
        frame_data: Any = None,
        auto_open: bool = True,
        run_id: str = "",
        *,
        frame_id: Optional[str] = None,
        html: Optional[str] = None,
        title: Optional[str] = None,
        width: Optional[str] = None,
        height: Optional[str] = None,
        src: Optional[str] = None,
        server_status: Optional[str] = None,
        mode: Optional[str] = None,
        exit_code: Any = None,
        ready: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Enregistre une frame Canvas et la diffuse via WS/SSE vers l'onglet natif echo-canvas."""
        owner_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        frame_entry = self.upsert_canvas_frame(
            user_id,
            chat_id,
            frame_data,
            run_id=run_id,
            frame_id=frame_id,
            html=html,
            title=title,
            width=width,
            height=height,
            src=src,
            server_status=server_status,
            mode=mode,
            exit_code=exit_code,
            ready=ready,
        )
        target_uid = owner_uid if owner_uid != "system" else user_id
        event = {
            "type": "window_mounted",
            "chat_id": chat_id,
            "auto": auto_open,
            **frame_entry,
        }
        if chat_id:
            await self.broadcast_to_chat(target_uid, chat_id, event)
        else:
            await self.broadcast(target_uid, event)
        return frame_entry

    async def broadcast_canvas_status(
        self,
        user_id: str,
        chat_id: str,
        window_ids: Any,
        server_status: str,
        run_id: str = "",
        exit_code: Optional[int] = None,
    ) -> None:
        """Met à jour le statut serveur des frames Canvas ciblées et le diffuse."""
        if isinstance(window_ids, (list, tuple, set)):
            wids = [str(w) for w in window_ids if w]
        elif window_ids:
            wids = [str(window_ids)]
        else:
            wids = []
        owner_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        cstate = self._get_canvas_state(user_id, chat_id)
        now = time.time()
        for wid in wids:
            entry = cstate["frames"].get(wid)
            if isinstance(entry, dict) and (not run_id or not entry.get("run_id") or entry.get("run_id") == run_id):
                entry["server_status"] = server_status
                entry["exit_code"] = exit_code
                entry["updated_at"] = now
        if run_id and server_status in ("completed", "killed", "error", "timeout"):
            self.revoke_app_run_tickets(run_id)
        target_uid = owner_uid if owner_uid != "system" else user_id
        event = {
            "type": "echo_canvas_status",
            "chat_id": chat_id,
            "window_ids": wids,
            "run_id": run_id,
            "server_status": server_status,
            "exit_code": exit_code,
        }
        if chat_id:
            await self.broadcast_to_chat(target_uid, chat_id, event)
        else:
            await self.broadcast(target_uid, event)

    def cleanup_canvas_run(
        self,
        user_id: str,
        chat_id: str,
        window_ids: Any,
        run_id: str = "",
    ) -> None:
        """Nettoie les marqueurs de fermeture et tickets associés aux fenêtres d'un run."""
        if isinstance(window_ids, (list, tuple, set)):
            wids = [str(w) for w in window_ids if w]
        elif window_ids:
            wids = [str(window_ids)]
        else:
            wids = []
        cstate = self._get_canvas_state(user_id, chat_id)
        if run_id:
            self.revoke_app_run_tickets(run_id)
        for wid in wids:
            if run_id:
                current_frame = cstate["frames"].get(wid)
                if not isinstance(current_frame, dict) or current_frame.get("run_id", "") in ("", run_id):
                    cstate["closed"].pop(wid, None)
            else:
                cstate["closed"].pop(wid, None)

    async def _kill_sandbox_async(self, uid: str, cid: str = "", run_id: Optional[str] = None) -> None:
        """Envoie un POST /kill asynchrone (timeout 3.0s) vers le Coding Worker."""
        try:
            payload: Dict[str, Any] = {
                "user_id": sanitize_echo_id(uid, fallback="system"),
                "chat_id": sanitize_echo_id(cid, fallback=""),
            }
            if run_id:
                payload["run_id"] = sanitize_echo_id(run_id, fallback="")
            client = get_internal_http_client()
            await client.post(f"{ECHO_CODING_WORKER_BASE_URL}/kill", json=payload, timeout=3.0)
        except Exception:
            pass

    async def cleanup_chat_canvas(self, user_id: str, chat_id: str) -> None:
        """Révoque les tickets, purge _canvas_ui_state et tue les processus Sandbox d'un chat."""
        if not chat_id:
            return
        owner_uid = self._resolve_owner_uid(user_id, chat_id)
        keys_to_pop = [
            k for k in list(self._canvas_ui_state.keys())
            if k[1] == chat_id and k[0] in (owner_uid, user_id)
        ]
        for key in keys_to_pop:
            cstate = self._canvas_ui_state.pop(key, None)
            if isinstance(cstate, dict) and isinstance(cstate.get("frames"), dict):
                for f in cstate["frames"].values():
                    if isinstance(f, dict) and f.get("run_id"):
                        self.revoke_app_run_tickets(str(f["run_id"]))
        self.pop_sandbox_run_owner(owner_uid, chat_id)
        self.clear_sandbox_stream_offsets(owner_uid, chat_id)
        if user_id and user_id != owner_uid:
            self.pop_sandbox_run_owner(user_id, chat_id)
            self.clear_sandbox_stream_offsets(user_id, chat_id)
        await self._kill_sandbox_async(owner_uid, chat_id)

    async def cleanup_user_canvas(self, user_id: str) -> None:
        """Révoque tous les tickets, purge _canvas_ui_state et tue tous les processus Sandbox d'un utilisateur."""
        uid = user_id or "system"
        if "@" in uid:
            uid = _resolve_user_id_by_email(uid) or uid
        chat_ids: Set[str] = set()
        for key in [k for k in list(self._canvas_ui_state.keys()) if k[0] == uid]:
            if key[1]:
                chat_ids.add(key[1])
            cstate = self._canvas_ui_state.pop(key, None)
            if isinstance(cstate, dict) and isinstance(cstate.get("frames"), dict):
                for f in cstate["frames"].values():
                    if isinstance(f, dict) and f.get("run_id"):
                        self.revoke_app_run_tickets(str(f["run_id"]))
        for reg in (self._sandbox_run_owners, self._sandbox_stream_offsets):
            prefix = f"{uid}:"
            for k in [k for k in list(reg.keys()) if k.startswith(prefix)]:
                parts = k.split(":", 2)
                if len(parts) >= 2 and parts[1]:
                    chat_ids.add(parts[1])
                reg.pop(k, None)
        for cid in sorted(chat_ids):
            await self._kill_sandbox_async(uid, cid)

    def _resolve_owner_uid(self, user_id: str, chat_id: str) -> str:
        """Garantit la correspondance exacte (user_id, chat_id) avec la session existante."""
        uid = user_id or "system"
        if "@" in uid:
            uid = _resolve_user_id_by_email(uid) or "system"
        if not chat_id:
            return uid
        if uid != "system":
            sm = EchoStateManager(uid, chat_id)
            if os.path.isfile(sm.db_path):
                return uid
        owner = _find_existing_chat_owner(chat_id)
        return owner or uid

    @staticmethod
    def _normalize_active_model_key(raw_model: Optional[str]) -> Optional[str]:
        """Normalise un identifiant de modèle brut vers sa clé canonique MODEL_*."""
        if not raw_model or raw_model == "aucun":
            return None
        resolved = get_model_identity(str(raw_model).strip())
        return resolved if resolved and resolved != "UNKNOWN" else None

    async def broadcast_active_model(
        self, user_id: str, chat_id: str, model_key: Optional[str]
    ) -> int:
        """Diffuse le modèle cognitif actif de l'orchestrateur sur le bus WM."""
        if not chat_id:
            return 0
        normalized = self._normalize_active_model_key(model_key)
        owner_uid = self._resolve_owner_uid(user_id, chat_id)
        target_uid = owner_uid if owner_uid != "system" else user_id
        return await self.broadcast_to_chat(
            target_uid,
            chat_id,
            {"type": "echo_active_model", "chat_id": chat_id, "model_key": normalized},
        )

    async def _get_live_streams_for_chat(self, chat_id: str) -> List[Any]:
        """Récupère les flux de réponses en cours d'un chat via provider découplé ou HostRuntime."""
        try:
            if self._live_streams_provider is not None:
                res = self._live_streams_provider(chat_id)
                if inspect.isawaitable(res):
                    res = await res
            else:
                app = HostRuntime.get_app()
                redis = getattr(getattr(app, "state", None), "redis", None) if app is not None else None
                res = await HostRuntime.get_response_streams_by_chat_id(redis, chat_id)
            return list(res) if isinstance(res, (list, tuple)) else []
        except Exception:
            return []

    async def handle_rpc(self, user_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Traite les retours RPC, le cycle de vie DOM des fenêtres et la synchronisation KV."""
        action = payload.get("action") or ""
        chat_id = str(payload.get("chat_id") or "")

        if action == "interaction_response":
            iid = str(payload.get("interaction_id") or "").strip()
            if not iid:
                return {"status": "not_found", "interaction_id": iid}
            pending = self._pending_interactions.get(iid)
            if pending is None or pending.user_id != str(user_id or "").strip():
                return {"status": "not_found", "interaction_id": iid}
            if not pending.future.done():
                pending.future.set_result(payload.get("result"))
            return {"status": "ok", "interaction_id": iid}

        if action == "get_active_model":
            if not chat_id or chat_id == "_new" or chat_id.startswith("local:"):
                return {"status": "ok", "chat_id": chat_id, "model_key": None}

            def _read_model() -> Optional[str]:
                owner_uid = self._resolve_owner_uid(user_id, chat_id)
                sm = EchoStateManager(owner_uid, chat_id)
                if not os.path.isfile(sm.db_path):
                    return None
                return self._normalize_active_model_key(sm.get_last_active_model())

            model_key = await asyncio.to_thread(_read_model)
            return {"status": "ok", "chat_id": chat_id, "model_key": model_key}

        if action == "canvas_ui_event":
            if chat_id:
                owner_uid = self._resolve_owner_uid(user_id, chat_id)
                cstate = self._get_canvas_state(user_id, chat_id)
                closed_val = payload.get("window_closed")
                if closed_val:
                    closed_items = (
                        [closed_val]
                        if isinstance(closed_val, str)
                        else (closed_val if isinstance(closed_val, list) else [])
                    )
                    remove_frame = bool(payload.get("remove_frame", False))
                    by_run_id: Dict[str, list[str]] = {}
                    explicit_rid = str(payload.get("run_id") or "")
                    for cw in closed_items:
                        if cw:
                            s_wid = str(cw)
                            target_rid = explicit_rid or str((cstate["frames"].get(s_wid) or {}).get("run_id") or "")
                            cstate["closed"][s_wid] = True
                            if remove_frame:
                                cstate["frames"].pop(s_wid, None)
                            if target_rid:
                                by_run_id.setdefault(target_rid, []).append(s_wid)
                    for target_rid, wids_list in by_run_id.items():
                        self.revoke_app_run_tickets(target_rid)
                        asyncio.create_task(
                            self._fire_and_forget_canvas_signal(
                                owner_uid,
                                chat_id,
                                target_rid,
                                {"window_closed": wids_list},
                            )
                        )
            return {"status": "ok"}

        if action == "canvas_stop_run":
            if not chat_id:
                return {"status": "error", "error": "missing chat_id"}
            owner_uid = self._resolve_owner_uid(user_id, chat_id)
            cstate = self._get_canvas_state(user_id, chat_id)
            wid = str(payload.get("frame_id") or payload.get("window_id") or "default")
            target_rid = str(payload.get("run_id") or (cstate["frames"].get(wid) or {}).get("run_id") or "")
            cstate["closed"][wid] = True
            if target_rid:
                self.revoke_app_run_tickets(target_rid)
            try:
                client = get_internal_http_client()
                await client.post(
                    f"{ECHO_CODING_WORKER_BASE_URL}/kill",
                    json={"user_id": owner_uid, "chat_id": chat_id, "run_id": target_rid or None},
                    timeout=5.0,
                )
            except Exception:
                pass
            await self.broadcast_canvas_status(
                owner_uid,
                chat_id,
                [wid],
                server_status="killed",
                run_id=target_rid,
            )
            return {"status": "ok", "run_id": target_rid}

        if action == "chat_join":
            if not chat_id:
                return {"status": "error", "error": "missing chat_id"}
            uid = str(user_id or "").strip()
            client_id = str(payload.get("client_id") or "").strip()
            user_name = str(payload.get("user_name") or "").strip()
            if self.is_temporary_chat_id(chat_id):
                self._prune_expired_temporary_chats()
                temp_entry = self._temporary_chats.get(chat_id)
                if temp_entry is not None and (
                    temp_entry.get("user_id") != uid
                    or (client_id and temp_entry.get("client_id") != client_id)
                ):
                    return {"status": "forbidden", "chat_id": chat_id}
                if chat_id.startswith("temporary:"):
                    scoped_cid = self.get_temporary_chat_client_id(chat_id)
                    if scoped_cid and client_id and scoped_cid != client_id:
                        return {"status": "forbidden", "chat_id": chat_id}
            if user_name and uid:
                self._user_display_names[uid] = user_name
            resolved_name = user_name or self._user_display_names.get(uid) or uid
            client_key = (uid, client_id)
            self._client_chat_rooms.setdefault(client_key, set()).add(chat_id)
            self._chat_room_clients.setdefault(chat_id, {})[client_key] = {
                "id": uid,
                "name": resolved_name,
            }
            replayed = (
                self.replay_pending_interactions_for_client(uid, client_id, chat_id=chat_id)
                if client_id
                else 0
            )
            live_streams = await self._get_live_streams_for_chat(chat_id)
            owner_uid = (
                self._resolve_owner_uid(uid, chat_id)
                if not self.is_temporary_chat_id(chat_id)
                else uid
            )
            await self.emit_chat_presence(owner_uid, chat_id)
            return {
                "status": "ok",
                "chat_id": chat_id,
                "participants": self.get_chat_participants(chat_id),
                "replayed_interactions": replayed,
                "live_streams": live_streams,
            }

        if action == "chat_leave":
            if not chat_id:
                return {"status": "error", "error": "missing chat_id"}
            uid = str(user_id or "").strip()
            client_id = str(payload.get("client_id") or "").strip()
            room = self._chat_room_clients.get(chat_id)
            if client_id:
                client_key = (uid, client_id)
                rooms = self._client_chat_rooms.get(client_key)
                if rooms is not None:
                    rooms.discard(chat_id)
                    if not rooms:
                        self._client_chat_rooms.pop(client_key, None)
                if room is not None:
                    room.pop(client_key, None)
                    if not room:
                        self._chat_room_clients.pop(chat_id, None)
            elif room is not None:
                for client_key in [k for k in list(room.keys()) if k[0] == uid]:
                    room.pop(client_key, None)
                    rooms = self._client_chat_rooms.get(client_key)
                    if rooms is not None:
                        rooms.discard(chat_id)
                        if not rooms:
                            self._client_chat_rooms.pop(client_key, None)
                if not room:
                    self._chat_room_clients.pop(chat_id, None)
            owner_uid = (
                self._resolve_owner_uid(uid, chat_id)
                if not self.is_temporary_chat_id(chat_id)
                else uid
            )
            await self.emit_chat_presence(owner_uid, chat_id)
            return {
                "status": "ok",
                "chat_id": chat_id,
                "participants": self.get_chat_participants(chat_id),
            }

        if action == "chat_typing":
            if not chat_id:
                return {"status": "error", "error": "missing chat_id"}
            uid = str(user_id or "").strip()
            typing = bool(payload.get("typing", False))
            client_id = str(payload.get("client_id") or "").strip()
            user_name = str(payload.get("user_name") or "").strip()
            if user_name and uid:
                self._user_display_names[uid] = user_name
            if self._typing_notifier is not None:
                try:
                    res = self._typing_notifier(chat_id, uid, typing)
                    if inspect.isawaitable(res):
                        await res
                except Exception:
                    pass
            owner_uid = (
                self._resolve_owner_uid(uid, chat_id)
                if not self.is_temporary_chat_id(chat_id)
                else uid
            )
            await self.emit_channel_typing(
                owner_uid,
                chat_id,
                uid,
                typing,
                user_name=user_name,
                exclude_client_id=client_id,
            )
            return {"status": "ok", "chat_id": chat_id, "typing": typing}

        if action == "chat_read":
            if not chat_id:
                return {"status": "error", "error": "missing chat_id"}
            uid = str(user_id or "").strip()
            raw_ts = payload.get("last_read_at")
            ts = int(raw_ts) if raw_ts is not None else int(time.time())
            updated = False
            if not self.is_temporary_chat_id(chat_id):
                try:
                    updated = bool(
                        await HostChats.update_chat_last_read_at(chat_id, uid, last_read_at=ts)
                    )
                except Exception:
                    updated = False
            if isinstance(payload.get("folder_unread_counts"), dict):
                folder_unread_counts: Dict[str, Any] = dict(payload["folder_unread_counts"])
            elif self._folder_unread_provider is not None:
                try:
                    res = self._folder_unread_provider(uid)
                    if inspect.isawaitable(res):
                        res = await res
                    folder_unread_counts = dict(res) if isinstance(res, dict) else {}
                except Exception:
                    folder_unread_counts = {}
            else:
                folder_unread_counts = {}
            await self.emit_turn_meta(
                uid,
                chat_id,
                "list",
                {
                    "chat_id": chat_id,
                    "last_read_at": ts,
                    "folder_unread_counts": folder_unread_counts,
                },
                scope="user",
            )
            return {
                "status": "ok",
                "chat_id": chat_id,
                "last_read_at": ts,
                "updated": updated,
                "folder_unread_counts": folder_unread_counts,
            }

        return {"status": "ignored"}

    def get_chat_snapshot(
        self,
        user_id: str,
        chat_id: str,
        gauge_override: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Retourne l'état complet (stats contexte et frames Canvas) pour un chat."""
        context_stats = {}
        try:
            from echo_ui import EchoUI

            uid = self._resolve_owner_uid(user_id, chat_id)
            sm = EchoStateManager(uid, chat_id)
            last_model = None
            prev_stats = None
            if os.path.isfile(sm.db_path):
                context_stats = sm.get_last_context_stats() or {}
                prev_stats = sm.get_previous_context_stats()
                last_model = sm.get_last_active_model()

            if isinstance(gauge_override, dict):
                gauge_snap = gauge_override
            else:
                gauge_snap = EchoUI.resolve_engine_gauge_snapshot_sync(
                    uid, chat_id, logical_model_key=last_model
                )
            if isinstance(gauge_snap, dict):
                EchoUI.merge_gauge_snapshot_into_context_stats(context_stats, gauge_snap)

            if prev_stats is not None or context_stats:
                max_ctx = context_stats.get("max_tokens") or ECHO_MAX_CONTEXT_SIZE
                context_stats["delta"] = EchoUI.calculate_context_delta(
                    context_stats, prev_stats, max_context_size=max_ctx
                )
        except Exception:
            pass

        canvas_uid = self._resolve_owner_uid(user_id, chat_id) if chat_id else (user_id or "system")
        cstate = self._canvas_ui_state.get((canvas_uid, chat_id or ""))

        return {
            "chat_id": chat_id,
            "kv": {},
            "windows": [],
            "context_stats": context_stats,
            "canvas_frames": sorted(cstate["frames"].values(), key=lambda x: x.get("updated_at", 0)) if cstate and isinstance(cstate.get("frames"), dict) else [],
        }


_WM_SINGLETON: Optional[EchoWindowManager] = None


def get_window_manager() -> EchoWindowManager:
    global _WM_SINGLETON
    if _WM_SINGLETON is None:
        _WM_SINGLETON = EchoWindowManager()
    return _WM_SINGLETON
