# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
================================================================================
MODULE : ECHO ADMIN MANAGER - SEMANTIC PRUNING & GC
VERSION : 7.0.0.1
================================================================================
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Injection de l'en-tête X-Echo-Sso-Secret lors de l'appel admin signin sous ECHO_DOMAIN.
# 6.61.0.1: Ajout de prune_orphaned_eval_temp_users (GC orphelins eval_tmp_*).
# 6.57.3.1: Ajout de prune_orphaned_eval_chat_dirs pour nettoyer les répertoires orphelins localeval_*.
# 6.56.1.1: Unification VACUUM/checkpoint via compact_sqlite_db, intégration d'auth_audit.db en étape D/rapport et déduplication exhaustive étape 3.
# 6.54.1.1: Step D unifié : rollups/élagage telemetry.db, scellement/purge audit.db, purge debug_logs et VACUUM urgence disque.
import datetime
import html
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
import traceback
from core.config import (
    AUTH_AUDIT_DB_PATH,
    AUTH_DB_PATH,
    BROWSER_WORKER_URL,
    COLLECTION_META_ARTIFACTS,
    COLLECTION_SESSION_RAG,
    DEFAULT_MAINT_CONFIG,
    DIRS,
    DOWNLOADS_DIR,
    ECHO_GC_GRACE_PERIOD_SEC,
    ECHO_USERS_ROOT,
    HAS_ECHO_LIBS,
    HAS_HTTPX,
    MAINTENANCE_STATE,
    MCP_CACHE_DIR,
    META_ARTIFACT_WRITING_STYLES,
    N8N_DB_PATH,
    N8N_WORKER_URL,
    OWUI_DATA_ROOT,
    QDRANT_URL,
    SYSTEM_ADMIN_EMAIL,
    TMP_UPLOADS_DIR,
    UPLOADS_DIR,
    WEBUI_DB_PATH,
    WEBUI_URL,
    echo_t as t,
    get_portal_lang,
    httpx,
    normalize_observability_profile_name,
    resolve_observability_profile,
)
from core.utils import _format_bytes, _get_tree_size
from core.security import compact_sqlite_db, get_instance_secret, open_sqlite_db
from core.settings_io import (
    load_maint_config,
    save_maint_config,
    save_maint_report,
)
from services.memory_consolidation import consolidate_memories_for_user


def prune_orphaned_eval_chat_dirs(
    users_root: str = ECHO_USERS_ROOT,
    *,
    max_age_sec: float = 86400.0,
    now_ts: float | None = None,
) -> dict:
    """Supprime en mode fail-safe les répertoires orphelins de chats d'évaluation."""
    try:
        from echo_telemetry import EVAL_CHAT_DIR_PREFIX
    except ImportError:
        EVAL_CHAT_DIR_PREFIX = "localeval_"

    deleted_dirs = 0
    if not users_root or not os.path.isdir(users_root):
        return {"deleted_dirs": deleted_dirs}

    now = float(now_ts) if now_ts is not None else time.time()
    cutoff = now - max(0.0, float(max_age_sec))

    try:
        for uid_entry in os.listdir(users_root):
            chats_dir = os.path.join(users_root, uid_entry, "chats")
            if not os.path.isdir(chats_dir) or os.path.islink(chats_dir):
                continue
            try:
                for chat_name in os.listdir(chats_dir):
                    if not chat_name.startswith(EVAL_CHAT_DIR_PREFIX):
                        continue
                    chat_path = os.path.join(chats_dir, chat_name)
                    if not os.path.isdir(chat_path) or os.path.islink(chat_path):
                        continue
                    try:
                        if os.path.getmtime(chat_path) < cutoff:
                            shutil.rmtree(chat_path, ignore_errors=True)
                            deleted_dirs += 1
                    except Exception as e:
                        logging.warning(
                            f"[ECHO-OBS-GC] Suppression eval_chat_dir échouée ({chat_path}): {e}"
                        )
            except Exception as e:
                logging.warning(f"[ECHO-OBS-GC] Lecture chats échouée ({chats_dir}): {e}")
    except Exception as e:
        logging.warning(f"[ECHO-OBS-GC] Parcours users_root échoué ({users_root}): {e}")

    return {"deleted_dirs": deleted_dirs}


def prune_orphaned_eval_temp_users(
    *,
    users_root: str = ECHO_USERS_ROOT,
    webui_db_path: str = WEBUI_DB_PATH,
    telemetry_db_path: str | None = None,
    grace_sec: float = 3600.0,
    now_ts: float | None = None,
) -> dict:
    """Supprime en fail-safe les comptes éphémères `eval_tmp_*` orphelins après crash."""
    try:
        from echo_constants import ECHO_EVAL_TEMP_USER_PREFIX
    except ImportError:
        ECHO_EVAL_TEMP_USER_PREFIX = "eval_tmp_"

    now = float(now_ts) if now_ts is not None else time.time()
    cutoff = now - max(0.0, float(grace_sec))

    # 1. Lire les temp_user_id actifs dans telemetry.db::eval_bridge_tokens
    active_uids: set[str] = set()
    eff_tel_path = telemetry_db_path or os.path.join(OWUI_DATA_ROOT, "telemetry.db")
    if eff_tel_path and os.path.isfile(eff_tel_path):
        try:
            with open_sqlite_db(str(eff_tel_path), readonly=True, timeout=5.0) as t_conn:
                tbl = t_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='eval_bridge_tokens'"
                ).fetchone()
                if tbl is not None:
                    rows = t_conn.execute(
                        "SELECT temp_user_id FROM eval_bridge_tokens "
                        "WHERE expires_at > ? AND temp_user_id != ''",
                        (now,),
                    ).fetchall()
                    for row in rows:
                        if row and row[0]:
                            active_uids.add(str(row[0]))
        except Exception as e:
            logging.warning(f"[ECHO-OBS-GC] Lecture eval_bridge_tokens échouée ({eff_tel_path}): {e}")

    # 2. Collecter les candidats eval_tmp_* depuis webui.db::user et users_root
    candidates: dict[str, float] = {}
    if webui_db_path and os.path.isfile(webui_db_path):
        try:
            with open_sqlite_db(str(webui_db_path), readonly=True, timeout=5.0) as w_conn:
                rows = w_conn.execute(
                    'SELECT id, created_at FROM "user" WHERE id LIKE ?',
                    (f"{ECHO_EVAL_TEMP_USER_PREFIX}%",),
                ).fetchall()
                for row in rows:
                    if row and row[0]:
                        uid = str(row[0])
                        ts = float(row[1]) if row[1] is not None else 0.0
                        candidates[uid] = ts
        except Exception as e:
            logging.warning(f"[ECHO-OBS-GC] Lecture webui.db::user échouée ({webui_db_path}): {e}")

    real_root = os.path.realpath(users_root) if users_root else ""
    if real_root and os.path.isdir(real_root):
        try:
            for entry in os.listdir(real_root):
                if not entry.startswith(ECHO_EVAL_TEMP_USER_PREFIX):
                    continue
                epath = os.path.join(real_root, entry)
                if os.path.islink(epath) or not os.path.isdir(epath):
                    continue
                try:
                    mtime = float(os.path.getmtime(epath))
                except OSError:
                    mtime = 0.0
                if entry in candidates:
                    candidates[entry] = max(candidates[entry], mtime)
                else:
                    candidates[entry] = mtime
        except Exception as e:
            logging.warning(f"[ECHO-OBS-GC] Parcours users_root échoué ({real_root}): {e}")

    # 3. Purger uniquement les orphelins absents des sessions actives et expirés hors grâce
    deleted_temp_users = 0
    for uid, last_ts in candidates.items():
        if not uid.startswith(ECHO_EVAL_TEMP_USER_PREFIX):
            continue
        if uid in active_uids:
            continue
        if last_ts >= cutoff:
            continue

        try:
            purge_user_artifacts(uid)
        except Exception as e:
            logging.warning(f"[ECHO-OBS-GC] purge_user_artifacts échoué ({uid}): {e}")

        if real_root:
            try:
                target_dir = os.path.join(real_root, uid)
                if (
                    os.path.lexists(target_dir)
                    and not os.path.islink(target_dir)
                    and os.path.isdir(target_dir)
                ):
                    real_target = os.path.realpath(target_dir)
                    if os.path.commonpath([real_root, real_target]) == real_root and real_target != real_root:
                        shutil.rmtree(real_target, ignore_errors=True)
            except Exception as e:
                logging.warning(f"[ECHO-OBS-GC] Suppression dossier eval_tmp échouée ({uid}): {e}")

        if webui_db_path and os.path.isfile(webui_db_path):
            try:
                with open_sqlite_db(str(webui_db_path), readonly=False, timeout=5.0) as w_conn:
                    w_conn.execute('DELETE FROM "user" WHERE id = ?', (uid,))
                    w_conn.commit()
            except Exception as e:
                logging.warning(f"[ECHO-OBS-GC] Suppression webui.db::user échouée ({uid}): {e}")

        deleted_temp_users += 1

    return {"deleted_temp_users": deleted_temp_users}


