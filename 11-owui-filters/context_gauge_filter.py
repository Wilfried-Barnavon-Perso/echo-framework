# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Context Gauge Filter
author: Wilfried BARNAVON
version: 6.68.27.1
description: Filtre Inlet/Outlet (Priorité 40) diffusant les métriques contextuelles vers la jauge Svelte.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.27.1: Propagation de binding_mode vers EchoUI.deploy_context_gauge.
# 6.52.4.1: Jauge inlet synchrone sans blocage HTTP, refresh arriere-plan et garde outlet is None.
# 6.51.3.2: Retrait AuthService et rafraichissement quota via EchoUI.resolve_engine_gauge_snapshot.
# 6.35.1.1: Suppression de la Valve show_context_metrics et passage de priority en json_schema_extra={"hidden": True}.
# 6.29.1.1: Propagation explicite de tenant_id vers EchoUI.deploy_context_gauge.

import sys
from typing import Any, Dict, Optional
from pydantic import BaseModel, Field

if "/app/backend/echo_libs" not in sys.path:
    sys.path.append("/app/backend/echo_libs")

from echo_events import EchoEvents
from echo_state_manager import EchoStateManager
from echo_ui import EchoUI
from echo_window_manager import extract_closure_context


class Filter:
    class Valves(BaseModel):
        priority: int = Field(
            default=40,
            json_schema_extra={"hidden": True},
            description="Priorité d'exécution (40 = avant user_native_context_filter à 50).",
        )

    def __init__(self):
        self.valves = self.Valves()

    def _resolve_context(
        self,
        __event_emitter__: Optional[Any],
        __user__: Optional[Dict[str, Any]],
        __metadata__: Optional[Dict[str, Any]],
        body: Optional[Dict[str, Any]],
    ) -> tuple[str, str]:
        """Résout de manière robuste (user_id, chat_id) depuis les fermetures ou les métadonnées."""
        closure = extract_closure_context(__event_emitter__)
        user_id = closure.get("user_id") or (__user__.get("id") if __user__ else "") or "system"
        meta = __metadata__ or (body.get("metadata", {}) if body else {})
        chat_id = closure.get("chat_id") or meta.get("chat_id") or (body.get("chat_id") if body else "") or ""
        return user_id, chat_id

    async def _render_gauge(
        self,
        events: EchoEvents,
        user_id: str,
        chat_id: str,
        stats: Dict[str, Any],
        is_pending: bool,
        quota_snap_override: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Factorise le calcul du différentiel et la notification UI via EchoUI.deploy_context_gauge."""
        sm = EchoStateManager(user_id, chat_id)
        prev_stats = sm.get_previous_context_stats()
        if quota_snap_override is not None:
            quota_snap = quota_snap_override
        else:
            last_model = sm.get_last_active_model()
            quota_snap = EchoUI.resolve_engine_gauge_snapshot_sync(user_id, chat_id, last_model)

        enriched_stats = dict(stats)
        if quota_snap:
            enriched_stats["quota_5h_fraction"] = quota_snap.get("quota_5h_fraction")
            enriched_stats["quota_weekly_fraction"] = quota_snap.get("quota_weekly_fraction")

        c_t = stats.get("cachedContentTokenCount", 0)
        p_t = stats.get("promptTokenCount", 0)
        g_t = stats.get("candidatesTokenCount", 0)
        active_p_t = max(0, p_t - c_t)
        max_t = quota_snap.get("max_tokens") or 1048576

        delta = EchoUI.calculate_context_delta(enriched_stats, prev_stats, max_context_size=max_t)

        await EchoUI.deploy_context_gauge(
            events=events,
            plan_name=quota_snap.get("plan_name", ""),
            credits_val=quota_snap.get("credits_val", "N/A"),
            quota_str="",
            c_t=c_t,
            active_p_t=active_p_t,
            g_t=g_t,
            max_t=max_t,
            cache_pct=min(100.0, (c_t / max_t) * 100.0),
            prompt_pct=min(100.0, (active_p_t / max_t) * 100.0),
            gen_pct=min(100.0, (g_t / max_t) * 100.0),
            user_email=quota_snap.get("user_email"),
            user_tier=quota_snap.get("user_tier"),
            project_id=quota_snap.get("project_id"),
            tenant_id=quota_snap.get("tenant_id"),
            auth_sources=quota_snap.get("auth_sources"),
            quota_fraction=quota_snap.get("quota_fraction", 1.0),
            quota_reset=quota_snap.get("quota_reset", "N/A"),
            quota_type=quota_snap.get("quota_type", "UNKNOWN"),
            quota_model=quota_snap.get("quota_model", ""),
            quota_rpd_rem=quota_snap.get("quota_rpd_rem", "N/A"),
            quota_rpd_lim=quota_snap.get("quota_rpd_lim", "N/A"),
            quota_rpm_rem=quota_snap.get("quota_rpm_rem", "N/A"),
            quota_rpm_lim=quota_snap.get("quota_rpm_lim", "N/A"),
            quota_5h_fraction=quota_snap.get("quota_5h_fraction"),
            quota_5h_reset=quota_snap.get("quota_5h_reset", "N/A"),
            quota_5h_disabled=quota_snap.get("quota_5h_disabled", False),
            quota_weekly_fraction=quota_snap.get("quota_weekly_fraction"),
            quota_weekly_reset=quota_snap.get("quota_weekly_reset", "N/A"),
            delta=delta,
            compaction_count=int(stats.get("compaction_count", 0) or 0),
            compacted_turns=int(stats.get("compacted_turns", 0) or 0),
            is_pending=is_pending,
            chat_id=chat_id,
            engine_id=quota_snap.get("engine_id", ""),
            engine_label=quota_snap.get("engine_label", ""),
            quota_mode=quota_snap.get("quota_mode", ""),
            quota_payload=quota_snap.get("quota_payload"),
            binding_mode=quota_snap.get("binding_mode", ""),
        )

    async def inlet(
        self,
        body: dict,
        __user__: Optional[Dict[str, Any]] = None,
        __metadata__: Optional[Dict[str, Any]] = None,
        __event_emitter__: Optional[Any] = None,
        __request__: Optional[Any] = None,
    ) -> dict:
        """Déploie à l'entrée le HUD en mode attente (is_pending=True) avec les métriques du tour précédent."""
        if not __event_emitter__:
            return body

        try:
            meta = __metadata__ or (body.get("metadata", {}) if body else {})
            if meta.get("task") is not None:
                return body

            user_id, chat_id = self._resolve_context(__event_emitter__, __user__, __metadata__, body)
            if not chat_id:
                return body

            sm = EchoStateManager(user_id, chat_id)
            last_stats = sm.get_last_context_stats()
            stats_to_render = last_stats if (last_stats and last_stats.get("totalTokenCount", 0) > 0) else {
                "totalTokenCount": 0,
                "promptTokenCount": 0,
                "candidatesTokenCount": 0,
                "cachedContentTokenCount": 0,
            }

            last_model = sm.get_last_active_model()
            quota_snap = EchoUI.resolve_engine_gauge_snapshot_sync(user_id, chat_id, last_model)

            events = EchoEvents(__event_emitter__, user_id=user_id, chat_id=chat_id)
            await self._render_gauge(
                events,
                user_id,
                chat_id,
                stats_to_render,
                is_pending=True,
                quota_snap_override=quota_snap,
            )

            incoming_msgs = body.get("messages", [])
            is_tool_continuation = bool(incoming_msgs and incoming_msgs[-1].get("role") == "tool")
            if not is_tool_continuation:
                if last_stats and last_stats.get("totalTokenCount", 0) > 0:
                    sm.archive_previous_context_stats()
                else:
                    q5 = quota_snap.get("quota_5h_fraction") if quota_snap else None
                    qw = quota_snap.get("quota_weekly_fraction") if quota_snap else None
                    sm.init_session_context_baseline(quota_5h_fraction=q5, quota_weekly_fraction=qw)
            EchoUI.schedule_engine_quota_refresh_background(user_id, chat_id, last_model)
        except Exception:
            pass

        return body

    async def outlet(
        self,
        body: dict,
        __user__: Optional[Dict[str, Any]] = None,
        __metadata__: Optional[Dict[str, Any]] = None,
        __event_emitter__: Optional[Any] = None,
        __request__: Optional[Any] = None,
    ) -> dict:
        """Met à jour à la sortie le HUD avec les stats fraîches générées par l'orchestrateur (is_pending=False)."""
        if not __event_emitter__:
            return body

        try:
            meta = __metadata__ or (body.get("metadata", {}) if body else {})
            if meta.get("task") is not None:
                return body

            user_id, chat_id = self._resolve_context(__event_emitter__, __user__, __metadata__, body)
            if not chat_id:
                return body

            sm = EchoStateManager(user_id, chat_id)
            cur_stats = sm.get_last_context_stats()
            if not cur_stats or cur_stats.get("totalTokenCount", 0) <= 0:
                return body

            last_model = sm.get_last_active_model()
            quota_snap = await EchoUI.resolve_engine_gauge_snapshot(user_id, chat_id, last_model, force_refresh=False)
            if quota_snap.get("quota_mode") == "windows_5h_weekly" and quota_snap.get("quota_5h_fraction") is None:
                try:
                    quota_snap = await EchoUI.resolve_engine_gauge_snapshot(user_id, chat_id, last_model, force_refresh=True)
                except Exception:
                    pass
            if quota_snap:
                cur_stats["quota_5h_fraction"] = quota_snap.get("quota_5h_fraction")
                cur_stats["quota_weekly_fraction"] = quota_snap.get("quota_weekly_fraction")
                sm.save_context_stats(cur_stats)

            events = EchoEvents(__event_emitter__, user_id=user_id, chat_id=chat_id)
            await self._render_gauge(
                events,
                user_id,
                chat_id,
                cur_stats,
                is_pending=False,
                quota_snap_override=quota_snap,
            )
        except Exception:
            pass

        return body
