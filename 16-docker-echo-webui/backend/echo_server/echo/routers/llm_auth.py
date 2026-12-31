# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 LLM Authentication Router
author: Wilfried BARNAVON
version: 7.0.0.1
description: Façade HTTP agnostique multi-moteurs (/echo/v1/llm-auth) gouvernée par Panthéon v2.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.68.27.1: Mode forced windows_5h_weekly sur credentials admin masqués (strip_forced_admin_identity) et refresh BG ciblé.
# 6.64.1.1: Héritage admin.model_id sur même moteur pour la validation thinking_level en per_user et résolution dynamique.
# 6.64.0.1: Exposition effective_bindings.max_output_tokens et engine_scope_only sur PUT /bindings (service_tier préservé).
# 6.63.3.1: Routes CRUD multi-instances utilisateur (/engines/{id}/instances[...]) gardées en mode forced et purge sur DELETE /reset.

import asyncio
import inspect
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from echo_server.echo.http_utils import get_echo_verified_user, resolve_api_lang
from echo_server.echo.identity_bridge import ensure_user_identity_db
from echo_server.echo.routers._engine_auth_helpers import (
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
    normalize_thinking_level_option,
    sanitize_public_options,
    translate_instance_value_error,
)
from echo_server.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    from echo_constants import ECHO_LOGICAL_MODELS  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root, sanitize_echo_id  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
    from echo_ui import EchoUI  # type: ignore
    from engines import (  # type: ignore
        EchoEngineRouter,
        EngineRoleUnavailableError,
        build_scope_specs_map,
        discover_engines,
        get_engine,
        is_admin_pantheon_explicit,
        is_engine_enabled,
        list_engine_specs,
        load_admin_models_config,
        parse_instance_id,
    )
    from engines.specs import ENGINE_OPTIONS_KEY_PREFIX, ROLE_CHAT, ROLE_DISTILL, ROLE_TTS  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import ECHO_LOGICAL_MODELS  # type: ignore
    from echo_i18n import t  # type: ignore
    from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root, sanitize_echo_id  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
    from echo_ui import EchoUI  # type: ignore
    from engines import (  # type: ignore
        EchoEngineRouter,
        EngineRoleUnavailableError,
        build_scope_specs_map,
        discover_engines,
        get_engine,
        is_admin_pantheon_explicit,
        is_engine_enabled,
        list_engine_specs,
        load_admin_models_config,
        parse_instance_id,
    )
    from engines.specs import ENGINE_OPTIONS_KEY_PREFIX, ROLE_CHAT, ROLE_DISTILL, ROLE_TTS  # type: ignore

log = logging.getLogger(__name__)
router = APIRouter()


class UserBindingsPayload(BaseModel):
    engine_options: Optional[dict[str, dict[str, Any]]] = None
    pantheon_overrides: Optional[dict[str, Optional[dict[str, Any]]]] = None
    bindings: Optional[dict[str, Optional[dict[str, Any]]]] = None
    chat_id: Optional[str] = None


