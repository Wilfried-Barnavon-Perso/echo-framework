# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Microsoft Edge TTS Driver
author: Wilfried BARNAVON
version: 6.68.0.1
description: Pilote autonome de synthèse vocale Microsoft Edge Read-Aloud.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.0.1: Support refresh forcé (cooldown 5s), cache_ttl_sec configurable (mode manuel 0) et indicateur last_voices_from_fallback.
# 6.67.6.1: Découverte dynamique edge_tts.list_voices() avec cache TTL 6h par instance, fallback GA, migration voix retirées, normalisation pitch/speed et retry pitch=+0Hz.
# 6.51.3.1: Création du pilote MicrosoftEdgeTtsEngine découplé des moteurs Gemini.

import asyncio
import time
from typing import Any, AsyncIterator, Optional

try:
    import edge_tts
except ImportError:
    edge_tts = None

from ..base import BaseEngine
from ..specs import EngineSpec
from ..tts_specs import (
    TtsVoiceSpec,
    clamp_tts_speed,
    normalize_tts_gender,
    normalize_tts_pitch_hz,
    sort_tts_voices,
)
from .constants import (
    DEFAULT_EDGE_TTS_PITCH_HZ,
    DEFAULT_EDGE_TTS_VOICE,
    EDGE_TTS_FALLBACK_VOICES,
    EDGE_TTS_VOICES_REFRESH_COOLDOWN_SEC,
    EDGE_TTS_VOICES_TTL_SEC,
    ENGINE_SPEC,
    LEGACY_VOICE_FALLBACK_MAP,
)


def speed_to_rate(speed: float) -> str:
    """Convertit un multiplicateur numérique (ex: 1.25) en pourcentage Edge TTS (ex: '+25%')."""
    try:
        pct = int(round((float(speed) - 1.0) * 100))
        return f"{pct:+d}%"
    except Exception:
        return "+0%"


def resolve_edge_voice(voice: Optional[str]) -> str:
    """Résout un identifiant de voix Edge TTS avec repli sur les voix héritées obsolètes."""
    clean = str(voice or "").strip()
    if not clean:
        return DEFAULT_EDGE_TTS_VOICE
    return LEGACY_VOICE_FALLBACK_MAP.get(clean, clean)


def _parse_edge_voice(raw: dict[str, Any]) -> Optional[TtsVoiceSpec]:
    """Convertit une entrée brute edge_tts.list_voices() en TtsVoiceSpec (filtre hors GA)."""
    if not isinstance(raw, dict):
        return None
    short_name = str(raw.get("ShortName") or "").strip()
    if not short_name:
        return None
    status = str(raw.get("Status") or "").strip()
    if status and status != "GA":
        return None
    locale = str(raw.get("Locale") or "").strip()
    if not locale and short_name.count("-") >= 2:
        locale = "-".join(short_name.split("-", 2)[:2])
    name = short_name
    if locale and name.startswith(f"{locale}-"):
        name = name[len(locale) + 1:]
    for suffix in ("MultilingualNeural", "Neural"):
        if name.endswith(suffix):
            name = name[:-len(suffix)]
            break
    name = name.strip() or short_name
    return TtsVoiceSpec(
        id=short_name,
        name=name,
        locale=locale,
        gender=normalize_tts_gender(raw.get("Gender")),
        multilingual=("Multilingual" in short_name),
    )


def _resolve_effective_ttl(cache_ttl_sec: Optional[int]) -> Optional[float]:
    """Résout le TTL effectif du cache des voix (None = manuel uniquement, sinon [3600, 604800])."""
    if cache_ttl_sec is None or isinstance(cache_ttl_sec, bool):
        return EDGE_TTS_VOICES_TTL_SEC
    try:
        val = int(cache_ttl_sec)
    except (TypeError, ValueError):
        return EDGE_TTS_VOICES_TTL_SEC
    if val <= 0:
        return None
    return float(max(3600, min(604800, val)))


