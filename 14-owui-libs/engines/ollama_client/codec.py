# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Ollama Client Codec
author: Wilfried BARNAVON
version: 6.65.3.2
description: Conversion bidirectionnelle entre le format interne ECHO et le protocole natif Ollama /api/chat.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.3.2: Séparation stricte de 'none' et des niveaux actifs (hors clamp vers 'none') dans resolve_ollama_think_value().
# 6.65.3.1: Support direct des contrats Pydantic via unwrap_response_schema dans echo_payload_to_ollama_body().
# 6.64.0.1: Emission opt-in de options.num_predict via min(maxOutputTokens, requested_max_output).
# 6.58.0.1: Création codec bidirectionnel ECHO <-> Ollama /api/chat, streaming NDJSON et dégradation think.

from typing import Any, Optional

import orjson

from ..base import unwrap_response_schema
from ..specs import ModelSpec, UsageReport

_CANONICAL_THINK_ORDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "max", "xhigh")
_CANONICAL_THINK_RANK: dict[str, int] = {name: idx for idx, name in enumerate(_CANONICAL_THINK_ORDER)}
_DONE_REASON_MAP: dict[str, str] = {
    "stop": "STOP",
    "length": "MAX_TOKENS",
}


def resolve_ollama_think_value(level: Optional[str], meta: Optional[dict[str, Any]]) -> tuple[bool, Any]:
    """Calcule (should_send, wire_value) pour le champ Ollama `think` selon les métadonnées modèle."""
    if not level:
        return False, None
    lvl = str(level).strip().lower()
    if not lvl:
        return False, None

    meta_dict = meta if isinstance(meta, dict) else {}
    values = meta_dict.get("thinking_values")
    if isinstance(values, list) and values:
        if all(isinstance(v, bool) for v in values):
            if lvl == "none":
                return (True, False) if False in values else (False, None)
            if True in values:
                return True, True
            return True, values[0]

        str_vals = [str(v).strip().lower() for v in values if isinstance(v, str) and str(v).strip()]
        if str_vals:
            if lvl == "none":
                return (True, "none") if "none" in str_vals else (False, None)
            if lvl == "minimal":
                desired = "low"
            elif lvl == "xhigh":
                desired = "max" if "max" in str_vals else "high"
            else:
                desired = lvl
            if desired in str_vals:
                return True, desired
            active_vals = [v for v in str_vals if v != "none"] or str_vals
            ranked = [v for v in active_vals if v in _CANONICAL_THINK_RANK]
            if ranked and desired in _CANONICAL_THINK_RANK:
                target_rank = _CANONICAL_THINK_RANK[desired]
                chosen = min(ranked, key=lambda v: (abs(_CANONICAL_THINK_RANK[v] - target_rank), _CANONICAL_THINK_RANK[v]))
                return True, chosen
            return True, active_vals[0]

    caps = meta_dict.get("capabilities")
    if values is None and isinstance(caps, list) and "thinking" in caps:
        return True, (lvl != "none")

    return False, None


def degrade_think_meta(meta: Optional[dict[str, Any]], attempted_value: Any) -> tuple[dict[str, Any], bool]:
    """Dégrade progressivement les métadonnées thinking après un rejet HTTP 400 lié à `think`."""
    new_meta: dict[str, Any] = dict(meta) if isinstance(meta, dict) else {}
    if isinstance(new_meta.get("capabilities"), list):
        new_meta["capabilities"] = list(new_meta["capabilities"])
    if isinstance(new_meta.get("thinking_values"), list):
        new_meta["thinking_values"] = list(new_meta["thinking_values"])

    if isinstance(attempted_value, str):
        new_meta["thinking_values"] = [False, True]
        return new_meta, True
    if isinstance(attempted_value, bool):
        new_meta["thinking_values"] = []
        caps = new_meta.get("capabilities")
        if isinstance(caps, list):
            new_meta["capabilities"] = [c for c in caps if c != "thinking"]
        return new_meta, True
    return new_meta, False


def _flush_turn_message(
    messages: list[dict[str, Any]],
    role: str,
    texts: list[str],
    images: list[str],
    tool_calls: list[dict[str, Any]],
) -> None:
    if not texts and not images and not tool_calls:
        return
    msg: dict[str, Any] = {"role": role, "content": "\n".join(texts)}
    if images:
        msg["images"] = list(images)
    if tool_calls:
        msg["tool_calls"] = list(tool_calls)
    messages.append(msg)
    texts.clear()
    images.clear()
    tool_calls.clear()


