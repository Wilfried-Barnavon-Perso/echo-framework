# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO AUTH MANAGER
VERSION : 7.0.0.1
AUTEUR : Wilfried BARNAVON & ECHO Team
DATE MAJ : 2026-12-22
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: MAX_ECHO_USERS configurable via ECHO_MAX_USERS (défaut 0 = illimité, V7) et court-circuit _is_within_user_cap.
# 6.61.0.1: Passage de MAX_ECHO_USERS à 49 (réservation 1 slot éphémère eval_tmp_*, Clause 4 <= 50).
# 6.54.1.1: Middleware W3C traceparent et journalisation d'audit immuable des événements SSO/authentification.
# 6.48.1.2: Support GET/HEAD sur /vendor-assets/{asset_path:path} et blocage strict HTTP 404 sans redirection CDN en mode local_only.
# 6.48.1.1: Route same-origin GET /vendor-assets/{asset_path:path} et injection vendor_inter_font_css (Inter WOFF2 local avec repli Google Fonts).
import asyncio
from contextlib import contextmanager
import hashlib
import hmac
import logging
import os
import sqlite3
import sys
import httpx
import pyotp
import base64
import secrets
import qrcode
import io
import json
import time
from urllib.parse import quote, urlparse
from fastapi import FastAPI, Request, Form, HTTPException, status, Response, Cookie
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from passlib.hash import argon2
from pydantic import BaseModel
from typing import Optional

ECHO_LIBS_DIR = "/app/echo_libs"
if not os.path.isdir(ECHO_LIBS_DIR):
    ECHO_LIBS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "14-owui-libs"))
if ECHO_LIBS_DIR not in sys.path and os.path.isdir(ECHO_LIBS_DIR):
    sys.path.insert(0, ECHO_LIBS_DIR)

from echo_crypto import decrypt_totp_secret, encrypt_totp_secret  # type: ignore
from echo_i18n import (  # type: ignore
    BCP47_BY_LANG,
    ECHO_LOCALE_COOKIE_NAME,
    SUPPORTED_LANGS,
    resolve_request_lang,
    t as echo_t,
)
from echo_assets import (  # type: ignore
    ECHO_ASSETS_PORTAL_PREFIX,
    get_assets_mode,
    get_local_file_path,
    guess_media_type,
    render_inter_font_css,
    resolve_allowed_relpath,
)

try:
    from echo_telemetry import configure_echo_logging, EchoTraceASGIMiddleware  # type: ignore
except ImportError:
    configure_echo_logging = None
    EchoTraceASGIMiddleware = None

try:
    from echo_audit import record_audit_event  # type: ignore
except ImportError:
    record_audit_event = None

if configure_echo_logging is not None:
    configure_echo_logging("echo-auth-manager")

t = echo_t

LANG_LABELS = {
    "fr": "Français",
    "en": "English",
    "es": "Español",
    "de": "Deutsch",
    "it": "Italiano",
    "pt": "Português",
}

# ==============================================================================
# CONFIGURATION
# ==============================================================================
DB_PATH = os.environ.get("AUTH_DB_PATH", "/data/auth.db")
ECHO_SSO_SECRET = os.environ.get("ECHO_SSO_SECRET", "").strip()
# Plafond optionnel de comptes utilisateurs (0 ou < 0 = illimité, défaut V7)
MAX_ECHO_USERS = int(os.environ.get("ECHO_MAX_USERS", "0"))
SECRET_KEY = os.environ.get("AUTH_SECRET_KEY", secrets.token_hex(32))
# Récupération du domaine parent pour le cookie SSO (ex: votre-domaine.public)
ECHO_DOMAIN = os.environ.get("ECHO_DOMAIN", "localhost")
SETTINGS_PATH = os.environ.get("AUTH_SETTINGS_PATH", "/app/auth-data/auth-settings.json")

UNTRUSTED_VALID_HOURS = (1, 2, 4, 8, 12, 24)
TRUSTED_VALID_HOURS = (168, 720, 2160, 4380, 8760, 0)
COOKIE_ETERNAL_MAX_AGE = 315360000  # 10 ans (persistance navigateur pour session éternelle de confiance)

LOGIN_RETRY_DELAY_VALID_SEC = (0, 5, 10, 20)
UNENROLLED_LOCKOUT_VALID_MIN = (-1, 1, 3, 10, 60, 180, 1440)
_ip_last_attempt: dict[str, int] = {}

_settings_cache = {}
_settings_cache_time = 0
_settings_mtime = 0

def get_auth_settings():
    global _settings_cache, _settings_cache_time, _settings_mtime
    if not os.path.exists(SETTINGS_PATH): 
        return {}
    try:
        current_mtime = os.path.getmtime(SETTINGS_PATH)
    except OSError:
        current_mtime = 0
    if _settings_cache and current_mtime == _settings_mtime and (time.time() - _settings_cache_time < 60):
        return _settings_cache
        
    try:
        with open(SETTINGS_PATH, 'r', encoding='utf-8') as f: 
            _settings_cache = json.load(f)
            _settings_cache_time = time.time()
            _settings_mtime = current_mtime
            return _settings_cache
    except Exception: 
        return {}

app = FastAPI(title="ECHO Auth Server", description="SSO & MFA IdP for ECHO Framework")
if EchoTraceASGIMiddleware is not None:
    app.add_middleware(EchoTraceASGIMiddleware)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

_vendor_assets_log = logging.getLogger(__name__)


def _emit_auth_audit(action: str, *, email: Optional[str] = None, outcome: str = "ok", meta: Optional[dict] = None) -> None:
    if record_audit_event is None:
        return
    actor_id = f"u:{hashlib.sha256(email.strip().lower().encode('utf-8')).hexdigest()[:16]}" if email else "anonymous"
    try:
        record_audit_event(
            event_type=action,
            service="echo-auth-manager",
            actor_id=actor_id,
            resource="sso_session",
            action=action,
            outcome=outcome,
            meta=meta,
            db_path=os.path.join(os.path.dirname(DB_PATH) or "/app/auth-data", "auth_audit.db"),
        )
    except Exception:
        pass