def prune_observability_data(
    config: dict | None = None,
    *,
    data_dir: str = OWUI_DATA_ROOT,
    debug_logs_dir: str | None = None,
    auth_audit_db_path: str | None = None,
    users_root: str | None = None,
    now_ts: float | None = None,
    emergency_free_bytes_threshold: int = 1024 * 1024 * 1024,
) -> dict:
    """Purge et compacte telemetry.db, audit.db et debug_logs/ selon le profil SSOT."""
    profile_name = normalize_observability_profile_name(
        ((config or {}).get("observability") or {}).get("profile")
    )
    profile = resolve_observability_profile(profile_name)

    emergency = False
    if data_dir and os.path.exists(data_dir):
        try:
            usage = shutil.disk_usage(data_dir)
            emergency = (
                usage.free < emergency_free_bytes_threshold
                or (usage.total > 0 and (usage.free / usage.total) < 0.05)
            )
        except Exception as e:
            logging.warning(f"[ECHO-OBS-GC] disk_usage failed on {data_dir}: {e}")
            emergency = False

    tel_days = int(profile["telemetry_days"])
    aud_days = int(profile["audit_days"])
    half_budget = (int(profile["max_budget_mb"]) * 1024 * 1024) // 2
    audit_reason = "ttl_prune"
    debug_hours = int(profile["debug_log_hours"])

    if emergency:
        tel_days = min(tel_days, 3)
        aud_days = min(aud_days, 7)
        half_budget = min(half_budget, 64 * 1024 * 1024)
        audit_reason = "emergency_disk_prune"
        debug_hours = min(debug_hours, 6)

    tel_res: dict = {}
    aud_res: dict = {}
    auth_aud_res: dict = {}
    vacuumed_paths: list[str] = []
    dbs_opt = 0

    try:
        from echo_telemetry import get_telemetry_db_path, rollup_and_prune_telemetry
    except ImportError as e:
        logging.warning(f"[ECHO-OBS-GC] echo_telemetry indisponible: {e}")
        get_telemetry_db_path = None
        rollup_and_prune_telemetry = None

    try:
        from echo_audit import get_audit_db_path, seal_and_prune_audit
    except ImportError as e:
        logging.warning(f"[ECHO-OBS-GC] echo_audit indisponible: {e}")
        get_audit_db_path = None
        seal_and_prune_audit = None

    if get_telemetry_db_path and rollup_and_prune_telemetry:
        try:
            tel_path = get_telemetry_db_path()
            if tel_path and os.path.exists(tel_path):
                tel_res = rollup_and_prune_telemetry(
                    retention_days=tel_days,
                    max_bytes=half_budget,
                    db_path=tel_path,
                    now_ts=now_ts,
                ) or {}
                tel_pruned = int(tel_res.get("deleted_ttl", 0) or 0) + int(tel_res.get("deleted_quota", 0) or 0)
                if emergency and tel_pruned > 0:
                    if compact_sqlite_db(tel_path, mode="vacuum"):
                        dbs_opt += 1
                        vacuumed_paths.append(os.path.abspath(tel_path))
        except Exception as e:
            logging.warning(f"[ECHO-OBS-GC] Purge telemetry.db échouée: {e}")

    if seal_and_prune_audit:
        aud_path = None
        if get_audit_db_path:
            try:
                aud_path = get_audit_db_path()
            except Exception as e:
                logging.warning(
                    f"[ECHO-OBS-GC] Résolution audit.db échouée: {e}"
                )
        eff_auth_aud_path = (
            AUTH_AUDIT_DB_PATH
            if auth_audit_db_path is None
            else auth_audit_db_path
        )
        for aud_key, db_p in (
            ("audit", aud_path),
            ("auth_audit", eff_auth_aud_path),
        ):
            if not db_p or not os.path.exists(db_p):
                continue
            try:
                res = seal_and_prune_audit(
                    retention_days=aud_days,
                    max_bytes=half_budget,
                    reason=audit_reason,
                    db_path=db_p,
                    now_ts=now_ts,
                ) or {}
                if aud_key == "audit":
                    aud_res = res
                else:
                    auth_aud_res = res
                aud_pruned = int(res.get("pruned_count", 0) or 0)
                if emergency and aud_pruned > 0:
                    if compact_sqlite_db(db_p, mode="vacuum"):
                        dbs_opt += 1
                        vacuumed_paths.append(os.path.abspath(db_p))
            except Exception as e:
                logging.warning(
                    f"[ECHO-OBS-GC] Purge {aud_key}.db échouée: {e}"
                )

    dl_count = 0
    dl_bytes = 0
    eff_debug_dir = DIRS["debug_logs"] if debug_logs_dir is None else debug_logs_dir
    if eff_debug_dir and os.path.exists(eff_debug_dir):
        cutoff = (float(now_ts) if now_ts is not None else time.time()) - (debug_hours * 3600)
        for root, _, files in os.walk(eff_debug_dir):
            for fname in files:
                fp = os.path.join(root, fname)
                try:
                    if not os.path.isfile(fp) or os.path.islink(fp):
                        continue
                    if os.path.getmtime(fp) < cutoff:
                        fsize = os.path.getsize(fp)
                        os.remove(fp)
                        dl_count += 1
                        dl_bytes += fsize
                except Exception as e:
                    logging.warning(f"[ECHO-OBS-GC] Suppression debug_log échouée ({fp}): {e}")

    eval_dirs_res = prune_orphaned_eval_chat_dirs(
        users_root=users_root or ECHO_USERS_ROOT,
        now_ts=now_ts,
    )
    eval_temp_res = prune_orphaned_eval_temp_users(
        users_root=users_root or ECHO_USERS_ROOT,
        now_ts=now_ts,
    )

    return {
        "profile": profile_name,
        "emergency": emergency,
        "telemetry": tel_res,
        "audit": aud_res,
        "auth_audit": auth_aud_res,
        "debug_logs": {"c": dl_count, "b": dl_bytes},
        "eval_chat_dirs": eval_dirs_res,
        "eval_temp_users": eval_temp_res,
        "dbs_optimized": dbs_opt,
        "vacuumed_paths": vacuumed_paths,
    }

logger = logging.getLogger("ECHO-PRUNING")
_ENGINE_DB_FILE_RE = re.compile(r"^engine-[a-z0-9][a-z0-9_-]*\.db$")
OWUI_DB_PATH = WEBUI_DB_PATH

if HAS_ECHO_LIBS:
    from echo_session_gc import gc_session_db, build_session_rag_point_id
    from echo_constants import (
        BROWSER_CLIP_EXT,
        BROWSER_TRANSIENT_GRACE_SEC,
        SESSION_RAG_CONVERSATION_SOURCE_ID,
    )
    try:
        from echo_browser_lib import cleanup_expired_browserviews_sync
    except ImportError:
        cleanup_expired_browserviews_sync = None
    try:
        from echo_subagent_hub import cleanup_expired_purged_subagents_sync
    except ImportError:
        cleanup_expired_purged_subagents_sync = None
else:
    BROWSER_CLIP_EXT = "_clip.mp4"
    BROWSER_TRANSIENT_GRACE_SEC = 1800.0
    cleanup_expired_browserviews_sync = None
    cleanup_expired_purged_subagents_sync = None


def _delete_rag_points(uid: str, chat_id: str, seeds: list) -> int:
    """Purge Qdrant hybride : filtre message_id (nouveaux points) + fallback uuid5 (points legacy)."""
    if not seeds or not HAS_HTTPX or not HAS_ECHO_LIBS:
        return 0
    deleted = 0
    try:
        with httpx.Client(timeout=10.0) as client:
            # 1. Suppression principale par filtre payload message_id
            del_url = f"{QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points/delete"
            filter_payload = {
                "filter": {
                    "must": [
                        {"key": "user_id", "match": {"value": str(uid)}},
                        {"key": "chat_id", "match": {"value": str(chat_id)}},
                        {"key": "message_id", "match": {"any": [str(s) for s in seeds]}},
                    ]
                }
            }
            resp = client.post(del_url, json=filter_payload)
            if resp.status_code == 200:
                deleted += len(seeds)

            # 2. Fallback points legacy sans message_id via déterminisme uuid5 (lots de 32 indices)
            pts_url = f"{QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points"
            legacy_ids = []
            for seed in seeds:
                for batch_idx in range(64):
                    batch_ids = [
                        build_session_rag_point_id(
                            str(uid),
                            str(chat_id),
                            SESSION_RAG_CONVERSATION_SOURCE_ID,
                            batch_idx * 32 + offset,
                            unique_seed=str(seed),
                        )
                        for offset in range(32)
                    ]
                    r_pts = client.post(pts_url, json={"ids": batch_ids, "with_payload": False})
                    if r_pts.status_code != 200:
                        break
                    found = [pt.get("id") for pt in (r_pts.json().get("result") or []) if pt.get("id")]
                    if not found:
                        break
                    legacy_ids.extend(found)
            if legacy_ids:
                client.post(del_url, json={"points": legacy_ids})
                deleted += len(legacy_ids)
    except Exception as e:
        logger.warning(f"Purge RAG branches mortes échouée ({chat_id}) : {e}")
    return deleted


