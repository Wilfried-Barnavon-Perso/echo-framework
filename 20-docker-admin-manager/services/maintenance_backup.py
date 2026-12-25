# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO ADMIN MANAGER - MAINTENANCE & BACKUP SCHEDULER
VERSION : 6.65.1.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.1.1: Snapshot SQLite en ligne d'auth-data via sqlite3.backup, drain stderr et filtre --max-depth 1 --include sur rclone delete, fallback port SFTP 22.
# 6.56.1.1: Checkpoint WAL pré-backup unifié sur AUTH_DB_PATH et AUTH_AUDIT_DB_PATH via compact_sqlite_db.
# 6.37.0.1: Internationalisation des statuts temps réel et rapports HTML de sauvegarde et cycle nocturne.
# 6.22.1.1: Sauvegarde chiffrée en streaming 1-passe EBKP1 (AES-256-GCM .tar.xz.enc) Fail-Closed et détection encrypted dans get_backup_list.
# 6.21.10.1: Inclusion de RCLONE_CONF_DIR (/backups/rclone) et SETTINGS_FILE (/backups/settings.json) dans tar_sources.
from contextlib import closing
import datetime
import glob
import html
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from core.config import (
    AUTH_DATA_DIR,
    BACKUP_AUX_CONTAINERS,
    BACKUP_DIR,
    DOCKER_AVAILABLE,
    HAS_ECHO_LIBS,
    HAS_PSUTIL,
    HAS_SCHEDULER,
    HOST_ENV_FILE,
    LEGACY_HOST_ENV_FILE,
    MAINTENANCE_STATE,
    MCP_CACHE_DIR,
    N8N_DATA_DIR,
    RCLONE_CONF_DIR,
    RCLONE_CONF_PATH,
    SECRETS_DIR,
    SETTINGS_FILE,
    TARGET_CONTAINER,
    backup_scheduler,
    docker,
    echo_t as t,
    get_portal_lang,
    paramiko,
    psutil,
)
from core.utils import human_size, _format_bytes, _get_tree_size
from core.security import get_instance_secret
from core.settings_io import (
    load_settings,
    load_maint_config,
    save_maint_report,
)
from services.semantic_pruning import run_semantic_pruning

if HAS_ECHO_LIBS:
    from echo_crypto import encrypt_backup_stream, is_encrypted_backup_file
else:
    encrypt_backup_stream = None

    def is_encrypted_backup_file(_file_path: str) -> bool:
        return False

__all__ = [
    'perform_backup_task',
    'run_nightly_maintenance_cycle',
    'update_system_schedules',
    'get_backup_list',
]

def _snapshot_auth_data_dir(src_dir: str, dst_dir: str) -> None:
    """Crée un instantané cohérent de AUTH_DATA_DIR via l'API backup SQLite en ligne."""
    os.makedirs(dst_dir, mode=0o700, exist_ok=True)
    with os.scandir(src_dir) as entries:
        for entry in entries:
            if entry.name.endswith(("-wal", "-shm")):
                continue
            if entry.is_symlink() and not os.path.exists(entry.path):
                continue
            dst_path = os.path.join(dst_dir, entry.name)
            if entry.is_file(follow_symlinks=False):
                if entry.name.endswith(".db"):
                    with closing(sqlite3.connect(entry.path, timeout=10.0)) as src_conn:
                        with closing(sqlite3.connect(dst_path)) as dst_conn:
                            src_conn.backup(dst_conn)
                else:
                    shutil.copy2(entry.path, dst_path)
            elif entry.is_dir(follow_symlinks=False):
                shutil.copytree(entry.path, dst_path, dirs_exist_ok=True)

def _sftp_mkdir_p(sftp, remote_directory: str):
    """Crée récursivement l'arborescence distante en SFTP (équivalent mkdir -p)."""
    if not remote_directory or remote_directory == "/":
        return
    dirs = []
    curr = remote_directory.rstrip("/")
    while curr and curr != "/":
        try:
            sftp.stat(curr)
            break
        except FileNotFoundError:
            dirs.append(curr)
            curr = os.path.dirname(curr)
    for d in reversed(dirs):
        sftp.mkdir(d)