def _build_pantheon_admin_public(admin_cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Expose la gouvernance Panthéon admin sans aucun secret ni identifiant système."""
    raw_pantheon = admin_cfg.get("pantheon") if isinstance(admin_cfg.get("pantheon"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for key in ECHO_LOGICAL_MODELS:
        entry = raw_pantheon.get(key) if isinstance(raw_pantheon.get(key), dict) else {}
        mode = "forced" if entry.get("mode") == "forced" else "per_user"
        params = sanitize_public_options(entry.get("params") if isinstance(entry.get("params"), dict) else {})
        out[key] = {
            "mode": mode,
            "engine_id": str(entry.get("engine_id") or "").strip(),
            "model_id": str(entry.get("model_id") or "").strip(),
            "params": params,
        }
    return out


def _split_user_bindings(
    user_bindings: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Sépare les options par moteur (ENGINE_OPTIONS:*) et les surcharges Panthéon (MODEL_*)."""
    user_engine_options: dict[str, dict[str, Any]] = {}
    user_pantheon: dict[str, dict[str, Any]] = {}
    for k, v in (user_bindings or {}).items():
        if not isinstance(v, dict):
            continue
        if k.startswith(ENGINE_OPTIONS_KEY_PREFIX):
            eid = k[len(ENGINE_OPTIONS_KEY_PREFIX):]
            if eid:
                user_engine_options[eid] = dict(v.get("options") or {})
        elif k in ECHO_LOGICAL_MODELS:
            user_pantheon[k] = dict(v)
    return user_engine_options, user_pantheon


def _resolve_user_scope_instances(safe_uid: str, admin_cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Retourne la carte d'instances active du périmètre utilisateur (forced vs per_user)."""
    if admin_cfg.get("governance_mode") == "forced":
        return dict(admin_cfg.get("engine_instances") or {})
    return EchoStateManager(user_id=safe_uid).get_user_engine_instances()


def _require_engine_enabled(
    engine_id: str,
    admin_cfg: dict[str, Any],
    lang: Optional[str],
    *,
    instances_map: Optional[dict[str, Any]] = None,
) -> None:
    base_specs = discover_engines()
    scope_specs = build_scope_specs_map(base_specs, instances_map)
    if engine_id not in scope_specs:
        raise HTTPException(status_code=404, detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id))
    if not is_engine_enabled(engine_id, admin_cfg.get("enabled_engines"), base_specs):
        raise HTTPException(status_code=403, detail=t("echo.be.llm_auth.engine_disabled", lang, engine=engine_id))


def _compute_effective_bindings(
    safe_uid: str,
    chat_id: Optional[str],
    user_bindings: dict[str, dict[str, Any]],
    admin_cfg: dict[str, Any],
    sealed_engine_id: Optional[str] = None,
) -> dict[str, dict[str, Any]]:
    router_inst = EchoEngineRouter()
    pantheon_admin = _build_pantheon_admin_public(admin_cfg)
    out: dict[str, dict[str, Any]] = {}
    try:
        eng_c, _, opts_c = router_inst.resolve_binding(
            safe_uid,
            "MODEL_APOLLO",
            chat_id=chat_id,
            bindings_override=user_bindings,
            admin_config_override=admin_cfg,
            sealed_engine_id_override=sealed_engine_id,
        )
        public_opts_c = sanitize_public_options(opts_c)
        out["CHAT_ENGINE"] = {"engine_id": eng_c.spec.engine_id, "tech_model_id": "", "options": public_opts_c}
    except EngineRoleUnavailableError:
        out["CHAT_ENGINE"] = {"engine_id": "", "tech_model_id": "", "options": {}}

    for key in ECHO_LOGICAL_MODELS:
        admin_slot = pantheon_admin.get(key) or {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}}
        try:
            eng, mspec, opts = router_inst.resolve_binding(
                safe_uid,
                key,
                chat_id=chat_id,
                bindings_override=user_bindings,
                admin_config_override=admin_cfg,
                sealed_engine_id_override=sealed_engine_id,
            )
            mode = str(opts.get("_binding_mode") or admin_slot.get("mode") or "per_user")
            public_opts = sanitize_public_options(opts)
            if mode == "forced":
                requires_user_auth = False
                cred_uid = opts.get("_cred_user_id", ECHO_ADMIN_CRED_UID)
                cred_root = opts.get("_cred_users_root")
                try:
                    configured = (
                        True
                        if eng.spec.auth_schema is None
                        else bool(eng.has_active_credentials(cred_uid, users_root=cred_root))
                    )
                except Exception:
                    configured = False
            else:
                requires_user_auth = bool(eng.spec.auth_schema is not None)
                if not requires_user_auth:
                    configured = True
                else:
                    try:
                        configured = bool(router_inst.has_active_credentials(safe_uid, eng.spec.engine_id, users_root=None))
                    except Exception:
                        configured = False

            out[key] = {
                "mode": mode,
                "engine_id": eng.spec.engine_id,
                "model_id": mspec.id,
                "tech_model_id": mspec.id,
                "params": public_opts,
                "options": public_opts,
                "max_input_tokens": mspec.max_input_tokens,
                "max_output_tokens": mspec.max_output_tokens,
                "requires_user_auth": requires_user_auth,
                "configured": configured,
            }
        except EngineRoleUnavailableError:
            mode = str(admin_slot.get("mode") or "per_user")
            out[key] = {
                "mode": mode,
                "engine_id": "",
                "model_id": "",
                "tech_model_id": "",
                "params": {},
                "options": {},
                "max_input_tokens": None,
                "max_output_tokens": None,
                "requires_user_auth": False if mode == "forced" else False,
                "configured": False,
            }
    return out


