# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Server Environment Configuration
author: Wilfried BARNAVON
version: 7.0.0.1
description: Résolution centralisée des variables d'environnement du serveur ASGI echo_server (Étage 0).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du module env.py (UI_VERSION, SSO, ECHO_MAX_USERS=0, OTel, cookies, chemins).

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any

from echo_server.constants import AUTH, LIMITS

__all__ = [
    "resolve_ui_version",
    "UI_VERSION",
    "ECHO_STACK_VERSION",
    "DEPLOYMENT_ID",
    "ENV",
    "DATA_DIR",
    "CACHE_DIR",
    "STATIC_DIR",
    "FRONTEND_BUILD_DIR",
    "WEBUI_NAME",
    "WEBUI_AUTH",
    "WEBUI_SECRET_KEY",
    "WEBUI_AUTH_TRUSTED_EMAIL_HEADER",
    "WEBUI_AUTH_TRUSTED_NAME_HEADER",
    "WEBUI_AUTH_TRUSTED_GENDER_HEADER",
    "ECHO_SSO_SECRET",
    "ECHO_MAX_USERS",
    "ENABLE_MFA",
    "ENABLE_OTEL",
    "OTEL_SERVICE_NAME",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_INSECURE",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "CORS_ALLOW_ORIGIN",
    "WEBUI_SESSION_COOKIE_SECURE",
    "WEBUI_SESSION_COOKIE_SAME_SITE",
    "WEBUI_AUTH_COOKIE_SECURE",
    "WEBUI_AUTH_COOKIE_SAME_SITE",
    "ENABLE_COMPRESSION_MIDDLEWARE",
    "ENABLE_AUDIT_LOGS_FILE",
    "AUDIT_LOG_LEVEL",
    "THREAD_POOL_SIZE",
    "MALLOC_RELEASE_THRESHOLD",
    "MALLOC_TRIM_INTERVAL",
    "ECHO_EMBEDDING_WS_URL",
    "OAUTH_PROVIDERS",
    "CUSTOM_API_KEY_HEADER",
    "ENABLE_PUBLIC_ACTIVE_USERS_COUNT",
    "ENABLE_SIGNUP",
    "ENABLE_VERSION_UPDATE_CHECK",
    "ENABLE_FORWARD_USER_INFO_HEADERS",
    "ECHO_MAX_FILE_UPLOAD_MB",
    "is_sso_secret_enforced",
]

_PACKAGE_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _PACKAGE_DIR.parent
_WEBUI_ROOT = _BACKEND_DIR.parent
_EPHEMERAL_SECRET = secrets.token_urlsafe(32)