def _get_proc_file_offset(pid: int, target_path: str) -> int:
    """Lit la position courante (offset en octets) d'un descripteur ouvert par `pid` sur `target_path` via /proc."""
    max_pos = 0
    target_name = os.path.basename(target_path)
    for fd_path in glob.glob(f"/proc/{pid}/fd/*"):
        try:
            link_target = os.readlink(fd_path)
            if target_name in link_target:
                fd_num = os.path.basename(fd_path)
                with open(f"/proc/{pid}/fdinfo/{fd_num}", "r", encoding="utf-8") as f_info:
                    for line in f_info:
                        if line.startswith("pos:"):
                            pos = int(line.split()[1])
                            if pos > max_pos:
                                max_pos = pos
        except Exception:
            pass
    return max_pos

def _build_ext_status_html(
    ext_mode: str,
    sets: dict,
    ext_error: str | None,
    lang: str | None = None,
) -> tuple[str, str]:
    """Construit le badge HTML et le détail d'erreur éventuel pour l'externalisation."""
    eff_lang = lang or get_portal_lang()
    if ext_mode == "local":
        lbl = t("echo.portal.admin.backup.ext_disabled_local", eff_lang)
        return f"<span class='badge bg-secondary'>{html.escape(lbl)}</span>", ""
    if ext_error:
        target = sets.get("rclone_remote", "") if ext_mode == "rclone" else sets.get("sftp_host", "")
        target_html = f" <small class='text-muted'>({html.escape(target)})</small>" if target else ""
        lbl = t("echo.portal.admin.backup.ext_remote_failed", eff_lang)
        return (
            f"<span class='badge bg-warning text-dark'>{html.escape(lbl)}</span>{target_html}",
            f"<div class='text-warning x-small mt-1'>⚠️ {html.escape(ext_error)}</div>",
        )
    if ext_mode == "rclone":
        remote_lbl = html.escape(sets.get("rclone_remote", ""))
        lbl = t("echo.portal.admin.backup.ext_rclone_ok", eff_lang)
        return f"<span class='badge bg-success'>{html.escape(lbl)}</span> <small class='text-muted'>({remote_lbl})</small>", ""
    sftp_lbl = html.escape(f"{sets.get('sftp_host', '')}:{sets.get('sftp_path', '/backups/echo')}")
    lbl = t("echo.portal.admin.backup.ext_sftp_ok", eff_lang)
    return f"<span class='badge bg-success'>{html.escape(lbl)}</span> <small class='text-muted'>({sftp_lbl})</small>", ""