def _read_status_sync(user_id: str, user_email: str, user_name: str, chat_id: Optional[str]) -> dict[str, Any]:
    ensure_user_identity_db(user_id, user_email, user_name)
    safe_uid = sanitize_echo_id(user_id)
    sm = EchoStateManager(user_id=safe_uid, chat_id=chat_id)
    admin_cfg = load_admin_models_config()
    user_bindings = sm.get_user_model_bindings()
    user_engine_options, user_pantheon = _split_user_bindings(user_bindings)

    sealed_chat_engine_id: Optional[str] = None
    if chat_id and not (is_admin_pantheon_explicit() or bool(user_pantheon)) and os.path.isfile(sm.db_path):
        try:
            with sm._get_connection(readonly=True) as conn:
                row = conn.execute("SELECT value FROM echo_settings WHERE key = 'engine_id'").fetchone()
                sealed_chat_engine_id = row[0].strip() if row and isinstance(row[0], str) and row[0].strip() else None
        except Exception:
            sealed_chat_engine_id = None

    scope_instances = (
        dict(admin_cfg.get("engine_instances") or {})
        if admin_cfg.get("governance_mode") == "forced"
        else sm.get_user_engine_instances()
    )
    engines_list = build_engine_status_list(
        safe_uid,
        None,
        admin_cfg,
        filter_enabled=True,
        instances_map=scope_instances,
    )
    pkce_flow = aggregate_pkce_flow(engines_list)
    oauth_connected = any(bool((e.get("auth") or {}).get("oauth_connected")) for e in engines_list)

    slot_auth = next(
        (e["auth"] for e in engines_list if isinstance(e.get("auth"), dict) and e["auth"].get("auth_mode") == "secret_slots"),
        {},
    )
    api_keys = {
        "primary_configured": bool(slot_auth.get("primary_configured") or slot_auth.get("primary_api_key_configured")),
        "primary_masked": str(slot_auth.get("primary_masked") or slot_auth.get("primary_api_key_masked") or ""),
        "secondary_configured": bool(slot_auth.get("secondary_configured") or slot_auth.get("secondary_api_key_configured")),
        "secondary_masked": str(slot_auth.get("secondary_masked") or slot_auth.get("secondary_api_key_masked") or ""),
    }

    return {
        "user_id": safe_uid,
        "oauth_connected": oauth_connected,
        "snapshot": {},
        "api_keys": api_keys,
        "engines": engines_list,
        "logical_models": build_logical_models_meta(),
        "governance_mode": str(admin_cfg.get("governance_mode") or "per_user"),
        "pantheon_admin": _build_pantheon_admin_public(admin_cfg),
        "user_engine_options": user_engine_options,
        "user_bindings": user_pantheon,
        "user_model_bindings": user_bindings,
        "default_bindings": admin_cfg.get("default_bindings") or {},
        "effective_bindings": _compute_effective_bindings(
            safe_uid, chat_id, user_bindings, admin_cfg, sealed_chat_engine_id
        ),
        "sealed_chat_engine_id": sealed_chat_engine_id,
        "pkce_flow": pkce_flow,
    }


def _call_quota_snapshot(
    eng: Any,
    safe_uid: str,
    refresh: bool,
    cred_user_id: Optional[str] = None,
    cred_users_root: Optional[str] = None,
) -> Any:
    sig = inspect.signature(eng.get_quota_snapshot)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if accepts_var_kw or "force_refresh" in params:
        kwargs["force_refresh"] = refresh
    if cred_user_id is not None and (accepts_var_kw or "cred_user_id" in params):
        kwargs["cred_user_id"] = cred_user_id
    if cred_users_root is not None and (accepts_var_kw or "cred_users_root" in params):
        kwargs["cred_users_root"] = cred_users_root
    return eng.get_quota_snapshot(safe_uid, **kwargs)


