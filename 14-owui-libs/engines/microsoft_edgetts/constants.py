# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Microsoft Edge TTS Constants
author: Wilfried BARNAVON
version: 6.69.5.1
description: Constantes et spécification déclarative du moteur Microsoft Edge TTS.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.5.1: Déclaration short_name="Edge TTS" sur ENGINE_SPEC.
# 6.68.0.1: Déclaration refresh voix, paliers TTL (1h/6h/12h/24h/7j/Manuel) et cooldown 5s sur edge-tts.
# 6.67.6.1: Bascule sur en-US-AvaMultilingualNeural, fallback voices GA, LEGACY_VOICE_FALLBACK_MAP, TtsCapabilitiesSpec sur ModelSpec et retrait de voice/pitch de custom_options.
# 6.62.5.1: Libellés humains choice_labels sur l'option voice.
# 6.51.3.2: Déclaration des options modèle voice et pitch (scope="model", roles=(ROLE_TTS,)) dans ENGINE_SPEC.

from typing import Any

from ..specs import (
    ROLE_TTS,
    ConcurrencySpec,
    EngineSpec,
    ModelSpec,
    ResilienceSpec,
)
from ..tts_specs import TtsCapabilitiesSpec, TtsRangeSpec, TtsVoiceSpec

ENGINE_ID = "microsoft-edgetts"
DEFAULT_EDGE_TTS_VOICE = "en-US-AvaMultilingualNeural"
DEFAULT_EDGE_TTS_PITCH_HZ = -2
EDGE_TTS_VOICES_TTL_SEC = 21600.0
EDGE_TTS_VOICES_TTL_CHOICES_SEC: tuple[int, ...] = (3600, 21600, 43200, 86400, 604800, 0)
EDGE_TTS_VOICES_REFRESH_COOLDOWN_SEC: float = 5.0

LEGACY_VOICE_FALLBACK_MAP: dict[str, str] = {
    "fr-FR-VivienneMultilingualNeural": "en-US-AvaMultilingualNeural",
    "fr-FR-DeniseNeural": "en-US-AvaMultilingualNeural",
    "fr-FR-RemyMultilingualNeural": "en-US-AndrewMultilingualNeural",
    "fr-FR-HenriNeural": "en-US-AndrewMultilingualNeural",
}

EDGE_TTS_FALLBACK_VOICES: tuple[TtsVoiceSpec, ...] = (
    # Multilingues (féminines en premier)
    TtsVoiceSpec("en-US-AvaMultilingualNeural", "Ava", "en-US", "female", True),
    TtsVoiceSpec("en-US-EmmaMultilingualNeural", "Emma", "en-US", "female", True),
    TtsVoiceSpec("en-US-AndrewMultilingualNeural", "Andrew", "en-US", "male", True),
    TtsVoiceSpec("en-US-BrianMultilingualNeural", "Brian", "en-US", "male", True),
    TtsVoiceSpec("en-AU-WilliamMultilingualNeural", "William", "en-AU", "male", True),
    TtsVoiceSpec("ko-KR-HyunsuMultilingualNeural", "Hyunsu", "ko-KR", "male", True),
    # 6 langues ECHO (féminines en premier par locale)
    TtsVoiceSpec("fr-FR-YvetteNeural", "Yvette", "fr-FR", "female", False),
    TtsVoiceSpec("fr-FR-YvesNeural", "Yves", "fr-FR", "male", False),
    TtsVoiceSpec("en-US-AriaNeural", "Aria", "en-US", "female", False),
    TtsVoiceSpec("en-US-JennyNeural", "Jenny", "en-US", "female", False),
    TtsVoiceSpec("en-US-GuyNeural", "Guy", "en-US", "male", False),
    TtsVoiceSpec("es-ES-ElviraNeural", "Elvira", "es-ES", "female", False),
    TtsVoiceSpec("es-ES-AlvaroNeural", "Alvaro", "es-ES", "male", False),
    TtsVoiceSpec("de-DE-TanjaNeural", "Tanja", "de-DE", "female", False),
    TtsVoiceSpec("de-DE-ChristophNeural", "Christoph", "de-DE", "male", False),
    TtsVoiceSpec("it-IT-IsabellaNeural", "Isabella", "it-IT", "female", False),
    TtsVoiceSpec("it-IT-DiegoNeural", "Diego", "it-IT", "male", False),
    TtsVoiceSpec("pt-BR-FranciscaNeural", "Francisca", "pt-BR", "female", False),
    TtsVoiceSpec("pt-BR-AntonioNeural", "Antonio", "pt-BR", "male", False),
    TtsVoiceSpec("pt-PT-RaquelNeural", "Raquel", "pt-PT", "female", False),
    TtsVoiceSpec("pt-PT-DuarteNeural", "Duarte", "pt-PT", "male", False),
)

EDGE_TTS_VOICES: tuple[dict[str, Any], ...] = tuple(v.to_public_dict() for v in EDGE_TTS_FALLBACK_VOICES)

ENGINE_SPEC = EngineSpec(
    engine_id=ENGINE_ID,
    label="Microsoft Edge TTS",
    short_name="Edge TTS",
    roles=frozenset({ROLE_TTS}),
    models={
        "edge-tts": ModelSpec(
            id="edge-tts",
            label="Microsoft Edge TTS (Neural)",
            roles=frozenset({ROLE_TTS}),
            max_input_tokens=None,
            max_output_tokens=None,
            default_utility_output_tokens=None,
            thinking=None,
            modalities=frozenset({"text", "audio_out"}),
            tts=TtsCapabilitiesSpec(
                output_mime="audio/mpeg",
                supports_voice=True,
                voice_mode="enum",
                default_voice=DEFAULT_EDGE_TTS_VOICE,
                speed=TtsRangeSpec(0.5, 2.0, 0.05, 1.0, "x"),
                pitch=TtsRangeSpec(-50, 50, 1, DEFAULT_EDGE_TTS_PITCH_HZ, "Hz"),
                supports_voice_refresh=True,
                voice_cache_ttl_default_sec=int(EDGE_TTS_VOICES_TTL_SEC),
                voice_cache_ttl_choices_sec=EDGE_TTS_VOICES_TTL_CHOICES_SEC,
            ),
            role_params={
                "output_mime": "audio/mpeg",
                "default_voice": DEFAULT_EDGE_TTS_VOICE,
            },
        ),
    },
    default_role_models={"MODEL_PEITHO": "edge-tts"},
    auth_schema=None,
    concurrency=ConcurrencySpec(mode="parallel", max_inflight=4),
    resilience=ResilienceSpec(
        max_retries=2,
        base_delay_sec=1.0,
        multiplier=1.5,
        max_wait_sec=10.0,
    ),
    service_tiers=None,
    custom_options=(),
    uses_user_db=False,
    uses_session_db=False,
    quota_mode="unmetered",
)
