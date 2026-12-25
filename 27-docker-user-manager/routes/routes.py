# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO USER MANAGER - FLASK ROUTES
VERSION : 6.48.1.2
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.48.1.2: Blocage HTTP 404 sans redirection CDN en mode local_only et ajout Cache-Control: no-store sur le repli 302 dans serve_vendor_asset().
# 6.48.1.1: Route same-origin GET /vendor-assets/<path:asset_path> avec whitelist SSOT, send_file et repli 302 CDN.
# 6.37.0.1: Internationalisation complète des routes, messages flash, export, suppression multilingue et injection js_i18n.
# 6.18.23.1: Factorisation et durcissement SQLite WAL/NORMAL/busy_timeout via _open_sqlite_db sur l'ensemble des routes.
# 6.6.3.1: Exposition de user_gender et route POST /action/profile/gender.

from contextlib import contextmanager
import datetime
import glob
import logging
import os
import shutil
import sqlite3
import time
from flask import (  # pyright: ignore[reportMissingImports]
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template_string,
    request,
    send_file,
    session,
    stream_with_context,
    url_for,
)
from core.config import (
    AUTH_DB_PATH,
    ECHO_DOMAIN,
    ECHO_USERS_ROOT,
    HAS_HTTPX,
    SYSTEM_ADMIN_EMAIL,
    WEBUI_DB_PATH,
    WEBUI_INTERNAL_URL,
    app,
    echo_t as t,
    get_assets_mode,
    get_local_file_path,
    get_portal_lang,
    guess_media_type,
    httpx,
    resolve_allowed_relpath,
    sanitize_echo_id,
)
from core.security import (
    hash_user_password,
    normalize_gender,
    validate_password_policy,
    verify_user_password,
    verify_user_totp,
)
from core.utils import (
    _format_bytes,
    _get_tree_size,
    get_auth_settings,
    get_echo_version,
)
from services.export_service import (
    _EXPORT_JOBS,
    _EXPORT_JOBS_LOCK,
    build_user_export_archive,
    cancel_user_export_job,
    count_user_qdrant_points,
    get_user_export_lock,
    get_user_export_status,
    start_user_export_job,
    stream_and_cleanup_archive,
    stream_archive_file,
)
from templates.templates import HTML_USER_DASHBOARD


def _get_effective_domain() -> str:
    return (os.environ.get("ECHO_DOMAIN") or ECHO_DOMAIN or "localhost").strip()


@contextmanager
def _open_sqlite_db(
    db_path: str,
    *,
    readonly: bool = False,
    timeout: float = 10.0,
    row_factory=None,
):
    """Ouvre une connexion SQLite durcie (WAL/NORMAL/busy_timeout) avec fermeture garantie."""
    if readonly:
        uri_path = os.path.abspath(db_path).replace("\\", "/")
        conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(db_path, timeout=timeout)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)};")
        if not readonly:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        if row_factory is not None:
            conn.row_factory = row_factory
        yield conn
        if not readonly:
            conn.commit()
    except Exception:
        if not readonly:
            conn.rollback()
        raise
    finally:
        conn.close()


