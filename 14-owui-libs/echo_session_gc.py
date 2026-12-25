# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Session GC
author: ECHO Framework
version: 6.65.4.1
description: Purge des branches mortes, filtrage RAG par branche active et provenance des productions (stdlib-only).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.4.1: Ajout de purge_expired_side_chats_in_conn (TTL side_chat_threads/side_meta:*/thread_continuity) appelée dans gc_session_db avant le retour anticipé dead.is_empty.
# 6.51.3.1: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.
# 6.40.1.1: Purge transactionnelle de standalone_tasks dans purge_dead_set et nettoyage best-effort de chat.tasks dans gc_session_db.
# 6.35.5.1: Priorité SSoT chat_message et tolérance chat.chat NULL/squelette dans load_owui_live_message_ids et load_owui_live_parent_map.
# 6.21.12.1: Élagage des bornes context_checkpoint via prune_checkpoint_payload(dead_msg_ids) sous SAVEPOINT echo_purge_dead dans purge_dead_set.

import argparse
from contextlib import closing
from dataclasses import dataclass
import json
import os
import sqlite3
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
import urllib.error
import urllib.request
import uuid

from echo_constants import (
    COLLECTION_SESSION_RAG,
    ECHO_GC_GRACE_PERIOD_SEC,
    ECHO_QDRANT_URL,
    ECHO_SIDE_CHAT_TTL_SEC,
    ECHO_USERS_ROOT,
    SESSION_RAG_CONVERSATION_SOURCE_ID,
    SIDE_CHAT_META_PREFIX,
    prune_checkpoint_payload,
)
from echo_db_schema import (
    DB_KIND_SESSION,
    ENGINE_DB_FILENAME_RE,
    EchoDbMissingError,
    EchoDbOutdatedError,
    ensure_db,
    extract_call_ids_from_json,
    open_db,
)

# Réexport explicite de l'extracteur d'appels d'outils
__all__ = [
    "extract_call_ids_from_json",
    "build_session_rag_point_id",
    "load_owui_live_message_ids",
    "load_owui_live_parent_map",
    "DeadSet",
    "compute_dead_set",
    "purge_dead_set",
    "purge_expired_side_chats_in_conn",
    "sync_shadow_parent_ids",
    "gc_session_db",
    "gc_all",
    "build_branch_rag_filter",
    "is_point_in_branch",
    "resource_provenance",
    "backfill_rag_message_ids",
    "cli",
]


# ==============================================================================
# CALCUL D'IDENTIFIANTS RAG FACTORISÉ (LOTS 1, 2)
# ==============================================================================

def build_session_rag_point_id(
    uid: str,
    chat_id: str,
    source_id: str,
    index: int,
    unique_seed: Optional[str] = None,
    sub_sid: Optional[str] = None,
) -> str:
    """Reproduction exacte de la formule d'ID de point Qdrant de echo_gemini_client.py L583-585."""
    sub_prefix = f"{sub_sid}_" if sub_sid else ""
    seed_str = (
        f"{uid}_{chat_id}_{sub_prefix}{source_id}_{unique_seed}_{index}"
        if unique_seed
        else f"{uid}_{chat_id}_{sub_prefix}{source_id}_{index}"
    )
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, seed_str))


# ==============================================================================
# LECTURE DE L'ARBRE LIVE OPEN WEBUI (FAIL-CLOSED)
# ==============================================================================

def load_owui_live_message_ids(webui_conn: sqlite3.Connection, chat_id: str) -> Optional[Set[str]]:
    """Extrait l'ensemble des message_id vivants dans l'arbre conversationnel d'Open WebUI (table chat_message puis repli chat).

    Renvoie None en cas d'absence du chat ou d'ensemble vide afin d'appliquer une politique Fail-Closed
    stricte : si l'état live d'Open WebUI ne peut pas être établi, aucun GC n'est exécuté.
    """
    row = webui_conn.execute("SELECT id, chat FROM chat WHERE id = ?", (chat_id,)).fetchone()
    if not row:
        return None

    live_ids: Set[str] = set()

    # Lecture prioritaire depuis la table relationnelle SSoT chat_message
    has_chat_msg = webui_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_message'"
    ).fetchone() is not None

    if has_chat_msg:
        prefix = f"{chat_id}-"
        cur = webui_conn.execute("SELECT id FROM chat_message WHERE chat_id = ?", (chat_id,))
        for (mid,) in cur.fetchall():
            if mid:
                s_mid = str(mid)
                if s_mid.startswith(prefix):
                    s_mid = s_mid[len(prefix):]
                live_ids.add(s_mid)

    # Repli legacy sur chat.chat uniquement si chat_message n'a rien renvoyé
    raw_chat = row[1]
    if not live_ids and raw_chat is not None:
        extracted_via_json_each = False
        try:
            cur = webui_conn.execute(
                "SELECT key FROM json_each((SELECT chat FROM chat WHERE id = ?), '$.history.messages')",
                (chat_id,),
            )
            for (k,) in cur.fetchall():
                if k:
                    live_ids.add(str(k))
            extracted_via_json_each = True
        except Exception:
            extracted_via_json_each = False

        if not extracted_via_json_each:
            try:
                chat_obj = json.loads(raw_chat) if isinstance(raw_chat, str) else raw_chat
                if isinstance(chat_obj, dict):
                    hist = chat_obj.get("history") or {}
                    msgs = hist.get("messages") or {}
                    if isinstance(msgs, dict):
                        for k in msgs.keys():
                            if k:
                                live_ids.add(str(k))
            except Exception:
                pass

    if not live_ids:
        return None

    return live_ids


