# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini AI Studio Driver
author: Wilfried BARNAVON
version: 6.69.7.1
description: Adaptateur autonome AI Studio v1beta (file série prioritaire, usage_ledger, zéro repli CA).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.7.1: Résilience transport pré-engagement (httpx.TransportError, asyncio.TimeoutError) via decide_timeout.
# 6.68.27.1: Résolution eff_cred_root via options['_cred_users_root'] pour maybe_strip_gemini_thinking.
# 6.65.3.2: Auto-détection/auto-dégradation thinking via helpers SSOT _gemini_shared et retrait _merge_gen_overrides local.
# 6.65.3.1: Surcharge format_response_schema() vers normalize_response_schema().
# 6.64.1.1: Découverte dynamique, build_dynamic_model_spec(), enrichissement cache/pricing, role= sur call()/stream() et extraction usage vers discovery.py.

import asyncio
import dataclasses
import re
from typing import Any, AsyncIterator, Callable, Optional

import httpx

from echo_constants import MODEL_DIONYSOS, MODEL_HEPHAESTUS, MODEL_HERMES, build_httpx_timeout, format_google_diag_headers
from echo_http import _get_global_client

from .._gemini_shared import (
    GeminiNonRetryableAPIError, GeminiPromptBlockedError, build_gemini_generation_config, clean_gemini_tools,
    describe_empty_gemini_response, extract_and_strip_assistant_shadow_signatures, extract_and_strip_parts_signatures,
    extract_gemini_api_error, extract_gemini_retry_delay, extract_stream_continuity, gemini_default_safety_settings,
    has_irreversible_gemini_output, iter_gemini_sse_events, maybe_strip_gemini_thinking, merge_gemini_gen_overrides,
    normalize_contents_for_gemini, normalize_response_schema, prepare_zero_ram_payload, register_memory_stream,
    rehydrate_assistant_shadow_signatures, rehydrate_parts_signatures, release_memory_stream, try_degrade_gemini_thinking,
)
from ..base import BaseEngine, mask_secret
from ..engine_db import EngineDbStore
from ..runtime import EngineResilienceRunner
from ..specs import EngineSpec, LANE_INTERACTIVE, LANE_SUBAGENT, ModelSpec, ROLE_CHAT, ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT
from .auth import build_aistudio_headers, load_aistudio_key_map, normalize_aistudio_credentials, resolve_aistudio_keys, validate_api_key
from .discovery import build_aistudio_model_spec, discover_aistudio_models, get_cached_aistudio_model_meta, record_aistudio_usage
from .constants import ECHO_LLM_CALL_TIMEOUT, ECHO_LLM_STREAM_TIMEOUT, ENGINE_SPEC, GOOGLE_API_BASE_URL, KV_PRIMARY_KEY, KV_SECONDARY_KEY


_DEFAULT_LOGICAL_ROLES = {MODEL_HEPHAESTUS: ROLE_IMAGE_GEN, MODEL_HERMES: ROLE_STT, MODEL_DIONYSOS: ROLE_DISTILL}