@app.api_route("/vendor-assets/{asset_path:path}", methods=["GET", "HEAD"])
async def serve_vendor_asset(asset_path: str):
    spec = resolve_allowed_relpath(asset_path)
    if spec is None:
        raise HTTPException(status_code=404, detail="Asset not found")
    local_file = get_local_file_path(spec.relpath)
    if local_file is None:
        if get_assets_mode() == "local_only":
            _vendor_assets_log.warning(
                "[ECHO-ASSETS] Asset local absent sur auth-manager en mode local_only: '%s'",
                spec.relpath,
            )
            raise HTTPException(
                status_code=404,
                detail="Asset not available locally",
                headers={"Cache-Control": "no-store"},
            )
        _vendor_assets_log.warning(
            "[ECHO-ASSETS] Fallback 302 CDN sur auth-manager pour '%s' -> %s",
            spec.relpath,
            spec.cdn_url,
        )
        return RedirectResponse(
            url=spec.cdn_url,
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )
    return FileResponse(
        path=str(local_file),
        media_type=guess_media_type(spec.relpath),
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )

# Les sessions sont gérées dans SQLite (table sessions) pour permettre à l'admin-manager
# de lister, révoquer ou tracer les connexions actives (cookies).

# ==============================================================================
# DATABASE LOGIC
# ==============================================================================
def normalize_gender(value: Optional[str]) -> str:
    """Normalise un code genre vers 'M', 'F' ou 'X' (défaut 'X')."""
    val = (value or "").strip().upper()
    return val if val in ("M", "F", "X") else "X"


@contextmanager
def _open_auth_db(readonly: bool = False, timeout: float = 10.0):
    """Ouvre auth.db avec PRAGMAs WAL/busy_timeout et fermeture garantie."""
    if readonly:
        uri_path = os.path.abspath(DB_PATH).replace("\\", "/")
        conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(DB_PATH, timeout=timeout)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)};")
        if not readonly:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        yield conn
        if not readonly:
            conn.commit()
    except Exception:
        if not readonly:
            conn.rollback()
        raise
    finally:
        conn.close()


def _is_within_user_cap(email: str) -> bool:
    """Vérifie que l'email appartient aux MAX_ECHO_USERS premiers comptes."""
    if MAX_ECHO_USERS <= 0:
        return True
    clean_email = (email or "").strip()
    if not clean_email:
        return False
    try:
        with _open_auth_db(readonly=True) as conn:
            row = conn.execute(
                "SELECT 1 FROM (SELECT email FROM users "
                "ORDER BY rowid ASC LIMIT ?) WHERE lower(email) = lower(?)",
                (MAX_ECHO_USERS, clean_email),
            ).fetchone()
            return row is not None
    except Exception:
        return False


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with _open_auth_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                email TEXT PRIMARY KEY,
                name TEXT,
                gender TEXT DEFAULT 'X',
                pass_hash TEXT,
                totp_secret TEXT,
                security_question TEXT,
                security_answer_hash TEXT,
                must_enroll INTEGER DEFAULT 1,
                temp_pass_expires INTEGER DEFAULT 0,
                last_enrollment INTEGER DEFAULT 0,
                failed_attempts INTEGER DEFAULT 0,
                last_attempt_at INTEGER DEFAULT 0,
                locked_until INTEGER DEFAULT 0
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                email TEXT,
                created_at INTEGER,
                is_trusted INTEGER DEFAULT 0,
                expires_at INTEGER
            )
        """)
        for col_name, col_type in [
            ("gender", "TEXT DEFAULT 'X'"),
            ("temp_pass_expires", "INTEGER DEFAULT 0"),
            ("last_enrollment", "INTEGER DEFAULT 0"),
            ("failed_attempts", "INTEGER DEFAULT 0"),
            ("last_attempt_at", "INTEGER DEFAULT 0"),
            ("locked_until", "INTEGER DEFAULT 0")
        ]:
            try:
                cursor.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_type}")
            except sqlite3.OperationalError:
                pass
        
        # Migrations pour sessions
        for col_name, col_type in [("ip_address", "TEXT"), ("os", "TEXT"), ("browser", "TEXT"), ("device", "TEXT"), ("is_trusted", "INTEGER DEFAULT 0"), ("expires_at", "INTEGER")]:
            try:
                cursor.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_type}")
            except sqlite3.OperationalError:
                pass

        for old_q, new_q in (
            ("Quel est le nom de votre premier animal de compagnie ?", "sec_q_pet"),
            ("Dans quelle ville êtes-vous né(e) ?", "sec_q_birth_city"),
            ("Quel est le nom de jeune fille de votre mère ?", "sec_q_mother_maiden"),
            ("Quel était le modèle de votre première voiture ?", "sec_q_first_car"),
        ):
            cursor.execute(
                "UPDATE users SET security_question = ? WHERE security_question = ?",
                (new_q, old_q),
            )

        conn.commit()

init_db()

def get_user(email: str):
    with _open_auth_db(readonly=True) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE email = ?", (email,))
        return cursor.fetchone()

def update_user_enrollment(
    email: str,
    pass_hash: str,
    totp_secret: str,
    security_question: str,
    security_answer_hash: str,
    name: str = None,
    gender: str = "X",
):
    with _open_auth_db() as conn:
        cursor = conn.cursor()
        current_time = int(time.time())
        clean_name = (name or "").strip()
        clean_gender = normalize_gender(gender)
        stored_totp = encrypt_totp_secret(totp_secret, email) if totp_secret else totp_secret
        cursor.execute("""
            UPDATE users 
            SET pass_hash = ?, totp_secret = ?, security_question = ?, security_answer_hash = ?, must_enroll = 0, last_enrollment = ?, name = COALESCE(NULLIF(?, ''), name), gender = ?, failed_attempts = 0, locked_until = 0
            WHERE email = ?
        """, (pass_hash, stored_totp, security_question, security_answer_hash, current_time, clean_name, clean_gender, email))
        conn.commit()

def update_user_password(email: str, pass_hash: str):
    with _open_auth_db() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET pass_hash = ? WHERE email = ?", (pass_hash, email))
        conn.commit()

# ==============================================================================
# CRYPTOGRAPHY LOGIC
# ==============================================================================
def hash_password(password: str) -> str:
    return argon2.hash(password)

def verify_password(password: str, hashed: str) -> bool:
    try:
        return argon2.verify(password, hashed)
    except Exception:
        return False

def generate_totp_secret() -> str:
    return pyotp.random_base32()

def verify_totp(secret: str, code: str) -> bool:
    settings = get_auth_settings()
    valid_window = int(settings.get("totp_tolerance", 1))
    totp = pyotp.TOTP(secret)
    return totp.verify(code, valid_window=valid_window)


def verify_stored_user_totp(email: str, stored_secret: Optional[str], code: str) -> bool:
    clean_code = (code or "").strip().replace(" ", "")
    if not email or not stored_secret or not clean_code:
        return False
    try:
        plain_secret = decrypt_totp_secret(stored_secret, email)
        return bool(verify_totp(plain_secret, clean_code))
    except Exception:
        return False

def generate_qr_base64(secret: str, email: str) -> str:
    totp = pyotp.TOTP(secret)
    uri = totp.provisioning_uri(name=email, issuer_name="ECHO Auth")
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    img_b64 = base64.b64encode(buf.getvalue()).decode('utf-8')
    return f"data:image/png;base64,{img_b64}"

# ==============================================================================
# LOGIN SECURITY & GUARD UTILS
# ==============================================================================
def _extract_client_ip(request: Optional[Request]) -> str:
    """Extrait l'IP cliente réelle en tenant compte des reverse-proxies (BunkerWeb)."""
    if not request:
        return ""
    ip = request.headers.get("X-Forwarded-For", request.headers.get("X-Real-IP", request.client.host if request.client else ""))
    if ip and "," in ip:
        ip = ip.split(",")[0].strip()
    return ip or ""

