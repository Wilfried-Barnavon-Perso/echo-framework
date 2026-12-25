# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engines Admin Config
author: Wilfried BARNAVON
version: 6.64.1.1
description: Normalisation, chargement cache et application des surcharges admin des moteurs IA.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.64.1.1: Exclusion des gabarits is_template=True dans _valid_engine_role_model().
# 6.64.0.2: Filtrage engine_options limité aux OptionSpec scope="model" (préservation service_tier/thinking_level admin).
# 6.63.3.1: Extraction depuis engines/helpers.py avec prise en charge multi-instances déclaratives (engine_instances).

import contextlib
import dataclasses
import importlib
import orjson
import os
import sqlite3
import threading
import time
from typing import Any, Optional

from echo_constants import ECHO_LOGICAL_MODELS
from .instances import (
    build_scope_specs_map,
    is_engine_enabled,
    normalize_engine_instances_map,
    resolve_instance_display_name,
)
from .specs import EngineSpec, ModelSpec

ADMIN_MODELS_CONFIG_KEY = "echo.models_admin_config"
_ADMIN_CFG_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ADMIN_CFG_META: dict[str, bool] = {}
_ADMIN_CFG_LOCK = threading.Lock()


def invalidate_admin_models_config_cache() -> None:
    """Vide le cache mémoire de configuration admin des modèles."""
    with _ADMIN_CFG_LOCK:
        _ADMIN_CFG_CACHE.clear()
        _ADMIN_CFG_META.clear()


def is_admin_pantheon_explicit() -> bool:
    """Indique si la config admin chargée depuis webui.db définit explicitement une section pantheon v2."""
    db_path = _resolve_webui_db_path()
    if not db_path:
        return False
    with _ADMIN_CFG_LOCK:
        if db_path not in _ADMIN_CFG_CACHE:
            return False
        return bool(_ADMIN_CFG_META.get(db_path, False))


def _resolve_webui_db_path() -> str:
    data_dir = os.environ.get("DATA_DIR") or os.environ.get("ECHO_DATA_DIR")
    if not data_dir:
        for mod_name, attrs in (("echo_constants", ("ECHO_DATA_DIR",)), ("echo_paths", ("ECHO_DATA_DIR", "DATA_DIR"))):
            try:
                mod = importlib.import_module(mod_name)
                data_dir = next((getattr(mod, a) for a in attrs if getattr(mod, a, None)), None)
                if data_dir:
                    break
            except Exception:
                continue
    path = os.path.join(str(data_dir), "webui.db") if data_dir else ""
    return path if path and os.path.isfile(path) else ""


def _clean_model_override(ov: Any) -> dict[str, Any]:
    if not isinstance(ov, dict):
        return {}
    clean: dict[str, Any] = {}
    if isinstance(ov.get("label"), str) and ov["label"].strip():
        clean["label"] = ov["label"].strip()
    if isinstance(ov.get("enabled"), bool):
        clean["enabled"] = ov["enabled"]
    for tok_key in ("max_input_tokens", "max_output_tokens"):
        if tok_key in ov:
            val = ov[tok_key]
            if tok_key == "max_output_tokens" and val is None:
                clean[tok_key] = None
            elif isinstance(val, int) and not isinstance(val, bool) and val >= 1:
                clean[tok_key] = val
    if isinstance(ov.get("default_thinking_level"), str) and ov["default_thinking_level"].strip():
        clean["default_thinking_level"] = ov["default_thinking_level"].strip()
    return clean


def _valid_engine_role_model(specs_map: dict[str, EngineSpec], eid: Any, role_key: Any, tech_mid: Any) -> Optional[str]:
    """Valide qu'un triplet (engine_id, role_key, tech_model_id) est cohérent avec EngineSpec et ECHO_LOGICAL_MODELS."""
    if not isinstance(eid, str) or eid not in specs_map or not isinstance(role_key, str) or role_key not in ECHO_LOGICAL_MODELS:
        return None
    expected_role, spec = ECHO_LOGICAL_MODELS[role_key]["role"], specs_map[eid]
    mid = tech_mid.strip() if isinstance(tech_mid, str) else ""
    if expected_role not in spec.roles or not mid or mid not in spec.models or spec.models[mid].is_template or expected_role not in spec.models[mid].roles:
        return None
    return mid


