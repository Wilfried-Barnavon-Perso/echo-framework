# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Audit Ledger (HMAC-SHA256 Append-Only, Seals & JSONL Export)
author: Wilfried BARNAVON
version: 6.54.1.1
description: Journal d'audit immuable chaîné HMAC-SHA256 avec scellement et export streaming JSONL.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.54.1.1: Création du ledger SSOT echo_audit.py (audit_events, audit_seals, HMAC-SHA256, export JSONL).

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

from echo_constants import ECHO_BASE_DATA_DIR
from echo_crypto import derive_audit_hmac_key
from echo_db_schema import open_db
from echo_telemetry import get_current_trace_context

logger = logging.getLogger("echo.audit")

GENESIS_HASH = "0" * 64
AUDIT_MAX_META_BYTES = 2048
AUDIT_FORBIDDEN_META_KEYS = frozenset({
    "password", "passwd", "secret", "token", "access_token", "refresh_token",
    "api_key", "authorization", "cookie", "prompt", "prompts", "content",
    "messages", "args", "body", "payload", "credentials", "private_key",
})
_FORBIDDEN_SUBSTRINGS = ("secret", "password", "passwd", "token", "api_key", "private_key")
_INIT_PATHS: set[str] = set()
_INIT_LOCK = threading.Lock()
_WARNED_UNSIGNED = False
_EVENT_COLUMNS = (
    "seq", "ts", "event_type", "service", "actor_id", "trace_id", "chat_id",
    "sub_sid", "resource", "action", "outcome", "meta_json", "prev_hash", "entry_hash",
)
_SCHEMA_STMTS = (
    "CREATE TABLE IF NOT EXISTS audit_events ("
    "seq INTEGER PRIMARY KEY, ts REAL NOT NULL, event_type TEXT NOT NULL, service TEXT NOT NULL, "
    "actor_id TEXT NOT NULL DEFAULT '', trace_id TEXT NOT NULL DEFAULT '', "
    "chat_id TEXT NOT NULL DEFAULT '', sub_sid TEXT NOT NULL DEFAULT '', "
    "resource TEXT NOT NULL DEFAULT '', action TEXT NOT NULL DEFAULT '', "
    "outcome TEXT NOT NULL DEFAULT 'ok', meta_json TEXT NOT NULL DEFAULT '{}', "
    "prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS audit_seals ("
    "seal_id INTEGER PRIMARY KEY AUTOINCREMENT, sealed_at REAL NOT NULL, "
    "first_seq INTEGER NOT NULL, last_seq INTEGER NOT NULL, event_count INTEGER NOT NULL, "
    "first_hash TEXT NOT NULL, last_hash TEXT NOT NULL, seal_hmac TEXT NOT NULL, reason TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(ts)",
    "CREATE INDEX IF NOT EXISTS idx_audit_type_ts ON audit_events(event_type, ts)",
    "CREATE INDEX IF NOT EXISTS idx_audit_actor_ts ON audit_events(actor_id, ts)",
)


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _is_forbidden_key(key: Any) -> bool:
    low = str(key).lower()
    return low in AUDIT_FORBIDDEN_META_KEYS or any(sub in low for sub in _FORBIDDEN_SUBSTRINGS)


def _strip_forbidden(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_forbidden(v) for k, v in value.items() if not _is_forbidden_key(k)}
    if isinstance(value, list):
        return [_strip_forbidden(item) for item in value]
    return value


def _sanitize_meta(meta: Optional[Dict[str, Any]]) -> str:
    if not meta:
        return "{}"
    sanitized = _canonical_json(_strip_forbidden(meta))
    return '{"_truncated":true}' if len(sanitized.encode("utf-8")) > AUDIT_MAX_META_BYTES else sanitized


def _format_ts(ts: float) -> str:
    # Formatage fixe identique à l'écriture et à la vérification (zéro dérive float SQLite REAL).
    return f"{float(ts):.6f}"


