# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Shared Thinking Metadata
author: Wilfried BARNAVON
version: 6.69.15.1
description: Auto-détection, élagage par niveau et auto-dégradation HTTP 400 du thinking Gemini (engine_kv v2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.15.1: Extraction depuis codec.py avec THINKING_META_VERSION=2, auto-heal v1 et élagage granulaire unsupported_levels.

import dataclasses
import re
import time
from typing import Any, Optional, Union

import orjson

from echo_http import FatalAPIError

from ..specs import ModelSpec

THINKING_META_VERSION = 2

_GEMINI_THINKING_ERR_MARKERS = (
    "not supported", "unsupported", "invalid",
    "thinkinglevel", "thinking_level", "thinkingconfig", "thinking_config",
    "thinkingbudget", "thinking_budget",
)


def is_gemini_thinking_error(status_code: int, err_text: str) -> bool:
    """Retourne True si l'erreur HTTP 400 concerne le support ou la validité de thinking."""
    if status_code != 400:
        return False
    low = (err_text or "").lower()
    return "thinking" in low and any(marker in low for marker in _GEMINI_THINKING_ERR_MARKERS)


def _read_model_meta(db: Any, user_id: str, model_id: str) -> Optional[dict[str, Any]]:
    if db is None or not user_id or not model_id:
        return None
    try:
        raw = db.get_kv(user_id, f"model_meta:{model_id}")
        val = orjson.loads(raw) if isinstance(raw, (str, bytes)) and raw else raw
    except Exception:
        return None
    return val if isinstance(val, dict) else None


def load_gemini_model_thinking_supported(db: Any, user_id: str, model_id: str) -> Optional[bool]:
    """Lit model_meta:<model_id>.thinking_supported (ignore les entrées v1 False pour auto-heal)."""
    val = _read_model_meta(db, user_id, model_id)
    if val is None:
        return None
    sup = val.get("thinking_supported")
    if sup is True:
        return True
    if sup is False:
        try:
            meta_v = int(val.get("thinking_meta_v") or 0)
        except (TypeError, ValueError):
            meta_v = 0
        return False if meta_v >= THINKING_META_VERSION else None
    return None


def persist_gemini_thinking_unsupported(db: Any, user_id: str, model_id: str) -> None:
    """Persiste thinking_supported=False (v2) dans model_meta:<model_id> (fusion non destructive)."""
    if db is None or not user_id or not model_id:
        return
    key = f"model_meta:{model_id}"
    try:
        existing = _read_model_meta(db, user_id, model_id)
        merged = dict(existing) if existing else {}
        merged["thinking_supported"] = False
        merged["thinking_meta_v"] = THINKING_META_VERSION
        merged["updated_at"] = time.time()
        db.set_kv(user_id, key, orjson.dumps(merged).decode("utf-8"))
    except Exception:
        pass


def load_gemini_unsupported_thinking_levels(db: Any, user_id: str, model_id: str) -> frozenset[str]:
    """Lit les niveaux thinking explicitement rejetés dans model_meta:<model_id>.unsupported_levels."""
    val = _read_model_meta(db, user_id, model_id)
    raw_list = val.get("unsupported_levels") if val is not None else None
    if not isinstance(raw_list, list):
        return frozenset()
    return frozenset(str(x).strip().lower() for x in raw_list if str(x).strip())


def persist_gemini_unsupported_thinking_level(db: Any, user_id: str, model_id: str, level: str) -> None:
    """Ajoute un niveau thinking rejeté dans model_meta:<model_id>.unsupported_levels."""
    lvl = str(level or "").strip().lower()
    if db is None or not user_id or not model_id or not lvl:
        return
    key = f"model_meta:{model_id}"
    try:
        existing = _read_model_meta(db, user_id, model_id)
        merged = dict(existing) if existing else {}
        cur = merged.get("unsupported_levels")
        levels = {str(x).strip().lower() for x in cur if str(x).strip()} if isinstance(cur, list) else set()
        levels.add(lvl)
        merged["unsupported_levels"] = sorted(levels)
        merged["updated_at"] = time.time()
        db.set_kv(user_id, key, orjson.dumps(merged).decode("utf-8"))
    except Exception:
        pass


def _prune_thinking_spec_levels(spec: ModelSpec, unsupported: frozenset[str]) -> ModelSpec:
    """Élagage des niveaux rejetés dans spec.thinking.mapping (avec re-clamp éventuel de default_level)."""
    if spec.thinking is None or not unsupported:
        return spec
    new_map = {
        k: v for k, v in spec.thinking.mapping.items()
        if k.lower() not in unsupported and str(v).strip().lower() not in unsupported
    }
    if not new_map:
        return dataclasses.replace(spec, thinking=None)
    if len(new_map) == len(spec.thinking.mapping):
        return spec
    new_t = dataclasses.replace(spec.thinking, mapping=new_map)
    def_raw = (spec.thinking.default_level or "").strip().lower()
    if def_raw and def_raw not in new_map:
        sup = new_t._supported_levels()
        new_def = new_t._clamp_to_supported(def_raw, sup) if sup else ""
        new_t = dataclasses.replace(new_t, default_level=new_def)
    return dataclasses.replace(spec, thinking=new_t)


def maybe_strip_gemini_thinking(
    model_spec: ModelSpec,
    *,
    db: Any = None,
    user_id: str = "",
    discovered_meta: Optional[dict[str, Any]] = None,
) -> ModelSpec:
    """Retire thinking ou élague ses niveaux rejetés selon la découverte et engine_kv."""
    if model_spec.thinking is None:
        return model_spec
    if isinstance(discovered_meta, dict) and discovered_meta.get("thinking_supported") is False:
        return dataclasses.replace(model_spec, thinking=None)
    if db is not None and user_id:
        if load_gemini_model_thinking_supported(db, user_id, model_spec.id) is False:
            return dataclasses.replace(model_spec, thinking=None)
        unsup = load_gemini_unsupported_thinking_levels(db, user_id, model_spec.id)
        if unsup:
            return _prune_thinking_spec_levels(model_spec, unsup)
    return model_spec


def try_degrade_gemini_thinking(
    model_spec: ModelSpec,
    body: dict[str, Any],
    err_text: str,
    *,
    db: Any,
    user_id: str,
    already_degraded: Union[bool, int],
    label: str,
    committed: bool = False,
    discovered_meta: Optional[dict[str, Any]] = None,
) -> tuple[ModelSpec, Union[bool, int]]:
    """Dégrade en 2 étapes (élagage de niveau puis retrait complet) sur HTTP 400 thinking."""
    step = 2 if (already_degraded is True or already_degraded == 2) else (1 if already_degraded == 1 else 0)
    if (
        step < 2
        and not committed
        and model_spec.thinking is not None
        and "thinkingConfig" in (body.get("generationConfig") or {})
        and is_gemini_thinking_error(400, err_text)
    ):
        t_cfg = (body.get("generationConfig") or {}).get("thinkingConfig") or {}
        sent_raw = str(t_cfg.get("thinkingLevel") or "").strip().lower()
        if step == 0 and sent_raw:
            err_low = (err_text or "").lower()
            level_named = bool(re.search(rf"\b{re.escape(sent_raw)}\b", err_low))
            edge_on_thinking_model = (
                sent_raw in ("minimal", "xhigh")
                and isinstance(discovered_meta, dict)
                and discovered_meta.get("thinking_supported") is True
            )
            pruned = _prune_thinking_spec_levels(model_spec, frozenset({sent_raw}))
            if (level_named or edge_on_thinking_model) and pruned.thinking is not None:
                persist_gemini_unsupported_thinking_level(db, user_id, model_spec.id, sent_raw)
                return pruned, 1
        persist_gemini_thinking_unsupported(db, user_id, model_spec.id)
        return dataclasses.replace(model_spec, thinking=None), True
    raise FatalAPIError(f"{label}: {err_text}")
