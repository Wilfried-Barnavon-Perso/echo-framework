# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engine DB
author: Wilfried BARNAVON
version: 6.52.11.1
description: Stockage SQLite isolé par moteur (KV utilisateur, usage_ledger, continuité de session).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.52.11.1: Ajout unlock_endpoint_url() (Auto-Heal verrous miroirs).
# 6.52.4.1: Delegation open_db (RO sans WAL/FK), standardisation orjson et batch get_kv_many/set_kv_many/get_turn_continuity_map.
# 6.51.3.2: Store SQLite v4 EngineDbStore par utilisateur et session avec mode No-Op.

import orjson
import os
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from typing import Any, Iterable, Iterator, Optional

from echo_constants import ECHO_USERS_ROOT
from echo_paths import sanitize_echo_id

from .specs import EngineSpec, PricingSpec, UsageReport

VALID_ENGINE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
_IGNORED_CHAT_IDS = frozenset({"_new", "stateless_bypass"})
_ENDPOINT_LOCK_PREFIX = "endpoint_lock:"

_VERIFIED_ENGINE_DBS: set[str] = set()
_VERIFY_LOCK = threading.Lock()

_USER_SCHEMA_SQL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS engine_kv ("
    "key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL, updated_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS usage_ledger ("
    "tech_model_id TEXT PRIMARY KEY NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0, "
    "cached_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0, "
    "estimated_cost_usd REAL NOT NULL DEFAULT 0.0, requests_count INTEGER NOT NULL DEFAULT 0, "
    "updated_at REAL NOT NULL)",
)

_SESSION_SCHEMA_SQL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS turn_continuity ("
    "message_id TEXT PRIMARY KEY NOT NULL, state_json TEXT NOT NULL, updated_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS call_continuity ("
    "call_id TEXT PRIMARY KEY NOT NULL, message_id TEXT NOT NULL, "
    "state_json TEXT NOT NULL, updated_at REAL NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_call_cont_msg ON call_continuity(message_id)",
    "CREATE TABLE IF NOT EXISTS thread_continuity ("
    "sub_sid TEXT NOT NULL, step_index INTEGER NOT NULL, "
    "state_json TEXT NOT NULL, updated_at REAL NOT NULL, "
    "PRIMARY KEY (sub_sid, step_index))",
)


def validate_engine_id(engine_id: str) -> str:
    """Valide strictement le format de engine_id avant toute construction de chemin."""
    val = str(engine_id or "")
    if not VALID_ENGINE_ID_RE.fullmatch(val):
        raise ValueError(f"engine_id invalide : {val!r}")
    return val


def get_user_engine_db_path(user_id: str, engine_id: str, users_root: Optional[str] = None) -> str:
    """Retourne le chemin SQLite utilisateur users/{uid}/engine-{engine_id}.db."""
    safe_engine = validate_engine_id(engine_id)
    safe_uid = sanitize_echo_id(user_id)
    root = users_root if users_root is not None else ECHO_USERS_ROOT
    return os.path.join(root, safe_uid, f"engine-{safe_engine}.db")


def get_session_engine_db_path(
    user_id: str,
    chat_id: Optional[str],
    engine_id: str,
    users_root: Optional[str] = None,
) -> Optional[str]:
    """Retourne le chemin SQLite session ou None si la session est transitoire/sans état."""
    safe_engine = validate_engine_id(engine_id)
    raw_chat = str(chat_id or "").strip()
    if not raw_chat or raw_chat in _IGNORED_CHAT_IDS:
        return None
    safe_uid = sanitize_echo_id(user_id)
    safe_cid = sanitize_echo_id(raw_chat)
    root = users_root if users_root is not None else ECHO_USERS_ROOT
    return os.path.join(root, safe_uid, "chats", safe_cid, f"engine-{safe_engine}.db")


