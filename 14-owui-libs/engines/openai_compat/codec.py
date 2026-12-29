# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO OpenAI Compatible Codec
author: Wilfried BARNAVON
version: 6.69.16.1
description: Conversion bidirectionnelle entre le format interne ECHO et le protocole OpenAI Chat Completions (SSE inclus).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.16.1: Réutilisation SSOT de convert_declarations_to_openai_tools() depuis ..base (suppression de _convert_tools local).
# 6.69.15.1: Ajout apply_openai_reasoning_meta() et utilisation de ThinkingSpec.choose_effective_level().
# 6.65.3.2: Support distinct 'none' dans _REASONING_EFFORT_MAP et isolation unsupported_efforts dans degrade_reasoning_meta().
# 6.65.3.1: Ajout format_openai_response_schema() (dépliage Pydantic + additionalProperties: false sur objets).
# 6.64.0.1: Emission opt-in max_tokens via min(maxOutputTokens, requested_max_output) et garde toolCallTruncated sur MAX_TOKENS.

import dataclasses
from typing import Any, Optional

import orjson

from ..base import convert_declarations_to_openai_tools, unwrap_response_schema
from ..specs import ModelSpec, UsageReport

_REASONING_EFFORT_MAP: dict[str, str] = {
    "none": "none",
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
}

_FINISH_REASON_MAP: dict[str, str] = {
    "stop": "STOP",
    "length": "MAX_TOKENS",
    "tool_calls": "STOP",
    "content_filter": "SAFETY",
}


def apply_openai_reasoning_meta(model_spec: ModelSpec, meta: Optional[dict[str, Any]]) -> ModelSpec:
    """Applique reasoning_supported/unsupported_efforts au ModelSpec (retrait ou élagage de 'none')."""
    if model_spec.thinking is None or not isinstance(meta, dict):
        return model_spec
    if meta.get("reasoning_supported") is False:
        return dataclasses.replace(model_spec, thinking=None)
    if "none" in (meta.get("unsupported_efforts") or ()) and "none" in model_spec.thinking.mapping:
        new_map = {k: v for k, v in model_spec.thinking.mapping.items() if k != "none"}
        if not new_map:
            return dataclasses.replace(model_spec, thinking=None)
        new_t = dataclasses.replace(model_spec.thinking, mapping=new_map)
        if (new_t.default_level or "").strip().lower() == "none":
            sup = new_t._supported_levels()
            new_t = dataclasses.replace(new_t, default_level=new_t._clamp_to_supported("medium", sup) if sup else "")
        return dataclasses.replace(model_spec, thinking=new_t)
    return model_spec


def resolve_openai_reasoning_effort(level: Optional[str], meta: Optional[dict[str, Any]]) -> Optional[str]:
    """Mappe le niveau ECHO vers `reasoning_effort` OpenAI, ou None si désactivé/non supporté."""
    if isinstance(meta, dict) and meta.get("reasoning_supported") is False:
        return None
    if not level:
        return None
    lvl = str(level).strip().lower()
    if not lvl:
        return None
    eff = _REASONING_EFFORT_MAP.get(lvl)
    if eff == "none" and isinstance(meta, dict) and "none" in (meta.get("unsupported_efforts") or ()):
        return None
    return eff


def degrade_reasoning_meta(
    meta: Optional[dict[str, Any]],
    attempted_effort: Optional[str] = None,
) -> tuple[dict[str, Any], bool]:
    """Isole un rejet de 'none' dans unsupported_efforts, sinon marque reasoning_supported=False."""
    new_meta: dict[str, Any] = dict(meta) if isinstance(meta, dict) else {}
    if attempted_effort == "none":
        raw_unsup = new_meta.get("unsupported_efforts")
        unsup = list(raw_unsup) if isinstance(raw_unsup, (list, tuple, set)) else []
        if "none" in unsup:
            return new_meta, False
        unsup.append("none")
        new_meta["unsupported_efforts"] = unsup
        return new_meta, True
    if new_meta.get("reasoning_supported") is False:
        return new_meta, False
    new_meta["reasoning_supported"] = False
    return new_meta, True


def _map_finish_reason(raw_reason: Any) -> Optional[str]:
    if not raw_reason:
        return None
    key = str(raw_reason).strip()
    if not key:
        return None
    return _FINISH_REASON_MAP.get(key.lower(), key.upper())


def _try_parse_json_args(raw_args: Any) -> tuple[Optional[dict[str, Any]], bool]:
    if isinstance(raw_args, dict):
        return raw_args, True
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}, True
        try:
            parsed = orjson.loads(stripped)
        except ValueError:
            return None, False
        return (parsed, True) if isinstance(parsed, dict) else (None, False)
    return {}, True