@router.get("/status")
async def get_llm_auth_status(
    refresh: bool = False,
    chat_id: Optional[str] = None,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    _ = request
    safe_uid = sanitize_echo_id(user.id)
    user_email = getattr(user, "email", "") or ""
    user_name = getattr(user, "name", "") or ""
    await asyncio.to_thread(ensure_user_identity_db, user.id, user_email, user_name)

    status_data = await asyncio.to_thread(_read_status_sync, user.id, user_email, user_name, chat_id)
    is_forced = status_data.get("governance_mode") == "forced"
    admin_cred_uid = ECHO_ADMIN_CRED_UID if is_forced else None
    admin_cred_root = resolve_admin_engines_root() if is_forced else None
    for ed in status_data.get("engines") or []:
        quota_mode = ed.get("quota_mode")
        use_admin_creds = is_forced and quota_mode == "windows_5h_weekly"
        eff_uid = admin_cred_uid if use_admin_creds else None
        eff_root = admin_cred_root if use_admin_creds else None
        if quota_mode == "windows_5h_weekly" and not refresh:
            eng = None
            try:
                eng = get_engine(ed["engine_id"])
                if use_admin_creds:
                    ed["quota"] = await asyncio.to_thread(
                        eng.get_cached_quota_snapshot, eff_uid, users_root=eff_root
                    )
                else:
                    ed["quota"] = await asyncio.to_thread(eng.get_cached_quota_snapshot, safe_uid)
                if use_admin_creds and isinstance(ed["quota"], dict):
                    ed["quota"] = EchoUI.strip_forced_admin_identity(dict(ed["quota"]))
            except Exception as exc:
                log.debug(f"[ECHO-LLM-AUTH] Cache quota indisponible ({ed['engine_id']}): {exc}")
                ed["quota"] = None
            if eng is not None:
                try:
                    EchoUI.schedule_engine_quota_refresh_background(
                        safe_uid,
                        chat_id,
                        engine_override=eng,
                        cred_user_id=eff_uid,
                        cred_users_root=eff_root,
                    )
                except Exception:
                    pass
        elif quota_mode != "unmetered":
            try:
                eng = get_engine(ed["engine_id"])
                ed["quota"] = await _call_quota_snapshot(
                    eng, safe_uid, refresh, cred_user_id=eff_uid, cred_users_root=eff_root
                )
                if use_admin_creds and isinstance(ed["quota"], dict):
                    ed["quota"] = EchoUI.strip_forced_admin_identity(dict(ed["quota"]))
            except Exception as exc:
                log.debug(f"[ECHO-LLM-AUTH] Quota indisponible ({ed['engine_id']}): {exc}")
                ed["quota"] = None
    engines = status_data.get("engines") or []
    status_data["snapshot"] = next(
        (
            ed["quota"]
            for ed in engines
            if ed.get("quota_mode") == "windows_5h_weekly" and isinstance(ed.get("quota"), dict) and ed["quota"]
        ),
        next((ed["quota"] for ed in engines if isinstance(ed.get("quota"), dict) and ed["quota"]), {}),
    )
    return status_data


@router.post("/engines/{base_engine_id}/instances")
async def create_user_engine_instance_route(
    base_engine_id: str,
    payload: EngineInstanceCreatePayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    admin_cfg = load_admin_models_config()
    if admin_cfg.get("governance_mode") == "forced":
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.llm_auth.instances_forced_by_admin", lang),
        )
    base_specs = discover_engines()
    if base_engine_id not in base_specs:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=base_engine_id),
        )
    if not is_engine_enabled(base_engine_id, admin_cfg.get("enabled_engines"), base_specs):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.llm_auth.engine_disabled", lang, engine=base_engine_id),
        )
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(
        ensure_user_identity_db,
        user.id,
        getattr(user, "email", "") or "",
        getattr(user, "name", "") or "",
    )
    sm = EchoStateManager(user_id=safe_uid)
    raw_name = payload.display_name or ""
    try:
        created = await asyncio.to_thread(sm.create_user_engine_instance, base_engine_id, raw_name)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=base_engine_id),
        ) from exc
    except ValueError as exc:
        raise translate_instance_value_error(
            exc,
            base_engine_id,
            lang,
            max_instances=int(base_specs[base_engine_id].max_instances),
            raw_name=raw_name,
        ) from exc
    user_instances = await asyncio.to_thread(sm.get_user_engine_instances)
    engines_list = await asyncio.to_thread(
        build_engine_status_list,
        safe_uid,
        None,
        admin_cfg,
        filter_enabled=True,
        instances_map=user_instances,
    )
    engine_entry = next((e for e in engines_list if e["engine_id"] == created["engine_id"]), None)
    return {
        "status": "ok",
        "engine_id": created["engine_id"],
        "instance": created,
        "engine": engine_entry,
    }


