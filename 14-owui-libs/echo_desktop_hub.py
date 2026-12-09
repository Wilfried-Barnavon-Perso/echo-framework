# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Desktop Hub
author: ECHO Framework
version: 6.42.2.1
description: Hub WSS multiplexé in-memory pour les agents ECHO Remote Desktop (B2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.42.2.1: Ajout de agent_version sur DesktopAgentSession, register_agent() et to_live_dict().
# 6.41.12.1: Ajout de session_locked sur DesktopAgentSession, exposition dans to_live_dict() et parsing booléen strict dans state_sync.
# 6.41.3.3: Cache/rejeu init segment WebM audio + alignement Cluster, broadcast parallèle asyncio.gather, garde state_sync audio_unavailable.
# 6.41.3.2: Aplatissement SSOT de la clé "result" des réponses rpc_res de l'agent Go dans send_rpc (image_base64 au premier niveau).
# 6.41.3.1: Suppression du drop silencieux 0.25s sur send_bytes (garde 10s vidéo / 5s audio avec fermeture WS 1011 sur viewer bloqué).

import asyncio
from dataclasses import dataclass, field
import json
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import uuid

from echo_constants import (
    DESKTOP_AI_CONTROL_MODES,
    DESKTOP_AI_OBSERVE_MODES,
    DESKTOP_CLIP_MAX_BYTES,
    DESKTOP_MODE_LOCAL_ONLY,
    DESKTOP_MODE_USER_VIEW,
    DESKTOP_MODES_SET,
    DESKTOP_MUTATING_ACTIONS,
    DESKTOP_OBSERVE_ACTIONS,
    DESKTOP_OBSERVE_DEFAULT_DURATION_SEC,
    DESKTOP_OBSERVE_MAX_DURATION_SEC,
    DESKTOP_OBSERVE_MIN_DURATION_SEC,
    DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
    DESKTOP_UI_INPUT_ALLOWED_MODES,
    DESKTOP_VIEWER_ALLOWED_MODES,
    DESKTOP_WS_CHAN_AUDIO,
    DESKTOP_WS_CHAN_CLIP,
    DESKTOP_WS_CHAN_VIDEO,
    ECHO_VIDEO_DEFAULT_FPS,
    ECHO_VIDEO_MAX_FPS,
    ECHO_VIDEO_MIN_FPS,
    normalize_desktop_mode,
)

DESKTOP_VIDEO_SEND_TIMEOUT_SEC = 10.0
DESKTOP_AUDIO_SEND_TIMEOUT_SEC = 5.0
_WEBM_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_WEBM_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_WEBM_INIT_MAX_BYTES = 65536


class DesktopOfflineError(Exception):
    """Erreur levée lorsqu'aucun agent Desktop n'est connecté en ligne pour l'appareil cible."""

    def __init__(
        self,
        error_code: str = "desktop_offline",
        message: str = "",
        status_code: int = 409,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(message or error_code)


class DesktopAccessDeniedError(Exception):
    """Erreur levée lorsque le mode courant du poste bloque l'opération demandée."""

    def __init__(
        self,
        error_code: str,
        message: str = "",
        status_code: int = 423,
    ) -> None:
        self.error_code = error_code
        self.status_code = status_code
        super().__init__(message or error_code)

    @property
    def code(self) -> str:
        return self.error_code


class DesktopInvalidMonitorError(Exception):
    """Erreur levée lorsqu'un identifiant de moniteur inconnu est sélectionné."""

    def __init__(
        self,
        message: str = "Invalid monitor id",
        error_code: str = "invalid_monitor",
        status_code: int = 400,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(message)


@dataclass
class DesktopAgentSession:
    """Représentation en mémoire vive d'un agent Desktop connecté sur WSS."""

    device_id: str
    user_id: str
    name: str
    os_info: str
    ws: Any
    agent_version: str = ""
    mode: str = DESKTOP_MODE_LOCAL_ONLY
    monitor_id: int = 0
    monitors: List[Dict[str, Any]] = field(default_factory=list)
    encoders: List[str] = field(default_factory=list)
    active_encoder: str = ""
    audio_active: bool = False
    session_locked: bool = False
    bound_chat_id: Optional[str] = None
    connected_at: float = field(default_factory=time.time)
    last_heartbeat_at: float = field(default_factory=time.time)
    video_subscribers: Dict[str, Any] = field(default_factory=dict)
    audio_subscribers: Dict[str, Any] = field(default_factory=dict)
    audio_init_segment: Optional[bytes] = None
    _audio_init_buf: bytearray = field(default_factory=bytearray)
    _audio_awaiting_cluster: Set[str] = field(default_factory=set)
    _audio_confirmed_active: bool = False
    pending_rpcs: Dict[str, asyncio.Future] = field(default_factory=dict)
    pending_clip_buffers: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def to_live_dict(self) -> Dict[str, Any]:
        """Retourne un instantané JSON-sérialisable de l'état temps réel de la session."""
        return {
            "device_id": self.device_id,
            "online": True,
            "mode": self.mode,
            "monitor_id": self.monitor_id,
            "monitors": list(self.monitors),
            "encoders": list(self.encoders),
            "active_encoder": self.active_encoder,
            "audio_active": self.audio_active,
            "session_locked": self.session_locked,
            "agent_version": self.agent_version,
            "bound_chat_id": self.bound_chat_id,
            "video_viewers": len(self.video_subscribers),
            "audio_listeners": len(self.audio_subscribers),
            "connected_at": self.connected_at,
            "last_heartbeat_at": self.last_heartbeat_at,
        }


class EchoDesktopHub:
    """Hub WSS multiplexé in-memory pour agents et abonnés vidéo/audio Desktop (zéro SQLite)."""

    def __init__(self) -> None:
        self._sessions: Dict[Tuple[str, str], DesktopAgentSession] = {}

    @staticmethod
    def _pick_initial_monitor_id(monitors: List[Dict[str, Any]]) -> int:
        for mon in monitors:
            if isinstance(mon, dict) and mon.get("primary"):
                try:
                    return int(mon.get("id", 0))
                except (TypeError, ValueError):
                    return 0
        if monitors and isinstance(monitors[0], dict):
            try:
                return int(monitors[0].get("id", 0))
            except (TypeError, ValueError):
                return 0
        return 0

    @staticmethod
    async def _close_subscribers(
        subscribers: Dict[str, Any],
        code: int = 1001,
        reason: Optional[str] = None,
    ) -> None:
        for _, sub_ws in list(subscribers.items()):
            try:
                if reason is not None:
                    await sub_ws.close(code=code, reason=reason)
                else:
                    await sub_ws.close(code=code)
            except Exception:
                pass
        subscribers.clear()

    @staticmethod
    def _reset_audio_stream_state(session: DesktopAgentSession) -> None:
        """Réinitialise le cache d'initialisation WebM et l'état de confirmation audio."""
        session.audio_init_segment = None
        session._audio_init_buf.clear()
        session._audio_awaiting_cluster.clear()
        session._audio_confirmed_active = False

    @staticmethod
    def _fail_pending_rpcs(pending_rpcs: Dict[str, asyncio.Future], error_code: str) -> None:
        for req_id in list(pending_rpcs.keys()):
            fut = pending_rpcs.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_exception(DesktopOfflineError(error_code))

    def _require_session(self, user_id: str, device_id: str) -> DesktopAgentSession:
        session = self._sessions.get((user_id, device_id))
        if session is None:
            raise DesktopOfflineError()
        return session

    async def register_agent(
        self,
        user_id: str,
        device_id: str,
        name: str,
        os_info: str,
        ws: Any,
        monitors: Optional[List[Dict[str, Any]]] = None,
        encoders: Optional[List[str]] = None,
        agent_version: str = "",
    ) -> DesktopAgentSession:
        """Enregistre un agent connecté en mode privé strict par défaut."""
        key = (user_id, device_id)
        old = self._sessions.get(key)
        if old is not None:
            self._fail_pending_rpcs(old.pending_rpcs, "desktop_replaced")
            for entry in old.pending_clip_buffers.values():
                buf = entry.get("buf")
                if isinstance(buf, bytearray):
                    buf.clear()
            old.pending_clip_buffers.clear()
            await self._close_subscribers(old.video_subscribers)
            await self._close_subscribers(old.audio_subscribers)
            self._reset_audio_stream_state(old)
            try:
                await old.ws.close(code=4009, reason="replaced")
            except Exception:
                pass

        norm_monitors = [m for m in monitors if isinstance(m, dict)] if isinstance(monitors, list) else []
        norm_encoders = [str(e) for e in encoders] if isinstance(encoders, list) else []
        initial_monitor_id = self._pick_initial_monitor_id(norm_monitors)
        now = time.time()

        session = DesktopAgentSession(
            device_id=device_id,
            user_id=user_id,
            name=name,
            os_info=os_info,
            ws=ws,
            agent_version=str(agent_version or "").strip()[:32],
            mode=DESKTOP_MODE_LOCAL_ONLY,
            monitor_id=initial_monitor_id,
            monitors=norm_monitors,
            encoders=norm_encoders,
            connected_at=now,
            last_heartbeat_at=now,
        )
        self._sessions[key] = session
        return session

    async def unregister_agent(
        self,
        user_id: str,
        device_id: str,
        ws: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """Désenregistre un agent avec garde anti-race sur la référence WebSocket."""
        key = (user_id, device_id)
        session = self._sessions.get(key)
        if session is None or (ws is not None and session.ws is not ws):
            return None
        self._sessions.pop(key, None)
        self._fail_pending_rpcs(session.pending_rpcs, "desktop_offline")
        for entry in session.pending_clip_buffers.values():
            buf = entry.get("buf")
            if isinstance(buf, bytearray):
                buf.clear()
        session.pending_clip_buffers.clear()
        await self._close_subscribers(session.video_subscribers)
        await self._close_subscribers(session.audio_subscribers)
        session.audio_active = False
        self._reset_audio_stream_state(session)
        return {
            "device_id": device_id,
            "online": False,
            "mode": DESKTOP_MODE_LOCAL_ONLY,
            "audio_active": False,
        }

    async def disconnect_device(
        self,
        user_id: str,
        device_id: str,
        code: int = 4003,
        reason: str = "revoked",
    ) -> bool:
        """Déconnecte de force un agent actif (ex: révocation) et nettoie ses abonnés."""
        session = self._sessions.get((user_id, device_id))
        if session is None:
            return False
        try:
            await session.ws.close(code=code, reason=reason)
        except Exception:
            pass
        await self.unregister_agent(user_id, device_id, ws=session.ws)
        return True

    def get_session(self, user_id: str, device_id: str) -> Optional[DesktopAgentSession]:
        """Retourne la session active pour (user_id, device_id) ou None."""
        return self._sessions.get((user_id, device_id))

    def get_live_snapshot(self, user_id: str, device_id: str) -> Optional[Dict[str, Any]]:
        """Retourne le snapshot temps réel d'un appareil connecté ou None."""
        session = self._sessions.get((user_id, device_id))
        return session.to_live_dict() if session is not None else None

    def list_user_live_states(self, user_id: str) -> Dict[str, Dict[str, Any]]:
        """Retourne les états temps réel de tous les appareils connectés d'un utilisateur."""
        return {
            dev_id: sess.to_live_dict()
            for (uid, dev_id), sess in self._sessions.items()
            if uid == user_id
        }

    async def send_agent_json(self, session: DesktopAgentSession, payload: Dict[str, Any]) -> None:
        """Sérialise et transmet un message JSON à l'agent sous verrou d'envoi."""
        raw = json.dumps(payload)
        async with session._send_lock:
            await session.ws.send_text(raw)

    async def _broadcast_to_subscribers(
        self,
        session: DesktopAgentSession,
        subscribers: Dict[str, Any],
        payload: bytes,
        timeout_sec: float,
        close_reason: str,
        stop_msg_type: str,
        prepare_payload: Optional[Callable[[str, bytes], Optional[bytes]]] = None,
        on_empty: Optional[Callable[[], None]] = None,
    ) -> None:
        """Diffuse un chunk binaire aux abonnés en parallèle, évince les lents et coupe si vide."""
        had_subscribers = bool(subscribers)
        if not had_subscribers:
            return

        targets: List[Tuple[str, Any, bytes]] = []
        for sub_id, sub_ws in list(subscribers.items()):
            chunk = prepare_payload(sub_id, payload) if prepare_payload is not None else payload
            if chunk is not None:
                targets.append((sub_id, sub_ws, chunk))

        if targets:
            results = await asyncio.gather(
                *(
                    asyncio.wait_for(sub_ws.send_bytes(chunk), timeout=timeout_sec)
                    for _, sub_ws, chunk in targets
                ),
                return_exceptions=True,
            )
            for (sub_id, sub_ws, _), res in zip(targets, results):
                if isinstance(res, Exception):
                    subscribers.pop(sub_id, None)
                    session._audio_awaiting_cluster.discard(sub_id)
                    try:
                        await sub_ws.close(code=1011, reason=close_reason)
                    except Exception:
                        pass

        if had_subscribers and not subscribers:
            if on_empty is not None:
                on_empty()
            try:
                await self.send_agent_json(session, {"type": stop_msg_type})
            except Exception:
                pass

    @staticmethod
    def _prepare_audio_payload(
        session: DesktopAgentSession,
        sub_id: str,
        payload: bytes,
    ) -> Optional[bytes]:
        """Aligne les abonnés audio ayant rejoint en cours de flux sur le prochain Cluster WebM."""
        if sub_id not in session._audio_awaiting_cluster:
            return payload
        cluster_idx = payload.find(_WEBM_CLUSTER_ID)
        if cluster_idx < 0:
            return None
        session._audio_awaiting_cluster.discard(sub_id)
        return payload[cluster_idx:]

    async def handle_agent_binary(self, session: DesktopAgentSession, data: bytes) -> None:
        """Multiplexe les trames binaires vidéo (0x01), audio (0x02) et clips MP4 (0x03)."""
        if not data or len(data) < 2:
            return
        chan = data[0]
        payload = data[1:]

        if chan == DESKTOP_WS_CHAN_VIDEO:
            if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
                return
            await self._broadcast_to_subscribers(
                session=session,
                subscribers=session.video_subscribers,
                payload=payload,
                timeout_sec=DESKTOP_VIDEO_SEND_TIMEOUT_SEC,
                close_reason="slow_viewer",
                stop_msg_type="stream_stop",
            )
        elif chan == DESKTOP_WS_CHAN_AUDIO:
            if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
                return
            if session.audio_init_segment is None:
                if not session._audio_init_buf:
                    ebml_pos = payload.find(_WEBM_EBML_MAGIC)
                    if ebml_pos >= 0:
                        session._audio_init_buf.extend(
                            payload[ebml_pos : ebml_pos + _WEBM_INIT_MAX_BYTES]
                        )
                else:
                    remaining = _WEBM_INIT_MAX_BYTES - len(session._audio_init_buf)
                    if remaining > 0:
                        session._audio_init_buf.extend(payload[:remaining])

                if session._audio_init_buf:
                    cluster_pos = session._audio_init_buf.find(_WEBM_CLUSTER_ID, 32)
                    if cluster_pos >= 32:
                        session.audio_init_segment = bytes(session._audio_init_buf[:cluster_pos])
                        session._audio_init_buf.clear()
                    elif len(session._audio_init_buf) >= _WEBM_INIT_MAX_BYTES:
                        session._audio_init_buf.clear()

            def _on_audio_empty() -> None:
                session.audio_active = False
                self._reset_audio_stream_state(session)

            await self._broadcast_to_subscribers(
                session=session,
                subscribers=session.audio_subscribers,
                payload=payload,
                timeout_sec=DESKTOP_AUDIO_SEND_TIMEOUT_SEC,
                close_reason="slow_listener",
                stop_msg_type="audio_stop",
                prepare_payload=lambda sid, raw: self._prepare_audio_payload(session, sid, raw),
                on_empty=_on_audio_empty,
            )
        elif chan == DESKTOP_WS_CHAN_CLIP:
            if len(data) < 37:
                return
            req_id = data[1:33].decode("ascii", errors="ignore")
            seq = int.from_bytes(data[33:37], "big")
            chunk = data[37:]
            if req_id not in session.pending_rpcs:
                return
            entry = session.pending_clip_buffers.get(req_id)
            if entry is None:
                return
            if seq != entry["next_seq"]:
                entry["seq_error"] = True
                return
            if len(entry["buf"]) + len(chunk) > DESKTOP_CLIP_MAX_BYTES:
                entry["overflow"] = True
                return
            entry["buf"].extend(chunk)
            entry["next_seq"] += 1

    async def handle_agent_message(
        self,
        session: DesktopAgentSession,
        msg: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Traite les messages JSON entrants de l'agent (pong, state_sync, rpc_res)."""
        mtype = msg.get("type")
        if mtype == "pong":
            session.last_heartbeat_at = time.time()
            return None
        if mtype == "state_sync":
            mode = msg.get("mode")
            if isinstance(mode, str) and mode.strip():
                norm_mode = normalize_desktop_mode(mode)
                if norm_mode in DESKTOP_MODES_SET:
                    session.mode = norm_mode
            if session.mode in (DESKTOP_MODE_LOCAL_ONLY, DESKTOP_MODE_USER_VIEW):
                session.bound_chat_id = None
            if msg.get("monitor_id") is not None:
                try:
                    session.monitor_id = int(msg["monitor_id"])
                except (TypeError, ValueError):
                    pass
            if isinstance(msg.get("monitors"), list):
                session.monitors = [m for m in msg["monitors"] if isinstance(m, dict)]
            if isinstance(msg.get("active_encoder"), str):
                session.active_encoder = msg["active_encoder"]
            if isinstance(msg.get("session_locked"), bool):
                session.session_locked = msg["session_locked"]
            if msg.get("audio_active") is not None:
                next_audio_active = bool(msg["audio_active"])
                was_confirmed = session._audio_confirmed_active
                session.audio_active = next_audio_active
                if next_audio_active:
                    session._audio_confirmed_active = True
                else:
                    session._audio_confirmed_active = False
                    has_audio_error = bool(str(msg.get("audio_error") or "").strip())
                    if session.audio_subscribers and (has_audio_error or was_confirmed):
                        await self._close_subscribers(
                            session.audio_subscribers,
                            code=1011,
                            reason="audio_unavailable",
                        )
                        self._reset_audio_stream_state(session)
            return session.to_live_dict()
        if mtype == "rpc_res":
            req_id = str(msg.get("req_id") or "")
            fut = session.pending_rpcs.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
            return None
        return None

    async def subscribe_video(
        self,
        user_id: str,
        device_id: str,
        sub_id: str,
        ws: Any,
        h264: bool = True,
    ) -> None:
        """Abonne un onglet navigateur au flux vidéo et démarre la capture au premier abonné."""
        session = self._require_session(user_id, device_id)
        if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
            raise DesktopAccessDeniedError("desktop_local_only", "Le poste est en mode Local Only.", 423)
        was_empty = len(session.video_subscribers) == 0
        session.video_subscribers[sub_id] = ws
        if was_empty:
            await self.send_agent_json(
                session,
                {"type": "stream_start", "monitor_id": session.monitor_id, "h264": bool(h264)},
            )
        else:
            await self.send_agent_json(
                session,
                {"type": "frameAck", "window": 3, "h264": bool(h264), "keyframe": True},
            )

    async def unsubscribe_video(self, user_id: str, device_id: str, sub_id: str) -> None:
        """Désabonne un flux vidéo UI et stoppe le stream agent si plus aucun spectateur."""
        session = self._sessions.get((user_id, device_id))
        if session is None:
            return
        was_non_empty = bool(session.video_subscribers)
        session.video_subscribers.pop(sub_id, None)
        if was_non_empty and not session.video_subscribers:
            try:
                await self.send_agent_json(session, {"type": "stream_stop"})
            except Exception:
                pass

    async def subscribe_audio(
        self,
        user_id: str,
        device_id: str,
        sub_id: str,
        ws: Any,
    ) -> None:
        """Abonne un onglet navigateur au flux audio système et active la capture si besoin."""
        session = self._require_session(user_id, device_id)
        if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
            raise DesktopAccessDeniedError("desktop_local_only", "Le poste est en mode Local Only.", 423)
        was_empty = len(session.audio_subscribers) == 0
        if was_empty:
            self._reset_audio_stream_state(session)
            session.audio_subscribers[sub_id] = ws
            session.audio_active = True
            await self.send_agent_json(session, {"type": "audio_start"})
            return

        if session.audio_init_segment is not None:
            try:
                await asyncio.wait_for(
                    ws.send_bytes(session.audio_init_segment),
                    timeout=DESKTOP_AUDIO_SEND_TIMEOUT_SEC,
                )
            except Exception:
                session.audio_subscribers.pop(sub_id, None)
                session._audio_awaiting_cluster.discard(sub_id)
                try:
                    await ws.close(code=1011, reason="slow_listener")
                except Exception:
                    pass
                return
            if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
                raise DesktopAccessDeniedError("desktop_local_only", "Le poste est en mode Local Only.", 423)
            if not session.audio_subscribers:
                self._reset_audio_stream_state(session)
                session.audio_subscribers[sub_id] = ws
                session.audio_active = True
                await self.send_agent_json(session, {"type": "audio_start"})
                return
            session._audio_awaiting_cluster.add(sub_id)

        session.audio_subscribers[sub_id] = ws

    async def unsubscribe_audio(self, user_id: str, device_id: str, sub_id: str) -> None:
        """Désabonne un flux audio UI et coupe la capture agent si plus aucun auditeur."""
        session = self._sessions.get((user_id, device_id))
        if session is None:
            return
        was_non_empty = bool(session.audio_subscribers)
        session.audio_subscribers.pop(sub_id, None)
        session._audio_awaiting_cluster.discard(sub_id)
        if was_non_empty and not session.audio_subscribers:
            session.audio_active = False
            self._reset_audio_stream_state(session)
            try:
                await self.send_agent_json(session, {"type": "audio_stop"})
            except Exception:
                pass

    async def forward_ui_input(self, user_id: str, device_id: str, msg: Dict[str, Any]) -> bool:
        """Relaie un acquittement frameAck ou un événement HID humain UI vers l'agent selon le mode."""
        session = self._require_session(user_id, device_id)
        if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
            return False
        mtype = msg.get("type")
        if mtype == "frameAck":
            await self.send_agent_json(session, msg)
            return True
        if session.mode not in DESKTOP_UI_INPUT_ALLOWED_MODES:
            return False
        if mtype in {"mouse", "key", "paste", "release"}:
            await self.send_agent_json(session, {"type": "input", "payload": msg})
            return True
        return False

    async def set_mode(
        self,
        user_id: str,
        device_id: str,
        mode: str,
        chat_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Change le mode du poste (local_only / user_view / agent_view / user_control / agent_control)."""
        mode = normalize_desktop_mode(mode)
        session = self._require_session(user_id, device_id)
        session.mode = mode
        if mode in (DESKTOP_MODE_LOCAL_ONLY, DESKTOP_MODE_USER_VIEW):
            session.bound_chat_id = None
        else:
            clean_cid = str(chat_id or "").strip()
            if clean_cid:
                session.bound_chat_id = clean_cid
        had_video = False
        had_audio = False
        if mode == DESKTOP_MODE_LOCAL_ONLY:
            had_video = bool(session.video_subscribers)
            had_audio = bool(session.audio_subscribers) or session.audio_active
            await self._close_subscribers(
                session.video_subscribers,
                code=4023,
                reason="desktop_local_only",
            )
            await self._close_subscribers(
                session.audio_subscribers,
                code=4023,
                reason="desktop_local_only",
            )
            session.audio_active = False
            self._reset_audio_stream_state(session)
            for entry in session.pending_clip_buffers.values():
                buf = entry.get("buf")
                if isinstance(buf, bytearray):
                    buf.clear()
            session.pending_clip_buffers.clear()
        await self.send_agent_json(session, {"type": "set_mode", "mode": mode})
        if had_video:
            try:
                await self.send_agent_json(session, {"type": "stream_stop"})
            except Exception:
                pass
        if had_audio:
            try:
                await self.send_agent_json(session, {"type": "audio_stop"})
            except Exception:
                pass
        return session.to_live_dict()

    async def select_monitor(self, user_id: str, device_id: str, monitor_id: int) -> Dict[str, Any]:
        """Sélectionne le moniteur actif de l'agent après validation contre la liste connue."""
        session = self._require_session(user_id, device_id)
        target_id = int(monitor_id)
        if session.monitors:
            known_ids = set()
            for mon in session.monitors:
                if isinstance(mon, dict) and mon.get("id") is not None:
                    try:
                        known_ids.add(int(mon.get("id")))
                    except (TypeError, ValueError):
                        pass
            if target_id not in known_ids:
                raise DesktopInvalidMonitorError(f"Moniteur introuvable: {target_id}")
        session.monitor_id = target_id
        await self.send_agent_json(session, {"type": "select_monitor", "monitor_id": target_id})
        return session.to_live_dict()

    async def send_rpc(
        self,
        user_id: str,
        device_id: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout_sec: float = DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
        chat_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Exécute un RPC IA sur l'agent en appliquant la matrice de contrôle à 5 modes et le flux 0x03."""
        session = self._require_session(user_id, device_id)
        if session.mode == DESKTOP_MODE_LOCAL_ONLY:
            raise DesktopAccessDeniedError("desktop_local_only", "Desktop is in local_only mode", 423)
        if session.mode == DESKTOP_MODE_USER_VIEW:
            raise DesktopAccessDeniedError("desktop_user_view", "Desktop is in user_view mode", 423)
        if session.mode not in DESKTOP_AI_OBSERVE_MODES:
            raise DesktopAccessDeniedError("desktop_user_view", "Desktop mode forbids AI observation", 423)
        if action in DESKTOP_MUTATING_ACTIONS and session.mode not in DESKTOP_AI_CONTROL_MODES:
            raise DesktopAccessDeniedError("desktop_observe_only", "Desktop mode forbids AI control", 423)
        if action not in DESKTOP_OBSERVE_ACTIONS and action not in DESKTOP_MUTATING_ACTIONS:
            raise ValueError(f"Action RPC desktop inconnue: {action}")

        clean_cid = str(chat_id or "").strip()
        if clean_cid:
            if session.bound_chat_id and session.bound_chat_id != clean_cid:
                raise DesktopAccessDeniedError(
                    "desktop_bound_to_other_chat",
                    f"Desktop is currently bound to another conversation ({session.bound_chat_id}).",
                    423,
                )
            if not session.bound_chat_id:
                session.bound_chat_id = clean_cid

        clean_params = dict(params or {})
        effective_timeout = float(timeout_sec)
        expects_clip = action in ("observe_clip", "record_stop")

        if action in ("observe_clip", "record_start", "record_stop"):
            raw_fps = clean_params.get("fps", ECHO_VIDEO_DEFAULT_FPS)
            try:
                fps_val = float(raw_fps if raw_fps is not None else ECHO_VIDEO_DEFAULT_FPS)
            except (TypeError, ValueError):
                fps_val = ECHO_VIDEO_DEFAULT_FPS
            clean_params["fps"] = round(max(ECHO_VIDEO_MIN_FPS, min(ECHO_VIDEO_MAX_FPS, fps_val)), 2)

            if action == "observe_clip":
                try:
                    raw_dur = float(
                        clean_params.get("duration_sec", DESKTOP_OBSERVE_DEFAULT_DURATION_SEC)
                    )
                except (TypeError, ValueError):
                    raw_dur = DESKTOP_OBSERVE_DEFAULT_DURATION_SEC
                clean_params["duration_sec"] = max(
                    DESKTOP_OBSERVE_MIN_DURATION_SEC,
                    min(DESKTOP_OBSERVE_MAX_DURATION_SEC, raw_dur),
                )
            elif action == "record_start":
                if clean_params.get("max_duration_sec") is not None:
                    try:
                        raw_max_dur = float(clean_params["max_duration_sec"])
                    except (TypeError, ValueError):
                        raw_max_dur = DESKTOP_OBSERVE_MAX_DURATION_SEC
                    clean_params["max_duration_sec"] = max(
                        DESKTOP_OBSERVE_MIN_DURATION_SEC,
                        min(DESKTOP_OBSERVE_MAX_DURATION_SEC, raw_max_dur),
                    )
            elif action == "record_stop":
                if clean_params.get("tail_wait_sec") is not None:
                    try:
                        raw_tail = float(clean_params["tail_wait_sec"])
                    except (TypeError, ValueError):
                        raw_tail = 0.0
                    clean_params["tail_wait_sec"] = max(
                        0.0,
                        min(DESKTOP_OBSERVE_MAX_DURATION_SEC, raw_tail),
                    )

            dur_for_timeout = float(
                clean_params.get("duration_sec") or clean_params.get("tail_wait_sec") or 0.0
            )
            effective_timeout = max(float(timeout_sec), dur_for_timeout + 25.0)

        req_id = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        session.pending_rpcs[req_id] = fut
        if expects_clip:
            session.pending_clip_buffers[req_id] = {
                "buf": bytearray(),
                "next_seq": 0,
                "overflow": False,
                "seq_error": False,
            }

        res: Optional[Dict[str, Any]] = None
        entry: Optional[Dict[str, Any]] = None
        try:
            await self.send_agent_json(
                session,
                {"type": "rpc_req", "req_id": req_id, "action": action, "params": clean_params},
            )
            res = await asyncio.wait_for(fut, timeout=effective_timeout)
        finally:
            session.pending_rpcs.pop(req_id, None)
            entry = session.pending_clip_buffers.pop(req_id, None)
            if res is None and entry is not None:
                entry["buf"].clear()

        # Aplatissement SSOT : l'agent Go encapsule les données utiles sous "result"
        if isinstance(res, dict) and isinstance(res.get("result"), dict):
            for k, v in res.pop("result").items():
                res.setdefault(k, v)

        if isinstance(res, dict) and res.get("ok") and entry is not None:
            if entry.get("overflow"):
                entry["buf"].clear()
                return {
                    "ok": False,
                    "error": "clip_too_large",
                    "error_code": "clip_too_large",
                    "message": f"Clip video depasse le plafond de {DESKTOP_CLIP_MAX_BYTES} octets.",
                }
            if entry.get("seq_error"):
                entry["buf"].clear()
                return {
                    "ok": False,
                    "error": "clip_sequence_error",
                    "error_code": "clip_sequence_error",
                    "message": "Erreur de sequence lors du transfert binaire du clip (0x03).",
                }
            res["video_bytes"] = bytes(entry["buf"])
            entry["buf"].clear()
        elif entry is not None:
            entry["buf"].clear()
        return res


_DESKTOP_HUB_INSTANCE: Optional[EchoDesktopHub] = None


def get_desktop_hub() -> EchoDesktopHub:
    """Retourne le singleton process-wide EchoDesktopHub."""
    global _DESKTOP_HUB_INSTANCE
    if _DESKTOP_HUB_INSTANCE is None:
        _DESKTOP_HUB_INSTANCE = EchoDesktopHub()
    return _DESKTOP_HUB_INSTANCE


def reset_desktop_hub() -> None:
    """Réinitialise le singleton EchoDesktopHub (utile pour les suites de tests)."""
    global _DESKTOP_HUB_INSTANCE
    _DESKTOP_HUB_INSTANCE = None