def load_owui_live_parent_map(
    webui_conn: sqlite3.Connection,
    chat_id: str,
) -> Dict[str, Optional[str]]:
    """Extrait la carte {message_id: parent_id} des messages vivants d'un chat dans webui.db."""
    row = webui_conn.execute("SELECT id, chat FROM chat WHERE id = ?", (chat_id,)).fetchone()
    if not row:
        return {}

    parent_map: Dict[str, Optional[str]] = {}

    # Lecture prioritaire depuis la table relationnelle SSoT chat_message
    try:
        has_chat_msg = webui_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_message'"
        ).fetchone() is not None
        if has_chat_msg:
            cols = {c[1] for c in webui_conn.execute("PRAGMA table_info(chat_message)").fetchall()}
            if "parent_id" in cols:
                prefix = f"{chat_id}-"
                cur = webui_conn.execute(
                    "SELECT id, parent_id FROM chat_message WHERE chat_id = ?",
                    (chat_id,),
                )
                for mid, pid in cur.fetchall():
                    if mid:
                        s_mid = str(mid)
                        if s_mid.startswith(prefix):
                            s_mid = s_mid[len(prefix):]
                        s_pid = str(pid) if pid else None
                        if s_pid and s_pid.startswith(prefix):
                            s_pid = s_pid[len(prefix):]
                        parent_map[s_mid] = s_pid
    except Exception:
        pass

    # Repli legacy sur chat.chat uniquement si chat_message n'a rien renvoyé
    raw_chat = row[1]
    if not parent_map and raw_chat is not None:
        try:
            chat_obj = json.loads(raw_chat) if isinstance(raw_chat, str) else raw_chat
            if isinstance(chat_obj, dict):
                hist = chat_obj.get("history") or {}
                msgs = hist.get("messages") or {}
                if isinstance(msgs, dict):
                    for k, v in msgs.items():
                        if k and isinstance(v, dict):
                            raw_pid = v.get("parentId") or v.get("parent_id")
                            parent_map[str(k)] = str(raw_pid) if raw_pid else None
        except Exception:
            pass

    return parent_map


# ==============================================================================
# ALGORITHME DE RÉSOLUTION DES BRANCHES MORTES (DEAD-SET)
# ==============================================================================

@dataclass
class DeadSet:
    """Ensemble des entités orphelines candidates à la purge."""
    message_ids: Set[str]
    cumuls: Set[str]
    call_ids: Set[str]
    rag_seeds: Set[str]

    @property
    def is_empty(self) -> bool:
        return not (self.message_ids or self.cumuls or self.call_ids or self.rag_seeds)


