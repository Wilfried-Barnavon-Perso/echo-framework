# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 005 - Migration des captures browserviews legacy PNG/JPG
author: Wilfried BARNAVON
version: 6.32.1.1
description: Déplace les captures/clips navigateur legacy (*_frame.png, *_frame.jpg, *_clip.mp4)
             de files/ vers browserviews/, résout les symlinks 001, normalise session.db en
             transient (conservation retained) et purge les résidus.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.32.1.1: Migration idempotente des captures/clips browserviews legacy PNG/JPG vers browserviews/
#           (statut transient par défaut, conservation retained) et nettoyage des résidus.

import json
import os
import shutil
import sqlite3
import time
from typing import Any

BROWSER_VIEWS_DIR_NAME = "browserviews"
LEGACY_SUFFIXES = ("_frame.png", "_frame.jpg", "_clip.mp4")


def _check_sqlite_integrity(db_path: str) -> None:
    """Vérifie l'intégrité rapide d'une base SQLite non vide."""
    if not os.path.isfile(db_path) or os.path.getsize(db_path) <= 0:
        return
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        row = conn.execute("PRAGMA quick_check(1)").fetchone()
        if not row or row[0] != "ok":
            raise RuntimeError(f"Intégrité SQLite invalide pour {db_path}: {row}")
    finally:
        conn.close()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    """Indique si une table existe dans la base SQLite ouverte."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _parse_metadata(raw: Any) -> dict[str, Any]:
    """Désérialise un champ metadata JSON en dictionnaire tolérant."""
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _has_remaining_symlink_reference(
    chats_dir: str,
    target_real: str,
    ignored_links: set[str],
) -> bool:
    """Vérifie si un autre lien symbolique pointe encore vers target_real."""
    if not os.path.isdir(chats_dir):
        return False
    for cid in os.listdir(chats_dir):
        chat_files_dir = os.path.join(chats_dir, cid, "files")
        if not os.path.isdir(chat_files_dir):
            continue
        for entry in os.listdir(chat_files_dir):
            entry_path = os.path.join(chat_files_dir, entry)
            if os.path.abspath(entry_path) in ignored_links:
                continue
            if os.path.islink(entry_path) and os.path.realpath(entry_path) == target_real:
                return True
    return False


def _migrate_chat_files(
    chat_path: str,
    user_files_root: str,
    user_files_candidates: set[str],
    resolved_symlinks: set[str],
    stats: dict[str, Any],
    dry_run: bool,
) -> None:
    """Passe 1 : déplace les captures/clips legacy de files/ vers browserviews/."""
    chat_files_dir = os.path.join(chat_path, "files")
    if not os.path.isdir(chat_files_dir):
        return
    chat_bv_dir = os.path.join(chat_path, BROWSER_VIEWS_DIR_NAME)

    for entry in sorted(os.listdir(chat_files_dir)):
        if not entry.endswith(LEGACY_SUFFIXES):
            continue
        src = os.path.join(chat_files_dir, entry)
        dst = os.path.join(chat_bv_dir, entry)

        if os.path.islink(src):
            if not os.path.exists(src):
                stats["dead_symlinks_removed"] += 1
                if not dry_run:
                    os.unlink(src)
            else:
                real_src = os.path.realpath(src)
                stats["symlinks_resolved"] += 1
                resolved_symlinks.add(os.path.abspath(src))
                if real_src.startswith(user_files_root + os.sep):
                    user_files_candidates.add(real_src)
                if not dry_run:
                    os.makedirs(chat_bv_dir, exist_ok=True)
                    if not os.path.exists(dst):
                        shutil.copy2(real_src, dst)
                    os.unlink(src)
        elif os.path.isfile(src):
            stats["files_moved"] += 1
            if not dry_run:
                os.makedirs(chat_bv_dir, exist_ok=True)
                if os.path.exists(dst):
                    os.unlink(src)
                else:
                    shutil.move(src, dst)


def _normalize_session_db(
    chat_path: str,
    stats: dict[str, Any],
    dry_run: bool,
) -> None:
    """Passe 2 : normalise session.db::echo_resources pour les captures browserviews PNG/JPG."""
    session_db = os.path.join(chat_path, "session.db")
    if not os.path.isfile(session_db) or os.path.getsize(session_db) <= 0:
        return

    _check_sqlite_integrity(session_db)
    conn = sqlite3.connect(session_db, timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        if not _table_exists(conn, "echo_resources"):
            return

        rows = conn.execute(
            "SELECT id, name, resource_type, status, mime, metadata, storage_path "
            "FROM echo_resources "
            "WHERE resource_type = 'browserview' "
            "OR name LIKE '%_frame.png' OR storage_path LIKE '%_frame.png' "
            "OR name LIKE '%_frame.jpg' OR storage_path LIKE '%_frame.jpg'"
        ).fetchall()

        now_ts = int(time.time())
        pending_updates: list[tuple[Any, ...]] = []
        for rid, name, resource_type, status, mime, raw_meta, storage_path in rows:
            fname = os.path.basename(name or storage_path or f"{rid}_frame.jpg")
            default_mime = "image/png" if fname.lower().endswith(".png") else "image/jpeg"
            new_mime = mime or default_mime
            new_type = "browserview"
            new_storage_path = f"{BROWSER_VIEWS_DIR_NAME}/{fname}"
            meta = _parse_metadata(raw_meta)
            is_retained = (status == "retained") or (meta.get("retained") is True)
            new_status = "retained" if is_retained else "transient"
            new_meta = dict(meta)
            new_meta["retained"] = bool(is_retained)
            new_meta.setdefault("kind", "browser_frame")

            if (resource_type, status, mime, storage_path, meta) != (
                new_type,
                new_status,
                new_mime,
                new_storage_path,
                new_meta,
            ):
                stats["session_rows_updated"] += 1
                pending_updates.append(
                    (
                        new_type,
                        new_status,
                        new_mime,
                        new_storage_path,
                        json.dumps(new_meta, ensure_ascii=False),
                        now_ts,
                        rid,
                    )
                )

        if pending_updates and not dry_run:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "UPDATE echo_resources "
                "SET resource_type = ?, status = ?, mime = ?, storage_path = ?, "
                "metadata = ?, updated_at = ? "
                "WHERE id = ?",
                pending_updates,
            )
            conn.commit()
    finally:
        conn.close()


def _cleanup_identity_db(
    identity_db_path: str,
    stats: dict[str, Any],
    dry_run: bool,
) -> None:
    """Passe 3b : purge les résidus _frame.png/_frame.jpg dans identity.db::echo_resources."""
    if not os.path.isfile(identity_db_path) or os.path.getsize(identity_db_path) <= 0:
        return

    conn = sqlite3.connect(identity_db_path, timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        if not _table_exists(conn, "echo_resources"):
            return
        rows = conn.execute(
            "SELECT id FROM echo_resources "
            "WHERE name LIKE '%_frame.png' OR storage_path LIKE '%_frame.png' "
            "OR name LIKE '%_frame.jpg' OR storage_path LIKE '%_frame.jpg'"
        ).fetchall()
        stats["identity_rows_cleaned"] += len(rows)
        if rows and not dry_run:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "DELETE FROM echo_resources WHERE id = ?",
                [(r[0],) for r in rows],
            )
            conn.commit()
    finally:
        conn.close()


def _cleanup_webui_db(
    webui_db_path: str,
    stats: dict[str, Any],
    dry_run: bool,
) -> None:
    """Passe 3c : purge les résidus _frame.png/_frame.jpg dans webui.db::file."""
    if not os.path.isfile(webui_db_path) or os.path.getsize(webui_db_path) <= 0:
        return

    conn = sqlite3.connect(webui_db_path, timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        if not _table_exists(conn, "file"):
            return
        cols = {row[1] for row in conn.execute("PRAGMA table_info(file)").fetchall()}
        where_clauses: list[str] = []
        if "filename" in cols:
            where_clauses.append("filename LIKE '%_frame.png'")
            where_clauses.append("filename LIKE '%_frame.jpg'")
        if "path" in cols:
            where_clauses.append("path LIKE '%_frame.png'")
            where_clauses.append("path LIKE '%_frame.jpg'")
        if not where_clauses:
            return

        rows = conn.execute(
            f"SELECT id FROM file WHERE {' OR '.join(where_clauses)}"
        ).fetchall()
        stats["webui_rows_cleaned"] += len(rows)
        if rows and not dry_run:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "DELETE FROM file WHERE id = ?",
                [(r[0],) for r in rows],
            )
            conn.commit()
    finally:
        conn.close()


def run(dry_run: bool = True) -> dict[str, Any]:
    """Point d'entrée de la migration 005 (idempotent, supporte dry_run)."""
    data_dir = os.environ.get("ECHO_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/backend/data"
    if not os.path.isdir(data_dir):
        raise RuntimeError(f"Répertoire DATA_DIR introuvable: {data_dir}")
    if not dry_run and not os.access(data_dir, os.W_OK):
        raise RuntimeError(f"Répertoire DATA_DIR non accessible en écriture: {data_dir}")

    stats: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "chats_scanned": 0,
        "files_moved": 0,
        "symlinks_resolved": 0,
        "dead_symlinks_removed": 0,
        "user_files_cleaned": 0,
        "session_rows_updated": 0,
        "identity_rows_cleaned": 0,
        "webui_rows_cleaned": 0,
    }

    webui_db_path = os.path.join(data_dir, "webui.db")
    _check_sqlite_integrity(webui_db_path)

    users_dir = os.path.join(data_dir, "users")
    if os.path.isdir(users_dir):
        for uid in sorted(os.listdir(users_dir)):
            user_path = os.path.join(users_dir, uid)
            if not os.path.isdir(user_path):
                continue

            identity_db_path = os.path.join(user_path, "identity.db")
            _check_sqlite_integrity(identity_db_path)

            user_files_root = os.path.realpath(os.path.join(user_path, "files"))
            user_files_candidates: set[str] = set()
            resolved_symlinks: set[str] = set()
            chats_dir = os.path.join(user_path, "chats")

            if os.path.isdir(chats_dir):
                for cid in sorted(os.listdir(chats_dir)):
                    chat_path = os.path.join(chats_dir, cid)
                    if not os.path.isdir(chat_path):
                        continue
                    stats["chats_scanned"] += 1
                    _migrate_chat_files(
                        chat_path,
                        user_files_root,
                        user_files_candidates,
                        resolved_symlinks,
                        stats,
                        dry_run,
                    )
                    _normalize_session_db(chat_path, stats, dry_run)

            # Passe 3a : collecte des fichiers legacy résiduels dans users/<uid>/files/
            if os.path.isdir(user_files_root):
                for entry in sorted(os.listdir(user_files_root)):
                    if not entry.endswith(LEGACY_SUFFIXES):
                        continue
                    fp = os.path.join(user_files_root, entry)
                    if os.path.isfile(fp) and not os.path.islink(fp):
                        user_files_candidates.add(os.path.realpath(fp))

            # Nettoyage des fichiers utilisateur sans symlink restant
            for real_target in sorted(user_files_candidates):
                if not _has_remaining_symlink_reference(chats_dir, real_target, resolved_symlinks):
                    stats["user_files_cleaned"] += 1
                    if not dry_run and os.path.isfile(real_target):
                        os.unlink(real_target)

            _cleanup_identity_db(identity_db_path, stats, dry_run)

    _cleanup_webui_db(webui_db_path, stats, dry_run)
    return stats
