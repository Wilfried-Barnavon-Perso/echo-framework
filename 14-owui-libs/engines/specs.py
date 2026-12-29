# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engine Specs
author: Wilfried BARNAVON
version: 6.69.15.1
description: Contrats déclaratifs immuables décrivant les moteurs IA, modèles, tarifs, concurrence et résilience.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.15.1: Ajout ThinkingSpec.choose_effective_level() (Auto=None au repos) et alignement can_auto_boost().
# 6.69.5.1: Ajout du champ obligatoire short_name sur EngineSpec (validation non-vide et exposition dans to_public_dict()).
# 6.67.6.1: Ré-export des schémas TTS normalisés et ajout de ModelSpec.tts (TtsCapabilitiesSpec).
# 6.64.1.2: Ajout niveau canonique 'none', clamp des niveaux actifs hors 'none', plancher actif dans CUT et court-circuit 'none'.
# 6.64.1.1: Ajout ModelSpec.is_template (exposé dans to_public_dict()) et ThinkingSpec.default_level='' avec garde _choose_level().

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from .tts_specs import (  # noqa: F401
    ECHO_OFFICIAL_TTS_LOCALES,
    TtsAudioStream,
    TtsCapabilitiesSpec,
    TtsRangeSpec,
    TtsVoiceSpec,
    clamp_tts_speed,
    normalize_tts_gender,
    normalize_tts_pitch_hz,
    normalize_tts_voice_dict,
    sort_tts_voices,
)

# Rôles fonctionnels des moteurs IA
ROLE_CHAT = "chat"
ROLE_DISTILL = "distill"
ROLE_STT = "stt"
ROLE_TTS = "tts"
ROLE_IMAGE_GEN = "image_gen"


class EngineRoleUnavailableError(ValueError):
    """Levée lorsqu'aucun moteur ou modèle actif ne couvre le rôle logique demandé."""

    def __init__(self, logical_model_key: str, role: str, engine_id: Optional[str] = None) -> None:
        self.logical_model_key = logical_model_key
        self.role = role
        self.engine_id = engine_id
        ctx = f" sur le moteur '{engine_id}'" if engine_id else ""
        super().__init__(f"Aucun modèle {logical_model_key} ({role}) n'est défini ou activé{ctx}.")


class ContextWindowExceededError(ValueError):
    """Levée lorsque le payload estimé dépasse la fenêtre de contexte effective du modèle."""

    def __init__(
        self,
        logical_model_key: str,
        model_id: str,
        estimated_tokens: int,
        max_input_tokens: int,
        refusal_limit: int,
    ) -> None:
        self.logical_model_key = logical_model_key
        self.model_id = model_id
        self.estimated_tokens = int(estimated_tokens)
        self.max_input_tokens = int(max_input_tokens)
        self.refusal_limit = int(refusal_limit)
        super().__init__(
            f"Contexte dépassé pour {logical_model_key} ({model_id}) : "
            f"{self.estimated_tokens} >= {self.refusal_limit} (max {self.max_input_tokens})."
        )

# Priorités d'ordonnancement (plus petit = plus prioritaire)
LANE_INTERACTIVE = 0
LANE_SUBAGENT = 1
LANE_BACKGROUND = 2

# Ordre canonique des niveaux de raisonnement
THINKING_LEVELS_ORDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh")
_THINKING_RANK: dict[str, int] = {lvl: idx for idx, lvl in enumerate(THINKING_LEVELS_ORDER)}