def _default_pantheon(specs_map: dict[str, EngineSpec], enabled: list[str], preferred_chat: str = "", governance_mode: str = "per_user") -> dict[str, dict[str, Any]]:
    pantheon: dict[str, dict[str, Any]] = {}
    for key, meta in ECHO_LOGICAL_MODELS.items():
        role = meta["role"]
        prefs = ("microsoft-edgetts",) if key == "MODEL_PEITHO" else (preferred_chat, "gemini-codeassist", "gemini-aistudio")
        eid = next((e for e in prefs if e and e in enabled and e in specs_map and role in specs_map[e].roles), "")
        if not eid:
            eid = next((e for e in enabled if e in specs_map and role in specs_map[e].roles and specs_map[e].model_selection_mode == "static"), "")
        mid = ""
        if eid and specs_map[eid].model_selection_mode == "static":
            cand = specs_map[eid].default_role_models.get(key, "")
            mid = cand if (cand in specs_map[eid].models and role in specs_map[eid].models[cand].roles) else ""
        pantheon[key] = {"mode": governance_mode, "engine_id": eid, "model_id": mid, "params": {}}
    return pantheon


def _filter_base_specs(specs_map: dict[str, EngineSpec]) -> dict[str, EngineSpec]:
    """Extrait uniquement les spécifications de moteurs de base (sans instances dérivées -N)."""
    return {
        eid: spec for eid, spec in specs_map.items()
        if not ((p := eid.rpartition("-"))[1] == "-" and p[0] in specs_map and p[2].isascii() and p[2].isdigit() and int(p[2]) >= 2)
    }


def normalize_admin_models_config(raw: Any, *, specs_map: Optional[dict[str, EngineSpec]] = None) -> dict[str, Any]:
    """Normalise la configuration admin `echo.models_admin_config` (v2 + migration v1 + multi-instances)."""
    if specs_map is None:
        from . import discover_engines
        base_specs = discover_engines()
    else:
        base_specs = _filter_base_specs(specs_map)
    if not isinstance(raw, dict):
        all_eids = sorted(base_specs.keys())
        return {
            "version": 2, "governance_mode": "per_user", "enabled_engines": all_eids,
            "engine_instances": {}, "engine_options": {},
            "pantheon": _default_pantheon(base_specs, all_eids),
            "model_overrides": {}, "engine_role_models": {}, "default_bindings": {},
        }

    engine_instances = normalize_engine_instances_map(raw.get("engine_instances"), base_specs)
    eff_specs = build_scope_specs_map(base_specs, engine_instances)

    raw_gov, raw_p = raw.get("governance_mode"), raw.get("pantheon")
    if raw_gov in ("forced", "per_user"):
        governance_mode = raw_gov
    else:
        governance_mode = "forced" if isinstance(raw_p, dict) and any(isinstance(e, dict) and e.get("mode") == "forced" for e in raw_p.values()) else "per_user"

    raw_enabled = raw.get("enabled_engines")
    if isinstance(raw_enabled, list):
        seen: set[str] = set()
        enabled_engines = [e for e in raw_enabled if isinstance(e, str) and e in base_specs and not (e in seen or seen.add(e))]
    else:
        enabled_engines = sorted(base_specs.keys())

    model_overrides = {
        eid: cleaned for eid, mm in (raw.get("model_overrides") or {}).items()
        if eid in eff_specs and isinstance(mm, dict) and (cleaned := {m: c for m, ov in mm.items() if m in eff_specs[eid].models and (c := _clean_model_override(ov))})
    } if isinstance(raw.get("model_overrides"), dict) else {}
    engine_options = {
        eid: {
            str(k): v for k, v in opts.items()
            if k not in {o.key for o in eff_specs[eid].custom_options if o.scope == "model"}
        }
        for eid, opts in (raw.get("engine_options") or {}).items()
        if eid in eff_specs and isinstance(opts, dict)
    } if isinstance(raw.get("engine_options"), dict) else {}
    engine_role_models: dict[str, dict[str, str]] = {}
    if isinstance(raw.get("engine_role_models"), dict):
        for eid, roles_map in raw["engine_role_models"].items():
            if eid in eff_specs and isinstance(roles_map, dict):
                for rk, mid in roles_map.items():
                    if valid := _valid_engine_role_model(eff_specs, eid, rk, mid):
                        engine_role_models.setdefault(eid, {})[rk] = valid

    if isinstance(raw_p, dict):
        pantheon: dict[str, dict[str, Any]] = {}
        for rk, meta in ECHO_LOGICAL_MODELS.items():
            entry = raw_p.get(rk)
            if not isinstance(entry, dict):
                pantheon[rk] = {"mode": governance_mode, "engine_id": "", "model_id": "", "params": {}}
                continue
            eid = str(entry.get("engine_id") or "").strip()
            if eid and (eid not in eff_specs or meta["role"] not in eff_specs[eid].roles):
                eid = ""
            mid = str(entry.get("model_id") or entry.get("tech_model_id") or "").strip() if eid else ""
            pantheon[rk] = {"mode": governance_mode, "engine_id": eid, "model_id": mid, "params": dict(entry["params"]) if isinstance(entry.get("params"), dict) else {}}
            if eid and mid and _valid_engine_role_model(eff_specs, eid, rk, mid):
                engine_role_models.setdefault(eid, {})[rk] = mid
    else:
        pantheon = _default_pantheon(eff_specs, enabled_engines, preferred_chat=str(raw.get("default_chat_engine") or "").strip(), governance_mode=governance_mode)
        src = raw.get("default_bindings") if isinstance(raw.get("default_bindings"), dict) else raw.get("bindings")
        if not isinstance(src, dict):
            src = {k: v for k, v in raw.items() if isinstance(k, str) and k.startswith("MODEL_") and isinstance(v, dict)}
        for rk, entry in src.items():
            if isinstance(entry, dict) and rk in ECHO_LOGICAL_MODELS:
                eid, mid = entry.get("engine_id") or entry.get("engine"), entry.get("tech_model_id") or entry.get("model_id") or entry.get("model")
                if valid := _valid_engine_role_model(eff_specs, eid, rk, mid):
                    engine_role_models.setdefault(eid, {})[rk] = valid
                    if is_engine_enabled(eid, enabled_engines, base_specs):
                        pantheon[rk] = {"mode": governance_mode, "engine_id": eid, "model_id": valid, "params": {}}
        for eid, roles_map in engine_role_models.items():
            if is_engine_enabled(eid, enabled_engines, base_specs):
                for rk, mid in roles_map.items():
                    if not pantheon[rk]["engine_id"] or pantheon[rk]["engine_id"] == eid:
                        pantheon[rk] = {"mode": governance_mode, "engine_id": eid, "model_id": mid, "params": {}}

    return {
        "version": 2, "governance_mode": governance_mode, "enabled_engines": enabled_engines,
        "engine_instances": engine_instances, "engine_options": engine_options,
        "pantheon": pantheon, "model_overrides": model_overrides,
        "engine_role_models": engine_role_models, "default_bindings": {},
    }


