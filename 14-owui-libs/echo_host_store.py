# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Host Store & Runtime Bridge
author: Wilfried BARNAVON
version: 7.0.0.1
description: Façade SQLite WAL souveraine (Apache 2.0) sur webui.db et registre DIP des callbacks runtime hôtes.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-01 — DDL souverain webui.db (ensure_webui_db_schema 29 tables, PRAGMAs WAL harmonisés + UDF like Unicode, migrations ALTER TABLE + backfill timer_at, 4 index ix_file_*, sans destruction des tables V6 héritées).
# 6.68.28.1: Durcissement _row_to_user (cas limites Pydantic v2) et support des expressions exactes entre guillemets "..." dans HostChats (search + snippets).
# 6.68.21.2: Tolérance aux valeurs vides/nulles/non-positives de automations.max_count et automations.min_interval dans create_automation/update_automation (_parse_positive_int).
# 6.68.21.1: Enrichissement souverain (Config, Users/Auths, AccessGrants, Tools/Functions/Models, PK chat_message, Chats ACL/atomique, DDL, Runtime).
# 6.68.20.2: Correction @staticmethod sur HostTags._ensure_tags_exist_conn et HostTags._delete_orphan_tags_for_user_conn (+ closing immédiat dans open_webui_db).

from __future__ import annotations

import asyncio
import copy
import datetime
import inspect
import json
import logging
import os
import re
import sqlite3
import sys
import time
import types
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from zoneinfo import ZoneInfo

try:
    from dateutil.rrule import (
        DAILY,
        HOURLY,
        MINUTELY,
        MONTHLY,
        SECONDLY,
        WEEKLY,
        YEARLY,
        rruleset,
        rrulestr,
    )

    _HAS_DATEUTIL = True
except ImportError:  # pragma: no cover
    DAILY = HOURLY = MINUTELY = MONTHLY = SECONDLY = WEEKLY = YEARLY = None
    rruleset = None
    rrulestr = None
    _HAS_DATEUTIL = False

try:
    import jwt as _jwt
except ImportError:  # pragma: no cover
    _jwt = None

log = logging.getLogger(__name__)

# =============================================================================
# Constantes & Résolution de webui.db
# =============================================================================

_DEFAULT_USERS_ROOT = "/app/backend/data/users"
_DEFAULT_DATA_DIR = "/app/backend/data"
_DEFAULT_WEBUI_DB_PATH = "/app/backend/data/webui.db"

TEMPORARY_CHAT_ID_PREFIX = "temporary:"
LEGACY_TEMPORARY_CHAT_ID_PREFIX = "local:"
CHANNEL_CHAT_ID_PREFIX = "channel:"
NON_SAVED_CHAT_ID_PREFIXES = (
    TEMPORARY_CHAT_ID_PREFIX,
    LEGACY_TEMPORARY_CHAT_ID_PREFIX,
    CHANNEL_CHAT_ID_PREFIX,
)

MAX_CALENDAR_RANGE_END_NS = 2**63 - 1
_CHAT_SEARCH_FILTER_PREFIXES = ("tag:", "folder:", "pinned:", "archived:", "shared:")
_PENDING_APPROVAL_STATUSES = frozenset(
    {"pending", "queued", "requires_approval", "requires_action", "awaiting_approval"}
)
_NS_PER_SECOND = 1_000_000_000
_SECOND_MS_CUTOFF = 10_000_000_000
_SECOND_NS_CUTOFF = 10_000_000_000_000_000


def _read_dynamic_attr(module_name: str, attr_name: str) -> Optional[str]:
    """Lit dynamiquement un attribut sur un module ECHO optionnel déjà chargé ou importable."""
    mod = sys.modules.get(module_name)
    if mod is None:
        try:
            mod = __import__(module_name, fromlist=[attr_name])
        except ImportError:
            return None
    val = getattr(mod, attr_name, None)
    if isinstance(val, (str, os.PathLike)):
        text = str(val).strip()
        return text or None
    return None


def resolve_webui_db_path() -> str:
    """Résout dynamiquement le chemin vers webui.db (compatible tests isolés & conteneur)."""
    env_db = (os.environ.get("ECHO_WEBUI_DB_PATH") or "").strip()
    if env_db:
        return env_db

    wm_db = _read_dynamic_attr("echo_window_manager", "_OWUI_DB_PATH")
    if wm_db and wm_db.replace("\\", "/") != _DEFAULT_WEBUI_DB_PATH:
        return wm_db

    env_dir = (os.environ.get("DATA_DIR") or os.environ.get("ECHO_DATA_DIR") or "").strip()
    if env_dir:
        return os.path.join(env_dir, "webui.db")

    users_root = (
        _read_dynamic_attr("echo_paths", "ECHO_USERS_ROOT")
        or _read_dynamic_attr("echo_constants", "ECHO_USERS_ROOT")
    )
    if users_root:
        norm_users_root = users_root.rstrip("/\\")
        if norm_users_root.replace("\\", "/") != _DEFAULT_USERS_ROOT:
            return os.path.join(os.path.dirname(norm_users_root), "webui.db")

    base_dir = _read_dynamic_attr("echo_constants", "ECHO_BASE_DATA_DIR")
    if base_dir:
        norm_base = base_dir.rstrip("/\\")
        candidate = os.path.join(norm_base, "webui.db")
        if norm_base.replace("\\", "/") != _DEFAULT_DATA_DIR or os.path.isfile(candidate):
            return candidate

    if users_root:
        candidate = os.path.join(os.path.dirname(users_root.rstrip("/\\")), "webui.db")
        if os.path.isfile(candidate):
            return candidate

    return _DEFAULT_WEBUI_DB_PATH


_DEFAULT_SQLITE_BUSY_TIMEOUT_MS = 30000
_DEFAULT_SQLITE_SYNCHRONOUS = "NORMAL"
_DEFAULT_SQLITE_TEMP_STORE = "MEMORY"
_DEFAULT_SQLITE_CACHE_SIZE = -65536
_DEFAULT_SQLITE_MMAP_SIZE = 268435456
_DEFAULT_SQLITE_JOURNAL_SIZE_LIMIT = 67108864
_VALID_SQLITE_SYNCHRONOUS = frozenset({"OFF", "NORMAL", "FULL", "EXTRA", "0", "1", "2", "3"})
_VALID_SQLITE_TEMP_STORE = frozenset({"DEFAULT", "FILE", "MEMORY", "0", "1", "2"})


def _resolve_sqlite_wal_enabled() -> bool:
    """Indique si le mode journal WAL est activé via DATABASE_ENABLE_SQLITE_WAL."""
    raw = os.environ.get("DATABASE_ENABLE_SQLITE_WAL")
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _resolve_sqlite_pragma_int(
    env_name: str,
    default: int,
    *,
    min_value: Optional[int] = None,
) -> Optional[int]:
    """Résout un PRAGMA entier (absent -> défaut, vide -> None, invalide -> défaut)."""
    raw = os.environ.get(env_name)
    if raw is None:
        return default
    stripped = raw.strip()
    if stripped == "":
        return None
    try:
        value = int(stripped)
    except ValueError:
        return default
    if min_value is not None and value < min_value:
        return default
    return value


def _resolve_sqlite_pragma_enum(
    env_name: str,
    default: str,
    allowed: frozenset[str],
) -> Optional[str]:
    """Résout un PRAGMA énuméré par liste blanche (absent -> défaut, vide -> None, invalide -> défaut)."""
    raw = os.environ.get(env_name)
    if raw is None:
        return default
    stripped = raw.strip()
    if stripped == "":
        return None
    candidate = stripped.upper()
    if candidate in allowed:
        return candidate
    return default


def _register_sqlite_unicode_like(conn: sqlite3.Connection) -> None:
    """Enregistre une UDF SQLite LIKE insensible à la casse Unicode avec garde anti-ReDoS."""
    compiled_patterns: dict[tuple[str, Optional[str]], Optional[re.Pattern[str]]] = {}

    def _compile_like(pattern_lower: str, escape_char: Optional[str]) -> Optional[re.Pattern[str]]:
        # Découpage autour de '%' pour utiliser des groupes atomiques non-backtrackants.
        segments: list[list[str]] = [[]]
        i = 0
        length = len(pattern_lower)
        while i < length:
            ch = pattern_lower[i]
            if escape_char is not None and ch == escape_char:
                i += 1
                if i >= length:
                    return None
                segments[-1].append(re.escape(pattern_lower[i]))
            elif ch == "%":
                if segments[-1] or len(segments) == 1:
                    segments.append([])
            elif ch == "_":
                segments[-1].append(".")
            else:
                segments[-1].append(re.escape(ch))
            i += 1

        if len(segments) == 1:
            regex_str = "".join(segments[0])
        else:
            head = "".join(segments[0])
            tail = "".join(segments[-1])
            parts = [head]
            for seg in segments[1:-1]:
                if seg:
                    parts.append(f"(?>.*?{''.join(seg)})")
            parts.append(f".*{tail}" if tail else ".*")
            regex_str = "".join(parts)
        return re.compile(regex_str, re.DOTALL)

    def _unicode_like(
        pattern: Optional[str],
        value: Optional[str],
        escape: Optional[str] = None,
    ) -> Optional[bool]:
        if pattern is None or value is None:
            return None
        escape_lower: Optional[str] = None
        if escape is not None:
            esc = str(escape).lower()
            if len(esc) != 1:
                raise sqlite3.OperationalError("ESCAPE expression must be a single character")
            escape_lower = esc
        key = (str(pattern).lower(), escape_lower)
        if key not in compiled_patterns:
            if len(compiled_patterns) >= 512:
                compiled_patterns.clear()
            compiled_patterns[key] = _compile_like(key[0], key[1])
        compiled = compiled_patterns[key]
        if compiled is None:
            return False
        return compiled.fullmatch(str(value).lower()) is not None

    conn.create_function("like", 2, _unicode_like, deterministic=True)
    conn.create_function("like", 3, _unicode_like, deterministic=True)


@contextmanager
def open_webui_db(
    *,
    readonly: bool = False,
    timeout: Optional[float] = None,
    db_path: Optional[str] = None,
) -> Iterator[sqlite3.Connection]:
    """Ouvre webui.db en SQLite WAL (lecture/écriture) ou URI read-only strict."""
    target_path = db_path or resolve_webui_db_path()
    busy_timeout_ms = _resolve_sqlite_pragma_int(
        "DATABASE_SQLITE_PRAGMA_BUSY_TIMEOUT",
        _DEFAULT_SQLITE_BUSY_TIMEOUT_MS,
        min_value=0,
    )
    effective_timeout = (
        float(timeout)
        if timeout is not None
        else max(5.0, float(busy_timeout_ms or 0) / 1000.0)
    )
    if readonly:
        if not os.path.isfile(target_path):
            raise FileNotFoundError(target_path)
        uri = f"file:{Path(target_path).resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=effective_timeout)
        with closing(conn):
            conn.row_factory = sqlite3.Row
            _register_sqlite_unicode_like(conn)
            if busy_timeout_ms is not None:
                conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
            yield conn
    else:
        os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
        conn = sqlite3.connect(target_path, timeout=effective_timeout)
        with closing(conn):
            conn.row_factory = sqlite3.Row
            _register_sqlite_unicode_like(conn)
            if busy_timeout_ms is not None:
                conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
            conn.execute(
                "PRAGMA journal_mode = WAL"
                if _resolve_sqlite_wal_enabled()
                else "PRAGMA journal_mode = DELETE"
            )
            synchronous = _resolve_sqlite_pragma_enum(
                "DATABASE_SQLITE_PRAGMA_SYNCHRONOUS",
                _DEFAULT_SQLITE_SYNCHRONOUS,
                _VALID_SQLITE_SYNCHRONOUS,
            )
            if synchronous is not None:
                conn.execute(f"PRAGMA synchronous = {synchronous}")
            conn.execute("PRAGMA foreign_keys = ON")
            temp_store = _resolve_sqlite_pragma_enum(
                "DATABASE_SQLITE_PRAGMA_TEMP_STORE",
                _DEFAULT_SQLITE_TEMP_STORE,
                _VALID_SQLITE_TEMP_STORE,
            )
            if temp_store is not None:
                conn.execute(f"PRAGMA temp_store = {temp_store}")
            cache_size = _resolve_sqlite_pragma_int(
                "DATABASE_SQLITE_PRAGMA_CACHE_SIZE",
                _DEFAULT_SQLITE_CACHE_SIZE,
            )
            if cache_size is not None:
                conn.execute(f"PRAGMA cache_size = {cache_size}")
            mmap_size = _resolve_sqlite_pragma_int(
                "DATABASE_SQLITE_PRAGMA_MMAP_SIZE",
                _DEFAULT_SQLITE_MMAP_SIZE,
                min_value=0,
            )
            if mmap_size is not None:
                conn.execute(f"PRAGMA mmap_size = {mmap_size}")
            journal_size_limit = _resolve_sqlite_pragma_int(
                "DATABASE_SQLITE_PRAGMA_JOURNAL_SIZE_LIMIT",
                _DEFAULT_SQLITE_JOURNAL_SIZE_LIMIT,
                min_value=0,
            )
            if journal_size_limit is not None:
                conn.execute(f"PRAGMA journal_size_limit = {journal_size_limit}")
            yield conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    if not _table_exists(conn, table_name):
        return set()
    return {str(r["name"]) for r in conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()}


# =============================================================================
# Modèle Record & Helpers JSON / Identifiants
# =============================================================================


def _to_plain(value: Any) -> Any:
    if isinstance(value, HostRecord):
        return {k: _to_plain(v) for k, v in vars(value).items()}
    if isinstance(value, dict):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_plain(item) for item in value]
    if isinstance(value, tuple):
        return [_to_plain(item) for item in value]
    return value


