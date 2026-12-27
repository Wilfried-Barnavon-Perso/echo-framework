# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Code Assist Constants
author: Wilfried BARNAVON
version: 6.69.5.1
description: Spécification déclarative et constantes protocolaires Antigravity/Code Assist (OAuth2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Déclaration short_name="Code Assist" sur ENGINE_SPEC.
# 6.64.0.1: Alignement max_output_tokens=65536 et activation de make_max_output_tokens_option().
# 6.63.2.1: Retrait des suffixes (High)/(Medium) sur les libellés UI des modèles Code Assist.
# 6.61.3.1: Marquage de l'option enable_paid_credits en scope="engine".
# 6.58.0.1: Activation de l'option custom context_window via make_context_window_option().

from echo_constants import (
    AGY_BASE_URLS,
    ANTIGRAVITY_DESKTOP_CLIENT_ID,
    ANTIGRAVITY_DESKTOP_CLIENT_SECRET,
    ECHO_AGY_USER_AGENT,
    ECHO_CLIENT_METADATA,
    ECHO_ENDPOINT_LOCK_TIMEOUT_MIN,
    ECHO_GLOBAL_TENANT_PROJECT_ID,
    ECHO_LLM_CALL_TIMEOUT,
    ECHO_LLM_STREAM_TIMEOUT,
    ECHO_OAUTH_SCOPES,
    ECHO_QUOTA_REFRESH_THROTTLE_SEC,
    ECHO_USER_AGENT,
    GOOGLE_OAUTH_TOKEN_LIFETIME,
    GOOGLE_OAUTH_TOKEN_URL,
    GOOGLE_USERINFO_URL,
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
    AuthSchemaSpec,
    ConcurrencySpec,
    EngineSpec,
    ModelSpec,
    OptionSpec,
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

ENGINE_ID = "gemini-codeassist"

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

MODELS: dict[str, ModelSpec] = {
    "gemini-4-carbon-high": ModelSpec(
        id="gemini-4-carbon-high",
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
    "gemini-4-neon-medium": ModelSpec(
        id="gemini-4-neon-medium",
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
    # "minimal" absent sur Code Assist / Antigravity pour gemini-helium-high
    "gemini-helium-high": ModelSpec(
        id="gemini-helium-high",
        label="Gemini Helium",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=ThinkingSpec(
            mode="levels",
            mapping={"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"},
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
}

DEFAULT_ROLE_MODELS: dict[str, str] = {
    MODEL_ATHENA: "gemini-4-carbon-high",
    MODEL_PROMETHEUS: "gemini-4-neon-medium",
    MODEL_APOLLO: "gemini-helium-high",
    MODEL_ZEPHYR: "gemini-3.5-flash-lite",
    MODEL_DIONYSOS: "gemini-3.5-flash-lite",
    MODEL_HERMES: "gemini-3.5-flash-lite",
    MODEL_HEPHAESTUS: "gemini-nano-banana-3",
}

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="Gemini Code Assist (OAuth2)",
    short_name="Code Assist",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT, ROLE_IMAGE_GEN}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    auth_schema=AuthSchemaSpec(mode="pkce_ssh", fields=(), provider_name="Google"),
    concurrency=ConcurrencySpec(
        mode="parallel",
        max_inflight=4,
        min_spacing_ms=0,
    ),
    resilience=ResilienceSpec(
        max_retries=5,
        base_delay_sec=3.0,
        multiplier=1.5,
        max_wait_sec=60.0,
        mirror_urls=tuple(AGY_BASE_URLS),
        endpoint_lock_min=ECHO_ENDPOINT_LOCK_TIMEOUT_MIN,
    ),
    service_tiers=ServiceTierSpec(
        tiers=("FLEX", "STANDARD", "PRIORITY"),
        default_tier="AUTO",
        auto_cascade=("FLEX", "STANDARD", "PRIORITY"),
        wire_map={
            "FLEX": "SERVICE_TIER_FLEX",
            "STANDARD": None,
            "PRIORITY": "SERVICE_TIER_PRIORITY",
        },
        escalate_codes=frozenset({503, 504}),
    ),
    custom_options=(
        OptionSpec(
            key="enable_paid_credits",
            label_i18n="echo.engines.gemini_ca.enable_paid_credits",
            kind="bool",
            default=False,
            scope="engine",
        ),
        make_context_window_option(),
        make_max_output_tokens_option(),
    ),
    uses_user_db=True,
    uses_session_db=True,
    quota_mode="windows_5h_weekly",
    continuity_part_keys=frozenset({GEMINI_CONTINUITY_PART_KEY}),
)

__all__ = [
    "ENGINE_ID",
    "ENGINE_SPEC",
    "MODELS",
    "DEFAULT_ROLE_MODELS",
    "AGY_BASE_URLS",
    "ANTIGRAVITY_DESKTOP_CLIENT_ID",
    "ANTIGRAVITY_DESKTOP_CLIENT_SECRET",
    "ECHO_AGY_USER_AGENT",
    "ECHO_CLIENT_METADATA",
    "ECHO_GLOBAL_TENANT_PROJECT_ID",
    "ECHO_LLM_CALL_TIMEOUT",
    "ECHO_LLM_STREAM_TIMEOUT",
    "ECHO_OAUTH_SCOPES",
    "ECHO_QUOTA_REFRESH_THROTTLE_SEC",
    "ECHO_USER_AGENT",
    "GOOGLE_OAUTH_TOKEN_LIFETIME",
    "GOOGLE_OAUTH_TOKEN_URL",
    "GOOGLE_USERINFO_URL",
]
