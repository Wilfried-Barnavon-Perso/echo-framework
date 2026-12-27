# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Code Assist Driver
author: Wilfried BARNAVON
version: 6.69.7.1
description: Adaptateur autonome v1internal (OAuth2) sans aucun repli vers AI Studio.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.7.1: Résilience transport pré-engagement (httpx.TransportError, asyncio.TimeoutError) via decide_timeout.
# 6.65.3.1: Surcharge format_response_schema() vers normalize_response_schema().
# 6.61.3.1: Support cred_user_id/cred_users_root (_admin) sur call/stream/transcribe_stt/get_quota_snapshot et déport helpers vers auth.py.
# 6.59.1.1: Retrait du paramètre use_fallback_on_fc des hooks hydrate_*_continuity.
# 6.52.11.1: Auto-Heal unlock_endpoint_url() sur HTTP 200 et délégations auth BaseEngine.

import asyncio
import hashlib
import uuid
from typing import Any, AsyncIterator, Callable, Optional

import httpx

from echo_constants import MODEL_HERMES, build_httpx_timeout, format_google_diag_headers
from echo_http import FatalAPIError, _get_global_client

from .._gemini_shared import (
    GeminiNonRetryableAPIError, GeminiPromptBlockedError, build_gemini_generation_config,
    clean_gemini_tools, describe_empty_gemini_response, extract_and_strip_assistant_shadow_signatures,
    extract_and_strip_parts_signatures, extract_gemini_api_error, extract_gemini_retry_delay,
    extract_stream_continuity, gemini_default_safety_settings, has_irreversible_gemini_output,
    iter_gemini_sse_events, normalize_contents_for_gemini, normalize_response_schema, prepare_zero_ram_payload,
    register_memory_stream, rehydrate_assistant_shadow_signatures, rehydrate_parts_signatures,
    release_memory_stream,
)
from ..base import BaseEngine
from ..engine_db import EngineDbStore
from ..runtime import EngineResilienceRunner
from ..specs import EngineSpec, LANE_INTERACTIVE, LANE_SUBAGENT, ModelSpec
from .auth import (
    KV_ENABLE_PAID_CREDITS, build_next_auth_headers, fetch_quota_snapshot,
    get_quota_cache, log_ca_retry, resolve_oauth_providers, try_refresh_oauth_401,
    validate_oauth_credentials,
)
from .constants import (
    AGY_BASE_URLS, ECHO_GLOBAL_TENANT_PROJECT_ID, ECHO_LLM_CALL_TIMEOUT,
    ECHO_LLM_STREAM_TIMEOUT, ENGINE_SPEC,
)
from .oauth_flow import (
    build_codeassist_auth_status, cancel_codeassist_oauth_flow, delete_codeassist_credentials,
    save_codeassist_credentials_sync, start_codeassist_oauth_flow,
)


def _merge_gen_overrides(base: Any, override: Any) -> dict[str, Any]:
    merged = dict(base or {})
    if isinstance(override, dict):
        base_img = merged.get("imageConfig")
        for key, value in override.items():
            if key == "imageConfig" and isinstance(value, dict) and isinstance(base_img, dict):
                merged["imageConfig"] = {**base_img, **value}
            else:
                merged[key] = value
    return merged


