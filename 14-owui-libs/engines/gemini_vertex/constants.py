# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Vertex AI Constants
author: Wilfried BARNAVON
version: 6.69.5.1
description: Spécification déclarative Google Vertex AI (OAuth2 PKCE/SSH) et constructeurs d'endpoints.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Déclaration short_name="Vertex AI" sur ENGINE_SPEC.
# 6.66.0.1: Création initiale du moteur Gemini Vertex AI (OAuth2 PKCE/SSH).

from typing import Optional
from urllib.parse import quote

from echo_constants import (
    ECHO_AISTUDIO_API_CLIENT, ECHO_LLM_CALL_TIMEOUT, ECHO_LLM_STREAM_TIMEOUT,
    GOOGLE_AUTH_URL, GOOGLE_OAUTH_TOKEN_LIFETIME, GOOGLE_OAUTH_TOKEN_URL,
    GOOGLE_USERINFO_URL, IMAGE_GEN_BACKGROUNDS, IMAGE_GEN_CALL_TIMEOUT_SEC,
    IMAGE_GEN_DEFAULT_SIZE, IMAGE_GEN_INPUT_MIMES, IMAGE_GEN_MAX_INPUT_IMAGES,
    IMAGE_GEN_MAX_STEM_LEN, IMAGE_GEN_SIZES, IMAGE_GEN_VALID_RATIOS,
    MODEL_APOLLO, MODEL_ATHENA, MODEL_DIONYSOS, MODEL_HEPHAESTUS,
    MODEL_HERMES, MODEL_PROMETHEUS, MODEL_ZEPHYR,
)

from .._gemini_shared import GEMINI_CONTINUITY_PART_KEY
from ..specs import (
    AuthFieldSpec, AuthSchemaSpec, ConcurrencySpec, EngineSpec, ModelSpec,
    ROLE_CHAT, ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT,
    ResilienceSpec, ServiceTierSpec, ThinkingSpec,
    make_context_window_option, make_max_output_tokens_option,
)

ENGINE_ID = "gemini-vertex"
VERTEX_DEFAULT_LOCATION = "global"
VERTEX_SERVICE_TIER_HEADER = "X-Vertex-AI-LLM-Shared-Request-Type"
VERTEX_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
]
VERTEX_CLIENT_ID_RE = r"^[\w.-]+\.apps\.googleusercontent\.com$"
VERTEX_PROJECT_ID_RE = r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$"
VERTEX_LOCATION_RE = r"^(global|[a-z]+-[a-z]+[0-9]+)$"


def normalize_vertex_location(location: Optional[str]) -> str:
    """Normalise une région Vertex AI en minuscule, avec repli sur 'global'."""
    loc = str(location or "").strip().lower()
    return loc or VERTEX_DEFAULT_LOCATION


def get_vertex_api_host(location: str) -> str:
    """Retourne l'hôte Vertex AI sans préfixe 'global-' pour la région globale."""
    loc = normalize_vertex_location(location)
    return "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"


def build_vertex_endpoint_url(project_id: str, location: str, model_id: str, method: str) -> str:
    """Construit l'URL v1 d'un endpoint publisher Google Vertex AI."""
    pid = str(project_id or "").strip()
    loc = normalize_vertex_location(location)
    mid = str(model_id or "").strip()
    meth = str(method or "").strip()
    host = get_vertex_api_host(loc)
    return (
        f"https://{host}/v1/projects/{quote(pid, safe='')}/locations/{quote(loc, safe='')}"
        f"/publishers/google/models/{quote(mid, safe='')}:{meth}"
    )


def build_vertex_publisher_models_url(location: str, page_size: int = 100, page_token: str = "") -> str:
    """Construit l'URL v1beta1 de découverte des modèles publisher Google sur Vertex AI."""
    host = get_vertex_api_host(location)
    url = f"https://{host}/v1beta1/publishers/google/models?pageSize={int(page_size)}"
    token = str(page_token or "").strip()
    if token:
        url += f"&pageToken={quote(token, safe='')}"
    return url