@router.patch("/engines/{engine_id}/instance")
async def rename_user_engine_instance_route(
    engine_id: str,
    payload: EngineInstanceRenamePayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    admin_cfg = load_admin_models_config()
    if admin_cfg.get("governance_mode") == "forced":
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.llm_auth.instances_forced_by_admin", lang),
        )
    base_specs = discover_engines()
    parsed = parse_instance_id(engine_id, base_specs)
    if parsed is None:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    if not is_engine_enabled(parsed[0], admin_cfg.get("enabled_engines"), base_specs):
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.llm_auth.engine_disabled", lang, engine=engine_id),
        )
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(
        ensure_user_identity_db,
        user.id,
        getattr(user, "email", "") or "",
        getattr(user, "name", "") or "",
    )
    sm = EchoStateManager(user_id=safe_uid)
    raw_name = payload.display_name or ""
    try:
        renamed = await asyncio.to_thread(sm.rename_user_engine_instance, engine_id, raw_name)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        ) from exc
    except ValueError as exc:
        raise translate_instance_value_error(
            exc,
            engine_id,
            lang,
            max_instances=int(base_specs[parsed[0]].max_instances),
            raw_name=raw_name,
        ) from exc
    return {
        "status": "ok",
        "engine_id": renamed["engine_id"],
        "display_name": renamed["display_name"],
        "label": renamed["label"],
    }


@router.delete("/engines/{engine_id}/instance")
async def delete_user_engine_instance_route(
    engine_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    admin_cfg = load_admin_models_config()
    if admin_cfg.get("governance_mode") == "forced":
        raise HTTPException(
            status_code=403,
            detail=t("echo.be.llm_auth.instances_forced_by_admin", lang),
        )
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
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(
        ensure_user_identity_db,
        user.id,
        getattr(user, "email", "") or "",
        getattr(user, "name", "") or "",
    )
    sm = EchoStateManager(user_id=safe_uid)
    user_instances = await asyncio.to_thread(sm.get_user_engine_instances)
    if engine_id not in user_instances:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.llm_auth.unknown_engine", lang, engine=engine_id),
        )
    await asyncio.to_thread(sm.delete_user_engine_instance, engine_id, purge_user_engine_db=True)
    return {"status": "deleted", "engine_id": engine_id}


