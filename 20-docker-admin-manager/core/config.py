# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
r"""
# ================================================================================
# MODULE : ECHO ADMIN MANAGER SERVER
# VERSION : 6.61.0.1
# ================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.0.1: Passage de MAX_ECHO_USERS à 49 (réservation 1 slot éphémère eval_tmp_*, Clause 4 <= 50).
# 6.56.1.1: Constantes SSOT AUTH_DATA_DIR, AUTH_DB_PATH, AUTH_AUDIT_DB_PATH et alignement de AUTH_SETTINGS_PATH.
# 6.54.1.1: Configuration SSOT rétention observabilité/audit et seuils disque.
# 6.48.1.2: Import et exposition avec repli de get_assets_mode depuis echo_assets.
# 6.48.1.1: Import echo_assets et exposition du helper vendor_asset_tags() (préfixe same-origin /vendor-assets) dans inject_i18n_context().

import hashlib
import os
import sys
import secrets
import uuid
from flask import Flask, has_request_context, request  # pyright: ignore[reportMissingImports]

# ==============================================================================
# SECTION 1 : GESTION DES DÉPENDANCES
# ==============================================================================
try:
    import docker
    import paramiko
    DOCKER_AVAILABLE = True
except ImportError:
    docker = None
    paramiko = None
    DOCKER_AVAILABLE = False

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    psutil = None
    HAS_PSUTIL = False

try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    httpx = None
    HAS_HTTPX = False

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    HAS_SCHEDULER = True
except ImportError:
    BackgroundScheduler = None
    HAS_SCHEDULER = False

ECHO_LIBS_DIR = "/app/echo_libs"
if not os.path.isdir(ECHO_LIBS_DIR):
    ECHO_LIBS_DIR = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "14-owui-libs")
    )
if ECHO_LIBS_DIR not in sys.path and os.path.isdir(ECHO_LIBS_DIR):
    sys.path.append(ECHO_LIBS_DIR)
try:
    from echo_telemetry import (
        OBSERVABILITY_PROFILES,
        resolve_observability_profile,
    )
except ImportError:
    OBSERVABILITY_PROFILES = {
        "economic": {"telemetry_days": 14, "audit_days": 30, "max_budget_mb": 500, "debug_log_hours": 24},
        "standard": {"telemetry_days": 30, "audit_days": 90, "max_budget_mb": 1024, "debug_log_hours": 24},
        "compliance": {"telemetry_days": 90, "audit_days": 180, "max_budget_mb": 2048, "debug_log_hours": 24},
    }

    def resolve_observability_profile(name: str | None) -> dict[str, int]:
        key = (name or "").strip().lower()
        return dict(OBSERVABILITY_PROFILES.get(key, OBSERVABILITY_PROFILES["economic"]))

try:
    from echo_constants import (
        COLLECTION_META_ARTIFACTS,
        COLLECTION_SESSION_RAG,
        ECHO_GC_GRACE_PERIOD_SEC,
        META_ARTIFACT_ALIGNMENT_PROFILE,
        META_ARTIFACT_DEFAULT_PREFIXES,
        META_ARTIFACT_LEARNING_HYPOTHESES,
        META_ARTIFACT_WRITING_STYLES,
        build_meta_artifact_point_id,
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
    ECHO_GC_GRACE_PERIOD_SEC = None
    COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
    COLLECTION_SESSION_RAG = "echo_session_rag"
    META_ARTIFACT_ALIGNMENT_PROFILE = "alignment_profile"
    META_ARTIFACT_LEARNING_HYPOTHESES = "learning_hypotheses"
    META_ARTIFACT_WRITING_STYLES = "writing_styles"
    META_ARTIFACT_DEFAULT_PREFIXES = {
        META_ARTIFACT_ALIGNMENT_PROFILE: "pref",
        META_ARTIFACT_LEARNING_HYPOTHESES: "learn",
        META_ARTIFACT_WRITING_STYLES: "style",
    }

    def build_meta_artifact_point_id(user_id: str, memory_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{user_id}_{memory_id}"))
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

    HAS_ECHO_LIBS = False

LANG_LABELS = {
    "fr": "Français",
    "en": "English",
    "es": "Español",
    "de": "Deutsch",
    "it": "Italiano",
    "pt": "Português",
}

# ==============================================================================
# SECTION 2 : CONFIGURATION & CHEMINS
# ==============================================================================
SECRETS_DIR = "/app/secrets"
HOST_ENV_FILE = "/app/secrets/.env"
LEGACY_HOST_ENV_FILE = "/app/host_env/.env"
HOST_ECHO_ROOT = "/opt/ECHO"


def parse_env_content(raw_text: str) -> dict[str, str]:
    """Parse un contenu .env en dictionnaire clé -> valeur dé-quotée."""
    parsed: dict[str, str] = {}
    for line in (raw_text or "").splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#") or "=" not in clean:
            continue
        key, val = clean.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def read_host_env_dict() -> dict[str, str]:
    """Lit dynamiquement le fichier .env maître depuis /app/secrets/.env (avec repli legacy)."""
    for candidate in (HOST_ENV_FILE, LEGACY_HOST_ENV_FILE):
        if os.path.isfile(candidate):
            try:
                with open(candidate, "r", encoding="utf-8", errors="ignore") as f_env:
                    return parse_env_content(f_env.read())
            except OSError:
                pass
    return {}


def _derive_flask_secret_key() -> str:
    """Dérive une clé de session Flask stable à travers les hot-reloads depuis les secrets d'instance."""
    env_map = read_host_env_dict()
    raw_seed = (
        env_map.get("ECHO_SSO_SECRET")
        or env_map.get("ECHO_BACKUP_ENCRYPTION_KEY")
        or os.environ.get("ECHO_SSO_SECRET", "").strip()
    )
    if raw_seed:
        return hashlib.sha256(b"echo-am-flask-session:" + raw_seed.encode("utf-8")).hexdigest()
    return secrets.token_hex(32)


