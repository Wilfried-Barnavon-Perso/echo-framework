# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engines Dispatch Helpers
author: Wilfried BARNAVON
version: 6.67.0.1
description: Helpers de dispatch multi-moteurs, diagnostic agnostique et compatibilité mocks legacy.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.67.0.1: Nettoyage des fences Markdown JSON et journalisation logging.warning dans dispatch_distillation().
# 6.64.0.1: Passage de dispatch_distillation(max_tokens: Optional[int] = None) (65536 sur mocks legacy).
# 6.63.3.1: Extraction de la gestion de configuration admin vers engines/admin_config.py et support multi-instances.
# 6.62.5.1: Application de default_thinking_level admin sur les ModelSpec résolus.
# 6.62.3.1: Promotion governance_mode global (forced/per_user) et harmonisation uniforme de pantheon[slot].mode + migration legacy.

import asyncio
import copy
from datetime import datetime, timezone
import logging
import orjson
from typing import Any, Optional
from unittest.mock import Mock

import httpx
from pydantic import BaseModel

import echo_i18n
from echo_constants import (
    ECHO_LLM_CALL_TIMEOUT, ECHO_QUOTA_RESET_IMMINENT_LABEL,
    ECHO_QUOTA_RESET_IMMINENT_THRESHOLD_SEC,
)
from ._gemini_shared.codec import describe_empty_gemini_response, register_memory_stream, release_memory_stream
from .admin_config import (  # noqa: F401
    ADMIN_MODELS_CONFIG_KEY, _ADMIN_CFG_CACHE, _ADMIN_CFG_LOCK, _ADMIN_CFG_META,
    _clean_model_override, _default_pantheon, _resolve_webui_db_path, _valid_engine_role_model,
    apply_admin_overrides_to_engine_dict, apply_admin_overrides_to_model_spec,
    invalidate_admin_models_config_cache, is_admin_pantheon_explicit,
    load_admin_models_config, normalize_admin_models_config,
)
from .specs import (
    ContextWindowExceededError, EngineRoleUnavailableError,
    LANE_BACKGROUND, LANE_SUBAGENT,
)

_LEGACY_ORIG: dict[str, Any] = {}
_ORIG_KEYS = ("_ORIG_GEMINI_CALL", "_ORIG_GEMINI_CALL_CASCADE", "_ORIG_GEMINI_CALL_DISTILLATION", "_ORIG_GEMINI_STREAM")
logger = logging.getLogger("echo.engines")


def _get_mocked_legacy_method(attr_name: str, orig_dict_key: str) -> Optional[Any]:
    """Détecte paresseusement un mock/patch sur EchoGeminiClient.<attr_name>."""
    try:
        from echo_gemini_client import EchoGeminiClient
    except Exception:
        return None
    cur_fn = getattr(EchoGeminiClient, attr_name, None)
    if cur_fn is None:
        return None
    if orig_dict_key not in _LEGACY_ORIG and not isinstance(cur_fn, Mock) and getattr(cur_fn, "__module__", "") == "echo_gemini_client":
        _LEGACY_ORIG[orig_dict_key] = cur_fn
    orig = _LEGACY_ORIG.get(orig_dict_key)
    if isinstance(cur_fn, Mock) or getattr(cur_fn, "__module__", "") != "echo_gemini_client" or (orig is not None and cur_fn is not orig):
        return cur_fn
    return None


def describe_empty_llm_response(data: Any, lang: Optional[str] = None) -> dict[str, Any]:
    """Diagnostique une réponse LLM vide ou bloquée avec repli agnostique OpenAI/API."""
    diag = describe_empty_gemini_response(data, lang=lang)
    if diag.get("kind") != "empty":
        return diag
    target = data.get("response") if isinstance(data, dict) and isinstance(data.get("response"), dict) else data
    if isinstance(target, dict):
        choices = target.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            fr = choices[0].get("finish_reason")
            if fr and str(fr) not in ("stop", "STOP"):
                return {"is_prompt_blocked": False, "kind": "finish_reason", "reason": fr, "raw_message": "", "summary": f"finish_reason={fr}"}
        err = target.get("error")
        if isinstance(err, dict):
            msg, code = str(err.get("message") or "").strip(), str(err.get("status") or err.get("code") or "API_ERROR")
            return {"is_prompt_blocked": False, "kind": "api_error", "reason": code, "raw_message": msg, "summary": msg or code}
    return diag


