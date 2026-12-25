# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Ollama Client Constants
author: Wilfried BARNAVON
version: 6.68.0.1
description: Spécification déclarative et constantes du moteur distant Ollama (/api/chat, médias optionnels).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.0.1: Activation supports_voice_refresh=True sur ollama-tts.
# 6.67.6.1: Déclaration TtsCapabilitiesSpec (freeform, audio/wav) sur ollama-tts et retrait de voice de custom_options.
# 6.64.1.2: Remplacement de 'minimal' par 'none' dans OLLAMA_THINKING_SPEC.mapping.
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
from ..tts_specs import TtsCapabilitiesSpec, TtsRangeSpec

ENGINE_ID = "ollama-client"
DEFAULT_NUM_CTX = 32_768
DEFAULT_KEEP_ALIVE = "5m"
MAX_INFLIGHT_CAP = 16
MODEL_META_TTL_SEC = 86_400
OLLAMA_COLD_START_TIMEOUT_SEC = 300.0

OLLAMA_THINKING_SPEC = ThinkingSpec(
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
    "ollama-chat": ModelSpec(
        id="ollama-chat",
        label="Ollama Chat (Template)",
        roles=frozenset({ROLE_CHAT}),
        max_input_tokens=DEFAULT_NUM_CTX,
        max_output_tokens=None,
        thinking=OLLAMA_THINKING_SPEC,
        modalities=_CHAT_MODALITIES,
        is_template=True,
    ),
    "ollama-distill": ModelSpec(
        id="ollama-distill",
        label="Ollama Distill (Template)",
        roles=frozenset({ROLE_DISTILL}),
        max_input_tokens=DEFAULT_NUM_CTX,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text"}),
        is_template=True,
    ),
    "ollama-stt": ModelSpec(
        id="ollama-stt",
        label="Ollama STT (Template)",
        roles=frozenset({ROLE_STT}),
        max_input_tokens=DEFAULT_NUM_CTX,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text", "audio"}),
        is_template=True,
    ),
    "ollama-tts": ModelSpec(
        id="ollama-tts",
        label="Ollama TTS (Template)",
        roles=frozenset({ROLE_TTS}),
        max_input_tokens=DEFAULT_NUM_CTX,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text", "audio_out"}),
        tts=TtsCapabilitiesSpec(
            output_mime="audio/wav",
            supports_voice=True,
            voice_mode="freeform",
            default_voice="",
            speed=TtsRangeSpec(0.5, 2.0, 0.05, 1.0, "x"),
            pitch=None,
            supports_voice_refresh=True,
        ),
        role_params={"media_type": "audio/wav"},
        is_template=True,
    ),
    "ollama-image_gen": ModelSpec(
        id="ollama-image_gen",
        label="Ollama Image (Template)",
        roles=frozenset({ROLE_IMAGE_GEN}),
        max_input_tokens=DEFAULT_NUM_CTX,
        max_output_tokens=None,
        thinking=None,
        modalities=frozenset({"text", "image", "image_out"}),
        is_template=True,
    ),
}

DEFAULT_ROLE_MODELS: dict[str, str] = {}

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="Ollama (Réseau)",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT, ROLE_TTS, ROLE_IMAGE_GEN}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    model_selection_mode="dynamic_freeform",
    auth_schema=AuthSchemaSpec(
        mode="endpoint_bearer",
        fields=(
            AuthFieldSpec(
                key="base_url",
                label_i18n="echo.engines.ollama_client.base_url",
                secret=False,
                required=True,
                placeholder="http://192.168.1.50:11434",
            ),
            AuthFieldSpec(
                key="api_key",
                label_i18n="echo.engines.ollama_client.api_key",
                secret=True,
                required=False,
            ),
        ),
    ),
    concurrency=ConcurrencySpec(
        mode="serial_pipe",
        max_inflight=1,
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
            "echo.engines.ollama_client.max_inflight",
            "int",
            1,
            scope="engine",
            min_value=1,
            max_value=16,
            step=1,
        ),
        OptionSpec(
            "keep_alive",
            "echo.engines.ollama_client.keep_alive",
            "str",
            DEFAULT_KEEP_ALIVE,
            placeholder=DEFAULT_KEEP_ALIVE,
            scope="engine",
        ),
    ),
    uses_user_db=True,
    uses_session_db=False,
    quota_mode="unmetered",
    max_instances=10,
)

__all__ = [
    "ENGINE_ID",
    "ENGINE_SPEC",
    "MODELS",
    "DEFAULT_ROLE_MODELS",
    "DEFAULT_NUM_CTX",
    "DEFAULT_KEEP_ALIVE",
    "MAX_INFLIGHT_CAP",
    "MODEL_META_TTL_SEC",
    "OLLAMA_COLD_START_TIMEOUT_SEC",
    "OLLAMA_THINKING_SPEC",
]
