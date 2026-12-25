# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Engine Auth Shared Helpers
author: Wilfried BARNAVON
version: 6.67.1.2
description: Helpers FastAPI partagés (SSOT) pour l'authentification, les métadonnées et la découverte modèles multi-moteurs.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.67.1.2: Validation thinking_level dynamic_freeform bornée aux gabarits avec migration ascendante 'minimal' -> 'none'.
# 6.67.1.1: Tri aggregate_pkce_flow() par last_result.finished_at le plus récent (cohabitation multi-PKCE).
# 6.66.0.1: Mappage HTTP 400 sur ValueError dans handle_oauth_start (prérequis OAuth2 manquants).
# 6.64.1.1: Normalisation thinking_level selon modèle effectif (modèle connu strict vs gabarit libre).
# 6.63.3.2: Helpers communs multi-instances (métadonnées publiques, validation nom/capacité et résolutions dérivées).

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import HTTPException, Request
from pydantic import BaseModel

from open_webui.echo.identity_bridge import ensure_user_identity_db
from open_webui.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    from echo_constants import ECHO_LOGICAL_MODELS  # type: ignore
    from echo_db_schema import DB_KIND_IDENTITY, ensure_db  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import sanitize_echo_id  # type: ignore
    from engines import (  # type: ignore
        allocate_next_instance_id,
        apply_admin_overrides_to_engine_dict,
        build_derived_engine_spec,
        build_scope_specs_map,
        discover_engines,
        get_engine,
        is_engine_enabled,
        normalize_engine_instances_map,
        parse_instance_id,
        resolve_instance_display_name,
        sanitize_instance_display_name,
    )
    from engines.engine_db import get_user_engine_db_path  # type: ignore
    from engines.specs import (  # type: ignore
        RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS,
        ROLE_CHAT,
        THINKING_LEVELS_ORDER,
    )
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import ECHO_LOGICAL_MODELS  # type: ignore
    from echo_db_schema import DB_KIND_IDENTITY, ensure_db  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import sanitize_echo_id  # type: ignore
    from engines import (  # type: ignore
        allocate_next_instance_id,
        apply_admin_overrides_to_engine_dict,
        build_derived_engine_spec,
        build_scope_specs_map,
        discover_engines,
        get_engine,
        is_engine_enabled,
        normalize_engine_instances_map,
        parse_instance_id,
        resolve_instance_display_name,
        sanitize_instance_display_name,
    )
    from engines.engine_db import get_user_engine_db_path  # type: ignore
    from engines.specs import (  # type: ignore
        RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS,
        ROLE_CHAT,
        THINKING_LEVELS_ORDER,
    )

log = logging.getLogger(__name__)

OPTIONAL_PANTHEON_SLOTS: frozenset[str] = frozenset(
    {"MODEL_HERMES", "MODEL_PEITHO", "MODEL_HEPHAESTUS", "MODEL_DIONYSOS"}
)

EMPTY_PKCE_FLOW: dict[str, Any] = {
    "active": False,
    "engine_id": "",
    "ssh_command": "",
    "temp_password": "",
    "auth_url": "",
    "server_ip": "",
    "ssh_port": 0,
    "cb_port": 0,
    "expires_in_sec": 0,
    "ssh_tunnel_connected": False,
    "last_result": None,
}


class EngineCredentialsPayload(BaseModel):
    credentials: Optional[dict[str, Any]] = None
    api_key: Optional[str] = None
    slot: Optional[Literal["primary", "secondary"]] = None
    auth_mode: Optional[str] = None
    validate_credentials: bool = True
    enabled: bool = True


class EngineInstanceCreatePayload(BaseModel):
    display_name: Optional[str] = ""


class EngineInstanceRenamePayload(BaseModel):
    display_name: Optional[str] = ""


def resolve_active_engine_spec(
    engine_id: str,
    instances_map: Optional[dict[str, Any]] = None,
    *,
    base_specs: Optional[dict[str, Any]] = None,
) -> Any:
    """Résout la EngineSpec d'un moteur ou d'une instance active du périmètre."""
    base = base_specs if base_specs is not None else discover_engines()
    scope_specs = build_scope_specs_map(base, normalize_engine_instances_map(instances_map, base))
    return scope_specs.get(engine_id)