def _escape_like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class EngineDbStore:
    """Façade SQLite WAL isolée par moteur respectant uses_user_db / uses_session_db."""

    def __init__(self, spec: EngineSpec, users_root: Optional[str] = None) -> None:
        self.spec = spec
        self.engine_id = validate_engine_id(spec.engine_id)
        self._users_root = users_root

    def _open_conn(self, path: str, *, readonly: bool = False, create: bool = False) -> sqlite3.Connection:
        from echo_db_schema import open_db

        return open_db(
            path,
            readonly=readonly,
            create=create,
            require_version=False,
            timeout=10.0,
            isolation_level=None,
        )

    def _ensure_schema(self, path: str, kind: str) -> None:
        with _VERIFY_LOCK:
            if path in _VERIFIED_ENGINE_DBS and os.path.exists(path):
                return
            os.makedirs(os.path.dirname(path), exist_ok=True)
            stmts = _USER_SCHEMA_SQL if kind == "user" else _SESSION_SCHEMA_SQL
            with closing(self._open_conn(path, readonly=False, create=True)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in stmts:
                        conn.execute(stmt)
                    conn.execute("PRAGMA user_version = 4")
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            _VERIFIED_ENGINE_DBS.add(path)

    @contextmanager
    def _write_tx(self, path: str, kind: str) -> Iterator[sqlite3.Connection]:
        self._ensure_schema(path, kind)
        with closing(self._open_conn(path, readonly=False, create=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    @contextmanager
    def _read_conn(self, path: str) -> Iterator[Optional[sqlite3.Connection]]:
        if not os.path.exists(path):
            yield None
            return
        from echo_db_schema import EchoDbMissingError

        try:
            with closing(self._open_conn(path, readonly=True, create=False)) as conn:
                yield conn
        except EchoDbMissingError:
            yield None

    def _user_path(self, user_id: str) -> Optional[str]:
        if not self.spec.uses_user_db:
            return None
        return get_user_engine_db_path(user_id, self.engine_id, self._users_root)

    def _session_path(self, user_id: str, chat_id: Optional[str]) -> Optional[str]:
        if not self.spec.uses_session_db:
            return None
        return get_session_engine_db_path(user_id, chat_id, self.engine_id, self._users_root)

    # --- Méthodes DB Utilisateur ---

    def get_kv(self, user_id: str, key: str, default: Optional[str] = None) -> Optional[str]:
        path = self._user_path(user_id)
        if path is None:
            return default
        with self._read_conn(path) as conn:
            if conn is None:
                return default
            row = conn.execute("SELECT value FROM engine_kv WHERE key = ?", (key,)).fetchone()
            return row[0] if row is not None else default

    def get_kv_many(self, user_id: str, keys: Iterable[str]) -> dict[str, str]:
        """Lit plusieurs entrées KV en une seule connexion lecture seule, par tranches de 500 clés."""
        deduped = list(dict.fromkeys(k for k in keys if k))
        path = self._user_path(user_id)
        if path is None or not deduped:
            return {}
        result: dict[str, str] = {}
        with self._read_conn(path) as conn:
            if conn is None:
                return {}
            for i in range(0, len(deduped), 500):
                chunk = deduped[i:i + 500]
                ph = ",".join("?" for _ in chunk)
                rows = conn.execute(f"SELECT key, value FROM engine_kv WHERE key IN ({ph})", chunk).fetchall()
                for row in rows:
                    result[row[0]] = row[1]
        return result

    def set_kv(self, user_id: str, key: str, value: str) -> None:
        path = self._user_path(user_id)
        if path is None:
            return
        now = time.time()
        with self._write_tx(path, "user") as conn:
            conn.execute(
                """
                INSERT INTO engine_kv (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), now),
            )

    def set_kv_many(self, user_id: str, items: dict[str, Any]) -> None:
        """Écrit plusieurs entrées KV dans une unique transaction SQLite."""
        path = self._user_path(user_id)
        if path is None or not items:
            return
        now = time.time()
        rows = [(k, str(v), now) for k, v in items.items()]
        with self._write_tx(path, "user") as conn:
            conn.executemany(
                """
                INSERT INTO engine_kv (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                rows,
            )

    def delete_kv(self, user_id: str, key: str) -> None:
        path = self._user_path(user_id)
        if path is None or not os.path.exists(path):
            return
        with self._write_tx(path, "user") as conn:
            conn.execute("DELETE FROM engine_kv WHERE key = ?", (key,))

    def delete_kv_prefix(self, user_id: str, prefix: str) -> int:
        path = self._user_path(user_id)
        if path is None or not os.path.exists(path):
            return 0
        pattern = _escape_like_prefix(prefix)
        with self._write_tx(path, "user") as conn:
            cur = conn.execute("DELETE FROM engine_kv WHERE key LIKE ? ESCAPE '\\'", (pattern,))
            return cur.rowcount

    def lock_endpoint_url(self, user_id: str, url_idx: int, lock_min: int) -> None:
        """Verrouille temporairement un index d'URL miroir dans engine_kv."""
        until = time.time() + max(0, int(lock_min)) * 60.0
        self.set_kv(user_id, f"{_ENDPOINT_LOCK_PREFIX}{int(url_idx)}", str(until))

    def unlock_endpoint_url(self, user_id: str, url_idx: int) -> None:
        """Supprime proactivement le verrou d'un miroir sur succès HTTP (Auto-Heal)."""
        self.delete_kv(user_id, f"{_ENDPOINT_LOCK_PREFIX}{int(url_idx)}")

    def pick_unlocked_endpoint_url(
        self,
        user_id: str,
        total_urls: int,
        excluded: Optional[set[int]] = None,
    ) -> int:
        """Choisit le premier miroir non exclu et non verrouillé, sinon le verrou le plus proche d'expirer."""
        candidates = [i for i in range(max(0, int(total_urls))) if not excluded or i not in excluded]
        if not candidates:
            return -1

        path = self._user_path(user_id)
        if path is None:
            return candidates[0]

        locks: dict[int, float] = {}
        with self._read_conn(path) as conn:
            if conn is None:
                return candidates[0]
            pattern = _escape_like_prefix(_ENDPOINT_LOCK_PREFIX)
            rows = conn.execute(
                "SELECT key, value FROM engine_kv WHERE key LIKE ? ESCAPE '\\'",
                (pattern,),
            ).fetchall()
            for key, value in rows:
                suffix = str(key)[len(_ENDPOINT_LOCK_PREFIX):]
                try:
                    locks[int(suffix)] = float(value)
                except (TypeError, ValueError):
                    continue

        now = time.time()
        for idx in candidates:
            if locks.get(idx, 0.0) <= now:
                return idx
        return min(candidates, key=lambda idx: locks.get(idx, 0.0))

    def record_usage(
        self,
        user_id: str,
        tech_model_id: str,
        usage: UsageReport,
        pricing: Optional[PricingSpec] = None,
    ) -> None:
        """Cumule la consommation (input_tokens = entrée non cachée, output_tokens = texte + raisonnement)."""
        path = self._user_path(user_id)
        if path is None:
            return
        now = time.time()
        uncached_in = max(0, int(usage.uncached_input))
        cached_in = max(0, int(usage.cached_input))
        out_tok = max(0, int(usage.output_text)) + max(0, int(usage.output_reasoning))
        cost = pricing.estimate_cost_usd(usage) if pricing is not None else 0.0

        with self._write_tx(path, "user") as conn:
            conn.execute(
                """
                INSERT INTO usage_ledger (
                    tech_model_id, input_tokens, cached_tokens, output_tokens,
                    estimated_cost_usd, requests_count, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(tech_model_id) DO UPDATE SET
                    input_tokens = input_tokens + excluded.input_tokens,
                    cached_tokens = cached_tokens + excluded.cached_tokens,
                    output_tokens = output_tokens + excluded.output_tokens,
                    estimated_cost_usd = estimated_cost_usd + excluded.estimated_cost_usd,
                    requests_count = requests_count + 1,
                    updated_at = excluded.updated_at
                """,
                (tech_model_id, uncached_in, cached_in, out_tok, cost, now),
            )

    def get_usage_summary(self, user_id: str) -> dict[str, dict[str, Any]]:
        path = self._user_path(user_id)
        if path is None:
            return {}
        with self._read_conn(path) as conn:
            if conn is None:
                return {}
            rows = conn.execute(
                """
                SELECT tech_model_id, input_tokens, cached_tokens, output_tokens,
                       estimated_cost_usd, requests_count, updated_at
                FROM usage_ledger
                """
            ).fetchall()
            return {
                row[0]: {
                    "input_tokens": row[1],
                    "cached_tokens": row[2],
                    "output_tokens": row[3],
                    "estimated_cost_usd": row[4],
                    "requests_count": row[5],
                    "updated_at": row[6],
                }
                for row in rows
            }

    # --- Méthodes DB Session ---

    def save_turn_continuity(
        self, user_id: str, chat_id: Optional[str], message_id: str, state: dict[str, Any]
    ) -> None:
        self._exec_session_write(
            user_id,
            chat_id,
            "INSERT INTO turn_continuity (message_id, state_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(message_id) DO UPDATE SET state_json = excluded.state_json, updated_at = excluded.updated_at",
            (message_id, orjson.dumps(state).decode("utf-8"), time.time()),
        )

    def get_turn_continuity(
        self, user_id: str, chat_id: Optional[str], message_id: str
    ) -> Optional[dict[str, Any]]:
        return self._fetch_session_state(
            user_id, chat_id, "SELECT state_json FROM turn_continuity WHERE message_id = ?", (message_id,)
        )

    def get_turn_continuity_map(
        self,
        user_id: str,
        chat_id: Optional[str],
        message_ids: Iterable[str],
    ) -> dict[str, dict[str, Any]]:
        """Charge les états de continuité de plusieurs messages en une seule connexion RO."""
        deduped = list(dict.fromkeys(s for m in message_ids if m is not None and (s := str(m))))
        path = self._session_path(user_id, chat_id)
        if path is None or not deduped:
            return {}
        result: dict[str, dict[str, Any]] = {}
        with self._read_conn(path) as conn:
            if conn is None:
                return {}
            for i in range(0, len(deduped), 500):
                chunk = deduped[i:i + 500]
                ph = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT message_id, state_json FROM turn_continuity WHERE message_id IN ({ph})",
                    chunk,
                ).fetchall()
                for mid, state_json in rows:
                    result[str(mid)] = orjson.loads(state_json)
        return result

    def save_call_continuity(
        self, user_id: str, chat_id: Optional[str], call_id: str, message_id: str, state: dict[str, Any]
    ) -> None:
        self._exec_session_write(
            user_id,
            chat_id,
            "INSERT INTO call_continuity (call_id, message_id, state_json, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(call_id) DO UPDATE SET message_id = excluded.message_id, "
            "state_json = excluded.state_json, updated_at = excluded.updated_at",
            (call_id, message_id, orjson.dumps(state).decode("utf-8"), time.time()),
        )

    def get_call_continuity(
        self, user_id: str, chat_id: Optional[str], call_id: str
    ) -> Optional[dict[str, Any]]:
        return self._fetch_session_state(
            user_id, chat_id, "SELECT state_json FROM call_continuity WHERE call_id = ?", (call_id,)
        )

    def save_thread_continuity(
        self, user_id: str, chat_id: Optional[str], sub_sid: str, step_index: int, state: dict[str, Any]
    ) -> None:
        self._exec_session_write(
            user_id,
            chat_id,
            "INSERT INTO thread_continuity (sub_sid, step_index, state_json, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(sub_sid, step_index) DO UPDATE SET "
            "state_json = excluded.state_json, updated_at = excluded.updated_at",
            (sub_sid, int(step_index), orjson.dumps(state).decode("utf-8"), time.time()),
        )

    def _exec_session_write(self, user_id: str, chat_id: Optional[str], sql: str, params: tuple[Any, ...]) -> None:
        path = self._session_path(user_id, chat_id)
        if path is None:
            return
        with self._write_tx(path, "session") as conn:
            conn.execute(sql, params)

    def _fetch_session_state(
        self, user_id: str, chat_id: Optional[str], sql: str, params: tuple[Any, ...]
    ) -> Optional[dict[str, Any]]:
        path = self._session_path(user_id, chat_id)
        if path is None:
            return None
        with self._read_conn(path) as conn:
            if conn is None:
                return None
            row = conn.execute(sql, params).fetchone()
            return orjson.loads(row[0]) if row is not None else None

    def get_thread_continuity_map(
        self,
        user_id: str,
        chat_id: Optional[str],
        sub_sid: str,
    ) -> dict[int, dict[str, Any]]:
        path = self._session_path(user_id, chat_id)
        if path is None:
            return {}
        with self._read_conn(path) as conn:
            if conn is None:
                return {}
            rows = conn.execute(
                "SELECT step_index, state_json FROM thread_continuity WHERE sub_sid = ? ORDER BY step_index ASC",
                (sub_sid,),
            ).fetchall()
            return {int(step_idx): orjson.loads(state_json) for step_idx, state_json in rows}

    def delete_thread_continuity(
        self,
        user_id: str,
        chat_id: Optional[str],
        sub_sid: str,
        step_index: Optional[int] = None,
    ) -> int:
        """Supprime une étape ou tout le fil de continuité d'un sous-agent."""
        path = self._session_path(user_id, chat_id)
        if path is None or not os.path.exists(path):
            return 0
        with self._write_tx(path, "session") as conn:
            if step_index is not None:
                cur = conn.execute(
                    "DELETE FROM thread_continuity WHERE sub_sid = ? AND step_index = ?",
                    (sub_sid, int(step_index)),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM thread_continuity WHERE sub_sid = ?",
                    (sub_sid,),
                )
            return cur.rowcount

    def purge_dead_continuity(
        self,
        user_id: str,
        chat_id: Optional[str],
        dead_message_ids: Iterable[str] = (),
        dead_call_ids: Iterable[str] = (),
    ) -> int:
        """Supprime les entrées de continuité rattachées aux messages ou appels élagués."""
        path = self._session_path(user_id, chat_id)
        msg_ids = tuple(dead_message_ids)
        call_ids = tuple(dead_call_ids)
        if path is None or (not msg_ids and not call_ids) or not os.path.exists(path):
            return 0

        deleted = 0
        with self._write_tx(path, "session") as conn:
            if msg_ids:
                ph = ",".join("?" for _ in msg_ids)
                deleted += conn.execute(f"DELETE FROM turn_continuity WHERE message_id IN ({ph})", msg_ids).rowcount
                deleted += conn.execute(f"DELETE FROM call_continuity WHERE message_id IN ({ph})", msg_ids).rowcount
            if call_ids:
                ph = ",".join("?" for _ in call_ids)
                deleted += conn.execute(f"DELETE FROM call_continuity WHERE call_id IN ({ph})", call_ids).rowcount
        return deleted
