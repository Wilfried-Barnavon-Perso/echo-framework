# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO OpenAI Compatible Media Helpers
author: Wilfried BARNAVON
version: 6.67.6.1
description: Adaptateurs média isolés OpenAI Compatible (STT /audio/transcriptions, TTS /audio/speech, images /images/generations & /edits).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.67.6.1: Normalisation et tri sort_tts_voices() des voix standard dans openai_list_tts_voices().
# 6.63.1.1: Passage de _validate_target() en async via async_validate_openai_base_url() sur les 3 adaptateurs média.
# 6.62.6.1: Mutualisation STT/TTS/image sur echo_http._get_global_client() avec follow_redirects=False et timeout explicites.
# 6.59.5.2: Copie sans mutation in-place de body lors du retry /images/generations sans response_format.
# 6.59.5.1: Création adaptateurs média isolés (STT, TTS WAV, voix OpenAI standard, image /generations et /edits).

import base64
import re
from typing import Any, AsyncIterator, Optional

from echo_http import _get_global_client

from ..tts_specs import sort_tts_voices
from .auth import async_validate_openai_base_url, build_openai_endpoint, build_openai_headers
from .constants import OPENAI_DEFAULT_TIMEOUT_SEC, OPENAI_STANDARD_TTS_VOICE_SPECS

_ASPECT_RATIOS: dict[str, tuple[int, int]] = {
    "1:1": (1, 1),
    "16:9": (16, 9),
    "9:16": (9, 16),
    "4:3": (4, 3),
    "3:4": (3, 4),
    "3:2": (3, 2),
    "2:3": (2, 3),
    "21:9": (21, 9),
    "9:21": (9, 21),
    "4:5": (4, 5),
    "5:4": (5, 4),
}

_AUDIO_MIME_TO_EXT: dict[str, str] = {
    "audio/webm": "audio.webm",
    "audio/wav": "audio.wav",
    "audio/x-wav": "audio.wav",
    "audio/mpeg": "audio.mp3",
    "audio/mp3": "audio.mp3",
    "audio/ogg": "audio.ogg",
    "audio/mp4": "audio.m4a",
    "audio/m4a": "audio.m4a",
}

_IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/png": "ref.png",
    "image/jpeg": "ref.jpg",
    "image/jpg": "ref.jpg",
    "image/webp": "ref.webp",
}


def _resolve_image_size(image_config: Optional[dict[str, Any]]) -> str:
    """Convertit `aspectRatio` en taille supportée OpenAI (1024x1024, 1536x1024 ou 1024x1536)."""
    cfg = image_config if isinstance(image_config, dict) else {}
    raw_ratio = str(cfg.get("aspectRatio") or "1:1").strip()
    ratio = _ASPECT_RATIOS.get(raw_ratio)
    if ratio is None:
        m = re.fullmatch(r"(\d+)\s*:\s*(\d+)", raw_ratio)
        if m:
            rw, rh = int(m.group(1)), int(m.group(2))
            if rw > 0 and rh > 0:
                ratio = (rw, rh)
    if ratio is None:
        return "1024x1024"
    rw, rh = ratio
    if rw > rh:
        return "1536x1024"
    if rh > rw:
        return "1024x1536"
    return "1024x1024"


def _extract_image_prompt_and_refs(payload: dict[str, Any]) -> tuple[str, list[tuple[str, bytes]]]:
    """Extrait le prompt texte et les images de référence (mime_type, bytes) depuis un payload ECHO."""
    texts: list[str] = []
    refs: list[tuple[str, bytes]] = []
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
                        mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png").strip().lower()
                        try:
                            raw_bytes = base64.b64decode(data)
                        except (ValueError, TypeError):
                            raw_bytes = b""
                        if raw_bytes:
                            refs.append((mime, raw_bytes))
    prompt = "\n".join(texts).strip()
    if not prompt and isinstance(payload.get("prompt"), str):
        prompt = payload["prompt"].strip()
    return prompt, refs


def _auth_header_only(api_key: str) -> dict[str, str]:
    clean_key = str(api_key or "").strip()
    return {"Authorization": f"Bearer {clean_key}"} if clean_key else {}


def _audio_filename_for_mime(mime_type: str) -> str:
    clean = str(mime_type or "").split(";", 1)[0].strip().lower()
    return _AUDIO_MIME_TO_EXT.get(clean, "audio.wav")


def _image_filename_for_mime(mime_type: str, idx: int) -> str:
    clean = str(mime_type or "").split(";", 1)[0].strip().lower()
    base = _IMAGE_MIME_TO_EXT.get(clean, "ref.png")
    stem, ext = base.rsplit(".", 1)
    return f"{stem}_{idx}.{ext}"


async def _validate_target(base_url: str) -> str:
    ok, reason, norm_url = await async_validate_openai_base_url(base_url, resolve_dns=True)
    if not ok:
        raise ValueError(reason or "URL de base OpenAI compatible invalide.")
    return norm_url


