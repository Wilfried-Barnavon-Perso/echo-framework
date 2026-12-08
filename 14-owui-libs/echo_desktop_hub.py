# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Desktop Hub
author: ECHO Framework
version: 6.38.2.1
description: Hub WSS multiplexé in-memory pour les agents ECHO Remote Desktop (B2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.38.2.1: Création du Hub WSS multiplexé in-memory (DesktopAgentSession, EchoDesktopHub, contrôle 3 modes).

import asyncio
from dataclasses import dataclass, field
import json
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

from echo_constants import (
    DESKTOP_CAPTURE_AUDIO_MAX_SEC,
    DESKTOP_MODE_OBSERVE,
    DESKTOP_MODE_PRIVATE,
    DESKTOP_MODES_SET,
    DESKTOP_MUTATING_ACTIONS,
    DESKTOP_OBSERVE_ACTIONS,
    DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
    DESKTOP_WS_CHAN_AUDIO,
    DESKTOP_WS_CHAN_VIDEO,
)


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
    """Erreur levée lorsque le mode courant (private / observe) bloque l'opération demandée."""

    def __init__(
        self,
        error_code: str,
        message: str = "",
        status_code: int = 423,
    ) -> None:
        self.error_code = error_code
        self.status_code = status_code
        super().__init__(message or error_code)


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
    mode: str = DESKTOP_MODE_PRIVATE
    monitor_id: int = 0
    monitors: List[Dict[str, Any]] = field(default_factory=list)
    encoders: List[str] = field(default_factory=list)
    active_encoder: str = ""
    audio_active: bool = False
    connected_at: float = field(default_factory=time.time)
    last_heartbeat_at: float = field(default_factory=time.time)
    video_subscribers: Dict[str, Any] = field(default_factory=dict)
    audio_subscribers: Dict[str, Any] = field(default_factory=dict)
    pending_rpcs: Dict[str, asyncio.Future] = field(default_factory=dict)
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
    async def _close_subscribers(subscribers: Dict[str, Any]) -> None:
        for _, sub_ws in list(subscribers.items()):
            try:
                await sub_ws.close(code=1001)
            except Exception:
                pass
        subscribers.clear()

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
    ) -> DesktopAgentSession:
        """Enregistre un agent connecté en mode privé strict par défaut."""
        key = (user_id, device_id)
        old = self._sessions.get(key)
        if old is not None:
            self._fail_pending_rpcs(old.pending_rpcs, "desktop_replaced")
            await self._close_subscribers(old.video_subscribers)
            await self._close_subscribers(old.audio_subscribers)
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
            mode=DESKTOP_MODE_PRIVATE,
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
        await self._close_subscribers(session.video_subscribers)
        await self._close_subscribers(session.audio_subscribers)
        return {
            "device_id": device_id,
            "online": False,
            "mode": DESKTOP_MODE_PRIVATE,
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

    async def handle_agent_binary(self, session: DesktopAgentSession, data: bytes) -> None:
        """Multiplexe les trames binaires vidéo (0x01) et audio (0x02) vers les abonnés UI."""
        if not data or len(data) < 2:
            return
        chan = data[0]
        payload = data[1:]

        if chan == DESKTOP_WS_CHAN_VIDEO:
            had_subscribers = bool(session.video_subscribers)
            for sub_id, sub_ws in list(session.video_subscribers.items()):
                try:
                    await sub_ws.send_bytes(payload)
                except Exception:
                    session.video_subscribers.pop(sub_id, None)
            if had_subscribers and not session.video_subscribers:
                try:
                    await self.send_agent_json(session, {"type": "stream_stop"})
                except Exception:
                    pass
        elif chan == DESKTOP_WS_CHAN_AUDIO:
            had_subscribers = bool(session.audio_subscribers)
            for sub_id, sub_ws in list(session.audio_subscribers.items()):
                try:
                    await sub_ws.send_bytes(payload)
                except Exception:
                    session.audio_subscribers.pop(sub_id, None)
            if had_subscribers and not session.audio_subscribers:
                session.audio_active = False
                try:
                    await self.send_agent_json(session, {"type": "audio_stop"})
                except Exception:
                    pass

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
            if isinstance(mode, str) and mode in DESKTOP_MODES_SET:
                session.mode = mode
            if msg.get("monitor_id") is not None:
                try:
                    session.monitor_id = int(msg["monitor_id"])
                except (TypeError, ValueError):
                    pass
            if isinstance(msg.get("monitors"), list):
                session.monitors = [m for m in msg["monitors"] if isinstance(m, dict)]
            if isinstance(msg.get("active_encoder"), str):
                session.active_encoder = msg["active_encoder"]
            if msg.get("audio_active") is not None:
                session.audio_active = bool(msg["audio_active"])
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
        was_empty = len(session.audio_subscribers) == 0
        session.audio_subscribers[sub_id] = ws
        if was_empty:
            session.audio_active = True
            await self.send_agent_json(session, {"type": "audio_start"})

    async def unsubscribe_audio(self, user_id: str, device_id: str, sub_id: str) -> None:
        """Désabonne un flux audio UI et coupe la capture agent si plus aucun auditeur."""
        session = self._sessions.get((user_id, device_id))
        if session is None:
            return
        was_non_empty = bool(session.audio_subscribers)
        session.audio_subscribers.pop(sub_id, None)
        if was_non_empty and not session.audio_subscribers:
            session.audio_active = False
            try:
                await self.send_agent_json(session, {"type": "audio_stop"})
            except Exception:
                pass

    async def forward_ui_input(self, user_id: str, device_id: str, msg: Dict[str, Any]) -> None:
        """Relaie un acquittement frameAck ou un événement HID humain UI vers l'agent."""
        session = self._require_session(user_id, device_id)
        mtype = msg.get("type")
        if mtype == "frameAck":
            await self.send_agent_json(session, msg)
        elif mtype in {"mouse", "key", "paste", "release"}:
            await self.send_agent_json(session, {"type": "input", "payload": msg})

    async def set_mode(self, user_id: str, device_id: str, mode: str) -> Dict[str, Any]:
        """Change le mode de visibilité IA (private / observe / control) d'un agent connecté."""
        if mode not in DESKTOP_MODES_SET:
            raise ValueError(f"Mode desktop invalide: {mode}")
        session = self._require_session(user_id, device_id)
        session.mode = mode
        await self.send_agent_json(session, {"type": "set_mode", "mode": mode})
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
    ) -> Dict[str, Any]:
        """Exécute un RPC IA sur l'agent en appliquant la matrice de contrôle à 3 modes."""
        session = self._require_session(user_id, device_id)
        if session.mode == DESKTOP_MODE_PRIVATE:
            raise DesktopAccessDeniedError("desktop_private", "Desktop is in private mode", 423)
        if session.mode == DESKTOP_MODE_OBSERVE and action in DESKTOP_MUTATING_ACTIONS:
            raise DesktopAccessDeniedError("desktop_observe_only", "Desktop is in observe-only mode", 423)
        if action not in DESKTOP_OBSERVE_ACTIONS and action not in DESKTOP_MUTATING_ACTIONS:
            raise ValueError(f"Action RPC desktop inconnue: {action}")

        clean_params = dict(params or {})
        if action == "capture_audio":
            try:
                raw_dur = int(clean_params.get("duration_sec", 5))
            except (TypeError, ValueError):
                raw_dur = 5
            clean_params["duration_sec"] = max(1, min(DESKTOP_CAPTURE_AUDIO_MAX_SEC, raw_dur))

        req_id = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        session.pending_rpcs[req_id] = fut
        try:
            await self.send_agent_json(
                session,
                {"type": "rpc_req", "req_id": req_id, "action": action, "params": clean_params},
            )
            return await asyncio.wait_for(fut, timeout=timeout_sec)
        finally:
            session.pending_rpcs.pop(req_id, None)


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
