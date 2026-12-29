# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Vertex AI Driver
author: Wilfried BARNAVON
version: 6.69.16.1
description: Adaptateur Google Vertex AI v1 (OAuth2 PKCE/SSH multi-instances, en-tête tier, usage_ledger).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.16.1: Héritage GeminiBaseEngine, délégation transport Zéro-RAM, _resolve_dynamic_effective_model_spec et BaseEngine.get_quota_snapshot().
# 6.69.15.1: Paramètre resolved_model_spec sur call()/stream() et dégradation thinking en 2 étapes avec discovered_meta.
# 6.69.7.1: Résilience transport pré-engagement (httpx.TransportError, asyncio.TimeoutError) via decide_timeout.
# 6.68.27.1: Résolution eff_cred_root via options['_cred_users_root'] pour maybe_strip_gemini_thinking.
# 6.66.0.2: Auto-détection/auto-dégradation thinking via helpers SSOT _gemini_shared et retrait _merge_gen_overrides local.

import asyncio
from typing import Any, AsyncIterator, Callable, Optional, Union

import httpx

from echo_constants import format_google_diag_headers
from echo_http import _get_global_client

from .._gemini_shared import (
    GeminiBaseEngine, GeminiNonRetryableAPIError, GeminiPromptBlockedError, build_gemini_generation_config,
    clean_gemini_tools, describe_empty_gemini_response, extract_gemini_api_error, extract_gemini_retry_delay,
    gemini_default_safety_settings, has_irreversible_gemini_output, iter_gemini_sse_events,
    maybe_strip_gemini_thinking, merge_gemini_gen_overrides, normalize_contents_for_gemini,
    open_gemini_stream_ctx as _open_stream_ctx,
    send_gemini_json_or_zero_ram as _send_json_or_zero_ram,
    try_degrade_gemini_thinking,
)
from .._gemini_shared import register_memory_stream, release_memory_stream  # noqa: F401
from ..runtime import EngineResilienceRunner
from ..specs import EngineSpec, LANE_SUBAGENT, ModelSpec
from .auth import (
    build_vertex_headers, ensure_vertex_access_token, has_active_vertex_credentials,
    try_refresh_vertex_401, validate_vertex_fields,
)
from .constants import (
    ECHO_LLM_CALL_TIMEOUT, ECHO_LLM_STREAM_TIMEOUT, ENGINE_SPEC, build_vertex_endpoint_url,
)
from .discovery import (
    build_vertex_model_spec, discover_vertex_models, get_cached_vertex_model_meta, record_vertex_usage,
)
from .oauth_flow import (
    build_vertex_auth_status, cancel_vertex_oauth_flow, delete_vertex_credentials,
    save_vertex_credentials, start_vertex_oauth_flow,
)


