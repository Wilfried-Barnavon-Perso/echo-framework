# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo Events
author: Wilfried BARNAVON
version: 6.69.5.1
description: Gestionnaire des événements WebSocket et UI natifs (statuts, toasts et interactions typées).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Protocole de statut UI à 3 clés (major, running, error, clear_running) et normalisation des descriptions (_normalize_status_description).
# 6.68.21.1: Routage souverain de toast() et call() vers EchoWindowManager (SSE + RPC) avec repli hôte.
# 6.62.6.1: Éradication finale du protocole UCTP et de l'exécution JS distante (emit_execute, call_execute, _wrap_wm_js, _build_uctp_frames).
# 6.57.1.1: Normalisation import orjson explicite (suppression alias std_json/json).
# 6.54.0.1: Suppression des méthodes orphelines wait_hud_action, resolve_live_session et trigger_action.
import re
from typing import Any, Optional
from echo_constants import (
    ECHO_INTERACTION_DEFAULT_TIMEOUT_SEC,
    ECHO_INTERACTION_MAX_TIMEOUT_SEC,
    ECHO_INTERACTION_MIN_TIMEOUT_SEC,
)
try:
    from echo_constants import is_automation_context
except ImportError:
    def is_automation_context(metadata=None) -> bool:
        return False
try:
    from echo_window_manager import extract_closure_context, get_window_manager
except ImportError:
    extract_closure_context = None
    get_window_manager = None

_MULTI_DOTS_RE = re.compile(r"\.{4,}")
_MULTI_SPACE_RE = re.compile(r" {2,}")


def _normalize_status_description(description: str) -> str:
    """Normalise une description de statut (ellipses >=4 points et espaces multiples)."""
    text = str(description or "").strip()
    if not text:
        return ""
    text = _MULTI_DOTS_RE.sub("...", text)
    return _MULTI_SPACE_RE.sub(" ", text)


def _is_host_runtime_registered() -> bool:
    """Vérifie sans dépendance dure si HostRuntime est enregistré auprès d'un hôte actif."""
    try:
        from echo_host_store import HostRuntime

        return bool(HostRuntime.is_registered())
    except Exception:
        return False


class EchoEvents:
    def __init__(
        self,
        emitter: Any = None,
        caller: Any = None,
        user_id: str = "",
        chat_id: str = "",
        message_id: str = "",
        session_id: str = "",
    ):
        self.emitter = emitter
        self.caller = caller
        ctx = {}
        if extract_closure_context is not None:
            ctx = extract_closure_context(caller) or extract_closure_context(emitter) or {}
        self.user_id = user_id or ctx.get("user_id", "")
        self.chat_id = chat_id or ctx.get("chat_id", "")
        self.message_id = message_id or ctx.get("message_id", "")
        self.session_id = session_id or ctx.get("session_id", "")

    async def emit(self, event_type: str, data: dict):
        if self.emitter:
            try:
                await self.emitter({"type": event_type, "data": data})
            except Exception as e:
                print(f"[EchoEvents] Emit Error: {e}")

    async def status(
        self,
        description: str,
        done: bool = False,
        hidden: bool = False,
        kind: Optional[str] = None,
    ):
        payload: dict[str, Any] = {
            "description": _normalize_status_description(description),
            "done": done,
            "hidden": hidden,
        }
        if kind is not None:
            payload["kind"] = kind
        await self.emit("status", payload)

    async def major(self, description: str):
        await self.status(description, done=True, hidden=False, kind="major")

    async def running(self, description: str):
        await self.status(description, done=False, hidden=False, kind="running")

    async def error(self, description: str):
        await self.status(description, done=True, hidden=False, kind="error")

    async def clear_running(self):
        await self.emit(
            "status",
            {
                "description": "",
                "done": True,
                "hidden": False,
                "kind": "running_clear",
            },
        )

    async def toast(self, content: str, level: str = "info", title: str = "ECHO"):
        if self.user_id and get_window_manager is not None:
            try:
                wm = get_window_manager()
                if wm.has_user_subscribers(self.user_id):
                    await wm.send_toast(
                        self.user_id,
                        content,
                        level=level,
                        title=title,
                        chat_id=self.chat_id,
                    )
                    return
            except Exception as e:
                print(f"[EchoEvents] WM Toast Error: {e}")
        await self.emit("notification", {"type": level, "content": content})

    def _is_automation_session(self) -> bool:
        return bool(is_automation_context() or str(self.session_id or "").startswith("automation:"))

    async def call(self, event_type: str, data: dict) -> Any:
        if self._is_automation_session():
            return {"error": "Interaction bloquée : exécution automatisée sans opérateur interactif."}
        payload = dict(data) if isinstance(data, dict) else {}
        raw_timeout_ms = payload.get("timeout_ms")
        timeout_ms = int(raw_timeout_ms) if isinstance(raw_timeout_ms, (int, float)) and raw_timeout_ms > 0 else self._resolve_timeout_ms()
        if self.user_id and get_window_manager is not None:
            try:
                wm = get_window_manager()
                is_resumable = event_type in {"confirmation", "input", "request:user_input"}
                if wm.has_user_subscribers(self.user_id) or (is_resumable and _is_host_runtime_registered()):
                    return await wm.request_user_interaction(
                        self.user_id,
                        event_type,
                        payload,
                        chat_id=self.chat_id,
                        message_id=self.message_id,
                        timeout_ms=timeout_ms,
                    )
            except Exception as e:
                print(f"[EchoEvents] WM Call Error: {e}")
        if self.caller:
            try:
                return await self.caller({"type": event_type, "data": data})
            except Exception as e:
                print(f"[EchoEvents] Call Error: {e}")
        return None

    @staticmethod
    def _resolve_timeout_ms(timeout_seconds: Optional[int] = None) -> int:
        raw_sec = ECHO_INTERACTION_DEFAULT_TIMEOUT_SEC if timeout_seconds is None else int(timeout_seconds)
        if raw_sec <= 0:
            raw_sec = ECHO_INTERACTION_DEFAULT_TIMEOUT_SEC
        clamped_sec = max(ECHO_INTERACTION_MIN_TIMEOUT_SEC, min(raw_sec, ECHO_INTERACTION_MAX_TIMEOUT_SEC))
        return clamped_sec * 1000

    async def input(
        self,
        title: str,
        message: str,
        placeholder: str = "",
        type: str = "text",
        timeout_seconds: Optional[int] = None,
    ) -> Optional[str]:
        payload: dict[str, Any] = {
            "title": title,
            "message": message,
            "placeholder": placeholder,
            "type": type,
            "timeout_ms": self._resolve_timeout_ms(timeout_seconds),
        }
        res = await self.call("input", payload)
        if isinstance(res, dict) and "error" in res:
            return None
        return res if isinstance(res, str) else None

    async def confirm(
        self,
        title: str,
        message: str,
        timeout_seconds: Optional[int] = None,
    ) -> bool:
        payload: dict[str, Any] = {
            "title": title,
            "message": message,
            "timeout_ms": self._resolve_timeout_ms(timeout_seconds),
        }
        res = await self.call("confirmation", payload)
        if isinstance(res, dict) and "error" in res:
            return False
        return res is True