def _get_lang(request: Optional[Request]) -> str:
    """Résout la langue de la requête HTTP via cookie/Accept-Language."""
    if not request:
        return resolve_request_lang({}, {})
    return resolve_request_lang(request.headers, request.cookies)


def _get_cookie_domain() -> str:
    """Calcule un domaine de cookie SSO sûr (vide sur localhost/IP sans point)."""
    d = (ECHO_DOMAIN or "").strip()
    return f".{d}" if (d and d != "localhost" and "." in d) else ""


def _resolve_security_question(raw_q: Optional[str], lang: str) -> str:
    """Traduit les codes canoniques de question secrète en libellé localisé."""
    if raw_q == "sec_q_pet":
        return t("echo.auth.question.sec_q_pet", lang)
    if raw_q == "sec_q_birth_city":
        return t("echo.auth.question.sec_q_birth_city", lang)
    if raw_q == "sec_q_mother_maiden":
        return t("echo.auth.question.sec_q_mother_maiden", lang)
    if raw_q == "sec_q_first_car":
        return t("echo.auth.question.sec_q_first_car", lang)
    return raw_q or ""


def _build_auth_js_i18n(lang: str) -> dict[str, str]:
    """Construit le dictionnaire i18n injecté dans window.ECHO_I18N."""
    return {
        "opt_untrusted_1h": t("echo.auth.login.opt_1h", lang),
        "opt_untrusted_2h": t("echo.auth.login.opt_2h", lang),
        "opt_untrusted_4h": t("echo.auth.login.opt_4h", lang),
        "opt_untrusted_8h": t("echo.auth.login.opt_8h", lang),
        "opt_untrusted_12h": t("echo.auth.login.opt_12h", lang),
        "opt_untrusted_24h": t("echo.auth.login.opt_24h_limit", lang),
        "opt_trusted_1w": t("echo.auth.login.opt_1w", lang),
        "opt_trusted_1m": t("echo.auth.login.opt_1m", lang),
        "opt_trusted_3m": t("echo.auth.login.opt_3m", lang),
        "opt_trusted_6m": t("echo.auth.login.opt_6m", lang),
        "opt_trusted_1y": t("echo.auth.login.opt_1y", lang),
        "opt_trusted_eternal": t("echo.auth.login.opt_eternal", lang),
        "hours_unit": t("echo.auth.login.hours_unit", lang),
        "expiry_label": t("echo.auth.login.expiry_label", lang),
        "expiry_none": t("echo.auth.login.expiry_none", lang),
        "in_days": t("echo.auth.login.in_days", lang),
        "in_hours": t("echo.auth.login.in_hours", lang),
        "sec_unit": t("echo.auth.duration.sec_unit", lang),
        "lockout_perm_banner": t("echo.auth.login.lockout_perm_banner", lang),
        "lockout_perm_btn": t("echo.auth.login.lockout_perm_btn", lang),
        "lockout_temp_banner": t("echo.auth.login.lockout_temp_banner", lang),
        "lockout_temp_btn": t("echo.auth.login.lockout_temp_btn", lang),
        "lockout_done_banner": t("echo.auth.login.lockout_done_banner", lang),
        "cooldown_banner": t("echo.auth.login.cooldown_banner", lang),
        "cooldown_btn": t("echo.auth.login.cooldown_btn", lang),
        "submit_btn": t("echo.auth.login.submit", lang),
    }


def _render(request: Request, name: str, context: dict):
    """Rend un template Jinja2 avec injection du contexte i18n ECHO."""
    lang = _get_lang(request)
    full_ctx = dict(context)
    full_ctx.update(
        {
            "request": request,
            "lang": lang,
            "bcp47": BCP47_BY_LANG.get(lang, "en-US"),
            "t": lambda key, **kw: echo_t(key, lang, **kw),
            "supported_langs": SUPPORTED_LANGS,
            "lang_labels": LANG_LABELS,
            "echo_cookie_domain": _get_cookie_domain(),
            "echo_locale_cookie": ECHO_LOCALE_COOKIE_NAME,
            "js_i18n": _build_auth_js_i18n(lang),
            "vendor_inter_font_css": render_inter_font_css(local_prefix=ECHO_ASSETS_PORTAL_PREFIX),
        }
    )
    return templates.TemplateResponse(request=request, name=name, context=full_ctx)


