# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO OpenAI Compatible Constants
author: Wilfried BARNAVON
version: 6.69.5.1
description: Spécification déclarative et constantes du moteur distant compatible OpenAI (/chat/completions, médias optionnels).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Déclaration short_name="Compat OpenAI" sur ENGINE_SPEC.
# 6.67.6.1: Déclaration TtsCapabilitiesSpec (enum, audio/wav) sur openai-tts, OPENAI_STANDARD_TTS_VOICE_SPECS trié féminines d'abord et retrait de voice de custom_options.
# 6.64.1.2: Remplacement de 'minimal' par 'none' dans OPENAI_THINKING_SPEC.mapping.
# 6.64.1.1: Marquage is_template=True sur les 5 gabarits ModelSpec.
# 6.64.0.1: Activation de l'option modèle max_output_tokens via make_max_output_tokens_option().

from ..specs import (
    AuthFieldSpec,
    AuthSchemaSpec,
    ConcurrencySpec,
    EngineSpec,
    ModelSpec,
    OptionSpec,
    ROLE_CHAT,
    ROLE_DISTILL,
    ROLE_IMAGE_GEN,
    ROLE_STT,
    ROLE_TTS,
    ResilienceSpec,
    ThinkingSpec,
    make_context_window_option,
    make_max_output_tokens_option,
)
from ..tts_specs import TtsCapabilitiesSpec, TtsRangeSpec, TtsVoiceSpec

ENGINE_ID = "openai-compat"
DEFAULT_CONTEXT_WINDOW = 128_000
MAX_INFLIGHT_CAP = 16
DEFAULT_MAX_INFLIGHT = 4
MODEL_META_TTL_SEC = 86_400
OPENAI_DEFAULT_TIMEOUT_SEC = 180.0

OPENAI_STANDARD_TTS_VOICE_SPECS: tuple[TtsVoiceSpec, ...] = (
    TtsVoiceSpec("coral", "coral", "", "female", False),
    TtsVoiceSpec("nova", "nova", "", "female", False),
    TtsVoiceSpec("sage", "sage", "", "female", False),
    TtsVoiceSpec("shimmer", "shimmer", "", "female", False),
    TtsVoiceSpec("alloy", "alloy", "", "neutral", False),
    TtsVoiceSpec("ballad", "ballad", "", "neutral", False),
    TtsVoiceSpec("fable", "fable", "", "neutral", False),
    TtsVoiceSpec("verse", "verse", "", "neutral", False),
    TtsVoiceSpec("ash", "ash", "", "male", False),
    TtsVoiceSpec("echo", "echo", "", "male", False),
    TtsVoiceSpec("onyx", "onyx", "", "male", False),
)

OPENAI_STANDARD_TTS_VOICES: tuple[str, ...] = tuple(v.id for v in OPENAI_STANDARD_TTS_VOICE_SPECS)

OPENAI_THINKING_SPEC = ThinkingSpec(
    mode="effort",
    mapping={
        "none": "none",
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "xhigh",
    },
    default_level="medium",
    streams_thoughts=True,
)

_CHAT_MODALITIES: frozenset[str] = frozenset({"text", "image"})

MODELS: dict[str, ModelSpec] = {
    "openai-chat": ModelSpec(
        id="openai-chat",
        label="OpenAI Chat (Template)",
        roles=frozenset({ROLE_CHAT}),
        max_input_tokens=DEFAULT_CONTEXT_WINDOW,
        max_output_tokens=None,
        thinking=OPENAI_THINKING_SPEC,
        modalities=_CHAT_MODALITIES,
        is_template=True,
    ),
    "openai-distill": ModelSpec(
        id="openai-distill",
        label="OpenAI Distill (Template)",
        roles=frozenset({ROLE_DISTILL}),
        max_input_tokens=DEFAULT_CONTEXT_WINDOW,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text"}),
        is_template=True,
    ),
    "openai-stt": ModelSpec(
        id="openai-stt",
        label="OpenAI STT (Template)",
        roles=frozenset({ROLE_STT}),
        max_input_tokens=DEFAULT_CONTEXT_WINDOW,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text", "audio"}),
        is_template=True,
    ),
    "openai-tts": ModelSpec(
        id="openai-tts",
        label="OpenAI TTS (Template)",
        roles=frozenset({ROLE_TTS}),
        max_input_tokens=DEFAULT_CONTEXT_WINDOW,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text", "audio_out"}),
        tts=TtsCapabilitiesSpec(
            output_mime="audio/wav",
            supports_voice=True,
            voice_mode="enum",
            default_voice="alloy",
            speed=TtsRangeSpec(0.25, 4.0, 0.05, 1.0, "x"),
            pitch=None,
        ),
        role_params={"media_type": "audio/wav"},
        is_template=True,
    ),
    "openai-image_gen": ModelSpec(
        id="openai-image_gen",
        label="OpenAI Image (Template)",
        roles=frozenset({ROLE_IMAGE_GEN}),
        max_input_tokens=DEFAULT_CONTEXT_WINDOW,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text", "image", "image_out"}),
        is_template=True,
    ),
}

DEFAULT_ROLE_MODELS: dict[str, str] = {}

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="OpenAI Compatible",
    short_name="Compat OpenAI",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT, ROLE_TTS, ROLE_IMAGE_GEN}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    model_selection_mode="dynamic_freeform",
    auth_schema=AuthSchemaSpec(
        mode="endpoint_bearer",
        fields=(
            AuthFieldSpec(
                key="base_url",
                label_i18n="echo.engines.openai_compat.base_url",
                secret=False,
                required=True,
                placeholder="https://api.openai.com/v1",
            ),
            AuthFieldSpec(
                key="api_key",
                label_i18n="echo.engines.openai_compat.api_key",
                secret=True,
                required=False,
            ),
        ),
    ),
    concurrency=ConcurrencySpec(
        mode="parallel",
        max_inflight=DEFAULT_MAX_INFLIGHT,
        min_spacing_ms=0,
    ),
    resilience=ResilienceSpec(
        max_retries=2,
        base_delay_sec=2.0,
        multiplier=1.5,
        max_wait_sec=20.0,
    ),
    custom_options=(
        make_context_window_option(),
        make_max_output_tokens_option(),
        OptionSpec(
            "max_inflight",
            "echo.engines.openai_compat.max_inflight",
            "int",
            DEFAULT_MAX_INFLIGHT,
            scope="engine",
            min_value=1,
            max_value=16,
            step=1,
        ),
    ),
    uses_user_db=True,
    uses_session_db=False,
    quota_mode="usage_ledger",
    max_instances=10,
)

__all__ = [
    "ENGINE_ID",
    "ENGINE_SPEC",
    "MODELS",
    "DEFAULT_ROLE_MODELS",
    "DEFAULT_CONTEXT_WINDOW",
    "MAX_INFLIGHT_CAP",
    "DEFAULT_MAX_INFLIGHT",
    "MODEL_META_TTL_SEC",
    "OPENAI_DEFAULT_TIMEOUT_SEC",
    "OPENAI_STANDARD_TTS_VOICE_SPECS",
    "OPENAI_STANDARD_TTS_VOICES",
    "OPENAI_THINKING_SPEC",
]