def _parse_json_args(raw_args: Any) -> dict[str, Any]:
    parsed, ok = _try_parse_json_args(raw_args)
    return parsed if ok and parsed is not None else {}


def _flush_turn_message(
    messages: list[dict[str, Any]],
    role: str,
    texts: list[str],
    images: list[tuple[str, str]],
    tool_calls: list[dict[str, Any]],
) -> None:
    if not texts and not images and not tool_calls:
        return

    if role == "assistant":
        joined = "\n".join(texts)
        msg: dict[str, Any] = {"role": "assistant"}
        if tool_calls:
            msg["content"] = joined if joined else None
            msg["tool_calls"] = list(tool_calls)
        else:
            msg["content"] = joined
        messages.append(msg)
    elif images:
        blocks: list[dict[str, Any]] = []
        if texts:
            blocks.append({"type": "text", "text": "\n".join(texts)})
        for mime, data in images:
            blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})
        messages.append({"role": "user", "content": blocks})
    else:
        messages.append({"role": "user", "content": "\n".join(texts)})

    texts.clear()
    images.clear()
    tool_calls.clear()


def _extract_generation_params(
    payload: dict[str, Any],
    gen_config_override: Optional[dict[str, Any]],
    requested_max_output: Optional[int] = None,
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if isinstance(payload.get("generationConfig"), dict):
        merged.update(payload["generationConfig"])
    if isinstance(gen_config_override, dict):
        merged.update(gen_config_override)

    params: dict[str, Any] = {}
    key_map = (
        ("temperature", "temperature"),
        ("topP", "top_p"),
    )
    for src_key, dst_key in key_map:
        if merged.get(src_key) is not None:
            params[dst_key] = merged[src_key]
    out_cands = [
        int(v)
        for v in (merged.get("maxOutputTokens"), requested_max_output)
        if v is not None and not isinstance(v, bool)
    ]
    if out_cands:
        params["max_tokens"] = min(out_cands)
    return params


def format_openai_response_schema(schema: Any) -> Optional[dict[str, Any]]:
    """Traduit un contrat Pydantic ou JSON Schema pour response_format.json_schema OpenAI."""
    unwrapped = unwrap_response_schema(schema)
    if not isinstance(unwrapped, dict) or not unwrapped:
        return None

    def _seal_objects(node: Any) -> Any:
        if isinstance(node, list):
            return [_seal_objects(item) for item in node]
        if not isinstance(node, dict):
            return node
        out = {k: _seal_objects(v) for k, v in node.items()}
        if out.get("type") == "object" and isinstance(out.get("properties"), dict):
            out.setdefault("additionalProperties", False)
        return out

    return _seal_objects(unwrapped)


def echo_payload_to_openai_body(
    model_tag: str,
    payload: dict[str, Any],
    model_spec: ModelSpec,
    *,
    requested_max_output: Optional[int] = None,
    requested_thinking: Optional[str] = None,
    thinking_policy: Optional[str] = None,
    turn_boost: bool = False,
    is_fallback: bool = False,
    is_json: bool = False,
    response_schema: Any = None,
    gen_config_override: Optional[dict[str, Any]] = None,
    stream: bool = False,
    model_meta: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], Optional[str]]:
    """Traduit un payload interne ECHO en corps JSON OpenAI /chat/completions et retourne (body, sent_reasoning_effort)."""
    messages: list[dict[str, Any]] = []

    sys_inst = payload.get("systemInstruction")
    if isinstance(sys_inst, dict) and isinstance(sys_inst.get("parts"), list):
        sys_texts = [
            str(p["text"])
            for p in sys_inst["parts"]
            if isinstance(p, dict) and not p.get("thought") and p.get("text") is not None
        ]
        sys_content = "\n".join(sys_texts)
        if sys_content:
            messages.append({"role": "system", "content": sys_content})

    # File FIFO par nom de fonction pour corréler les functionResponse sans id explicite.
    pending_call_ids: dict[str, list[str]] = {}
    call_counter = 0

    for turn in (payload.get("contents") or []):
        if not isinstance(turn, dict):
            continue
        role = "assistant" if turn.get("role") == "model" else "user"
        texts: list[str] = []
        images: list[tuple[str, str]] = []
        tool_calls: list[dict[str, Any]] = []
        for part in (turn.get("parts") or []):
            if not isinstance(part, dict) or part.get("thought"):
                continue
            if "functionResponse" in part and isinstance(part["functionResponse"], dict):
                _flush_turn_message(messages, role, texts, images, tool_calls)
                fr = part["functionResponse"]
                fr_name = str(fr.get("name") or "")
                explicit_id = str(fr.get("id") or "").strip()
                queue = pending_call_ids.get(fr_name)
                if explicit_id:
                    cid = explicit_id
                    if queue and explicit_id in queue:
                        queue.remove(explicit_id)
                elif queue:
                    cid = queue.pop(0)
                else:
                    cid = f"call_{call_counter}_{fr_name}"
                    call_counter += 1
                resp_payload = fr.get("response")
                if resp_payload is None:
                    resp_payload = {}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": cid,
                        "content": orjson.dumps(resp_payload).decode("utf-8"),
                    }
                )
            elif "text" in part and part["text"] is not None:
                texts.append(str(part["text"]))
            elif "inlineData" in part or "inline_data" in part:
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict):
                    data = str(inline.get("data") or "").strip()
                    if data:
                        mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png").strip()
                        images.append((mime, data))
            elif "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                fc_name = str(fc.get("name") or "")
                explicit_id = str(fc.get("id") or "").strip()
                if explicit_id:
                    cid = explicit_id
                else:
                    cid = f"call_{call_counter}_{fc_name}"
                    call_counter += 1
                pending_call_ids.setdefault(fc_name, []).append(cid)
                args_obj = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                tool_calls.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": fc_name,
                            "arguments": orjson.dumps(args_obj).decode("utf-8"),
                        },
                    }
                )
        _flush_turn_message(messages, role, texts, images, tool_calls)

    body: dict[str, Any] = {
        "model": model_tag,
        "messages": messages,
    }

    tools = convert_declarations_to_openai_tools(payload.get("tools"))
    if tools:
        body["tools"] = tools

    body.update(_extract_generation_params(payload, gen_config_override, requested_max_output))

    norm_schema = format_openai_response_schema(response_schema)
    if isinstance(norm_schema, dict) and norm_schema:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "echo_response", "schema": norm_schema},
        }
    elif is_json:
        body["response_format"] = {"type": "json_object"}

    sent_reasoning_effort: Optional[str] = None
    if model_spec.thinking is not None:
        level = model_spec.thinking.choose_effective_level(
            requested_level=requested_thinking,
            policy=thinking_policy,
            boost=turn_boost,
            is_fallback_cascade=is_fallback,
        )
        eff = resolve_openai_reasoning_effort(level, model_meta)
        if eff is not None:
            body["reasoning_effort"] = eff
            sent_reasoning_effort = eff

    if stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}

    return body, sent_reasoning_effort