async def _send_json_or_zero_ram(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> httpx.Response:
    headers.setdefault("Content-Type", "application/json")
    stream_content, content_length, raw_bytes = prepare_zero_ram_payload(body)
    if stream_content is not None:
        if content_length:
            headers["Content-Length"] = content_length
        req = client.build_request("POST", url, headers=headers, content=stream_content, timeout=build_httpx_timeout(timeout))
        return await client.send(req)
    return await client.post(url, content=raw_bytes, headers=headers, timeout=build_httpx_timeout(timeout))


def _open_stream_ctx(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> Any:
    headers.setdefault("Content-Type", "application/json")
    stream_content, content_length, raw_bytes = prepare_zero_ram_payload(body)
    if stream_content is not None:
        if content_length:
            headers["Content-Length"] = content_length
        return client.stream("POST", url, headers=headers, content=stream_content, timeout=build_httpx_timeout(timeout))
    return client.stream("POST", url, headers=headers, content=raw_bytes, timeout=build_httpx_timeout(timeout))


class GeminiAiStudioEngine(BaseEngine):
    """Moteur Gemini AI Studio (v1beta, clés API) sérialisé via serial_pipe prioritaire."""

    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    async def discover_models(
        self, user_id: str, *, role: Optional[str] = None, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        return await discover_aistudio_models(
            self.spec, user_id, role=role, users_root=users_root,
            cred_user_id=cred_user_id, cred_users_root=cred_users_root,
        )

    def build_dynamic_model_spec(self, tech_model_id: str, role: str) -> ModelSpec:
        return build_aistudio_model_spec(self.spec, tech_model_id, role)[0]

    def resolve_effective_model_spec(
        self, user_id: str, model_spec: ModelSpec, options: Optional[dict[str, Any]] = None, *,
        users_root: Optional[str] = None, detected_is_authoritative: Optional[bool] = None,
        output_detected_is_authoritative: Optional[bool] = None,
    ) -> ModelSpec:
        target_spec, in_auth, out_auth = model_spec, True, True
        known = self.spec.models.get(model_spec.id)
        cred_uid, cached = (options or {}).get("_cred_user_id") or user_id, None
        if known is None or known.is_template:
            eff_role = ROLE_IMAGE_GEN if ROLE_IMAGE_GEN in model_spec.roles else next(iter(model_spec.roles), ROLE_CHAT)
            cached = get_cached_aistudio_model_meta(cred_uid, model_spec.id)
            base_spec, _, _ = build_aistudio_model_spec(self.spec, model_spec.id, eff_role)
            target_spec, in_auth, out_auth = build_aistudio_model_spec(self.spec, model_spec.id, eff_role, discovered_meta=cached)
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
        target_spec = maybe_strip_gemini_thinking(target_spec, db=self._resolve_db(eff_cred_root), user_id=cred_uid, discovered_meta=cached)
        return super().resolve_effective_model_spec(
            user_id, target_spec, options, users_root=users_root,
            detected_is_authoritative=in_auth if detected_is_authoritative is None else detected_is_authoritative,
            output_detected_is_authoritative=out_auth if output_detected_is_authoritative is None else output_detected_is_authoritative,
        )

    def _resolve_model_spec(self, target_model: str, role: Optional[str] = None) -> ModelSpec:
        if target_model in self.spec.default_role_models:
            mapped_id = self.spec.default_role_models[target_model]
            eff_role = role or _DEFAULT_LOGICAL_ROLES.get(target_model, ROLE_CHAT)
        else:
            mapped_id = (target_model or "").strip()
            eff_role = role or ROLE_CHAT
        if not mapped_id:
            raise ValueError(f"Modèle inconnu pour {self.spec.engine_id} : {target_model!r}")
        return self.build_dynamic_model_spec(mapped_id, eff_role)

    def _build_request_body(
        self,
        model_spec: ModelSpec,
        payload: dict[str, Any],
        *,
        wire_tier: Optional[str],
        gen_config_override: Optional[dict[str, Any]] = None,
        gen_kwargs: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        extra = merge_gemini_gen_overrides(payload.get("generationConfig"), gen_config_override)
        gen_conf = build_gemini_generation_config(model_spec, extra_overrides=extra, **(gen_kwargs or {}))
        body = {
            "contents": normalize_contents_for_gemini(payload.get("contents", [])),
            "systemInstruction": payload.get("systemInstruction"),
            "generationConfig": gen_conf,
            "tools": clean_gemini_tools(payload.get("tools")) if "tools" in payload else None,
            "toolConfig": payload.get("toolConfig") or payload.get("tool_config"),
            "safetySettings": payload.get("safetySettings", gemini_default_safety_settings()),
            "serviceTier": wire_tier,
        }
        return {k: v for k, v in body.items() if v is not None}

    def _resolve_db(self, users_root: Optional[str] = None) -> EngineDbStore:
        return EngineDbStore(self.spec, users_root=users_root) if users_root else self.db

    def _record_usage_if_present(self, user_id: str, model_spec: ModelSpec, raw_usage: Any, *, users_root: Optional[str] = None, cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None) -> None:
        record_aistudio_usage(self._resolve_db, self.spec.engine_id, user_id, model_spec, raw_usage, users_root=users_root, cred_user_id=cred_user_id, cred_users_root=cred_users_root)

    async def call(
        self,
        target_model: str,
        payload: dict[str, Any],
        user_id: str,
        *,
        providers: Optional[list[dict[str, Any]]] = None,
        credentials: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT,
        timeout: float = ECHO_LLM_CALL_TIMEOUT,
        service_tier: Optional[str] = None,
        options: Optional[dict[str, Any]] = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None,
        turn_boost: bool = False,
        is_fallback: bool = False,
        include_thoughts: Optional[bool] = None,
        requested_max_output: Optional[int] = None,
        response_schema: Any = None,
        is_json: bool = False,
        lang: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
        role: Optional[str] = None,
    ) -> dict[str, Any]:
        """Exécute un appel plat v1beta:generateContent sérialisé et comptabilisé dans usage_ledger."""
        _ = options
        model_spec = self._resolve_model_spec(target_model, role=role)
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        keys = resolve_aistudio_keys(eff_uid, providers=providers, credentials=credentials, users_root=eff_root)
        if not keys:
            raise RuntimeError("Aucune clé API Gemini AI Studio configurée.")
        runner = EngineResilienceRunner(
            resilience=self.spec.resilience, service_tiers=self.spec.service_tiers,
            requested_tier=service_tier, cred_count=len(keys),
        )
        client = http_client or await _get_global_client()
        url = f"{GOOGLE_API_BASE_URL}/models/{model_spec.id}:generateContent"
        gen_kwargs = {
            "requested_thinking": requested_thinking, "thinking_policy": thinking_policy,
            "turn_boost": turn_boost, "is_fallback": is_fallback, "include_thoughts": include_thoughts,
            "requested_max_output": requested_max_output, "response_schema": response_schema, "is_json": is_json,
        }

        meta_db, think_degraded = self._resolve_db(eff_root), False
        model_spec = maybe_strip_gemini_thinking(model_spec, db=meta_db, user_id=eff_uid, discovered_meta=get_cached_aistudio_model_meta(eff_uid, model_spec.id))

        while True:
            wait_sec = 0.0
            async with self.scheduler.slot(user_id, self.spec, lane=lane, cred_user_id=eff_uid):
                headers = build_aistudio_headers(keys[runner.cred_idx])
                body = self._build_request_body(
                    model_spec, payload, wire_tier=runner.current_wire_tier,
                    gen_config_override=gen_config_override, gen_kwargs=gen_kwargs,
                )
                try:
                    resp = await _send_json_or_zero_ram(client, url, headers, body, timeout)
                except (httpx.TransportError, asyncio.TimeoutError):
                    action, wait_sec = runner.decide_timeout()
                    if action == "abort":
                        raise
                else:
                    if resp.status_code == 200:
                        data = resp.json()
                        api_err = extract_gemini_api_error(data)
                        if api_err:
                            err_code, err_msg, err_raw = api_err
                            if err_code == 400:
                                model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, err_raw, db=meta_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 AI Studio")
                                continue
                            action, wait_sec = runner.decide_http_error(
                                err_code, retry_after_sec=extract_gemini_retry_delay(resp.headers, err_raw)
                            )
                            if action == "abort":
                                raise GeminiNonRetryableAPIError(f"Erreur API ({err_code}): {err_msg}")
                        else:
                            if isinstance(data, dict):
                                self._record_usage_if_present(
                                    user_id, model_spec, data.get("usageMetadata"),
                                    users_root=users_root, cred_user_id=eff_uid, cred_users_root=eff_root,
                                )
                                if not data.get("candidates"):
                                    diag = describe_empty_gemini_response(data, lang=lang)
                                    if diag["is_prompt_blocked"]:
                                        raise GeminiPromptBlockedError(diag["reason"], diag["summary"], diag["raw_message"])
                            return data
                    else:
                        if resp.status_code == 400:
                            model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, resp.text, db=meta_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 AI Studio")
                            continue
                        action, wait_sec = runner.decide_http_error(
                            resp.status_code, retry_after_sec=extract_gemini_retry_delay(resp.headers, resp.text or "")
                        )
                        if action == "abort":
                            diag_hdr = format_google_diag_headers(resp.headers)
                            if diag_hdr:
                                print(f"[ECHO-AISTUDIO] Erreur {resp.status_code}{diag_hdr}", flush=True)
                            resp.raise_for_status()
            if wait_sec > 0.0:
                await asyncio.sleep(wait_sec)

    async def stream(
        self,
        target_model: str,
        payload: dict[str, Any],
        user_id: str,
        *,
        providers: Optional[list[dict[str, Any]]] = None,
        credentials: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT,
        timeout: float = ECHO_LLM_STREAM_TIMEOUT,
        service_tier: Optional[str] = None,
        options: Optional[dict[str, Any]] = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None,
        turn_boost: bool = False,
        is_fallback: bool = False,
        include_thoughts: Optional[bool] = None,
        requested_max_output: Optional[int] = None,
        response_schema: Any = None,
        is_json: bool = False,
        is_committed: Optional[Callable[[], bool]] = None,
        on_retry: Optional[Callable[[], None]] = None,
        lang: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
        role: Optional[str] = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Diffuse les trames SSE v1beta:streamGenerateContent?alt=sse sous verrou série prioritaire."""
        _ = (options, lang)
        model_spec = self._resolve_model_spec(target_model, role=role)
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        keys = resolve_aistudio_keys(eff_uid, providers=providers, credentials=credentials, users_root=eff_root)
        if not keys:
            raise RuntimeError("Aucune clé API Gemini AI Studio configurée.")
        runner = EngineResilienceRunner(
            resilience=self.spec.resilience, service_tiers=self.spec.service_tiers,
            requested_tier=service_tier, cred_count=len(keys),
        )
        client = http_client or await _get_global_client()
        url = f"{GOOGLE_API_BASE_URL}/models/{model_spec.id}:streamGenerateContent?alt=sse"
        gen_kwargs = {
            "requested_thinking": requested_thinking, "thinking_policy": thinking_policy,
            "turn_boost": turn_boost, "is_fallback": is_fallback, "include_thoughts": include_thoughts,
            "requested_max_output": requested_max_output, "response_schema": response_schema, "is_json": is_json,
        }
        meta_db = self._resolve_db(eff_root)
        model_spec = maybe_strip_gemini_thinking(model_spec, db=meta_db, user_id=eff_uid, discovered_meta=get_cached_aistudio_model_meta(eff_uid, model_spec.id))
        has_output, think_degraded, last_usage = False, False, None

        try:
            while True:
                should_retry, wait_sec = False, 0.0
                async with self.scheduler.slot(user_id, self.spec, lane=lane, cred_user_id=eff_uid):
                    headers = build_aistudio_headers(keys[runner.cred_idx])
                    body = self._build_request_body(
                        model_spec, payload, wire_tier=runner.current_wire_tier,
                        gen_config_override=gen_config_override, gen_kwargs=gen_kwargs,
                    )
                    try:
                        async with _open_stream_ctx(client, url, headers, body, timeout) as resp:
                            if resp.status_code != 200:
                                err_body = (await resp.aread()).decode("utf-8", errors="replace")
                                committed = bool(is_committed()) if callable(is_committed) else has_output
                                if resp.status_code == 400:
                                    model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, err_body, db=meta_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 AI Studio", committed=committed)
                                    should_retry = True
                                else:
                                    action, wait_sec = runner.decide_http_error(
                                        resp.status_code,
                                        retry_after_sec=extract_gemini_retry_delay(resp.headers, err_body),
                                        is_committed=committed,
                                    )
                                    if action == "abort":
                                        resp.raise_for_status()
                                    should_retry = True
                            else:
                                async for event in iter_gemini_sse_events(resp):
                                    api_err = extract_gemini_api_error(event)
                                    if api_err:
                                        err_code, err_msg, err_raw = api_err
                                        committed = bool(is_committed()) if callable(is_committed) else has_output
                                        if err_code == 400:
                                            model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, err_raw, db=meta_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 SSE AI Studio", committed=committed)
                                            should_retry = True
                                            break
                                        action, wait_sec = runner.decide_http_error(
                                            err_code,
                                            retry_after_sec=extract_gemini_retry_delay(resp.headers, err_raw),
                                            is_committed=committed,
                                        )
                                        if action == "abort":
                                            raise GeminiNonRetryableAPIError(f"Erreur SSE ({err_code}): {err_msg}")
                                        should_retry = True
                                        break
                                    if isinstance(event.get("usageMetadata"), dict):
                                        last_usage = event["usageMetadata"]
                                    if not has_output and has_irreversible_gemini_output(event):
                                        has_output = True
                                    yield event
                                if not should_retry:
                                    return
                    except (httpx.TransportError, asyncio.TimeoutError):
                        committed = bool(is_committed()) if callable(is_committed) else has_output
                        action, wait_sec = runner.decide_timeout(is_committed=committed)
                        if action == "abort":
                            raise
                        should_retry = True
                if should_retry:
                    if wait_sec > 0.0:
                        await asyncio.sleep(wait_sec)
                    if callable(on_retry):
                        on_retry()
                    continue
                return
        finally:
            if last_usage is not None:
                self._record_usage_if_present(
                    user_id, model_spec, last_usage,
                    users_root=users_root, cred_user_id=eff_uid, cred_users_root=eff_root,
                )

    async def transcribe_stt(
        self, audio_bytes: bytes, mime_type: str, prompt: str, user_id: str,
        *, target_model: str = MODEL_HERMES, providers: Optional[list[dict[str, Any]]] = None,
        credentials: Optional[dict[str, Any]] = None, lang: Optional[str] = None,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> str:
        """Transcrit un flux audio via MODEL_HERMES (Zéro-RAM, thinking minimal)."""
        marker = register_memory_stream(audio_bytes)
        try:
            payload = {"contents": [{"role": "user", "parts": [{"inlineData": {"mimeType": mime_type, "data": marker}}, {"text": prompt}]}]}
            data = await self.call(
                target_model, payload, user_id, providers=providers, credentials=credentials,
                lane=LANE_INTERACTIVE, requested_thinking="minimal", lang=lang, users_root=users_root,
                cred_user_id=cred_user_id, cred_users_root=cred_users_root, role=ROLE_STT,
            )
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        finally:
            release_memory_stream(marker)

    async def get_quota_snapshot(self, user_id: str, *, users_root: Optional[str] = None) -> dict[str, Any]:
        """Retourne le résumé cumulé usage_ledger (jetons et coût estimé en USD)."""
        return self.get_cached_quota_snapshot(user_id, users_root=users_root) or {"mode": "usage_ledger", "totals": {}, "by_model": {}}

    def has_active_credentials(self, user_id: str, users_root: Optional[str] = None) -> bool:
        return bool(resolve_aistudio_keys(user_id, users_root=users_root))

    def get_auth_status(self, user_id: str, users_root: Optional[str] = None) -> dict[str, Any]:
        """Retourne l'état public masqué des slots AI Studio (avec alias plats rétrocompatibles)."""
        key_map = load_aistudio_key_map(user_id, users_root=users_root)
        fields: dict[str, dict[str, Any]] = {}
        flat: dict[str, Any] = {}
        for f in (self.spec.auth_schema.fields if self.spec.auth_schema else ()):
            val = str(key_map.get(f.key) or "").strip()
            masked = mask_secret(val) if val else ""
            fields[f.key] = {"configured": bool(val), "masked": masked}
            flat[f"{f.key}_configured"], flat[f"{f.key}_masked"] = bool(val), masked
        prim_val = str(key_map.get(KV_PRIMARY_KEY) or "").strip()
        sec_val = str(key_map.get(KV_SECONDARY_KEY) or "").strip()
        return {
            "configured": bool(prim_val or sec_val),
            "auth_required": True,
            "auth_mode": "secret_slots",
            "fields": fields,
            **flat,
            "primary_configured": bool(prim_val),
            "primary_masked": mask_secret(prim_val) if prim_val else "",
            "secondary_configured": bool(sec_val),
            "secondary_masked": mask_secret(sec_val) if sec_val else "",
        }

    def _normalize_stored_aliases(self, user_id: str, users_root: Optional[str]) -> None:
        from echo_state_manager import EchoStateManager

        sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
        rec = sm.get_engine_credentials(self.spec.engine_id)
        if rec and isinstance(rec.get("credentials"), dict):
            raw = rec["credentials"]
            norm = {k: v for k, v in normalize_aistudio_credentials(raw).items() if v}
            if raw != norm:
                mode = self.spec.auth_schema.mode if self.spec.auth_schema else "secret_slots"
                sm.save_engine_credentials(self.spec.engine_id, mode, norm, enabled=bool(rec.get("enabled", True)))

    async def validate_credentials(
        self, credentials: dict[str, Any], *, http_client: Optional[httpx.AsyncClient] = None
    ) -> tuple[bool, str]:
        non_empty = {k: v for k, v in normalize_aistudio_credentials(credentials).items() if v}
        if not non_empty:
            return False, "Clé API manquante."
        schema_map = {f.key: f for f in (self.spec.auth_schema.fields if self.spec.auth_schema else ())}
        for k, val in non_empty.items():
            pat = schema_map[k].pattern if k in schema_map else None
            if pat and not (re.match(pat, val) if pat.startswith("^") else re.fullmatch(pat, val)):
                return False, f"Format invalide pour {k}"
        for val in non_empty.values():
            ok, reason = await validate_api_key(val, client=http_client)
            if not ok:
                return False, reason or "Clé API invalide."
        return True, ""

    async def save_credentials(
        self,
        user_id: str,
        credentials: dict[str, Any],
        *,
        validate: bool = True,
        enabled: bool = True,
        users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Normalise les alias existants/entrants, valide et sauvegarde sans écrire dans auth_data."""
        norm = normalize_aistudio_credentials(credentials)
        if validate:
            ok, reason = await self.validate_credentials(norm)
            if not ok:
                raise ValueError(reason or "Identifiants invalides.")
        self._normalize_stored_aliases(user_id, users_root)
        return await super().save_credentials(user_id, norm, validate=False, enabled=enabled, users_root=users_root)

    async def delete_credentials(
        self,
        user_id: str,
        *,
        field_key: Optional[str] = None,
        users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Supprime un slot (alias normalisés)."""
        alias_map = {
            "primary": KV_PRIMARY_KEY,
            "api_key_primary": KV_PRIMARY_KEY,
            "key": KV_PRIMARY_KEY,
            "api_key": KV_PRIMARY_KEY,
            "secondary": KV_SECONDARY_KEY,
            "api_key_secondary": KV_SECONDARY_KEY,
        }
        norm_key = alias_map.get(field_key, field_key) if field_key is not None else None
        if norm_key is not None:
            self._normalize_stored_aliases(user_id, users_root)
        await super().delete_credentials(user_id, field_key=norm_key, users_root=users_root)
        return self.get_auth_status(user_id, users_root=users_root)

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