def _env_bool(name: str, fallback: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return fallback
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, fallback: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return fallback
    try:
        return int(raw.strip())
    except ValueError:
        return fallback


def resolve_ui_version() -> str:
    """Lit la version UI canonique depuis 16-docker-echo-webui/UI_VERSION."""
    candidates = (
        _WEBUI_ROOT / "UI_VERSION",
        Path("/app/UI_VERSION"),
    )
    for path in candidates:
        try:
            if path.is_file():
                val = path.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            continue
    return os.getenv("UI_VERSION", "7.0.0.1").strip() or "7.0.0.1"


UI_VERSION: str = resolve_ui_version()
ECHO_STACK_VERSION: str = os.getenv("ECHO_STACK_VERSION", "").strip()
DEPLOYMENT_ID: str = os.getenv("DEPLOYMENT_ID", "").strip()
ENV: str = os.getenv("ENV", "prod").strip().lower()

DATA_DIR: Path = Path(os.getenv("DATA_DIR", str(_BACKEND_DIR / "data")))
CACHE_DIR: Path = Path(os.getenv("CACHE_DIR", str(DATA_DIR / "cache")))
STATIC_DIR: Path = Path(os.getenv("STATIC_DIR", str(_PACKAGE_DIR / "static")))
FRONTEND_BUILD_DIR: Path = Path(
    os.getenv("FRONTEND_BUILD_DIR", str(_WEBUI_ROOT / "build"))
)

WEBUI_NAME: str = os.getenv("WEBUI_NAME", "ECHO").strip() or "ECHO"
WEBUI_AUTH: bool = _env_bool("WEBUI_AUTH", True)
WEBUI_SECRET_KEY: str = os.getenv("WEBUI_SECRET_KEY", "").strip() or (
    _EPHEMERAL_SECRET if ENV != "prod" else ""
)

WEBUI_AUTH_TRUSTED_EMAIL_HEADER: str = os.getenv(
    "WEBUI_AUTH_TRUSTED_EMAIL_HEADER", ""
).strip()
WEBUI_AUTH_TRUSTED_NAME_HEADER: str = os.getenv(
    "WEBUI_AUTH_TRUSTED_NAME_HEADER", AUTH.sso_name_header_default
).strip()
WEBUI_AUTH_TRUSTED_GENDER_HEADER: str = os.getenv(
    "WEBUI_AUTH_TRUSTED_GENDER_HEADER", AUTH.sso_gender_header_default
).strip()
ECHO_SSO_SECRET: str = os.getenv("ECHO_SSO_SECRET", "").strip()
ECHO_MAX_USERS: int = _env_int("ECHO_MAX_USERS", 0)

ENABLE_MFA: bool = _env_bool("ENABLE_MFA", False)
ENABLE_SIGNUP: bool = _env_bool("ENABLE_SIGNUP", True)
ENABLE_PUBLIC_ACTIVE_USERS_COUNT: bool = _env_bool("ENABLE_PUBLIC_ACTIVE_USERS_COUNT", False)
ENABLE_VERSION_UPDATE_CHECK: bool = _env_bool("ENABLE_VERSION_UPDATE_CHECK", False)
ENABLE_FORWARD_USER_INFO_HEADERS: bool = _env_bool("ENABLE_FORWARD_USER_INFO_HEADERS", False)

OTEL_EXPORTER_OTLP_ENDPOINT: str = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
ENABLE_OTEL: bool = _env_bool("ENABLE_OTEL", bool(OTEL_EXPORTER_OTLP_ENDPOINT))
OTEL_SERVICE_NAME: str = os.getenv("OTEL_SERVICE_NAME", "echo-webui").strip() or "echo-webui"
OTEL_EXPORTER_OTLP_INSECURE: bool = _env_bool("OTEL_EXPORTER_OTLP_INSECURE", False)
OTEL_EXPORTER_OTLP_HEADERS: str = os.getenv("OTEL_EXPORTER_OTLP_HEADERS", "").strip()

_raw_cors = os.getenv("CORS_ALLOW_ORIGIN", "*").strip()
CORS_ALLOW_ORIGIN: list[str] = [o.strip() for o in _raw_cors.split(";") if o.strip()] or ["*"]

_domain_present = bool(os.getenv("ECHO_DOMAIN", "").strip())
WEBUI_SESSION_COOKIE_SECURE: bool = _env_bool("WEBUI_SESSION_COOKIE_SECURE", _domain_present)
WEBUI_SESSION_COOKIE_SAME_SITE: str = os.getenv("WEBUI_SESSION_COOKIE_SAME_SITE", "lax").strip() or "lax"
WEBUI_AUTH_COOKIE_SECURE: bool = _env_bool("WEBUI_AUTH_COOKIE_SECURE", _domain_present)
WEBUI_AUTH_COOKIE_SAME_SITE: str = os.getenv("WEBUI_AUTH_COOKIE_SAME_SITE", "lax").strip() or "lax"

ENABLE_COMPRESSION_MIDDLEWARE: bool = _env_bool("ENABLE_COMPRESSION_MIDDLEWARE", True)
ENABLE_AUDIT_LOGS_FILE: bool = _env_bool("ENABLE_AUDIT_LOGS_FILE", False)
AUDIT_LOG_LEVEL: str = (
    os.getenv("AUDIT_LOG_LEVEL", "NONE").strip().upper()
    if ENABLE_AUDIT_LOGS_FILE
    else "NONE"
)

THREAD_POOL_SIZE: int = _env_int("THREAD_POOL_SIZE", 0)
MALLOC_RELEASE_THRESHOLD: int = _env_int("MALLOC_RELEASE_THRESHOLD", 0)
MALLOC_TRIM_INTERVAL: int = _env_int("MALLOC_TRIM_INTERVAL", 0)

ECHO_EMBEDDING_WS_URL: str = os.getenv(
    "ECHO_EMBEDDING_WS_URL", "ws://echo-embedding:7997/ws/edge-embed"
).strip()

CUSTOM_API_KEY_HEADER: str = os.getenv("CUSTOM_API_KEY_HEADER", "x-api-key").strip().lower()
ECHO_MAX_FILE_UPLOAD_MB: int = _env_int("ECHO_MAX_FILE_UPLOAD_MB", LIMITS.upload_max_mb)


def _load_oauth_providers() -> dict[str, Any]:
    raw = os.getenv("OAUTH_PROVIDERS", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


OAUTH_PROVIDERS: dict[str, Any] = _load_oauth_providers()


def is_sso_secret_enforced() -> bool:
    """Indique si la vérification HMAC X-Echo-Sso-Secret est active."""
    sso_secret = os.getenv("ECHO_SSO_SECRET", ECHO_SSO_SECRET).strip()
    trusted_hdr = os.getenv(
        "WEBUI_AUTH_TRUSTED_EMAIL_HEADER", WEBUI_AUTH_TRUSTED_EMAIL_HEADER
    ).strip()
    return bool(sso_secret and trusted_hdr)
