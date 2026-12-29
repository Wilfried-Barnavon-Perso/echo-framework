# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engine Instances
author: Wilfried BARNAVON
version: 6.69.15.1
description: Résolution, normalisation, allocation et migration des instances multiples déclaratives de moteurs IA.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.15.1: Ajout de filter_inherited_admin_slot_params() (exclut scope='model' en per_user si modèle différent, conserve service_tier).
# 6.69.5.1: Dérivation systématique de short_name ('<short_name> #<k>') dans build_derived_engine_spec().
# 6.64.1.1: Repli default_role_models dans _migrate_legacy_user_bindings() pour dynamic_freeform (héritage legacy AI Studio).
# 6.64.0.1: Ajout de MAX_OUTPUT_TOKENS_OPTION_KEY dans _MODEL_SCOPED_EXTRAS.
# 6.63.3.1: Création du module de gestion des instances multiples déclaratives (max_instances, parsing, normalisation et helpers de liaisons).

import dataclasses
import re
from typing import Any, Optional

from .specs import (
    CONTEXT_WINDOW_OPTION_KEY, ENGINE_OPTIONS_KEY_PREFIX,
    MAX_OUTPUT_TOKENS_OPTION_KEY, ROLE_CHAT,
    ROLE_DISTILL, ROLE_IMAGE_GEN, ROLE_STT, ROLE_TTS, EngineSpec,
)

ENGINE_INSTANCES_SETTINGS_KEY = "engine_instances"
MAX_INSTANCE_DISPLAY_NAME_LEN = 48

_LOGICAL_KEY_TO_ROLE: dict[str, str] = {
    "MODEL_ZEPHYR": ROLE_CHAT, "MODEL_APOLLO": ROLE_CHAT,
    "MODEL_PROMETHEUS": ROLE_CHAT, "MODEL_ATHENA": ROLE_CHAT,
    "MODEL_DIONYSOS": ROLE_DISTILL, "MODEL_HERMES": ROLE_STT, "MODEL_STT": ROLE_STT,
    "MODEL_PEITHO": ROLE_TTS, "MODEL_TTS": ROLE_TTS, "MODEL_HEPHAESTUS": ROLE_IMAGE_GEN,
}

_LEGACY_ROLE_OPT_KEYS: dict[str, str] = {
    "MODEL_ZEPHYR": "model_zephyr", "MODEL_APOLLO": "model_apollo",
    "MODEL_PROMETHEUS": "model_prometheus", "MODEL_ATHENA": "model_athena",
    "MODEL_DIONYSOS": "model_dionysos", "MODEL_HERMES": "model_hermes",
    "MODEL_PEITHO": "model_peitho", "MODEL_HEPHAESTUS": "model_hephaestus",
}

_MODEL_SCOPED_EXTRAS: frozenset[str] = frozenset({
    CONTEXT_WINDOW_OPTION_KEY, MAX_OUTPUT_TOKENS_OPTION_KEY, "service_tier", "thinking_level",
})


def _resolve_base_specs(base_specs: Optional[dict[str, EngineSpec]]) -> dict[str, EngineSpec]:
    """Résout paresseusement le registre des moteurs de base si non fourni."""
    if base_specs is not None:
        return base_specs
    from . import discover_engines
    return discover_engines()


def parse_instance_id(engine_id: str, base_specs: Optional[dict[str, EngineSpec]] = None) -> Optional[tuple[str, int]]:
    """Décompose un identifiant d'instance en (base_engine_id, instance_index) si valide."""
    eid = str(engine_id or "").strip()
    if not eid:
        return None
    specs = _resolve_base_specs(base_specs)
    if eid in specs:
        return (eid, 1)
    base_id, sep, raw_idx = eid.rpartition("-")
    if sep != "-" or base_id not in specs or not (raw_idx.isascii() and raw_idx.isdigit()):
        return None
    idx = int(raw_idx)
    return (base_id, idx) if str(idx) == raw_idx and 2 <= idx <= int(specs[base_id].max_instances) else None


def resolve_base_engine_id(engine_id: str, base_specs: Optional[dict[str, EngineSpec]] = None) -> Optional[str]:
    """Retourne l'identifiant du moteur de base associé à engine_id, ou None."""
    parsed = parse_instance_id(engine_id, base_specs)
    return parsed[0] if parsed is not None else None


def is_known_engine_id(engine_id: str, base_specs: Optional[dict[str, EngineSpec]] = None) -> bool:
    """Indique si engine_id correspond à un moteur de base ou à une instance dérivée valide."""
    return parse_instance_id(engine_id, base_specs) is not None


def is_engine_enabled(engine_id: str, enabled_engines: Any, base_specs: Optional[dict[str, EngineSpec]] = None) -> bool:
    """Vérifie si le moteur de base de engine_id est activé dans enabled_engines."""
    base_id = resolve_base_engine_id(engine_id, base_specs)
    if base_id is None:
        return False
    if enabled_engines is None:
        return True
    return base_id == enabled_engines if isinstance(enabled_engines, str) else base_id in set(enabled_engines)


