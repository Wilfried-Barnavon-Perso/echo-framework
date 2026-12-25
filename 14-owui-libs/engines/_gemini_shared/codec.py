# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Shared Codec
author: Wilfried BARNAVON
version: 6.64.1.3
description: Streaming Zéro-RAM, parseur SSE, extraction d'erreurs, normalisation contenu/usage/generationConfig Gemini.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.64.1.3: Sérialisation JSON orjson explicite dans load_gemini_model_thinking_supported() et persist_gemini_thinking_unsupported().
# 6.64.1.2: Helpers SSOT auto-détection/auto-dégradation thinking Gemini, merge generationConfig et garde resolved is None.
# 6.64.1.1: Omission de thinkingConfig dans build_gemini_generation_config() si requested_level et default_level sont vides.
# 6.64.0.1: Calcul maxOutputTokens via min(requested_max_output, override_max_out, model_spec.max_output_tokens).
# 6.59.1.1: Garde-fou sortant ensure_model_parts_continuity() sur messages model/assistant dans normalize_contents_for_gemini().

import asyncio
import codecs
import copy
import dataclasses
import orjson
import os
import re
import time
import uuid
from typing import Any, AsyncGenerator, Optional, Type, Union

import httpx
from pydantic import BaseModel

try:
    import pybase64 as base64
except ImportError:
    import base64  # type: ignore[no-redef]

from echo_constants import (
    ECHO_GOOGLE_RPC_STATUS_TO_HTTP,
    ECHO_RETRY_SERVER_MAX_WAIT_SEC,
    ECHO_SAFETY_SETTINGS,
)
from echo_http import FatalAPIError
import echo_i18n

from ..specs import ModelSpec, UsageReport
from .continuity import ensure_model_parts_continuity
from .schema import normalize_response_schema

_MEM_STREAM_BUFFERS: dict[str, bytes] = {}
_ZERO_RAM_MARKER_BYTES_RE = re.compile(rb'("data":\s*)"___ECHO_STREAM_(FILE|MEM)___(.*?)___"')
_RETRY_DELAY_RE = re.compile(r'"retryDelay"\s*:\s*"([0-9.]+)(ms|s)"')
_SAMPLING_ALIAS_MAP = {
    "temperature": "temperature", "topP": "topP", "top_p": "topP", "topK": "topK", "top_k": "topK",
}
_RESERVED_OVERRIDE_KEYS = frozenset({
    "maxOutputTokens", "max_output_tokens", "thinkingConfig", "thinking_config",
    "imageConfig", "image_config", "responseSchema", "response_schema",
    "responseMimeType", "response_mime_type",
})


class GeminiPromptBlockedError(FatalAPIError):
    """Erreur levée lorsque l'API Gemini bloque le prompt en amont (promptFeedback.blockReason)."""

    def __init__(self, block_reason: str, summary: str, raw_message: str = "") -> None:
        super().__init__(summary)
        self.block_reason = block_reason
        self.summary = summary
        self.raw_message = raw_message


class GeminiNonRetryableAPIError(RuntimeError):
    """Erreur API HTTP/SSE non réessayable après épuisement des reprises."""


def gemini_default_safety_settings() -> list[dict[str, str]]:
    """Retourne une copie des paramètres de sécurité Gemini par défaut."""
    return copy.deepcopy(ECHO_SAFETY_SETTINGS)


def register_memory_stream(raw_bytes: bytes) -> str:
    """Enregistre un buffer binaire en mémoire et retourne son marqueur Zéro-RAM léger."""
    mem_id = uuid.uuid4().hex
    _MEM_STREAM_BUFFERS[mem_id] = raw_bytes
    return f"___ECHO_STREAM_MEM___{mem_id}___"


def release_memory_stream(marker_or_id: str) -> None:
    """Libère immédiatement le buffer mémoire associé à un marqueur ou identifiant."""
    if not marker_or_id:
        return
    clean_id = marker_or_id.replace("___ECHO_STREAM_MEM___", "").replace("___", "")
    _MEM_STREAM_BUFFERS.pop(clean_id, None)


async def _zero_ram_memory_generator(
    raw_bytes: bytes, json_prefix: bytes, json_suffix: bytes
) -> AsyncGenerator[bytes, None]:
    yield json_prefix
    chunk_size = 3 * 1024 * 1024  # Multiple strict de 3 pour base64 sans padding interne
    mv = memoryview(raw_bytes)
    for offset in range(0, len(raw_bytes), chunk_size):
        yield await asyncio.to_thread(base64.b64encode, bytes(mv[offset:offset + chunk_size]))
    yield json_suffix


