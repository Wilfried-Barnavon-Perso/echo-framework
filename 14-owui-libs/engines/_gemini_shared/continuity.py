# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Shared Continuity
author: Wilfried BARNAVON
version: 6.59.1.1
description: Source unique de gestion des signatures cognitives Gemini (extraction, purge, réhydratation multi-parts).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.59.1.1: Sentinelle Gemini 4 skip_thought_signature_validator, ensure_model_parts_continuity() et primary_sig sur le dernier part sans functionCall.
# 6.51.3.3: Isolation exclusive du jeton de continuite Gemini et extraction multi-parts.

from typing import Any, Optional

_SIG_FIELD = "thoughtSignature"
GEMINI_CONTINUITY_PART_KEY = _SIG_FIELD
GEMINI_FALLBACK_MAGIC_SIGNATURE = "skip_thought_signature_validator"


def _is_valid_sig(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def attach_gemini_thought_signature(
    parts: list[dict[str, Any]],
    signature: Optional[str],
    fallback_magic_key: Optional[str] = None,
) -> None:
    """Attache la signature au 1er functionCall (ou au 1er text sans repli magique) après purge."""
    if not parts:
        return
    sig_to_use = signature or fallback_magic_key
    if not sig_to_use:
        return

    for part in parts:
        if isinstance(part, dict):
            part.pop(_SIG_FIELD, None)

    for part in parts:
        if isinstance(part, dict) and "functionCall" in part:
            part[_SIG_FIELD] = sig_to_use
            return

    if signature:
        for part in parts:
            if isinstance(part, dict) and "text" in part:
                part[_SIG_FIELD] = signature
                return


def extract_and_strip_parts_signatures(
    parts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Retire les signatures de chaque part (principale et secondaires) sans muter l'entrée."""
    clean_parts: list[dict[str, Any]] = []
    part_sigs: dict[str, str] = {}
    primary_sig: Optional[str] = None

    for idx, part in enumerate(parts or []):
        if not isinstance(part, dict):
            clean_parts.append(part)
            continue
        sig = part.get(_SIG_FIELD)
        if _SIG_FIELD in part:
            new_part = {k: v for k, v in part.items() if k != _SIG_FIELD}
        else:
            new_part = dict(part)
        clean_parts.append(new_part)
        if _is_valid_sig(sig):
            part_sigs[str(idx)] = sig
            if primary_sig is None:
                primary_sig = sig

    if not part_sigs:
        return clean_parts, {}
    return clean_parts, {"part_sigs": part_sigs, "primary_sig": primary_sig}


def rehydrate_parts_signatures(
    clean_parts: list[dict[str, Any]],
    state: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Réinjecte les signatures dans une copie de clean_parts sans jamais muter l'entrée."""
    out: list[dict[str, Any]] = [
        dict(p) if isinstance(p, dict) else p for p in (clean_parts or [])
    ]
    if not out:
        return out

    part_sigs = state.get("part_sigs") if isinstance(state, dict) else None
    primary_sig = state.get("primary_sig") if isinstance(state, dict) else None

    if isinstance(part_sigs, dict) and part_sigs:
        matched: list[tuple[int, str]] = []
        for idx_key, sig in part_sigs.items():
            if not _is_valid_sig(sig):
                continue
            try:
                idx = int(idx_key)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(out) and isinstance(out[idx], dict):
                matched.append((idx, sig))
        if matched:
            for part in out:
                if isinstance(part, dict):
                    part.pop(_SIG_FIELD, None)
            for idx, sig in matched:
                out[idx][_SIG_FIELD] = sig
            return out

    if _is_valid_sig(primary_sig):
        for part in out:
            if isinstance(part, dict):
                part.pop(_SIG_FIELD, None)
        for part in out:
            if isinstance(part, dict) and "functionCall" in part:
                part[_SIG_FIELD] = primary_sig
                return out
        for part in reversed(out):
            if isinstance(part, dict):
                part[_SIG_FIELD] = primary_sig
                return out
        return out

    return out


def ensure_model_parts_continuity(parts: list[Any]) -> list[Any]:
    """Garantit une signature valide sur le 1er functionCall d'un message model (sans muter l'entrée)."""
    if not parts:
        return parts
    first_fc_idx: Optional[int] = None
    for idx, part in enumerate(parts):
        if isinstance(part, dict) and "functionCall" in part:
            first_fc_idx = idx
            break
    if first_fc_idx is None:
        return parts
    first_fc = parts[first_fc_idx]
    if _is_valid_sig(first_fc.get(_SIG_FIELD)):
        return parts
    out = list(parts)
    out[first_fc_idx] = {**first_fc, _SIG_FIELD: GEMINI_FALLBACK_MAGIC_SIGNATURE}
    return out


def extract_and_strip_assistant_shadow_signatures(
    shadow_msgs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extrait et purge les signatures des messages modèle d'un shadow sans muter l'entrée."""
    clean_msgs: list[dict[str, Any]] = []
    msg_sigs: dict[str, dict[str, Any]] = {}

    for m_idx, msg in enumerate(shadow_msgs or []):
        if not isinstance(msg, dict):
            clean_msgs.append(msg)
            continue
        parts = msg.get("parts")
        if msg.get("role") in ("model", "assistant") and isinstance(parts, list):
            clean_parts, part_state = extract_and_strip_parts_signatures(parts)
            new_msg = dict(msg)
            new_msg["parts"] = clean_parts
            clean_msgs.append(new_msg)
            if part_state:
                msg_sigs[str(m_idx)] = part_state
        else:
            new_msg = dict(msg)
            if isinstance(parts, list):
                new_msg["parts"] = [dict(p) if isinstance(p, dict) else p for p in parts]
            clean_msgs.append(new_msg)

    if not msg_sigs:
        return clean_msgs, {}
    return clean_msgs, {"msg_sigs": msg_sigs}


def rehydrate_assistant_shadow_signatures(
    clean_msgs: list[dict[str, Any]],
    state: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Réhydrate les signatures par index de message dans un shadow sans muter l'entrée."""
    msg_sigs = state.get("msg_sigs") if isinstance(state, dict) else None
    out: list[dict[str, Any]] = []

    for m_idx, msg in enumerate(clean_msgs or []):
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        parts = msg.get("parts")
        part_state = msg_sigs.get(str(m_idx)) if isinstance(msg_sigs, dict) else None
        new_msg = dict(msg)
        if isinstance(parts, list):
            if part_state is not None:
                new_msg["parts"] = rehydrate_parts_signatures(parts, part_state)
            else:
                new_msg["parts"] = [dict(p) if isinstance(p, dict) else p for p in parts]
        out.append(new_msg)
    return out


def merge_legacy_thread_step_signature(
    parts: list[dict[str, Any]],
    legacy_col_sig: Optional[str],
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """Fusionne une signature legacy de thread_step sans muter l'entrée puis extrait l'état."""
    copied: list[dict[str, Any]] = [
        dict(p) if isinstance(p, dict) else p for p in (parts or [])
    ]
    if _is_valid_sig(legacy_col_sig) and copied:
        target: Optional[dict[str, Any]] = None
        for part in copied:
            if isinstance(part, dict) and "functionCall" in part:
                target = part
                break
        if target is None and isinstance(copied[0], dict):
            target = copied[0]
        if target is not None and not _is_valid_sig(target.get(_SIG_FIELD)):
            target[_SIG_FIELD] = legacy_col_sig

    clean_parts, state = extract_and_strip_parts_signatures(copied)
    return clean_parts, state, copied


def extract_last_primary_signature(turn_state: Optional[dict[str, Any]]) -> Optional[str]:
    """Retourne la dernière signature primaire valide d'un état de tour ou de shadow."""
    if not isinstance(turn_state, dict):
        return None
    primary = turn_state.get("primary_sig")
    if _is_valid_sig(primary):
        return primary

    msg_sigs = turn_state.get("msg_sigs")
    if not isinstance(msg_sigs, dict) or not msg_sigs:
        return None

    def _sort_key(k: Any) -> tuple[int, Any]:
        try:
            return (0, int(k))
        except (TypeError, ValueError):
            return (1, str(k))

    last_sig: Optional[str] = None
    for m_key in sorted(msg_sigs.keys(), key=_sort_key):
        msg_state = msg_sigs[m_key]
        if not isinstance(msg_state, dict):
            continue
        m_primary = msg_state.get("primary_sig")
        if _is_valid_sig(m_primary):
            last_sig = m_primary
            continue
        part_sigs = msg_state.get("part_sigs")
        if isinstance(part_sigs, dict) and part_sigs:
            for p_key in sorted(part_sigs.keys(), key=_sort_key):
                p_sig = part_sigs[p_key]
                if _is_valid_sig(p_sig):
                    last_sig = p_sig
    return last_sig


def extract_stream_continuity(raw_stream_parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Extrait la dernière signature primaire valide d'une liste brute de parts streamées."""
    last_sig: Optional[str] = None
    for part in raw_stream_parts or []:
        if isinstance(part, dict):
            sig = part.get(_SIG_FIELD)
            if _is_valid_sig(sig):
                last_sig = sig
    return {"primary_sig": last_sig} if last_sig is not None else {}
