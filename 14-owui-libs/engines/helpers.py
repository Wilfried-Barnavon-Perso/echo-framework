# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engines Dispatch Helpers
author: Wilfried BARNAVON
version: 6.69.11.1
description: Helpers de dispatch multi-moteurs et diagnostic agnostique.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.11.1: Ajout de thinking_level_override dans format_model_status_display pour afficher le niveau de thinking explicite.
# 6.69.7.1: Retrait passerelle mock legacy _get_mocked_legacy_method / EchoGeminiClient.
# 6.69.5.2: Migration vers le protocole 3 clés EchoEvents (running/error) et libellés modèles SSOT format_logical_model_label.
# 6.69.5.1: Ajout des helpers SSOT format_logical_model_label() et format_model_status_display() (short_name obligatoire).
# 6.67.0.1: Nettoyage des fences Markdown JSON et journalisation logging.warning dans dispatch_distillation().

import asyncio
import copy
from datetime import datetime, timezone
import logging
import orjson
from typing import Any, Optional

import httpx
from pydantic import BaseModel

import echo_i18n
from echo_constants import (
    ECHO_CHANNEL_THINKING_LEVEL, ECHO_LLM_CALL_TIMEOUT, ECHO_LOGICAL_MODELS,
    ECHO_MODELS_REGISTRY, ECHO_QUOTA_RESET_IMMINENT_LABEL,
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

logger = logging.getLogger("echo.engines")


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
    """Exécute un appel LLM unifié via EchoEngineRouter."""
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
                    await events.running(echo_i18n.t("echo.lib.gemini.cascade_fallback_status", eff_lang, clamped=format_logical_model_label(clamped_key, eff_lang), model=format_logical_model_label(model_key, eff_lang)))
            return data, model_key, reason
        except EngineRoleUnavailableError:
            continue
        except ContextWindowExceededError as cwe:
            last_ctx_err = cwe
            if events and model_key != cascade[-1]:
                await events.running(echo_i18n.t("echo.lib.gemini.model_error_fallback_status", eff_lang, model=format_logical_model_label(model_key, eff_lang), err_msg=str(cwe)[:60]))
            continue
        except GeminiPromptBlockedError as pbe:
            last_blocked_err = pbe
            if events and model_key != cascade[-1]:
                await events.running(echo_i18n.t("echo.lib.gemini.model_blocked_fallback", eff_lang, model=format_logical_model_label(model_key, eff_lang), reason=pbe.block_reason))
            continue
        except FatalAPIError:
            raise
        except Exception as exc:
            had_other_err = True
            err_msg = "Allocated time elapsed (Timeout)" if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) else (str(exc)[:60] or exc.__class__.__name__)
            if events:
                await events.toast(echo_i18n.t("echo.lib.gemini.model_unavailable_toast", eff_lang, model=model_key), "warning")
                await events.running(echo_i18n.t("echo.lib.gemini.model_error_fallback_status", eff_lang, model=format_logical_model_label(model_key, eff_lang), err_msg=err_msg))
            continue

    if last_blocked_err is not None:
        raise last_blocked_err
    if last_ctx_err is not None and not had_other_err:
        raise last_ctx_err
    if events:
        await events.toast(echo_i18n.t("echo.lib.gemini.cascade_exhausted_toast", eff_lang), "error")
        await events.error(echo_i18n.t("echo.lib.gemini.cascade_exhausted_status", eff_lang, clamped=format_logical_model_label(clamped_key, eff_lang)))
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
    """Exécute une distillation structurée ou textuelle via EchoEngineRouter."""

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


def format_logical_model_label(model_key: str, lang: Optional[str] = None) -> str:
    """Résout le nom Panthéon localisé d'une clé logique MODEL_* (sans préfixe technique)."""
    base_key = str(model_key or "").split(":", 1)[0].strip()
    meta = ECHO_LOGICAL_MODELS.get(base_key)
    if isinstance(meta, dict):
        i18n_key = str(meta.get("label_i18n") or "").strip()
        if i18n_key:
            translated = echo_i18n.t(i18n_key, lang)
            if translated and translated != i18n_key:
                return translated
        fallback_lbl = str(meta.get("label") or "").strip()
        if fallback_lbl:
            return fallback_lbl
    return base_key or str(model_key or "")


def format_model_status_display(
    router: Any,
    user_id: str,
    model_key: str,
    *,
    lang: Optional[str] = None,
    chat_id: Optional[str] = None,
    thinking_policy: Optional[str] = None,
    thinking_level_override: Optional[str] = None,
    boost: bool = False,
    is_fallback: bool = False,
    is_channel_turn: bool = False,
    api_priority_override: Optional[str] = None,
    bindings_override: Optional[dict[str, Any]] = None,
    admin_config_override: Optional[dict[str, Any]] = None,
    sealed_engine_id_override: Optional[str] = None,
) -> str:
    """Formate l'identité complète '<Palier> · <short_name> - <modèle> [- <thinking>] [- <prio>]'."""
    base_key = str(model_key or "").split(":", 1)[0].strip()
    pantheon_lbl = format_logical_model_label(base_key, lang)
    if router is None or not user_id or not base_key:
        return pantheon_lbl
    try:
        eng, m_spec, opts = router.resolve_binding(
            user_id,
            base_key,
            chat_id=chat_id,
            bindings_override=bindings_override,
            admin_config_override=admin_config_override,
            sealed_engine_id_override=sealed_engine_id_override,
        )
        disp_id = (
            (ECHO_MODELS_REGISTRY.get(base_key, {}).get("ai_studio_id") or m_spec.id)
            if eng.spec.engine_id.startswith("gemini-") and eng.spec.model_selection_mode == "static"
            else m_spec.id
        )
        parts: list[str] = [eng.spec.short_name, disp_id]
        if m_spec.thinking is not None:
            req_lvl = (
                ECHO_CHANNEL_THINKING_LEVEL
                if is_channel_turn
                else (
                    str(thinking_level_override or "").strip()
                    or str((opts or {}).get("thinking_level") or "").strip()
                    or None
                )
            )
            if not req_lvl and not (m_spec.thinking.default_level or "").strip():
                eff_thinking = "auto"
            else:
                eff_thinking = m_spec.thinking._choose_level(
                    requested_level=req_lvl,
                    policy=(None if is_channel_turn else thinking_policy),
                    boost=(bool(boost) and not is_channel_turn),
                    is_fallback_cascade=is_fallback,
                )
            parts.append(eff_thinking)
        if eng.spec.service_tiers is not None:
            raw_prio = api_priority_override or (opts or {}).get("service_tier") or eng.spec.service_tiers.default_tier
            parts.append(str(raw_prio).strip().lower())
        return f"{pantheon_lbl} · {' - '.join(parts)}"
    except Exception:
        return pantheon_lbl


__all__ = [
    "ADMIN_MODELS_CONFIG_KEY", "apply_admin_overrides_to_engine_dict", "apply_admin_overrides_to_model_spec",
    "describe_empty_llm_response", "dispatch_distillation", "dispatch_engine_call", "dispatch_tool_cascade",
    "format_logical_model_label", "format_model_status_display", "format_quota_reset_time",
    "invalidate_admin_models_config_cache", "load_admin_models_config",
    "normalize_admin_models_config", "register_memory_stream", "release_memory_stream",
]