class MicrosoftEdgeTtsEngine(BaseEngine):
    """Adaptateur TTS gratuit sans authentification adossé à edge-tts."""

    def __init__(self, spec: EngineSpec = ENGINE_SPEC) -> None:
        super().__init__(spec)
        self._voices_cache: Optional[list[dict[str, Any]]] = None
        self._voices_cache_ts: float = 0.0
        self._voices_lock: asyncio.Lock = asyncio.Lock()
        self.last_voices_from_fallback: bool = False
        self._last_refresh_ts: float = 0.0

    def clear_voices_cache(self) -> None:
        """Vide le cache mémoire des voix Edge TTS de cette instance."""
        self._voices_cache = None
        self._voices_cache_ts = 0.0
        self.last_voices_from_fallback = False
        self._last_refresh_ts = 0.0

    async def list_tts_voices(
        self,
        *args: Any,
        refresh: bool = False,
        cache_ttl_sec: Optional[int] = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Retourne les voix Edge TTS (cache TTL configurable, refresh manuel avec cooldown, repli statique si erreur)."""
        _ = (args, kwargs)
        eff_ttl = _resolve_effective_ttl(cache_ttl_sec)

        def _cache_is_valid(now: float) -> bool:
            return self._voices_cache is not None and (eff_ttl is None or (now - self._voices_cache_ts) < eff_ttl)

        def _cooldown_active(now: float) -> bool:
            return (
                self._voices_cache is not None
                and self._last_refresh_ts > 0.0
                and (now - self._last_refresh_ts) < EDGE_TTS_VOICES_REFRESH_COOLDOWN_SEC
            )

        now = time.monotonic()
        if refresh:
            if _cooldown_active(now):
                self.last_voices_from_fallback = False
                return [dict(v) for v in self._voices_cache]
        elif _cache_is_valid(now):
            self.last_voices_from_fallback = False
            return [dict(v) for v in self._voices_cache]

        async with self._voices_lock:
            now = time.monotonic()
            if refresh:
                if _cooldown_active(now):
                    self.last_voices_from_fallback = False
                    return [dict(v) for v in self._voices_cache]
                self._last_refresh_ts = now
            elif _cache_is_valid(now):
                self.last_voices_from_fallback = False
                return [dict(v) for v in self._voices_cache]

            list_fn = getattr(edge_tts, "list_voices", None) if edge_tts is not None else None
            if callable(list_fn):
                try:
                    raw_voices = await list_fn()
                    parsed = [v for item in (raw_voices or ()) if (v := _parse_edge_voice(item)) is not None]
                    if parsed:
                        sorted_voices = sort_tts_voices(parsed)
                        self._voices_cache = sorted_voices
                        self._voices_cache_ts = time.monotonic()
                        self.last_voices_from_fallback = False
                        return [dict(v) for v in sorted_voices]
                except Exception:
                    pass
            self.last_voices_from_fallback = True
            if refresh and self._voices_cache is not None:
                return [dict(v) for v in self._voices_cache]
            return sort_tts_voices(EDGE_TTS_FALLBACK_VOICES)

    async def synthesize_tts(
        self,
        text: str,
        voice: Optional[str] = None,
        speed: float = 1.0,
        pitch: Any = DEFAULT_EDGE_TTS_PITCH_HZ,
    ) -> AsyncIterator[bytes]:
        """Génère un flux audio MP3 depuis Microsoft Edge Read-Aloud avec repli pitch '+0Hz'."""
        if edge_tts is None:
            raise RuntimeError("Bibliothèque edge-tts non installée.")

        clean_text = str(text or "").strip()
        if not clean_text:
            return

        target_voice = resolve_edge_voice(voice)
        edge_model = self.spec.models.get("edge-tts")
        speed_spec = edge_model.tts.speed if (edge_model is not None and edge_model.tts is not None) else None
        target_speed = clamp_tts_speed(speed, speed_spec)
        rate = speed_to_rate(target_speed)
        target_pitch = normalize_tts_pitch_hz(pitch, default_hz=DEFAULT_EDGE_TTS_PITCH_HZ)

        emitted = False
        try:
            communicate = edge_tts.Communicate(
                text=clean_text,
                voice=target_voice,
                rate=rate,
                pitch=target_pitch,
            )
            async for chunk in communicate.stream():
                if isinstance(chunk, dict) and chunk.get("type") == "audio" and chunk.get("data"):
                    emitted = True
                    yield chunk["data"]
        except Exception:
            if emitted or target_pitch == "+0Hz":
                raise
            communicate = edge_tts.Communicate(
                text=clean_text,
                voice=target_voice,
                rate=rate,
                pitch="+0Hz",
            )
            async for chunk in communicate.stream():
                if isinstance(chunk, dict) and chunk.get("type") == "audio" and chunk.get("data"):
                    yield chunk["data"]

    async def get_quota_snapshot(self, *args: Any, **kwargs: Any) -> dict[str, str]:
        """Retourne l'état de quota illimité du moteur Edge TTS."""
        return {"quota_type": "UNMETERED"}
