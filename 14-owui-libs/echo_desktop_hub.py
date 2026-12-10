# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Desktop Hub
author: ECHO Framework
version: 6.43.1.1
description: Hub WSS multiplexé in-memory pour les agents ECHO Remote Desktop (B2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.43.1.1: Exécution PTY contingente à shell ('powershell' -> LF/CRLF vers CR et CR+CR sur multiligne sans altérer POSIX bash/sh, Ctrl+C sur timeout, nettoyage _clean_windows_exec_output sur prompt/sentinelle collés).
# 6.43.0.1: Reset et blocage de clipboard_enabled sur tous les modes hors DESKTOP_VIEWER_ALLOWED_MODES (local_only et remote_console, HTTP 423 desktop_remote_console).
# 6.42.4.2: Support multi-sessions ConPTY PowerShell wint_* (canal 0x04, DesktopTerminalSession, exec OSC 777, signaux, verrou agent_locked=True, WS subscribe/send_user_bytes).
# 6.42.4.1: Mode remote_console (coupure flux viewer/audio), verrou clipboard_enabled (OFF par défaut), set_clipboard_enabled, relais clipboard_sync/text et garde clipboard_read/write.
# 6.42.2.1: Ajout de agent_version sur DesktopAgentSession, register_agent() et to_live_dict().

import asyncio
from dataclasses import dataclass, field
import inspect
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import uuid

from echo_constants import (
    DESKTOP_AI_CONTROL_MODES,
    DESKTOP_AI_OBSERVE_MODES,
    DESKTOP_CLIP_MAX_BYTES,
    DESKTOP_MODE_LOCAL_ONLY,
    DESKTOP_MODE_REMOTE_CONSOLE,
    DESKTOP_MODE_USER_CONTROL,
    DESKTOP_MODE_USER_VIEW,
    DESKTOP_MODES_SET,
    DESKTOP_MUTATING_ACTIONS,
    DESKTOP_OBSERVE_ACTIONS,
    DESKTOP_OBSERVE_DEFAULT_DURATION_SEC,
    DESKTOP_OBSERVE_MAX_DURATION_SEC,
    DESKTOP_OBSERVE_MIN_DURATION_SEC,
    DESKTOP_RPC_DEFAULT_TIMEOUT_SEC,
    DESKTOP_TERMINAL_ALLOWED_MODES,
    DESKTOP_UI_INPUT_ALLOWED_MODES,
    DESKTOP_VIEWER_ALLOWED_MODES,
    DESKTOP_WS_CHAN_AUDIO,
    DESKTOP_WS_CHAN_CLIP,
    DESKTOP_WS_CHAN_TERMINAL,
    DESKTOP_WS_CHAN_VIDEO,
    ECHO_VIDEO_DEFAULT_FPS,
    ECHO_VIDEO_MAX_FPS,
    ECHO_VIDEO_MIN_FPS,
    TERMINAL_DEAD_RETENTION_SEC,
    TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
    TERMINAL_DEFAULT_READ_LINES,
    TERMINAL_DEFAULT_WAIT_MS,
    TERMINAL_MAX_BUFFER_BYTES,
    TERMINAL_MAX_EXEC_TIMEOUT_SEC,
    TERMINAL_MAX_GLOBAL,
    TERMINAL_MAX_READ_LINES,
    TERMINAL_MAX_WAIT_MS,
    TERMINAL_MAX_WINDOWS_PER_CHAT,
    TERMINAL_SESSION_PREFIX_WINDOWS,
    TERMINAL_WINDOWS_IDLE_TTL_SEC,
    normalize_desktop_mode,
)

DESKTOP_VIDEO_SEND_TIMEOUT_SEC = 10.0
DESKTOP_AUDIO_SEND_TIMEOUT_SEC = 5.0
DESKTOP_TERMINAL_SEND_TIMEOUT_SEC = 5.0
_WEBM_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_WEBM_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_WEBM_INIT_MAX_BYTES = 65536

_TERMINAL_RPC_ACTIONS = frozenset({"term_open", "term_resize", "term_close"})

_TERMINAL_SIGNAL_MAP: Dict[str, str] = {
    "ctrl_a": "\x01", "ctrl_c": "\x03", "ctrl_d": "\x04", "ctrl_e": "\x05", "ctrl_l": "\x0c",
    "ctrl_r": "\x12", "ctrl_u": "\x15", "ctrl_z": "\x1a",
    "enter": "\r", "tab": "\t", "shift_tab": "\x1b[Z", "esc": "\x1b", "backspace": "\x7f",
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D",
    "home": "\x1b[H", "end": "\x1b[F", "page_up": "\x1b[5~", "page_down": "\x1b[6~",
    "delete": "\x1b[3~", "insert": "\x1b[2~",
}

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])")


def _strip_ansi_and_cr(raw_text: str) -> str:
    """Retire les séquences ANSI (CSI/OSC) et résout les retours chariot \\r sans casser \\r\\n."""
    if not raw_text:
        return ""
    cleaned = _ANSI_ESCAPE_RE.sub("", raw_text).replace("\r\n", "\n")
    resolved_lines: List[str] = []
    for line in cleaned.split("\n"):
        if "\r" in line:
            parts = line.split("\r")
            non_empty = [p for p in parts if p != ""]
            resolved_lines.append(parts[-1] if parts[-1] != "" else (non_empty[-1] if non_empty else ""))
        else:
            resolved_lines.append(line)
    return "\n".join(resolved_lines)


