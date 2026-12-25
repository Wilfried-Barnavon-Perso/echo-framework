# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO OpenAI Compatible Driver
author: Wilfried BARNAVON
version: 6.65.3.2
description: Adaptateur autonome pour API compatible OpenAI (/chat/completions SSE, médias optionnels, PAYG usage_ledger).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.3.2: Passage de sent_reasoning à degrade_reasoning_meta() pour isoler le rejet de 'none'.
# 6.65.3.1: Surcharge format_response_schema() vers format_openai_response_schema().
# 6.64.0.1: Enrichissement models.dev dans build_dynamic_model_spec(), output_detected_is_authoritative=False et requested_max_output.
# 6.63.1.1: Revalidation SSRF runtime async dans discover_models/_prepare_request/validate/save et passage engine_id=self.spec.engine_id.
# 6.62.5.1: discover_models(role) retourne des entrées ModelSpec complètes.

import asyncio
import dataclasses
from typing import Any, AsyncIterator, Callable, Optional

import httpx
import orjson

from echo_constants import build_httpx_timeout
from echo_http import FatalAPIError, _get_global_client

from ..base import BaseEngine, mask_secret
from ..engine_db import EngineDbStore
from ..runtime import EngineResilienceRunner
from ..specs import (
    ConcurrencySpec,
    EngineSpec,
    LANE_SUBAGENT,
    ModelSpec,
    ROLE_CHAT,
    ROLE_DISTILL,
    ROLE_IMAGE_GEN,
    UsageReport,
)
from .auth import (
    async_validate_openai_base_url, build_openai_endpoint, build_openai_headers, get_cached_model_meta, has_crlf,
    probe_openai_models, resolve_openai_credentials, save_model_meta,
)
from .codec import OpenAIStreamParser, degrade_reasoning_meta, echo_payload_to_openai_body, format_openai_response_schema, openai_response_to_echo
from .constants import DEFAULT_CONTEXT_WINDOW, DEFAULT_MAX_INFLIGHT, ENGINE_SPEC, MAX_INFLIGHT_CAP, OPENAI_DEFAULT_TIMEOUT_SEC
from .media import openai_generate_image, openai_list_tts_voices, openai_synthesize_tts, openai_transcribe_stt


