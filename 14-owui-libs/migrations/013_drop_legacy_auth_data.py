# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Migration 013 — Drop Legacy auth_data Table
author: Wilfried BARNAVON
version: 6.54.0.1
description: Migre tout résidu auth_data vers engine_credentials (canonisé AEAD), supprime auth_data et scelle user_version = 5.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.54.0.1: Migration idempotente v5 — canonisation des résidus legacy, DROP TABLE auth_data et PRAGMA user_version = 5.

from contextlib import closing
import json
import os
import sqlite3
import time
from typing import Any

from echo_crypto import (
    decrypt_auth_data_payload,
    decrypt_engine_credentials,
    encrypt_engine_credentials,
    is_encrypted_payload,
)
from echo_paths import sanitize_echo_id

_TARGET_SCHEMA_VERSION = 5
_AI_ENGINE_ID = "gemini-aistudio"
_CA_ENGINE_ID = "gemini-codeassist"
_AI_AUTH_MODE = "secret_slots"
_CA_AUTH_MODE = "pkce_ssh"
_LEGACY_AUTH_DATA_KEYS = (
    "google_api_key",
    "google_api_key_primary",
    "google_api_key_secondary",
    "google_oauth2_refresh_token",
    "google_oauth2_access_token",
    "google_oauth2_last_refresh",
    "google_project_id",
    "google_cloudaicompanion_project",
    "google_user_email",
    "google_user_tier",
    "google_auth_mode",
)


def _resolve_users_root() -> str:
    env_users = os.environ.get("ECHO_USERS_ROOT", "").strip()
    if env_users:
        return env_users
    data_dir = os.environ.get("ECHO_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/backend/data"
    return os.path.join(data_dir, "users")


def _open_sqlite(db_path: str, *, dry_run: bool) -> sqlite3.Connection:
    if dry_run:
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    return sqlite3.connect(db_path)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table_name,)
    ).fetchone()
    return row is not None


def _read_engine_creds_row(
    conn: sqlite3.Connection, engine_id: str, safe_uid: str
) -> tuple[bool, str, int, dict[str, Any]]:
    if not _table_exists(conn, "engine_credentials"):
        return False, "", 1, {}
    row = conn.execute(
        "SELECT auth_mode, credentials_enc, enabled FROM engine_credentials WHERE engine_id = ?",
        (engine_id,),
    ).fetchone()
    if row is None:
        return False, "", 1, {}
    auth_mode = str(row[0] or "")
    enc = str(row[1] or "")
    enabled = int(row[2] if row[2] is not None else 1)
    if not enc:
        return True, auth_mode, enabled, {}
    plain = decrypt_engine_credentials(enc, safe_uid, engine_id)
    parsed = json.loads(plain)
    if not isinstance(parsed, dict):
        raise RuntimeError(f"Credentials invalides (non-dict) pour {safe_uid}/{engine_id}.")
    return True, auth_mode, enabled, parsed


def _read_auth_data(conn: sqlite3.Connection, safe_uid: str) -> tuple[int, dict[str, str]]:
    total_row = conn.execute("SELECT COUNT(*) FROM auth_data").fetchone()
    total_rows = int(total_row[0]) if total_row else 0
    placeholders = ",".join("?" for _ in _LEGACY_AUTH_DATA_KEYS)
    rows = conn.execute(
        f"SELECT key, value FROM auth_data WHERE key IN ({placeholders})",
        _LEGACY_AUTH_DATA_KEYS,
    ).fetchall()
    out: dict[str, str] = {}
    for key, raw_val in rows:
        if raw_val is None:
            continue
        raw_str = str(raw_val)
        val = decrypt_auth_data_payload(raw_str, safe_uid, str(key)) if is_encrypted_payload(raw_str) else raw_str
        out[str(key)] = val.strip()
    return total_rows, out


def _encrypt_and_verify(creds: dict[str, Any], safe_uid: str, engine_id: str) -> str:
    enc = encrypt_engine_credentials(json.dumps(creds), safe_uid, engine_id)
    dec = json.loads(decrypt_engine_credentials(enc, safe_uid, engine_id))
    if dec != creds:
        raise RuntimeError(f"Échec roundtrip AEAD pour {safe_uid}/{engine_id}.")
    return enc


def _merge_aistudio_from_legacy(orig: dict[str, Any], auth_data: dict[str, str]) -> dict[str, Any]:
    """Canonise les slots AI Studio sans écraser des credentials canoniques déjà présents."""
    new_creds = {k: v for k, v in orig.items() if k not in ("api_key_primary", "api_key_secondary")}
    p_val = str(orig.get("primary_api_key") or orig.get("api_key_primary") or "").strip()
    s_val = str(orig.get("secondary_api_key") or orig.get("api_key_secondary") or "").strip()
    if not p_val:
        p_val = auth_data.get("google_api_key") or auth_data.get("google_api_key_primary") or ""
    if not s_val:
        s_val = auth_data.get("google_api_key_secondary") or ""
    if p_val:
        new_creds["primary_api_key"] = p_val
    if s_val:
        new_creds["secondary_api_key"] = s_val
    return new_creds