def extract_openai_usage(raw_usage: Any) -> Optional[UsageReport]:
    """Convertit un bloc `usage` OpenAI en UsageReport normalisé."""
    if not isinstance(raw_usage, dict) or not raw_usage:
        return None
    prompt_tokens = int(raw_usage.get("prompt_tokens") or 0)
    prompt_details = raw_usage.get("prompt_tokens_details")
    cached = int(prompt_details.get("cached_tokens") or 0) if isinstance(prompt_details, dict) else 0
    uncached_input = max(0, prompt_tokens - cached)

    completion_tokens = int(raw_usage.get("completion_tokens") or 0)
    comp_details = raw_usage.get("completion_tokens_details")
    reasoning = int(comp_details.get("reasoning_tokens") or 0) if isinstance(comp_details, dict) else 0
    output_text = max(0, completion_tokens - reasoning)

    return UsageReport(
        uncached_input=uncached_input,
        cached_input=max(0, cached),
        output_text=output_text,
        output_reasoning=max(0, reasoning),
    )


def openai_response_to_echo(raw: dict[str, Any]) -> tuple[dict[str, Any], Optional[UsageReport]]:
    """Convertit une réponse OpenAI /chat/completions (non-stream) au format ECHO normalisé."""
    choices = raw.get("choices") if isinstance(raw, dict) and isinstance(raw.get("choices"), list) else []
    first = choices[0] if choices and isinstance(choices[0], dict) else {}
    msg = first.get("message") if isinstance(first.get("message"), dict) else {}

    parts: list[dict[str, Any]] = []
    reasoning = msg.get("reasoning_content") or msg.get("reasoning")
    if reasoning:
        parts.append({"thought": True, "text": str(reasoning)})

    content = msg.get("content")
    if content:
        parts.append({"text": str(content)})

    finish_reason = _map_finish_reason(first.get("finish_reason"))
    had_truncated = False
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        for idx, tc in enumerate(tool_calls):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            name = str(fn.get("name") or "")
            args_parsed, ok = _try_parse_json_args(fn.get("arguments"))
            if finish_reason == "MAX_TOKENS" and not ok:
                had_truncated = True
                continue
            args = args_parsed if ok and args_parsed is not None else {}
            call_id = str(tc.get("id") or f"call_{idx}_{name}")
            parts.append({"functionCall": {"id": call_id, "name": name, "args": args}})

    candidate: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
    if finish_reason:
        candidate["finishReason"] = finish_reason
    if had_truncated:
        candidate["toolCallTruncated"] = True

    echo_dict: dict[str, Any] = {"candidates": [candidate]}
    usage = extract_openai_usage(raw.get("usage") if isinstance(raw, dict) else None)
    if usage is not None:
        echo_dict["usageMetadata"] = usage.to_legacy_gemini_usage()
    return echo_dict, usage