__all__ = [
    'run_semantic_pruning',
    '_run_semantic_pruning',
    'purge_user_artifacts',
]


def purge_user_artifacts(uid: str):
    """Purge atomique multi-volumes des artefacts d'un utilisateur certifié supprimé de la SSoT webui.db."""
    uid = str(uid or "").strip()
    if not uid or uid.startswith(".") or "/" in uid or "\\" in uid or ".." in uid:
        return

    user_dir = Path(ECHO_USERS_ROOT) / uid

    # 1. N8N (echo-n8n-data) : arrêt et suppression des workflows de l'utilisateur avant suppression de son dossier
    wf_ids_to_delete = set()
    if user_dir.exists() and user_dir.is_dir():
        chats_dir = user_dir / "chats"
        if chats_dir.exists() and chats_dir.is_dir():
            for cdir in chats_dir.iterdir():
                if not cdir.is_dir():
                    continue
                wf_dir = cdir / "n8n_workflows"
                if wf_dir.exists() and wf_dir.is_dir():
                    for f in wf_dir.iterdir():
                        if f.is_file() and f.name.endswith(".json"):
                            wf_ids_to_delete.add(f.stem)
                session_db_path = cdir / "session.db"
                if session_db_path.exists():
                    try:
                        with open_sqlite_db(str(session_db_path), readonly=True, timeout=5.0) as s_conn:
                            cur = s_conn.execute(
                                "SELECT status FROM echo_resources WHERE resource_type = 'n8n_workflow' AND status LIKE 'deployed_as_%'"
                            )
                            for row in cur.fetchall():
                                if row and row[0]:
                                    wf_ids_to_delete.add(str(row[0]).replace("deployed_as_", ""))
                    except Exception:
                        pass
        tpl_dir = user_dir / "n8n_workflow_templates"
        if tpl_dir.exists() and tpl_dir.is_dir():
            for f in tpl_dir.iterdir():
                if f.is_file() and f.name.endswith(".json"):
                    wf_ids_to_delete.add(f.stem)

    if HAS_HTTPX and httpx is not None and wf_ids_to_delete:
        for wf_id in wf_ids_to_delete:
            try:
                httpx.delete(f"{N8N_WORKER_URL}/workflow/{wf_id}", timeout=15.0)
            except Exception:
                pass
        compact_sqlite_db(N8N_DB_PATH, mode="vacuum")

    # 2. MCP Cache (echo-mcp-cache) : suppression de /app/mcp_cache/<service>/<uid>
    mcp_root = Path(MCP_CACHE_DIR)
    if mcp_root.exists() and mcp_root.is_dir():
        for svc_dir in mcp_root.iterdir():
            if not svc_dir.is_dir():
                continue
            target_mcp_user = svc_dir / uid
            if target_mcp_user.exists() and target_mcp_user.is_dir():
                shutil.rmtree(str(target_mcp_user), ignore_errors=True)
            try:
                if not any(svc_dir.iterdir()):
                    svc_dir.rmdir()
            except Exception:
                pass

    # 3. Drop Zone (echo-download-broker-data) : suppression de /app/downloads/<uid>
    dl_user_dir = Path(DOWNLOADS_DIR) / uid
    if dl_user_dir.exists() and dl_user_dir.is_dir():
        shutil.rmtree(str(dl_user_dir), ignore_errors=True)

    # 4. Espace Personnel (echo-webui-data) : suppression de /app/backend/data/users/<uid>
    if user_dir.exists() and user_dir.is_dir():
        shutil.rmtree(str(user_dir), ignore_errors=True)

    # 5. Qdrant (echo-qdrant-data) : suppression des vecteurs de l'utilisateur
    if HAS_HTTPX and httpx is not None:
        q_filter = {"filter": {"must": [{"key": "user_id", "match": {"value": uid}}]}}
        for col in (COLLECTION_META_ARTIFACTS, COLLECTION_SESSION_RAG):
            try:
                httpx.post(f"{QDRANT_URL}/collections/{col}/points/delete", json=q_filter, timeout=15.0)
            except Exception:
                pass


def run_semantic_pruning(silent=False, lang: str | None = None):
    """Wrapper pour la Purge Temporelle gérant l'état global asynchrone."""
    eff_lang = lang or get_portal_lang()
    if MAINTENANCE_STATE["is_running"]:
        print("⚠️ [ECHO-LIFECYCLE] Purge déjà en cours, annulation.")
        return t("echo.portal.admin.maint.already_running", eff_lang), {}
    
    MAINTENANCE_STATE["is_running"] = True
    MAINTENANCE_STATE["task_type"] = "pruning"
    MAINTENANCE_STATE["start_time"] = time.time()
    MAINTENANCE_STATE["percent"] = 5
    MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_starting", eff_lang)
    try:
        return _run_semantic_pruning(silent=silent, lang=eff_lang)
    finally:
        MAINTENANCE_STATE["is_running"] = False
        MAINTENANCE_STATE["task_type"] = ""
        MAINTENANCE_STATE["status"] = ""
        MAINTENANCE_STATE["percent"] = 0
        MAINTENANCE_STATE["start_time"] = None