def _resolve_calls_table(session_conn: sqlite3.Connection) -> Optional[str]:
    """Retourne la table d'appels d'outils active ('tool_calls' en v4, sinon repli 'call_bridge')."""
    tbls = {
        r[0]
        for r in session_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "tool_calls" in tbls:
        return "tool_calls"
    if "call_bridge" in tbls:
        return "call_bridge"
    return None


def compute_dead_set(
    session_conn: sqlite3.Connection,
    live_ids: Set[str],
    grace_ts: float,
) -> DeadSet:
    """Calcule l'ensemble 'morts moins vivants' à purger dans une base de session SQLite.

    Logique fondamentale :
    1. Identification des messages morts : tout message_id absent de live_ids dont l'horodatage
       maximal est strictement inférieur à grace_ts (protégeant les créations récentes en vol).
       Les messages présents dans live_ids ou sous délai de grâce forment protected_msg_ids.
    2. Résolution directe par message_id : les tables de session (message_shadows, tool_calls / call_bridge,
       rag_index_state) sont directement rattachées aux identifiants de messages sans index de suture.
    3. Isolement des appels d'outils (call_ids) : un call_id n'est mort que s'il est rattaché
       exclusivement à des messages morts et absent des messages protégés.
    4. Extraction des graines RAG pour invalidation vectorielle dans Qdrant.
    """
    calls_tbl = _resolve_calls_table(session_conn)
    max_ts: Dict[str, float] = {}

    def _collect_ts(query: str) -> None:
        try:
            for mid, ts in session_conn.execute(query).fetchall():
                if mid and not str(mid).isdigit():
                    s_mid = str(mid)
                    val = float(ts or 0)
                    if s_mid not in max_ts or val > max_ts[s_mid]:
                        max_ts[s_mid] = val
        except Exception:
            pass

    _collect_ts("SELECT message_id, updated_at FROM message_shadows WHERE message_id IS NOT NULL")
    if calls_tbl is not None:
        _collect_ts(f"SELECT message_id, timestamp FROM {calls_tbl} WHERE message_id IS NOT NULL")
    _collect_ts("SELECT message_id, embedded_at FROM rag_index_state WHERE message_id IS NOT NULL")

    dead_message_ids: Set[str] = set()
    protected_msg_ids: Set[str] = set()

    for mid, ts in max_ts.items():
        if mid in live_ids or ts >= grace_ts:
            protected_msg_ids.add(mid)
        else:
            dead_message_ids.add(mid)

    if not dead_message_ids:
        return DeadSet(set(), set(), set(), set())

    final_dead_cumuls: Set[str] = set()

    # --- Résolution des call_ids ---
    dead_calls: Set[str] = set()
    live_calls: Set[str] = set()

    if calls_tbl is not None:
        try:
            cb_rows = session_conn.execute(f"SELECT call_id, message_id FROM {calls_tbl}").fetchall()
            for cid, mid in cb_rows:
                if not cid:
                    continue
                s_mid = str(mid) if mid else None
                if s_mid in dead_message_ids:
                    dead_calls.add(str(cid))
                elif s_mid in protected_msg_ids:
                    live_calls.add(str(cid))
        except Exception:
            pass

    try:
        ms_rows = session_conn.execute(
            "SELECT message_id, full_parts_json FROM message_shadows WHERE full_parts_json IS NOT NULL"
        ).fetchall()
        for mid, raw_json in ms_rows:
            s_mid = str(mid) if mid else None
            extracted = extract_call_ids_from_json(raw_json)
            if s_mid in dead_message_ids:
                dead_calls.update(extracted)
            elif s_mid not in dead_message_ids:
                live_calls.update(extracted)
    except Exception:
        pass

    final_dead_calls = dead_calls - live_calls

    # --- Résolution des graines RAG de messages morts ---
    rag_seeds: Set[str] = set()
    try:
        has_rag_tbl = session_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rag_index_state'"
        ).fetchone() is not None
        if has_rag_tbl:
            for (mid,) in session_conn.execute("SELECT message_id FROM rag_index_state").fetchall():
                if mid and not str(mid).isdigit() and str(mid) in dead_message_ids:
                    rag_seeds.add(str(mid))
    except Exception:
        pass

    return DeadSet(dead_message_ids, final_dead_cumuls, final_dead_calls, rag_seeds)


# ==============================================================================
# EXÉCUTION DE LA PURGE TRANSACTIONNELLE (SAVEPOINT)
# ==============================================================================

def _chunked_delete(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    values: Set[str],
    batch_size: int = 500,
) -> int:
    """Supprime par lots pour ne jamais saturer la limite de variables d'hôte SQLite (SQLITE_MAX_VARIABLE_NUMBER)."""
    if not values:
        return 0
    val_list = list(values)
    deleted = 0
    for i in range(0, len(val_list), batch_size):
        chunk = val_list[i:i + batch_size]
        placeholders = ", ".join("?" for _ in chunk)
        cur = conn.execute(f'DELETE FROM "{table}" WHERE "{column}" IN ({placeholders})', chunk)
        deleted += cur.rowcount
    return deleted


def _chunked_count(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    values: Set[str],
    batch_size: int = 500,
) -> int:
    if not values:
        return 0
    val_list = list(values)
    total = 0
    for i in range(0, len(val_list), batch_size):
        chunk = val_list[i:i + batch_size]
        placeholders = ", ".join("?" for _ in chunk)
        row = conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{column}" IN ({placeholders})', chunk).fetchone()
        total += int(row[0] or 0) if row else 0
    return total