def _format_duration_fr(seconds: int, lang: str = "en") -> str:
    """Formate une durée en secondes de manière localisée."""
    if seconds <= 0:
        return t("echo.auth.duration.zero_sec", lang)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    d, h = divmod(h, 24)
    if d > 0:
        if h > 0:
            return t("echo.auth.duration.days_hours", lang, d=d, h=h)
        return t("echo.auth.duration.days", lang, d=d)
    if h > 0:
        if m > 0:
            return t("echo.auth.duration.hours_mins", lang, h=h, m=m)
        return t("echo.auth.duration.hours", lang, h=h)
    if m > 0:
        if s > 0:
            return t("echo.auth.duration.mins_secs", lang, m=m, s=s)
        return t("echo.auth.duration.mins", lang, m=m)
    return t("echo.auth.duration.secs", lang, s=s)

def _format_sanction_label(lockout_min: int, lang: str = "en") -> str:
    """Retourne le libellé textuel localisé de la sanction associée à un verrouillage."""
    if lockout_min < 0:
        return t("echo.auth.sanction.permanent", lang)
    if lockout_min == 1:
        return t("echo.auth.sanction.min_1", lang)
    if lockout_min == 3:
        return t("echo.auth.sanction.min_3", lang)
    if lockout_min == 10:
        return t("echo.auth.sanction.min_10", lang)
    if lockout_min == 60:
        return t("echo.auth.sanction.hour_1", lang)
    if lockout_min == 180:
        return t("echo.auth.sanction.hour_3", lang)
    if lockout_min == 1440:
        return t("echo.auth.sanction.hour_24", lang)
    return t("echo.auth.sanction.min_n", lang, minutes=lockout_min)

def get_security_policy(settings: dict, lang: str = "en") -> tuple[int, int, int, str]:
    """Retourne (retry_delay_sec, max_attempts, lockout_min, sanction_label) avec clamping strict."""
    try:
        retry_delay = int(settings.get("login_retry_delay_sec", 5))
    except (ValueError, TypeError):
        retry_delay = 5
    if retry_delay not in LOGIN_RETRY_DELAY_VALID_SEC:
        retry_delay = 5

    try:
        max_attempts = int(settings.get("unenrolled_max_attempts", 5))
    except (ValueError, TypeError):
        max_attempts = 5
    if max_attempts < 1:
        max_attempts = 1
    elif max_attempts > 20:
        max_attempts = 20

    try:
        lockout_min = int(settings.get("unenrolled_lockout_min", 10))
    except (ValueError, TypeError):
        lockout_min = 10
    if lockout_min not in UNENROLLED_LOCKOUT_VALID_MIN:
        lockout_min = 10

    sanction_label = _format_sanction_label(lockout_min, lang)
    return retry_delay, max_attempts, lockout_min, sanction_label

def check_login_guard(user, client_ip: str, now: int, settings: dict, lang: str = "en") -> dict:
    """Vérifie si la tentative de connexion est bloquée par un délai ou un verrouillage."""
    retry_delay, max_attempts, lockout_min, _ = get_security_policy(settings, lang)

    if user is None:
        last_ts = _ip_last_attempt.get(client_ip, 0)
        if retry_delay > 0 and (now - last_ts) < retry_delay:
            rem = retry_delay - (now - last_ts)
            return {
                "blocked": True,
                "error": t("echo.auth.err.wait_retry", lang, sec=rem),
                "cooldown_sec": rem,
                "lockout_sec": 0,
                "attempts_remaining": None
            }
        return {"blocked": False}

    user_keys = user.keys() if hasattr(user, "keys") else ()
    failed_att = int(user["failed_attempts"] or 0) if "failed_attempts" in user_keys else 0

    if user["must_enroll"] == 1:
        locked_until = int(user["locked_until"] or 0) if "locked_until" in user_keys else 0
        if locked_until == -1:
            return {
                "blocked": True,
                "error": t("echo.auth.err.account_locked_permanent", lang),
                "cooldown_sec": 0,
                "lockout_sec": -1,
                "attempts_remaining": 0
            }
        if locked_until > now:
            rem_lock = locked_until - now
            return {
                "blocked": True,
                "error": t(
                    "echo.auth.err.account_locked_temp",
                    lang,
                    duration=_format_duration_fr(rem_lock, lang),
                ),
                "cooldown_sec": 0,
                "lockout_sec": rem_lock,
                "attempts_remaining": 0
            }
        if locked_until > 0 and locked_until <= now:
            with _open_auth_db() as conn:
                conn.execute("UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE email = ?", (user["email"],))
            failed_att = 0

    # Vérification délai inter-essais retry_delay > 0 (pour must_enroll == 1 ET must_enroll == 0)
    last_att = int(user["last_attempt_at"] or 0) if "last_attempt_at" in user_keys else 0
    if retry_delay > 0 and last_att > 0 and (now - last_att) < retry_delay:
        rem_cd = retry_delay - (now - last_att)
        att_rem = max(0, max_attempts - failed_att) if user["must_enroll"] == 1 else None
        return {
            "blocked": True,
            "error": t("echo.auth.err.wait_between_attempts", lang, sec=rem_cd),
            "cooldown_sec": rem_cd,
            "lockout_sec": 0,
            "attempts_remaining": att_rem
        }

    return {"blocked": False}

