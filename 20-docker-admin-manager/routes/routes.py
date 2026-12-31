# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO ADMIN MANAGER - FLASK ROUTES
VERSION : 7.0.0.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Désactivation du plafond utilisateurs quand MAX_ECHO_USERS <= 0 (_get_auth_user_quota, /action/auth/import).
# 6.65.1.1: Verrou MAINTENANCE_STATE, attente HTTP echo-auth-manager, ECHO_AUDIT_HMAC_KEY, update_system_schedules et journalisation sur /action/restore.
# 6.57.2.1: Formatage lisible de la durée restante (exp/ttl) et affichage "permanent" dans bunkerweb_list_bans.
# 6.56.1.2: Migration de bunkerweb_action et bunkerweb_list_bans vers l'API HTTP interne BunkerWeb (Bearer BW_API_TOKEN), retrait total d'exec_run.
# 6.56.1.1: Agrégation d'auth_audit.db dans /api/observability/{status,verify-audit,export-audit} (paramètre ?source=all|audit|auth_audit).
import concurrent.futures
import configparser
from contextlib import closing
import datetime
import glob
import hashlib
import html
import ipaddress
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request
import httpx  # pyright: ignore[reportMissingImports]
from passlib.hash import argon2  # pyright: ignore[reportMissingImports]
from flask import (  # pyright: ignore[reportMissingImports]
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template_string,
    request,
    send_file,
    session,
    stream_with_context,
    url_for,
)
from werkzeug.utils import secure_filename  # pyright: ignore[reportMissingImports]
from core.config import (
    AUTH_AUDIT_DB_PATH,
    BACKUP_AUX_CONTAINERS,
    BACKUP_DIR,
    DEFAULT_MAINT_CONFIG,
    DIRS,
    DOCKER_AVAILABLE,
    ECHO_USERS_ROOT,
    HAS_ECHO_LIBS,
    HAS_PSUTIL,
    HOST_ENV_FILE,
    HOST_GATEWAY,
    MAINTENANCE_STATE,
    MAX_ECHO_USERS,
    MCP_CACHE_DIR,
    N8N_DATA_DIR,
    OWUI_DATA_ROOT,
    RCLONE_CONF_DIR,
    RCLONE_CONF_PATH,
    RESTORE_EXTRA_CONTAINERS,
    SECRETS_DIR,
    SYSTEM_ADMIN_EMAIL,
    TARGET_CONTAINER,
    TMP_UPLOADS_DIR,
    UPLOADS_DIR,
    WEBUI_DB_PATH,
    app,
    docker,
    echo_t as t,
    get_assets_mode,
    get_local_file_path,
    get_portal_lang,
    guess_media_type,
    paramiko,
    psutil,
    parse_env_content,
    read_host_env_dict,
    resolve_allowed_relpath,
    normalize_observability_profile_name,
    resolve_observability_profile,
)

if HAS_ECHO_LIBS:
    from echo_paths import get_echo_identity_db_path
    from echo_db_schema import open_db
    from echo_crypto import (
        decrypt_backup_file_to_path,
        is_encrypted_backup_file,
        verify_backup_key_file,
    )
else:
    def is_encrypted_backup_file(_file_path: str) -> bool:
        return False

    def verify_backup_key_file(_file_path: str, _raw_key: str) -> bool:
        return False

    def decrypt_backup_file_to_path(_enc_path: str, _dst_plain_path: str, _raw_key: str) -> int:
        raise RuntimeError("Module echo_crypto indisponible.")
from core.utils import (
    _format_bytes,
    _get_tree_size,
    get_cpu_model_name,
    get_dir_stats,
    get_echo_version,
    human_size,
)
from core.settings_io import (
    get_auth_settings,
    get_rclone_remotes,
    load_maint_config,
    load_maint_history,
    load_settings,
    save_auth_settings,
    save_maint_config,
    save_maint_report,
    save_settings,
)
from core.security import (
    change_system_password,
    generate_complex_temp_password,
    get_instance_secret,
    open_sqlite_db,
)
from services.memory_consolidation import consolidate_memories_for_user
from services.semantic_pruning import purge_user_artifacts, run_semantic_pruning
from services.maintenance_backup import (
    get_backup_list,
    perform_backup_task,
    update_system_schedules,
)
from templates.templates import HTML_DASHBOARD, HTML_LOGIN

def _build_admin_js_i18n(lang: str) -> dict[str, str]:
    """Construit le dictionnaire i18n injecté dans window.ECHO_I18N."""
    return {
        "action_in_progress": t("echo.portal.admin.js.action_in_progress", lang),
        "no_log": t("echo.portal.admin.js.no_log", lang),
        "creating": t("echo.portal.admin.js.creating", lang),
        "importing": t("echo.portal.admin.js.importing", lang),
        "importing_admin": t("echo.portal.admin.js.importing_admin", lang),
        "rclone_select_profile": t("echo.portal.admin.js.rclone_select_profile", lang),
        "rclone_confirm_delete": t("echo.portal.admin.js.rclone_confirm_delete", lang),
        "quota_badge": t("echo.portal.admin.js.quota_badge", lang),
        "locked_permanent": t("echo.portal.admin.js.locked_permanent", lang),
        "locked_until": t("echo.portal.admin.js.locked_until", lang),
        "failed_attempts": t("echo.portal.admin.js.failed_attempts", lang),
        "expires_prefix": t("echo.portal.admin.js.expires_prefix", lang),
        "enrolled_on": t("echo.portal.admin.js.enrolled_on", lang),
        "status_pending": t("echo.portal.admin.js.status_pending", lang),
        "status_active_mfa": t("echo.portal.admin.js.status_active_mfa", lang),
        "confirm_disable_admin": t("echo.portal.admin.js.confirm_disable_admin", lang),
        "confirm_disable_user": t("echo.portal.admin.js.confirm_disable_user", lang),
        "no_name_defined": t("echo.portal.admin.js.no_name_defined", lang),
        "updating": t("echo.portal.admin.js.updating", lang),
        "gender_tooltip": t("echo.portal.admin.js.gender_tooltip", lang),
        "gender_x": t("echo.portal.admin.js.gender_x", lang),
        "gender_m": t("echo.portal.admin.js.gender_m", lang),
        "gender_f": t("echo.portal.admin.js.gender_f", lang),
        "rename_prompt": t("echo.portal.admin.js.rename_prompt", lang),
        "rename_tooltip": t("echo.portal.admin.js.rename_tooltip", lang),
        "reset_mfa_confirm": t("echo.portal.admin.js.reset_mfa_confirm", lang),
        "reset_mfa_tooltip": t("echo.portal.admin.js.reset_mfa_tooltip", lang),
        "disable_wan_tooltip": t("echo.portal.admin.js.disable_wan_tooltip", lang),
        "delete_user_confirm": t("echo.portal.admin.js.delete_user_confirm", lang),
        "delete_user_tooltip": t("echo.portal.admin.js.delete_user_tooltip", lang),
        "geo_local_network": t("echo.portal.admin.js.geo_local_network", lang),
        "geo_unknown": t("echo.portal.admin.js.geo_unknown", lang),
        "session_eternal": t("echo.portal.admin.js.session_eternal", lang),
        "session_expired": t("echo.portal.admin.js.session_expired", lang),
        "day_short": t("echo.portal.admin.js.day_short", lang),
        "hour_short": t("echo.portal.admin.js.hour_short", lang),
        "min_short": t("echo.portal.admin.js.min_short", lang),
        "sec_short": t("echo.portal.admin.js.sec_short", lang),
        "no_active_sessions": t("echo.portal.admin.js.no_active_sessions", lang),
        "browser_on_os": t("echo.portal.admin.js.browser_on_os", lang),
        "trust_badge_title": t("echo.portal.admin.js.trust_badge_title", lang),
        "trust_badge": t("echo.portal.admin.js.trust_badge", lang),
        "untrusted_badge_title": t("echo.portal.admin.js.untrusted_badge_title", lang),
        "untrusted_badge": t("echo.portal.admin.js.untrusted_badge", lang),
        "searching": t("echo.portal.admin.js.searching", lang),
        "created_label": t("echo.portal.admin.js.created_label", lang),
        "expires_label": t("echo.portal.admin.js.expires_label", lang),
        "revoke_session_tooltip": t("echo.portal.admin.js.revoke_session_tooltip", lang),
        "loading_error": t("echo.portal.admin.js.loading_error", lang),
        "confirm_revoke_session": t("echo.portal.admin.js.confirm_revoke_session", lang),
        "err_prefix": t("echo.portal.admin.js.err_prefix", lang),
        "err_network": t("echo.portal.admin.js.err_network", lang),
        "confirm_revoke_all": t("echo.portal.admin.js.confirm_revoke_all", lang),
        "purging_all_sessions": t("echo.portal.admin.js.purging_all_sessions", lang),
        "confirm_toggle_admin": t("echo.portal.admin.js.confirm_toggle_admin", lang),
        "tooltip_toggle_role": t("echo.portal.admin.js.tooltip_toggle_role", lang),
        "role_admin": t("echo.portal.admin.js.role_admin", lang),
        "role_user": t("echo.portal.admin.js.role_user", lang),
        "role_sys_admin": t("echo.portal.admin.js.role_sys_admin", lang),
        "role_sys": t("echo.portal.admin.js.role_sys", lang),
        "confirm_purge_tokens": t("echo.portal.admin.js.confirm_purge_tokens", lang),
        "tooltip_purge_tokens": t("echo.portal.admin.js.tooltip_purge_tokens", lang),
        "bytes_unit": t("echo.portal.admin.js.bytes_unit", lang),
        "backup_encrypted_title": t("echo.portal.admin.js.backup_encrypted_title", lang),
        "backup_encrypted": t("echo.portal.admin.js.backup_encrypted", lang),
        "backup_plain_title": t("echo.portal.admin.js.backup_plain_title", lang),
        "backup_plain": t("echo.portal.admin.js.backup_plain", lang),
        "tooltip_download": t("echo.portal.admin.js.tooltip_download", lang),
        "tooltip_restore": t("echo.portal.admin.js.tooltip_restore", lang),
        "confirm_delete_backup": t("echo.portal.admin.js.confirm_delete_backup", lang),
        "tooltip_delete": t("echo.portal.admin.js.tooltip_delete", lang),
        "restore_badge_enc": t("echo.portal.admin.js.restore_badge_enc", lang),
        "restore_badge_plain": t("echo.portal.admin.js.restore_badge_plain", lang),
        "attached_volumes": t("echo.portal.admin.js.attached_volumes", lang),
        "tooltip_restart": t("echo.portal.admin.js.tooltip_restart", lang),
        "cpu_label": t("echo.portal.admin.js.cpu_label", lang),
        "ram_label": t("echo.portal.admin.js.ram_label", lang),
        "size_label": t("echo.portal.admin.js.size_label", lang),
        "err_secret_not_found": t("echo.portal.admin.js.err_secret_not_found", lang),
        "err_secret_empty": t("echo.portal.admin.js.err_secret_empty", lang),
        "copied_clipboard": t("echo.portal.admin.js.copied_clipboard", lang),
        "err_secret_network": t("echo.portal.admin.js.err_secret_network", lang),
        "cores_load": t("echo.portal.admin.js.cores_load", lang),
        "bw_enter_ip": t("echo.portal.admin.js.bw_enter_ip", lang),
        "bw_executing": t("echo.portal.admin.js.bw_executing", lang),
        "bw_loading_logs": t("echo.portal.admin.js.bw_loading_logs", lang),
        "bw_err_logs": t("echo.portal.admin.js.bw_err_logs", lang),
        "bw_no_logs": t("echo.portal.admin.js.bw_no_logs", lang),
        "bw_loading": t("echo.portal.admin.js.bw_loading", lang),
        "bw_no_bans": t("echo.portal.admin.js.bw_no_bans", lang),
        "bw_th_ip": t("echo.portal.admin.js.bw_th_ip", lang),
        "bw_th_action": t("echo.portal.admin.js.bw_th_action", lang),
        "bw_unban": t("echo.portal.admin.js.bw_unban", lang),
        "purging_in_progress": t("echo.portal.admin.js.purging_in_progress", lang),
        "creating_cloud_profile": t("echo.portal.admin.js.creating_cloud_profile", lang),
        "uploading_archive": t("echo.portal.admin.js.uploading_archive", lang),
        "restoring_archive": t("echo.portal.admin.js.restoring_archive", lang),
    }