async def dispatch_engine_call(
    *, user_id: str, logical_model_key: str, payload: dict[str, Any],
    chat_id: Optional[str] = None, lane: int = LANE_SUBAGENT, timeout: float = ECHO_LLM_CALL_TIMEOUT,
    events: Any = None, lang: Optional[str] = None, gen_config_override: Optional[dict[str, Any]] = None,
    bindings_override: Optional[dict[str, dict]] = None, **kwargs: Any,
) -> Any:
    """Exécute un appel LLM unifié via EchoEngineRouter ou mock legacy EchoGeminiClient.call."""
    mocked = _get_mocked_legacy_method("call", "_ORIG_GEMINI_CALL")
    if mocked is not None:
        return await mocked(
            target_model=logical_model_key, payload=payload, user_id=user_id, events=events,
            timeout=timeout, chat_id=chat_id, lang=lang, gen_config_override=gen_config_override,
        )
    from . import EchoEngineRouter
    return await EchoEngineRouter().call(
        user_id, logical_model_key, payload, chat_id=chat_id, lane=lane, timeout=timeout,
        lang=lang, gen_config_override=gen_config_override, bindings_override=bindings_override, **kwargs,
    )


async def dispatch_tool_cascade(
    *, target_model_key: str, payload: dict[str, Any], user_id: str,
    metadata: Optional[dict[str, Any]] = None, events: Any = None, timeout: float = ECHO_LLM_CALL_TIMEOUT,
    chat_id: Optional[str] = None, include_thoughts: bool = False, response_schema: Any = None,
    override_thinking: Optional[str] = None, lang: Optional[str] = None, lane: int = LANE_SUBAGENT,
    **legacy_ignored: Any,
) -> tuple[Optional[dict[str, Any]], Optional[str], Optional[str]]:
    """Exécute un appel outil avec cascade descendante, clamping et gestion de blocage prompt."""
    _ = legacy_ignored
    mocked = _get_mocked_legacy_method("call_cascade", "_ORIG_GEMINI_CALL_CASCADE")
    if mocked is not None:
        return await mocked(
            target_model_key=target_model_key, payload=payload, user_id=user_id, metadata=metadata,
            events=events, timeout=timeout, chat_id=chat_id, include_thoughts=include_thoughts,
            response_schema=response_schema, override_thinking=override_thinking, lang=lang,
        )

    from echo_constants import ECHO_MODELS_REGISTRY, get_descending_cascade, parse_model_thinking_spec
    from echo_core import clamp_model
    from echo_http import FatalAPIError
    from ._gemini_shared import GeminiPromptBlockedError
    from . import EchoEngineRouter

    meta_vars = metadata.get("variables") if isinstance(metadata, dict) else None
    eff_lang = lang or echo_i18n.resolve_backend_lang(user_id=user_id, meta_vars=meta_vars)
    clean_target = parse_model_thinking_spec(target_model_key)[0] or target_model_key
    clamped_key = clamp_model(clean_target, metadata, user_id=user_id)
    reason: Optional[str] = None
    if clamped_key != clean_target:
        reason = f"{clean_target} unavailable (policy)"
        if events:
            await events.status(echo_i18n.t("echo.lib.gemini.pipe_policy_clamped", eff_lang, target=clean_target, clamped=clamped_key), done=False)

    caller_gen_cfg = payload.get("generationConfig") if isinstance(payload.get("generationConfig"), dict) else {}
    t_cfg = caller_gen_cfg.get("thinkingConfig")
    caller_thinking = t_cfg.get("thinkingLevel") if isinstance(t_cfg, dict) else None
    eff_override_thinking = override_thinking
    if not eff_override_thinking and caller_thinking:
        reg_t = ((ECHO_MODELS_REGISTRY.get(clean_target, {}).get("generationConfig") or {}).get("thinkingConfig") or {}).get("thinkingLevel")
        if caller_thinking != reg_t:
            eff_override_thinking = caller_thinking
    extra_gen_keys = {k: copy.deepcopy(v) for k, v in caller_gen_cfg.items() if k not in ("temperature", "topP", "topK", "thinkingConfig")}

    cascade = get_descending_cascade(clamped_key, include_start=True) or [clamped_key]
    router = EchoEngineRouter()
    last_blocked_err: Optional[GeminiPromptBlockedError] = None
    last_ctx_err: Optional[ContextWindowExceededError] = None
    had_other_err = False
    for idx, model_key in enumerate(cascade):
        is_fb = idx > 0
        req_thinking = None if is_fb else eff_override_thinking
        try:
            data = await router.call(
                user_id, model_key, payload, chat_id=chat_id, lane=lane, timeout=timeout,
                requested_thinking=req_thinking, is_fallback=is_fb, include_thoughts=include_thoughts,
                response_schema=response_schema, is_json=bool(response_schema is not None),
                gen_config_override=extra_gen_keys or None, lang=eff_lang,
            )
            if model_key != clamped_key:
                reason = f"{clamped_key} blocked (inference filter fallback)" if last_blocked_err is not None else f"{clamped_key} unavailable (API error)"
                if events:
                    await events.status(echo_i18n.t("echo.lib.gemini.cascade_fallback_status", eff_lang, clamped=clamped_key, model=model_key), done=False)
            return data, model_key, reason
        except EngineRoleUnavailableError:
            continue
        except ContextWindowExceededError as cwe:
            last_ctx_err = cwe
            if events and model_key != cascade[-1]:
                await events.status(echo_i18n.t("echo.lib.gemini.model_error_fallback_status", eff_lang, model=model_key, err_msg=str(cwe)[:60]), done=False)
            continue
        except GeminiPromptBlockedError as pbe:
            last_blocked_err = pbe
            if events and model_key != cascade[-1]:
                await events.status(echo_i18n.t("echo.lib.gemini.model_blocked_fallback", eff_lang, model=model_key, reason=pbe.block_reason), done=False)
            continue
        except FatalAPIError:
            raise
        except Exception as exc:
            had_other_err = True
            err_msg = "Allocated time elapsed (Timeout)" if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) else (str(exc)[:60] or exc.__class__.__name__)
            if events:
                await events.toast(echo_i18n.t("echo.lib.gemini.model_unavailable_toast", eff_lang, model=model_key), "warning")
                await events.status(echo_i18n.t("echo.lib.gemini.model_error_fallback_status", eff_lang, model=model_key, err_msg=err_msg), done=False)
            continue

    if last_blocked_err is not None:
        raise last_blocked_err
    if last_ctx_err is not None and not had_other_err:
        raise last_ctx_err
    if events:
        await events.toast(echo_i18n.t("echo.lib.gemini.cascade_exhausted_toast", eff_lang), "error")
        await events.status(echo_i18n.t("echo.lib.gemini.cascade_exhausted_status", eff_lang, clamped=clamped_key), done=True)
    return None, None, f"{clamped_key} unavailable (cascade exhausted)"