_WIN_TRAILING_SENTINEL_RE = re.compile(
    r"(?:\s*PS\s+[^\r\n>]*>\s*(?:>\s*)?)?(?:>\s*)?(?:\$__echo_ec\s*=\s*0;\s*\$global:LASTEXITCODE\s*=\s*0|if\s*\(\$LASTEXITCODE\s*-is\s*\[int\]).*$"
)
_WIN_TRAILING_OSC_RE = re.compile(
    r"(?:\s*PS\s+[^\r\n>]*>\s*(?:>\s*)?)?(?:>\s*)?[^\r\n]*(?:777;echo_done;|echo_done;).*$"
)


def _clean_windows_exec_output(raw_slice_text: str, marker_start: int, clean_cmd: str, token: str) -> str:
    """Nettoie la sortie capturée avant la sentinelle OSC 777 (ANSI/CR, écho PowerShell et sentinelle)."""
    raw_before = raw_slice_text[:marker_start]
    cleaned = _strip_ansi_and_cr(raw_before)
    if not cleaned:
        return ""
    lines = cleaned.splitlines()
    osc_needle = f"echo_done;{token};"
    cmd_lines = [ln.strip() for ln in clean_cmd.splitlines() if ln.strip()]

    idx = 0
    if idx < len(lines):
        first_stripped = lines[idx].strip()
        if "$__echo_ec = 0" in first_stripped or "$global:LASTEXITCODE = 0" in first_stripped:
            idx += 1

    cmd_idx = 0
    while idx < len(lines) and cmd_idx < len(cmd_lines):
        cur_ln = lines[idx].strip()
        cur_no_ps2 = cur_ln[3:].strip() if cur_ln.startswith(">> ") else cur_ln
        cur_after_gt = cur_ln.split(">", 1)[-1].strip() if ">" in cur_ln else cur_ln
        target_cmd = cmd_lines[cmd_idx]
        if cur_ln == target_cmd or cur_no_ps2 == target_cmd or cur_after_gt == target_cmd:
            idx += 1
            cmd_idx += 1
        else:
            break

    filtered: List[str] = []
    for ln in lines[idx:]:
        stripped_ln = ln.strip()
        if stripped_ln == ">>":
            continue
        if (
            "$__echo_ec = 0; $global:LASTEXITCODE = 0" in ln
            or "if ($LASTEXITCODE -is [int]" in ln
        ):
            prefix = _WIN_TRAILING_SENTINEL_RE.sub("", ln).rstrip()
            if prefix:
                filtered.append(prefix)
            continue
        if osc_needle in ln or "777;echo_done;" in ln:
            prefix = _WIN_TRAILING_OSC_RE.sub("", ln).rstrip()
            if prefix:
                filtered.append(prefix)
            continue
        filtered.append(ln)

    while filtered and (
        filtered[-1] == ""
        or re.fullmatch(r"(?:PS\s+[^\r\n>]*>\s*(?:>\s*)?|>>\s*)", filtered[-1])
    ):
        filtered.pop()
    if filtered:
        filtered[-1] = re.sub(
            r"\s*PS\s+[A-Za-z]:\\[^\r\n>]*>\s*(?:>\s*)?$",
            "",
            filtered[-1],
        ).rstrip()
    while filtered and filtered[0] == "":
        filtered.pop(0)
    while filtered and filtered[-1] == "":
        filtered.pop()
    return "\n".join(filtered)


def pack_terminal_frame(session_id: str, data: bytes) -> bytes:
    """Empaquette une charge PTY binaire sur le canal 0x04 ([0x04][1B sid_len][sid_bytes][raw_bytes])."""
    sid_bytes = str(session_id or "").encode("utf-8")
    if not sid_bytes or len(sid_bytes) > 255:
        raise ValueError("Identifiant de session terminale invalide pour le framing 0x04.")
    payload = data if isinstance(data, (bytes, bytearray, memoryview)) else bytes(data)
    return bytes([DESKTOP_WS_CHAN_TERMINAL, len(sid_bytes)]) + sid_bytes + bytes(payload)


def unpack_terminal_frame(pkt: bytes) -> Tuple[str, bytes, bool]:
    """Dépaquette une trame PTY binaire 0x04 -> (session_id, raw_bytes, ok)."""
    if not isinstance(pkt, (bytes, bytearray, memoryview)) or len(pkt) < 2:
        return ("", b"", False)
    raw = bytes(pkt)
    if raw[0] != DESKTOP_WS_CHAN_TERMINAL:
        return ("", b"", False)
    sid_len = raw[1]
    if sid_len == 0 or len(raw) < 2 + sid_len:
        return ("", b"", False)
    try:
        sid = raw[2 : 2 + sid_len].decode("utf-8")
    except UnicodeDecodeError:
        return ("", b"", False)
    return (sid, raw[2 + sid_len :], True)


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