def _to_json_safe(value: Any) -> Any:
    """Convertit récursivement les conteneurs Python en structures sérialisables JSON."""
    if isinstance(value, (frozenset, set)):
        return sorted((_to_json_safe(v) for v in value), key=str)
    if isinstance(value, tuple):
        return [_to_json_safe(v) for v in value]
    if isinstance(value, list):
        return [_to_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    return value


@dataclass(frozen=True, slots=True)
class ThinkingSpec:
    """Spécification déclarative de résolution du niveau de raisonnement."""

    mode: Literal["levels", "budget", "effort"]
    mapping: dict[str, Any]
    default_level: str = ""
    streams_thoughts: bool = True

    def _supported_levels(self) -> list[str]:
        return [lvl for lvl in THINKING_LEVELS_ORDER if lvl in self.mapping]

    def _clamp_to_supported(self, level: str, supported: list[str]) -> str:
        """Ramène un niveau absent vers le plus proche supporté (inférieur à égalité, hors 'none' pour un niveau actif)."""
        if level in supported:
            return level
        if level in _THINKING_RANK:
            pool = ([lvl for lvl in supported if lvl != "none"] or supported) if level != "none" else supported
            target = _THINKING_RANK[level]
            return min(pool, key=lambda lvl: (abs(_THINKING_RANK[lvl] - target), _THINKING_RANK[lvl]))
        default_norm = (self.default_level or "").strip().lower()
        if default_norm in supported:
            return default_norm
        if default_norm in _THINKING_RANK:
            pool = ([lvl for lvl in supported if lvl != "none"] or supported) if default_norm != "none" else supported
            target = _THINKING_RANK[default_norm]
            return min(pool, key=lambda lvl: (abs(_THINKING_RANK[lvl] - target), _THINKING_RANK[lvl]))
        return next((lvl for lvl in supported if lvl != "none"), supported[0])

    def _choose_level(
        self,
        requested_level: Optional[str] = None,
        policy: Optional[str] = None,
        boost: bool = False,
        is_fallback_cascade: bool = False,
    ) -> str:
        supported = self._supported_levels()
        if not supported:
            raise ValueError("ThinkingSpec.mapping ne contient aucun niveau canonique supporté.")

        active_floor_idx = 1 if supported[0] == "none" and len(supported) > 1 else 0
        base = (requested_level or self.default_level or "").strip().lower()
        chosen = self._clamp_to_supported(base, supported) if base else supported[active_floor_idx]
        if chosen == "none":
            return "none"
        idx = supported.index(chosen)

        pol = (policy or "").strip().upper()
        if pol == "AUTO":
            if boost:
                idx = min(idx + 1, len(supported) - 1)
        elif pol == "CUT":
            idx = max(idx - 1, active_floor_idx)
        elif pol == "BOOST":
            idx = min(idx + 1, len(supported) - 1)
        elif pol == "MAX":
            idx = len(supported) - 1
        elif pol == "DEFAULT":
            pass

        if is_fallback_cascade:
            floor_lvl = "high" if "high" in supported else supported[-1]
            idx = max(idx, supported.index(floor_lvl))

        return supported[idx]

    def choose_effective_level(
        self, requested_level: Optional[str] = None, policy: Optional[str] = None,
        boost: bool = False, is_fallback_cascade: bool = False,
    ) -> Optional[str]:
        """Résout le niveau canonique effectif, ou None en mode Auto pur au repos."""
        base = (requested_level or self.default_level or "").strip().lower()
        if base:
            return self._choose_level(requested_level=base, policy=policy, boost=boost, is_fallback_cascade=is_fallback_cascade)
        pol = (policy or "").strip().upper()
        if not (is_fallback_cascade or (pol == "AUTO" and boost) or pol in ("CUT", "BOOST", "MAX")):
            return None
        return self._choose_level(requested_level="medium", policy=policy, boost=boost, is_fallback_cascade=is_fallback_cascade)

    def resolve(
        self, requested_level: Optional[str] = None, policy: Optional[str] = None,
        boost: bool = False, is_fallback_cascade: bool = False,
    ) -> Any:
        """Résout et retourne la valeur cible du mapping pour le niveau demandé et la politique."""
        chosen = self._choose_level(
            requested_level=requested_level, policy=policy, boost=boost, is_fallback_cascade=is_fallback_cascade,
        )
        return self.mapping[chosen]

    def can_auto_boost(self) -> bool:
        """Indique si la politique AUTO avec boost augmente effectivement le niveau choisi."""
        if not self._supported_levels():
            return False
        return self.choose_effective_level(policy="AUTO", boost=True) != self.choose_effective_level(policy="AUTO", boost=False)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "supported_levels": self._supported_levels(),
            "mapping": _to_json_safe(self.mapping),
            "default_level": self.default_level,
            "streams_thoughts": self.streams_thoughts,
            "can_auto_boost": self.can_auto_boost(),
        }