def _convert_tools(raw_tools: Any) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    if not isinstance(raw_tools, list):
        return converted
    for entry in raw_tools:
        if not isinstance(entry, dict):
            continue
        decls = entry.get("functionDeclarations")
        if not isinstance(decls, list):
            continue
        for decl in decls:
            if not isinstance(decl, dict) or not decl.get("name"):
                continue
            fn_obj: dict[str, Any] = {"name": str(decl["name"])}
            if decl.get("description") is not None:
                fn_obj["description"] = str(decl["description"])
            if isinstance(decl.get("parameters"), dict):
                fn_obj["parameters"] = decl["parameters"]
            converted.append({"type": "function", "function": fn_obj})
    return converted


def _build_ollama_options(
    payload: dict[str, Any],
    gen_config_override: Optional[dict[str, Any]],
    effective_num_ctx: Optional[int],
    requested_max_output: Optional[int] = None,
) -> dict[str, Any]:
    merged_gen: dict[str, Any] = {}
    if isinstance(payload.get("generationConfig"), dict):
        merged_gen.update(payload["generationConfig"])
    if isinstance(gen_config_override, dict):
        merged_gen.update(gen_config_override)

    ollama_opts: dict[str, Any] = {}
    key_map = (
        ("temperature", "temperature"),
        ("topP", "top_p"),
        ("topK", "top_k"),
    )
    for src_key, dst_key in key_map:
        if merged_gen.get(src_key) is not None:
            ollama_opts[dst_key] = merged_gen[src_key]
    out_cands = [
        int(v)
        for v in (merged_gen.get("maxOutputTokens"), requested_max_output)
        if v is not None and not isinstance(v, bool)
    ]
    if out_cands:
        ollama_opts["num_predict"] = min(out_cands)
    if isinstance(effective_num_ctx, int) and not isinstance(effective_num_ctx, bool) and effective_num_ctx > 0:
        ollama_opts["num_ctx"] = effective_num_ctx
    return ollama_opts


def echo_payload_to_ollama_body(
    model_tag: str,
    model_spec: ModelSpec,
    payload: dict[str, Any],
    *,
    stream: bool = False,
    options: Optional[dict[str, Any]] = None,
    effective_num_ctx: Optional[int] = None,
    requested_max_output: Optional[int] = None,
    requested_thinking: Optional[str] = None,
    thinking_policy: Optional[str] = None,
    turn_boost: bool = False,
    is_fallback: bool = False,
    is_json: bool = False,
    response_schema: Any = None,
    gen_config_override: Optional[dict[str, Any]] = None,
    model_meta: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], Optional[Any]]:
    """Traduit un payload interne ECHO en corps JSON Ollama /api/chat et retourne (body, sent_think)."""
    messages: list[dict[str, Any]] = []

    sys_inst = payload.get("systemInstruction")
    if isinstance(sys_inst, dict) and isinstance(sys_inst.get("parts"), list):
        sys_texts = [
            str(p["text"])
            for p in sys_inst["parts"]
            if isinstance(p, dict) and not p.get("thought") and "text" in p and p["text"] is not None
        ]
        sys_content = "\n".join(sys_texts)
        if sys_content:
            messages.append({"role": "system", "content": sys_content})

    for turn in (payload.get("contents") or []):
        if not isinstance(turn, dict):
            continue
        role = "assistant" if turn.get("role") == "model" else "user"
        texts: list[str] = []
        images: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for part in (turn.get("parts") or []):
            if not isinstance(part, dict) or part.get("thought"):
                continue
            if "functionResponse" in part and isinstance(part["functionResponse"], dict):
                # Respecte l'ordre exact des parts avant d'émettre le message tool.
                _flush_turn_message(messages, role, texts, images, tool_calls)
                fr = part["functionResponse"]
                resp_payload = fr.get("response")
                if resp_payload is None:
                    resp_payload = {}
                messages.append(
                    {
                        "role": "tool",
                        "tool_name": str(fr.get("name") or ""),
                        "content": orjson.dumps(resp_payload).decode("utf-8"),
                    }
                )
            elif "text" in part and part["text"] is not None:
                texts.append(str(part["text"]))
            elif "inlineData" in part and isinstance(part["inlineData"], dict):
                data = part["inlineData"].get("data")
                if data:
                    images.append(str(data))
            elif "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                tool_calls.append(
                    {
                        "function": {
                            "name": str(fc.get("name") or ""),
                            "arguments": dict(fc.get("args") or {}),
                        }
                    }
                )
        _flush_turn_message(messages, role, texts, images, tool_calls)

    body: dict[str, Any] = {
        "model": model_tag,
        "messages": messages,
        "stream": bool(stream),
    }

    ollama_tools = _convert_tools(payload.get("tools"))
    if ollama_tools:
        body["tools"] = ollama_tools

    norm_schema = unwrap_response_schema(response_schema)
    if isinstance(norm_schema, dict) and norm_schema:
        body["format"] = norm_schema
    elif is_json:
        body["format"] = "json"

    ollama_opts = _build_ollama_options(payload, gen_config_override, effective_num_ctx, requested_max_output)
    if ollama_opts:
        body["options"] = ollama_opts

    raw_opts = options if isinstance(options, dict) else {}
    keep_alive = raw_opts.get("keep_alive")
    if isinstance(keep_alive, str) and keep_alive.strip():
        body["keep_alive"] = keep_alive.strip()

    sent_think: Optional[Any] = None
    if model_spec.thinking is not None:
        level = model_spec.thinking._choose_level(
            requested_level=requested_thinking,
            policy=thinking_policy,
            boost=turn_boost,
            is_fallback_cascade=is_fallback,
        )
        send_flag, wire_val = resolve_ollama_think_value(level, model_meta)
        if send_flag:
            body["think"] = wire_val
            sent_think = wire_val

    return body, sent_think


