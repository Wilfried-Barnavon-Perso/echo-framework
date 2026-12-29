# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Ollama Client Driver
author: Wilfried BARNAVON
version: 6.69.16.1
description: Adaptateur autonome pour serveur Ollama distant (/api/chat NDJSON, validation SSRF, cache /api/show, médias optionnels).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.16.1: Réutilisation SSOT de parse_positive_int() et BaseEngine._resolve_db() (suppression des helpers locaux).
# 6.69.15.1: Application de apply_ollama_thinking_meta() (découverte/résolution) et paramètre resolved_model_spec sur call()/stream().
# 6.64.0.1: Plafonnement de max_output_tokens par cached_ctx et propagation de requested_max_output.
# 6.63.1.1: Revalidation SSRF runtime async dans discover_models/_prepare_request/validate/save et passage engine_id=self.spec.engine_id.
# 6.62.5.1: discover_models(role) retourne des entrées ModelSpec complètes.

import asyncio
import dataclasses
from typing import Any, AsyncIterator, Callable, Optional

import httpx
import orjson

from echo_constants import build_httpx_timeout
from echo_http import FatalAPIError, _get_global_client

from ..base import BaseEngine, mask_secret, parse_positive_int
from ..engine_db import EngineDbStore
from ..runtime import EngineResilienceRunner
from ..specs import (
    CONTEXT_WINDOW_MIN_TOKENS,
    CONTEXT_WINDOW_OPTION_KEY,
    ConcurrencySpec,
    EngineSpec,
    LANE_SUBAGENT,
    ModelSpec,
    ROLE_CHAT,
    ROLE_IMAGE_GEN,
)
from .auth import (
    async_validate_ollama_base_url,
    build_ollama_headers,
    fetch_and_cache_model_meta,
    get_cached_model_meta,
    has_crlf,
    probe_ollama_tags,
    resolve_ollama_credentials,
    save_model_meta,
)
from .codec import (
    apply_ollama_thinking_meta,
    degrade_think_meta,
    echo_payload_to_ollama_body,
    ollama_response_to_echo,
    parse_ollama_ndjson_line,
)
from .constants import (
    DEFAULT_KEEP_ALIVE,
    DEFAULT_NUM_CTX,
    ENGINE_SPEC,
    MAX_INFLIGHT_CAP,
    OLLAMA_COLD_START_TIMEOUT_SEC,
)
from .media import (
    ollama_generate_image,
    ollama_list_tts_voices,
    ollama_synthesize_tts,
    ollama_transcribe_stt,
)


def _is_think_error(status_code: int, err_text: str) -> bool:
    return status_code == 400 and "think" in (err_text or "").lower()


