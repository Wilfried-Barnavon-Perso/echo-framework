# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO DB Schema
author: ECHO Framework
version: 6.65.4.1
description: Schéma déclaratif SQLite v5 et moteur de migration transactionnel (identity.db, session.db, engine-*.db).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.65.4.1: Ajout de la 7e table déclarative side_chat_threads (et idx_side_chat_updated_at) dans SESSION_TABLES (auto-créée par ensure_db en schéma v5).
# 6.54.0.1: Schema SQLite v5 — auth_data deplacée en OBSOLETE_TABLES, canonisation v3/v4->v5 (pkce_ssh/secret_slots) avant DROP.
# 6.52.4.1: Parametre isolation_level sur open_db et PRAGMA foreign_keys/WAL restreints au mode ecriture.
# 6.51.3.2: Schema declaratif SQLite v4 sur 4 bases avec separation continuite moteur.
# 6.39.6.1: Migration valeur par défaut desktop_devices.default_mode vers 'local_only'.

import argparse
from contextlib import closing
from dataclasses import dataclass
import json
import os
import re
import sqlite3
import sys
import time
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from echo_constants import ECHO_BASE_DATA_DIR, ECHO_COGNITIVE_TOOL_NAME, ECHO_USERS_ROOT
from echo_crypto import decrypt_auth_data_payload, encrypt_engine_credentials, is_encrypted_payload
from echo_paths import sanitize_echo_id
from engines._gemini_shared.continuity import (
    attach_gemini_thought_signature,
    extract_and_strip_assistant_shadow_signatures,
    merge_legacy_thread_step_signature,
    rehydrate_assistant_shadow_signatures,
    rehydrate_parts_signatures,
)

ECHO_DB_SCHEMA_VERSION = 5
DB_KIND_SESSION = "session"
DB_KIND_IDENTITY = "identity"
DB_KIND_ENGINE_USER = "engine_user"
DB_KIND_ENGINE_SESSION = "engine_session"
ENGINE_DB_FILENAME_RE = re.compile(r"^engine-([a-z0-9][a-z0-9_-]{1,48})\.db$")
LEGACY_MODEL_KEY_RENAMES: Dict[str, str] = {
    "MODEL_DISTILLATION": "MODEL_DIONYSOS",
    "MODEL_IMAGE_GEN": "MODEL_HEPHAESTUS",
}


@dataclass(frozen=True)
class ColumnSpec:
    """Spécification déclarative d'une colonne de table SQLite."""
    name: str
    sql_type: str
    notnull: bool = False
    default_sql: Optional[str] = None


@dataclass(frozen=True)
class TableSpec:
    """Spécification déclarative d'une table SQLite avec colonnes, clé primaire et index."""
    name: str
    columns: Tuple[ColumnSpec, ...]
    primary_key: Tuple[str, ...]
    indexes: Tuple[Tuple[str, Tuple[str, ...]], ...] = ()

    def create_sql(self, table_name: Optional[str] = None) -> str:
        """Génère le DDL CREATE TABLE IF NOT EXISTS conforme aux spécifications."""
        tname = table_name or self.name
        col_defs = []
        is_single_pk = len(self.primary_key) == 1
        for col in self.columns:
            parts = [f'"{col.name}"', col.sql_type]
            if is_single_pk and col.name == self.primary_key[0]:
                parts.append("PRIMARY KEY")
            if col.notnull:
                parts.append("NOT NULL")
            if col.default_sql is not None:
                parts.append(f"DEFAULT {col.default_sql}")
            col_defs.append(" ".join(parts))

        if not is_single_pk and self.primary_key:
            pk_cols = ", ".join(f'"{c}"' for c in self.primary_key)
            col_defs.append(f"PRIMARY KEY ({pk_cols})")

        inner = ",\n    ".join(col_defs)
        return f'CREATE TABLE IF NOT EXISTS "{tname}" (\n    {inner}\n)'

    def index_sql(self) -> List[str]:
        """Génère la liste des DDL CREATE INDEX IF NOT EXISTS."""
        sqls = []
        for idx_name, idx_cols in self.indexes:
            cols = ", ".join(f'"{c}"' for c in idx_cols)
            sqls.append(f'CREATE INDEX IF NOT EXISTS {idx_name} ON "{self.name}"({cols})')
        return sqls


# ==============================================================================
# SPÉCIFICATIONS DES TABLES PARTAGÉES (identity.db & session.db)
# ==============================================================================

TABLE_ECHO_SETTINGS = TableSpec(
    name="echo_settings",
    columns=(
        ColumnSpec("key", "TEXT", notnull=True),
        ColumnSpec("value", "TEXT"),
        ColumnSpec("updated_at", "INTEGER", notnull=True, default_sql="0"),
    ),
    primary_key=("key",),
)

TABLE_ECHO_RESOURCES = TableSpec(
    name="echo_resources",
    columns=(
        ColumnSpec("id", "TEXT", notnull=True),
        ColumnSpec("name", "TEXT", notnull=True),
        ColumnSpec("resource_type", "TEXT", notnull=True),
        ColumnSpec("item_type", "TEXT", default_sql="'file'"),
        ColumnSpec("status", "TEXT", notnull=True),
        ColumnSpec("mime", "TEXT"),
        ColumnSpec("summary", "TEXT"),
        ColumnSpec("content", "TEXT"),
        ColumnSpec("metadata", "TEXT"),
        ColumnSpec("storage_path", "TEXT"),
        ColumnSpec("git_tracked", "INTEGER", default_sql="0"),
        ColumnSpec("message_id", "TEXT"),
        ColumnSpec("plan_goal", "TEXT"),
        ColumnSpec("author_model", "TEXT"),
        ColumnSpec("language", "TEXT"),
        ColumnSpec("lines", "INTEGER"),
        ColumnSpec("last_commit", "TEXT"),
        ColumnSpec("commit_msg", "TEXT"),
        ColumnSpec("created_at", "REAL", notnull=True, default_sql="0"),
        ColumnSpec("updated_at", "REAL", notnull=True, default_sql="0"),
    ),
    primary_key=("id",),
    indexes=(
        ("idx_res_type", ("resource_type",)),
        ("idx_res_updated", ("updated_at",)),
        ("idx_res_created", ("created_at",)),
        ("idx_res_msg", ("message_id",)),
        ("idx_res_storage_path", ("storage_path",)),
    ),
)


# ==============================================================================
# TABLES DE SESSION (session.db) — 7 tables autorisées
# ==============================================================================

