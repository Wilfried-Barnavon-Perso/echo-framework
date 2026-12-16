# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO USER MANAGER - CORE CONFIG
VERSION : 6.48.1.2
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.48.1.2: Import et exposition avec repli de get_assets_mode depuis echo_assets.
# 6.48.1.1: Import echo_assets et exposition du helper vendor_asset_tags() (préfixe same-origin /vendor-assets) dans inject_i18n_context().
# 6.37.0.1: Internationalisation du portail Utilisateur (echo_i18n, fallback local 14-owui-libs, get_portal_lang et context_processor).
# 6.21.11.1: Ajout de AUTH_MANAGER_INTERNAL_URL pour la délégation interne de vérification TOTP vers echo-auth-manager.
# 6.5.3.1: Alignement de OWUI_INTERNAL_URL sur http://echo-webui:8080.

import os
import secrets
import sys
from flask import Flask, has_request_context, request  # pyright: ignore[reportMissingImports]

try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    httpx = None
    HAS_HTTPX = False

ECHO_LIBS_DIR = "/app/echo_libs"
if not os.path.isdir(ECHO_LIBS_DIR):
    ECHO_LIBS_DIR = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "14-owui-libs")
    )
if ECHO_LIBS_DIR not in sys.path and os.path.isdir(ECHO_LIBS_DIR):
    sys.path.append(ECHO_LIBS_DIR)

try:
    from echo_constants import (
        COLLECTION_META_ARTIFACTS,
        COLLECTION_SESSION_RAG,
        ECHO_SYNC_EXCLUDE_LIST,
    )
    from echo_i18n import (
        BCP47_BY_LANG,
        ECHO_LOCALE_COOKIE_NAME,
        SUPPORTED_LANGS,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        t as echo_t,
    )
    from echo_paths import sanitize_echo_id
    from echo_assets import (
        ECHO_ASSETS_PORTAL_PREFIX,
        get_assets_mode,
        get_local_file_path,
        guess_media_type,
        render_asset_tags,
        resolve_allowed_relpath,
    )
    HAS_ECHO_LIBS = True
except ImportError:
    COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
    COLLECTION_SESSION_RAG = "echo_session_rag"
    ECHO_SYNC_EXCLUDE_LIST = [
        ".venv",
        "node_modules",
        "__pycache__",
        ".git",
        ".pytest_cache",
        "venv",
    ]
    BCP47_BY_LANG = {
        "fr": "fr-FR",
        "en": "en-US",
        "es": "es-ES",
        "de": "de-DE",
        "it": "it-IT",
        "pt": "pt-PT",
    }
    ECHO_LOCALE_COOKIE_NAME = "echo_locale"
    SUPPORTED_LANGS = ("fr", "en", "es", "de", "it", "pt")

    def get_default_locale() -> str:
        return os.getenv("ECHO_DEFAULT_LOCALE", "en-US").strip() or "en-US"

    def normalize_lang(raw=None, default: str = "en") -> str:
        return default

    def resolve_request_lang(_headers=None, _cookies=None) -> str:
        return "en"

    def echo_t(key: str, _lang=None, **_kwargs) -> str:
        return str(key)

    HAS_ECHO_LIBS = False

    ECHO_ASSETS_PORTAL_PREFIX = "/vendor-assets"
    render_asset_tags = None

    def get_assets_mode(_mode=None):
        return "local_first"

    def resolve_allowed_relpath(_p):
        return None

    def get_local_file_path(_p):
        return None

    def guess_media_type(_p):
        return "application/octet-stream"

    def sanitize_echo_id(raw_id: str, fallback: str = "default", default=None) -> str:
        eff = default if default is not None else fallback
        cleaned = "".join(x for x in str(raw_id or "") if x.isalnum() or x in "-_")
        return cleaned if cleaned else eff

LANG_LABELS = {
    "fr": "Français",
    "en": "English",
    "es": "Español",
    "de": "Deutsch",
    "it": "Italiano",
    "pt": "Português",
}

app = Flask(__name__, static_folder="/app/static")
app.secret_key = secrets.token_hex(32)
app.config["JSON_AS_ASCII"] = False
app.config["SESSION_COOKIE_NAME"] = "echo_um_session"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def get_portal_lang() -> str:
    """Résout la langue du portail Utilisateur (requête Flask ou défaut)."""
    if has_request_context():
        return resolve_request_lang(request.headers, request.cookies)
    return normalize_lang(get_default_locale())


def get_cookie_domain() -> str:
    """Calcule un domaine de cookie SSO sûr pour les sous-domaines ECHO."""
    d = (os.environ.get("ECHO_DOMAIN", "") or "").strip()
    return f".{d}" if (d and d != "localhost" and "." in d) else ""


def vendor_asset_tags(*keys: str) -> str:
    """Retourne les balises HTML same-origin (CSS/JS) pour les assets demandés."""
    if render_asset_tags is None:
        return ""
    css_html, js_html = render_asset_tags(keys, local_prefix=ECHO_ASSETS_PORTAL_PREFIX)
    return "\n".join(filter(None, (css_html, js_html)))


@app.context_processor
def inject_i18n_context():
    lang = get_portal_lang()
    return {
        "lang": lang,
        "bcp47": BCP47_BY_LANG.get(lang, "en-US"),
        "t": lambda key, **kw: echo_t(key, lang, **kw),
        "supported_langs": SUPPORTED_LANGS,
        "lang_labels": LANG_LABELS,
        "echo_cookie_domain": get_cookie_domain(),
        "echo_locale_cookie": ECHO_LOCALE_COOKIE_NAME,
        "vendor_asset_tags": vendor_asset_tags,
    }

ECHO_DOMAIN = os.environ.get("ECHO_DOMAIN", "localhost")
SYSTEM_ADMIN_EMAIL = "admin@echo.local"

OWUI_DATA_ROOT = "/app/backend/data"
ECHO_USERS_ROOT = os.path.join(OWUI_DATA_ROOT, "users")
WEBUI_DB_PATH = os.path.join(OWUI_DATA_ROOT, "webui.db")

AUTH_DATA_DIR = "/app/auth-data"
AUTH_DB_PATH = os.path.join(AUTH_DATA_DIR, "auth.db")
AUTH_SETTINGS_PATH = os.path.join(AUTH_DATA_DIR, "auth-settings.json")

WEBUI_INTERNAL_URL = "http://echo-webui:8080"
AUTH_MANAGER_INTERNAL_URL = os.environ.get(
    "AUTH_MANAGER_INTERNAL_URL", "http://echo-auth-manager:8000"
).rstrip("/")
QDRANT_URL = "http://echo-qdrant:6333"

DEFAULT_AUTH_SETTINGS = {
    "pwd_min_length": 12,
    "pwd_require_upper": True,
    "pwd_require_lower": True,
    "pwd_require_digit": True,
    "pwd_require_special": True,
    "temp_pass_hours": 24,
    "totp_tolerance": 1,
    "untrusted_session_timeout": 24,
    "session_timeout": 2160,
    "login_retry_delay_sec": 5,
    "unenrolled_max_attempts": 5,
    "unenrolled_lockout_min": 10,
}
