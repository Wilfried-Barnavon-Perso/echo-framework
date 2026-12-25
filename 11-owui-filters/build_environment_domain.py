# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Build Environment Domain Filter
author: Wilfried BARNAVON
version: 6.63.3.2
description: Crée l'arborescence complète (fichiers, rag, codex, etc.) et applique le schéma déclaratif SQLite v4 idempotent (identity.db, session.db) en priorité 0.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.63.3.2: Support des instances dérivées multi-instances dans l'environnement et la résolution de binding.
# 6.61.3.1: Option 2 — set_session_engine_id conditionné à not is_admin_pantheon_explicit().
# 6.51.3.1: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.
# 6.24.6.1: Factorisation de l'initialisation des domaines et schémas SQLite via echo_terminals.ensure_echo_session_environment.
# 6.18.23.1: Alignement sur le schéma déclaratif SQLite v3 idempotent en priorité 0 et sécurisation OSError de chmod 0o711 sur les domaines files.
from typing import Optional, Any
from pydantic import BaseModel, Field
from echo_paths import wait_for_chat_clone
from echo_state_manager import EchoStateManager
from echo_terminals import ensure_echo_session_environment
from engines import discover_engines, is_known_engine_id
from engines.helpers import is_admin_pantheon_explicit


class Filter:
    class Valves(BaseModel):
        priority: int = Field(
            default=0,
            hidden=True,
            description="Priorité d'exécution (0 = premier).",
        )

    def __init__(self):
        self.valves = self.Valves()

    async def inlet(
        self,
        body: dict,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __event_emitter__: Optional[Any] = None,
    ) -> dict:
        if not __user__:
            return body

        user_id = __user__.get("id")
        chat_id = (__metadata__ or {}).get("chat_id") or body.get("chat_id")

        if not user_id:
            return body

        if chat_id:
            try:
                await wait_for_chat_clone(chat_id)
            except Exception:
                pass

        ensure_echo_session_environment(user_id, chat_id)
        if chat_id and chat_id not in ("_new", "stateless_bypass"):
            req_engine_id = (
                (__metadata__ or {}).get("echo_engine_id")
                or ((body.get("metadata") or {}).get("echo_engine_id") if isinstance(body.get("metadata"), dict) else None)
                or body.get("echo_engine_id")
            )
            if isinstance(req_engine_id, str) and req_engine_id.strip():
                eid = req_engine_id.strip()
                try:
                    # Mode Panthéon v2 : pas de scellement inter-tours (chaque palier résout son moteur).
                    if is_known_engine_id(eid, discover_engines()) and not is_admin_pantheon_explicit():
                        EchoStateManager(user_id, chat_id).set_session_engine_id(eid, only_if_unset=True)
                except Exception:
                    pass
        return body
