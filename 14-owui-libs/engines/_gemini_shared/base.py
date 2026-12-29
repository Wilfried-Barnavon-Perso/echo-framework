# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Shared Base Engine
author: Wilfried BARNAVON
version: 6.69.16.2
description: Classe socle partagée des adaptateurs Gemini (résolution modèles, STT Zéro-RAM, continuité et schémas).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.16.2: Création de GeminiBaseEngine (résolution modèles, STT Zéro-RAM, 7 hooks continuité, schémas) et résolution mock-safe de maybe_strip_gemini_thinking.

import dataclasses
import inspect
import sys
from typing import Any, Callable, Optional

from echo_constants import MODEL_DIONYSOS, MODEL_HEPHAESTUS, MODEL_HERMES

from ..base import BaseEngine
from ..specs import LANE_INTERACTIVE, ModelSpec, ROLE_CHAT, ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT
from .codec import register_memory_stream, release_memory_stream
from .continuity import (
    extract_and_strip_assistant_shadow_signatures,
    extract_and_strip_parts_signatures,
    extract_stream_continuity,
    rehydrate_assistant_shadow_signatures,
    rehydrate_parts_signatures,
)
from .schema import normalize_response_schema
from .thinking import maybe_strip_gemini_thinking

DEFAULT_GEMINI_LOGICAL_ROLES: dict[str, str] = {
    MODEL_HEPHAESTUS: ROLE_IMAGE_GEN,
    MODEL_HERMES: ROLE_STT,
    MODEL_DIONYSOS: ROLE_DISTILL,
}