def _build_user_js_i18n(lang: str) -> dict[str, str]:
    """Construit le dictionnaire i18n injecté dans window.ECHO_I18N."""
    return {
        "session_eternal": t("echo.portal.user.js.session_eternal", lang),
        "session_expired": t("echo.portal.user.js.session_expired", lang),
        "day_short": t("echo.portal.user.js.day_short", lang),
        "hour_short": t("echo.portal.user.js.hour_short", lang),
        "min_short": t("echo.portal.user.js.min_short", lang),
        "sec_short": t("echo.portal.user.js.sec_short", lang),
        "pwd_rule_len": t("echo.portal.user.js.pwd_rule_len", lang),
        "pwd_rule_upper": t("echo.portal.user.js.pwd_rule_upper", lang),
        "pwd_rule_lower": t("echo.portal.user.js.pwd_rule_lower", lang),
        "pwd_rule_digit": t("echo.portal.user.js.pwd_rule_digit", lang),
        "pwd_rule_special": t("echo.portal.user.js.pwd_rule_special", lang),
        "pwd_rule_match": t("echo.portal.user.js.pwd_rule_match", lang),
        "geo_local_network": t("echo.portal.user.js.geo_local_network", lang),
        "geo_unknown": t("echo.portal.user.js.geo_unknown", lang),
        "no_active_sessions": t("echo.portal.user.js.no_active_sessions", lang),
        "trust_badge": t("echo.portal.user.js.trust_badge", lang),
        "standard_badge": t("echo.portal.user.js.standard_badge", lang),
        "this_device": t("echo.portal.user.js.this_device", lang),
        "device_fallback": t("echo.portal.user.js.device_fallback", lang),
        "browser_fallback": t("echo.portal.user.js.browser_fallback", lang),
        "locating": t("echo.portal.user.js.locating", lang),
        "created_prefix": t("echo.portal.user.js.created_prefix", lang),
        "expires_prefix": t("echo.portal.user.js.expires_prefix", lang),
        "disconnect_me": t("echo.portal.user.js.disconnect_me", lang),
        "revoke_btn": t("echo.portal.user.js.revoke_btn", lang),
        "sessions_load_error": t("echo.portal.user.js.sessions_load_error", lang),
        "confirm_revoke_current": t("echo.portal.user.js.confirm_revoke_current", lang),
        "confirm_revoke_remote": t("echo.portal.user.js.confirm_revoke_remote", lang),
        "confirm_revoke_others": t("echo.portal.user.js.confirm_revoke_others", lang),
        "kpi_profile_breakdown": t("echo.portal.user.js.kpi_profile_breakdown", lang),
        "kpi_session_db_count": t("echo.portal.user.js.kpi_session_db_count", lang),
        "kpi_qdrant_detail": t("echo.portal.user.js.kpi_qdrant_detail", lang),
        "export_expired_alert": t("echo.portal.user.js.export_expired_alert", lang),
        "export_in_progress": t("echo.portal.user.js.export_in_progress", lang),
        "archive_fallback": t("echo.portal.user.js.archive_fallback", lang),
        "export_error_alert": t("echo.portal.user.js.export_error_alert", lang),
        "export_start_error": t("echo.portal.user.js.export_start_error", lang),
        "confirm_cancel_export": t("echo.portal.user.js.confirm_cancel_export", lang),
    }


def _list_user_sessions(email: str, current_sid: str, lang: str | None = None) -> list[dict]:
    """Récupère et enrichit toutes les sessions SSO actives de l'utilisateur dans auth.db."""
    eff_lang = lang or get_portal_lang()
    if not email or not os.path.exists(AUTH_DB_PATH):
        return []
    now = int(time.time())
    sessions_dict: dict[str, dict] = {}
    try:
        with _open_sqlite_db(
            AUTH_DB_PATH,
            readonly=True,
            timeout=5.0,
            row_factory=sqlite3.Row,
        ) as conn:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE email = ? ORDER BY created_at DESC",
                (email,),
            ).fetchall()
            for row in rows:
                s = dict(row)
                sid = str(s.get("session_id") or "")
                if not sid:
                    continue
                if sid in sessions_dict:
                    existing_ips = sessions_dict[sid].get("ip_address") or ""
                    new_ip = s.get("ip_address") or ""
                    if new_ip and new_ip not in [ip.strip() for ip in existing_ips.split(",")]:
                        sessions_dict[sid]["ip_address"] = (
                            f"{existing_ips}, {new_ip}" if existing_ips else new_ip
                        )
                else:
                    is_trusted = bool(s.get("is_trusted", 0))
                    exp_at = s.get("expires_at")
                    if exp_at is None and not is_trusted:
                        exp_at = int(s.get("created_at") or now) + 86400
                    created_ts = int(s.get("created_at") or now)
                    s["is_trusted"] = is_trusted
                    s["is_current"] = bool(current_sid and sid == current_sid)
                    s["expires_at"] = int(exp_at) if exp_at is not None else None
                    s["created_dt"] = datetime.datetime.fromtimestamp(created_ts).strftime(
                        "%Y-%m-%d %H:%M"
                    )
                    s["expires_dt"] = (
                        datetime.datetime.fromtimestamp(int(exp_at)).strftime("%Y-%m-%d %H:%M:%S")
                        if exp_at is not None
                        else t("echo.portal.user.session_eternal", eff_lang)
                    )
                    s["time_remaining_sec"] = (
                        max(0, int(exp_at) - now) if exp_at is not None else None
                    )
                    sessions_dict[sid] = s
    except Exception:
        pass
    return list(sessions_dict.values())


