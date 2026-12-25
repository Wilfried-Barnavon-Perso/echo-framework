# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 010 - Clôture des sessions d'imagerie héritées (pre-Nano Banana 3)
author: Wilfried BARNAVON
version: 6.50.4.1
description: Clôt de façon idempotente toutes les sessions d'imagerie actives (`engine='image_gen'`
             ou `sub_sid` commençant par `dlg_img_`) dans les bases `session.db` afin d'éviter la
             reprise de threads sérialisés par l'ancien modèle `gemini-3.1-flash-image`.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.50.4.1: Création de la migration idempotente de clôture des sessions d'imagerie pré-Nano Banana 3.

import json
import os
import sqlite3
import time
from typing import Any

try:
    from echo_constants import (
        ECHO_SUBAGENT_PURGED_RETENTION_MINUTES,
        SUBAGENT_META_PREFIX,
    )
except ImportError:
    SUBAGENT_META_PREFIX = "subagent_meta:"
    ECHO_SUBAGENT_PURGED_RETENTION_MINUTES = 1440


def _discover_session_dbs(data_dir: str) -> list[str]:
    """Retourne la liste triée des fichiers `users/*/chats/*/session.db` existants."""
    users_dir = os.path.join(data_dir, "users")
    if not os.path.isdir(users_dir):
        return []

    found: list[str] = []
    for user_entry in sorted(os.listdir(users_dir)):
        chats_dir = os.path.join(users_dir, user_entry, "chats")
        if not os.path.isdir(chats_dir):
            continue
        for chat_entry in sorted(os.listdir(chats_dir)):
            db_path = os.path.join(chats_dir, chat_entry, "session.db")
            if os.path.isfile(db_path):
                found.append(db_path)
    return found


def _is_legacy_open_image_session(key: str, meta: Any) -> bool:
    """Indique si une entrée `subagent_meta:*` correspond à une session image non purgée."""
    if not isinstance(meta, dict):
        return False
    if meta.get("status") == "purged":
        return False
    sid = str(meta.get("sub_sid") or key[len(SUBAGENT_META_PREFIX):]).strip()
    return meta.get("engine") == "image_gen" or sid.startswith("dlg_img_")


def run(dry_run: bool = True) -> dict[str, Any]:
    """Clôt les sessions d'imagerie non purgées dans tous les `session.db`."""
    data_dir = os.environ.get("ECHO_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/backend/data"
    if not os.path.isdir(data_dir):
        raise RuntimeError(f"Répertoire DATA_DIR introuvable: {data_dir}")
    if not dry_run and not os.access(data_dir, os.W_OK):
        raise RuntimeError(f"Répertoire DATA_DIR non accessible en écriture: {data_dir}")

    dbs_scanned = 0
    dbs_skipped = 0
    sessions_found = 0
    sessions_closed = 0
    now = int(time.time())
    retention_sec = int(ECHO_SUBAGENT_PURGED_RETENTION_MINUTES) * 60
    like_pattern = f"{SUBAGENT_META_PREFIX}%"

    for db_path in _discover_session_dbs(data_dir):
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='echo_settings'"
                ).fetchall()
            }
            if "echo_settings" not in tables:
                dbs_skipped += 1
                continue

            rows = conn.execute(
                "SELECT key, value FROM echo_settings WHERE key LIKE ?",
                (like_pattern,),
            ).fetchall()
            dbs_scanned += 1

            updates: list[tuple[str, int, str]] = []
            for key, raw_val in rows:
                if not isinstance(key, str) or not isinstance(raw_val, str):
                    continue
                try:
                    meta = json.loads(raw_val)
                except (ValueError, TypeError):
                    continue
                if not _is_legacy_open_image_session(key, meta):
                    continue
                sessions_found += 1
                if not dry_run:
                    meta.update(
                        status="purged",
                        is_running=False,
                        is_addressable=False,
                        purged_at=now,
                        purge_expires_at=now + retention_sec,
                        checkpoint_reason="purged_model_migration",
                    )
                    updates.append((json.dumps(meta, ensure_ascii=False), now, key))

            if updates and not dry_run:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.executemany(
                        "UPDATE echo_settings SET value = ?, updated_at = ? WHERE key = ?",
                        updates,
                    )
                    conn.execute("COMMIT")
                    sessions_closed += len(updates)
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
        except (sqlite3.Error, OSError):
            dbs_skipped += 1
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    return {
        "dry_run": bool(dry_run),
        "dbs_scanned": dbs_scanned,
        "dbs_skipped": dbs_skipped,
        "sessions_found": sessions_found,
        "sessions_closed": sessions_closed,
    }
