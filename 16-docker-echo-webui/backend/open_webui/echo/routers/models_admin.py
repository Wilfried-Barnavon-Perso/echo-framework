# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Models Admin Router
author: Wilfried BARNAVON
version: 6.68.21.1
description: Routeur FastAPI d'administration Panthéon v2 et credentials centraux (/echo/v1/admin/models).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.21.1: Découplage de open_webui.models.config vers echo_host_store.HostConfig.
# 6.64.1.1: Validation forced autorisant model_id vide si default_role_models renseigné et thinking_level sur modèle effectif.
# 6.63.3.1: Routes CRUD multi-instances admin (/engines/{id}/instances[...]) avec _ADMIN_CONFIG_WRITE_LOCK et garde 409 Panthéon.
# 6.63.2.1: Validation/normalisation de thinking_level dans pantheon via normalize_thinking_level_option().
# 6.62.5.1: Chargement du quota en cache pour les moteurs usage_ledger.

import asyncio
import contextlib
import inspect
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from open_webui.echo.http_utils import get_echo_verified_user, resolve_api_lang
from open_webui.echo.routers._engine_auth_helpers import (
    OPTIONAL_PANTHEON_SLOTS,
    EngineCredentialsPayload,
    EngineInstanceCreatePayload,
    EngineInstanceRenamePayload,
    aggregate_pkce_flow,
    build_engine_status_list,
    build_logical_models_meta,
    handle_delete_credentials,
    handle_discover_models,
    handle_oauth_cancel,
    handle_oauth_start,
    handle_put_credentials,
    mutate_instances_dict_create,
    mutate_instances_dict_rename,
    normalize_thinking_level_option,
    purge_engine_db_files,
)
from open_webui.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    from echo_constants import ECHO_LOGICAL_MODELS  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root  # type: ignore
    from engines import (  # type: ignore
        ADMIN_MODELS_CONFIG_KEY,
        EchoEngineRouter,
        build_scope_specs_map,
        discover_engines,
        get_engine,
        invalidate_admin_models_config_cache,
        is_engine_enabled,
        load_admin_models_config,
        normalize_admin_models_config,
        normalize_engine_instances_map,
        parse_instance_id,
    )
    from engines.helpers import _resolve_webui_db_path  # type: ignore
    from engines.specs import ROLE_CHAT  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import ECHO_LOGICAL_MODELS  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root  # type: ignore
    from engines import (  # type: ignore
        ADMIN_MODELS_CONFIG_KEY,
        EchoEngineRouter,
        build_scope_specs_map,
        discover_engines,
        get_engine,
        invalidate_admin_models_config_cache,
        is_engine_enabled,
        load_admin_models_config,
        normalize_admin_models_config,
        normalize_engine_instances_map,
        parse_instance_id,
    )
    from engines.helpers import _resolve_webui_db_path  # type: ignore
    from engines.specs import ROLE_CHAT  # type: ignore

router = APIRouter()
_ADMIN_CONFIG_WRITE_LOCK = asyncio.Lock()


class AdminModelsConfigPayload(BaseModel):
    version: Optional[int] = None
    governance_mode: Optional[str] = None
    enabled_engines: Optional[list[str]] = None
    engine_instances: Optional[dict[str, dict[str, Any]]] = None
    engine_options: Optional[dict[str, dict[str, Any]]] = None
    pantheon: Optional[dict[str, dict[str, Any]]] = None
    model_overrides: Optional[dict[str, dict[str, dict[str, Any]]]] = None
    engine_role_models: Optional[dict[str, dict[str, str]]] = None
    default_bindings: Optional[dict[str, dict[str, Any]]] = None


def _require_admin(request: Optional[Request], user: Any) -> Optional[str]:
    lang = resolve_api_lang(request, user)
    if getattr(user, "role", "") != "admin":
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.models_admin.admin_required", lang),
        )
    return lang


