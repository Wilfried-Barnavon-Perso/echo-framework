# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engines Registry & Router
author: Wilfried BARNAVON
version: 6.69.7.1
description: Registre d'auto-découverte des moteurs IA et routeur façade EchoEngineRouter.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.7.1: Ordre except GeminiPromptBlockedError avant FatalAPIError dans call_cascade (Bug P1).
# 6.69.5.1: Ré-export des helpers SSOT format_logical_model_label() et format_model_status_display().
# 6.67.6.1: Ajout de synthesize_tts_stream() (TtsAudioStream) et normalisation/tri sort_tts_voices() dans list_tts_voices().
# 6.67.5.1: Retrait du faux positive has_eval_override sur CHAT_ENGINE dans bindings_override (mode forced respecté).
# 6.67.0.1: Repli automatique ROLE_DISTILL -> MODEL_ZEPHYR dans _prepare_dispatch() si le moteur résolu n'a pas d'identifiants actifs.

import importlib
import inspect
import threading
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root

from .base import BaseEngine
from .instances import (  # noqa: F401
    ENGINE_INSTANCES_SETTINGS_KEY, MAX_INSTANCE_DISPLAY_NAME_LEN,
    _LEGACY_ROLE_OPT_KEYS, _LOGICAL_KEY_TO_ROLE, _MODEL_SCOPED_EXTRAS,
    _extract_entry, _migrate_legacy_user_bindings, _read_engine_options,
    _read_session_engine_id, _split_options_by_scope,
    allocate_next_instance_id, build_derived_engine_spec, build_scope_specs_map,
    is_engine_enabled, is_known_engine_id, normalize_engine_instances_map,
    parse_instance_id, resolve_base_engine_id, resolve_instance_display_name,
    sanitize_instance_display_name,
)
from .specs import (
    ROLE_CHAT, ROLE_DISTILL, ROLE_TTS,
    ContextWindowExceededError, EngineRoleUnavailableError, EngineSpec, ModelSpec,
)
from .tts_specs import TtsAudioStream, sort_tts_voices

_REGISTRY_LOCK = threading.RLock()
_ENGINE_SPECS: dict[str, EngineSpec] = {}
_ENGINE_CLASSES: dict[str, type[BaseEngine]] = {}
_ENGINE_INSTANCES: dict[str, BaseEngine] = {}
_DISCOVERED = False
_UNSET = object()

_LOGICAL_KEY_ALIASES: dict[str, str] = {
    "MODEL_DISTILLATION": "MODEL_DIONYSOS",
    "MODEL_IMAGE_GEN": "MODEL_HEPHAESTUS",
}


def register_engine(spec: EngineSpec, engine_cls: type[BaseEngine]) -> None:
    """Enregistre explicitement une EngineSpec et sa classe pilote associée."""
    if not isinstance(spec, EngineSpec):
        raise TypeError("spec doit être une instance de EngineSpec.")
    if not (isinstance(engine_cls, type) and issubclass(engine_cls, BaseEngine)):
        raise TypeError("engine_cls doit hériter de BaseEngine.")
    with _REGISTRY_LOCK:
        prev_cls = _ENGINE_CLASSES.get(spec.engine_id)
        prev_spec = _ENGINE_SPECS.get(spec.engine_id)
        _ENGINE_SPECS[spec.engine_id] = spec
        _ENGINE_CLASSES[spec.engine_id] = engine_cls
        if prev_cls is not engine_cls or prev_spec != spec:
            _ENGINE_INSTANCES.pop(spec.engine_id, None)
            prefix = f"{spec.engine_id}-"
            for cached_eid in [k for k in _ENGINE_INSTANCES if k.startswith(prefix)]:
                _ENGINE_INSTANCES.pop(cached_eid, None)


