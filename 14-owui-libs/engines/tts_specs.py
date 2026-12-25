# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO TTS Specs
author: Wilfried BARNAVON
version: 6.68.0.1
description: Contrats déclaratifs et helpers SSOT de synthèse vocale (voix, capacités, tri, pitch, vitesse).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.0.1: Ajout de supports_voice_refresh, voice_cache_ttl_default_sec et voice_cache_ttl_choices_sec sur TtsCapabilitiesSpec.
# 6.67.6.1: Création des schémas TTS normalisés (TtsVoiceSpec, TtsRangeSpec, TtsCapabilitiesSpec, TtsAudioStream) et helpers SSOT.

import math
import re
from dataclasses import dataclass
from typing import Any, AsyncIterator, Iterable, Literal, Optional

ECHO_OFFICIAL_TTS_LOCALES: tuple[str, ...] = ("fr", "en", "es", "de", "it", "pt")
TTS_GENDER_ORDER: dict[str, int] = {"female": 0, "neutral": 1, "male": 2, "unknown": 3}
TtsGender = Literal["female", "male", "neutral", "unknown"]
TtsVoiceMode = Literal["enum", "freeform", "none"]

_PITCH_HZ_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:hz)?", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TtsVoiceSpec:
    """Description normalisée d'une voix TTS exposée par un moteur."""

    id: str
    name: str
    locale: str = ""
    gender: TtsGender = "unknown"
    multilingual: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "locale": self.locale,
            "gender": self.gender,
            "multilingual": bool(self.multilingual),
        }


@dataclass(frozen=True, slots=True)
class TtsRangeSpec:
    """Plage numérique déclarative d'un paramètre TTS (vitesse, hauteur, etc.)."""

    min: float
    max: float
    step: float
    default: float
    unit: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "min": self.min,
            "max": self.max,
            "step": self.step,
            "default": self.default,
            "unit": self.unit,
        }


@dataclass(frozen=True, slots=True)
class TtsCapabilitiesSpec:
    """Capacités TTS déclaratives portées par une ModelSpec."""

    output_mime: str
    supports_voice: bool = True
    voice_mode: TtsVoiceMode = "enum"
    default_voice: str = ""
    speed: Optional[TtsRangeSpec] = None
    pitch: Optional[TtsRangeSpec] = None
    extra_options: tuple[Any, ...] = ()
    supports_voice_refresh: bool = False
    voice_cache_ttl_default_sec: Optional[int] = None
    voice_cache_ttl_choices_sec: tuple[int, ...] = ()

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "output_mime": self.output_mime,
            "supports_voice": self.supports_voice,
            "voice_mode": self.voice_mode,
            "default_voice": self.default_voice,
            "speed": self.speed.to_public_dict() if self.speed is not None else None,
            "pitch": self.pitch.to_public_dict() if self.pitch is not None else None,
            "extra_options": [
                o.to_public_dict() if hasattr(o, "to_public_dict") else o for o in self.extra_options
            ],
            "supports_voice_refresh": bool(self.supports_voice_refresh),
            "voice_cache_ttl_default_sec": self.voice_cache_ttl_default_sec,
            "voice_cache_ttl_choices_sec": list(self.voice_cache_ttl_choices_sec),
        }


@dataclass(slots=True)
class TtsAudioStream:
    """Flux audio TTS normalisé transportant les métadonnées MIME et d'origine."""

    chunks: AsyncIterator[bytes]
    media_type: str
    voice: str = ""
    engine_id: str = ""
    model_id: str = ""


def normalize_tts_gender(raw: Any) -> TtsGender:
    """Normalise une étiquette de genre vocal vers le vocabulaire canonique ECHO."""
    val = str(raw or "").strip().lower()
    if val in ("female", "f"):
        return "female"
    if val in ("male", "m"):
        return "male"
    if val == "neutral":
        return "neutral"
    return "unknown"