async def openai_transcribe_stt(
    base_url: str,
    api_key: str,
    model_tag: str,
    audio_bytes: bytes,
    mime_type: str,
    prompt: str,
    *,
    timeout: float = 60.0,
) -> str:
    """Transcrit un flux audio via POST /audio/transcriptions (multipart/form-data)."""
    clean_url = await _validate_target(base_url)
    url = build_openai_endpoint(clean_url, "/audio/transcriptions")
    filename = _audio_filename_for_mime(mime_type)
    files = {"file": (filename, audio_bytes, mime_type or "audio/wav")}
    data = {"model": model_tag, "prompt": prompt or "", "response_format": "json"}

    client = await _get_global_client()
    resp = await client.post(
        url, files=files, data=data, headers=_auth_header_only(api_key), follow_redirects=False, timeout=timeout
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Erreur OpenAI STT HTTP {resp.status_code} ({model_tag}) : {(resp.text or '')[:300]}")

    ctype = (resp.headers.get("content-type") or "").lower()
    if "json" in ctype:
        parsed = resp.json()
        return str((parsed.get("text") if isinstance(parsed, dict) else "") or "").strip()
    return (resp.text or "").strip()


async def openai_synthesize_tts(
    base_url: str,
    api_key: str,
    model_tag: str,
    text: str,
    *,
    voice: Optional[str] = None,
    speed: float = 1.0,
    timeout: float = 120.0,
) -> AsyncIterator[bytes]:
    """Synthétise un flux audio WAV via POST /audio/speech (streaming)."""
    clean_text = str(text or "").strip()
    if not clean_text:
        return
    clean_url = await _validate_target(base_url)
    url = build_openai_endpoint(clean_url, "/audio/speech")

    clean_voice = str(voice or "").strip()
    # Évite de transmettre une voix EdgeTTS (*Neural) à une API compatible OpenAI.
    if not clean_voice or clean_voice.lower().endswith("neural"):
        clean_voice = "alloy"

    body: dict[str, Any] = {
        "model": model_tag,
        "input": clean_text,
        "voice": clean_voice,
        "response_format": "wav",
        "speed": float(speed),
    }

    client = await _get_global_client()
    async with client.stream(
        "POST", url, json=body, headers=build_openai_headers(api_key), follow_redirects=False, timeout=timeout
    ) as resp:
        if resp.status_code != 200:
            err_txt = (await resp.aread()).decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Erreur OpenAI TTS HTTP {resp.status_code} ({model_tag}) : {err_txt}")
        async for chunk in resp.aiter_bytes():
            if chunk:
                yield chunk


def openai_list_tts_voices() -> list[dict[str, Any]]:
    """Retourne les voix TTS standard compatibles OpenAI."""
    return sort_tts_voices(OPENAI_STANDARD_TTS_VOICE_SPECS)


async def openai_generate_image(
    base_url: str,
    api_key: str,
    model_tag: str,
    payload: dict[str, Any],
    *,
    gen_config_override: Optional[dict[str, Any]] = None,
    timeout: float = OPENAI_DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Génère ou édite une image via /images/generations ou /images/edits au format ECHO canonique."""
    clean_url = await _validate_target(base_url)
    base_ic = ((payload.get("generationConfig") or {}).get("imageConfig")) if isinstance(payload, dict) else None
    ov_ic = (gen_config_override.get("imageConfig")) if isinstance(gen_config_override, dict) else None
    merged_ic: dict[str, Any] = {}
    if isinstance(base_ic, dict):
        merged_ic.update(base_ic)
    if isinstance(ov_ic, dict):
        merged_ic.update(ov_ic)

    size = _resolve_image_size(merged_ic)
    prompt, refs = _extract_image_prompt_and_refs(payload if isinstance(payload, dict) else {})

    client = await _get_global_client()
    if not refs:
        url = build_openai_endpoint(clean_url, "/images/generations")
        body: dict[str, Any] = {
            "model": model_tag,
            "prompt": prompt,
            "n": 1,
            "size": size,
            "response_format": "b64_json",
        }
        headers = build_openai_headers(api_key)
        resp = await client.post(url, json=body, headers=headers, follow_redirects=False, timeout=timeout)
        # Certains modèles (ex. GPT Image) rejettent response_format en HTTP 400.
        if resp.status_code == 400 and "response_format" in (resp.text or "").lower():
            retry_body = {k: v for k, v in body.items() if k != "response_format"}
            resp = await client.post(url, json=retry_body, headers=headers, follow_redirects=False, timeout=timeout)
    else:
        url = build_openai_endpoint(clean_url, "/images/edits")
        data = {"model": model_tag, "prompt": prompt, "size": size}
        if len(refs) == 1:
            mime, raw_bytes = refs[0]
            files: Any = {"image": (_image_filename_for_mime(mime, 0), raw_bytes, mime)}
        else:
            files = [
                ("image", (_image_filename_for_mime(mime, idx), raw_bytes, mime))
                for idx, (mime, raw_bytes) in enumerate(refs)
            ]
        resp = await client.post(
            url, files=files, data=data, headers=_auth_header_only(api_key), follow_redirects=False, timeout=timeout
        )

    if resp.status_code != 200:
        raise RuntimeError(f"Erreur OpenAI image HTTP {resp.status_code} ({model_tag}) : {(resp.text or '')[:300]}")

    parsed = resp.json()
    items = parsed.get("data") if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) else []
    first = items[0] if items and isinstance(items[0], dict) else {}
    img_b64 = str(first.get("b64_json") or "").strip()
    if not img_b64:
        raise RuntimeError(f"Réponse OpenAI image sans champ 'b64_json' ({model_tag}).")
    return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": img_b64}}]}}]}
