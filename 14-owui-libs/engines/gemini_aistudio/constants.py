# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini AI Studio Constants
author: Wilfried BARNAVON
version: 6.69.5.1
description: Spécification déclarative Gemini AI Studio (v1beta).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Déclaration short_name="AI Studio" sur ENGINE_SPEC.
# 6.64.1.1: Passage en dynamic_freeform avec _FREEFORM_THINKING_SPEC (default_level=''), 2 gabarits is_template=True et 5 modèles statiques conservés.
# 6.64.0.1: Alignement max_output_tokens=65536 et activation de make_max_output_tokens_option().
# 6.58.0.1: Activation de l'option custom context_window via make_context_window_option().
# 6.56.1.1: Retrait des tarifs statiques PricingSpec (source unique models.dev via echo_pricing).

from echo_constants import (
    ECHO_AISTUDIO_API_CLIENT,
    ECHO_LLM_CALL_TIMEOUT,
    ECHO_LLM_STREAM_TIMEOUT,
    GOOGLE_API_BASE_URL,
    GOOGLE_API_KEY_REGEX,
    IMAGE_GEN_BACKGROUNDS,
    IMAGE_GEN_CALL_TIMEOUT_SEC,
    IMAGE_GEN_DEFAULT_SIZE,
    IMAGE_GEN_INPUT_MIMES,
    IMAGE_GEN_MAX_INPUT_IMAGES,
    IMAGE_GEN_MAX_STEM_LEN,
    IMAGE_GEN_SIZES,
    IMAGE_GEN_VALID_RATIOS,
    MODEL_APOLLO,
    MODEL_ATHENA,
    MODEL_DIONYSOS,
    MODEL_HEPHAESTUS,
    MODEL_HERMES,
    MODEL_PROMETHEUS,
    MODEL_ZEPHYR,
)

from .._gemini_shared import GEMINI_CONTINUITY_PART_KEY
from ..specs import (
    AuthFieldSpec,
    AuthSchemaSpec,
    ConcurrencySpec,
    EngineSpec,
    ModelSpec,
    ROLE_CHAT,
    ROLE_DISTILL,
    ROLE_IMAGE_GEN,
    ROLE_STT,
    ResilienceSpec,
    ServiceTierSpec,
    ThinkingSpec,
    make_context_window_option,
    make_max_output_tokens_option,
)

ENGINE_ID = "gemini-aistudio"
KV_PRIMARY_KEY = "primary_api_key"
KV_SECONDARY_KEY = "secondary_api_key"

_MULTIMODAL_CHAT_MODALITIES: frozenset[str] = frozenset({
    "text",
    "image",
    "pdf",
    "audio",
    "video",
    "video_fps",
    "native_maps",
})

_IMAGE_GEN_ROLE_PARAMS: dict[str, object] = {
    "request_type": "image_gen",
    "response_modalities": ("TEXT", "IMAGE"),
    "default_image_config": {"aspectRatio": "1:1", "imageSize": IMAGE_GEN_DEFAULT_SIZE},
    "valid_ratios": IMAGE_GEN_VALID_RATIOS,
    "sizes": IMAGE_GEN_SIZES,
    "backgrounds": IMAGE_GEN_BACKGROUNDS,
    "max_stem_len": IMAGE_GEN_MAX_STEM_LEN,
    "call_timeout_sec": IMAGE_GEN_CALL_TIMEOUT_SEC,
    "max_ref_images": IMAGE_GEN_MAX_INPUT_IMAGES,
    "input_mimes": IMAGE_GEN_INPUT_MIMES,
    "multiturn": True,
}

_FREEFORM_THINKING_SPEC = ThinkingSpec(
    mode="levels",
    mapping={
        "minimal": "minimal",
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "xhigh",
    },
    default_level="",
)