_MULTIMODAL_CHAT_MODALITIES: frozenset[str] = frozenset({
    "text", "image", "pdf", "audio", "video", "video_fps", "native_maps",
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
    mapping={"minimal": "minimal", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"},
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
    "gemini-vertex-chat": ModelSpec(
        id="gemini-vertex-chat",
        label="Gemini Vertex AI Chat (Template)",
        roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT}),
        max_input_tokens=1048576,
        max_output_tokens=65536,
        thinking=_FREEFORM_THINKING_SPEC,
        modalities=_MULTIMODAL_CHAT_MODALITIES,
        is_template=True,
    ),
    "gemini-vertex-image_gen": ModelSpec(
        id="gemini-vertex-image_gen",
        label="Gemini Vertex AI Image (Template)",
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
    label="Google Vertex AI (OAuth2)",
    short_name="Vertex AI",
    roles=frozenset({ROLE_CHAT, ROLE_DISTILL, ROLE_STT, ROLE_IMAGE_GEN}),
    models=MODELS,
    default_role_models=DEFAULT_ROLE_MODELS,
    model_selection_mode="dynamic_freeform",
    max_instances=10,
    auth_schema=AuthSchemaSpec(
        mode="pkce_ssh",
        provider_name="Google Vertex AI",
        fields=(
            AuthFieldSpec("client_id", "echo.engines.gemini_vertex.client_id", False, True, VERTEX_CLIENT_ID_RE),
            AuthFieldSpec("client_secret", "echo.engines.gemini_vertex.client_secret", True, True, None),
            AuthFieldSpec("project_id", "echo.engines.gemini_vertex.project_id", False, True, VERTEX_PROJECT_ID_RE),
            AuthFieldSpec("location", "echo.engines.gemini_vertex.location", False, False, VERTEX_LOCATION_RE),
        ),
    ),
    concurrency=ConcurrencySpec(mode="parallel", max_inflight=4, min_spacing_ms=0),
    resilience=ResilienceSpec(
        max_retries=3, base_delay_sec=3.0, multiplier=1.6, max_wait_sec=60.0, rotate_cred_on_429=False,
    ),
    service_tiers=ServiceTierSpec(
        tiers=("FLEX", "STANDARD", "PRIORITY"),
        default_tier="AUTO",
        auto_cascade=("FLEX", "STANDARD", "PRIORITY"),
        wire_map={"FLEX": "flex", "STANDARD": None, "PRIORITY": "priority"},
        escalate_codes=frozenset({503, 504}),
    ),
    custom_options=(make_context_window_option(), make_max_output_tokens_option()),
    uses_user_db=True,
    uses_session_db=True,
    quota_mode="usage_ledger",
    continuity_part_keys=frozenset({GEMINI_CONTINUITY_PART_KEY}),
)

__all__ = [
    "ENGINE_ID", "ENGINE_SPEC", "MODELS", "DEFAULT_ROLE_MODELS",
    "VERTEX_DEFAULT_LOCATION", "VERTEX_SERVICE_TIER_HEADER", "VERTEX_OAUTH_SCOPES",
    "VERTEX_CLIENT_ID_RE", "VERTEX_PROJECT_ID_RE", "VERTEX_LOCATION_RE",
    "normalize_vertex_location", "get_vertex_api_host",
    "build_vertex_endpoint_url", "build_vertex_publisher_models_url",
    "ECHO_AISTUDIO_API_CLIENT", "ECHO_LLM_CALL_TIMEOUT", "ECHO_LLM_STREAM_TIMEOUT",
    "GOOGLE_AUTH_URL", "GOOGLE_OAUTH_TOKEN_LIFETIME", "GOOGLE_OAUTH_TOKEN_URL", "GOOGLE_USERINFO_URL",
]