def _write_admin_config_sqlite_fallback(normalized: dict[str, Any]) -> None:
    db_path = _resolve_webui_db_path()
    if not db_path:
        return
    payload_json = json.dumps(normalized, ensure_ascii=False)
    now_ts = int(time.time())
    with contextlib.closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
        try:
            cur = conn.execute(
                "UPDATE config SET value = ?, updated_at = ? WHERE key = ?",
                (payload_json, now_ts, ADMIN_MODELS_CONFIG_KEY),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                    (ADMIN_MODELS_CONFIG_KEY, payload_json, now_ts),
                )
            conn.commit()
            return
        except sqlite3.OperationalError:
            pass
        row = conn.execute("SELECT data FROM config LIMIT 1").fetchone()
        raw = json.loads(row[0]) if row and isinstance(row[0], (str, bytes)) else (row[0] if row else {})
        if not isinstance(raw, dict):
            raw = {}
        echo_sec = raw.get("echo") if isinstance(raw.get("echo"), dict) else {}
        echo_sec["models_admin_config"] = normalized
        raw["echo"] = echo_sec
        raw_json = json.dumps(raw, ensure_ascii=False)
        if row is not None:
            conn.execute("UPDATE config SET data = ?", (raw_json,))
        else:
            conn.execute("INSERT INTO config (data) VALUES (?)", (raw_json,))
        conn.commit()


async def _read_admin_config_from_store() -> dict[str, Any]:
    try:
        ensure_echo_sys_path()
        from echo_host_store import HostConfig as Config  # type: ignore

        raw = Config.get(ADMIN_MODELS_CONFIG_KEY)
        if inspect.isawaitable(raw):
            raw = await raw
        if isinstance(raw, dict):
            return normalize_admin_models_config(raw)
    except Exception:
        pass
    return await asyncio.to_thread(load_admin_models_config, force_refresh=True)


async def _write_admin_config_to_store(normalized: dict[str, Any]) -> None:
    try:
        ensure_echo_sys_path()
        from echo_host_store import HostConfig as Config  # type: ignore

        res = Config.upsert({ADMIN_MODELS_CONFIG_KEY: normalized})
        if inspect.isawaitable(res):
            await res
        invalidate_admin_models_config_cache()
        return
    except Exception:
        pass
    await asyncio.to_thread(_write_admin_config_sqlite_fallback, normalized)
    invalidate_admin_models_config_cache()


def _build_admin_models_response(admin_cfg: dict[str, Any]) -> dict[str, Any]:
    admin_root = resolve_admin_engines_root()
    engines_list = build_engine_status_list(
        ECHO_ADMIN_CRED_UID,
        admin_root,
        admin_cfg,
        filter_enabled=False,
        include_disabled_info=True,
        instances_map=admin_cfg.get("engine_instances"),
    )
    for ed in engines_list:
        if ed.get("quota_mode") != "unmetered":
            try:
                ed["quota"] = get_engine(ed["engine_id"]).get_cached_quota_snapshot(
                    ECHO_ADMIN_CRED_UID,
                    users_root=admin_root,
                )
            except Exception:
                ed["quota"] = None
    return {
        "engines": engines_list,
        "logical_models": build_logical_models_meta(),
        "config": admin_cfg,
        "pkce_flow": aggregate_pkce_flow(engines_list),
    }