def _get_hmac_key() -> bytes:
    global _WARNED_UNSIGNED
    key = derive_audit_hmac_key()
    if not key and not _WARNED_UNSIGNED:
        _WARNED_UNSIGNED = True
        logger.warning("ECHO_AUDIT_HMAC_KEY absente: journal d'audit en mode non signé (SHA-256 seul).")
    return key


def _digest_payload(key: bytes, msg: bytes) -> str:
    return hmac.new(key, msg, hashlib.sha256).hexdigest() if key else f"unsigned:{hashlib.sha256(msg).hexdigest()}"


def _compute_entry_hash(key: bytes, seq: int, ts: float, prev_hash: str, fields: Dict[str, Any]) -> str:
    return _digest_payload(key, f"{seq}|{_format_ts(ts)}|{prev_hash}|{_canonical_json(fields)}".encode("utf-8"))


def _compute_seal_hmac(key: bytes, seal_fields: Dict[str, Any]) -> str:
    return _digest_payload(key, _canonical_json(seal_fields).encode("utf-8"))


def _file_size(path: str) -> int:
    return os.path.getsize(path) if os.path.exists(path) else 0


def get_audit_db_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or ECHO_BASE_DATA_DIR, "audit.db")


def ensure_audit_db(db_path: Optional[str] = None) -> str:
    """Initialise de façon idempotente audit.db, ses tables et ses index."""
    abs_path = os.path.abspath(db_path or get_audit_db_path())
    if abs_path in _INIT_PATHS and os.path.exists(abs_path):
        return abs_path
    with _INIT_LOCK:
        if abs_path in _INIT_PATHS and os.path.exists(abs_path):
            return abs_path
        parent = os.path.dirname(abs_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with contextlib.closing(open_db(abs_path, create=True, require_version=False)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
            for stmt in _SCHEMA_STMTS:
                conn.execute(stmt)
            conn.commit()
        _INIT_PATHS.add(abs_path)
    return abs_path


def record_audit_event(
    *, event_type: str, service: str, actor_id: str = "", resource: str = "",
    action: str = "", outcome: str = "ok", meta: Optional[Dict[str, Any]] = None,
    chat_id: str = "", sub_sid: str = "", trace_id: str = "",
    ts: Optional[float] = None, db_path: Optional[str] = None, emit_stdout: bool = True,
) -> Dict[str, Any]:
    """Ajoute un événement immuable chaîné HMAC-SHA256 dans audit_events."""
    path = ensure_audit_db(db_path)
    ctx = get_current_trace_context()
    eff_trace = str(trace_id or ctx.get("trace_id", ""))
    eff_chat = str(chat_id or ctx.get("chat_id", ""))
    eff_sub = str(sub_sid or ctx.get("sub_sid", ""))
    ts_val = float(time.time() if ts is None else ts)
    meta_json = _sanitize_meta(meta)
    key = _get_hmac_key()
    hmac_mode = "hmac-sha256" if key else "unsigned"
    fields = {
        "event_type": str(event_type), "service": str(service), "actor_id": str(actor_id or ""),
        "trace_id": eff_trace, "chat_id": eff_chat, "sub_sid": eff_sub,
        "resource": str(resource or ""), "action": str(action or ""),
        "outcome": str(outcome or "ok"), "meta_json": meta_json,
    }
    with contextlib.closing(open_db(path, create=True, require_version=False, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            last_ev = conn.execute("SELECT seq, entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            last_seal = conn.execute("SELECT last_seq, last_hash FROM audit_seals ORDER BY seal_id DESC LIMIT 1").fetchone()
            prev_hash = last_ev[1] if last_ev else (last_seal[1] if last_seal else GENESIS_HASH)
            next_seq = max(last_ev[0] if last_ev else 0, last_seal[0] if last_seal else 0) + 1
            entry_hash = _compute_entry_hash(key, next_seq, ts_val, prev_hash, fields)
            conn.execute(
                "INSERT INTO audit_events (seq, ts, event_type, service, actor_id, trace_id, "
                "chat_id, sub_sid, resource, action, outcome, meta_json, prev_hash, entry_hash) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (next_seq, ts_val, fields["event_type"], fields["service"], fields["actor_id"],
                 eff_trace, eff_chat, eff_sub, fields["resource"], fields["action"],
                 fields["outcome"], meta_json, prev_hash, entry_hash),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    if emit_stdout:
        try:
            logger.info("audit_event", extra={
                "echo_channel": "audit", "trace_id": eff_trace, "chat_id": eff_chat, "sub_sid": eff_sub,
                "echo_fields": {
                    "seq": next_seq, "event_type": fields["event_type"], "service": fields["service"],
                    "actor_id": fields["actor_id"], "resource": fields["resource"],
                    "action": fields["action"], "outcome": fields["outcome"], "entry_hash": entry_hash,
                },
            })
        except Exception:
            pass
    return {"seq": next_seq, "ts": ts_val, **fields, "prev_hash": prev_hash, "entry_hash": entry_hash, "hmac_mode": hmac_mode}


def verify_audit_chain(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Vérifie intégralement les sceaux et le chaînage séquentiel d'audit.db."""
    path = ensure_audit_db(db_path)
    key = _get_hmac_key()
    hmac_mode = "hmac-sha256" if key else "unsigned"
    errors: List[str] = []
    with contextlib.closing(open_db(path, readonly=True, require_version=False)) as conn:
        seals = conn.execute(
            "SELECT seal_id, sealed_at, first_seq, last_seq, event_count, first_hash, last_hash, seal_hmac, reason "
            "FROM audit_seals ORDER BY seal_id ASC"
        ).fetchall()
        prev_seal_last_seq, last_seal_last_hash = 0, GENESIS_HASH
        for seal_id, sealed_at, s_first, s_last, s_count, f_hash, l_hash, s_hmac, reason in seals:
            if s_first <= prev_seal_last_seq or s_last < s_first:
                errors.append(f"seal:{seal_id}:sequence_break")
            if s_count != (s_last - s_first + 1):
                errors.append(f"seal:{seal_id}:count_mismatch")
            expected = _compute_seal_hmac(key, {
                "sealed_at": _format_ts(sealed_at), "first_seq": s_first, "last_seq": s_last,
                "event_count": s_count, "first_hash": f_hash, "last_hash": l_hash, "reason": reason,
            })
            if not hmac.compare_digest(str(s_hmac), expected):
                errors.append(f"seal:{seal_id}:hmac_mismatch")
            prev_seal_last_seq, last_seal_last_hash = s_last, l_hash
        expected_prev = last_seal_last_hash if seals else GENESIS_HASH
        prev_seq = prev_seal_last_seq if seals else 0
        ev_count, first_seq, last_seq = 0, None, None
        for row in conn.execute(f"SELECT {', '.join(_EVENT_COLUMNS)} FROM audit_events ORDER BY seq ASC"):
            seq, ts_val, prev_h, entry_h = row[0], row[1], row[12], row[13]
            if first_seq is None:
                first_seq = seq
            last_seq, ev_count = seq, ev_count + 1
            if seq != prev_seq + 1:
                errors.append(f"event:{seq}:seq_gap(expected={prev_seq + 1})")
            if not hmac.compare_digest(str(prev_h), str(expected_prev)):
                errors.append(f"event:{seq}:prev_hash_mismatch")
            expected_h = _compute_entry_hash(key, seq, ts_val, prev_h, dict(zip(_EVENT_COLUMNS[2:12], row[2:12])))
            if not hmac.compare_digest(str(entry_h), expected_h):
                errors.append(f"event:{seq}:entry_hash_mismatch")
            prev_seq, expected_prev = seq, entry_h
    return {
        "valid": not errors, "hmac_mode": hmac_mode, "seals_checked": len(seals),
        "events_checked": ev_count, "first_seq": first_seq, "last_seq": last_seq, "errors": errors,
    }


def seal_and_prune_audit(
    *, retention_days: int = 30, max_bytes: int = 250 * 1024 * 1024,
    reason: str = "ttl_prune", db_path: Optional[str] = None, now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Scelle et purge un préfixe contigu d'audit_events selon TTL puis quota disque."""
    path = ensure_audit_db(db_path)
    now = float(time.time() if now_ts is None else now_ts)
    cutoff = now - (max(0, int(retention_days)) * 86400.0)
    key = _get_hmac_key()
    eff_reason = str(reason or "ttl_prune")
    seal_id = first_seq = last_seq = None
    pruned_count = 0
    with contextlib.closing(open_db(path, create=True, require_version=False, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT seq, ts, entry_hash FROM audit_events "
                "WHERE seq < COALESCE((SELECT MIN(seq) FROM audit_events WHERE ts >= ?), 9223372036854775807) "
                "ORDER BY seq ASC", (cutoff,),
            ).fetchall()
            if not rows and _file_size(path) > max_bytes:
                total = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
                if total > 0:
                    eff_reason = "quota_prune"
                    batch = max(1, min(500, (total + 3) // 4))
                    rows = conn.execute("SELECT seq, ts, entry_hash FROM audit_events ORDER BY seq ASC LIMIT ?", (batch,)).fetchall()
            if rows:
                first_seq, last_seq, pruned_count = rows[0][0], rows[-1][0], len(rows)
                first_hash, last_hash = rows[0][2], rows[-1][2]
                seal_hmac = _compute_seal_hmac(key, {
                    "sealed_at": _format_ts(now), "first_seq": first_seq, "last_seq": last_seq,
                    "event_count": pruned_count, "first_hash": first_hash, "last_hash": last_hash, "reason": eff_reason,
                })
                cur = conn.execute(
                    "INSERT INTO audit_seals (sealed_at, first_seq, last_seq, event_count, "
                    "first_hash, last_hash, seal_hmac, reason) VALUES (?,?,?,?,?,?,?,?)",
                    (now, first_seq, last_seq, pruned_count, first_hash, last_hash, seal_hmac, eff_reason),
                )
                seal_id = int(cur.lastrowid) if cur.lastrowid is not None else None
                conn.execute("DELETE FROM audit_events WHERE seq >= ? AND seq <= ?", (first_seq, last_seq))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if pruned_count > 0:
            conn.execute("PRAGMA incremental_vacuum")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if _file_size(path) > max_bytes:
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return {
        "sealed": pruned_count > 0, "seal_id": seal_id, "pruned_count": pruned_count,
        "first_seq": first_seq, "last_seq": last_seq, "reason": eff_reason, "size_bytes": _file_size(path),
    }


def iter_audit_jsonl_export(
    *, start_ts: Optional[float] = None, end_ts: Optional[float] = None,
    event_type: Optional[str] = None, db_path: Optional[str] = None,
) -> Iterator[str]:
    """Streame audit_events en JSONL canonique terminé par un manifeste signé."""
    path = ensure_audit_db(db_path)
    key = _get_hmac_key()
    clauses: List[str] = []
    params: List[Any] = []
    if start_ts is not None:
        clauses.append("ts >= ?")
        params.append(float(start_ts))
    if end_ts is not None:
        clauses.append("ts <= ?")
        params.append(float(end_ts))
    if event_type:
        clauses.append("event_type = ?")
        params.append(str(event_type))
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    hasher, count, first_seq, last_seq = hashlib.sha256(), 0, None, None
    with contextlib.closing(open_db(path, readonly=True, require_version=False)) as conn:
        for row in conn.execute(f"SELECT {', '.join(_EVENT_COLUMNS)} FROM audit_events {where_sql} ORDER BY seq ASC", tuple(params)):
            row_dict = dict(zip(_EVENT_COLUMNS, row))
            if first_seq is None:
                first_seq = row_dict["seq"]
            last_seq, count = row_dict["seq"], count + 1
            line = _canonical_json(row_dict) + "\n"
            hasher.update(line.encode("utf-8"))
            yield line
    manifest = {
        "_type": "audit_export_manifest", "exported_at": _format_ts(time.time()),
        "count": count, "first_seq": first_seq, "last_seq": last_seq,
        "sha256_digest": hasher.hexdigest(), "hmac_mode": "hmac-sha256" if key else "unsigned",
    }
    manifest["manifest_hmac"] = _digest_payload(key, _canonical_json(manifest).encode("utf-8"))
    yield _canonical_json(manifest) + "\n"