class DesktopTerminalQuotaError(Exception):
    """Erreur levée lorsque le quota maximal de terminaux PTY Windows est atteint."""

    def __init__(
        self,
        message: str = "Quota maximal de sessions terminales Windows atteint.",
        error_code: str = "terminal_quota_exceeded",
        status_code: int = 429,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(message)


@dataclass
class DesktopTerminalSession:
    """Session PTY PowerShell multiplexée sur canal WSS 0x04 pour un poste Windows."""

    session_id: str
    user_id: str
    chat_id: str
    device_id: str
    device_name: str
    name: str
    mode: str = "windows"
    shell: str = "powershell"
    account_id: str = ""
    target: str = ""
    agent_locked: bool = True
    alive: bool = True
    exit_code: Optional[int] = None
    buffer: bytearray = field(default_factory=bytearray)
    cursor: int = 0
    truncated: bool = False
    created_at: float = field(default_factory=time.time)
    last_activity_at: float = field(default_factory=time.time)
    closed_at: Optional[float] = None
    subscribers: Dict[str, Any] = field(default_factory=dict)
    output_event: asyncio.Event = field(default_factory=asyncio.Event)
    exec_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        if not self.account_id:
            self.account_id = self.device_id
        if not self.target:
            self.target = f"{self.device_name} (PowerShell)"

    def to_dict(self) -> Dict[str, Any]:
        """Retourne le descripteur JSON aligné sur worker_api.py."""
        return {
            "id": self.session_id,
            "chat_id": self.chat_id,
            "user_id": self.user_id,
            "name": self.name,
            "mode": self.mode,
            "account_id": self.account_id or self.device_id,
            "device_id": self.device_id,
            "target": self.target or f"{self.device_name} (PowerShell)",
            "alive": self.alive,
            "agent_locked": self.agent_locked,
            "exit_code": self.exit_code,
            "cursor": self.cursor,
            "created_at": self.created_at,
            "last_activity_at": self.last_activity_at,
        }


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
    clipboard_enabled: bool = False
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
            "clipboard_enabled": self.clipboard_enabled,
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
        self._terminals: Dict[str, DesktopTerminalSession] = {}
        self._terminal_exit_hook: Optional[Callable[[DesktopTerminalSession], Any]] = None

    def set_terminal_exit_hook(
        self,
        cb: Optional[Callable[[DesktopTerminalSession], Any]],
    ) -> None:
        """Enregistre un hook optionnel déclenché lorsqu'un terminal Windows se ferme."""
        self._terminal_exit_hook = cb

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

    @staticmethod
    def _ensure_viewer_allowed(mode: str) -> None:
        if mode in DESKTOP_VIEWER_ALLOWED_MODES:
            return
        if mode == DESKTOP_MODE_REMOTE_CONSOLE:
            raise DesktopAccessDeniedError(
                "desktop_remote_console",
                "Le poste est en mode Remote Console.",
                423,
            )
        raise DesktopAccessDeniedError(
            "desktop_local_only",
            "Le poste est en mode Local Only.",
            423,
        )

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
            await self._close_device_terminals(user_id, device_id, reason="desktop_replaced")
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
        await self._close_device_terminals(user_id, device_id, reason="desktop_offline")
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

    async def send_agent_binary(self, session: DesktopAgentSession, data: bytes) -> None:
        """Transmet une trame binaire à l'agent sous verrou d'envoi."""
        async with session._send_lock:
            await session.ws.send_bytes(data)

    async def _invoke_terminal_exit_hook(self, term: DesktopTerminalSession) -> None:
        cb = self._terminal_exit_hook
        if cb is None:
            return
        try:
            res = cb(term)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    async def _close_device_terminals(
        self,
        user_id: str,
        device_id: str,
        reason: str = "desktop_closed",
    ) -> List[str]:
        """Clôt toutes les sessions PTY Windows actives associées à (user_id, device_id)."""
        closed_ids: List[str] = []
        now = time.time()
        for term in list(self._terminals.values()):
            if term.user_id != user_id or term.device_id != device_id or not term.alive:
                continue
            term.alive = False
            term.closed_at = now
            term.output_event.set()
            await self._close_subscribers(term.subscribers, code=1000, reason=reason)
            await self._invoke_terminal_exit_hook(term)
            closed_ids.append(term.session_id)
        return closed_ids

    def _evict_expired_terminals(self) -> None:
        """Supprime les sessions terminales fermées au-delà de TERMINAL_DEAD_RETENTION_SEC."""
        now = time.time()
        for sid, term in list(self._terminals.items()):
            if (
                not term.alive
                and term.closed_at is not None
                and (now - term.closed_at) > TERMINAL_DEAD_RETENTION_SEC
            ):
                self._terminals.pop(sid, None)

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
        elif chan == DESKTOP_WS_CHAN_TERMINAL:
            sid, raw_bytes, ok = unpack_terminal_frame(data)
            if not ok or not raw_bytes:
                return
            term = self._terminals.get(sid)
            if term is None or term.user_id != session.user_id or term.device_id != session.device_id:
                return
            term.buffer.extend(raw_bytes)
            term.cursor += len(raw_bytes)
            term.last_activity_at = time.time()
            if len(term.buffer) > TERMINAL_MAX_BUFFER_BYTES:
                overflow = len(term.buffer) - TERMINAL_MAX_BUFFER_BYTES
                del term.buffer[:overflow]
                term.truncated = True
            term.output_event.set()

            if term.subscribers:
                meta_txt = json.dumps({"type": "output", "end": term.cursor, "truncated": False})
                targets = list(term.subscribers.items())

                async def _send_term_sub(sub_ws: Any) -> None:
                    await asyncio.wait_for(
                        sub_ws.send_text(meta_txt),
                        timeout=DESKTOP_TERMINAL_SEND_TIMEOUT_SEC,
                    )
                    await asyncio.wait_for(
                        sub_ws.send_bytes(raw_bytes),
                        timeout=DESKTOP_TERMINAL_SEND_TIMEOUT_SEC,
                    )

                results = await asyncio.gather(
                    *(_send_term_sub(sub_ws) for _, sub_ws in targets),
                    return_exceptions=True,
                )
                for (sub_id, sub_ws), res in zip(targets, results):
                    if isinstance(res, Exception):
                        term.subscribers.pop(sub_id, None)
                        try:
                            await sub_ws.close(code=1011, reason="slow_terminal_viewer")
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
            if isinstance(mode, str) and mode.strip():
                norm_mode = normalize_desktop_mode(mode)
                if norm_mode in DESKTOP_MODES_SET:
                    session.mode = norm_mode
            if session.mode in (
                DESKTOP_MODE_LOCAL_ONLY,
                DESKTOP_MODE_REMOTE_CONSOLE,
                DESKTOP_MODE_USER_VIEW,
            ):
                session.bound_chat_id = None
            if "clipboard_enabled" in msg:
                session.clipboard_enabled = bool(msg.get("clipboard_enabled", False))
            if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
                session.clipboard_enabled = False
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
            if session.mode == DESKTOP_MODE_LOCAL_ONLY or session.session_locked:
                await self._close_device_terminals(
                    session.user_id,
                    session.device_id,
                    reason="desktop_session_locked" if session.session_locked else "desktop_local_only",
                )
            return session.to_live_dict()
        if mtype == "term_exit":
            sid = str(msg.get("session_id") or "").strip()
            term = self._terminals.get(sid)
            if term is not None and term.user_id == session.user_id and term.device_id == session.device_id:
                term.alive = False
                raw_ec = msg.get("exit_code")
                try:
                    term.exit_code = int(raw_ec) if raw_ec is not None else 0
                except (TypeError, ValueError):
                    term.exit_code = 0
                term.closed_at = time.time()
                term.output_event.set()
                await self._close_subscribers(term.subscribers, code=1000)
                await self._invoke_terminal_exit_hook(term)
            return None
        if mtype == "clipboard_sync":
            if (
                session.mode == DESKTOP_MODE_USER_CONTROL
                and session.clipboard_enabled
                and session.video_subscribers
            ):
                payload_txt = json.dumps({
                    "type": "clipboard_sync",
                    "text": str(msg.get("text") or "")[:262144],
                })
                await asyncio.gather(
                    *(
                        asyncio.wait_for(
                            sub_ws.send_text(payload_txt),
                            timeout=DESKTOP_VIDEO_SEND_TIMEOUT_SEC,
                        )
                        for sub_ws in list(session.video_subscribers.values())
                    ),
                    return_exceptions=True,
                )
            return None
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
        self._ensure_viewer_allowed(session.mode)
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
        self._ensure_viewer_allowed(session.mode)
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
            self._ensure_viewer_allowed(session.mode)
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
        if mtype == "paste" and not session.clipboard_enabled:
            return False
        if mtype in {"mouse", "key", "text", "paste", "release"}:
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
        """Change le mode du poste (6 niveaux souverains)."""
        mode = normalize_desktop_mode(mode)
        session = self._require_session(user_id, device_id)
        session.mode = mode
        if mode in (
            DESKTOP_MODE_LOCAL_ONLY,
            DESKTOP_MODE_REMOTE_CONSOLE,
            DESKTOP_MODE_USER_VIEW,
        ):
            session.bound_chat_id = None
        else:
            clean_cid = str(chat_id or "").strip()
            if clean_cid:
                session.bound_chat_id = clean_cid
        had_video = False
        had_audio = False
        if mode not in DESKTOP_VIEWER_ALLOWED_MODES:
            close_reason = (
                "desktop_remote_console"
                if mode == DESKTOP_MODE_REMOTE_CONSOLE
                else "desktop_local_only"
            )
            had_video = bool(session.video_subscribers)
            had_audio = bool(session.audio_subscribers) or session.audio_active
            await self._close_subscribers(
                session.video_subscribers,
                code=4023,
                reason=close_reason,
            )
            await self._close_subscribers(
                session.audio_subscribers,
                code=4023,
                reason=close_reason,
            )
            session.audio_active = False
            self._reset_audio_stream_state(session)
            for entry in session.pending_clip_buffers.values():
                buf = entry.get("buf")
                if isinstance(buf, bytearray):
                    buf.clear()
            session.clipboard_enabled = False
            session.pending_clip_buffers.clear()
        if mode == DESKTOP_MODE_LOCAL_ONLY:
            await self._close_device_terminals(user_id, device_id, reason="desktop_local_only")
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

    async def set_clipboard_enabled(
        self,
        user_id: str,
        device_id: str,
        enabled: bool,
    ) -> Dict[str, Any]:
        """Active ou désactive le partage du presse-papiers du poste distant."""
        session = self._require_session(user_id, device_id)
        if session.mode not in DESKTOP_VIEWER_ALLOWED_MODES:
            if session.mode == DESKTOP_MODE_REMOTE_CONSOLE:
                raise DesktopAccessDeniedError(
                    "desktop_remote_console",
                    "Le poste est en mode Remote Console.",
                    423,
                )
            raise DesktopAccessDeniedError(
                "desktop_local_only",
                "Le poste est en mode Local Only.",
                423,
            )
        next_enabled = bool(enabled)
        session.clipboard_enabled = next_enabled
        await self.send_agent_json(
            session,
            {"type": "set_clipboard", "enabled": next_enabled},
        )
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
        """Exécute un RPC IA sur l'agent en appliquant la matrice de contrôle à 6 modes et le flux 0x03."""
        session = self._require_session(user_id, device_id)
        is_terminal_rpc = action in _TERMINAL_RPC_ACTIONS
        if is_terminal_rpc:
            if session.mode == DESKTOP_MODE_LOCAL_ONLY:
                raise DesktopAccessDeniedError("desktop_local_only", "Desktop is in local_only mode", 423)
            if session.mode not in DESKTOP_TERMINAL_ALLOWED_MODES:
                raise DesktopAccessDeniedError(
                    "desktop_local_only",
                    "Desktop mode forbids terminal access",
                    423,
                )
        else:
            if session.mode == DESKTOP_MODE_LOCAL_ONLY:
                raise DesktopAccessDeniedError("desktop_local_only", "Desktop is in local_only mode", 423)
            if session.mode == DESKTOP_MODE_REMOTE_CONSOLE:
                raise DesktopAccessDeniedError(
                    "desktop_remote_console",
                    "Desktop is in remote_console mode",
                    423,
                )
            if session.mode == DESKTOP_MODE_USER_VIEW:
                raise DesktopAccessDeniedError("desktop_user_view", "Desktop is in user_view mode", 423)
            if session.mode not in DESKTOP_AI_OBSERVE_MODES:
                raise DesktopAccessDeniedError("desktop_user_view", "Desktop mode forbids AI observation", 423)
            if action in DESKTOP_MUTATING_ACTIONS and session.mode not in DESKTOP_AI_CONTROL_MODES:
                raise DesktopAccessDeniedError("desktop_observe_only", "Desktop mode forbids AI control", 423)
            if action not in DESKTOP_OBSERVE_ACTIONS and action not in DESKTOP_MUTATING_ACTIONS:
                raise ValueError(f"Action RPC desktop inconnue: {action}")
            if action in ("clipboard_write", "clipboard_read") and not session.clipboard_enabled:
                raise DesktopAccessDeniedError(
                    "desktop_clipboard_disabled",
                    "Desktop clipboard sharing is disabled",
                    423,
                )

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

    async def open_terminal(
        self,
        user_id: str,
        chat_id: str,
        device_id: str,
        name: Optional[str] = None,
        cols: int = 120,
        rows: int = 32,
        shell: str = "powershell",
    ) -> Dict[str, Any]:
        """Ouvre une session PTY PowerShell (wint_*) sur un poste Windows autorisé (verrouillée par défaut)."""
        self._evict_expired_terminals()
        session = self._require_session(user_id, device_id)
        if session.mode == DESKTOP_MODE_LOCAL_ONLY:
            raise DesktopAccessDeniedError(
                "desktop_local_only",
                "Le poste Windows est en mode Local Only.",
                423,
            )
        if session.mode not in DESKTOP_TERMINAL_ALLOWED_MODES:
            raise DesktopAccessDeniedError(
                "desktop_local_only",
                "Le mode courant du poste Windows interdit l'ouverture d'un terminal.",
                423,
            )
        if session.session_locked:
            raise DesktopAccessDeniedError(
                "desktop_session_locked",
                "La session Windows du poste distant est verrouillée.",
                423,
            )

        now = time.time()
        chat_alive = sum(
            1
            for t in self._terminals.values()
            if t.alive
            and t.user_id == user_id
            and t.chat_id == chat_id
            and (now - t.last_activity_at) <= TERMINAL_WINDOWS_IDLE_TTL_SEC
        )
        if chat_alive >= TERMINAL_MAX_WINDOWS_PER_CHAT:
            raise DesktopTerminalQuotaError(
                f"Quota atteint : maximum {TERMINAL_MAX_WINDOWS_PER_CHAT} terminaux Windows actifs par conversation."
            )
        global_alive = sum(
            1
            for t in self._terminals.values()
            if t.alive and (now - t.last_activity_at) <= TERMINAL_WINDOWS_IDLE_TTL_SEC
        )
        if global_alive >= TERMINAL_MAX_GLOBAL:
            raise DesktopTerminalQuotaError(
                f"Quota global atteint : maximum {TERMINAL_MAX_GLOBAL} terminaux Windows actifs."
            )

        sid = f"{TERMINAL_SESSION_PREFIX_WINDOWS}{uuid.uuid4().hex[:12]}"
        safe_cols = max(10, min(int(cols or 120), 500))
        safe_rows = max(5, min(int(rows or 32), 200))
        clean_shell = (shell or "powershell").strip().lower() or "powershell"
        clean_name = (name or "").strip() or f"{session.name} (PowerShell)"
        term = DesktopTerminalSession(
            session_id=sid,
            user_id=user_id,
            chat_id=chat_id,
            device_id=device_id,
            device_name=session.name,
            name=clean_name,
            mode="windows",
            shell=clean_shell,
            account_id=device_id,
            target=f"{session.name} (PowerShell)",
            agent_locked=True,
            alive=True,
            created_at=now,
            last_activity_at=now,
        )
        self._terminals[sid] = term
        try:
            rpc_res = await self.send_rpc(
                user_id,
                device_id,
                "term_open",
                {
                    "session_id": sid,
                    "cols": safe_cols,
                    "rows": safe_rows,
                    "shell": clean_shell,
                },
                chat_id=chat_id,
            )
            if not isinstance(rpc_res, dict) or not rpc_res.get("ok"):
                err_detail = (
                    (rpc_res or {}).get("message")
                    or (rpc_res or {}).get("error")
                    or "Échec d'ouverture du terminal ConPTY."
                )
                raise RuntimeError(str(err_detail))
        except Exception:
            self._terminals.pop(sid, None)
            raise
        return term.to_dict()

    def list_terminals(self, user_id: str, chat_id: str) -> List[Dict[str, Any]]:
        """Liste les sessions PTY Windows d'une conversation après éviction des sessions expirées."""
        self._evict_expired_terminals()
        items = [
            t.to_dict()
            for t in self._terminals.values()
            if t.user_id == user_id and t.chat_id == chat_id
        ]
        items.sort(key=lambda item: (float(item.get("created_at") or 0.0), str(item.get("id") or "")))
        return items

    def get_terminal(
        self,
        session_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[DesktopTerminalSession]:
        """Retourne la DesktopTerminalSession cible ou None si absente / non autorisée."""
        term = self._terminals.get((session_id or "").strip())
        if term is None:
            return None
        if user_id is not None and term.user_id != user_id:
            return None
        return term

    def read_terminal_buffer(
        self,
        session_id: str,
        tail_lines: int = TERMINAL_DEFAULT_READ_LINES,
        since_cursor: int = 0,
    ) -> Dict[str, Any]:
        """Lit la sortie nettoyée (sans ANSI) du tampon circulaire d'un terminal Windows."""
        clean_sid = (session_id or "").strip()
        term = self._terminals.get(clean_sid)
        if term is None:
            return {
                "ok": False,
                "status": "error",
                "error_code": "not_found",
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }

        buffered = bytes(term.buffer)
        curr_cursor = term.cursor
        is_trunc = term.truncated

        safe_since = max(0, int(since_cursor or 0))
        if safe_since > 0 and curr_cursor >= safe_since:
            delta = curr_cursor - safe_since
            truncated_slice = delta > len(buffered)
            raw_bytes = buffered[-delta:] if delta > 0 else b""
        else:
            truncated_slice = is_trunc
            raw_bytes = buffered

        raw_text = raw_bytes.decode("utf-8", errors="replace")
        cleaned = _strip_ansi_and_cr(raw_text)
        safe_tail = max(1, min(int(tail_lines or TERMINAL_DEFAULT_READ_LINES), TERMINAL_MAX_READ_LINES))
        if cleaned:
            lines = cleaned.splitlines()
            if len(lines) > safe_tail:
                lines = lines[-safe_tail:]
                truncated_slice = True
                cleaned = "\n".join(lines)

        return {
            "ok": True,
            "status": "success",
            "text": cleaned,
            "output": cleaned,
            "cursor": curr_cursor,
            "truncated": truncated_slice,
            "total_buffered_bytes": len(buffered),
            "session": term.to_dict(),
        }

    async def write_terminal_input(
        self,
        session_id: str,
        input_text: Optional[str] = None,
        actor: str = "agent",
        append_newline: bool = True,
        signal: Optional[str] = None,
        signal_repeat: int = 1,
        wait_ms: int = TERMINAL_DEFAULT_WAIT_MS,
    ) -> Dict[str, Any]:
        """Envoie une saisie ou un signal PTY (23 touches) vers l'agent Windows sur canal 0x04."""
        clean_sid = (session_id or "").strip()
        term = self._terminals.get(clean_sid)
        if term is None:
            return {
                "ok": False,
                "status": "error",
                "error_code": "not_found",
                "http_status": 404,
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        if not term.alive:
            return {
                "ok": False,
                "status": "error",
                "error_code": "terminal_closed",
                "http_status": 409,
                "session_id": clean_sid,
                "error": "Session terminale terminée.",
            }

        clean_actor = (actor or "agent").strip().lower()
        if clean_actor != "user" and term.agent_locked:
            return {
                "ok": False,
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "session_id": term.session_id,
                "name": term.name,
                "agent_locked": True,
                "error": "Session terminale verrouillée en lecture seule.",
            }

        if signal is not None:
            sig_key = str(signal).strip().lower()
            if sig_key not in _TERMINAL_SIGNAL_MAP:
                return {
                    "ok": False,
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "http_status": 400,
                    "error": f"Signal terminal invalide : {sig_key}",
                }
            try:
                repeat = max(1, min(int(signal_repeat if signal_repeat is not None else 1), 100))
            except (TypeError, ValueError):
                repeat = 1
            payload_str = (str(input_text) if input_text is not None else "") + _TERMINAL_SIGNAL_MAP[sig_key] * repeat
        elif input_text is not None:
            text_input = str(input_text)
            clean_shell = (term.shell or "powershell").strip().lower()
            if append_newline:
                if clean_shell in ("powershell", "pwsh"):
                    if text_input.endswith("\r\n"):
                        text_input = text_input[:-2] + "\r"
                    elif text_input.endswith("\n"):
                        text_input = text_input[:-1] + "\r"
                    elif not text_input.endswith("\r"):
                        text_input += "\r"
                elif not text_input.endswith(("\n", "\r")):
                    text_input += "\r"
            payload_str = text_input
        else:
            return {
                "ok": False,
                "status": "error",
                "error_code": "invalid_arguments",
                "http_status": 400,
                "error": "Paramètre 'input' ou 'signal' requis.",
            }

        agent_sess = self._sessions.get((term.user_id, term.device_id))
        if agent_sess is None:
            return {
                "ok": False,
                "status": "error",
                "error_code": "desktop_offline",
                "http_status": 409,
                "session_id": term.session_id,
                "error": "Poste Windows hors ligne.",
            }
        if agent_sess.mode not in DESKTOP_TERMINAL_ALLOWED_MODES:
            return {
                "ok": False,
                "status": "error",
                "error_code": "desktop_local_only",
                "http_status": 423,
                "session_id": term.session_id,
                "error": "Le poste Windows est en mode Local Only.",
            }

        prev_cursor = term.cursor
        term.last_activity_at = time.time()
        pkt = pack_terminal_frame(term.session_id, payload_str.encode("utf-8"))
        await self.send_agent_binary(agent_sess, pkt)

        try:
            safe_wait = max(0, min(int(wait_ms if wait_ms is not None else TERMINAL_DEFAULT_WAIT_MS), TERMINAL_MAX_WAIT_MS))
        except (TypeError, ValueError):
            safe_wait = TERMINAL_DEFAULT_WAIT_MS
        if safe_wait > 0:
            await asyncio.sleep(safe_wait / 1000.0)

        buf_data = self.read_terminal_buffer(
            term.session_id,
            tail_lines=TERMINAL_DEFAULT_READ_LINES,
            since_cursor=prev_cursor,
        )
        return {
            "ok": True,
            "status": "success",
            "session": term.to_dict(),
            "cursor": buf_data["cursor"],
            "output": buf_data["text"],
            "text": buf_data["text"],
            "truncated": buf_data["truncated"],
        }

    async def exec_in_terminal(
        self,
        user_id: str,
        chat_id: str,
        session_id: str,
        command: str,
        timeout_sec: int = TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC,
    ) -> Dict[str, Any]:
        """Exécute une commande PowerShell 5.1 avec sentinelle OSC 777 et capture $LASTEXITCODE."""
        clean_sid = (session_id or "").strip()
        clean_cmd = (command or "").strip()
        term = self._terminals.get(clean_sid)
        if term is None or term.user_id != user_id or term.chat_id != chat_id:
            return {
                "status": "error",
                "error_code": "not_found",
                "http_status": 404,
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        if not term.alive:
            return {
                "status": "error",
                "error_code": "terminal_closed",
                "http_status": 409,
                "session_id": clean_sid,
                "error": "Session terminale terminée.",
            }
        if term.agent_locked:
            return {
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "session_id": term.session_id,
                "name": term.name,
                "agent_locked": True,
                "error": "Session terminale verrouillée en lecture seule.",
            }
        if not clean_cmd:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "http_status": 400,
                "session_id": clean_sid,
                "error": "Paramètre 'command' requis.",
            }

        try:
            safe_timeout = max(1, min(int(timeout_sec), TERMINAL_MAX_EXEC_TIMEOUT_SEC))
        except (TypeError, ValueError):
            safe_timeout = TERMINAL_DEFAULT_EXEC_TIMEOUT_SEC

        if term.exec_lock.locked():
            return {
                "status": "error",
                "error_code": "terminal_busy",
                "http_status": 409,
                "session_id": term.session_id,
                "error": "Une commande est déjà en cours d'exécution dans ce terminal.",
            }

        agent_sess = self._sessions.get((term.user_id, term.device_id))
        if agent_sess is None:
            return {
                "status": "error",
                "error_code": "desktop_offline",
                "http_status": 409,
                "session_id": term.session_id,
                "error": "Poste Windows hors ligne.",
            }
        if agent_sess.mode not in DESKTOP_TERMINAL_ALLOWED_MODES:
            return {
                "status": "error",
                "error_code": "desktop_local_only",
                "http_status": 423,
                "session_id": term.session_id,
                "error": "Le poste Windows est en mode Local Only.",
            }

        async with term.exec_lock:
            prev_cursor = term.cursor
            token = uuid.uuid4().hex[:8]
            clean_shell = (term.shell or "powershell").strip().lower()
            if clean_shell in ("powershell", "pwsh"):
                sentinel_line = (
                    "if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) { $__echo_ec = $LASTEXITCODE } "
                    "elseif (-not $?) { $__echo_ec = 1 } else { $__echo_ec = 0 }; "
                    f'[Console]::Out.Write("`n$([char]27)]777;echo_done;{token};$__echo_ec$([char]7)`n")'
                )
                ps_cmd = clean_cmd.replace("\r\n", "\n").replace("\n", "\r")
                trailing = "\r\r" if "\r" in ps_cmd else "\r"
                wrapped_input = f"$__echo_ec = 0; $global:LASTEXITCODE = 0\r{ps_cmd}{trailing}{sentinel_line}\r"
            else:
                wrapped_input = (
                    f"{{\n{clean_cmd}\n}}; __echo_rc=$?; "
                    f"printf '\\033]777;echo_done;{token};%d\\007' $__echo_rc\n"
                )
            marker_re = re.compile(rf"\x1b\]777;echo_done;{token};(-?\d+)\x07")

            term.last_activity_at = time.time()
            await self.send_agent_binary(
                agent_sess,
                pack_terminal_frame(term.session_id, wrapped_input.encode("utf-8")),
            )

            deadline = time.monotonic() + float(safe_timeout)
            while True:
                buffered = bytes(term.buffer)
                curr_cursor = term.cursor
                term.last_activity_at = time.time()
                delta = curr_cursor - prev_cursor
                truncated_slice = delta > len(buffered)
                raw_bytes = buffered[-delta:] if delta > 0 else b""
                raw_text = raw_bytes.decode("utf-8", errors="replace")

                m = marker_re.search(raw_text)
                if m is not None:
                    exit_code = int(m.group(1))
                    clean_output = _clean_windows_exec_output(raw_text, m.start(), clean_cmd, token)
                    if len(clean_output) > TERMINAL_MAX_BUFFER_BYTES:
                        clean_output = clean_output[-TERMINAL_MAX_BUFFER_BYTES:]
                        truncated_slice = True
                    if exit_code == 0:
                        return {
                            "status": "ok",
                            "output": clean_output,
                            "exit_code": exit_code,
                            "timed_out": False,
                            "cursor": curr_cursor,
                            "truncated": truncated_slice,
                            "session": term.to_dict(),
                        }
                    return {
                        "status": "error",
                        "error_code": "execution_failed",
                        "output": clean_output,
                        "exit_code": exit_code,
                        "timed_out": False,
                        "cursor": curr_cursor,
                        "truncated": truncated_slice,
                        "error": f"Commande terminée avec le code {exit_code}.",
                        "session": term.to_dict(),
                    }

                if not term.alive:
                    await asyncio.sleep(0.05)
                    buffered = bytes(term.buffer)
                    curr_cursor = term.cursor
                    delta = curr_cursor - prev_cursor
                    truncated_slice = delta > len(buffered)
                    raw_bytes = buffered[-delta:] if delta > 0 else b""
                    raw_text = raw_bytes.decode("utf-8", errors="replace")
                    m = marker_re.search(raw_text)
                    if m is not None:
                        exit_code = int(m.group(1))
                        clean_output = _clean_windows_exec_output(raw_text, m.start(), clean_cmd, token)
                        if exit_code == 0:
                            return {
                                "status": "ok",
                                "output": clean_output,
                                "exit_code": exit_code,
                                "timed_out": False,
                                "cursor": curr_cursor,
                                "truncated": truncated_slice,
                                "session": term.to_dict(),
                            }
                        return {
                            "status": "error",
                            "error_code": "execution_failed",
                            "output": clean_output,
                            "exit_code": exit_code,
                            "timed_out": False,
                            "cursor": curr_cursor,
                            "truncated": truncated_slice,
                            "error": f"Commande terminée avec le code {exit_code}.",
                            "session": term.to_dict(),
                        }
                    partial_out = _clean_windows_exec_output(raw_text, len(raw_text), clean_cmd, token)
                    return {
                        "status": "error",
                        "error_code": "terminal_closed",
                        "output": partial_out,
                        "exit_code": term.exit_code if term.exit_code is not None else -1,
                        "timed_out": False,
                        "cursor": curr_cursor,
                        "truncated": truncated_slice,
                        "error": "La session terminale s'est fermée pendant l'exécution.",
                        "session": term.to_dict(),
                    }

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if clean_shell in ("powershell", "pwsh"):
                        try:
                            await self.send_agent_binary(
                                agent_sess,
                                pack_terminal_frame(term.session_id, b"\x03"),
                            )
                        except Exception:
                            pass
                    partial_out = _clean_windows_exec_output(raw_text, len(raw_text), clean_cmd, token)
                    return {
                        "status": "error",
                        "error_code": "timeout",
                        "output": partial_out,
                        "exit_code": -1,
                        "timed_out": True,
                        "cursor": curr_cursor,
                        "truncated": truncated_slice,
                        "error": f"Délai dépassé ({safe_timeout}s) lors de l'exécution.",
                        "session": term.to_dict(),
                    }

                term.output_event.clear()
                if term.cursor != curr_cursor or not term.alive:
                    continue
                try:
                    await asyncio.wait_for(term.output_event.wait(), timeout=min(remaining, 0.5))
                except asyncio.TimeoutError:
                    pass

    async def resize_terminal(self, session_id: str, cols: int, rows: int) -> Dict[str, Any]:
        """Redimensionne la console PTY distante via RPC term_resize."""
        clean_sid = (session_id or "").strip()
        term = self._terminals.get(clean_sid)
        if term is None:
            return {"ok": False, "status": "error", "error_code": "not_found", "session_id": clean_sid}
        if not term.alive:
            return {"ok": False, "status": "error", "error_code": "terminal_closed", "session_id": clean_sid}
        safe_cols = max(10, min(int(cols or 120), 500))
        safe_rows = max(5, min(int(rows or 32), 200))
        await self.send_rpc(
            term.user_id,
            term.device_id,
            "term_resize",
            {"session_id": clean_sid, "cols": safe_cols, "rows": safe_rows},
            chat_id=term.chat_id,
        )
        term.last_activity_at = time.time()
        return {"ok": True, "status": "success", "session": term.to_dict()}

    async def set_terminal_lock(
        self,
        user_id: str,
        chat_id: str,
        session_id: str,
        agent_locked: bool,
    ) -> Dict[str, Any]:
        """Met à jour le verrou agent_locked d'une session PTY Windows."""
        clean_sid = (session_id or "").strip()
        term = self._terminals.get(clean_sid)
        if term is None or term.user_id != user_id or term.chat_id != chat_id:
            return {
                "status": "error",
                "error_code": "not_found",
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        term.agent_locked = bool(agent_locked)
        term.last_activity_at = time.time()
        return term.to_dict()

    async def close_terminal(
        self,
        user_id: str,
        chat_id: str,
        session_id: str,
        actor: str = "agent",
    ) -> Dict[str, Any]:
        """Ferme une session PTY Windows (garde agent_locked si actor='agent')."""
        clean_sid = (session_id or "").strip()
        term = self._terminals.get(clean_sid)
        if term is None or term.user_id != user_id or term.chat_id != chat_id:
            return {
                "status": "error",
                "error_code": "not_found",
                "http_status": 404,
                "session_id": clean_sid,
                "error": f"❌ Session terminale '{clean_sid}' introuvable.",
            }
        clean_actor = (actor or "agent").strip().lower()
        if clean_actor != "user" and term.agent_locked:
            return {
                "status": "error",
                "error_code": "terminal_locked",
                "http_status": 423,
                "session_id": term.session_id,
                "name": term.name,
                "agent_locked": True,
                "error": "Session terminale verrouillée en lecture seule.",
            }
        if not term.alive:
            return {"status": "terminated", "id": term.session_id, "already_closed": True}

        term.alive = False
        term.closed_at = time.time()
        term.output_event.set()
        await self._close_subscribers(term.subscribers, code=1000)
        try:
            if self.get_session(term.user_id, term.device_id) is not None:
                await self.send_rpc(
                    term.user_id,
                    term.device_id,
                    "term_close",
                    {"session_id": term.session_id},
                    timeout_sec=5.0,
                    chat_id=term.chat_id,
                )
        except Exception:
            pass
        return {"status": "terminated", "id": term.session_id, "already_closed": False}

    def subscribe_terminal_ws(
        self,
        session_id: str,
        sub_id: str,
        ws: Any,
    ) -> Optional[DesktopTerminalSession]:
        """Abonne une WebSocket XTerminal.svelte au flux binaire d'un terminal Windows."""
        term = self._terminals.get((session_id or "").strip())
        if term is None:
            return None
        term.subscribers[sub_id] = ws
        return term

    def unsubscribe_terminal_ws(self, session_id: str, sub_id: str) -> None:
        """Désabonne une WebSocket XTerminal.svelte d'un terminal Windows."""
        term = self._terminals.get((session_id or "").strip())
        if term is not None:
            term.subscribers.pop(sub_id, None)

    async def send_terminal_user_bytes(self, session_id: str, raw_bytes: bytes) -> bool:
        """Relaye les frappes brutes utilisateur (XTerminal -> Agent Go sur canal 0x04)."""
        term = self._terminals.get((session_id or "").strip())
        if term is None or not term.alive or not raw_bytes:
            return False
        agent_sess = self._sessions.get((term.user_id, term.device_id))
        if agent_sess is None or agent_sess.mode not in DESKTOP_TERMINAL_ALLOWED_MODES:
            return False
        term.last_activity_at = time.time()
        await self.send_agent_binary(agent_sess, pack_terminal_frame(term.session_id, raw_bytes))
        return True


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