def discover_engines(force: bool = False) -> dict[str, EngineSpec]:
    """Auto-découvre les sous-packages moteurs exposant ENGINE_SPEC et ENGINE_CLASS."""
    global _DISCOVERED
    with _REGISTRY_LOCK:
        if _DISCOVERED and not force:
            return dict(_ENGINE_SPECS)
        pkg_dir = Path(__file__).resolve().parent
        for entry in sorted(pkg_dir.iterdir(), key=lambda p: p.name):
            if entry.name.startswith("_") or not entry.is_dir() or not (entry / "__init__.py").is_file():
                continue
            mod = importlib.import_module(f"{__name__}.{entry.name}")
            spec = getattr(mod, "ENGINE_SPEC", None)
            engine_cls = getattr(mod, "ENGINE_CLASS", None)
            if isinstance(spec, EngineSpec) and isinstance(engine_cls, type) and issubclass(engine_cls, BaseEngine):
                register_engine(spec, engine_cls)
        _DISCOVERED = True
        return dict(_ENGINE_SPECS)


def get_engine_spec(engine_id: str) -> EngineSpec:
    """Retourne l'EngineSpec d'un moteur enregistré ou d'une instance dérivée valide."""
    discover_engines()
    with _REGISTRY_LOCK:
        if engine_id in _ENGINE_SPECS:
            return _ENGINE_SPECS[engine_id]
        parsed = parse_instance_id(engine_id, _ENGINE_SPECS)
        if parsed is not None:
            return build_derived_engine_spec(_ENGINE_SPECS[parsed[0]], parsed[1])
        raise KeyError(f"Moteur inconnu: {engine_id}")


def get_engine(engine_id: str) -> BaseEngine:
    """Retourne l'instance singleton du pilote pour un moteur ou une instance dérivée."""
    discover_engines()
    with _REGISTRY_LOCK:
        if engine_id in _ENGINE_CLASSES:
            inst = _ENGINE_INSTANCES.get(engine_id)
            if inst is None:
                inst = _ENGINE_CLASSES[engine_id](_ENGINE_SPECS[engine_id])
                _ENGINE_INSTANCES[engine_id] = inst
            return inst
        parsed = parse_instance_id(engine_id, _ENGINE_SPECS)
        if parsed is None:
            raise KeyError(f"Moteur inconnu: {engine_id}")
        base_id, idx = parsed
        inst = _ENGINE_INSTANCES.get(engine_id)
        if inst is None:
            derived_spec = build_derived_engine_spec(_ENGINE_SPECS[base_id], idx)
            inst = _ENGINE_CLASSES[base_id](derived_spec)
            _ENGINE_INSTANCES[engine_id] = inst
        return inst


def list_engine_specs(role: Optional[str] = None) -> list[EngineSpec]:
    """Liste les spécifications des moteurs enregistrés, filtrables par rôle."""
    discover_engines()
    with _REGISTRY_LOCK:
        return sorted((s for s in _ENGINE_SPECS.values() if role is None or role in s.roles), key=lambda s: s.engine_id)


def list_engines(role: Optional[str] = None) -> list[BaseEngine]:
    """Liste les instances des moteurs enregistrés, filtrables par rôle."""
    return [get_engine(spec.engine_id) for spec in list_engine_specs(role=role)]


def get_all_continuity_part_keys() -> frozenset[str]:
    """Retourne l'union des clés de continuité déclarées par tous les moteurs."""
    keys: set[str] = set()
    for spec in list_engine_specs():
        keys.update(spec.continuity_part_keys)
    return frozenset(keys)


def _find_model_by_modality(engine: BaseEngine, modality: str) -> Optional[ModelSpec]:
    return next((m for m in engine.spec.models.values() if modality in m.modalities), None)


def _filter_callable_kwargs(fn: Any, candidate: dict[str, Any]) -> dict[str, Any]:
    sig = inspect.signature(fn)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return candidate
    return {k: v for k, v in candidate.items() if k in sig.parameters}