def purge_dead_engine_continuity(
    session_dir: str,
    dead: DeadSet,
    dry_run: bool = False,
) -> int:
    """Purge les entrées orphelines turn_continuity / call_continuity dans les engine-*.db de session."""
    if (not dead.message_ids and not dead.call_ids) or not os.path.isdir(session_dir):
        return 0

    total_purged = 0
    for entry in sorted(os.listdir(session_dir)):
        if not ENGINE_DB_FILENAME_RE.fullmatch(entry):
            continue
        edb_path = os.path.join(session_dir, entry)
        if not os.path.isfile(edb_path):
            continue
        with closing(open_db(edb_path, readonly=dry_run, require_version=False, timeout=2.0)) as econn:
            etbls = {
                r[0]
                for r in econn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if dry_run:
                if "turn_continuity" in etbls:
                    total_purged += _chunked_count(econn, "turn_continuity", "message_id", dead.message_ids)
                if "call_continuity" in etbls:
                    matched_calls: Set[str] = set()
                    val_c = list(dead.call_ids)
                    for i in range(0, len(val_c), 500):
                        chunk = val_c[i:i + 500]
                        ph = ", ".join("?" for _ in chunk)
                        for (cid,) in econn.execute(
                            f"SELECT call_id FROM call_continuity WHERE call_id IN ({ph})", chunk
                        ).fetchall():
                            if cid is not None:
                                matched_calls.add(str(cid))
                    val_m = list(dead.message_ids)
                    for i in range(0, len(val_m), 500):
                        chunk = val_m[i:i + 500]
                        ph = ", ".join("?" for _ in chunk)
                        for (cid,) in econn.execute(
                            f"SELECT call_id FROM call_continuity WHERE message_id IN ({ph})", chunk
                        ).fetchall():
                            if cid is not None:
                                matched_calls.add(str(cid))
                    total_purged += len(matched_calls)
            else:
                econn.execute("SAVEPOINT echo_purge_engine_cont")
                try:
                    if "turn_continuity" in etbls:
                        total_purged += _chunked_delete(econn, "turn_continuity", "message_id", dead.message_ids)
                    if "call_continuity" in etbls:
                        total_purged += _chunked_delete(econn, "call_continuity", "call_id", dead.call_ids)
                        total_purged += _chunked_delete(econn, "call_continuity", "message_id", dead.message_ids)
                    econn.execute("RELEASE SAVEPOINT echo_purge_engine_cont")
                    if not econn.in_transaction:
                        econn.commit()
                except Exception:
                    try:
                        econn.execute("ROLLBACK TO SAVEPOINT echo_purge_engine_cont")
                        econn.execute("RELEASE SAVEPOINT echo_purge_engine_cont")
                    except Exception:
                        pass
                    raise
    return total_purged


def purge_expired_side_chats_in_conn(
    conn: sqlite3.Connection,
    session_dir: str,
    *,
    ttl_sec: int = ECHO_SIDE_CHAT_TTL_SEC,
    now_ts: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    """Purge les Side-Chats expirés (TTL) dans session.db et engine-*.db."""
    has_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='side_chat_threads'"
    ).fetchone()
    if has_tbl is None:
        return {"side_chat_threads": 0, "side_chat_engine_continuity": 0}

    ref_ts = int(now_ts if now_ts is not None else time.time())
    cutoff = ref_ts - int(ttl_sec)
    side_latest: Dict[str, int] = {}

    for sid, max_ts in conn.execute(
        "SELECT side_id, MAX(updated_at) FROM side_chat_threads GROUP BY side_id"
    ).fetchall():
        if sid is not None:
            sid_s = str(sid)
            side_latest[sid_s] = max(side_latest.get(sid_s, 0), int(max_ts or 0))

    meta_rows = conn.execute(
        "SELECT key, value, updated_at FROM echo_settings WHERE key LIKE ?",
        (f"{SIDE_CHAT_META_PREFIX}%",),
    ).fetchall()
    prefix_len = len(SIDE_CHAT_META_PREFIX)
    for key, val, row_ts in meta_rows:
        sid_s = str(key)[prefix_len:]
        if not sid_s:
            continue
        meta_ts = int(row_ts or 0)
        if val:
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict) and parsed.get("updated_at") is not None:
                    meta_ts = max(meta_ts, int(parsed.get("updated_at") or 0))
            except Exception:
                pass
        side_latest[sid_s] = max(side_latest.get(sid_s, 0), meta_ts)

    expired_ids = [sid for sid, ts in side_latest.items() if ts < cutoff]
    if not expired_ids:
        return {"side_chat_threads": 0, "side_chat_engine_continuity": 0}

    meta_keys = [f"{SIDE_CHAT_META_PREFIX}{sid}" for sid in expired_ids]

    if dry_run:
        rows_to_delete = _chunked_count(conn, "side_chat_threads", "side_id", expired_ids)
        rows_to_delete += _chunked_count(conn, "echo_settings", "key", meta_keys)
        engine_rows = 0
        if session_dir and os.path.isdir(session_dir):
            for entry in sorted(os.listdir(session_dir)):
                if not ENGINE_DB_FILENAME_RE.fullmatch(entry):
                    continue
                edb_path = os.path.join(session_dir, entry)
                if not os.path.isfile(edb_path):
                    continue
                with closing(open_db(edb_path, readonly=True, require_version=False, timeout=2.0)) as econn:
                    has_tc = econn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_continuity'"
                    ).fetchone()
                    if has_tc is not None:
                        engine_rows += _chunked_count(econn, "thread_continuity", "sub_sid", expired_ids)
        return {
            "side_chat_threads": rows_to_delete,
            "side_chat_engine_continuity": engine_rows,
        }

    deleted_rows = 0
    conn.execute("SAVEPOINT echo_purge_side_chats")
    try:
        deleted_rows += _chunked_delete(conn, "side_chat_threads", "side_id", expired_ids)
        deleted_rows += _chunked_delete(conn, "echo_settings", "key", meta_keys)
        conn.execute("RELEASE SAVEPOINT echo_purge_side_chats")
        if not conn.in_transaction:
            conn.commit()
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT echo_purge_side_chats")
            conn.execute("RELEASE SAVEPOINT echo_purge_side_chats")
        except Exception:
            pass
        raise

    engine_deleted = 0
    if session_dir and os.path.isdir(session_dir):
        for entry in sorted(os.listdir(session_dir)):
            if not ENGINE_DB_FILENAME_RE.fullmatch(entry):
                continue
            edb_path = os.path.join(session_dir, entry)
            if not os.path.isfile(edb_path):
                continue
            with closing(open_db(edb_path, readonly=False, require_version=False, timeout=2.0)) as econn:
                has_tc = econn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_continuity'"
                ).fetchone()
                if has_tc is None:
                    continue
                econn.isolation_level = None
                econn.execute("BEGIN IMMEDIATE")
                try:
                    engine_deleted += _chunked_delete(econn, "thread_continuity", "sub_sid", expired_ids)
                    econn.execute("COMMIT")
                except Exception:
                    try:
                        econn.execute("ROLLBACK")
                    except Exception:
                        pass
                    raise

    return {
        "side_chat_threads": deleted_rows,
        "side_chat_engine_continuity": engine_deleted,
    }