def build_derived_engine_spec(base_spec: EngineSpec, instance_index: int) -> EngineSpec:
    """Construit la spécification dérivée d'une instance à partir de son moteur de base."""
    if instance_index == 1:
        return base_spec
    if 2 <= instance_index <= int(base_spec.max_instances):
        return dataclasses.replace(
            base_spec,
            engine_id=f"{base_spec.engine_id}-{instance_index}",
            label=f"{base_spec.label} #{instance_index}",
            short_name=f"{base_spec.short_name} #{instance_index}",
            max_instances=1,
        )
    raise ValueError(f"Index d'instance invalide ({instance_index}) pour '{base_spec.engine_id}'.")


def sanitize_instance_display_name(raw_name: Any, *, existing_labels_lower: Optional[set[str]] = None) -> str:
    """Valide et normalise le libellé personnalisé d'une instance."""
    if raw_name is None or raw_name == "":
        return ""
    text = str(raw_name)
    for ch in text:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or (0x202A <= code <= 0x202E) or (0x2066 <= code <= 0x2069):
            raise ValueError("Caractère de contrôle ou bidi interdit dans le nom d'instance.")
    clean = re.sub(r"\s+", " ", text.strip())
    if len(clean) > MAX_INSTANCE_DISPLAY_NAME_LEN:
        raise ValueError(f"Nom d'instance trop long ({len(clean)} > {MAX_INSTANCE_DISPLAY_NAME_LEN}).")
    if clean and existing_labels_lower and clean.lower() in existing_labels_lower:
        raise ValueError(f"Nom d'instance déjà utilisé : '{clean}'.")
    return clean


def normalize_engine_instances_map(raw: Any, base_specs: Optional[dict[str, EngineSpec]] = None) -> dict[str, dict[str, Any]]:
    """Normalise un dictionnaire d'instances déclarées et filtre les entrées invalides."""
    if not isinstance(raw, dict):
        return {}
    specs = _resolve_base_specs(base_specs)
    out: dict[str, dict[str, Any]] = {}
    for eid, entry in raw.items():
        parsed = parse_instance_id(eid, specs)
        if parsed is None:
            continue
        base_id, idx = parsed
        raw_name = entry.get("display_name", "") if isinstance(entry, dict) else ""
        try:
            clean_name = sanitize_instance_display_name(raw_name)
        except ValueError:
            clean_name = ""
        if idx == 1 and not clean_name:
            continue
        canon_eid = base_id if idx == 1 else f"{base_id}-{idx}"
        out[canon_eid] = {"base_engine_id": base_id, "instance_index": idx, "display_name": clean_name}
    return out


def allocate_next_instance_id(base_engine_id: str, instances_map: dict[str, dict[str, Any]], base_specs: Optional[dict[str, EngineSpec]] = None) -> tuple[str, int]:
    """Alloue le plus petit identifiant d'instance libre pour un moteur multi-instances."""
    specs = _resolve_base_specs(base_specs)
    if base_engine_id not in specs:
        raise KeyError(base_engine_id)
    base_spec = specs[base_engine_id]
    if int(base_spec.max_instances) <= 1:
        raise ValueError("multi_instance_unsupported")
    used = {parsed[1] for eid in (instances_map or {}) if (parsed := parse_instance_id(eid, specs)) is not None and parsed[0] == base_engine_id}
    for k in range(2, int(base_spec.max_instances) + 1):
        if k not in used:
            return (f"{base_engine_id}-{k}", k)
    raise ValueError("max_instances_reached")


def resolve_instance_display_name(engine_id: str, instances_map: Optional[dict[str, Any]], default_label: str = "") -> str:
    """Retourne le display_name personnalisé d'une instance ou default_label."""
    if isinstance(instances_map, dict):
        entry = instances_map.get(engine_id)
        if isinstance(entry, dict):
            name = str(entry.get("display_name") or "").strip()
            if name:
                return name
    return default_label


def build_scope_specs_map(
    base_specs: dict[str, EngineSpec],
    instances_map: Optional[dict[str, Any]] = None,
    extra_eids: Optional[set[str]] = None,
) -> dict[str, EngineSpec]:
    """Construit le catalogue complet EngineSpec incluant les instances déclarées et extra_eids."""
    out: dict[str, EngineSpec] = dict(base_specs)
    candidates = list(instances_map.keys()) if isinstance(instances_map, dict) else []
    candidates.extend(extra_eids or ())
    for eid in candidates:
        if eid in out:
            continue
        parsed = parse_instance_id(eid, base_specs)
        if parsed is not None:
            canon = parsed[0] if parsed[1] == 1 else f"{parsed[0]}-{parsed[1]}"
            if canon not in out:
                out[canon] = build_derived_engine_spec(base_specs[parsed[0]], parsed[1])
    return out


def _extract_entry(mapping: Optional[dict[str, Any]], canonical_key: str, raw_key: str) -> dict[str, Any]:
    """Extrait un sous-dictionnaire par clé canonique avec repli sur une clé brute."""
    if not isinstance(mapping, dict):
        return {}
    entry = mapping.get(canonical_key)
    return entry if isinstance(entry, dict) else (mapping.get(raw_key) if isinstance(mapping.get(raw_key), dict) else {})