class EchoEngineRouter:
    """Façade unique de routage des appels IA vers les moteurs enregistrés."""

    def resolve_binding(
        self, user_id: str, logical_model_key: str, *, chat_id: Optional[str] = None,
        bindings_override: Optional[dict[str, dict]] = None, admin_config_override: Optional[dict] = None,
        users_root: Optional[str] = None, sealed_engine_id_override: Any = _UNSET,
    ) -> tuple[BaseEngine, ModelSpec, dict]:
        """Résout (engine, model_spec, options) selon la gouvernance Panthéon v2 (forced / per_user strict)."""
        base_specs = discover_engines()
        raw_admin = load_admin_models_config() if admin_config_override is None else admin_config_override
        is_explicit_v2 = (
            is_admin_pantheon_explicit()
            if (admin_config_override is None or admin_config_override == load_admin_models_config())
            else (isinstance(admin_config_override, dict) and isinstance(admin_config_override.get("pantheon"), dict))
        )
        admin_cfg = normalize_admin_models_config(raw_admin, specs_map=base_specs)
        canonical_key = _LOGICAL_KEY_ALIASES.get(logical_model_key, logical_model_key)
        target_role = _LOGICAL_KEY_TO_ROLE.get(canonical_key, ROLE_CHAT)
        enabled_set = set(admin_cfg.get("enabled_engines") or [])
        admin_slot = (admin_cfg.get("pantheon") or {}).get(canonical_key) or {}
        admin_eid, admin_mid = str(admin_slot.get("engine_id") or "").strip(), str(admin_slot.get("model_id") or "").strip()
        mode = "forced" if admin_cfg.get("governance_mode") == "forced" else "per_user"

        raw_user_bindings = bindings_override
        user_instances: dict[str, Any] = {}
        if user_id:
            try:
                from echo_state_manager import EchoStateManager
                sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
                if raw_user_bindings is None:
                    raw_user_bindings = sm.get_user_model_bindings()
                if mode == "per_user":
                    try:
                        user_instances = sm.get_user_engine_instances()
                    except Exception:
                        user_instances = {}
            except Exception:
                if raw_user_bindings is None:
                    raw_user_bindings = {}
        if isinstance(raw_user_bindings, dict) and any(k in _LOGICAL_KEY_TO_ROLE and isinstance(v, dict) and str(v.get("engine_id") or v.get("engine") or "").strip() for k, v in raw_user_bindings.items()):
            is_explicit_v2 = True

        scope_instances = (admin_cfg.get("engine_instances") or {}) if mode == "forced" else user_instances
        extra_eids: set[str] = set()
        if sealed_engine_id_override is not _UNSET and isinstance(sealed_engine_id_override, str) and sealed_engine_id_override.strip():
            extra_eids.add(sealed_engine_id_override.strip())
        if isinstance(bindings_override, dict):
            for v in bindings_override.values():
                if isinstance(v, dict) and (ov_eid := str(v.get("engine_id") or v.get("engine") or "").strip()):
                    extra_eids.add(ov_eid)
        if mode == "per_user" and (slot_eid_raw := str(admin_slot.get("engine_id") or "").strip()):
            extra_eids.add(slot_eid_raw)
        known_specs = build_scope_specs_map(base_specs, scope_instances, extra_eids=extra_eids)
        eff_bindings = _migrate_legacy_user_bindings(raw_user_bindings, known_specs)

        cand_sealed = sealed_engine_id_override.strip() if (sealed_engine_id_override is not _UNSET and isinstance(sealed_engine_id_override, str)) else ""
        eval_sealed = cand_sealed if (cand_sealed and (cand_sealed in known_specs or is_known_engine_id(cand_sealed, base_specs))) else None
        sess_sealed = None if (eval_sealed or is_explicit_v2) else _read_session_engine_id(user_id, chat_id, users_root, known_specs)
        eff_sealed = eval_sealed or sess_sealed
        has_eval_override = bool(eval_sealed)

        engine_id, model_id, user_params = "", "", {}
        if mode == "forced" and not has_eval_override:
            engine_id, model_id = str(admin_slot.get("engine_id") or "").strip(), str(admin_slot.get("model_id") or "").strip()
            eff_cred_uid, eff_cred_root = ECHO_ADMIN_CRED_UID, resolve_admin_engines_root(users_root)
            if not engine_id or engine_id not in known_specs or (enabled_set and not is_engine_enabled(engine_id, enabled_set, base_specs)):
                if target_role == ROLE_DISTILL and canonical_key != "MODEL_ZEPHYR":
                    return self.resolve_binding(user_id, "MODEL_ZEPHYR", chat_id=chat_id, bindings_override=bindings_override,
                                                admin_config_override=admin_cfg, users_root=users_root, sealed_engine_id_override=sealed_engine_id_override)
                raise EngineRoleUnavailableError(canonical_key, target_role, engine_id or None)
        else:
            # Mode per_user STRICT : jamais de repli vers les identifiants _admin.
            eff_cred_uid, eff_cred_root = user_id, users_root
            user_entry = _extract_entry(eff_bindings, canonical_key, logical_model_key)
            ue_eid = str(user_entry.get("engine_id") or user_entry.get("engine") or "").strip()
            if eff_sealed and (target_role in known_specs[eff_sealed].roles or eval_sealed):
                engine_id = eff_sealed
                if ue_eid == eff_sealed:
                    model_id = str(user_entry.get("tech_model_id") or user_entry.get("model_id") or "").strip()
                    user_params = dict(user_entry["options"]) if isinstance(user_entry.get("options"), dict) else {}
            elif user_entry and ue_eid:
                if ue_eid not in known_specs or (enabled_set and not is_engine_enabled(ue_eid, enabled_set, base_specs)):
                    raise EngineRoleUnavailableError(canonical_key, target_role, ue_eid)
                engine_id = ue_eid
                model_id = str(user_entry.get("tech_model_id") or user_entry.get("model_id") or "").strip()
                user_params = dict(user_entry["options"]) if isinstance(user_entry.get("options"), dict) else {}
            else:
                slot_eid = str(admin_slot.get("engine_id") or "").strip()
                if slot_eid and slot_eid in known_specs and (not enabled_set or is_engine_enabled(slot_eid, enabled_set, base_specs)):
                    engine_id, model_id = slot_eid, str(admin_slot.get("model_id") or "").strip()
                if not is_explicit_v2 and user_id and target_role != ROLE_TTS and (not engine_id or not get_engine(engine_id).has_active_credentials(user_id, users_root=users_root)):
                    alt = next((e for e in known_specs if is_engine_enabled(e, enabled_set, base_specs) and target_role in known_specs[e].roles and get_engine(e).has_active_credentials(user_id, users_root=users_root)), "")
                    if alt:
                        engine_id, model_id = alt, ""
            if not engine_id:
                if target_role == ROLE_DISTILL and canonical_key != "MODEL_ZEPHYR":
                    return self.resolve_binding(user_id, "MODEL_ZEPHYR", chat_id=chat_id, bindings_override=bindings_override,
                                                admin_config_override=admin_cfg, users_root=users_root, sealed_engine_id_override=sealed_engine_id_override)
                raise EngineRoleUnavailableError(canonical_key, target_role)

        engine = get_engine(engine_id)
        options: dict[str, Any] = dict((admin_cfg.get("engine_options") or {}).get(engine_id) or {})
        if mode == "forced" and not has_eval_override:
            if isinstance(admin_slot.get("params"), dict):
                options.update(admin_slot["params"])
        else:
            u_eng_opts, _ = _split_options_by_scope(engine.spec, _read_engine_options(raw_user_bindings, engine_id))
            options.update(u_eng_opts)
            if admin_slot.get("engine_id") == engine_id and isinstance(admin_slot.get("params"), dict):
                options.update(admin_slot["params"])
            options.update(user_params)

        if mode == "forced" and not has_eval_override:
            effective_mid = model_id or engine.spec.default_role_models.get(canonical_key) or engine.spec.default_role_models.get(logical_model_key) or ""
        else:
            inherited_admin_mid = admin_mid if (admin_eid == engine_id and not has_eval_override) else ""
            effective_mid = model_id or inherited_admin_mid or engine.spec.default_role_models.get(canonical_key) or engine.spec.default_role_models.get(logical_model_key) or ""
        all_overrides = admin_cfg.get("model_overrides") or {}
        model_overrides = all_overrides.get(engine_id) or {}
        if engine.spec.model_selection_mode == "static":
            target_mid = effective_mid or ((admin_cfg.get("engine_role_models") or {}).get(engine_id) or {}).get(canonical_key)
            try:
                resolved_model = self._resolve_model_failsafe(
                    engine, canonical_key, logical_model_key, target_role, target_mid, model_overrides=model_overrides
                )
            except EngineRoleUnavailableError:
                if target_role == ROLE_DISTILL and canonical_key != "MODEL_ZEPHYR":
                    return self.resolve_binding(user_id, "MODEL_ZEPHYR", chat_id=chat_id, bindings_override=bindings_override,
                                                admin_config_override=admin_cfg, users_root=users_root, sealed_engine_id_override=sealed_engine_id_override)
                raise
        else:
            try:
                resolved_model = engine.build_dynamic_model_spec(effective_mid, target_role)
            except EngineRoleUnavailableError:
                if target_role == ROLE_DISTILL and canonical_key != "MODEL_ZEPHYR":
                    return self.resolve_binding(user_id, "MODEL_ZEPHYR", chat_id=chat_id, bindings_override=bindings_override,
                                                admin_config_override=admin_cfg, users_root=users_root, sealed_engine_id_override=sealed_engine_id_override)
                raise EngineRoleUnavailableError(canonical_key, target_role, engine.spec.engine_id)

        admin_spec = apply_admin_overrides_to_model_spec(resolved_model, engine_id, admin_cfg)
        options["_binding_mode"] = mode
        options["_cred_user_id"] = eff_cred_uid
        options["_cred_users_root"] = eff_cred_root
        options["_engine_display_name"] = resolve_instance_display_name(engine_id, scope_instances, engine.spec.label)
        effective_spec = engine.resolve_effective_model_spec(user_id, admin_spec, options, users_root=users_root)
        return engine, effective_spec, options

    def has_active_credentials(
        self, user_id: str, engine_id: Optional[str] = None, *,
        logical_model_key: Optional[str] = None, chat_id: Optional[str] = None,
        users_root: Optional[str] = None,
    ) -> bool:
        """Vérifie si l'utilisateur (ou _admin en mode forced) dispose d'identifiants actifs."""
        if logical_model_key is not None:
            try:
                engine, _, opts = self.resolve_binding(user_id, logical_model_key, chat_id=chat_id, users_root=users_root)
            except EngineRoleUnavailableError:
                return False
            return bool(engine.has_active_credentials(opts.get("_cred_user_id", user_id), users_root=opts.get("_cred_users_root", users_root)))
        if engine_id is not None:
            return bool(get_engine(str(engine_id)).has_active_credentials(user_id, users_root=users_root))
        return self.has_active_credentials(user_id, logical_model_key="MODEL_ZEPHYR", chat_id=chat_id, users_root=users_root)

    @staticmethod
    def _resolve_model_failsafe(
        engine: BaseEngine, canonical_key: str, raw_key: str, target_role: str, tech_model_id: Optional[str],
        *, model_overrides: Optional[dict[str, Any]] = None,
    ) -> ModelSpec:
        models = engine.spec.models

        def _is_enabled(mid: str) -> bool:
            ov = model_overrides.get(mid) if isinstance(model_overrides, dict) else None
            return bool(ov.get("enabled", True)) if isinstance(ov, dict) else True

        if tech_model_id and tech_model_id in models and not models[tech_model_id].is_template and target_role in models[tech_model_id].roles and _is_enabled(tech_model_id):
            return models[tech_model_id]
        default_id = engine.spec.default_role_models.get(canonical_key) or engine.spec.default_role_models.get(raw_key)
        if default_id and default_id in models and not models[default_id].is_template and target_role in models[default_id].roles and _is_enabled(default_id):
            return models[default_id]
        for candidate in models.values():
            if not candidate.is_template and target_role in candidate.roles and _is_enabled(candidate.id):
                return candidate
        raise EngineRoleUnavailableError(canonical_key, target_role, engine.spec.engine_id)

    def get_context_limits(self, user_id: str, logical_model_key: str, **kwargs: Any) -> tuple[Optional[int], Optional[int]]:
        """Retourne (max_input_tokens, max_output_tokens) pour une clé logique."""
        _, model_spec, _ = self.resolve_binding(user_id, logical_model_key, **kwargs)
        return model_spec.max_input_tokens, model_spec.max_output_tokens

    def resolve_capability_engine(
        self,
        user_id: str,
        modality: str,
        *,
        preferred_engine_id: Optional[str] = None,
        bindings_override: Optional[dict] = None,
    ) -> Optional[tuple[BaseEngine, ModelSpec]]:
        """Résout un couple (engine, model_spec) supportant la modalité demandée."""
        _ = user_id
        tried: set[str] = set()
        candidates: list[str] = [preferred_engine_id] if preferred_engine_id else []
        if isinstance(bindings_override, dict):
            for entry in bindings_override.values():
                if isinstance(entry, dict) and (eid := entry.get("engine_id") or entry.get("engine")):
                    candidates.append(str(eid))

        for eid in candidates:
            if eid in tried:
                continue
            tried.add(eid)
            try:
                engine = get_engine(eid)
            except KeyError:
                continue
            if (model_spec := _find_model_by_modality(engine, modality)) is not None:
                return engine, model_spec
        for engine in list_engines():
            if engine.spec.engine_id not in tried and (model_spec := _find_model_by_modality(engine, modality)) is not None:
                return engine, model_spec
        return None

    def _prepare_dispatch(
        self, user_id: str, logical_model_key: str, kwargs: dict[str, Any]
    ) -> tuple[BaseEngine, ModelSpec, dict[str, Any], dict[str, Any]]:
        chat_id = kwargs.pop("chat_id", None)
        bindings_override = kwargs.pop("bindings_override", None)
        admin_config_override = kwargs.pop("admin_config_override", None)
        users_root = kwargs.pop("users_root", None)
        engine, model_spec, options = self.resolve_binding(
            user_id, logical_model_key, chat_id=chat_id,
            bindings_override=bindings_override, admin_config_override=admin_config_override,
            users_root=users_root,
        )
        cred_user_id = options.get("_cred_user_id", user_id)
        cred_users_root = options.get("_cred_users_root", users_root)
        canonical_key = _LOGICAL_KEY_ALIASES.get(logical_model_key, logical_model_key)
        target_role = _LOGICAL_KEY_TO_ROLE.get(canonical_key, ROLE_CHAT)
        if not engine.has_active_credentials(cred_user_id, users_root=cred_users_root):
            if target_role == ROLE_DISTILL and canonical_key != "MODEL_ZEPHYR":
                fb_kwargs = {
                    **kwargs,
                    "chat_id": chat_id,
                    "bindings_override": bindings_override,
                    "admin_config_override": admin_config_override,
                    "users_root": users_root,
                }
                return self._prepare_dispatch(user_id, "MODEL_ZEPHYR", fb_kwargs)
            raise EngineRoleUnavailableError(canonical_key, target_role, engine.spec.engine_id)
        if kwargs.get("service_tier") is None and options.get("service_tier"):
            kwargs["service_tier"] = options["service_tier"]
        if kwargs.get("requested_thinking") is None and (tl := str(options.get("thinking_level") or "").strip()):
            kwargs["requested_thinking"] = tl
        raw_mot = options.get("max_output_tokens")
        user_mot_set = False
        if raw_mot is not None and not isinstance(raw_mot, bool):
            try:
                user_mot_set = int(str(raw_mot).strip() if isinstance(raw_mot, str) else raw_mot) > 0
            except (TypeError, ValueError):
                user_mot_set = False
        engine_mot_set = (
            model_spec.max_output_tokens is not None
            if engine.spec.model_selection_mode == "static"
            else any(target_role in m.roles and m.max_output_tokens is not None for m in engine.spec.models.values())
        )
        if (user_mot_set or engine_mot_set) and isinstance(model_spec.max_output_tokens, int) and model_spec.max_output_tokens > 0:
            cur_req = kwargs.get("requested_max_output")
            kwargs["requested_max_output"] = min(int(cur_req), model_spec.max_output_tokens) if cur_req is not None else model_spec.max_output_tokens
        if kwargs.get("response_schema") is not None:
            kwargs["response_schema"] = engine.format_response_schema(kwargs["response_schema"])
        cand_kw = {
            **kwargs, "chat_id": chat_id, "options": options, "users_root": users_root,
            "cred_user_id": cred_user_id, "cred_users_root": cred_users_root, "role": target_role,
        }
        return engine, model_spec, options, cand_kw

    async def call(self, user_id: str, logical_model_key: str, payload: dict[str, Any], **kwargs: Any) -> Any:
        engine, model_spec, _, cand_kw = self._prepare_dispatch(user_id, logical_model_key, kwargs)
        return await engine.call(model_spec.id, payload, user_id, **_filter_callable_kwargs(engine.call, cand_kw))

    async def stream(
        self, user_id: str, logical_model_key: str, payload: dict[str, Any], **kwargs: Any
    ) -> AsyncIterator[Any]:
        engine, model_spec, _, cand_kw = self._prepare_dispatch(user_id, logical_model_key, kwargs)
        result = engine.stream(model_spec.id, payload, user_id, **_filter_callable_kwargs(engine.stream, cand_kw))
        if inspect.isawaitable(result):
            result = await result
        async for chunk in result:
            yield chunk

    async def call_cascade(
        self, user_id: str, start_model_key: str, payload: dict[str, Any], **kwargs: Any
    ) -> tuple[dict[str, Any], str, str]:
        from echo_constants import get_descending_cascade
        from echo_http import FatalAPIError
        from ._gemini_shared import GeminiPromptBlockedError

        cascade = get_descending_cascade(start_model_key, include_start=True) or [start_model_key]
        blocked_exc: Optional[Exception] = None
        ctx_exc: Optional[Exception] = None
        last_exc: Optional[Exception] = None
        had_other_err = False
        for idx, cand_key in enumerate(cascade):
            call_kw = dict(kwargs)
            if idx > 0:
                call_kw["is_fallback"] = True
                call_kw.pop("requested_thinking", None)
            try:
                engine, model_spec, _, cand_kw = self._prepare_dispatch(user_id, cand_key, call_kw)
                res = await engine.call(model_spec.id, payload, user_id, **_filter_callable_kwargs(engine.call, cand_kw))
                return res, cand_key, engine.spec.engine_id
            except EngineRoleUnavailableError:
                continue
            except ContextWindowExceededError as exc:
                ctx_exc = last_exc = exc
            except GeminiPromptBlockedError as exc:
                blocked_exc = last_exc = exc
            except FatalAPIError:
                raise
            except Exception as exc:
                had_other_err = True
                last_exc = exc
        if blocked_exc is not None:
            raise blocked_exc
        if ctx_exc is not None and not had_other_err:
            raise ctx_exc
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Cascade vide pour {start_model_key}")

    async def transcribe_stt(self, user_id: str, audio_bytes: bytes, mime_type: str, prompt: str, *, logical_model_key: str = "MODEL_HERMES", **kwargs: Any) -> str:
        engine, model_spec, _, cand_kw = self._prepare_dispatch(user_id, logical_model_key, kwargs)
        cand_kw["target_model"] = model_spec.id
        return await engine.transcribe_stt(audio_bytes, mime_type, prompt, user_id, **_filter_callable_kwargs(engine.transcribe_stt, cand_kw))

    async def synthesize_tts_stream(self, user_id: str, text: str, *, logical_model_key: str = "MODEL_PEITHO", **kwargs: Any) -> TtsAudioStream:
        engine, model_spec, _, cand_kw = self._prepare_dispatch(user_id, logical_model_key, kwargs)
        merged = {**cand_kw, "text": text, "user_id": user_id, "model_id": model_spec.id}
        res = engine.synthesize_tts(**_filter_callable_kwargs(engine.synthesize_tts, merged))
        if inspect.isawaitable(res):
            res = await res
        voice = str(cand_kw.get("voice") or "")
        if isinstance(res, TtsAudioStream):
            return TtsAudioStream(res.chunks, res.media_type, res.voice or voice, res.engine_id or engine.spec.engine_id, res.model_id or model_spec.id)
        rp = model_spec.role_params or {}
        media_type = (model_spec.tts.output_mime if model_spec.tts else None) or rp.get("output_mime") or rp.get("media_type") or "audio/mpeg"
        return TtsAudioStream(res, str(media_type), voice, engine.spec.engine_id, model_spec.id)

    async def synthesize_tts(self, user_id: str, text: str, *, logical_model_key: str = "MODEL_PEITHO", **kwargs: Any) -> AsyncIterator[bytes]:
        stream = await self.synthesize_tts_stream(user_id, text, logical_model_key=logical_model_key, **kwargs)
        async for chunk in stream.chunks:
            yield chunk

    async def list_tts_voices(self, user_id: str = "", *, logical_model_key: str = "MODEL_PEITHO", **kwargs: Any) -> list[dict[str, Any]]:
        engine, model_spec, _, cand_kw = self._prepare_dispatch(user_id, logical_model_key, kwargs)
        merged = {**cand_kw, "user_id": user_id, "model_id": model_spec.id}
        return sort_tts_voices(await engine.list_tts_voices(**_filter_callable_kwargs(engine.list_tts_voices, merged)))

    async def generate_image(self, user_id: str, *args: Any, logical_model_key: str = "MODEL_HEPHAESTUS", **kwargs: Any) -> Any:
        engine, _, _, cand_kw = self._prepare_dispatch(user_id, logical_model_key, kwargs)
        method = getattr(engine, "generate_image", None)
        if method is None:
            raise NotImplementedError(f"{engine.spec.engine_id} ne supporte pas generate_image().")
        return await method(*args, **_filter_callable_kwargs(method, cand_kw))