def purge_dead_set(
    session_conn: sqlite3.Connection,
    dead: DeadSet,
    dry_run: bool = False,
) -> Dict[str, int]:
    """Exécute la suppression atomique des lignes orphelines dans un SAVEPOINT réversible.

    L'utilisation de SAVEPOINT echo_purge_dead garantit une compatibilité totale qu'une transaction
    externe soit déjà active (ex: lors du clonage de session sync_cloned_session) ou non.
    """
    counts: Dict[str, int] = {
        "message_shadows": 0,
        "rag_index_state": 0,
        "tool_calls": 0,
        "standalone_tasks": 0,
    }
    if dead.is_empty:
        return counts

    calls_tbl = _resolve_calls_table(session_conn)
    session_conn.execute("SAVEPOINT echo_purge_dead")
    try:
        counts["message_shadows"] = _chunked_delete(session_conn, "message_shadows", "message_id", dead.message_ids)
        counts["rag_index_state"] = _chunked_delete(session_conn, "rag_index_state", "message_id", dead.message_ids)

        if calls_tbl is not None:
            cb_del_calls = _chunked_delete(session_conn, calls_tbl, "call_id", dead.call_ids)
            cb_del_msgs = _chunked_delete(session_conn, calls_tbl, "message_id", dead.message_ids)
            calls_total = cb_del_calls + cb_del_msgs
            counts["tool_calls"] = calls_total
            if calls_tbl == "call_bridge":
                counts["call_bridge"] = calls_total

        ckpt_cur = session_conn.execute(
            "SELECT value FROM echo_settings WHERE key = 'context_checkpoint'"
        )
        ckpt_row = ckpt_cur.fetchone()
        if ckpt_row is not None and ckpt_row[0]:
            pruned_ckpt = prune_checkpoint_payload(
                ckpt_row[0], dead_msg_ids=dead.message_ids
            )
            if pruned_ckpt is None:
                session_conn.execute(
                    "DELETE FROM echo_settings WHERE key = 'context_checkpoint'"
                )
            else:
                new_ckpt_val = json.dumps(pruned_ckpt)
                if new_ckpt_val != ckpt_row[0]:
                    session_conn.execute(
                        "UPDATE echo_settings SET value = ? WHERE key = 'context_checkpoint'",
                        (new_ckpt_val,),
                    )

        st_cur = session_conn.execute(
            "SELECT value FROM echo_settings WHERE key = 'standalone_tasks'"
        )
        st_row = st_cur.fetchone()
        if st_row is not None and st_row[0]:
            try:
                st_data = json.loads(st_row[0])
                st_msg_id = st_data.get("message_id") if isinstance(st_data, dict) else None
                if st_msg_id and st_msg_id in dead.message_ids:
                    session_conn.execute(
                        "DELETE FROM echo_settings WHERE key = 'standalone_tasks'"
                    )
                    counts["standalone_tasks"] = 1
            except Exception:
                pass

        if dry_run:
            session_conn.execute("ROLLBACK TO SAVEPOINT echo_purge_dead")
            session_conn.execute("RELEASE SAVEPOINT echo_purge_dead")
        else:
            session_conn.execute("RELEASE SAVEPOINT echo_purge_dead")
            if not session_conn.in_transaction:
                session_conn.commit()

        return counts
    except Exception:
        try:
            session_conn.execute("ROLLBACK TO SAVEPOINT echo_purge_dead")
            session_conn.execute("RELEASE SAVEPOINT echo_purge_dead")
        except Exception:
            pass
        raise


def sync_shadow_parent_ids(
    session_conn: sqlite3.Connection,
    live_parent_map: Dict[str, Optional[str]],
    dry_run: bool = False,
) -> int:
    """Synchronise les parent_id de message_shadows avec l'arbre vivant d'Open WebUI sous SAVEPOINT."""
    if not live_parent_map:
        return 0

    cols = {c[1] for c in session_conn.execute("PRAGMA table_info(message_shadows)").fetchall()}
    if "parent_id" not in cols:
        return 0

    to_update: List[tuple] = []
    for mid, cur_pid in session_conn.execute("SELECT message_id, parent_id FROM message_shadows").fetchall():
        if not mid:
            continue
        s_mid = str(mid)
        if s_mid in live_parent_map:
            target_pid = live_parent_map[s_mid]
            cur_norm = str(cur_pid) if cur_pid else None
            if cur_norm != target_pid:
                to_update.append((target_pid, s_mid))

    if not to_update:
        return 0

    if dry_run:
        return len(to_update)

    session_conn.execute("SAVEPOINT echo_sync_parents")
    try:
        session_conn.executemany(
            "UPDATE message_shadows SET parent_id = ? WHERE message_id = ?",
            to_update,
        )
        session_conn.execute("RELEASE SAVEPOINT echo_sync_parents")
        if not session_conn.in_transaction:
            session_conn.commit()
        return len(to_update)
    except Exception:
        try:
            session_conn.execute("ROLLBACK TO SAVEPOINT echo_sync_parents")
            session_conn.execute("RELEASE SAVEPOINT echo_sync_parents")
        except Exception:
            pass
        raise