def perform_backup_task(record_report: bool = False, lang: str | None = None):
    eff_lang = lang or get_portal_lang()
    if not DOCKER_AVAILABLE:
        return None
    if record_report and MAINTENANCE_STATE.get("is_running"):
        return t("echo.portal.admin.maint.already_running", eff_lang)

    t_start = time.time()
    MAINTENANCE_STATE["is_running"] = True
    MAINTENANCE_STATE["task_type"] = "backup"
    MAINTENANCE_STATE["start_time"] = t_start
    MAINTENANCE_STATE["percent"] = 2
    MAINTENANCE_STATE["status"] = t("echo.portal.admin.backup.status_estimating", eff_lang)

    archive_name = f"echo_backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.tar.xz.enc"
    fpath = os.path.join(BACKUP_DIR, archive_name)
    part_path = f"{fpath}.part"
    ext_error = None
    auth_snap_root = None
    try:
        backup_key = get_instance_secret("ECHO_BACKUP_ENCRYPTION_KEY")
        if not backup_key or not HAS_ECHO_LIBS or encrypt_backup_stream is None:
            raise RuntimeError(
                t("echo.portal.admin.backup.err_missing_crypto_key", eff_lang)
            )

        sets = load_settings()
        ext_mode = sets.get("ext_mode", "local")
        has_ext = ext_mode in ("sftp", "rclone")
        step_total = "3" if has_ext else "2"

        static_tar_sources = [
            d for d in (
                '/app/backend/data',
                '/qdrant/storage',
                N8N_DATA_DIR,
                MCP_CACHE_DIR,
                RCLONE_CONF_DIR,
                SETTINGS_FILE,
                SECRETS_DIR,
            )
            if os.path.exists(d)
        ]
        if not os.path.isfile(HOST_ENV_FILE) and os.path.isfile(LEGACY_HOST_ENV_FILE):
            static_tar_sources.append(LEGACY_HOST_ENV_FILE)
        has_auth_data = os.path.isdir(AUTH_DATA_DIR)
        total_src_bytes = max(
            1,
            sum(
                _get_tree_size(d)
                for d in (*static_tar_sources, *([AUTH_DATA_DIR] if has_auth_data else ()))
            ),
        )

        MAINTENANCE_STATE["percent"] = 5
        MAINTENANCE_STATE["status"] = t(
            "echo.portal.admin.backup.status_stopping",
            eff_lang,
            total=step_total,
        )

        client = docker.from_env()
        target = client.containers.get(TARGET_CONTAINER)
        aux_containers = []
        for cname in BACKUP_AUX_CONTAINERS:
            try:
                aux_containers.append(client.containers.get(cname))
            except Exception:
                pass
        target.stop()
        for c_aux in aux_containers:
            try:
                c_aux.stop()
            except Exception:
                pass

        if has_auth_data:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            auth_snap_root = tempfile.mkdtemp(prefix=".auth_snap_", dir=BACKUP_DIR)
            os.chmod(auth_snap_root, 0o700)
            auth_rel = AUTH_DATA_DIR.lstrip("/")
            _snapshot_auth_data_dir(AUTH_DATA_DIR, os.path.join(auth_snap_root, auth_rel))

        # Phase 2 : Compression tar.xz pipée en direct vers chiffrement streaming AES-256-GCM (Zéro-RAM)
        tar_cmd = ['tar', '-cJf', '-']
        if static_tar_sources:
            tar_cmd.extend(['-C', '/', *[p.lstrip('/') for p in static_tar_sources]])
        if auth_snap_root:
            tar_cmd.extend(['-C', auth_snap_root, AUTH_DATA_DIR.lstrip('/')])
        if shutil.which("ionice"):
            tar_cmd = ["ionice", "-c", "3"] + tar_cmd
        if shutil.which("nice"):
            tar_cmd = ["nice", "-n", "19"] + tar_cmd

        tar_env = os.environ.copy()
        tar_env["XZ_OPT"] = "-T2 -1"

        subp_kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "env": tar_env}
        if hasattr(os, "nice"):
            subp_kwargs["preexec_fn"] = lambda: os.nice(19)
        elif os.name == "nt":
            subp_kwargs["creationflags"] = 0x00000040  # IDLE_PRIORITY_CLASS

        proc_tar = subprocess.Popen(tar_cmd, **subp_kwargs)
        stderr_chunks = []
        enc_errors = []

        def _drain_stderr():
            if proc_tar.stderr is None:
                return
            try:
                stderr_chunks.append(proc_tar.stderr.read().decode("utf-8", errors="ignore"))
            except Exception:
                pass

        def _enc_worker():
            try:
                fd = os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as f_out:
                    encrypt_backup_stream(proc_tar.stdout, f_out, backup_key)
            except Exception as enc_exc:
                enc_errors.append(enc_exc)

        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_enc = threading.Thread(target=_enc_worker, daemon=True)
        t_err.start()
        t_enc.start()

        while proc_tar.poll() is None or t_enc.is_alive():
            try:
                read_b = 0
                if proc_tar.poll() is None and HAS_PSUTIL and psutil is not None:
                    read_b = psutil.Process(proc_tar.pid).io_counters().read_bytes
                tar_pct = min(99.0, (read_b * 100.0) / total_src_bytes) if read_b > 0 else 0.0
                cur_arch = os.path.getsize(part_path) if os.path.exists(part_path) else 0
                span = 50.0 if has_ext else 90.0
                MAINTENANCE_STATE["percent"] = round(5.0 + (tar_pct / 100.0) * span, 1)
                MAINTENANCE_STATE["status"] = t(
                    "echo.portal.admin.backup.status_compressing",
                    eff_lang,
                    total=step_total,
                    pct=f"{tar_pct:.0f}",
                    size=human_size(cur_arch),
                )
            except Exception:
                pass
            time.sleep(1)

        t_enc.join()
        t_err.join()
        if proc_tar.stdout:
            try:
                proc_tar.stdout.close()
            except Exception:
                pass
        if proc_tar.stderr:
            try:
                proc_tar.stderr.close()
            except Exception:
                pass

        if enc_errors:
            raise RuntimeError(
                t("echo.portal.admin.backup.err_encrypt", eff_lang, err=enc_errors[0])
            )
        if proc_tar.returncode != 0:
            err_tar = "".join(stderr_chunks).strip()[:200]
            raise RuntimeError(
                t(
                    "echo.portal.admin.backup.err_tar",
                    eff_lang,
                    code=proc_tar.returncode,
                    err=err_tar,
                )
            )

        os.replace(part_path, fpath)

        MAINTENANCE_STATE["status"] = t(
            "echo.portal.admin.backup.status_restarting",
            eff_lang,
            total=step_total,
        )
        target.start()
        for c_aux in aux_containers:
            try:
                c_aux.start()
            except Exception:
                pass

        sets = load_settings()
        ext_mode = sets.get("ext_mode", "local")
        if sets.get("auto_cleanup", True):
            files = sorted(
                (f for f in glob.glob(os.path.join(BACKUP_DIR, 'echo_backup_*.tar.*')) if not f.endswith('.part')),
                key=os.path.getmtime,
                reverse=True,
            )
            mode, val = sets.get("cleanup_mode", "count"), int(sets.get("cleanup_value", 5))
            if mode == 'count' and val > 0 and len(files) > val:
                for f in files[val:]:
                    os.remove(f)
            elif mode == 'days' and val > 0:
                for f in files:
                    if os.path.getmtime(f) < (time.time() - (val * 86400)):
                        os.remove(f)

        arch_size = max(1, os.path.getsize(fpath) if os.path.exists(fpath) else 0)
        local_kept = len([f for f in glob.glob(os.path.join(BACKUP_DIR, 'echo_backup_*.tar.*')) if not f.endswith('.part')])

        # Phase 3 : Externalisation
        if ext_mode == "sftp":
            transport = None
            sftp = None
            try:
                import stat
                MAINTENANCE_STATE["percent"] = 56
                MAINTENANCE_STATE["status"] = t(
                    "echo.portal.admin.backup.status_sftp_connect",
                    eff_lang,
                    host=sets.get("sftp_host", ""),
                )
                transport = paramiko.Transport((sets.get("sftp_host"), int(sets.get("sftp_port") or 22)))
                transport.connect(username=sets.get("sftp_user"), password=sets.get("sftp_pass"))
                sftp = paramiko.SFTPClient.from_transport(transport)
                r_dir = (sets.get("sftp_path") or "/backups/echo").rstrip("/") or "/"
                _sftp_mkdir_p(sftp, r_dir)

                def _sftp_cb(sent, total):
                    tot = max(1, total)
                    up_pct = min(100.0, (sent * 100.0) / tot)
                    MAINTENANCE_STATE["percent"] = round(56.0 + (up_pct / 100.0) * 40.0, 1)
                    MAINTENANCE_STATE["status"] = t(
                        "echo.portal.admin.backup.status_sftp_transfer",
                        eff_lang,
                        pct=f"{up_pct:.1f}",
                        sent=f"{sent / (1024**2):.1f}",
                        total=f"{tot / (1024**2):.1f}",
                    )

                sftp.put(fpath, f"{r_dir.rstrip('/')}/{os.path.basename(fpath)}", callback=_sftp_cb)

                # Cleanup distant SFTP
                MAINTENANCE_STATE["percent"] = 97
                MAINTENANCE_STATE["status"] = t("echo.portal.admin.backup.status_sftp_prune", eff_lang)
                cmode, cval = sets.get("ext_cleanup_mode", "count"), int(sets.get("ext_cleanup_value", 5))
                f_stat = [f for f in sftp.listdir_attr(r_dir) if stat.S_ISREG(f.st_mode) and f.filename.startswith("echo_backup_")]
                f_stat.sort(key=lambda x: x.st_mtime, reverse=True)
                if cmode == 'count' and cval > 0 and len(f_stat) > cval:
                    for f in f_stat[cval:]:
                        sftp.remove(f"{r_dir.rstrip('/')}/{f.filename}")
                elif cmode == 'days' and cval > 0:
                    for f in f_stat:
                        if f.st_mtime < (time.time() - (cval * 86400)):
                            sftp.remove(f"{r_dir.rstrip('/')}/{f.filename}")
            except Exception as e:
                ext_error = f"SFTP: {e}"
                print(f"SFTP Backup Error: {e}")
            finally:
                if sftp:
                    try:
                        sftp.close()
                    except Exception:
                        pass
                if transport:
                    try:
                        transport.close()
                    except Exception:
                        pass

        elif ext_mode == "rclone":
            try:
                remote = sets.get("rclone_remote", "")
                conf_path = RCLONE_CONF_PATH
                if not (conf_path and os.path.exists(conf_path) and remote):
                    raise RuntimeError(t("echo.portal.admin.backup.err_rclone_missing", eff_lang))

                MAINTENANCE_STATE["percent"] = 56
                MAINTENANCE_STATE["status"] = t(
                    "echo.portal.admin.backup.status_rclone_init",
                    eff_lang,
                    remote=remote,
                )
                proc_rc = subprocess.Popen(
                    ['rclone', '--config', conf_path, 'copy', fpath, remote],
                    stderr=subprocess.PIPE,
                    text=True
                )
                rc_stderr_chunks = []

                def _drain_rc_stderr():
                    if proc_rc.stderr is None:
                        return
                    try:
                        rc_stderr_chunks.append(proc_rc.stderr.read())
                    except Exception:
                        pass

                t_rc_err = threading.Thread(target=_drain_rc_stderr, daemon=True)
                t_rc_err.start()
                while proc_rc.poll() is None:
                    try:
                        pos = _get_proc_file_offset(proc_rc.pid, fpath)
                        up_pct = min(99.9, (pos * 100.0) / arch_size)
                        MAINTENANCE_STATE["percent"] = round(56.0 + (up_pct / 100.0) * 40.0, 1)
                        MAINTENANCE_STATE["status"] = t(
                            "echo.portal.admin.backup.status_rclone_transfer",
                            eff_lang,
                            remote=remote,
                            pct=f"{up_pct:.1f}",
                            sent=f"{pos / (1024**2):.1f}",
                            total=f"{arch_size / (1024**2):.1f}",
                        )
                    except Exception:
                        pass
                    time.sleep(1)

                t_rc_err.join()
                if proc_rc.stderr:
                    try:
                        proc_rc.stderr.close()
                    except Exception:
                        pass

                if proc_rc.returncode != 0:
                    err_rc = "".join(rc_stderr_chunks).strip()
                    raise subprocess.CalledProcessError(proc_rc.returncode, 'rclone', stderr=err_rc)

                MAINTENANCE_STATE["percent"] = 97
                MAINTENANCE_STATE["status"] = t("echo.portal.admin.backup.status_rclone_prune", eff_lang)
                cmode, cval = sets.get("ext_cleanup_mode", "count"), int(sets.get("ext_cleanup_value", 5))
                if cmode == 'days' and cval > 0:
                    subprocess.run(
                        [
                            'rclone', '--config', conf_path, 'delete', remote,
                            '--min-age', f"{cval}d",
                            '--max-depth', '1',
                            '--include', 'echo_backup_*.tar.*',
                        ],
                        check=False,
                    )
                elif cmode == 'count' and cval > 0:
                    res = subprocess.run(['rclone', '--config', conf_path, 'lsjson', remote], capture_output=True, text=True)
                    if res.returncode == 0:
                        try:
                            f_list = [f for f in json.loads(res.stdout) if not f.get('IsDir') and f.get('Name', '').startswith("echo_backup_")]
                            f_list.sort(key=lambda x: x.get('ModTime'), reverse=True)
                            if len(f_list) > cval:
                                for f in f_list[cval:]:
                                    rel_path = f['Path'].lstrip('/')
                                    target_file = f"{remote}{rel_path}" if remote.endswith(':') else f"{remote.rstrip('/')}/{rel_path}"
                                    subprocess.run(['rclone', '--config', conf_path, 'deletefile', target_file], check=False)
                        except Exception:
                            pass
            except subprocess.CalledProcessError as cpe:
                err_detail = (cpe.stderr or str(cpe)).strip()[:200]
                ext_error = f"Rclone: {err_detail}"
                print(f"Rclone Backup Error: {err_detail}")
            except Exception as e:
                ext_error = f"Rclone: {e}"
                print(f"Rclone Backup Error: {e}")

        MAINTENANCE_STATE["percent"] = 100
        MAINTENANCE_STATE["status"] = t("echo.portal.admin.backup.status_done", eff_lang)

        dur_sec = max(1, int(time.time() - t_start))
        dur_str = f"{dur_sec // 60}m {dur_sec % 60:02d}s" if dur_sec >= 60 else f"{dur_sec}s"
        ext_badge, ext_detail = _build_ext_status_html(ext_mode, sets, ext_error, lang=eff_lang)

        backup_info = {
            "archive_name": archive_name,
            "arch_size": arch_size,
            "arch_size_fmt": human_size(arch_size),
            "duration_str": dur_str,
            "local_kept": local_kept,
            "ext_mode": ext_mode,
            "ext_badge_html": ext_badge,
            "ext_detail_html": ext_detail,
            "ext_error": ext_error,
        }

        if record_report:
            report_html = f"""
            <div style='line-height: 1.45;'>
                <b><i class='bi bi-hdd-network text-success'></i> {html.escape(t('echo.portal.admin.backup.report_title', eff_lang))}</b><br>
                📦 <b>{html.escape(t('echo.portal.admin.backup.report_archive', eff_lang))}</b> : <code>{html.escape(archive_name)}</code> <i>({human_size(arch_size)})</i><br>
                ⏱️ <b>{html.escape(t('echo.portal.admin.backup.report_duration', eff_lang))}</b> : {dur_str} &nbsp;|&nbsp; 🗂️ <b>{html.escape(t('echo.portal.admin.backup.report_local_retention', eff_lang))}</b> : {local_kept} {html.escape(t('echo.portal.admin.backup.report_archives_unit', eff_lang))}<br>
                ☁️ <b>{html.escape(t('echo.portal.admin.backup.report_externalization', eff_lang))}</b> : {ext_badge}{ext_detail}
            </div>
            """
            save_maint_report(report_html)

        return backup_info
    except Exception as e:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        for c_name in (TARGET_CONTAINER, *BACKUP_AUX_CONTAINERS):
            try:
                docker.from_env().containers.get(c_name).start()
            except Exception:
                pass
        if record_report:
            save_maint_report(f"""
            <div style='line-height: 1.45;'>
                <b class='text-danger'><i class='bi bi-exclamation-triangle-fill'></i> {html.escape(t('echo.portal.admin.backup.report_failed_title', eff_lang))}</b><br>
                <span class='text-danger x-small'>{html.escape(str(e))}</span>
            </div>
            """)
        raise e
    finally:
        if auth_snap_root and os.path.exists(auth_snap_root):
            shutil.rmtree(auth_snap_root, ignore_errors=True)
        MAINTENANCE_STATE["is_running"] = False
        MAINTENANCE_STATE["task_type"] = ""
        MAINTENANCE_STATE["status"] = ""
        MAINTENANCE_STATE["percent"] = 0
        MAINTENANCE_STATE["start_time"] = None