def _validate_and_normalize_payload(
    payload: AdminModelsConfigPayload,
    lang: Optional[str],
    current_cfg: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    base_specs = discover_engines()
    base_cfg = current_cfg if isinstance(current_cfg, dict) else {}
    effective_instances = normalize_engine_instances_map(
        payload.engine_instances if payload.engine_instances is not None else base_cfg.get("engine_instances"),
        base_specs,
    )
    specs_map = build_scope_specs_map(base_specs, effective_instances)
    raw_dict: dict[str, Any] = {"engine_instances": effective_instances}
    if payload.version is not None:
        raw_dict["version"] = payload.version

    if payload.governance_mode is not None:
        governance_mode = str(payload.governance_mode).strip()
        if governance_mode not in ("per_user", "forced"):
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.models_admin.invalid_pantheon_mode", lang, role_key="governance_mode"),
            )
    elif payload.pantheon is not None:
        governance_mode = (
            "forced"
            if any(isinstance(e, dict) and str(e.get("mode") or "").strip() == "forced" for e in payload.pantheon.values())
            else "per_user"
        )
    else:
        governance_mode = "forced" if str(base_cfg.get("governance_mode") or "").strip() == "forced" else "per_user"
    raw_dict["governance_mode"] = governance_mode

    if payload.enabled_engines is not None:
        for eid in payload.enabled_engines:
            if eid not in base_specs:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_engine", lang, engine=eid),
                )
        raw_dict["enabled_engines"] = list(payload.enabled_engines)

    base_enabled = base_cfg.get("enabled_engines") if isinstance(base_cfg.get("enabled_engines"), list) else None
    effective_enabled = (
        payload.enabled_engines
        if payload.enabled_engines is not None
        else (base_enabled if base_enabled is not None else sorted(base_specs.keys()))
    )
    effective_enabled_set = set(effective_enabled)
    if not any(ROLE_CHAT in base_specs[eid].roles for eid in effective_enabled if eid in base_specs):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.models_admin.at_least_one_chat_engine", lang),
        )

    if payload.engine_options is not None:
        cleaned_eng_opts: dict[str, dict[str, Any]] = {}
        for eid, opts in payload.engine_options.items():
            if eid not in specs_map:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_engine", lang, engine=eid),
                )
            if isinstance(opts, dict):
                cleaned_eng_opts[eid] = dict(opts)
        raw_dict["engine_options"] = cleaned_eng_opts

    src_pantheon = payload.pantheon
    if src_pantheon is None and governance_mode == "forced":
        src_pantheon = base_cfg.get("pantheon") if isinstance(base_cfg.get("pantheon"), dict) else {}

    if src_pantheon is not None:
        admin_root = resolve_admin_engines_root()
        router_inst = EchoEngineRouter()
        cleaned_pantheon: dict[str, dict[str, Any]] = {}
        for slot_key, entry in src_pantheon.items():
            if slot_key not in ECHO_LOGICAL_MODELS:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_role_key", lang, role_key=slot_key),
                )
            if not isinstance(entry, dict):
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.invalid_pantheon_mode", lang, role_key=slot_key),
                )
            raw_slot_mode = entry.get("mode")
            if raw_slot_mode is not None and str(raw_slot_mode).strip() not in ("", "per_user", "forced"):
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.invalid_pantheon_mode", lang, role_key=slot_key),
                )
            # Gouvernance globale stricte : tous les slots s'alignent sur governance_mode.
            mode = governance_mode
            eid = str(entry.get("engine_id") or "").strip()
            mid = str(entry.get("model_id") or entry.get("tech_model_id") or "").strip()
            params = dict(entry.get("params")) if isinstance(entry.get("params"), dict) else {}
            expected_role = ECHO_LOGICAL_MODELS[slot_key]["role"]

            if not eid:
                if slot_key not in OPTIONAL_PANTHEON_SLOTS:
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.required_slot_engine", lang, role_key=slot_key),
                    )
                if "thinking_level" in params and not str(params.get("thinking_level") or "").strip():
                    params.pop("thinking_level", None)
                cleaned_pantheon[slot_key] = {"mode": mode, "engine_id": "", "model_id": "", "params": params}
                continue

            if eid not in specs_map:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_engine", lang, engine=eid),
                )
            if not is_engine_enabled(eid, effective_enabled_set, base_specs):
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.llm_auth.engine_disabled", lang, engine=eid),
                )
            spec = specs_map[eid]
            if expected_role not in spec.roles:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.engine_role_mismatch", lang, engine=eid, role=expected_role),
                )

            if mode == "forced":
                if not (mid or spec.default_role_models.get(slot_key)):
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.forced_model_required", lang, role_key=slot_key, engine=eid),
                    )
                if mid and spec.model_selection_mode == "static":
                    if mid not in spec.models or getattr(spec.models[mid], "is_template", False):
                        raise HTTPException(
                            status_code=400,
                            detail=t("echo.be.models_admin.unknown_model", lang, engine=eid, model=mid),
                        )
                    if expected_role not in spec.models[mid].roles:
                        raise HTTPException(
                            status_code=400,
                            detail=t(
                                "echo.be.models_admin.model_role_mismatch",
                                lang,
                                engine=eid,
                                model=mid,
                                role=expected_role,
                            ),
                        )
                if spec.auth_schema is not None and not router_inst.has_active_credentials(
                    ECHO_ADMIN_CRED_UID,
                    eid,
                    users_root=admin_root,
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=t(
                            "echo.be.models_admin.forced_engine_missing_credentials",
                            lang,
                            engine=eid,
                            role_key=slot_key,
                        ),
                    )
            elif mid and spec.model_selection_mode == "static":
                if mid not in spec.models or getattr(spec.models[mid], "is_template", False):
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.unknown_model", lang, engine=eid, model=mid),
                    )
                if expected_role not in spec.models[mid].roles:
                    raise HTTPException(
                        status_code=400,
                        detail=t(
                            "echo.be.models_admin.model_role_mismatch",
                            lang,
                            engine=eid,
                            model=mid,
                            role=expected_role,
                        ),
                    )

            effective_mid = mid or spec.default_role_models.get(slot_key, "")
            normalize_thinking_level_option(spec, effective_mid, params)

            cleaned_pantheon[slot_key] = {
                "mode": mode,
                "engine_id": eid,
                "model_id": mid,
                "params": params,
            }
        raw_dict["version"] = 2
        raw_dict["pantheon"] = cleaned_pantheon

    if payload.model_overrides is not None:
        for eid, models_map in payload.model_overrides.items():
            if eid not in specs_map:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_engine", lang, engine=eid),
                )
            known_models = specs_map[eid].models
            for mid, ov in (models_map or {}).items():
                if mid not in known_models or getattr(known_models[mid], "is_template", False):
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.unknown_model", lang, engine=eid, model=mid),
                    )
                if isinstance(ov, dict):
                    for tok_key in ("max_input_tokens", "max_output_tokens"):
                        if tok_key in ov and ov[tok_key] is not None:
                            val = ov[tok_key]
                            if not isinstance(val, int) or isinstance(val, bool) or val < 1:
                                raise HTTPException(
                                    status_code=400,
                                    detail=t("echo.be.models_admin.invalid_token_limit", lang, field=tok_key),
                                )
        raw_dict["model_overrides"] = payload.model_overrides

    if payload.engine_role_models is not None:
        cleaned_erm: dict[str, dict[str, str]] = {}
        for eid, roles_map in payload.engine_role_models.items():
            if eid not in specs_map:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_engine", lang, engine=eid),
                )
            for role_key, tech_mid in (roles_map or {}).items():
                if role_key not in ECHO_LOGICAL_MODELS:
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.unknown_role_key", lang, role_key=role_key),
                    )
                expected_role = ECHO_LOGICAL_MODELS[role_key]["role"]
                if expected_role not in specs_map[eid].roles:
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.engine_role_mismatch", lang, engine=eid, role=expected_role),
                    )
                clean_mid = str(tech_mid or "").strip()
                if clean_mid:
                    if clean_mid not in specs_map[eid].models or getattr(specs_map[eid].models[clean_mid], "is_template", False):
                        raise HTTPException(
                            status_code=400,
                            detail=t("echo.be.models_admin.unknown_model", lang, engine=eid, model=clean_mid),
                        )
                    if expected_role not in specs_map[eid].models[clean_mid].roles:
                        raise HTTPException(
                            status_code=400,
                            detail=t(
                                "echo.be.models_admin.model_role_mismatch",
                                lang,
                                engine=eid,
                                model=clean_mid,
                                role=expected_role,
                            ),
                        )
                    cleaned_erm.setdefault(eid, {})[role_key] = clean_mid
        raw_dict["engine_role_models"] = cleaned_erm

    if payload.default_bindings is not None:
        valid_keys = {"CHAT_ENGINE", *ECHO_LOGICAL_MODELS.keys()}
        cleaned_bindings: dict[str, dict[str, Any]] = {}
        chat_entry = payload.default_bindings.get("CHAT_ENGINE")
        chat_eid = (chat_entry.get("engine_id") or chat_entry.get("engine")) if isinstance(chat_entry, dict) else None

        for role_key, entry in payload.default_bindings.items():
            if role_key not in valid_keys:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.unknown_role_key", lang, role_key=role_key),
                )
            if not isinstance(entry, dict):
                continue
            entry_copy = dict(entry)
            expected_role = ROLE_CHAT if role_key == "CHAT_ENGINE" else ECHO_LOGICAL_MODELS[role_key]["role"]
            if expected_role == ROLE_CHAT and role_key != "CHAT_ENGINE" and chat_eid:
                entry_copy["engine_id"] = chat_eid
                entry_copy.pop("engine", None)

            eid = str(entry_copy.get("engine_id") or entry_copy.get("engine") or "").strip()
            if eid:
                if eid not in specs_map:
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.unknown_engine", lang, engine=eid),
                    )
                if expected_role not in specs_map[eid].roles:
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.engine_role_mismatch", lang, engine=eid, role=expected_role),
                    )
            tech_mid = str(
                entry_copy.get("tech_model_id") or entry_copy.get("model_id") or entry_copy.get("model") or ""
            ).strip()
            if tech_mid and eid:
                if tech_mid not in specs_map[eid].models:
                    raise HTTPException(
                        status_code=400,
                        detail=t("echo.be.models_admin.unknown_model", lang, engine=eid, model=tech_mid),
                    )
                if expected_role not in specs_map[eid].models[tech_mid].roles:
                    raise HTTPException(
                        status_code=400,
                        detail=t(
                            "echo.be.models_admin.model_role_mismatch",
                            lang,
                            engine=eid,
                            model=tech_mid,
                            role=expected_role,
                        ),
                    )
            cleaned_bindings[role_key] = entry_copy
        raw_dict["default_bindings"] = cleaned_bindings

    return normalize_admin_models_config(raw_dict, specs_map=base_specs)