def gc_session_db(
    session_db_path: str,
    webui_conn: sqlite3.Connection,
    chat_id: str,
    grace_ts: float,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Exécute le GC sur une base session.db individuelle en confrontant ses identifiants à webui.db."""
    if not dry_run and os.path.isfile(session_db_path):
        try:
            ensure_db(session_db_path, DB_KIND_SESSION)
        except Exception:
            pass

    try:
        conn = open_db(session_db_path, readonly=False, create=False, require_version=True, timeout=2.0)
    except sqlite3.OperationalError as e:
        if "locked" in str(e).lower() or "busy" in str(e).lower():
            return {
                "chat_id": chat_id,
                "status": "skipped_locked",
                "counts": {},
                "rows_deleted": 0,
                "rag_seeds": [],
            }
        raise
    except (EchoDbOutdatedError, EchoDbMissingError):
        return {
            "chat_id": chat_id,
            "status": "schema_outdated",
            "counts": {},
            "rows_deleted": 0,
            "rag_seeds": [],
        }

    try:
        live_ids = load_owui_live_message_ids(webui_conn, chat_id)
        if live_ids is None:
            return {
                "chat_id": chat_id,
                "status": "no_live_set",
                "counts": {},
                "rows_deleted": 0,
                "rag_seeds": [],
            }

        live_parent_map = load_owui_live_parent_map(webui_conn, chat_id)
        parents_synced = sync_shadow_parent_ids(conn, live_parent_map, dry_run=dry_run)

        session_dir = os.path.dirname(os.path.abspath(session_db_path))
        side_counts = purge_expired_side_chats_in_conn(conn, session_dir, dry_run=dry_run)

        dead = compute_dead_set(conn, live_ids, grace_ts)
        if dead.is_empty:
            if sum(side_counts.values()) == 0:
                return {
                    "chat_id": chat_id,
                    "status": "nothing",
                    "counts": {},
                    "rows_deleted": 0,
                    "parents_synced": parents_synced,
                    "rag_seeds": [],
                }
            return {
                "chat_id": chat_id,
                "status": "purged",
                "counts": side_counts,
                "rows_deleted": sum(side_counts.values()),
                "parents_synced": parents_synced,
                "rag_seeds": [],
            }

        exec_plan_dead = False
        if not dry_run and dead.message_ids:
            try:
                plan_rows = conn.execute(
                    "SELECT message_id FROM echo_resources "
                    "WHERE resource_type = 'plan' AND status = 'executing' "
                    "AND message_id IS NOT NULL"
                ).fetchall()
                exec_plan_dead = any(r[0] in dead.message_ids for r in plan_rows)
            except Exception:
                exec_plan_dead = False

        counts = purge_dead_set(conn, dead, dry_run=dry_run)
        engine_purged = purge_dead_engine_continuity(
            session_dir, dead, dry_run=dry_run
        )
        counts["engine_continuity"] = engine_purged
        counts.update(side_counts)
        if not dry_run and (counts.get("standalone_tasks") or exec_plan_dead):
            _clear_webui_chat_tasks_best_effort(webui_conn, chat_id)
        return {
            "chat_id": chat_id,
            "status": "purged",
            "counts": counts,
            "rows_deleted": sum(counts.values()),
            "parents_synced": parents_synced,
            "rag_seeds": sorted(dead.rag_seeds),
        }
    except sqlite3.OperationalError as e:
        if "locked" in str(e).lower() or "busy" in str(e).lower():
            return {
                "chat_id": chat_id,
                "status": "skipped_locked",
                "counts": {},
                "rows_deleted": 0,
                "rag_seeds": [],
            }
        raise
    finally:
        conn.close()


def _clear_webui_chat_tasks_best_effort(
    webui_conn: Optional[sqlite3.Connection],
    chat_id: str,
) -> None:
    """Vide chat.tasks dans webui.db de façon non bloquante (supporte connexion RO)."""
    if not chat_id:
        return
    try:
        if webui_conn is not None:
            cols = {
                r[1] for r in webui_conn.execute("PRAGMA table_info(chat)").fetchall()
            }
            if "tasks" in cols:
                try:
                    webui_conn.execute(
                        "UPDATE chat SET tasks = '[]' WHERE id = ?",
                        (chat_id,),
                    )
                    webui_conn.commit()
                    return
                except sqlite3.OperationalError:
                    db_rows = webui_conn.execute("PRAGMA database_list").fetchall()
                    db_file = next(
                        (r[2] for r in db_rows if len(r) >= 3 and r[1] == "main" and r[2]),
                        None,
                    )
                    if db_file:
                        import echo_tasks

                        echo_tasks.sync_chat_tasks_db_sync(chat_id, [], webui_db_path=db_file)
                        return
            else:
                return
    except Exception:
        pass
    try:
        import echo_tasks

        echo_tasks.sync_chat_tasks_db_sync(chat_id, [])
    except Exception:
        pass


def gc_all(
    users_root: str = ECHO_USERS_ROOT,
    webui_db_path: Optional[str] = None,
    grace_sec: int = ECHO_GC_GRACE_PERIOD_SEC,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Exécute le GC des branches mortes à travers l'ensemble des conteneurs de session du système."""
    if webui_db_path is None:
        webui_db_path = os.path.join(os.path.dirname(users_root.rstrip("/\\")), "webui.db")

    if not os.path.exists(webui_db_path):
        return {
            "dry_run": dry_run,
            "error": f"Base Open WebUI introuvable: {webui_db_path}",
            "total_sessions": 0,
            "details": [],
        }

    now = time.time()
    grace_ts = now - grace_sec

    # Lecture seule absolue sur webui.db
    uri_path = os.path.abspath(webui_db_path).replace("\\", "/")
    webui_conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=10.0)

    details: List[Dict[str, Any]] = []
    total_deleted = 0
    rag_seeds_all: List[str] = []

    try:
        if os.path.isdir(users_root):
            for user_entry in os.scandir(users_root):
                if not user_entry.is_dir() or user_entry.name.startswith("."):
                    continue
                chats_dir = os.path.join(user_entry.path, "chats")
                if os.path.isdir(chats_dir):
                    for chat_entry in os.scandir(chats_dir):
                        if not chat_entry.is_dir() or chat_entry.name.startswith("."):
                            continue
                        session_db = os.path.join(chat_entry.path, "session.db")
                        if os.path.exists(session_db):
                            cid = chat_entry.name
                            res = gc_session_db(session_db, webui_conn, cid, grace_ts, dry_run=dry_run)
                            details.append(res)
                            total_deleted += res.get("rows_deleted", 0)
                            rag_seeds_all.extend(res.get("rag_seeds", []))
    finally:
        webui_conn.close()

    return {
        "dry_run": dry_run,
        "users_root": users_root,
        "webui_db": webui_db_path,
        "grace_sec": grace_sec,
        "total_sessions": len(details),
        "total_rows_deleted": total_deleted,
        "total_rag_seeds": len(rag_seeds_all),
        "details": details,
    }