def load_admin_models_config(*, force_refresh: bool = False) -> dict[str, Any]:
    """Charge et normalise `echo.models_admin_config` depuis webui.db avec cache TTL 5s."""
    db_path = _resolve_webui_db_path()
    if not db_path:
        return normalize_admin_models_config({})
    now = time.monotonic()
    if not force_refresh:
        with _ADMIN_CFG_LOCK:
            cached = _ADMIN_CFG_CACHE.get(db_path)
            if cached and (now - cached[0]) < 5.0:
                return dict(cached[1])

    val: Any = None
    try:
        with contextlib.closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)) as conn:
            try:
                row = conn.execute("SELECT data FROM config LIMIT 1").fetchone()
            except sqlite3.OperationalError:
                row = None
            if row is not None:
                raw = orjson.loads(row[0]) if isinstance(row[0], (str, bytes)) else row[0]
                if isinstance(raw, dict):
                    val = (raw.get("echo") or {}).get("models_admin_config") or raw.get(ADMIN_MODELS_CONFIG_KEY)
            else:
                with contextlib.suppress(sqlite3.OperationalError):
                    row = conn.execute("SELECT value FROM config WHERE key = ? LIMIT 1", (ADMIN_MODELS_CONFIG_KEY,)).fetchone()
                    if row is not None:
                        val = orjson.loads(row[0]) if isinstance(row[0], (str, bytes)) else row[0]
    except Exception:
        val = None

    cfg = normalize_admin_models_config(val)
    with _ADMIN_CFG_LOCK:
        _ADMIN_CFG_CACHE[db_path] = (now, cfg)
        _ADMIN_CFG_META[db_path] = isinstance(val, dict) and isinstance(val.get("pantheon"), dict)
    return dict(cfg)


