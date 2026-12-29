# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Side-Chat Engine
author: Wilfried BARNAVON
version: 6.69.17.2
description: Moteur d'exécution des Side-Chats éphémères (streaming multi-moteurs,
    whitelist RO stricte, PCD, synthèse et fusion MPSI).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.17.2: Retrait get_generation_config/generationConfig, résolution binding au-delà du round 0, garde has_active_credentials sur adapt_cognition et thinking_level (avec users_root) dans side_chat_turn.
# 6.69.15.1: Résolution thinkingConfig via model_spec.thinking.choose_effective_level() et include_thoughts=True dans stream_kw.
# 6.69.13.1: Exclusion du modèle actif dans adapt_cognition (recalcul uniquement sur model_switch), normalisation get_model_identity et refus already_at_target / model_unavailable_policy.  # noqa: E501
# 6.68.12.1: Activation include_thoughts=True dans stream_side_chat_turn() pour exposer les pensées (reasoning) dans le flux SSE Side-Chat.  # noqa: E501
# 6.68.11.1: Retrait de sealed_engine_id_override dans _resolve_router_binding() afin de laisser EchoEngineRouter appliquer la gouvernance Panthéon v2 multi-moteurs sans court-circuit.  # noqa: E501

import asyncio
import inspect
import re
import threading
import time
import uuid
import weakref
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from echo_aec import EchoAEC
from echo_constants import (
    ECHO_COGNITIVE_TOOL_NAME,
    ECHO_SIDE_CHAT_ALLOWED_TOOLS,
    ECHO_SIDE_CHAT_MAX_TOOL_ROUNDS,
    ECHO_TOOL_OUTPUT_PREVIEW_CHARS,
    MODEL_ZEPHYR,
    SIDE_CHAT_ID_PREFIX,
    get_allowed_models,
    get_model_identity,
    parse_model_policy,
)
from echo_core import build_adapt_cognition_decl
from echo_pricing import compute_payg_cost_usd
from echo_prompts import build_side_chat_system_prompt
from echo_state_manager import EchoStateManager
from echo_subagent_hub import build_function_declarations
from echo_telemetry import record_telemetry_event
from engines import EchoEngineRouter
from engines.helpers import resolve_effective_thinking_label
from engines.specs import LANE_INTERACTIVE

SIDE_CHAT_ID_RE = re.compile(r"^side_[a-f0-9]{8,24}$")

_LOCK_GUARD = threading.Lock()
_SIDE_CHAT_LOCKS: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


class SideChatBusyError(RuntimeError):
    """Levée lorsqu'un tour est déjà en cours d'exécution sur le même Side-Chat."""


class SideChatNotFoundError(LookupError):
    """Levée lorsqu'un Side-Chat demandé est introuvable."""


def validate_side_chat_id(side_id: str) -> str:
    """Valide le format strict d'un identifiant de Side-Chat."""
    if not isinstance(side_id, str):
        raise ValueError("Identifiant de Side-Chat invalide.")
    clean = side_id.strip()
    if not SIDE_CHAT_ID_RE.match(clean):
        raise ValueError(f"Identifiant de Side-Chat invalide : '{side_id}'.")
    return clean


def generate_side_chat_id() -> str:
    """Génère un nouvel identifiant de Side-Chat conforme."""
    return f"{SIDE_CHAT_ID_PREFIX}{uuid.uuid4().hex[:12]}"


def get_side_chat_lock(chat_id: str, side_id: str) -> asyncio.Lock:
    """Retourne un verrou asyncio borné par WeakValueDictionary pour (chat_id, side_id)."""
    key = (str(chat_id), str(side_id))
    with _LOCK_GUARD:
        lock = _SIDE_CHAT_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _SIDE_CHAT_LOCKS[key] = lock
        return lock


def _make_state_manager(
    user_id: str, chat_id: str, *, users_root: Optional[str] = None
) -> EchoStateManager:
    return EchoStateManager(user_id, chat_id=chat_id, db_root_dir=users_root)