def _parse_positive_int(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(str(raw).strip()) if isinstance(raw, str) else int(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def _is_reasoning_error(status_code: int, err_text: str) -> bool:
    low = (err_text or "").lower()
    return status_code == 400 and ("reasoning" in low or "reasoning_effort" in low)


class OpenAICompatEngine(BaseEngine):
    """Moteur distant compatible OpenAI (Chat Completions SSE + médias optionnels + PAYG)."""

    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    def _resolve_db(self, users_root: Optional[str] = None) -> EngineDbStore:
        return EngineDbStore(self.spec, users_root=users_root) if users_root else self.db

    def _resolve_model_spec(self, target_model: str, role: str = ROLE_CHAT) -> ModelSpec:
        tid = str(target_model or "").strip()
        if tid in self.spec.models:
            return self.spec.models[tid]
        return self.build_dynamic_model_spec(tid, role)

    def build_dynamic_model_spec(self, tech_model_id: str, role: str) -> ModelSpec:
        base_spec = super().build_dynamic_model_spec(tech_model_id, role)
        if role in (ROLE_CHAT, ROLE_DISTILL) and base_spec.id not in self.spec.models:
            try:
                from echo_pricing import (
                    resolve_model_context_window, resolve_model_max_output_tokens, resolve_model_pricing,
                )
                ctx = resolve_model_context_window(base_spec.id)
                out = resolve_model_max_output_tokens(base_spec.id)
                pricing = resolve_model_pricing(self.spec.engine_id, base_spec.id)
                upd: dict[str, Any] = {}
                if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
                    upd["max_input_tokens"] = ctx
                if base_spec.max_output_tokens is None and isinstance(out, int) and not isinstance(out, bool) and out > 0:
                    upd["max_output_tokens"] = out
                if pricing is not None:
                    upd["pricing"] = pricing
                if upd:
                    base_spec = dataclasses.replace(base_spec, **upd)
            except Exception:
                pass
        return base_spec

    async def discover_models(
        self, user_id: str, *, role: Optional[str] = None, users_root: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Découvre les modèles disponibles via GET /models pour l'endpoint configuré."""
        base_url, api_key = resolve_openai_credentials(user_id, users_root=users_root, engine_id=self.spec.engine_id)
        if not base_url:
            return []
        ok_url, _, norm_url = await async_validate_openai_base_url(base_url, resolve_dns=True)
        if not ok_url:
            return []
        ok, _, ids = await probe_openai_models(norm_url, api_key)
        if not ok:
            return []
        clean_role = str(role or "").strip()
        if clean_role:
            return [self.build_dynamic_model_spec(mid, clean_role).to_public_dict() for mid in ids]
        roles = sorted(self.spec.roles)
        return [{"id": mid, "label": mid, "roles": list(roles)} for mid in ids]

    @staticmethod
    def _resolve_concurrency_override(options: Optional[dict[str, Any]]) -> ConcurrencySpec:
        raw = options.get("max_inflight") if isinstance(options, dict) else None
        parsed = _parse_positive_int(raw)
        if parsed is None:
            return ConcurrencySpec(mode="parallel", max_inflight=DEFAULT_MAX_INFLIGHT, min_spacing_ms=0)
        if parsed <= 1:
            return ConcurrencySpec(mode="serial_pipe", max_inflight=1, min_spacing_ms=0)
        return ConcurrencySpec(mode="parallel", max_inflight=min(parsed, MAX_INFLIGHT_CAP), min_spacing_ms=0)

    def has_active_credentials(self, user_id: str, users_root: Optional[str] = None) -> bool:
        base_url, _ = resolve_openai_credentials(user_id, users_root=users_root, engine_id=self.spec.engine_id)
        return bool(base_url)

    def get_auth_status(self, user_id: str, users_root: Optional[str] = None) -> dict[str, Any]:
        base_url, api_key = resolve_openai_credentials(user_id, users_root=users_root, engine_id=self.spec.engine_id)
        url_cfg, key_cfg = bool(base_url), bool(api_key)
        key_masked = mask_secret(api_key) if key_cfg else ""
        return {
            "configured": url_cfg,
            "auth_required": True,
            "auth_mode": self.spec.auth_schema.mode if self.spec.auth_schema else "endpoint_bearer",
            "fields": {
                "base_url": {"configured": url_cfg, "masked": base_url},
                "api_key": {"configured": key_cfg, "masked": key_masked},
            },
            "base_url_configured": url_cfg,
            "base_url_masked": base_url,
            "api_key_configured": key_cfg,
            "api_key_masked": key_masked,
        }

    async def validate_credentials(self, credentials: dict[str, Any]) -> tuple[bool, str]:
        creds = credentials if isinstance(credentials, dict) else {}
        base_url = str(creds.get("base_url") or "").strip()
        api_key = str(creds.get("api_key") or "").strip()
        if api_key and has_crlf(api_key):
            return False, "Clé API invalide (caractères de contrôle interdits)."
        if not base_url:
            return False, "URL de base de l'API OpenAI compatible requise."
        ok, reason, norm_url = await async_validate_openai_base_url(base_url)
        if not ok:
            return False, reason
        probe_ok, probe_reason, _ = await probe_openai_models(norm_url, api_key)
        return probe_ok, probe_reason

    async def save_credentials(
        self, user_id: str, credentials: dict[str, Any], *,
        validate: bool = True, enabled: bool = True, users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        from echo_state_manager import EchoStateManager

        sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
        existing_rec = sm.get_engine_credentials(self.spec.engine_id)
        merged = dict(existing_rec["credentials"]) if (existing_rec and isinstance(existing_rec.get("credentials"), dict)) else {}
        for k, v in (credentials or {}).items():
            if v is None:
                continue
            clean_v = str(v).strip()
            if clean_v == "":
                merged.pop(k, None)
            else:
                merged[k] = clean_v

        if not merged:
            sm.delete_engine_credentials(self.spec.engine_id, purge_user_engine_db=False)
            return self.get_auth_status(user_id, users_root=users_root)

        if validate:
            api_key = str(merged.get("api_key") or "").strip()
            if api_key and has_crlf(api_key):
                raise ValueError("Clé API invalide (caractères de contrôle interdits).")
            base_url = str(merged.get("base_url") or "").strip()
            if base_url:
                ok, reason, norm_url = await async_validate_openai_base_url(base_url)
                if not ok:
                    raise ValueError(reason or "URL OpenAI compatible invalide.")
                probe_ok, probe_reason, _ = await probe_openai_models(norm_url, api_key)
                if not probe_ok:
                    raise ValueError(probe_reason or "Connexion à l'API compatible OpenAI impossible.")
                merged["base_url"] = norm_url

        mode = self.spec.auth_schema.mode if self.spec.auth_schema else "endpoint_bearer"
        sm.save_engine_credentials(self.spec.engine_id, mode, merged, enabled=enabled)
        return self.get_auth_status(user_id, users_root=users_root)

    def resolve_effective_model_spec(
        self, user_id: str, model_spec: ModelSpec,
        options: Optional[dict[str, Any]] = None, *,
        users_root: Optional[str] = None, detected_is_authoritative: Optional[bool] = None,
        output_detected_is_authoritative: Optional[bool] = None,
    ) -> ModelSpec:
        opts = options if isinstance(options, dict) else {}
        _ = (opts.get("_cred_user_id"), opts.get("_cred_users_root"))
        model_tag = str(model_spec.id or "").strip()

        detected_ctx: Optional[int] = None
        detected_out: Optional[int] = None
        if model_tag and model_tag not in self.spec.models:
            try:
                from echo_pricing import resolve_model_context_window, resolve_model_max_output_tokens

                detected_ctx = resolve_model_context_window(model_tag)
                detected_out = resolve_model_max_output_tokens(model_tag)
            except Exception:
                detected_ctx, detected_out = None, None

        if isinstance(detected_ctx, int) and not isinstance(detected_ctx, bool) and detected_ctx > 0:
            base_spec = dataclasses.replace(model_spec, max_input_tokens=detected_ctx)
            is_auth = True if detected_is_authoritative is None else bool(detected_is_authoritative)
        else:
            base_spec = dataclasses.replace(model_spec, max_input_tokens=model_spec.max_input_tokens or DEFAULT_CONTEXT_WINDOW)
            is_auth = False if detected_is_authoritative is None else bool(detected_is_authoritative)

        if base_spec.max_output_tokens is None and isinstance(detected_out, int) and not isinstance(detected_out, bool) and detected_out > 0:
            base_spec = dataclasses.replace(base_spec, max_output_tokens=detected_out)

        out_auth = False if output_detected_is_authoritative is None else bool(output_detected_is_authoritative)
        return super().resolve_effective_model_spec(
            user_id, base_spec, options=options, users_root=users_root,
            detected_is_authoritative=is_auth, output_detected_is_authoritative=out_auth,
        )

    def _record_usage_if_present(
        self, user_id: str, model_tag: str,
        usage: Optional[UsageReport], *,
        users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
    ) -> None:
        if usage is None:
            return
        pricing: Any = None
        try:
            from echo_pricing import resolve_model_pricing

            pricing = resolve_model_pricing(self.spec.engine_id, model_tag)
        except Exception:
            pricing = None
        self._resolve_db(users_root).record_usage(user_id, model_tag, usage, pricing)
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        if (eff_cred_uid, eff_cred_root) != (user_id, users_root):
            self._resolve_db(eff_cred_root).record_usage(eff_cred_uid, model_tag, usage, pricing)

    async def _prepare_request(
        self, target_model: str, user_id: str,
        options: Optional[dict[str, Any]], users_root: Optional[str], *,
        role: str = ROLE_CHAT, cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> tuple[ModelSpec, str, str, str, ConcurrencySpec, EngineDbStore, str, dict[str, Any]]:
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        model_spec = self._resolve_model_spec(target_model, role=role)
        base_url, api_key = resolve_openai_credentials(eff_cred_uid, users_root=eff_cred_root, engine_id=self.spec.engine_id)
        if not base_url:
            raise FatalAPIError("URL de base de l'API OpenAI compatible non configurée.")
        ok_url, reason, norm_url = await async_validate_openai_base_url(base_url, resolve_dns=True)
        if not ok_url:
            raise ValueError(reason or "URL de base OpenAI compatible invalide.")
        model_tag = str(model_spec.id or "").strip()
        if not model_tag or model_tag in self.spec.models:
            raise FatalAPIError("Aucun identifiant modèle compatible OpenAI valide fourni.")
        conc = self._resolve_concurrency_override(options)
        db = self._resolve_db(eff_cred_root)
        model_meta = get_cached_model_meta(db, eff_cred_uid, model_tag, allow_stale=True) or {}
        return model_spec, norm_url, api_key, model_tag, conc, db, eff_cred_uid, model_meta

    async def call(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        options: Optional[dict[str, Any]] = None, requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None, turn_boost: bool = False,
        is_fallback: bool = False, is_json: bool = False,
        requested_max_output: Optional[int] = None,
        response_schema: Any = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT, timeout: float = OPENAI_DEFAULT_TIMEOUT_SEC,
        users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
        role: Optional[str] = None,
        on_retry: Optional[Callable[[int, float, str], Any]] = None, **kwargs: Any,
    ) -> dict[str, Any]:
        _ = kwargs
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        if role == ROLE_IMAGE_GEN or target_model == "openai-image_gen":
            base_url, api_key, model_tag, conc = self._resolve_media_ctx(eff_cred_uid, target_model, options, eff_cred_root)
            async with self.scheduler.slot(user_id, self.spec, lane=lane, concurrency_override=conc, cred_user_id=eff_cred_uid):
                return await openai_generate_image(
                    base_url, api_key, model_tag, payload, gen_config_override=gen_config_override,
                    timeout=max(float(timeout), OPENAI_DEFAULT_TIMEOUT_SEC),
                )

        model_spec, base_url, api_key, model_tag, conc, db, meta_uid, model_meta = await self._prepare_request(
            target_model, user_id, options, users_root,
            role=role or ROLE_CHAT, cred_user_id=eff_cred_uid, cred_users_root=eff_cred_root,
        )
        codec_kw = dict(
            requested_max_output=requested_max_output,
            requested_thinking=requested_thinking, thinking_policy=thinking_policy, turn_boost=turn_boost,
            is_fallback=is_fallback, is_json=is_json, response_schema=response_schema,
            gen_config_override=gen_config_override, stream=False,
        )
        body, sent_reasoning = echo_payload_to_openai_body(model_tag, payload, model_spec, model_meta=model_meta, **codec_kw)
        url = build_openai_endpoint(base_url, "/chat/completions")
        headers = build_openai_headers(api_key)
        runner = EngineResilienceRunner(self.spec.resilience)
        req_timeout = build_httpx_timeout(max(float(timeout), OPENAI_DEFAULT_TIMEOUT_SEC))
        client = await _get_global_client()
        reasoning_degraded_once = False

        while True:
            try:
                async with self.scheduler.slot(user_id, self.spec, lane=lane, concurrency_override=conc, cred_user_id=meta_uid):
                    resp = await client.post(
                        url, content=orjson.dumps(body), headers=headers,
                        follow_redirects=False, timeout=req_timeout,
                    )
            except httpx.TimeoutException as exc:
                action, wait_sec = runner.decide_timeout()
                if action != "retry_sleep":
                    raise RuntimeError(f"Timeout OpenAI compatible ({model_tag}) : {exc}") from exc
                if on_retry:
                    on_retry(runner.attempt, wait_sec, "timeout")
                await asyncio.sleep(wait_sec)
                continue

            if resp.status_code == 200:
                echo_resp, usage = openai_response_to_echo(orjson.loads(resp.content))
                self._record_usage_if_present(
                    user_id, model_tag, usage,
                    users_root=users_root, cred_user_id=eff_cred_uid, cred_users_root=eff_cred_root,
                )
                return echo_resp

            err_text, status_err = resp.text or "", resp.status_code
            if _is_reasoning_error(status_err, err_text) and sent_reasoning is not None and not reasoning_degraded_once:
                new_meta, degraded = degrade_reasoning_meta(model_meta, sent_reasoning)
                if degraded:
                    reasoning_degraded_once, model_meta = True, new_meta
                    save_model_meta(db, meta_uid, model_tag, model_meta)
                    body, sent_reasoning = echo_payload_to_openai_body(
                        model_tag, payload, model_spec, model_meta=model_meta, **codec_kw
                    )
                    continue

            if status_err == 400:
                raise FatalAPIError(f"OpenAI compatible HTTP 400 ({model_tag}) : {err_text[:400]}")

            action, wait_sec = runner.decide_http_error(status_err)
            if action != "retry_sleep":
                raise RuntimeError(f"OpenAI compatible HTTP {status_err} ({model_tag}) : {err_text[:400]}")
            if on_retry:
                on_retry(runner.attempt, wait_sec, f"http_{status_err}")
            await asyncio.sleep(wait_sec)

    async def stream(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        options: Optional[dict[str, Any]] = None, requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None, turn_boost: bool = False,
        is_fallback: bool = False, is_json: bool = False,
        requested_max_output: Optional[int] = None,
        response_schema: Any = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT, timeout: float = OPENAI_DEFAULT_TIMEOUT_SEC,
        users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
        role: Optional[str] = None,
        on_retry: Optional[Callable[[int, float, str], Any]] = None, **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        _ = kwargs
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        model_spec, base_url, api_key, model_tag, conc, db, meta_uid, model_meta = await self._prepare_request(
            target_model, user_id, options, users_root,
            role=role or ROLE_CHAT, cred_user_id=eff_cred_uid, cred_users_root=eff_cred_root,
        )
        codec_kw = dict(
            requested_max_output=requested_max_output,
            requested_thinking=requested_thinking, thinking_policy=thinking_policy, turn_boost=turn_boost,
            is_fallback=is_fallback, is_json=is_json, response_schema=response_schema,
            gen_config_override=gen_config_override, stream=True,
        )
        body, sent_reasoning = echo_payload_to_openai_body(model_tag, payload, model_spec, model_meta=model_meta, **codec_kw)
        url = build_openai_endpoint(base_url, "/chat/completions")
        headers = build_openai_headers(api_key)
        runner = EngineResilienceRunner(self.spec.resilience)
        req_timeout = build_httpx_timeout(max(float(timeout), OPENAI_DEFAULT_TIMEOUT_SEC))
        client = await _get_global_client()
        reasoning_degraded_once = False
        is_committed = False
        last_usage: Optional[UsageReport] = None

        try:
            while True:
                retry_wait: Optional[float] = None
                retry_reason = ""
                rebuilt_for_reasoning = False
                try:
                    async with self.scheduler.slot(user_id, self.spec, lane=lane, concurrency_override=conc, cred_user_id=meta_uid):
                        async with client.stream(
                            "POST", url, content=orjson.dumps(body), headers=headers,
                            follow_redirects=False, timeout=req_timeout,
                        ) as resp:
                            if resp.status_code != 200:
                                err_text = (await resp.aread()).decode("utf-8", errors="replace")
                                if (
                                    not is_committed
                                    and _is_reasoning_error(resp.status_code, err_text)
                                    and sent_reasoning is not None
                                    and not reasoning_degraded_once
                                ):
                                    new_meta, degraded = degrade_reasoning_meta(model_meta, sent_reasoning)
                                    if degraded:
                                        reasoning_degraded_once, model_meta = True, new_meta
                                        save_model_meta(db, meta_uid, model_tag, model_meta)
                                        body, sent_reasoning = echo_payload_to_openai_body(
                                            model_tag, payload, model_spec, model_meta=model_meta, **codec_kw
                                        )
                                        rebuilt_for_reasoning = True
                                elif resp.status_code == 400:
                                    raise FatalAPIError(f"OpenAI compatible HTTP 400 ({model_tag}) : {err_text[:400]}")
                                else:
                                    action, wait_sec = runner.decide_http_error(resp.status_code, is_committed=is_committed)
                                    if action != "retry_sleep":
                                        raise RuntimeError(
                                            f"OpenAI compatible HTTP {resp.status_code} ({model_tag}) : {err_text[:400]}"
                                        )
                                    retry_wait, retry_reason = wait_sec, f"http_{resp.status_code}"
                            else:
                                parser = OpenAIStreamParser()
                                async for line in resp.aiter_lines():
                                    parsed = parser.feed_line(line)
                                    if parsed is None:
                                        continue
                                    chunk, usage = parsed
                                    if usage is not None:
                                        last_usage = usage
                                    is_committed = True
                                    yield chunk
                                trailing = parser.feed_line("data: [DONE]")
                                if trailing is not None:
                                    chunk, usage = trailing
                                    if usage is not None:
                                        last_usage = usage
                                    is_committed = True
                                    yield chunk
                                return
                except httpx.TimeoutException as exc:
                    action, wait_sec = runner.decide_timeout(is_committed=is_committed)
                    if action != "retry_sleep":
                        raise RuntimeError(f"Timeout OpenAI compatible ({model_tag}) : {exc}") from exc
                    retry_wait, retry_reason = wait_sec, "timeout"

                if rebuilt_for_reasoning:
                    continue
                if retry_wait is not None:
                    if on_retry:
                        on_retry(runner.attempt, retry_wait, retry_reason)
                    await asyncio.sleep(retry_wait)
                    continue
                return
        finally:
            self._record_usage_if_present(
                user_id, model_tag, last_usage,
                users_root=users_root, cred_user_id=eff_cred_uid, cred_users_root=eff_cred_root,
            )

    def _resolve_media_ctx(
        self, cred_user_id: str, model_key: str, options: Optional[dict[str, Any]], cred_users_root: Optional[str]
    ) -> tuple[str, str, str, ConcurrencySpec]:
        opts = options if isinstance(options, dict) else {}
        base_url, api_key = resolve_openai_credentials(cred_user_id, users_root=cred_users_root, engine_id=self.spec.engine_id)
        if not base_url:
            raise FatalAPIError("URL de base de l'API OpenAI compatible non configurée.")
        model_tag = str(model_key or "").strip()
        if not model_tag or model_tag in self.spec.models:
            raise FatalAPIError("Aucun identifiant modèle média compatible OpenAI valide fourni.")
        return base_url, api_key, model_tag, self._resolve_concurrency_override(opts)

    async def transcribe_stt(
        self, audio_bytes: bytes, mime_type: str, prompt: str, user_id: str, *, target_model: str = "",
        options: Optional[dict[str, Any]] = None, timeout: float = 60.0, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> str:
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        base_url, api_key, model_tag, conc = self._resolve_media_ctx(eff_cred_uid, target_model, options, eff_cred_root)
        async with self.scheduler.slot(user_id, self.spec, lane=LANE_SUBAGENT, concurrency_override=conc, cred_user_id=eff_cred_uid):
            return await openai_transcribe_stt(base_url, api_key, model_tag, audio_bytes, mime_type, prompt, timeout=timeout)

    async def synthesize_tts(
        self, text: str, *, user_id: str = "", voice: Optional[str] = None, speed: float = 1.0,
        pitch: Optional[str] = None, model_id: str = "", options: Optional[dict[str, Any]] = None,
        timeout: float = 120.0, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> AsyncIterator[bytes]:
        _ = pitch
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        base_url, api_key, model_tag, conc = self._resolve_media_ctx(eff_cred_uid, model_id, options, eff_cred_root)
        async with self.scheduler.slot(user_id, self.spec, lane=LANE_SUBAGENT, concurrency_override=conc, cred_user_id=eff_cred_uid):
            async for chunk in openai_synthesize_tts(base_url, api_key, model_tag, text, voice=voice, speed=speed, timeout=timeout):
                yield chunk

    async def list_tts_voices(
        self, *, user_id: str = "", model_id: str = "",
        options: Optional[dict[str, Any]] = None, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> list[dict[str, str]]:
        _ = (user_id, model_id, options, users_root, cred_user_id, cred_users_root)
        return openai_list_tts_voices()

    async def get_quota_snapshot(self, user_id: str, *, users_root: Optional[str] = None) -> dict[str, Any]:
        """Retourne le résumé cumulé usage_ledger (jetons et coût estimé en USD)."""
        by_model = self._resolve_db(users_root).get_usage_summary(user_id)
        totals = {"input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0, "requests_count": 0}
        for row in by_model.values():
            totals["input_tokens"] += int(row.get("input_tokens") or 0)
            totals["cached_tokens"] += int(row.get("cached_tokens") or 0)
            totals["output_tokens"] += int(row.get("output_tokens") or 0)
            totals["estimated_cost_usd"] += float(row.get("estimated_cost_usd") or 0.0)
            totals["requests_count"] += int(row.get("requests_count") or 0)
        return {"mode": "usage_ledger", "totals": totals, "by_model": by_model}

    def format_response_schema(self, schema: Any) -> Any:
        return format_openai_response_schema(schema)