app = Flask(__name__, static_folder='/app/static')
app.secret_key = _derive_flask_secret_key()
app.config['JSON_AS_ASCII'] = False
app.config['SESSION_COOKIE_NAME'] = 'echo_am_session'
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'


def get_portal_lang() -> str:
    """Résout la langue du portail Admin (cookie/Accept-Language ou défaut)."""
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

backup_scheduler = BackgroundScheduler() if HAS_SCHEDULER else None

# Traqueur d'État Global pour les tâches asynchrones (Sauvegarde, Pruning, Consolidation)
MAINTENANCE_STATE = {
    "is_running": False,
    "task_type": "",
    "status": "",
    "percent": 0,
    "start_time": None
}
SYSTEM_ADMIN_EMAIL = "admin@echo.local"
TARGET_CONTAINER = os.environ.get('TARGET_CONTAINER', 'echo-webui')
# Conteneurs auxiliaires montant les volumes persistants en écriture (:rw) lors des sauvegardes/restaurations
BACKUP_AUX_CONTAINERS = (
    'echo-qdrant',
    'echo-n8n-worker',
    'echo-mcp-broker',
    'echo-download-broker',
    'echo-coding-worker',
    'echo-user-manager',
)
# Conteneurs additionnels devant être stoppés/redémarrés lors d'une restauration complète (auth.db)
RESTORE_EXTRA_CONTAINERS = (
    'echo-auth-manager',
)
BACKUP_DIR = "/backups"
HOST_GATEWAY = "host.docker.internal"
SETTINGS_FILE = os.path.join(BACKUP_DIR, "settings.json")

OWUI_DATA_ROOT = "/app/backend/data"
ECHO_USERS_ROOT = os.path.join(OWUI_DATA_ROOT, "users") 
UPLOADS_DIR = os.path.join(OWUI_DATA_ROOT, "uploads")
TMP_UPLOADS_DIR = os.path.join(OWUI_DATA_ROOT, ".tmp_uploads")
WEBUI_DB_PATH = os.path.join(OWUI_DATA_ROOT, "webui.db")
RCLONE_CONF_DIR = os.path.join(BACKUP_DIR, "rclone")

RCLONE_CONF_PATH = os.path.join(RCLONE_CONF_DIR, "rclone.conf")
DOWNLOADS_DIR = "/app/downloads"
N8N_DATA_DIR = "/app/n8n-data"
N8N_DB_PATH = os.path.join(N8N_DATA_DIR, "database.sqlite")
MCP_CACHE_DIR = "/app/mcp_cache"

WEBUI_URL = "http://echo-webui:8080"
QDRANT_URL = "http://echo-qdrant:6333"
N8N_WORKER_URL = "http://echo-n8n-worker:5003"
BROWSER_WORKER_URL = os.environ.get("NAVIGATION_ENGINE_URL", "http://echo-browser-worker:5002").rstrip("/")

DIRS = {
    "uploads": UPLOADS_DIR,
    "tmp_uploads": TMP_UPLOADS_DIR,
    "echo_vault": ECHO_USERS_ROOT,
    "debug_logs": os.path.join(OWUI_DATA_ROOT, "debug_logs"),
    "rclone": RCLONE_CONF_DIR
}

DEFAULT_BACKUP_CONFIG = {
    "auto_backup": True, "auto_cleanup": True, "cleanup_mode": "count",
    "cleanup_value": 5, "backup_time": "03:00", "interval_days": 1,
    "ext_mode": "local", "ext_cleanup_mode": "count", "ext_cleanup_value": 5,
    "sftp_host": "", "sftp_port": "22", "sftp_user": "", "sftp_pass": "", "sftp_path": "/backups/echo",
    "rclone_remote": ""
}

DEFAULT_MAINT_CONFIG = {
    "cleanup_hour": "03:00", "last_run": "Never",
    "retention": {},
    "memory_ttl": { "lvl1": 30, "lvl2": 60, "lvl3": 180, "lvl4": 365, "lvl5": 540 },
    "consolidation": {
        "enabled": True,
        "trigger_threshold": 10,   # Nb de points lvl1 par user déclenchant la consolidation
        "min_cluster_size": 3,     # Nb minimum de points similaires pour fusionner
        "similarity_threshold": 0.75  # Score cosinus minimal pour appartenir à un cluster
    },
    "purge_orphaned_chats": True,
    "purge_dead_branches": True,
    "purge_orphaned_users": True,
    "exempt_styles_ttl": True,
    "observability": {"profile": "economic"},
}


def normalize_observability_profile_name(raw: str | None) -> str:
    """Normalise le nom de profil d'observabilité vers une clé SSOT valide."""
    key = str(raw or "").strip().lower()
    return key if key in OBSERVABILITY_PROFILES else "economic"

AUTH_DATA_DIR = "/app/auth-data"
AUTH_DB_PATH = os.path.join(AUTH_DATA_DIR, "auth.db")
AUTH_AUDIT_DB_PATH = os.path.join(AUTH_DATA_DIR, "auth_audit.db")
AUTH_SETTINGS_PATH = os.path.join(AUTH_DATA_DIR, "auth-settings.json")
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
    "unenrolled_lockout_min": 10
}

# Plafond technique par défaut : 49 comptes réguliers + 1 slot réservé pour eval_tmp_*
# (conformité Open WebUI License Clause 4 : total absolu strictement <= 50 utilisateurs)
MAX_ECHO_USERS = 49

MAINT_HISTORY_FILE = os.path.join(OWUI_DATA_ROOT, "maintenance_history.json")