def resolve_parent_side_chat_config(sm: EchoStateManager) -> Dict[str, Any]:
    """Résout la politique cognitive et le moteur hérités de la session parente."""
    model_policy = sm.get_setting("model_policy") or "AUTO:MODEL_ATHENA"
    mode, cap_model = parse_model_policy(model_policy)
    allowed_models = list(get_allowed_models(model_policy))
    last_model = sm.get_last_active_model()
    sealed_engine_id = str(sm.get_session_engine_id(default="") or "").strip()
    allow_cognition_adapt = mode == "AUTO" and len(allowed_models) > 1

    if mode == "MANUAL":
        start_model = cap_model
    elif last_model and last_model in allowed_models:
        start_model = last_model
    elif MODEL_ZEPHYR in allowed_models:
        start_model = MODEL_ZEPHYR
    else:
        start_model = allowed_models[0]

    return {
        "model_policy": model_policy,
        "mode": mode,
        "allowed_models": allowed_models,
        "active_model": start_model,
        "engine_id": sealed_engine_id,
        "allow_cognition_adapt": allow_cognition_adapt,
    }


def list_side_chats(
    user_id: str,
    chat_id: str,
    *,
    users_root: Optional[str] = None,
    purge_expired: bool = True,
) -> List[Dict[str, Any]]:
    """Liste les Side-Chats actifs d'une session (avec purge TTL optionnelle)."""
    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    if purge_expired:
        sm.purge_expired_side_chats()
    return sm.list_side_chats()


def create_side_chat(
    user_id: str,
    chat_id: str,
    *,
    title: str = "",
    users_root: Optional[str] = None,
) -> Dict[str, Any]:
    """Crée un nouveau Side-Chat rattaché à la session parente."""
    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    cfg = resolve_parent_side_chat_config(sm)
    side_id = generate_side_chat_id()
    now = int(time.time())
    meta: Dict[str, Any] = {
        "side_id": side_id,
        "title": (title or "").strip()[:120],
        "created_at": now,
        "updated_at": now,
        "active_model": cfg["active_model"],
        "model_policy": cfg["model_policy"],
    }
    if not sm.save_side_chat_meta(side_id, meta):
        raise RuntimeError(
            "Échec de persistance des métadonnées du Side-Chat "
            f"'{side_id}'."
        )
    return {
        **meta,
        "engine_id": cfg["engine_id"],
        "allow_cognition_adapt": cfg["allow_cognition_adapt"],
    }


