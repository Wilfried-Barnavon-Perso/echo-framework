# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Migration 012 — Canonicalize Engine Credentials
author: Wilfried BARNAVON
version: 6.52.11.1
description: Canonise engine_credentials (AEAD roundtrip), supprime oauth_refresh_token d'engine_kv et purge auth_data legacy.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.52.11.1: Migration idempotente de canonisation AEAD et purge résidus legacy OAuth2/API Key.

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

_AI_ENGINE_ID = "gemini-aistudio"
_CA_ENGINE_ID = "gemini-codeassist"
_AI_AUTH_MODE = "secret_slots"
_CA_AUTH_MODE = "pkce_ssh"
_CA_KV_KEYS = ("oauth_refresh_token", "project_id", "user_email", "user_tier", "auth_mode")
_LEGACY_AUTH_DATA_KEYS = (
    "google_api_key",
    "google_api_key_primary",
    "google_api_key_secondary",
    "google_oauth2_refresh_token",
    "google_oauth2_access_token",
    "google_oauth2_last_refresh",
    "google_project_id",
    "google_user_email",
    "google_user_tier",
    "google_auth_mode",
)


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


def _read_auth_data(conn: sqlite3.Connection, safe_uid: str) -> dict[str, str]:
    if not _table_exists(conn, "auth_data"):
        return {}
    out: dict[str, str] = {}
    placeholders = ",".join("?" for _ in _LEGACY_AUTH_DATA_KEYS)
    rows = conn.execute(
        f"SELECT key, value FROM auth_data WHERE key IN ({placeholders})",
        _LEGACY_AUTH_DATA_KEYS,
    ).fetchall()
    for key, raw_val in rows:
        if raw_val is None:
            continue
        raw_str = str(raw_val)
        val = decrypt_auth_data_payload(raw_str, safe_uid, str(key)) if is_encrypted_payload(raw_str) else raw_str
        out[str(key)] = val.strip()
    return out


def _read_ca_kv(ca_db_path: str) -> dict[str, str]:
    if not os.path.isfile(ca_db_path):
        return {}
    with closing(_open_sqlite(ca_db_path, dry_run=True)) as kv_conn:
        if not _table_exists(kv_conn, "engine_kv"):
            return {}
        placeholders = ",".join("?" for _ in _CA_KV_KEYS)
        rows = kv_conn.execute(
            f"SELECT key, value FROM engine_kv WHERE key IN ({placeholders})", _CA_KV_KEYS
        ).fetchall()
        return {str(k): str(v or "").strip() for k, v in rows}


def _encrypt_and_verify(creds: dict[str, Any], safe_uid: str, engine_id: str) -> str:
    enc = encrypt_engine_credentials(json.dumps(creds), safe_uid, engine_id)
    dec = json.loads(decrypt_engine_credentials(enc, safe_uid, engine_id))
    if dec != creds:
        raise RuntimeError(f"Échec roundtrip AEAD pour {safe_uid}/{engine_id}.")
    return enc


def _build_canonical_aistudio(orig: dict[str, Any], auth_data: dict[str, str]) -> dict[str, Any]:
    new_creds = {k: v for k, v in orig.items() if k not in ("api_key_primary", "api_key_secondary")}
    p_val = str(orig.get("primary_api_key") or orig.get("api_key_primary") or "").strip()
    s_val = str(orig.get("secondary_api_key") or orig.get("api_key_secondary") or "").strip()
    if not p_val:
        p_val = auth_data.get("google_api_key") or auth_data.get("google_api_key_primary") or ""
    if not s_val:
        s_val = auth_data.get("google_api_key_secondary") or ""
    if p_val:
        new_creds["primary_api_key"] = p_val
    else:
        new_creds.pop("primary_api_key", None)
    if s_val:
        new_creds["secondary_api_key"] = s_val
    else:
        new_creds.pop("secondary_api_key", None)
    return new_creds


def _build_canonical_codeassist(orig: dict[str, Any], ca_kv: dict[str, str], auth_data: dict[str, str]) -> dict[str, Any]:
    new_creds = dict(orig)
    mapping = (
        ("refresh_token", "oauth_refresh_token", "google_oauth2_refresh_token"),
        ("project_id", "project_id", "google_project_id"),
        ("user_email", "user_email", "google_user_email"),
        ("user_tier", "user_tier", "google_user_tier"),
        ("auth_mode", "auth_mode", "google_auth_mode"),
    )
    for target_key, kv_key, auth_key in mapping:
        cur = str(new_creds.get(target_key) or "").strip()
        if not cur:
            fallback = ca_kv.get(kv_key) or auth_data.get(auth_key) or ""
            if fallback:
                new_creds[target_key] = fallback
    return new_creds


