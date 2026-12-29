# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engine Base
author: Wilfried BARNAVON
version: 6.69.16.1
description: Classe socle mince pour les adaptateurs de moteurs IA.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.16.1: Factorisation parse_positive_int(), convert_declarations_to_openai_tools(), _resolve_db(), get_quota_snapshot() usage_ledger et clamp thinking_level.
# 6.69.15.1: Normalisation .lower() de options['thinking_level'] dans resolve_effective_model_spec().
# 6.67.6.1: Ajout de BaseEngine.get_tts_capabilities() retournant ModelSpec.tts ou fallback role_params.
# 6.65.3.1: Ajout unwrap_response_schema() et contrat polymorphique BaseEngine.format_response_schema().
# 6.64.1.1: Filtre not is_template dans discover_models()/build_dynamic_model_spec() et garde ROLE_IMAGE_GEN sur max_output_tokens.

import copy
import dataclasses
import re
from typing import Any, Optional

from pydantic import BaseModel

from .engine_db import EngineDbStore
from .runtime import EngineScheduler, get_global_scheduler
from .specs import (
    CONTEXT_WINDOW_MIN_TOKENS,
    CONTEXT_WINDOW_OPTION_KEY,
    EngineRoleUnavailableError,
    EngineSpec,
    MAX_OUTPUT_TOKENS_MIN,
    MAX_OUTPUT_TOKENS_OPTION_KEY,
    ModelSpec,
    ROLE_IMAGE_GEN,
    ROLE_TTS,
)
from .tts_specs import TtsCapabilitiesSpec, TtsRangeSpec, normalize_tts_pitch_hz


def mask_secret(raw: str) -> str:
    """Masque un secret en conservant les 4 premiers et 4 derniers caractères si longueur >= 10."""
    if not raw:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    return f"{s[:4]}••••{s[-4:]}" if len(s) >= 10 else "••••"