@router.get("")
@router.get("/", include_in_schema=False)
async def get_admin_models(
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    _require_admin(request, user)
    cfg = await _read_admin_config_from_store()
    return await asyncio.to_thread(_build_admin_models_response, cfg)


def _emit_admin_models_audit(
    actor_id: str,
    *,
    event_type: str = "admin.models.update",
    resource: str = "echo.models_admin_config",
    action: str = "update",
) -> None:
    """Émet une trace d'audit fail-safe lors de la mise à jour de la config modèles admin."""
    try:
        ensure_echo_sys_path()
        from echo_audit import record_audit_event  # type: ignore

        record_audit_event(
            event_type=event_type,
            service="echo-webui",
            actor_id=actor_id,
            resource=resource,
            action=action,
            outcome="ok",
        )
    except Exception:
        pass


@router.put("")
@router.put("/", include_in_schema=False)
async def put_admin_models(
    payload: AdminModelsConfigPayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    async with _ADMIN_CONFIG_WRITE_LOCK:
        current_cfg = await _read_admin_config_from_store()
        normalized = _validate_and_normalize_payload(payload, lang, current_cfg=current_cfg)
        await _write_admin_config_to_store(normalized)
    await asyncio.to_thread(_emit_admin_models_audit, str(user.id))
    body = await asyncio.to_thread(_build_admin_models_response, normalized)
    return {"status": "ok", "ok": True, **body}


@router.post("/engines/{base_engine_id}/instances")
async def create_admin_engine_instance(
    base_engine_id: str,
    payload: EngineInstanceCreatePayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    async with _ADMIN_CONFIG_WRITE_LOCK:
        current_cfg = await _read_admin_config_from_store()
        updated_instances, created = mutate_instances_dict_create(
            base_engine_id,
            payload.display_name,
            current_cfg.get("engine_instances"),
            lang,
        )
        normalized = normalize_admin_models_config(
            {**current_cfg, "engine_instances": updated_instances},
            specs_map=discover_engines(),
        )
        await _write_admin_config_to_store(normalized)
    await asyncio.to_thread(
        _emit_admin_models_audit,
        str(user.id),
        event_type="admin.models.instance_create",
        action="create",
        resource=f"echo.models_admin_config:{created['engine_id']}",
    )
    engines_list = await asyncio.to_thread(
        build_engine_status_list,
        ECHO_ADMIN_CRED_UID,
        resolve_admin_engines_root(),
        normalized,
        filter_enabled=False,
        include_disabled_info=True,
        instances_map=normalized.get("engine_instances"),
    )
    engine_entry = next((e for e in engines_list if e["engine_id"] == created["engine_id"]), None)
    return {
        "status": "ok",
        "engine_id": created["engine_id"],
        "instance": created,
        "engine": engine_entry,
    }


@router.patch("/engines/{engine_id}/instance")
async def rename_admin_engine_instance(
    engine_id: str,
    payload: EngineInstanceRenamePayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    async with _ADMIN_CONFIG_WRITE_LOCK:
        current_cfg = await _read_admin_config_from_store()
        updated_instances, renamed = mutate_instances_dict_rename(
            engine_id,
            payload.display_name,
            current_cfg.get("engine_instances"),
            lang,
        )
        normalized = normalize_admin_models_config(
            {**current_cfg, "engine_instances": updated_instances},
            specs_map=discover_engines(),
        )
        await _write_admin_config_to_store(normalized)
    await asyncio.to_thread(
        _emit_admin_models_audit,
        str(user.id),
        event_type="admin.models.instance_rename",
        action="rename",
        resource=f"echo.models_admin_config:{engine_id}",
    )
    return {
        "status": "ok",
        "engine_id": renamed["engine_id"],
        "display_name": renamed["display_name"],
        "label": renamed["label"],
    }


@router.delete("/engines/{engine_id}/instance")
async def delete_admin_engine_instance(
    engine_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    async with _ADMIN_CONFIG_WRITE_LOCK:
        current_cfg = await _read_admin_config_from_store()
        base_specs = discover_engines()
        parsed = parse_instance_id(engine_id, base_specs)
        if parsed is None:
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
            )
        if parsed[1] == 1:
            raise HTTPException(
                status_code=400,
                detail=t("echo.be.llm_auth.cannot_delete_base_engine", lang, engine=engine_id),
            )
        instances_map = normalize_engine_instances_map(current_cfg.get("engine_instances"), base_specs)
        if engine_id not in instances_map:
            raise HTTPException(
                status_code=404,
                detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
            )
        if current_cfg.get("governance_mode") == "forced":
            pantheon = current_cfg.get("pantheon") if isinstance(current_cfg.get("pantheon"), dict) else {}
            referencing_slots = [
                slot_key
                for slot_key, entry in pantheon.items()
                if isinstance(entry, dict) and str(entry.get("engine_id") or "").strip() == engine_id
            ]
            if referencing_slots:
                raise HTTPException(
                    status_code=409,
                    detail=t(
                        "echo.be.models_admin.instance_in_use_pantheon",
                        lang,
                        engine=engine_id,
                        slots=", ".join(sorted(referencing_slots)),
                    ),
                )
        instances_map.pop(engine_id, None)
        next_cfg = {**current_cfg, "engine_instances": instances_map}
        for section_key in ("engine_options", "model_overrides", "engine_role_models"):
            sec = current_cfg.get(section_key)
            if isinstance(sec, dict) and engine_id in sec:
                next_cfg[section_key] = {k: v for k, v in sec.items() if k != engine_id}
        normalized = normalize_admin_models_config(next_cfg, specs_map=base_specs)
        await _write_admin_config_to_store(normalized)

    admin_root = resolve_admin_engines_root()
    try:
        await get_engine(engine_id).delete_credentials(ECHO_ADMIN_CRED_UID, users_root=admin_root)
    except Exception:
        pass
    await asyncio.to_thread(purge_engine_db_files, ECHO_ADMIN_CRED_UID, engine_id, admin_root)
    await asyncio.to_thread(
        _emit_admin_models_audit,
        str(user.id),
        event_type="admin.models.instance_delete",
        action="delete",
        resource=f"echo.models_admin_config:{engine_id}",
    )
    return {"status": "deleted", "engine_id": engine_id}


@router.put("/engines/{engine_id}/credentials")
async def put_admin_engine_credentials(
    engine_id: str,
    payload: EngineCredentialsPayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    admin_cfg = await _read_admin_config_from_store()
    return await handle_put_credentials(
        engine_id,
        payload,
        ECHO_ADMIN_CRED_UID,
        resolve_admin_engines_root(),
        lang,
        instances_map=admin_cfg.get("engine_instances"),
    )


@router.delete("/engines/{engine_id}/credentials")
async def delete_admin_engine_credentials(
    engine_id: str,
    field_key: Optional[str] = Query(default=None),
    slot: Optional[str] = Query(default=None),
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    admin_cfg = await _read_admin_config_from_store()
    return await handle_delete_credentials(
        engine_id,
        field_key,
        slot,
        ECHO_ADMIN_CRED_UID,
        resolve_admin_engines_root(),
        lang,
        instances_map=admin_cfg.get("engine_instances"),
    )


@router.post("/engines/{engine_id}/oauth/start")
async def start_admin_engine_oauth(
    engine_id: str,
    request: Request,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    admin_cfg = await _read_admin_config_from_store()
    return await handle_oauth_start(
        engine_id,
        request,
        ECHO_ADMIN_CRED_UID,
        resolve_admin_engines_root(),
        lang,
        instances_map=admin_cfg.get("engine_instances"),
    )


@router.post("/engines/{engine_id}/oauth/cancel")
async def cancel_admin_engine_oauth(
    engine_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    admin_cfg = await _read_admin_config_from_store()
    return await handle_oauth_cancel(
        engine_id,
        ECHO_ADMIN_CRED_UID,
        resolve_admin_engines_root(),
        lang,
        instances_map=admin_cfg.get("engine_instances"),
    )


@router.get("/engines/{engine_id}/models")
async def get_admin_engine_models(
    engine_id: str,
    role: Optional[str] = Query(default=None),
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = _require_admin(request, user)
    admin_cfg = await _read_admin_config_from_store()
    return await handle_discover_models(
        engine_id,
        role,
        ECHO_ADMIN_CRED_UID,
        resolve_admin_engines_root(),
        lang,
        instances_map=admin_cfg.get("engine_instances"),
    )