def record_login_attempt(user, client_ip: str, is_success: bool, now: int, settings: dict, lang: str = "en") -> dict:
    """Enregistre le résultat d'une tentative et met à jour les sanctions éventuelles."""
    retry_delay, max_attempts, lockout_min, sanction_label = get_security_policy(settings, lang)

    if user is None:
        if len(_ip_last_attempt) > 2048:
            _ip_last_attempt.clear()
        _ip_last_attempt[client_ip] = now
        return {
            "error": t("echo.auth.err.invalid_credentials", lang),
            "cooldown_sec": retry_delay,
            "lockout_sec": 0,
            "attempts_remaining": None
        }

    email = user["email"]
    user_keys = user.keys() if hasattr(user, "keys") else ()

    if is_success:
        with _open_auth_db() as conn:
            conn.execute(
                "UPDATE users SET failed_attempts = 0, locked_until = 0, last_attempt_at = ? WHERE email = ?",
                (now, email)
            )
        return {"cooldown_sec": 0, "lockout_sec": 0, "attempts_remaining": None}

    if user["must_enroll"] == 0:
        with _open_auth_db() as conn:
            conn.execute(
                "UPDATE users SET last_attempt_at = ? WHERE email = ?",
                (now, email)
            )
        return {"cooldown_sec": retry_delay, "lockout_sec": 0, "attempts_remaining": None}

    # must_enroll == 1
    cur_failed = int(user["failed_attempts"] or 0) if "failed_attempts" in user_keys else 0
    cur_locked = int(user["locked_until"] or 0) if "locked_until" in user_keys else 0
    if cur_locked > 0 and cur_locked <= now:
        cur_failed = 0

    new_failed = cur_failed + 1
    if new_failed >= max_attempts:
        if lockout_min == -1:
            with _open_auth_db() as conn:
                conn.execute(
                    "UPDATE users SET failed_attempts = ?, last_attempt_at = ?, locked_until = -1 WHERE email = ?",
                    (new_failed, now, email)
                )
            return {
                "error": t("echo.auth.err.locked_after_max_permanent", lang, max=max_attempts),
                "cooldown_sec": 0,
                "lockout_sec": -1,
                "attempts_remaining": 0
            }
        else:
            lock_sec = lockout_min * 60
            locked_until_ts = now + lock_sec
            with _open_auth_db() as conn:
                conn.execute(
                    "UPDATE users SET failed_attempts = ?, last_attempt_at = ?, locked_until = ? WHERE email = ?",
                    (new_failed, now, locked_until_ts, email)
                )
            return {
                "error": t(
                    "echo.auth.err.locked_after_max_temp",
                    lang,
                    max=max_attempts,
                    sanction=sanction_label,
                ),
                "cooldown_sec": 0,
                "lockout_sec": lock_sec,
                "attempts_remaining": 0
            }
    else:
        rem_tries = max_attempts - new_failed
        with _open_auth_db() as conn:
            conn.execute(
                "UPDATE users SET failed_attempts = ?, last_attempt_at = ?, locked_until = 0 WHERE email = ?",
                (new_failed, now, email)
            )
        return {
            "error": t(
                "echo.auth.err.attempts_remaining",
                lang,
                remaining=rem_tries,
                sanction=sanction_label.lower(),
            ),
            "cooldown_sec": retry_delay,
            "lockout_sec": 0,
            "attempts_remaining": rem_tries
        }

# ==============================================================================
# SESSION UTILS
# ==============================================================================
def create_session(email: str, request: Request = None, is_trusted: bool = False, expires_at: Optional[int] = None) -> str:
    session_id = secrets.token_urlsafe(32)
    ip_address = ""
    os_str = ""
    browser_str = ""
    device_str = ""
    now = int(time.time())
    
    if request:
        ip_address = _extract_client_ip(request)
            
        ua_string = request.headers.get("User-Agent", "")
        if ua_string:
            try:
                from user_agents import parse
                user_agent = parse(ua_string)
                os_str = f"{user_agent.os.family} {user_agent.os.version_string}".strip()
                browser_str = f"{user_agent.browser.family} {user_agent.browser.version_string}".strip()
                device_str = user_agent.device.family
                if device_str == "Other":
                    if user_agent.is_pc: device_str = "PC"
                    elif user_agent.is_tablet: device_str = "Tablet"
                    elif user_agent.is_mobile: device_str = "Mobile"
            except ImportError:
                pass

    with _open_auth_db() as conn:
        cursor = conn.cursor()
        # Purge opportuniste des sessions expirées
        try:
            cursor.execute("DELETE FROM sessions WHERE expires_at IS NOT NULL AND expires_at <= ?", (now,))
        except sqlite3.OperationalError:
            pass

        try:
            cursor.execute(
                "INSERT INTO sessions (session_id, email, created_at, ip_address, os, browser, device, is_trusted, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", 
                (session_id, email, now, ip_address, os_str, browser_str, device_str, 1 if is_trusted else 0, expires_at)
            )
        except sqlite3.OperationalError:
            cursor.execute(
                "INSERT INTO sessions (session_id, email, created_at) VALUES (?, ?, ?)", 
                (session_id, email, now)
            )
    return session_id

def delete_session(session_id: str):
    if session_id:
        with _open_auth_db() as conn:
            conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))

def resolve_session_state(echo_auth_session: Optional[str] = None) -> Optional[dict]:
    if not echo_auth_session:
        return None
    
    with _open_auth_db(readonly=True) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM sessions WHERE session_id = ?", (echo_auth_session,))
        row = cursor.fetchone()
        
    if not row:
        return None
        
    now = int(time.time())
    is_trusted = bool(row["is_trusted"]) if ("is_trusted" in row.keys() and row["is_trusted"]) else False
    expires_at = row["expires_at"] if "expires_at" in row.keys() else None

    if expires_at is None and not is_trusted:
        expires_at = int(row["created_at"]) + 86400

    if expires_at is not None and now >= int(expires_at):
        delete_session(echo_auth_session)
        return None

    return {
        "session_id": row["session_id"],
        "email": row["email"],
        "created_at": int(row["created_at"]),
        "is_trusted": is_trusted,
        "expires_at": int(expires_at) if expires_at is not None else None,
        "time_remaining_sec": (int(expires_at) - now) if expires_at is not None else None
    }

def get_current_user_email(echo_auth_session: Optional[str] = Cookie(None)):
    state = resolve_session_state(echo_auth_session)
    return state["email"] if state else None

# ==============================================================================
# FORWARD-AUTH ENDPOINT (BunkerWeb)
# ==============================================================================
def get_default_redirect_url() -> str:
    """Retourne l'URL applicative cible par défaut (Open WebUI)."""
    domain = ECHO_DOMAIN.strip().lower() if ECHO_DOMAIN else "localhost"
    if domain != "localhost":
        return f"https://ui.{domain}/"
    return "http://localhost:3000/"

def is_safe_url(url: str) -> bool:
    """Vérifie si l'URL de redirection (next) est sécurisée (Open Redirect Protection).
    Alignée strictement sur les origines autorisées par la CSP form-action de BunkerWeb
    (ui.*, am.*, my.*) et exclut tout chemin relatif ou auto-référence vers auth.*."""
    if not url or url.startswith("/"):
        return False
    
    parsed = urlparse(url)
    
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
        
    host = parsed.hostname.lower()
    domain = ECHO_DOMAIN.strip().lower() if ECHO_DOMAIN else "localhost"
    if domain == "localhost":
        return host in ("localhost", "ui.localhost", "am.localhost", "my.localhost")
    return host in (f"ui.{domain}", f"am.{domain}", f"my.{domain}")

