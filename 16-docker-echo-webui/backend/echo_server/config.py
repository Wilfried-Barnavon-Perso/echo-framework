# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Runtime Configuration Store
author: Wilfried BARNAVON
version: 7.0.0.1
description: Configuration déclarative persistée via echo_host_store.HostConfig et payload public /api/config.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création de config.py (seed, neutralisation RAG natif OWUI, build_public_config).

from __future__ import annotations

import copy
from typing import Any

from echo_host_store import HostConfig, HostUsers

from echo_server import env
from echo_server.constants import USER_PERMISSIONS_DEFAULTS

__all__ = [
    "CONFIG_DEFAULTS",
    "seed_registered_defaults",
    "initialize_runtime_config",
    "get_runtime_config",
    "update_runtime_config",
    "build_public_config",
]

CONFIG_DEFAULTS: dict[str, Any] = {
    "ui.enable_signup": env.ENABLE_SIGNUP,
    "ui.default_user_role": "user",
    "ui.default_locale": "fr",
    "ui.enable_signup_password_confirmation": False,
    "auth.enable_api_keys": True,
    "auth.api_key.endpoint_restrictions": False,
    "auth.api_key.allowed_endpoints": "",
    "auth.mfa.enable": env.ENABLE_MFA,
    "auth.jwt_expiry": "7d",
    "models.base_models_cache": False,
    "rag.bypass_embedding_and_retrieval": True,
    "file.max_size": env.ECHO_MAX_FILE_UPLOAD_MB,
    "file.max_count": None,
    "audio.realtime.enabled": False,
    "user.permissions": copy.deepcopy(USER_PERMISSIONS_DEFAULTS),
    "interface.visibility": {},
    "webui.banners": [],
    "webui.prompt_suggestions": [],
}

_RUNTIME_CACHE: dict[str, Any] = copy.deepcopy(CONFIG_DEFAULTS)


async def seed_registered_defaults() -> dict[str, Any]:
    """Hydrate HostConfig avec les clés manquantes sans écraser la configuration existante."""
    existing = await HostConfig.get_all()
    missing: dict[str, Any] = {
        k: copy.deepcopy(v)
        for k, v in CONFIG_DEFAULTS.items()
        if k not in existing
    }
    if missing:
        await HostConfig.upsert(missing)
    merged = copy.deepcopy(CONFIG_DEFAULTS)
    merged.update(existing)
    _RUNTIME_CACHE.clear()
    _RUNTIME_CACHE.update(merged)
    return merged


async def initialize_runtime_config(app: Any) -> dict[str, Any]:
    """Charge la configuration runtime et neutralise les hooks RAG natifs hérités."""
    cfg = await seed_registered_defaults()
    state = app.state
    state.config = cfg
    state.ef = None
    state.rf = None
    state.EMBEDDING_FUNCTION = None
    state.RERANKING_FUNCTION = None
    if not hasattr(state, "MODELS"):
        state.MODELS = {}
    return cfg


async def get_runtime_config(key: str, default: Any = None) -> Any:
    """Lit une clé de configuration depuis HostConfig avec repli déclaratif."""
    fallback = CONFIG_DEFAULTS.get(key, default)
    val = await HostConfig.get(key, fallback)
    _RUNTIME_CACHE[key] = val
    return val


async def update_runtime_config(updates: dict[str, Any], app: Any = None) -> dict[str, Any]:
    """Met à jour de façon persistante un lot de clés dans HostConfig."""
    if not updates:
        return copy.deepcopy(_RUNTIME_CACHE)
    saved = await HostConfig.upsert(updates)
    _RUNTIME_CACHE.update(saved)
    if app is not None and hasattr(app, "state"):
        state_cfg = getattr(app.state, "config", None)
        if isinstance(state_cfg, dict):
            state_cfg.update(saved)
    return saved


async def build_public_config(app: Any, user: Any = None) -> dict[str, Any]:
    """Construit le payload JSON /api/config (public pré-auth et étendu si authentifié)."""
    has_users = await HostUsers.has_users()
    enable_signup = bool(await get_runtime_config("ui.enable_signup", env.ENABLE_SIGNUP))
    default_locale = str(await get_runtime_config("ui.default_locale", "fr") or "fr")
    enable_api_keys = bool(await get_runtime_config("auth.enable_api_keys", True))
    enable_mfa = bool(await get_runtime_config("auth.mfa.enable", env.ENABLE_MFA))
    trusted_header = bool(env.WEBUI_AUTH_TRUSTED_EMAIL_HEADER)

    oauth_providers = {
        name: name for name in env.OAUTH_PROVIDERS.keys()
    }
    payload: dict[str, Any] = {
        "status": True,
        "name": env.WEBUI_NAME,
        "version": env.UI_VERSION,
        "ui_version": env.UI_VERSION,
        "echo_version": env.ECHO_STACK_VERSION or env.UI_VERSION,
        "default_locale": default_locale,
        "onboarding": not has_users,
        "i18n": {"default_locale": default_locale, "supported": ["fr", "en", "es", "de", "it", "pt"]},
        "oauth": {"providers": oauth_providers},
        "features": {
            "auth": env.WEBUI_AUTH,
            "auth_trusted_header": trusted_header,
            "enable_signup": enable_signup,
            "enable_login_form": not trusted_header,
            "enable_api_keys": enable_api_keys,
            "enable_mfa": enable_mfa,
            "enable_signup_password_confirmation": bool(
                await get_runtime_config("ui.enable_signup_password_confirmation", False)
            ),
            "enable_version_update_check": env.ENABLE_VERSION_UPDATE_CHECK,
            "tether": False,
            "enable_comments": False,
            "enable_user_webhooks": False,
            "enable_image_generation": False,
            "enable_code_execution": False,
            "enable_channels": True,
            "enable_folders": True,
            "enable_automations": True,
            "enable_calendars": True,
        },
    }

    if user is not None:
        perms = await get_runtime_config("user.permissions", USER_PERMISSIONS_DEFAULTS)
        payload["permissions"] = perms
        payload["file"] = {
            "max_size": await get_runtime_config("file.max_size", env.ECHO_MAX_FILE_UPLOAD_MB),
            "max_count": await get_runtime_config("file.max_count", None),
        }
        payload["audio"] = {
            "realtime": {
                "enabled": bool(await get_runtime_config("audio.realtime.enabled", False))
            }
        }
        payload["ui"] = {
            "banners": await get_runtime_config("webui.banners", []),
            "prompt_suggestions": await get_runtime_config("webui.prompt_suggestions", []),
            "visibility": await get_runtime_config("interface.visibility", {}),
        }
        payload["default_models"] = await get_runtime_config("ui.default_models", None)
        if getattr(app.state, "echo_branding_version", None):
            payload["echo_branding_version"] = app.state.echo_branding_version

    return payload
