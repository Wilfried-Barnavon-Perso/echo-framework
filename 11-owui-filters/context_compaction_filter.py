# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Context Compaction Filter
author: Wilfried BARNAVON
version: 6.69.5.1
description: Composant système interne : Compaction contextuelle automatique in-place sur seuil.
icon_url: data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJjdXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMTIgMjJ2LTYiLz48cGF0aCBkPSJNMTIgOFYyIi8+PHBhdGggZD0iTTQgMTJIMiIvPjxwYXRoIGQ9Ik0xMCAxMkg4Ii8+PHBhdGggZD0iTTE2IDEyaC0yIi8+PHBhdGggZD0iTTIyIDEyaC0yIi8+PHBhdGggZD0ibTE1IDE5LTMtMy0zIDMiLz48cGF0aCBkPSJtMTUgNS0zIDMtMy0zIi8+PC9zdmc+
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Migration vers le protocole 3 clés EchoEvents (major/running/error/clear_running) et format modèle SSOT format_logical_model_label.
# 6.51.3.1: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.
# 6.51.2.1: Déclenchement manuel via balise </CMD:compact|compact> contournant ENABLE_AUTO_COMPACTION avec seuils SSOT (COMPACTION_TARGET_CONTEXT_PCT, strict_above=True) et statut compact_below_threshold.
# 6.44.6.1: Délégation du chargement de branche, recalcul post-suppression et contrôle de seuil à EchoCompactionEngine.prepare_compaction_context.
# 6.37.0.1: Internationalisation echo_i18n des statuts de compaction contextuelle.

import sys
import logging
from typing import Optional, Callable, Any
from pydantic import BaseModel, Field

for _p in ("/app/backend/echo_libs", "/opt/ECHO/owui-libs"):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from echo_constants import (
    ECHO_MAX_CONTEXT_SIZE,
    COMPACTION_TRIGGER_THRESHOLD_PCT,
    COMPACTION_TARGET_CONTEXT_PCT,
    COMPACTION_COMPRESSED_SHARE_PCT,
    COMPACTION_MIN_TURNS_REQUIRED,
    get_compaction_shares,
)
from echo_core import EchoCompactionEngine, clamp_model, has_serialized_compact_command
from echo_events import EchoEvents
from engines.helpers import format_logical_model_label
import echo_i18n

logger = logging.getLogger("ECHO_COMPACTION_FILTER")