def _compute_user_stats(
    user_id: str | None,
    email: str,
    current_sid: str,
    lang: str | None = None,
) -> dict:
    """Calcule les métriques complètes du profil utilisateur (Disque, Chats, Qdrant, Session SSO)."""
    eff_lang = lang or get_portal_lang()
    chat_count = 0
    if user_id and os.path.exists(WEBUI_DB_PATH):
        try:
            with _open_sqlite_db(WEBUI_DB_PATH, readonly=True, timeout=5.0) as conn:
                row = conn.execute(
                    "SELECT COUNT(id) FROM chat WHERE user_id = ?",
                    (str(user_id),),
                ).fetchone()
                if row and row[0] is not None:
                    chat_count = int(row[0])
        except Exception:
            pass

    profile_bytes = 0
    chats_bytes = 0
    files_bytes = 0
    skills_bytes = 0
    codex_bytes = 0
    session_db_count = 0

    if user_id:
        safe_uid = sanitize_echo_id(user_id)
        user_dir = os.path.join(ECHO_USERS_ROOT, safe_uid)
        if os.path.isdir(user_dir):
            profile_bytes = _get_tree_size(user_dir)
            chats_dir = os.path.join(user_dir, "chats")
            files_dir = os.path.join(user_dir, "files")
            skills_dir = os.path.join(user_dir, "skills")
            codex_dir = os.path.join(user_dir, "codex")
            chats_bytes = _get_tree_size(chats_dir) if os.path.isdir(chats_dir) else 0
            files_bytes = _get_tree_size(files_dir) if os.path.isdir(files_dir) else 0
            skills_bytes = _get_tree_size(skills_dir) if os.path.isdir(skills_dir) else 0
            codex_bytes = _get_tree_size(codex_dir) if os.path.isdir(codex_dir) else 0
            session_db_count = len(glob.glob(os.path.join(chats_dir, "*", "session.db")))

    qdrant_counts = count_user_qdrant_points(user_id)
    sessions_list = _list_user_sessions(email, current_sid, lang=eff_lang)
    current_session = None
    for s in sessions_list:
        if s.get("is_current"):
            current_session = s
            break
    if current_session is None and sessions_list:
        current_session = sessions_list[0]

    return {
        "profile_size_bytes": profile_bytes,
        "profile_size_fmt": _format_bytes(profile_bytes),
        "chats_size_fmt": _format_bytes(chats_bytes),
        "files_size_fmt": _format_bytes(files_bytes),
        "skills_size_fmt": _format_bytes(skills_bytes),
        "codex_size_fmt": _format_bytes(codex_bytes),
        "chat_count": chat_count,
        "session_db_count": session_db_count,
        "qdrant_meta_count": qdrant_counts["meta_artifacts"],
        "qdrant_rag_count": qdrant_counts["session_rag"],
        "qdrant_total_count": qdrant_counts["total"],
        "active_sessions_count": len(sessions_list),
        "current_session": current_session,
    }


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


_vendor_assets_log = logging.getLogger(__name__)