# ==============================================================================
# FONCTIONS LOT 2 : FILTRAGE RAG DE BRANCHE & PROVENANCE DES PRODUCTIONS
# ==============================================================================

def build_branch_rag_filter(active_ids: Iterable[str]) -> Dict[str, Any]:
    """Construit le filtre Qdrant restreignant la recherche locale à la branche active.

    La clause {"is_empty": {"key": "message_id"}} est un garde-fou de compatibilité descendante :
    elle autorise la recherche sur les points vectoriels indexés avant le déploiement du Lot 2
    (chats historiques sans rétro-remplissage) sans provoquer de régression de rappel.
    """
    return {
        "should": [
            {"must_not": [{"key": "source_id", "match": {"value": SESSION_RAG_CONVERSATION_SOURCE_ID}}]},
            {"key": "message_id", "match": {"any": list(active_ids)}},
            {"is_empty": {"key": "message_id"}},
        ]
    }


def is_point_in_branch(
    payload: Dict[str, Any],
    live_ids: Set[str],
    cutoff_ts: Optional[int] = None,
) -> bool:
    """Vérifie si un point vectoriel Qdrant doit être conservé lors du clonage/fork d'une session."""
    source_id = payload.get("source_id")
    if source_id != SESSION_RAG_CONVERSATION_SOURCE_ID:
        if cutoff_ts is None:
            return True
        pt_ts = payload.get("timestamp") if payload.get("timestamp") is not None else payload.get("created_at")
        return pt_ts is None or pt_ts <= cutoff_ts

    mid = payload.get("message_id")
    if mid:
        return str(mid) in live_ids

    # Repli temporel pour les anciens points conversationnels sans message_id
    if cutoff_ts is None:
        return True
    pt_ts = payload.get("timestamp") if payload.get("timestamp") is not None else payload.get("created_at")
    return pt_ts is None or pt_ts <= cutoff_ts


def resource_provenance(resource: Dict[str, Any], active_ids: Iterable[str]) -> str:
    """Détermine la provenance contextuelle d'une production ('active', 'hors_branche' ou 'inconnue')."""
    mid = (resource or {}).get("message_id")
    if not mid:
        return "inconnue"
    if str(mid) in set(active_ids):
        return "active"
    return "hors_branche"