class Filter:
    class Valves(BaseModel):
        priority: int = Field(
            default=60,
            json_schema_extra={"hidden": True},
            description=(
                "Priorité d'exécution Inlet (60 : après user_native_context_filter=50, "
                "avant new_context_filter=70)."
            ),
        )

    class UserValves(BaseModel):
        ENABLE_AUTO_COMPACTION: bool = Field(
            default=True,
            description="🗜️ Activer la compaction automatique du contexte lorsque le seuil est atteint.",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.user_valves = self.UserValves()

        # --- CONFIGURATION UI OPEN WEBUI ---
        self.toggle = True  # Affiche le switch et l'accès aux UserValves dans l'interface
        self.icon = "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJjdXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMTIgMjJ2LTYiLz48cGF0aCBkPSJNMTIgOFYyIi8+PHBhdGggZD0iTTQgMTJIMiIvPjxwYXRoIGQ9Ik0xMCAxMkg4Ii8+PHBhdGggZD0iTTE2IDEyaC0yIi8+PHBhdGggZD0iTTIyIDEyaC0yIi8+PHBhdGggZD0ibTE1IDE5LTMtMy0zIDMiLz48cGF0aCBkPSJtMTUgNS0zIDMtMy0zIi8+PC9zdmc+"

    def _resolve_user_valves(self, __user__: Optional[dict]) -> Any:
        if isinstance(__user__, dict) and __user__.get("valves") is not None:
            return __user__["valves"]
        return self.user_valves

    async def inlet(
        self,
        body: dict,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Callable] = None,
        __event_call__: Optional[Callable] = None,
    ) -> dict:
        user_id = (__user__ or {}).get("id")
        chat_id = (__metadata__ or {}).get("chat_id") or body.get("chat_id")
        if not user_id or not chat_id or str(chat_id).startswith("local:"):
            return body

        messages = body.get("messages") or []
        if not messages:
            return body

        # Ne jamais déclencher pendant un sous-tour d'outil (role == 'tool')
        last_role = messages[-1].get("role", "")
        if last_role == "tool":
            return body

        uv = self._resolve_user_valves(__user__)
        enabled = getattr(
            uv, "ENABLE_AUTO_COMPACTION", self.user_valves.ENABLE_AUTO_COMPACTION
        )
        manual_compact = has_serialized_compact_command(messages)
        if not enabled and not manual_compact:
            return body

        trigger_pct = (
            COMPACTION_TARGET_CONTEXT_PCT
            if manual_compact
            else COMPACTION_TRIGGER_THRESHOLD_PCT
        )
        strict_above = manual_compact
        target_pct = COMPACTION_TARGET_CONTEXT_PCT
        compressed_share, kept_share = get_compaction_shares(
            COMPACTION_COMPRESSED_SHARE_PCT
        )
        max_ctx = EchoCompactionEngine.resolve_max_context_tokens(user_id, chat_id) or ECHO_MAX_CONTEXT_SIZE
        prep = await EchoCompactionEngine.prepare_compaction_context(
            user_id=user_id,
            chat_id=chat_id,
            trigger_pct=trigger_pct,
            strict_above=strict_above,
            messages=messages,
            max_context_tokens=max_ctx,
        )
        if not prep.get("eligible"):
            if manual_compact:
                events = EchoEvents(
                    __event_emitter__, __event_call__, user_id=user_id, chat_id=chat_id
                )
                lang = echo_i18n.resolve_backend_lang(
                    user_id=user_id,
                    meta_vars=(__metadata__ or {}).get("variables"),
                )
                current_tokens = int(prep.get("current_tokens") or 0)
                pct_display = round((current_tokens / max_ctx) * 100, 1)
                threshold_display = round(COMPACTION_TARGET_CONTEXT_PCT * 100, 1)
                reason = echo_i18n.t(
                    "echo.be.chat_actions.compact_below_threshold",
                    lang,
                    pct=pct_display,
                    threshold=threshold_display,
                )
                await events.error(
                    echo_i18n.t("echo.filter.compaction.postponed", lang, reason=reason)
                )
            return body

        current_tokens = int(prep["current_tokens"])
        past_messages = prep["past_messages"]
        incoming_msg = prep["incoming_msg"]

        events = EchoEvents(
            __event_emitter__, __event_call__, user_id=user_id, chat_id=chat_id
        )
        lang = echo_i18n.resolve_backend_lang(
            user_id=user_id,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        pct_display = round((current_tokens / max_ctx) * 100, 1)
        target_model_hint = clamp_model("MODEL_PROMETHEUS", __metadata__, user_id=user_id)
        try:
            await events.running(
                echo_i18n.t(
                    "echo.filter.compaction.running",
                    lang,
                    pct=pct_display,
                    model=format_logical_model_label(target_model_hint, lang),
                )
            )
            result = await EchoCompactionEngine.execute_compaction(
                user_id=user_id,
                chat_id=chat_id,
                past_messages=past_messages,
                incoming_user_msg=incoming_msg,
                metadata=__metadata__,
                events=events,
                target_context_pct=target_pct,
                compressed_share_pct=compressed_share,
                kept_share_pct=kept_share,
                min_turns_required=COMPACTION_MIN_TURNS_REQUIRED,
                target_model=target_model_hint,
                lang=lang,
            )
            if result.get("ok"):
                await events.major(
                    echo_i18n.t(
                        "echo.filter.compaction.done",
                        lang,
                        count=result["compaction_count"],
                        compacted_turns=result["compacted_turns"],
                        keep_recent_turns=result["keep_recent_turns"],
                    )
                )
            else:
                reason = result.get(
                    "reason",
                    echo_i18n.t("echo.filter.compaction.unknown_reason", lang),
                )
                logger.info(f"ECHO Compaction ignorée ({chat_id}): {reason}")
                if manual_compact:
                    await events.error(
                        echo_i18n.t(
                            "echo.filter.compaction.postponed", lang, reason=reason
                        )
                    )
        except Exception as e:
            logger.error(f"ECHO Compaction erreur ({chat_id}): {e}")
            await events.error(
                echo_i18n.t("echo.filter.compaction.failed", lang, error=e)
            )
        finally:
            try:
                await events.clear_running()
            except Exception:
                pass

        return body

    async def outlet(self, body: dict, __user__: Optional[dict] = None) -> dict:
        return body