async def _zero_ram_stream_generator(
    filepath: str, json_prefix: bytes, json_suffix: bytes
) -> AsyncGenerator[bytes, None]:
    yield json_prefix
    chunk_size = 3 * 1024 * 1024
    try:
        import aiofiles
    except ImportError:
        aiofiles = None  # type: ignore[assignment]

    if aiofiles is not None:
        async with aiofiles.open(filepath, "rb") as f:
            while chunk := await f.read(chunk_size):
                yield await asyncio.to_thread(base64.b64encode, chunk)
    else:
        with open(filepath, "rb") as f:
            while chunk := await asyncio.to_thread(f.read, chunk_size):
                yield await asyncio.to_thread(base64.b64encode, chunk)
    yield json_suffix


def prepare_zero_ram_payload(
    payload: dict[str, Any],
) -> tuple[Optional[AsyncGenerator[bytes, None]], Optional[str], Optional[bytes]]:
    """Sérialise en bytes orjson et prépare un flux Zéro-RAM (FILE/MEM) si un marqueur est détecté."""
    raw_bytes = orjson.dumps(payload)
    if b"___ECHO_STREAM_" not in raw_bytes:
        return None, None, raw_bytes
    match = _ZERO_RAM_MARKER_BYTES_RE.search(raw_bytes)
    if not match:
        return None, None, raw_bytes
    mode = match.group(2).decode("ascii")
    target = orjson.loads(b'"' + match.group(3) + b'"')
    prefix = raw_bytes[:match.start()] + match.group(1) + b'"'
    suffix = b'"' + raw_bytes[match.end():]
    if mode == "MEM":
        mem_bytes = _MEM_STREAM_BUFFERS.get(target)
        if mem_bytes is None:
            raise ValueError(f"Buffer mémoire introuvable ou expiré : {target}")
        b64_size = ((len(mem_bytes) + 2) // 3) * 4
        return _zero_ram_memory_generator(mem_bytes, prefix, suffix), str(len(prefix) + b64_size + len(suffix)), None
    b64_size = ((os.path.getsize(target) + 2) // 3) * 4
    return _zero_ram_stream_generator(target, prefix, suffix), str(len(prefix) + b64_size + len(suffix)), None


def prepare_zero_ram_content(
    payload: dict[str, Any],
) -> tuple[Optional[AsyncGenerator[bytes, None]], Optional[str]]:
    """Wrapper rétrocompatible retournant uniquement (generator, content_length)."""
    gen, cl, _ = prepare_zero_ram_payload(payload)
    return gen, cl


async def iter_gemini_sse_events(response: httpx.Response) -> AsyncGenerator[dict[str, Any], None]:
    """Parseur SSE incrémental décodant les trames JSON Gemini complètes ou fragmentées."""
    buffer = ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
    buffered_lines: list[str] = []

    async for chunk in response.aiter_bytes():
        buffer += decoder.decode(chunk, final=False)
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.strip()
            if line.startswith("data:"):
                payload_part = line[5:].strip()
                if payload_part == "[DONE]":
                    return
                buffered_lines.append(payload_part)
            elif line == "" and buffered_lines:
                full_json_str = "\n".join(buffered_lines)
                buffered_lines = []
                try:
                    data = orjson.loads(full_json_str)
                    if isinstance(data, dict):
                        yield data
                except orjson.JSONDecodeError:
                    buffered_lines = [full_json_str]

    buffer += decoder.decode(b"", final=True)
    last_line = buffer.strip()
    if last_line.startswith("data:"):
        payload_part = last_line[5:].strip()
        if payload_part == "[DONE]":
            return
        buffered_lines.append(payload_part)
    if buffered_lines:
        try:
            data = orjson.loads("\n".join(buffered_lines))
            if isinstance(data, dict):
                yield data
        except orjson.JSONDecodeError:
            pass


def extract_gemini_api_error(data: Any) -> Optional[tuple[int, str, str]]:
    """Extrait (code_http, message, raw_json) si une trame JSON/SSE contient un objet error."""
    if not isinstance(data, dict):
        return None
    target = data.get("response") if isinstance(data.get("response"), dict) else data
    err_obj = target.get("error") or data.get("error")
    if not isinstance(err_obj, dict):
        return None

    raw_code = err_obj.get("code")
    code = 0
    if raw_code is not None and not isinstance(raw_code, bool):
        try:
            code = int(raw_code)
        except (TypeError, ValueError):
            code = 0
    if not code:
        code = ECHO_GOOGLE_RPC_STATUS_TO_HTTP.get(str(err_obj.get("status") or "").upper(), 0)
    msg = str(err_obj.get("message") or err_obj.get("status") or "")
    return (code, msg, orjson.dumps(err_obj).decode("utf-8"))


def extract_gemini_retry_delay(headers: Any = None, error_text: str = "") -> Optional[float]:
    """Extrait le délai Retry-After ou google.rpc.RetryInfo borné à ECHO_RETRY_SERVER_MAX_WAIT_SEC."""
    delay_sec: Optional[float] = None
    if headers:
        ra = headers.get("retry-after") or headers.get("Retry-After")
        if ra:
            try:
                delay_sec = float(str(ra).strip())
            except ValueError:
                pass
    if delay_sec is None and error_text:
        m = _RETRY_DELAY_RE.search(error_text)
        if m:
            val = float(m.group(1))
            delay_sec = (val / 1000.0) if m.group(2) == "ms" else val
    return min(delay_sec, float(ECHO_RETRY_SERVER_MAX_WAIT_SEC)) if (delay_sec and delay_sec > 0) else None


def has_irreversible_gemini_output(data: Any) -> bool:
    """Retourne True dès qu'une trame contient du texte visible non-pensée irréversible."""
    if not isinstance(data, dict):
        return False
    target = data.get("response") if isinstance(data.get("response"), dict) else data
    candidates = target.get("candidates") or data.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        return False
    content = candidates[0].get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return False
    for part in parts:
        if isinstance(part, dict) and "text" in part and not part.get("thought"):
            raw_t = str(part.get("text") or "").replace("<think>", "").replace("</think>", "")
            if "<EPHEMERAL_MESSAGE>" in raw_t or "CRITICAL INSTRUCTION" in raw_t:
                continue
            if raw_t.strip() not in ("", "N", "No", "Non", "None"):
                return True
    return False


def describe_empty_gemini_response(
    data: Optional[dict[str, Any]], lang: Optional[str] = None
) -> dict[str, Any]:
    """Diagnostique une réponse Gemini sans candidat exploitable via clés echo_i18n."""
    empty = {
        "is_prompt_blocked": False, "kind": "empty", "reason": "EMPTY_RESPONSE",
        "raw_message": "", "summary": echo_i18n.t("echo.lib.gemini.empty_response", lang),
    }
    if not isinstance(data, dict):
        return empty
    target = data.get("response") if isinstance(data.get("response"), dict) else data
    pf = target.get("promptFeedback") if isinstance(target.get("promptFeedback"), dict) else None
    if not (isinstance(pf, dict) and pf.get("blockReason")):
        pf = data.get("promptFeedback") if isinstance(data.get("promptFeedback"), dict) else None
    if isinstance(pf, dict) and pf.get("blockReason"):
        reason = str(pf.get("blockReason")).strip()
        return {
            "is_prompt_blocked": True, "kind": "prompt_blocked", "reason": reason,
            "raw_message": str(pf.get("blockReasonMessage") or "").strip(),
            "summary": echo_i18n.t("echo.lib.gemini.prompt_blocked", lang, reason=reason),
        }
    candidates = target.get("candidates") if isinstance(target.get("candidates"), list) else data.get("candidates")
    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
        finish_reason = str(candidates[0].get("finishReason") or "").strip()
        if finish_reason and finish_reason != "STOP":
            return {
                "is_prompt_blocked": False, "kind": "generation_stopped", "reason": finish_reason,
                "raw_message": str(candidates[0].get("finishMessage") or "").strip(),
                "summary": echo_i18n.t("echo.lib.gemini.generation_stopped", lang, reason=finish_reason),
            }
    return empty


def normalize_gemini_usage(raw_usage: dict[str, Any]) -> UsageReport:
    """Convertit usageMetadata Gemini en UsageReport normalisé."""
    src = raw_usage if isinstance(raw_usage, dict) else {}
    prompt = int(src.get("promptTokenCount") or 0)
    cached = int(src.get("cachedContentTokenCount") or 0)
    return UsageReport(
        uncached_input=max(0, prompt - cached),
        cached_input=cached,
        output_text=int(src.get("candidatesTokenCount") or 0),
        output_reasoning=int(src.get("thoughtsTokenCount") or 0),
    )


def normalize_contents_for_gemini(raw_contents: list[Any]) -> list[Any]:
    """Normalise inlineData/mimeType en camelCase, préserve videoMetadata/mediaResolution et exclut les pensées."""
    if not raw_contents:
        return []
    normalized: list[Any] = []
    for msg in raw_contents:
        if not isinstance(msg, dict):
            normalized.append(msg)
            continue
        orig_parts = msg.get("parts")
        if not isinstance(orig_parts, list):
            normalized.append(dict(msg))
            continue
        new_parts: list[Any] = []
        for part in orig_parts:
            if not isinstance(part, dict):
                new_parts.append(part)
                continue
            if part.get("thought"):
                continue
            if "inline_data" in part and isinstance(part["inline_data"], dict):
                d = part["inline_data"]
                new_part = {k: v for k, v in part.items() if k != "inline_data"}
                new_part["inlineData"] = {"mimeType": d.get("mime_type") or d.get("mimeType", "application/octet-stream"), "data": d.get("data", "")}
                new_parts.append(new_part)
            elif "inlineData" in part and isinstance(part["inlineData"], dict) and "mime_type" in part["inlineData"]:
                d = part["inlineData"]
                new_part = dict(part)
                new_part["inlineData"] = {"mimeType": d.get("mime_type") or d.get("mimeType", "application/octet-stream"), "data": d.get("data", "")}
                new_parts.append(new_part)
            else:
                new_parts.append(part)
        if new_parts and msg.get("role") in ("model", "assistant"):
            new_parts = ensure_model_parts_continuity(new_parts)
        if new_parts or not orig_parts:
            normalized.append({**msg, "parts": new_parts})
    return normalized


def _pop_alias(mapping: dict[str, Any], primary: str, fallback: str) -> Any:
    val = mapping.pop(primary, None)
    fb_val = mapping.pop(fallback, None)
    return val if val is not None else fb_val


def build_gemini_generation_config(
    model_spec: ModelSpec,
    requested_thinking: Optional[str] = None,
    thinking_policy: Optional[str] = None,
    turn_boost: bool = False,
    is_fallback: bool = False,
    include_thoughts: Optional[bool] = None,
    requested_max_output: Optional[int] = None,
    response_schema: Union[Type[BaseModel], dict[str, Any], None] = None,
    is_json: bool = False,
    extra_overrides: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Construit generationConfig Gemini strictement borné par ModelSpec."""
    cfg: dict[str, Any] = {}
    override = copy.deepcopy(extra_overrides) if isinstance(extra_overrides, dict) else {}

    override_max_out = _pop_alias(override, "maxOutputTokens", "max_output_tokens")
    override_thinking = _pop_alias(override, "thinkingConfig", "thinking_config")
    override_img = _pop_alias(override, "imageConfig", "image_config")
    override_schema = _pop_alias(override, "responseSchema", "response_schema")
    override_mime = _pop_alias(override, "responseMimeType", "response_mime_type")

    for key, value in override.items():
        if key in _RESERVED_OVERRIDE_KEYS:
            continue
        if key in _SAMPLING_ALIAS_MAP:
            canon = _SAMPLING_ALIAS_MAP[key]
            if canon in model_spec.sampling_params:
                cfg[canon] = value
            continue
        cfg[key] = value

    # Si max_output_tokens est None (ex: nano-banana-3), maxOutputTokens est proscrit.
    if model_spec.max_output_tokens is not None:
        cands = [
            int(v)
            for v in (requested_max_output, override_max_out, model_spec.max_output_tokens)
            if v is not None and not isinstance(v, bool)
        ]
        cfg["maxOutputTokens"] = min(cands)

    role_modalities = model_spec.role_params.get("response_modalities")
    if role_modalities and "responseModalities" not in cfg:
        cfg["responseModalities"] = list(role_modalities)

    if model_spec.thinking is not None:
        req_lvl = requested_thinking if requested_thinking is not None else (
            override_thinking.get("thinkingLevel") if isinstance(override_thinking, dict) else None
        )
        clean_req = str(req_lvl).strip() if req_lvl is not None else ""
        has_default = bool((model_spec.thinking.default_level or "").strip())
        if clean_req or has_default:
            resolved = model_spec.thinking.resolve(
                requested_level=(clean_req or None),
                policy=thinking_policy,
                boost=turn_boost,
                is_fallback_cascade=is_fallback,
            )
            if resolved is not None:
                t_cfg: dict[str, Any] = (
                    {"thinkingLevel": resolved} if model_spec.thinking.mode == "levels" else {"thinkingBudget": resolved}
                )
                if include_thoughts is not None:
                    t_cfg["includeThoughts"] = bool(include_thoughts)
                elif isinstance(override_thinking, dict) and "includeThoughts" in override_thinking:
                    t_cfg["includeThoughts"] = bool(override_thinking["includeThoughts"])
                cfg["thinkingConfig"] = t_cfg

    base_img = model_spec.role_params.get("default_image_config")
    if isinstance(base_img, dict) or isinstance(override_img, dict):
        merged_img = copy.deepcopy(base_img) if isinstance(base_img, dict) else {}
        if isinstance(override_img, dict):
            merged_img.update(override_img)
        cfg["imageConfig"] = merged_img

    effective_schema = response_schema if response_schema is not None else override_schema
    if effective_schema is not None:
        norm_schema = normalize_response_schema(effective_schema)
        if norm_schema is not None:
            cfg["responseSchema"] = norm_schema
            cfg["responseMimeType"] = "application/json"
    elif is_json:
        cfg["responseMimeType"] = "application/json"
    elif override_mime:
        cfg["responseMimeType"] = override_mime
    return cfg


_GEMINI_THINKING_ERR_MARKERS = (
    "not supported", "unsupported", "invalid",
    "thinkinglevel", "thinking_level", "thinkingconfig", "thinking_config",
    "thinkingbudget", "thinking_budget",
)


def merge_gemini_gen_overrides(base: Any, override: Any) -> dict[str, Any]:
    """Fusionne generationConfig en préservant les sous-clés de imageConfig."""
    merged = dict(base or {})
    if isinstance(override, dict):
        base_img = merged.get("imageConfig")
        for key, value in override.items():
            if key == "imageConfig" and isinstance(value, dict) and isinstance(base_img, dict):
                merged["imageConfig"] = {**base_img, **value}
            else:
                merged[key] = value
    return merged


def is_gemini_thinking_error(status_code: int, err_text: str) -> bool:
    """Retourne True si l'erreur HTTP 400 concerne le support ou la validité de thinking."""
    if status_code != 400:
        return False
    low = (err_text or "").lower()
    return "thinking" in low and any(marker in low for marker in _GEMINI_THINKING_ERR_MARKERS)


def load_gemini_model_thinking_supported(db: Any, user_id: str, model_id: str) -> Optional[bool]:
    """Lit model_meta:<model_id>.thinking_supported en engine_kv si stocké en booléen."""
    if db is None or not user_id or not model_id:
        return None
    try:
        raw = db.get_kv(user_id, f"model_meta:{model_id}")
        val = orjson.loads(raw) if isinstance(raw, (str, bytes)) and raw else raw
    except Exception:
        return None
    if isinstance(val, dict) and isinstance(val.get("thinking_supported"), bool):
        return val["thinking_supported"]
    return None


def persist_gemini_thinking_unsupported(db: Any, user_id: str, model_id: str) -> None:
    """Persiste thinking_supported=False dans model_meta:<model_id> (fusion non destructive)."""
    if db is None or not user_id or not model_id:
        return
    key = f"model_meta:{model_id}"
    try:
        raw = db.get_kv(user_id, key)
        try:
            existing = orjson.loads(raw) if isinstance(raw, (str, bytes)) and raw else raw
        except Exception:
            existing = None
        merged = dict(existing) if isinstance(existing, dict) else {}
        merged["thinking_supported"] = False
        merged["updated_at"] = time.time()
        db.set_kv(user_id, key, orjson.dumps(merged).decode("utf-8"))
    except Exception:
        pass


def maybe_strip_gemini_thinking(
    model_spec: ModelSpec,
    *,
    db: Any = None,
    user_id: str = "",
    discovered_meta: Optional[dict[str, Any]] = None,
) -> ModelSpec:
    """Retire thinking du ModelSpec si la découverte ou engine_kv indique thinking_supported=False."""
    if model_spec.thinking is None:
        return model_spec
    if isinstance(discovered_meta, dict) and discovered_meta.get("thinking_supported") is False:
        return dataclasses.replace(model_spec, thinking=None)
    if db is not None and user_id and load_gemini_model_thinking_supported(db, user_id, model_spec.id) is False:
        return dataclasses.replace(model_spec, thinking=None)
    return model_spec


def try_degrade_gemini_thinking(
    model_spec: ModelSpec,
    body: dict[str, Any],
    err_text: str,
    *,
    db: Any,
    user_id: str,
    already_degraded: bool,
    label: str,
    committed: bool = False,
) -> tuple[ModelSpec, bool]:
    """Retire thinking et persiste l'incompatibilité sur HTTP 400 éligible, sinon lève FatalAPIError."""
    if (
        not already_degraded
        and not committed
        and model_spec.thinking is not None
        and "thinkingConfig" in (body.get("generationConfig") or {})
        and is_gemini_thinking_error(400, err_text)
    ):
        persist_gemini_thinking_unsupported(db, user_id, model_spec.id)
        return dataclasses.replace(model_spec, thinking=None), True
    raise FatalAPIError(f"{label}: {err_text}")