@app.route("/vendor-assets/<path:asset_path>")
def serve_vendor_asset(asset_path: str):
    spec = resolve_allowed_relpath(asset_path)
    if spec is None:
        abort(404)
    local_file = get_local_file_path(spec.relpath)
    if local_file is None:
        if get_assets_mode() == "local_only":
            _vendor_assets_log.warning(
                "[ECHO-ASSETS] Asset local absent sur user-manager en mode local_only: '%s'",
                spec.relpath,
            )
            abort(404)
        _vendor_assets_log.warning(
            "[ECHO-ASSETS] Fallback 302 CDN sur user-manager pour '%s' -> %s",
            spec.relpath,
            spec.cdn_url,
        )
        resp_302 = redirect(spec.cdn_url, code=302)
        resp_302.headers["Cache-Control"] = "no-store"
        return resp_302
    resp = send_file(str(local_file), mimetype=guess_media_type(spec.relpath))
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/")
def index():
    lang = get_portal_lang()
    stats = _compute_user_stats(g.user_id, g.user_email, g.current_session_id, lang=lang)
    return render_template_string(
        HTML_USER_DASHBOARD,
        version=get_echo_version(),
        domain=_get_effective_domain(),
        user_email=g.user_email,
        user_id=g.user_id or t("echo.portal.user.uninitialized_id", lang),
        display_name=g.display_name,
        user_gender=g.user_gender,
        user_role=g.user_role,
        has_totp=g.has_totp,
        stats=stats,
        auth_settings=get_auth_settings(),
        server_time_iso=datetime.datetime.now().isoformat(),
        js_i18n=_build_user_js_i18n(lang),
    )


@app.route("/api/me/stats")
def api_me_stats():
    lang = get_portal_lang()
    return jsonify(_compute_user_stats(g.user_id, g.user_email, g.current_session_id, lang=lang))


@app.route("/api/me/sessions")
def api_me_sessions():
    lang = get_portal_lang()
    sessions_list = _list_user_sessions(g.user_email, g.current_session_id, lang=lang)
    return jsonify(
        {
            "sessions": sessions_list,
            "current_session_id": g.current_session_id,
        }
    )


@app.route("/action/session/revoke", methods=["POST"])
def action_revoke_session():
    lang = get_portal_lang()
    data = request.get_json(silent=True) or {}
    target_sid = (data.get("session_id") or request.form.get("session_id") or "").strip()
    if not target_sid:
        return jsonify({"error": t("echo.portal.user.err.missing_session_id", lang)}), 400

    try:
        with _open_sqlite_db(AUTH_DB_PATH, timeout=10.0) as conn:
            cur = conn.execute(
                "DELETE FROM sessions WHERE session_id = ? AND email = ?",
                (target_sid, g.user_email),
            )
            deleted = int(cur.rowcount or 0)
        return jsonify(
            {
                "status": "success",
                "deleted": deleted,
                "revoked_current": bool(g.current_session_id and target_sid == g.current_session_id),
            }
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/action/session/revoke_others", methods=["POST"])
def action_revoke_other_sessions():
    try:
        with _open_sqlite_db(AUTH_DB_PATH, timeout=10.0) as conn:
            if g.current_session_id:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE email = ? AND session_id != ?",
                    (g.user_email, g.current_session_id),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE email = ?",
                    (g.user_email,),
                )
            revoked_count = int(cur.rowcount or 0)
        return jsonify({"status": "success", "revoked_count": revoked_count})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/action/profile/rename", methods=["POST"])
def action_profile_rename():
    lang = get_portal_lang()
    new_name = (request.form.get("name") or "").strip()
    if not new_name or len(new_name) > 120:
        flash(t("echo.portal.user.flash.invalid_display_name", lang), "danger")
        return redirect(url_for("index"))

    try:
        with _open_sqlite_db(AUTH_DB_PATH, timeout=10.0) as conn:
            conn.execute(
                "UPDATE users SET name = ? WHERE email = ?",
                (new_name, g.user_email),
            )

        if os.path.exists(WEBUI_DB_PATH):
            try:
                with _open_sqlite_db(WEBUI_DB_PATH, timeout=10.0) as w_conn:
                    w_conn.execute(
                        "UPDATE user SET name = ? WHERE email = ?",
                        (new_name, g.user_email),
                    )
            except Exception:
                pass

        flash(t("echo.portal.user.flash.display_name_updated", lang, name=new_name), "success")
    except Exception as e:
        flash(t("echo.portal.user.flash.display_name_error", lang, err=e), "danger")
    return redirect(url_for("index"))