def compute_existing_instance_labels_lower(
    base_specs: dict[str, Any],
    instances_map: dict[str, dict[str, Any]],
    *,
    exclude_engine_id: Optional[str] = None,
) -> set[str]:
    """Retourne l'ensemble des libellés d'instances existants en minuscules."""
    scope_specs = build_scope_specs_map(base_specs, instances_map)
    return {
        lbl.lower()
        for eid, sp in scope_specs.items()
        if eid != exclude_engine_id and (lbl := resolve_instance_display_name(eid, instances_map, sp.label))
    }


def translate_instance_value_error(
    exc: ValueError,
    engine_id: str,
    lang: Optional[str],
    *,
    max_instances: int = 1,
    raw_name: str = "",
) -> HTTPException:
    """Traduit une ValueError d'instance moteur en HTTPException HTTP 400 localisée."""
    msg = str(exc)
    if msg == "multi_instance_unsupported":
        return HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.multi_instance_unsupported", lang, engine=engine_id),
        )
    if msg == "max_instances_reached":
        return HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.max_instances_reached", lang, engine=engine_id, max=max_instances),
        )
    if msg == "cannot_delete_base_engine":
        return HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.cannot_delete_base_engine", lang, engine=engine_id),
        )
    if "déjà utilisé" in msg:
        return HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.instance_name_duplicate", lang, name=raw_name.strip()),
        )
    return HTTPException(
        status_code=400,
        detail=t("echo.be.llm_auth.invalid_instance_name", lang, error=msg),
    )


def purge_engine_db_files(target_uid: str, engine_id: str, users_root: Optional[str]) -> None:
    """Supprime la base SQLite moteur utilisateur et ses fichiers WAL/SHM associés."""
    db_path = get_user_engine_db_path(target_uid, engine_id, users_root=users_root)
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(f"{db_path}{suffix}")
        except OSError:
            pass


