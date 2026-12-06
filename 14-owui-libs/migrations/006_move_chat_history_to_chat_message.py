# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Migration 006 - Migration chat.chat['history'] vers chat_message (OWUI #34689)
author: Wilfried BARNAVON
version: 6.35.5.2
description: Portage sqlite3 de la migration Open WebUI 5e7a2c9d4b13 (#34689, #34988, #34995, #35012) :
             migre l'historique du blob JSON chat.chat vers la table chat_message avec colonne
             différentielle data et expose rollback_to_chat_blob.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.35.5.2: Migration déclarative SQLite déplaçant chat.chat['history']/['messages'] vers chat_message (SSoT avec data JSON, #34689/#34988/#34995/#35012) + rollback CLI.

import argparse
import json
import logging
import math
import os
import sqlite3
import time
from typing import Any, Iterator, Optional

logger = logging.getLogger("echo.migrations.006")

BATCH_SIZE = 100

DB_TO_JSON_KEY_MAP: dict[str, str] = {
    "parent_id": "parentId",
    "model_id": "model",
    "status_history": "statusHistory",
    "context_summary": "contextSummary",
    "created_at": "timestamp",
}

_JSON_COLUMNS = (
    "content",
    "output",
    "files",
    "sources",
    "embeds",
    "meta",
    "status_history",
    "error",
    "usage",
    "data",
)


def _resolve_db_path(data_dir: Optional[str] = None) -> str:
    """Résout le chemin vers webui.db selon ECHO_DATA_DIR / DATA_DIR."""
    base_dir = data_dir or os.environ.get("ECHO_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/backend/data"
    return os.path.join(base_dir, "webui.db")


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    """Indique si une table existe dans la base SQLite ouverte."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _get_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Retourne l'ensemble des noms de colonnes d'une table SQLite."""
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _strip_chat_prefix(value: Optional[str], chat_id: str) -> Optional[str]:
    """Retire le préfixe '<chat_id>-' d'un identifiant de message si présent."""
    if value is None:
        return None
    prefix = f"{chat_id}-"
    if value.startswith(prefix):
        return value[len(prefix):]
    return value


def _parse_json_value(value: Any) -> Any:
    """Désérialise défensivement une colonne JSON stockée en SQLite."""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return value
    return value


def _serialize_json_value(value: Any) -> Optional[str]:
    """Sérialise une valeur Python en chaîne JSON pour SQLite (None -> NULL)."""
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def _chat_blob(raw_chat: Any, stats: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Retourne le blob chat sous forme de dict (gère dict, str JSON simple/double-encodée, bytes)."""
    for _ in range(2):
        if isinstance(raw_chat, (bytes, bytearray)):
            raw_chat = raw_chat.decode("utf-8", errors="replace")
        if isinstance(raw_chat, str):
            if not raw_chat.strip():
                return {}
            try:
                raw_chat = json.loads(raw_chat)
            except (ValueError, TypeError):
                if stats is not None:
                    stats["corrupted_chats"] = int(stats.get("corrupted_chats", 0)) + 1
                return {}
        if isinstance(raw_chat, dict):
            return raw_chat
    if raw_chat is not None and stats is not None:
        stats["corrupted_chats"] = int(stats.get("corrupted_chats", 0)) + 1
    return {}


def _blob_has_history(chat: dict[str, Any]) -> bool:
    """Indique si le blob chat contient encore une clé legacy 'history' ou 'messages'."""
    return "history" in chat or "messages" in chat


def _recorded_timestamp(value: Any) -> Optional[int]:
    """Normalise un timestamp (secondes ou millisecondes) vers un entier en secondes."""
    try:
        num = float(value)
        if num > 10_000_000_000:
            num /= 1000.0
        if math.isfinite(num) and 1577836800 <= num <= time.time() + 86400:
            return int(num)
        return None
    except (ValueError, TypeError, OverflowError):
        return None


def _history_messages(chat: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extrait la carte {id: message} depuis chat['history'] ou la liste legacy chat['messages'] (#34995)."""
    history = chat.get("history") if isinstance(chat.get("history"), dict) else {}
    messages = history.get("messages") if isinstance(history.get("messages"), dict) else None
    if messages is None and isinstance(chat.get("messages"), list):
        messages = {}
        parent_id: Optional[str] = None
        for index, message in enumerate(chat["messages"]):
            if isinstance(message, dict):
                message_id = str(message.get("id") or index)
                messages[message_id] = {**message, "parentId": message.get("parentId") or parent_id}
                parent_id = message_id
    return {
        str(message_id): message
        for message_id, message in (messages or {}).items()
        if isinstance(message, dict)
    }


def _message_columns(message: dict[str, Any]) -> dict[str, Any]:
    """Extrait les colonnes natives de chat_message depuis un dict message (hors output/usage)."""

    def _as_text(*keys: str) -> Optional[str]:
        value = next((message[key] for key in keys if message.get(key)), None)
        return value if isinstance(value, str) else None

    return {
        "role": _as_text("role") or "",
        "parent_id": _as_text("parent_id", "parentId"),
        "content": message.get("content"),
        "model_id": _as_text("model_id", "model"),
        "files": message.get("files"),
        "sources": message.get("sources"),
        "embeds": message.get("embeds"),
        "meta": message.get("meta"),
        "done": message["done"] if isinstance(message.get("done"), bool) else None,
        "status_history": message.get("status_history") or message.get("statusHistory"),
        "error": message.get("error"),
        "context_summary": _as_text("context_summary", "contextSummary"),
    }


def _column_message(row: dict[str, Any]) -> dict[str, Any]:
    """Reconstruit le message tel qu'il serait relu depuis les colonnes seules, avant fusion de `data`."""
    chat_id = str(row["chat_id"])
    msg_id = _strip_chat_prefix(str(row["id"]), chat_id) or str(row["id"])
    message: dict[str, Any] = {"id": msg_id}
    for column, value in row.items():
        if column not in ("id", "chat_id", "updated_at", "data") and value is not None:
            message[DB_TO_JSON_KEY_MAP.get(column, column)] = value
    if message.get("role") == "":
        del message["role"]
    message.setdefault("content", "")
    return message


def _with_data(row: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    """Calcule la colonne JSON différentielle `data` contenant les écarts par rapport aux colonnes."""
    from_columns = _column_message(row)
    data = {
        key: value
        for key, value in message.items()
        if key not in ("id", "user_id", "output")
        and (key not in from_columns or from_columns[key] != value)
    }
    return {**row, "data": data}


def _row_to_base_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Convertit une ligne sqlite3 de chat_message en dict Python avec colonnes JSON décodées."""
    base = dict(row)
    for col in _JSON_COLUMNS:
        if col in base:
            base[col] = _parse_json_value(base[col])
    if "done" in base and base["done"] is not None:
        base["done"] = bool(base["done"])
    return base


def _drop_saved_list_entries(
    chat_id: str,
    messages: dict[str, dict[str, Any]],
    existing: dict[str, dict[str, Any]],
) -> None:
    """Dédoublonne une liste plate sans `id` dont la ligne existe déjà et ré-adresse parentId (#35012)."""
    unclaimed = [
        row
        for row in existing.values()
        if (_strip_chat_prefix(str(row["id"]), chat_id) or str(row["id"])) not in messages
    ]
    for message_id, message in list(messages.items()):
        if "id" in message or f"{chat_id}-{message_id}" in existing:
            continue
        saved = next(
            (
                row
                for row in unclaimed
                if row.get("role") == message.get("role") and row.get("content") == message.get("content")
            ),
            None,
        )
        if saved is not None:
            unclaimed.remove(saved)
            del messages[message_id]
            saved_short_id = _strip_chat_prefix(str(saved["id"]), chat_id) or str(saved["id"])
            for child in messages.values():
                if child.get("parentId") == message_id:
                    child["parentId"] = saved_short_id


def _message_row(
    chat_id: str,
    owner_id: str,
    message_id: str,
    message: dict[str, Any],
    existing_row: Optional[dict[str, Any]],
    now_ts: int,
) -> dict[str, Any]:
    """Construit le dict complet d'une ligne chat_message (incluant `data` différentiel)."""
    row_id = f"{chat_id}-{message_id}"
    created_at = _recorded_timestamp(message.get("timestamp"))
    author = message.get("user") if isinstance(message.get("user"), dict) else {}
    author_id = message.get("user_id") or author.get("id")

    if existing_row is not None:
        resolved_user_id = author_id if isinstance(author_id, str) else existing_row.get("user_id")
        preserved_output = (
            existing_row.get("output")
            if existing_row.get("output") is not None
            else message.get("output")
        )
        preserved_usage = existing_row.get("usage")
        resolved_created_at = created_at or int(existing_row.get("created_at") or 0)
        row: dict[str, Any] = {
            "id": row_id,
            "chat_id": chat_id,
            "user_id": resolved_user_id,
            "output": preserved_output,
            "usage": preserved_usage,
            "created_at": resolved_created_at,
            "updated_at": now_ts,
            **_message_columns(message),
        }
    else:
        row = {
            "id": row_id,
            "chat_id": chat_id,
            "user_id": author_id if isinstance(author_id, str) else owner_id,
            "output": message.get("output"),
            "usage": None,
            "created_at": created_at or 0,
            "updated_at": now_ts,
            **_message_columns(message),
        }
    return _with_data(row, message)


def _iter_chat_batches(
    conn: sqlite3.Connection,
    has_curr_msg_col: bool,
) -> Iterator[list[tuple[str, Any, Any, Optional[str]]]]:
    """Itère sur les chats par lots ordonnés par id."""
    curr_expr = "current_message_id" if has_curr_msg_col else "NULL"
    sql = (
        f"SELECT id, user_id, chat, {curr_expr} "
        "FROM chat WHERE id > ? ORDER BY id LIMIT ?"
    )
    last_id = ""
    while True:
        rows = conn.execute(sql, (last_id, BATCH_SIZE)).fetchall()
        if not rows:
            return
        batch = [(str(r[0]), r[1], r[2], r[3]) for r in rows]
        yield batch
        last_id = batch[-1][0]


def _delete_ids_chunked(conn: sqlite3.Connection, ids: set[str]) -> None:
    """Supprime des lignes de chat_message par paquets bornés."""
    id_list = sorted(ids)
    for idx in range(0, len(id_list), 500):
        chunk = id_list[idx:idx + 500]
        placeholders = ", ".join("?" for _ in chunk)
        conn.execute(f"DELETE FROM chat_message WHERE id IN ({placeholders})", chunk)


def _upsert_message_rows(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    """Insère ou met à jour des lignes chat_message via ON CONFLICT(id) DO UPDATE."""
    if not rows:
        return
    sql = (
        "INSERT INTO chat_message ("
        "id, chat_id, user_id, role, parent_id, content, output, model_id, "
        "files, sources, embeds, meta, done, status_history, error, usage, "
        "context_summary, data, created_at, updated_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "user_id = excluded.user_id, "
        "role = excluded.role, "
        "parent_id = excluded.parent_id, "
        "content = excluded.content, "
        "output = COALESCE(chat_message.output, excluded.output), "
        "model_id = excluded.model_id, "
        "files = excluded.files, "
        "sources = excluded.sources, "
        "embeds = excluded.embeds, "
        "meta = excluded.meta, "
        "done = excluded.done, "
        "status_history = excluded.status_history, "
        "error = excluded.error, "
        "usage = COALESCE(chat_message.usage, excluded.usage), "
        "context_summary = excluded.context_summary, "
        "data = excluded.data, "
        "created_at = excluded.created_at, "
        "updated_at = excluded.updated_at"
    )
    params = [
        (
            r["id"],
            r["chat_id"],
            r["user_id"],
            r["role"],
            r["parent_id"],
            _serialize_json_value(r["content"]),
            _serialize_json_value(r["output"]),
            r["model_id"],
            _serialize_json_value(r["files"]),
            _serialize_json_value(r["sources"]),
            _serialize_json_value(r["embeds"]),
            _serialize_json_value(r["meta"]),
            1 if r["done"] is True else (0 if r["done"] is False else None),
            _serialize_json_value(r["status_history"]),
            _serialize_json_value(r["error"]),
            _serialize_json_value(r["usage"]),
            r["context_summary"],
            _serialize_json_value(r["data"]),
            r["created_at"],
            r["updated_at"],
        )
        for r in rows
    ]
    conn.executemany(sql, params)


def _move_chat_history(
    conn: sqlite3.Connection,
    chat_id: str,
    owner_id: str,
    chat: dict[str, Any],
    current_message_id: Optional[str],
    has_curr_msg_col: bool,
    dry_run: bool,
    stats: dict[str, Any],
) -> None:
    """Migre les messages d'un blob chat.chat vers chat_message puis nettoie le blob."""
    messages = _history_messages(chat)
    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        existing_rows = conn.execute(
            "SELECT id, user_id, role, content, output, usage, created_at "
            "FROM chat_message WHERE chat_id = ?",
            (chat_id,),
        ).fetchall()
    finally:
        conn.row_factory = prev_factory

    existing = {str(r["id"]): _row_to_base_dict(r) for r in existing_rows}

    history = chat.get("history") if isinstance(chat.get("history"), dict) else {}
    if isinstance(history.get("messages"), dict):
        expected_ids = {f"{chat_id}-{mid}" for mid in history["messages"]}
        deleted_ids = set(existing.keys()) - expected_ids
        if deleted_ids:
            stats["messages_deleted"] += len(deleted_ids)
            if not dry_run:
                _delete_ids_chunked(conn, deleted_ids)
    else:
        _drop_saved_list_entries(chat_id, messages, existing)

    now_ts = int(time.time())
    upserts = [
        _message_row(
            chat_id=chat_id,
            owner_id=owner_id,
            message_id=message_id,
            message=message,
            existing_row=existing.get(f"{chat_id}-{message_id}"),
            now_ts=now_ts,
        )
        for message_id, message in messages.items()
    ]
    stats["messages_upserted"] += len(upserts)
    stats["chats_migrated"] += 1

    if dry_run:
        return

    _upsert_message_rows(conn, upserts)
    clean_blob = {k: v for k, v in chat.items() if k not in ("history", "messages")}
    history_curr = history.get("currentId") if isinstance(history.get("currentId"), str) else None
    if has_curr_msg_col:
        conn.execute(
            "UPDATE chat SET chat = ?, current_message_id = COALESCE(current_message_id, ?) WHERE id = ?",
            (_serialize_json_value(clean_blob), history_curr, chat_id),
        )
    else:
        conn.execute(
            "UPDATE chat SET chat = ? WHERE id = ?",
            (_serialize_json_value(clean_blob), chat_id),
        )


def _rows_to_messages(rows: list[sqlite3.Row]) -> dict[str, dict[str, Any]]:
    """Reconstruit le dict history.messages depuis les lignes chat_message."""
    messages: dict[str, dict[str, Any]] = {}
    for raw_row in rows:
        base = _row_to_base_dict(raw_row)
        data_dict = base.get("data") if isinstance(base.get("data"), dict) else {}
        message = {**_column_message(base), **data_dict}
        messages[str(message["id"])] = message

    child_ids_by_parent: dict[str, list[str]] = {}
    for message_id, message in messages.items():
        if isinstance(message.get("parentId"), str):
            child_ids_by_parent.setdefault(message["parentId"], []).append(message_id)

    for message_id, message in messages.items():
        saved_ids = message.get("childrenIds") if isinstance(message.get("childrenIds"), list) else []
        valid_saved = [
            child_id
            for child_id in saved_ids
            if isinstance(child_id, str)
            and messages.get(child_id, {}).get("parentId", message_id) == message_id
        ]
        message["childrenIds"] = list(dict.fromkeys([*valid_saved, *child_ids_by_parent.get(message_id, [])]))
    return messages


def _empty_skipped_stats(dry_run: bool) -> dict[str, Any]:
    """Retourne le rapport neutre lorsque webui.db ou les tables requises sont absentes."""
    return {
        "dry_run": bool(dry_run),
        "skipped": True,
        "reason": "tables_missing",
        "chats_scanned": 0,
        "chats_migrated": 0,
        "messages_upserted": 0,
        "messages_deleted": 0,
    }


def run(dry_run: bool = True) -> dict[str, Any]:
    """Point d'entrée de la migration 006 (idempotent, supporte dry_run)."""
    db_path = _resolve_db_path()
    if not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        return _empty_skipped_stats(dry_run)

    if dry_run:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(db_path, timeout=30.0)

    try:
        if not dry_run:
            conn.execute("PRAGMA busy_timeout = 30000")

        if not _table_exists(conn, "chat") or not _table_exists(conn, "chat_message"):
            return _empty_skipped_stats(dry_run)

        chat_cols = _get_table_columns(conn, "chat")
        has_curr_msg_col = "current_message_id" in chat_cols
        msg_cols = _get_table_columns(conn, "chat_message")

        if not dry_run and "data" not in msg_cols:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ALTER TABLE chat_message ADD COLUMN data JSON")
            conn.commit()

        stats: dict[str, Any] = {
            "dry_run": bool(dry_run),
            "skipped": False,
            "chats_scanned": 0,
            "chats_migrated": 0,
            "messages_upserted": 0,
            "messages_deleted": 0,
            "corrupted_chats": 0,
        }

        for batch in _iter_chat_batches(conn, has_curr_msg_col):
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")
            try:
                for chat_id, owner_id, raw_chat, curr_msg_id in batch:
                    stats["chats_scanned"] += 1
                    chat_dict = _chat_blob(raw_chat, stats=stats)
                    if _blob_has_history(chat_dict):
                        _move_chat_history(
                            conn=conn,
                            chat_id=chat_id,
                            owner_id=str(owner_id or ""),
                            chat=chat_dict,
                            current_message_id=curr_msg_id,
                            has_curr_msg_col=has_curr_msg_col,
                            dry_run=dry_run,
                            stats=stats,
                        )
                if not dry_run:
                    conn.commit()
            except Exception:
                if not dry_run:
                    conn.rollback()
                raise

            logger.info(
                "Migration 006 progression : %s chats scannés (%s migrés)",
                stats["chats_scanned"],
                stats["chats_migrated"],
            )

        return stats
    finally:
        conn.close()


def rollback_to_chat_blob(data_dir: Optional[str] = None) -> dict[str, Any]:
    """Reconstruit chat.chat['history'] depuis chat_message par lots de 100 et normalise done."""
    db_path = _resolve_db_path(data_dir=data_dir)
    if not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        return {"skipped": True, "reason": "tables_missing", "chats_scanned": 0, "chats_restored": 0, "messages_restored": 0}

    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        if not _table_exists(conn, "chat") or not _table_exists(conn, "chat_message"):
            return {"skipped": True, "reason": "tables_missing", "chats_scanned": 0, "chats_restored": 0, "messages_restored": 0}

        chat_cols = _get_table_columns(conn, "chat")
        has_curr_msg_col = "current_message_id" in chat_cols
        stats: dict[str, Any] = {
            "skipped": False,
            "chats_scanned": 0,
            "chats_restored": 0,
            "messages_restored": 0,
            "corrupted_chats": 0,
        }

        for batch in _iter_chat_batches(conn, has_curr_msg_col):
            conn.execute("BEGIN IMMEDIATE")
            try:
                for chat_id, _owner_id, raw_chat, curr_msg_id in batch:
                    stats["chats_scanned"] += 1
                    chat_dict = _chat_blob(raw_chat, stats=stats)
                    if _blob_has_history(chat_dict):
                        continue

                    prev_factory = conn.row_factory
                    conn.row_factory = sqlite3.Row
                    try:
                        msg_rows = conn.execute(
                            "SELECT * FROM chat_message WHERE chat_id = ? ORDER BY created_at, id",
                            (chat_id,),
                        ).fetchall()
                    finally:
                        conn.row_factory = prev_factory

                    restored_messages = _rows_to_messages(msg_rows)
                    restored_blob = {
                        **chat_dict,
                        "history": {
                            "messages": restored_messages,
                            "currentId": curr_msg_id,
                        },
                    }
                    conn.execute(
                        "UPDATE chat SET chat = ? WHERE id = ?",
                        (_serialize_json_value(restored_blob), chat_id),
                    )
                    stats["chats_restored"] += 1
                    stats["messages_restored"] += len(restored_messages)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("UPDATE chat_message SET done = 1 WHERE done IS NULL")
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        return stats
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Migration 006 - chat.chat['history'] -> chat_message")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Simulation en lecture seule (défaut)")
    mode.add_argument("--apply", action="store_true", help="Applique la migration sur webui.db")
    mode.add_argument("--rollback", action="store_true", help="Restaure chat.chat['history'] depuis chat_message")
    parser.add_argument("--data-dir", type=str, default=None, help="Répertoire contenant webui.db")
    args = parser.parse_args()

    if args.data_dir:
        os.environ["ECHO_DATA_DIR"] = args.data_dir

    if args.rollback:
        result = rollback_to_chat_blob(data_dir=args.data_dir)
    elif args.apply:
        result = run(dry_run=False)
    else:
        result = run(dry_run=True)

    print(json.dumps(result, indent=2, ensure_ascii=False))