def _extract_tool_statuses(steps: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Indexe les statuts functionResponse dans l'ordre chronologique pour rattachement UI."""
    statuses: List[Dict[str, str]] = []
    for step in steps:
        parts = step.get("parts") or []
        for part in parts:
            if not isinstance(part, dict) or "functionResponse" not in part:
                continue
            fr = part.get("functionResponse") or {}
            if not isinstance(fr, dict):
                continue
            name = str(fr.get("name") or "")
            resp = fr.get("response")
            if isinstance(resp, dict):
                status = str(resp.get("status") or ("error" if resp.get("error") else "ok"))
            else:
                status = "ok"
            statuses.append({"name": name, "status": status})
    return statuses


def format_steps_for_ui(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Projette les étapes SQLite en messages UI épurés sans données de continuité."""
    fr_statuses = _extract_tool_statuses(steps)
    fr_cursor = 0
    messages: List[Dict[str, Any]] = []

    for step in steps:
        parts = step.get("parts") or []
        if not isinstance(parts, list):
            parts = []

        has_non_fr = any(
            isinstance(p, dict) and ("text" in p or "functionCall" in p)
            for p in parts
        )
        if not has_non_fr:
            continue

        text_chunks: List[str] = []
        thinking_chunks: List[str] = []
        tools: List[Dict[str, Any]] = []

        for part in parts:
            if not isinstance(part, dict):
                continue
            if "text" in part and isinstance(part["text"], str):
                if part.get("thought"):
                    thinking_chunks.append(part["text"])
                else:
                    text_chunks.append(part["text"])
            elif "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                tc_name = str(fc.get("name") or "")
                tc_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                tc_status = "pending"
                for idx in range(fr_cursor, len(fr_statuses)):
                    if fr_statuses[idx]["name"] == tc_name:
                        tc_status = fr_statuses[idx]["status"]
                        fr_cursor = idx + 1
                        break
                tools.append({
                    "name": tc_name,
                    "args": tc_args,
                    "status": tc_status,
                })

        messages.append({
            "step_index": int(step.get("step_index", 0)),
            "role": step.get("role", "user"),
            "text": "".join(text_chunks),
            "thinking": "".join(thinking_chunks),
            "model_id": step.get("model_id"),
            "updated_at": step.get("updated_at"),
            "tools": tools,
        })

    return messages


def get_side_chat_detail(
    user_id: str,
    chat_id: str,
    side_id: str,
    *,
    users_root: Optional[str] = None,
) -> Dict[str, Any]:
    """Retourne les métadonnées et messages formatés d'un Side-Chat."""
    clean_id = validate_side_chat_id(side_id)
    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    meta = sm.get_side_chat_meta(clean_id)
    steps = sm.get_side_chat_steps(clean_id)
    if meta is None and not steps:
        raise SideChatNotFoundError(f"Side-Chat introuvable : {clean_id}")
    if isinstance(meta, dict) and not steps:
        cfg = resolve_parent_side_chat_config(sm)
        meta = {
            **meta,
            "active_model": cfg["active_model"],
            "model_policy": cfg["model_policy"],
        }
    return {
        "meta": meta,
        "messages": format_steps_for_ui(steps),
    }


def delete_side_chat(
    user_id: str,
    chat_id: str,
    side_id: str,
    *,
    users_root: Optional[str] = None,
) -> bool:
    """Supprime un Side-Chat et sa continuité moteur associée."""
    clean_id = validate_side_chat_id(side_id)
    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    return sm.delete_side_chat(clean_id)


def filter_side_chat_tools(
    tools_dict: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Filtre les outils selon la whitelist lecture-seule stricte du Side-Chat."""
    if not isinstance(tools_dict, dict):
        return {}
    return {
        k: v for k, v in tools_dict.items()
        if k in ECHO_SIDE_CHAT_ALLOWED_TOOLS
    }


def build_side_chat_tool_declarations(
    filtered_tools: Dict[str, Any],
    *,
    allow_cognition_adapt: bool,
    allowed_models: List[str],
    active_model: Optional[str] = None,
) -> List[dict]:
    """Construit les déclarations Gemini autorisées avec double barrière whitelist."""
    decls = build_function_declarations(
        filtered_tools,
        allowed_tools=list(ECHO_SIDE_CHAT_ALLOWED_TOOLS),
    )
    decls = [
        d for d in decls
        if isinstance(d, dict) and d.get("name") in ECHO_SIDE_CHAT_ALLOWED_TOOLS
    ]
    if allow_cognition_adapt:
        cur_id = get_model_identity(active_model) if active_model else ""
        menu = [m for m in allowed_models if m != cur_id] if cur_id else list(allowed_models)
        if menu and len(allowed_models) > 1:
            cog_decl = build_adapt_cognition_decl(menu, include_thinking=False)
            if cog_decl:
                decls.append(cog_decl)
    return decls


def _truncate_text(text: str, limit: int = ECHO_TOOL_OUTPUT_PREVIEW_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [tronqué à {limit} caractères]"


def _normalize_tool_result(result: Any) -> Dict[str, Any]:
    if isinstance(result, dict):
        normalized: Dict[str, Any] = {}
        for k, v in result.items():
            if isinstance(v, str):
                normalized[k] = _truncate_text(v)
            else:
                normalized[k] = v
        if "status" not in normalized:
            normalized["status"] = "error" if normalized.get("error") else "ok"
        return normalized
    if isinstance(result, str):
        return {"status": "ok", "output": _truncate_text(result)}
    return {"status": "ok", "output": _truncate_text(str(result))}


async def _execute_side_chat_tool(
    name: str,
    args: Dict[str, Any],
    filtered_tools: Dict[str, Any],
    *,
    user_dict: Dict[str, Any],
    metadata: Dict[str, Any],
) -> Dict[str, Any]:
    """Exécute un outil lecture-seule après double vérification de la whitelist."""
    if name not in ECHO_SIDE_CHAT_ALLOWED_TOOLS or name not in filtered_tools:
        return {
            "status": "error",
            "error": f"Outil '{name}' interdit en Side-Chat (lecture seule strict).",
        }

    tool_entry = filtered_tools[name]
    callable_fn = (
        tool_entry.get("callable")
        if isinstance(tool_entry, dict)
        else tool_entry
    )
    if callable_fn is None or not callable(callable_fn):
        return {
            "status": "error",
            "error": f"Outil '{name}' non appelable.",
        }

    call_kwargs: Dict[str, Any] = dict(args) if isinstance(args, dict) else {}
    specials = {
        "__user__": user_dict,
        "__metadata__": metadata,
        "__event_emitter__": None,
        "__event_call__": None,
    }
    try:
        sig = inspect.signature(callable_fn)
        accepts_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        for sp_key, sp_val in specials.items():
            if sp_key in sig.parameters:
                call_kwargs[sp_key] = sp_val
        if not accepts_kw:
            allowed_keys = set(sig.parameters.keys())
            call_kwargs = {k: v for k, v in call_kwargs.items() if k in allowed_keys}
    except (TypeError, ValueError):
        pass

    try:
        if inspect.iscoroutinefunction(callable_fn):
            res = await callable_fn(**call_kwargs)
        else:
            res = await asyncio.to_thread(callable_fn, **call_kwargs)
            if inspect.isawaitable(res):
                res = await res
        return _normalize_tool_result(res)
    except Exception as exc:
        return {
            "status": "error",
            "error": _truncate_text(str(exc)),
        }


def _filter_router_kwargs(fn: Callable[..., Any], kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Filtre les kwargs transmis à un routeur (réel ou factice en test)."""
    try:
        sig = inspect.signature(fn)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            return kwargs
        return {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        return kwargs


def _resolve_router_binding(
    router: Any,
    user_id: str,
    active_model: str,
    *,
    chat_id: str,
    users_root: Optional[str],
) -> tuple[Any, Any, Dict[str, Any]]:
    """Résout le moteur/modèle via EchoEngineRouter sans court-circuiter Panthéon v2."""
    kwargs: Dict[str, Any] = {
        "chat_id": chat_id,
        "users_root": users_root,
    }
    filtered = _filter_router_kwargs(router.resolve_binding, kwargs)
    return router.resolve_binding(user_id, active_model, **filtered)


def _accumulate_usage(usage_totals: Dict[str, int], round_usage: Dict[str, int]) -> None:
    usage_totals["input"] += int(round_usage.get("promptTokenCount", 0) or 0)
    usage_totals["cached"] += int(round_usage.get("cachedContentTokenCount", 0) or 0)
    usage_totals["output"] += int(round_usage.get("candidatesTokenCount", 0) or 0)
    usage_totals["reasoning"] += int(round_usage.get("thoughtsTokenCount", 0) or 0)


async def stream_side_chat_turn(
    user_id: str,
    chat_id: str,
    side_id: str,
    user_message: str,
    *,
    tools_dict: Optional[Dict[str, Any]] = None,
    user_dict: Optional[Dict[str, Any]] = None,
    lang: str = "fr",
    cancel_event: Optional[asyncio.Event] = None,
    router: Optional[Any] = None,
    users_root: Optional[str] = None,
) -> AsyncIterator[Dict[str, Any]]:
    """Exécute un tour complet de Side-Chat en streaming avec outils RO et PCD."""
    clean_id = validate_side_chat_id(side_id)
    clean_msg = (user_message or "").strip()
    if not clean_msg:
        raise ValueError("Le message utilisateur ne peut pas être vide.")

    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    meta = sm.get_side_chat_meta(clean_id)
    steps = sm.get_side_chat_steps(clean_id)
    if meta is None and not steps:
        raise SideChatNotFoundError(f"Side-Chat introuvable : {clean_id}")

    lock = get_side_chat_lock(chat_id, clean_id)
    if lock.locked():
        raise SideChatBusyError(f"Un tour est déjà en cours sur '{clean_id}'.")

    async with lock:
        cfg = resolve_parent_side_chat_config(sm)
        allowed_models = list(cfg["allowed_models"])
        allow_cognition_adapt = bool(cfg["allow_cognition_adapt"])

        meta_model = (meta or {}).get("active_model")
        active_model = (
            meta_model
            if steps
            and isinstance(meta_model, str)
            and meta_model in allowed_models
            else cfg["active_model"]
        )

        eff_router = router or EchoEngineRouter()
        sys_prompt = build_side_chat_system_prompt(
            chat_id,
            allow_cognition_adapt=allow_cognition_adapt,
            lang=lang,
        )
        filtered_tools = filter_side_chat_tools(tools_dict)
        decls = build_side_chat_tool_declarations(
            filtered_tools,
            allow_cognition_adapt=allow_cognition_adapt,
            allowed_models=allowed_models,
            active_model=active_model,
        )

        engine, model_spec, _ = _resolve_router_binding(
            eff_router,
            user_id,
            active_model,
            chat_id=chat_id,
            users_root=users_root,
        )

        contents: List[Dict[str, Any]] = []
        for step in steps:
            parts = list(step.get("parts") or [])
            if step.get("role") == "model" and step.get("thought_signature"):
                parts = engine.hydrate_turn_continuity(
                    parts,
                    {"thought_signature": step["thought_signature"]},
                )
            contents.append({"role": step["role"], "parts": parts})

        next_step_index = max((int(s.get("step_index", -1)) for s in steps), default=-1) + 1
        user_step_idx = next_step_index
        next_step_index += 1
        user_parts = [{"text": clean_msg}]
        sm.save_side_chat_step(clean_id, user_step_idx, "user", user_parts)
        contents.append({"role": "user", "parts": user_parts})

        now_ts = int(time.time())
        meta_obj: Dict[str, Any] = (
            dict(meta)
            if isinstance(meta, dict)
            else {
                "side_id": clean_id,
                "created_at": now_ts,
                "model_policy": cfg["model_policy"],
            }
        )
        title_missing = not str(meta_obj.get("title") or "").strip()
        model_changed = meta_obj.get("active_model") != active_model
        policy_changed = meta_obj.get("model_policy") != cfg["model_policy"]
        if title_missing or model_changed or policy_changed:
            if title_missing:
                meta_obj["title"] = clean_msg[:60]
            meta_obj["active_model"] = active_model
            meta_obj["model_policy"] = cfg["model_policy"]
            meta_obj["updated_at"] = now_ts
            sm.save_side_chat_meta(clean_id, meta_obj)

        yield {
            "type": "meta",
            "side_id": clean_id,
            "active_model": active_model,
            "title": meta_obj.get("title", ""),
            "step_index": user_step_idx,
        }

        usage_totals = {"input": 0, "cached": 0, "output": 0, "reasoning": 0}
        last_step_idx = user_step_idx
        t0 = time.monotonic()

        for _round in range(ECHO_SIDE_CHAT_MAX_TOOL_ROUNDS):
            if cancel_event is not None and cancel_event.is_set():
                yield {
                    "type": "done",
                    "cancelled": True,
                    "active_model": active_model,
                    "step_index": last_step_idx,
                    "usage": usage_totals,
                }
                return

            if _round > 0:
                engine, model_spec, _ = _resolve_router_binding(
                    eff_router,
                    user_id,
                    active_model,
                    chat_id=chat_id,
                    users_root=users_root,
                )

            payload: Dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": sys_prompt}]},
                "contents": list(contents),
            }
            if decls:
                payload["tools"] = [{"functionDeclarations": decls}]

            stream_kw = _filter_router_kwargs(
                eff_router.stream,
                {
                    "chat_id": chat_id,
                    "lane": LANE_INTERACTIVE,
                    "lang": lang,
                    "users_root": users_root,
                    "include_thoughts": True,
                },
            )
            stream_iter = eff_router.stream(user_id, active_model, payload, **stream_kw)
            if inspect.isawaitable(stream_iter):
                stream_iter = await stream_iter

            raw_stream_parts: List[Dict[str, Any]] = []
            tool_calls: List[Dict[str, Any]] = []
            round_usage: Dict[str, int] = {}

            async for chunk in stream_iter:
                if cancel_event is not None and cancel_event.is_set():
                    yield {
                        "type": "done",
                        "cancelled": True,
                        "active_model": active_model,
                        "step_index": last_step_idx,
                        "usage": usage_totals,
                    }
                    return

                if not isinstance(chunk, dict):
                    continue

                um = chunk.get("usageMetadata")
                if isinstance(um, dict):
                    round_usage = um

                cands = chunk.get("candidates")
                if not isinstance(cands, list) or not cands:
                    continue
                first = cands[0] if isinstance(cands[0], dict) else {}
                content = first.get("content") if isinstance(first.get("content"), dict) else {}
                parts = content.get("parts")
                if not isinstance(parts, list):
                    continue

                for part in parts:
                    if not isinstance(part, dict):
                        continue
                    raw_stream_parts.append(part)
                    if "text" in part and isinstance(part["text"], str) and part["text"]:
                        if part.get("thought"):
                            yield {"type": "thinking", "delta": part["text"]}
                        else:
                            yield {"type": "delta", "delta": part["text"]}
                    if "functionCall" in part and isinstance(part["functionCall"], dict):
                        tool_calls.append(part["functionCall"])

            if round_usage:
                _accumulate_usage(usage_totals, round_usage)

            cont_state = engine.extract_stream_turn_continuity(raw_stream_parts)
            clean_parts, _ = engine.strip_turn_continuity(raw_stream_parts)
            sig_val = (
                cont_state.get("thought_signature")
                if isinstance(cont_state, dict)
                else None
            )

            model_step_idx = next_step_index
            next_step_index += 1
            last_step_idx = model_step_idx
            model_parts = clean_parts or [{"text": ""}]
            sm.save_side_chat_step(
                clean_id,
                model_step_idx,
                "model",
                model_parts,
                model_id=active_model,
                signature=sig_val,
                engine_id=engine.spec.engine_id,
            )
            contents.append({
                "role": "model",
                "parts": raw_stream_parts or model_parts,
            })

            if not tool_calls:
                try:
                    duration_ms = int((time.monotonic() - t0) * 1000)
                    cost_usd = compute_payg_cost_usd(
                        engine.spec.engine_id,
                        model_spec.id,
                        input_tokens=usage_totals["input"],
                        cached_tokens=usage_totals["cached"],
                        output_tokens=usage_totals["output"],
                        reasoning_tokens=usage_totals["reasoning"],
                    )
                    record_telemetry_event(
                        kind="side_chat_turn",
                        engine_id=engine.spec.engine_id,
                        model_id=model_spec.id,
                        thinking_level=resolve_effective_thinking_label(
                            eff_router,
                            user_id,
                            active_model,
                            chat_id=chat_id,
                            users_root=users_root,
                        ),
                        chat_id=chat_id,
                        sub_sid=clean_id,
                        user_id=user_id,
                        input_tokens=usage_totals["input"],
                        cached_tokens=usage_totals["cached"],
                        output_tokens=usage_totals["output"],
                        reasoning_tokens=usage_totals["reasoning"],
                        cost_usd=cost_usd,
                        duration_ms=duration_ms,
                        status="ok",
                    )
                except Exception:
                    pass
                yield {
                    "type": "done",
                    "cancelled": False,
                    "active_model": active_model,
                    "step_index": model_step_idx,
                    "usage": usage_totals,
                }
                return

            has_cog = any(
                tc.get("name") == ECHO_COGNITIVE_TOOL_NAME for tc in tool_calls
            )
            fr_parts: List[Dict[str, Any]] = []

            if has_cog:
                for tc in tool_calls:
                    tc_name = str(tc.get("name") or "")
                    tc_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    if tc_name == ECHO_COGNITIVE_TOOL_NAME:
                        if not allow_cognition_adapt:
                            fr_parts.append({
                                "functionResponse": {
                                    "name": tc_name,
                                    "response": {
                                        "status": "error",
                                        "error": "cognition_adapt_disabled",
                                    },
                                }
                            })
                        else:
                            raw_target = str(
                                tc_args.get("target_model") or tc_args.get("model") or ""
                            ).strip()
                            target = get_model_identity(raw_target)
                            if target == get_model_identity(active_model):
                                fr_parts.append({
                                    "functionResponse": {
                                        "name": tc_name,
                                        "response": {
                                            "status": "error",
                                            "error": "already_at_target",
                                        },
                                    }
                                })
                            elif target in allowed_models:
                                _cred_ok = True
                                if hasattr(eff_router, "has_active_credentials"):
                                    _cred_kw = _filter_router_kwargs(
                                        eff_router.has_active_credentials,
                                        {
                                            "logical_model_key": target,
                                            "chat_id": chat_id,
                                            "users_root": users_root,
                                        },
                                    )
                                    try:
                                        _cred_ok = bool(eff_router.has_active_credentials(user_id, **_cred_kw))
                                    except Exception:
                                        _cred_ok = False
                                if not _cred_ok:
                                    fr_parts.append({
                                        "functionResponse": {
                                            "name": tc_name,
                                            "response": {
                                                "status": "error",
                                                "error": "model_unavailable",
                                            },
                                        }
                                    })
                                else:
                                    prev = active_model
                                    active_model = target
                                    meta_obj["active_model"] = active_model
                                    meta_obj["updated_at"] = int(time.time())
                                    sm.save_side_chat_meta(clean_id, meta_obj)
                                    decls = build_side_chat_tool_declarations(
                                        filtered_tools,
                                        allow_cognition_adapt=allow_cognition_adapt,
                                        allowed_models=allowed_models,
                                        active_model=active_model,
                                    )
                                    yield {
                                        "type": "model_switch",
                                        "previous_model": prev,
                                        "model": active_model,
                                    }
                                    fr_parts.append({
                                        "functionResponse": {
                                            "name": tc_name,
                                            "response": {
                                                "status": "ok",
                                                "previous_model": prev,
                                                "active_model": active_model,
                                            },
                                        }
                                    })
                            else:
                                fr_parts.append({
                                    "functionResponse": {
                                        "name": tc_name,
                                        "response": {
                                            "status": "error",
                                            "error": "model_unavailable_policy",
                                        },
                                    }
                                })
                    else:
                        fr_parts.append({
                            "functionResponse": {
                                "name": tc_name,
                                "response": {
                                    "status": "error",
                                    "error": "cancelled_cognitive_escalation",
                                },
                            }
                        })
            else:
                eff_user = user_dict or {"id": user_id}
                eff_meta = {"chat_id": chat_id, "side_id": clean_id, "user_id": user_id}
                for tc in tool_calls:
                    tc_name = str(tc.get("name") or "")
                    tc_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    yield {"type": "tool_start", "name": tc_name, "args": tc_args}
                    res = await _execute_side_chat_tool(
                        tc_name,
                        tc_args,
                        filtered_tools,
                        user_dict=eff_user,
                        metadata=eff_meta,
                    )
                    status_val = (
                        str(res.get("status") or "ok")
                        if isinstance(res, dict)
                        else "ok"
                    )
                    yield {"type": "tool_done", "name": tc_name, "status": status_val}
                    fr_parts.append({
                        "functionResponse": {
                            "name": tc_name,
                            "response": res,
                        }
                    })

            fr_step_idx = next_step_index
            next_step_index += 1
            last_step_idx = fr_step_idx
            sm.save_side_chat_step(clean_id, fr_step_idx, "user", fr_parts)
            contents.append({"role": "user", "parts": fr_parts})

        yield {
            "type": "done",
            "cancelled": False,
            "active_model": active_model,
            "step_index": last_step_idx,
            "usage": usage_totals,
            "max_rounds_reached": True,
        }


async def summarize_side_chat(
    user_id: str,
    chat_id: str,
    side_id: str,
    *,
    step_indices: Optional[List[int]] = None,
    lang: str = "fr",
    router: Optional[Any] = None,
    users_root: Optional[str] = None,
) -> str:
    """Synthétise les échanges sélectionnés d'un Side-Chat sans muter ni le parent ni le Side-Chat."""
    clean_id = validate_side_chat_id(side_id)
    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    meta = sm.get_side_chat_meta(clean_id)
    steps = sm.get_side_chat_steps(clean_id)
    if meta is None and not steps:
        raise SideChatNotFoundError(f"Side-Chat introuvable : {clean_id}")

    selected_indices = set(step_indices) if step_indices is not None else None
    lines: List[str] = []
    for step in steps:
        if selected_indices is not None and step.get("step_index") not in selected_indices:
            continue
        parts = step.get("parts") or []
        text_items = [
            p["text"].strip()
            for p in parts
            if isinstance(p, dict)
            and not p.get("thought")
            and isinstance(p.get("text"), str)
            and p["text"].strip()
        ]
        if text_items:
            role_lbl = str(step.get("role") or "user").upper()
            lines.append(f"[{role_lbl}]: {' '.join(text_items)}")

    if not lines:
        raise ValueError("Aucun contenu textuel à synthétiser dans ce Side-Chat.")

    cfg = resolve_parent_side_chat_config(sm)
    active_model = (meta or {}).get("active_model") or cfg["active_model"]
    eff_router = router or EchoEngineRouter()

    prompt = (
        "Synthétise de manière concise, structurée et strictement factuelle les "
        "conclusions et éléments clés de l'aparté suivant :\n\n"
        + "\n\n".join(lines)
    )
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
    }
    call_kw = _filter_router_kwargs(
        eff_router.call,
        {
            "chat_id": chat_id,
            "lane": LANE_INTERACTIVE,
            "lang": lang,
            "users_root": users_root,
        },
    )
    response = await eff_router.call(user_id, active_model, payload, **call_kw)

    if isinstance(response, str):
        return response.strip()
    if isinstance(response, dict):
        cands = response.get("candidates")
        if isinstance(cands, list) and cands:
            first = cands[0] if isinstance(cands[0], dict) else {}
            content = first.get("content") if isinstance(first.get("content"), dict) else {}
            parts = content.get("parts")
            if isinstance(parts, list):
                out = [
                    p["text"]
                    for p in parts
                    if isinstance(p, dict)
                    and not p.get("thought")
                    and isinstance(p.get("text"), str)
                ]
                return "".join(out).strip()
    return ""


def merge_side_chat(
    user_id: str,
    chat_id: str,
    side_id: str,
    content: str,
    *,
    mode: str = "verbatim",
    title: Optional[str] = None,
    users_root: Optional[str] = None,
) -> Dict[str, Any]:
    """Enregistre la fusion MPSI d'un Side-Chat dans la session parente puis le supprime."""
    clean_id = validate_side_chat_id(side_id)
    clean_content = content.strip() if isinstance(content, str) else ""
    if not clean_content:
        raise ValueError("Le contenu de fusion ne peut pas être vide.")

    sm = _make_state_manager(user_id, chat_id, users_root=users_root)
    meta = sm.get_side_chat_meta(clean_id)
    steps = sm.get_side_chat_steps(clean_id)
    if meta is None and not steps:
        raise SideChatNotFoundError(f"Side-Chat introuvable : {clean_id}")

    eff_title = title if title is not None else ((meta or {}).get("title") or None)
    event_id = EchoAEC.record_side_chat_merge(
        sm,
        clean_id,
        clean_content,
        title=eff_title,
        mode=mode,
    )
    deleted = sm.delete_side_chat(clean_id)
    return {
        "status": "merged",
        "event_id": event_id,
        "deleted": deleted,
    }