def apply_admin_overrides_to_model_spec(model_spec: ModelSpec, engine_id: str, admin_cfg: Optional[dict[str, Any]]) -> ModelSpec:
    """Applique les surcharges admin valides sur une copie de ModelSpec."""
    if not isinstance(admin_cfg, dict):
        return model_spec
    ov = ((admin_cfg.get("model_overrides") or {}).get(engine_id) or {}).get(model_spec.id)
    if not isinstance(ov, dict) or not ov:
        return model_spec
    updates: dict[str, Any] = {}
    if isinstance(ov.get("label"), str) and ov["label"].strip():
        updates["label"] = ov["label"].strip()
    if isinstance(ov.get("max_input_tokens"), int) and not isinstance(ov["max_input_tokens"], bool) and ov["max_input_tokens"] >= 1:
        updates["max_input_tokens"] = ov["max_input_tokens"]
    if "max_output_tokens" in ov:
        mot = ov["max_output_tokens"]
        if mot is None or (isinstance(mot, int) and not isinstance(mot, bool) and mot >= 1):
            updates["max_output_tokens"] = mot
    dtl = ov.get("default_thinking_level")
    if isinstance(dtl, str) and model_spec.thinking is not None and dtl in model_spec.thinking.mapping:
        updates["thinking"] = dataclasses.replace(model_spec.thinking, default_level=dtl)
    return dataclasses.replace(model_spec, **updates) if updates else model_spec


def apply_admin_overrides_to_engine_dict(spec_dict: dict[str, Any], admin_cfg: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Enrichit un dictionnaire public d'EngineSpec avec les états et surcharges admin."""
    out = dict(spec_dict)
    engine_id = str(out.get("engine_id") or "")
    enabled_list = admin_cfg.get("enabled_engines") if isinstance(admin_cfg, dict) and isinstance(admin_cfg.get("enabled_engines"), list) else None
    if enabled_list is None:
        out["enabled"] = True
    elif engine_id in enabled_list:
        out["enabled"] = True
    else:
        try:
            out["enabled"] = is_engine_enabled(engine_id, enabled_list)
        except Exception:
            out["enabled"] = False

    if isinstance(admin_cfg, dict) and isinstance(admin_cfg.get("engine_instances"), dict):
        custom_name = resolve_instance_display_name(engine_id, admin_cfg["engine_instances"], "")
        if custom_name:
            out["display_name"] = custom_name
            out["label"] = custom_name

    overrides = ((admin_cfg.get("model_overrides") or {}).get(engine_id) or {}) if isinstance(admin_cfg, dict) else {}
    raw_models = out.get("models")
    enriched_models: dict[str, Any] = {}
    is_payg = out.get("quota_mode") == "usage_ledger"
    resolve_pricing = None
    if is_payg:
        with contextlib.suppress(Exception):
            from echo_pricing import resolve_model_pricing as resolve_pricing
    if isinstance(raw_models, dict):
        for mid, mdata in raw_models.items():
            mcopy = dict(mdata) if isinstance(mdata, dict) else {}
            ov = overrides.get(mid) if isinstance(overrides.get(mid), dict) else {}
            mcopy["enabled"] = bool(ov.get("enabled", True))
            for field_name in ("label", "max_input_tokens", "max_output_tokens"):
                if field_name in ov:
                    mcopy[field_name] = ov[field_name]
            dtl = ov.get("default_thinking_level")
            if isinstance(dtl, str) and isinstance(mcopy.get("thinking"), dict) and dtl in (mcopy["thinking"].get("supported_levels") or ()):
                mcopy["thinking"] = {**mcopy["thinking"], "default_level": dtl}
            if is_payg:
                try:
                    p = resolve_pricing(engine_id, mid) if resolve_pricing else None
                except Exception:
                    p = None
                mcopy["pricing"] = p.to_public_dict() if p else None
                mcopy["pricing_source"] = "models.dev" if p else None
            enriched_models[mid] = mcopy
        out["models"] = enriched_models

    admin_erm = ((admin_cfg.get("engine_role_models") or {}).get(engine_id) or {}) if isinstance(admin_cfg, dict) else {}
    default_rm = out.get("default_role_models") if isinstance(out.get("default_role_models"), dict) else {}
    effective_role_models: dict[str, str] = {}
    for role_key, default_mid in default_rm.items():
        ov_mid = admin_erm.get(role_key) if isinstance(admin_erm, dict) else None
        if ov_mid and ov_mid in enriched_models and enriched_models[ov_mid].get("enabled", True) is not False:
            effective_role_models[role_key] = ov_mid
        elif default_mid and default_mid in enriched_models and enriched_models[default_mid].get("enabled", True) is not False:
            effective_role_models[role_key] = default_mid
        else:
            expected_role = (ECHO_LOGICAL_MODELS.get(role_key) or {}).get("role")
            fb_mid = next((mid for mid, md in enriched_models.items() if md.get("enabled", True) is not False and (not expected_role or expected_role in (md.get("roles") or ()))), None)
            effective_role_models[role_key] = fb_mid or ""
    out["effective_role_models"] = effective_role_models
    return out