def mutate_instances_dict_create(
    base_engine_id: str,
    raw_display_name: Optional[str],
    instances_map: Optional[dict[str, Any]],
    lang: Optional[str],
    *,
    base_specs: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Alloue une nouvelle instance dans une copie normalisée du registre engine_instances."""
    base = base_specs if base_specs is not None else discover_engines()
    if base_engine_id not in base:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=base_engine_id),
        )
    norm_map = normalize_engine_instances_map(instances_map, base)
    existing_labels_lower = compute_existing_instance_labels_lower(base, norm_map)
    raw_str = raw_display_name or ""
    try:
        clean_name = sanitize_instance_display_name(raw_str, existing_labels_lower=existing_labels_lower)
        new_eid, idx = allocate_next_instance_id(base_engine_id, norm_map, base)
    except ValueError as exc:
        raise translate_instance_value_error(
            exc,
            base_engine_id,
            lang,
            max_instances=int(getattr(base[base_engine_id], "max_instances", 1) or 1),
            raw_name=raw_str,
        ) from exc
    norm_map[new_eid] = {"base_engine_id": base_engine_id, "instance_index": idx, "display_name": clean_name}
    label = clean_name or build_derived_engine_spec(base[base_engine_id], idx).label
    return norm_map, {
        "engine_id": new_eid,
        "base_engine_id": base_engine_id,
        "instance_index": idx,
        "display_name": clean_name,
        "label": label,
    }


def mutate_instances_dict_rename(
    engine_id: str,
    raw_display_name: Optional[str],
    instances_map: Optional[dict[str, Any]],
    lang: Optional[str],
    *,
    base_specs: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Renomme une instance (ou le moteur de base) dans une copie normalisée du registre."""
    base = base_specs if base_specs is not None else discover_engines()
    parsed = parse_instance_id(engine_id, base)
    if parsed is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    base_id, idx = parsed
    norm_map = normalize_engine_instances_map(instances_map, base)
    if idx >= 2 and engine_id not in norm_map:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    existing_labels_lower = compute_existing_instance_labels_lower(base, norm_map, exclude_engine_id=engine_id)
    raw_str = raw_display_name or ""
    try:
        clean_name = sanitize_instance_display_name(raw_str, existing_labels_lower=existing_labels_lower)
    except ValueError as exc:
        raise translate_instance_value_error(
            exc,
            engine_id,
            lang,
            max_instances=int(getattr(base[base_id], "max_instances", 1) or 1),
            raw_name=raw_str,
        ) from exc
    if idx == 1:
        if clean_name:
            norm_map[engine_id] = {"base_engine_id": base_id, "instance_index": 1, "display_name": clean_name}
        else:
            norm_map.pop(engine_id, None)
    else:
        norm_map[engine_id]["display_name"] = clean_name
    label = clean_name or build_derived_engine_spec(base[base_id], idx).label
    return norm_map, {
        "engine_id": engine_id,
        "base_engine_id": base_id,
        "instance_index": idx,
        "display_name": clean_name,
        "label": label,
    }


def ensure_target_identity_db(target_uid: str, target_users_root: Optional[str]) -> None:
    """Initialise identity.db pour un utilisateur standard ou le coffre système _admin."""
    if target_users_root is None:
        ensure_user_identity_db(target_uid)
        return
    safe_uid = sanitize_echo_id(target_uid)
    target_dir = os.path.join(target_users_root, safe_uid)
    os.makedirs(target_dir, exist_ok=True)
    ensure_db(os.path.join(target_dir, "identity.db"), DB_KIND_IDENTITY)


def extract_public_host(request: Optional[Request]) -> str:
    """Extrait l'hôte public HTTP depuis les en-têtes proxy ou ECHO_DOMAIN."""
    if request is not None:
        fwd = str(request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        if fwd:
            return fwd
        host = str(request.headers.get("host") or "").strip()
        if host:
            return host
    return str(os.environ.get("ECHO_DOMAIN") or "").strip()


def aggregate_pkce_flow(engines_list: list[dict[str, Any]]) -> dict[str, Any]:
    """Agrège le flux PKCE actif (ou le résultat terminé le plus récent) parmi une liste de moteurs."""
    first_flow: Optional[dict[str, Any]] = None
    latest_flow: Optional[dict[str, Any]] = None
    latest_ts: Optional[float] = None
    for ed in engines_list:
        flow = (ed.get("auth") or {}).get("pkce_flow")
        if isinstance(flow, dict):
            if flow.get("active"):
                return flow
            if first_flow is None:
                first_flow = flow
            last_res = flow.get("last_result")
            ts = last_res.get("finished_at") if isinstance(last_res, dict) else None
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                if latest_ts is None or float(ts) > latest_ts:
                    latest_ts = float(ts)
                    latest_flow = flow
    chosen = latest_flow if latest_flow is not None else first_flow
    return dict(chosen) if chosen is not None else dict(EMPTY_PKCE_FLOW)


def build_logical_models_meta() -> list[dict[str, Any]]:
    """Retourne les métadonnées publiques des 8 slots du Panthéon logique."""
    out: list[dict[str, Any]] = []
    for key, info in ECHO_LOGICAL_MODELS.items():
        role = info["role"]
        out.append(
            {
                "key": key,
                "role": role,
                "label": info.get("label") or key,
                "label_i18n": info.get("label_i18n") or f"echo.cognition.{key.lower()}",
                "icon": info.get("icon") or "",
                "hierarchy": info.get("hierarchy"),
                "conversational_pyramid": role == ROLE_CHAT,
                "optional": key in OPTIONAL_PANTHEON_SLOTS,
                "recommended_min_context": (
                    RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS if role == ROLE_CHAT else None
                ),
            }
        )
    return out


def build_engine_status_list(
    target_uid: str,
    target_users_root: Optional[str],
    admin_cfg: dict[str, Any],
    *,
    filter_enabled: bool,
    include_disabled_info: bool = False,
    instances_map: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Construit la liste enrichie des moteurs avec statut auth résolu pour la cible."""
    base_specs = discover_engines()
    raw_instances = admin_cfg.get("engine_instances") if instances_map is None else instances_map
    effective_instances = normalize_engine_instances_map(raw_instances, base_specs)
    scope_specs = build_scope_specs_map(base_specs, effective_instances)
    active_counts: dict[str, int] = {}
    for eid in scope_specs:
        parsed = parse_instance_id(eid, base_specs)
        base_id = parsed[0] if parsed is not None else eid
        active_counts[base_id] = active_counts.get(base_id, 0) + 1

    enabled_list = list(admin_cfg.get("enabled_engines") or [])
    if filter_enabled:
        candidate_ids = [eid for eid in scope_specs if is_engine_enabled(eid, enabled_list, base_specs)]
    else:
        candidate_ids = list(scope_specs.keys())

    engines_list: list[dict[str, Any]] = []
    for eid in candidate_ids:
        spec = scope_specs.get(eid)
        if spec is None:
            continue
        ed = apply_admin_overrides_to_engine_dict(spec.to_public_dict(), admin_cfg)
        # Écrasement post-override pour isoler les libellés/compteurs entre per_user et _admin.
        parsed = parse_instance_id(eid, base_specs)
        base_id, idx = parsed if parsed is not None else (eid, 1)
        base_spec = base_specs.get(base_id, spec)
        custom_name = resolve_instance_display_name(eid, effective_instances, "")
        effective_label = custom_name or spec.label
        max_inst = int(getattr(base_spec, "max_instances", 1) or 1)
        active_cnt = int(active_counts.get(base_id, 1))
        ed["base_engine_id"] = base_id
        ed["instance_index"] = idx
        ed["is_instance"] = idx >= 2
        ed["max_instances"] = max_inst
        ed["active_instances_count"] = active_cnt
        ed["can_add_instance"] = (idx == 1 and max_inst > 1 and active_cnt < max_inst)
        ed["display_name"] = custom_name
        ed["label"] = effective_label
        ed["options"] = ed.get("custom_options") or []
        if include_disabled_info or not filter_enabled:
            ed["enabled"] = is_engine_enabled(eid, enabled_list, base_specs)
        try:
            ed["auth"] = get_engine(eid).get_auth_status(target_uid, users_root=target_users_root)
        except Exception as exc:
            log.debug(f"[ECHO-ENGINE-AUTH] Statut auth indisponible ({eid}/{target_uid}): {exc}")
            ed["auth"] = {"configured": False, "auth_required": spec.auth_schema is not None}
        ed["quota"] = None
        engines_list.append(ed)
    engines_list.sort(key=lambda e: ((e.get("label") or e["engine_id"]).lower(), e["engine_id"]))
    return engines_list


def sanitize_public_options(opts: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Retire les clés internes préfixées par '_' avant exposition HTTP."""
    if not isinstance(opts, dict):
        return {}
    return {k: v for k, v in opts.items() if not str(k).startswith("_")}


async def handle_put_credentials(
    engine_id: str,
    payload: EngineCredentialsPayload,
    target_uid: str,
    target_users_root: Optional[str],
    lang: Optional[str],
    *,
    instances_map: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    spec = resolve_active_engine_spec(engine_id, instances_map)
    if spec is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    if spec.auth_schema is None:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.engine_no_auth", lang, engine=engine_id),
        )

    await asyncio.to_thread(ensure_target_identity_db, target_uid, target_users_root)

    creds = dict(payload.credentials or {})
    if payload.api_key is not None:
        target_key = f"{payload.slot}_api_key" if payload.slot in ("primary", "secondary") else "api_key"
        creds[target_key] = payload.api_key

    engine = get_engine(engine_id)
    try:
        auth_info = await engine.save_credentials(
            target_uid,
            creds,
            validate=payload.validate_credentials,
            enabled=payload.enabled,
            users_root=target_users_root,
        )
    except (ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", "engine_id": engine_id, "auth": auth_info}


async def handle_delete_credentials(
    engine_id: str,
    field_key: Optional[str],
    slot: Optional[str],
    target_uid: str,
    target_users_root: Optional[str],
    lang: Optional[str],
    *,
    instances_map: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    spec = resolve_active_engine_spec(engine_id, instances_map)
    if spec is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )

    await asyncio.to_thread(ensure_target_identity_db, target_uid, target_users_root)

    clean_field_key = field_key.strip() if isinstance(field_key, str) and field_key.strip() else None
    clean_slot = slot.strip() if isinstance(slot, str) and slot.strip() else None
    effective_field = clean_field_key or (
        f"{clean_slot}_api_key" if clean_slot in ("primary", "secondary") else clean_slot
    )
    auth_info = await get_engine(engine_id).delete_credentials(
        target_uid,
        field_key=effective_field,
        users_root=target_users_root,
    )
    out: dict[str, Any] = {"status": "deleted", "engine_id": engine_id, "auth": auth_info}
    if clean_slot:
        out["slot"] = clean_slot
    return out


async def handle_oauth_start(
    engine_id: str,
    request: Optional[Request],
    target_uid: str,
    target_users_root: Optional[str],
    lang: Optional[str],
    *,
    instances_map: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    spec = resolve_active_engine_spec(engine_id, instances_map)
    if spec is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    if spec.auth_schema is None or spec.auth_schema.mode not in ("pkce_ssh", "oauth2_pkce"):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.engine_no_oauth", lang, engine=engine_id),
        )

    await asyncio.to_thread(ensure_target_identity_db, target_uid, target_users_root)
    try:
        return await get_engine(engine_id).start_auth_flow(
            target_uid,
            public_host=extract_public_host(request),
            users_root=target_users_root,
        )
    except (ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log.error(f"[ECHO-ENGINE-AUTH] Échec démarrage auth flow ({engine_id}/{target_uid}): {exc}", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail=t("echo.be.llm_auth.ssh_pkce_start_failed", lang, error=str(exc)),
        ) from exc


async def handle_oauth_cancel(
    engine_id: str,
    target_uid: str,
    target_users_root: Optional[str],
    lang: Optional[str],
    *,
    instances_map: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    _ = target_users_root
    spec = resolve_active_engine_spec(engine_id, instances_map)
    if spec is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    if spec.auth_schema is None or spec.auth_schema.mode not in ("pkce_ssh", "oauth2_pkce"):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.llm_auth.engine_no_oauth", lang, engine=engine_id),
        )

    try:
        return await get_engine(engine_id).cancel_auth_flow(target_uid)
    except NotImplementedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def handle_discover_models(
    engine_id: str,
    role: Optional[str],
    target_uid: str,
    target_users_root: Optional[str],
    lang: Optional[str],
    *,
    instances_map: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    spec = resolve_active_engine_spec(engine_id, instances_map)
    if spec is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )

    await asyncio.to_thread(ensure_target_identity_db, target_uid, target_users_root)
    clean_role = role.strip() if isinstance(role, str) and role.strip() else None
    models = await get_engine(engine_id).discover_models(
        target_uid,
        role=clean_role,
        users_root=target_users_root,
    )
    return {
        "engine_id": engine_id,
        "role": clean_role,
        "model_selection_mode": spec.model_selection_mode,
        "models": models,
    }


def normalize_thinking_level_option(spec: Any, model_id: str, params: dict[str, Any]) -> None:
    """Normalise thinking_level (supprime si vide, HTTP 400 si hors mapping connu ou hors niveaux canoniques en dynamic_freeform)."""
    if "thinking_level" not in params:
        return
    tl_val = str(params.get("thinking_level") or "").strip()
    if not tl_val:
        params.pop("thinking_level", None)
        return
    if model_id in spec.models and not getattr(spec.models[model_id], "is_template", False):
        mspec = spec.models[model_id]
        if mspec.thinking is not None and tl_val not in mspec.thinking.mapping:
            allowed_levels = ", ".join(sorted(mspec.thinking.mapping.keys()))
            raise HTTPException(
                status_code=400,
                detail=f"Invalid thinking_level '{tl_val}' for model '{model_id}' (allowed: {allowed_levels}).",
            )
    elif spec.model_selection_mode == "dynamic_freeform":
        template_levels = {
            lvl
            for m in spec.models.values()
            if getattr(m, "is_template", False) and m.thinking is not None
            for lvl in m.thinking.mapping
        }
        allowed = template_levels or set(THINKING_LEVELS_ORDER)
        # Compatibilité ascendante : migre l'ancien "minimal" vers "none" sur les moteurs libres sans "minimal"
        if tl_val == "minimal" and "minimal" not in allowed and "none" in allowed:
            tl_val = "none"
        if tl_val not in allowed:
            ordered_allowed = ", ".join(lvl for lvl in THINKING_LEVELS_ORDER if lvl in allowed)
            raise HTTPException(
                status_code=400,
                detail=f"Invalid thinking_level '{tl_val}' for model '{model_id}' (allowed: {ordered_allowed}).",
            )
    params["thinking_level"] = tl_val