def resolve_safe_next(url: Optional[str]) -> str:
    """Résout l'URL de redirection post-authentification ou replie vers ui.{ECHO_DOMAIN}."""
    if url and is_safe_url(url):
        return url
    return get_default_redirect_url()

@app.get("/logout")
async def logout_sso(next: Optional[str] = None, echo_auth_session: Optional[str] = Cookie(None)):
    """Endpoint de déconnexion globale du SSO."""
    if echo_auth_session:
        _logout_email = None
        try:
            _sess_state = resolve_session_state(echo_auth_session)
            if isinstance(_sess_state, dict):
                _logout_email = _sess_state.get("email")
        except Exception:
            _logout_email = None

        # 1. Invalider la session interne d'Open WebUI pour éviter les collisions (Erreur 500)
        # Transmet le cookie session au backend OWUI pour forcer la révocation DB
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.post(
                    "http://echo-webui:8080/api/v1/auths/signout",
                    headers={"Cookie": f"echo_auth_session={echo_auth_session}"}
                )
        except Exception:
            pass  # Non bloquant : on continue la déconnexion SSO même si OWUI est injoignable
            
        # 2. Supprimer la session SSO
        delete_session(echo_auth_session)
        _emit_auth_audit("auth.logout", email=_logout_email, outcome="ok")
        
    safe_next = resolve_safe_next(next)
    redirect_url = f"/login?next={quote(safe_next)}"
    response = RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)
    
    cookie_domain = f".{os.environ.get('ECHO_DOMAIN', 'localhost')}" if os.environ.get('ECHO_DOMAIN', 'localhost') != "localhost" else None
    response.delete_cookie(
        key="echo_auth_session",
        domain=cookie_domain,
        httponly=True,
        secure=True,
        samesite="none"
    )
    return response

@app.api_route("/api/verify", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
def verify_auth(echo_auth_session: Optional[str] = Cookie(None)):
    """Endpoint de Forward-Auth appelé par BunkerWeb."""
    if not echo_auth_session:
        raise HTTPException(status_code=401, detail="Unauthorized")
        
    email = get_current_user_email(echo_auth_session)
    if email:
        if not _is_within_user_cap(email):
            raise HTTPException(status_code=401, detail="User cap exceeded")
        user = get_user(email)
        # Utilisateur authentifié : On injecte l'entête
        response = Response(status_code=200)
        response.headers["X-Webui-User"] = email
        if user and "name" in user.keys() and user["name"]:
            response.headers["X-Webui-Name"] = user["name"]
        else:
            response.headers["X-Webui-Name"] = email.split('@')[0]
        response.headers["X-Webui-Gender"] = normalize_gender(user["gender"] if user and "gender" in user.keys() else "X")
        response.headers["X-Echo-Sso-Secret"] = os.environ.get("ECHO_SSO_SECRET", "")
        return response
    
    # Non authentifié : Session expiré ou utilisateur révoqué
    raise HTTPException(status_code=401, detail="Unauthorized")

@app.get("/api/session/status")
def session_status(echo_auth_session: Optional[str] = Cookie(None)):
    """Renvoie les métadonnées d'expiration et de compte à rebours de la session active."""
    state = resolve_session_state(echo_auth_session)
    if not state:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return {
        "authenticated": True,
        "email": state["email"],
        "is_trusted": state["is_trusted"],
        "created_at": state["created_at"],
        "expires_at": state["expires_at"],
        "time_remaining_sec": state["time_remaining_sec"]
    }

# ==============================================================================
# PAGES UI & LOGIQUE METIER
# ==============================================================================
def _render_login(
    request: Request,
    next_url: Optional[str] = None,
    error: Optional[str] = None,
    success: Optional[str] = None,
    email_prefill: Optional[str] = None,
    cooldown_sec: int = 0,
    lockout_sec: int = 0,
    attempts_remaining: Optional[int] = None
):
    lang = _get_lang(request)
    safe_next = resolve_safe_next(next_url)
    settings = get_auth_settings()
    untrusted_timeout = int(settings.get("untrusted_session_timeout", 24))
    if untrusted_timeout not in UNTRUSTED_VALID_HOURS:
        untrusted_timeout = 24
    trusted_timeout = int(settings.get("session_timeout", 2160))
    if trusted_timeout not in TRUSTED_VALID_HOURS:
        trusted_timeout = 2160

    retry_delay_sec, max_attempts, lockout_min, sanction_label = get_security_policy(settings, lang)

    ctx = {
        "next": safe_next,
        "untrusted_timeout": untrusted_timeout,
        "trusted_timeout": trusted_timeout,
        "email_prefill": email_prefill or "",
        "retry_delay_sec": retry_delay_sec,
        "cooldown_sec": cooldown_sec,
        "lockout_sec": lockout_sec,
        "attempts_remaining": attempts_remaining,
        "max_attempts": max_attempts,
        "sanction_label": sanction_label
    }
    if error:
        ctx["error"] = error
    if success:
        ctx["success"] = success
    return _render(request, "login.html", ctx)

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, echo_auth_session: Optional[str] = Cookie(None), next: Optional[str] = None):
    safe_next = resolve_safe_next(next)
    email = get_current_user_email(echo_auth_session)
    if email:
        return RedirectResponse(url=safe_next, status_code=status.HTTP_302_FOUND)
    return _render_login(request, next_url=safe_next)