def _strip_markdown_json_fence(text: str) -> str:
    """Retire un éventuel bloc Markdown ```json ... ``` englobant une charge JSON."""
    s = (text or "").strip()
    if s.startswith("```"):
        nl = s.find("\n")
        s = s[nl + 1:] if nl != -1 else s[3:]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    return s.strip()


async def dispatch_distillation(
    prompt: str, __user__: Optional[dict[str, Any]] = None, __metadata__: Optional[dict[str, Any]] = None, *,
    is_json: bool = True, parts: Optional[list[dict[str, Any]]] = None, max_tokens: Optional[int] = None,
    target_model: Optional[str] = None, system_instruction: Optional[str] = None, timeout: float = 120,
    response_schema: Any = None, override_thinking: Optional[str] = None, lane: int = LANE_BACKGROUND,
) -> Any:
    """Exécute une distillation structurée ou textuelle via EchoEngineRouter ou mock legacy."""
    mocked = _get_mocked_legacy_method("call_distillation", "_ORIG_GEMINI_CALL_DISTILLATION")
    if mocked is not None:
        return await mocked(
            prompt=prompt, __user__=__user__, __metadata__=__metadata__, is_json=is_json, parts=parts,
            max_tokens=(65536 if max_tokens is None else max_tokens), target_model=target_model,
            system_instruction=system_instruction,
            timeout=timeout, response_schema=response_schema, override_thinking=override_thinking,
        )

    from echo_constants import MODEL_DIONYSOS
    from echo_core import split_thought_process
    from . import EchoEngineRouter

    user_id = (__user__ or {}).get("id", "system")
    chat_id = (__metadata__ or {}).get("chat_id")
    actual_model = target_model or MODEL_DIONYSOS
    eff_is_json = bool(is_json or response_schema is not None)
    payload: dict[str, Any] = {"contents": parts if parts else [{"role": "user", "parts": [{"text": prompt}]}]}
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
    try:
        data = await EchoEngineRouter().call(
            user_id, actual_model, payload, chat_id=chat_id, lane=lane, timeout=timeout,
            requested_max_output=max_tokens, requested_thinking=override_thinking,
            response_schema=response_schema, is_json=eff_is_json, include_thoughts=False,
        )
        target = data.get("response", {}) if isinstance(data, dict) and "response" in data else data
        candidates = target.get("candidates", []) if isinstance(target, dict) else []
        if not candidates:
            return {} if eff_is_json else ""
        parts_list = candidates[0].get("content", {}).get("parts", [])
        full_text = "".join(p.get("text", "") for p in parts_list if isinstance(p, dict) and not p.get("thought"))
        clean_text, _ = split_thought_process(full_text)
        if eff_is_json:
            json_text = _strip_markdown_json_fence(clean_text)
            if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
                return response_schema.model_validate_json(json_text).model_dump()
            return orjson.loads(json_text)
        return clean_text
    except Exception as e:
        logger.warning("[engines.helpers.dispatch_distillation] Error (%s): %s", actual_model, e)
        return {} if eff_is_json else ""