class OpenAIStreamParser:
    """Parseur incrémental SSE OpenAI /chat/completions réassemblant les fragments de `tool_calls`."""

    def __init__(self) -> None:
        self._pending_tool_calls: dict[int, dict[str, str]] = {}
        self._flushed_calls: bool = False

    def _flush_tool_calls(self, *, is_truncated: bool = False) -> tuple[list[dict[str, Any]], bool]:
        parts: list[dict[str, Any]] = []
        had_truncated = False
        for idx in sorted(self._pending_tool_calls):
            entry = self._pending_tool_calls[idx]
            name = entry["name"]
            call_id = entry["id"] or f"call_{idx}_{name}"
            args_parsed, ok = _try_parse_json_args(entry["arguments"])
            if is_truncated and not ok:
                had_truncated = True
                continue
            args = args_parsed if ok and args_parsed is not None else {}
            parts.append({"functionCall": {"id": call_id, "name": name, "args": args}})
        self._pending_tool_calls.clear()
        self._flushed_calls = True
        return parts, had_truncated

    def feed_line(self, line: str) -> Optional[tuple[dict[str, Any], Optional[UsageReport]]]:
        """Consomme une ligne SSE et retourne (chunk_echo, usage_si_present) ou None."""
        clean = str(line or "").strip()
        if not clean or clean.startswith(":"):
            return None
        if not clean.startswith("data:"):
            return None
        payload = clean[5:].strip()
        if not payload:
            return None
        if payload == "[DONE]":
            if self._pending_tool_calls:
                parts, had_truncated = self._flush_tool_calls()
                cand: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
                if had_truncated:
                    cand["toolCallTruncated"] = True
                return ({"candidates": [cand]}, None)
            return None

        raw = orjson.loads(payload)
        if not isinstance(raw, dict):
            return None
        if raw.get("error"):
            raise RuntimeError(str(raw["error"]))

        usage = extract_openai_usage(raw.get("usage"))
        choices = raw.get("choices") if isinstance(raw.get("choices"), list) else []
        parts: list[dict[str, Any]] = []
        finish_reason: Optional[str] = None
        had_truncated = False

        if choices and isinstance(choices[0], dict):
            first = choices[0]
            delta = first.get("delta") if isinstance(first.get("delta"), dict) else {}

            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if reasoning:
                parts.append({"thought": True, "text": str(reasoning)})

            content = delta.get("content")
            if content:
                parts.append({"text": str(content)})

            delta_calls = delta.get("tool_calls")
            if isinstance(delta_calls, list):
                for tc in delta_calls:
                    if not isinstance(tc, dict):
                        continue
                    idx = int(tc.get("index") or 0)
                    acc = self._pending_tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        acc["id"] = str(tc["id"])
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    if fn.get("name"):
                        acc["name"] = str(fn["name"])
                    if fn.get("arguments"):
                        acc["arguments"] += str(fn["arguments"])
                    self._flushed_calls = False

            finish_reason = _map_finish_reason(first.get("finish_reason"))
            if finish_reason and self._pending_tool_calls:
                flushed_parts, had_truncated = self._flush_tool_calls(
                    is_truncated=(finish_reason == "MAX_TOKENS"),
                )
                parts.extend(flushed_parts)

        if not parts and not had_truncated and finish_reason is None and usage is None:
            return None

        if not parts and not had_truncated and finish_reason is None and usage is not None:
            return ({"usageMetadata": usage.to_legacy_gemini_usage()}, usage)

        candidate: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
        if finish_reason:
            candidate["finishReason"] = finish_reason
        if had_truncated:
            candidate["toolCallTruncated"] = True
        chunk: dict[str, Any] = {"candidates": [candidate]}
        if usage is not None:
            chunk["usageMetadata"] = usage.to_legacy_gemini_usage()
        return chunk, usage