def run_nightly_maintenance_cycle(lang: str | None = None):
    """Séquenceur Maître : Sauvegarde -> Redémarrage -> Purge -> Consolidation -> Vacuum."""
    eff_lang = lang or get_portal_lang()
    bck_cfg = load_settings()
    bck_info = None
    bck_fatal_err = None

    # 1. Sauvegarde (Coupe potentiellement Qdrant)
    if bck_cfg.get("auto_backup"):
        try:
            res = perform_backup_task(record_report=False, lang=eff_lang)
            if isinstance(res, dict):
                bck_info = res
        except Exception as e:
            bck_fatal_err = str(e)

    # 2. Assurance Haute Disponibilité (Redémarrage garanti des services critiques)
    if DOCKER_AVAILABLE:
        try:
            client = docker.from_env()
            for c_name in (TARGET_CONTAINER, *BACKUP_AUX_CONTAINERS):
                try:
                    c_obj = client.containers.get(c_name)
                    if c_obj.status != 'running':
                        c_obj.start()
                except Exception:
                    pass
            time.sleep(5)  # Temps de chauffe API HTTP
        except Exception:
            pass

    # 3. Purge, Consolidation et Vacuum
    if not bck_cfg.get("auto_backup"):
        backup_ok_str = t("echo.portal.admin.nightly.status_disabled", eff_lang)
        badge_cls = "secondary"
        backup_details_html = ""
    elif bck_fatal_err:
        backup_ok_str = t("echo.portal.admin.nightly.status_error", eff_lang)
        badge_cls = "danger"
        backup_details_html = (
            f"<div class='text-danger x-small mb-2'>❌ {html.escape(bck_fatal_err)}</div>"
        )
    elif bck_info:
        ext_err = bck_info.get("ext_error")
        backup_ok_str = (
            t("echo.portal.admin.nightly.status_local_ok_ext_fail", eff_lang)
            if ext_err
            else t("echo.portal.admin.nightly.status_done", eff_lang)
        )
        badge_cls = "warning text-dark" if ext_err else "success"
        backup_details_html = f"""
            <div class='mb-2' style='line-height: 1.45;'>
                📦 <b>{html.escape(t('echo.portal.admin.backup.report_archive', eff_lang))}</b> : <code>{html.escape(bck_info.get('archive_name', ''))}</code> <i>({html.escape(bck_info.get('arch_size_fmt', ''))})</i><br>
                ⏱️ <b>{html.escape(t('echo.portal.admin.backup.report_duration', eff_lang))}</b> : {html.escape(bck_info.get('duration_str', ''))} &nbsp;|&nbsp; 🗂️ <b>{html.escape(t('echo.portal.admin.backup.report_local_retention', eff_lang))}</b> : {bck_info.get('local_kept', 0)} {html.escape(t('echo.portal.admin.backup.report_archives_unit', eff_lang))}<br>
                ☁️ <b>{html.escape(t('echo.portal.admin.backup.report_externalization', eff_lang))}</b> : {bck_info.get('ext_badge_html', '')}{bck_info.get('ext_detail_html', '')}
            </div>
        """
    else:
        backup_ok_str = t("echo.portal.admin.nightly.status_skipped", eff_lang)
        badge_cls = "secondary"
        backup_details_html = ""

    try:
        # On exécute la purge en mode silencieux et on récupère les datas brutes
        report_html, stats = run_semantic_pruning(silent=True, lang=eff_lang)
        drop_total_b = (
            stats.get('drop_users', {}).get('b', 0)
            + stats.get('drop_chats', {}).get('b', 0)
            + stats.get('drop_n8n', {}).get('b', 0)
        )
        db_st = stats.get('dead_branches', {})

        pretty_report = f"""
        <div style='line-height: 1.5; font-size: 0.85rem;' class='text-light'>
            <div class='mb-2 pb-1 border-bottom border-secondary'>
                <b class='text-success'><i class='bi bi-check-circle-fill'></i> {html.escape(t('echo.portal.admin.nightly.report_title', eff_lang))}</b>
            </div>
            <div class='row gx-2 mb-1'>
                <div class='col-6'>
                    <span class='text-muted'>{html.escape(t('echo.portal.admin.nightly.backup_label', eff_lang))}</span> 
                    <span class='badge bg-{badge_cls}'>{html.escape(backup_ok_str)}</span>
                </div>
                <div class='col-6'>
                    <span class='text-muted'>{html.escape(t('echo.portal.admin.nightly.ha_label', eff_lang))}</span> 
                    <span class='badge bg-info'>{html.escape(t('echo.portal.admin.nightly.ha_verified', eff_lang))}</span>
                </div>
            </div>
            {backup_details_html}
            <div class='mt-2 pt-1 border-top border-secondary'>
                <b class='text-info'><i class='bi bi-trash'></i> {html.escape(t('echo.portal.admin.nightly.pruning_summary_title', eff_lang))}</b><br>
                <i class='bi bi-people'></i> {html.escape(t('echo.portal.admin.report.users', eff_lang))} : <b>{stats.get('users', {}).get('c', 0)}</b> <i>({_format_bytes(stats.get('users', {}).get('b', 0), lang=eff_lang)})</i><br>
                <i class='bi bi-chat-left-dots'></i> {html.escape(t('echo.portal.admin.report.chats', eff_lang))} : <b>{stats.get('chats', {}).get('c', 0)}</b> (<b>{stats.get('sessions_db', {}).get('c', 0)}</b> session.db) <i>({_format_bytes(stats.get('chats', {}).get('b', 0), lang=eff_lang)})</i><br>
                <i class='bi bi-file-earmark-code'></i> {html.escape(t('echo.portal.admin.report.files_fs', eff_lang))} : <b>{stats.get('files', {}).get('c', 0)}</b> <i>({_format_bytes(stats.get('files', {}).get('b', 0), lang=eff_lang)})</i><br>
                <i class='bi bi-key'></i> {html.escape(t('echo.portal.admin.report.mcp_cache', eff_lang))} : <b>{stats.get('mcp_cache', {}).get('c', 0)}</b> <i>({_format_bytes(stats.get('mcp_cache', {}).get('b', 0), lang=eff_lang)})</i><br>
                <i class='bi bi-hdd'></i> {html.escape(t('echo.portal.admin.report.drop_zones', eff_lang))} : <b>{stats.get('drop_users', {}).get('c', 0)}</b> {html.escape(t('echo.portal.admin.report.users_short', eff_lang))}, <b>{stats.get('drop_chats', {}).get('c', 0)}</b> {html.escape(t('echo.portal.admin.report.chats_short', eff_lang))}, <b>{stats.get('drop_n8n', {}).get('c', 0)}</b> N8N <i>({html.escape(t('echo.portal.admin.report.freed', eff_lang))}: {_format_bytes(drop_total_b, lang=eff_lang)})</i><br>
                <i class='bi bi-diagram-2'></i> {html.escape(t('echo.portal.admin.report.dead_branches', eff_lang))} : <b>{db_st.get('chats', 0)}</b> {html.escape(t('echo.portal.admin.report.chats_lower', eff_lang))}, <b>{db_st.get('rows', 0)}</b> {html.escape(t('echo.portal.admin.report.rows_lower', eff_lang))}, <b>{db_st.get('rag_points', 0)}</b> {html.escape(t('echo.portal.admin.report.vectors_lower', eff_lang))}<br>
                <i class='bi bi-diagram-3'></i> {html.escape(t('echo.portal.admin.report.consolidation', eff_lang))} : <b>{stats.get('promoted_clusters', 0)}</b> {html.escape(t('echo.portal.admin.report.clusters_promoted', eff_lang))}<br>
                <i class='bi bi-database-check'></i> SQLite : <b>{stats.get('sqlite_ghosts', 0)}</b> {html.escape(t('echo.portal.admin.report.ghosts', eff_lang))}, <b>{stats.get('sqlite_vacuumed', 0)}</b> {html.escape(t('echo.portal.admin.report.dbs_optimized', eff_lang))}<br>
            </div>
        </div>
        """
    except Exception as e:
        pretty_report = f"""
        <div style='line-height: 1.5; font-size: 0.85rem;' class='text-light'>
            <div class='mb-2 pb-1 border-bottom border-secondary'>
                <b class='text-danger'><i class='bi bi-exclamation-triangle-fill'></i> {html.escape(t('echo.portal.admin.nightly.report_failed_title', eff_lang))}</b>
            </div>
            <div class='text-danger'>{html.escape(str(e))}</div>
        </div>
        """

    save_maint_report(pretty_report)