from .helpers import (  # noqa: E402, F401
    _ADMIN_CFG_CACHE, ADMIN_MODELS_CONFIG_KEY, apply_admin_overrides_to_engine_dict,
    apply_admin_overrides_to_model_spec, describe_empty_llm_response, dispatch_distillation,
    dispatch_engine_call, dispatch_tool_cascade, format_logical_model_label,
    format_model_status_display, invalidate_admin_models_config_cache,
    is_admin_pantheon_explicit, load_admin_models_config, normalize_admin_models_config,
    register_memory_stream, release_memory_stream,
)

_load_admin_models_config = load_admin_models_config

__all__ = [
    "ADMIN_MODELS_CONFIG_KEY", "ENGINE_INSTANCES_SETTINGS_KEY", "EchoEngineRouter",
    "EngineRoleUnavailableError", "MAX_INSTANCE_DISPLAY_NAME_LEN", "allocate_next_instance_id",
    "apply_admin_overrides_to_engine_dict", "apply_admin_overrides_to_model_spec",
    "build_derived_engine_spec", "build_scope_specs_map", "describe_empty_llm_response",
    "discover_engines", "dispatch_distillation", "dispatch_engine_call", "dispatch_tool_cascade",
    "format_logical_model_label", "format_model_status_display", "get_all_continuity_part_keys",
    "get_engine", "get_engine_spec", "invalidate_admin_models_config_cache", "is_engine_enabled",
    "is_known_engine_id", "list_engine_specs", "list_engines", "load_admin_models_config",
    "normalize_admin_models_config", "normalize_engine_instances_map", "parse_instance_id",
    "register_engine", "register_memory_stream", "release_memory_stream",
    "resolve_base_engine_id", "resolve_instance_display_name", "sanitize_instance_display_name",
]