@app.route('/api/task_status')
def get_task_status():
    return jsonify(MAINTENANCE_STATE)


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
                "[ECHO-ASSETS] Asset local absent sur admin-manager en mode local_only: '%s'",
                spec.relpath,
            )
            abort(404)
        _vendor_assets_log.warning(
            "[ECHO-ASSETS] Fallback 302 CDN sur admin-manager pour '%s' -> %s",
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


@app.route('/')
def index():
    lang = get_portal_lang()
    js_i18n = _build_admin_js_i18n(lang)
    if not session.get('logged_in'):
        return render_template_string(HTML_LOGIN, js_i18n=js_i18n)
    
    # Volume Total (Docs + Bases)
    vault_storage = get_dir_stats(ECHO_USERS_ROOT)
    
    # Compteur OWUI SQLite (Sessions Actives BDD)
    owui_sessions_count = 0
    try:
        with open_sqlite_db(WEBUI_DB_PATH, readonly=True) as conn:
            owui_sessions_count = conn.execute("SELECT COUNT(id) FROM chat").fetchone()[0]
    except Exception: pass

    # Compteur de Sessions Réelles (Uniquement session.db à la racine de chaque dossier chat)
    real_session_count = len(glob.glob(os.path.join(ECHO_USERS_ROOT, "*", "chats", "*", "session.db")))

    # Pourcentage d'utilisation du volume Docker (echo-webui-data monté sur OWUI_DATA_ROOT)
    vault_disk_percent = 0
    if HAS_PSUTIL:
        try:
            vd = psutil.disk_usage(OWUI_DATA_ROOT)
            vault_disk_percent = vd.percent
        except Exception: pass

    # Taille totale du dossier de backups
    backup_stats = get_dir_stats(BACKUP_DIR)

    # Transit combiné : staging multipart actif (.tmp_uploads) + éventuel résidu historique (uploads)
    tmp_up_stats = get_dir_stats(TMP_UPLOADS_DIR)
    legacy_up_stats = get_dir_stats(UPLOADS_DIR)
    transit_size = tmp_up_stats["size"] + legacy_up_stats["size"]
    transit_stats = {
        "count": tmp_up_stats["count"] + legacy_up_stats["count"],
        "size": transit_size,
        "size_fmt": human_size(transit_size),
    }

    stats = {
        "uploads": transit_stats,
        "vault": vault_storage,
        "vault_disk_percent": vault_disk_percent,
        "logs": get_dir_stats(os.path.join(OWUI_DATA_ROOT, "debug_logs")),
        "owui_sessions": owui_sessions_count,
        "real_sessions": real_session_count,
        "backup_size": backup_stats.get("size_fmt", "N/A")
    }
    ui_settings = dict(load_settings())
    has_sftp_pass = bool(ui_settings.get("sftp_pass"))
    ui_settings["sftp_pass"] = ""
    bkey = get_instance_secret("ECHO_BACKUP_ENCRYPTION_KEY")
    apwd = get_instance_secret("ECHO_ADMIN_PASSWORD")
    secrets_meta = {
        "has_backup_key": bool(bkey),
        "backup_key_fp": hashlib.sha256(bkey.encode("utf-8")).hexdigest()[:10] if bkey else "",
        "has_admin_pwd": bool(apwd),
    }
    return render_template_string(HTML_DASHBOARD, settings=ui_settings,
                                has_sftp_pass=has_sftp_pass,
                                secrets_meta=secrets_meta,
                                storage_stats=stats, maint=load_maint_config(),
                                auth_settings=get_auth_settings(),
                                version=get_echo_version(), user=session.get('username'),
                                backups=get_backup_list(), history=load_maint_history(),
                                rclone_remotes=get_rclone_remotes(),
                                server_time_iso=datetime.datetime.now().isoformat(),
                                js_i18n=js_i18n)

@app.route('/api/maint/history')
def maint_history():
    if not session.get('logged_in'): return jsonify([]), 403
    return jsonify(load_maint_history())

@app.route('/', methods=['POST'])
def login():
    try:
        ssh = paramiko.SSHClient(); ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(HOST_GATEWAY, username=request.form.get('username'), password=request.form.get('password'), timeout=5)
        ssh.close(); session['logged_in'] = True; session['username'] = request.form.get('username')
    except Exception:
        flash(t('echo.portal.admin.flash.auth_failed', get_portal_lang()), 'danger')
    return redirect(url_for('index'))

@app.route('/logout')
def logout():
    session.clear()
    # Si la requête vient du WAF (BunkerWeb), on fait un logout SSO global
    if request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For"):
        domain = os.environ.get("ECHO_DOMAIN", "localhost")
        if domain != "localhost":
            return redirect(f"https://auth.{domain}/logout?next=https://am.{domain}/")
    # Sinon (accès direct LAN), on ramène simplement sur la mire SSH locale
    return redirect(url_for('index'))

@app.route('/api/user_stats')
def user_stats():
    if not session.get('logged_in'): return jsonify([])
    data = []
    try:
        with open_sqlite_db(WEBUI_DB_PATH, readonly=True) as conn:
            users = conn.execute("SELECT id, name, email, role FROM user ORDER BY name ASC").fetchall()
            for u in users:
                user_id = str(u[0])
                count = conn.execute("SELECT COUNT(id) FROM chat WHERE user_id = ?", (user_id,)).fetchone()[0]
                user_dir = os.path.join(ECHO_USERS_ROOT, user_id)
                size_bytes = _get_tree_size(user_dir) if os.path.isdir(user_dir) else 0
                data.append({
                    "id": u[0],
                    "name": u[1],
                    "email": u[2],
                    "role": u[3],
                    "chat_count": count,
                    "profile_size_bytes": size_bytes,
                    "profile_size_fmt": _format_bytes(size_bytes),
                })
    except Exception: pass
    return jsonify(data)

ADMIN_EXPORTABLE_SECRETS = {
    "backup_key": "ECHO_BACKUP_ENCRYPTION_KEY",
    "admin_password": "ECHO_ADMIN_PASSWORD",
}


@app.route('/api/admin/secrets/<secret_id>')
def api_admin_secret(secret_id):
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 403
    env_key = ADMIN_EXPORTABLE_SECRETS.get(secret_id)
    if not env_key:
        return jsonify({"error": "Not found"}), 404
    val = get_instance_secret(env_key)
    if not val:
        return jsonify({"error": "Secret absent"}), 404
    return jsonify({"key": secret_id, "value": val})


@app.route('/api/admin/password')
def admin_password():
    if not session.get('logged_in'):
        return jsonify({}), 403
    pwd = get_instance_secret("ECHO_ADMIN_PASSWORD")
    return jsonify({"password": pwd or "N/A"})

@app.route('/api/backups')
def api_backups():
    if not session.get('logged_in'): return jsonify([]), 403
    return jsonify(get_backup_list())

@app.route('/download/<filename>')
def download_backup(filename):
    if not session.get('logged_in'): return redirect(url_for('index'))
    path = os.path.join(BACKUP_DIR, secure_filename(filename))
    if os.path.exists(path): return send_file(path, as_attachment=True)
    flash(t('echo.portal.admin.flash.file_not_found', get_portal_lang()), 'danger')
    return redirect(url_for('index'))

@app.route('/api/stats')
def sys_stats():
    if not session.get('logged_in'): return jsonify({}), 403
    if not HAS_PSUTIL: return jsonify({})
    mem = psutil.virtual_memory(); disk = psutil.disk_usage(BACKUP_DIR)
    return jsonify({
        "cpu_percent": psutil.cpu_percent(), "cpu_count": os.cpu_count(),
        "cpu_model": get_cpu_model_name(), "cpu_load": [round(l, 2) for l in os.getloadavg()],
        "ram_percent": mem.percent, "ram_used": human_size(mem.used), "ram_total": human_size(mem.total),
        "disk_percent": disk.percent, "disk_used": human_size(disk.used), "disk_total": human_size(disk.total)
    })

@app.route('/api/containers')
def containers():
    if not session.get('logged_in'): return jsonify([]), 403
    if not DOCKER_AVAILABLE: return jsonify([])
    try:
        client = docker.from_env()
        conts = client.containers.list(all=True)
        stats_map = {}
        
        # Pre-fetch sizes using low-level API since inspect_container lacks 'size' param
        sizes = {}
        try:
            for c_raw in client.api.containers(all=True, size=True):
                sizes[c_raw.get('Id')] = c_raw.get('SizeRw', 0)
        except Exception:
            pass
        
        def get_stats(c):
            try:
                size_rw = sizes.get(c.id, 0)
                if c.status != 'running': return c.name, '0.00%', '0.00%', size_rw
                st = c.stats(stream=False)
                m = st.get('memory_stats', {})
                mem_perc = f"{(m.get('usage',0)/m.get('limit',1)*100):.2f}%" if m.get('limit') else '0.00%'
                cs = st.get('cpu_stats', {})
                pcs = st.get('precpu_stats', {})
                cd = cs.get('cpu_usage',{}).get('total_usage',0) - pcs.get('cpu_usage',{}).get('total_usage',0)
                sd = cs.get('system_cpu_usage',0) - pcs.get('system_cpu_usage',0)
                cpu_perc = f"{(cd/sd)*cs.get('online_cpus',1)*100:.2f}%" if sd>0 and cd>0 else '0.00%'
                return c.name, cpu_perc, mem_perc, size_rw
            except Exception: return c.name, '0.00%', '0.00%', sizes.get(c.id, 0)

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(get_stats, c) for c in conts]
            for f in concurrent.futures.as_completed(futures):
                name, cpu, ram, size_rw = f.result()
                stats_map[name] = {'cpu': cpu, 'ram': ram, 'size_rw': size_rw}

        volume_sizes = {}
        try:
            if hasattr(client.api, 'df'):
                df_data = client.api.df()
                for v in df_data.get('Volumes', []):
                    vol_name = v.get('Name')
                    vol_size = v.get('UsageData', {}).get('Size', 0)
                    if vol_name and vol_size >= 0:
                        volume_sizes[vol_name] = vol_size
        except Exception:
            pass

        data = []
        disk_total = psutil.disk_usage('/').total if HAS_PSUTIL else 50_000_000_000
        for c in conts:
            c_stats = stats_map.get(c.name, {'cpu': '0.00%', 'ram': '0.00%', 'size_rw': 0})
            size_rw = c_stats['size_rw']
            size_perc = (size_rw / disk_total * 100) if disk_total > 0 else 0
            started_at = c.attrs.get('State', {}).get('StartedAt', '')
            
            volumes_info = []
            total_volumes_bytes = 0
            for m in c.attrs.get('Mounts', []):
                m_type = m.get('Type')
                m_dest = m.get('Destination', '')
                if m_type == 'volume':
                    m_name = m.get('Name', '')
                    m_size = volume_sizes.get(m_name, 0)
                    total_volumes_bytes += m_size
                    m_size_str = human_size(m_size) if m_size > 0 else "< 1 KB"
                    m_size_perc = (m_size / disk_total * 100) if disk_total > 0 else 0
                    volumes_info.append({"dest": m_dest, "size_str": m_size_str, "size_perc": m_size_perc, "type": "volume"})
                elif m_type == 'bind':
                    volumes_info.append({"dest": m_dest, "size_str": "Bind Local", "size_perc": 0, "type": "bind"})

            data.append({
                "id": c.short_id,
                "name": c.name,
                "status": c.status.capitalize(),
                "cpu": c_stats['cpu'],
                "ram": c_stats['ram'],
                "size_bytes": size_rw,
                "size": human_size(size_rw) if size_rw else "N/A",
                "size_perc": size_perc,
                "started_at": started_at,
                "total_volumes_bytes": total_volumes_bytes,
                "volumes": volumes_info
            })
        return jsonify(data)
    except Exception as e:
        print(f"Containers error: {e}")
        return jsonify([])


def _extract_tar_member_text(tar_path: str, member_name: str) -> str:
    """Extrait en mémoire le contenu UTF-8 d'un membre précis d'une archive tar.xz."""
    if not member_name:
        return ""
    res = subprocess.run(
        ['tar', '-xOf', tar_path, member_name],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        return ""
    return res.stdout.decode("utf-8", errors="ignore")


def _format_env_line(key: str, val: str) -> str:
    """Formate une ligne KEY=VALUE compatible Docker Compose / Bash."""
    if any(ch in val for ch in (' ', ';', '#', '"', "'")):
        escaped = val.replace('"', '\\"')
        return f'{key}="{escaped}"'
    return f"{key}={val}"


def _wait_container_http_ready(url: str, timeout_sec: float = 15.0, interval_sec: float = 0.5) -> bool:
    """Attend qu'un service HTTP interne réponde (< 500) après redémarrage."""
    deadline = time.monotonic() + max(0.5, timeout_sec)
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=2.0, follow_redirects=False)
            if resp.status_code < 500:
                return True
        except Exception:
            pass
        time.sleep(interval_sec)
    return False