@app.post("/login", response_class=HTMLResponse)
async def login_post(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    totp: Optional[str] = Form(None),
    trusted_device: Optional[str] = Form(None),
    session_duration: Optional[int] = Form(None),
    next: Optional[str] = Form(None)
):
    lang = _get_lang(request)
    safe_next = resolve_safe_next(next)
    now = int(time.time())
    settings = get_auth_settings()
    client_ip = _extract_client_ip(request)
    user = get_user(email)

    guard = check_login_guard(user, client_ip, now, settings, lang)
    if guard.get("blocked"):
        return _render_login(
            request,
            next_url=safe_next,
            error=guard.get("error"),
            email_prefill=email,
            cooldown_sec=guard.get("cooldown_sec", 0),
            lockout_sec=guard.get("lockout_sec", 0),
            attempts_remaining=guard.get("attempts_remaining")
        )

    if not user or not verify_password(password, user["pass_hash"]):
        attempt_res = record_login_attempt(user, client_ip, False, now, settings, lang)
        _emit_auth_audit(
            "auth.login.failed",
            email=email,
            outcome="denied",
            meta={"reason": "invalid_password", "locked": bool(attempt_res.get("lockout_sec"))},
        )
        return _render_login(
            request,
            next_url=safe_next,
            error=attempt_res.get("error", t("echo.auth.err.invalid_credentials", lang)),
            email_prefill=email,
            cooldown_sec=attempt_res.get("cooldown_sec", 0),
            lockout_sec=attempt_res.get("lockout_sec", 0),
            attempts_remaining=attempt_res.get("attempts_remaining")
        )

    if not _is_within_user_cap(email):
        return _render_login(
            request,
            next_url=safe_next,
            error=t("echo.auth.err.user_cap_reached", lang, max=MAX_ECHO_USERS),
            email_prefill=email,
        )

    if user["must_enroll"] == 1:
        # Vérification de l'expiration du mot de passe temporaire
        if user["temp_pass_expires"] and user["temp_pass_expires"] > 0:
            if now > user["temp_pass_expires"]:
                return _render_login(
                    request,
                    next_url=safe_next,
                    error=t("echo.auth.err.temp_password_expired", lang),
                    email_prefill=email,
                )

        record_login_attempt(user, client_ip, True, now, settings, lang)

        # Redirection vers l'enrôlement
        totp_secret = generate_totp_secret()
        qr_b64 = generate_qr_base64(totp_secret, email)
        
        return _render(
            request,
            "enroll.html",
            {
                "email": email,
                "name": (user["name"] or ""),
                "gender": normalize_gender(user["gender"] if "gender" in user.keys() else "X"),
                "totp_secret": totp_secret,
                "qr_code_b64": qr_b64,
                "next": safe_next,
                "pwd_min_length": settings.get("pwd_min_length", 12),
                "pwd_require_upper": settings.get("pwd_require_upper", True),
                "pwd_require_lower": settings.get("pwd_require_lower", True),
                "pwd_require_digit": settings.get("pwd_require_digit", True),
                "pwd_require_special": settings.get("pwd_require_special", True),
            },
        )

    # Utilisateur normal, vérification MFA
    if not totp or not verify_stored_user_totp(email, user["totp_secret"], totp):
        attempt_res = record_login_attempt(user, client_ip, False, now, settings, lang)
        _emit_auth_audit(
            "auth.login.failed",
            email=email,
            outcome="denied",
            meta={"reason": "invalid_totp", "locked": bool(attempt_res.get("lockout_sec"))},
        )
        return _render_login(
            request,
            next_url=safe_next,
            error=t("echo.auth.err.invalid_mfa", lang),
            email_prefill=email,
            cooldown_sec=attempt_res.get("cooldown_sec", 0),
            lockout_sec=attempt_res.get("lockout_sec", 0),
            attempts_remaining=attempt_res.get("attempts_remaining")
        )

    # Succès
    record_login_attempt(user, client_ip, True, now, settings, lang)
    is_trusted = str(trusted_device).lower() in ("1", "on", "true")

    if is_trusted:
        admin_max_h = int(settings.get("session_timeout", 2160))
        if admin_max_h not in TRUSTED_VALID_HOURS:
            admin_max_h = 2160
        req_h = session_duration if (session_duration is not None and session_duration in TRUSTED_VALID_HOURS) else admin_max_h
        if admin_max_h == 0:
            duration_h = req_h
        else:
            duration_h = admin_max_h if (req_h == 0 or req_h > admin_max_h) else req_h

        if duration_h == 0:
            expires_at = None
            max_age = COOKIE_ETERNAL_MAX_AGE
        else:
            max_age = duration_h * 3600
            expires_at = now + max_age
    else:
        untrusted_max_h = int(settings.get("untrusted_session_timeout", 24))
        if untrusted_max_h not in UNTRUSTED_VALID_HOURS:
            untrusted_max_h = 24
        req_h = session_duration if (session_duration is not None and session_duration in UNTRUSTED_VALID_HOURS) else untrusted_max_h
        duration_h = min(req_h, untrusted_max_h)
        max_age = duration_h * 3600
        expires_at = now + max_age

    session_id = create_session(email, request, is_trusted=is_trusted, expires_at=expires_at)
    _emit_auth_audit("auth.login.succeeded", email=email, outcome="ok", meta={"trusted_device": is_trusted})
    
    # [FIX] User requested a delay to prevent SSO race conditions
    await asyncio.sleep(1.5)
    
    response = RedirectResponse(url=safe_next, status_code=status.HTTP_302_FOUND)
    
    # Configuration Cross-Domain pour auth.DOMAINE lisible par ui.DOMAINE
    cookie_domain = f".{ECHO_DOMAIN}" if ECHO_DOMAIN != "localhost" else None
    response.set_cookie(key="echo_auth_session", value=session_id, domain=cookie_domain, max_age=max_age, httponly=True, secure=True, samesite="none")
    return response

