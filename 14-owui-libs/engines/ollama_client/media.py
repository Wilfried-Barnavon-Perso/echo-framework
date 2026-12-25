# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Ollama Client Media Helpers
author: Wilfried BARNAVON
version: 6.63.1.1
description: Adaptateurs média isolés pour Ollama (image /api/generate, STT /v1/audio/transcriptions, TTS /v1/audio/speech, voix /api/show).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.63.1.1: Passage de _validate_target() en async via async_validate_ollama_base_url() sur les 4 adaptateurs média.
# 6.62.6.1: Mutualisation STT/TTS/image/voix sur echo_http._get_global_client() avec follow_redirects=False et timeout explicites.
# 6.59.4.1: Création des helpers média isolés avec validation SSRF et follow_redirects=False.

import re
from typing import Any, AsyncIterator, Optional

from echo_http import _get_global_client

from .auth import async_validate_ollama_base_url
from .constants import DEFAULT_KEEP_ALIVE, OLLAMA_COLD_START_TIMEOUT_SEC

_SIZE_BASE_MAP: dict[str, int] = {"1K": 1024, "2K": 1536, "4K": 2048}
_ASPECT_RATIOS: dict[str, tuple[int, int]] = {
    "1:1": (1, 1), "16:9": (16, 9), "9:16": (9, 16), "4:3": (4, 3), "3:4": (3, 4),
    "3:2": (3, 2), "2:3": (2, 3), "21:9": (21, 9), "9:21": (9, 21), "4:5": (4, 5), "5:4": (5, 4),
}
_MIME_TO_FILENAME: dict[str, str] = {
    "audio/webm": "audio.webm", "audio/wav": "audio.wav", "audio/x-wav": "audio.wav",
    "audio/mpeg": "audio.mp3", "audio/mp3": "audio.mp3", "audio/ogg": "audio.ogg",
    "audio/mp4": "audio.m4a", "audio/m4a": "audio.m4a",
}


def _round64(val: float) -> int:
    return max(256, int(round(val / 64.0)) * 64)


def _resolve_image_dimensions(image_config: Optional[dict[str, Any]]) -> tuple[int, int]:
    """Convertit aspectRatio et imageSize Gemini en (width, height) multiples de 64 (min 256)."""
    cfg = image_config if isinstance(image_config, dict) else {}
    size_key = str(cfg.get("imageSize") or "1K").strip().upper()
    base = _SIZE_BASE_MAP.get(size_key, 1024)

    raw_ratio = str(cfg.get("aspectRatio") or "1:1").strip()
    ratio = _ASPECT_RATIOS.get(raw_ratio)
    if ratio is None:
        m = re.fullmatch(r"(\d+)\s*:\s*(\d+)", raw_ratio)
        if m:
            rw, rh = int(m.group(1)), int(m.group(2))
            if rw > 0 and rh > 0:
                ratio = (rw, rh)
    if ratio is None:
        ratio = (1, 1)

    rw, rh = ratio
    if rw >= rh:
        return _round64(base), _round64(base * (rh / rw))
    return _round64(base * (rw / rh)), _round64(base)


def _extract_image_prompt_and_refs(payload: dict[str, Any]) -> tuple[str, list[str]]:
    """Extrait le prompt texte et les images de référence base64 depuis un payload Gemini."""
    texts: list[str] = []
    refs: list[str] = []
    contents = payload.get("contents")
    if isinstance(contents, list):
        user_items = [c for c in contents if isinstance(c, dict) and c.get("role") == "user"]
        selected = [user_items[-1]] if user_items else [c for c in contents if isinstance(c, dict)]
        for item in selected:
            parts = item.get("parts")
            if not isinstance(parts, list):
                continue
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("text"), str) and part["text"].strip():
                    texts.append(part["text"].strip())
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict):
                    data = str(inline.get("data") or "").strip()
                    if data:
                        refs.append(data)
    prompt = "\n".join(texts).strip()
    if not prompt and isinstance(payload.get("prompt"), str):
        prompt = payload["prompt"].strip()
    return prompt, refs


def _build_headers(api_key: str) -> dict[str, str]:
    clean_key = str(api_key or "").strip()
    return {"Authorization": f"Bearer {clean_key}"} if clean_key else {}


def _audio_filename_for_mime(mime_type: str) -> str:
    clean = str(mime_type or "").split(";", 1)[0].strip().lower()
    return _MIME_TO_FILENAME.get(clean, "audio.wav")


async def _validate_target(base_url: str) -> str:
    ok, reason, norm_url = await async_validate_ollama_base_url(base_url, resolve_dns=True)
    if not ok:
        raise ValueError(reason or "URL Ollama invalide.")
    return norm_url