async def _send_json_or_zero_ram(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> httpx.Response:
    stream_content, content_length, raw_bytes = prepare_zero_ram_payload(body)
    if stream_content is not None:
        if content_length:
            headers["Content-Length"] = content_length
        req = client.build_request("POST", url, headers=headers, content=stream_content, timeout=build_httpx_timeout(timeout))
        return await client.send(req)
    headers.setdefault("Content-Type", "application/json")
    return await client.post(url, content=raw_bytes, headers=headers, timeout=build_httpx_timeout(timeout))


def _open_stream_ctx(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> Any:
    stream_content, content_length, raw_bytes = prepare_zero_ram_payload(body)
    if stream_content is not None:
        if content_length:
            headers["Content-Length"] = content_length
        return client.stream("POST", url, headers=headers, content=stream_content, timeout=build_httpx_timeout(timeout))
    headers.setdefault("Content-Type", "application/json")
    return client.stream("POST", url, headers=headers, content=raw_bytes, timeout=build_httpx_timeout(timeout))


class GeminiCodeAssistEngine(BaseEngine):
    """Moteur Gemini Code Assist (OAuth2 v1internal) avec résilience multi-miroirs."""

    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    def _resolve_model_spec(self, target_model: str) -> ModelSpec:
        mapped_id = self.spec.default_role_models.get(target_model, target_model)
        model_spec = self.spec.models.get(mapped_id)
        if model_spec is None:
            raise ValueError(f"Modèle inconnu pour {self.spec.engine_id} : {target_model!r}")
        return model_spec

    def _resolve_db(self, users_root: Optional[str] = None) -> EngineDbStore:
        return EngineDbStore(self.spec, users_root=users_root) if users_root else self.db

    def _resolve_paid_credits(
        self, user_id: str, options: Optional[dict[str, Any]], db: Optional[EngineDbStore] = None
    ) -> bool:
        if isinstance(options, dict) and "enable_paid_credits" in options:
            return bool(options["enable_paid_credits"])
        raw = (db or self.db).get_kv(user_id, KV_ENABLE_PAID_CREDITS)
        return str(raw or "").strip().lower() in ("true", "1", "yes")

    def _resolve_providers(
        self, user_id: str, providers: Optional[list[dict[str, Any]]] = None, users_root: Optional[str] = None
    ) -> list[dict[str, Any]]:
        return resolve_oauth_providers(self._resolve_db(users_root), user_id, providers=providers)

    def _prepare_runner(
        self, user_id: str, cred_count: int, requested_tier: Optional[str], db: Optional[EngineDbStore] = None
    ) -> EngineResilienceRunner:
        store = db or self.db
        total_urls = len(AGY_BASE_URLS)
        return EngineResilienceRunner(
            resilience=self.spec.resilience, service_tiers=self.spec.service_tiers,
            requested_tier=requested_tier, cred_count=cred_count,
            current_url_idx=max(0, store.pick_unlocked_endpoint_url(user_id, total_urls)),
            lock_url_cb=lambda idx, mins: store.lock_endpoint_url(user_id, idx, mins),
            pick_url_cb=lambda excl: store.pick_unlocked_endpoint_url(user_id, total_urls, excl),
        )

    def _build_envelope(
        self, model_spec: ModelSpec, payload: dict[str, Any], *, chat_id: Optional[str],
        wire_tier: Optional[str], enable_paid_credits: bool,
        gen_config_override: Optional[dict[str, Any]] = None, gen_kwargs: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        extra = _merge_gen_overrides(payload.get("generationConfig"), gen_config_override)
        gen_conf = build_gemini_generation_config(model_spec, extra_overrides=extra, **(gen_kwargs or {}))
        contents = normalize_contents_for_gemini(payload.get("contents", []))
        tools = clean_gemini_tools(payload.get("tools")) if "tools" in payload else None
        raw_req = {
            "contents": contents, "systemInstruction": payload.get("systemInstruction"),
            "generationConfig": gen_conf, "tools": tools,
            "toolConfig": payload.get("toolConfig") or payload.get("tool_config"),
            "safetySettings": payload.get("safetySettings", gemini_default_safety_settings()),
            "sessionId": chat_id, "serviceTier": wire_tier,
        }
        request_body = {k: v for k, v in raw_req.items() if v is not None}

        prompt_id = "agy-echo"
        if contents and isinstance(contents[0], dict):
            parts = contents[0].get("parts") or []
            if parts and isinstance(parts[0], dict) and parts[0].get("text"):
                prompt_id = f"agy-{hashlib.sha256(str(parts[0]['text']).encode('utf-8')).hexdigest()[:16]}"

        envelope: dict[str, Any] = {
            "model": model_spec.id,
            "project": ECHO_GLOBAL_TENANT_PROJECT_ID,
            "user_prompt_id": prompt_id,
            "request_id": f"req-{uuid.uuid4().hex}",
            "request": request_body,
            "userAgent": "antigravity",
            "requestType": model_spec.role_params.get("request_type", "agent"),
        }
        if enable_paid_credits:
            envelope["enabledCreditTypes"] = ["GOOGLE_ONE_AI"]
        return envelope

    async def call(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        providers: Optional[list[dict[str, Any]]] = None, chat_id: Optional[str] = None,
        lane: int = LANE_SUBAGENT, timeout: float = ECHO_LLM_CALL_TIMEOUT,
        service_tier: Optional[str] = None, options: Optional[dict[str, Any]] = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None, thinking_policy: Optional[str] = None,
        turn_boost: bool = False, is_fallback: bool = False, include_thoughts: Optional[bool] = None,
        requested_max_output: Optional[int] = None, response_schema: Any = None,
        is_json: bool = False, lang: Optional[str] = None, http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Exécute un appel non-stream v1internal via ordonnanceur et résilience multi-miroirs."""
        model_spec = self._resolve_model_spec(target_model)
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        db = self._resolve_db(eff_root)
        prov_list = resolve_oauth_providers(db, eff_uid, providers=providers, users_root=eff_root)
        if not prov_list:
            raise RuntimeError("Aucun identifiant OAuth2 Code Assist configuré.")
        enable_paid = self._resolve_paid_credits(eff_uid, options, db=db)
        runner = self._prepare_runner(eff_uid, len(prov_list), service_tier, db=db)
        client = http_client or await _get_global_client()
        gen_kwargs = {
            "requested_thinking": requested_thinking, "thinking_policy": thinking_policy,
            "turn_boost": turn_boost, "is_fallback": is_fallback, "include_thoughts": include_thoughts,
            "requested_max_output": requested_max_output, "response_schema": response_schema, "is_json": is_json,
        }

        refreshed_creds: set[int] = set()
        while True:
            wait_sec = 0.0
            refresh_401: Optional[tuple[str, str, Optional[httpx.Response], Optional[str]]] = None
            refresh_retry_after: Optional[float] = None
            refresh_diag = ""
            async with self.scheduler.slot(user_id, self.spec, lane=lane, cred_user_id=eff_uid):
                headers = await build_next_auth_headers(prov_list, runner, eff_uid, client, db)
                if headers is None:
                    continue
                used_token = headers["Authorization"].removeprefix("Bearer ").strip()
                envelope = self._build_envelope(
                    model_spec, payload, chat_id=chat_id, wire_tier=runner.current_wire_tier,
                    enable_paid_credits=enable_paid, gen_config_override=gen_config_override, gen_kwargs=gen_kwargs,
                )
                url = f"{AGY_BASE_URLS[runner.url_idx]}:generateContent"
                try:
                    resp = await _send_json_or_zero_ram(client, url, headers, envelope, timeout)
                except (httpx.TransportError, asyncio.TimeoutError) as exc:
                    action, wait_sec = runner.decide_timeout()
                    if action == "abort":
                        raise
                    log_ca_retry("Call", exc.__class__.__name__, action, wait_sec, AGY_BASE_URLS[runner.url_idx])
                else:
                    if resp.status_code == 200:
                        data = resp.json()
                        api_err = extract_gemini_api_error(data)
                        if api_err:
                            err_code, err_msg, err_raw = api_err
                            if err_code == 400:
                                raise FatalAPIError(f"Erreur 400 Code Assist: {err_raw}")
                            if err_code == 401 and runner.cred_idx not in refreshed_creds:
                                refresh_401 = (used_token, "API 401", None, err_msg)
                                refresh_retry_after = extract_gemini_retry_delay(resp.headers, err_raw)
                                refresh_diag = format_google_diag_headers(resp.headers)
                            else:
                                action, wait_sec = runner.decide_http_error(
                                    err_code, retry_after_sec=extract_gemini_retry_delay(resp.headers, err_raw)
                                )
                                if action == "abort":
                                    raise GeminiNonRetryableAPIError(f"Erreur API ({err_code}): {err_msg}")
                                log_ca_retry("Call", f"API {err_code}", action, wait_sec, AGY_BASE_URLS[runner.url_idx], format_google_diag_headers(resp.headers))
                        else:
                            unwrapped = data.get("response", data) if isinstance(data, dict) else data
                            if isinstance(unwrapped, dict) and not unwrapped.get("candidates"):
                                diag = describe_empty_gemini_response(data, lang=lang)
                                if diag["is_prompt_blocked"]:
                                    raise GeminiPromptBlockedError(diag["reason"], diag["summary"], diag["raw_message"])
                            db.unlock_endpoint_url(eff_uid, runner.url_idx)
                            return unwrapped
                    else:
                        if resp.status_code == 400:
                            raise FatalAPIError(f"Erreur 400 Code Assist: {resp.text}")
                        diag_hdr = format_google_diag_headers(resp.headers)
                        if resp.status_code == 401 and runner.cred_idx not in refreshed_creds:
                            refresh_401 = (used_token, "HTTP 401", resp, None)
                            refresh_retry_after = extract_gemini_retry_delay(resp.headers, resp.text or "")
                            refresh_diag = diag_hdr
                        else:
                            action, wait_sec = runner.decide_http_error(
                                resp.status_code, retry_after_sec=extract_gemini_retry_delay(resp.headers, resp.text or "")
                            )
                            if action == "abort":
                                if diag_hdr:
                                    print(f"[ECHO-CA] Erreur {resp.status_code}{diag_hdr}", flush=True)
                                resp.raise_for_status()
                            log_ca_retry("Call", f"HTTP {resp.status_code}", action, wait_sec, AGY_BASE_URLS[runner.url_idx], diag_hdr)
            if refresh_401 is not None:
                failed_tok, reason, err_resp, err_msg = refresh_401
                if await try_refresh_oauth_401(prov_list, runner, eff_uid, failed_tok, refreshed_creds, "Call", reason, client, db):
                    continue
                action, wait_sec = runner.decide_http_error(401, retry_after_sec=refresh_retry_after)
                if action == "abort":
                    if err_resp is not None:
                        if refresh_diag:
                            print(f"[ECHO-CA] Erreur 401{refresh_diag}", flush=True)
                        err_resp.raise_for_status()
                    raise GeminiNonRetryableAPIError(f"Erreur API (401): {err_msg}")
                log_ca_retry("Call", reason, action, wait_sec, AGY_BASE_URLS[runner.url_idx], refresh_diag)
            if wait_sec > 0.0:
                await asyncio.sleep(wait_sec)

    async def stream(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        providers: Optional[list[dict[str, Any]]] = None, chat_id: Optional[str] = None,
        lane: int = LANE_SUBAGENT, timeout: float = ECHO_LLM_STREAM_TIMEOUT,
        service_tier: Optional[str] = None, options: Optional[dict[str, Any]] = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        requested_thinking: Optional[str] = None, thinking_policy: Optional[str] = None,
        turn_boost: bool = False, is_fallback: bool = False, include_thoughts: Optional[bool] = None,
        requested_max_output: Optional[int] = None, response_schema: Any = None,
        is_json: bool = False, is_committed: Optional[Callable[[], bool]] = None,
        on_retry: Optional[Callable[[], None]] = None, lang: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Diffuse les trames SSE v1internal déballées avec reprise pré-engagement uniquement."""
        _ = lang
        model_spec = self._resolve_model_spec(target_model)
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        db = self._resolve_db(eff_root)
        prov_list = resolve_oauth_providers(db, eff_uid, providers=providers, users_root=eff_root)
        if not prov_list:
            raise RuntimeError("Aucun identifiant OAuth2 Code Assist configuré.")
        enable_paid = self._resolve_paid_credits(eff_uid, options, db=db)
        runner = self._prepare_runner(eff_uid, len(prov_list), service_tier, db=db)
        client = http_client or await _get_global_client()
        gen_kwargs = {
            "requested_thinking": requested_thinking, "thinking_policy": thinking_policy,
            "turn_boost": turn_boost, "is_fallback": is_fallback, "include_thoughts": include_thoughts,
            "requested_max_output": requested_max_output, "response_schema": response_schema, "is_json": is_json,
        }
        has_output, refreshed_creds = False, set()

        while True:
            should_retry, wait_sec = False, 0.0
            refresh_401: Optional[tuple[str, str, Optional[httpx.Response], Optional[str]]] = None
            refresh_retry_after: Optional[float] = None
            refresh_committed, refresh_diag = False, ""
            async with self.scheduler.slot(user_id, self.spec, lane=lane, cred_user_id=eff_uid):
                headers = await build_next_auth_headers(prov_list, runner, eff_uid, client, db)
                if headers is None:
                    continue
                used_token = headers["Authorization"].removeprefix("Bearer ").strip()
                envelope = self._build_envelope(
                    model_spec, payload, chat_id=chat_id, wire_tier=runner.current_wire_tier,
                    enable_paid_credits=enable_paid, gen_config_override=gen_config_override, gen_kwargs=gen_kwargs,
                )
                url = f"{AGY_BASE_URLS[runner.url_idx]}:streamGenerateContent?alt=sse"
                try:
                    async with _open_stream_ctx(client, url, headers, envelope, timeout) as resp:
                        if resp.status_code != 200:
                            body = (await resp.aread()).decode("utf-8", errors="replace")
                            if resp.status_code == 400:
                                raise FatalAPIError(f"Erreur 400 Code Assist: {body}")
                            committed = bool(is_committed()) if callable(is_committed) else has_output
                            diag_hdr = format_google_diag_headers(resp.headers)
                            if resp.status_code == 401 and not committed and runner.cred_idx not in refreshed_creds:
                                refresh_401 = (used_token, "HTTP 401", resp, None)
                                refresh_retry_after = extract_gemini_retry_delay(resp.headers, body)
                                refresh_committed, refresh_diag = committed, diag_hdr
                            else:
                                action, wait_sec = runner.decide_http_error(
                                    resp.status_code,
                                    retry_after_sec=extract_gemini_retry_delay(resp.headers, body),
                                    is_committed=committed,
                                )
                                if action == "abort":
                                    if diag_hdr:
                                        print(f"[ECHO-CA] Erreur {resp.status_code}{diag_hdr}", flush=True)
                                    resp.raise_for_status()
                                log_ca_retry("Stream", f"HTTP {resp.status_code}", action, wait_sec, AGY_BASE_URLS[runner.url_idx], diag_hdr)
                                should_retry = True
                        else:
                            db.unlock_endpoint_url(eff_uid, runner.url_idx)
                            async for event in iter_gemini_sse_events(resp):
                                api_err = extract_gemini_api_error(event)
                                if api_err:
                                    err_code, err_msg, err_raw = api_err
                                    if err_code == 400:
                                        raise FatalAPIError(f"Erreur 400 SSE Code Assist: {err_raw}")
                                    committed = bool(is_committed()) if callable(is_committed) else has_output
                                    if err_code == 401 and not committed and runner.cred_idx not in refreshed_creds:
                                        refresh_401 = (used_token, "SSE 401", None, err_msg)
                                        refresh_retry_after = extract_gemini_retry_delay(resp.headers, err_raw)
                                        refresh_committed, refresh_diag = committed, format_google_diag_headers(resp.headers)
                                        break
                                    action, wait_sec = runner.decide_http_error(
                                        err_code,
                                        retry_after_sec=extract_gemini_retry_delay(resp.headers, err_raw),
                                        is_committed=committed,
                                    )
                                    if action == "abort":
                                        raise GeminiNonRetryableAPIError(f"Erreur SSE ({err_code}): {err_msg}")
                                    log_ca_retry("Stream", f"SSE {err_code}", action, wait_sec, AGY_BASE_URLS[runner.url_idx], format_google_diag_headers(resp.headers))
                                    should_retry = True
                                    break
                                if not has_output and has_irreversible_gemini_output(event):
                                    has_output = True
                                yield event.get("response", event)
                            if not should_retry and refresh_401 is None:
                                return
                except (httpx.TransportError, asyncio.TimeoutError) as exc:
                    committed = bool(is_committed()) if callable(is_committed) else has_output
                    action, wait_sec = runner.decide_timeout(is_committed=committed)
                    if action == "abort":
                        raise
                    log_ca_retry("Stream", exc.__class__.__name__, action, wait_sec, AGY_BASE_URLS[runner.url_idx])
                    should_retry = True
            if refresh_401 is not None:
                failed_tok, reason, err_resp, err_msg = refresh_401
                if await try_refresh_oauth_401(prov_list, runner, eff_uid, failed_tok, refreshed_creds, "Stream", reason, client, db):
                    if callable(on_retry):
                        on_retry()
                    continue
                action, wait_sec = runner.decide_http_error(
                    401, retry_after_sec=refresh_retry_after, is_committed=refresh_committed
                )
                if action == "abort":
                    if err_resp is not None:
                        if refresh_diag:
                            print(f"[ECHO-CA] Erreur {err_resp.status_code}{refresh_diag}", flush=True)
                        err_resp.raise_for_status()
                    raise GeminiNonRetryableAPIError(f"Erreur SSE (401): {err_msg}")
                log_ca_retry("Stream", reason, action, wait_sec, AGY_BASE_URLS[runner.url_idx], refresh_diag)
                should_retry = True
            if should_retry:
                if wait_sec > 0.0:
                    await asyncio.sleep(wait_sec)
                if callable(on_retry):
                    on_retry()
                continue
            return

    async def transcribe_stt(
        self, audio_bytes: bytes, mime_type: str, prompt: str, user_id: str,
        *, target_model: str = MODEL_HERMES, providers: Optional[list[dict[str, Any]]] = None,
        chat_id: Optional[str] = None, lang: Optional[str] = None, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> str:
        """Transcrit un flux audio via MODEL_HERMES (Zéro-RAM, thinking minimal)."""
        marker = register_memory_stream(audio_bytes)
        try:
            payload = {"contents": [{"role": "user", "parts": [{"inlineData": {"mimeType": mime_type, "data": marker}}, {"text": prompt}]}]}
            data = await self.call(
                target_model, payload, user_id, providers=providers, chat_id=chat_id,
                lane=LANE_INTERACTIVE, requested_thinking="minimal", lang=lang, users_root=users_root,
                cred_user_id=cred_user_id, cred_users_root=cred_users_root,
            )
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        finally:
            release_memory_stream(marker)

    async def get_quota_snapshot(
        self, user_id: str, *, providers: Optional[list[dict[str, Any]]] = None,
        force_refresh: bool = False, http_client: Optional[httpx.AsyncClient] = None,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Retourne l'instantané quota windows_5h_weekly (mis en cache dans engine_kv)."""
        eff_uid = cred_user_id or user_id
        eff_root = cred_users_root if cred_users_root is not None else users_root
        return await fetch_quota_snapshot(
            self._resolve_db(eff_root), eff_uid, (providers[0] if providers else None),
            force_refresh=force_refresh, client=http_client,
        )

    async def validate_credentials(
        self, credentials: dict[str, Any], *, http_client: Optional[httpx.AsyncClient] = None
    ) -> tuple[bool, str]:
        return await validate_oauth_credentials(credentials, client=http_client)

    def has_active_credentials(self, user_id: str, users_root: Optional[str] = None) -> bool:
        return bool(self._resolve_providers(user_id, None, users_root=users_root))

    def get_auth_status(self, user_id: str, users_root: Optional[str] = None) -> dict[str, Any]:
        return build_codeassist_auth_status(self._resolve_db(users_root), user_id, users_root=users_root)

    async def save_credentials(
        self, user_id: str, credentials: dict[str, Any], *, validate: bool = True,
        enabled: bool = True, users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        creds = credentials if isinstance(credentials, dict) else {}
        if validate and (creds.get("refresh_token") or creds.get("token") or creds.get("access_token")):
            ok, reason = await self.validate_credentials(creds)
            if not ok:
                raise ValueError(reason or "Identifiants OAuth2 invalides.")
        return save_codeassist_credentials_sync(self._resolve_db(users_root), user_id, creds, enabled=enabled, users_root=users_root)

    async def delete_credentials(self, user_id: str, *, field_key: Optional[str] = None, users_root: Optional[str] = None) -> dict[str, Any]:
        _ = field_key
        return await delete_codeassist_credentials(self._resolve_db(users_root), user_id, users_root=users_root)

    async def start_auth_flow(self, user_id: str, *, public_host: str = "", users_root: Optional[str] = None) -> dict[str, Any]:
        return await start_codeassist_oauth_flow(self._resolve_db(users_root), user_id, public_host=public_host, users_root=users_root)

    async def cancel_auth_flow(self, user_id: str) -> dict[str, Any]:
        return await cancel_codeassist_oauth_flow(user_id)

    def get_cached_quota_snapshot(self, user_id: str, users_root: Optional[str] = None) -> Optional[dict[str, Any]]:
        return get_quota_cache(self._resolve_db(users_root), user_id)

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