def parse_positive_int(raw: Any) -> Optional[int]:
    """Parse un entier strictement positif (rejette booléens, <= 0 et chaînes invalides)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(str(raw).strip()) if isinstance(raw, str) else int(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def convert_declarations_to_openai_tools(raw_tools: Any) -> list[dict[str, Any]]:
    """Convertit les functionDeclarations ECHO au format standard tools=[{type:'function', function:...}]."""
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


def unwrap_response_schema(schema: Any) -> Optional[dict[str, Any]]:
    """Déplie un contrat Pydantic ou JSON Schema en dict JSON Schema standard sans $ref/$defs."""
    if schema is None:
        return None
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        raw = schema.model_json_schema() if hasattr(schema, "model_json_schema") else schema.schema()
    elif isinstance(schema, dict):
        raw = schema
    else:
        return None
    if not isinstance(raw, dict) or not raw:
        return None
    root = copy.deepcopy(raw)
    root.pop("$schema", None)
    defs = root.pop("$defs", root.pop("definitions", {}))
    if not isinstance(defs, dict):
        defs = {}

    def _deref(node: Any, seen: frozenset[str] = frozenset()) -> Any:
        if isinstance(node, list):
            return [_deref(item, seen) for item in node]
        if not isinstance(node, dict):
            return node
        cur = dict(node)
        ref = cur.pop("$ref", None)
        if isinstance(ref, str) and ref:
            ref_name = ref.rsplit("/", 1)[-1]
            if ref_name in defs and ref_name not in seen and isinstance(defs[ref_name], dict):
                merged = copy.deepcopy(defs[ref_name])
                merged.update(cur)
                cur = _deref(merged, seen | {ref_name})
        return {k: _deref(v, seen) for k, v in cur.items()}

    return _deref(root)


class BaseEngine:
    """Socle commun reliant une EngineSpec à son stockage SQLite isolé et à l'ordonnanceur."""

    def __init__(self, spec: EngineSpec) -> None:
        self.spec: EngineSpec = spec
        self.db: EngineDbStore = EngineDbStore(spec)
        self.scheduler: EngineScheduler = get_global_scheduler()

    def _resolve_db(self, users_root: Optional[str] = None) -> EngineDbStore:
        return EngineDbStore(self.spec, users_root=users_root) if users_root else self.db

    async def call(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas call().")

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas stream().")

    async def transcribe_stt(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas transcribe_stt().")

    async def synthesize_tts(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas synthesize_tts().")

    async def list_tts_voices(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas list_tts_voices().")

    def get_tts_capabilities(self, model_spec: ModelSpec) -> Optional[TtsCapabilitiesSpec]:
        """Retourne les capacités TTS déclaratives du modèle (repli minimal depuis role_params)."""
        if model_spec.tts is not None:
            return model_spec.tts
        rp = model_spec.role_params if isinstance(model_spec.role_params, dict) else {}
        if ROLE_TTS not in model_spec.roles or not rp:
            return None
        output_mime = str(rp.get("output_mime") or rp.get("media_type") or "audio/mpeg")
        default_voice = str(rp.get("default_voice") or "")
        speed = (
            TtsRangeSpec(0.5, 2.0, 0.05, float(rp.get("default_speed") or 1.0), "x")
            if rp.get("supports_speed")
            else None
        )
        pitch = None
        if rp.get("supports_pitch"):
            pitch_norm = normalize_tts_pitch_hz(rp.get("default_pitch"), default_hz=-2)
            pitch = TtsRangeSpec(-50, 50, 1, int(pitch_norm[:-2]), "Hz")
        return TtsCapabilitiesSpec(
            output_mime=output_mime,
            supports_voice=bool(rp.get("supports_voice", True)),
            voice_mode="enum" if rp.get("voices") else "freeform",
            default_voice=default_voice,
            speed=speed,
            pitch=pitch,
        )

    async def get_quota_snapshot(self, user_id: str = "", *args: Any, users_root: Optional[str] = None, **kwargs: Any) -> Any:
        _ = (args, kwargs)
        if self.spec.quota_mode == "usage_ledger":
            return self.get_cached_quota_snapshot(user_id, users_root=users_root) or {"mode": "usage_ledger", "totals": {}, "by_model": {}}
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas get_quota_snapshot().")

    async def discover_models(
        self,
        user_id: str,
        *,
        role: Optional[str] = None,
        users_root: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Retourne les modèles publics découverts pour ce moteur (filtrés par rôle si fourni)."""
        _ = (user_id, users_root)
        return [m.to_public_dict() for m in self.spec.models.values() if not m.is_template and (not role or role in m.roles)]

    def build_dynamic_model_spec(self, tech_model_id: str, role: str) -> ModelSpec:
        """Construit ou résout la ModelSpec pour un identifiant technique et un rôle donnés."""
        if self.spec.model_selection_mode == "static":
            model_spec = self.spec.models.get(tech_model_id)
            if model_spec is not None and not model_spec.is_template and role in model_spec.roles:
                return model_spec
            raise EngineRoleUnavailableError(tech_model_id, role, self.spec.engine_id)

        if self.spec.model_selection_mode == "dynamic_freeform":
            tid = (tech_model_id or "").strip()
            if not tid or role not in self.spec.roles:
                raise EngineRoleUnavailableError(tech_model_id, role, self.spec.engine_id)
            existing = self.spec.models.get(tid)
            if existing is not None and not existing.is_template and role in existing.roles:
                return existing
            template = (
                next((m for m in self.spec.models.values() if m.is_template and role in m.roles), None)
                or next((m for m in self.spec.models.values() if role in m.roles), None)
            )
            if template is not None:
                return dataclasses.replace(template, id=tid, label=tid, is_template=False)
        raise EngineRoleUnavailableError(tech_model_id, role, self.spec.engine_id)

    def resolve_effective_model_spec(
        self,
        user_id: str,
        model_spec: ModelSpec,
        options: Optional[dict[str, Any]] = None,
        *,
        users_root: Optional[str] = None,
        detected_is_authoritative: Optional[bool] = None,
        output_detected_is_authoritative: Optional[bool] = None,
    ) -> ModelSpec:
        """Applique les plafonds utilisateur context_window / max_output_tokens (0 = auto) et thinking_level."""
        _ = (user_id, users_root)
        spec = model_spec
        if isinstance(options, dict):
            requested = parse_positive_int(options.get(CONTEXT_WINDOW_OPTION_KEY))
            if requested is not None:
                eff = max(CONTEXT_WINDOW_MIN_TOKENS, requested)
                authoritative = (
                    self.spec.model_selection_mode == "static"
                    if detected_is_authoritative is None
                    else bool(detected_is_authoritative)
                )
                if authoritative and isinstance(spec.max_input_tokens, int) and spec.max_input_tokens > 0:
                    eff = min(eff, spec.max_input_tokens)
                spec = dataclasses.replace(spec, max_input_tokens=eff)
            req_out = parse_positive_int(options.get(MAX_OUTPUT_TOKENS_OPTION_KEY))
            if req_out is not None and not (spec.max_output_tokens is None and (self.spec.model_selection_mode == "static" or ROLE_IMAGE_GEN in spec.roles)):
                eff_out = max(MAX_OUTPUT_TOKENS_MIN, req_out)
                out_auth = (
                    self.spec.model_selection_mode == "static"
                    if output_detected_is_authoritative is None
                    else bool(output_detected_is_authoritative)
                )
                if out_auth and isinstance(spec.max_output_tokens, int) and spec.max_output_tokens > 0:
                    eff_out = min(eff_out, spec.max_output_tokens)
                spec = dataclasses.replace(spec, max_output_tokens=eff_out)
            tl = str(options.get("thinking_level") or "").strip().lower()
            if tl and spec.thinking is not None:
                sup = spec.thinking._supported_levels()
                if sup:
                    clamped_tl = tl if tl in spec.thinking.mapping else spec.thinking._clamp_to_supported(tl, sup)
                    spec = dataclasses.replace(spec, thinking=dataclasses.replace(spec.thinking, default_level=clamped_tl))
        return spec

    def is_role_configured(
        self,
        user_id: str,
        role: str,
        options: Optional[dict[str, Any]] = None,
        *,
        users_root: Optional[str] = None,
    ) -> bool:
        """Indique si ce moteur est configuré pour assurer ce rôle pour cet utilisateur."""
        _ = (user_id, users_root)
        if role not in self.spec.roles:
            return False
        opt_key = self.spec.optional_role_options.get(role)
        if not opt_key:
            return True
        return bool(str((options or {}).get(opt_key) or "").strip())

    def has_active_credentials(self, user_id: str, users_root: Optional[str] = None) -> bool:
        """Indique si l'utilisateur possède au moins un identifiant actif pour ce moteur."""
        if self.spec.auth_schema is None:
            return True
        try:
            from echo_state_manager import EchoStateManager

            rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials(self.spec.engine_id)
            return bool(
                rec
                and rec.get("enabled", True)
                and isinstance(rec.get("credentials"), dict)
                and any(str(v or "").strip() for v in rec["credentials"].values())
            )
        except Exception:
            return False

    def get_auth_status(self, user_id: str, users_root: Optional[str] = None) -> dict[str, Any]:
        """Retourne l'état public d'authentification (masqué) du moteur pour l'utilisateur."""
        if self.spec.auth_schema is None:
            return {"configured": True, "auth_required": False, "auth_mode": "none", "fields": {}}
        from echo_state_manager import EchoStateManager

        rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials(self.spec.engine_id)
        creds = rec["credentials"] if (rec and rec.get("enabled", True) and isinstance(rec.get("credentials"), dict)) else {}

        fields: dict[str, dict[str, Any]] = {}
        flat: dict[str, Any] = {}
        for f in self.spec.auth_schema.fields:
            val = str(creds.get(f.key) or "").strip()
            masked = mask_secret(val) if (val and f.secret) else val
            is_cfg = bool(val)
            fields[f.key] = {"configured": is_cfg, "masked": masked}
            flat[f"{f.key}_configured"] = is_cfg
            flat[f"{f.key}_masked"] = masked

        req_fields = [f.key for f in self.spec.auth_schema.fields if f.required]
        if req_fields:
            configured = any(fields[k]["configured"] for k in req_fields)
        elif fields:
            configured = any(v["configured"] for v in fields.values())
        else:
            configured = any(str(v or "").strip() for v in creds.values())

        return {
            "configured": bool(configured),
            "auth_required": True,
            "auth_mode": self.spec.auth_schema.mode,
            "fields": fields,
            **flat,
        }

    async def validate_credentials(self, credentials: dict[str, Any]) -> tuple[bool, str]:
        """Valide le format des champs d'authentification selon les expressions régulières de AuthSchemaSpec."""
        if self.spec.auth_schema is None:
            return True, ""
        creds = credentials if isinstance(credentials, dict) else {}
        for f in self.spec.auth_schema.fields:
            val = str(creds.get(f.key) or "").strip()
            if not val or not f.pattern:
                continue
            matched = re.match(f.pattern, val) if f.pattern.startswith("^") else re.fullmatch(f.pattern, val)
            if not matched:
                return False, f"Format invalide pour {f.key}"
        return True, ""

    async def save_credentials(
        self,
        user_id: str,
        credentials: dict[str, Any],
        *,
        validate: bool = True,
        enabled: bool = True,
        users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Fusionne partiellement, valide et persiste les identifiants du moteur dans identity.db."""
        if self.spec.auth_schema is None:
            raise ValueError(f"{self.spec.engine_id} ne requiert pas d'identifiants.")
        from echo_state_manager import EchoStateManager

        sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
        existing_rec = sm.get_engine_credentials(self.spec.engine_id)
        merged = dict(existing_rec["credentials"]) if (existing_rec and isinstance(existing_rec.get("credentials"), dict)) else {}
        incoming_clean = {k: str(v).strip() for k, v in (credentials or {}).items() if v is not None}

        if validate:
            ok, reason = await self.validate_credentials(incoming_clean)
            if not ok:
                raise ValueError(reason or "Identifiants invalides.")

        for k, v in incoming_clean.items():
            if v == "":
                merged.pop(k, None)
            else:
                merged[k] = v

        if not merged:
            sm.delete_engine_credentials(self.spec.engine_id, purge_user_engine_db=False)
        else:
            sm.save_engine_credentials(self.spec.engine_id, self.spec.auth_schema.mode, merged, enabled=enabled)
        return self.get_auth_status(user_id, users_root=users_root)

    async def delete_credentials(
        self,
        user_id: str,
        *,
        field_key: Optional[str] = None,
        users_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Supprime un champ spécifique ou l'intégralité des identifiants du moteur."""
        from echo_state_manager import EchoStateManager

        sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
        if field_key:
            rec = sm.get_engine_credentials(self.spec.engine_id)
            creds = dict(rec["credentials"]) if (rec and isinstance(rec.get("credentials"), dict)) else {}
            creds.pop(field_key, None)
            creds = {k: v for k, v in creds.items() if str(v or "").strip()}
            if creds:
                mode = self.spec.auth_schema.mode if self.spec.auth_schema else ""
                sm.save_engine_credentials(self.spec.engine_id, mode, creds, enabled=bool(rec.get("enabled", True)) if rec else True)
            else:
                sm.delete_engine_credentials(self.spec.engine_id, purge_user_engine_db=False)
        else:
            sm.delete_engine_credentials(self.spec.engine_id, purge_user_engine_db=bool(self.spec.uses_user_db))
        return self.get_auth_status(user_id, users_root=users_root)

    async def start_auth_flow(self, user_id: str, *, public_host: str = "", users_root: Optional[str] = None) -> dict[str, Any]:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas start_auth_flow().")

    async def cancel_auth_flow(self, user_id: str) -> dict[str, Any]:
        raise NotImplementedError(f"{self.spec.engine_id} ne supporte pas cancel_auth_flow().")

    def get_cached_quota_snapshot(self, user_id: str, users_root: Optional[str] = None) -> Optional[dict[str, Any]]:
        if self.spec.quota_mode != "usage_ledger" or not self.spec.uses_user_db:
            return None
        store = self._resolve_db(users_root)
        by_model = store.get_usage_summary(user_id)
        totals = {
            "input_tokens": 0,
            "cached_tokens": 0,
            "output_tokens": 0,
            "estimated_cost_usd": 0.0,
            "requests_count": 0,
        }
        for row in by_model.values():
            totals["input_tokens"] += int(row.get("input_tokens") or 0)
            totals["cached_tokens"] += int(row.get("cached_tokens") or 0)
            totals["output_tokens"] += int(row.get("output_tokens") or 0)
            totals["estimated_cost_usd"] += float(row.get("estimated_cost_usd") or 0.0)
            totals["requests_count"] += int(row.get("requests_count") or 0)
        return {"mode": "usage_ledger", "totals": totals, "by_model": by_model}

    def format_response_schema(self, schema: Any) -> Any:
        """Matérialise un contrat déclaratif de sortie (Pydantic ou dict) dans le dialecte du moteur."""
        return unwrap_response_schema(schema)

    def strip_turn_continuity(self, parts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [dict(p) if isinstance(p, dict) else p for p in (parts or [])], {}

    def extract_stream_turn_continuity(self, raw_stream_parts: list[dict[str, Any]]) -> dict[str, Any]:
        _ = raw_stream_parts
        return {}

    def hydrate_turn_continuity(
        self, clean_parts: list[dict[str, Any]], state: Optional[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        _ = state
        return [dict(p) if isinstance(p, dict) else p for p in (clean_parts or [])]

    def strip_thread_step_continuity(self, parts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self.strip_turn_continuity(parts)

    def hydrate_thread_step_continuity(
        self, clean_parts: list[dict[str, Any]], state: Optional[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return self.hydrate_turn_continuity(clean_parts, state)

    def strip_assistant_shadow_continuity(self, shadow_msgs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in (shadow_msgs or []):
            if isinstance(m, dict):
                nm = dict(m)
                if isinstance(m.get("parts"), list):
                    nm["parts"] = [dict(p) if isinstance(p, dict) else p for p in m["parts"]]
                out.append(nm)
            else:
                out.append(m)
        return out, {}

    def hydrate_assistant_shadow_continuity(
        self, clean_msgs: list[dict[str, Any]], state: Optional[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        _ = state
        out, _ = self.strip_assistant_shadow_continuity(clean_msgs)
        return out