async def ollama_generate_image(
    base_url: str,
    api_key: str,
    model_tag: str,
    payload: dict[str, Any],
    *,
    gen_config_override: Optional[dict[str, Any]] = None,
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    timeout: float = OLLAMA_COLD_START_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Appelle POST /api/generate pour produire une image et la retourne au format Gemini canonique."""
    clean_url = await _validate_target(base_url)
    base_ic = ((payload.get("generationConfig") or {}).get("imageConfig")) if isinstance(payload, dict) else None
    ov_ic = (gen_config_override.get("imageConfig")) if isinstance(gen_config_override, dict) else None
    merged_ic: dict[str, Any] = {}
    if isinstance(base_ic, dict):
        merged_ic.update(base_ic)
    if isinstance(ov_ic, dict):
        merged_ic.update(ov_ic)

    width, height = _resolve_image_dimensions(merged_ic)
    prompt, refs = _extract_image_prompt_and_refs(payload if isinstance(payload, dict) else {})
    body: dict[str, Any] = {
        "model": model_tag,
        "prompt": prompt,
        "stream": False,
        "width": width,
        "height": height,
        "keep_alive": keep_alive,
    }
    if refs:
        body["images"] = refs

    client = await _get_global_client()
    resp = await client.post(
        f"{clean_url}/api/generate", json=body, headers=_build_headers(api_key), follow_redirects=False, timeout=timeout
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Erreur Ollama image HTTP {resp.status_code} ({model_tag}) : {(resp.text or '')[:300]}")

    data = resp.json()
    img_b64 = str((data.get("image") if isinstance(data, dict) else "") or "").strip()
    if not img_b64:
        raise RuntimeError(f"Réponse Ollama image sans champ 'image' ({model_tag}).")
    return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": img_b64}}]}}]}


async def ollama_transcribe_stt(
    base_url: str,
    api_key: str,
    model_tag: str,
    audio_bytes: bytes,
    mime_type: str,
    prompt: str,
    *,
    timeout: float = 60.0,
) -> str:
    """Transcrit un flux audio via POST /v1/audio/transcriptions (multipart/form-data)."""
    clean_url = await _validate_target(base_url)
    filename = _audio_filename_for_mime(mime_type)
    files = {"file": (filename, audio_bytes, mime_type or "audio/wav")}
    data = {"model": model_tag, "prompt": prompt or "", "response_format": "json"}

    client = await _get_global_client()
    resp = await client.post(
        f"{clean_url}/v1/audio/transcriptions",
        files=files,
        data=data,
        headers=_build_headers(api_key),
        follow_redirects=False,
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Erreur Ollama STT HTTP {resp.status_code} ({model_tag}) : {(resp.text or '')[:300]}")

    ctype = (resp.headers.get("content-type") or "").lower()
    if "json" in ctype:
        parsed = resp.json()
        return str((parsed.get("text") if isinstance(parsed, dict) else "") or "").strip()
    return (resp.text or "").strip()


async def ollama_synthesize_tts(
    base_url: str,
    api_key: str,
    model_tag: str,
    text: str,
    *,
    voice: Optional[str] = None,
    speed: float = 1.0,
    timeout: float = 120.0,
) -> AsyncIterator[bytes]:
    """Synthétise un flux audio WAV via POST /v1/audio/speech (streaming)."""
    clean_text = str(text or "").strip()
    if not clean_text:
        return
    clean_url = await _validate_target(base_url)
    body: dict[str, Any] = {
        "model": model_tag,
        "input": clean_text,
        "response_format": "wav",
        "speed": float(speed),
    }
    clean_voice = str(voice or "").strip()
    # Évite de transmettre une voix EdgeTTS (*Neural) à un serveur Ollama.
    if clean_voice and not clean_voice.lower().endswith("neural"):
        body["voice"] = clean_voice

    client = await _get_global_client()
    async with client.stream(
        "POST",
        f"{clean_url}/v1/audio/speech",
        json=body,
        headers=_build_headers(api_key),
        follow_redirects=False,
        timeout=timeout,
    ) as resp:
        if resp.status_code != 200:
            err_txt = (await resp.aread()).decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Erreur Ollama TTS HTTP {resp.status_code} ({model_tag}) : {err_txt}")
        async for chunk in resp.aiter_bytes():
            if chunk:
                yield chunk


async def ollama_list_tts_voices(
    base_url: str,
    api_key: str,
    model_tag: str,
    *,
    timeout: float = 15.0,
) -> list[dict[str, str]]:
    """Découvre les voix TTS exposées par POST /api/show (best-effort, [] si absent/erreur)."""
    try:
        clean_url = await _validate_target(base_url)
        client = await _get_global_client()
        resp = await client.post(
            f"{clean_url}/api/show",
            json={"model": model_tag},
            headers=_build_headers(api_key),
            follow_redirects=False,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if not isinstance(data, dict):
            return []

        raw_lists: list[Any] = []
        if isinstance(data.get("voices"), list):
            raw_lists.append(data["voices"])
        model_info = data.get("model_info")
        if isinstance(model_info, dict):
            for k, v in model_info.items():
                if isinstance(k, str) and ("voice" in k.lower() or "speaker" in k.lower()) and isinstance(v, list) and v:
                    raw_lists.append(v)

        seen: set[str] = set()
        voices: list[dict[str, str]] = []
        for lst in raw_lists:
            for item in lst:
                vid = str((item.get("id") or item.get("name")) if isinstance(item, dict) else item or "").strip()
                if vid and vid not in seen:
                    seen.add(vid)
                    voices.append({"id": vid, "name": vid})
        return voices
    except Exception:
        return []