def format_quota_reset_time(raw_iso: str, remaining_fraction: Optional[float] = None, lang: Optional[str] = None) -> str:
    """Convertit un timestamp ISO UTC en délai relatif lisible (heure locale) pour le HUD."""
    if not raw_iso or "T" not in raw_iso:
        return raw_iso or "N/A"
    try:
        reset_dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
        diff_sec = (reset_dt - datetime.now(timezone.utc)).total_seconds()
        if remaining_fraction is not None and remaining_fraction >= 1.0 and diff_sec <= 60:
            return "N/A"
        if diff_sec <= ECHO_QUOTA_RESET_IMMINENT_THRESHOLD_SEC:
            imm_lbl = echo_i18n.t("echo.lib.auth.quota_imminent", lang)
            return ECHO_QUOTA_RESET_IMMINENT_LABEL if imm_lbl == "echo.lib.auth.quota_imminent" else imm_lbl
        local_dt, diff_min = reset_dt.astimezone(), int(diff_sec / 60)
        if diff_min >= 1440:
            days, hours = diff_min // 1440, (diff_min % 1440) // 60
            day_unit = echo_i18n.t("echo.lib.auth.day_short", lang)
            return f"{local_dt.strftime('%d/%m %H:%M')} ({days}{'j' if day_unit == 'echo.lib.auth.day_short' else day_unit} {hours}h)"
        if diff_min >= 60:
            return f"{local_dt.strftime('%H:%M')} ({diff_min // 60}h{diff_min % 60:02d})"
        return f"{local_dt.strftime('%H:%M')} ({diff_min}')"
    except Exception:
        return raw_iso


__all__ = [
    "ADMIN_MODELS_CONFIG_KEY", "apply_admin_overrides_to_engine_dict", "apply_admin_overrides_to_model_spec",
    "describe_empty_llm_response", "dispatch_distillation", "dispatch_engine_call", "dispatch_tool_cascade",
    "format_quota_reset_time", "invalidate_admin_models_config_cache", "load_admin_models_config",
    "normalize_admin_models_config", "register_memory_stream", "release_memory_stream",
]