@app.route("/action/profile/gender", methods=["POST"])
def action_profile_gender():
    lang = get_portal_lang()
    data = request.get_json(silent=True) or {}
    raw_gender = data.get("gender") if "gender" in data else request.form.get("gender")
    new_gender = normalize_gender(raw_gender)

    try:
        with _open_sqlite_db(AUTH_DB_PATH, timeout=10.0) as conn:
            try:
                conn.execute("ALTER TABLE users ADD COLUMN gender TEXT DEFAULT 'X'")
            except sqlite3.OperationalError:
                pass
            conn.execute(
                "UPDATE users SET gender = ? WHERE email = ?",
                (new_gender, g.user_email),
            )

        if new_gender == "M":
            gender_label = t("echo.portal.user.gender_label_m", lang)
        elif new_gender == "F":
            gender_label = t("echo.portal.user.gender_label_f", lang)
        else:
            gender_label = t("echo.portal.user.gender_label_x", lang)
        flash(t("echo.portal.user.flash.gender_updated", lang, label=gender_label), "success")
    except Exception as e:
        flash(t("echo.portal.user.flash.gender_error", lang, err=e), "danger")
    return redirect(url_for("index"))


@app.route("/action/profile/password", methods=["POST"])
def action_profile_password():
    lang = get_portal_lang()
    current_pwd = request.form.get("current_password") or ""
    new_pwd = request.form.get("new_password") or ""
    confirm_pwd = request.form.get("confirm_password") or ""
    totp_code = request.form.get("totp_code") or ""
    revoke_others = request.form.get("revoke_others") == "on"

    if new_pwd != confirm_pwd:
        flash(t("echo.portal.user.flash.pwd_confirm_mismatch", lang), "danger")
        return redirect(url_for("index"))

    if not verify_user_password(g.user_email, current_pwd):
        flash(t("echo.portal.user.flash.current_pwd_wrong", lang), "danger")
        return redirect(url_for("index"))

    if g.has_totp and not verify_user_totp(g.user_email, totp_code):
        flash(t("echo.portal.user.flash.invalid_totp", lang), "danger")
        return redirect(url_for("index"))

    ok_policy, policy_msg = validate_password_policy(new_pwd, get_auth_settings(), lang=lang)
    if not ok_policy:
        flash(policy_msg, "danger")
        return redirect(url_for("index"))

    try:
        new_hash = hash_user_password(new_pwd)
        with _open_sqlite_db(AUTH_DB_PATH, timeout=10.0) as conn:
            conn.execute(
                "UPDATE users SET pass_hash = ? WHERE email = ?",
                (new_hash, g.user_email),
            )
            if revoke_others and g.current_session_id:
                conn.execute(
                    "DELETE FROM sessions WHERE email = ? AND session_id != ?",
                    (g.user_email, g.current_session_id),
                )
        flash(t("echo.portal.user.flash.pwd_updated", lang), "success")
    except Exception as e:
        flash(t("echo.portal.user.flash.pwd_update_error", lang, err=e), "danger")
    return redirect(url_for("index"))


@app.route("/api/me/export/start", methods=["POST"])
def api_me_export_start():
    """Déclenche la préparation asynchrone de l'archive .tar.xz de l'utilisateur."""
    st = start_user_export_job(g.user_id, g.user_email, g.display_name, lang=get_portal_lang())
    return jsonify(st)


@app.route("/api/me/export/status", methods=["GET"])
def api_me_export_status():
    """Consulte l'avancement temps réel (pourcentage et étape) de l'exportation."""
    st = get_user_export_status(g.user_id or g.user_email, lang=get_portal_lang())
    return jsonify(st)