class GeminiVertexEngine(GeminiBaseEngine):
    """Moteur Google Vertex AI v1 (OAuth2 PKCE/SSH, multi-instances, tier via en-tête HTTP)."""

    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    @staticmethod
    def _normalize_vertex_contents(raw_contents: Any) -> list[dict[str, Any]]:
        """Normalise les rôles requis par Vertex AI ('assistant' -> 'model', absent -> 'user') sans mutation."""
        normalized = normalize_contents_for_gemini(raw_contents)
        out: list[dict[str, Any]] = []
        for item in normalized:
            if not isinstance(item, dict):
                out.append(item)
                continue
            copy_item = dict(item)
            role_val = str(copy_item.get("role") or "").strip()
            if role_val == "assistant":
                copy_item["role"] = "model"
            elif not role_val:
                copy_item["role"] = "user"
            out.append(copy_item)
        return out

    async def discover_models(
        self, user_id: str, *, role: Optional[str] = None, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        return await discover_vertex_models(
            self.spec, user_id, self._resolve_db(users_root), role=role,
            users_root=users_root, cred_user_id=cred_user_id, cred_users_root=cred_users_root,
        )

    def build_dynamic_model_spec(self, tech_model_id: str, role: str) -> ModelSpec:
        return build_vertex_model_spec(self.spec, tech_model_id, role)[0]

    def resolve_effective_model_spec(
        self, user_id: str, model_spec: ModelSpec, options: Optional[dict[str, Any]] = None, *,
        users_root: Optional[str] = None, detected_is_authoritative: Optional[bool] = None,
        output_detected_is_authoritative: Optional[bool] = None,
    ) -> ModelSpec:
        return self._resolve_dynamic_effective_model_spec(
            user_id, model_spec, options,
            build_spec_fn=build_vertex_model_spec,
            get_cached_meta_fn=lambda uid, mid: get_cached_vertex_model_meta(uid, self.spec.engine_id, mid),
            users_root=users_root, detected_is_authoritative=detected_is_authoritative,
            output_detected_is_authoritative=output_detected_is_authoritative,
        )

    def _build_request_body(
        self, model_spec: ModelSpec, payload: dict[str, Any],
        *, gen_config_override: Optional[dict[str, Any]] = None, gen_kwargs: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Construit le payload Vertex AI (aucune clé serviceTier dans le JSON : portée par l'en-tête)."""
        extra = merge_gemini_gen_overrides(payload.get("generationConfig"), gen_config_override)
        gen_conf = build_gemini_generation_config(model_spec, extra_overrides=extra, **(gen_kwargs or {}))
        body = {
            "contents": self._normalize_vertex_contents(payload.get("contents", [])),
            "systemInstruction": payload.get("systemInstruction"),
            "generationConfig": gen_conf,
            "tools": clean_gemini_tools(payload.get("tools")) if "tools" in payload else None,
            "toolConfig": payload.get("toolConfig") or payload.get("tool_config"),
            "safetySettings": payload.get("safetySettings", gemini_default_safety_settings()),
        }
        return {k: v for k, v in body.items() if v is not None}

    def _record_usage_if_present(
        self, user_id: str, model_spec: ModelSpec, raw_usage: Any, *,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> None:
        record_vertex_usage(
            self.spec, user_id, model_spec.id, raw_usage, db=self._resolve_db(users_root),
            users_root=users_root, cred_user_id=cred_user_id, cred_users_root=cred_users_root,
        )

    async def call(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        providers: Optional[list[dict[str, Any]]] = None, credentials: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT, timeout: float = ECHO_LLM_CALL_TIMEOUT, service_tier: Optional[str] = None,
        options: Optional[dict[str, Any]] = None, gen_config_override: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None, thinking_policy: Optional[str] = None,
        turn_boost: bool = False, is_fallback: bool = False, include_thoughts: Optional[bool] = None,
        requested_max_output: Optional[int] = None, response_schema: Any = None, is_json: bool = False,
        lang: Optional[str] = None, http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None, role: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
    ) -> dict[str, Any]:
        """Exécute un appel Vertex AI v1:generateContent avec refresh 401 unique hors slot."""
        _ = (providers, credentials, options)
        model_spec = resolved_model_spec or self._resolve_model_spec(target_model, role=role)
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        auth_db = self._resolve_db(eff_root)
        client = http_client or await _get_global_client()
        access_token, project_id, location = await ensure_vertex_access_token(
            eff_uid, self.spec.engine_id, auth_db, users_root=eff_root, client=client,
        )
        url = build_vertex_endpoint_url(project_id, location, model_spec.id, "generateContent")
        runner = EngineResilienceRunner(
            resilience=self.spec.resilience, service_tiers=self.spec.service_tiers,
            requested_tier=service_tier, cred_count=1,
        )
        gen_kwargs = {
            "requested_thinking": requested_thinking, "thinking_policy": thinking_policy,
            "turn_boost": turn_boost, "is_fallback": is_fallback, "include_thoughts": include_thoughts,
            "requested_max_output": requested_max_output, "response_schema": response_schema, "is_json": is_json,
        }
        disc_meta = get_cached_vertex_model_meta(eff_uid, self.spec.engine_id, model_spec.id)
        model_spec = maybe_strip_gemini_thinking(model_spec, db=auth_db, user_id=eff_uid, discovered_meta=disc_meta)
        did_refresh_401 = False
        think_degraded: Union[bool, int] = 0

        while True:
            wait_sec, need_refresh_401, failed_err = 0.0, False, None
            async with self.scheduler.slot(user_id, self.spec, lane=lane, cred_user_id=eff_uid):
                headers = build_vertex_headers(access_token, project_id, wire_tier=runner.current_wire_tier)
                body = self._build_request_body(
                    model_spec, payload, gen_config_override=gen_config_override, gen_kwargs=gen_kwargs,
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
                                model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, err_raw, db=auth_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 Vertex AI", discovered_meta=disc_meta)
                                continue
                            if err_code == 401 and not did_refresh_401:
                                need_refresh_401, failed_err = True, GeminiNonRetryableAPIError(f"Erreur API (401): {err_msg}")
                            else:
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
                    elif resp.status_code == 400:
                        model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, resp.text, db=auth_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 Vertex AI", discovered_meta=disc_meta)
                        continue
                    elif resp.status_code == 401 and not did_refresh_401:
                        need_refresh_401, failed_err = True, resp
                    else:
                        action, wait_sec = runner.decide_http_error(
                            resp.status_code, retry_after_sec=extract_gemini_retry_delay(resp.headers, resp.text or "")
                        )
                        if action == "abort":
                            diag_hdr = format_google_diag_headers(resp.headers)
                            if diag_hdr:
                                print(f"[ECHO-VERTEX] Erreur {resp.status_code}{diag_hdr}", flush=True)
                            resp.raise_for_status()
            if need_refresh_401:
                did_refresh_401 = True
                new_token = await try_refresh_vertex_401(
                    eff_uid, self.spec.engine_id, auth_db, users_root=eff_root, failed_token=access_token, client=client,
                )
                if new_token:
                    access_token = new_token
                    continue
                if isinstance(failed_err, httpx.Response):
                    failed_err.raise_for_status()
                raise failed_err  # type: ignore[misc]
            if wait_sec > 0.0:
                await asyncio.sleep(wait_sec)

    async def stream(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        providers: Optional[list[dict[str, Any]]] = None, credentials: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT, timeout: float = ECHO_LLM_STREAM_TIMEOUT, service_tier: Optional[str] = None,
        options: Optional[dict[str, Any]] = None, gen_config_override: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None, thinking_policy: Optional[str] = None,
        turn_boost: bool = False, is_fallback: bool = False, include_thoughts: Optional[bool] = None,
        requested_max_output: Optional[int] = None, response_schema: Any = None, is_json: bool = False,
        is_committed: Optional[Callable[[], bool]] = None, on_retry: Optional[Callable[[], None]] = None,
        lang: Optional[str] = None, http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None, role: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Diffuse les trames SSE v1:streamGenerateContent?alt=sse (refresh 401 unique hors slot)."""
        _ = (providers, credentials, options, lang)
        model_spec = resolved_model_spec or self._resolve_model_spec(target_model, role=role)
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        auth_db = self._resolve_db(eff_root)
        client = http_client or await _get_global_client()
        access_token, project_id, location = await ensure_vertex_access_token(
            eff_uid, self.spec.engine_id, auth_db, users_root=eff_root, client=client,
        )
        url = build_vertex_endpoint_url(project_id, location, model_spec.id, "streamGenerateContent") + "?alt=sse"
        runner = EngineResilienceRunner(
            resilience=self.spec.resilience, service_tiers=self.spec.service_tiers,
            requested_tier=service_tier, cred_count=1,
        )
        gen_kwargs = {
            "requested_thinking": requested_thinking, "thinking_policy": thinking_policy,
            "turn_boost": turn_boost, "is_fallback": is_fallback, "include_thoughts": include_thoughts,
            "requested_max_output": requested_max_output, "response_schema": response_schema, "is_json": is_json,
        }
        disc_meta = get_cached_vertex_model_meta(eff_uid, self.spec.engine_id, model_spec.id)
        model_spec = maybe_strip_gemini_thinking(model_spec, db=auth_db, user_id=eff_uid, discovered_meta=disc_meta)
        has_output, did_refresh_401, last_usage = False, False, None
        think_degraded: Union[bool, int] = 0

        try:
            while True:
                should_retry, wait_sec, need_refresh_401, failed_err = False, 0.0, False, None
                async with self.scheduler.slot(user_id, self.spec, lane=lane, cred_user_id=eff_uid):
                    headers = build_vertex_headers(access_token, project_id, wire_tier=runner.current_wire_tier)
                    body = self._build_request_body(
                        model_spec, payload, gen_config_override=gen_config_override, gen_kwargs=gen_kwargs,
                    )
                    try:
                        async with _open_stream_ctx(client, url, headers, body, timeout) as resp:
                            if resp.status_code != 200:
                                err_body = (await resp.aread()).decode("utf-8", errors="replace")
                                committed = bool(is_committed()) if callable(is_committed) else has_output
                                if resp.status_code == 400:
                                    model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, err_body, db=auth_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 Vertex AI", committed=committed, discovered_meta=disc_meta)
                                    should_retry = True
                                elif resp.status_code == 401 and not committed and not did_refresh_401:
                                    need_refresh_401, failed_err = True, resp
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
                                            model_spec, think_degraded = try_degrade_gemini_thinking(model_spec, body, err_raw, db=auth_db, user_id=eff_uid, already_degraded=think_degraded, label="Erreur 400 SSE Vertex AI", committed=committed, discovered_meta=disc_meta)
                                            should_retry = True
                                            break
                                        if err_code == 401 and not committed and not did_refresh_401:
                                            need_refresh_401 = True
                                            failed_err = GeminiNonRetryableAPIError(f"Erreur SSE (401): {err_msg}")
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
                                if not should_retry and not need_refresh_401:
                                    return
                    except (httpx.TransportError, asyncio.TimeoutError):
                        committed = bool(is_committed()) if callable(is_committed) else has_output
                        action, wait_sec = runner.decide_timeout(is_committed=committed)
                        if action == "abort":
                            raise
                        should_retry = True
                if need_refresh_401:
                    did_refresh_401 = True
                    new_token = await try_refresh_vertex_401(
                        eff_uid, self.spec.engine_id, auth_db, users_root=eff_root, failed_token=access_token, client=client,
                    )
                    if new_token:
                        access_token = new_token
                        if callable(on_retry):
                            on_retry()
                        continue
                    if isinstance(failed_err, httpx.Response):
                        failed_err.raise_for_status()
                    raise failed_err  # type: ignore[misc]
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

    def has_active_credentials(self, user_id: str, users_root: Optional[str] = None) -> bool:
        return has_active_vertex_credentials(user_id, self.spec.engine_id, users_root=users_root)

    def get_auth_status(self, user_id: str, users_root: Optional[str] = None) -> dict[str, Any]:
        return build_vertex_auth_status(user_id, self.spec.engine_id, self._resolve_db(users_root), users_root=users_root)

    async def validate_credentials(self, credentials: dict[str, Any]) -> tuple[bool, str]:
        return validate_vertex_fields(credentials, partial=True)

    async def save_credentials(
        self, user_id: str, credentials: dict[str, Any], *,
        validate: bool = True, enabled: bool = True, users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        return await save_vertex_credentials(
            user_id, self.spec.engine_id, self._resolve_db(users_root), credentials,
            validate=validate, enabled=enabled, users_root=users_root,
        )

    async def delete_credentials(
        self, user_id: str, *, field_key: Optional[str] = None, users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        return await delete_vertex_credentials(
            user_id, self.spec.engine_id, self._resolve_db(users_root), field_key=field_key, users_root=users_root,
        )

    async def start_auth_flow(self, user_id: str, *, public_host: str = "", users_root: Optional[str] = None) -> dict[str, Any]:
        return await start_vertex_oauth_flow(
            user_id, self.spec.engine_id, self._resolve_db(users_root), public_host=public_host, users_root=users_root,
        )

    async def cancel_auth_flow(self, user_id: str) -> dict[str, Any]:
        return await cancel_vertex_oauth_flow(user_id, self.spec.engine_id)