@app.post("/enroll", response_class=HTMLResponse)
async def enroll_post(
    request: Request, 
    email: str = Form(...), 
    totp_secret: str = Form(...), 
    new_password: str = Form(...), 
    totp_code: str = Form(...),
    security_question: str = Form(...),
    security_answer: str = Form(...),
    name: Optional[str] = Form(None),
    gender: Optional[str] = Form("X"),
    next: Optional[str] = Form(None)
):
    lang = _get_lang(request)
    safe_next = resolve_safe_next(next)
    user = get_user(email)
    if not user or user["must_enroll"] == 0:
        return _render_login(request, next_url=safe_next, error=t("echo.auth.err.invalid_request", lang))
    if not _is_within_user_cap(email):
        return _render_login(
            request,
            next_url=safe_next,
            error=t("echo.auth.err.user_cap_reached", lang, max=MAX_ECHO_USERS),
            email_prefill=email,
        )

    settings = get_auth_settings()
    norm_gender = normalize_gender(gender)
    # Revalidation des paramètres de template pour le renvoi d'erreur
    ctx = {
        "email": email, "totp_secret": totp_secret,
        "name": name if (name is not None and name.strip()) else (user["name"] or ""),
        "gender": norm_gender,
        "qr_code_b64": generate_qr_base64(totp_secret, email),
        "next": safe_next,
        "pwd_min_length": settings.get("pwd_min_length", 12),
        "pwd_require_upper": settings.get("pwd_require_upper", True),
        "pwd_require_lower": settings.get("pwd_require_lower", True),
        "pwd_require_digit": settings.get("pwd_require_digit", True),
        "pwd_require_special": settings.get("pwd_require_special", True)
    }

    if not verify_totp(totp_secret, totp_code):
        ctx["error"] = t("echo.auth.err.invalid_mfa_retry", lang)
        return _render(request, "enroll.html", ctx)

    # Validation backend stricte du mot de passe
    if len(new_password) < int(ctx["pwd_min_length"]):
        ctx["error"] = t("echo.auth.err.pwd_min_length", lang, min=ctx["pwd_min_length"])
        return _render(request, "enroll.html", ctx)
    if ctx["pwd_require_upper"] and not any(c.isupper() for c in new_password):
        ctx["error"] = t("echo.auth.err.pwd_require_upper", lang)
        return _render(request, "enroll.html", ctx)
    if ctx["pwd_require_lower"] and not any(c.islower() for c in new_password):
        ctx["error"] = t("echo.auth.err.pwd_require_lower", lang)
        return _render(request, "enroll.html", ctx)
    if ctx["pwd_require_digit"] and not any(c.isdigit() for c in new_password):
        ctx["error"] = t("echo.auth.err.pwd_require_digit", lang)
        return _render(request, "enroll.html", ctx)
    if ctx["pwd_require_special"] and not any(not c.isalnum() for c in new_password):
        ctx["error"] = t("echo.auth.err.pwd_require_special", lang)
        return _render(request, "enroll.html", ctx)

    # Sauvegarde
    pass_hash = hash_password(new_password)
    ans_hash = hash_password(security_answer.lower().strip())
    update_user_enrollment(email, pass_hash, totp_secret, security_question, ans_hash, name, gender=norm_gender)
    
    return _render_login(request, next_url=safe_next, success=t("echo.auth.success.enrolled", lang))

@app.get("/recovery", response_class=HTMLResponse)
async def recovery_page(request: Request, next: Optional[str] = None):
    safe_next = resolve_safe_next(next)
    return _render(request, "recovery.html", {"next": safe_next})

@app.post("/recovery/step1", response_class=HTMLResponse)
async def recovery_step1(request: Request, email: str = Form(...), next: Optional[str] = Form(None)):
    lang = _get_lang(request)
    safe_next = resolve_safe_next(next)
    user = get_user(email)
    if not user or user["must_enroll"] == 1:
        # Fausse sécurité pour éviter l'énumération
        return _render(
            request,
            "recovery.html",
            {"next": safe_next, "error": t("echo.auth.err.account_not_found_or_ineligible", lang)},
        )
    
    return _render(
        request,
        "recovery.html",
        {
            "email": email,
            "question": _resolve_security_question(user["security_question"], lang),
            "next": safe_next,
        },
    )

@app.post("/recovery/step2", response_class=HTMLResponse)
async def recovery_step2(
    request: Request, 
    email: str = Form(...), 
    security_answer: str = Form(...), 
    totp_code: str = Form(...), 
    new_password: str = Form(...),
    next: Optional[str] = Form(None)
):
    lang = _get_lang(request)
    safe_next = resolve_safe_next(next)
    user = get_user(email)
    if not user:
        return _render(
            request,
            "recovery.html",
            {"next": safe_next, "error": t("echo.auth.err.account_not_found", lang)},
        )

    question_label = _resolve_security_question(user["security_question"], lang)

    # Validation Answer
    if not verify_password(security_answer.lower().strip(), user["security_answer_hash"]):
        return _render(
            request,
            "recovery.html",
            {
                "email": email,
                "question": question_label,
                "next": safe_next,
                "error": t("echo.auth.err.wrong_security_answer", lang),
            },
        )

    # Validation MFA
    if not verify_stored_user_totp(email, user["totp_secret"], totp_code):
        return _render(
            request,
            "recovery.html",
            {
                "email": email,
                "question": question_label,
                "next": safe_next,
                "error": t("echo.auth.err.invalid_mfa", lang),
            },
        )

    # Succès
    pass_hash = hash_password(new_password)
    update_user_password(email, pass_hash)
    
    return _render_login(request, next_url=safe_next, success=t("echo.auth.success.password_reset", lang))


class InternalTotpVerifyRequest(BaseModel):
    email: str
    totp_code: str


@app.post("/internal/verify-totp")
async def internal_verify_totp(payload: InternalTotpVerifyRequest, request: Request):
    if request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="External proxy transit forbidden")
    provided_secret = (request.headers.get("x-echo-sso-secret") or "").strip()
    if not ECHO_SSO_SECRET or not provided_secret or not hmac.compare_digest(provided_secret, ECHO_SSO_SECRET):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid internal secret")
    clean_email = (payload.email or "").strip()
    clean_code = (payload.totp_code or "").strip().replace(" ", "")
    if not clean_email or not clean_code:
        return {"valid": False}
    user = get_user(clean_email)
    if not user or not user["totp_secret"]:
        return {"valid": False}
    return {"valid": bool(verify_stored_user_totp(clean_email, user["totp_secret"], clean_code))}


# Route racine de fallback (évite les 404 si safe_next retombe sur "/")
@app.get("/")
async def root_redirect(echo_auth_session: Optional[str] = Cookie(None)):
    if get_current_user_email(echo_auth_session):
        return RedirectResponse(url=get_default_redirect_url(), status_code=status.HTTP_302_FOUND)
    return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("auth_server:app", host="0.0.0.0", port=8000, reload=True)