@app.route("/action/account/export/cancel", methods=["POST"])
def action_account_export_cancel():
    """Annule l'export en cours ou supprime l'archive prête du serveur."""
    cancel_user_export_job(g.user_id or g.user_email)
    return jsonify({"status": "cancelled"})


@app.route("/action/account/export/download")
def action_account_export_download():
    """Télécharge l'archive préparée et sanctuarise le flux jusqu'à transmission complète à 100%."""
    lang = get_portal_lang()
    key = str(g.user_id or g.user_email).strip().lower()
    with _EXPORT_JOBS_LOCK:
        job = _EXPORT_JOBS.get(key)
        if not job or not job.get("ready") or not job.get("archive_path") or not os.path.isfile(job["archive_path"]):
            flash(t("echo.portal.user.flash.export_not_ready", lang), "warning")
            return redirect(url_for("index"))

        archive_path = job["archive_path"]
        download_filename = job.get("filename") or "echo_user_export.tar.xz"
        tmp_dir = job.get("tmp_dir")
        file_sz = job.get("size_bytes") or (os.path.getsize(archive_path) if os.path.isfile(archive_path) else 0)

    headers = {
        "Content-Disposition": f'attachment; filename="{download_filename}"',
        "Content-Length": str(file_sz),
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
    }
    return Response(
        stream_with_context(
            stream_archive_file(key, archive_path, tmp_dir)
        ),
        mimetype="application/x-xz",
        headers=headers,
    )


@app.route("/action/account/export")
def action_account_export():
    """Point d'entrée synchrone direct (rétrocompatibilité tests et téléchargements directs)."""
    lang = get_portal_lang()
    key = str(g.user_id or g.user_email).strip().lower()
    with _EXPORT_JOBS_LOCK:
        job = _EXPORT_JOBS.get(key)
        if job and job.get("ready") and job.get("archive_path") and os.path.isfile(job["archive_path"]):
            return redirect(url_for("action_account_export_download"))

    user_lock = get_user_export_lock(key)
    if not user_lock.acquire(blocking=False):
        flash(t("echo.portal.user.flash.export_already_running", lang), "warning")
        return redirect(url_for("index"))

    tmp_dir = ""
    try:
        archive_path, download_filename, tmp_dir = build_user_export_archive(
            g.user_id,
            g.user_email,
            g.display_name,
            user_key=key,
            lang=lang,
        )

        def _cleanup_sync():
            user_lock.release()

        return Response(
            stream_with_context(
                stream_and_cleanup_archive(archive_path, tmp_dir, on_cleanup=_cleanup_sync)
            ),
            mimetype="application/x-xz",
            headers={
                "Content-Disposition": f'attachment; filename="{download_filename}"',
                "Cache-Control": "no-store",
            },
        )
    except Exception as e:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
        user_lock.release()
        flash(t("echo.portal.user.flash.export_gen_error", lang, err=e), "danger")
        return redirect(url_for("index"))


def _revoke_owui_token():
    """Révoque de manière non-bloquante le jeton JWT Open WebUI courant s'il est présent."""
    owui_token = request.cookies.get("token")
    if owui_token and HAS_HTTPX and httpx is not None:
        try:
            with httpx.Client(timeout=3.0) as client:
                client.post(
                    f"{WEBUI_INTERNAL_URL}/api/v1/auths/signout",
                    headers={"Authorization": f"Bearer {owui_token}"},
                )
        except Exception:
            pass