class HostRecord(types.SimpleNamespace):
    """Enregistrement léger compatible attributs, .get() et .model_dump() récursif."""

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        exclude = set(kwargs.get("exclude") or ())
        data = {k: _to_plain(v) for k, v in vars(self).items() if k not in exclude}
        if kwargs.get("exclude_none"):
            data = {k: v for k, v in data.items() if v is not None}
        return data

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def _json_loads(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return copy.deepcopy(default)
    if isinstance(raw, (dict, list, int, float, bool)):
        return copy.deepcopy(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return copy.deepcopy(default)
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return copy.deepcopy(default)
    return copy.deepcopy(default)


def _json_loads_content(raw: Any) -> Any:
    """Décode JSON pour chat_message.content en conservant une str brute non-JSON."""
    if raw is None:
        return ""
    if isinstance(raw, (dict, list)):
        return copy.deepcopy(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return raw
    return raw


def _json_dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def _to_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def _to_seconds(ts: Any, fallback: Optional[int] = None) -> int:
    if ts is None:
        return int(time.time()) if fallback is None else int(fallback)
    try:
        val = int(ts)
    except (TypeError, ValueError):
        return int(time.time()) if fallback is None else int(fallback)
    if val > _SECOND_NS_CUTOFF:
        return val // _NS_PER_SECOND
    if val > _SECOND_MS_CUTOFF:
        return val // 1000
    return val


def is_saved_chat_id(chat_id: Optional[str]) -> bool:
    if not isinstance(chat_id, str) or not chat_id:
        return False
    return not chat_id.startswith(NON_SAVED_CHAT_ID_PREFIXES)


def is_internal_chat(meta: Optional[dict[str, Any]]) -> bool:
    return bool(isinstance(meta, dict) and meta.get("internal") is True)


def is_channel_chat(meta: Optional[dict[str, Any]]) -> bool:
    return bool(isinstance(meta, dict) and meta.get("is_channel") is True)


# =============================================================================
# Registre DIP HostRuntime
# =============================================================================


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class _SioProxy:
    """Proxy léger exposant sio.emit() via HostRuntime sans importer open_webui.socket."""

    async def emit(
        self,
        event: str,
        data: Any,
        room: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        await HostRuntime.emit_socket_event(event, data, room=room, **kwargs)


sio_proxy = _SioProxy()


class HostRuntime:
    """Registre d'injection de dépendances (DIP) alimenté par l'hôte au bootstrap."""

    _app: Any = None
    _static_dir: Optional[str] = None
    _upload_dir: Optional[str] = None
    _callbacks: dict[str, Callable[..., Any]] = {}

    @classmethod
    def register(
        cls,
        *,
        app: Any = None,
        static_dir: Optional[str | os.PathLike] = None,
        upload_dir: Optional[str | os.PathLike] = None,
        **callbacks: Optional[Callable[..., Any]],
    ) -> None:
        if app is not None:
            cls._app = app
        if static_dir is not None:
            cls._static_dir = str(static_dir)
        if upload_dir is not None:
            cls._upload_dir = str(upload_dir)
        for name, cb in callbacks.items():
            if cb is None:
                cls._callbacks.pop(name, None)
            else:
                cls._callbacks[name] = cb

    @classmethod
    def reset(cls) -> None:
        cls._app = None
        cls._static_dir = None
        cls._upload_dir = None
        cls._callbacks.clear()

    @classmethod
    def get_app(cls) -> Any:
        return cls._app

    @classmethod
    def get_static_dir(cls) -> Optional[str]:
        return cls._static_dir

    @classmethod
    def get_upload_dir(cls) -> Optional[str]:
        return cls._upload_dir

    @classmethod
    def is_registered(cls) -> bool:
        return cls._app is not None

    @classmethod
    async def decode_and_validate_token(
        cls,
        token: str,
        redis: Any = None,
    ) -> Optional[str]:
        if not token:
            return None
        cb = cls._callbacks.get("decode_and_validate_token")
        if cb is not None:
            res = await _maybe_await(cb(token, redis=redis))
            return str(res) if res else None

        # Repli HS256 autonome (CLI / tests sans hôte enregistré)
        if _jwt is None:
            return None
        secret = os.environ.get("WEBUI_SECRET_KEY") or "t0p-s3cr3t"
        try:
            decoded = _jwt.decode(token, secret, algorithms=["HS256"])
        except Exception:
            return None
        uid = decoded.get("id") if isinstance(decoded, dict) else None
        if not uid:
            return None
        try:
            auth = await HostAuths.get_auth_by_id(str(uid))
        except FileNotFoundError:
            return str(uid)
        if auth is None or not auth.active:
            return None
        token_stamp = decoded.get("sst") or decoded.get("session_stamp")
        if auth.session_stamp and token_stamp and auth.session_stamp != token_stamp:
            return None
        return str(uid)

    @classmethod
    def create_token(
        cls,
        data: dict[str, Any],
        expires_delta: Optional[datetime.timedelta] = None,
    ) -> str:
        cb = cls._callbacks.get("create_token")
        if cb is not None:
            return str(cb(data, expires_delta=expires_delta))
        if _jwt is None:
            raise RuntimeError("PyJWT non disponible et callback create_token non enregistré.")
        payload = dict(data)
        if expires_delta is not None:
            payload["exp"] = datetime.datetime.now(datetime.timezone.utc) + expires_delta
        secret = os.environ.get("WEBUI_SECRET_KEY") or "t0p-s3cr3t"
        return _jwt.encode(payload, secret, algorithm="HS256")

    @classmethod
    async def emit_socket_event(
        cls,
        event: str,
        data: Any,
        room: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        cb = cls._callbacks.get("emit_socket_event")
        if cb is None:
            return
        await _maybe_await(cb(event, data, room=room, **kwargs))

    @classmethod
    async def has_active_tasks(cls, redis: Any, chat_id: str) -> bool:
        cb = cls._callbacks.get("has_active_tasks")
        if cb is None:
            return False
        return bool(await _maybe_await(cb(redis, chat_id)))

    @classmethod
    async def get_response_streams_by_chat_id(
        cls,
        redis: Any,
        chat_id: str,
    ) -> list[dict[str, Any]]:
        cb = cls._callbacks.get("get_response_streams_by_chat_id")
        if cb is None:
            return []
        res = await _maybe_await(cb(redis, chat_id))
        return list(res) if res else []

    @classmethod
    async def get_pending_socket_interaction_chat_ids(
        cls,
        chat_ids: list[str],
    ) -> set[str]:
        if not chat_ids:
            return set()
        cb = cls._callbacks.get("get_pending_socket_interaction_chat_ids")
        if cb is None:
            return set()
        res = await _maybe_await(cb(chat_ids))
        return set(res) if res else set()

    @classmethod
    async def get_all_models(
        cls,
        request: Any,
        user: Any = None,
    ) -> list[dict[str, Any]]:
        cb = cls._callbacks.get("get_all_models")
        if cb is not None:
            res = await _maybe_await(cb(request, user=user))
            return list(res) if res else []
        app = getattr(request, "app", None) or cls._app
        models = getattr(getattr(app, "state", None), "MODELS", None)
        if isinstance(models, dict):
            return list(models.values())
        return []

    @classmethod
    async def resolve_model_defaults(cls, app: Any, model_id: str) -> dict[str, Any]:
        cb = cls._callbacks.get("resolve_model_defaults")
        if cb is not None:
            res = await _maybe_await(cb(app, model_id))
            return dict(res) if isinstance(res, dict) else {}
        target_app = app or cls._app
        models = getattr(getattr(target_app, "state", None), "MODELS", None)
        if isinstance(models, dict):
            model = models.get(model_id) or {}
            info = model.get("info") if isinstance(model, dict) else {}
            meta = info.get("meta") if isinstance(info, dict) else {}
            return dict(meta) if isinstance(meta, dict) else {}
        return {}


def register_host_runtime(
    *,
    app: Any = None,
    static_dir: Optional[str | os.PathLike] = None,
    upload_dir: Optional[str | os.PathLike] = None,
    **callbacks: Optional[Callable[..., Any]],
) -> None:
    HostRuntime.register(app=app, static_dir=static_dir, upload_dir=upload_dir, **callbacks)


def resolve_static_dir() -> Path:
    """Résout le répertoire static hôte (env STATIC_DIR -> HostRuntime -> défaut conteneur)."""
    env_dir = (os.environ.get("STATIC_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    rt_dir = HostRuntime.get_static_dir()
    if rt_dir:
        return Path(rt_dir)
    return Path("/app/backend/open_webui/static")


def resolve_upload_dir() -> Path:
    """Résout le répertoire uploads hôte (env UPLOAD_DIR -> HostRuntime -> frère de webui.db)."""
    env_dir = (os.environ.get("UPLOAD_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    rt_dir = HostRuntime.get_upload_dir()
    if rt_dir:
        return Path(rt_dir)
    return Path(os.path.dirname(resolve_webui_db_path())) / "uploads"


def reset_host_runtime() -> None:
    HostRuntime.reset()


def get_host_runtime() -> type[HostRuntime]:
    return HostRuntime


# =============================================================================
# DAO 1 : HostConfig
# =============================================================================


class HostConfig:
    DEFAULTS: dict[str, Any] = {}

    @classmethod
    def _get_sync(cls, key: str, default: Any = None) -> Any:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "config"):
                    return cls.DEFAULTS.get(key, default)
                row = conn.execute(
                    "SELECT value FROM config WHERE key = ? LIMIT 1",
                    (key,),
                ).fetchone()
                if row is None:
                    return cls.DEFAULTS.get(key, default)
                raw = row["value"]
                if raw is None:
                    return cls.DEFAULTS.get(key, default)
                if isinstance(raw, str):
                    try:
                        return json.loads(raw)
                    except (json.JSONDecodeError, ValueError):
                        return raw
                return raw
        except FileNotFoundError:
            return cls.DEFAULTS.get(key, default)

    @classmethod
    async def get(cls, key: str, default: Any = None) -> Any:
        return await asyncio.to_thread(cls._get_sync, key, default)

    @classmethod
    def _upsert_sync(cls, updates: dict[str, Any]) -> dict[str, Any]:
        if not updates:
            return {}
        persistent_enabled = _to_bool(os.environ.get("ENABLE_PERSISTENT_CONFIG"), default=True)
        oauth_persistent_enabled = _to_bool(os.environ.get("ENABLE_OAUTH_PERSISTENT_CONFIG"), default=False)
        to_persist: dict[str, Any] = {}
        if persistent_enabled:
            for k, v in updates.items():
                if str(k).startswith("oauth.") and not oauth_persistent_enabled:
                    continue
                to_persist[str(k)] = v
        if to_persist:
            now = int(time.time())
            with open_webui_db(readonly=False) as conn:
                if _table_exists(conn, "config"):
                    cols = _table_columns(conn, "config")
                    has_updated = "updated_at" in cols
                    for k, v in to_persist.items():
                        raw_val = _json_dumps(v)
                        if has_updated:
                            cur = conn.execute(
                                "UPDATE config SET value = ?, updated_at = ? WHERE key = ?",
                                (raw_val, now, k),
                            )
                            if cur.rowcount == 0:
                                conn.execute(
                                    "INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                                    (k, raw_val, now),
                                )
                        else:
                            cur = conn.execute(
                                "UPDATE config SET value = ? WHERE key = ?",
                                (raw_val, k),
                            )
                            if cur.rowcount == 0:
                                conn.execute(
                                    "INSERT INTO config (key, value) VALUES (?, ?)",
                                    (k, raw_val),
                                )
                    conn.commit()
        return dict(updates)

    @classmethod
    async def upsert(cls, updates: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(cls._upsert_sync, updates)


# =============================================================================
# DAO 2 : HostUsers
# =============================================================================


def _row_to_user(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    raw_settings = _json_loads(row["settings"], {}) if "settings" in keys else {}
    if not isinstance(raw_settings, dict):
        raw_settings = {}
    ui_val = raw_settings.get("ui")
    other_settings = {k: v for k, v in raw_settings.items() if k != "ui"}
    settings_rec = HostRecord(
        ui=ui_val if isinstance(ui_val, dict) else {},
        **other_settings,
    )
    info_val = _json_loads(row["info"], None) if "info" in keys else None
    if not isinstance(info_val, dict):
        info_val = None
    vars_val = _json_loads(row["variables"], {}) if "variables" in keys else {}
    if not isinstance(vars_val, dict):
        vars_val = {}
    oauth_val = _json_loads(row["oauth"], None) if "oauth" in keys else None
    if not isinstance(oauth_val, dict):
        oauth_val = None
    scim_val = _json_loads(row["scim"], None) if "scim" in keys else None
    if not isinstance(scim_val, dict):
        scim_val = None
    dob_val = row["date_of_birth"] if "date_of_birth" in keys else None
    if isinstance(dob_val, str) and not dob_val.strip():
        dob_val = None
    uid = row["id"]
    raw_img = row["profile_image_url"] if "profile_image_url" in keys else None
    if not raw_img and uid:
        profile_image_url = f"/api/v1/users/{uid}/profile/image"
    else:
        profile_image_url = raw_img or "/user.png"
    return HostRecord(
        id=uid,
        email=str(row["email"] or "") if "email" in keys else "",
        username=row["username"] if "username" in keys else None,
        role=str(row["role"] or "user") if "role" in keys else "user",
        name=str(row["name"] or "") if "name" in keys else "",
        profile_image_url=profile_image_url,
        profile_banner_image_url=row["profile_banner_image_url"] if "profile_banner_image_url" in keys else None,
        bio=row["bio"] if "bio" in keys else None,
        gender=row["gender"] if "gender" in keys else None,
        date_of_birth=dob_val,
        timezone=row["timezone"] if "timezone" in keys else None,
        info=info_val,
        variables=vars_val,
        settings=settings_rec,
        oauth=oauth_val,
        scim=scim_val,
        last_active_at=int(row["last_active_at"] or 0) if "last_active_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
    )


class HostUsers:
    @staticmethod
    def _get_user_by_id_sync(user_id: str) -> Optional[HostRecord]:
        if not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return None
                row = conn.execute(
                    'SELECT * FROM "user" WHERE id = ? LIMIT 1',
                    (user_id,),
                ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_user_by_id(cls, user_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_user_by_id_sync, user_id)

    @staticmethod
    def _insert_new_user_sync(
        id: str,
        name: str,
        email: str,
        role: str = "user",
        profile_image_url: str = "/user.png",
    ) -> Optional[HostRecord]:
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "user")
            if not cols:
                return None
            values: dict[str, Any] = {
                "id": id,
                "name": name,
                "email": email,
                "role": role,
                "profile_image_url": profile_image_url,
                "last_active_at": now,
                "updated_at": now,
                "created_at": now,
            }
            filtered = {k: v for k, v in values.items() if k in cols}
            col_sql = ", ".join(f'"{k}"' for k in filtered)
            placeholders = ", ".join("?" for _ in filtered)
            conn.execute(
                f'INSERT INTO "user" ({col_sql}) VALUES ({placeholders})',
                tuple(filtered.values()),
            )
            conn.commit()
            row = conn.execute(
                'SELECT * FROM "user" WHERE id = ? LIMIT 1',
                (id,),
            ).fetchone()
            return _row_to_user(row) if row is not None else None

    @classmethod
    async def insert_new_user(
        cls,
        id: str,
        name: str,
        email: str,
        role: str = "user",
        profile_image_url: str = "/user.png",
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._insert_new_user_sync,
            id,
            name,
            email,
            role,
            profile_image_url,
        )

    @staticmethod
    def _delete_user_by_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "user"):
                return False
            exists_row = conn.execute(
                'SELECT 1 FROM "user" WHERE id = ? LIMIT 1',
                (user_id,),
            ).fetchone()
            if exists_row is None:
                return False

            chat_ids: list[str] = []
            if _table_exists(conn, "chat"):
                chat_ids = [
                    str(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM chat WHERE user_id = ?",
                        (user_id,),
                    ).fetchall()
                ]

            if _table_exists(conn, "group_member"):
                conn.execute("DELETE FROM group_member WHERE user_id = ?", (user_id,))

            if _table_exists(conn, "chat_message"):
                conn.execute("DELETE FROM chat_message WHERE user_id = ?", (user_id,))
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    conn.execute(f"DELETE FROM chat_message WHERE chat_id IN ({ph})", chunk)

            if _table_exists(conn, "chat_view_state"):
                conn.execute("DELETE FROM chat_view_state WHERE user_id = ?", (user_id,))
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    conn.execute(f"DELETE FROM chat_view_state WHERE chat_id IN ({ph})", chunk)

            if _table_exists(conn, "comment"):
                conn.execute("DELETE FROM comment WHERE user_id = ?", (user_id,))
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM comment WHERE resource_type = 'chat' AND resource_id IN ({ph})",
                        chunk,
                    )

            if _table_exists(conn, "notification"):
                conn.execute("DELETE FROM notification WHERE user_id = ?", (user_id,))

            if _table_exists(conn, "access_grant"):
                conn.execute(
                    "DELETE FROM access_grant WHERE principal_type = 'user' AND principal_id = ?",
                    (user_id,),
                )

            if _table_exists(conn, "chat"):
                conn.execute("DELETE FROM chat WHERE user_id = ?", (user_id,))

            if _table_exists(conn, "auth"):
                conn.execute("DELETE FROM auth WHERE id = ?", (user_id,))

            cur = conn.execute('DELETE FROM "user" WHERE id = ?', (user_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_user_by_id(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_user_by_id_sync, user_id)

    @staticmethod
    def _get_num_users_sync() -> int:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return 0
                row = conn.execute('SELECT COUNT(*) AS cnt FROM "user"').fetchone()
                return int(row["cnt"]) if row is not None else 0
        except FileNotFoundError:
            return 0

    @classmethod
    async def get_num_users(cls) -> int:
        return await asyncio.to_thread(cls._get_num_users_sync)

    @staticmethod
    def _get_user_by_email_sync(email: str) -> Optional[HostRecord]:
        clean = str(email or "").strip()
        if not clean:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return None
                row = conn.execute(
                    'SELECT * FROM "user" WHERE lower(email) = lower(?) LIMIT 1',
                    (clean,),
                ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_user_by_email(cls, email: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_user_by_email_sync, email)

    @staticmethod
    def _get_super_admin_user_sync() -> Optional[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return None
                row = conn.execute(
                    'SELECT * FROM "user" WHERE role = ? LIMIT 1',
                    ("admin",),
                ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_super_admin_user(cls) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_super_admin_user_sync)

    @staticmethod
    def _get_users_by_user_ids_sync(user_ids: list[str] | set[str] | tuple[str, ...]) -> list[HostRecord]:
        clean_ids = [str(uid) for uid in (user_ids or []) if uid]
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return []
                out: list[HostRecord] = []
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f'SELECT * FROM "user" WHERE id IN ({ph})',
                        chunk,
                    ).fetchall()
                    out.extend(_row_to_user(r) for r in rows)
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_users_by_user_ids(cls, user_ids: list[str] | set[str] | tuple[str, ...]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_users_by_user_ids_sync, user_ids)

    @staticmethod
    def _list_users_by_roles_sync(roles: tuple[str, ...] | list[str] = ("user", "admin")) -> list[HostRecord]:
        clean_roles = [str(r) for r in (roles or ()) if r]
        if not clean_roles:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return []
                ph = ", ".join("?" for _ in clean_roles)
                rows = conn.execute(
                    f'SELECT * FROM "user" WHERE role IN ({ph}) ORDER BY name ASC',
                    clean_roles,
                ).fetchall()
                return [_row_to_user(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def list_users_by_roles(cls, roles: tuple[str, ...] | list[str] = ("user", "admin")) -> list[HostRecord]:
        return await asyncio.to_thread(cls._list_users_by_roles_sync, roles)

    @staticmethod
    def _update_user_by_id_sync(user_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        if not user_id:
            return None
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "user")
            if not cols:
                return None
            allowed = cols - {"id"}
            values: dict[str, Any] = {}
            for k, v in (updated or {}).items():
                if k not in allowed:
                    continue
                if isinstance(v, (dict, list)):
                    values[k] = _json_dumps(v)
                else:
                    values[k] = v
            if "updated_at" in cols and "updated_at" not in values:
                values["updated_at"] = int(time.time())
            if values:
                set_sql = ", ".join(f'"{k}" = ?' for k in values)
                cur = conn.execute(
                    f'UPDATE "user" SET {set_sql} WHERE id = ?',
                    [*values.values(), user_id],
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    return None
                if "email" in values and _table_exists(conn, "auth"):
                    conn.execute(
                        "UPDATE auth SET email = ? WHERE id = ?",
                        (values["email"], user_id),
                    )
                conn.commit()
            row = conn.execute('SELECT * FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
            return _row_to_user(row) if row is not None else None

    @classmethod
    async def update_user_by_id(cls, user_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_user_by_id_sync, user_id, updated)

    @classmethod
    async def update_user_role_by_id(cls, user_id: str, role: str) -> Optional[HostRecord]:
        return await cls.update_user_by_id(user_id, {"role": role})

    @staticmethod
    def _sanitize_profile_image_url(profile_image_url: Optional[str]) -> str:
        url = str(profile_image_url or "").strip()
        if not url:
            return "/user.png"
        if (url.startswith("/") and not url.startswith("//")) or url.startswith(("http://", "https://", "data:image/")):
            return url
        return "/user.png"

    @classmethod
    async def update_user_profile_image_url_by_id(cls, user_id: str, profile_image_url: str) -> Optional[HostRecord]:
        safe_url = cls._sanitize_profile_image_url(profile_image_url)
        return await cls.update_user_by_id(user_id, {"profile_image_url": safe_url})


# =============================================================================
# DAO 3 : HostAuths
# =============================================================================


class HostAuths:
    @staticmethod
    def _get_auth_by_id_sync(auth_id: str) -> Optional[HostRecord]:
        if not auth_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "auth"):
                    return None
                cols = _table_columns(conn, "auth")
                select_cols = ["id", "email", "active"]
                if "session_stamp" in cols:
                    select_cols.append("session_stamp")
                row = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM auth WHERE id = ? LIMIT 1",
                    (auth_id,),
                ).fetchone()
                if row is None:
                    return None
                return HostRecord(
                    id=row["id"],
                    email=row["email"],
                    active=_to_bool(row["active"], False),
                    session_stamp=row["session_stamp"] if "session_stamp" in cols else None,
                )
        except FileNotFoundError:
            return None

    @classmethod
    async def get_auth_by_id(cls, auth_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_auth_by_id_sync, auth_id)

    @staticmethod
    def _insert_new_auth_sync(
        email: str,
        password: str,
        name: str,
        profile_image_url: str = "/user.png",
        role: str = "pending",
        oauth: Optional[dict[str, Any]] = None,
    ) -> Optional[HostRecord]:
        new_id = str(uuid.uuid4())
        now = int(time.time())
        stamp = str(uuid.uuid4())
        with open_webui_db(readonly=False) as conn:
            auth_cols = _table_columns(conn, "auth")
            user_cols = _table_columns(conn, "user")
            if not auth_cols or not user_cols:
                return None
            try:
                auth_vals: dict[str, Any] = {
                    "id": new_id,
                    "email": email,
                    "password": password,
                    "active": 1,
                    "session_stamp": stamp,
                }
                f_auth = {k: v for k, v in auth_vals.items() if k in auth_cols}
                auth_col_sql = ", ".join(f'"{k}"' for k in f_auth)
                auth_ph = ", ".join("?" for _ in f_auth)
                conn.execute(
                    f"INSERT INTO auth ({auth_col_sql}) VALUES ({auth_ph})",
                    tuple(f_auth.values()),
                )

                user_vals: dict[str, Any] = {
                    "id": new_id,
                    "name": name,
                    "email": email,
                    "role": role,
                    "profile_image_url": profile_image_url,
                    "oauth": _json_dumps(oauth) if oauth is not None else None,
                    "last_active_at": now,
                    "created_at": now,
                    "updated_at": now,
                }
                f_user = {k: v for k, v in user_vals.items() if k in user_cols}
                user_col_sql = ", ".join(f'"{k}"' for k in f_user)
                user_ph = ", ".join("?" for _ in f_user)
                conn.execute(
                    f'INSERT INTO "user" ({user_col_sql}) VALUES ({user_ph})',
                    tuple(f_user.values()),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            row = conn.execute('SELECT * FROM "user" WHERE id = ? LIMIT 1', (new_id,)).fetchone()
            return _row_to_user(row) if row is not None else None

    @classmethod
    async def insert_new_auth(
        cls,
        email: str,
        password: str,
        name: str,
        profile_image_url: str = "/user.png",
        role: str = "pending",
        oauth: Optional[dict[str, Any]] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._insert_new_auth_sync,
            email,
            password,
            name,
            profile_image_url,
            role,
            oauth,
        )


# =============================================================================
# DAO 3b : HostAccessGrants
# =============================================================================


def _row_to_access_grant(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=row["id"],
        resource_type=row["resource_type"],
        resource_id=row["resource_id"],
        principal_type=row["principal_type"],
        principal_id=row["principal_id"],
        permission=row["permission"],
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
    )


def _normalize_access_grants(access_grants: Optional[list[Any]]) -> list[dict[str, str]]:
    if not access_grants:
        return []
    deduped: dict[tuple[str, str, str], dict[str, str]] = {}
    for raw in access_grants:
        if hasattr(raw, "model_dump"):
            grant = raw.model_dump()
        elif isinstance(raw, dict):
            grant = raw
        elif hasattr(raw, "principal_type"):
            grant = {
                "id": getattr(raw, "id", None),
                "principal_type": getattr(raw, "principal_type", None),
                "principal_id": getattr(raw, "principal_id", None),
                "permission": getattr(raw, "permission", None),
            }
        else:
            continue
        ptype = grant.get("principal_type")
        pid = grant.get("principal_id")
        perm = grant.get("permission")
        if ptype not in ("user", "group", "anyone"):
            continue
        if perm not in ("read", "write"):
            continue
        if not isinstance(pid, str) or not pid:
            continue
        if ptype == "anyone" and (pid != "*" or perm != "read"):
            continue
        key = (ptype, pid, perm)
        gid = grant.get("id")
        deduped[key] = {
            "id": gid if isinstance(gid, str) and gid else str(uuid.uuid4()),
            "principal_type": ptype,
            "principal_id": pid,
            "permission": perm,
        }
    return list(deduped.values())


class HostAccessGrants:
    @staticmethod
    def _resolve_user_group_ids_conn(
        conn: sqlite3.Connection,
        user_id: str,
        user_group_ids: Optional[set[str]] = None,
    ) -> set[str]:
        if user_group_ids is not None:
            return {str(g) for g in user_group_ids if g}
        if not user_id or not _table_exists(conn, "group_member"):
            return set()
        direct = {
            str(r["group_id"])
            for r in conn.execute(
                "SELECT group_id FROM group_member WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            if r["group_id"]
        }
        if not direct or not _table_exists(conn, "group"):
            return direct
        group_cols = _table_columns(conn, "group")
        if "parent_id" not in group_cols:
            return direct
        parent_map = {
            str(r["id"]): str(r["parent_id"])
            for r in conn.execute('SELECT id, parent_id FROM "group" WHERE parent_id IS NOT NULL').fetchall()
            if r["id"] and r["parent_id"]
        }
        resolved = set(direct)
        stack = list(direct)
        while stack:
            cur = stack.pop()
            parent = parent_map.get(cur)
            if parent and parent not in resolved:
                resolved.add(parent)
                stack.append(parent)
        return resolved

    @staticmethod
    def _has_access_conn(
        conn: sqlite3.Connection,
        user_id: str,
        resource_type: str,
        resource_id: str,
        permission: str = "read",
        user_group_ids: Optional[set[str]] = None,
    ) -> bool:
        if not _table_exists(conn, "access_grant"):
            return False
        grants = conn.execute(
            "SELECT principal_type, principal_id FROM access_grant "
            "WHERE resource_type = ? AND resource_id = ? AND permission = ?",
            (resource_type, resource_id, permission),
        ).fetchall()
        if not grants:
            return False
        gids: Optional[set[str]] = None
        for g in grants:
            ptype = g["principal_type"]
            pid = str(g["principal_id"])
            if ptype == "user" and pid in ("*", user_id):
                return True
            if ptype == "group":
                if gids is None:
                    gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id, user_group_ids)
                if pid in gids:
                    return True
        return False

    @staticmethod
    def _grant_access_sync(
        resource_type: str,
        resource_id: str,
        principal_type: str,
        principal_id: str,
        permission: str,
    ) -> Optional[HostRecord]:
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "access_grant"):
                return None
            existing = conn.execute(
                "SELECT * FROM access_grant WHERE resource_type = ? AND resource_id = ? "
                "AND principal_type = ? AND principal_id = ? AND permission = ? LIMIT 1",
                (resource_type, resource_id, principal_type, principal_id, permission),
            ).fetchone()
            if existing is not None:
                return _row_to_access_grant(existing)
            gid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO access_grant "
                "(id, resource_type, resource_id, principal_type, principal_id, permission, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (gid, resource_type, resource_id, principal_type, principal_id, permission, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM access_grant WHERE id = ? LIMIT 1", (gid,)).fetchone()
            return _row_to_access_grant(row) if row is not None else None

    @classmethod
    async def grant_access(
        cls,
        resource_type: str,
        resource_id: str,
        principal_type: str,
        principal_id: str,
        permission: str,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._grant_access_sync,
            resource_type,
            resource_id,
            principal_type,
            principal_id,
            permission,
        )

    @staticmethod
    def _revoke_access_sync(
        resource_type: str,
        resource_id: str,
        principal_type: str,
        principal_id: str,
        permission: str,
    ) -> bool:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "access_grant"):
                return False
            cur = conn.execute(
                "DELETE FROM access_grant WHERE resource_type = ? AND resource_id = ? "
                "AND principal_type = ? AND principal_id = ? AND permission = ?",
                (resource_type, resource_id, principal_type, principal_id, permission),
            )
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def revoke_access(
        cls,
        resource_type: str,
        resource_id: str,
        principal_type: str,
        principal_id: str,
        permission: str,
    ) -> bool:
        return await asyncio.to_thread(
            cls._revoke_access_sync,
            resource_type,
            resource_id,
            principal_type,
            principal_id,
            permission,
        )

    @staticmethod
    def _revoke_all_access_sync(resource_type: str, resource_id: str) -> int:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "access_grant"):
                return 0
            cur = conn.execute(
                "DELETE FROM access_grant WHERE resource_type = ? AND resource_id = ?",
                (resource_type, resource_id),
            )
            conn.commit()
            return cur.rowcount

    @classmethod
    async def revoke_all_access(cls, resource_type: str, resource_id: str) -> int:
        return await asyncio.to_thread(cls._revoke_all_access_sync, resource_type, resource_id)

    @staticmethod
    def _replace_access_grants_conn(
        conn: sqlite3.Connection,
        resource_type: str,
        resource_id: str,
        access_grants: Optional[list[Any]],
    ) -> list[HostRecord]:
        if not _table_exists(conn, "access_grant"):
            return []
        conn.execute(
            "DELETE FROM access_grant WHERE resource_type = ? AND resource_id = ?",
            (resource_type, resource_id),
        )
        normalized = _normalize_access_grants(access_grants)
        now = int(time.time())
        results: list[HostRecord] = []
        for g in normalized:
            gid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO access_grant "
                "(id, resource_type, resource_id, principal_type, principal_id, permission, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (gid, resource_type, resource_id, g["principal_type"], g["principal_id"], g["permission"], now),
            )
            results.append(
                HostRecord(
                    id=gid,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    principal_type=g["principal_type"],
                    principal_id=g["principal_id"],
                    permission=g["permission"],
                    created_at=now,
                )
            )
        return results

    @classmethod
    def _set_access_grants_sync(
        cls,
        resource_type: str,
        resource_id: str,
        access_grants: Optional[list[Any]],
    ) -> list[HostRecord]:
        with open_webui_db(readonly=False) as conn:
            res = cls._replace_access_grants_conn(conn, resource_type, resource_id, access_grants)
            conn.commit()
            return res

    @classmethod
    async def set_access_grants(
        cls,
        resource_type: str,
        resource_id: str,
        access_grants: Optional[list[Any]],
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._set_access_grants_sync, resource_type, resource_id, access_grants)

    @classmethod
    def _has_access_sync(
        cls,
        user_id: str,
        resource_type: str,
        resource_id: str,
        permission: str = "read",
        user_group_ids: Optional[set[str]] = None,
    ) -> bool:
        try:
            with open_webui_db(readonly=True) as conn:
                return cls._has_access_conn(conn, user_id, resource_type, resource_id, permission, user_group_ids)
        except FileNotFoundError:
            return False

    @classmethod
    async def has_access(
        cls,
        user_id: str,
        resource_type: str,
        resource_id: str,
        permission: str = "read",
        user_group_ids: Optional[set[str]] = None,
    ) -> bool:
        return await asyncio.to_thread(
            cls._has_access_sync,
            user_id,
            resource_type,
            resource_id,
            permission,
            user_group_ids,
        )

    @classmethod
    def _get_accessible_resource_ids_sync(
        cls,
        user_id: str,
        resource_type: str,
        resource_ids: Optional[list[str]] = None,
        permission: str = "read",
        user_group_ids: Optional[set[str]] = None,
    ) -> set[str]:
        if resource_ids is not None and len(resource_ids) == 0:
            return set()
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "access_grant"):
                    return set()
                gids = cls._resolve_user_group_ids_conn(conn, user_id, user_group_ids)
                accessible: set[str] = set()
                if resource_ids is None:
                    rows = conn.execute(
                        "SELECT resource_id, principal_type, principal_id FROM access_grant "
                        "WHERE resource_type = ? AND permission = ?",
                        (resource_type, permission),
                    ).fetchall()
                    for r in rows:
                        ptype = r["principal_type"]
                        pid = str(r["principal_id"])
                        if (ptype == "user" and pid in ("*", user_id)) or (ptype == "group" and pid in gids):
                            accessible.add(str(r["resource_id"]))
                else:
                    clean_ids = [str(rid) for rid in resource_ids if rid]
                    for start in range(0, len(clean_ids), 500):
                        chunk = clean_ids[start:start + 500]
                        ph = ", ".join("?" for _ in chunk)
                        rows = conn.execute(
                            f"SELECT resource_id, principal_type, principal_id FROM access_grant "
                            f"WHERE resource_type = ? AND permission = ? AND resource_id IN ({ph})",
                            [resource_type, permission, *chunk],
                        ).fetchall()
                        for r in rows:
                            ptype = r["principal_type"]
                            pid = str(r["principal_id"])
                            if (ptype == "user" and pid in ("*", user_id)) or (ptype == "group" and pid in gids):
                                accessible.add(str(r["resource_id"]))
                return accessible
        except FileNotFoundError:
            return set()

    @classmethod
    async def get_accessible_resource_ids(
        cls,
        user_id: str,
        resource_type: str,
        resource_ids: Optional[list[str]] = None,
        permission: str = "read",
        user_group_ids: Optional[set[str]] = None,
    ) -> set[str]:
        return await asyncio.to_thread(
            cls._get_accessible_resource_ids_sync,
            user_id,
            resource_type,
            resource_ids,
            permission,
            user_group_ids,
        )


# =============================================================================
# DAO 3c : HostTools, HostFunctions, HostModels
# =============================================================================


def _extract_valves_dict(module: Any, existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    valves_data: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    if module is None:
        return valves_data
    valves_obj = getattr(module, "valves", None)
    if valves_obj is None:
        return valves_data
    try:
        if hasattr(valves_obj, "model_dump"):
            dumped = valves_obj.model_dump()
        elif isinstance(valves_obj, dict):
            dumped = valves_obj
        else:
            return valves_data
        if isinstance(dumped, dict):
            for k, v in dumped.items():
                if k not in valves_data:
                    valves_data[k] = v
    except Exception:
        pass
    return valves_data


def _get_grants_for_resource_conn(
    conn: sqlite3.Connection,
    resource_type: str,
    resource_id: str,
) -> list[HostRecord]:
    if not _table_exists(conn, "access_grant"):
        return []
    rows = conn.execute(
        "SELECT * FROM access_grant WHERE resource_type = ? AND resource_id = ?",
        (resource_type, resource_id),
    ).fetchall()
    return [_row_to_access_grant(r) for r in rows]


def _write_history_snapshot_conn(
    conn: sqlite3.Connection,
    table_name: str,
    fk_col: str,
    entity_id: str,
    parent_id: Optional[str],
    snapshot: dict[str, Any],
    user_id: Optional[str],
    commit_message: Optional[str],
    now: int,
) -> Optional[str]:
    if not _table_exists(conn, table_name):
        return None
    cols = _table_columns(conn, table_name)
    hid = str(uuid.uuid4())
    values: dict[str, Any] = {
        "id": hid,
        fk_col: entity_id,
        "parent_id": parent_id,
        "snapshot": _json_dumps(snapshot),
        "user_id": user_id or "",
        "commit_message": commit_message,
        "created_at": now,
    }
    filtered = {k: v for k, v in values.items() if k in cols}
    col_sql = ", ".join(f'"{k}"' for k in filtered)
    ph = ", ".join("?" for _ in filtered)
    conn.execute(
        f'INSERT INTO "{table_name}" ({col_sql}) VALUES ({ph})',
        tuple(filtered.values()),
    )
    return hid


class HostToolMeta:
    def __init__(
        self,
        description: Optional[str] = None,
        manifest: Optional[dict[str, Any]] = None,
        has_user_valves: bool = False,
        i18n: Optional[dict[str, Any]] = None,
        **extra: Any,
    ) -> None:
        self.description = description
        self.manifest = manifest if manifest is not None else {}
        self.has_user_valves = bool(has_user_valves)
        self.i18n = i18n
        self._extra = dict(extra)

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        out: dict[str, Any] = {
            "description": self.description,
            "manifest": copy.deepcopy(self.manifest),
            "has_user_valves": self.has_user_valves,
            "i18n": copy.deepcopy(self.i18n),
        }
        out.update(copy.deepcopy(self._extra))
        if kwargs.get("exclude_none"):
            out = {k: v for k, v in out.items() if v is not None}
        return out


class HostToolForm:
    def __init__(
        self,
        id: str,
        name: str,
        content: str,
        meta: Any,
        access_grants: Optional[list[Any]] = None,
        commit_message: Optional[str] = None,
    ) -> None:
        self.id = id
        self.name = name
        self.content = content
        self.meta = meta
        self.access_grants = access_grants
        self.commit_message = commit_message

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        meta_val = self.meta.model_dump() if hasattr(self.meta, "model_dump") else copy.deepcopy(self.meta)
        return {
            "id": self.id,
            "name": self.name,
            "content": self.content,
            "meta": meta_val,
            "access_grants": copy.deepcopy(self.access_grants),
            "commit_message": self.commit_message,
        }


def _row_to_tool(conn: sqlite3.Connection, row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    tid = str(row["id"])
    return HostRecord(
        id=tid,
        version_id=row["version_id"] if "version_id" in keys else None,
        user_id=row["user_id"] if "user_id" in keys else "",
        name=row["name"] if "name" in keys else "",
        content=row["content"] if "content" in keys else "",
        specs=_json_loads(row["specs"], []) if "specs" in keys else [],
        meta=_json_loads(row["meta"], {}) if "meta" in keys else {},
        valves=_json_loads(row["valves"], None) if "valves" in keys else None,
        is_active=_to_bool(row["is_active"], True) if "is_active" in keys else True,
        access_grants=_get_grants_for_resource_conn(conn, "tool", tid),
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


class HostTools:
    @staticmethod
    def _get_tool_by_id_sync(tool_id: str) -> Optional[HostRecord]:
        if not tool_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool"):
                    return None
                row = conn.execute("SELECT * FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
                return _row_to_tool(conn, row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_tool_by_id(cls, tool_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_tool_by_id_sync, tool_id)

    @staticmethod
    def _get_tools_sync(
        user_id: Optional[str] = None,
        active_only: bool = False,
        permission: str = "read",
    ) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool"):
                    return []
                cols = _table_columns(conn, "tool")
                sql = "SELECT * FROM tool"
                if active_only and "is_active" in cols:
                    sql += " WHERE is_active = 1"
                sql += " ORDER BY updated_at DESC" if "updated_at" in cols else ""
                rows = conn.execute(sql).fetchall()
                if not user_id:
                    return [_row_to_tool(conn, r) for r in rows]
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                out: list[HostRecord] = []
                for r in rows:
                    tid = str(r["id"])
                    if str(r["user_id"]) == user_id or HostAccessGrants._has_access_conn(
                        conn, user_id, "tool", tid, permission, gids
                    ):
                        out.append(_row_to_tool(conn, r))
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_tools(
        cls,
        user_id: Optional[str] = None,
        active_only: bool = False,
        permission: str = "read",
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_tools_sync, user_id, active_only, permission)

    @staticmethod
    def _insert_new_tool_sync(
        user_id: str,
        form_data: Any,
        specs: list[dict[str, Any]],
        module: Any = None,
    ) -> Optional[HostRecord]:
        raw = form_data.model_dump() if hasattr(form_data, "model_dump") else dict(form_data)
        tid = str(raw["id"])
        meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
        valves = _extract_valves_dict(module, raw.get("valves"))
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "tool")
            if not cols:
                return None
            values: dict[str, Any] = {
                "id": tid,
                "user_id": user_id,
                "name": str(raw.get("name") or tid),
                "content": str(raw.get("content") or ""),
                "specs": _json_dumps(specs or []),
                "meta": _json_dumps(meta),
                "valves": _json_dumps(valves) if valves else None,
                "is_active": 1,
                "created_at": now,
                "updated_at": now,
            }
            filtered = {k: v for k, v in values.items() if k in cols}
            col_sql = ", ".join(f'"{k}"' for k in filtered)
            ph = ", ".join("?" for _ in filtered)
            conn.execute(
                f"INSERT INTO tool ({col_sql}) VALUES ({ph})",
                tuple(filtered.values()),
            )
            if raw.get("access_grants") is not None:
                HostAccessGrants._replace_access_grants_conn(conn, "tool", tid, raw.get("access_grants"))
            if "version_id" in cols and _table_exists(conn, "tool_history"):
                hid = _write_history_snapshot_conn(
                    conn,
                    "tool_history",
                    "tool_id",
                    tid,
                    None,
                    {"name": values["name"], "content": values["content"], "meta": meta},
                    user_id,
                    raw.get("commit_message"),
                    now,
                )
                if hid:
                    conn.execute("UPDATE tool SET version_id = ? WHERE id = ?", (hid, tid))
            conn.commit()
            row = conn.execute("SELECT * FROM tool WHERE id = ? LIMIT 1", (tid,)).fetchone()
            return _row_to_tool(conn, row) if row is not None else None

    @classmethod
    async def insert_new_tool(
        cls,
        user_id: str,
        form_data: Any,
        specs: list[dict[str, Any]],
        module: Any = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_tool_sync, user_id, form_data, specs, module)

    @staticmethod
    def _update_tool_by_id_sync(
        tool_id: str,
        updated: dict[str, Any],
        user_id: Optional[str] = None,
        module: Any = None,
    ) -> Optional[HostRecord]:
        if not tool_id:
            return None
        now = int(time.time())
        patch = dict(updated or {})
        access_grants = patch.pop("access_grants", None)
        commit_message = patch.pop("commit_message", None)
        has_access_grants = "access_grants" in (updated or {})
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "tool")
            if not cols:
                return None
            existing = conn.execute("SELECT * FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
            if existing is None:
                return None
            cur_valves = _json_loads(existing["valves"], {}) if "valves" in cols else {}
            if not isinstance(cur_valves, dict):
                cur_valves = {}
            updates: dict[str, Any] = {}
            for k, v in patch.items():
                if k == "id" or k not in cols:
                    continue
                if isinstance(v, (dict, list)):
                    updates[k] = _json_dumps(v)
                elif k == "is_active":
                    updates[k] = 1 if v else 0
                else:
                    updates[k] = v
            if module is not None and "valves" in cols and "valves" not in updates:
                merged_valves = _extract_valves_dict(module, cur_valves)
                if merged_valves:
                    updates["valves"] = _json_dumps(merged_valves)
            if "updated_at" in cols:
                updates["updated_at"] = now
            if updates:
                set_sql = ", ".join(f'"{k}" = ?' for k in updates)
                conn.execute(f"UPDATE tool SET {set_sql} WHERE id = ?", [*updates.values(), tool_id])
            if has_access_grants:
                HostAccessGrants._replace_access_grants_conn(conn, "tool", tool_id, access_grants)
            if "version_id" in cols and _table_exists(conn, "tool_history"):
                snap_name = patch.get("name", existing["name"] if "name" in cols else "")
                snap_content = patch.get("content", existing["content"] if "content" in cols else "")
                snap_meta = patch.get("meta", _json_loads(existing["meta"], {}) if "meta" in cols else {})
                parent_vid = existing["version_id"] if "version_id" in cols else None
                hid = _write_history_snapshot_conn(
                    conn,
                    "tool_history",
                    "tool_id",
                    tool_id,
                    parent_vid,
                    {"name": snap_name, "content": snap_content, "meta": snap_meta},
                    user_id or (existing["user_id"] if "user_id" in cols else ""),
                    commit_message,
                    now,
                )
                if hid:
                    conn.execute("UPDATE tool SET version_id = ? WHERE id = ?", (hid, tool_id))
            conn.commit()
            row = conn.execute("SELECT * FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
            return _row_to_tool(conn, row) if row is not None else None

    @classmethod
    async def update_tool_by_id(
        cls,
        tool_id: str,
        updated: dict[str, Any],
        user_id: Optional[str] = None,
        module: Any = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_tool_by_id_sync, tool_id, updated, user_id, module)

    @staticmethod
    def _delete_tool_by_id_sync(tool_id: str) -> bool:
        if not tool_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "tool"):
                return False
            if _table_exists(conn, "comment"):
                conn.execute(
                    "DELETE FROM comment WHERE resource_type = 'tool' AND resource_id = ?",
                    (tool_id,),
                )
            if _table_exists(conn, "access_grant"):
                conn.execute(
                    "DELETE FROM access_grant WHERE resource_type = 'tool' AND resource_id = ?",
                    (tool_id,),
                )
            if _table_exists(conn, "tool_history"):
                conn.execute("DELETE FROM tool_history WHERE tool_id = ?", (tool_id,))
            cur = conn.execute("DELETE FROM tool WHERE id = ?", (tool_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_tool_by_id(cls, tool_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_tool_by_id_sync, tool_id)


class HostFunctionMeta:
    def __init__(self, **kwargs: Any) -> None:
        self._data = copy.deepcopy(kwargs)
        for k, v in kwargs.items():
            setattr(self, k, v)

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        out = copy.deepcopy(self._data)
        if kwargs.get("exclude_none"):
            out = {k: v for k, v in out.items() if v is not None}
        return out


class HostFunctionForm:
    def __init__(
        self,
        id: str,
        name: str,
        content: str,
        meta: Any,
        commit_message: Optional[str] = None,
    ) -> None:
        self.id = id
        self.name = name
        self.content = content
        self.meta = meta
        self.commit_message = commit_message

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        meta_val = self.meta.model_dump() if hasattr(self.meta, "model_dump") else copy.deepcopy(self.meta)
        return {
            "id": self.id,
            "name": self.name,
            "content": self.content,
            "meta": meta_val,
            "commit_message": self.commit_message,
        }


def _row_to_function(row: sqlite3.Row, include_valves: bool = False) -> HostRecord:
    keys = set(row.keys())
    rec = HostRecord(
        id=str(row["id"]),
        version_id=row["version_id"] if "version_id" in keys else None,
        user_id=row["user_id"] if "user_id" in keys else "",
        name=row["name"] if "name" in keys else "",
        type=row["type"] if "type" in keys else "",
        content=row["content"] if "content" in keys else "",
        meta=_json_loads(row["meta"], {}) if "meta" in keys else {},
        is_active=_to_bool(row["is_active"], False) if "is_active" in keys else False,
        is_global=_to_bool(row["is_global"], False) if "is_global" in keys else False,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )
    if include_valves:
        rec.valves = _json_loads(row["valves"], None) if "valves" in keys else None
    return rec


class HostFunctions:
    @staticmethod
    def _get_functions_sync(active_only: bool = False, include_valves: bool = False) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return []
                cols = _table_columns(conn, "function")
                sql = "SELECT * FROM function"
                if active_only and "is_active" in cols:
                    sql += " WHERE is_active = 1"
                sql += " ORDER BY updated_at DESC" if "updated_at" in cols else ""
                rows = conn.execute(sql).fetchall()
                return [_row_to_function(r, include_valves=include_valves) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_functions(cls, active_only: bool = False, include_valves: bool = False) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_functions_sync, active_only, include_valves)

    @staticmethod
    def _insert_new_function_sync(
        user_id: str,
        func_type: str,
        form_data: Any,
        module: Any = None,
    ) -> Optional[HostRecord]:
        raw = form_data.model_dump() if hasattr(form_data, "model_dump") else dict(form_data)
        fid = str(raw["id"])
        meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
        valves = _extract_valves_dict(module, raw.get("valves"))
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "function")
            if not cols:
                return None
            # [ECHO-V6-HOOK] Aucune écriture dans function_history à l'insertion
            values: dict[str, Any] = {
                "id": fid,
                "user_id": user_id,
                "name": str(raw.get("name") or fid),
                "type": str(func_type),
                "content": str(raw.get("content") or ""),
                "meta": _json_dumps(meta),
                "valves": _json_dumps(valves) if valves else None,
                "is_active": 1 if raw.get("is_active", False) else 0,
                "is_global": 1 if raw.get("is_global", False) else 0,
                "created_at": now,
                "updated_at": now,
            }
            filtered = {k: v for k, v in values.items() if k in cols}
            col_sql = ", ".join(f'"{k}"' for k in filtered)
            ph = ", ".join("?" for _ in filtered)
            conn.execute(
                f"INSERT INTO function ({col_sql}) VALUES ({ph})",
                tuple(filtered.values()),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM function WHERE id = ? LIMIT 1", (fid,)).fetchone()
            return _row_to_function(row, include_valves=True) if row is not None else None

    @classmethod
    async def insert_new_function(
        cls,
        user_id: str,
        func_type: str,
        form_data: Any,
        module: Any = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_function_sync, user_id, func_type, form_data, module)

    @staticmethod
    def _update_function_by_id_sync(
        func_id: str,
        updated: dict[str, Any],
        user_id: Optional[str] = None,
        module: Any = None,
    ) -> Optional[HostRecord]:
        if not func_id:
            return None
        now = int(time.time())
        patch = dict(updated or {})
        patch.pop("commit_message", None)
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "function")
            if not cols:
                return None
            existing = conn.execute("SELECT * FROM function WHERE id = ? LIMIT 1", (func_id,)).fetchone()
            if existing is None:
                return None
            cur_valves = _json_loads(existing["valves"], {}) if "valves" in cols else {}
            if not isinstance(cur_valves, dict):
                cur_valves = {}
            updates: dict[str, Any] = {}
            for k, v in patch.items():
                if k == "id" or k not in cols:
                    continue
                if isinstance(v, (dict, list)):
                    updates[k] = _json_dumps(v)
                elif k in ("is_active", "is_global"):
                    updates[k] = 1 if v else 0
                else:
                    updates[k] = v
            if module is not None and "valves" in cols and "valves" not in updates:
                merged_valves = _extract_valves_dict(module, cur_valves)
                if merged_valves:
                    updates["valves"] = _json_dumps(merged_valves)
            if "updated_at" in cols:
                updates["updated_at"] = now
            if updates:
                set_sql = ", ".join(f'"{k}" = ?' for k in updates)
                conn.execute(f"UPDATE function SET {set_sql} WHERE id = ?", [*updates.values(), func_id])
            conn.commit()
            row = conn.execute("SELECT * FROM function WHERE id = ? LIMIT 1", (func_id,)).fetchone()
            return _row_to_function(row, include_valves=True) if row is not None else None

    @classmethod
    async def update_function_by_id(
        cls,
        func_id: str,
        updated: dict[str, Any],
        user_id: Optional[str] = None,
        module: Any = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_function_by_id_sync, func_id, updated, user_id, module)

    @staticmethod
    def _delete_function_by_id_sync(func_id: str) -> bool:
        if not func_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "function"):
                return False
            if _table_exists(conn, "function_history"):
                conn.execute("DELETE FROM function_history WHERE function_id = ?", (func_id,))
            cur = conn.execute("DELETE FROM function WHERE id = ?", (func_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_function_by_id(cls, func_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_function_by_id_sync, func_id)


class HostModelMeta:
    def __init__(self, **kwargs: Any) -> None:
        self._data = copy.deepcopy(kwargs)
        for k, v in kwargs.items():
            setattr(self, k, v)

    @classmethod
    def model_validate(cls, data: Any) -> "HostModelMeta":
        if isinstance(data, cls):
            return cls(**data.model_dump())
        if hasattr(data, "model_dump"):
            return cls(**data.model_dump())
        if isinstance(data, dict):
            return cls(**data)
        return cls()

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        out = copy.deepcopy(self._data)
        if kwargs.get("exclude_none"):
            out = {k: v for k, v in out.items() if v is not None}
        return out


class HostModelParams:
    def __init__(self, **kwargs: Any) -> None:
        self._data = copy.deepcopy(kwargs)
        for k, v in kwargs.items():
            setattr(self, k, v)

    @classmethod
    def model_validate(cls, data: Any) -> "HostModelParams":
        if isinstance(data, cls):
            return cls(**data.model_dump())
        if hasattr(data, "model_dump"):
            return cls(**data.model_dump())
        if isinstance(data, dict):
            return cls(**data)
        return cls()

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        out = copy.deepcopy(self._data)
        if kwargs.get("exclude_none"):
            out = {k: v for k, v in out.items() if v is not None}
        return out


class HostModelModel:
    def __init__(
        self,
        id: str,
        user_id: str,
        base_model_id: Optional[str],
        name: str,
        params: Any,
        meta: Any,
        access_grants: Optional[list[Any]] = None,
        is_active: bool = True,
        updated_at: Optional[int] = None,
        created_at: Optional[int] = None,
    ) -> None:
        now = int(time.time())
        self.id = id
        self.user_id = user_id
        self.base_model_id = base_model_id
        self.name = name
        self.params = HostModelParams.model_validate(params)
        self.meta = HostModelMeta.model_validate(meta)
        self.access_grants = list(access_grants) if access_grants is not None else None
        self.is_active = bool(is_active)
        self.updated_at = int(updated_at) if updated_at is not None else now
        self.created_at = int(created_at) if created_at is not None else now

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "user_id": self.user_id,
            "base_model_id": self.base_model_id,
            "name": self.name,
            "params": self.params.model_dump(),
            "meta": self.meta.model_dump(),
            "access_grants": _to_plain(self.access_grants) if self.access_grants is not None else None,
            "is_active": self.is_active,
            "updated_at": self.updated_at,
            "created_at": self.created_at,
        }
        if kwargs.get("exclude_none"):
            out = {k: v for k, v in out.items() if v is not None}
        return out


def _row_to_model(conn: sqlite3.Connection, row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    mid = str(row["id"])
    return HostRecord(
        id=mid,
        user_id=row["user_id"] if "user_id" in keys else "",
        base_model_id=row["base_model_id"] if "base_model_id" in keys else None,
        name=row["name"] if "name" in keys else "",
        params=_json_loads(row["params"], {}) if "params" in keys else {},
        meta=_json_loads(row["meta"], {}) if "meta" in keys else {},
        version_id=row["version_id"] if "version_id" in keys else None,
        is_active=_to_bool(row["is_active"], True) if "is_active" in keys else True,
        access_grants=_get_grants_for_resource_conn(conn, "model", mid),
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
    )


class HostModels:
    @staticmethod
    def _sync_models_sync(user_id: str, models: list[Any]) -> list[HostRecord]:
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "model")
            if not cols:
                return []
            existing_rows = conn.execute("SELECT * FROM model").fetchall()
            existing_by_id = {str(r["id"]): r for r in existing_rows}
            keep_ids: set[str] = set()
            has_hist = "version_id" in cols and _table_exists(conn, "model_history")

            for item in models or []:
                raw = item.model_dump() if hasattr(item, "model_dump") else dict(item)
                mid = str(raw["id"])
                keep_ids.add(mid)
                params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
                meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
                name = str(raw.get("name") or mid)
                base_mid = raw.get("base_model_id")
                is_active = 1 if raw.get("is_active", True) else 0
                owner = str(raw.get("user_id") or user_id)
                created_at = int(raw.get("created_at") or now)
                updated_at = int(raw.get("updated_at") or now)
                existing = existing_by_id.get(mid)

                if existing is not None:
                    upd_vals: dict[str, Any] = {
                        "base_model_id": base_mid,
                        "name": name,
                        "params": _json_dumps(params),
                        "meta": _json_dumps(meta),
                        "is_active": is_active,
                        "updated_at": updated_at,
                    }
                    filtered = {k: v for k, v in upd_vals.items() if k in cols}
                    set_sql = ", ".join(f'"{k}" = ?' for k in filtered)
                    conn.execute(f"UPDATE model SET {set_sql} WHERE id = ?", [*filtered.values(), mid])
                    parent_vid = existing["version_id"] if "version_id" in cols else None
                else:
                    ins_vals: dict[str, Any] = {
                        "id": mid,
                        "user_id": owner,
                        "base_model_id": base_mid,
                        "name": name,
                        "params": _json_dumps(params),
                        "meta": _json_dumps(meta),
                        "is_active": is_active,
                        "created_at": created_at,
                        "updated_at": updated_at,
                    }
                    filtered = {k: v for k, v in ins_vals.items() if k in cols}
                    col_sql = ", ".join(f'"{k}"' for k in filtered)
                    ph = ", ".join("?" for _ in filtered)
                    conn.execute(
                        f"INSERT INTO model ({col_sql}) VALUES ({ph})",
                        tuple(filtered.values()),
                    )
                    parent_vid = None

                if raw.get("access_grants") is not None:
                    HostAccessGrants._replace_access_grants_conn(conn, "model", mid, raw.get("access_grants"))

                if has_hist:
                    hid = _write_history_snapshot_conn(
                        conn,
                        "model_history",
                        "model_id",
                        mid,
                        parent_vid,
                        {
                            "name": name,
                            "base_model_id": base_mid,
                            "params": params,
                            "meta": meta,
                            "is_active": bool(is_active),
                        },
                        user_id,
                        "sync_models",
                        now,
                    )
                    if hid:
                        conn.execute("UPDATE model SET version_id = ? WHERE id = ?", (hid, mid))

            to_delete = [eid for eid in existing_by_id if eid not in keep_ids]
            for del_id in to_delete:
                if _table_exists(conn, "comment"):
                    conn.execute(
                        "DELETE FROM comment WHERE resource_type = 'model' AND resource_id = ?",
                        (del_id,),
                    )
                if _table_exists(conn, "access_grant"):
                    conn.execute(
                        "DELETE FROM access_grant WHERE resource_type = 'model' AND resource_id = ?",
                        (del_id,),
                    )
                if _table_exists(conn, "model_history"):
                    conn.execute("DELETE FROM model_history WHERE model_id = ?", (del_id,))
                conn.execute("DELETE FROM model WHERE id = ?", (del_id,))

            conn.commit()
            rows = conn.execute("SELECT * FROM model ORDER BY id ASC").fetchall()
            return [_row_to_model(conn, r) for r in rows]

    @classmethod
    async def sync_models(cls, user_id: str, models: list[Any]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._sync_models_sync, user_id, models)


# =============================================================================
# DAO 4 : HostTags
# =============================================================================


def _row_to_tag(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=row["id"],
        name=row["name"],
        user_id=row["user_id"],
        meta=_json_loads(row["meta"], None) if "meta" in keys else None,
    )


class HostTags:
    @staticmethod
    def normalize_tag_id(name: str) -> str:
        return str(name or "").strip().replace(" ", "_").lower()

    @staticmethod
    def _get_tags_by_user_id_sync(user_id: str) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tag"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM tag WHERE user_id = ? ORDER BY name ASC",
                    (user_id,),
                ).fetchall()
                return [_row_to_tag(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_tags_by_user_id(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_tags_by_user_id_sync, user_id)

    @staticmethod
    def _get_tags_by_ids_and_user_id_sync(ids: list[str], user_id: str) -> list[HostRecord]:
        clean_ids = [str(i) for i in (ids or []) if i]
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tag"):
                    return []
                ph = ", ".join("?" for _ in clean_ids)
                rows = conn.execute(
                    f"SELECT * FROM tag WHERE user_id = ? AND id IN ({ph})",
                    [user_id, *clean_ids],
                ).fetchall()
                return [_row_to_tag(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_tags_by_ids_and_user_id(cls, ids: list[str], user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_tags_by_ids_and_user_id_sync, ids, user_id)

    @staticmethod
    def _ensure_tags_exist_conn(conn: sqlite3.Connection, tags: list[str], user_id: str) -> list[str]:
        if not _table_exists(conn, "tag"):
            return []
        created_ids: list[str] = []
        seen: set[str] = set()
        for raw_name in tags or []:
            if not isinstance(raw_name, str):
                continue
            name = raw_name.strip()
            if not name:
                continue
            tag_id = HostTags.normalize_tag_id(name)
            if not tag_id or tag_id in seen:
                continue
            seen.add(tag_id)
            exists_row = conn.execute(
                "SELECT 1 FROM tag WHERE id = ? AND user_id = ? LIMIT 1",
                (tag_id, user_id),
            ).fetchone()
            if exists_row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO tag (id, name, user_id) VALUES (?, ?, ?)",
                    (tag_id, name, user_id),
                )
            created_ids.append(tag_id)
        return created_ids

    @classmethod
    async def ensure_tags_exist(cls, tags: list[str], user_id: str) -> list[str]:
        def _run() -> list[str]:
            with open_webui_db(readonly=False) as conn:
                res = cls._ensure_tags_exist_conn(conn, tags, user_id)
                conn.commit()
                return res

        return await asyncio.to_thread(_run)

    @staticmethod
    def _delete_orphan_tags_for_user_conn(conn: sqlite3.Connection, user_id: str) -> int:
        if not _table_exists(conn, "tag"):
            return 0
        used_ids: set[str] = set()
        if _table_exists(conn, "chat"):
            rows = conn.execute(
                "SELECT meta FROM chat WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            for r in rows:
                meta = _json_loads(r["meta"], {})
                if isinstance(meta, dict):
                    for t in meta.get("tags") or []:
                        if isinstance(t, str):
                            used_ids.add(HostTags.normalize_tag_id(t))
        tag_rows = conn.execute(
            "SELECT id FROM tag WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        orphan_ids = [str(r["id"]) for r in tag_rows if str(r["id"]) not in used_ids]
        if not orphan_ids:
            return 0
        ph = ", ".join("?" for _ in orphan_ids)
        cur = conn.execute(
            f"DELETE FROM tag WHERE user_id = ? AND id IN ({ph})",
            [user_id, *orphan_ids],
        )
        return cur.rowcount

    @classmethod
    async def delete_orphan_tags_for_user(cls, user_id: str) -> int:
        def _run() -> int:
            with open_webui_db(readonly=False) as conn:
                cnt = cls._delete_orphan_tags_for_user_conn(conn, user_id)
                conn.commit()
                return cnt

        return await asyncio.to_thread(_run)


# =============================================================================
# DAO 5 : HostFolderForm & HostFolders
# =============================================================================


class HostFolderForm:
    def __init__(
        self,
        name: str,
        parent_id: Optional[str] = None,
        data: Optional[dict[str, Any]] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> None:
        self.name = name
        self.parent_id = parent_id
        self.data = data
        self.meta = meta

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "name": self.name,
            "parent_id": self.parent_id,
            "data": copy.deepcopy(self.data),
            "meta": copy.deepcopy(self.meta),
        }


def _row_to_folder(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=row["id"],
        parent_id=row["parent_id"] if "parent_id" in keys else None,
        user_id=row["user_id"],
        name=row["name"],
        items=_json_loads(row["items"], None) if "items" in keys else None,
        meta=_json_loads(row["meta"], None) if "meta" in keys else None,
        data=_json_loads(row["data"], None) if "data" in keys else None,
        is_expanded=_to_bool(row["is_expanded"], False) if "is_expanded" in keys else False,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


class HostFolders:
    @staticmethod
    def _get_folders_by_user_id_sync(user_id: str) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM folder WHERE user_id = ? ORDER BY name ASC",
                    (user_id,),
                ).fetchall()
                return [_row_to_folder(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_folders_by_user_id(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_folders_by_user_id_sync, user_id)

    @staticmethod
    def _get_folder_by_id_and_user_id_sync(folder_id: str, user_id: str) -> Optional[HostRecord]:
        if not folder_id or not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return None
                row = conn.execute(
                    "SELECT * FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                return _row_to_folder(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_folder_by_id_and_user_id(cls, folder_id: str, user_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_folder_by_id_and_user_id_sync, folder_id, user_id)

    @staticmethod
    def _insert_new_folder_sync(user_id: str, form_data: Any) -> Optional[HostRecord]:
        raw = form_data.model_dump() if hasattr(form_data, "model_dump") else dict(form_data)
        now = int(time.time())
        folder_id = str(raw.get("id") or uuid.uuid4())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "folder")
            if not cols:
                return None
            values: dict[str, Any] = {
                "id": folder_id,
                "parent_id": raw.get("parent_id"),
                "user_id": user_id,
                "name": str(raw.get("name") or ""),
                "items": _json_dumps(raw["items"]) if raw.get("items") is not None else None,
                "meta": _json_dumps(raw["meta"]) if raw.get("meta") is not None else None,
                "data": _json_dumps(raw["data"]) if raw.get("data") is not None else None,
                "is_expanded": 1 if raw.get("is_expanded") else 0,
                "created_at": now,
                "updated_at": now,
            }
            filtered = {k: v for k, v in values.items() if k in cols}
            col_sql = ", ".join(f'"{k}"' for k in filtered)
            ph = ", ".join("?" for _ in filtered)
            conn.execute(
                f"INSERT INTO folder ({col_sql}) VALUES ({ph})",
                tuple(filtered.values()),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM folder WHERE id = ? LIMIT 1",
                (folder_id,),
            ).fetchone()
            return _row_to_folder(row) if row is not None else None

    @classmethod
    async def insert_new_folder(cls, user_id: str, form_data: Any) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_folder_sync, user_id, form_data)


# =============================================================================
# DAO 6 : HostChatMessages
# =============================================================================


def _has_pending_approval_output(output: Any) -> bool:
    if not isinstance(output, list):
        return False
    items = [item for item in output if isinstance(item, dict)]
    result_ids = {
        item.get("call_id") for item in items if item.get("type") == "function_call_output" and item.get("call_id")
    }
    for item in items:
        if item.get("approval_required") is True and item.get("approved") is not True:
            return True
        call_id = item.get("call_id") or item.get("id")
        if (
            call_id
            and call_id not in result_ids
            and item.get("status") in _PENDING_APPROVAL_STATUSES
            and item.get("approved") is not True
        ):
            return True
    return False


_CHAT_MESSAGE_DEDICATED_KEYS = frozenset(
    {
        "id", "chat_id", "user_id", "role", "parentId", "parent_id",
        "content", "output", "model", "model_id", "files", "sources",
        "embeds", "meta", "done", "statusHistory", "status_history",
        "error", "usage", "contextSummary", "context_summary",
        "timestamp", "created_at", "updated_at",
    }
)


def _strip_chat_prefix(raw_id: str, chat_id: str) -> str:
    rid = str(raw_id or "")
    return rid.removeprefix(f"{chat_id}-") if chat_id else rid


def _row_to_message_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    data_extra = _json_loads(row["data"], {}) if "data" in keys else {}
    if not isinstance(data_extra, dict):
        data_extra = {}

    raw_id = str(row["id"] or "")
    row_cid = str(row["chat_id"] or "") if "chat_id" in keys else ""
    clean_id = _strip_chat_prefix(raw_id, row_cid)

    msg = dict(data_extra)
    msg["id"] = clean_id
    if "user_id" in keys and row["user_id"] is not None:
        msg["user_id"] = row["user_id"]
    msg["role"] = row["role"]
    if "parent_id" in keys:
        msg["parentId"] = row["parent_id"]
    if "content" in keys:
        msg["content"] = _json_loads_content(row["content"])
    if "output" in keys and row["output"] is not None:
        msg["output"] = _json_loads(row["output"], None)
    if "model_id" in keys and row["model_id"] is not None:
        msg["model"] = row["model_id"]
    if "files" in keys and row["files"] is not None:
        msg["files"] = _json_loads(row["files"], None)
    if "sources" in keys and row["sources"] is not None:
        msg["sources"] = _json_loads(row["sources"], None)
    if "embeds" in keys and row["embeds"] is not None:
        msg["embeds"] = _json_loads(row["embeds"], None)
    if "meta" in keys and row["meta"] is not None:
        msg["meta"] = _json_loads(row["meta"], None)
    if "done" in keys and row["done"] is not None:
        msg["done"] = _to_bool(row["done"], True)
    elif "done" not in msg:
        msg["done"] = True
    if "status_history" in keys and row["status_history"] is not None:
        msg["statusHistory"] = _json_loads(row["status_history"], None)
    if "error" in keys and row["error"] is not None:
        msg["error"] = _json_loads_content(row["error"])
    if "usage" in keys and row["usage"] is not None:
        msg["usage"] = _json_loads(row["usage"], None)
    if "context_summary" in keys and row["context_summary"] is not None:
        msg["contextSummary"] = row["context_summary"]
    if "created_at" in keys and row["created_at"] is not None:
        msg["timestamp"] = _to_seconds(row["created_at"])
    if "updated_at" in keys and row["updated_at"] is not None:
        msg["updated_at"] = _to_seconds(row["updated_at"])
    if not isinstance(msg.get("childrenIds"), list):
        msg["childrenIds"] = []
    return msg


def _build_messages_map_from_conn(conn: sqlite3.Connection, chat_id: str) -> Optional[dict[str, dict[str, Any]]]:
    if not _table_exists(conn, "chat_message"):
        return None
    rows = conn.execute(
        "SELECT * FROM chat_message WHERE chat_id = ? ORDER BY COALESCE(created_at, 0) ASC, id ASC",
        (chat_id,),
    ).fetchall()
    if not rows:
        return None
    messages_map: dict[str, dict[str, Any]] = {}
    created_at_by_id: dict[str, int] = {}
    for r in rows:
        msg = _row_to_message_dict(r)
        clean_id = str(msg["id"])
        messages_map[clean_id] = msg
        created_at_by_id[clean_id] = _to_seconds(r["created_at"], 0) if "created_at" in r.keys() else 0

    parent_ids = {mid: msg.get("parentId") for mid, msg in messages_map.items()}
    parent_order: dict[str, dict[str, int]] = {}
    for mid, msg in messages_map.items():
        raw_children = msg.get("childrenIds")
        if isinstance(raw_children, list):
            clean_children: list[str] = []
            for raw_cid in raw_children:
                if not isinstance(raw_cid, str):
                    continue
                norm_cid = _strip_chat_prefix(raw_cid, chat_id)
                if parent_ids.get(norm_cid, mid) == mid and norm_cid not in clean_children:
                    clean_children.append(norm_cid)
            msg["childrenIds"] = clean_children
            parent_order[mid] = {cid: idx for idx, cid in enumerate(clean_children)}
        else:
            msg["childrenIds"] = []
            parent_order[mid] = {}

    children_by_parent: dict[str, list[str]] = {}
    for mid, msg in messages_map.items():
        pid = msg.get("parentId")
        if pid and pid in messages_map:
            children_by_parent.setdefault(pid, []).append(mid)

    for pid, kids in children_by_parent.items():
        existing = list(messages_map[pid]["childrenIds"])
        order_map = parent_order.get(pid, {})
        for mid in kids:
            if mid not in existing:
                existing.append(mid)
        existing.sort(
            key=lambda cid: (
                created_at_by_id.get(cid, 0),
                order_map.get(cid, 1_000_000),
                cid,
            )
        )
        messages_map[pid]["childrenIds"] = existing
    return messages_map


class HostChatMessages:
    @staticmethod
    def _row_to_message_dict(row: sqlite3.Row) -> dict[str, Any]:
        return _row_to_message_dict(row)

    @staticmethod
    def _get_messages_map_by_chat_id_sync(chat_id: str) -> Optional[dict[str, dict[str, Any]]]:
        if not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                return _build_messages_map_from_conn(conn, chat_id)
        except FileNotFoundError:
            return None

    @classmethod
    async def get_messages_map_by_chat_id(cls, chat_id: str) -> Optional[dict[str, dict[str, Any]]]:
        return await asyncio.to_thread(cls._get_messages_map_by_chat_id_sync, chat_id)

    @staticmethod
    def _get_db_pending_approval_chat_ids_sync(chat_ids: list[str]) -> set[str]:
        if not chat_ids:
            return set()
        pending: set[str] = set()
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_message"):
                    return set()
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT chat_id, output FROM chat_message "
                        f"WHERE chat_id IN ({ph}) AND role = 'assistant' AND (done = 0 OR done IS NULL)",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        output = _json_loads(r["output"], None)
                        if _has_pending_approval_output(output):
                            pending.add(str(r["chat_id"]))
        except FileNotFoundError:
            return set()
        return pending

    @classmethod
    async def get_chat_ids_with_pending_approval(cls, chat_ids: list[str]) -> set[str]:
        if not chat_ids:
            return set()
        live_pending, db_pending = await asyncio.gather(
            HostRuntime.get_pending_socket_interaction_chat_ids(chat_ids),
            asyncio.to_thread(cls._get_db_pending_approval_chat_ids_sync, chat_ids),
        )
        wm_pending: set[str] = set()
        try:
            from echo_window_manager import get_window_manager

            wm_pending = set(get_window_manager().get_pending_interaction_chat_ids(chat_ids))
        except ImportError:
            wm_pending = set()
        return set(live_pending) | set(db_pending) | wm_pending

    @staticmethod
    def _get_messages_map_by_message_ids_sync(
        chat_id: str,
        message_ids: list[str],
    ) -> dict[str, dict[str, Any]]:
        clean_req = [_strip_chat_prefix(str(mid), chat_id) for mid in (message_ids or []) if mid]
        if not chat_id or not clean_req:
            return {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_message"):
                    return {}
                candidate_pks: list[str] = []
                for mid in dict.fromkeys(clean_req):
                    candidate_pks.append(f"{chat_id}-{mid}")
                    candidate_pks.append(mid)
                out: dict[str, dict[str, Any]] = {}
                for start in range(0, len(candidate_pks), 500):
                    chunk = candidate_pks[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM chat_message WHERE chat_id = ? AND id IN ({ph})",
                        [chat_id, *chunk],
                    ).fetchall()
                    for r in rows:
                        msg = _row_to_message_dict(r)
                        out[str(msg["id"])] = msg
                # Reconstruction childrenIds depuis les enfants directs
                target_ids = list(out.keys())
                cols = _table_columns(conn, "chat_message")
                if target_ids and "parent_id" in cols:
                    for start in range(0, len(target_ids), 500):
                        chunk = target_ids[start:start + 500]
                        ph = ", ".join("?" for _ in chunk)
                        child_rows = conn.execute(
                            f"SELECT id, parent_id FROM chat_message "
                            f"WHERE chat_id = ? AND parent_id IN ({ph}) "
                            f"ORDER BY COALESCE(created_at, 0) ASC, id ASC",
                            [chat_id, *chunk],
                        ).fetchall()
                        for cr in child_rows:
                            pid = str(cr["parent_id"])
                            cid = _strip_chat_prefix(str(cr["id"]), chat_id)
                            if pid in out and cid not in out[pid]["childrenIds"]:
                                out[pid]["childrenIds"].append(cid)
                return out
        except FileNotFoundError:
            return {}

    @classmethod
    async def get_messages_map_by_message_ids(
        cls,
        chat_id: str,
        message_ids: list[str],
    ) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(cls._get_messages_map_by_message_ids_sync, chat_id, message_ids)

    @staticmethod
    def _upsert_message_direct_sync(
        message_id: str,
        chat_id: str,
        user_id: str,
        data: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        if not chat_id or not message_id:
            return None
        clean_mid = _strip_chat_prefix(str(message_id), chat_id)
        composite_id = f"{chat_id}-{clean_mid}"
        patch = dict(data or {})
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            msg_cols = _table_columns(conn, "chat_message")
            if not msg_cols:
                return None
            existing = conn.execute(
                "SELECT * FROM chat_message WHERE chat_id = ? AND id IN (?, ?) LIMIT 1",
                (chat_id, composite_id, clean_mid),
            ).fetchone()
            if existing is not None:
                row_id = str(existing["id"])
                updates: dict[str, Any] = {"updated_at": now_sec}
                if "role" in patch:
                    updates["role"] = patch["role"]
                if "parentId" in patch or "parent_id" in patch:
                    updates["parent_id"] = patch.get("parentId", patch.get("parent_id"))
                if "model" in patch or "model_id" in patch:
                    updates["model_id"] = patch.get("model", patch.get("model_id"))
                if "content" in patch:
                    updates["content"] = _json_dumps(patch["content"])
                if "output" in patch:
                    updates["output"] = _json_dumps(patch["output"]) if patch["output"] is not None else None
                if "done" in patch:
                    updates["done"] = 1 if patch["done"] else 0
                if "error" in patch:
                    updates["error"] = _json_dumps(patch["error"]) if patch["error"] is not None else None
                if "usage" in patch:
                    updates["usage"] = _json_dumps(patch["usage"]) if patch["usage"] is not None else None
                if "statusHistory" in patch or "status_history" in patch:
                    sh = patch.get("statusHistory", patch.get("status_history"))
                    updates["status_history"] = _json_dumps(sh) if sh is not None else None
                if "meta" in patch:
                    cur_meta = _json_loads(existing["meta"], {}) if "meta" in msg_cols else {}
                    if not isinstance(cur_meta, dict):
                        cur_meta = {}
                    if isinstance(patch["meta"], dict):
                        cur_meta.update(patch["meta"])
                    else:
                        cur_meta = patch["meta"]
                    updates["meta"] = _json_dumps(cur_meta) if cur_meta is not None else None
                if "files" in patch:
                    updates["files"] = _json_dumps(patch["files"]) if patch["files"] is not None else None
                if "sources" in patch:
                    updates["sources"] = _json_dumps(patch["sources"]) if patch["sources"] is not None else None
                if "embeds" in patch:
                    updates["embeds"] = _json_dumps(patch["embeds"]) if patch["embeds"] is not None else None
                if "contextSummary" in patch or "context_summary" in patch:
                    updates["context_summary"] = patch.get("contextSummary", patch.get("context_summary"))
                if "timestamp" in patch or "created_at" in patch:
                    updates["created_at"] = _to_seconds(patch.get("timestamp", patch.get("created_at")), now_sec)
                if "data" in msg_cols:
                    cur_data = _json_loads(existing["data"], {})
                    if not isinstance(cur_data, dict):
                        cur_data = {}
                    cur_data["id"] = clean_mid
                    for k, v in patch.items():
                        if k not in _CHAT_MESSAGE_DEDICATED_KEYS:
                            cur_data[k] = v
                    if not isinstance(cur_data.get("childrenIds"), list):
                        cur_data["childrenIds"] = []
                    updates["data"] = _json_dumps(cur_data)
                filtered = {k: v for k, v in updates.items() if k in msg_cols}
                set_sql = ", ".join(f'"{k}" = ?' for k in filtered)
                conn.execute(
                    f"UPDATE chat_message SET {set_sql} WHERE chat_id = ? AND id = ?",
                    [*filtered.values(), chat_id, row_id],
                )
            else:
                row_id = composite_id
                HostChats._insert_message_row(conn, msg_cols, chat_id, user_id, clean_mid, patch, now_sec)
            conn.commit()
            row = conn.execute(
                "SELECT * FROM chat_message WHERE chat_id = ? AND id = ? LIMIT 1",
                (chat_id, row_id),
            ).fetchone()
            return _row_to_message_dict(row) if row is not None else None

    @classmethod
    async def upsert_message(
        cls,
        message_id: str,
        chat_id: str,
        user_id: str,
        data: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._upsert_message_direct_sync, message_id, chat_id, user_id, data)

    @staticmethod
    def _get_unfinished_assistant_chat_ids_sync(chat_ids: list[str]) -> set[str]:
        if not chat_ids:
            return set()
        result: set[str] = set()
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_message"):
                    return set()
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT DISTINCT chat_id FROM chat_message "
                        f"WHERE chat_id IN ({ph}) AND role = 'assistant' AND (done = 0 OR done IS NULL)",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        result.add(str(r["chat_id"]))
        except FileNotFoundError:
            return set()
        return result

    @classmethod
    async def get_unfinished_assistant_chat_ids(cls, chat_ids: list[str]) -> set[str]:
        return await asyncio.to_thread(cls._get_unfinished_assistant_chat_ids_sync, chat_ids)

    @staticmethod
    def _get_leaf_states_by_ids_sync(message_ids: list[str]) -> dict[str, dict[str, Any]]:
        clean_ids = [str(mid) for mid in (message_ids or []) if mid]
        if not clean_ids:
            return {}
        states: dict[str, dict[str, Any]] = {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_message"):
                    return {}
                cols = _table_columns(conn, "chat_message")
                sel = ["id", "chat_id", "role", "done"]
                for opt in ("output", "error", "updated_at", "created_at"):
                    if opt in cols:
                        sel.append(opt)
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT {', '.join(sel)} FROM chat_message WHERE id IN ({ph})",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        output = _json_loads(r["output"], None) if "output" in cols else None
                        states[str(r["id"])] = {
                            "id": r["id"],
                            "chat_id": r["chat_id"],
                            "role": r["role"],
                            "done": _to_bool(r["done"], True),
                            "has_pending_approval": _has_pending_approval_output(output),
                            "error": _json_loads_content(r["error"]) if "error" in cols and r["error"] is not None else None,
                            "updated_at": _to_seconds(r["updated_at"]) if "updated_at" in cols and r["updated_at"] is not None else None,
                            "created_at": _to_seconds(r["created_at"]) if "created_at" in cols and r["created_at"] is not None else None,
                        }
        except FileNotFoundError:
            return {}
        return states

    @classmethod
    async def get_leaf_states_by_ids(cls, message_ids: list[str]) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(cls._get_leaf_states_by_ids_sync, message_ids)


# =============================================================================
# DAO 7 : HostChatForm & HostChats
# =============================================================================


class HostChatForm:
    model_fields: dict[str, bool] = {"chat": True, "folder_id": True}

    def __init__(self, chat: dict[str, Any], folder_id: Optional[str] = None) -> None:
        self.chat = chat
        self.folder_id = folder_id

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "chat": copy.deepcopy(self.chat),
            "folder_id": self.folder_id,
        }


def _without_history(chat_dict: Any) -> dict[str, Any]:
    if not isinstance(chat_dict, dict):
        return {}
    return {k: copy.deepcopy(v) for k, v in chat_dict.items() if k != "history"}


def _chat_search_content_query(text: str) -> str:
    words = (text or "").lower().strip().split()
    return " ".join(w for w in words if not w.startswith(_CHAT_SEARCH_FILTER_PREFIXES)).strip()


_EXACT_PHRASE_RE = re.compile(r'"([^"]+)"')


def _chat_search_terms(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"[a-z0-9à-ÿ]+", (text or "").lower())))[:12]


def _parse_chat_search_query(text: str) -> tuple[list[str], list[str], str]:
    # Extrait les phrases exactes "..." avant la tokenisation pour éviter leur éclatement.
    src = text or ""
    exact_phrases = list(
        dict.fromkeys(
            m.group(1).strip().lower()
            for m in _EXACT_PHRASE_RE.finditer(src)
            if m.group(1).strip()
        )
    )
    remainder = _EXACT_PHRASE_RE.sub(" ", src).strip()
    terms = _chat_search_terms(remainder)
    return exact_phrases, terms, remainder.lower()


def _extract_row_chat_meta(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    meta = _json_loads(row["meta"], {}) if "meta" in keys else {}
    return meta if isinstance(meta, dict) else {}


def _extract_row_chat_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    chat_data = _json_loads(row["chat"], {}) if "chat" in keys else {}
    return chat_data if isinstance(chat_data, dict) else {}


def _row_to_chat_record(row: sqlite3.Row, chat_dict: dict[str, Any]) -> HostRecord:
    keys = set(row.keys())
    meta = _extract_row_chat_meta(row)
    variables = _json_loads(row["variables"], None) if "variables" in keys else None
    tasks = _json_loads(row["tasks"], None) if "tasks" in keys else None
    return HostRecord(
        id=row["id"],
        user_id=row["user_id"],
        title=row["title"] if "title" in keys else (chat_dict.get("title") or ""),
        chat=chat_dict,
        created_at=_to_seconds(row["created_at"]) if "created_at" in keys else 0,
        updated_at=_to_seconds(row["updated_at"]) if "updated_at" in keys else 0,
        share_id=row["share_id"] if "share_id" in keys else None,
        archived=_to_bool(row["archived"], False) if "archived" in keys else False,
        pinned=_to_bool(row["pinned"], False) if "pinned" in keys else False,
        meta=meta,
        variables=variables,
        folder_id=row["folder_id"] if "folder_id" in keys else None,
        tasks=tasks,
        summary=row["summary"] if "summary" in keys else None,
        current_message_id=row["current_message_id"] if "current_message_id" in keys else None,
        last_read_at=_to_seconds(row["last_read_at"]) if "last_read_at" in keys and row["last_read_at"] is not None else None,
    )


def _assemble_chat_with_history(conn: sqlite3.Connection, row: sqlite3.Row) -> HostRecord:
    raw_chat = _extract_row_chat_dict(row)
    chat_id = str(row["id"])
    keys = set(row.keys())
    stored_current_id = row["current_message_id"] if "current_message_id" in keys else None

    messages_map = _build_messages_map_from_conn(conn, chat_id)
    if messages_map is None:
        # Compatibilité avec d'anciens chats dont history vivait encore dans chat.chat
        embedded_history = raw_chat.get("history")
        if isinstance(embedded_history, dict) and isinstance(embedded_history.get("messages"), dict):
            messages_map = copy.deepcopy(embedded_history["messages"])
            current_id = stored_current_id or embedded_history.get("currentId")
        else:
            messages_map = {}
            current_id = None
    else:
        current_id = stored_current_id if stored_current_id in messages_map else None
        if current_id is None and messages_map:
            leaves = [mid for mid, msg in messages_map.items() if not (msg.get("childrenIds") or [])]
            if leaves:
                current_id = max(
                    leaves,
                    key=lambda mid: (int(messages_map[mid].get("timestamp") or 0), mid),
                )
            else:
                current_id = max(
                    messages_map.keys(),
                    key=lambda mid: (int(messages_map[mid].get("timestamp") or 0), mid),
                )

    chat_copy = _without_history(raw_chat)
    chat_copy["history"] = {
        "messages": messages_map,
        "currentId": current_id if (current_id is None or current_id in messages_map) else None,
    }
    return _row_to_chat_record(row, chat_copy)


def _row_to_projected_chat(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    meta = _extract_row_chat_meta(row)
    chat_data = _extract_row_chat_dict(row)
    tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
    models = chat_data.get("models") if isinstance(chat_data.get("models"), list) else []
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "title": row["title"] if "title" in keys else (chat_data.get("title") or ""),
        "folder_id": row["folder_id"] if "folder_id" in keys else None,
        "archived": _to_bool(row["archived"], False) if "archived" in keys else False,
        "pinned": _to_bool(row["pinned"], False) if "pinned" in keys else False,
        "share_id": row["share_id"] if "share_id" in keys else None,
        "meta": meta,
        "variables": _json_loads(row["variables"], None) if "variables" in keys else None,
        "tags": tags,
        "models": models,
        "current_message_id": row["current_message_id"] if "current_message_id" in keys else None,
        "last_read_at": _to_seconds(row["last_read_at"]) if "last_read_at" in keys and row["last_read_at"] is not None else None,
        "timer_at": int(row["timer_at"]) if "timer_at" in keys and row["timer_at"] is not None else None,
        "created_at": _to_seconds(row["created_at"]) if "created_at" in keys else 0,
        "updated_at": _to_seconds(row["updated_at"]) if "updated_at" in keys else 0,
        "is_channel": is_channel_chat(meta),
        "internal": is_internal_chat(meta),
    }


def _extract_message_text(raw_content: Any) -> str:
    content = _json_loads_content(raw_content)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return " ".join(parts)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return ""


class HostChats:
    @staticmethod
    def _get_chat_metadata_by_id_sync(chat_id: str) -> Optional[HostRecord]:
        if not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return None
                cols = _table_columns(conn, "chat")
                wanted = [
                    "id", "user_id", "title", "chat", "meta", "variables",
                    "folder_id", "current_message_id", "archived", "pinned",
                    "share_id", "tasks", "summary", "last_read_at",
                    "created_at", "updated_at",
                ]
                sel = [c for c in wanted if c in cols]
                row = conn.execute(
                    f"SELECT {', '.join(sel)} FROM chat WHERE id = ? LIMIT 1",
                    (chat_id,),
                ).fetchone()
                if row is None:
                    return None
                return _row_to_chat_record(row, _extract_row_chat_dict(row))
        except FileNotFoundError:
            return None

    @classmethod
    async def get_chat_metadata_by_id(cls, chat_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_chat_metadata_by_id_sync, chat_id)

    @staticmethod
    def _get_chat_by_id_sync(chat_id: str) -> Optional[HostRecord]:
        if not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return None
                row = conn.execute(
                    "SELECT * FROM chat WHERE id = ? LIMIT 1",
                    (chat_id,),
                ).fetchone()
                return _assemble_chat_with_history(conn, row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_chat_by_id(cls, chat_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_chat_by_id_sync, chat_id)

    @staticmethod
    def _get_chat_by_id_and_user_id_sync(chat_id: str, user_id: str) -> Optional[HostRecord]:
        if not chat_id or not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return None
                row = conn.execute(
                    "SELECT * FROM chat WHERE id = ? AND user_id = ? LIMIT 1",
                    (chat_id, user_id),
                ).fetchone()
                return _assemble_chat_with_history(conn, row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_chat_by_id_and_user_id(cls, chat_id: str, user_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_chat_by_id_and_user_id_sync, chat_id, user_id)

    @staticmethod
    def _list_projected_chats_by_ids_sync(user_id: str, chat_ids: list[str]) -> dict[str, dict[str, Any]]:
        clean_ids = [str(cid) for cid in (chat_ids or []) if cid]
        if not user_id or not clean_ids:
            return {}
        out: dict[str, dict[str, Any]] = {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM chat WHERE user_id = ? AND id IN ({ph})",
                        [user_id, *chunk],
                    ).fetchall()
                    for r in rows:
                        proj = _row_to_projected_chat(r)
                        out[str(proj["id"])] = proj
        except FileNotFoundError:
            return {}
        return out

    @classmethod
    async def list_projected_chats_by_ids(cls, user_id: str, chat_ids: list[str]) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(cls._list_projected_chats_by_ids_sync, user_id, chat_ids)

    @staticmethod
    def _list_projected_user_chats_sync(
        user_id: str,
        *,
        include_archived: bool = False,
        folder_id: Optional[str] = None,
        exclude_chat_id: Optional[str] = None,
        updated_at_min: Optional[int] = None,
        updated_at_max: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                clauses = ["user_id = ?"]
                params: list[Any] = [user_id]
                if not include_archived:
                    clauses.append("(archived = 0 OR archived IS NULL)")
                if folder_id is not None:
                    clauses.append("folder_id = ?")
                    params.append(folder_id)
                if exclude_chat_id:
                    clauses.append("id != ?")
                    params.append(exclude_chat_id)
                if updated_at_min is not None:
                    clauses.append("updated_at >= ?")
                    params.append(int(updated_at_min))
                if updated_at_max is not None:
                    clauses.append("updated_at <= ?")
                    params.append(int(updated_at_max))
                sql = f"SELECT * FROM chat WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id ASC"
                rows = conn.execute(sql, params).fetchall()
                return [_row_to_projected_chat(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def list_projected_user_chats(
        cls,
        user_id: str,
        *,
        include_archived: bool = False,
        folder_id: Optional[str] = None,
        exclude_chat_id: Optional[str] = None,
        updated_at_min: Optional[int] = None,
        updated_at_max: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            cls._list_projected_user_chats_sync,
            user_id,
            include_archived=include_archived,
            folder_id=folder_id,
            exclude_chat_id=exclude_chat_id,
            updated_at_min=updated_at_min,
            updated_at_max=updated_at_max,
        )

    @staticmethod
    def _parse_search_filters(search_text: str) -> tuple[dict[str, Any], list[str], str]:
        filters: dict[str, Any] = {"tags": [], "folder": None, "pinned": None, "archived": None}
        free_tokens: list[str] = []
        for token in (search_text or "").strip().split():
            low = token.lower()
            if low.startswith("tag:"):
                val = token[4:].strip()
                if val:
                    filters["tags"].append(HostTags.normalize_tag_id(val))
            elif low.startswith("folder:"):
                val = token[7:].strip()
                if val:
                    filters["folder"] = val
            elif low.startswith("pinned:"):
                filters["pinned"] = low[7:].strip() in ("1", "true", "yes")
            elif low.startswith("archived:"):
                filters["archived"] = low[9:].strip() in ("1", "true", "yes")
            elif low.startswith("shared:"):
                continue
            else:
                free_tokens.append(token)
        raw_query = " ".join(free_tokens).strip().lower()
        return filters, _chat_search_terms(raw_query), raw_query

    @classmethod
    def _get_chats_by_user_id_and_search_text_sync(
        cls,
        user_id: str,
        search_text: str,
        include_archived: bool = False,
        skip: int = 0,
        limit: int = 60,
    ) -> list[HostRecord]:
        if not user_id:
            return []
        filters, _, raw_query = cls._parse_search_filters(search_text)
        exact_phrases, terms, remainder = _parse_chat_search_query(raw_query)
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM chat WHERE user_id = ? ORDER BY updated_at DESC, id ASC",
                    (user_id,),
                ).fetchall()
                has_msg_table = _table_exists(conn, "chat_message")

                matched: list[tuple[int, int, str, sqlite3.Row]] = []
                for row in rows:
                    meta = _extract_row_chat_meta(row)
                    if is_internal_chat(meta) or is_channel_chat(meta):
                        continue

                    archived = _to_bool(row["archived"], False)
                    pinned = _to_bool(row["pinned"], False)
                    if filters["archived"] is not None:
                        if archived != filters["archived"]:
                            continue
                    elif not include_archived and archived:
                        continue
                    if filters["pinned"] is not None and pinned != filters["pinned"]:
                        continue
                    if filters["folder"] is not None and str(row["folder_id"] or "") != filters["folder"]:
                        continue
                    if filters["tags"]:
                        row_tags = {
                            HostTags.normalize_tag_id(t)
                            for t in (meta.get("tags") or [])
                            if isinstance(t, str)
                        }
                        if not all(t in row_tags for t in filters["tags"]):
                            continue

                    title_low = str(row["title"] or "").lower()
                    title_match = False
                    body_match = False
                    if not exact_phrases and not terms and not remainder:
                        title_match = True
                    elif exact_phrases:
                        if all(p in title_low for p in exact_phrases) and (
                            all(t in title_low for t in terms) if terms else True
                        ):
                            title_match = True
                        if not title_match and has_msg_table:
                            msg_rows = conn.execute(
                                "SELECT content FROM chat_message WHERE chat_id = ?",
                                (row["id"],),
                            ).fetchall()
                            combined = " ".join(_extract_message_text(m["content"]).lower() for m in msg_rows)
                            if all(p in combined for p in exact_phrases) and (
                                all(t in combined for t in terms) if terms else True
                            ):
                                body_match = True
                    else:
                        if all(t in title_low for t in terms) if terms else (raw_query in title_low):
                            title_match = True
                        elif raw_query and raw_query in title_low:
                            title_match = True
                        if not title_match and has_msg_table:
                            msg_rows = conn.execute(
                                "SELECT content FROM chat_message WHERE chat_id = ?",
                                (row["id"],),
                            ).fetchall()
                            combined = " ".join(_extract_message_text(m["content"]).lower() for m in msg_rows)
                            if (raw_query and raw_query in combined) or (
                                terms and all(t in combined for t in terms)
                            ):
                                body_match = True

                    if title_match or body_match:
                        rank = 0 if title_match else 1
                        matched.append((rank, -_to_seconds(row["updated_at"]), str(row["id"]), row))

                matched.sort(key=lambda item: (item[0], item[1], item[2]))
                sliced = matched[skip : skip + limit] if limit is not None else matched[skip:]
                return [_row_to_chat_record(item[3], _without_history(_extract_row_chat_dict(item[3]))) for item in sliced]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_chats_by_user_id_and_search_text(
        cls,
        user_id: str,
        search_text: str,
        include_archived: bool = False,
        skip: int = 0,
        limit: int = 60,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(
            cls._get_chats_by_user_id_and_search_text_sync,
            user_id,
            search_text,
            include_archived,
            skip,
            limit,
        )

    @staticmethod
    def _get_chat_search_snippets_sync(
        chat_ids: list[str],
        user_id: str,
        search_text: str,
    ) -> dict[str, str]:
        clean_ids = [str(cid) for cid in (chat_ids or []) if cid]
        query = _chat_search_content_query(search_text)
        if not clean_ids or not user_id or not query:
            return {}
        exact_phrases, terms, _ = _parse_chat_search_query(query)
        if exact_phrases:
            needles = list(dict.fromkeys([*exact_phrases, *terms]))
        else:
            needles = list(dict.fromkeys([query, *terms]))
        if not needles:
            return {}
        snippets: dict[str, str] = {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat") or not _table_exists(conn, "chat_message"):
                    return {}
                for cid in clean_ids:
                    owner = conn.execute(
                        "SELECT 1 FROM chat WHERE id = ? AND user_id = ? LIMIT 1",
                        (cid, user_id),
                    ).fetchone()
                    if owner is None:
                        continue
                    rows = conn.execute(
                        "SELECT content FROM chat_message WHERE chat_id = ? ORDER BY COALESCE(created_at, 0) ASC, id ASC",
                        (cid,),
                    ).fetchall()
                    found: Optional[str] = None
                    for needle in needles:
                        for r in rows:
                            txt = _extract_message_text(r["content"])
                            if not txt:
                                continue
                            idx = txt.lower().find(needle)
                            if idx == -1:
                                continue
                            start = max(idx - 100, 0)
                            end = min(idx + len(needle) + 100, len(txt))
                            body = " ".join(txt[start:end].split())
                            prefix = "..." if start > 0 else ""
                            suffix = "..." if end < len(txt) else ""
                            found = f"{prefix}{body}{suffix}"
                            break
                        if found is not None:
                            break
                    if found is not None:
                        snippets[cid] = found
        except FileNotFoundError:
            return {}
        return snippets

    @classmethod
    async def get_chat_search_snippets(
        cls,
        chat_ids: list[str],
        user_id: str,
        search_text: str,
    ) -> dict[str, str]:
        return await asyncio.to_thread(
            cls._get_chat_search_snippets_sync,
            chat_ids,
            user_id,
            search_text,
        )

    @staticmethod
    def _get_chat_list_by_user_id_and_tag_name_sync(
        user_id: str,
        tag_name: str,
        skip: int = 0,
        limit: int = 100,
    ) -> list[HostRecord]:
        target_tag = HostTags.normalize_tag_id(tag_name)
        if not user_id or not target_tag:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM chat WHERE user_id = ? ORDER BY updated_at DESC, id ASC",
                    (user_id,),
                ).fetchall()
                hits: list[HostRecord] = []
                for row in rows:
                    meta = _extract_row_chat_meta(row)
                    if is_internal_chat(meta):
                        continue
                    row_tags = {
                        HostTags.normalize_tag_id(t)
                        for t in (meta.get("tags") or [])
                        if isinstance(t, str)
                    }
                    if target_tag in row_tags:
                        hits.append(_row_to_chat_record(row, _without_history(_extract_row_chat_dict(row))))
                return hits[skip : skip + limit] if limit is not None else hits[skip:]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_chat_list_by_user_id_and_tag_name(
        cls,
        user_id: str,
        tag_name: str,
        skip: int = 0,
        limit: int = 100,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(
            cls._get_chat_list_by_user_id_and_tag_name_sync,
            user_id,
            tag_name,
            skip,
            limit,
        )

    @staticmethod
    def _count_chats_by_tag_ids_and_user_id_sync(tag_ids: list[str], user_id: str) -> dict[str, int]:
        norm_targets = {HostTags.normalize_tag_id(t): str(t) for t in (tag_ids or []) if t}
        counts = {orig: 0 for orig in norm_targets.values()}
        if not norm_targets or not user_id:
            return counts
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return counts
                rows = conn.execute(
                    "SELECT meta FROM chat WHERE user_id = ?",
                    (user_id,),
                ).fetchall()
                for row in rows:
                    meta = _json_loads(row["meta"], {})
                    if not isinstance(meta, dict) or is_internal_chat(meta):
                        continue
                    seen_tags = {
                        HostTags.normalize_tag_id(t)
                        for t in (meta.get("tags") or [])
                        if isinstance(t, str)
                    }
                    for norm_t, orig_t in norm_targets.items():
                        if norm_t in seen_tags:
                            counts[orig_t] += 1
        except FileNotFoundError:
            return counts
        return counts

    @classmethod
    async def count_chats_by_tag_ids_and_user_id(cls, tag_ids: list[str], user_id: str) -> dict[str, int]:
        return await asyncio.to_thread(cls._count_chats_by_tag_ids_and_user_id_sync, tag_ids, user_id)

    @staticmethod
    def _insert_message_row(
        conn: sqlite3.Connection,
        cols: set[str],
        chat_id: str,
        user_id: str,
        msg_id: str,
        msg: dict[str, Any],
        now_sec: int,
    ) -> str:
        clean_mid = _strip_chat_prefix(str(msg.get("id") or msg_id), chat_id)
        composite_id = f"{chat_id}-{clean_mid}"
        existing = conn.execute(
            "SELECT id FROM chat_message WHERE chat_id = ? AND id IN (?, ?) LIMIT 1",
            (chat_id, composite_id, clean_mid),
        ).fetchone()
        row_id = str(existing["id"]) if existing is not None else composite_id

        ts_sec = _to_seconds(msg.get("timestamp") or msg.get("created_at"), fallback=now_sec)
        upd_sec = _to_seconds(msg.get("updated_at"), fallback=ts_sec)
        values: dict[str, Any] = {
            "id": row_id,
            "chat_id": chat_id,
            "user_id": user_id,
            "role": str(msg.get("role") or "user"),
            "parent_id": msg.get("parentId", msg.get("parent_id")),
            "content": _json_dumps(msg.get("content", "")),
            "output": _json_dumps(msg["output"]) if msg.get("output") is not None else None,
            "model_id": msg.get("model", msg.get("model_id")),
            "files": _json_dumps(msg["files"]) if msg.get("files") is not None else None,
            "sources": _json_dumps(msg["sources"]) if msg.get("sources") is not None else None,
            "embeds": _json_dumps(msg["embeds"]) if msg.get("embeds") is not None else None,
            "meta": _json_dumps(msg["meta"]) if msg.get("meta") is not None else None,
            "done": 1 if msg.get("done", True) else 0,
            "status_history": _json_dumps(msg["statusHistory"]) if msg.get("statusHistory") is not None else None,
            "error": _json_dumps(msg["error"]) if msg.get("error") is not None else None,
            "usage": _json_dumps(msg["usage"]) if msg.get("usage") is not None else None,
            "context_summary": msg.get("contextSummary", msg.get("context_summary")),
            "created_at": ts_sec,
            "updated_at": upd_sec,
        }
        if "data" in cols:
            data_blob: dict[str, Any] = dict(msg)
            data_blob["id"] = clean_mid
            data_blob["childrenIds"] = list(msg.get("childrenIds") or [])
            values["data"] = _json_dumps(data_blob)
        filtered = {k: v for k, v in values.items() if k in cols}
        col_sql = ", ".join(f'"{k}"' for k in filtered)
        ph = ", ".join("?" for _ in filtered)
        conn.execute(
            f"INSERT OR REPLACE INTO chat_message ({col_sql}) VALUES ({ph})",
            tuple(filtered.values()),
        )
        return row_id

    @classmethod
    def _insert_new_chat_sync(
        cls,
        *args: Any,
        internal_meta: Optional[dict[str, Any]] = None,
        timer_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        if len(args) == 2:
            chat_id = str(uuid.uuid4())
            user_id, form_data = args
        elif len(args) == 3:
            chat_id, user_id, form_data = args
            chat_id = str(chat_id or uuid.uuid4())
        else:
            raise TypeError("insert_new_chat expects (user_id, form_data) or (chat_id, user_id, form_data)")

        if hasattr(form_data, "model_dump"):
            form_dict = form_data.model_dump()
        elif isinstance(form_data, dict):
            form_dict = copy.deepcopy(form_data)
        else:
            form_dict = {"chat": getattr(form_data, "chat", {}), "folder_id": getattr(form_data, "folder_id", None)}

        raw_chat = form_dict.get("chat") if isinstance(form_dict.get("chat"), dict) else {}
        folder_id = form_dict.get("folder_id")
        meta = dict(form_dict.get("meta")) if isinstance(form_dict.get("meta"), dict) else {}
        if isinstance(raw_chat.get("tags"), list) and "tags" not in meta:
            meta["tags"] = list(raw_chat["tags"])
        if isinstance(internal_meta, dict) and internal_meta:
            meta.update(internal_meta)
        history = raw_chat.get("history") if isinstance(raw_chat.get("history"), dict) else {}
        messages_map = history.get("messages") if isinstance(history.get("messages"), dict) else {}
        current_id = history.get("currentId") or form_dict.get("current_message_id")
        clean_chat = _without_history(raw_chat)
        title = str(raw_chat.get("title") or form_dict.get("title") or "New Chat")
        now_sec = int(time.time())

        with open_webui_db(readonly=False) as conn:
            chat_cols = _table_columns(conn, "chat")
            if not chat_cols:
                return None
            values: dict[str, Any] = {
                "id": chat_id,
                "user_id": user_id,
                "title": title,
                "chat": _json_dumps(clean_chat),
                "created_at": now_sec,
                "updated_at": now_sec,
                "last_read_at": now_sec,
                "timer_at": timer_at,
                "archived": 0,
                "pinned": 0,
                "meta": _json_dumps(meta),
                "variables": _json_dumps(
                    form_dict["variables"] if isinstance(form_dict.get("variables"), dict) else {}
                ),
                "folder_id": folder_id,
                "current_message_id": current_id,
            }
            filtered = {k: v for k, v in values.items() if k in chat_cols}
            col_sql = ", ".join(f'"{k}"' for k in filtered)
            ph = ", ".join("?" for _ in filtered)
            conn.execute(
                f"INSERT INTO chat ({col_sql}) VALUES ({ph})",
                tuple(filtered.values()),
            )
            msg_cols = _table_columns(conn, "chat_message")
            if msg_cols and messages_map:
                for mid, msg in messages_map.items():
                    if isinstance(msg, dict):
                        cls._insert_message_row(conn, msg_cols, chat_id, user_id, str(mid), msg, now_sec)
            conn.commit()
            row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            return _assemble_chat_with_history(conn, row) if row is not None else None

    @classmethod
    async def insert_new_chat(
        cls,
        *args: Any,
        internal_meta: Optional[dict[str, Any]] = None,
        timer_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._insert_new_chat_sync,
            *args,
            internal_meta=internal_meta,
            timer_at=timer_at,
        )

    @classmethod
    def _upsert_message_sync(
        cls,
        chat_id: str,
        message_id: str,
        message_patch: dict[str, Any],
    ) -> Optional[HostRecord]:
        if not chat_id or not message_id:
            return None
        clean_mid = _strip_chat_prefix(str(message_id), chat_id)
        composite_id = f"{chat_id}-{clean_mid}"
        patch = dict(message_patch or {})
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat") or not _table_exists(conn, "chat_message"):
                return None
            chat_row = conn.execute(
                "SELECT * FROM chat WHERE id = ? LIMIT 1",
                (chat_id,),
            ).fetchone()
            if chat_row is None:
                return None
            msg_cols = _table_columns(conn, "chat_message")
            existing = conn.execute(
                "SELECT * FROM chat_message WHERE chat_id = ? AND id IN (?, ?) LIMIT 1",
                (chat_id, composite_id, clean_mid),
            ).fetchone()
            if existing is not None:
                existing_id = str(existing["id"])
                updates: dict[str, Any] = {"updated_at": now_sec}
                if "role" in patch:
                    updates["role"] = patch["role"]
                if "parentId" in patch or "parent_id" in patch:
                    updates["parent_id"] = patch.get("parentId", patch.get("parent_id"))
                if "model" in patch or "model_id" in patch:
                    updates["model_id"] = patch.get("model", patch.get("model_id"))
                if "content" in patch:
                    updates["content"] = _json_dumps(patch["content"])
                if "output" in patch:
                    updates["output"] = _json_dumps(patch["output"]) if patch["output"] is not None else None
                if "done" in patch:
                    updates["done"] = 1 if patch["done"] else 0
                if "error" in patch:
                    updates["error"] = _json_dumps(patch["error"]) if patch["error"] is not None else None
                if "usage" in patch:
                    updates["usage"] = _json_dumps(patch["usage"]) if patch["usage"] is not None else None
                if "statusHistory" in patch or "status_history" in patch:
                    sh = patch.get("statusHistory", patch.get("status_history"))
                    updates["status_history"] = _json_dumps(sh) if sh is not None else None
                if "meta" in patch:
                    cur_meta = _json_loads(existing["meta"], {}) if "meta" in msg_cols else {}
                    if not isinstance(cur_meta, dict):
                        cur_meta = {}
                    if isinstance(patch["meta"], dict):
                        cur_meta.update(patch["meta"])
                    else:
                        cur_meta = patch["meta"]
                    updates["meta"] = _json_dumps(cur_meta) if cur_meta is not None else None
                if "files" in patch:
                    updates["files"] = _json_dumps(patch["files"]) if patch["files"] is not None else None
                if "sources" in patch:
                    updates["sources"] = _json_dumps(patch["sources"]) if patch["sources"] is not None else None
                if "embeds" in patch:
                    updates["embeds"] = _json_dumps(patch["embeds"]) if patch["embeds"] is not None else None
                if "contextSummary" in patch or "context_summary" in patch:
                    updates["context_summary"] = patch.get("contextSummary", patch.get("context_summary"))
                if "data" in msg_cols:
                    cur_data = _json_loads(existing["data"], {})
                    if not isinstance(cur_data, dict):
                        cur_data = {}
                    cur_data["id"] = clean_mid
                    for k, v in patch.items():
                        if k not in _CHAT_MESSAGE_DEDICATED_KEYS:
                            cur_data[k] = v
                    if not isinstance(cur_data.get("childrenIds"), list):
                        cur_data["childrenIds"] = []
                    updates["data"] = _json_dumps(cur_data)

                filtered = {k: v for k, v in updates.items() if k in msg_cols}
                set_sql = ", ".join(f'"{k}" = ?' for k in filtered)
                conn.execute(
                    f"UPDATE chat_message SET {set_sql} WHERE chat_id = ? AND id = ?",
                    [*filtered.values(), chat_id, existing_id],
                )
            else:
                cls._insert_message_row(
                    conn,
                    msg_cols,
                    chat_id,
                    str(patch.get("user_id") or chat_row["user_id"]),
                    clean_mid,
                    patch,
                    now_sec,
                )

            chat_cols = _table_columns(conn, "chat")
            chat_updates = {"updated_at": now_sec}
            if "current_message_id" in chat_cols:
                chat_updates["current_message_id"] = clean_mid
            set_chat = ", ".join(f'"{k}" = ?' for k in chat_updates)
            conn.execute(
                f"UPDATE chat SET {set_chat} WHERE id = ?",
                [*chat_updates.values(), chat_id],
            )
            conn.commit()
            updated_row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            return _assemble_chat_with_history(conn, updated_row) if updated_row is not None else None

    @classmethod
    async def upsert_message_to_chat_by_id_and_message_id(
        cls,
        chat_id: str,
        message_id: str,
        message_patch: dict[str, Any],
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._upsert_message_sync, chat_id, message_id, message_patch)

    @staticmethod
    def _update_chat_tags_by_id_sync(chat_id: str, tags: list[str], user: Any) -> Optional[HostRecord]:
        user_id = user.get("id") if isinstance(user, dict) else getattr(user, "id", None)
        if not chat_id or not user_id:
            return None
        clean_tags = [str(t).strip() for t in (tags or []) if isinstance(t, str) and t.strip()]
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return None
            row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            if row is None:
                return None
            meta = _extract_row_chat_meta(row)
            meta["tags"] = clean_tags
            conn.execute(
                "UPDATE chat SET meta = ?, updated_at = ? WHERE id = ?",
                (_json_dumps(meta), int(time.time()), chat_id),
            )
            HostTags._ensure_tags_exist_conn(conn, clean_tags, str(user_id))
            HostTags._delete_orphan_tags_for_user_conn(conn, str(user_id))
            conn.commit()
            updated = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            return _row_to_chat_record(updated, _extract_row_chat_dict(updated)) if updated is not None else None

    @classmethod
    async def update_chat_tags_by_id(cls, chat_id: str, tags: list[str], user: Any) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_chat_tags_by_id_sync, chat_id, tags, user)

    @staticmethod
    def _delete_chat_by_id_and_user_id_sync(chat_id: str, user_id: str) -> bool:
        if not chat_id or not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return False
            exists_row = conn.execute(
                "SELECT 1 FROM chat WHERE id = ? AND user_id = ? LIMIT 1",
                (chat_id, user_id),
            ).fetchone()
            if exists_row is None:
                return False
            if _table_exists(conn, "automation_run"):
                conn.execute("UPDATE automation_run SET chat_id = NULL WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "chat_message"):
                conn.execute("DELETE FROM chat_message WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "comment"):
                conn.execute(
                    "DELETE FROM comment WHERE resource_type = 'chat' AND resource_id = ?",
                    (chat_id,),
                )
            if _table_exists(conn, "chat_view_state"):
                conn.execute("DELETE FROM chat_view_state WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "shared_chat"):
                conn.execute("DELETE FROM shared_chat WHERE chat_id = ?", (chat_id,))
            cur = conn.execute(
                "DELETE FROM chat WHERE id = ? AND user_id = ?",
                (chat_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_chat_by_id_and_user_id(cls, chat_id: str, user_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_chat_by_id_and_user_id_sync, chat_id, user_id)

    @staticmethod
    def _get_chat_tasks_by_id_sync(chat_id: str) -> list[dict[str, Any]]:
        if not chat_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                cols = _table_columns(conn, "chat")
                if "tasks" not in cols:
                    return []
                row = conn.execute("SELECT tasks FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                if row is None or row["tasks"] is None:
                    return []
                tasks = _json_loads(row["tasks"], [])
                return tasks if isinstance(tasks, list) else []
        except FileNotFoundError:
            return []

    @classmethod
    async def get_chat_tasks_by_id(cls, chat_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(cls._get_chat_tasks_by_id_sync, chat_id)

    @staticmethod
    def update_chat_tasks_by_id_sync(
        chat_id: str,
        tasks: list[dict[str, Any]],
        db_path: Optional[str] = None,
    ) -> Optional[HostRecord]:
        if not chat_id:
            return None
        with open_webui_db(readonly=False, db_path=db_path) as conn:
            cols = _table_columns(conn, "chat")
            if "tasks" not in cols:
                return None
            cur = conn.execute(
                "UPDATE chat SET tasks = ?, updated_at = ? WHERE id = ?",
                (_json_dumps(list(tasks or [])), int(time.time()), chat_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return None
            conn.commit()
            row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            return _row_to_chat_record(row, _extract_row_chat_dict(row)) if row is not None else None

    @classmethod
    async def update_chat_tasks_by_id(cls, chat_id: str, tasks: list[dict[str, Any]]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls.update_chat_tasks_by_id_sync, chat_id, tasks)

    @staticmethod
    def _has_chat_access_conn(
        conn: sqlite3.Connection,
        chat_id: str,
        user: Any,
        permission: str = "read",
        chat: Any = None,
    ) -> bool:
        uid = user.get("id") if isinstance(user, dict) else getattr(user, "id", None)
        role = user.get("role") if isinstance(user, dict) else getattr(user, "role", "user")
        if not chat_id or not uid:
            return False
        uid_s = str(uid)
        if chat is None:
            if not _table_exists(conn, "chat"):
                return False
            row = conn.execute(
                "SELECT id, user_id, meta, folder_id FROM chat WHERE id = ? LIMIT 1",
                (chat_id,),
            ).fetchone()
            if row is None:
                return False
            owner_id = str(row["user_id"])
            meta = _extract_row_chat_meta(row)
            folder_id = row["folder_id"]
        else:
            owner_id = str(chat.get("user_id") if isinstance(chat, dict) else getattr(chat, "user_id", ""))
            raw_meta = chat.get("meta") if isinstance(chat, dict) else getattr(chat, "meta", {})
            meta = raw_meta if isinstance(raw_meta, dict) else {}
            folder_id = chat.get("folder_id") if isinstance(chat, dict) else getattr(chat, "folder_id", None)

        if owner_id == uid_s:
            return True
        admin_chat_access = _to_bool(os.environ.get("ENABLE_ADMIN_CHAT_ACCESS"), default=True)
        if str(role) == "admin" and permission == "read" and (admin_chat_access or is_internal_chat(meta)):
            return True
        if is_channel_chat(meta) and HostAccessGrants._has_access_conn(
            conn, uid_s, "echo_channel", chat_id, permission
        ):
            return True
        if _table_exists(conn, "shared_chat"):
            s_row = conn.execute(
                "SELECT chat FROM shared_chat WHERE chat_id = ? LIMIT 1",
                (chat_id,),
            ).fetchone()
            if s_row is not None:
                s_chat = _json_loads(s_row["chat"], {})
                if isinstance(s_chat, dict) and s_chat.get("share_mode") == "continue":
                    if HostAccessGrants._has_access_conn(conn, uid_s, "shared_chat", chat_id, "read"):
                        return True
        if folder_id and _table_exists(conn, "folder"):
            f_row = conn.execute(
                "SELECT id, user_id, data FROM folder WHERE id = ? LIMIT 1",
                (folder_id,),
            ).fetchone()
            if f_row is not None:
                f_data = _json_loads(f_row["data"], {})
                share_mode = f_data.get("share_mode") if isinstance(f_data, dict) else None
                if permission == "read" or share_mode == "continue":
                    if str(f_row["user_id"]) == uid_s or HostAccessGrants._has_access_conn(
                        conn, uid_s, "folder", str(f_row["id"]), "read"
                    ):
                        return True
        return False

    @classmethod
    def _has_chat_access_sync(
        cls,
        chat_id: str,
        user: Any,
        permission: str = "read",
        chat: Any = None,
    ) -> bool:
        try:
            with open_webui_db(readonly=True) as conn:
                return cls._has_chat_access_conn(conn, chat_id, user, permission, chat)
        except FileNotFoundError:
            return False

    @classmethod
    async def has_chat_access(
        cls,
        chat_id: str,
        user: Any,
        permission: str = "read",
        chat: Any = None,
    ) -> bool:
        return await asyncio.to_thread(cls._has_chat_access_sync, chat_id, user, permission, chat)

    @classmethod
    def _get_accessible_chat_by_id_sync(
        cls,
        chat_id: str,
        user: Any,
        permission: str = "read",
    ) -> Optional[HostRecord]:
        if not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return None
                row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                if row is None:
                    return None
                if not cls._has_chat_access_conn(conn, chat_id, user, permission, None):
                    return None
                return _assemble_chat_with_history(conn, row)
        except FileNotFoundError:
            return None

    @classmethod
    async def get_accessible_chat_by_id(
        cls,
        chat_id: str,
        user: Any,
        permission: str = "read",
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_accessible_chat_by_id_sync, chat_id, user, permission)

    @staticmethod
    def _delete_chat_by_id_sync(chat_id: str) -> bool:
        if not chat_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return False
            exists_row = conn.execute("SELECT 1 FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            if exists_row is None:
                return False
            if _table_exists(conn, "automation_run"):
                ar_cols = _table_columns(conn, "automation_run")
                if "status" in ar_cols and "error" in ar_cols:
                    conn.execute(
                        "UPDATE automation_run SET status = 'error', error = 'Target chat was deleted.', chat_id = NULL "
                        "WHERE chat_id = ? AND status = 'queued'",
                        (chat_id,),
                    )
                conn.execute("UPDATE automation_run SET chat_id = NULL WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "chat_file"):
                conn.execute("DELETE FROM chat_file WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "chat_message"):
                conn.execute("DELETE FROM chat_message WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "comment"):
                conn.execute(
                    "DELETE FROM comment WHERE resource_type = 'chat' AND resource_id = ?",
                    (chat_id,),
                )
            if _table_exists(conn, "chat_view_state"):
                conn.execute("DELETE FROM chat_view_state WHERE chat_id = ?", (chat_id,))
            if _table_exists(conn, "shared_chat"):
                conn.execute("DELETE FROM shared_chat WHERE chat_id = ?", (chat_id,))
            cur = conn.execute("DELETE FROM chat WHERE id = ?", (chat_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_chat_by_id(cls, chat_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_chat_by_id_sync, chat_id)

    @staticmethod
    def _get_chat_list_by_chat_ids_sync(
        chat_ids: list[str] | set[str] | tuple[str, ...],
        skip: int = 0,
        limit: int = 50,
    ) -> list[HostRecord]:
        clean_ids = [str(cid) for cid in (chat_ids or []) if cid]
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                rows: list[sqlite3.Row] = []
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows.extend(
                        conn.execute(
                            f"SELECT * FROM chat WHERE id IN ({ph}) AND (archived = 0 OR archived IS NULL)",
                            chunk,
                        ).fetchall()
                    )
                filtered = [
                    r for r in rows if not is_internal_chat(_extract_row_chat_meta(r))
                ]
                filtered.sort(key=lambda r: (-_to_seconds(r["updated_at"]), str(r["id"])))
                sliced = filtered[skip : skip + limit] if limit is not None else filtered[skip:]
                return [_row_to_chat_record(r, _without_history(_extract_row_chat_dict(r))) for r in sliced]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_chat_list_by_chat_ids(
        cls,
        chat_ids: list[str] | set[str] | tuple[str, ...],
        skip: int = 0,
        limit: int = 50,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_chat_list_by_chat_ids_sync, chat_ids, skip, limit)

    @staticmethod
    def _list_user_channel_chats_sync(user_id: str, limit: int = 200) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM chat WHERE (archived = 0 OR archived IS NULL) "
                    "ORDER BY updated_at DESC, id ASC"
                ).fetchall()
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                out: list[HostRecord] = []
                for r in rows:
                    meta = _extract_row_chat_meta(r)
                    if not is_channel_chat(meta):
                        continue
                    cid = str(r["id"])
                    if str(r["user_id"]) == user_id or HostAccessGrants._has_access_conn(
                        conn, user_id, "echo_channel", cid, "read", gids
                    ):
                        out.append(_row_to_chat_record(r, _without_history(_extract_row_chat_dict(r))))
                        if limit and len(out) >= limit:
                            break
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def list_user_channel_chats(cls, user_id: str, limit: int = 200) -> list[HostRecord]:
        return await asyncio.to_thread(cls._list_user_channel_chats_sync, user_id, limit)

    @staticmethod
    def _update_chat_meta_atomic_sync(
        chat_id: str,
        mutator: Callable[[dict[str, Any]], Optional[dict[str, Any]]],
        *,
        touch: bool = True,
    ) -> Optional[HostRecord]:
        if not chat_id:
            return None
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return None
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    return None
                meta = _extract_row_chat_meta(row)
                res_meta = mutator(copy.deepcopy(meta))
                new_meta = res_meta if isinstance(res_meta, dict) else meta
                if touch:
                    conn.execute(
                        "UPDATE chat SET meta = ?, updated_at = ? WHERE id = ?",
                        (_json_dumps(new_meta), int(time.time()), chat_id),
                    )
                else:
                    conn.execute(
                        "UPDATE chat SET meta = ? WHERE id = ?",
                        (_json_dumps(new_meta), chat_id),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            updated = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            return _row_to_chat_record(updated, _extract_row_chat_dict(updated)) if updated is not None else None

    @classmethod
    async def update_chat_meta_atomic(
        cls,
        chat_id: str,
        mutator: Callable[[dict[str, Any]], Optional[dict[str, Any]]],
        *,
        touch: bool = True,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_chat_meta_atomic_sync, chat_id, mutator, touch=touch)

    @staticmethod
    def upsert_message_to_history(
        history: Optional[dict[str, Any]],
        message_id: str,
        message: dict[str, Any],
    ) -> dict[str, Any]:
        hist = copy.deepcopy(history) if isinstance(history, dict) else {}
        messages = hist.get("messages")
        if not isinstance(messages, dict):
            messages = {}
            hist["messages"] = messages
        existing = messages.get(message_id)
        merged = dict(existing) if isinstance(existing, dict) else {}
        incoming = dict(message or {})
        if "meta" in incoming and isinstance(incoming["meta"], dict) and isinstance(merged.get("meta"), dict):
            meta_merged = dict(merged["meta"])
            meta_merged.update(incoming["meta"])
            incoming["meta"] = meta_merged
        if incoming.get("parentId") is None and merged.get("parentId") is not None:
            incoming["parentId"] = merged["parentId"]
        merged.update(incoming)
        merged["id"] = message_id
        if not isinstance(merged.get("childrenIds"), list):
            merged["childrenIds"] = []
        messages[message_id] = merged
        hist["currentId"] = message_id
        parent_id = merged.get("parentId")
        if parent_id and isinstance(messages.get(parent_id), dict):
            parent = messages[parent_id]
            children = list(parent.get("childrenIds") or [])
            if message_id not in children:
                children.append(message_id)
            parent["childrenIds"] = children
        return hist

    @classmethod
    def _append_message_to_chat_history_atomic_sync(
        cls,
        chat_id: str,
        message_id: str,
        msg: dict[str, Any],
        user_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        if not chat_id or not message_id:
            return None
        clean_mid = _strip_chat_prefix(str(message_id), chat_id)
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return None
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            try:
                chat_row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                if chat_row is None:
                    conn.execute("ROLLBACK")
                    return None
                chat_cols = _table_columns(conn, "chat")
                msg_cols = _table_columns(conn, "chat_message")
                raw_chat = _extract_row_chat_dict(chat_row)
                current_raw = chat_row["current_message_id"] if "current_message_id" in chat_cols else None
                current_id = _strip_chat_prefix(str(current_raw), chat_id) if current_raw else None
                req_parent_raw = (msg or {}).get("parentId") if "parentId" in (msg or {}) else (msg or {}).get("parent_id")
                requested_parent = _strip_chat_prefix(str(req_parent_raw), chat_id) if req_parent_raw else None

                hist_msgs: dict[str, dict[str, Any]] = {}
                msg_rows_by_id: dict[str, sqlite3.Row] = {}
                if msg_cols:
                    lookup_ids = list({x for x in (clean_mid, requested_parent, current_id) if x})
                    for lid in lookup_ids:
                        found = conn.execute(
                            "SELECT * FROM chat_message WHERE chat_id = ? AND id IN (?, ?) LIMIT 1",
                            (chat_id, f"{chat_id}-{lid}", lid),
                        ).fetchone()
                        if found is not None:
                            hist_msgs[lid] = _row_to_message_dict(found)
                            msg_rows_by_id[lid] = found

                parent_id = requested_parent
                if parent_id is None:
                    if current_id and current_id in hist_msgs:
                        parent_id = current_id
                elif parent_id not in hist_msgs:
                    parent_id = current_id if (current_id and current_id in hist_msgs) else None

                msg_payload = {**dict(msg or {}), "id": clean_mid, "parentId": parent_id}
                hist = cls.upsert_message_to_history(
                    {"messages": hist_msgs, "currentId": current_id},
                    clean_mid,
                    msg_payload,
                )
                saved_msg = hist["messages"][clean_mid]
                eff_uid = str(user_id or saved_msg.get("user_id") or chat_row["user_id"])
                if msg_cols:
                    cls._insert_message_row(
                        conn,
                        msg_cols,
                        chat_id,
                        eff_uid,
                        clean_mid,
                        saved_msg,
                        now_sec,
                    )
                    if parent_id and parent_id in hist["messages"]:
                        parent_msg = hist["messages"][parent_id]
                        parent_row = msg_rows_by_id.get(parent_id)
                        parent_uid = (
                            str(parent_msg.get("user_id"))
                            if parent_msg.get("user_id")
                            else (
                                str(parent_row["user_id"])
                                if parent_row is not None and "user_id" in msg_cols
                                else eff_uid
                            )
                        )
                        cls._insert_message_row(
                            conn,
                            msg_cols,
                            chat_id,
                            parent_uid,
                            parent_id,
                            parent_msg,
                            now_sec,
                        )
                clean_chat = _without_history(raw_chat)
                clean_chat.pop("messages", None)
                chat_upd: dict[str, Any] = {
                    "chat": _json_dumps(clean_chat),
                    "updated_at": now_sec,
                }
                if "current_message_id" in chat_cols:
                    chat_upd["current_message_id"] = hist.get("currentId")
                set_sql = ", ".join(f'"{k}" = ?' for k in chat_upd)
                conn.execute(f"UPDATE chat SET {set_sql} WHERE id = ?", [*chat_upd.values(), chat_id])
                conn.execute("COMMIT")

                turn_messages = {clean_mid: dict(saved_msg)}
                if parent_id and parent_id in hist["messages"]:
                    turn_messages[parent_id] = dict(hist["messages"][parent_id])
                return {
                    "currentId": hist.get("currentId"),
                    "messages": turn_messages,
                    "parentId": parent_id,
                    "saved_message": saved_msg,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise

    @classmethod
    async def append_message_to_chat_history_atomic(
        cls,
        chat_id: str,
        message_id: str,
        msg: dict[str, Any],
        user_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(
            cls._append_message_to_chat_history_atomic_sync,
            chat_id,
            message_id,
            msg,
            user_id,
        )

    @staticmethod
    def _get_message_by_id_and_message_id_sync(chat_id: str, message_id: str) -> Optional[dict[str, Any]]:
        if not chat_id or not message_id:
            return None
        clean_mid = _strip_chat_prefix(str(message_id), chat_id)
        try:
            with open_webui_db(readonly=True) as conn:
                if _table_exists(conn, "chat_message"):
                    row = conn.execute(
                        "SELECT * FROM chat_message WHERE chat_id = ? AND id IN (?, ?) LIMIT 1",
                        (chat_id, f"{chat_id}-{clean_mid}", clean_mid),
                    ).fetchone()
                    if row is not None:
                        return _row_to_message_dict(row)
                if _table_exists(conn, "chat"):
                    c_row = conn.execute("SELECT chat FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                    if c_row is not None:
                        c_data = _extract_row_chat_dict(c_row)
                        hist = c_data.get("history")
                        msgs = hist.get("messages") if isinstance(hist, dict) else None
                        if isinstance(msgs, dict):
                            found = msgs.get(clean_mid) or msgs.get(message_id)
                            if isinstance(found, dict):
                                return copy.deepcopy(found)
                return None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_message_by_id_and_message_id(cls, chat_id: str, message_id: str) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._get_message_by_id_and_message_id_sync, chat_id, message_id)

    @staticmethod
    def _detach_files_from_chat_sync(chat_id: str, file_ids: list[str] | set[str]) -> list[str]:
        targets = {str(fid) for fid in (file_ids or []) if fid}
        if not chat_id or not targets:
            return []
        detached: set[str] = set()
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return []
            if _table_exists(conn, "chat_file"):
                for fid in targets:
                    cur = conn.execute(
                        "DELETE FROM chat_file WHERE chat_id = ? AND file_id = ?",
                        (chat_id, fid),
                    )
                    if cur.rowcount > 0:
                        detached.add(fid)
            row = conn.execute("SELECT chat FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
            if row is not None:
                chat_data = _extract_row_chat_dict(row)
                raw_files = chat_data.get("files")
                if isinstance(raw_files, list):
                    kept: list[Any] = []
                    for entry in raw_files:
                        fid = str(entry.get("id") or "") if isinstance(entry, dict) else str(entry or "")
                        if fid in targets:
                            detached.add(fid)
                        else:
                            kept.append(entry)
                    if len(kept) != len(raw_files):
                        chat_data["files"] = kept
                        conn.execute(
                            "UPDATE chat SET chat = ?, updated_at = ? WHERE id = ?",
                            (_json_dumps(chat_data), int(time.time()), chat_id),
                        )
            conn.commit()
        return sorted(detached)

    @classmethod
    async def detach_files_from_chat(cls, chat_id: str, file_ids: list[str] | set[str]) -> list[str]:
        return await asyncio.to_thread(cls._detach_files_from_chat_sync, chat_id, file_ids)


# =============================================================================
# Maintenance DDL SQLite
# =============================================================================

_WEBUI_FILE_INDEX_DDLS: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS ix_file_created_at_id ON file (created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_file_user_id_created_at_id ON file (user_id, created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_file_updated_at_id ON file (updated_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_file_user_id_updated_at_id ON file (user_id, updated_at DESC, id DESC)",
)

# Ordre strict respectant les clés étrangères (chat et file avant chat_message, chat_file, shared_chat).
# Les colonnes d'altération excluent UNIQUE / PRIMARY KEY et portent un DEFAULT sur chaque NOT NULL.
_WEBUI_TABLE_SPECS: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "config",
        """CREATE TABLE IF NOT EXISTS config (
            key TEXT PRIMARY KEY NOT NULL,
            value TEXT NOT NULL,
            updated_at INTEGER
        )""",
        (
            ("value", "TEXT NOT NULL DEFAULT '{}'"),
            ("updated_at", "INTEGER"),
        ),
    ),
    (
        "user",
        """CREATE TABLE IF NOT EXISTS "user" (
            id TEXT PRIMARY KEY NOT NULL,
            email TEXT UNIQUE,
            username TEXT,
            role TEXT DEFAULT 'pending',
            name TEXT NOT NULL DEFAULT '',
            profile_image_url TEXT,
            profile_banner_image_url TEXT,
            bio TEXT,
            gender TEXT,
            date_of_birth TEXT,
            timezone TEXT,
            presence_state TEXT,
            status_emoji TEXT,
            status_message TEXT,
            status_expires_at INTEGER,
            info TEXT,
            variables TEXT,
            settings TEXT,
            oauth TEXT,
            scim TEXT,
            last_active_at INTEGER,
            updated_at INTEGER,
            created_at INTEGER
        )""",
        (
            ("email", "TEXT"),
            ("username", "TEXT"),
            ("role", "TEXT DEFAULT 'pending'"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("profile_image_url", "TEXT"),
            ("profile_banner_image_url", "TEXT"),
            ("bio", "TEXT"),
            ("gender", "TEXT"),
            ("date_of_birth", "TEXT"),
            ("timezone", "TEXT"),
            ("presence_state", "TEXT"),
            ("status_emoji", "TEXT"),
            ("status_message", "TEXT"),
            ("status_expires_at", "INTEGER"),
            ("info", "TEXT"),
            ("variables", "TEXT"),
            ("settings", "TEXT"),
            ("oauth", "TEXT"),
            ("scim", "TEXT"),
            ("last_active_at", "INTEGER"),
            ("updated_at", "INTEGER"),
            ("created_at", "INTEGER"),
        ),
    ),
    (
        "auth",
        """CREATE TABLE IF NOT EXISTS auth (
            id TEXT PRIMARY KEY NOT NULL,
            email TEXT,
            password TEXT,
            active INTEGER DEFAULT 1,
            mfa TEXT,
            session_stamp TEXT
        )""",
        (
            ("email", "TEXT"),
            ("password", "TEXT"),
            ("active", "INTEGER DEFAULT 1"),
            ("mfa", "TEXT"),
            ("session_stamp", "TEXT"),
        ),
    ),
    (
        "auth_session",
        """CREATE TABLE IF NOT EXISTS auth_session (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT,
            refresh_token_id TEXT,
            data TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )""",
        (
            ("user_id", "TEXT"),
            ("refresh_token_id", "TEXT"),
            ("data", "TEXT NOT NULL DEFAULT '{}'"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
            ("expires_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "oauth_session",
        """CREATE TABLE IF NOT EXISTS oauth_session (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            token TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )""",
        (
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("provider", "TEXT NOT NULL DEFAULT ''"),
            ("token", "TEXT NOT NULL DEFAULT '{}'"),
            ("expires_at", "INTEGER NOT NULL DEFAULT 0"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "api_key",
        """CREATE TABLE IF NOT EXISTS api_key (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT NOT NULL,
            key TEXT NOT NULL UNIQUE,
            data TEXT,
            expires_at INTEGER,
            last_used_at INTEGER,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )""",
        (
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("key", "TEXT NOT NULL DEFAULT ''"),
            ("data", "TEXT"),
            ("expires_at", "INTEGER"),
            ("last_used_at", "INTEGER"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "access_grant",
        """CREATE TABLE IF NOT EXISTS access_grant (
            id TEXT PRIMARY KEY NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            principal_type TEXT NOT NULL,
            principal_id TEXT NOT NULL,
            permission TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            CONSTRAINT uq_access_grant_grant UNIQUE(resource_type, resource_id, principal_type, principal_id, permission)
        )""",
        (
            ("resource_type", "TEXT NOT NULL DEFAULT ''"),
            ("resource_id", "TEXT NOT NULL DEFAULT ''"),
            ("principal_type", "TEXT NOT NULL DEFAULT ''"),
            ("principal_id", "TEXT NOT NULL DEFAULT ''"),
            ("permission", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "chat",
        """CREATE TABLE IF NOT EXISTS chat (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT,
            title TEXT,
            chat TEXT,
            created_at INTEGER,
            updated_at INTEGER,
            share_id TEXT UNIQUE,
            archived INTEGER DEFAULT 0,
            pinned INTEGER DEFAULT 0,
            meta TEXT DEFAULT '{}',
            variables TEXT,
            folder_id TEXT,
            tasks TEXT,
            summary TEXT,
            current_message_id TEXT,
            last_read_at INTEGER,
            timer_at INTEGER
        )""",
        (
            ("user_id", "TEXT"),
            ("title", "TEXT"),
            ("chat", "TEXT"),
            ("created_at", "INTEGER"),
            ("updated_at", "INTEGER"),
            ("share_id", "TEXT"),
            ("archived", "INTEGER DEFAULT 0"),
            ("pinned", "INTEGER DEFAULT 0"),
            ("meta", "TEXT DEFAULT '{}'"),
            ("variables", "TEXT"),
            ("folder_id", "TEXT"),
            ("tasks", "TEXT"),
            ("summary", "TEXT"),
            ("current_message_id", "TEXT"),
            ("last_read_at", "INTEGER"),
            ("timer_at", "INTEGER"),
        ),
    ),
    (
        "file",
        """CREATE TABLE IF NOT EXISTS file (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT,
            hash TEXT,
            filename TEXT,
            path TEXT,
            data TEXT,
            meta TEXT,
            created_at INTEGER,
            updated_at INTEGER
        )""",
        (
            ("user_id", "TEXT"),
            ("hash", "TEXT"),
            ("filename", "TEXT"),
            ("path", "TEXT"),
            ("data", "TEXT"),
            ("meta", "TEXT"),
            ("created_at", "INTEGER"),
            ("updated_at", "INTEGER"),
        ),
    ),
    (
        "chat_message",
        """CREATE TABLE IF NOT EXISTS chat_message (
            id TEXT PRIMARY KEY NOT NULL,
            chat_id TEXT NOT NULL REFERENCES chat(id) ON DELETE CASCADE,
            user_id TEXT,
            role TEXT NOT NULL,
            parent_id TEXT,
            content TEXT,
            output TEXT,
            model_id TEXT,
            files TEXT,
            sources TEXT,
            embeds TEXT,
            meta TEXT,
            done INTEGER,
            status_history TEXT,
            error TEXT,
            usage TEXT,
            context_summary TEXT,
            data TEXT,
            created_at INTEGER,
            updated_at INTEGER
        )""",
        (
            ("chat_id", "TEXT NOT NULL DEFAULT ''"),
            ("user_id", "TEXT"),
            ("role", "TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "TEXT"),
            ("content", "TEXT"),
            ("output", "TEXT"),
            ("model_id", "TEXT"),
            ("files", "TEXT"),
            ("sources", "TEXT"),
            ("embeds", "TEXT"),
            ("meta", "TEXT"),
            ("done", "INTEGER"),
            ("status_history", "TEXT"),
            ("error", "TEXT"),
            ("usage", "TEXT"),
            ("context_summary", "TEXT"),
            ("data", "TEXT"),
            ("created_at", "INTEGER"),
            ("updated_at", "INTEGER"),
        ),
    ),
    (
        "chat_file",
        """CREATE TABLE IF NOT EXISTS chat_file (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT NOT NULL,
            chat_id TEXT NOT NULL REFERENCES chat(id) ON DELETE CASCADE,
            message_id TEXT,
            file_id TEXT NOT NULL REFERENCES file(id) ON DELETE CASCADE,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            CONSTRAINT uq_chat_file_chat_file UNIQUE(chat_id, file_id)
        )""",
        (
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("chat_id", "TEXT NOT NULL DEFAULT ''"),
            ("message_id", "TEXT"),
            ("file_id", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "chat_view_state",
        """CREATE TABLE IF NOT EXISTS chat_view_state (
            user_id TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            state TEXT NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (user_id, chat_id)
        )""",
        (
            ("state", "TEXT NOT NULL DEFAULT '{}'"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "shared_chat",
        """CREATE TABLE IF NOT EXISTS shared_chat (
            id TEXT PRIMARY KEY NOT NULL,
            chat_id TEXT NOT NULL REFERENCES chat(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            title TEXT,
            chat TEXT,
            created_at INTEGER,
            updated_at INTEGER
        )""",
        (
            ("chat_id", "TEXT NOT NULL DEFAULT ''"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("title", "TEXT"),
            ("chat", "TEXT"),
            ("created_at", "INTEGER"),
            ("updated_at", "INTEGER"),
        ),
    ),
    (
        "folder",
        """CREATE TABLE IF NOT EXISTS folder (
            id TEXT PRIMARY KEY NOT NULL,
            parent_id TEXT,
            user_id TEXT,
            name TEXT,
            items TEXT,
            meta TEXT,
            data TEXT,
            is_expanded INTEGER DEFAULT 0,
            created_at INTEGER,
            updated_at INTEGER
        )""",
        (
            ("parent_id", "TEXT"),
            ("user_id", "TEXT"),
            ("name", "TEXT"),
            ("items", "TEXT"),
            ("meta", "TEXT"),
            ("data", "TEXT"),
            ("is_expanded", "INTEGER DEFAULT 0"),
            ("created_at", "INTEGER"),
            ("updated_at", "INTEGER"),
        ),
    ),
    (
        "tag",
        """CREATE TABLE IF NOT EXISTS tag (
            id TEXT NOT NULL,
            name TEXT,
            user_id TEXT NOT NULL,
            meta TEXT,
            PRIMARY KEY (id, user_id)
        )""",
        (
            ("name", "TEXT"),
            ("meta", "TEXT"),
        ),
    ),
    (
        "model",
        """CREATE TABLE IF NOT EXISTS model (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT,
            base_model_id TEXT,
            name TEXT,
            params TEXT,
            meta TEXT,
            version_id TEXT,
            is_active INTEGER DEFAULT 1,
            updated_at INTEGER,
            created_at INTEGER
        )""",
        (
            ("user_id", "TEXT"),
            ("base_model_id", "TEXT"),
            ("name", "TEXT"),
            ("params", "TEXT"),
            ("meta", "TEXT"),
            ("version_id", "TEXT"),
            ("is_active", "INTEGER DEFAULT 1"),
            ("updated_at", "INTEGER"),
            ("created_at", "INTEGER"),
        ),
    ),
    (
        "model_history",
        """CREATE TABLE IF NOT EXISTS model_history (
            id TEXT PRIMARY KEY NOT NULL,
            model_id TEXT NOT NULL,
            parent_id TEXT,
            snapshot TEXT NOT NULL,
            user_id TEXT NOT NULL,
            commit_message TEXT,
            created_at INTEGER NOT NULL
        )""",
        (
            ("model_id", "TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "TEXT"),
            ("snapshot", "TEXT NOT NULL DEFAULT '{}'"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("commit_message", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "function",
        """CREATE TABLE IF NOT EXISTS function (
            id TEXT PRIMARY KEY NOT NULL,
            version_id TEXT,
            user_id TEXT,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            content TEXT,
            meta TEXT,
            valves TEXT,
            is_active INTEGER DEFAULT 0,
            is_global INTEGER,
            updated_at INTEGER,
            created_at INTEGER
        )""",
        (
            ("version_id", "TEXT"),
            ("user_id", "TEXT"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("type", "TEXT NOT NULL DEFAULT ''"),
            ("content", "TEXT"),
            ("meta", "TEXT"),
            ("valves", "TEXT"),
            ("is_active", "INTEGER DEFAULT 0"),
            ("is_global", "INTEGER"),
            ("updated_at", "INTEGER"),
            ("created_at", "INTEGER"),
        ),
    ),
    (
        "function_history",
        """CREATE TABLE IF NOT EXISTS function_history (
            id TEXT PRIMARY KEY NOT NULL,
            function_id TEXT NOT NULL,
            parent_id TEXT,
            snapshot TEXT NOT NULL,
            user_id TEXT NOT NULL,
            commit_message TEXT,
            created_at INTEGER NOT NULL
        )""",
        (
            ("function_id", "TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "TEXT"),
            ("snapshot", "TEXT NOT NULL DEFAULT '{}'"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("commit_message", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "tool",
        """CREATE TABLE IF NOT EXISTS tool (
            id TEXT PRIMARY KEY NOT NULL,
            version_id TEXT,
            user_id TEXT,
            name TEXT,
            content TEXT,
            specs TEXT,
            meta TEXT,
            valves TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            updated_at INTEGER NOT NULL,
            created_at INTEGER
        )""",
        (
            ("version_id", "TEXT"),
            ("user_id", "TEXT"),
            ("name", "TEXT"),
            ("content", "TEXT"),
            ("specs", "TEXT"),
            ("meta", "TEXT"),
            ("valves", "TEXT"),
            ("is_active", "INTEGER NOT NULL DEFAULT 1"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
            ("created_at", "INTEGER"),
        ),
    ),
    (
        "tool_history",
        """CREATE TABLE IF NOT EXISTS tool_history (
            id TEXT PRIMARY KEY NOT NULL,
            tool_id TEXT NOT NULL,
            parent_id TEXT,
            snapshot TEXT NOT NULL,
            user_id TEXT NOT NULL,
            commit_message TEXT,
            created_at INTEGER NOT NULL
        )""",
        (
            ("tool_id", "TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "TEXT"),
            ("snapshot", "TEXT NOT NULL DEFAULT '{}'"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("commit_message", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "prompt",
        """CREATE TABLE IF NOT EXISTS prompt (
            id TEXT PRIMARY KEY NOT NULL,
            command TEXT UNIQUE,
            user_id TEXT,
            name TEXT,
            content TEXT,
            data TEXT,
            meta TEXT,
            tags TEXT,
            is_active INTEGER DEFAULT 1,
            version_id TEXT,
            created_at INTEGER,
            updated_at INTEGER
        )""",
        (
            ("command", "TEXT"),
            ("user_id", "TEXT"),
            ("name", "TEXT"),
            ("content", "TEXT"),
            ("data", "TEXT"),
            ("meta", "TEXT"),
            ("tags", "TEXT"),
            ("is_active", "INTEGER DEFAULT 1"),
            ("version_id", "TEXT"),
            ("created_at", "INTEGER"),
            ("updated_at", "INTEGER"),
        ),
    ),
    (
        "prompt_history",
        """CREATE TABLE IF NOT EXISTS prompt_history (
            id TEXT PRIMARY KEY NOT NULL,
            prompt_id TEXT NOT NULL,
            parent_id TEXT,
            snapshot TEXT NOT NULL,
            user_id TEXT NOT NULL,
            commit_message TEXT,
            created_at INTEGER NOT NULL
        )""",
        (
            ("prompt_id", "TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "TEXT"),
            ("snapshot", "TEXT NOT NULL DEFAULT '{}'"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("commit_message", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "notification",
        """CREATE TABLE IF NOT EXISTS notification (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_key TEXT NOT NULL,
            actor_type TEXT NOT NULL CHECK(actor_type IN ('user', 'system')),
            actor_id TEXT,
            resource_type TEXT,
            resource_id TEXT,
            object_type TEXT,
            object_id TEXT,
            data TEXT NOT NULL,
            seen_at INTEGER,
            read_at INTEGER,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            CONSTRAINT uq_notification_occurrence UNIQUE(user_id, event_key),
            CONSTRAINT ck_notification_resource CHECK((resource_type IS NULL) = (resource_id IS NULL)),
            CONSTRAINT ck_notification_object CHECK((object_type IS NULL) = (object_id IS NULL))
        )""",
        (
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("event_type", "TEXT NOT NULL DEFAULT ''"),
            ("event_key", "TEXT NOT NULL DEFAULT ''"),
            ("actor_type", "TEXT NOT NULL DEFAULT 'system'"),
            ("actor_id", "TEXT"),
            ("resource_type", "TEXT"),
            ("resource_id", "TEXT"),
            ("object_type", "TEXT"),
            ("object_id", "TEXT"),
            ("data", "TEXT NOT NULL DEFAULT '{}'"),
            ("seen_at", "INTEGER"),
            ("read_at", "INTEGER"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "automation",
        """CREATE TABLE IF NOT EXISTS automation (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT NOT NULL,
            folder_id TEXT,
            name TEXT NOT NULL,
            data TEXT NOT NULL,
            meta TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            last_run_at INTEGER,
            next_run_at INTEGER,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )""",
        (
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("folder_id", "TEXT"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("data", "TEXT NOT NULL DEFAULT '{}'"),
            ("meta", "TEXT"),
            ("is_active", "INTEGER NOT NULL DEFAULT 1"),
            ("last_run_at", "INTEGER"),
            ("next_run_at", "INTEGER"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "automation_run",
        """CREATE TABLE IF NOT EXISTS automation_run (
            id TEXT PRIMARY KEY NOT NULL,
            automation_id TEXT NOT NULL,
            chat_id TEXT,
            status TEXT NOT NULL,
            error TEXT,
            created_at INTEGER NOT NULL
        )""",
        (
            ("automation_id", "TEXT NOT NULL DEFAULT ''"),
            ("chat_id", "TEXT"),
            ("status", "TEXT NOT NULL DEFAULT ''"),
            ("error", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "calendar",
        """CREATE TABLE IF NOT EXISTS calendar (
            id TEXT PRIMARY KEY NOT NULL,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            color TEXT,
            is_default INTEGER NOT NULL DEFAULT 0,
            data TEXT,
            meta TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )""",
        (
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("color", "TEXT"),
            ("is_default", "INTEGER NOT NULL DEFAULT 0"),
            ("data", "TEXT"),
            ("meta", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "calendar_event",
        """CREATE TABLE IF NOT EXISTS calendar_event (
            id TEXT PRIMARY KEY NOT NULL,
            calendar_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            start_at INTEGER NOT NULL,
            end_at INTEGER,
            all_day INTEGER NOT NULL DEFAULT 0,
            rrule TEXT,
            color TEXT,
            location TEXT,
            data TEXT,
            meta TEXT,
            is_cancelled INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )""",
        (
            ("calendar_id", "TEXT NOT NULL DEFAULT ''"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("description", "TEXT"),
            ("start_at", "INTEGER NOT NULL DEFAULT 0"),
            ("end_at", "INTEGER"),
            ("all_day", "INTEGER NOT NULL DEFAULT 0"),
            ("rrule", "TEXT"),
            ("color", "TEXT"),
            ("location", "TEXT"),
            ("data", "TEXT"),
            ("meta", "TEXT"),
            ("is_cancelled", "INTEGER NOT NULL DEFAULT 0"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
    (
        "calendar_event_attendee",
        """CREATE TABLE IF NOT EXISTS calendar_event_attendee (
            id TEXT PRIMARY KEY NOT NULL,
            event_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            meta TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            CONSTRAINT uq_event_attendee UNIQUE(event_id, user_id)
        )""",
        (
            ("event_id", "TEXT NOT NULL DEFAULT ''"),
            ("user_id", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'pending'"),
            ("meta", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ),
    ),
)

_WEBUI_INDEX_DDLS: tuple[str, ...] = (
    # auth_session
    "CREATE INDEX IF NOT EXISTS idx_auth_session_user ON auth_session (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_auth_session_expires ON auth_session (expires_at)",
    # oauth_session
    "CREATE INDEX IF NOT EXISTS idx_oauth_session_user_id ON oauth_session (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_session_expires_at ON oauth_session (expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_session_user_provider ON oauth_session (user_id, provider)",
    # access_grant
    "CREATE INDEX IF NOT EXISTS idx_access_grant_resource ON access_grant (resource_type, resource_id)",
    "CREATE INDEX IF NOT EXISTS idx_access_grant_principal ON access_grant (principal_type, principal_id)",
    # chat
    "CREATE INDEX IF NOT EXISTS ix_chat_user_id ON chat (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_chat_created_at ON chat (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_chat_updated_at ON chat (updated_at)",
    "CREATE INDEX IF NOT EXISTS folder_id_idx ON chat (folder_id)",
    "CREATE INDEX IF NOT EXISTS user_id_pinned_idx ON chat (user_id, pinned)",
    "CREATE INDEX IF NOT EXISTS user_id_archived_idx ON chat (user_id, archived)",
    "CREATE INDEX IF NOT EXISTS updated_at_user_id_idx ON chat (updated_at, user_id)",
    "CREATE INDEX IF NOT EXISTS folder_id_user_id_idx ON chat (folder_id, user_id)",
    "CREATE INDEX IF NOT EXISTS user_id_updated_at_id_idx ON chat (user_id, updated_at DESC, id)",
    "CREATE INDEX IF NOT EXISTS timer_at_idx ON chat (timer_at) WHERE timer_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS user_id_timer_at_idx ON chat (user_id, timer_at) WHERE timer_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS user_id_folder_unread_idx ON chat (user_id, folder_id, archived, updated_at, last_read_at, id)",
    # chat_message
    "CREATE INDEX IF NOT EXISTS ix_chat_message_chat_id ON chat_message (chat_id)",
    "CREATE INDEX IF NOT EXISTS ix_chat_message_user_id ON chat_message (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_chat_message_model_id ON chat_message (model_id)",
    "CREATE INDEX IF NOT EXISTS ix_chat_message_created_at ON chat_message (created_at)",
    "CREATE INDEX IF NOT EXISTS chat_message_chat_parent_idx ON chat_message (chat_id, parent_id)",
    "CREATE INDEX IF NOT EXISTS chat_message_model_created_idx ON chat_message (model_id, created_at)",
    "CREATE INDEX IF NOT EXISTS chat_message_user_created_idx ON chat_message (user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS chat_message_chat_role_done_idx ON chat_message (chat_id, role, done)",
    # chat_view_state
    "CREATE INDEX IF NOT EXISTS ix_chat_view_state_chat_id ON chat_view_state (chat_id)",
    # tag
    "CREATE INDEX IF NOT EXISTS ix_tag_name ON tag (name)",
    "CREATE INDEX IF NOT EXISTS user_id_idx ON tag (user_id)",
    # file (les 4 index composites vivent dans _WEBUI_FILE_INDEX_DDLS)
    "CREATE INDEX IF NOT EXISTS ix_file_user_id ON file (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_file_created_at ON file (created_at)",
    # model_history
    "CREATE INDEX IF NOT EXISTS ix_model_history_model_id ON model_history (model_id)",
    # function
    "CREATE INDEX IF NOT EXISTS ix_function_user_id ON function (user_id)",
    "CREATE INDEX IF NOT EXISTS is_global_idx ON function (is_global)",
    # function_history
    "CREATE INDEX IF NOT EXISTS ix_function_history_function_id ON function_history (function_id)",
    # tool
    "CREATE INDEX IF NOT EXISTS ix_tool_user_id ON tool (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_tool_created_at ON tool (created_at)",
    # tool_history
    "CREATE INDEX IF NOT EXISTS ix_tool_history_tool_id ON tool_history (tool_id)",
    # prompt
    "CREATE INDEX IF NOT EXISTS ix_prompt_command ON prompt (command)",
    "CREATE INDEX IF NOT EXISTS ix_prompt_user_id ON prompt (user_id)",
    # prompt_history
    "CREATE INDEX IF NOT EXISTS ix_prompt_history_prompt_id ON prompt_history (prompt_id)",
    # notification
    "CREATE INDEX IF NOT EXISTS ix_notification_user_created ON notification (user_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notification_unseen ON notification (user_id, seen_at) WHERE seen_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_notification_resource ON notification (resource_type, resource_id)",
    "CREATE INDEX IF NOT EXISTS ix_notification_object ON notification (object_type, object_id)",
    # automation
    "CREATE INDEX IF NOT EXISTS ix_automation_next_run ON automation (is_active, next_run_at)",
    "CREATE INDEX IF NOT EXISTS ix_automation_user_folder ON automation (user_id, folder_id)",
    # automation_run
    "CREATE INDEX IF NOT EXISTS ix_automation_run_automation_id ON automation_run (automation_id)",
    "CREATE INDEX IF NOT EXISTS ix_automation_run_aid_created ON automation_run (automation_id, created_at DESC)",
    # calendar
    "CREATE INDEX IF NOT EXISTS ix_calendar_user ON calendar (user_id)",
    # calendar_event
    "CREATE INDEX IF NOT EXISTS ix_calendar_event_calendar ON calendar_event (calendar_id)",
    "CREATE INDEX IF NOT EXISTS ix_calendar_event_user_date ON calendar_event (user_id, start_at)",
    # calendar_event_attendee
    "CREATE INDEX IF NOT EXISTS ix_calendar_event_attendee_user ON calendar_event_attendee (user_id)",
)


def is_sqlite_webui_db_available() -> bool:
    """Indique si webui.db existe sur disque et est accessible en SQLite."""
    return os.path.isfile(resolve_webui_db_path())


def ensure_webui_db_schema(db_path: Optional[str] = None) -> dict[str, int]:
    """Initialise et migre de façon idempotente et atomique le schéma souverain webui.db (29 tables)."""
    tables_created = 0
    columns_added = 0
    timer_at_backfilled = 0
    indexes_created = 0

    with open_webui_db(readonly=False, db_path=db_path) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing_tables = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            existing_indexes_before = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }

            for table_name, create_sql, alter_cols in _WEBUI_TABLE_SPECS:
                if table_name not in existing_tables:
                    conn.execute(create_sql)
                    existing_tables.add(table_name)
                    tables_created += 1
                else:
                    present_cols = _table_columns(conn, table_name)
                    for col_name, col_def in alter_cols:
                        if col_name not in present_cols:
                            conn.execute(
                                f'ALTER TABLE "{table_name}" ADD COLUMN "{col_name}" {col_def}'
                            )
                            present_cols.add(col_name)
                            columns_added += 1

            # Backfill chat.timer_at depuis meta JSON (équivalent migration d4c1a8e37b62).
            cur = conn.execute(
                "UPDATE chat "
                "SET timer_at = CAST(json_extract(meta, '$.timer_at') AS INTEGER) "
                "WHERE timer_at IS NULL "
                "AND meta IS NOT NULL "
                "AND json_valid(meta) "
                "AND json_extract(meta, '$.type') = 'timer' "
                "AND json_extract(meta, '$.status') = 'pending' "
                "AND json_extract(meta, '$.timer_at') IS NOT NULL"
            )
            timer_at_backfilled = int(cur.rowcount or 0)

            # Garde anti-doublons avant création de l'index unique insensible à la casse sur user.email.
            dup_rows = conn.execute(
                'SELECT lower(email) AS norm_email, COUNT(*) AS cnt '
                'FROM "user" '
                "WHERE email IS NOT NULL "
                "GROUP BY lower(email) "
                "HAVING COUNT(*) > 1 "
                "LIMIT 5"
            ).fetchall()
            if dup_rows:
                details = ", ".join(f"{r['norm_email']} ({r['cnt']})" for r in dup_rows)
                raise ValueError(
                    f'Doublons insensibles à la casse détectés dans "user".email : {details}'
                )

            conn.execute(
                'CREATE UNIQUE INDEX IF NOT EXISTS uq_user_email_lower '
                'ON "user"(lower(email)) WHERE email IS NOT NULL'
            )

            for ddl in _WEBUI_INDEX_DDLS:
                conn.execute(ddl)
            for ddl in _WEBUI_FILE_INDEX_DDLS:
                conn.execute(ddl)

            existing_indexes_after = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            indexes_created = len(existing_indexes_after - existing_indexes_before)
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    return {
        "tables_total": len(_WEBUI_TABLE_SPECS),
        "tables_created": tables_created,
        "columns_added": columns_added,
        "indexes_created": indexes_created,
        "timer_at_backfilled": timer_at_backfilled,
    }


def ensure_chat_message_data_column() -> bool:
    """Ajoute la colonne JSON 'data' à chat_message si elle est absente."""
    if not is_sqlite_webui_db_available():
        return False
    with open_webui_db(readonly=False) as conn:
        cols = _table_columns(conn, "chat_message")
        if not cols or "data" in cols:
            return False
        conn.execute('ALTER TABLE chat_message ADD COLUMN "data" JSON')
        conn.commit()
        return True


def ensure_file_table_indexes_and_purge_legacy_content(
    index_ddls: list[str] | tuple[str, ...],
    purge_content: bool = False,
) -> int:
    """Crée les index demandés sur la table file et purge optionnellement legacy file.data.content."""
    if not is_sqlite_webui_db_available():
        return 0
    purged = 0
    with open_webui_db(readonly=False) as conn:
        if not _table_exists(conn, "file"):
            return 0
        for ddl in index_ddls or ():
            sql = str(ddl or "").strip()
            if sql:
                conn.execute(sql)
        if purge_content:
            cols = _table_columns(conn, "file")
            if "data" in cols:
                has_kf = _table_exists(conn, "knowledge_file")
                sql = (
                    "UPDATE file SET data = json_remove(data, '$.content') "
                    "WHERE data IS NOT NULL AND json_valid(data) AND json_type(data, '$.content') IS NOT NULL"
                )
                if has_kf:
                    sql += " AND id NOT IN (SELECT file_id FROM knowledge_file WHERE file_id IS NOT NULL)"
                cur = conn.execute(sql)
                purged = int(cur.rowcount or 0)
        conn.commit()
    return purged


# =============================================================================
# DAO 8 : HostCalendarEvents & Fonctions Calendrier (timestamps NANOSECONDES)
# =============================================================================


def _get_user_tz(user_dict: Optional[dict[str, Any]]) -> Optional[ZoneInfo]:
    if not isinstance(user_dict, dict):
        return None
    tz_name = user_dict.get("timezone")
    if not tz_name and isinstance(user_dict.get("settings"), dict):
        ui = user_dict["settings"].get("ui")
        if isinstance(ui, dict):
            tz_name = ui.get("timezone")
    if not tz_name or not isinstance(tz_name, str):
        return None
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return None


def _dt_to_ns(dt_str: str, tz: Optional[ZoneInfo] = None) -> int:
    raw = str(dt_str).strip()
    if not raw:
        raise ValueError("Empty datetime string")
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed: Optional[datetime.datetime] = None
    try:
        parsed = datetime.datetime.fromisoformat(raw)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        raise ValueError(f"Invalid datetime format: {dt_str!r}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz or datetime.timezone.utc)
    return int(parsed.timestamp() * _NS_PER_SECOND)


def _ns_to_dt(ns: Optional[int], tz: Optional[ZoneInfo] = None) -> Optional[str]:
    if ns is None:
        return None
    dt = datetime.datetime.fromtimestamp(int(ns) / _NS_PER_SECOND, tz=tz or datetime.timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M")


def _event_to_dict(event: Any, tz: Optional[ZoneInfo] = None) -> dict[str, Any]:
    meta = getattr(event, "meta", None) if not isinstance(event, dict) else event.get("meta")
    alert_minutes = 10
    if isinstance(meta, dict) and "alert_minutes" in meta:
        alert_minutes = meta["alert_minutes"]
    get = event.get if isinstance(event, dict) else lambda k, d=None: getattr(event, k, d)
    attendees = get("attendees", []) or []
    return {
        "id": get("id"),
        "calendar_id": get("calendar_id"),
        "title": get("title"),
        "description": get("description") or "",
        "start": _ns_to_dt(get("start_at"), tz) if get("start_at") else None,
        "end": _ns_to_dt(get("end_at"), tz) if get("end_at") else None,
        "all_day": bool(get("all_day", False)),
        "rrule": get("rrule") or "",
        "location": get("location") or "",
        "color": get("color") or "",
        "reminder_minutes": alert_minutes,
        "is_cancelled": bool(get("is_cancelled", False)),
        "attendees": [a.model_dump() if hasattr(a, "model_dump") else a for a in attendees],
        "created_at": get("created_at"),
        "updated_at": get("updated_at"),
    }


def _row_to_calendar_event(conn: sqlite3.Connection, row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    attendees: list[HostRecord] = []
    if _table_exists(conn, "calendar_event_attendee"):
        att_rows = conn.execute(
            "SELECT * FROM calendar_event_attendee WHERE event_id = ?",
            (row["id"],),
        ).fetchall()
        for ar in att_rows:
            ak = set(ar.keys())
            attendees.append(
                HostRecord(
                    id=ar["id"],
                    event_id=ar["event_id"],
                    user_id=ar["user_id"],
                    status=ar["status"] if "status" in ak else "pending",
                    meta=_json_loads(ar["meta"], None) if "meta" in ak else None,
                    created_at=int(ar["created_at"] or 0) if "created_at" in ak else 0,
                    updated_at=int(ar["updated_at"] or 0) if "updated_at" in ak else 0,
                )
            )
    return HostRecord(
        id=row["id"],
        calendar_id=row["calendar_id"],
        user_id=row["user_id"],
        title=row["title"],
        description=row["description"] if "description" in keys else None,
        start_at=int(row["start_at"]),
        end_at=int(row["end_at"]) if "end_at" in keys and row["end_at"] is not None else None,
        all_day=_to_bool(row["all_day"], False) if "all_day" in keys else False,
        rrule=row["rrule"] if "rrule" in keys else None,
        color=row["color"] if "color" in keys else None,
        location=row["location"] if "location" in keys else None,
        data=_json_loads(row["data"], None) if "data" in keys else None,
        meta=_json_loads(row["meta"], None) if "meta" in keys else None,
        is_cancelled=_to_bool(row["is_cancelled"], False) if "is_cancelled" in keys else False,
        attendees=attendees,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


def _has_calendar_write_access(
    conn: sqlite3.Connection,
    calendar_id: str,
    user_id: str,
    user_role: str,
) -> bool:
    if user_role == "admin":
        return True
    cal_row = conn.execute(
        "SELECT user_id FROM calendar WHERE id = ? LIMIT 1",
        (calendar_id,),
    ).fetchone()
    if cal_row is not None and str(cal_row["user_id"]) == user_id:
        return True
    if not _table_exists(conn, "access_grant"):
        return False
    group_ids: list[str] = []
    if _table_exists(conn, "group_member"):
        group_ids = [
            str(r["group_id"])
            for r in conn.execute(
                "SELECT group_id FROM group_member WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        ]
    grants = conn.execute(
        "SELECT principal_type, principal_id FROM access_grant "
        "WHERE resource_type = 'calendar' AND resource_id = ? AND permission = 'write'",
        (calendar_id,),
    ).fetchall()
    for g in grants:
        ptype = g["principal_type"]
        pid = str(g["principal_id"])
        if ptype == "anyone" and pid == "*":
            return True
        if ptype == "user" and pid == user_id:
            return True
        if ptype == "group" and pid in group_ids:
            return True
    return False


class HostCalendarEvents:
    @staticmethod
    def _get_event_by_id_sync(event_id: str) -> Optional[HostRecord]:
        if not event_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event"):
                    return None
                row = conn.execute(
                    "SELECT * FROM calendar_event WHERE id = ? LIMIT 1",
                    (event_id,),
                ).fetchone()
                return _row_to_calendar_event(conn, row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_event_by_id(cls, event_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_event_by_id_sync, event_id)


async def search_calendar_events(
    query: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    count: int = 10,
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    tz = _get_user_tz(__user__)

    try:
        start_ns = _dt_to_ns(start, tz) if start else None
        end_ns = _dt_to_ns(end, tz) if end else None
    except ValueError as exc:
        return _json_dumps({"error": str(exc)})

    def _run() -> list[dict[str, Any]]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event"):
                    return []
                clauses = ["user_id = ?"]
                params: list[Any] = [user_id]
                if start_ns is not None:
                    clauses.append("start_at >= ?")
                    params.append(start_ns)
                if end_ns is not None:
                    clauses.append("start_at < ?")
                    params.append(end_ns)
                if query:
                    q_like = f"%{query.strip().lower()}%"
                    clauses.append(
                        "(LOWER(title) LIKE ? OR LOWER(COALESCE(description, '')) LIKE ? "
                        "OR LOWER(COALESCE(location, '')) LIKE ?)"
                    )
                    params.extend([q_like, q_like, q_like])
                sql = (
                    f"SELECT * FROM calendar_event WHERE {' AND '.join(clauses)} "
                    "ORDER BY start_at ASC LIMIT ?"
                )
                params.append(max(1, int(count or 10)))
                rows = conn.execute(sql, params).fetchall()
                return [_event_to_dict(_row_to_calendar_event(conn, r), tz) for r in rows]
        except FileNotFoundError:
            return []

    events = await asyncio.to_thread(_run)
    return _json_dumps(events)


async def create_calendar_event(
    title: str,
    start: str,
    end: Optional[str] = None,
    description: Optional[str] = None,
    calendar_id: Optional[str] = None,
    all_day: bool = False,
    location: Optional[str] = None,
    reminder_minutes: Optional[int] = None,
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_role = str(__user__.get("role") or "user")
    tz = _get_user_tz(__user__)

    try:
        start_ns = _dt_to_ns(start, tz)
        end_ns = _dt_to_ns(end, tz) if end else None
    except ValueError as exc:
        return _json_dumps({"error": str(exc)})

    def _run() -> dict[str, Any]:
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar") or not _table_exists(conn, "calendar_event"):
                return {"error": "Calendar tables not initialized"}
            target_cal_id = calendar_id
            if target_cal_id:
                if not _has_calendar_write_access(conn, target_cal_id, user_id, user_role):
                    return {"error": "Access denied to calendar"}
            else:
                cal_row = conn.execute(
                    "SELECT id FROM calendar WHERE user_id = ? ORDER BY is_default DESC, created_at ASC LIMIT 1",
                    (user_id,),
                ).fetchone()
                if cal_row is not None:
                    target_cal_id = str(cal_row["id"])
                else:
                    target_cal_id = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO calendar (id, user_id, name, color, is_default, created_at, updated_at) "
                        "VALUES (?, ?, 'Personal', '#3b82f6', 1, ?, ?)",
                        (target_cal_id, user_id, now_ns, now_ns),
                    )
            event_id = str(uuid.uuid4())
            meta: Optional[dict[str, Any]] = None
            if reminder_minutes is not None:
                meta = {"alert_minutes": int(reminder_minutes)}
            conn.execute(
                "INSERT INTO calendar_event "
                "(id, calendar_id, user_id, title, description, start_at, end_at, "
                "all_day, location, meta, is_cancelled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    event_id,
                    target_cal_id,
                    user_id,
                    title,
                    description,
                    start_ns,
                    end_ns,
                    1 if all_day else 0,
                    location,
                    _json_dumps(meta) if meta is not None else None,
                    now_ns,
                    now_ns,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM calendar_event WHERE id = ? LIMIT 1", (event_id,)).fetchone()
            return _event_to_dict(_row_to_calendar_event(conn, row), tz)

    return _json_dumps(await asyncio.to_thread(_run))


async def update_calendar_event(
    event_id: str,
    title: Optional[str] = None,
    description: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    all_day: Optional[bool] = None,
    location: Optional[str] = None,
    is_cancelled: Optional[bool] = None,
    reminder_minutes: Optional[int] = None,
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_role = str(__user__.get("role") or "user")
    tz = _get_user_tz(__user__)

    try:
        start_ns = _dt_to_ns(start, tz) if start is not None else None
        end_ns = _dt_to_ns(end, tz) if end is not None else None
    except ValueError as exc:
        return _json_dumps({"error": str(exc)})

    def _run() -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event"):
                return {"error": "Event not found"}
            row = conn.execute("SELECT * FROM calendar_event WHERE id = ? LIMIT 1", (event_id,)).fetchone()
            if row is None:
                return {"error": "Event not found"}
            if str(row["user_id"]) != user_id and not _has_calendar_write_access(
                conn, str(row["calendar_id"]), user_id, user_role
            ):
                return {"error": "Access denied"}
            updates: dict[str, Any] = {"updated_at": int(time.time_ns())}
            if title is not None:
                updates["title"] = title
            if description is not None:
                updates["description"] = description
            if start_ns is not None:
                updates["start_at"] = start_ns
            if end_ns is not None:
                updates["end_at"] = end_ns
            if all_day is not None:
                updates["all_day"] = 1 if all_day else 0
            if location is not None:
                updates["location"] = location
            if is_cancelled is not None:
                updates["is_cancelled"] = 1 if is_cancelled else 0
            if reminder_minutes is not None:
                meta = _json_loads(row["meta"], {})
                if not isinstance(meta, dict):
                    meta = {}
                meta["alert_minutes"] = int(reminder_minutes)
                updates["meta"] = _json_dumps(meta)
            set_sql = ", ".join(f'"{k}" = ?' for k in updates)
            conn.execute(
                f"UPDATE calendar_event SET {set_sql} WHERE id = ?",
                [*updates.values(), event_id],
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM calendar_event WHERE id = ? LIMIT 1", (event_id,)).fetchone()
            return _event_to_dict(_row_to_calendar_event(conn, updated), tz)

    return _json_dumps(await asyncio.to_thread(_run))


async def delete_calendar_event(
    event_id: str,
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_role = str(__user__.get("role") or "user")

    def _run() -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event"):
                return {"error": "Event not found"}
            row = conn.execute("SELECT * FROM calendar_event WHERE id = ? LIMIT 1", (event_id,)).fetchone()
            if row is None:
                return {"error": "Event not found"}
            if str(row["user_id"]) != user_id and not _has_calendar_write_access(
                conn, str(row["calendar_id"]), user_id, user_role
            ):
                return {"error": "Access denied"}
            if _table_exists(conn, "calendar_event_attendee"):
                conn.execute("DELETE FROM calendar_event_attendee WHERE event_id = ?", (event_id,))
            conn.execute("DELETE FROM calendar_event WHERE id = ?", (event_id,))
            conn.commit()
            return {"deleted": True, "id": event_id}

    return _json_dumps(await asyncio.to_thread(_run))


# =============================================================================
# DAO 9 : HostAutomations & Fonctions Automations (timestamps NANOSECONDES)
# =============================================================================


def _resolve_tz_opt(tz_name: Optional[str]) -> Optional[ZoneInfo]:
    if not tz_name:
        return None
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return None


def _parse_rrule_obj(rrule_str: str, now: datetime.datetime):
    if not _HAS_DATEUTIL:
        raise ValueError("dateutil.rrule is not available")
    raw = str(rrule_str or "").strip()
    if not raw:
        raise ValueError("RRULE cannot be empty")
    upper = raw.upper()
    if "FREQ=SECONDLY" in upper:
        raise ValueError("FREQ=SECONDLY is not allowed")
    if "FREQ=" not in upper:
        raise ValueError("RRULE must contain FREQ=")
    if "EXRULE" in upper:
        raise ValueError("EXRULE is not supported")
    parsed = rrulestr(raw, ignoretz=True)
    rules = parsed._rrule if isinstance(parsed, rruleset) else [parsed]
    if len(rules) > 1:
        raise ValueError("Only one RRULE is supported")
    rule = rules[0]
    if rule._freq == SECONDLY:
        raise ValueError("FREQ=SECONDLY is not allowed")
    lines = raw.splitlines()
    has_dtstart = any(line.strip().upper().startswith("DTSTART") for line in lines)
    if has_dtstart:
        return parsed
    return rrulestr(raw, dtstart=now.replace(second=0, microsecond=0), ignoretz=True)


def validate_rrule_str(rrule_str: str, tz_name: Optional[str] = None) -> None:
    zi = _resolve_tz_opt(tz_name)
    now = datetime.datetime.now(zi).replace(tzinfo=None) if zi else datetime.datetime.now()
    if "COUNT=" in str(rrule_str or "").upper() and "DTSTART" not in str(rrule_str or "").upper():
        raise ValueError("COUNT requires DTSTART")
    rule = _parse_rrule_obj(rrule_str, now)
    if rule.after(now) is None:
        raise ValueError("RRULE has no future runs")


def compute_next_n_runs_ns(rrule_str: str, n: int = 5, tz_name: Optional[str] = None) -> list[int]:
    zi = _resolve_tz_opt(tz_name)
    now = datetime.datetime.now(zi).replace(tzinfo=None) if zi else datetime.datetime.now()
    rule = _parse_rrule_obj(rrule_str, now)
    out: list[int] = []
    cursor = now
    for _ in range(max(0, int(n))):
        nxt = rule.after(cursor)
        if nxt is None:
            break
        cursor = nxt
        dt = nxt.replace(tzinfo=zi) if zi else nxt.replace(tzinfo=datetime.timezone.utc)
        out.append(int(dt.timestamp() * _NS_PER_SECOND))
    return out


def compute_next_run_ns(rrule_str: str, tz_name: Optional[str] = None) -> Optional[int]:
    runs = compute_next_n_runs_ns(rrule_str, n=1, tz_name=tz_name)
    return runs[0] if runs else None


def compute_rrule_interval_seconds(rrule_str: str, tz_name: Optional[str] = None) -> Optional[int]:
    zi = _resolve_tz_opt(tz_name)
    now = datetime.datetime.now(zi).replace(tzinfo=None) if zi else datetime.datetime.now()
    rule_obj = _parse_rrule_obj(rrule_str, now)
    first = rule_obj.after(now)
    if first is None:
        return None
    second = rule_obj.after(first)
    if second is not None:
        return max(0, int((second - first).total_seconds()))
    base = rule_obj._rrule[0] if isinstance(rule_obj, rruleset) else rule_obj
    freq_secs = {
        MINUTELY: 60,
        HOURLY: 3600,
        DAILY: 86400,
        WEEKLY: 7 * 86400,
        MONTHLY: 30 * 86400,
        YEARLY: 365 * 86400,
    }.get(base._freq)
    return int(freq_secs * max(1, int(base._interval))) if freq_secs else None


def _row_to_automation(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=row["id"],
        user_id=row["user_id"],
        folder_id=row["folder_id"] if "folder_id" in keys else None,
        name=row["name"],
        data=_json_loads(row["data"], {}) if "data" in keys else {},
        meta=_json_loads(row["meta"], None) if "meta" in keys else None,
        is_active=_to_bool(row["is_active"], True) if "is_active" in keys else True,
        last_run_at=int(row["last_run_at"]) if "last_run_at" in keys and row["last_run_at"] is not None else None,
        next_run_at=int(row["next_run_at"]) if "next_run_at" in keys and row["next_run_at"] is not None else None,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


class HostAutomations:
    @staticmethod
    def _search_automations_sync(
        user_id: str,
        query: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> HostRecord:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation"):
                    return HostRecord(items=[], total=0)
                clauses = ["user_id = ?"]
                params: list[Any] = [user_id]
                if query:
                    q_like = f"%{query.strip().lower()}%"
                    clauses.append("(LOWER(name) LIKE ? OR LOWER(COALESCE(data, '')) LIKE ?)")
                    params.extend([q_like, q_like])
                where_sql = " AND ".join(clauses)
                total_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM automation WHERE {where_sql}",
                    params,
                ).fetchone()
                total = int(total_row["cnt"]) if total_row is not None else 0
                rows = conn.execute(
                    f"SELECT * FROM automation WHERE {where_sql} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    [*params, max(1, int(limit or 50)), max(0, int(skip or 0))],
                ).fetchall()
                return HostRecord(items=[_row_to_automation(r) for r in rows], total=total)
        except FileNotFoundError:
            return HostRecord(items=[], total=0)

    @classmethod
    async def search_automations(
        cls,
        user_id: str,
        query: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> HostRecord:
        return await asyncio.to_thread(cls._search_automations_sync, user_id, query, skip, limit)

    @staticmethod
    def _get_by_id_sync(automation_id: str) -> Optional[HostRecord]:
        if not automation_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation"):
                    return None
                row = conn.execute(
                    "SELECT * FROM automation WHERE id = ? LIMIT 1",
                    (automation_id,),
                ).fetchone()
                return _row_to_automation(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_by_id(cls, automation_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_by_id_sync, automation_id)

    @staticmethod
    def _get_active_runs_by_chat_ids_sync(chat_ids: list[str]) -> dict[str, str]:
        clean_ids = [str(cid) for cid in (chat_ids or []) if cid]
        if not clean_ids:
            return {}
        active: dict[str, str] = {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT chat_id, status FROM automation_run "
                        f"WHERE chat_id IN ({ph}) AND status IN ('running', 'queued')",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        cid = str(r["chat_id"])
                        st = str(r["status"])
                        # 'running' prioritaire sur 'queued'
                        if st == "running" or cid not in active:
                            active[cid] = st
        except FileNotFoundError:
            return {}
        return active

    @classmethod
    async def get_active_runs_by_chat_ids(cls, chat_ids: list[str]) -> dict[str, str]:
        return await asyncio.to_thread(cls._get_active_runs_by_chat_ids_sync, chat_ids)


def _resolve_automation_target_sync(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    target_type: Optional[str],
    target_chat_id: Optional[str],
    folder_id: Optional[str],
) -> tuple[Optional[dict[str, Any]], Optional[str], Optional[str]]:
    """Résout le ciblage d'automatisation avec auto-promotion stricte des canaux ECHO."""
    eff_type = target_type or "chat"
    eff_folder_id = folder_id

    if eff_type == "chat":
        return {"type": "chat"}, eff_folder_id, None

    if eff_type == "channel":
        if not target_chat_id:
            return None, None, "target_chat_id is required for channel target"
        if not _table_exists(conn, "chat"):
            return None, None, "Channel not found"
        chat_row = conn.execute(
            "SELECT id, user_id, meta FROM chat WHERE id = ? LIMIT 1",
            (target_chat_id,),
        ).fetchone()
        if chat_row is None:
            return None, None, "Channel not found"
        meta = _extract_row_chat_meta(chat_row)
        if is_internal_chat(meta):
            return None, None, "Cannot target an internal chat."
        if not is_channel_chat(meta):
            return None, None, "Target chat is not an ECHO channel."
        return {"type": "channel", "channel_id": str(chat_row["id"])}, None, None

    if eff_type == "existing_chat":
        if not target_chat_id:
            return None, None, "target_chat_id is required for existing_chat target"
        if not _table_exists(conn, "chat"):
            return None, None, "Target chat not found"
        chat_row = conn.execute(
            "SELECT id, user_id, meta FROM chat WHERE id = ? LIMIT 1",
            (target_chat_id,),
        ).fetchone()
        if chat_row is None or str(chat_row["user_id"]) != user_id:
            return None, None, "Target chat not found or access denied"
        meta = _extract_row_chat_meta(chat_row)
        if is_internal_chat(meta):
            return None, None, "Cannot target an internal chat."
        if is_channel_chat(meta):
            # Auto-promotion obligatoire vers target.type='channel' sans dossier
            return {"type": "channel", "channel_id": str(chat_row["id"])}, None, None
        return {"type": "existing_chat", "chat_id": str(chat_row["id"])}, None, None

    if eff_type == "persistent_chat":
        if target_chat_id:
            if _table_exists(conn, "chat"):
                chat_row = conn.execute(
                    "SELECT id, user_id, meta FROM chat WHERE id = ? LIMIT 1",
                    (target_chat_id,),
                ).fetchone()
                if chat_row is not None:
                    meta = _extract_row_chat_meta(chat_row)
                    if is_internal_chat(meta):
                        return None, None, "Cannot target an internal chat."
                    if is_channel_chat(meta):
                        return None, None, "Cannot use persistent_chat target on an ECHO channel."
            return {"type": "persistent_chat", "chat_id": target_chat_id}, eff_folder_id, None
        return {"type": "persistent_chat"}, eff_folder_id, None

    return None, None, f"Unsupported target_type: {eff_type}"


def _parse_positive_int(value: Any) -> Optional[int]:
    """Parse un entier strictement positif depuis config (`""`, `None`, `<= 0` ou bool -> `None`)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


async def create_automation(
    name: str,
    prompt: str,
    rrule: str,
    folder_id: Optional[str] = None,
    model_id: Optional[str] = None,
    target_type: Optional[str] = None,
    target_chat_id: Optional[str] = None,
    __user__: Optional[dict[str, Any]] = None,
    __metadata__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_rec = await HostUsers.get_user_by_id(user_id)
    role = user_rec.role if user_rec is not None else str(__user__.get("role") or "user")
    tz_name = (user_rec.timezone if user_rec is not None else None) or __user__.get("timezone")

    try:
        validate_rrule_str(rrule, tz_name)
    except ValueError as exc:
        return _json_dumps({"error": str(exc)})

    if role != "admin":
        min_interval = _parse_positive_int(await HostConfig.get("automations.min_interval"))
        if min_interval is not None:
            try:
                interval = compute_rrule_interval_seconds(rrule, tz_name)
                if interval is not None and interval < min_interval:
                    return _json_dumps({"error": f"Minimum interval is {min_interval} seconds."})
            except Exception:
                pass

    max_count = _parse_positive_int(await HostConfig.get("automations.max_count")) if role != "admin" else None
    eff_model_id = model_id or ((__metadata__ or {}).get("model_id") if isinstance(__metadata__, dict) else None) or ""

    def _run() -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return {"error": "Automation table not initialized"}
            if max_count is not None:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM automation WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if cnt_row is not None and int(cnt_row["cnt"]) >= max_count:
                    return {"error": f"Maximum automation limit ({max_count}) reached."}

            target_dict, eff_folder_id, err = _resolve_automation_target_sync(
                conn,
                user_id=user_id,
                target_type=target_type,
                target_chat_id=target_chat_id,
                folder_id=folder_id,
            )
            if err:
                return {"error": err}

            next_run = compute_next_run_ns(rrule, tz_name)
            auto_id = str(uuid.uuid4())
            now_ns = int(time.time_ns())
            data = {
                "prompt": prompt,
                "model_id": eff_model_id,
                "rrule": rrule,
                "target": target_dict,
            }
            conn.execute(
                "INSERT INTO automation "
                "(id, user_id, folder_id, name, data, meta, is_active, next_run_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, 1, ?, ?, ?)",
                (
                    auto_id,
                    user_id,
                    eff_folder_id,
                    name,
                    _json_dumps(data),
                    next_run,
                    now_ns,
                    now_ns,
                ),
            )
            conn.commit()
            return {
                "id": auto_id,
                "name": name,
                "folder_id": eff_folder_id,
                "data": data,
                "is_active": True,
                "next_run_at": next_run,
            }

    return _json_dumps(await asyncio.to_thread(_run))


async def update_automation(
    automation_id: str,
    name: Optional[str] = None,
    prompt: Optional[str] = None,
    rrule: Optional[str] = None,
    model_id: Optional[str] = None,
    folder_id: Optional[str] = "",
    target_type: Optional[str] = None,
    target_chat_id: Optional[str] = "",
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_rec = await HostUsers.get_user_by_id(user_id)
    role = user_rec.role if user_rec is not None else str(__user__.get("role") or "user")
    tz_name = (user_rec.timezone if user_rec is not None else None) or __user__.get("timezone")

    if rrule is not None:
        try:
            validate_rrule_str(rrule, tz_name)
        except ValueError as exc:
            return _json_dumps({"error": str(exc)})
        if role != "admin":
            min_interval = _parse_positive_int(await HostConfig.get("automations.min_interval"))
            if min_interval is not None:
                try:
                    interval = compute_rrule_interval_seconds(rrule, tz_name)
                    if interval is not None and interval < min_interval:
                        return _json_dumps({"error": f"Minimum interval is {min_interval} seconds."})
                except Exception:
                    pass

    def _run() -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return {"error": "Automation not found"}
            row = conn.execute("SELECT * FROM automation WHERE id = ? LIMIT 1", (automation_id,)).fetchone()
            if row is None:
                return {"error": "Automation not found"}
            if str(row["user_id"]) != user_id and role != "admin":
                return {"error": "Access denied"}

            data = _json_loads(row["data"], {})
            if not isinstance(data, dict):
                data = {}
            old_target = data.get("target") if isinstance(data.get("target"), dict) else {"type": "chat"}
            eff_folder_id = row["folder_id"] if folder_id == "" else folder_id
            next_run = row["next_run_at"]

            if name is not None:
                new_name = name
            else:
                new_name = row["name"]
            if prompt is not None:
                data["prompt"] = prompt
            if model_id is not None:
                data["model_id"] = model_id
            if rrule is not None:
                data["rrule"] = rrule
                next_run = compute_next_run_ns(rrule, tz_name)

            if target_type is not None or target_chat_id != "":
                req_type = target_type or old_target.get("type") or "chat"
                if target_chat_id == "":
                    req_chat_id = old_target.get("chat_id") or old_target.get("channel_id")
                else:
                    req_chat_id = target_chat_id
                target_dict, eff_folder_id, err = _resolve_automation_target_sync(
                    conn,
                    user_id=user_id,
                    target_type=req_type,
                    target_chat_id=req_chat_id,
                    folder_id=eff_folder_id,
                )
                if err:
                    return {"error": err}
                data["target"] = target_dict

            now_ns = int(time.time_ns())
            conn.execute(
                "UPDATE automation SET name = ?, folder_id = ?, data = ?, next_run_at = ?, updated_at = ? "
                "WHERE id = ?",
                (new_name, eff_folder_id, _json_dumps(data), next_run, now_ns, automation_id),
            )
            conn.commit()
            return {
                "id": automation_id,
                "name": new_name,
                "folder_id": eff_folder_id,
                "data": data,
                "is_active": _to_bool(row["is_active"], True),
                "next_run_at": next_run,
            }

    return _json_dumps(await asyncio.to_thread(_run))


async def toggle_automation(
    automation_id: str,
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_rec = await HostUsers.get_user_by_id(user_id)
    role = user_rec.role if user_rec is not None else str(__user__.get("role") or "user")
    tz_name = (user_rec.timezone if user_rec is not None else None) or __user__.get("timezone")

    def _run() -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return {"error": "Automation not found"}
            row = conn.execute("SELECT * FROM automation WHERE id = ? LIMIT 1", (automation_id,)).fetchone()
            if row is None:
                return {"error": "Automation not found"}
            if str(row["user_id"]) != user_id and role != "admin":
                return {"error": "Access denied"}
            new_active = not _to_bool(row["is_active"], True)
            data = _json_loads(row["data"], {})
            next_run = row["next_run_at"]
            if new_active and isinstance(data, dict) and data.get("rrule"):
                try:
                    next_run = compute_next_run_ns(str(data["rrule"]), tz_name)
                except Exception:
                    next_run = row["next_run_at"]
            conn.execute(
                "UPDATE automation SET is_active = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
                (1 if new_active else 0, next_run, int(time.time_ns()), automation_id),
            )
            conn.commit()
            return {"id": automation_id, "is_active": new_active, "next_run_at": next_run}

    return _json_dumps(await asyncio.to_thread(_run))


async def delete_automation(
    automation_id: str,
    __user__: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> str:
    if not __user__ or not __user__.get("id"):
        return _json_dumps({"error": "User context not available"})
    user_id = str(__user__["id"])
    user_rec = await HostUsers.get_user_by_id(user_id)
    role = user_rec.role if user_rec is not None else str(__user__.get("role") or "user")

    def _run() -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return {"error": "Automation not found"}
            row = conn.execute("SELECT * FROM automation WHERE id = ? LIMIT 1", (automation_id,)).fetchone()
            if row is None:
                return {"error": "Automation not found"}
            if str(row["user_id"]) != user_id and role != "admin":
                return {"error": "Access denied"}
            if _table_exists(conn, "automation_run"):
                conn.execute("DELETE FROM automation_run WHERE automation_id = ?", (automation_id,))
            conn.execute("DELETE FROM automation WHERE id = ?", (automation_id,))
            conn.commit()
            return {"deleted": True, "id": automation_id}

    return _json_dumps(await asyncio.to_thread(_run))
