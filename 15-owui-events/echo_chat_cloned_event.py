# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Chat Cloned Event Sync
author: Wilfried BARNAVON
version: 6.62.6.1
description: Synchronisation atomique du conteneur de données ECHO lors du clonage ou du fork d'une conversation.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.62.6.1: Migration du HUD de clonage vers l'événement typé WS echo_clone_hud (send_to_user) et retrait de emit_execute.
# 6.54.0.1: Retrait de l'appel mort window.EchoWM.hydrateChatState en finally (removeEchoCloneHud conservé).
# 6.37.0.1: Internationalisation echo_i18n du HUD de clonage/fork et propagation lang vers sync_cloned_session.
# 6.35.1.1: Suppression de la classe Valves et du drapeau ENABLE_CHAT_CLONING_SYNC (synchronisation inconditionnelle sur chat.cloned).
# 5.235.5.1: Résolution de l'arbre actif (live_ids) lors des forks partiels et transmission à sync_cloned_session et duplicate_session_rag.

from typing import Any, Optional
import asyncio
import logging
import sys

sys.path.append("/app/backend/echo_libs")
import echo_i18n  # noqa: E402
from echo_paths import get_chat_clone_lock  # noqa: E402
from echo_session_clone import duplicate_session_rag, sync_cloned_session  # noqa: E402
from echo_window_manager import get_window_manager  # noqa: E402

logger = logging.getLogger("ECHO-EVENT-SYNC")


class Event:
    async def event(
        self,
        event: dict,
        __event_name__: Optional[str] = None,
        __request__: Optional[Any] = None,
        **kwargs,
    ) -> None:
        if __event_name__ != "chat.cloned":
            return

        try:
            user_id = (event.get("actor") or {}).get("id")
            new_chat_id = (event.get("subject") or {}).get("id")
            data = event.get("data") or {}
            orig_chat_id = data.get("original_chat_id")
            forked_from_msg_id = data.get("forked_from_message_id")

            if not user_id or not new_chat_id or not orig_chat_id:
                return

            lang = echo_i18n.resolve_backend_lang(
                request=__request__, user_id=user_id
            )
            wm = get_window_manager()
            hud_title = (
                echo_i18n.t("echo.event.clone.fork_title", lang)
                if forked_from_msg_id
                else echo_i18n.t("echo.event.clone.clone_title", lang)
            )
            init_step = echo_i18n.t("echo.event.clone.initializing_workspace", lang)
            loop = asyncio.get_running_loop()

            async def send_hud(
                action: str, progress: Optional[int] = None, step: str = ""
            ) -> None:
                payload: dict[str, Any] = {
                    "type": "echo_clone_hud",
                    "action": action,
                    "chat_id": str(new_chat_id),
                }
                if action == "mount":
                    payload["title"] = hud_title
                if progress is not None:
                    payload["progress"] = max(0, min(100, int(progress)))
                if step:
                    payload["step"] = step
                await wm.send_to_user(user_id, payload)

            async def update_hud(pct: int, step: str) -> None:
                await send_hud("update", progress=pct, step=step)

            def sync_progress_cb(pct: int, step: str) -> None:
                try:
                    asyncio.run_coroutine_threadsafe(update_hud(pct, step), loop)
                except Exception:
                    pass

            # Verrouillage asyncio sur new_chat_id pour protéger les filtres Inlet concurrents
            clone_lock = get_chat_clone_lock(new_chat_id)
            async with clone_lock:
                try:
                    await send_hud("mount", progress=15, step=init_step)
                    live_ids = None
                    if forked_from_msg_id:
                        try:
                            from echo_core import EchoCompactionEngine
                            branch_ids = await EchoCompactionEngine.load_active_branch_ids(new_chat_id)
                            live_ids = set(branch_ids) if branch_ids else None
                        except Exception as e:
                            logger.warning(f"[ECHO-EVENT-SYNC] Arbre OWUI indisponible, repli temporel : {e}")

                    cutoff_ts, is_partial_fork = await asyncio.to_thread(
                        sync_cloned_session,
                        user_id,
                        orig_chat_id,
                        new_chat_id,
                        forked_from_msg_id,
                        sync_progress_cb,
                        live_ids,
                        None,
                        lang,
                    )
                    await update_hud(
                        85,
                        echo_i18n.t("echo.event.clone.syncing_qdrant", lang),
                    )
                    try:
                        await duplicate_session_rag(
                            user_id,
                            orig_chat_id,
                            new_chat_id,
                            cutoff_ts=cutoff_ts if is_partial_fork else None,
                            live_msg_ids=live_ids if is_partial_fork else None,
                        )
                    except Exception as rag_err:
                        logger.warning(
                            f"[ECHO-EVENT-SYNC] ⚠️ Duplication RAG Qdrant ignorée : {rag_err}"
                        )
                    await update_hud(
                        100,
                        echo_i18n.t("echo.event.clone.session_ready", lang),
                    )
                    await asyncio.sleep(0.25)
                finally:
                    await send_hud("close")
        except Exception as e:
            logger.error(f"[ECHO-EVENT-SYNC] ❌ Erreur lors du clonage de session : {e}")