@dataclass(frozen=True, slots=True)
class UsageReport:
    """Compteur normalisé de consommation de jetons pour une requête."""

    uncached_input: int = 0
    cached_input: int = 0
    output_text: int = 0
    output_reasoning: int = 0

    @property
    def total_input(self) -> int:
        return max(0, self.uncached_input) + max(0, self.cached_input)

    @property
    def total_tokens(self) -> int:
        return self.total_input + max(0, self.output_text) + max(0, self.output_reasoning)

    def to_legacy_gemini_usage(self) -> dict[str, int]:
        """Expose le format historique Gemini (hors jetons de raisonnement dans totalTokenCount)."""
        total_in = self.total_input
        cached = max(0, self.cached_input)
        out_text = max(0, self.output_text)
        return {
            "promptTokenCount": total_in,
            "cachedContentTokenCount": cached,
            "candidatesTokenCount": out_text,
            "totalTokenCount": total_in + out_text,
        }


@dataclass(frozen=True, slots=True)
class PricingSpec:
    """Barème tarifaire en USD par million de jetons."""

    input_per_1m_usd: float = 0.0
    cached_per_1m_usd: float = 0.0
    output_per_1m_usd: float = 0.0

    def estimate_cost_usd(self, usage: UsageReport) -> float:
        """Estime le coût d'un UsageReport en incluant les jetons de raisonnement en sortie."""
        uncached = max(0, usage.uncached_input)
        cached = max(0, usage.cached_input)
        output = max(0, usage.output_text) + max(0, usage.output_reasoning)
        return (
            uncached * self.input_per_1m_usd
            + cached * self.cached_per_1m_usd
            + output * self.output_per_1m_usd
        ) / 1_000_000.0

    def to_public_dict(self) -> dict[str, float]:
        return {
            "input_per_1m_usd": self.input_per_1m_usd,
            "cached_per_1m_usd": self.cached_per_1m_usd,
            "output_per_1m_usd": self.output_per_1m_usd,
        }


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Description complète d'un modèle exposé par un moteur."""

    id: str
    label: str
    roles: frozenset[str]
    max_input_tokens: Optional[int] = None
    # None signifie que le modèle refuse explicitement max_output_tokens (ex: gemini-nano-banana-3)
    max_output_tokens: Optional[int] = None
    default_utility_output_tokens: Optional[int] = 8192
    thinking: Optional[ThinkingSpec] = None
    sampling_params: frozenset[str] = frozenset()
    modalities: frozenset[str] = frozenset({"text"})
    role_params: dict[str, Any] = field(default_factory=dict)
    pricing: Optional[PricingSpec] = None
    is_template: bool = False
    tts: Optional[TtsCapabilitiesSpec] = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "roles": sorted(self.roles),
            "max_input_tokens": self.max_input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "default_utility_output_tokens": self.default_utility_output_tokens,
            "thinking": self.thinking.to_public_dict() if self.thinking is not None else None,
            "sampling_params": sorted(self.sampling_params),
            "modalities": sorted(self.modalities),
            "role_params": _to_json_safe(self.role_params),
            "pricing": self.pricing.to_public_dict() if self.pricing is not None else None,
            "is_template": self.is_template,
            "tts": self.tts.to_public_dict() if self.tts is not None else None,
        }


@dataclass(frozen=True, slots=True)
class AuthFieldSpec:
    """Définition d'un champ de configuration ou secret d'authentification."""

    key: str
    label_i18n: str
    secret: bool = True
    required: bool = True
    pattern: Optional[str] = None
    placeholder: Optional[str] = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label_i18n": self.label_i18n,
            "secret": self.secret,
            "required": self.required,
            "pattern": self.pattern,
            "placeholder": self.placeholder,
        }