@router.put("/engines/{engine_id}/credentials")
async def put_engine_credentials(
    engine_id: str,
    payload: EngineCredentialsPayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")
    admin_cfg = load_admin_models_config()
    scope_instances = await asyncio.to_thread(_resolve_user_scope_instances, safe_uid, admin_cfg)
    _require_engine_enabled(engine_id, admin_cfg, lang, instances_map=scope_instances)
    return await handle_put_credentials(engine_id, payload, safe_uid, None, lang, instances_map=scope_instances)


@router.delete("/engines/{engine_id}/credentials")
async def delete_engine_credentials_route(
    engine_id: str,
    field_key: Optional[str] = Query(default=None),
    slot: Optional[str] = Query(default=None),
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")
    admin_cfg = load_admin_models_config()
    scope_instances = await asyncio.to_thread(_resolve_user_scope_instances, safe_uid, admin_cfg)
    _require_engine_enabled(engine_id, admin_cfg, lang, instances_map=scope_instances)
    return await handle_delete_credentials(engine_id, field_key, slot, safe_uid, None, lang, instances_map=scope_instances)


@router.post("/engines/{engine_id}/oauth/start")
async def start_engine_oauth(
    engine_id: str,
    request: Request,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")
    admin_cfg = load_admin_models_config()
    scope_instances = await asyncio.to_thread(_resolve_user_scope_instances, safe_uid, admin_cfg)
    _require_engine_enabled(engine_id, admin_cfg, lang, instances_map=scope_instances)
    return await handle_oauth_start(engine_id, request, safe_uid, None, lang, instances_map=scope_instances)


@router.post("/engines/{engine_id}/oauth/cancel")
async def cancel_engine_oauth(
    engine_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")
    admin_cfg = load_admin_models_config()
    scope_instances = await asyncio.to_thread(_resolve_user_scope_instances, safe_uid, admin_cfg)
    _require_engine_enabled(engine_id, admin_cfg, lang, instances_map=scope_instances)
    return await handle_oauth_cancel(engine_id, safe_uid, None, lang, instances_map=scope_instances)


@router.get("/engines/{engine_id}/models")
async def get_engine_models(
    engine_id: str,
    role: Optional[str] = Query(default=None),
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")
    admin_cfg = load_admin_models_config()
    scope_instances = await asyncio.to_thread(_resolve_user_scope_instances, safe_uid, admin_cfg)
    _require_engine_enabled(engine_id, admin_cfg, lang, instances_map=scope_instances)
    return await handle_discover_models(engine_id, role, safe_uid, None, lang, instances_map=scope_instances)


def _allowed_option_keys(
    spec: Any, expected_role: Optional[str] = None, *, engine_scope_only: bool = False
) -> set[str]:
    allowed = {
        opt.key for opt in spec.custom_options
        if not engine_scope_only or opt.scope != "model"
    }
    if spec.service_tiers is not None:
        allowed.add("service_tier")
    if expected_role == ROLE_TTS:
        allowed.add("voice")
    if expected_role in (ROLE_CHAT, ROLE_DISTILL) and any(
        m.thinking is not None and expected_role in (m.roles or ()) for m in spec.models.values()
    ):
        allowed.add("thinking_level")
    return allowed


@router.put("/bindings")
async def put_user_bindings(
    payload: UserBindingsPayload,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    lang = resolve_api_lang(request, user)
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")

    admin_cfg = load_admin_models_config()
    if admin_cfg.get("governance_mode") == "forced":
        for field_name, field_val in (
            ("engine_options", payload.engine_options),
            ("pantheon_overrides", payload.pantheon_overrides),
            ("bindings", payload.bindings),
        ):
            if field_val:
                rk = field_name if field_name == "engine_options" else next(iter(field_val.keys()))
                raise HTTPException(
                    status_code=403,
                    detail=t("echo.be.llm_auth.slot_forced_by_admin", lang, role_key=rk),
                )
    pantheon_admin = _build_pantheon_admin_public(admin_cfg)
    user_instances = await asyncio.to_thread(lambda: EchoStateManager(user_id=safe_uid).get_user_engine_instances())
    base_specs = discover_engines()
    specs_map = build_scope_specs_map(base_specs, user_instances)
    enabled_set = set(admin_cfg.get("enabled_engines") or [])
    valid_keys = {"CHAT_ENGINE", *ECHO_LOGICAL_MODELS.keys()}

    to_delete: list[str] = []
    to_save: dict[str, dict[str, Any]] = {}
    reset_engine_options = False
    seal_chat_eid = ""

    # 1. Options moteur explicites (ENGINE_OPTIONS:<engine_id>)
    if payload.engine_options is not None:
        for eid, raw_opts in payload.engine_options.items():
            if eid not in specs_map:
                raise HTTPException(status_code=400, detail=t("echo.be.llm_auth.unknown_engine", lang, engine=eid))
            if not is_engine_enabled(eid, enabled_set, base_specs):
                raise HTTPException(status_code=403, detail=t("echo.be.llm_auth.engine_disabled", lang, engine=eid))
            allowed_opts = _allowed_option_keys(specs_map[eid], engine_scope_only=True)
            clean_opts = {k: v for k, v in (raw_opts or {}).items() if k in allowed_opts} if isinstance(raw_opts, dict) else {}
            opts_key = f"{ENGINE_OPTIONS_KEY_PREFIX}{eid}"
            if clean_opts:
                to_save[opts_key] = {"engine_id": eid, "tech_model_id": "", "options": clean_opts}
            else:
                to_delete.append(opts_key)

    # 2. Surcharges Panthéon v2 (MODEL_*)
    if payload.pantheon_overrides is not None:
        for slot_key, raw_entry in payload.pantheon_overrides.items():
            if slot_key not in ECHO_LOGICAL_MODELS:
                raise HTTPException(status_code=400, detail=t("echo.be.models_admin.unknown_role_key", lang, role_key=slot_key))
            if pantheon_admin.get(slot_key, {}).get("mode") == "forced":
                raise HTTPException(status_code=403, detail=t("echo.be.llm_auth.slot_forced_by_admin", lang, role_key=slot_key))
            if raw_entry is None or raw_entry == {} or (isinstance(raw_entry, dict) and raw_entry.get("reset") is True):
                to_delete.append(slot_key)
                continue
            eid = str(raw_entry.get("engine_id") or raw_entry.get("engine") or "").strip()
            expected_role = ECHO_LOGICAL_MODELS[slot_key]["role"]
            if not eid:
                if slot_key in OPTIONAL_PANTHEON_SLOTS:
                    to_delete.append(slot_key)
                    continue
                raise HTTPException(status_code=400, detail=t("echo.be.models_admin.required_slot_engine", lang, role_key=slot_key))
            if eid not in specs_map:
                raise HTTPException(status_code=400, detail=t("echo.be.llm_auth.unknown_engine", lang, engine=eid))
            if not is_engine_enabled(eid, enabled_set, base_specs):
                raise HTTPException(
                    status_code=403,
                    detail=t("echo.be.llm_auth.engine_disabled", lang, engine=eid),
                )
            spec = specs_map[eid]
            if expected_role not in spec.roles:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.engine_role_mismatch", lang, engine=eid, role=expected_role),
                )
            mid = str(raw_entry.get("model_id") or raw_entry.get("tech_model_id") or "").strip()
            raw_opts = raw_entry.get("params") if isinstance(raw_entry.get("params"), dict) else (
                raw_entry.get("options") if isinstance(raw_entry.get("options"), dict) else {}
            )
            allowed_opts = _allowed_option_keys(spec, expected_role)
            clean_opts = {k: v for k, v in raw_opts.items() if k in allowed_opts}
            admin_slot = (admin_cfg.get("pantheon") or {}).get(slot_key) or {}
            inherited_admin_mid = (
                str(admin_slot.get("model_id") or "").strip()
                if str(admin_slot.get("engine_id") or "").strip() == eid
                else ""
            )
            effective_mid = mid or inherited_admin_mid or spec.default_role_models.get(slot_key, "")
            normalize_thinking_level_option(spec, effective_mid, clean_opts)
            to_save[slot_key] = {"engine_id": eid, "tech_model_id": mid, "options": clean_opts}

    # 3. Compatibilité ascendante avec le format bindings (CHAT_ENGINE + MODEL_*)
    if payload.bindings is not None:
        chat_entry = payload.bindings.get("CHAT_ENGINE")
        chat_eid = (
            str((chat_entry or {}).get("engine_id") or (chat_entry or {}).get("engine") or "").strip()
            if isinstance(chat_entry, dict)
            else ""
        )
        seal_chat_eid = chat_eid

        # Calcul des options effectives de CHAT_ENGINE avant validation des rôles fonctionnels.
        effective_chat_opts: dict[str, Any] = {}
        if chat_eid and chat_eid in specs_map and isinstance(chat_entry, dict):
            submitted_chat_opts = chat_entry.get("options")
            if isinstance(submitted_chat_opts, dict):
                allowed_chat_opts = _allowed_option_keys(specs_map[chat_eid])
                effective_chat_opts = {k: v for k, v in submitted_chat_opts.items() if k in allowed_chat_opts}

        for role_key, raw_entry in payload.bindings.items():
            if role_key not in valid_keys:
                raise HTTPException(status_code=400, detail=t("echo.be.models_admin.unknown_role_key", lang, role_key=role_key))
            if role_key in ECHO_LOGICAL_MODELS and pantheon_admin.get(role_key, {}).get("mode") == "forced":
                raise HTTPException(
                    status_code=403,
                    detail=t("echo.be.llm_auth.slot_forced_by_admin", lang, role_key=role_key),
                )
            if raw_entry is None or raw_entry == {} or (isinstance(raw_entry, dict) and raw_entry.get("reset") is True):
                to_delete.append(role_key)
                if role_key == "CHAT_ENGINE":
                    reset_engine_options = True
                continue

            expected_role = ROLE_CHAT if role_key == "CHAT_ENGINE" else ECHO_LOGICAL_MODELS[role_key]["role"]
            if (
                role_key != "CHAT_ENGINE"
                and chat_eid
                and chat_eid in specs_map
                and get_engine(chat_eid).is_role_configured(safe_uid, expected_role, effective_chat_opts)
            ):
                eid = chat_eid
            else:
                eid = str(raw_entry.get("engine_id") or raw_entry.get("engine") or "").strip()
            if eid not in specs_map:
                raise HTTPException(status_code=400, detail=t("echo.be.llm_auth.unknown_engine", lang, engine=eid))
            if not is_engine_enabled(eid, enabled_set, base_specs):
                raise HTTPException(
                    status_code=403,
                    detail=t("echo.be.llm_auth.engine_disabled", lang, engine=eid),
                )
            spec = specs_map[eid]
            if expected_role not in spec.roles:
                raise HTTPException(
                    status_code=400,
                    detail=t("echo.be.models_admin.engine_role_mismatch", lang, engine=eid, role=expected_role),
                )

            allowed_opts = _allowed_option_keys(spec, expected_role)
            raw_opts = raw_entry.get("options") if isinstance(raw_entry.get("options"), dict) else {}
            clean_opts = {k: v for k, v in raw_opts.items() if k in allowed_opts}
            mid = str(raw_entry.get("model_id") or raw_entry.get("tech_model_id") or "").strip()
            admin_slot = (admin_cfg.get("pantheon") or {}).get(role_key) or {}
            inherited_admin_mid = (
                str(admin_slot.get("model_id") or "").strip()
                if str(admin_slot.get("engine_id") or "").strip() == eid
                else ""
            )
            effective_mid = mid or inherited_admin_mid or spec.default_role_models.get(role_key, "")
            normalize_thinking_level_option(spec, effective_mid, clean_opts)
            if role_key == "CHAT_ENGINE":
                to_save["CHAT_ENGINE"] = {"engine_id": eid, "tech_model_id": "", "options": {}}
                opts_key = f"{ENGINE_OPTIONS_KEY_PREFIX}{eid}"
                if clean_opts:
                    to_save[opts_key] = {"engine_id": eid, "tech_model_id": "", "options": clean_opts}
                else:
                    to_delete.append(opts_key)
            else:
                to_save[role_key] = {"engine_id": eid, "tech_model_id": mid, "options": clean_opts}

    def _persist_bindings_sync() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        sm = EchoStateManager(user_id=safe_uid, chat_id=payload.chat_id)
        for rk in dict.fromkeys(to_delete):
            sm.delete_user_model_binding(rk)
        if reset_engine_options:
            for existing_key in list(sm.get_user_model_bindings().keys()):
                if existing_key.startswith(ENGINE_OPTIONS_KEY_PREFIX):
                    sm.delete_user_model_binding(existing_key)
        if to_save:
            sm.save_user_model_bindings_bulk(to_save)
        if payload.chat_id and seal_chat_eid and os.path.isfile(sm.db_path):
            sm.set_session_engine_id(seal_chat_eid, only_if_unset=True)
        updated = sm.get_user_model_bindings()
        effective = _compute_effective_bindings(safe_uid, payload.chat_id, updated, admin_cfg)
        return updated, effective

    updated_bindings, effective_bindings = await asyncio.to_thread(_persist_bindings_sync)
    user_engine_options, user_pantheon = _split_user_bindings(updated_bindings)
    return {
        "status": "ok",
        "user_engine_options": user_engine_options,
        "user_bindings": user_pantheon,
        "user_model_bindings": updated_bindings,
        "effective_bindings": effective_bindings,
    }


@router.delete("/reset")
async def reset_llm_auth(request: Request = None, user=Depends(get_echo_verified_user)) -> dict[str, Any]:
    _ = request
    safe_uid = sanitize_echo_id(user.id)
    await asyncio.to_thread(ensure_user_identity_db, user.id, getattr(user, "email", "") or "", getattr(user, "name", "") or "")

    for spec in list_engine_specs():
        try:
            await get_engine(spec.engine_id).delete_credentials(safe_uid)
        except Exception as exc:
            log.debug(f"[ECHO-LLM-AUTH] Reset credentials ignoré ({spec.engine_id}): {exc}")

    sm = EchoStateManager(user_id=safe_uid)
    user_instances = await asyncio.to_thread(sm.get_user_engine_instances)
    deleted_count = 0
    for eid, meta in user_instances.items():
        if int(meta.get("instance_index") or 1) >= 2:
            removed = await asyncio.to_thread(sm.delete_user_engine_instance, eid, purge_user_engine_db=True)
            if removed:
                deleted_count += 1
        else:
            await asyncio.to_thread(sm.rename_user_engine_instance, eid, "")

    return {"status": "reset", "deleted": deleted_count}
