# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Shared Grammar
author: Wilfried BARNAVON
version: 6.69.16.1
description: Points d'entrée partagés pour les moteurs Gemini (schémas, continuité, codec SSE/Zéro-RAM, thinking).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.16.1: Exports GeminiBaseEngine, send_gemini_json_or_zero_ram et open_gemini_stream_ctx.
# 6.69.15.1: Imports thinking depuis .thinking et exports THINKING_META_VERSION, *_unsupported_thinking_level(s).
# 6.59.1.2: Exports helpers SSOT auto-détection/auto-dégradation thinking Gemini et merge generationConfig.
# 6.59.1.1: Export ensure_model_parts_continuity.
# 6.52.4.1: Export prepare_zero_ram_payload.

from .base import GeminiBaseEngine
from .codec import (
    GeminiNonRetryableAPIError,
    GeminiPromptBlockedError,
    build_gemini_generation_config,
    describe_empty_gemini_response,
    extract_gemini_api_error,
    extract_gemini_retry_delay,
    gemini_default_safety_settings,
    has_irreversible_gemini_output,
    iter_gemini_sse_events,
    merge_gemini_gen_overrides,
    normalize_contents_for_gemini,
    normalize_gemini_usage,
    open_gemini_stream_ctx,
    prepare_zero_ram_content,
    prepare_zero_ram_payload,
    register_memory_stream,
    release_memory_stream,
    send_gemini_json_or_zero_ram,
)
from .thinking import (
    THINKING_META_VERSION,
    is_gemini_thinking_error,
    load_gemini_model_thinking_supported,
    load_gemini_unsupported_thinking_levels,
    maybe_strip_gemini_thinking,
    persist_gemini_thinking_unsupported,
    persist_gemini_unsupported_thinking_level,
    try_degrade_gemini_thinking,
)
from .continuity import (
    GEMINI_CONTINUITY_PART_KEY,
    GEMINI_FALLBACK_MAGIC_SIGNATURE,
    attach_gemini_thought_signature,
    ensure_model_parts_continuity,
    extract_and_strip_assistant_shadow_signatures,
    extract_and_strip_parts_signatures,
    extract_last_primary_signature,
    extract_stream_continuity,
    merge_legacy_thread_step_signature,
    rehydrate_assistant_shadow_signatures,
    rehydrate_parts_signatures,
)
from .schema import (
    GEMINI_SUPPORTED_SCHEMA_KEYS,
    GEMINI_TYPE_MAPPING,
    clean_gemini_tool_parameters,
    clean_gemini_tools,
    normalize_response_schema,
)

__all__ = [
    "GEMINI_SUPPORTED_SCHEMA_KEYS",
    "GEMINI_TYPE_MAPPING",
    "normalize_response_schema",
    "clean_gemini_tool_parameters",
    "clean_gemini_tools",
    "GEMINI_CONTINUITY_PART_KEY",
    "GEMINI_FALLBACK_MAGIC_SIGNATURE",
    "attach_gemini_thought_signature",
    "ensure_model_parts_continuity",
    "extract_and_strip_parts_signatures",
    "rehydrate_parts_signatures",
    "extract_and_strip_assistant_shadow_signatures",
    "rehydrate_assistant_shadow_signatures",
    "merge_legacy_thread_step_signature",
    "extract_last_primary_signature",
    "extract_stream_continuity",
    "GeminiBaseEngine",
    "GeminiPromptBlockedError",
    "GeminiNonRetryableAPIError",
    "register_memory_stream",
    "release_memory_stream",
    "prepare_zero_ram_content",
    "prepare_zero_ram_payload",
    "send_gemini_json_or_zero_ram",
    "open_gemini_stream_ctx",
    "iter_gemini_sse_events",
    "extract_gemini_api_error",
    "extract_gemini_retry_delay",
    "has_irreversible_gemini_output",
    "describe_empty_gemini_response",
    "normalize_gemini_usage",
    "normalize_contents_for_gemini",
    "build_gemini_generation_config",
    "gemini_default_safety_settings",
    "merge_gemini_gen_overrides",
    "THINKING_META_VERSION",
    "is_gemini_thinking_error",
    "load_gemini_model_thinking_supported",
    "load_gemini_unsupported_thinking_levels",
    "persist_gemini_thinking_unsupported",
    "persist_gemini_unsupported_thinking_level",
    "maybe_strip_gemini_thinking",
    "try_degrade_gemini_thinking",
]