@dataclass(frozen=True, slots=True)
class AuthSchemaSpec:
    """Schéma d'authentification attendu par un moteur."""

    mode: Literal["secret_slots", "pkce_ssh", "endpoint_bearer"]
    fields: tuple[AuthFieldSpec, ...] = ()
    provider_name: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "fields": [f.to_public_dict() for f in self.fields],
            "provider_name": self.provider_name,
        }


@dataclass(frozen=True, slots=True)
class OptionSpec:
    """Option configurable par utilisateur ou déploiement."""

    key: str
    label_i18n: str
    kind: Literal["bool", "enum", "int", "str"]
    default: Any
    choices: tuple[str, ...] = ()
    placeholder: Optional[str] = None
    scope: Literal["engine", "model"] = "engine"
    roles: tuple[str, ...] = ()
    min_value: Optional[int] = None
    max_value: Optional[int] = None
    step: Optional[int] = None
    description_i18n: Optional[str] = None
    choice_labels: tuple[tuple[str, str], ...] = ()
    low_value_warning_i18n: Optional[str] = None
    low_value_warning_roles: tuple[str, ...] = ()
    low_value_threshold: Optional[int] = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label_i18n": self.label_i18n,
            "kind": self.kind,
            "default": _to_json_safe(self.default),
            "choices": list(self.choices),
            "placeholder": self.placeholder,
            "scope": self.scope,
            "roles": list(self.roles),
            "min": self.min_value,
            "max": self.max_value,
            "step": self.step,
            "description_i18n": self.description_i18n,
            "choice_labels": dict(self.choice_labels) if self.choice_labels else {},
            "low_value_warning_i18n": self.low_value_warning_i18n,
            "low_value_warning_roles": list(self.low_value_warning_roles),
            "low_value_threshold": self.low_value_threshold,
        }


CONTEXT_WINDOW_OPTION_KEY = "context_window"
CONTEXT_WINDOW_MIN_TOKENS = 8192
RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS = 32768
MAX_OUTPUT_TOKENS_OPTION_KEY = "max_output_tokens"
MAX_OUTPUT_TOKENS_MIN = 256
RECOMMENDED_CHAT_MIN_OUTPUT_TOKENS = 4096
ENGINE_OPTIONS_KEY_PREFIX = "ENGINE_OPTIONS:"


def make_context_window_option(
    label_i18n: str = "echo.engines.common.context_window",
) -> OptionSpec:
    """Construit l'option utilisateur standard de plafond de fenêtre de contexte."""
    return OptionSpec(
        key=CONTEXT_WINDOW_OPTION_KEY,
        label_i18n=label_i18n,
        kind="int",
        default=0,
        scope="model",
        roles=(ROLE_CHAT, ROLE_DISTILL),
        min_value=0,
        step=1024,
        description_i18n="echo.llm_auth.context_window_auto_hint",
        low_value_warning_i18n="echo.llm_auth.context_window_low_warning",
        low_value_warning_roles=(ROLE_CHAT,),
        low_value_threshold=RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS,
    )


def make_max_output_tokens_option(
    label_i18n: str = "echo.engines.common.max_output_tokens",
) -> OptionSpec:
    """Construit l'option utilisateur standard de plafond de jetons de sortie (0 = auto)."""
    return OptionSpec(
        key=MAX_OUTPUT_TOKENS_OPTION_KEY,
        label_i18n=label_i18n,
        kind="int",
        default=0,
        scope="model",
        roles=(ROLE_CHAT, ROLE_DISTILL),
        min_value=0,
        step=256,
        description_i18n="echo.llm_auth.max_output_tokens_auto_hint",
        low_value_warning_i18n="echo.llm_auth.max_output_tokens_low_warning",
        low_value_warning_roles=(ROLE_CHAT,),
        low_value_threshold=RECOMMENDED_CHAT_MIN_OUTPUT_TOKENS,
    )


@dataclass(frozen=True, slots=True)
class ServiceTierSpec:
    """Politique de paliers de service et d'escalade automatique."""

    tiers: tuple[str, ...]
    default_tier: str
    auto_cascade: tuple[str, ...]
    wire_map: dict[str, Optional[str]]
    escalate_codes: frozenset[int] = frozenset({503, 504})

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "tiers": list(self.tiers),
            "default_tier": self.default_tier,
            "auto_cascade": list(self.auto_cascade),
            "wire_map": dict(self.wire_map),
            "escalate_codes": sorted(self.escalate_codes),
        }