MODELS: dict[str, ModelSpec] = {
    "gemini-4-carbon": ModelSpec(
        id="gemini-4-carbon",
        label="Gemini 4 Carbon",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=ThinkingSpec(
            mode="levels",
            mapping={"low": "low", "medium": "medium", "high": "high"},
            default_level="medium",
        ),
        modalities=_MULTIMODAL_CHAT_MODALITIES,
    ),
    "gemini-4-neon": ModelSpec(
        id="gemini-4-neon",
        label="Gemini 4 Neon",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=ThinkingSpec(
            mode="levels",
            mapping={"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"},
            default_level="medium",
        ),
        modalities=_MULTIMODAL_CHAT_MODALITIES,
    ),
    # "minimal" supporté nativement sur AI Studio pour gemini-helium
    "gemini-helium": ModelSpec(
        id="gemini-helium",
        label="Gemini Helium",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=ThinkingSpec(
            mode="levels",
            mapping={"minimal": "minimal", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"},
            default_level="high",
        ),
        modalities=_MULTIMODAL_CHAT_MODALITIES,
    ),
    "gemini-3.5-flash-lite": ModelSpec(
        id="gemini-3.5-flash-lite",
        label="Gemini 3.5 Flash Lite",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=ThinkingSpec(
            mode="levels",
            mapping={"minimal": "minimal", "low": "low", "medium": "medium", "high": "high"},
            default_level="high",
        ),
        modalities=_MULTIMODAL_CHAT_MODALITIES,
    ),
    "gemini-nano-banana-3": ModelSpec(
        id="gemini-nano-banana-3",
        label="Gemini Nano Banana 3",
        roles=frozenset({ROLE_IMAGE_GEN}),
        max_input_tokens=131072,
        max_output_tokens=None,
        default_utility_output_tokens=None,
        thinking=ThinkingSpec(
            mode="levels",
            mapping={"minimal": "minimal", "medium": "medium", "high": "high"},
            default_level="medium",
        ),
        modalities=frozenset({"text", "image", "image_out"}),
        role_params=_IMAGE_GEN_ROLE_PARAMS,
    ),
    "gemini-aistudio-chat": ModelSpec(
        id="gemini-aistudio-chat",
        label="Gemini AI Studio Chat (Template)",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=_FREEFORM_THINKING_SPEC,
        modalities=_MULTIMODAL_CHAT_MODALITIES,
        is_template=True,
    ),
    "gemini-aistudio-image_gen": ModelSpec(
        id="gemini-aistudio-image_gen",
        label="Gemini AI Studio Image (Template)",
        roles=frozenset({ROLE_IMAGE_GEN}),
        max_input_tokens=131072,
        max_output_tokens=None,
        default_utility_output_tokens=None,
        thinking=_FREEFORM_THINKING_SPEC,
        modalities=frozenset({"text", "image", "image_out"}),
        role_params=_IMAGE_GEN_ROLE_PARAMS,
        is_template=True,
    ),
}

DEFAULT_ROLE_MODELS: dict[str, str] = {
    MODEL_ATHENA: "gemini-4-carbon",
    MODEL_PROMETHEUS: "gemini-4-neon",
    MODEL_APOLLO: "gemini-helium",
    MODEL_ZEPHYR: "gemini-3.5-flash-lite",
    MODEL_DIONYSOS: "gemini-3.5-flash-lite",
    MODEL_HERMES: "gemini-3.5-flash-lite",
    MODEL_HEPHAESTUS: "gemini-nano-banana-3",
}

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="Gemini AI Studio (API Key)",
    short_name="AI Studio",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT, ROLE_IMAGE_GEN}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    model_selection_mode="dynamic_freeform",
    auth_schema=AuthSchemaSpec(
        mode="secret_slots",
        fields=(
            AuthFieldSpec("primary_api_key", "echo.engines.gemini_ai.primary_key", True, True, GOOGLE_API_KEY_REGEX),
            AuthFieldSpec("secondary_api_key", "echo.engines.gemini_ai.secondary_key", True, False, GOOGLE_API_KEY_REGEX),
        ),
    ),
    concurrency=ConcurrencySpec(
        mode="serial_pipe",
        max_inflight=1,
        min_spacing_ms=200,
    ),
    resilience=ResilienceSpec(
        max_retries=3,
        base_delay_sec=4.0,
        multiplier=1.6,
        max_wait_sec=60.0,
        rotate_cred_on_429=True,
    ),
    service_tiers=ServiceTierSpec(
        tiers=("FLEX", "STANDARD", "PRIORITY"),
        default_tier="AUTO",
        auto_cascade=("FLEX", "STANDARD", "PRIORITY"),
        wire_map={
            "FLEX": "flex",
            "STANDARD": None,
            "PRIORITY": "priority",
        },
        escalate_codes=frozenset({503, 504}),
    ),
    custom_options=(make_context_window_option(), make_max_output_tokens_option()),
    uses_user_db=True,
    uses_session_db=True,
    quota_mode="usage_ledger",
    continuity_part_keys=frozenset({GEMINI_CONTINUITY_PART_KEY}),
)

__all__ = [
    "ENGINE_ID",
    "ENGINE_SPEC",
    "MODELS",
    "DEFAULT_ROLE_MODELS",
    "KV_PRIMARY_KEY",
    "KV_SECONDARY_KEY",
    "ECHO_AISTUDIO_API_CLIENT",
    "ECHO_LLM_CALL_TIMEOUT",
    "ECHO_LLM_STREAM_TIMEOUT",
    "GOOGLE_API_BASE_URL",
    "GOOGLE_API_KEY_REGEX",
]
