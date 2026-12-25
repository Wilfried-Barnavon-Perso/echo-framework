# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo Events
author: Wilfried BARNAVON
version: 6.62.6.1
description: Gestionnaire des événements WebSocket et UI natifs (statuts, toasts et interactions typées).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.62.6.1: Éradication finale du protocole UCTP et de l'exécution JS distante (emit_execute, call_execute, _wrap_wm_js, _build_uctp_frames).
# 6.57.1.1: Normalisation import orjson explicite (suppression alias std_json/json).
# 6.54.0.1: Suppression des méthodes orphelines wait_hud_action, resolve_live_session et trigger_action.
# 6.31.0.1: Injection systématique de timeout_ms SSOT borné (10s..600s, défaut 300s) dans EchoEvents.confirm et EchoEvents.input.
# 6.20.3.1: Support optionnel de timeout_seconds (timeout_ms) sur EchoEvents.confirm.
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
    from echo_window_manager import extract_closure_context
except ImportError:
    extract_closure_context = None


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

    async def status(self, description: str, done: bool = False, hidden: bool = False):
        await self.emit("status", {"description": description, "done": done, "hidden": hidden})

    async def toast(self, content: str, level: str = "info", title: str = "ECHO"):
        await self.emit("notification", {"type": level, "content": content})

    def _is_automation_session(self) -> bool:
        return bool(is_automation_context() or str(self.session_id or "").startswith("automation:"))

    async def call(self, event_type: str, data: dict) -> Any:
        if self._is_automation_session():
            return {"error": "Interaction bloquée : exécution automatisée sans opérateur interactif."}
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