def _run_semantic_pruning(silent=False, lang: str | None = None):
    eff_lang = lang or get_portal_lang()
    print("🧬 [ECHO-LIFECYCLE] Démarrage...")
    
    # 0. Wait-for-it (Asynchrone 1h max) : Attente de dispo post-backup
    services_ready = False
    for idx_wait in range(60):
        MAINTENANCE_STATE["percent"] = 8
        MAINTENANCE_STATE["status"] = t(
            "echo.portal.admin.pruning.status_waiting_services",
            eff_lang,
            iter=idx_wait + 1,
        )
        
        db_ok = False
        qdrant_ok = False
        owui_ok = False
        
        # Check SQLite SSoT (existence, taille > 0, présence d'au moins 1 user et table chat lisible)
        if os.path.exists(WEBUI_DB_PATH) and os.path.getsize(WEBUI_DB_PATH) > 0:
            try:
                with open_sqlite_db(WEBUI_DB_PATH, readonly=True, timeout=5.0) as conn:
                    first_user = conn.execute("SELECT id FROM user LIMIT 1").fetchone()
                    conn.execute("SELECT COUNT(id) FROM chat").fetchone()
                    if first_user is not None:
                        db_ok = True
            except Exception as e:
                print(f"⚠️ [ECHO-LIFECYCLE] Probe SQLite Error: {e}")
        else:
            print(f"⚠️ [ECHO-LIFECYCLE] Probe SQLite: Fichier introuvable ou vide {WEBUI_DB_PATH}")
        # Check Qdrant
        if HAS_HTTPX:
            try:
                r = httpx.get(f"{QDRANT_URL}/collections", timeout=5.0)
                if r.status_code == 200:
                    qdrant_ok = True
            except Exception:
                pass
        else:
            qdrant_ok = False
            
        # Check Open WebUI API
        if HAS_HTTPX:
            try:
                r_owui = httpx.get(f"{WEBUI_URL}/health", timeout=5.0)
                if r_owui.status_code == 200:
                    owui_ok = True
            except Exception:
                pass
        else:
            owui_ok = False
            
        if db_ok and qdrant_ok and owui_ok:
            services_ready = True
            break
            
        # Sommeil d'une minute après vérification, pour laisser le temps à l'orchestrateur
        # de redémarrer l'infrastructure lors d'une sauvegarde planifiée.
        time.sleep(60)
        
    if not services_ready:
        err_msg = t(
            "echo.portal.admin.pruning.err_timeout",
            eff_lang,
            db_ok=db_ok,
            qdrant_ok=qdrant_ok,
            owui_ok=owui_ok,
        )
        print(f"❌ [ECHO-LIFECYCLE] {err_msg}")
        if not silent:
            save_maint_report(err_msg)
        raise TimeoutError(err_msg)

    config = load_maint_config()
    
    MAINTENANCE_STATE["percent"] = 15
    MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step1", eff_lang)
    
    # 1. API Safeguard (Garde-fou Fail-Closed)
    if not HAS_HTTPX or httpx is None:
        err_msg = t("echo.portal.admin.pruning.err_no_httpx", eff_lang)
        print(f"❌ {err_msg}")
        if not silent:
            save_maint_report(err_msg)
        return err_msg, {}

    try:
        admin_pwd = get_instance_secret("ECHO_ADMIN_PASSWORD")

        # Authentification de secours/admin pour obtenir un vrai jeton JWT
        owui_url = WEBUI_URL

        # Injection de l'en-tête SSO si le domaine est configuré (cf. stack-echo.yml)
        extra_headers = {}
        if get_instance_secret("ECHO_DOMAIN"):
            extra_headers["X-Webui-User"] = SYSTEM_ADMIN_EMAIL
            sso_secret = get_instance_secret("ECHO_SSO_SECRET")
            if sso_secret:
                extra_headers["X-Echo-Sso-Secret"] = sso_secret
            
        r_signin = httpx.post(f"{owui_url}/api/v1/auths/signin", json={
            "email": SYSTEM_ADMIN_EMAIL,
            "password": admin_pwd
        }, headers=extra_headers, timeout=10)
        
        if r_signin.status_code != 200:
            err_msg = t(
                "echo.portal.admin.pruning.err_owui_signin",
                eff_lang,
                status=r_signin.status_code,
            )
            print(f"❌ {err_msg}")
            if not silent:
                save_maint_report(err_msg)
            return err_msg, {}
            
        admin_token = r_signin.json().get("token")
        if not admin_token:
            err_msg = t("echo.portal.admin.pruning.err_owui_no_jwt", eff_lang)
            print(f"❌ {err_msg}")
            if not silent:
                save_maint_report(err_msg)
            return err_msg, {}

        auth_headers = {"Authorization": f"Bearer {admin_token}"}
        auth_headers.update(extra_headers)
        
        r_auth = httpx.get(f"{owui_url}/api/v1/users/", headers=auth_headers, follow_redirects=True, timeout=10)
        if r_auth.status_code != 200:
            err_msg = t(
                "echo.portal.admin.pruning.err_owui_auth",
                eff_lang,
                status=r_auth.status_code,
            )
            print(f"❌ {err_msg}")
            if not silent:
                save_maint_report(err_msg)
            return err_msg, {}
    except Exception as e:
        err_msg = t("echo.portal.admin.pruning.err_owui_unreachable", eff_lang, err=str(e))
        print(f"❌ {err_msg}")
        if not silent:
            save_maint_report(err_msg)
        return err_msg, {}

    MAINTENANCE_STATE["percent"] = 25
    MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step2", eff_lang)

    # 2. Garde-fous BDD SQLite SSoT (Fail-Closed : Base injoignable/invalide = ZÉRO ACTION)
    if not os.path.exists(WEBUI_DB_PATH) or os.path.getsize(WEBUI_DB_PATH) == 0:
        err_msg = t("echo.portal.admin.pruning.err_db_missing", eff_lang, path=WEBUI_DB_PATH)
        print(f"❌ {err_msg}")
        if not silent:
            save_maint_report(err_msg)
        return err_msg, {}

    try:
        with open_sqlite_db(WEBUI_DB_PATH, readonly=True, timeout=10.0) as conn:
            chk = conn.execute("PRAGMA quick_check(1)").fetchone()
            if not chk or chk[0] != "ok":
                raise sqlite3.DatabaseError(f"PRAGMA quick_check(1) en échec : {chk}")
            user_rows = conn.execute("SELECT id, email FROM user").fetchall()
            chat_rows = conn.execute("SELECT id, user_id FROM chat").fetchall()
            try:
                file_rows = conn.execute("SELECT id, user_id FROM file").fetchall()
            except sqlite3.OperationalError:
                file_rows = []
    except Exception as e:
        err_msg = t("echo.portal.admin.pruning.err_db_corrupt", eff_lang, err=e)
        print(f"❌ {err_msg}")
        if not silent:
            save_maint_report(err_msg)
        return err_msg, {}

    valid_ids = {str(r[0]) for r in user_rows if r and r[0]}
    valid_emails = {str(r[1]).strip().lower() for r in user_rows if r and len(r) > 1 and r[1]}

    if not valid_ids or SYSTEM_ADMIN_EMAIL.lower() not in valid_emails:
        err_msg = t("echo.portal.admin.pruning.err_db_empty_users", eff_lang)
        print(f"❌ {err_msg}")
        if not silent:
            save_maint_report(err_msg)
        return err_msg, {}

    # Cartographie stricte des chats et fichiers valides par propriétaire SSoT
    user_valid_chats = {uid: set() for uid in valid_ids}
    for r in chat_rows:
        if r and r[0] and str(r[1]) in user_valid_chats:
            user_valid_chats[str(r[1])].add(str(r[0]))
    user_valid_file_ids = {uid: set() for uid in valid_ids}
    for r in file_rows:
        if r and r[0] and str(r[1]) in user_valid_file_ids:
            user_valid_file_ids[str(r[1])].add(str(r[0]))
    all_valid_file_ids = {fid for fids in user_valid_file_ids.values() for fid in fids}
    db_valid_chats = {cid for cids in user_valid_chats.values() for cid in cids}

    stats = {
        "users": {"c": 0, "b": 0},
        "chats": {"c": 0, "b": 0},
        "sessions_db": {"c": 0, "b": 0},
        "dead_branches": {"chats": 0, "rows": 0, "rag_points": 0},
        "files": {"c": 0, "b": 0},
        "mcp_cache": {"c": 0, "b": 0},
        "drop_users": {"c": 0, "b": 0},
        "drop_chats": {"c": 0, "b": 0},
        "drop_n8n": {"c": 0, "b": 0},
        "sqlite_ghosts": 0,
        "sqlite_vacuumed": 0,
        "promoted_clusters": 0,
        "observability": {
            "profile": "economic",
            "emergency": False,
            "telemetry": {},
            "audit": {},
            "debug_logs": {"c": 0, "b": 0},
            "dbs_optimized": 0,
        },
    }
    qdrant_synced = False
    pruning_error = ""  # Exception du bloc DB/Espace Personnel (remontée dans le rapport)
    libs_warning_line = ""

    if os.path.exists(ECHO_USERS_ROOT):
        try:
            MAINTENANCE_STATE["percent"] = 35
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step3_n8n", eff_lang)
            
            # --- A0. N8N Safeguard & Garbage Collection ---
            n8n_active_ids = []
            n8n_whitelist_complete = True
            for folder in valid_ids:
                valid_u_chats = user_valid_chats.get(folder, set())
                user_chats_dir = os.path.join(ECHO_USERS_ROOT, folder, "chats")
                if os.path.exists(user_chats_dir):
                    try:
                        chat_entries = os.listdir(user_chats_dir)
                    except Exception as e:
                        print(f"⚠️ [ECHO-LIFECYCLE] Lecture impossible de {user_chats_dir}: {e}")
                        n8n_whitelist_complete = False
                        continue
                    for cdir in chat_entries:
                        if cdir in valid_u_chats:
                            wf_dir = os.path.join(user_chats_dir, cdir, "n8n_workflows")
                            if os.path.exists(wf_dir):
                                try:
                                    for f in os.listdir(wf_dir):
                                        if f.endswith('.json'):
                                            n8n_active_ids.append(f.split('.')[0])
                                except Exception as e:
                                    print(f"⚠️ [ECHO-LIFECYCLE] Lecture impossible de {wf_dir}: {e}")
                                    n8n_whitelist_complete = False
                            session_db_path = os.path.join(user_chats_dir, cdir, "session.db")
                            if os.path.exists(session_db_path):
                                try:
                                    with open_sqlite_db(session_db_path, readonly=True, timeout=5.0) as s_conn:
                                        cur = s_conn.execute("SELECT id, status FROM echo_resources WHERE resource_type = 'n8n_workflow'")
                                        for row in cur.fetchall():
                                            wf_echo_id, st = row[0], row[1]
                                            if wf_echo_id:
                                                n8n_active_ids.append(wf_echo_id)
                                            if st and st.startswith("deployed_as_"):
                                                real_id = st.replace("deployed_as_", "")
                                                n8n_active_ids.append(real_id)
                                except sqlite3.OperationalError as e:
                                    if "no such table" not in str(e).lower():
                                        print(f"⚠️ [ECHO-LIFECYCLE] Erreur SQL session.db pour {folder}/{cdir}: {e}")
                                        n8n_whitelist_complete = False
                                except Exception as e:
                                    print(f"⚠️ [ECHO-LIFECYCLE] Erreur session.db N8N daemon parse pour {folder}/{cdir}: {e}")
                                    n8n_whitelist_complete = False
                                    
                tpl_dir = os.path.join(ECHO_USERS_ROOT, folder, "n8n_workflow_templates")
                if os.path.exists(tpl_dir):
                    try:
                        for f in os.listdir(tpl_dir):
                            if f.endswith('.json'):
                                n8n_active_ids.append(f.split('.')[0])
                    except Exception as e:
                        print(f"⚠️ [ECHO-LIFECYCLE] Lecture impossible de {tpl_dir}: {e}")
                        n8n_whitelist_complete = False
                            
            if HAS_HTTPX and n8n_whitelist_complete:
                try:
                    r = httpx.post(
                        f"{N8N_WORKER_URL}/prune",
                        json={"active_ids": n8n_active_ids},
                        timeout=60.0
                    )
                    if r.status_code != 200:
                        raise Exception(f"HTTP {r.status_code}: {r.text}")
                    print(f"✅ [ECHO-LIFECYCLE] N8N Safeguard: Purge exécutée ({len(n8n_active_ids)} IDs whitelist).")
                except Exception as e:
                    # Non-bloquant : un N8N down ne doit pas paralyser le pruning global
                    print(f"⚠️ [ECHO-LIFECYCLE] N8N Safeguard: {e}. Purge N8N ignorée (non bloquant).")
            elif not n8n_whitelist_complete:
                print("⚠️ [ECHO-LIFECYCLE] N8N Safeguard: Whitelist incomplète (session.db verrouillée), appel /prune annulé par sécurité.")

            # --- A0.bis Garbage Collection du MCP Cache (/app/mcp_cache) ---
            MAINTENANCE_STATE["percent"] = 40
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step3_mcp", eff_lang)
            mcp_root = Path(MCP_CACHE_DIR)
            if mcp_root.exists() and mcp_root.is_dir():
                for svc_dir in mcp_root.iterdir():
                    if not svc_dir.is_dir():
                        continue
                    for uid_dir in svc_dir.iterdir():
                        if not uid_dir.is_dir() or uid_dir.name.startswith("."):
                            continue
                        if uid_dir.name not in valid_ids:
                            try:
                                sz = _get_tree_size(str(uid_dir))
                                shutil.rmtree(str(uid_dir), ignore_errors=True)
                                stats["mcp_cache"]["c"] += 1
                                stats["mcp_cache"]["b"] += sz
                            except Exception:
                                pass
                    try:
                        if not any(svc_dir.iterdir()):
                            svc_dir.rmdir()
                    except Exception:
                        pass

            MAINTENANCE_STATE["percent"] = 45
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step4_drop", eff_lang)
            downloads_root = Path(DOWNLOADS_DIR)
            if downloads_root.exists() and downloads_root.is_dir():
                active_wf_set = set(n8n_active_ids)
                for uid_dir in downloads_root.iterdir():
                    if not uid_dir.is_dir() or uid_dir.name.startswith("."):
                        continue
                    
                    # 1. Purge Utilisateur Orphelin
                    if uid_dir.name not in valid_ids:
                        try:
                            sz = _get_tree_size(str(uid_dir))
                            shutil.rmtree(str(uid_dir), ignore_errors=True)
                            stats["drop_users"]["c"] += 1
                            stats["drop_users"]["b"] += sz
                        except Exception:
                            pass
                        continue

                    valid_u_chats = user_valid_chats.get(uid_dir.name, set())
                    for cid_dir in uid_dir.iterdir():
                        if not cid_dir.is_dir() or cid_dir.name.startswith("."):
                            continue
                        
                        # 2. Purge Chat Orphelin (vérification stricte par propriétaire)
                        if cid_dir.name not in valid_u_chats:
                            try:
                                sz = _get_tree_size(str(cid_dir))
                                shutil.rmtree(str(cid_dir), ignore_errors=True)
                                stats["drop_chats"]["c"] += 1
                                stats["drop_chats"]["b"] += sz
                            except Exception:
                                pass
                            continue
                            
                        # 3. Purge Workflows N8N (Les dossiers "browser" sont purgés avec cid_dir)
                        n8n_dir = cid_dir / "n8n"
                        if n8n_whitelist_complete and n8n_dir.exists() and n8n_dir.is_dir():
                            for wf_dir in n8n_dir.iterdir():
                                if wf_dir.is_dir() and wf_dir.name not in active_wf_set:
                                    try:
                                        sz = _get_tree_size(str(wf_dir))
                                        shutil.rmtree(str(wf_dir), ignore_errors=True)
                                        stats["drop_n8n"]["c"] += 1
                                        stats["drop_n8n"]["b"] += sz
                                    except Exception:
                                        pass

            MAINTENANCE_STATE["percent"] = 55
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step4_fs", eff_lang)
            libs_warning_line = ""

            # --- A. Purge des dossiers de l'Espace Personnel ---
            if config.get("purge_orphaned_users", False):
                for folder in os.listdir(ECHO_USERS_ROOT):
                    if folder.startswith("."):
                        continue
                    folder_path = os.path.join(ECHO_USERS_ROOT, folder)
                    if os.path.isdir(folder_path) and folder not in valid_ids:
                        sz = _get_tree_size(folder_path)
                        # Dénombrement préalable des session.db contenues
                        u_s_db_count = 0
                        u_s_db_size = 0
                        for root, _, files in os.walk(folder_path):
                            for fn in files:
                                if fn == "session.db" or _ENGINE_DB_FILE_RE.match(fn):
                                    f_p = os.path.join(root, fn)
                                    try:
                                        u_s_db_size += os.path.getsize(f_p)
                                        if fn == "session.db":
                                            u_s_db_count += 1
                                    except Exception:
                                        pass
                        shutil.rmtree(folder_path, ignore_errors=True)
                        if not os.path.exists(folder_path):
                            stats["users"]["c"] += 1
                            stats["users"]["b"] += sz
                            stats["sessions_db"]["c"] += u_s_db_count
                            stats["sessions_db"]["b"] += u_s_db_size

            if config.get("purge_orphaned_chats", False):
                for folder in os.listdir(ECHO_USERS_ROOT):
                    if folder.startswith("."):
                        continue
                    folder_path = os.path.join(ECHO_USERS_ROOT, folder)
                    if not os.path.isdir(folder_path):
                        continue
                    valid_u_chats = user_valid_chats.get(folder, set())
                    user_chats_dir = os.path.join(folder_path, "chats")
                    if os.path.exists(user_chats_dir):
                        for cdir in os.listdir(user_chats_dir):
                            cdir_path = os.path.join(user_chats_dir, cdir)
                            if os.path.isdir(cdir_path):
                                chat_id = cdir
                                if chat_id not in valid_u_chats:
                                    s_db_path = os.path.join(cdir_path, "session.db")
                                    has_s_db = os.path.exists(s_db_path)
                                    s_db_size = os.path.getsize(s_db_path) if has_s_db else 0
                                    try:
                                        for fn in os.listdir(cdir_path):
                                            if _ENGINE_DB_FILE_RE.match(fn):
                                                fp_eng = os.path.join(cdir_path, fn)
                                                if os.path.isfile(fp_eng):
                                                    s_db_size += os.path.getsize(fp_eng)
                                    except OSError:
                                        pass
                                    sz = _get_tree_size(cdir_path)
                                    shutil.rmtree(cdir_path, ignore_errors=True)
                                    if not os.path.exists(cdir_path):
                                        stats["chats"]["c"] += 1
                                        stats["chats"]["b"] += sz
                                        if has_s_db:
                                            stats["sessions_db"]["c"] += 1
                                        if s_db_size > 0:
                                            stats["sessions_db"]["b"] += s_db_size
                    # Nettoyage des dossiers fantômes hors SSoT (ex: system ou email) dépourvus de chats valides
                    if folder not in valid_ids and len(folder) <= 30:
                        sz = _get_tree_size(folder_path)
                        shutil.rmtree(folder_path, ignore_errors=True)
                        if not os.path.exists(folder_path):
                            stats["users"]["c"] += 1
                            stats["users"]["b"] += sz

                # --- A.bis Purge Granulaire des Fichiers (Topologie Unifiée v6 : maître users/{uid}/files) ---
                if HAS_ECHO_LIBS and ECHO_GC_GRACE_PERIOD_SEC is not None:
                    MAINTENANCE_STATE["percent"] = 65
                    MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step4_files", eff_lang)
                    grace_period = time.time() - ECHO_GC_GRACE_PERIOD_SEC

                    # Étape 1 : Cartographier les symlinks valides dans les chats actifs (et purger les symlinks cassés)
                    active_symlink_targets = set()
                    for folder in valid_ids:
                        valid_u_chats = user_valid_chats.get(folder, set())
                        user_chats_dir = os.path.join(ECHO_USERS_ROOT, folder, "chats")
                        if os.path.exists(user_chats_dir):
                            for cdir in os.listdir(user_chats_dir):
                                if cdir in valid_u_chats:
                                    chat_files_dir = os.path.join(user_chats_dir, cdir, "files")
                                    if os.path.exists(chat_files_dir):
                                        for f_name in os.listdir(chat_files_dir):
                                            f_path = os.path.join(chat_files_dir, f_name)
                                            if os.path.islink(f_path):
                                                if os.path.exists(f_path):
                                                    try:
                                                        active_symlink_targets.add(os.path.realpath(f_path))
                                                    except Exception:
                                                        pass
                                                else:
                                                    try:
                                                        os.unlink(f_path)
                                                        stats["files"]["c"] += 1
                                                    except Exception:
                                                        pass

                    # Étape 2 : Nettoyer users/<uid>/files/ (dead symlinks v6 + physiques orphelins hors webui.db et hors chats actifs)
                    for folder in valid_ids:
                        user_files_dir = os.path.join(ECHO_USERS_ROOT, folder, "files")
                        valid_u_fids = user_valid_file_ids.get(folder, set())
                        if os.path.exists(user_files_dir):
                            for f_name in os.listdir(user_files_dir):
                                f_path = os.path.join(user_files_dir, f_name)
                                if os.path.islink(f_path):
                                    # Topologie A v6 : symlink miroir vers chats/<cid>/files devenu mort après purge du chat
                                    if not os.path.exists(f_path):
                                        try:
                                            os.unlink(f_path)
                                            stats["files"]["c"] += 1
                                        except Exception:
                                            pass
                                elif os.path.isfile(f_path):
                                    file_prefix = f_name.split("_", 1)[0]
                                    real_fp = os.path.realpath(f_path)
                                    is_referenced = (
                                        real_fp in active_symlink_targets
                                        or f_path in active_symlink_targets
                                        or file_prefix in valid_u_fids
                                        or f_name in valid_u_fids
                                    )
                                    if not is_referenced and os.path.getmtime(f_path) < grace_period:
                                        try:
                                            sz = os.path.getsize(f_path) if os.path.exists(f_path) else 0
                                            os.remove(f_path)
                                            stats["files"]["c"] += 1
                                            stats["files"]["b"] += sz
                                        except Exception:
                                            pass

                    # Étape 3 : Purge résiduelle historique d'UPLOADS_DIR (aucune nouvelle écriture/symlink n'y est créée)
                    if os.path.exists(UPLOADS_DIR):
                        users_root_real = os.path.realpath(ECHO_USERS_ROOT)
                        for f_name in os.listdir(UPLOADS_DIR):
                            f_path = os.path.join(UPLOADS_DIR, f_name)
                            if os.path.islink(f_path):
                                try:
                                    target_real = os.path.realpath(f_path)
                                except Exception:
                                    target_real = ""
                                if not os.path.exists(f_path) or target_real.startswith(users_root_real + os.sep):
                                    try:
                                        os.unlink(f_path)
                                        stats["files"]["c"] += 1
                                    except Exception:
                                        pass
                            elif os.path.isfile(f_path):
                                file_prefix = f_name.split("_", 1)[0]
                                if (
                                    file_prefix not in all_valid_file_ids
                                    and f_name not in all_valid_file_ids
                                    and os.path.getmtime(f_path) < grace_period
                                ):
                                    try:
                                        sz = os.path.getsize(f_path)
                                        os.remove(f_path)
                                        stats["files"]["c"] += 1
                                        stats["files"]["b"] += sz
                                    except Exception:
                                        pass

                    # Étape 3.bis : Purge des fichiers de staging multipart orphelins dans .tmp_uploads
                    if os.path.isdir(TMP_UPLOADS_DIR):
                        for f_name in os.listdir(TMP_UPLOADS_DIR):
                            f_path = os.path.join(TMP_UPLOADS_DIR, f_name)
                            try:
                                if os.path.islink(f_path):
                                    os.unlink(f_path)
                                    stats["files"]["c"] += 1
                                elif os.path.isfile(f_path) and os.path.getmtime(f_path) < grace_period:
                                    sz = os.path.getsize(f_path)
                                    os.remove(f_path)
                                    stats["files"]["c"] += 1
                                    stats["files"]["b"] += sz
                            except Exception:
                                pass

            # --- A.ter Purge des Branches Mortes (SQLite & Qdrant) ---
            if not HAS_ECHO_LIBS:
                libs_warning_line = (
                    f"<br>⚠️ <b class='text-warning'>{html.escape(t('echo.portal.admin.pruning.libs_missing_title', eff_lang))}</b>"
                    f" : {html.escape(t('echo.portal.admin.pruning.libs_missing_body', eff_lang))}"
                )
            elif config.get("purge_dead_branches", True):
                MAINTENANCE_STATE["percent"] = 70
                MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step4_branches", eff_lang)
                grace_period = time.time() - ECHO_GC_GRACE_PERIOD_SEC
                if os.path.exists(OWUI_DB_PATH):
                    try:
                        with open_sqlite_db(OWUI_DB_PATH, readonly=True, timeout=15.0) as w_conn:
                            for uid in valid_ids:
                                chats_root = os.path.join(ECHO_USERS_ROOT, uid, "chats")
                                if not os.path.exists(chats_root):
                                    continue
                                for cid in user_valid_chats.get(uid, set()):
                                    chat_dir = os.path.join(chats_root, cid)
                                    session_db_path = os.path.join(chat_dir, "session.db")
                                    if not os.path.isfile(session_db_path):
                                        if os.path.isdir(chat_dir):
                                            try:
                                                for fn in os.listdir(chat_dir):
                                                    if _ENGINE_DB_FILE_RE.match(fn):
                                                        eng_p = os.path.join(chat_dir, fn)
                                                        if os.path.isfile(eng_p) and os.path.getmtime(eng_p) < grace_period:
                                                            for sfx in ("", "-wal", "-shm"):
                                                                if os.path.exists(eng_p + sfx):
                                                                    try:
                                                                        os.remove(eng_p + sfx)
                                                                    except OSError:
                                                                        pass
                                            except OSError:
                                                pass
                                        continue
                                    res = gc_session_db(session_db_path, w_conn, cid, grace_period, dry_run=False)
                                    if res.get("status") == "purged":
                                        stats["dead_branches"]["chats"] += 1
                                        stats["dead_branches"]["rows"] += sum(res.get("counts", {}).values())
                                        rag_seeds = res.get("rag_seeds") or []
                                        if rag_seeds and HAS_HTTPX:
                                            stats["dead_branches"]["rag_points"] += _delete_rag_points(uid, cid, rag_seeds)
                    except Exception as e:
                        logger.error(f"Erreur GC branches mortes : {e}")

            # --- A.quater Purge des captures & clips browserviews éphémères (SSOT echo_browser_lib) ---
            if HAS_HTTPX and valid_ids:
                try:
                    active_bv_sessions = None
                    try:
                        nav_base = os.environ.get("NAVIGATION_ENGINE_URL", BROWSER_WORKER_URL).rstrip("/")
                        bv_resp = httpx.get(f"{nav_base}/sessions", timeout=5)
                        if bv_resp.status_code == 200:
                            bv_data = bv_resp.json()
                            if isinstance(bv_data, dict) and bv_data.get("status") == "success":
                                active_bv_sessions = set(bv_data.get("active_sessions") or [])
                    except Exception:
                        active_bv_sessions = None

                    if active_bv_sessions is not None:
                        for uid in valid_ids:
                            chats_root = os.path.join(ECHO_USERS_ROOT, uid, "chats")
                            if not os.path.exists(chats_root):
                                continue
                            for cid in user_valid_chats.get(uid, set()):
                                chat_dir = os.path.join(chats_root, cid)
                                session_db_path = os.path.join(chat_dir, "session.db")
                                if not os.path.isfile(session_db_path):
                                    continue
                                if cleanup_expired_browserviews_sync is not None:
                                    try:
                                        cleanup_expired_browserviews_sync(
                                            uid,
                                            cid,
                                            active_session_ids=active_bv_sessions,
                                            min_age_sec=BROWSER_TRANSIENT_GRACE_SEC,
                                        )
                                    except Exception as e:
                                        logger.warning(f"Erreur GC browserviews SSOT ({uid}/{cid}) : {e}")
                                else:
                                    bv_dir = os.path.join(chat_dir, "browserviews")
                                    files_dir = os.path.join(chat_dir, "files")
                                    kept_fnames = set()
                                    now_ts = time.time()
                                    try:
                                        with open_sqlite_db(session_db_path, timeout=10.0) as s_conn:
                                            rows = s_conn.execute(
                                                "SELECT id, name, status, metadata, created_at FROM echo_resources WHERE resource_type = 'browserview'"
                                            ).fetchall()
                                            del_ids = []
                                            for r_id, r_name, r_status, r_meta, r_created_at in rows:
                                                meta = {}
                                                if r_meta:
                                                    try:
                                                        parsed = json.loads(r_meta)
                                                        if isinstance(parsed, dict):
                                                            meta = parsed
                                                    except Exception:
                                                        meta = {}
                                                fname = os.path.basename(r_name or "") or f"{r_id}_frame.jpg"
                                                clip_names = []
                                                raw_clip = os.path.basename(str(meta.get("clip_filename") or ""))
                                                if raw_clip:
                                                    clip_names.append(raw_clip)
                                                def_clip = f"{r_id}{BROWSER_CLIP_EXT}"
                                                if def_clip not in clip_names:
                                                    clip_names.append(def_clip)
                                                if r_status == "retained" or meta.get("retained") is True:
                                                    kept_fnames.add(fname)
                                                    kept_fnames.update(clip_names)
                                                    continue
                                                item_ts = float(meta.get("timestamp") or r_created_at or 0)
                                                if item_ts > 0 and (now_ts - item_ts) < BROWSER_TRANSIENT_GRACE_SEC:
                                                    kept_fnames.add(fname)
                                                    kept_fnames.update(clip_names)
                                                    continue
                                                sess_id = meta.get("session_id") or cid
                                                if sess_id not in active_bv_sessions:
                                                    for b_dir in (bv_dir, files_dir):
                                                        for cand_name in (fname, *clip_names):
                                                            fp = os.path.join(b_dir, cand_name)
                                                            if os.path.isfile(fp):
                                                                try:
                                                                    os.unlink(fp)
                                                                except Exception:
                                                                    pass
                                                    del_ids.append((r_id,))
                                                else:
                                                    kept_fnames.add(fname)
                                                    kept_fnames.update(clip_names)
                                            if del_ids:
                                                s_conn.executemany("DELETE FROM echo_resources WHERE id = ?", del_ids)
                                    except Exception:
                                        pass
                                    if os.path.isdir(bv_dir):
                                        now_ts = time.time()
                                        for entry in os.listdir(bv_dir):
                                            if not entry.endswith(("_frame.jpg", "_frame.png", BROWSER_CLIP_EXT)) or entry in kept_fnames:
                                                continue
                                            fp = os.path.join(bv_dir, entry)
                                            if os.path.isfile(fp) and (now_ts - os.path.getmtime(fp) > 60.0):
                                                try:
                                                    os.unlink(fp)
                                                except Exception:
                                                    pass
                except Exception as e:
                    logger.error(f"Erreur GC browserviews : {e}")

            # --- A.quinquies Purge filet de sécurité des sous-agents purgés expirés (Contrat C2) ---
            if cleanup_expired_purged_subagents_sync is not None and valid_ids:
                purged_subagents_total = 0
                for uid in valid_ids:
                    chats_root = os.path.join(ECHO_USERS_ROOT, uid, "chats")
                    if not os.path.exists(chats_root):
                        continue
                    for cid in user_valid_chats.get(uid, set()):
                        session_db_path = os.path.join(chats_root, cid, "session.db")
                        if not os.path.isfile(session_db_path):
                            continue
                        try:
                            purged_subagents_total += int(cleanup_expired_purged_subagents_sync(uid, cid) or 0)
                        except Exception as e:
                            logger.warning(f"Erreur GC sous-agents purgés ({uid}/{cid}) : {e}")
                if purged_subagents_total > 0:
                    logger.info(f"🧹 [ECHO-LIFECYCLE] {purged_subagents_total} sous-agent(s) purgé(s) expiré(s) supprimé(s).")

            # --- B. Purge Temporelle des Souvenirs & Garbage Collection (Qdrant) ---
            MAINTENANCE_STATE["percent"] = 75
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step5_qdrant", eff_lang)
            if HAS_HTTPX and valid_ids:
                try:
                    # Test de disponibilité globale Qdrant
                    r = httpx.get(f"{QDRANT_URL}/collections", timeout=5)
                    if r.status_code == 200:
                        # 1) Utilisateurs orphelins
                        if config.get("purge_orphaned_users", False):
                            httpx.post(f"{QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/delete", 
                                       json={"filter": {"must_not": [{"key": "user_id", "match": {"any": list(valid_ids)}}]}}, 
                                       timeout=30)
                            httpx.post(f"{QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points/delete", 
                                       json={"filter": {"must_not": [{"key": "user_id", "match": {"any": list(valid_ids)}}]}}, 
                                       timeout=30)
                        
                        # 2) Chats orphelins & TTL
                        now = int(time.time())
                        ttl_cfg = config.get("memory_ttl", DEFAULT_MAINT_CONFIG["memory_ttl"])
                        ttl_map = {
                            1: int(ttl_cfg.get("lvl1", 30)) * 86400,
                            2: int(ttl_cfg.get("lvl2", 60)) * 86400,
                            3: int(ttl_cfg.get("lvl3", 180)) * 86400,
                            4: int(ttl_cfg.get("lvl4", 365)) * 86400,
                            5: int(ttl_cfg.get("lvl5", 540)) * 86400
                        }
                        
                        for uid in valid_ids:
                            str_uid = str(uid)
                            # Purge Chats
                            if config.get("purge_orphaned_chats", False):
                                valid_chat_ids_for_qdrant = list(user_valid_chats.get(str_uid, set())) + ["consolidated"]
                                payload = {
                                    "filter": {
                                        "must": [{"key": "user_id", "match": {"value": str_uid}}],
                                        "must_not": [{"key": "chat_id", "match": {"any": valid_chat_ids_for_qdrant}}]
                                    }
                                }
                                httpx.post(f"{QDRANT_URL}/collections/{COLLECTION_SESSION_RAG}/points/delete", json=payload, timeout=30)
                            
                            # Decay TTL
                            for level, seconds in ttl_map.items():
                                if seconds <= 0:
                                    continue
                                decay_filter: dict = {
                                    "must": [
                                        {"key": "user_id", "match": {"value": str_uid}},
                                        {"key": "memory_importance", "match": {"value": level}},
                                        {"key": "timestamp", "range": {"lt": now - seconds}},
                                    ]
                                }
                                if config.get("exempt_styles_ttl", True):
                                    decay_filter["must_not"] = [
                                        {"key": "artifact_name", "match": {"value": META_ARTIFACT_WRITING_STYLES}}
                                    ]
                                decay_payload = {"filter": decay_filter}
                                httpx.post(f"{QDRANT_URL}/collections/{COLLECTION_META_ARTIFACTS}/points/delete", json=decay_payload, timeout=30)
                        
                        qdrant_synced = True
                        
                        # --- B.1 Consolidation Lvl1 -> Lvl2 ---
                        MAINTENANCE_STATE["percent"] = 85
                        MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step6_consolidation", eff_lang)
                        total_promoted = 0
                        for uid in valid_ids:
                            result = consolidate_memories_for_user(uid, config)
                            total_promoted += result.get("points_promoted", 0)
                        stats["promoted_clusters"] = total_promoted
                except Exception as e:
                    print(f"[ECHO-LIFECYCLE] ❌ Erreur Qdrant : {e}")

            # --- C. Synchronisation Base de Données (Purge des Lignes Orphelines & Fichiers Fantômes) ---
            MAINTENANCE_STATE["percent"] = 92
            MAINTENANCE_STATE["status"] = t("echo.portal.admin.pruning.status_step7_db", eff_lang)
            try:
                with open_sqlite_db(WEBUI_DB_PATH, timeout=10.0) as conn:
                    orphans_db = 0
                    tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                    tables_set = set(tables)
                    if config.get("purge_orphaned_users", False):
                        for table in tables:
                            if table == "user":
                                continue
                            try:
                                cols = [col[1] for col in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                                if "user_id" in cols:
                                    cur_del = conn.execute(
                                        f"DELETE FROM {table} WHERE user_id IS NOT NULL AND user_id != '' AND user_id NOT IN (SELECT id FROM user)"
                                    )
                                    if cur_del.rowcount and cur_del.rowcount > 0:
                                        orphans_db += cur_del.rowcount
                            except Exception as te:
                                print(f"⚠️ [ECHO-GC] Erreur purge orphelins table {table} : {te}")
                        # Tables ECHO-UI v6 liées aux utilisateurs sans colonne user_id
                        for extra_tbl, extra_sql in (
                            ("auth", "DELETE FROM auth WHERE id NOT IN (SELECT id FROM user)"),
                            ("access_grant", "DELETE FROM access_grant WHERE principal_type = 'user' AND principal_id != '*' AND principal_id NOT IN (SELECT id FROM user)"),
                            ("automation_run", "DELETE FROM automation_run WHERE automation_id NOT IN (SELECT id FROM automation)" if "automation" in tables_set else ""),
                        ):
                            if extra_tbl in tables_set and extra_sql:
                                try:
                                    cur_del = conn.execute(extra_sql)
                                    if cur_del.rowcount and cur_del.rowcount > 0:
                                        orphans_db += cur_del.rowcount
                                except Exception as te:
                                    print(f"⚠️ [ECHO-GC] Erreur purge orphelins table {extra_tbl} : {te}")
                    elif config.get("purge_orphaned_chats", False):
                        try:
                            cur_del = conn.execute(
                                "DELETE FROM chat WHERE user_id IS NOT NULL AND user_id != '' AND user_id NOT IN (SELECT id FROM user)"
                            )
                            if cur_del.rowcount and cur_del.rowcount > 0:
                                orphans_db += cur_del.rowcount
                        except Exception as te:
                            print(f"⚠️ [ECHO-GC] Erreur purge chats orphelins table chat : {te}")

                    # Purge dédiée des compagnons de canal orphelins (exécutée indépendamment de purge_orphaned_users)
                    try:
                        cur_del = conn.execute(
                            "DELETE FROM chat "
                            "WHERE json_extract(meta, '$.is_channel_partner') = 1 "
                            "AND (json_extract(meta, '$.channel_id') IS NULL "
                            "OR json_extract(meta, '$.channel_id') NOT IN (SELECT id FROM chat WHERE id IS NOT NULL))"
                        )
                        if cur_del.rowcount and cur_del.rowcount > 0:
                            orphans_db += cur_del.rowcount
                    except Exception as te:
                        print(f"⚠️ [ECHO-GC] Erreur purge partenaires canaux orphelins table chat : {te}")

                    # Purge des tables enfants liées aux chats supprimés (chat_message, chat_file, chat_view_state)
                    if "chat" in tables_set:
                        for child_tbl in ("chat_message", "chat_file", "chat_view_state"):
                            if child_tbl in tables_set:
                                try:
                                    cur_del = conn.execute(
                                        f"DELETE FROM {child_tbl} WHERE chat_id NOT IN (SELECT id FROM chat)"
                                    )
                                    if cur_del.rowcount and cur_del.rowcount > 0:
                                        orphans_db += cur_del.rowcount
                                except Exception as te:
                                    print(f"⚠️ [ECHO-GC] Erreur purge orphelins table {child_tbl} : {te}")

                    file_cols = {col[1] for col in conn.execute("PRAGMA table_info(file)").fetchall()}
                    if "path" in file_cols:
                        db_files = conn.execute("SELECT id, user_id, path FROM file").fetchall()
                    else:
                        db_files = [(r[0], r[1], None) for r in conn.execute("SELECT id, user_id FROM file").fetchall()]
                    for file_id, file_user_id, file_path in db_files:
                        file_exists_on_disk = bool(file_path and os.path.isfile(file_path))
                        if not file_exists_on_disk:
                            user_files_dir = os.path.join(ECHO_USERS_ROOT, str(file_user_id), "files")
                            if os.path.exists(user_files_dir):
                                for f_name in os.listdir(user_files_dir):
                                    if f_name.startswith(str(file_id)) and os.path.isfile(os.path.join(user_files_dir, f_name)):
                                        file_exists_on_disk = True
                                        break
                        if not file_exists_on_disk:
                            conn.execute("DELETE FROM file WHERE id = ?", (file_id,))
                            orphans_db += 1
                            
                    if orphans_db > 0:
                        conn.commit()
                        print(f"🧹 [ECHO-GC] {orphans_db} entrées fantômes/orphelines purgées de webui.db")
            except Exception as e:
                print(f"⚠️ [ECHO-GC] Erreur lors de la synchronisation BDD (Fichiers) : {e}")
        except Exception as e:
            # Trace complète : une erreur ici court-circuite toute la purge FS/Qdrant/BDD
            pruning_error = f"{type(e).__name__}: {e}"
            print(f"[ECHO-LIFECYCLE] ❌ Erreur DB/Espace Personnel : {pruning_error}\n{traceback.format_exc()}")
        
    # --- D. Observabilité & Logs Unifiés (telemetry.db, audit.db, debug_logs/) ---
    already_vacuumed: set[str] = set()
    try:
        obs_res = prune_observability_data(config)
        stats["observability"] = obs_res
        stats["sqlite_vacuumed"] += obs_res.get("dbs_optimized", 0)
        already_vacuumed.update(
            os.path.abspath(p) for p in (obs_res.get("vacuumed_paths") or [])
        )
    except Exception as obs_e:
        print(f"⚠️ [ECHO-OBS-GC] Erreur étape D observabilité : {obs_e}")

    # 3. Vacuum (Uniquement si le cycle ne s'est pas interrompu sur une erreur critique)
    MAINTENANCE_STATE["percent"] = 96
    if not pruning_error:
        tel_db_path = os.path.join(OWUI_DATA_ROOT, "telemetry.db")
        aud_db_path = os.path.join(OWUI_DATA_ROOT, "audit.db")
        try:
            from echo_telemetry import get_telemetry_db_path
            tel_db_path = get_telemetry_db_path() or tel_db_path
        except Exception:
            pass
        try:
            from echo_audit import get_audit_db_path
            aud_db_path = get_audit_db_path() or aud_db_path
        except Exception:
            pass

        candidate_dbs: list[str] = []
        if os.path.isdir(ECHO_USERS_ROOT):
            for root, _, files in os.walk(ECHO_USERS_ROOT):
                for f in files:
                    if f.endswith('.db'):
                        candidate_dbs.append(os.path.join(root, f))
        candidate_dbs.extend([
            N8N_DB_PATH,
            WEBUI_DB_PATH,
            AUTH_DB_PATH,
            AUTH_AUDIT_DB_PATH,
            tel_db_path,
            aud_db_path,
        ])
        for db_path in candidate_dbs:
            if not db_path:
                continue
            abs_p = os.path.abspath(db_path)
            if abs_p in already_vacuumed:
                continue
            if compact_sqlite_db(db_path, mode="vacuum"):
                already_vacuumed.add(abs_p)
                stats["sqlite_vacuumed"] += 1
                
    sqlite_ghosts = locals().get('orphans_db', 0)
    stats['sqlite_ghosts'] = sqlite_ghosts

    # Ligne d'erreur échappée (le rapport est rendu en HTML brut via | safe)
    error_line = (
        f"<br>⚠️ <b class='text-danger'>{html.escape(t('echo.portal.admin.pruning.report_interrupted', eff_lang))}</b> : {html.escape(pruning_error)}"
        if pruning_error else ""
    )
    qdrant_status_lbl = (
        t("echo.portal.admin.pruning.qdrant_synced", eff_lang)
        if qdrant_synced
        else t("echo.portal.admin.pruning.qdrant_skipped", eff_lang)
    )

    obs_stats = stats.get("observability") or {}
    obs_tel = obs_stats.get("telemetry") or {}
    obs_aud = obs_stats.get("audit") or {}
    obs_logs = obs_stats.get("debug_logs") or {"c": 0, "b": 0}
    obs_tel_pruned = int(obs_tel.get("deleted_ttl", 0) or 0) + int(obs_tel.get("deleted_quota", 0) or 0)
    obs_auth_aud = obs_stats.get("auth_audit") or {}
    obs_aud_pruned = (
        int(obs_aud.get("pruned_count", 0) or 0)
        + int(obs_auth_aud.get("pruned_count", 0) or 0)
    )
    obs_profile_lbl = html.escape(str(obs_stats.get("profile", "economic")))

    final_report = f"""
    <div style='line-height: 1.4;'>
        <b><i class='bi bi-trash text-danger'></i> {html.escape(t('echo.portal.admin.pruning.report_title', eff_lang))}</b><br>
        👤 <b>{html.escape(t('echo.portal.admin.report.users', eff_lang))}</b> : {stats['users']['c']} <i>({_format_bytes(stats['users']['b'], lang=eff_lang)})</i><br>
        💬 <b>{html.escape(t('echo.portal.admin.report.chats', eff_lang))}</b> : {stats['chats']['c']} {html.escape(t('echo.portal.admin.pruning.orphans_word', eff_lang))} ({stats['sessions_db']['c']} session.db) <i>({_format_bytes(stats['chats']['b'], lang=eff_lang)})</i><br>
        🌿 <b>{html.escape(t('echo.portal.admin.report.dead_branches', eff_lang))}</b> : {stats['dead_branches']['chats']} {html.escape(t('echo.portal.admin.report.chats_lower', eff_lang))}, {stats['dead_branches']['rows']} {html.escape(t('echo.portal.admin.pruning.sqlite_rows_lower', eff_lang))}, {stats['dead_branches']['rag_points']} {html.escape(t('echo.portal.admin.report.vectors_lower', eff_lang))}<br>
        🗂️ <b>{html.escape(t('echo.portal.admin.report.files_fs', eff_lang))}</b> : {stats['files']['c']} <i>({_format_bytes(stats['files']['b'], lang=eff_lang)})</i><br>
        🔑 <b>{html.escape(t('echo.portal.admin.report.mcp_cache', eff_lang))}</b> : {stats['mcp_cache']['c']} <i>({_format_bytes(stats['mcp_cache']['b'], lang=eff_lang)})</i><br>
        📥 <b>{html.escape(t('echo.portal.admin.report.drop_zones', eff_lang))}</b> : {stats['drop_users']['c']} {html.escape(t('echo.portal.admin.report.users_short', eff_lang))}, {stats['drop_chats']['c']} {html.escape(t('echo.portal.admin.report.chats_short', eff_lang))}, {stats['drop_n8n']['c']} N8N <i>({html.escape(t('echo.portal.admin.report.freed', eff_lang))}: {_format_bytes(stats['drop_users']['b'] + stats['drop_chats']['b'] + stats['drop_n8n']['b'], lang=eff_lang)})</i><br>
        🧠 <b>Qdrant</b> : {html.escape(qdrant_status_lbl)}<br>
        🧬 <b>{html.escape(t('echo.portal.admin.report.consolidation', eff_lang))}</b> : {stats['promoted_clusters']} {html.escape(t('echo.portal.admin.pruning.clusters_promoted', eff_lang))}<br>
        📊 <b>{html.escape(t('echo.portal.admin.report.obs_label', eff_lang))}</b> ({obs_profile_lbl}) : {obs_tel_pruned} {html.escape(t('echo.portal.admin.report.obs_tel_pruned', eff_lang))}, {obs_aud_pruned} {html.escape(t('echo.portal.admin.report.obs_aud_pruned', eff_lang))}, {obs_logs.get('c', 0)} {html.escape(t('echo.portal.admin.report.obs_logs_pruned', eff_lang))} <i>({_format_bytes(obs_logs.get('b', 0), lang=eff_lang)})</i><br>
        🗃️ <b>SQLite</b> : {stats['sqlite_ghosts']} {html.escape(t('echo.portal.admin.report.ghosts', eff_lang))}, {stats['sqlite_vacuumed']} {html.escape(t('echo.portal.admin.report.dbs_optimized', eff_lang))}{libs_warning_line}{error_line}
    </div>
    """
    config["last_run"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_maint_config(config)
    if not silent:
        save_maint_report(final_report)
    return final_report, stats