SESSION_TABLES: Dict[str, TableSpec] = {
    "message_shadows": TableSpec(
        name="message_shadows",
        columns=(
            ColumnSpec("message_id", "TEXT", notnull=True),
            ColumnSpec("parent_id", "TEXT"),
            ColumnSpec("role", "TEXT"),
            ColumnSpec("full_parts_json", "TEXT"),
            ColumnSpec("model_id", "TEXT"),
            ColumnSpec("updated_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("message_id",),
        indexes=(
            ("idx_shadows_updated_at", ("updated_at",)),
            ("idx_shadows_parent_id", ("parent_id",)),
        ),
    ),
    "rag_index_state": TableSpec(
        name="rag_index_state",
        columns=(
            ColumnSpec("message_id", "TEXT", notnull=True),
            ColumnSpec("embedded_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("message_id",),
    ),
    "tool_calls": TableSpec(
        name="tool_calls",
        columns=(
            ColumnSpec("call_id", "TEXT", notnull=True),
            ColumnSpec("message_id", "TEXT"),
            ColumnSpec("function_name", "TEXT"),
            ColumnSpec("args_json", "TEXT"),
            ColumnSpec("timestamp", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("call_id",),
        indexes=(
            ("idx_tool_calls_message_id", ("message_id",)),
        ),
    ),
    "cognitive_threads": TableSpec(
        name="cognitive_threads",
        columns=(
            ColumnSpec("sub_sid", "TEXT", notnull=True),
            ColumnSpec("step_index", "INTEGER", notnull=True),
            ColumnSpec("role_id", "TEXT"),
            ColumnSpec("role", "TEXT"),
            ColumnSpec("content_json", "TEXT"),
            ColumnSpec("updated_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("sub_sid", "step_index"),
        indexes=(
            ("idx_cog_threads_updated_at", ("updated_at",)),
        ),
    ),
    "side_chat_threads": TableSpec(
        name="side_chat_threads",
        columns=(
            ColumnSpec("side_id", "TEXT", notnull=True),
            ColumnSpec("step_index", "INTEGER", notnull=True),
            ColumnSpec("role", "TEXT", notnull=True),
            ColumnSpec("content_json", "TEXT"),
            ColumnSpec("model_id", "TEXT"),
            ColumnSpec("updated_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("side_id", "step_index"),
        indexes=(
            ("idx_side_chat_updated_at", ("updated_at",)),
        ),
    ),
    "echo_resources": TABLE_ECHO_RESOURCES,
    "echo_settings": TABLE_ECHO_SETTINGS,
}


# ==============================================================================
# TABLES UTILISATEUR (identity.db) — 6 tables autorisées
# ==============================================================================

IDENTITY_TABLES: Dict[str, TableSpec] = {
    "identity_vault": TableSpec(
        name="identity_vault",
        columns=(
            ColumnSpec("user_id", "TEXT", notnull=True),
            ColumnSpec("service", "TEXT", notnull=True),
            ColumnSpec("account_id", "TEXT", notnull=True),
            ColumnSpec("credentials", "TEXT"),
        ),
        primary_key=("user_id", "service", "account_id"),
    ),
    "echo_settings": TABLE_ECHO_SETTINGS,
    "echo_resources": TABLE_ECHO_RESOURCES,
    "desktop_devices": TableSpec(
        name="desktop_devices",
        columns=(
            ColumnSpec("device_id", "TEXT", notnull=True),
            ColumnSpec("user_id", "TEXT", notnull=True),
            ColumnSpec("name", "TEXT", notnull=True),
            ColumnSpec("os_info", "TEXT", notnull=False, default_sql="''"),
            ColumnSpec("token_hash", "TEXT", notnull=True, default_sql="''"),
            ColumnSpec("pairing_code_hash", "TEXT", notnull=True, default_sql="''"),
            ColumnSpec("pairing_expires_at", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("default_mode", "TEXT", notnull=True, default_sql="'local_only'"),
            ColumnSpec("created_at", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("last_seen_at", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("revoked_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("device_id",),
        indexes=(
            ("idx_desktop_devices_user", ("user_id",)),
            ("idx_desktop_devices_revoked", ("revoked_at",)),
        ),
    ),
    "engine_credentials": TableSpec(
        name="engine_credentials",
        columns=(
            ColumnSpec("engine_id", "TEXT", notnull=True),
            ColumnSpec("auth_mode", "TEXT", notnull=True, default_sql="''"),
            ColumnSpec("credentials_enc", "TEXT", notnull=True, default_sql="''"),
            ColumnSpec("enabled", "INTEGER", notnull=True, default_sql="1"),
            ColumnSpec("updated_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("engine_id",),
    ),
    "user_model_bindings": TableSpec(
        name="user_model_bindings",
        columns=(
            ColumnSpec("role_key", "TEXT", notnull=True),
            ColumnSpec("engine_id", "TEXT", notnull=True),
            ColumnSpec("tech_model_id", "TEXT", notnull=True, default_sql="''"),
            ColumnSpec("options_json", "TEXT", notnull=True, default_sql="'{}'"),
            ColumnSpec("updated_at", "INTEGER", notnull=True, default_sql="0"),
        ),
        primary_key=("role_key",),
    ),
}

# ==============================================================================
# TABLES MOTEUR (engine-*.db) — parité stricte avec engines/engine_db.py
# ==============================================================================

ENGINE_USER_TABLES: Dict[str, TableSpec] = {
    "engine_kv": TableSpec(
        name="engine_kv",
        columns=(
            ColumnSpec("key", "TEXT", notnull=True),
            ColumnSpec("value", "TEXT", notnull=True),
            ColumnSpec("updated_at", "REAL", notnull=True),
        ),
        primary_key=("key",),
    ),
    "usage_ledger": TableSpec(
        name="usage_ledger",
        columns=(
            ColumnSpec("tech_model_id", "TEXT", notnull=True),
            ColumnSpec("input_tokens", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("cached_tokens", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("output_tokens", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("estimated_cost_usd", "REAL", notnull=True, default_sql="0.0"),
            ColumnSpec("requests_count", "INTEGER", notnull=True, default_sql="0"),
            ColumnSpec("updated_at", "REAL", notnull=True),
        ),
        primary_key=("tech_model_id",),
    ),
}

ENGINE_SESSION_TABLES: Dict[str, TableSpec] = {
    "turn_continuity": TableSpec(
        name="turn_continuity",
        columns=(
            ColumnSpec("message_id", "TEXT", notnull=True),
            ColumnSpec("state_json", "TEXT", notnull=True),
            ColumnSpec("updated_at", "REAL", notnull=True),
        ),
        primary_key=("message_id",),
    ),
    "call_continuity": TableSpec(
        name="call_continuity",
        columns=(
            ColumnSpec("call_id", "TEXT", notnull=True),
            ColumnSpec("message_id", "TEXT", notnull=True),
            ColumnSpec("state_json", "TEXT", notnull=True),
            ColumnSpec("updated_at", "REAL", notnull=True),
        ),
        primary_key=("call_id",),
        indexes=(
            ("idx_call_cont_msg", ("message_id",)),
        ),
    ),
    "thread_continuity": TableSpec(
        name="thread_continuity",
        columns=(
            ColumnSpec("sub_sid", "TEXT", notnull=True),
            ColumnSpec("step_index", "INTEGER", notnull=True),
            ColumnSpec("state_json", "TEXT", notnull=True),
            ColumnSpec("updated_at", "REAL", notnull=True),
        ),
        primary_key=("sub_sid", "step_index"),
    ),
}


def _get_target_tables(kind: str) -> Dict[str, TableSpec]:
    """Retourne le dictionnaire de spécifications de tables correspondant à kind."""
    if kind == DB_KIND_SESSION:
        return SESSION_TABLES
    if kind == DB_KIND_IDENTITY:
        return IDENTITY_TABLES
    if kind == DB_KIND_ENGINE_USER:
        return ENGINE_USER_TABLES
    if kind == DB_KIND_ENGINE_SESSION:
        return ENGINE_SESSION_TABLES
    raise ValueError(f"Type de base de données invalide : {kind}")


OBSOLETE_TABLES: Dict[str, Tuple[str, ...]] = {
    DB_KIND_SESSION: (
        "rich_payloads",
        "processed_files",
        "auth_data",
        "identity_vault",
        "thought_archive",
        "suture_index",
        "cognitive_signatures",
        "tool_journal",
        "call_bridge",
    ),
    DB_KIND_IDENTITY: (
        "auth_data",
        "message_shadows",
        "suture_index",
        "cognitive_signatures",
        "tool_journal",
        "rich_payloads",
        "processed_files",
        "call_bridge",
        "tool_calls",
        "cognitive_threads",
        "thought_archive",
        "rag_index_state",
    ),
    DB_KIND_ENGINE_USER: (),
    DB_KIND_ENGINE_SESSION: (),
}


# ==============================================================================
# FONCTIONS UTILITAIRES & EXCEPTIONS
# ==============================================================================

def extract_call_ids_from_json(raw_json: Optional[str]) -> Set[str]:
    """Extrait récursivement tous les identifiants d'appels d'outils (call_id) depuis un JSON."""
    call_ids: Set[str] = set()
    if not raw_json:
        return call_ids
    try:
        data = json.loads(raw_json)
    except Exception:
        return call_ids

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            calls = node.get("calls")
            if isinstance(calls, list):
                for c in calls:
                    if isinstance(c, dict) and c.get("id"):
                        call_ids.add(str(c["id"]))
            fc = node.get("functionCall")
            if isinstance(fc, dict) and fc.get("id"):
                call_ids.add(str(fc["id"]))
            fr = node.get("functionResponse")
            if isinstance(fr, dict) and fr.get("id"):
                call_ids.add(str(fr["id"]))
            parts = node.get("parts")
            if isinstance(parts, list):
                _walk(parts)

    _walk(data)
    return call_ids


def _resolve_webui_db_path(
    session_db_path: str = "",
    explicit_webui_db: Optional[str] = None,
) -> Optional[str]:
    """Résout le chemin vers webui.db (explicite, relatif au dossier users, ou fallback ECHO_BASE_DATA_DIR/webui.db)."""
    candidates: List[str] = []
    if explicit_webui_db:
        candidates.append(explicit_webui_db)
    if session_db_path:
        norm_p = os.path.normpath(session_db_path)
        p_parts = norm_p.split(os.sep)
        if "chats" in p_parts:
            c_idx = p_parts.index("chats")
            u_dir = os.sep.join(p_parts[:c_idx])
            if u_dir:
                candidates.append(os.path.join(os.path.dirname(os.path.dirname(u_dir)), "webui.db"))
                candidates.append(os.path.join(os.path.dirname(u_dir), "webui.db"))
    candidates.append(os.path.join(ECHO_BASE_DATA_DIR, "webui.db"))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return None


def _extract_user_parts_for_backfill(raw_content: Any) -> List[Dict[str, Any]]:
    """Construit une liste de parts Gemini user normalisée (<REQUETE_UTILISATEUR>) depuis msg['content'] de webui.db."""
    texts: List[str] = []
    if isinstance(raw_content, list):
        for item in raw_content:
            if isinstance(item, dict) and (item.get("type") == "text" or "text" in item):
                t = str(item.get("text") or "").strip()
                if t:
                    texts.append(t)
    elif raw_content is not None:
        t = str(raw_content).strip()
        if t:
            texts.append(t)

    parts: List[Dict[str, Any]] = []
    for t in texts:
        if "<REQUETE_UTILISATEUR>" not in t and not t.startswith("<artifact"):
            t = f"<REQUETE_UTILISATEUR>\n{t}\n</REQUETE_UTILISATEUR>"
        parts.append({"text": t})
    return parts


def _decode_json_field(value: Any) -> Any:
    """Désérialise défensivement un champ JSON stocké en SQLite."""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return value
    return value


def _load_webui_messages_map(
    webui_conn: sqlite3.Connection,
    chat_id: str,
) -> Dict[str, Dict[str, Any]]:
    """Charge la carte {msg_id: msg_dict} en priorité depuis chat_message (SSoT), sinon depuis chat.chat."""
    has_chat_msg = webui_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_message'"
    ).fetchone() is not None

    if has_chat_msg:
        cols = [col[1] for col in webui_conn.execute("PRAGMA table_info(chat_message)").fetchall()]
        if cols:
            rows = webui_conn.execute(
                f"SELECT {', '.join(cols)} FROM chat_message WHERE chat_id = ?",
                (chat_id,),
            ).fetchall()
            if rows:
                prefix = f"{chat_id}-"
                json_cols = {"content", "output", "files", "meta", "error", "usage", "status_history", "data"}
                messages_map: Dict[str, Dict[str, Any]] = {}
                for row in rows:
                    raw_row = dict(zip(cols, row))
                    raw_id = str(raw_row.get("id") or "")
                    if not raw_id:
                        continue
                    msg_id = raw_id[len(prefix):] if raw_id.startswith(prefix) else raw_id

                    raw_pid = raw_row.get("parent_id")
                    parent_id: Optional[str] = None
                    if raw_pid:
                        s_pid = str(raw_pid)
                        parent_id = s_pid[len(prefix):] if s_pid.startswith(prefix) else s_pid

                    decoded: Dict[str, Any] = {
                        col_name: (_decode_json_field(col_val) if col_name in json_cols else col_val)
                        for col_name, col_val in raw_row.items()
                    }
                    data_dict = decoded.get("data") if isinstance(decoded.get("data"), dict) else {}

                    msg_dict: Dict[str, Any] = {
                        "id": msg_id,
                        "role": decoded.get("role"),
                        "parentId": parent_id,
                        "content": decoded.get("content") if decoded.get("content") is not None else "",
                        "output": decoded.get("output"),
                        "model": decoded.get("model_id"),
                        "timestamp": decoded.get("created_at"),
                        "updated_at": decoded.get("updated_at"),
                    }
                    if decoded.get("files") is not None:
                        msg_dict["files"] = decoded["files"]
                    if decoded.get("meta") is not None:
                        msg_dict["meta"] = decoded["meta"]
                    if decoded.get("error") is not None:
                        msg_dict["error"] = decoded["error"]
                    if decoded.get("usage") is not None:
                        msg_dict["usage"] = decoded["usage"]
                    if decoded.get("status_history") is not None:
                        msg_dict["statusHistory"] = decoded["status_history"]

                    if data_dict:
                        msg_dict.update(data_dict)
                        msg_dict["id"] = msg_id
                        if msg_dict.get("role") is None and decoded.get("role") is not None:
                            msg_dict["role"] = decoded.get("role")
                        if msg_dict.get("parentId") is None and parent_id is not None:
                            msg_dict["parentId"] = parent_id
                        if msg_dict.get("content") is None:
                            msg_dict["content"] = decoded.get("content") if decoded.get("content") is not None else ""
                        if msg_dict.get("output") is None and decoded.get("output") is not None:
                            msg_dict["output"] = decoded.get("output")
                        if msg_dict.get("model") is None and decoded.get("model_id") is not None:
                            msg_dict["model"] = decoded.get("model_id")
                        if msg_dict.get("timestamp") is None and decoded.get("created_at") is not None:
                            msg_dict["timestamp"] = decoded.get("created_at")
                        if msg_dict.get("updated_at") is None and decoded.get("updated_at") is not None:
                            msg_dict["updated_at"] = decoded.get("updated_at")

                    messages_map[msg_id] = msg_dict
                if messages_map:
                    return messages_map

    row = webui_conn.execute("SELECT chat FROM chat WHERE id = ?", (chat_id,)).fetchone()
    if not row or not row[0]:
        return {}

    if isinstance(row[0], dict):
        chat_obj = row[0]
    elif isinstance(row[0], str):
        try:
            chat_obj = json.loads(row[0])
        except Exception:
            return {}
    else:
        return {}

    if not isinstance(chat_obj, dict):
        return {}

    messages_map = ((chat_obj.get("history") or {}).get("messages") or {})
    return messages_map if isinstance(messages_map, dict) else {}


def backfill_session_shadows_from_webui(
    conn: sqlite3.Connection,
    chat_id: str,
    webui_conn: sqlite3.Connection,
) -> int:
    """Rétro-remplit les message_shadows d'une session depuis webui.db et tool_calls (repli call_bridge)."""
    messages_map = _load_webui_messages_map(webui_conn, chat_id)
    if not messages_map:
        return 0

    cb_map: Dict[str, Dict[str, Any]] = {}
    try:
        tables_present = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "call_bridge" in tables_present:
            for cb_row in conn.execute(
                "SELECT call_id, function_name, args_json FROM call_bridge"
            ).fetchall():
                if cb_row[0]:
                    cb_map[str(cb_row[0])] = {
                        "name": cb_row[1],
                        "args_json": cb_row[2],
                    }
        if "tool_calls" in tables_present:
            for tc_row in conn.execute(
                "SELECT call_id, function_name, args_json FROM tool_calls"
            ).fetchall():
                if tc_row[0]:
                    cb_map[str(tc_row[0])] = {
                        "name": tc_row[1],
                        "args_json": tc_row[2],
                    }
    except Exception:
        pass

    converted = 0
    for msg_id, msg in messages_map.items():
        if not isinstance(msg, dict):
            continue

        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue

        raw_parent_id = msg.get("parentId") or msg.get("parent_id")
        parent_id: Optional[str] = str(raw_parent_id) if raw_parent_id else None

        s_row = conn.execute(
            "SELECT full_parts_json, model_id, updated_at, parent_id FROM message_shadows WHERE message_id = ?",
            (msg_id,),
        ).fetchone()

        if role == "user":
            if s_row is None:
                u_parts = _extract_user_parts_for_backfill(msg.get("content"))
                if u_parts:
                    u_ts = int(msg.get("updated_at") or msg.get("timestamp") or time.time())
                    conn.execute(
                        "INSERT OR REPLACE INTO message_shadows "
                        "(message_id, parent_id, role, full_parts_json, model_id, updated_at) "
                        "VALUES (?, ?, 'user', ?, NULL, ?)",
                        (msg_id, parent_id, json.dumps(u_parts, ensure_ascii=False), u_ts),
                    )
                    converted += 1
            elif parent_id is not None and s_row[3] != parent_id:
                conn.execute(
                    "UPDATE message_shadows SET parent_id = ? WHERE message_id = ?",
                    (parent_id, msg_id),
                )
                converted += 1
            continue

        raw_json = s_row[0] if s_row else None
        existing_model_id = s_row[1] if s_row else None
        existing_updated_at = s_row[2] if s_row else None
        existing_parent_id = s_row[3] if s_row else None
        target_parent_id = parent_id if parent_id is not None else existing_parent_id

        existing_data = None
        if raw_json:
            try:
                existing_data = json.loads(raw_json)
            except Exception:
                existing_data = None

        is_multi = (
            isinstance(existing_data, list) and
            len(existing_data) > 0 and
            isinstance(existing_data[0], dict) and
            "role" in existing_data[0]
        )

        msg_output = msg.get("output")
        has_fn_output = isinstance(msg_output, list) and any(
            isinstance(it, dict) and it.get("type") in ("function_call", "function_call_output")
            for it in msg_output
        )

        existing_has_tools = False
        if is_multi:
            for m in existing_data:
                if isinstance(m, dict):
                    for p in m.get("parts", []):
                        if isinstance(p, dict) and ("functionCall" in p or "functionResponse" in p):
                            existing_has_tools = True
                            break
                if existing_has_tools:
                    break
        elif isinstance(existing_data, list):
            for p in existing_data:
                if isinstance(p, dict) and ("functionCall" in p or "functionResponse" in p):
                    existing_has_tools = True
                    break

        if has_fn_output and (not is_multi or not existing_has_tools):
            seq: List[Dict[str, Any]] = []
            if is_multi and existing_data:
                for m in existing_data:
                    if isinstance(m, dict):
                        parts = m.get("parts", [])
                        is_cog = False
                        for p in parts:
                            if isinstance(p, dict):
                                fc = p.get("functionCall") or {}
                                fr = p.get("functionResponse") or {}
                                if (
                                    fc.get("name") == ECHO_COGNITIVE_TOOL_NAME or
                                    fr.get("name") == ECHO_COGNITIVE_TOOL_NAME
                                ):
                                    is_cog = True
                                    break
                        if is_cog:
                            seq.append(m)

            pending_fc_parts: List[Dict[str, Any]] = []
            pending_fr_parts: List[Dict[str, Any]] = []

            def _flush_fc():
                nonlocal pending_fc_parts
                if pending_fc_parts:
                    seq.append({"role": "model", "parts": pending_fc_parts})
                    pending_fc_parts = []

            def _flush_fr():
                nonlocal pending_fr_parts
                if pending_fr_parts:
                    seq.append({"role": "user", "parts": pending_fr_parts})
                    pending_fr_parts = []

            for item in msg_output:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "reasoning":
                    continue

                if itype == "function_call":
                    _flush_fr()
                    cid = item.get("call_id") or item.get("id")
                    name = item.get("name", "tool")
                    raw_args = item.get("arguments", "{}")
                    if isinstance(raw_args, dict):
                        args = raw_args
                    elif isinstance(raw_args, str):
                        try:
                            args = json.loads(raw_args)
                        except Exception:
                            args = {}
                    else:
                        args = {}

                    fc_payload: Dict[str, Any] = {"name": name, "args": args}
                    if cid:
                        fc_payload["id"] = cid

                    pending_fc_parts.append({"functionCall": fc_payload})

                elif itype == "function_call_output":
                    _flush_fc()
                    cid = item.get("call_id") or item.get("id")
                    raw_out = item.get("output", "")
                    fn_name = cb_map.get(str(cid), {}).get("name") if cid else None
                    if not fn_name:
                        fn_name = item.get("name") or "tool"

                    if isinstance(raw_out, dict):
                        resp_obj = raw_out
                    elif isinstance(raw_out, str):
                        try:
                            parsed = json.loads(raw_out)
                            resp_obj = parsed if isinstance(parsed, dict) else {"result": parsed}
                        except Exception:
                            resp_obj = {"result": str(raw_out)}
                    else:
                        resp_obj = {"result": str(raw_out)}

                    fr_payload: Dict[str, Any] = {"name": fn_name, "response": resp_obj}
                    if cid:
                        fr_payload["id"] = cid

                    pending_fr_parts.append({"functionResponse": fr_payload})

            _flush_fc()
            _flush_fr()

            raw_c = msg.get("content")
            if raw_c is None:
                content_str = ""
            elif isinstance(raw_c, list):
                content_str = "".join(
                    str(p.get("text") or "")
                    for p in raw_c
                    if isinstance(p, dict) and p.get("type") == "text"
                )
            else:
                content_str = str(raw_c)
            clean_text = re.sub(r"<think>.*?</think>", "", content_str, flags=re.DOTALL).strip()
            has_fc_in_seq = any(
                isinstance(p, dict) and "functionCall" in p
                for s_item in seq
                if isinstance(s_item, dict)
                for p in (s_item.get("parts") or [])
            )
            if clean_text and not (clean_text == "None" and has_fc_in_seq):
                seq.append({"role": "model", "parts": [{"text": clean_text}]})

            target_model_id = existing_model_id or msg.get("model")
            target_updated_at = (
                existing_updated_at
                if (existing_updated_at is not None and existing_updated_at > 0)
                else int(msg.get("timestamp") or time.time())
            )
            conn.execute(
                "INSERT OR REPLACE INTO message_shadows "
                "(message_id, parent_id, role, full_parts_json, model_id, updated_at) "
                "VALUES (?, ?, 'assistant', ?, ?, ?)",
                (
                    msg_id,
                    target_parent_id,
                    json.dumps(seq, ensure_ascii=False),
                    target_model_id,
                    target_updated_at,
                ),
            )
            converted += 1

        elif (
            isinstance(existing_data, list) and
            existing_data and
            isinstance(existing_data[0], dict) and
            "role" not in existing_data[0]
        ):
            wrapped = json.dumps([{"role": "model", "parts": existing_data}], ensure_ascii=False)
            conn.execute(
                "UPDATE message_shadows SET role = 'assistant', full_parts_json = ?, parent_id = ? WHERE message_id = ?",
                (wrapped, target_parent_id, msg_id),
            )
            converted += 1
        elif s_row is None:
            raw_c = msg.get("content")
            if raw_c is None:
                content_str = ""
            elif isinstance(raw_c, list):
                content_str = "".join(
                    str(p.get("text") or "")
                    for p in raw_c
                    if isinstance(p, dict) and p.get("type") == "text"
                )
            else:
                content_str = str(raw_c)
            clean_text = re.sub(r"<think>.*?</think>", "", content_str, flags=re.DOTALL).strip()
            if clean_text:
                seq_text = [{"role": "model", "parts": [{"text": clean_text}]}]
                target_model_id = msg.get("model")
                target_updated_at = int(msg.get("updated_at") or msg.get("timestamp") or time.time())
                conn.execute(
                    "INSERT OR REPLACE INTO message_shadows "
                    "(message_id, parent_id, role, full_parts_json, model_id, updated_at) "
                    "VALUES (?, ?, 'assistant', ?, ?, ?)",
                    (
                        msg_id,
                        target_parent_id,
                        json.dumps(seq_text, ensure_ascii=False),
                        target_model_id,
                        target_updated_at,
                    ),
                )
                converted += 1
        elif s_row is not None and parent_id is not None and existing_parent_id != parent_id:
            conn.execute(
                "UPDATE message_shadows SET parent_id = ? WHERE message_id = ?",
                (parent_id, msg_id),
            )
            converted += 1

    return converted


class EchoDbMissingError(FileNotFoundError):
    """Exception levée lorsqu'une base SQLite attendue est absente du disque."""
    pass


class EchoDbOutdatedError(EchoDbMissingError):
    """Exception levée lorsqu'une base SQLite présente une version antérieure à ECHO_DB_SCHEMA_VERSION."""
    pass


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Lit la version déclarative actuelle de la base via PRAGMA user_version."""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def open_db(
    path: str,
    *,
    readonly: bool = False,
    create: bool = False,
    require_version: bool = True,
    timeout: float = 10.0,
    isolation_level: Optional[str] = "",
) -> sqlite3.Connection:
    """Ouvre une connexion SQLite standardisée avec vérification de version et PRAGMA sécurisés."""
    if not create and not os.path.exists(path):
        raise EchoDbMissingError(f"Base SQLite absente: {path}")

    if create:
        parent_dir = os.path.dirname(os.path.abspath(path))
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

    uri_path = os.path.abspath(path).replace("\\", "/")
    mode = "ro" if readonly else ("rwc" if create else "rw")

    try:
        conn = sqlite3.connect(
            f"file:{uri_path}?mode={mode}",
            uri=True,
            timeout=timeout,
            isolation_level=isolation_level,
        )
    except sqlite3.OperationalError as e:
        if not create and not os.path.exists(path):
            raise EchoDbMissingError(f"Base SQLite absente: {path}") from e
        raise

    conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    if not readonly:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")

    if require_version and not create:
        ver = get_schema_version(conn)
        if ver < ECHO_DB_SCHEMA_VERSION:
            conn.close()
            print(f"[ECHO-DB] schema_outdated: {path} (v{ver} < v{ECHO_DB_SCHEMA_VERSION})")
            raise EchoDbOutdatedError(f"Schéma SQLite obsolète pour {path}")

    return conn


def _table_needs_rebuild(conn: sqlite3.Connection, spec: TableSpec) -> bool:
    """Détermine si la table existante diverge de la spécification déclarative (colonnes, types, PK)."""
    cursor = conn.execute(f'PRAGMA table_info("{spec.name}")')
    current_cols = cursor.fetchall()
    # Format current_cols : (cid, name, type, notnull, dflt_value, pk)
    if len(current_cols) != len(spec.columns):
        return True

    for curr, target in zip(current_cols, spec.columns):
        if curr[1] != target.name:
            return True
        if curr[2].upper() != target.sql_type.upper():
            return True
        if bool(curr[3]) != target.notnull:
            return True

    pk_cols = [c[1] for c in sorted([c for c in current_cols if c[5] > 0], key=lambda x: x[5])]
    if tuple(pk_cols) != spec.primary_key:
        return True

    return False


# ==============================================================================
# HELPERS DE MIGRATION v4 (BASES MOTEUR & RÉSOLUTION HISTORIQUE)
# ==============================================================================

def _extract_safe_uid_from_db_path(path: str) -> str:
    """Extrait safe_uid si le dossier parent de path est users/<uid>, sinon 'system'."""
    if not path:
        return "system"
    user_dir = os.path.dirname(os.path.abspath(path))
    parent_dir = os.path.dirname(user_dir)
    if os.path.basename(parent_dir) == "users":
        uid = os.path.basename(user_dir)
        if uid:
            return sanitize_echo_id(uid)
    return "system"


def _write_engine_db_rows(
    base_dir: str,
    engine_id: str,
    kind: str,
    *,
    kv_rows: Optional[Dict[str, str]] = None,
    turn_rows: Optional[Dict[str, Dict[str, Any]]] = None,
    call_rows: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
    thread_rows: Optional[Dict[Tuple[str, int], Dict[str, Any]]] = None,
) -> str:
    """Écrit transactionnellement les données migrées dans <base_dir>/engine-{engine_id}.db (v4)."""
    os.makedirs(base_dir, exist_ok=True)
    eng_path = os.path.join(base_dir, f"engine-{engine_id}.db")
    specs = _get_target_tables(kind)
    conn = sqlite3.connect(eng_path, timeout=10.0, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("BEGIN IMMEDIATE")
        for spec in specs.values():
            conn.execute(spec.create_sql())
        for spec in specs.values():
            for idx_sql in spec.index_sql():
                conn.execute(idx_sql)
        now = time.time()
        if kv_rows:
            for k, v in kv_rows.items():
                conn.execute(
                    "INSERT OR IGNORE INTO engine_kv (key, value, updated_at) VALUES (?, ?, ?)",
                    (str(k), str(v), now),
                )
        if turn_rows:
            for mid, state in turn_rows.items():
                conn.execute(
                    "INSERT OR REPLACE INTO turn_continuity (message_id, state_json, updated_at) "
                    "VALUES (?, ?, ?)",
                    (str(mid), json.dumps(state, ensure_ascii=False), now),
                )
        if call_rows:
            for cid, (mid, state) in call_rows.items():
                conn.execute(
                    "INSERT OR REPLACE INTO call_continuity (call_id, message_id, state_json, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (str(cid), str(mid or ""), json.dumps(state, ensure_ascii=False), now),
                )
        if thread_rows:
            for (sub_sid, step_idx), state in thread_rows.items():
                conn.execute(
                    "INSERT OR REPLACE INTO thread_continuity (sub_sid, step_index, state_json, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (str(sub_sid), int(step_idx), json.dumps(state, ensure_ascii=False), now),
                )
        conn.execute(f"PRAGMA user_version = {ECHO_DB_SCHEMA_VERSION}")
        conn.execute("COMMIT")
        return eng_path
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def _resolve_historical_engine_id(conn: sqlite3.Connection, session_db_path: str) -> str:
    """Résout le moteur historique d'une session (echo_settings -> identity.db -> défaut)."""
    try:
        row = conn.execute(
            "SELECT value FROM echo_settings WHERE key = 'engine_id'"
        ).fetchone()
        if row and isinstance(row[0], str) and row[0].strip():
            return row[0].strip()
    except Exception:
        pass

    if session_db_path:
        norm_p = os.path.normpath(os.path.abspath(session_db_path))
        p_parts = norm_p.split(os.sep)
        if "chats" in p_parts:
            c_idx = len(p_parts) - 1 - p_parts[::-1].index("chats")
            user_dir = os.sep.join(p_parts[:c_idx])
            id_db_path = os.path.join(user_dir, "identity.db") if user_dir else ""
            if id_db_path and os.path.isfile(id_db_path):
                try:
                    uri = os.path.abspath(id_db_path).replace("\\", "/")
                    with closing(sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=5.0)) as id_conn:
                        tbls = {
                            r[0]
                            for r in id_conn.execute(
                                "SELECT name FROM sqlite_master WHERE type='table'"
                            ).fetchall()
                        }
                        if "user_model_bindings" in tbls:
                            b_row = id_conn.execute(
                                "SELECT engine_id FROM user_model_bindings WHERE role_key = 'CHAT_ENGINE'"
                            ).fetchone()
                            if b_row and isinstance(b_row[0], str) and b_row[0].strip():
                                return b_row[0].strip()
                        if "engine_credentials" in tbls:
                            enabled_rows = {
                                str(r[0])
                                for r in id_conn.execute(
                                    "SELECT engine_id FROM engine_credentials WHERE enabled = 1"
                                ).fetchall()
                                if r[0]
                            }
                            if "gemini-codeassist" in enabled_rows:
                                return "gemini-codeassist"
                            if "gemini-aistudio" in enabled_rows:
                                return "gemini-aistudio"
                except Exception:
                    pass

    return "gemini-codeassist"


def _maybe_parse_json_str(raw: Optional[str]) -> Any:
    """Parse une chaîne JSON si valide, sinon retourne la chaîne brute."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return raw


# ==============================================================================
# MOTEUR DE MIGRATION TRANSACTIONNELLE & ENSURE_DB
# ==============================================================================

def _migrate(
    conn: sqlite3.Connection,
    kind: str,
    *,
    dry_run: bool = False,
    is_new: bool = False,
    path: str = "",
) -> Dict[str, Any]:
    """Applique de manière transactionnelle les migrations et le scellement v5 sur une base SQLite.

    Garantit l'atomicité complète par BEGIN IMMEDIATE. En cas de dry_run ou d'erreur,
    un ROLLBACK intégral est appliqué sans modifier les données sur disque.
    """
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    actions: List[str] = []
    rows_dropped: Dict[str, int] = {}
    target_tables = _get_target_tables(kind)

    legacy_tool_calls: List[Tuple[Any, ...]] = []
    extracted_turn_cont: Dict[str, Dict[str, Any]] = {}
    extracted_call_cont: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    extracted_thread_cont: Dict[Tuple[str, int], Dict[str, Any]] = {}
    roundtrip_verified = 0

    try:
        # 1. Étape préliminaire session legacy : rag_index_state, shadows, templates, v1/v3 continuity
        if kind == DB_KIND_SESSION:
            has_shadows = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_shadows'"
            ).fetchone() is not None

            if has_shadows:
                # Création immédiate de rag_index_state si absente
                rag_spec = SESSION_TABLES["rag_index_state"]
                conn.execute(rag_spec.create_sql())
                for idx_sql in rag_spec.index_sql():
                    conn.execute(idx_sql)

                # Migration des messages déjà vectorisés (is_embedded) vers rag_index_state
                cols_info = conn.execute("PRAGMA table_info(message_shadows)").fetchall()
                col_names = {c[1] for c in cols_info}
                ts_col = "updated_at" if "updated_at" in col_names else ("timestamp" if "timestamp" in col_names else "0")
                if "is_embedded" in col_names:
                    conn.execute(
                        "INSERT OR IGNORE INTO rag_index_state(message_id, embedded_at) "
                        f"SELECT message_id, COALESCE({ts_col}, 0) FROM message_shadows "
                        "WHERE is_embedded = 1 AND message_id IS NOT NULL"
                    )

                # Purge chirurgicale des fausses lignes Shadows créées historiquement
                parts_col = "full_parts_json" if "full_parts_json" in col_names else ("parts_json" if "parts_json" in col_names else None)
                if parts_col:
                    del_cur = conn.execute(f"DELETE FROM message_shadows WHERE {parts_col} = '[]'")
                    if del_cur.rowcount > 0:
                        actions.append(f"pruned_empty_shadows:{del_cur.rowcount}")

            # Rapatriement de n8n_template vers identity.db si présent dans session.db
            has_res = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='echo_resources'"
            ).fetchone() is not None
            if has_res:
                cols_res = {c[1] for c in conn.execute("PRAGMA table_info(echo_resources)").fetchall()}
                type_col = "resource_type" if "resource_type" in cols_res else ("type" if "type" in cols_res else None)
                if type_col:
                    tpl_rows = conn.execute(
                        f"SELECT * FROM echo_resources WHERE {type_col} = 'n8n_template'"
                    ).fetchall()
                    if tpl_rows:
                        norm_p = os.path.normpath(path)
                        p_parts = norm_p.split(os.sep)
                        if "chats" in p_parts:
                            c_idx = p_parts.index("chats")
                            u_dir = os.sep.join(p_parts[:c_idx])
                            id_db_path = os.path.join(u_dir, "identity.db")
                            try:
                                ensure_db(id_db_path, DB_KIND_IDENTITY)
                                res_cols_list = [c[1] for c in conn.execute("PRAGMA table_info(echo_resources)").fetchall()]
                                with closing(sqlite3.connect(id_db_path, timeout=10.0)) as id_conn:
                                    for r_tuple in tpl_rows:
                                        r_map = dict(zip(res_cols_list, r_tuple))
                                        r_id = r_map.get("id")
                                        r_name = r_map.get("name") or "Template"
                                        r_content = r_map.get("content") or "{}"
                                        r_meta = r_map.get("metadata") or "{}"
                                        r_ts = r_map.get("updated_at") or r_map.get("timestamp") or time.time()
                                        id_conn.execute(
                                            "INSERT OR REPLACE INTO echo_resources "
                                            "(id, name, resource_type, item_type, status, mime, summary, content, metadata, storage_path, git_tracked, message_id, created_at, updated_at) "
                                            "VALUES (?, ?, 'n8n_template', 'file', 'ready', 'application/json', '', ?, ?, '', 0, NULL, ?, ?)",
                                            (r_id, r_name, r_content, r_meta, r_ts, r_ts),
                                        )
                                    id_conn.commit()
                                conn.execute(f"DELETE FROM echo_resources WHERE {type_col} = 'n8n_template'")
                                actions.append(f"migrated_n8n_template:{len(tpl_rows)}")
                            except Exception as e:
                                print(f"[ECHO-DB-SCHEMA] Erreur rapatriement n8n_template: {e}")

            # 1a. Rapatriement v1 cognitive_signatures avant rebuild/extraction
            has_cs = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cognitive_signatures'"
            ).fetchone() is not None
            if has_cs and has_shadows:
                sh_cols = {c[1] for c in conn.execute("PRAGMA table_info(message_shadows)").fetchall()}
                if "model_id" in sh_cols:
                    conn.execute("""
                        UPDATE message_shadows
                        SET model_id = (
                            SELECT cs.model_id FROM cognitive_signatures cs
                            WHERE cs.message_id = message_shadows.message_id
                              AND cs.model_id IS NOT NULL AND cs.model_id != ''
                            ORDER BY cs.updated_at DESC LIMIT 1
                        )
                        WHERE model_id IS NULL
                    """)
                cur_cs_sig = conn.execute(
                    "SELECT message_id, thought_signature FROM cognitive_signatures "
                    "WHERE message_id IS NOT NULL AND thought_signature IS NOT NULL AND thought_signature != '' "
                    "ORDER BY updated_at ASC"
                )
                cs_sigs: Dict[str, str] = {str(mid): str(tsig) for mid, tsig in cur_cs_sig.fetchall()}
                if cs_sigs and "full_parts_json" in sh_cols:
                    cur_sh = conn.execute(
                        "SELECT message_id, full_parts_json FROM message_shadows "
                        "WHERE role IN ('assistant', 'model') AND message_id IS NOT NULL AND full_parts_json IS NOT NULL"
                    )
                    for mid, raw_parts in cur_sh.fetchall():
                        mid_str = str(mid)
                        if mid_str in cs_sigs and raw_parts:
                            try:
                                p_data = json.loads(raw_parts)
                                sig_val = cs_sigs[mid_str]
                                modified = False
                                if isinstance(p_data, list):
                                    if p_data and isinstance(p_data[0], dict) and "role" in p_data[0]:
                                        _, existing_st = extract_and_strip_assistant_shadow_signatures(p_data)
                                        if not existing_st:
                                            for m in p_data:
                                                if (
                                                    isinstance(m, dict)
                                                    and m.get("role") == "model"
                                                    and isinstance(m.get("parts"), list)
                                                ):
                                                    before = [dict(p) if isinstance(p, dict) else p for p in m["parts"]]
                                                    attach_gemini_thought_signature(m["parts"], sig_val)
                                                    if m["parts"] != before:
                                                        modified = True
                                                        break
                                    else:
                                        _, existing_st = extract_and_strip_assistant_shadow_signatures(
                                            [{"role": "model", "parts": p_data}]
                                        )
                                        if not existing_st:
                                            before = [dict(p) if isinstance(p, dict) else p for p in p_data]
                                            attach_gemini_thought_signature(p_data, sig_val)
                                            if p_data != before:
                                                modified = True
                                if modified:
                                    conn.execute(
                                        "UPDATE message_shadows SET full_parts_json = ? WHERE message_id = ?",
                                        (json.dumps(p_data, ensure_ascii=False), mid),
                                    )
                            except Exception:
                                pass

            # 1b. Extraction legacy call_bridge -> tool_calls & call_continuity avant drop/rebuild
            has_cb = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='call_bridge'"
            ).fetchone() is not None
            if has_cb:
                cb_cols = {c[1] for c in conn.execute("PRAGMA table_info(call_bridge)").fetchall()}
                if "message_id" in cb_cols and has_shadows:
                    sh_cols = {c[1] for c in conn.execute("PRAGMA table_info(message_shadows)").fetchall()}
                    sh_parts_col = "full_parts_json" if "full_parts_json" in sh_cols else None
                    if sh_parts_col:
                        cur_shadows = conn.execute(
                            f"SELECT message_id, {sh_parts_col} FROM message_shadows "
                            f"WHERE role IN ('assistant', 'model') AND message_id IS NOT NULL AND {sh_parts_col} IS NOT NULL"
                        )
                        for msg_id, raw_json in cur_shadows.fetchall():
                            for cid in extract_call_ids_from_json(raw_json):
                                conn.execute(
                                    "UPDATE call_bridge SET message_id = ? WHERE call_id = ? AND message_id IS NULL",
                                    (msg_id, cid),
                                )
                has_tj = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tool_journal'"
                ).fetchone() is not None
                if "message_id" in cb_cols and has_cs and has_tj:
                    cur_tj = conn.execute(
                        "SELECT cs.message_id, tj.io_json FROM tool_journal tj "
                        "JOIN cognitive_signatures cs ON cs.cumulative_hash = tj.cumulative_hash "
                        "WHERE cs.message_id IS NOT NULL AND tj.io_json IS NOT NULL"
                    )
                    for msg_id, raw_json in cur_tj.fetchall():
                        for cid in extract_call_ids_from_json(raw_json):
                            conn.execute(
                                "UPDATE call_bridge SET message_id = ? WHERE call_id = ? AND message_id IS NULL",
                                (msg_id, cid),
                            )

                mid_sel = "message_id" if "message_id" in cb_cols else "NULL"
                sig_sel = "signature" if "signature" in cb_cols else "NULL"
                fn_sel = "function_name" if "function_name" in cb_cols else "NULL"
                args_sel = "args_json" if "args_json" in cb_cols else "NULL"
                ts_sel = "timestamp" if "timestamp" in cb_cols else "0"
                cb_rows = conn.execute(
                    f"SELECT call_id, {sig_sel}, {fn_sel}, {args_sel}, {mid_sel}, {ts_sel} FROM call_bridge"
                ).fetchall()
                for call_id, signature, fn_name, args_json, msg_id, ts_val in cb_rows:
                    if not call_id:
                        continue
                    legacy_tool_calls.append(
                        (call_id, msg_id, fn_name, args_json, int(ts_val or 0))
                    )
                    if isinstance(signature, str) and signature.strip():
                        extracted_call_cont[str(call_id)] = (
                            str(msg_id or ""),
                            {"primary_sig": signature},
                        )

            # 1c. Extraction legacy cognitive_threads.thought_signature et parts avant rebuild
            has_ct = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cognitive_threads'"
            ).fetchone() is not None
            if has_ct:
                ct_cols = {c[1] for c in conn.execute("PRAGMA table_info(cognitive_threads)").fetchall()}
                has_ts_col = "thought_signature" in ct_cols
                ts_col_sel = "thought_signature" if has_ts_col else "NULL"
                ct_rows = conn.execute(
                    f"SELECT sub_sid, step_index, role, content_json, {ts_col_sel} FROM cognitive_threads"
                ).fetchall()
                for sub_sid, step_index, _role, content_json, col_sig in ct_rows:
                    if not content_json:
                        continue
                    try:
                        parts = json.loads(content_json) if isinstance(content_json, str) else content_json
                    except Exception:
                        continue
                    if not isinstance(parts, list):
                        continue
                    clean_parts, step_state, ref_parts = merge_legacy_thread_step_signature(parts, col_sig)
                    if step_state:
                        if rehydrate_parts_signatures(clean_parts, step_state) != ref_parts:
                            raise RuntimeError(
                                f"Round-trip thread_continuity échoué pour {sub_sid}#{step_index}"
                            )
                        roundtrip_verified += 1
                        extracted_thread_cont[(str(sub_sid), int(step_index))] = step_state
                    if clean_parts != parts:
                        conn.execute(
                            "UPDATE cognitive_threads SET content_json = ? WHERE sub_sid = ? AND step_index = ?",
                            (json.dumps(clean_parts, ensure_ascii=False), sub_sid, step_index),
                        )

        # 2. Synchronisation et reconstruction déclarative des tables cibles
        for spec in target_tables.values():
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (spec.name,)
            ).fetchone() is not None

            if not has_tbl:
                conn.execute(spec.create_sql())
                actions.append(f"create:{spec.name}")
            else:
                if _table_needs_rebuild(conn, spec):
                    # Reconstruction sécurisée hors-place :
                    # (a) Création de la table temporaire _echo_mig_{nom} avec le schéma cible exact
                    temp_name = f"_echo_mig_{spec.name}"
                    conn.execute(f'DROP TABLE IF EXISTS "{temp_name}"')
                    conn.execute(spec.create_sql(temp_name))

                    # (b) Transfert des données existantes avec mappage d'alias et COALESCE
                    cursor = conn.execute(f'PRAGMA table_info("{spec.name}")')
                    curr_col_names = {c[1] for c in cursor.fetchall()}

                    LEGACY_ALIASES = {
                        "message_shadows": {
                            "full_parts_json": "parts_json",
                            "updated_at": "timestamp",
                        },
                        "echo_resources": {
                            "resource_type": "type",
                            "created_at": "timestamp",
                            "updated_at": "timestamp",
                        },
                        "call_bridge": {
                            "updated_at": "timestamp",
                        },
                    }
                    aliases = LEGACY_ALIASES.get(spec.name, {})

                    select_exprs = []
                    for col in spec.columns:
                        source_col = None
                        if col.name in curr_col_names:
                            source_col = col.name
                        elif col.name in aliases and aliases[col.name] in curr_col_names:
                            source_col = aliases[col.name]

                        if source_col:
                            if col.notnull:
                                if col.default_sql is not None:
                                    select_exprs.append(f'COALESCE("{source_col}", {col.default_sql})')
                                elif col.sql_type.upper() in ("INTEGER", "REAL"):
                                    select_exprs.append(f'COALESCE("{source_col}", 0)')
                                else:
                                    select_exprs.append(f'COALESCE("{source_col}", \'\')')
                            else:
                                select_exprs.append(f'"{source_col}"')
                        else:
                            if col.notnull and col.default_sql is None:
                                if col.sql_type.upper() in ("INTEGER", "REAL"):
                                    select_exprs.append("0")
                                elif col.name == "status":
                                    select_exprs.append("'ready'")
                                else:
                                    select_exprs.append("''")
                            else:
                                select_exprs.append(str(col.default_sql or "NULL"))

                    col_names_str = ", ".join(f'"{c.name}"' for c in spec.columns)
                    select_exprs_str = ", ".join(select_exprs)

                    conn.execute(
                        f'INSERT OR REPLACE INTO "{temp_name}" ({col_names_str}) '
                        f'SELECT {select_exprs_str} FROM "{spec.name}"'
                    )
                    # (c) Remplacement atomique de l'ancienne table par la nouvelle
                    conn.execute(f'DROP TABLE "{spec.name}"')
                    conn.execute(f'ALTER TABLE "{temp_name}" RENAME TO "{spec.name}"')
                    actions.append(f"rebuild:{spec.name}")

        # 3. Création systématique de tous les index déclaratifs
        for spec in target_tables.values():
            for idx_sql in spec.index_sql():
                conn.execute(idx_sql)

        # 4. Traitements relationnels spécifiques identity.db (migration v3/v4 -> v5 avant DROP auth_data)
        if kind == DB_KIND_IDENTITY and not is_new:
            safe_uid = _extract_safe_uid_from_db_path(path)
            now_int = int(time.time())
            ca_creds: Dict[str, Any] = {}
            as_creds: Dict[str, Any] = {}
            has_auth_data = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_data'"
            ).fetchone() is not None

            if has_auth_data:
                auth_rows = conn.execute("SELECT key, value FROM auth_data").fetchall()
                auth_raw: Dict[str, str] = {str(k): str(v) for k, v in auth_rows if k is not None and v is not None}
                secret_keys = (
                    "google_oauth2_refresh_token",
                    "google_oauth2_access_token",
                    "google_api_key",
                    "google_api_key_primary",
                    "google_api_key_secondary",
                )
                auth_plain: Dict[str, str] = dict(auth_raw)
                for s_key in secret_keys:
                    s_val = auth_raw.get(s_key, "")
                    if s_val and is_encrypted_payload(s_val):
                        auth_plain[s_key] = decrypt_auth_data_payload(s_val, safe_uid, s_key)

                if auth_plain.get("google_oauth2_refresh_token", "").strip() or auth_plain.get("google_oauth2_access_token", "").strip():
                    ca_field_candidates = {
                        "refresh_token": ("google_oauth2_refresh_token",),
                        "project_id": ("google_project_id", "google_cloudaicompanion_project", "project_id"),
                        "user_email": ("google_user_email", "user_email"),
                        "user_tier": ("google_user_tier", "user_tier"),
                        "auth_mode": ("google_auth_mode", "auth_mode"),
                    }
                    for dst_key, src_keys in ca_field_candidates.items():
                        for src_key in src_keys:
                            val = auth_plain.get(src_key, "")
                            if val != "":
                                ca_creds[dst_key] = val
                                break

                    ca_kv: Dict[str, str] = {}
                    ca_kv_candidates = {
                        "oauth_access_token": ("google_oauth2_access_token",),
                        "oauth_last_refresh": ("google_oauth2_last_refresh", "oauth_last_refresh", "last_refresh"),
                        "project_id": ("google_project_id", "google_cloudaicompanion_project", "project_id"),
                        "user_email": ("google_user_email", "user_email"),
                        "user_tier": ("google_user_tier", "user_tier"),
                        "auth_mode": ("google_auth_mode", "auth_mode"),
                        "g1_credits": ("google_g1_credits", "g1_credits"),
                    }
                    for dst_k, src_keys in ca_kv_candidates.items():
                        for src_k in src_keys:
                            val = auth_plain.get(src_k, "")
                            if val != "":
                                ca_kv[dst_k] = str(val)
                                break
                    q_summary = auth_raw.get("google_quota_summary")
                    q_by_model = auth_raw.get("google_quota_by_model")
                    if q_summary or q_by_model:
                        ca_kv["quota_cache_json"] = json.dumps(
                            {
                                "summary": _maybe_parse_json_str(q_summary) if q_summary else None,
                                "by_model": _maybe_parse_json_str(q_by_model) if q_by_model else None,
                            },
                            ensure_ascii=False,
                        )
                    # Ordre Fail-Safe : commit engine-gemini-codeassist.db (sans refresh_token KV) AVANT identity.db
                    if not dry_run and path and ca_kv:
                        _write_engine_db_rows(
                            os.path.dirname(os.path.abspath(path)),
                            "gemini-codeassist",
                            DB_KIND_ENGINE_USER,
                            kv_rows=ca_kv,
                        )
                    if ca_creds:
                        ca_enc = encrypt_engine_credentials(
                            json.dumps(ca_creds, ensure_ascii=False), safe_uid, "gemini-codeassist"
                        )
                        cur_ic = conn.execute(
                            "INSERT OR IGNORE INTO engine_credentials "
                            "(engine_id, auth_mode, credentials_enc, enabled, updated_at) "
                            "VALUES ('gemini-codeassist', 'pkce_ssh', ?, 1, ?)",
                            (ca_enc, now_int),
                        )
                        if cur_ic.rowcount > 0:
                            actions.append("migrate_cred:gemini-codeassist")

                ai_primary = (auth_plain.get("google_api_key") or auth_plain.get("google_api_key_primary") or "").strip()
                ai_secondary = (auth_plain.get("google_api_key_secondary") or "").strip()
                if ai_primary:
                    as_creds["primary_api_key"] = ai_primary
                if ai_secondary:
                    as_creds["secondary_api_key"] = ai_secondary
                if as_creds:
                    as_enc = encrypt_engine_credentials(
                        json.dumps(as_creds, ensure_ascii=False), safe_uid, "gemini-aistudio"
                    )
                    cur_ia = conn.execute(
                        "INSERT OR IGNORE INTO engine_credentials "
                        "(engine_id, auth_mode, credentials_enc, enabled, updated_at) "
                        "VALUES ('gemini-aistudio', 'secret_slots', ?, 1, ?)",
                        (as_enc, now_int),
                    )
                    if cur_ia.rowcount > 0:
                        actions.append("migrate_cred:gemini-aistudio")

            cur_lk = conn.execute(
                "DELETE FROM echo_settings WHERE key LIKE 'agy_endpoint_lock%' OR key = 'agy_active_endpoint'"
            )
            if cur_lk.rowcount > 0:
                actions.append(f"purge_endpoint_locks:{cur_lk.rowcount}")

            tier_row = conn.execute(
                "SELECT value FROM echo_settings WHERE key = 'api_service_tier'"
            ).fetchone()
            api_service_tier = str(tier_row[0]).strip() if tier_row and tier_row[0] is not None else ""

            b_cnt_row = conn.execute("SELECT COUNT(*) FROM user_model_bindings").fetchone()
            b_cnt = int(b_cnt_row[0]) if b_cnt_row else 0
            if b_cnt == 0 and (ca_creds or as_creds or api_service_tier):
                default_chat_engine = (
                    "gemini-codeassist"
                    if ca_creds
                    else ("gemini-aistudio" if as_creds else "gemini-codeassist")
                )
                opts = {"service_tier": api_service_tier} if api_service_tier else {}
                conn.execute(
                    "INSERT OR IGNORE INTO user_model_bindings "
                    "(role_key, engine_id, tech_model_id, options_json, updated_at) "
                    "VALUES ('CHAT_ENGINE', ?, '', ?, ?)",
                    (default_chat_engine, json.dumps(opts, ensure_ascii=False), now_int),
                )
                actions.append("init_chat_engine_binding")

            if actions:
                actions.append("migrate_identity_v5")

        # 4b. Traitements relationnels spécifiques session.db (migration v3 -> v4)
        if kind == DB_KIND_SESSION:
            if legacy_tool_calls:
                conn.executemany(
                    "INSERT OR IGNORE INTO tool_calls "
                    "(call_id, message_id, function_name, args_json, timestamp) "
                    "VALUES (?, ?, ?, ?, ?)",
                    legacy_tool_calls,
                )
                actions.append(f"migrate_tool_calls:{len(legacy_tool_calls)}")

            # Normalise toute ligne role IN ('assistant', 'model') de message_shadows
            cur_norm = conn.execute(
                "SELECT message_id, full_parts_json FROM message_shadows "
                "WHERE role IN ('assistant', 'model') AND full_parts_json IS NOT NULL"
            )
            for mid, raw_parts in cur_norm.fetchall():
                try:
                    p_data = json.loads(raw_parts)
                    if isinstance(p_data, list) and p_data and isinstance(p_data[0], dict) and "role" not in p_data[0]:
                        normalized = json.dumps([{"role": "model", "parts": p_data}], ensure_ascii=False)
                        conn.execute(
                            "UPDATE message_shadows SET role = 'assistant', full_parts_json = ? WHERE message_id = ?",
                            (normalized, mid),
                        )
                except Exception:
                    pass

            conn.execute("UPDATE message_shadows SET role = 'assistant' WHERE role = 'model'")

            # Rétro-remplissage depuis webui.db si disponible
            norm_p = os.path.normpath(path)
            p_parts = norm_p.split(os.sep)
            if "chats" in p_parts:
                c_idx = p_parts.index("chats")
                chat_id = p_parts[c_idx + 1] if len(p_parts) > c_idx + 1 else ""
                if chat_id:
                    webui_db_path = _resolve_webui_db_path(path)
                    if webui_db_path:
                        try:
                            wuri = os.path.abspath(webui_db_path).replace("\\", "/")
                            with closing(sqlite3.connect(f"file:{wuri}?mode=ro", uri=True, timeout=5.0)) as wconn:
                                bf_count = backfill_session_shadows_from_webui(conn, chat_id, wconn)
                                if bf_count > 0:
                                    actions.append(f"backfill_shadows:{bf_count}")
                        except Exception as e:
                            print(f"[ECHO-DB-SCHEMA] Erreur backfill shadows depuis webui.db: {e}")

            # Extraction stricte lossless des signatures de message_shadows -> turn_continuity
            cur_extract = conn.execute(
                "SELECT message_id, full_parts_json FROM message_shadows "
                "WHERE role IN ('assistant', 'model') AND message_id IS NOT NULL AND full_parts_json IS NOT NULL"
            )
            for mid, raw_parts in cur_extract.fetchall():
                try:
                    p_data = json.loads(raw_parts)
                except Exception:
                    continue
                if not isinstance(p_data, list):
                    continue
                clean_msgs, shadow_state = extract_and_strip_assistant_shadow_signatures(p_data)
                if shadow_state:
                    if rehydrate_assistant_shadow_signatures(clean_msgs, shadow_state) != p_data:
                        raise RuntimeError(f"Round-trip turn_continuity échoué pour {mid}")
                    roundtrip_verified += 1
                    extracted_turn_cont[str(mid)] = shadow_state
                    conn.execute(
                        "UPDATE message_shadows SET full_parts_json = ? WHERE message_id = ?",
                        (json.dumps(clean_msgs, ensure_ascii=False), mid),
                    )

            hist_engine_id = _resolve_historical_engine_id(conn, path)
            has_conv_data = bool(
                extracted_turn_cont
                or extracted_call_cont
                or extracted_thread_cont
                or (conn.execute("SELECT 1 FROM message_shadows LIMIT 1").fetchone() is not None)
                or (conn.execute("SELECT 1 FROM tool_calls LIMIT 1").fetchone() is not None)
                or (conn.execute("SELECT 1 FROM cognitive_threads LIMIT 1").fetchone() is not None)
            )
            if has_conv_data:
                conn.execute(
                    "INSERT OR IGNORE INTO echo_settings (key, value, updated_at) "
                    "VALUES ('engine_id', ?, ?)",
                    (hist_engine_id, int(time.time())),
                )

            if roundtrip_verified > 0:
                actions.append(f"roundtrip_verified:{roundtrip_verified}")

            # Ordre Fail-Safe : commit engine-{hist_engine_id}.db AVANT drop/commit de session.db
            if not dry_run and path and (extracted_turn_cont or extracted_call_cont or extracted_thread_cont):
                _write_engine_db_rows(
                    os.path.dirname(os.path.abspath(path)),
                    hist_engine_id,
                    DB_KIND_ENGINE_SESSION,
                    turn_rows=extracted_turn_cont,
                    call_rows=extracted_call_cont,
                    thread_rows=extracted_thread_cont,
                )

        # 5. Purge des tables obsolètes
        for obs in OBSOLETE_TABLES.get(kind, ()):
            has_obs = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (obs,)
            ).fetchone() is not None
            if has_obs:
                count_row = conn.execute(f'SELECT COUNT(*) FROM "{obs}"').fetchone()
                cnt = int(count_row[0]) if count_row else 0
                rows_dropped[obs] = cnt
                conn.execute(f'DROP TABLE IF EXISTS "{obs}"')
                actions.append(f"drop:{obs}")

        # 6. Scellement de la version du schéma
        conn.execute(f"PRAGMA user_version = {ECHO_DB_SCHEMA_VERSION}")

        # 7. Finalisation transactionnelle
        if dry_run:
            conn.execute("ROLLBACK")
        else:
            conn.execute("COMMIT")

        return {"actions": actions, "rows_dropped": rows_dropped}

    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def ensure_db(path: str, kind: str, *, dry_run: bool = False) -> Dict[str, Any]:
    """Assure l'intégrité et la mise à niveau d'une base SQLite (session, identity, engine_*)."""
    target_specs = _get_target_tables(kind)

    if dry_run and not os.path.exists(path):
        return {
            "path": path,
            "kind": kind,
            "status": "created",
            "actions": ["create_all"],
            "rows_dropped": {},
        }

    existed_before = os.path.exists(path)
    obsolete_names = set(OBSOLETE_TABLES.get(kind, ()))

    conn: Optional[sqlite3.Connection] = None
    try:
        if existed_before:
            # Chemin rapide : vérifier si la base est déjà conforme sans migration
            conn = open_db(path, readonly=False, create=False, require_version=False, timeout=10.0)
            ver = get_schema_version(conn)
            if ver >= ECHO_DB_SCHEMA_VERSION:
                cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                existing_tables = {row[0] for row in cur.fetchall()}
                target_names = set(target_specs.keys())
                if target_names.issubset(existing_tables) and not (obsolete_names & existing_tables):
                    expected_indexes = {
                        idx_name
                        for spec in target_specs.values()
                        for idx_name, _ in spec.indexes
                    }
                    existing_indexes = {
                        row[0]
                        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
                        if row[0]
                    }
                    if expected_indexes.issubset(existing_indexes) and not any(
                        _table_needs_rebuild(conn, spec) for spec in target_specs.values()
                    ):
                        return {
                            "path": path,
                            "kind": kind,
                            "status": "up_to_date",
                            "actions": [],
                            "rows_dropped": {},
                        }
        else:
            conn = open_db(path, readonly=False, create=True, require_version=False, timeout=10.0)

        # Migration transactionnelle requise
        mig_res = _migrate(conn, kind, dry_run=dry_run, is_new=not existed_before, path=path)
        if not dry_run and (mig_res["actions"] or mig_res["rows_dropped"]):
            try:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except Exception:
                pass
        status = "created" if not existed_before else ("migrated" if (mig_res["actions"] or mig_res["rows_dropped"]) else "up_to_date")
        return {
            "path": path,
            "kind": kind,
            "status": status,
            "actions": mig_res["actions"],
            "rows_dropped": mig_res["rows_dropped"],
        }
    except sqlite3.OperationalError as e:
        err_msg = str(e).lower()
        if "locked" in err_msg or "busy" in err_msg:
            return {
                "path": path,
                "kind": kind,
                "status": "locked",
                "actions": [],
                "rows_dropped": {},
                "error": str(e),
            }
        return {
            "path": path,
            "kind": kind,
            "status": "error",
            "actions": [],
            "rows_dropped": {},
            "error": str(e),
        }
    except Exception as e:
        return {
            "path": path,
            "kind": kind,
            "status": "error",
            "actions": [],
            "rows_dropped": {},
            "error": str(e),
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# ==============================================================================
# EXPLORATION SYSTÈME & CLI
# ==============================================================================

def iter_echo_databases(users_root: str = ECHO_USERS_ROOT) -> Iterator[Tuple[str, str]]:
    """Parcourt users_root et yield (chemin, kind) pour identity.db, session.db et engine-*.db."""
    if not os.path.isdir(users_root):
        return

    for user_entry in os.scandir(users_root):
        if not user_entry.is_dir() or user_entry.name.startswith("."):
            continue

        identity_path = os.path.join(user_entry.path, "identity.db")
        if os.path.exists(identity_path):
            yield (identity_path, DB_KIND_IDENTITY)

        for u_file in os.scandir(user_entry.path):
            if u_file.is_file() and ENGINE_DB_FILENAME_RE.fullmatch(u_file.name):
                yield (u_file.path, DB_KIND_ENGINE_USER)

        chats_dir = os.path.join(user_entry.path, "chats")
        if os.path.isdir(chats_dir):
            for chat_entry in os.scandir(chats_dir):
                if not chat_entry.is_dir() or chat_entry.name.startswith("."):
                    continue
                session_path = os.path.join(chat_entry.path, "session.db")
                if os.path.exists(session_path):
                    yield (session_path, DB_KIND_SESSION)
                for c_file in os.scandir(chat_entry.path):
                    if c_file.is_file() and ENGINE_DB_FILENAME_RE.fullmatch(c_file.name):
                        yield (c_file.path, DB_KIND_ENGINE_SESSION)


def migrate_all(users_root: str = ECHO_USERS_ROOT, dry_run: bool = False) -> Dict[str, Any]:
    """Migre ou valide exhaustivement l'ensemble des bases de données de l'infrastructure ECHO."""
    details: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {
        "created": 0,
        "migrated": 0,
        "up_to_date": 0,
        "locked": 0,
        "error": 0,
    }
    counts_by_kind: Dict[str, Dict[str, int]] = {
        DB_KIND_SESSION: {"created": 0, "migrated": 0, "up_to_date": 0, "locked": 0, "error": 0},
        DB_KIND_IDENTITY: {"created": 0, "migrated": 0, "up_to_date": 0, "locked": 0, "error": 0},
        DB_KIND_ENGINE_USER: {"created": 0, "migrated": 0, "up_to_date": 0, "locked": 0, "error": 0},
        DB_KIND_ENGINE_SESSION: {"created": 0, "migrated": 0, "up_to_date": 0, "locked": 0, "error": 0},
    }
    rows_dropped_total = 0
    shadows_backfilled_total = 0
    tables_rebuilt_total = 0
    roundtrip_verified_total = 0

    for path, kind in iter_echo_databases(users_root):
        res = ensure_db(path, kind, dry_run=dry_run)
        details.append(res)
        st = res.get("status", "error")
        if st in counts:
            counts[st] += 1
        else:
            counts["error"] += 1
        if kind in counts_by_kind:
            counts_by_kind[kind][st if st in counts_by_kind[kind] else "error"] += 1
        for act in res.get("actions", []):
            if isinstance(act, str):
                if act.startswith("backfill_shadows:"):
                    try:
                        shadows_backfilled_total += int(act.split(":", 1)[1])
                    except Exception:
                        pass
                elif act.startswith("roundtrip_verified:"):
                    try:
                        roundtrip_verified_total += int(act.split(":", 1)[1])
                    except Exception:
                        pass
                elif act.startswith("rebuild:"):
                    tables_rebuilt_total += 1
        for count in res.get("rows_dropped", {}).values():
            rows_dropped_total += count

    return {
        "dry_run": dry_run,
        "schema_version": ECHO_DB_SCHEMA_VERSION,
        "users_root": users_root,
        "total": len(details),
        "counts": counts,
        "counts_by_kind": counts_by_kind,
        "migrated": counts.get("migrated", 0),
        "created": counts.get("created", 0),
        "up_to_date": counts.get("up_to_date", 0),
        "error": counts.get("error", 0),
        "locked": counts.get("locked", 0),
        "shadows_backfilled_total": shadows_backfilled_total,
        "tables_rebuilt_total": tables_rebuilt_total,
        "roundtrip_verified_total": roundtrip_verified_total,
        "rows_dropped_total": rows_dropped_total,
        "details": details,
    }


def cli(argv: Optional[List[str]] = None) -> int:
    """Point d'entrée CLI pour la commande de migration des bases SQLite ECHO."""
    parser = argparse.ArgumentParser(description="Migration et vérification du schéma SQLite déclaratif ECHO.")
    parser.add_argument("--dry-run", action="store_true", help="Simule les migrations sans les appliquer.")
    parser.add_argument("--users-root", default=ECHO_USERS_ROOT, help="Chemin vers le dossier users.")
    args = parser.parse_args(argv)

    rep = migrate_all(users_root=args.users_root, dry_run=args.dry_run)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if (rep["counts"]["error"] == 0 and rep["counts"]["locked"] == 0) else 1


if __name__ == "__main__":
    sys.exit(cli())