@app.route("/action/account/delete", methods=["POST"])
def action_account_delete():
    lang = get_portal_lang()
    if g.user_email == SYSTEM_ADMIN_EMAIL or g.user_email.endswith("@echo.local"):
        flash(t("echo.portal.user.flash.delete_sys_forbidden", lang), "danger")
        return redirect(url_for("index"))

    confirm_text = (request.form.get("confirm_text") or "").strip()
    current_pwd = request.form.get("current_password") or ""
    totp_code = request.form.get("totp_code") or ""

    expected_word = t("echo.portal.user.delete_confirm_word", lang).upper()
    if confirm_text.upper() not in (expected_word, "DELETE", "SUPPRIMER"):
        flash(t("echo.portal.user.flash.delete_confirm_required", lang, word=expected_word), "danger")
        return redirect(url_for("index"))

    if not verify_user_password(g.user_email, current_pwd):
        flash(t("echo.portal.user.flash.delete_wrong_pwd", lang), "danger")
        return redirect(url_for("index"))

    if g.has_totp and not verify_user_totp(g.user_email, totp_code):
        flash(t("echo.portal.user.flash.delete_wrong_totp", lang), "danger")
        return redirect(url_for("index"))

    try:
        # 1. Option B : Suppression de l'entrée maîtresse dans webui.db (déclenche le GC nocturne de l'admin-manager)
        if os.path.exists(WEBUI_DB_PATH):
            with _open_sqlite_db(WEBUI_DB_PATH, timeout=10.0) as w_conn:
                u_row = w_conn.execute(
                    "SELECT id, role FROM user WHERE email = ?",
                    (g.user_email,),
                ).fetchone()
                if u_row:
                    uid, u_role = str(u_row[0]), str(u_row[1] or "user")
                    if u_role == "admin":
                        admins = w_conn.execute(
                            "SELECT email FROM user WHERE role = 'admin'"
                        ).fetchall()
                        human_admins = [
                            str(a[0])
                            for a in admins
                            if a and a[0] and not str(a[0]).endswith("@echo.local")
                        ]
                        if len(human_admins) <= 1 and g.user_email in human_admins:
                            flash(
                                t("echo.portal.user.flash.last_admin_delete", lang),
                                "danger",
                            )
                            return redirect(url_for("index"))
                    try:
                        w_conn.execute("DELETE FROM auth WHERE id = ?", (uid,))
                    except Exception:
                        pass
                    w_conn.execute("DELETE FROM user WHERE id = ?", (uid,))

        # 2. Suppression du compte et des sessions dans auth.db (auth-manager)
        with _open_sqlite_db(AUTH_DB_PATH, timeout=10.0) as conn:
            conn.execute("DELETE FROM sessions WHERE email = ?", (g.user_email,))
            conn.execute("DELETE FROM users WHERE email = ?", (g.user_email,))

        # 3. Révocation Open WebUI & nettoyage des cookies SSO
        _revoke_owui_token()
        session.clear()
        domain = _get_effective_domain()
        target_url = f"https://auth.{domain}/login" if domain != "localhost" else "/logged-out"
        resp = redirect(target_url)
        resp.delete_cookie("echo_auth_session")
        resp.delete_cookie("token")
        if domain != "localhost":
            resp.delete_cookie("echo_auth_session", domain=f".{domain}")
            resp.delete_cookie("token", domain=f".{domain}")
        return resp
    except Exception as e:
        flash(t("echo.portal.user.flash.delete_error", lang, err=e), "danger")
        return redirect(url_for("index"))


@app.route("/logout")
def logout():
    _revoke_owui_token()
    if g.current_session_id and os.path.exists(AUTH_DB_PATH):
        try:
            with _open_sqlite_db(AUTH_DB_PATH, timeout=5.0) as conn:
                conn.execute(
                    "DELETE FROM sessions WHERE session_id = ? AND email = ?",
                    (g.current_session_id, g.user_email),
                )
        except Exception:
            pass

    session.clear()
    domain = _get_effective_domain()
    target_url = (
        f"https://ui.{domain}/sso-logout"
        if domain != "localhost"
        else "https://auth.localhost/logout"
    )
    resp = redirect(target_url)
    resp.delete_cookie("echo_auth_session")
    resp.delete_cookie("token")
    if domain != "localhost":
        resp.delete_cookie("echo_auth_session", domain=f".{domain}")
        resp.delete_cookie("token", domain=f".{domain}")
    return resp