@dataclass(frozen=True, slots=True)
class ConcurrencySpec:
    """Paramètres d'exécution concurrente par utilisateur et moteur."""

    mode: Literal["serial_pipe", "parallel"] = "parallel"
    max_inflight: int = 4
    min_spacing_ms: int = 0

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "max_inflight": self.max_inflight,
            "min_spacing_ms": self.min_spacing_ms,
        }


@dataclass(frozen=True, slots=True)
class ResilienceSpec:
    """Paramètres de reprise sur erreur, rotation d'identifiants et miroirs."""

    max_retries: int = 3
    base_delay_sec: float = 3.0
    multiplier: float = 1.5
    max_wait_sec: float = 60.0
    jitter_min: float = 0.7
    jitter_max: float = 1.3
    retryable_codes: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
    switch_cred_codes: frozenset[int] = frozenset({401, 403})
    rotate_cred_on_429: bool = False
    mirror_urls: tuple[str, ...] = ()
    endpoint_lock_min: int = 5

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "max_retries": self.max_retries,
            "base_delay_sec": self.base_delay_sec,
            "multiplier": self.multiplier,
            "max_wait_sec": self.max_wait_sec,
            "jitter_min": self.jitter_min,
            "jitter_max": self.jitter_max,
            "retryable_codes": sorted(self.retryable_codes),
            "switch_cred_codes": sorted(self.switch_cred_codes),
            "rotate_cred_on_429": self.rotate_cred_on_429,
            "mirror_urls": list(self.mirror_urls),
            "endpoint_lock_min": self.endpoint_lock_min,
        }


@dataclass(frozen=True, slots=True)
class EngineSpec:
    """Déclaration maîtresse d'un moteur IA supporté par ECHO."""

    engine_id: str
    label: str
    short_name: str
    roles: frozenset[str]
    models: dict[str, ModelSpec]
    default_role_models: dict[str, str]
    auth_schema: Optional[AuthSchemaSpec] = None
    concurrency: ConcurrencySpec = field(default_factory=ConcurrencySpec)
    resilience: ResilienceSpec = field(default_factory=ResilienceSpec)
    service_tiers: Optional[ServiceTierSpec] = None
    custom_options: tuple[OptionSpec, ...] = ()
    uses_user_db: bool = False
    uses_session_db: bool = False
    quota_mode: Literal["windows_5h_weekly", "usage_ledger", "unmetered"] = "unmetered"
    continuity_part_keys: frozenset[str] = frozenset()
    optional_role_options: dict[str, str] = field(default_factory=dict)
    model_selection_mode: Literal["static", "dynamic_freeform"] = "static"
    max_instances: int = 1

    def __post_init__(self) -> None:
        if not str(self.short_name or "").strip():
            raise ValueError(f"EngineSpec.short_name obligatoire manquant pour '{self.engine_id}'.")

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "label": self.label,
            "short_name": self.short_name,
            "roles": sorted(self.roles),
            "models": {mid: m.to_public_dict() for mid, m in self.models.items()},
            "default_role_models": dict(self.default_role_models),
            "auth_schema": self.auth_schema.to_public_dict() if self.auth_schema is not None else None,
            "concurrency": self.concurrency.to_public_dict(),
            "resilience": self.resilience.to_public_dict(),
            "service_tiers": self.service_tiers.to_public_dict() if self.service_tiers is not None else None,
            "custom_options": [opt.to_public_dict() for opt in self.custom_options],
            "uses_user_db": self.uses_user_db,
            "uses_session_db": self.uses_session_db,
            "quota_mode": self.quota_mode,
            "continuity_part_keys": sorted(self.continuity_part_keys),
            "optional_role_options": dict(self.optional_role_options),
            "model_selection_mode": self.model_selection_mode,
            "max_instances": int(self.max_instances),
        }