def _merge_codeassist_from_legacy(orig: dict[str, Any], auth_data: dict[str, str]) -> dict[str, Any]:
    """Canonise les champs durables Code Assist sans écraser des valeurs déjà présentes."""
    new_creds = dict(orig)
    mapping = (
        ("refresh_token", ("google_oauth2_refresh_token",)),
        ("project_id", ("google_project_id", "google_cloudaicompanion_project")),
        ("user_email", ("google_user_email",)),
        ("user_tier", ("google_user_tier",)),
        ("auth_mode", ("google_auth_mode",)),
    )
    for target_key, auth_keys in mapping:
        if not str(new_creds.get(target_key) or "").strip():
            fallback = next((auth_data.get(k, "") for k in auth_keys if auth_data.get(k, "")), "")
            if fallback:
                new_creds[target_key] = fallback
    return new_creds


def run(dry_run: bool = True) -> dict[str, Any]:
    """Point d'entrée de la migration 013 (idempotent, fail-fast, compatible dry_run)."""
    users_root = _resolve_users_root()
    stats = {
        "dry_run": bool(dry_run),
        "users_scanned": 0,
        "credentials_migrated": 0,
        "roundtrip_verified": 0,
        "auth_data_tables_dropped": 0,
        "legacy_rows_dropped": 0,
        "schema_versions_bumped": 0,
    }
    if not os.path.isdir(users_root):
        return stats

    now_ts = int(time.time())
    for entry in sorted(os.scandir(users_root), key=lambda e: e.name):
        if not entry.is_dir():
            continue
        id_db_path = os.path.join(entry.path, "identity.db")
        if not os.path.isfile(id_db_path):
            continue
        safe_uid = sanitize_echo_id(entry.name)
        stats["users_scanned"] += 1

        with closing(_open_sqlite(id_db_path, dry_run=bool(dry_run))) as conn:
            ver_row = conn.execute("PRAGMA user_version").fetchone()
            cur_ver = int(ver_row[0]) if ver_row and ver_row[0] is not None else 0
            has_auth_data = _table_exists(conn, "auth_data")
            if not has_auth_data and cur_ver >= _TARGET_SCHEMA_VERSION:
                continue

            has_ec_table = _table_exists(conn, "engine_credentials")
            writes_done = False

            if has_auth_data:
                total_rows, auth_data = _read_auth_data(conn, safe_uid)
                ai_exists, ai_mode, ai_enabled, ai_orig = _read_engine_creds_row(conn, _AI_ENGINE_ID, safe_uid)
                ai_new = _merge_aistudio_from_legacy(ai_orig, auth_data)
                ai_changed = bool(ai_new) and (not ai_exists or ai_new != ai_orig or ai_mode != _AI_AUTH_MODE)

                ca_exists, ca_mode, ca_enabled, ca_orig = _read_engine_creds_row(conn, _CA_ENGINE_ID, safe_uid)
                ca_new = _merge_codeassist_from_legacy(ca_orig, auth_data)
                ca_changed = bool(ca_new) and (not ca_exists or ca_new != ca_orig or ca_mode != _CA_AUTH_MODE)

                for eid, target_mode, enabled, changed, new_creds in (
                    (_AI_ENGINE_ID, _AI_AUTH_MODE, ai_enabled, ai_changed, ai_new),
                    (_CA_ENGINE_ID, _CA_AUTH_MODE, ca_enabled, ca_changed, ca_new),
                ):
                    if not changed:
                        continue
                    if not has_ec_table:
                        raise RuntimeError(f"Table engine_credentials absente dans {id_db_path} (exécuter migration 011).")
                    enc = _encrypt_and_verify(new_creds, safe_uid, eid)
                    stats["roundtrip_verified"] += 1
                    stats["credentials_migrated"] += 1
                    if not dry_run:
                        conn.execute(
                            "INSERT OR REPLACE INTO engine_credentials "
                            "(engine_id, auth_mode, credentials_enc, enabled, updated_at) VALUES (?, ?, ?, ?, ?)",
                            (eid, target_mode, enc, enabled, now_ts),
                        )
                        writes_done = True

                stats["auth_data_tables_dropped"] += 1
                stats["legacy_rows_dropped"] += total_rows
                if not dry_run:
                    conn.execute("DROP TABLE IF EXISTS auth_data")
                    writes_done = True

            if cur_ver < _TARGET_SCHEMA_VERSION:
                stats["schema_versions_bumped"] += 1
                if not dry_run:
                    conn.execute(f"PRAGMA user_version = {_TARGET_SCHEMA_VERSION}")
                    writes_done = True

            if writes_done and not dry_run:
                conn.commit()

    return stats