def _read_engine_options(bindings: Optional[dict[str, Any]], eid: str) -> dict[str, Any]:
    """Lit les options d'un moteur depuis ENGINE_OPTIONS:<eid> ou, en repli, CHAT_ENGINE.options."""
    if not isinstance(bindings, dict):
        return {}
    eng_opts_entry = bindings.get(f"{ENGINE_OPTIONS_KEY_PREFIX}{eid}")
    if isinstance(eng_opts_entry, dict) and isinstance(eng_opts_entry.get("options"), dict):
        return dict(eng_opts_entry["options"])
    user_chat = _extract_entry(bindings, "CHAT_ENGINE", "CHAT_ENGINE")
    if isinstance(user_chat.get("options"), dict) and (user_chat.get("engine_id") or user_chat.get("engine")) == eid:
        return dict(user_chat["options"])
    return {}


def _split_options_by_scope(spec: EngineSpec, opts: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sépare un dict d'options en (scope=engine, scope=model) en ignorant les clés legacy model_*."""
    legacy = set(_LEGACY_ROLE_OPT_KEYS.values())
    model_keys = {opt.key for opt in spec.custom_options if opt.scope == "model"} | _MODEL_SCOPED_EXTRAS
    eng_opts, mod_opts = {}, {}
    for k, v in (opts or {}).items():
        if k in legacy:
            continue
        (mod_opts if k in model_keys else eng_opts)[k] = v
    return eng_opts, mod_opts


def filter_inherited_admin_slot_params(
    spec: EngineSpec, admin_slot: dict[str, Any], engine_id: str, user_model_id: str,
) -> dict[str, Any]:
    """Filtre les paramètres admin hérités en per_user (retire scope='model' si le modèle diverge, conserve service_tier)."""
    if admin_slot.get("engine_id") != engine_id or not isinstance(admin_slot.get("params"), dict):
        return {}
    admin_mid = str(admin_slot.get("model_id") or "").strip()
    u_mid = str(user_model_id or "").strip()
    params = admin_slot["params"]
    if u_mid and u_mid != admin_mid:
        eng_opts, _ = _split_options_by_scope(spec, params)
        if "service_tier" in params:
            eng_opts["service_tier"] = params["service_tier"]
        return eng_opts
    return dict(params)


def _migrate_legacy_user_bindings(
    raw_bindings: Optional[dict[str, Any]], known_specs: dict[str, EngineSpec],
) -> dict[str, dict[str, Any]]:
    """Migration read-time (sans écriture disque) des anciens bindings CHAT_ENGINE / model_*."""
    if not isinstance(raw_bindings, dict):
        return {}
    out: dict[str, dict[str, Any]] = dict(raw_bindings)
    user_chat = _extract_entry(raw_bindings, "CHAT_ENGINE", "CHAT_ENGINE")
    chat_eid = str(user_chat.get("engine_id") or user_chat.get("engine") or "").strip()
    if chat_eid not in known_specs:
        return out
    spec = known_specs[chat_eid]
    chat_opts = _read_engine_options(raw_bindings, chat_eid)
    _, mod_opts = _split_options_by_scope(spec, chat_opts)
    z_tag = str(chat_opts.get("model_zephyr") or "").strip()
    for rk, opt_key in _LEGACY_ROLE_OPT_KEYS.items():
        if rk in out:
            continue
        role = _LOGICAL_KEY_TO_ROLE.get(rk, ROLE_CHAT)
        if role not in spec.roles:
            continue
        if spec.model_selection_mode == "dynamic_freeform":
            tag = str(chat_opts.get(opt_key) or "").strip()
            if not tag and rk in ("MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA", "MODEL_DIONYSOS"):
                tag = z_tag
            if not tag:
                tag = str(spec.default_role_models.get(rk) or "").strip()
            if tag:
                out[rk] = {"engine_id": chat_eid, "tech_model_id": tag, "options": dict(mod_opts)}
        else:
            out[rk] = {"engine_id": chat_eid, "tech_model_id": spec.default_role_models.get(rk, ""), "options": dict(mod_opts)}
    return out


def _read_session_engine_id(
    user_id: str, chat_id: Optional[str], users_root: Optional[str], known_specs: dict[str, EngineSpec],
) -> Optional[str]:
    """Lit le moteur scellé legacy session.db::echo_settings.engine_id (compatibilité pré-Lot 2)."""
    raw_cid = str(chat_id or "").strip()
    if not user_id or not raw_cid or raw_cid in {"_new", "stateless_bypass"}:
        return None
    try:
        import os
        from echo_state_manager import EchoStateManager
        sm = EchoStateManager(user_id=user_id, chat_id=raw_cid, db_root_dir=users_root)
        if os.path.exists(sm.db_path):
            with sm._get_connection(readonly=True) as conn:
                row = conn.execute("SELECT value FROM echo_settings WHERE key = 'engine_id'").fetchone()
                cand = row[0].strip() if row and isinstance(row[0], str) else ""
                return cand if cand and (cand in known_specs or is_known_engine_id(cand)) else None
    except Exception:
        return None
    return None