def _ollama_message_to_parts(msg: dict[str, Any], *, tool_call_prefix: str = "ollama_call") -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if not isinstance(msg, dict):
        return parts

    thinking = msg.get("thinking")
    if thinking:
        parts.append({"thought": True, "text": str(thinking)})

    content = msg.get("content")
    if content:
        parts.append({"text": str(content)})

    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        for idx, tc in enumerate(tool_calls):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):
                args = raw_args
            elif isinstance(raw_args, str) and raw_args.strip():
                try:
                    parsed_args = orjson.loads(raw_args)
                    args = parsed_args if isinstance(parsed_args, dict) else {}
                except ValueError:
                    args = {}
            else:
                args = {}
            call_id = str(tc.get("id") or f"{tool_call_prefix}_{idx}_{name}")
            parts.append({"functionCall": {"id": call_id, "name": name, "args": args}})

    return parts


def _build_usage_and_finish(raw: dict[str, Any]) -> tuple[UsageReport, Optional[str]]:
    prompt_eval = raw.get("prompt_eval_count")
    eval_cnt = raw.get("eval_count")
    usage = UsageReport(
        uncached_input=int(prompt_eval) if isinstance(prompt_eval, (int, float)) else 0,
        cached_input=0,
        output_text=int(eval_cnt) if isinstance(eval_cnt, (int, float)) else 0,
    )
    done_reason_raw = raw.get("done_reason")
    finish_reason: Optional[str] = None
    if done_reason_raw:
        dr = str(done_reason_raw).strip()
        finish_reason = _DONE_REASON_MAP.get(dr.lower(), dr.upper())
    return usage, finish_reason


def ollama_response_to_echo(raw: dict[str, Any]) -> tuple[dict[str, Any], UsageReport]:
    """Convertit une réponse Ollama /api/chat (non-stream) au format ECHO normalisé."""
    msg = raw.get("message") if isinstance(raw.get("message"), dict) else {}
    parts = _ollama_message_to_parts(msg)
    usage, finish_reason = _build_usage_and_finish(raw)
    candidate: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
    if finish_reason:
        candidate["finishReason"] = finish_reason
    return (
        {"candidates": [candidate], "usageMetadata": usage.to_legacy_gemini_usage()},
        usage,
    )


def parse_ollama_ndjson_line(line: str) -> Optional[tuple[dict[str, Any], Optional[UsageReport]]]:
    """Parse une ligne NDJSON Ollama /api/chat et retourne (chunk_echo, usage_si_done) ou None."""
    clean = str(line or "").strip()
    if not clean:
        return None
    raw = orjson.loads(clean)
    if not isinstance(raw, dict):
        return None
    if raw.get("error"):
        raise RuntimeError(str(raw["error"]))

    msg = raw.get("message") if isinstance(raw.get("message"), dict) else {}
    parts = _ollama_message_to_parts(msg)
    is_done = bool(raw.get("done") is True)
    if not parts and not is_done:
        return None

    candidate: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
    chunk: dict[str, Any] = {"candidates": [candidate]}
    usage: Optional[UsageReport] = None
    if is_done:
        usage, finish_reason = _build_usage_and_finish(raw)
        if finish_reason:
            candidate["finishReason"] = finish_reason
        chunk["usageMetadata"] = usage.to_legacy_gemini_usage()
    return chunk, usage