def normalize_tts_voice_dict(raw: Any) -> dict[str, Any]:
    """Convertit une TtsVoiceSpec ou un dict brut/Edge en dictionnaire public normalisé."""
    if isinstance(raw, TtsVoiceSpec):
        return raw.to_public_dict()
    if not isinstance(raw, dict):
        return {"id": "", "name": "", "locale": "", "gender": "unknown", "multilingual": False}
    vid = str(raw.get("id") or raw.get("ShortName") or "").strip()
    name = str(raw.get("name") or raw.get("FriendlyName") or vid).strip()
    locale = str(raw.get("locale") or raw.get("Locale") or "").strip()
    raw_gender = raw.get("gender") if raw.get("gender") is not None else raw.get("Gender")
    gender = normalize_tts_gender(raw_gender)
    raw_multi = raw.get("multilingual")
    multilingual = bool(raw_multi) if raw_multi is not None else ("multilingual" in vid.lower())
    return {
        "id": vid,
        "name": name,
        "locale": locale,
        "gender": gender,
        "multilingual": multilingual,
    }


def sort_tts_voices(
    voices: Iterable[TtsVoiceSpec | dict[str, Any]],
    *,
    preferred_locales: tuple[str, ...] = ECHO_OFFICIAL_TTS_LOCALES,
) -> list[dict[str, Any]]:
    """Normalise, déduplique par id et trie les voix TTS de manière déterministe."""
    pref_index = {loc.strip().lower(): idx for idx, loc in enumerate(preferred_locales)}
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for entry in voices or ():
        item = normalize_tts_voice_dict(entry)
        vid = item["id"]
        if not vid or vid in seen:
            continue
        seen.add(vid)
        normalized.append(item)

    def _sort_key(item: dict[str, Any]) -> tuple[int, int, int, str, str, str]:
        if item["multilingual"]:
            tier, loc_rank = 0, 0
        else:
            prefix = item["locale"].split("-", 1)[0].strip().lower()
            if prefix in pref_index:
                tier, loc_rank = 1, pref_index[prefix]
            else:
                tier, loc_rank = 2, 0
        gender_rank = TTS_GENDER_ORDER.get(item["gender"], 3)
        return (tier, loc_rank, gender_rank, item["locale"].lower(), item["name"].lower(), item["id"].lower())

    normalized.sort(key=_sort_key)
    return normalized


def normalize_tts_pitch_hz(
    raw: Any,
    default_hz: int = -2,
    min_hz: int = -50,
    max_hz: int = 50,
) -> str:
    """Parse et borne un décalage de hauteur vocale en Hz au format signé (ex: '-2Hz', '+0Hz')."""
    clamped_default = max(int(min_hz), min(int(max_hz), int(default_hz)))
    if raw is None or isinstance(raw, bool):
        return f"{clamped_default:+d}Hz"
    if isinstance(raw, (int, float)):
        if not math.isfinite(float(raw)):
            return f"{clamped_default:+d}Hz"
        val = int(round(float(raw)))
    else:
        s = str(raw).strip()
        if not s:
            return f"{clamped_default:+d}Hz"
        match = _PITCH_HZ_RE.fullmatch(s)
        if not match:
            return f"{clamped_default:+d}Hz"
        val = int(round(float(match.group(1))))
    clamped = max(int(min_hz), min(int(max_hz), val))
    return f"{clamped:+d}Hz"


def clamp_tts_speed(
    raw: Any,
    speed_spec: Optional[TtsRangeSpec] = None,
    default_speed: float = 1.0,
) -> float:
    """Parse et borne un multiplicateur de vitesse TTS selon speed_spec si fourni."""
    val = float(default_speed)
    if raw is not None and not isinstance(raw, bool):
        s = str(raw).strip()
        if s:
            try:
                parsed = float(s)
                if math.isfinite(parsed):
                    val = parsed
            except (TypeError, ValueError):
                pass
    if speed_spec is not None:
        val = max(float(speed_spec.min), min(float(speed_spec.max), val))
    return val