class GeminiBaseEngine(BaseEngine):
    """Socle factorisé commun aux moteurs Gemini (Code Assist, AI Studio, Vertex AI)."""

    def _resolve_model_spec(self, target_model: str, role: Optional[str] = None) -> ModelSpec:
        if self.spec.model_selection_mode == "static":
            mapped_id = self.spec.default_role_models.get(target_model, target_model)
            model_spec = self.spec.models.get(mapped_id)
            if model_spec is None:
                raise ValueError(f"Modèle inconnu pour {self.spec.engine_id} : {target_model!r}")
            return model_spec
        if target_model in self.spec.default_role_models:
            mapped_id = self.spec.default_role_models[target_model]
            eff_role = role or DEFAULT_GEMINI_LOGICAL_ROLES.get(target_model, ROLE_CHAT)
        else:
            mapped_id = (target_model or "").strip()
            eff_role = role or ROLE_CHAT
        if not mapped_id:
            raise ValueError(f"Modèle inconnu pour {self.spec.engine_id} : {target_model!r}")
        return self.build_dynamic_model_spec(mapped_id, eff_role)

    def _resolve_dynamic_effective_model_spec(
        self,
        user_id: str,
        model_spec: ModelSpec,
        options: Optional[dict[str, Any]],
        *,
        build_spec_fn: Callable[..., tuple[ModelSpec, bool, bool]],
        get_cached_meta_fn: Callable[[str, str], Optional[dict[str, Any]]],
        users_root: Optional[str] = None,
        detected_is_authoritative: Optional[bool] = None,
        output_detected_is_authoritative: Optional[bool] = None,
    ) -> ModelSpec:
        target_spec, in_auth, out_auth = model_spec, True, True
        known = self.spec.models.get(model_spec.id)
        cred_uid = str((options or {}).get("_cred_user_id") or user_id)
        cached = None
        if known is None or known.is_template:
            eff_role = ROLE_IMAGE_GEN if ROLE_IMAGE_GEN in model_spec.roles else next(iter(model_spec.roles), ROLE_CHAT)
            cached = get_cached_meta_fn(cred_uid, model_spec.id)
            base_spec, _, _ = build_spec_fn(self.spec, model_spec.id, eff_role)
            target_spec, in_auth, out_auth = build_spec_fn(self.spec, model_spec.id, eff_role, discovered_meta=cached)
            ov: dict[str, Any] = {}
            if model_spec.max_input_tokens != base_spec.max_input_tokens:
                ov["max_input_tokens"], in_auth = model_spec.max_input_tokens, True
            if model_spec.max_output_tokens != base_spec.max_output_tokens:
                ov["max_output_tokens"], out_auth = model_spec.max_output_tokens, True
            if model_spec.label != base_spec.label:
                ov["label"] = model_spec.label
            if model_spec.thinking != base_spec.thinking:
                ov["thinking"] = model_spec.thinking
            if ov:
                target_spec = dataclasses.replace(target_spec, **ov)
        eff_cred_root = (options or {}).get("_cred_users_root") if "_cred_users_root" in (options or {}) else users_root
        drv_mod = sys.modules.get(self.__class__.__module__)
        strip_fn = getattr(drv_mod, "maybe_strip_gemini_thinking", maybe_strip_gemini_thinking)
        target_spec = strip_fn(target_spec, db=self._resolve_db(eff_cred_root), user_id=cred_uid, discovered_meta=cached)
        return super().resolve_effective_model_spec(
            user_id,
            target_spec,
            options,
            users_root=users_root,
            detected_is_authoritative=in_auth if detected_is_authoritative is None else detected_is_authoritative,
            output_detected_is_authoritative=out_auth if output_detected_is_authoritative is None else output_detected_is_authoritative,
        )

    async def transcribe_stt(
        self,
        audio_bytes: bytes,
        mime_type: str,
        prompt: str,
        user_id: str,
        *,
        target_model: str = MODEL_HERMES,
        providers: Optional[list[dict[str, Any]]] = None,
        credentials: Optional[dict[str, Any]] = None,
        chat_id: Optional[str] = None,
        lang: Optional[str] = None,
        users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> str:
        """Transcrit un flux audio via MODEL_HERMES (Zéro-RAM, thinking minimal)."""
        drv_mod = sys.modules.get(self.__class__.__module__)
        reg_fn = getattr(drv_mod, "register_memory_stream", register_memory_stream)
        rel_fn = getattr(drv_mod, "release_memory_stream", release_memory_stream)
        marker = reg_fn(audio_bytes)
        try:
            payload = {"contents": [{"role": "user", "parts": [{"inlineData": {"mimeType": mime_type, "data": marker}}, {"text": prompt}]}]}
            cand_kw = {
                "providers": providers,
                "credentials": credentials,
                "chat_id": chat_id,
                "lane": LANE_INTERACTIVE,
                "requested_thinking": "minimal",
                "lang": lang,
                "users_root": users_root,
                "cred_user_id": cred_user_id,
                "cred_users_root": cred_users_root,
                "role": ROLE_STT,
            }
            accepted = set(inspect.signature(self.call).parameters.keys())
            call_kw = {k: v for k, v in cand_kw.items() if k in accepted}
            data = await self.call(target_model, payload, user_id, **call_kw)
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        finally:
            rel_fn(marker)

    def extract_stream_turn_continuity(self, raw_stream_parts: list[dict[str, Any]]) -> dict[str, Any]:
        return extract_stream_continuity(raw_stream_parts)

    def strip_turn_continuity(self, parts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return extract_and_strip_parts_signatures(parts)

    def hydrate_turn_continuity(
        self, clean_parts: list[dict[str, Any]], state: Optional[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return rehydrate_parts_signatures(clean_parts, state)

    def strip_thread_step_continuity(self, parts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return extract_and_strip_parts_signatures(parts)

    def hydrate_thread_step_continuity(
        self, clean_parts: list[dict[str, Any]], state: Optional[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return rehydrate_parts_signatures(clean_parts, state)

    def strip_assistant_shadow_continuity(
        self, shadow_msgs: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return extract_and_strip_assistant_shadow_signatures(shadow_msgs)

    def hydrate_assistant_shadow_continuity(
        self, clean_msgs: list[dict[str, Any]], state: Optional[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return rehydrate_assistant_shadow_signatures(clean_msgs, state)

    def format_response_schema(self, schema: Any) -> Any:
        return normalize_response_schema(schema)