class OllamaClientEngine(BaseEngine):
    """Moteur distant Ollama (HTTP/JSON + streaming NDJSON) avec ordonnanceur dynamique."""

    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)

    def _resolve_model_spec(self, target_model: str, role: str = ROLE_CHAT) -> ModelSpec:
        tid = str(target_model or "").strip()
        if tid in self.spec.models:
            return self.spec.models[tid]
        return self.build_dynamic_model_spec(tid, role)

    async def discover_models(
        self,
        user_id: str,
        *,
        role: Optional[str] = None,
        users_root: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Découvre les tags disponibles via GET /api/tags pour l'endpoint configuré."""
        base_url, api_key = resolve_ollama_credentials(user_id, users_root=users_root, engine_id=self.spec.engine_id)
        if not base_url:
            return []
        ok_url, _, norm_url = await async_validate_ollama_base_url(base_url, resolve_dns=True)
        if not ok_url:
            return []
        ok, _, tags = await probe_ollama_tags(norm_url, api_key)
        if not ok:
            return []
        clean_role = str(role or "").strip()
        if clean_role:
            db = self._resolve_db(users_root)
            return [
                apply_ollama_thinking_meta(
                    self.build_dynamic_model_spec(t, clean_role),
                    get_cached_model_meta(db, user_id, t, allow_stale=True),
                ).to_public_dict()
                for t in tags
            ]
        roles = sorted(self.spec.roles)
        return [{"id": t, "label": t, "roles": list(roles)} for t in tags]

    @staticmethod
    def _resolve_concurrency_override(options: Optional[dict[str, Any]]) -> ConcurrencySpec:
        raw = options.get("max_inflight") if isinstance(options, dict) else None
        parsed = parse_positive_int(raw)
        if parsed is None or parsed <= 1:
            return ConcurrencySpec(mode="serial_pipe", max_inflight=1, min_spacing_ms=0)
        return ConcurrencySpec(mode="parallel", max_inflight=min(parsed, MAX_INFLIGHT_CAP), min_spacing_ms=0)

    def has_active_credentials(self, user_id: str, users_root: Optional[str] = None) -> bool:
        base_url, _ = resolve_ollama_credentials(user_id, users_root=users_root, engine_id=self.spec.engine_id)
        return bool(base_url)

    def get_auth_status(self, user_id: str, users_root: Optional[str] = None) -> dict[str, Any]:
        base_url, api_key = resolve_ollama_credentials(user_id, users_root=users_root, engine_id=self.spec.engine_id)
        url_cfg = bool(base_url)
        key_cfg = bool(api_key)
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
            return False, "URL du serveur Ollama requise."
        ok, reason, norm_url = await async_validate_ollama_base_url(base_url)
        if not ok:
            return False, reason
        probe_ok, probe_reason, _ = await probe_ollama_tags(norm_url, api_key)
        return probe_ok, probe_reason

    async def save_credentials(
        self,
        user_id: str,
        credentials: dict[str, Any],
        *,
        validate: bool = True,
        enabled: bool = True,
        users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        from echo_state_manager import EchoStateManager

        sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
        existing_rec = sm.get_engine_credentials(self.spec.engine_id)
        merged = dict(existing_rec["credentials"]) if (existing_rec and isinstance(existing_rec.get("credentials"), dict)) else {}
        incoming_clean = {k: str(v).strip() for k, v in (credentials or {}).items() if v is not None}

        for k, v in incoming_clean.items():
            if v == "":
                merged.pop(k, None)
            else:
                merged[k] = v

        if not merged:
            sm.delete_engine_credentials(self.spec.engine_id, purge_user_engine_db=False)
            return self.get_auth_status(user_id, users_root=users_root)

        if validate:
            api_key = str(merged.get("api_key") or "").strip()
            if api_key and has_crlf(api_key):
                raise ValueError("Clé API invalide (caractères de contrôle interdits).")
            base_url = str(merged.get("base_url") or "").strip()
            if base_url:
                ok, reason, norm_url = await async_validate_ollama_base_url(base_url)
                if not ok:
                    raise ValueError(reason or "URL Ollama invalide.")
                probe_ok, probe_reason, _ = await probe_ollama_tags(norm_url, api_key)
                if not probe_ok:
                    raise ValueError(probe_reason or "Connexion au serveur Ollama impossible.")
                merged["base_url"] = norm_url

        mode = self.spec.auth_schema.mode if self.spec.auth_schema else "endpoint_bearer"
        sm.save_engine_credentials(self.spec.engine_id, mode, merged, enabled=enabled)
        return self.get_auth_status(user_id, users_root=users_root)

    def resolve_effective_model_spec(
        self,
        user_id: str,
        model_spec: ModelSpec,
        options: Optional[dict[str, Any]] = None,
        *,
        users_root: Optional[str] = None,
        detected_is_authoritative: Optional[bool] = None,
    ) -> ModelSpec:
        opts = options if isinstance(options, dict) else {}
        eff_cred_uid = str(opts.get("_cred_user_id") or user_id)
        eff_cred_root = opts.get("_cred_users_root") if "_cred_users_root" in opts else users_root
        tag = str(model_spec.id or "").strip()

        cached_ctx, meta = 0, None
        if tag and tag not in self.spec.models:
            meta = get_cached_model_meta(self._resolve_db(eff_cred_root), eff_cred_uid, tag, allow_stale=True)
            if isinstance(meta, dict) and isinstance(meta.get("context_length"), int):
                cached_ctx = max(0, meta["context_length"])

        base_spec = dataclasses.replace(model_spec, max_input_tokens=cached_ctx) if cached_ctx > 0 else model_spec
        base_spec = apply_ollama_thinking_meta(base_spec, meta)
        is_auth = (cached_ctx > 0) if detected_is_authoritative is None else bool(detected_is_authoritative)

        resolved = super().resolve_effective_model_spec(
            user_id,
            base_spec,
            options=options,
            users_root=users_root,
            detected_is_authoritative=is_auth,
        )
        if cached_ctx > 0 and isinstance(resolved.max_output_tokens, int) and resolved.max_output_tokens > cached_ctx:
            resolved = dataclasses.replace(resolved, max_output_tokens=cached_ctx)
        return resolved

    @staticmethod
    def _effective_num_ctx_for_request(
        model_spec: ModelSpec,
        options: Optional[dict[str, Any]],
        model_meta: Optional[dict[str, Any]],
    ) -> Optional[int]:
        # N'envoie options.num_ctx que sur plafond utilisateur explicite ou admin < DEFAULT_NUM_CTX.
        cached_ctx = 0
        if isinstance(model_meta, dict) and isinstance(model_meta.get("context_length"), int):
            cached_ctx = max(0, model_meta["context_length"])
        req = parse_positive_int(options.get(CONTEXT_WINDOW_OPTION_KEY) if isinstance(options, dict) else None)
        if req is not None:
            clamped = max(CONTEXT_WINDOW_MIN_TOKENS, req)
            return min(clamped, cached_ctx) if cached_ctx > 0 else clamped
        if (
            isinstance(model_spec.max_input_tokens, int)
            and model_spec.max_input_tokens > 0
            and model_spec.max_input_tokens != DEFAULT_NUM_CTX
        ):
            return min(cached_ctx, model_spec.max_input_tokens) if cached_ctx > 0 else model_spec.max_input_tokens
        return None

    async def _prepare_request(
        self,
        target_model: str,
        user_id: str,
        options: Optional[dict[str, Any]],
        users_root: Optional[str],
        *,
        role: str = ROLE_CHAT,
        cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
    ) -> tuple[ModelSpec, str, str, str, ConcurrencySpec, EngineDbStore, str, Optional[dict[str, Any]]]:
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        model_spec = resolved_model_spec or self._resolve_model_spec(target_model, role=role)
        base_url, api_key = resolve_ollama_credentials(eff_cred_uid, users_root=eff_cred_root, engine_id=self.spec.engine_id)
        if not base_url:
            raise FatalAPIError("URL du serveur Ollama non configurée.")
        ok_url, reason, norm_url = await async_validate_ollama_base_url(base_url, resolve_dns=True)
        if not ok_url:
            raise ValueError(reason or "URL Ollama invalide.")
        model_tag = str(model_spec.id or "").strip()
        if not model_tag or model_tag in self.spec.models:
            raise FatalAPIError("Aucun tag Ollama technique valide fourni.")
        conc = self._resolve_concurrency_override(options)
        db = self._resolve_db(eff_cred_root)
        model_meta = get_cached_model_meta(db, eff_cred_uid, model_tag)
        if model_meta is None:
            model_meta = await fetch_and_cache_model_meta(db, eff_cred_uid, norm_url, api_key, model_tag)
        return model_spec, norm_url, api_key, model_tag, conc, db, eff_cred_uid, model_meta

    async def call(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        options: Optional[dict[str, Any]] = None, requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None, turn_boost: bool = False,
        is_fallback: bool = False, is_json: bool = False,
        requested_max_output: Optional[int] = None,
        response_schema: Optional[dict[str, Any]] = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT, timeout: float = OLLAMA_COLD_START_TIMEOUT_SEC,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None, role: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
        on_retry: Optional[Callable[[int, float, str], Any]] = None, **kwargs: Any,
    ) -> dict[str, Any]:
        _ = kwargs
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        if role == ROLE_IMAGE_GEN or target_model == "ollama-image_gen":
            base_url, api_key, model_tag, conc, opts = self._resolve_media_ctx(
                eff_cred_uid, target_model, options, eff_cred_root
            )
            keep_alive = str(opts.get("keep_alive") or DEFAULT_KEEP_ALIVE).strip() or DEFAULT_KEEP_ALIVE
            async with self.scheduler.slot(user_id, self.spec, lane=lane, concurrency_override=conc, cred_user_id=eff_cred_uid):
                return await ollama_generate_image(
                    base_url, api_key, model_tag, payload, gen_config_override=gen_config_override,
                    keep_alive=keep_alive, timeout=max(float(timeout), OLLAMA_COLD_START_TIMEOUT_SEC),
                )
        model_spec, base_url, api_key, model_tag, conc, db, meta_uid, model_meta = await self._prepare_request(
            target_model, user_id, options, users_root,
            role=role or ROLE_CHAT, cred_user_id=eff_cred_uid, cred_users_root=eff_cred_root,
            resolved_model_spec=resolved_model_spec,
        )
        eff_num_ctx = self._effective_num_ctx_for_request(model_spec, options, model_meta)
        codec_kw = dict(
            stream=False, options=options, effective_num_ctx=eff_num_ctx,
            requested_max_output=requested_max_output,
            requested_thinking=requested_thinking, thinking_policy=thinking_policy,
            turn_boost=turn_boost, is_fallback=is_fallback, is_json=is_json,
            response_schema=response_schema, gen_config_override=gen_config_override,
        )
        body, sent_think = echo_payload_to_ollama_body(model_tag, model_spec, payload, model_meta=model_meta, **codec_kw)
        url, headers = f"{base_url.rstrip('/')}/api/chat", build_ollama_headers(api_key)
        runner = EngineResilienceRunner(self.spec.resilience)
        req_timeout = build_httpx_timeout(max(float(timeout), OLLAMA_COLD_START_TIMEOUT_SEC))
        client = await _get_global_client()
        think_degraded_once = False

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
                    raise RuntimeError(f"Timeout Ollama ({model_tag}) : {exc}") from exc
                if on_retry:
                    on_retry(runner.attempt, wait_sec, "timeout")
                await asyncio.sleep(wait_sec)
                continue

            if resp.status_code == 200:
                echo_res, _ = ollama_response_to_echo(orjson.loads(resp.content))
                return echo_res

            err_text, status_err = resp.text or "", resp.status_code
            if _is_think_error(status_err, err_text) and sent_think is not None and not think_degraded_once:
                new_meta, degraded = degrade_think_meta(model_meta, sent_think)
                if degraded:
                    think_degraded_once, model_meta = True, new_meta
                    save_model_meta(db, meta_uid, model_tag, model_meta)
                    body, sent_think = echo_payload_to_ollama_body(model_tag, model_spec, payload, model_meta=model_meta, **codec_kw)
                    continue

            if status_err == 400:
                raise FatalAPIError(f"Ollama HTTP 400 ({model_tag}) : {err_text[:400]}")

            action, wait_sec = runner.decide_http_error(status_err)
            if action != "retry_sleep":
                raise RuntimeError(f"Ollama HTTP {status_err} ({model_tag}) : {err_text[:400]}")
            if on_retry:
                on_retry(runner.attempt, wait_sec, f"http_{status_err}")
            await asyncio.sleep(wait_sec)

    async def stream(
        self, target_model: str, payload: dict[str, Any], user_id: str, *,
        options: Optional[dict[str, Any]] = None, requested_thinking: Optional[str] = None,
        thinking_policy: Optional[str] = None, turn_boost: bool = False,
        is_fallback: bool = False, is_json: bool = False,
        requested_max_output: Optional[int] = None,
        response_schema: Optional[dict[str, Any]] = None,
        gen_config_override: Optional[dict[str, Any]] = None,
        lane: int = LANE_SUBAGENT, timeout: float = OLLAMA_COLD_START_TIMEOUT_SEC,
        users_root: Optional[str] = None, cred_user_id: Optional[str] = None,
        cred_users_root: Optional[str] = None, role: Optional[str] = None,
        resolved_model_spec: Optional[ModelSpec] = None,
        on_retry: Optional[Callable[[int, float, str], Any]] = None, **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        _ = kwargs
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        model_spec, base_url, api_key, model_tag, conc, db, meta_uid, model_meta = await self._prepare_request(
            target_model, user_id, options, users_root,
            role=role or ROLE_CHAT, cred_user_id=eff_cred_uid, cred_users_root=eff_cred_root,
            resolved_model_spec=resolved_model_spec,
        )
        eff_num_ctx = self._effective_num_ctx_for_request(model_spec, options, model_meta)
        codec_kw = dict(
            stream=True, options=options, effective_num_ctx=eff_num_ctx,
            requested_max_output=requested_max_output,
            requested_thinking=requested_thinking, thinking_policy=thinking_policy,
            turn_boost=turn_boost, is_fallback=is_fallback, is_json=is_json,
            response_schema=response_schema, gen_config_override=gen_config_override,
        )
        body, sent_think = echo_payload_to_ollama_body(model_tag, model_spec, payload, model_meta=model_meta, **codec_kw)
        url, headers = f"{base_url.rstrip('/')}/api/chat", build_ollama_headers(api_key)
        runner = EngineResilienceRunner(self.spec.resilience)
        req_timeout = build_httpx_timeout(max(float(timeout), OLLAMA_COLD_START_TIMEOUT_SEC))
        client = await _get_global_client()
        think_degraded_once, is_committed = False, False

        while True:
            retry_wait: Optional[float] = None
            retry_reason, rebuilt_for_think = "", False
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
                                and _is_think_error(resp.status_code, err_text)
                                and sent_think is not None
                                and not think_degraded_once
                            ):
                                new_meta, degraded = degrade_think_meta(model_meta, sent_think)
                                if degraded:
                                    think_degraded_once, model_meta = True, new_meta
                                    save_model_meta(db, meta_uid, model_tag, model_meta)
                                    body, sent_think = echo_payload_to_ollama_body(
                                        model_tag, model_spec, payload, model_meta=model_meta, **codec_kw
                                    )
                                    rebuilt_for_think = True
                            elif resp.status_code == 400:
                                raise FatalAPIError(f"Ollama HTTP 400 ({model_tag}) : {err_text[:400]}")
                            else:
                                action, wait_sec = runner.decide_http_error(resp.status_code, is_committed=is_committed)
                                if action != "retry_sleep":
                                    raise RuntimeError(f"Ollama HTTP {resp.status_code} ({model_tag}) : {err_text[:400]}")
                                retry_wait, retry_reason = wait_sec, f"http_{resp.status_code}"
                        else:
                            async for line in resp.aiter_lines():
                                parsed = parse_ollama_ndjson_line(line)
                                if parsed is None:
                                    continue
                                chunk, _ = parsed
                                is_committed = True
                                yield chunk
                            return
            except httpx.TimeoutException as exc:
                action, wait_sec = runner.decide_timeout(is_committed=is_committed)
                if action != "retry_sleep":
                    raise RuntimeError(f"Timeout Ollama ({model_tag}) : {exc}") from exc
                retry_wait, retry_reason = wait_sec, "timeout"

            if rebuilt_for_think:
                continue
            if retry_wait is not None:
                if on_retry:
                    on_retry(runner.attempt, retry_wait, retry_reason)
                await asyncio.sleep(retry_wait)
                continue
            return

    def _resolve_media_ctx(
        self, cred_user_id: str, model_key: str, options: Optional[dict[str, Any]], cred_users_root: Optional[str]
    ) -> tuple[str, str, str, ConcurrencySpec, dict[str, Any]]:
        opts = options if isinstance(options, dict) else {}
        base_url, api_key = resolve_ollama_credentials(cred_user_id, users_root=cred_users_root, engine_id=self.spec.engine_id)
        if not base_url:
            raise FatalAPIError("URL du serveur Ollama non configurée.")
        model_tag = str(model_key or "").strip()
        if not model_tag or model_tag in self.spec.models:
            raise FatalAPIError("Aucun tag Ollama média valide fourni.")
        return base_url, api_key, model_tag, self._resolve_concurrency_override(opts), opts

    async def transcribe_stt(
        self, audio_bytes: bytes, mime_type: str, prompt: str, user_id: str, *, target_model: str = "",
        options: Optional[dict[str, Any]] = None, timeout: float = 60.0, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> str:
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        base_url, api_key, model_tag, conc, _ = self._resolve_media_ctx(eff_cred_uid, target_model, options, eff_cred_root)
        async with self.scheduler.slot(user_id, self.spec, lane=LANE_SUBAGENT, concurrency_override=conc, cred_user_id=eff_cred_uid):
            return await ollama_transcribe_stt(base_url, api_key, model_tag, audio_bytes, mime_type, prompt, timeout=timeout)

    async def synthesize_tts(
        self, text: str, *, user_id: str = "", voice: Optional[str] = None, speed: float = 1.0,
        pitch: Optional[str] = None, model_id: str = "", options: Optional[dict[str, Any]] = None,
        timeout: float = 120.0, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> AsyncIterator[bytes]:
        _ = pitch
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        base_url, api_key, model_tag, conc, _ = self._resolve_media_ctx(eff_cred_uid, model_id, options, eff_cred_root)
        async with self.scheduler.slot(user_id, self.spec, lane=LANE_SUBAGENT, concurrency_override=conc, cred_user_id=eff_cred_uid):
            async for chunk in ollama_synthesize_tts(base_url, api_key, model_tag, text, voice=voice, speed=speed, timeout=timeout):
                yield chunk

    async def list_tts_voices(
        self, *, user_id: str = "", model_id: str = "",
        options: Optional[dict[str, Any]] = None, users_root: Optional[str] = None,
        cred_user_id: Optional[str] = None, cred_users_root: Optional[str] = None,
    ) -> list[dict[str, str]]:
        eff_cred_uid = cred_user_id or user_id
        eff_cred_root = cred_users_root if cred_users_root is not None else users_root
        try:
            base_url, api_key, model_tag, _, _ = self._resolve_media_ctx(eff_cred_uid, model_id, options, eff_cred_root)
        except (FatalAPIError, RuntimeError):
            return []
        return await ollama_list_tts_voices(base_url, api_key, model_tag)

    async def get_quota_snapshot(self, *args: Any, **kwargs: Any) -> dict[str, str]:
        _ = (args, kwargs)
        return {"quota_type": "UNMETERED"}
