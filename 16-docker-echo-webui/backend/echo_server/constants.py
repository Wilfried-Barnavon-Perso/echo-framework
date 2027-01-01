# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Server Constants (SSOT Niveau 2)
author: Wilfried BARNAVON
version: 7.0.0.2
description: Constantes immuables partagées par le serveur souverain echo_server (Étage 0).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-16 — Ajout de LockedRoutes.channel_clone_disabled_i18n_key (SSOT clone canal).
# 7.0.0.1: Lot V7-09 — Création des structures immuables AUTH, LIMITS, LOCKED_403_ROUTES et ERROR_MESSAGES.

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "AuthConstants",
    "ServerLimits",
    "LockedRoutes",
    "ErrorMessages",
    "AUTH",
    "LIMITS",
    "LOCKED_403_ROUTES",
    "ERROR_MESSAGES",
    "SECURITY_HEADERS",
    "STATIC_MIME_TYPES",
    "PROFILE_IMAGE_ALLOWED_MIME_TYPES",
    "USER_PERMISSIONS_DEFAULTS",
    "VERIFIED_USER_ROLES",
]


@dataclass(frozen=True)
class AuthConstants:
    jwt_algorithm: str = "HS256"
    allowed_token_types: frozenset[str] = frozenset(
        {"session", "automation", "subagent", "delegated_chat"}
    )
    api_key_prefix: str = "sk-"
    cookie_name: str = "token"
    session_cookie_name: str = "owui-session"
    revoked_jti_max_entries: int = 10_000
    pkce_request_ttl_sec: int = 600
    pkce_session_ttl_sec: int = 86_400 * 30
    session_jwt_ttl_sec: int = 86_400 * 7
    mfa_totp_valid_window: int = 1
    mfa_recovery_code_count: int = 10
    mfa_challenge_ttl_sec: int = 300
    sso_user_header_default: str = "X-Webui-User"
    sso_name_header_default: str = "X-Webui-Name"
    sso_gender_header_default: str = "X-Webui-Gender"
    sso_secret_header: str = "X-Echo-Sso-Secret"


@dataclass(frozen=True)
class ServerLimits:
    upload_max_mb: int = 4096
    rate_limit_window_sec: int = 60
    rate_limit_auth_max: int = 30
    rate_limit_api_max: int = 300
    max_profile_image_bytes: int = 5 * 1024 * 1024


@dataclass(frozen=True)
class LockedRoutes:
    auth_sso_i18n_key: str = "echo.be.owui.auth_managed_by_sso"
    functions_readonly_i18n_key: str = "echo.be.owui.functions_readonly"
    function_history_i18n_key: str = "echo.be.owui.function_history_disabled"
    channel_clone_disabled_i18n_key: str = "echo.be.owui.channel_clone_disabled"


class ErrorMessages:
    """Messages d'erreur HTTP standardisés compatibles avec les routeurs ECHO."""

    EMPTY_CONTENT: Final[str] = "The content provided is empty. Please ensure that there is text or data present before proceeding."
    INVALID_TOKEN: Final[str] = "Your session has expired or the token is invalid. Please sign in again."
    UNAUTHORIZED: Final[str] = "401: Unauthorized"
    ACCESS_PROHIBITED: Final[str] = "You do not have permission to access this resource."
    INVALID_CRED: Final[str] = "The email or password provided is incorrect."
    EMAIL_TAKEN: Final[str] = "Uh-oh! This email is already registered."
    USER_NOT_FOUND: Final[str] = "We could not find what you're looking for."
    ACTION_PROHIBITED: Final[str] = "Action prohibited."
    SIGNUP_DISABLED: Final[str] = "Signup is currently disabled."
    MFA_REQUIRED: Final[str] = "Multi-factor authentication required."
    MFA_INVALID: Final[str] = "Invalid authentication code."
    RATE_LIMITED: Final[str] = "Too many requests. Please try again later."

    @staticmethod
    def DEFAULT(err: str = "") -> str:
        return f"Something went wrong :/\n{err}" if err else "Something went wrong :/"


AUTH: Final[AuthConstants] = AuthConstants()
LIMITS: Final[ServerLimits] = ServerLimits()
LOCKED_403_ROUTES: Final[LockedRoutes] = LockedRoutes()
ERROR_MESSAGES: Final[ErrorMessages] = ErrorMessages()

VERIFIED_USER_ROLES: Final[frozenset[str]] = frozenset({"user", "admin"})

SECURITY_HEADERS: Final[dict[str, str]] = {
    "X-Content-Type-Options": "nosniff",
    "X-Download-Options": "noopen",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
}

STATIC_MIME_TYPES: Final[dict[str, str]] = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".wasm": "application/wasm",
    ".webp": "image/webp",
}

PROFILE_IMAGE_ALLOWED_MIME_TYPES: Final[frozenset[str]] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml"}
)

USER_PERMISSIONS_DEFAULTS: Final[dict[str, dict[str, bool]]] = {
    "workspace": {
        "models": False,
        "knowledge": False,
        "prompts": False,
        "tools": False,
        "models_import": False,
        "models_export": False,
        "prompts_import": False,
        "prompts_export": False,
        "tools_import": False,
        "tools_export": False,
    },
    "sharing": {
        "models": False,
        "public_models": False,
        "knowledge": False,
        "public_knowledge": False,
        "prompts": False,
        "public_prompts": False,
        "tools": False,
        "public_tools": False,
        "notes": False,
        "public_notes": False,
        "chats": True,
        "folders": False,
    },
    "chat": {
        "controls": True,
        "valves": True,
        "system_prompt": True,
        "params": True,
        "file_upload": True,
        "delete": True,
        "delete_message": True,
        "continue_response": True,
        "regenerate_response": True,
        "rate_response": True,
        "edit": True,
        "share": True,
        "export": True,
        "stt": True,
        "tts": True,
        "call": True,
        "multiple_models": True,
        "temporary": True,
        "temporary_enforced": False,
    },
    "features": {
        "api_keys": False,
        "notes": False,
        "channels": True,
        "folders": True,
        "direct_tool_servers": False,
        "web_search": False,
        "image_generation": False,
        "code_interpreter": False,
        "memories": False,
    },
}