def update_system_schedules():
    """Remplace update_backup_schedule et setup_lifecycle_scheduler"""
    if not HAS_SCHEDULER or backup_scheduler is None: return
    try:
        backup_scheduler.remove_all_jobs()
        bck_cfg = load_settings()
        maint_cfg = load_maint_config()
        
        # Asservissement : si backup actif, on utilise son heure pour TOUT le cycle
        target_time = bck_cfg.get("backup_time", "03:00") if bck_cfg.get("auto_backup") else maint_cfg.get("cleanup_hour", "03:00")
        h, m = map(int, target_time.split(':'))
        
        now = datetime.datetime.now()
        start = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if start <= now: start += datetime.timedelta(days=1)
        
        interval = int(bck_cfg.get("interval_days", 1)) if bck_cfg.get("auto_backup") else 1
        backup_scheduler.add_job(run_nightly_maintenance_cycle, 'interval', days=interval, start_date=start)
    except Exception: pass

def get_backup_list():
    files = sorted(
        (f for f in glob.glob(os.path.join(BACKUP_DIR, 'echo_backup_*.tar.*')) if not f.endswith('.part')),
        key=os.path.getmtime,
        reverse=True,
    )
    return [
        {
            'name': os.path.basename(f),
            'size': human_size(os.path.getsize(f)),
            'date': datetime.datetime.fromtimestamp(os.path.getmtime(f)).strftime('%d/%m/%Y %H:%M'),
            'encrypted': is_encrypted_backup_file(f),
        }
        for f in files
    ]