def _restore_host_secrets_and_check_env(client, staging_tar_path: str, files_list: list[str]) -> bool:
    """Restaure sélectivement .secrets/.env de façon atomique et détecte les divergences."""
    norm_map = {f.lstrip('./').rstrip('/'): f for f in files_list if f}
    env_member = norm_map.get('app/secrets/.env') or norm_map.get('app/host_env/.env') or ''
    legacy_sec_member = norm_map.get('app/secrets/.owui-admin-secret') or ''
    if not env_member and not legacy_sec_member:
        return False

    archive_env = parse_env_content(_extract_tar_member_text(staging_tar_path, env_member)) if env_member else {}
    if not archive_env.get("ECHO_ADMIN_PASSWORD") and legacy_sec_member:
        legacy_pwd = _extract_tar_member_text(staging_tar_path, legacy_sec_member).strip()
        if legacy_pwd:
            archive_env["ECHO_ADMIN_PASSWORD"] = legacy_pwd

    if not archive_env:
        return False

    current_host_env = read_host_env_dict()
    data_bound_keys = (
        "ECHO_VAULT_ENCRYPTION_KEY",
        "ECHO_AUTH_ENCRYPTION_KEY",
        "N8N_ENCRYPTION_KEY",
        "N8N_INSTANCE_OWNER_MANAGED_BY_ENV",
        "N8N_INSTANCE_OWNER_EMAIL",
        "N8N_INSTANCE_OWNER_FIRST_NAME",
        "N8N_INSTANCE_OWNER_LAST_NAME",
        "N8N_INSTANCE_OWNER_PASSWORD",
        "ECHO_BACKUP_ENCRYPTION_KEY",
        "ECHO_ADMIN_PASSWORD",
        "ECHO_SSO_SECRET",
        "ECHO_AUDIT_HMAC_KEY",
    )
    host_bound_keys = (
        "BW_DB_PASSWORD",
        "BW_API_TOKEN",
        "SEARXNG_SECRET",
        "ECHO_DOMAIN",
        "ECHO_DETECTED_ORIGINS",
        "ECHO_JWT_EXPIRES_IN",
        "TZ",
    )

    merged_env = dict(current_host_env)
    for k, v in archive_env.items():
        if k not in host_bound_keys and v:
            merged_env[k] = v
    for k in data_bound_keys:
        if archive_env.get(k):
            merged_env[k] = archive_env[k]
    for k in host_bound_keys:
        if current_host_env.get(k):
            merged_env[k] = current_host_env[k]
        elif archive_env.get(k):
            merged_env[k] = archive_env[k]

    env_payload_text = "\n".join(_format_env_line(k, v) for k, v in merged_env.items()) + "\n"
    # Écriture atomique in-process dans /app/secrets (monté :rw) : zéro conteneur éphémère ni secrets en argv.
    os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    env_tmp = os.path.join(SECRETS_DIR, ".env.restore.tmp")
    fd = os.open(env_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f_out:
        f_out.write(env_payload_text.encode("utf-8"))
    os.replace(env_tmp, HOST_ENV_FILE)
    os.chmod(HOST_ENV_FILE, 0o600)
    legacy_sec = os.path.join(SECRETS_DIR, ".owui-admin-secret")
    if os.path.exists(legacy_sec):
        os.remove(legacy_sec)

    try:
        def _get_container_env_val(cname: str, key: str):
            try:
                env_list = client.containers.get(cname).attrs.get("Config", {}).get("Env", [])
                for e in env_list:
                    if e.startswith(f"{key}="):
                        return e.split("=", 1)[1]
                return ""
            except Exception:
                return None

        checks = [
            (merged_env.get("ECHO_VAULT_ENCRYPTION_KEY", ""), _get_container_env_val(TARGET_CONTAINER, "ECHO_VAULT_ENCRYPTION_KEY")),
            (merged_env.get("ECHO_AUTH_ENCRYPTION_KEY", ""), _get_container_env_val("echo-auth-manager", "ECHO_AUTH_ENCRYPTION_KEY")),
            (merged_env.get("ECHO_ADMIN_PASSWORD", ""), _get_container_env_val(TARGET_CONTAINER, "WEBUI_ADMIN_PASSWORD")),
            (merged_env.get("N8N_ENCRYPTION_KEY", ""), _get_container_env_val("echo-n8n-worker", "N8N_ENCRYPTION_KEY")),
            (merged_env.get("ECHO_SSO_SECRET", ""), _get_container_env_val("echo-auth-manager", "ECHO_SSO_SECRET")),
            (merged_env.get("ECHO_SSO_SECRET", ""), os.environ.get("ECHO_SSO_SECRET", "") or None),
            (merged_env.get("ECHO_AUDIT_HMAC_KEY", ""), _get_container_env_val(TARGET_CONTAINER, "ECHO_AUDIT_HMAC_KEY")),
            (merged_env.get("ECHO_AUDIT_HMAC_KEY", ""), _get_container_env_val("echo-auth-manager", "ECHO_AUDIT_HMAC_KEY")),
        ]
        return any(new_val and cur_val is not None and new_val != cur_val for new_val, cur_val in checks)
    except Exception:
        return False


@app.route('/action/backup/upload', methods=['POST'])
def upload_backup():
    if not session.get('logged_in'):
        return redirect(url_for('index'))
    lang = get_portal_lang()
    if MAINTENANCE_STATE.get("is_running"):
        flash(t("echo.portal.admin.flash.task_already_running", lang), "warning")
        return redirect(url_for('index'))
    up_file = request.files.get('backup_file')
    if not up_file or not up_file.filename:
        flash(t("echo.portal.admin.flash.no_file_selected", lang), "danger")
        return redirect(url_for('index'))
    fname = secure_filename(up_file.filename)
    if not (fname.endswith('.tar.xz.enc') or fname.endswith('.tar.xz')):
        flash(t("echo.portal.admin.flash.invalid_backup_ext", lang), "danger")
        return redirect(url_for('index'))
    if not fname.startswith('echo_backup_'):
        fname = f"echo_backup_imported_{fname}"

    os.makedirs(BACKUP_DIR, exist_ok=True)
    dst_path = os.path.join(BACKUP_DIR, fname)
    part_path = f"{dst_path}.part"
    try:
        first_chunk = up_file.stream.read(4 * 1024 * 1024)
        if fname.endswith('.tar.xz.enc'):
            if not first_chunk.startswith(b"EBKP1"):
                flash(t("echo.portal.admin.flash.invalid_ebkp1_sig", lang), "danger")
                return redirect(url_for('index'))
        elif not first_chunk.startswith(b"\xfd7zXZ\x00"):
            flash(t("echo.portal.admin.flash.invalid_tarxz_sig", lang), "danger")
            return redirect(url_for('index'))

        fd = os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as f_out:
            f_out.write(first_chunk)
            while True:
                chunk = up_file.stream.read(4 * 1024 * 1024)
                if not chunk:
                    break
                f_out.write(chunk)
        os.replace(part_path, dst_path)
        flash(t("echo.portal.admin.flash.backup_uploaded", lang, name=fname), "success")
    except Exception as e:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        flash(t("echo.portal.admin.flash.upload_error", lang, err=e), "danger")
    return redirect(url_for('index'))


@app.route('/action/<action>', methods=['POST'])
def handle_action(action):
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    if action == 'backup':
        if MAINTENANCE_STATE.get("is_running"):
            flash(t('echo.portal.admin.flash.task_already_running', lang), 'warning')
        else:
            threading.Thread(
                target=perform_backup_task,
                kwargs={'record_report': True, 'lang': lang},
                daemon=True,
            ).start()
            flash(t('echo.portal.admin.flash.backup_started', lang), 'info')
    elif action == 'pruning':
        if MAINTENANCE_STATE.get("is_running"):
            flash(t('echo.portal.admin.flash.task_already_running', lang), 'warning')
        else:
            threading.Thread(
                target=run_semantic_pruning,
                kwargs={'lang': lang},
                daemon=True,
            ).start()
            flash(t('echo.portal.admin.flash.pruning_started', lang), 'info')
    elif action == 'consolidate':
        if MAINTENANCE_STATE.get("is_running"):
            flash(t('echo.portal.admin.flash.operation_already_running', lang), 'warning')
            return redirect(url_for('index'))
        def _run_consolidation(run_lang: str = lang):
            MAINTENANCE_STATE["is_running"] = True
            MAINTENANCE_STATE["task_type"] = "consolidate"
            MAINTENANCE_STATE["start_time"] = time.time()
            MAINTENANCE_STATE["percent"] = 5
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.consol.status_reading_users", run_lang)
            try:
                cfg = load_maint_config()
                total_promoted = 0
                total_deleted = 0
                total_users = 0
                if not os.path.exists(WEBUI_DB_PATH):
                    print("[ECHO-CONSOLIDATION] \u274c Base SSoT webui.db absente. Abandon."); return
                try:
                    with open_sqlite_db(WEBUI_DB_PATH, readonly=True, timeout=10.0) as conn:
                        valid_ids = [str(row[0]) for row in conn.execute("SELECT id FROM user").fetchall()]
                except Exception as e:
                    print(f"[ECHO-CONSOLIDATION] \u274c Lecture DB: {e}"); return
                if not valid_ids:
                    print("[ECHO-CONSOLIDATION] \u274c Table user vide. Abandon."); return
                n_users = max(1, len(valid_ids))
                for idx, uid in enumerate(valid_ids, 1):
                    MAINTENANCE_STATE["percent"] = round(10 + (idx / n_users) * 85, 1)
                    MAINTENANCE_STATE["status"] = t(
                        "echo.portal.admin.consol.status_user_progress",
                        run_lang,
                        idx=idx,
                        total=n_users,
                    )
                    result = consolidate_memories_for_user(uid, cfg)
                    promoted = result.get("points_promoted", 0)
                    if promoted > 0 or result.get("points_deleted", 0) > 0:
                        total_promoted += promoted
                        total_deleted += result.get("points_deleted", 0)
                        total_users += 1
                print(f"[ECHO-CONSOLIDATION] \u2705 Terminé : {total_promoted} clusters promus en lvl2.")
                
                report_html = f"""
                <div style='line-height: 1.4;'>
                    <b><i class='bi bi-diagram-3 text-warning'></i> {html.escape(t('echo.portal.admin.consol.report_title', run_lang))}</b><br>
                    👤 <b>{html.escape(t('echo.portal.admin.consol.report_users', run_lang))}</b> : {total_users}<br>
                    🎯 <b>{html.escape(t('echo.portal.admin.consol.report_promoted', run_lang))}</b> : {total_promoted}<br>
                    🗑️ <b>{html.escape(t('echo.portal.admin.consol.report_purged', run_lang))}</b> : {total_deleted}
                </div>
                """
                save_maint_report(report_html)
            finally:
                MAINTENANCE_STATE["is_running"] = False
                MAINTENANCE_STATE["task_type"] = ""
                MAINTENANCE_STATE["status"] = ""
                MAINTENANCE_STATE["percent"] = 0
                MAINTENANCE_STATE["start_time"] = None
        threading.Thread(target=_run_consolidation, daemon=True).start()
        flash(t('echo.portal.admin.flash.consolidation_started', lang), 'info')
    elif action == 'docker_prune':
        def _docker_prune():
            freed_msg = ""
            if DOCKER_AVAILABLE:
                try:
                    client = docker.from_env()
                    total_reclaimed = 0
                    try:
                        res_img = client.api.prune_images(filters={'dangling': True})
                        if res_img and res_img.get('SpaceReclaimed'):
                            total_reclaimed += res_img['SpaceReclaimed']
                    except Exception as e:
                        print(f"[ECHO-PRUNE] Erreur API Docker prune_images: {e}")
                    try:
                        res_bld = client.api.prune_builds(all=True)
                        if res_bld and res_bld.get('SpaceReclaimed'):
                            total_reclaimed += res_bld['SpaceReclaimed']
                    except Exception as e:
                        print(f"[ECHO-PRUNE] Erreur API Docker prune_builds: {e}")
                    if total_reclaimed > 0:
                        freed_msg = f"Libéré: {total_reclaimed / 1024**2:.2f} MB"
                except Exception as e:
                    print(f"[ECHO-PRUNE] Erreur API Docker globale: {e}")
            try:
                subprocess.run(['apt-get', 'clean'], capture_output=True, timeout=30)
            except Exception:
                pass
            print(f"[ECHO-PRUNE] Terminé. {freed_msg}")
        threading.Thread(target=_docker_prune, daemon=True).start()
        flash(t('echo.portal.admin.flash.docker_prune_started', lang), 'info')
    elif action == 'restart':
        cid = request.form.get('container')
        if cid and DOCKER_AVAILABLE:
            try: docker.from_env().containers.get(cid).restart(); flash(t('echo.portal.admin.flash.restarted', lang), 'success')
            except Exception: pass
    elif action == 'delete_backup':
        f = request.form.get('filename')
        if f and os.path.exists(p := os.path.join(BACKUP_DIR, secure_filename(f))):
            os.remove(p)
            flash(t('echo.portal.admin.flash.deleted', lang), 'warning')
    elif action == 'restore':
        if MAINTENANCE_STATE.get("is_running"):
            flash(t('echo.portal.admin.flash.task_already_running', lang), 'warning')
            return redirect(url_for('index'))
        f = request.form.get('filename')
        if not f:
            flash(t('echo.portal.admin.flash.backup_name_missing', lang), 'danger')
            return redirect(url_for('index'))
        safe_fname = secure_filename(f)
        p = os.path.join(BACKUP_DIR, safe_fname)
        if not os.path.exists(p):
            flash(t('echo.portal.admin.flash.backup_not_found', lang), 'danger')
            return redirect(url_for('index'))

        is_enc = is_encrypted_backup_file(p) or p.endswith('.enc')
        backup_key = (request.form.get('backup_key') or '').strip()

        # Barrière 1 : clé obligatoire pour toute archive chiffrée (avant toute coupure de service)
        if is_enc and not backup_key:
            flash(t('echo.portal.admin.flash.restore_key_required', lang), 'danger')
            return redirect(url_for('index'))

        # Barrière 2 : validation instantanée de l'en-tête AEAD EBKP1 (< 2 ms)
        if is_enc and not verify_backup_key_file(p, backup_key):
            flash(t('echo.portal.admin.flash.restore_key_invalid', lang), 'danger')
            return redirect(url_for('index'))

        if not DOCKER_AVAILABLE:
            flash(t('echo.portal.admin.flash.docker_unavailable', lang), 'danger')
            return redirect(url_for('index'))

        staging_tar = None
        stopped_containers = []
        lock_acquired = False
        try:
            MAINTENANCE_STATE["is_running"] = True
            MAINTENANCE_STATE["task_type"] = "restore"
            MAINTENANCE_STATE["start_time"] = time.time()
            MAINTENANCE_STATE["percent"] = 10
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.js.restoring_archive", lang)
            lock_acquired = True

            # Barrière 3 : validation intégrale AEAD de tous les blocs + tar -tf avant arrêt/purge
            if is_enc:
                staging_tar = os.path.join(
                    BACKUP_DIR,
                    f".restore_staging_{os.getpid()}_{int(time.time())}.tar.xz",
                )
                decrypt_backup_file_to_path(p, staging_tar, backup_key)
                tar_source = staging_tar
            else:
                tar_source = p

            list_cmd = subprocess.run(['tar', '-tf', tar_source], capture_output=True, text=True, check=True)
            files_list = list_cmd.stdout.split('\n')
            norm_files = [m.lstrip('./') for m in files_list]

            # Barrière 4 : arrêt coordonné (dont echo-auth-manager), purge contrôlée et extraction
            client = docker.from_env()
            for c_name in (TARGET_CONTAINER, *BACKUP_AUX_CONTAINERS, *RESTORE_EXTRA_CONTAINERS):
                try:
                    c_obj = client.containers.get(c_name)
                    c_obj.stop()
                    stopped_containers.append(c_obj)
                except Exception:
                    pass

            env_recreate_required = False
            if any(m.startswith('app/backend/data') for m in norm_files):
                shutil.rmtree('/app/backend/data', ignore_errors=True)
                os.makedirs('/app/backend/data', exist_ok=True)
                shutil.rmtree('/qdrant/storage', ignore_errors=True)
                os.makedirs('/qdrant/storage', exist_ok=True)
                shutil.rmtree('/app/auth-data', ignore_errors=True)
                os.makedirs('/app/auth-data', exist_ok=True)
                if any(m.startswith('app/n8n-data') for m in norm_files):
                    shutil.rmtree(N8N_DATA_DIR, ignore_errors=True)
                    os.makedirs(N8N_DATA_DIR, exist_ok=True)
                if any(m.startswith('app/mcp_cache') for m in norm_files):
                    shutil.rmtree(MCP_CACHE_DIR, ignore_errors=True)
                    os.makedirs(MCP_CACHE_DIR, exist_ok=True)
                if any(m.startswith('backups/rclone') for m in norm_files):
                    shutil.rmtree(RCLONE_CONF_DIR, ignore_errors=True)
                    os.makedirs(RCLONE_CONF_DIR, mode=0o700, exist_ok=True)
                subprocess.run(
                    ['tar', '-xf', tar_source, '-C', '/', '--exclude=app/secrets', '--exclude=app/host_env'],
                    check=True,
                )
                env_recreate_required = _restore_host_secrets_and_check_env(client, tar_source, files_list)
            else:
                shutil.rmtree(OWUI_DATA_ROOT, ignore_errors=True)
                os.makedirs(OWUI_DATA_ROOT, exist_ok=True)
                subprocess.run(['tar', '-xf', tar_source, '-C', OWUI_DATA_ROOT], check=True)

            update_system_schedules()
            flash_msg = (
                t('echo.portal.admin.flash.restore_env_changed', lang)
                if env_recreate_required
                else t('echo.portal.admin.flash.restore_done', lang)
            )
            flash(flash_msg, 'warning' if env_recreate_required else 'success')
            badge_cls = 'text-warning' if env_recreate_required else 'text-success'
            save_maint_report(f"""
            <div style='line-height: 1.45;'>
                <b class='{badge_cls}'><i class='bi bi-arrow-counterclockwise'></i> {html.escape(t('echo.portal.admin.restore_modal.title', lang))}</b><br>
                📦 <b>{html.escape(t('echo.portal.admin.backup.report_archive', lang))}</b> : <code>{html.escape(safe_fname)}</code><br>
                <span class='{badge_cls} x-small'>{html.escape(flash_msg)}</span>
            </div>
            """)
        except Exception as e:
            err_msg = t('echo.portal.admin.flash.restore_error', lang, err=e)
            flash(err_msg, 'danger')
            save_maint_report(f"""
            <div style='line-height: 1.45;'>
                <b class='text-danger'><i class='bi bi-exclamation-triangle-fill'></i> {html.escape(t('echo.portal.admin.restore_modal.title', lang))}</b><br>
                📦 <b>{html.escape(t('echo.portal.admin.backup.report_archive', lang))}</b> : <code>{html.escape(safe_fname)}</code><br>
                <span class='text-danger x-small'>{html.escape(err_msg)}</span>
            </div>
            """)
        finally:
            if staging_tar and os.path.exists(staging_tar):
                try:
                    os.remove(staging_tar)
                except OSError:
                    pass
            already_restarted = set()
            priority_order = {'echo-auth-manager': 0, 'echo-qdrant': 1}
            ordered_stopped = sorted(
                stopped_containers,
                key=lambda c: priority_order.get(getattr(c, 'name', ''), 10),
            )
            for c_obj in ordered_stopped:
                try:
                    c_obj.start()
                    already_restarted.add(getattr(c_obj, 'name', ''))
                except Exception:
                    pass
            if stopped_containers:
                try:
                    client_hr = docker.from_env()
                    skip_names = already_restarted | {'echo-admin-manager'}
                    for hr_cont in client_hr.containers.list(filters={'label': 'echo.hot-reload=true'}):
                        if getattr(hr_cont, 'name', '') not in skip_names:
                            try:
                                hr_cont.restart(timeout=10)
                            except Exception:
                                pass
                except Exception:
                    pass
            if 'echo-auth-manager' in already_restarted:
                _wait_container_http_ready("http://echo-auth-manager:8000/login", timeout_sec=15.0)
            if lock_acquired:
                MAINTENANCE_STATE["is_running"] = False
                MAINTENANCE_STATE["task_type"] = ""
                MAINTENANCE_STATE["status"] = ""
                MAINTENANCE_STATE["percent"] = 0
                MAINTENANCE_STATE["start_time"] = None
    return redirect(url_for('index'))

@app.route('/action/user_role/<user_id>', methods=['POST'])
def update_user_role(user_id):
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    new_role = request.form.get('new_role')
    if new_role not in ['admin', 'user']:
        flash(t('echo.portal.admin.flash.invalid_role', lang), 'danger')
        return redirect(url_for('index'))
        
    try:
        with open_sqlite_db(WEBUI_DB_PATH) as conn:
            user = conn.execute("SELECT email, role FROM user WHERE id = ?", (user_id,)).fetchone()
            if not user:
                flash(t('echo.portal.admin.flash.user_not_found', lang), 'danger')
                return redirect(url_for('index'))
                
            email, current_role = user[0], user[1]
            if email.endswith('@echo.local'):
                flash(t('echo.portal.admin.flash.system_account_forbidden', lang), 'danger')
                return redirect(url_for('index'))
                
            if current_role == 'admin' and new_role == 'user':
                admins = conn.execute("SELECT email FROM user WHERE role = 'admin'").fetchall()
                human_admins = [a[0] for a in admins if not a[0].endswith('@echo.local')]
                if len(human_admins) <= 1 and email in human_admins:
                    flash(t('echo.portal.admin.flash.last_admin_demote', lang), 'danger')
                    return redirect(url_for('index'))
            
            conn.execute("UPDATE user SET role = ? WHERE id = ?", (new_role, user_id))
            conn.commit()
            flash(t('echo.portal.admin.flash.role_updated', lang, email=email, role=new_role), "success")
    except Exception as e:
        flash(t('echo.portal.admin.flash.role_update_error', lang, err=e), 'danger')
        
    return redirect(url_for('index'))

@app.route('/action/auth_reset/<user_id>', methods=['POST'])
def auth_reset_user(user_id):
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    if not os.path.exists(WEBUI_DB_PATH):
        flash(t('echo.portal.admin.flash.ssot_unreachable', lang), 'danger')
        return redirect(url_for('index'))
    try:
        with open_sqlite_db(WEBUI_DB_PATH, readonly=True, timeout=10.0) as conn:
            user = conn.execute("SELECT name, email FROM user WHERE id = ?", (user_id,)).fetchone()
        if user and (user[1].endswith('@echo.local') or user[0] in ['admin', 'install-stack']):
            flash(t('echo.portal.admin.flash.system_account_strict_forbidden', lang), 'danger')
            return redirect(url_for('index'))
    except Exception as e:
        flash(t('echo.portal.admin.flash.ssot_check_error', lang, err=e), 'danger')
        return redirect(url_for('index'))

    safe_uid = secure_filename(user_id)
    if HAS_ECHO_LIBS:
        db_path = get_echo_identity_db_path(user_id)
    else:
        db_path = os.path.join(ECHO_USERS_ROOT, safe_uid, 'identity.db')
    purged_any = False
    if os.path.exists(db_path):
        try:
            def _purge_identity_tables(db_conn):
                tbls = {r[0] for r in db_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "auth_data" in tbls:
                    db_conn.execute("DELETE FROM auth_data")
                if "identity_vault" in tbls:
                    db_conn.execute("DELETE FROM identity_vault")
                if "engine_credentials" in tbls:
                    db_conn.execute("DELETE FROM engine_credentials")
                db_conn.commit()

            if HAS_ECHO_LIBS:
                with closing(open_db(db_path, timeout=5.0)) as conn:
                    _purge_identity_tables(conn)
            else:
                with open_sqlite_db(db_path, timeout=5.0) as conn:
                    _purge_identity_tables(conn)
            purged_any = True
        except Exception as e:
            flash(t('echo.portal.admin.flash.identity_purge_error', lang, err=e), 'danger')
            return redirect(url_for('index'))

    user_dir = os.path.dirname(db_path)
    if os.path.isdir(user_dir):
        engine_db_re = re.compile(r"^engine-[a-z0-9][a-z0-9_-]*\.db(?:-wal|-shm)?$")
        try:
            for entry in os.scandir(user_dir):
                if entry.is_file() and engine_db_re.match(entry.name):
                    try:
                        os.remove(entry.path)
                        purged_any = True
                    except OSError:
                        pass
        except OSError:
            pass

    # Purge synchrone du cache MCP persistant (MSAL tokens, etc.) pour cet utilisateur
    if os.path.exists(MCP_CACHE_DIR):
        try:
            for srv_entry in os.scandir(MCP_CACHE_DIR):
                if srv_entry.is_dir():
                    user_cache_dir = os.path.join(srv_entry.path, safe_uid)
                    if os.path.exists(user_cache_dir):
                        shutil.rmtree(user_cache_dir, ignore_errors=True)
                        purged_any = True
        except Exception as e:
            print(f"[ECHO-AUTH-RESET] Erreur purge MCP cache ({safe_uid}): {e}")

    if purged_any or os.path.exists(db_path):
        flash(t('echo.portal.admin.flash.identity_purged', lang), 'success')
    else:
        flash(t('echo.portal.admin.flash.identity_not_found', lang), 'danger')
    return redirect(url_for('index'))

@app.route('/action/rclone/create', methods=['POST'])
def action_rclone_create():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    try:
        os.makedirs(RCLONE_CONF_DIR, mode=0o700, exist_ok=True)
        remote_name = secure_filename(request.form.get('remote_name', '').strip())
        if not remote_name:
            raise ValueError(t("echo.portal.admin.err.rclone_invalid_name", lang))
        provider = request.form.get('provider')
        if provider not in ('drive', 's3', 'webdav'):
            raise ValueError(t("echo.portal.admin.err.rclone_unsupported_provider", lang, provider=provider))

        cfg = configparser.ConfigParser(interpolation=None)
        if os.path.exists(RCLONE_CONF_PATH):
            cfg.read(RCLONE_CONF_PATH, encoding='utf-8')

        section = {'type': provider}

        if provider == 'drive':
            sa_file = request.files.get('drive_sa_file')
            raw_token = request.form.get('drive_token', '').strip()
            root_folder_id = request.form.get('drive_root_folder_id', '').strip()
            if sa_file and sa_file.filename:
                sf = os.path.join(RCLONE_CONF_DIR, f"{remote_name}_sa.json")
                sa_file.save(sf)
                os.chmod(sf, 0o600)
                section['service_account_file'] = sf
            elif raw_token:
                # Nettoyage des sauts de ligne (\r\n) injectés par le copier-coller PowerShell
                flat_token = re.sub(r'[\r\n]+', '', raw_token)
                start_idx = flat_token.find('{')
                end_idx = flat_token.rfind('}')
                if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
                    raise ValueError(t("echo.portal.admin.err.rclone_token_no_json", lang))
                try:
                    parsed_token = json.loads(flat_token[start_idx:end_idx + 1])
                except Exception as je:
                    raise ValueError(t("echo.portal.admin.err.rclone_token_malformed", lang, err=je))
                section['token'] = json.dumps(parsed_token, separators=(',', ':'))
            else:
                raise ValueError(t("echo.portal.admin.err.rclone_drive_cred_required", lang))
            if root_folder_id:
                section['root_folder_id'] = root_folder_id
            section['scope'] = 'drive'

        elif provider == 's3':
            section['provider'] = request.form.get('s3_provider', 'AWS')
            section['access_key_id'] = request.form.get('s3_access_key', '').strip()
            section['secret_access_key'] = request.form.get('s3_secret_key', '').strip()
            s3_reg = request.form.get('s3_region', '').strip()
            if s3_reg: section['region'] = s3_reg
            ep = request.form.get('s3_endpoint', '').strip()
            if ep: section['endpoint'] = ep
            section['env_auth'] = 'false'

        elif provider == 'webdav':
            section['url'] = request.form.get('webdav_url', '').strip()
            section['vendor'] = request.form.get('webdav_vendor', 'other')
            section['user'] = request.form.get('webdav_user', '').strip()
            raw_pass = request.form.get('webdav_pass', '')
            if raw_pass:
                obs = subprocess.run(['rclone', 'obscure', raw_pass], capture_output=True, text=True, timeout=10)
                if obs.returncode != 0:
                    raise ValueError(t("echo.portal.admin.err.rclone_obscure_failed", lang, err=obs.stderr))
                section['pass'] = obs.stdout.strip()

        cfg[remote_name] = section
        with open(RCLONE_CONF_PATH, 'w', encoding='utf-8') as f:
            cfg.write(f)
        os.chmod(RCLONE_CONF_PATH, 0o600)
        sets = load_settings()
        if not sets.get('rclone_remote'):
            save_settings({'rclone_remote': f"{remote_name}:ECHO_Backups"})
        flash(t("echo.portal.admin.flash.rclone_created", lang, name=remote_name), 'success')

    except subprocess.TimeoutExpired:
        flash(t("echo.portal.admin.flash.rclone_timeout", lang), 'danger')
    except Exception as e:
        flash(t("echo.portal.admin.flash.generic_error", lang, err=e), 'danger')
    return redirect(url_for('index'))

@app.route('/action/rclone/delete', methods=['POST'])
def action_rclone_delete():
    """Supprime un profil Rclone de la configuration."""
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    try:
        remote_name = request.form.get('remote_name', '').strip()
        if not remote_name:
            raise ValueError(t("echo.portal.admin.err.rclone_invalid_name", lang))
        # Sécurité : interdire la suppression du profil actuellement utilisé
        sets = load_settings()
        active_remote = sets.get('rclone_remote', '')
        if active_remote and active_remote.startswith(f"{remote_name}:"):
            flash(t("echo.portal.admin.flash.rclone_in_use", lang, name=remote_name), 'warning')
            return redirect(url_for('index'))
        # Suppression via rclone
        res = subprocess.run(
            ['rclone', '--config', RCLONE_CONF_PATH, 'config', 'delete', remote_name],
            capture_output=True, text=True, timeout=10
        )
        if res.returncode == 0:
            # Nettoyage du fichier Service Account JSON associé s'il existe
            sa_path = os.path.join(RCLONE_CONF_DIR, f"{remote_name}_sa.json")
            if os.path.exists(sa_path): os.remove(sa_path)
            flash(t("echo.portal.admin.flash.rclone_deleted", lang, name=remote_name), 'success')
        else:
            flash(t("echo.portal.admin.flash.rclone_error", lang, err=res.stderr), 'danger')
    except Exception as e:
        flash(t("echo.portal.admin.flash.generic_error", lang, err=e), 'danger')
    return redirect(url_for('index'))

@app.route('/settings', methods=['POST'])
def save_settings_route():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    c_mode = request.form.get('cleanup_mode', "count")
    c_val = max(1, int(request.form.get('cleanup_value', 5)))
    save_settings({
        "auto_backup": 'auto_backup' in request.form,
        "auto_cleanup": True,
        "interval_days": max(1, int(request.form.get('interval_days', 1))),
        "backup_time": request.form.get('backup_time', "03:00"),
        "cleanup_mode": c_mode,
        "cleanup_value": c_val
    })
    # Application immédiate de la politique de rétention sur les archives existantes
    try:
        files = sorted(
            (f for f in glob.glob(f"{BACKUP_DIR}/echo_backup_*.tar.*") if not f.endswith('.part')),
            key=os.path.getmtime,
        )
        if c_mode == 'count':
            while len(files) > c_val:
                os.remove(files.pop(0))
        elif c_mode == 'days':
            cut = time.time() - (c_val * 86400)
            for f in files:
                if os.path.getmtime(f) < cut:
                    os.remove(f)
    except Exception:
        pass
    flash(t('echo.portal.admin.flash.backup_settings_updated', lang), 'success')
    return redirect(url_for('index'))

@app.route('/settings/external_backup', methods=['POST'])
def save_ext_backup_route():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    rm_name = request.form.get("rclone_remote_name", "").strip()
    rm_sub = request.form.get("rclone_subpath", "").strip()
    full_remote = f"{rm_name}:{rm_sub}" if rm_name else ""
    
    save_settings({
        "ext_mode": request.form.get("ext_mode", "local"),
        "sftp_host": request.form.get("sftp_host", ""),
        "sftp_port": request.form.get("sftp_port", "22"),
        "sftp_user": request.form.get("sftp_user", ""),
        "sftp_pass": request.form.get("sftp_pass", ""),
        "sftp_path": request.form.get("sftp_path", "/backups/echo"),
        "rclone_remote": full_remote,
        "ext_cleanup_mode": request.form.get("ext_cleanup_mode", "count"),
        "ext_cleanup_value": int(request.form.get("ext_cleanup_value", 5))
    })
    flash(t('echo.portal.admin.flash.ext_backup_updated', lang), 'success')
    return redirect(url_for('index'))

@app.route('/settings/maintenance', methods=['POST'])
def update_maint():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    c = load_maint_config()
    c["cleanup_hour"] = request.form.get("cleanup_hour", "03:00")

    
    if "memory_ttl" not in c: c["memory_ttl"] = {}
    c["memory_ttl"]["lvl1"] = max(0, int(request.form.get("ttl_lvl1", 30)))
    c["memory_ttl"]["lvl2"] = max(0, int(request.form.get("ttl_lvl2", 60)))
    c["memory_ttl"]["lvl3"] = max(0, int(request.form.get("ttl_lvl3", 180)))
    c["memory_ttl"]["lvl4"] = max(0, int(request.form.get("ttl_lvl4", 365)))
    c["memory_ttl"]["lvl5"] = max(0, int(request.form.get("ttl_lvl5", 540)))

    # Paramètres de consolidation (exposés dans l'UI)
    c.setdefault("consolidation", DEFAULT_MAINT_CONFIG["consolidation"].copy())
    c["consolidation"]["trigger_threshold"] = int(request.form.get("consol_threshold", 10))
    c["consolidation"]["min_cluster_size"]   = int(request.form.get("consol_min_cluster", 3))
    c["consolidation"]["similarity_threshold"] = float(request.form.get("consol_similarity", 0.75))
    
    c["purge_orphaned_chats"] = 'purge_orphaned_chats' in request.form
    c["purge_dead_branches"] = 'purge_dead_branches' in request.form
    c["purge_orphaned_users"] = 'purge_orphaned_users' in request.form
    c["exempt_styles_ttl"] = 'exempt_styles_ttl' in request.form

    obs_profile = normalize_observability_profile_name(request.form.get("observability_profile"))
    c.setdefault("observability", {})
    c["observability"]["profile"] = obs_profile

    ok = save_maint_config(c)
    update_system_schedules()
    if ok:
        if request.form.get("submit_action") == "run":
            threading.Thread(
                target=run_semantic_pruning,
                kwargs={'lang': lang},
                daemon=True,
            ).start()
            flash(t('echo.portal.admin.flash.maint_saved_and_run', lang), 'info')
        else:
            flash(t('echo.portal.admin.flash.maint_updated', lang), 'success')
    else:
        flash(t('echo.portal.admin.flash.maint_write_error', lang), 'danger')
    return redirect(url_for('index'))

@app.route('/action/security/passwd', methods=['POST'])
def passwd_change():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    u = session.get('username')
    new_p, conf_p = request.form.get('new_password'), request.form.get('confirm_password')
    if new_p != conf_p:
        flash(t('echo.portal.admin.flash.passwords_mismatch', lang), 'danger')
    else:
        ok, msg = change_system_password(u, request.form.get('current_password'), new_p, lang=lang)
        flash(f'✅ {msg}' if ok else f'❌ {msg}', 'success' if ok else 'danger')
    return redirect(url_for('index'))

def _normalize_gender(val) -> str:
    """Normalise un code genre vers 'M', 'F' ou 'X' (défaut 'X')."""
    v = (str(val) if val is not None else "").strip().upper()
    return v if v in ("M", "F", "X") else "X"


def _ensure_auth_users_schema(conn) -> None:
    """Garantit la présence de la table users et de ses colonnes de migration."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS users ("
        "email TEXT PRIMARY KEY, name TEXT, gender TEXT DEFAULT 'X', "
        "pass_hash TEXT, totp_secret TEXT, security_question TEXT, "
        "security_answer_hash TEXT, must_enroll INTEGER DEFAULT 1, "
        "temp_pass_expires INTEGER DEFAULT 0, last_enrollment INTEGER DEFAULT 0, "
        "failed_attempts INTEGER DEFAULT 0, last_attempt_at INTEGER DEFAULT 0, "
        "locked_until INTEGER DEFAULT 0)"
    )
    for col_name, col_type in (
        ("gender", "TEXT DEFAULT 'X'"),
        ("temp_pass_expires", "INTEGER DEFAULT 0"),
        ("last_enrollment", "INTEGER DEFAULT 0"),
        ("failed_attempts", "INTEGER DEFAULT 0"),
        ("last_attempt_at", "INTEGER DEFAULT 0"),
        ("locked_until", "INTEGER DEFAULT 0"),
    ):
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_type}")
        except sqlite3.OperationalError:
            pass


def _get_auth_user_quota(conn) -> tuple[int, int, bool]:
    """Retourne (count, max_users, reached) pour la table users SSO."""
    row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
    count = int(row[0]) if row else 0
    reached = MAX_ECHO_USERS > 0 and count >= MAX_ECHO_USERS
    return count, MAX_ECHO_USERS, reached


@app.route('/api/auth/quota', methods=['GET'])
def api_auth_quota():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401
    if not os.path.exists("/app/auth-data/auth.db"):
        return jsonify({
            "count": 0,
            "max_users": MAX_ECHO_USERS,
            "reached": False,
        })
    try:
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            _ensure_auth_users_schema(conn)
            count, max_users, reached = _get_auth_user_quota(conn)
        return jsonify({
            "count": count,
            "max_users": max_users,
            "reached": reached,
        })
    except Exception:
        return jsonify({
            "count": 0,
            "max_users": MAX_ECHO_USERS,
            "reached": False,
        })


@app.route('/api/auth/users')
def auth_users():
    if not session.get('logged_in'): return jsonify([])
    try:
        owui_names = {}
        try:
            if os.path.exists(WEBUI_DB_PATH):
                with open_sqlite_db(WEBUI_DB_PATH, readonly=True) as conn2:
                    for r in conn2.execute("SELECT email, name FROM user").fetchall():
                        owui_names[r[0]] = r[1]
        except Exception:
            pass
        
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            _ensure_auth_users_schema(conn)
            users = conn.execute("SELECT email, must_enroll, temp_pass_expires, last_enrollment, name, failed_attempts, locked_until, gender FROM users").fetchall()
            
            now_ts = int(time.time())
            result = []
            for u in users:
                display_name = owui_names.get(u[0]) or u[4]
                failed_att = int(u[5] or 0)
                locked_val = int(u[6] or 0)
                if locked_val > 0 and locked_val <= now_ts:
                    locked_val = 0
                    failed_att = 0
                result.append({
                    "email": u[0],
                    "status": "Pending" if u[1] else "Active",
                    "expires": u[2],
                    "last_enrollment": u[3],
                    "name": display_name,
                    "failed_attempts": failed_att,
                    "locked_until": locked_val,
                    "gender": _normalize_gender(u[7] if len(u) > 7 else "X"),
                })
            return jsonify(result)
    except Exception: return jsonify([])

@app.route('/action/auth/create', methods=['POST'])
def auth_create_user():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    email = request.form.get('email', '').strip()
    name = request.form.get('name', '').strip()
    gender = _normalize_gender(request.form.get('gender'))
    if not email or not name or (email.endswith('@echo.local') and email != SYSTEM_ADMIN_EMAIL):
        flash(t("echo.portal.admin.flash.auth_name_email_required", lang), "danger")
        return redirect(url_for('index'))
    
    temp_pwd = generate_complex_temp_password()
    settings = get_auth_settings()
    hours = int(settings.get("temp_pass_hours", 24))
    expire_timestamp = int(time.time()) + (hours * 3600)
    
    try:
        pass_hash = argon2.hash(temp_pwd)
        os.makedirs("/app/auth-data", exist_ok=True)
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            _ensure_auth_users_schema(conn)
            exists = conn.execute(
                "SELECT 1 FROM users WHERE lower(email) = lower(?)",
                (email,),
            ).fetchone()
            _, max_users, reached = _get_auth_user_quota(conn)
            if not exists and reached:
                flash(
                    t("echo.portal.admin.flash.user_cap_reached", lang, max=max_users),
                    "danger",
                )
                return redirect(url_for('index'))
            conn.execute("INSERT INTO users (email, name, gender, pass_hash, must_enroll, temp_pass_expires) VALUES (?, ?, ?, ?, 1, ?)", (email, name, gender, pass_hash, expire_timestamp))
            conn.commit()
        expire_str = datetime.datetime.fromtimestamp(expire_timestamp).strftime('%Y-%m-%d %H:%M')
        flash(
            t(
                "echo.portal.admin.flash.user_created",
                lang,
                email=email,
                hours=hours,
                expires=expire_str,
                pwd=html.escape(temp_pwd),
            ),
            "success",
        )
    except sqlite3.IntegrityError:
        flash(t("echo.portal.admin.flash.user_already_exists", lang, email=email), "warning")
    except Exception as e:
        flash(t("echo.portal.admin.flash.auth_create_error", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/action/auth/import', methods=['POST'])
def auth_import_users():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    try:
        with open_sqlite_db(WEBUI_DB_PATH, readonly=True) as conn:
            webui_users = conn.execute("SELECT email, name FROM user").fetchall()
        
        imported = 0
        already_exist = 0
        skipped_quota = 0
        os.makedirs("/app/auth-data", exist_ok=True)
        settings = get_auth_settings()
        expire_timestamp = int(time.time()) + (int(settings.get("temp_pass_hours", 24)) * 3600)
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            _ensure_auth_users_schema(conn)
            current_count, max_users, _ = _get_auth_user_quota(conn)
            for (email, name) in webui_users:
                if email.endswith('@echo.local'):
                    continue
                if conn.execute(
                    "SELECT email FROM users WHERE lower(email)=lower(?)",
                    (email,),
                ).fetchone():
                    if name:
                        conn.execute(
                            "UPDATE users SET name = ? WHERE lower(email) = "
                            "lower(?) AND (name IS NULL OR name = '' OR "
                            "name != ?)",
                            (name, email, name),
                        )
                    already_exist += 1
                elif max_users > 0 and current_count >= max_users:
                    skipped_quota += 1
                else:
                    pass_hash = argon2.hash("ECHO_IMPORTED_PENDING_RESET")
                    if not name: name = email.split('@')[0]
                    conn.execute("INSERT INTO users (email, name, pass_hash, must_enroll, temp_pass_expires) VALUES (?, ?, ?, 1, ?)", (email, name, pass_hash, expire_timestamp))
                    imported += 1
                    current_count += 1
            conn.commit()

        if skipped_quota > 0:
            flash(
                t(
                    "echo.portal.admin.flash.import_partial_quota",
                    lang,
                    imported=imported,
                    existing=already_exist,
                    skipped=skipped_quota,
                    max=max_users,
                ),
                "warning",
            )
        else:
            flash(
                t(
                    "echo.portal.admin.flash.import_success",
                    lang,
                    imported=imported,
                    existing=already_exist,
                ),
                "success",
            )
    except Exception as e:
        flash(t("echo.portal.admin.flash.import_error", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/action/auth/import_admin', methods=['POST'])
def auth_import_admin():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    try:
        with open_sqlite_db(WEBUI_DB_PATH, readonly=True) as conn:
            user_exists = conn.execute("SELECT email FROM user WHERE email=?", (SYSTEM_ADMIN_EMAIL,)).fetchone()
        
        if not user_exists:
            flash(t("echo.portal.admin.flash.sys_admin_not_in_owui", lang, email=SYSTEM_ADMIN_EMAIL), "warning")
            return redirect(url_for('index'))
            
        os.makedirs("/app/auth-data", exist_ok=True)
        settings = get_auth_settings()
        hours = int(settings.get("temp_pass_hours", 24))
        expire_timestamp = int(time.time()) + (hours * 3600)
        
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            _ensure_auth_users_schema(conn)
            
            if conn.execute(
                "SELECT email FROM users WHERE lower(email)=lower(?)",
                (SYSTEM_ADMIN_EMAIL,),
            ).fetchone():
                flash(t("echo.portal.admin.flash.sys_admin_already_in_sso", lang, email=SYSTEM_ADMIN_EMAIL), "info")
            else:
                _, max_users, reached = _get_auth_user_quota(conn)
                if reached:
                    flash(
                        t(
                            "echo.portal.admin.flash.sys_admin_quota_reached",
                            lang,
                            email=SYSTEM_ADMIN_EMAIL,
                            max=max_users,
                        ),
                        "danger",
                    )
                    return redirect(url_for('index'))
                temp_pwd = generate_complex_temp_password()
                pass_hash = argon2.hash(temp_pwd)
                sys_name = t("echo.portal.admin.sys_admin_display_name", lang)
                conn.execute("INSERT INTO users (email, name, pass_hash, must_enroll, temp_pass_expires) VALUES (?, ?, ?, 1, ?)", (SYSTEM_ADMIN_EMAIL, sys_name, pass_hash, expire_timestamp))
                conn.commit()
                expire_str = datetime.datetime.fromtimestamp(expire_timestamp).strftime('%Y-%m-%d %H:%M')
                flash(
                    t(
                        "echo.portal.admin.flash.sys_admin_imported",
                        lang,
                        email=SYSTEM_ADMIN_EMAIL,
                        hours=hours,
                        expires=expire_str,
                        pwd=html.escape(temp_pwd),
                    ),
                    "success",
                )
                
    except Exception as e:
        flash(t("echo.portal.admin.flash.import_admin_error", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/action/auth/rename', methods=['POST'])
def auth_rename_user():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    email = request.form.get('email', '').strip()
    name = request.form.get('name', '').strip()
    if not email:
        return redirect(url_for('index'))
    try:
        # 1. Mise à jour dans le SSO
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            conn.execute("UPDATE users SET name = ? WHERE email = ?", (name if name else None, email))
            
        # 2. Mise à jour synchrone dans Open WebUI
        try:
            if os.path.exists(WEBUI_DB_PATH):
                with open_sqlite_db(WEBUI_DB_PATH) as conn2:
                    conn2.execute("UPDATE user SET name = ? WHERE email = ?", (name if name else "", email))
        except Exception:
            pass
            
        flash(t("echo.portal.admin.flash.user_renamed", lang, email=email), "success")
    except Exception as e:
        flash(t("echo.portal.admin.flash.global_db_error", lang, err=str(e)), "danger")
    return redirect(url_for('index'))


@app.route('/action/auth/gender', methods=['POST'])
def auth_gender_user():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or request.form.get('email') or '').strip()
    raw_gender = data.get('gender') if 'gender' in data else request.form.get('gender')
    gender = _normalize_gender(raw_gender)
    if not email:
        return redirect(url_for('index'))
    try:
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            _ensure_auth_users_schema(conn)
            conn.execute("UPDATE users SET gender = ? WHERE email = ?", (gender, email))
            conn.commit()
        flash(t("echo.portal.admin.flash.user_gender_updated", lang, email=email, gender=gender), "success")
    except Exception as e:
        flash(t("echo.portal.admin.flash.global_db_error", lang, err=str(e)), "danger")
    return redirect(url_for('index'))

@app.route('/action/auth/reset', methods=['POST'])
def auth_reset_mfa():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    email = request.form.get('email', '').strip()
    temp_pwd = generate_complex_temp_password()
    settings = get_auth_settings()
    hours = int(settings.get("temp_pass_hours", 24))
    expire_timestamp = int(time.time()) + (hours * 3600)
    try:
        pass_hash = argon2.hash(temp_pwd)
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            try: conn.execute("ALTER TABLE users ADD COLUMN temp_pass_expires INTEGER DEFAULT 0")
            except: pass
            try: conn.execute("ALTER TABLE users ADD COLUMN last_enrollment INTEGER DEFAULT 0")
            except: pass
            try: conn.execute("ALTER TABLE users ADD COLUMN failed_attempts INTEGER DEFAULT 0")
            except: pass
            try: conn.execute("ALTER TABLE users ADD COLUMN last_attempt_at INTEGER DEFAULT 0")
            except: pass
            try: conn.execute("ALTER TABLE users ADD COLUMN locked_until INTEGER DEFAULT 0")
            except: pass
            conn.execute("UPDATE users SET pass_hash=?, totp_secret=NULL, security_question=NULL, security_answer_hash=NULL, must_enroll=1, temp_pass_expires=?, last_enrollment=0, failed_attempts=0, last_attempt_at=0, locked_until=0 WHERE email=?", (pass_hash, expire_timestamp, email))
            conn.execute("DELETE FROM sessions WHERE email=?", (email,))
            conn.commit()
        expire_str = datetime.datetime.fromtimestamp(expire_timestamp).strftime('%Y-%m-%d %H:%M')
        flash(
            t(
                "echo.portal.admin.flash.mfa_reset",
                lang,
                email=email,
                hours=hours,
                expires=expire_str,
                pwd=html.escape(temp_pwd),
            ),
            "warning",
        )
    except Exception as e:
        flash(t("echo.portal.admin.flash.short_error", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/action/auth/settings', methods=['POST'])
def auth_settings_save():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    try:
        settings = get_auth_settings()
        settings["pwd_min_length"] = int(request.form.get("pwd_min_length", 12))
        settings["pwd_require_upper"] = request.form.get("pwd_require_upper") == "on"
        settings["pwd_require_lower"] = request.form.get("pwd_require_lower") == "on"
        settings["pwd_require_digit"] = request.form.get("pwd_require_digit") == "on"
        settings["pwd_require_special"] = request.form.get("pwd_require_special") == "on"
        settings["temp_pass_hours"] = int(request.form.get("temp_pass_hours", 24))
        settings["totp_tolerance"] = int(request.form.get("totp_tolerance", 1))
        untrusted_val = int(request.form.get("untrusted_session_timeout", 24))
        settings["untrusted_session_timeout"] = untrusted_val if untrusted_val in (1, 2, 4, 8, 12, 24) else 24
        trusted_val = int(request.form.get("session_timeout", 2160))
        settings["session_timeout"] = trusted_val if trusted_val in (168, 720, 2160, 4380, 8760, 0) else 2160
        retry_delay = int(request.form.get("login_retry_delay_sec", 5))
        settings["login_retry_delay_sec"] = retry_delay if retry_delay in (0, 5, 10, 20) else 5
        max_att = int(request.form.get("unenrolled_max_attempts", 5))
        settings["unenrolled_max_attempts"] = max(1, min(20, max_att))
        lockout_min = int(request.form.get("unenrolled_lockout_min", 10))
        settings["unenrolled_lockout_min"] = lockout_min if lockout_min in (-1, 1, 3, 10, 60, 180, 1440) else 10
        
        if save_auth_settings(settings):
            flash(t("echo.portal.admin.flash.sso_settings_saved", lang), "success")
        else:
            flash(t("echo.portal.admin.flash.settings_save_error", lang), "danger")
    except Exception as e:
        flash(t("echo.portal.admin.flash.save_exception", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/action/auth/disable', methods=['POST'])
def auth_disable_user():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    email = request.form.get('email', '').strip()
    try:
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            conn.execute("DELETE FROM users WHERE email=?", (email,))
            conn.execute("DELETE FROM sessions WHERE email=?", (email,))
            conn.commit()
        if email == SYSTEM_ADMIN_EMAIL:
            flash(t("echo.portal.admin.flash.sso_disabled_sysadmin", lang, email=email), "warning")
        else:
            flash(t("echo.portal.admin.flash.sso_disabled_user", lang, email=email), "warning")
    except Exception as e:
        flash(t("echo.portal.admin.flash.disable_error", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/api/auth/sessions', methods=['GET'])
def api_auth_sessions():
    if not session.get('logged_in'): return jsonify({"error": "Unauthorized"}), 401
    lang = get_portal_lang()
    try:
        now = int(time.time())
        sessions_dict = {}
        with open_sqlite_db("/app/auth-data/auth.db", readonly=True, row_factory=sqlite3.Row) as conn:
            for row in conn.execute("SELECT * FROM sessions ORDER BY created_at DESC"):
                s = dict(row)
                sid = s['session_id']
                if sid in sessions_dict:
                    existing_ips = sessions_dict[sid].get('ip_address') or ''
                    new_ip = s.get('ip_address') or ''
                    if new_ip and new_ip not in [ip.strip() for ip in existing_ips.split(',')]:
                        if existing_ips:
                            sessions_dict[sid]['ip_address'] = existing_ips + ", " + new_ip
                        else:
                            sessions_dict[sid]['ip_address'] = new_ip
                else:
                    is_trusted = bool(s.get('is_trusted', 0))
                    exp_at = s.get('expires_at')
                    if exp_at is None and not is_trusted:
                        exp_at = int(s['created_at']) + 86400
                    s['is_trusted'] = is_trusted
                    s['expires_at'] = int(exp_at) if exp_at is not None else None
                    s['created_dt'] = datetime.datetime.fromtimestamp(s['created_at']).strftime('%Y-%m-%d %H:%M')
                    s['expires_dt'] = (
                        datetime.datetime.fromtimestamp(exp_at).strftime('%Y-%m-%d %H:%M:%S')
                        if exp_at is not None
                        else t("echo.portal.admin.session.eternal", lang)
                    )
                    s['time_remaining_sec'] = (int(exp_at) - now) if exp_at is not None else None
                    sessions_dict[sid] = s
        return jsonify({"sessions": list(sessions_dict.values())})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/action/auth/session/revoke', methods=['POST'])
def auth_revoke_session():
    if not session.get('logged_in'): return jsonify({"error": "Unauthorized"}), 401
    try:
        data = request.get_json()
        if not data or 'session_id' not in data:
            return jsonify({"error": "Missing session_id"}), 400
        session_id = data['session_id']
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
            conn.commit()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/action/auth/session/revoke_all', methods=['POST'])
def auth_revoke_all_sessions():
    if not session.get('logged_in'): return jsonify({"error": "Unauthorized"}), 401
    try:
        with open_sqlite_db("/app/auth-data/auth.db") as conn:
            conn.execute("DELETE FROM sessions")
            conn.commit()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/action/auth/delete', methods=['POST'])
def auth_delete_user():
    if not session.get('logged_in'): return redirect(url_for('index'))
    lang = get_portal_lang()
    email = request.form.get('email', '').strip()
    
    if email == SYSTEM_ADMIN_EMAIL or email.endswith('@echo.local'):
        flash(t("echo.portal.admin.flash.sys_delete_forbidden", lang), "danger")
        return redirect(url_for('index'))

    if not os.path.exists(WEBUI_DB_PATH):
        flash(t("echo.portal.admin.flash.webui_db_unreachable", lang), "danger")
        return redirect(url_for('index'))

    try:
        uid = None
        # 1. Transaction SSoT prioritaire sur webui.db (Fail-Closed : si webui.db est verrouillée/injoignable, aucune action)
        with open_sqlite_db(WEBUI_DB_PATH, timeout=10.0) as conn_owui:
            u_row = conn_owui.execute("SELECT id, role FROM user WHERE email=?", (email,)).fetchone()
            if u_row:
                uid, u_role = str(u_row[0]), u_row[1]
                if u_role == 'admin' and not email.endswith('@echo.local'):
                    admins = conn_owui.execute("SELECT email FROM user WHERE role = 'admin'").fetchall()
                    human_admins = [a[0] for a in admins if not a[0].endswith('@echo.local')]
                    if len(human_admins) <= 1 and email in human_admins:
                        flash(t('echo.portal.admin.flash.last_admin_delete', lang), 'danger')
                        return redirect(url_for('index'))

                tables = [row[0] for row in conn_owui.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                tables_set = set(tables)
                # Tables ECHO-UI v6 sans colonne user_id (nettoyées avant suppression d'automation et user)
                if "automation_run" in tables_set and "automation" in tables_set:
                    try:
                        conn_owui.execute(
                            "DELETE FROM automation_run WHERE automation_id IN (SELECT id FROM automation WHERE user_id=?)",
                            (uid,),
                        )
                    except Exception as e:
                        print(f"Erreur purge table automation_run: {e}")
                for table in tables:
                    if table == "user":
                        continue
                    try:
                        columns = [col[1] for col in conn_owui.execute(f"PRAGMA table_info({table})").fetchall()]
                        if "user_id" in columns:
                            conn_owui.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
                    except Exception as e:
                        print(f"Erreur purge table {table}: {e}")
                if "access_grant" in tables_set:
                    try:
                        conn_owui.execute(
                            "DELETE FROM access_grant WHERE principal_type = 'user' AND principal_id != '*' AND principal_id = ?",
                            (uid,),
                        )
                    except Exception as e:
                        print(f"Erreur purge table access_grant: {e}")
                if "auth" in tables_set:
                    try:
                        conn_owui.execute("DELETE FROM auth WHERE id = ?", (uid,))
                    except Exception as e:
                        print(f"Erreur purge table auth: {e}")

                if "chat" in tables_set:
                    for child_tbl in ("chat_message", "chat_file", "chat_view_state"):
                        if child_tbl in tables_set:
                            try:
                                conn_owui.execute(
                                    f"DELETE FROM {child_tbl} WHERE chat_id NOT IN (SELECT id FROM chat)"
                                )
                            except Exception as e:
                                print(f"Erreur purge orphelins {child_tbl}: {e}")

                conn_owui.execute("DELETE FROM user WHERE id=?", (uid,))
                conn_owui.commit()

        # 2. Suppression dans la base SSO optionnelle (/app/auth-data/auth.db)
        if os.path.exists("/app/auth-data/auth.db"):
            with open_sqlite_db("/app/auth-data/auth.db", timeout=10.0) as conn_auth:
                conn_auth.execute("DELETE FROM users WHERE email=?", (email,))
                conn_auth.execute("DELETE FROM sessions WHERE email=?", (email,))
                conn_auth.commit()

        # 3. Cascade multi-volumes synchrone si l'utilisateur existait dans la SSoT
        if uid:
            purge_user_artifacts(uid)
            flash(t("echo.portal.admin.flash.user_deleted_full", lang, email=email), "success")
        else:
            flash(t("echo.portal.admin.flash.user_deleted_auth_only", lang, email=email), "success")
    except Exception as e:
        flash(t("echo.portal.admin.flash.short_error", lang, err=e), "danger")
    return redirect(url_for('index'))

@app.route('/api/bunkerweb/status')
def bunkerweb_status():
    if not DOCKER_AVAILABLE or not session.get('logged_in'): return jsonify({"active": False}), 403
    try:
        container = docker.from_env().containers.get('bunkerweb')
        return jsonify({"active": container.status == 'running'})
    except Exception:
        return jsonify({"active": False})

def _bunkerweb_api_request(
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict]:
    """Appelle l'API HTTP interne de BunkerWeb avec Host: bwapi et Bearer BW_API_TOKEN."""
    url = f"http://bunkerweb:5000{path}"
    headers = {"Host": "bwapi"}
    token = (os.environ.get("BW_API_TOKEN") or get_instance_secret("BW_API_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = httpx.request(method, url, headers=headers, json=payload, timeout=timeout)
    return resp.status_code, resp.json()


@app.route('/api/bunkerweb/action', methods=['POST'])
def bunkerweb_action():
    lang = get_portal_lang()
    if not session.get('logged_in'):
        return jsonify({"error": t("echo.portal.admin.err.unauthorized", lang)}), 403
    action = request.form.get('action')
    ip = request.form.get('ip', '').strip()
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return jsonify({"error": t("echo.portal.admin.err.invalid_ip", lang)}), 400
    if action not in ('ban', 'unban'):
        return jsonify({"error": t("echo.portal.admin.err.invalid_action", lang)}), 400
    try:
        if action == 'ban':
            status_code, data = _bunkerweb_api_request(
                "POST",
                "/ban",
                {"ip": ip, "exp": 86400, "reason": "manual", "ban_scope": "global"},
            )
        else:
            status_code, data = _bunkerweb_api_request(
                "POST",
                "/unban",
                {"ip": ip, "ban_scope": "global"},
            )
        ok = (status_code == 200 and isinstance(data, dict) and data.get("status") == "success")
        output = str(data.get("msg", "")) if isinstance(data, dict) else ""
        return jsonify({"success": ok, "output": output}), (200 if ok else 500)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/bunkerweb/logs')
def bunkerweb_logs():
    lang = get_portal_lang()
    if not DOCKER_AVAILABLE or not session.get('logged_in'): return jsonify([]), 403
    try:
        raw_logs = docker.from_env().containers.get('bunkerweb').logs(tail=5000).decode('utf-8', errors='ignore')
        filtered = [l.strip() for l in raw_logs.splitlines() if 'ModSecurity' in l or '[error]' in l or 'Bad Behavior' in l or ' 403 ' in l]
        return jsonify(filtered[-200:][::-1])
    except Exception as e:
        return jsonify([t("echo.portal.admin.err.logs_error", lang, err=str(e))])


def _format_ban_duration(raw_value: object) -> str:
    """Formate une durée restante (secondes) en chaîne lisible, ou 'permanent' si <= 0."""
    raw_str = str(raw_value).strip()
    try:
        total_seconds = int(float(raw_str))
    except (TypeError, ValueError):
        return html.escape(raw_str)
    if total_seconds <= 0:
        return "permanent"
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if seconds or not parts:
        parts.append(f"{seconds}s")
    return " ".join(parts)


@app.route('/api/bunkerweb/list_bans')
def bunkerweb_list_bans():
    lang = get_portal_lang()
    if not session.get('logged_in'):
        return jsonify({"error": t("echo.portal.admin.err.unauthorized", lang)}), 403
    try:
        status_code, data = _bunkerweb_api_request("GET", "/bans")
        if status_code != 200 or not isinstance(data, dict) or data.get("status") != "success":
            err_msg = data.get("msg", "BunkerWeb API error") if isinstance(data, dict) else "BunkerWeb API error"
            return jsonify({"error": str(err_msg)}), 500

        sortable_bans: list[tuple[float, dict]] = []
        for entry in (data.get("data") or []):
            if not isinstance(entry, dict):
                continue
            ip = str(entry.get("ip", "")).strip()
            country = str(entry.get("country") or "").strip()
            raw_service = entry.get("service")
            ban_scope = entry.get("ban_scope") or "Global"
            ban_type = str(
                raw_service
                if (raw_service and str(raw_service).lower() != "unknown")
                else ban_scope
            )

            sort_ts = 0.0
            date_display = ""
            raw_date = entry.get("date")
            if isinstance(raw_date, (int, float)):
                sort_ts = float(raw_date)
                try:
                    date_display = datetime.datetime.fromtimestamp(sort_ts).strftime("%Y-%m-%d at %H:%M:%S")
                except Exception:
                    date_display = str(raw_date)
            elif isinstance(raw_date, str) and raw_date.strip():
                date_display = raw_date.strip()
                try:
                    sort_ts = float(date_display)
                    date_display = datetime.datetime.fromtimestamp(sort_ts).strftime("%Y-%m-%d at %H:%M:%S")
                except ValueError:
                    try:
                        sort_ts = datetime.datetime.fromisoformat(date_display.replace("Z", "+00:00")).timestamp()
                    except Exception:
                        sort_ts = 0.0

            meta_parts: list[str] = []
            if date_display:
                meta_parts.append(f"Banned on {html.escape(date_display)}")
            raw_exp = entry.get("exp")
            raw_ttl = entry.get("ttl")
            if entry.get("permanent") is True:
                meta_parts.append("permanent")
            elif raw_exp is not None and str(raw_exp).strip() != "":
                fmt_exp = _format_ban_duration(raw_exp)
                meta_parts.append("permanent" if fmt_exp == "permanent" else f"exp: {fmt_exp}")
            elif raw_ttl is not None and str(raw_ttl).strip() != "":
                fmt_ttl = _format_ban_duration(raw_ttl)
                meta_parts.append("permanent" if fmt_ttl == "permanent" else f"ttl: {fmt_ttl}")

            details_lines: list[str] = []
            if meta_parts:
                details_lines.append("⏱ " + " | ".join(meta_parts))
            reason = str(entry.get("reason") or "").strip()
            if reason:
                details_lines.append("ℹ️ " + html.escape(reason))

            sortable_bans.append((
                sort_ts,
                {
                    "ip": ip,
                    "country": country,
                    "type": ban_type,
                    "details": "<br>".join(details_lines),
                },
            ))

        sortable_bans.sort(key=lambda item: item[0], reverse=True)
        parsed_bans = [item[1] for item in sortable_bans]

        if parsed_bans:
            try:
                ips_to_check = [b["ip"] for b in parsed_bans]
                as_map = {}

                # On découpe par lots de 100 (limite de ip-api)
                # On limite à 500 IPs (5 requêtes) pour ne pas bloquer l'UI ni le quota (15 req/min)
                for i in range(0, min(len(ips_to_check), 500), 100):
                    batch = ips_to_check[i:i+100]
                    req = urllib.request.Request(
                        "http://ip-api.com/batch",
                        data=json.dumps(batch).encode('utf-8'),
                        headers={'Content-Type': 'application/json'},
                    )
                    with urllib.request.urlopen(req, timeout=5) as response:
                        as_data = json.loads(response.read().decode('utf-8'))
                        for d in as_data:
                            if d.get("status") == "success":
                                as_map[d.get("query")] = d

                for b in parsed_bans:
                    info = as_map.get(b["ip"])
                    if info:
                        asn = info.get('as', '').split(' ')[0] if info.get('as') else 'N/A'
                        b["as_info"] = f"{asn} - {info.get('isp', 'N/A')}"
            except Exception:
                pass

        return jsonify({"success": True, "bans": parsed_bans})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ==============================================================================
# OBSERVABILITÉ & AUDIT (STATUS / VÉRIFICATION CHAÎNE / EXPORT JSONL)
# ==============================================================================

def _resolve_obs_db_paths() -> tuple[str, str, str]:
    """Résout les chemins telemetry.db, audit.db et auth_audit.db."""
    tel_path = os.path.join(OWUI_DATA_ROOT, "telemetry.db")
    aud_path = os.path.join(OWUI_DATA_ROOT, "audit.db")
    try:
        from echo_telemetry import get_telemetry_db_path
        tel_path = get_telemetry_db_path()
    except Exception:
        pass
    try:
        from echo_audit import get_audit_db_path
        aud_path = get_audit_db_path()
    except Exception:
        pass
    return tel_path, aud_path, AUTH_AUDIT_DB_PATH


def _sqlite_file_bytes(db_path: str) -> int:
    """Somme la taille du fichier SQLite principal et de ses fichiers WAL/SHM."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        cand = f"{db_path}{suffix}"
        if os.path.isfile(cand):
            try:
                total += os.path.getsize(cand)
            except OSError:
                pass
    return total


def _debug_logs_usage(logs_dir: str) -> tuple[int, int]:
    """Retourne (total_bytes, file_count) du dossier debug_logs/ hors liens symboliques."""
    total_bytes = 0
    file_count = 0
    if logs_dir and os.path.isdir(logs_dir):
        for root, _, files in os.walk(logs_dir):
            for fname in files:
                fp = os.path.join(root, fname)
                try:
                    if os.path.isfile(fp) and not os.path.islink(fp):
                        total_bytes += os.path.getsize(fp)
                        file_count += 1
                except OSError:
                    pass
    return total_bytes, file_count


def _read_audit_db_stats(db_path: str) -> tuple[int, int, dict | None]:
    """Lit les compteurs et le dernier scellement d'une base d'audit en RO."""
    from pathlib import Path as _Path

    aud_events = 0
    aud_seals = 0
    last_seal = None
    if db_path and os.path.isfile(db_path):
        try:
            uri = _Path(db_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
                try:
                    aud_events = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM audit_events"
                        ).fetchone()[0] or 0
                    )
                except sqlite3.Error:
                    pass
                try:
                    aud_seals = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM audit_seals"
                        ).fetchone()[0] or 0
                    )
                    row = conn.execute(
                        "SELECT seal_id, sealed_at, first_seq, last_seq, "
                        "event_count, reason FROM audit_seals "
                        "ORDER BY seal_id DESC LIMIT 1"
                    ).fetchone()
                    if row:
                        last_seal = {
                            "seal_id": row[0],
                            "sealed_at": row[1],
                            "first_seq": row[2],
                            "last_seq": row[3],
                            "event_count": row[4],
                            "reason": row[5],
                        }
                except sqlite3.Error:
                    pass
        except Exception:
            pass
    return aud_events, aud_seals, last_seal


def _seal_sort_key(seal: dict) -> tuple[int, float, str]:
    raw = seal.get("sealed_at")
    if raw is None:
        return (0, 0.0, "")
    try:
        return (1, float(raw), "")
    except (TypeError, ValueError):
        return (1, 0.0, str(raw))


def _read_obs_sqlite_counts(
    tel_path: str,
    aud_path: str,
    auth_aud_path: str | None = None,
) -> tuple[int, int, int, int, int, int, dict | None]:
    """Lit les compteurs et le dernier scellement d'audit en lecture seule."""
    from pathlib import Path as _Path

    tel_events = 0
    tel_rollups = 0

    if tel_path and os.path.isfile(tel_path):
        try:
            uri = _Path(tel_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
                try:
                    tel_events = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM telemetry_events"
                        ).fetchone()[0] or 0
                    )
                except sqlite3.Error:
                    pass
                try:
                    tel_rollups = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM telemetry_daily_rollups"
                        ).fetchone()[0] or 0
                    )
                except sqlite3.Error:
                    pass
        except Exception:
            pass

    aud_events, aud_seals, aud_last = _read_audit_db_stats(aud_path)
    auth_aud_events, auth_aud_seals, auth_aud_last = _read_audit_db_stats(
        auth_aud_path or ""
    )
    seal_candidates = [s for s in (aud_last, auth_aud_last) if s]
    last_seal = (
        max(seal_candidates, key=_seal_sort_key) if seal_candidates else None
    )

    return (
        tel_events,
        tel_rollups,
        aud_events,
        aud_seals,
        auth_aud_events,
        auth_aud_seals,
        last_seal,
    )


@app.route('/api/observability/status', methods=['GET'])
def api_observability_status():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401
    maint_cfg = load_maint_config()
    profile_name = normalize_observability_profile_name(
        (maint_cfg.get("observability") or {}).get("profile")
    )
    profile_cfg = resolve_observability_profile(profile_name)
    tel_path, aud_path, auth_aud_path = _resolve_obs_db_paths()
    tel_bytes = _sqlite_file_bytes(tel_path)
    aud_bytes = _sqlite_file_bytes(aud_path)
    auth_aud_bytes = _sqlite_file_bytes(auth_aud_path)
    dl_bytes, dl_files = _debug_logs_usage(DIRS.get("debug_logs", ""))
    (
        tel_events,
        tel_rollups,
        aud_events,
        aud_seals,
        auth_aud_events,
        auth_aud_seals,
        last_seal,
    ) = _read_obs_sqlite_counts(tel_path, aud_path, auth_aud_path)
    try:
        host_env = read_host_env_dict()
    except Exception:
        host_env = {}
    otel_enabled = bool((host_env.get("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip())
    log_format = (host_env.get("ECHO_LOG_FORMAT") or os.environ.get("ECHO_LOG_FORMAT") or "json").strip().lower()
    return jsonify({
        "profile": profile_name,
        "profile_config": profile_cfg,
        "storage": {
            "telemetry_bytes": tel_bytes,
            "audit_bytes": aud_bytes + auth_aud_bytes,
            "auth_audit_bytes": auth_aud_bytes,
            "debug_logs_bytes": dl_bytes,
            "debug_logs_files": dl_files,
            "total_bytes": tel_bytes + aud_bytes + auth_aud_bytes + dl_bytes,
            "budget_bytes": int(profile_cfg.get("max_budget_mb", 500)) * 1024 * 1024,
        },
        "counts": {
            "telemetry_events": tel_events,
            "telemetry_rollups": tel_rollups,
            "audit_events": aud_events + auth_aud_events,
            "audit_seals": aud_seals + auth_aud_seals,
            "auth_audit_events": auth_aud_events,
            "auth_audit_seals": auth_aud_seals,
        },
        "last_seal": last_seal,
        "otel_enabled": otel_enabled,
        "log_format": log_format,
    })


@app.route('/api/observability/verify-audit', methods=['POST'])
def api_observability_verify_audit():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401
    _, aud_path, auth_aud_path = _resolve_obs_db_paths()
    existing = [
        (name, p)
        for name, p in (("audit", aud_path), ("auth_audit", auth_aud_path))
        if p and os.path.exists(p)
    ]
    if not existing:
        return jsonify({"valid": True, "checked": 0, "seals_count": 0, "empty": True}), 200
    try:
        from echo_audit import verify_audit_chain
        sources = {name: verify_audit_chain(db_path=p) for name, p in existing}
        events_checked = sum(
            int(r.get("events_checked", 0) or 0) for r in sources.values()
        )
        seals_checked = sum(
            int(r.get("seals_checked", 0) or 0) for r in sources.values()
        )
        errors = [
            f"{name}:{err}"
            for name, r in sources.items()
            for err in (r.get("errors") or [])
        ]
        hmac_mode = (
            "hmac-sha256"
            if all(r.get("hmac_mode") == "hmac-sha256" for r in sources.values())
            else "unsigned"
        )
        payload = {
            "valid": all(bool(r.get("valid")) for r in sources.values()),
            "hmac_mode": hmac_mode,
            "checked": events_checked,
            "events_checked": events_checked,
            "seals_count": seals_checked,
            "seals_checked": seals_checked,
            "errors": errors,
            "sources": sources,
        }
        if "audit" in sources:
            payload["first_seq"] = sources["audit"].get("first_seq")
            payload["last_seq"] = sources["audit"].get("last_seq")
        return jsonify(payload), 200
    except Exception as e:
        return jsonify({"valid": False, "error": str(e)}), 500


@app.route('/api/observability/export-audit', methods=['GET'])
def api_observability_export_audit():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401

    source = (request.args.get("source") or "all").strip().lower()
    if source not in ("all", "audit", "auth_audit"):
        return jsonify({"error": "Invalid source parameter"}), 400

    raw_start = (request.args.get("start_ts") or "").strip()
    raw_end = (request.args.get("end_ts") or "").strip()
    event_type = (request.args.get("event_type") or "").strip() or None

    start_ts = None
    end_ts = None
    try:
        if raw_start:
            start_ts = float(raw_start)
        if raw_end:
            end_ts = float(raw_end)
    except ValueError:
        return jsonify({"error": "Invalid timestamp parameter"}), 400

    _, aud_path, auth_aud_path = _resolve_obs_db_paths()
    if source == "audit":
        target_paths = [aud_path]
    elif source == "auth_audit":
        target_paths = [auth_aud_path]
    else:
        target_paths = [aud_path, auth_aud_path]
    existing = [p for p in target_paths if p and os.path.exists(p)]

    def _generate():
        if not existing:
            yield json.dumps({
                "_type": "audit_export_manifest",
                "count": 0,
                "first_seq": None,
                "last_seq": None,
                "empty": True,
            }) + "\n"
            return
        from echo_audit import iter_audit_jsonl_export
        for p in existing:
            yield from iter_audit_jsonl_export(
                start_ts=start_ts,
                end_ts=end_ts,
                event_type=event_type,
                db_path=p,
            )

    return Response(
        stream_with_context(_generate()),
        mimetype="application/x-ndjson",
        headers={
            "Content-Disposition": 'attachment; filename="echo-audit-export.jsonl"',
            "Cache-Control": "no-store",
        },
    )