def _legacy_keys_to_purge(auth_data: dict[str, str], ai_creds: dict[str, Any], ca_creds: dict[str, Any]) -> list[str]:
    has_ai_p = bool(str(ai_creds.get("primary_api_key") or "").strip())
    has_ai_s = bool(str(ai_creds.get("secondary_api_key") or "").strip())
    has_ca_rt = bool(str(ca_creds.get("refresh_token") or "").strip())
    checks = {
        "google_api_key": has_ai_p,
        "google_api_key_primary": has_ai_p,
        "google_api_key_secondary": has_ai_s,
        "google_oauth2_refresh_token": has_ca_rt,
        "google_oauth2_access_token": has_ca_rt,
        "google_oauth2_last_refresh": has_ca_rt,
        "google_project_id": bool(str(ca_creds.get("project_id") or "").strip()),
        "google_user_email": bool(str(ca_creds.get("user_email") or "").strip()),
        "google_user_tier": bool(str(ca_creds.get("user_tier") or "").strip()),
        "google_auth_mode": bool(str(ca_creds.get("auth_mode") or "").strip()),
    }
    return [k for k in _LEGACY_AUTH_DATA_KEYS if k in auth_data and checks.get(k, False)]


def run(dry_run: bool = True) -> dict[str, Any]:
    """Point d'entrée de la migration 012 (idempotent, fail-fast, compatible dry_run)."""
    data_dir = os.environ.get("ECHO_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/backend/data"
    users_root = os.path.join(data_dir, "users")
    stats = {
        "dry_run": bool(dry_run),
        "users_scanned": 0,
        "credentials_canonicalized": 0,
        "kv_refresh_tokens_purged": 0,
        "legacy_auth_data_purged": 0,
        "roundtrip_verified": 0,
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
        ca_db_path = os.path.join(entry.path, f"engine-{_CA_ENGINE_ID}.db")
        stats["users_scanned"] += 1

        ca_kv = _read_ca_kv(ca_db_path)
        with closing(_open_sqlite(id_db_path, dry_run=bool(dry_run))) as conn:
            has_ec_table = _table_exists(conn, "engine_credentials")
            auth_data = _read_auth_data(conn, safe_uid)

            ai_exists, ai_mode, ai_enabled, ai_orig = _read_engine_creds_row(conn, _AI_ENGINE_ID, safe_uid)
            ai_new = _build_canonical_aistudio(ai_orig, auth_data)
            ai_changed = bool(ai_new) and (not ai_exists or ai_new != ai_orig or ai_mode != _AI_AUTH_MODE)

            ca_exists, ca_mode, ca_enabled, ca_orig = _read_engine_creds_row(conn, _CA_ENGINE_ID, safe_uid)
            ca_new = _build_canonical_codeassist(ca_orig, ca_kv, auth_data)
            ca_changed = bool(ca_new) and (not ca_exists or ca_new != ca_orig or ca_mode != _CA_AUTH_MODE)

            writes_done = False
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
                stats["credentials_canonicalized"] += 1
                if not dry_run:
                    conn.execute(
                        "INSERT OR REPLACE INTO engine_credentials "
                        "(engine_id, auth_mode, credentials_enc, enabled, updated_at) VALUES (?, ?, ?, ?, ?)",
                        (eid, target_mode, enc, enabled, now_ts),
                    )
                    writes_done = True

            if writes_done and not dry_run:
                conn.commit()

            ca_rt_verified = bool(str(ca_new.get("refresh_token") or "").strip())
            purge_keys = _legacy_keys_to_purge(auth_data, ai_new, ca_new)
            if purge_keys:
                stats["legacy_auth_data_purged"] += len(purge_keys)
                if not dry_run:
                    placeholders = ",".join("?" for _ in purge_keys)
                    conn.execute(f"DELETE FROM auth_data WHERE key IN ({placeholders})", purge_keys)
                    conn.commit()

        if "oauth_refresh_token" in ca_kv and ca_rt_verified:
            stats["kv_refresh_tokens_purged"] += 1
            if not dry_run:
                with closing(_open_sqlite(ca_db_path, dry_run=False)) as kv_conn:
                    kv_conn.execute("DELETE FROM engine_kv WHERE key = 'oauth_refresh_token'")
                    kv_conn.commit()

    return stats