def _default_http_post(url: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Émet une requête HTTP POST JSON via urllib.request (stdlib pure)."""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        res_bytes = resp.read()
        return json.loads(res_bytes.decode("utf-8")) if res_bytes else {}


def backfill_rag_message_ids(
    users_root: str = ECHO_USERS_ROOT,
    qdrant_url: str = ECHO_QDRANT_URL,
    collection: str = COLLECTION_SESSION_RAG,
    dry_run: bool = False,
    http_post: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Rétro-remplit le champ message_id dans le payload des points vectoriels Qdrant existants."""
    post_fn = http_post or _default_http_post
    points_matched = 0
    points_updated = 0
    sessions_checked = 0

    if not os.path.isdir(users_root):
        return {
            "dry_run": dry_run,
            "sessions_checked": 0,
            "points_matched": 0,
            "points_updated": 0,
        }

    for user_entry in os.scandir(users_root):
        if not user_entry.is_dir() or user_entry.name.startswith("."):
            continue
        uid = user_entry.name
        chats_dir = os.path.join(user_entry.path, "chats")
        if not os.path.isdir(chats_dir):
            continue

        for chat_entry in os.scandir(chats_dir):
            if not chat_entry.is_dir() or chat_entry.name.startswith("."):
                continue
            cid = chat_entry.name
            session_db = os.path.join(chat_entry.path, "session.db")
            if not os.path.exists(session_db):
                continue

            try:
                conn = open_db(session_db, readonly=True, create=False, require_version=True)
            except (EchoDbMissingError, EchoDbOutdatedError):
                continue

            sessions_checked += 1
            try:
                cur = conn.execute("SELECT message_id FROM rag_index_state")
                seeds = [row[0] for row in cur.fetchall() if row[0] and not str(row[0]).isdigit()]
            finally:
                conn.close()

            points_url = f"{qdrant_url.rstrip('/')}/collections/{collection}/points"
            payload_url = f"{qdrant_url.rstrip('/')}/collections/{collection}/points/payload"

            for seed in seeds:
                s_seed = str(seed)
                # Exploration par lots de 32 indices, plafond de 64 lots (jusqu'à 2048 fragments par tour)
                for batch_num in range(64):
                    start_i = batch_num * 32
                    batch_ids = [
                        build_session_rag_point_id(uid, cid, SESSION_RAG_CONVERSATION_SOURCE_ID, i, unique_seed=s_seed)
                        for i in range(start_i, start_i + 32)
                    ]
                    try:
                        resp = post_fn(points_url, {"ids": batch_ids, "with_payload": False, "with_vector": False})
                    except Exception as e:
                        print(f"[ECHO-GC] Erreur récupération points Qdrant: {e}")
                        break

                    pts = resp.get("result") or []
                    found_ids = [
                        str(pt["id"]) for pt in pts if isinstance(pt, dict) and pt.get("id")
                    ]
                    if not found_ids:
                        break

                    points_matched += len(found_ids)
                    if not dry_run:
                        try:
                            post_fn(payload_url, {"payload": {"message_id": s_seed}, "points": found_ids})
                            points_updated += len(found_ids)
                        except Exception as e:
                            print(f"[ECHO-GC] Erreur mise à jour payload Qdrant: {e}")

    return {
        "dry_run": dry_run,
        "sessions_checked": sessions_checked,
        "points_matched": points_matched,
        "points_updated": points_updated,
    }


# ==============================================================================
# CLI
# ==============================================================================

def cli(argv: Optional[List[str]] = None) -> int:
    """Point d'entrée CLI pour la commande de GC et de rétro-remplissage RAG."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "--backfill-rag":
        effective_argv = ["rag-backfill"] + raw_args[1:]
    elif "--backfill-rag" in raw_args and not any(cmd in raw_args for cmd in ("gc", "rag-backfill")):
        filtered = [a for a in raw_args if a != "--backfill-rag"]
        effective_argv = ["rag-backfill"] + filtered
    elif raw_args and raw_args[0] in ("gc", "rag-backfill", "-h", "--help"):
        effective_argv = list(raw_args)
    else:
        effective_argv = ["gc"] + raw_args

    parser = argparse.ArgumentParser(description="Outil de maintenance ECHO Session GC et RAG Backfill.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Commande gc
    gc_parser = subparsers.add_parser("gc", help="Purge des branches mortes dans les bases session.db.")
    gc_parser.add_argument("--dry-run", action="store_true", help="Simule la purge sans l'exécuter.")
    gc_parser.add_argument("--users-root", default=ECHO_USERS_ROOT, help="Chemin vers le dossier users.")
    gc_parser.add_argument("--webui-db", default=None, help="Chemin vers webui.db (défaut: parent(users_root)/webui.db).")
    gc_parser.add_argument("--grace-sec", type=int, default=ECHO_GC_GRACE_PERIOD_SEC, help="Délai de grâce en secondes (défaut: 900).")

    # Commande rag-backfill
    rag_parser = subparsers.add_parser("rag-backfill", help="Rétro-remplissage de message_id dans Qdrant.")
    rag_parser.add_argument("--dry-run", action="store_true", help="Simule le rétro-remplissage sans appliquer les payloads.")
    rag_parser.add_argument("--users-root", default=ECHO_USERS_ROOT, help="Chemin vers le dossier users.")
    rag_parser.add_argument("--qdrant-url", default=ECHO_QDRANT_URL, help="URL du serveur Qdrant.")

    args = parser.parse_args(effective_argv)

    if args.command == "gc":
        res = gc_all(
            users_root=args.users_root,
            webui_db_path=args.webui_db,
            grace_sec=args.grace_sec,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if not res.get("error") else 1
    elif args.command == "rag-backfill":
        res = backfill_rag_message_ids(
            users_root=args.users_root,
            qdrant_url=args.qdrant_url,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(cli())
