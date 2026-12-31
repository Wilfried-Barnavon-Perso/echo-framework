# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Host Store & Runtime Bridge
author: Wilfried BARNAVON
version: 7.0.0.7
description: Façade SQLite WAL souveraine (Apache 2.0) sur webui.db et registre DIP des callbacks runtime hôtes.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.7: Lot V7-12 (fix(v7-contract)) — Ajout des setters SQL atomiques HostChats (set_chat_pinned_by_id, set_chat_archived_by_id, update_chat_folder_id_by_id).
# 7.0.0.6: Lot V7-10 (fix(v7-contract)) — Ajout de la fonction publique backup_webui_db(dest_path, db_path=None) pour GET /api/v1/utils/db/download sans import sqlite3 dans echo_server/.
# 7.0.0.5: Lot V7-08b — Import SSOT NS_PER_SECOND depuis echo_constants, alignement HostRuntime.link_existing_file_to_chat sur EchoStorageProvider (orig_name, mime, message_id) et façades sync publiques get_user_by_email_sync / get_chat_metadata_by_id_sync.
# 7.0.0.4: Lot V7-03 — Compléments Clean Room HostCalendars/HostCalendarEvents/HostCalendarEventAttendees, HostAutomations (+5 méthodes scheduler)/HostAutomationRuns, HostFolders (13 méthodes), HostChatMessages (CRUD), HostChats (restore_lazy_message_fields, EBKP1, insert_chat_files, search_workspace), HostModels/HostFunctions/HostTools (Fernet valves, user_valves, history) et HostRuntime.link_existing_file_to_chat.
# 7.0.0.3: Lot V7-02 — Nouveaux DAOs Clean Room (HostApiKeys, HostAuthSessions, HostOAuthSessions Fernet, HostFiles 20 méthodes, HostChatViews + élagage legacy, HostSharedChats, HostPrompts + prompt_history, HostNotifications curseur ns/channel.*) et compléments HostConfig/HostUsers (cascade défensive multi-schémas)/HostAuths (Argon2+bcrypt, CWE-208, MFA CAS)/HostAccessGrants.

from __future__ import annotations

import asyncio
import base64
import copy
import datetime
import difflib
import hashlib
import inspect
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
import types
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, Optional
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

try:
    from argon2 import PasswordHasher as _Argon2PasswordHasher
    from argon2.exceptions import InvalidHashError as _Argon2InvalidHashError
    from argon2.exceptions import VerificationError as _Argon2VerificationError
except ImportError:  # pragma: no cover
    _Argon2PasswordHasher = None
    _Argon2InvalidHashError = Exception
    _Argon2VerificationError = Exception
except Exception:  # pragma: no cover
    _Argon2PasswordHasher = None
    _Argon2InvalidHashError = Exception
    _Argon2VerificationError = Exception

try:
    import bcrypt as _bcrypt
except ImportError:  # pragma: no cover
    _bcrypt = None
except Exception:  # pragma: no cover
    _bcrypt = None

try:
    from cryptography.fernet import Fernet as _Fernet, InvalidToken as _FernetInvalidToken
except ImportError:  # pragma: no cover
    _Fernet = None
    _FernetInvalidToken = Exception
except Exception:  # pragma: no cover
    _Fernet = None
    _FernetInvalidToken = Exception


def _escape_like_literal(value: str) -> str:
    """Échappe les métacaractères SQL LIKE (\\, %, _) avec ESCAPE '\\'."""
    return str(value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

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
from echo_constants import NS_PER_SECOND as _NS_PER_SECOND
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

    @classmethod
    async def link_existing_file_to_chat(
        cls,
        *,
        user_id: str,
        chat_id: str,
        file_id: str,
        file_path: str = "",
        orig_name: str = "",
        mime: str = "",
        message_id: Optional[str] = None,
    ) -> Optional[str]:
        cb = cls._callbacks.get("link_existing_file_to_chat")
        if cb is None:
            return None
        res = cb(
            user_id=user_id,
            chat_id=chat_id,
            file_id=file_id,
            file_path=file_path,
            orig_name=orig_name,
            mime=mime,
            message_id=message_id,
        )
        if inspect.isawaitable(res):
            res = await res
        return str(res) if res is not None else None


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
    PERSISTENT_ENABLED: Optional[bool] = None
    OAUTH_PERSISTENT_ENABLED: Optional[bool] = None

    @classmethod
    def configure(
        cls,
        *,
        defaults: Optional[dict[str, Any]] = None,
        enable_persistent: bool = True,
        enable_oauth_persistent: bool = False,
    ) -> None:
        if defaults is not None:
            cls.DEFAULTS = dict(defaults)
        cls.PERSISTENT_ENABLED = bool(enable_persistent)
        cls.OAUTH_PERSISTENT_ENABLED = bool(enable_oauth_persistent)

    @classmethod
    def _is_persistent_enabled_for(cls, key: str) -> bool:
        if cls.PERSISTENT_ENABLED is None:
            global_ok = _to_bool(os.environ.get("ENABLE_PERSISTENT_CONFIG"), default=True)
        else:
            global_ok = bool(cls.PERSISTENT_ENABLED)
        if not global_ok:
            return False
        if str(key).startswith("oauth."):
            if cls.OAUTH_PERSISTENT_ENABLED is None:
                return _to_bool(os.environ.get("ENABLE_OAUTH_PERSISTENT_CONFIG"), default=False)
            return bool(cls.OAUTH_PERSISTENT_ENABLED)
        return True

    @staticmethod
    def _decode_config_value(raw: Any) -> Any:
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                return raw
        return raw

    @classmethod
    def _get_sync(cls, key: str, default: Any = None) -> Any:
        if not cls._is_persistent_enabled_for(key):
            return copy.deepcopy(cls.DEFAULTS.get(key, default))
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "config"):
                    return copy.deepcopy(cls.DEFAULTS.get(key, default))
                row = conn.execute(
                    "SELECT value FROM config WHERE key = ? LIMIT 1",
                    (key,),
                ).fetchone()
                if row is None:
                    return copy.deepcopy(cls.DEFAULTS.get(key, default))
                raw = row["value"]
                if raw is None:
                    return copy.deepcopy(cls.DEFAULTS.get(key, default))
                return cls._decode_config_value(raw)
        except FileNotFoundError:
            return copy.deepcopy(cls.DEFAULTS.get(key, default))

    @classmethod
    async def get(cls, key: str, default: Any = None) -> Any:
        return await asyncio.to_thread(cls._get_sync, key, default)

    @classmethod
    def _get_many_sync(cls, keys: tuple[str, ...]) -> dict[str, Any]:
        clean_keys = [str(k) for k in keys if k]
        if not clean_keys:
            return {}
        out: dict[str, Any] = {}
        persistent_keys: list[str] = []
        for k in clean_keys:
            if cls._is_persistent_enabled_for(k):
                persistent_keys.append(k)
            elif k in cls.DEFAULTS:
                out[k] = copy.deepcopy(cls.DEFAULTS[k])
        if persistent_keys:
            db_values: dict[str, Any] = {}
            try:
                with open_webui_db(readonly=True) as conn:
                    if _table_exists(conn, "config"):
                        dedup_keys = list(dict.fromkeys(persistent_keys))
                        ph = ", ".join("?" for _ in dedup_keys)
                        rows = conn.execute(
                            f"SELECT key, value FROM config WHERE key IN ({ph})",
                            dedup_keys,
                        ).fetchall()
                        for r in rows:
                            if r["value"] is not None:
                                db_values[str(r["key"])] = cls._decode_config_value(r["value"])
            except FileNotFoundError:
                pass
            for k in persistent_keys:
                if k in db_values:
                    out[k] = db_values[k]
                elif k in cls.DEFAULTS:
                    out[k] = copy.deepcopy(cls.DEFAULTS[k])
        return out

    @classmethod
    async def get_many(cls, *keys: str) -> dict[str, Any]:
        return await asyncio.to_thread(cls._get_many_sync, keys)

    @classmethod
    def _get_namespace_sync(cls, namespace: str) -> dict[str, Any]:
        ns = str(namespace or "")
        prefix = f"{ns}."
        out: dict[str, Any] = {
            k: copy.deepcopy(v)
            for k, v in cls.DEFAULTS.items()
            if str(k).startswith(prefix)
        }
        like_pattern = _escape_like_literal(ns) + ".%"
        try:
            with open_webui_db(readonly=True) as conn:
                if _table_exists(conn, "config"):
                    rows = conn.execute(
                        "SELECT key, value FROM config WHERE key LIKE ? ESCAPE '\\'",
                        (like_pattern,),
                    ).fetchall()
                    for r in rows:
                        k = str(r["key"])
                        if not cls._is_persistent_enabled_for(k):
                            continue
                        if r["value"] is not None:
                            out[k] = cls._decode_config_value(r["value"])
        except FileNotFoundError:
            pass
        return out

    @classmethod
    async def get_namespace(cls, namespace: str) -> dict[str, Any]:
        return await asyncio.to_thread(cls._get_namespace_sync, namespace)

    @classmethod
    def _get_all_sync(cls) -> dict[str, Any]:
        out: dict[str, Any] = copy.deepcopy(dict(cls.DEFAULTS))
        try:
            with open_webui_db(readonly=True) as conn:
                if _table_exists(conn, "config"):
                    rows = conn.execute("SELECT key, value FROM config").fetchall()
                    for r in rows:
                        k = str(r["key"])
                        if not cls._is_persistent_enabled_for(k):
                            continue
                        if r["value"] is not None:
                            out[k] = cls._decode_config_value(r["value"])
        except FileNotFoundError:
            pass
        return out

    @classmethod
    async def get_all(cls) -> dict[str, Any]:
        return await asyncio.to_thread(cls._get_all_sync)

    @classmethod
    def _upsert_sync(cls, updates: dict[str, Any]) -> dict[str, Any]:
        if not updates:
            return {}
        to_persist: dict[str, Any] = {}
        for raw_k, v in updates.items():
            k = str(raw_k)
            if not cls._is_persistent_enabled_for(k):
                cls.DEFAULTS[k] = copy.deepcopy(v)
            else:
                to_persist[k] = v
        if to_persist:
            now = int(time.time())
            db_path = resolve_webui_db_path()
            if not os.path.isfile(db_path):
                ensure_webui_db_schema(db_path)
            with open_webui_db(readonly=False) as conn:
                if not _table_exists(conn, "config"):
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS config ("
                        "key TEXT PRIMARY KEY NOT NULL, "
                        "value TEXT, "
                        "updated_at INTEGER)"
                    )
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

    _LAST_ACTIVE_CACHE: dict[str, float] = {}
    _LAST_ACTIVE_LOCK = threading.Lock()
    _ACTIVE_WINDOW_SECONDS = 180
    _DEFAULT_ACTIVE_UPDATE_INTERVAL = 60

    @staticmethod
    def _delete_by_chunks_conn(
        conn: sqlite3.Connection,
        table: str,
        column: str,
        ids: list[str],
    ) -> None:
        if not ids or not _table_exists(conn, table):
            return
        if column not in _table_columns(conn, table):
            return
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            ph = ", ".join("?" for _ in chunk)
            conn.execute(f'DELETE FROM "{table}" WHERE "{column}" IN ({ph})', chunk)

    @staticmethod
    def _delete_by_user_conn(
        conn: sqlite3.Connection,
        table: str,
        user_id: str,
    ) -> None:
        if not user_id or not _table_exists(conn, table):
            return
        if "user_id" not in _table_columns(conn, table):
            return
        conn.execute(f'DELETE FROM "{table}" WHERE user_id = ?', (user_id,))

    @staticmethod
    def _collect_user_owned_ids_conn(conn: sqlite3.Connection, table: str, user_id: str) -> list[str]:
        if not _table_exists(conn, table):
            return []
        cols = _table_columns(conn, table)
        if "id" not in cols or "user_id" not in cols:
            return []
        return [
            str(r["id"])
            for r in conn.execute(f'SELECT id FROM "{table}" WHERE user_id = ?', (user_id,)).fetchall()
            if r["id"]
        ]

    @staticmethod
    def _delete_user_cascade_conn(conn: sqlite3.Connection, user_id: str) -> bool:
        """Suppression cascade complète d'un utilisateur dans une transaction active."""
        chat_ids = HostUsers._collect_user_owned_ids_conn(conn, "chat", user_id)
        file_ids = HostUsers._collect_user_owned_ids_conn(conn, "file", user_id)
        prompt_ids = HostUsers._collect_user_owned_ids_conn(conn, "prompt", user_id)
        tool_ids = HostUsers._collect_user_owned_ids_conn(conn, "tool", user_id)
        function_ids = HostUsers._collect_user_owned_ids_conn(conn, "function", user_id)
        model_ids = HostUsers._collect_user_owned_ids_conn(conn, "model", user_id)
        automation_ids = HostUsers._collect_user_owned_ids_conn(conn, "automation", user_id)
        calendar_ids = HostUsers._collect_user_owned_ids_conn(conn, "calendar", user_id)

        event_ids: set[str] = set()
        if _table_exists(conn, "calendar_event"):
            ce_cols = _table_columns(conn, "calendar_event")
            if "id" in ce_cols and "user_id" in ce_cols:
                for r in conn.execute("SELECT id FROM calendar_event WHERE user_id = ?", (user_id,)).fetchall():
                    if r["id"]:
                        event_ids.add(str(r["id"]))
            if calendar_ids and "id" in ce_cols and "calendar_id" in ce_cols:
                for start in range(0, len(calendar_ids), 500):
                    chunk = calendar_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    for r in conn.execute(
                        f"SELECT id FROM calendar_event WHERE calendar_id IN ({ph})",
                        chunk,
                    ).fetchall():
                        if r["id"]:
                            event_ids.add(str(r["id"]))

        # Tables héritées V6 (EBKP1) traitées de façon défensive.
        HostUsers._delete_by_user_conn(conn, "group_member", user_id)
        comment_ids: list[str] = []
        if _table_exists(conn, "comment"):
            c_cols = _table_columns(conn, "comment")
            found_comments: set[str] = set()
            if "id" in c_cols and "user_id" in c_cols:
                for r in conn.execute("SELECT id FROM comment WHERE user_id = ?", (user_id,)).fetchall():
                    if r["id"]:
                        found_comments.add(str(r["id"]))
            if chat_ids and "id" in c_cols and "resource_type" in c_cols and "resource_id" in c_cols:
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    for r in conn.execute(
                        f"SELECT id FROM comment WHERE resource_type = 'chat' AND resource_id IN ({ph})",
                        chunk,
                    ).fetchall():
                        if r["id"]:
                            found_comments.add(str(r["id"]))
            comment_ids = list(found_comments)
        if _table_exists(conn, "comment_reaction"):
            HostUsers._delete_by_user_conn(conn, "comment_reaction", user_id)
            if comment_ids:
                HostUsers._delete_by_chunks_conn(conn, "comment_reaction", "comment_id", comment_ids)
        if comment_ids:
            HostUsers._delete_by_chunks_conn(conn, "comment", "id", comment_ids)
        HostUsers._delete_by_user_conn(conn, "comment", user_id)

        # Chats & dépendances
        HostUsers._delete_by_user_conn(conn, "chat_message", user_id)
        HostUsers._delete_by_chunks_conn(conn, "chat_message", "chat_id", chat_ids)
        HostUsers._delete_by_user_conn(conn, "chat_file", user_id)
        HostUsers._delete_by_chunks_conn(conn, "chat_file", "chat_id", chat_ids)
        HostUsers._delete_by_chunks_conn(conn, "chat_file", "file_id", file_ids)
        HostUsers._delete_by_user_conn(conn, "chat_view_state", user_id)
        HostUsers._delete_by_chunks_conn(conn, "chat_view_state", "chat_id", chat_ids)
        HostUsers._delete_by_user_conn(conn, "shared_chat", user_id)
        HostUsers._delete_by_chunks_conn(conn, "shared_chat", "chat_id", chat_ids)
        HostUsers._delete_by_chunks_conn(conn, "automation_run", "automation_id", automation_ids)
        HostUsers._delete_by_chunks_conn(conn, "automation_run", "chat_id", chat_ids)
        HostUsers._delete_by_user_conn(conn, "chat", user_id)

        # Ressources utilisateur
        HostUsers._delete_by_user_conn(conn, "folder", user_id)
        HostUsers._delete_by_user_conn(conn, "tag", user_id)
        HostUsers._delete_by_user_conn(conn, "file", user_id)

        # Outils / Fonctions / Modèles / Prompts + historiques
        HostUsers._delete_by_user_conn(conn, "tool_history", user_id)
        HostUsers._delete_by_chunks_conn(conn, "tool_history", "tool_id", tool_ids)
        HostUsers._delete_by_user_conn(conn, "tool", user_id)
        HostUsers._delete_by_user_conn(conn, "function_history", user_id)
        HostUsers._delete_by_chunks_conn(conn, "function_history", "function_id", function_ids)
        HostUsers._delete_by_user_conn(conn, "function", user_id)
        HostUsers._delete_by_user_conn(conn, "model_history", user_id)
        HostUsers._delete_by_chunks_conn(conn, "model_history", "model_id", model_ids)
        HostUsers._delete_by_user_conn(conn, "model", user_id)
        HostUsers._delete_by_user_conn(conn, "prompt_history", user_id)
        HostUsers._delete_by_chunks_conn(conn, "prompt_history", "prompt_id", prompt_ids)
        HostUsers._delete_by_user_conn(conn, "prompt", user_id)

        # Notifications, Automations, Calendriers
        HostUsers._delete_by_user_conn(conn, "notification", user_id)
        HostUsers._delete_by_user_conn(conn, "automation", user_id)
        HostUsers._delete_by_user_conn(conn, "calendar_event_attendee", user_id)
        HostUsers._delete_by_chunks_conn(conn, "calendar_event_attendee", "event_id", list(event_ids))
        HostUsers._delete_by_user_conn(conn, "calendar_event", user_id)
        HostUsers._delete_by_chunks_conn(conn, "calendar_event", "calendar_id", calendar_ids)
        HostUsers._delete_by_user_conn(conn, "calendar", user_id)

        # ACL, clés, sessions, auth & user
        if _table_exists(conn, "access_grant"):
            ag_cols = _table_columns(conn, "access_grant")
            if "principal_type" in ag_cols and "principal_id" in ag_cols:
                conn.execute(
                    "DELETE FROM access_grant WHERE principal_type = 'user' AND principal_id = ?",
                    (user_id,),
                )
        HostUsers._delete_by_user_conn(conn, "api_key", user_id)
        HostUsers._delete_by_user_conn(conn, "auth_session", user_id)
        HostUsers._delete_by_user_conn(conn, "oauth_session", user_id)

        auth_deleted = 0
        if _table_exists(conn, "auth"):
            auth_deleted = conn.execute("DELETE FROM auth WHERE id = ?", (user_id,)).rowcount

        user_deleted = 0
        if _table_exists(conn, "user"):
            user_deleted = conn.execute('DELETE FROM "user" WHERE id = ?', (user_id,)).rowcount
        return user_deleted > 0 or auth_deleted > 0

    @staticmethod
    def _delete_user_by_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "user"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                exists_row = conn.execute(
                    'SELECT 1 FROM "user" WHERE id = ? LIMIT 1',
                    (user_id,),
                ).fetchone()
                if exists_row is None:
                    conn.rollback()
                    return False
                deleted = HostUsers._delete_user_cascade_conn(conn, user_id)
                conn.commit()
                return deleted
            except Exception:
                conn.rollback()
                raise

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
    def get_user_by_email_sync(cls, email: str) -> Optional[HostRecord]:
        """Façade synchrone publique exposée aux modules Étage 2 (sans accès privé inter-module)."""
        return cls._get_user_by_email_sync(email)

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

    @staticmethod
    def _get_num_regular_users_sync() -> int:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return 0
                row = conn.execute(
                    'SELECT COUNT(*) AS cnt FROM "user" WHERE id NOT LIKE \'eval_tmp_%\''
                ).fetchone()
                return int(row["cnt"]) if row is not None else 0
        except FileNotFoundError:
            return 0

    @classmethod
    async def get_num_regular_users(cls) -> int:
        return await asyncio.to_thread(cls._get_num_regular_users_sync)

    @staticmethod
    def _has_users_sync() -> bool:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return False
                row = conn.execute('SELECT EXISTS(SELECT 1 FROM "user") AS ok').fetchone()
                return bool(row["ok"]) if row is not None else False
        except FileNotFoundError:
            return False

    @classmethod
    async def has_users(cls) -> bool:
        return await asyncio.to_thread(cls._has_users_sync)

    @staticmethod
    def _get_first_user_sync() -> Optional[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return None
                row = conn.execute(
                    'SELECT * FROM "user" '
                    "ORDER BY created_at ASC, CASE WHEN role = 'admin' THEN 0 ELSE 1 END ASC, id ASC "
                    "LIMIT 1"
                ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_first_user(cls) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_first_user_sync)

    @staticmethod
    def _get_users_sync(
        filter: Optional[dict[str, Any]] = None,
        sort: Optional[dict[str, Any]] = None,
        skip: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> dict[str, Any]:
        allowed_sort = {"name", "email", "created_at", "last_active_at", "updated_at", "role"}
        order_by = "created_at"
        direction = "asc"
        if sort:
            if sort.get("order_by") is not None:
                order_by = str(sort["order_by"])
            if sort.get("direction") is not None:
                direction = str(sort["direction"]).lower()
        if order_by not in allowed_sort:
            raise ValueError(f"Unsupported user sort field: {order_by}")
        if direction not in {"asc", "desc"}:
            raise ValueError(f"Unsupported user sort direction: {direction}")

        flt = filter or {}
        if "user_ids" in flt and flt["user_ids"] is not None:
            raw_uids = [str(u) for u in flt["user_ids"] if u]
            if not raw_uids:
                return {"users": [], "total": 0}
        else:
            raw_uids = None

        clauses: list[str] = []
        params: list[Any] = []

        query = str(flt.get("query") or "").strip()
        if query:
            like_val = f"%{_escape_like_literal(query)}%"
            clauses.append("(LOWER(name) LIKE LOWER(?) ESCAPE '\\' OR LOWER(email) LIKE LOWER(?) ESCAPE '\\')")
            params.extend([like_val, like_val])

        if raw_uids is not None:
            ph = ", ".join("?" for _ in raw_uids)
            clauses.append(f"id IN ({ph})")
            params.extend(raw_uids)

        roles_flt = flt.get("roles")
        if roles_flt is not None:
            inc_roles: list[str] = []
            exc_roles: list[str] = []
            for item in roles_flt:
                r = str(item or "").strip()
                if not r:
                    continue
                if r.startswith("!"):
                    if len(r) > 1:
                        exc_roles.append(r[1:])
                else:
                    inc_roles.append(r)
            if inc_roles:
                ph = ", ".join("?" for _ in inc_roles)
                clauses.append(f"role IN ({ph})")
                params.extend(inc_roles)
            if exc_roles:
                ph = ", ".join("?" for _ in exc_roles)
                clauses.append(f"role NOT IN ({ph})")
                params.extend(exc_roles)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return {"users": [], "total": 0}
                total_row = conn.execute(
                    f'SELECT COUNT(*) AS cnt FROM "user" {where_sql}',
                    params,
                ).fetchone()
                total = int(total_row["cnt"]) if total_row is not None else 0

                sql = f'SELECT * FROM "user" {where_sql} ORDER BY "{order_by}" {direction.upper()}, id ASC'
                page_params = list(params)
                if limit is not None:
                    sql += " LIMIT ?"
                    page_params.append(max(0, int(limit)))
                    if skip:
                        sql += " OFFSET ?"
                        page_params.append(max(0, int(skip)))
                elif skip:
                    sql += " LIMIT -1 OFFSET ?"
                    page_params.append(max(0, int(skip)))

                rows = conn.execute(sql, page_params).fetchall()
                return {"users": [_row_to_user(r) for r in rows], "total": total}
        except FileNotFoundError:
            return {"users": [], "total": 0}

    @classmethod
    async def get_users(
        cls,
        filter: Optional[dict[str, Any]] = None,
        sort: Optional[dict[str, Any]] = None,
        skip: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(cls._get_users_sync, filter, sort, skip, limit)

    @staticmethod
    def _get_user_by_oauth_sub_sync(provider: str, sub: str) -> Optional[HostRecord]:
        clean_provider = str(provider or "")
        clean_sub = str(sub if sub is not None else "")
        if not clean_provider or not clean_sub:
            return None
        safe_provider = clean_provider.replace('"', '\\"')
        json_path = f'$."{safe_provider}".sub'
        is_int = bool(re.fullmatch(r"-?[0-9]+", clean_sub))
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return None
                if is_int:
                    row = conn.execute(
                        'SELECT * FROM "user" WHERE oauth IS NOT NULL '
                        "AND (json_extract(oauth, ?) = ? OR json_extract(oauth, ?) = ?) LIMIT 1",
                        (json_path, clean_sub, json_path, int(clean_sub)),
                    ).fetchone()
                else:
                    row = conn.execute(
                        'SELECT * FROM "user" WHERE oauth IS NOT NULL '
                        "AND json_extract(oauth, ?) = ? LIMIT 1",
                        (json_path, clean_sub),
                    ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_user_by_oauth_sub(cls, provider: str, sub: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_user_by_oauth_sub_sync, provider, sub)

    @staticmethod
    def _update_user_oauth_by_id_sync(user_id: str, provider: str, sub: str) -> Optional[HostRecord]:
        if not user_id or not provider:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "user"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute('SELECT oauth FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                oauth_data = _json_loads(row["oauth"], {})
                if not isinstance(oauth_data, dict):
                    oauth_data = {}
                oauth_data[str(provider)] = {"sub": sub}
                conn.execute(
                    'UPDATE "user" SET oauth = ?, updated_at = ? WHERE id = ?',
                    (_json_dumps(oauth_data), now, user_id),
                )
                conn.commit()
                updated = conn.execute('SELECT * FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
                return _row_to_user(updated) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_user_oauth_by_id(cls, id: str, provider: str, sub: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_user_oauth_by_id_sync, id, provider, sub)

    @staticmethod
    def _update_user_settings_by_id_sync(user_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        if not user_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "user"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute('SELECT settings FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                settings = _json_loads(row["settings"], {})
                if not isinstance(settings, dict):
                    settings = {}
                for k, v in (updated or {}).items():
                    if k == "ui" and isinstance(v, dict):
                        ui = settings.get("ui")
                        if not isinstance(ui, dict):
                            ui = {}
                        for sub_k, sub_v in v.items():
                            if sub_v is None:
                                ui.pop(sub_k, None)
                            else:
                                ui[sub_k] = sub_v
                        settings["ui"] = ui
                    elif v is None:
                        settings.pop(k, None)
                    else:
                        settings[k] = v
                conn.execute(
                    'UPDATE "user" SET settings = ?, updated_at = ? WHERE id = ?',
                    (_json_dumps(settings), now, user_id),
                )
                conn.commit()
                res_row = conn.execute('SELECT * FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
                return _row_to_user(res_row) if res_row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_user_settings_by_id(cls, id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_user_settings_by_id_sync, id, updated)

    @staticmethod
    def _update_user_status_by_id_sync(
        user_id: str,
        status_emoji: Optional[str] = None,
        status_message: Optional[str] = None,
        status_expires_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        if not user_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "user")
            if not cols:
                return None
            updates: dict[str, Any] = {}
            if "status_emoji" in cols:
                updates["status_emoji"] = status_emoji
            if "status_message" in cols:
                updates["status_message"] = status_message
            if "status_expires_at" in cols:
                updates["status_expires_at"] = status_expires_at
            if "updated_at" in cols:
                updates["updated_at"] = now
            if updates:
                set_sql = ", ".join(f'"{k}" = ?' for k in updates)
                cur = conn.execute(
                    f'UPDATE "user" SET {set_sql} WHERE id = ?',
                    [*updates.values(), user_id],
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    return None
                conn.commit()
            row = conn.execute('SELECT * FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
            return _row_to_user(row) if row is not None else None

    @classmethod
    async def update_user_status_by_id(
        cls,
        id: str,
        status_emoji: Optional[str] = None,
        status_message: Optional[str] = None,
        status_expires_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._update_user_status_by_id_sync,
            id,
            status_emoji,
            status_message,
            status_expires_at,
        )

    @classmethod
    def _update_last_active_by_id_sync(cls, user_id: str) -> None:
        if not user_id:
            return
        raw_interval = os.environ.get("DATABASE_USER_ACTIVE_STATUS_UPDATE_INTERVAL")
        try:
            interval = int(raw_interval) if raw_interval is not None and raw_interval.strip() != "" else cls._DEFAULT_ACTIVE_UPDATE_INTERVAL
        except ValueError:
            interval = cls._DEFAULT_ACTIVE_UPDATE_INTERVAL
        if interval < 0:
            interval = 0
        now_mono = time.monotonic()
        with cls._LAST_ACTIVE_LOCK:
            last = cls._LAST_ACTIVE_CACHE.get(user_id)
            if interval > 0 and last is not None and (now_mono - last) < interval:
                return
            cls._LAST_ACTIVE_CACHE[user_id] = now_mono
        now_ts = int(time.time())
        try:
            with open_webui_db(readonly=False) as conn:
                if _table_exists(conn, "user"):
                    conn.execute(
                        'UPDATE "user" SET last_active_at = ? WHERE id = ?',
                        (now_ts, user_id),
                    )
                    conn.commit()
        except Exception:
            with cls._LAST_ACTIVE_LOCK:
                cls._LAST_ACTIVE_CACHE.pop(user_id, None)
            raise

    @classmethod
    async def update_last_active_by_id(cls, id: str) -> None:
        await asyncio.to_thread(cls._update_last_active_by_id_sync, id)

    @classmethod
    def _get_active_user_count_sync(cls) -> int:
        cutoff = int(time.time()) - cls._ACTIVE_WINDOW_SECONDS
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return 0
                row = conn.execute(
                    'SELECT COUNT(*) AS cnt FROM "user" WHERE last_active_at >= ?',
                    (cutoff,),
                ).fetchone()
                return int(row["cnt"]) if row is not None else 0
        except FileNotFoundError:
            return 0

    @classmethod
    async def get_active_user_count(cls) -> int:
        return await asyncio.to_thread(cls._get_active_user_count_sync)

    @staticmethod
    def _get_num_users_active_today_sync() -> int:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        start_of_day = int(now_utc.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return 0
                row = conn.execute(
                    'SELECT COUNT(*) AS cnt FROM "user" WHERE last_active_at >= ?',
                    (start_of_day,),
                ).fetchone()
                return int(row["cnt"]) if row is not None else 0
        except FileNotFoundError:
            return 0

    @classmethod
    async def get_num_users_active_today(cls) -> int:
        return await asyncio.to_thread(cls._get_num_users_active_today_sync)

    @classmethod
    def _is_user_active_sync(cls, user_id: str) -> bool:
        if not user_id:
            return False
        cutoff = int(time.time()) - cls._ACTIVE_WINDOW_SECONDS
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return False
                row = conn.execute(
                    'SELECT 1 FROM "user" WHERE id = ? AND last_active_at >= ? LIMIT 1',
                    (user_id, cutoff),
                ).fetchone()
                return row is not None
        except FileNotFoundError:
            return False

    @classmethod
    async def is_user_active(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._is_user_active_sync, user_id)

    @staticmethod
    def _get_valid_user_ids_sync(user_ids: list[str]) -> list[str]:
        clean_ids = list(dict.fromkeys(str(uid) for uid in (user_ids or []) if uid))
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "user"):
                    return []
                found: set[str] = set()
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f'SELECT id FROM "user" WHERE id IN ({ph})',
                        chunk,
                    ).fetchall()
                    for r in rows:
                        found.add(str(r["id"]))
                return [uid for uid in clean_ids if uid in found]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_valid_user_ids(cls, user_ids: list[str]) -> list[str]:
        return await asyncio.to_thread(cls._get_valid_user_ids_sync, user_ids)


# =============================================================================
# DAO 3 : HostAuths & Helpers Crypto
# =============================================================================

PASSWORD_BCRYPT_MAX_BYTES = 72
_MFA_EPHEMERAL_KEYS = ("login_challenge", "manage_challenge", "reset_ticket")


def _build_placeholder_hash() -> str:
    if _bcrypt is not None:
        return _bcrypt.hashpw(b"placeholder", _bcrypt.gensalt()).decode("utf-8")
    if _Argon2PasswordHasher is not None:
        return _Argon2PasswordHasher().hash("placeholder")
    return "!disabled-placeholder!"


PLACEHOLDER_HASH: str = _build_placeholder_hash()


def validate_password(password: str, *, algorithm: Optional[str] = None) -> None:
    """Valide un mot de passe (non vide, limite 72 octets UTF-8 pour bcrypt)."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string")
    alg = str(algorithm or os.environ.get("PASSWORD_HASH_ALGORITHM") or "argon2").strip().lower()
    if alg == "bcrypt" and len(password.encode("utf-8")) > PASSWORD_BCRYPT_MAX_BYTES:
        raise ValueError(f"Password exceeds bcrypt maximum length of {PASSWORD_BCRYPT_MAX_BYTES} bytes")


def hash_password(password: str, algorithm: str = "argon2") -> str:
    alg = str(algorithm or "argon2").strip().lower()
    validate_password(password, algorithm=alg)
    if alg == "argon2":
        if _Argon2PasswordHasher is None:
            raise RuntimeError("argon2-cffi is required for argon2 password hashing")
        return str(_Argon2PasswordHasher().hash(password))
    if alg == "bcrypt":
        if _bcrypt is None:
            raise RuntimeError("bcrypt is required for bcrypt password hashing")
        return _bcrypt.hashpw(password.encode("utf-8"), _bcrypt.gensalt()).decode("utf-8")
    raise ValueError(f"Unsupported password hash algorithm: {algorithm}")


def verify_password(plain: str, hashed: str) -> bool:
    if not plain or not hashed or not isinstance(plain, str) or not isinstance(hashed, str):
        return False
    if hashed.startswith("$argon2"):
        if _Argon2PasswordHasher is None:
            raise RuntimeError("argon2-cffi is required to verify argon2 password hashes")
        try:
            return bool(_Argon2PasswordHasher().verify(hashed, plain))
        except (_Argon2InvalidHashError, _Argon2VerificationError, ValueError):
            return False
    if hashed.startswith(("$2a$", "$2b$", "$2y$")):
        if _bcrypt is None:
            raise RuntimeError("bcrypt is required to verify bcrypt password hashes")
        try:
            return bool(
                _bcrypt.checkpw(
                    plain.encode("utf-8")[:PASSWORD_BCRYPT_MAX_BYTES],
                    hashed.encode("utf-8"),
                )
            )
        except ValueError:
            return False
    return False


class HostAuths:
    @staticmethod
    def _row_to_auth(row: sqlite3.Row) -> HostRecord:
        keys = set(row.keys())
        raw_mfa = _json_loads(row["mfa"], None) if "mfa" in keys else None
        mfa_val = raw_mfa if isinstance(raw_mfa, dict) else None
        return HostRecord(
            id=row["id"],
            email=row["email"],
            password=row["password"] if "password" in keys else None,
            active=_to_bool(row["active"], False),
            session_stamp=row["session_stamp"] if "session_stamp" in keys else None,
            mfa=mfa_val,
        )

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
                for opt_col in ("password", "session_stamp", "mfa"):
                    if opt_col in cols:
                        select_cols.append(opt_col)
                row = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM auth WHERE id = ? LIMIT 1",
                    (auth_id,),
                ).fetchone()
                return HostAuths._row_to_auth(row) if row is not None else None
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
                    "mfa": None,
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

    @staticmethod
    def _lookup_auth_and_user_by_email_sync(email: str) -> Optional[tuple[HostRecord, HostRecord]]:
        clean = str(email or "").strip()
        if not clean:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "auth") or not _table_exists(conn, "user"):
                    return None
                auth_cols = _table_columns(conn, "auth")
                u_row = conn.execute(
                    'SELECT u.* FROM "user" u JOIN auth a ON a.id = u.id '
                    "WHERE lower(u.email) = lower(?) LIMIT 1",
                    (clean,),
                ).fetchone()
                if u_row is None:
                    return None
                select_cols = ["id", "email", "active"]
                for opt_col in ("password", "session_stamp", "mfa"):
                    if opt_col in auth_cols:
                        select_cols.append(opt_col)
                a_row = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM auth WHERE id = ? LIMIT 1",
                    (u_row["id"],),
                ).fetchone()
                if a_row is None:
                    return None
                return _row_to_user(u_row), HostAuths._row_to_auth(a_row)
        except FileNotFoundError:
            return None

    @classmethod
    async def authenticate_user(
        cls,
        email: str,
        verify_fn: Callable[[str], Awaitable[bool]],
    ) -> Optional[tuple[HostRecord, HostRecord]]:
        pair = await asyncio.to_thread(cls._lookup_auth_and_user_by_email_sync, email)
        # Connexion SQLite fermée avant tout await de vérification (mitigation CWE-208).
        if pair is None:
            await verify_fn(PLACEHOLDER_HASH)
            return None
        user_rec, auth_rec = pair
        if not auth_rec.active or not auth_rec.password:
            await verify_fn(PLACEHOLDER_HASH)
            return None
        ok = await verify_fn(auth_rec.password)
        if not ok:
            return None
        return user_rec, auth_rec

    @staticmethod
    def _authenticate_user_by_email_sync(email: str) -> Optional[HostRecord]:
        clean = str(email or "").strip()
        if not clean:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "auth") or not _table_exists(conn, "user"):
                    return None
                row = conn.execute(
                    'SELECT u.* FROM "user" u JOIN auth a ON a.id = u.id '
                    "WHERE lower(u.email) = lower(?) AND a.active = 1 LIMIT 1",
                    (clean,),
                ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def authenticate_user_by_email(cls, email: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._authenticate_user_by_email_sync, email)

    @staticmethod
    def _update_email_by_id_sync(user_id: str, email: str) -> bool:
        clean = str(email or "").strip()
        if not user_id or not clean:
            return False
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth") or not _table_exists(conn, "user"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                collision = conn.execute(
                    'SELECT id FROM "user" WHERE lower(email) = lower(?) AND id != ? LIMIT 1',
                    (clean, user_id),
                ).fetchone()
                if collision is not None:
                    conn.rollback()
                    return False
                cur_a = conn.execute(
                    "UPDATE auth SET email = ? WHERE id = ?",
                    (clean, user_id),
                )
                cur_u = conn.execute(
                    'UPDATE "user" SET email = ?, updated_at = ? WHERE id = ?',
                    (clean, now, user_id),
                )
                if cur_a.rowcount == 0 or cur_u.rowcount == 0:
                    conn.rollback()
                    return False
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                conn.rollback()
                return False
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_email_by_id(cls, user_id: str, email: str) -> bool:
        return await asyncio.to_thread(cls._update_email_by_id_sync, user_id, email)

    @staticmethod
    def _update_mfa_by_id_sync(
        auth: HostRecord,
        mfa_dict: dict[str, Any],
        revoke: bool = False,
    ) -> Optional[HostRecord]:
        if auth is None or not getattr(auth, "id", None):
            return None
        expected_rev = auth.mfa.get("revision") if isinstance(auth.mfa, dict) else None
        new_mfa = copy.deepcopy(mfa_dict)
        new_mfa["revision"] = str(uuid.uuid4())
        new_stamp = str(uuid.uuid4()) if revoke else auth.session_stamp
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE auth SET mfa = ?, session_stamp = ? "
                    "WHERE id = ? "
                    "AND active = 1 "
                    "AND password IS ? "
                    "AND session_stamp IS ? "
                    "AND json_extract(mfa, '$.revision') IS ?",
                    (
                        _json_dumps(new_mfa),
                        new_stamp,
                        auth.id,
                        auth.password,
                        auth.session_stamp,
                        expected_rev,
                    ),
                )
                if cur.rowcount != 1:
                    conn.rollback()
                    return None
                conn.commit()
                row = conn.execute("SELECT * FROM auth WHERE id = ? LIMIT 1", (auth.id,)).fetchone()
                return HostAuths._row_to_auth(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_mfa_by_id(
        cls,
        auth: HostRecord,
        mfa_dict: dict[str, Any],
        *,
        revoke: bool = False,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_mfa_by_id_sync, auth, mfa_dict, revoke)

    @staticmethod
    def _strip_mfa_challenges(mfa_obj: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        if not isinstance(mfa_obj, dict):
            return None
        cleaned = copy.deepcopy(mfa_obj)
        for key in _MFA_EPHEMERAL_KEYS:
            cleaned.pop(key, None)
        cleaned["revision"] = str(uuid.uuid4())
        return cleaned

    @staticmethod
    def _update_user_password_by_id_sync(
        user_id: str,
        new_password_hash: str,
        current_auth: Optional[HostRecord] = None,
    ) -> bool:
        if not user_id or not new_password_hash:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                if current_auth is None:
                    row = conn.execute("SELECT * FROM auth WHERE id = ? LIMIT 1", (user_id,)).fetchone()
                    if row is None:
                        conn.rollback()
                        return False
                    ref_auth = HostAuths._row_to_auth(row)
                else:
                    ref_auth = current_auth
                expected_rev = ref_auth.mfa.get("revision") if isinstance(ref_auth.mfa, dict) else None
                new_mfa = HostAuths._strip_mfa_challenges(ref_auth.mfa)
                new_mfa_sql = _json_dumps(new_mfa) if new_mfa is not None else None
                new_stamp = str(uuid.uuid4())
                cur = conn.execute(
                    "UPDATE auth SET password = ?, session_stamp = ?, mfa = ? "
                    "WHERE id = ? "
                    "AND password IS ? "
                    "AND session_stamp IS ? "
                    "AND json_extract(mfa, '$.revision') IS ?",
                    (
                        new_password_hash,
                        new_stamp,
                        new_mfa_sql,
                        user_id,
                        ref_auth.password,
                        ref_auth.session_stamp,
                        expected_rev,
                    ),
                )
                if cur.rowcount != 1:
                    conn.rollback()
                    raise ValueError("Concurrent auth modification detected")
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_user_password_by_id(
        cls,
        user_id: str,
        new_password_hash: str,
        *,
        current_auth: Optional[HostRecord] = None,
    ) -> bool:
        return await asyncio.to_thread(
            cls._update_user_password_by_id_sync,
            user_id,
            new_password_hash,
            current_auth,
        )

    @staticmethod
    def _revoke_sessions_by_user_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM auth WHERE id = ? LIMIT 1", (user_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return False
                auth_rec = HostAuths._row_to_auth(row)
                expected_rev = auth_rec.mfa.get("revision") if isinstance(auth_rec.mfa, dict) else None
                new_mfa = HostAuths._strip_mfa_challenges(auth_rec.mfa)
                new_mfa_sql = _json_dumps(new_mfa) if new_mfa is not None else None
                new_stamp = str(uuid.uuid4())
                cur = conn.execute(
                    "UPDATE auth SET session_stamp = ?, mfa = ? "
                    "WHERE id = ? AND session_stamp IS ? AND json_extract(mfa, '$.revision') IS ?",
                    (new_stamp, new_mfa_sql, user_id, auth_rec.session_stamp, expected_rev),
                )
                if cur.rowcount != 1:
                    conn.rollback()
                    return False
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def revoke_sessions_by_user_id(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._revoke_sessions_by_user_id_sync, user_id)

    @staticmethod
    def _revoke_all_sessions_sync() -> list[str]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth"):
                return []
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute("SELECT * FROM auth").fetchall()
                revoked: list[str] = []
                for row in rows:
                    auth_rec = HostAuths._row_to_auth(row)
                    expected_rev = auth_rec.mfa.get("revision") if isinstance(auth_rec.mfa, dict) else None
                    new_mfa = HostAuths._strip_mfa_challenges(auth_rec.mfa)
                    new_mfa_sql = _json_dumps(new_mfa) if new_mfa is not None else None
                    new_stamp = str(uuid.uuid4())
                    cur = conn.execute(
                        "UPDATE auth SET session_stamp = ?, mfa = ? "
                        "WHERE id = ? AND session_stamp IS ? AND json_extract(mfa, '$.revision') IS ?",
                        (new_stamp, new_mfa_sql, auth_rec.id, auth_rec.session_stamp, expected_rev),
                    )
                    if cur.rowcount == 1:
                        revoked.append(str(auth_rec.id))
                conn.commit()
                return revoked
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def revoke_all_sessions(cls) -> list[str]:
        return await asyncio.to_thread(cls._revoke_all_sessions_sync)

    @staticmethod
    def _delete_auth_by_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth") and not _table_exists(conn, "user"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                deleted = HostUsers._delete_user_cascade_conn(conn, user_id)
                conn.commit()
                return deleted
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_auth_by_id(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_auth_by_id_sync, user_id)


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
            return set(direct)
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
            if ptype == "anyone" and pid == "*" and permission == "read":
                return True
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

    replace_access_grants_conn = _replace_access_grants_conn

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
                        if (
                            (ptype == "anyone" and pid == "*" and permission == "read")
                            or (ptype == "user" and pid in ("*", user_id))
                            or (ptype == "group" and pid in gids)
                        ):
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
                            if (
                                (ptype == "anyone" and pid == "*" and permission == "read")
                                or (ptype == "user" and pid in ("*", user_id))
                                or (ptype == "group" and pid in gids)
                            ):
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

    @staticmethod
    def _get_grants_by_resource_sync(resource_type: str, resource_id: str) -> list[HostRecord]:
        if not resource_type or not resource_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "access_grant"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM access_grant "
                    "WHERE resource_type = ? AND resource_id = ? "
                    "ORDER BY created_at ASC, id ASC",
                    (resource_type, resource_id),
                ).fetchall()
                return [_row_to_access_grant(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_grants_by_resource(cls, resource_type: str, resource_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_grants_by_resource_sync, resource_type, resource_id)

    @staticmethod
    def _get_grants_by_resources_sync(
        resource_type: str,
        resource_ids: list[str],
    ) -> dict[str, list[HostRecord]]:
        clean_ids = list(dict.fromkeys(str(rid) for rid in (resource_ids or []) if rid))
        out: dict[str, list[HostRecord]] = {rid: [] for rid in clean_ids}
        if not resource_type or not clean_ids:
            return out
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "access_grant"):
                    return out
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM access_grant "
                        f"WHERE resource_type = ? AND resource_id IN ({ph}) "
                        "ORDER BY created_at ASC, id ASC",
                        [resource_type, *chunk],
                    ).fetchall()
                    for r in rows:
                        out.setdefault(str(r["resource_id"]), []).append(_row_to_access_grant(r))
                return out
        except FileNotFoundError:
            return out

    @classmethod
    async def get_grants_by_resources(
        cls,
        resource_type: str,
        resource_ids: list[str],
    ) -> dict[str, list[HostRecord]]:
        return await asyncio.to_thread(cls._get_grants_by_resources_sync, resource_type, resource_ids)

    @staticmethod
    def _has_anyone_access_sync(
        resource_type: str,
        resource_id: str,
        permission: str = "read",
    ) -> bool:
        if not resource_type or not resource_id:
            return False
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "access_grant"):
                    return False
                row = conn.execute(
                    "SELECT 1 FROM access_grant "
                    "WHERE resource_type = ? AND resource_id = ? "
                    "AND principal_type = 'anyone' AND principal_id = '*' AND permission = ? LIMIT 1",
                    (resource_type, resource_id, permission),
                ).fetchone()
                return row is not None
        except FileNotFoundError:
            return False

    @classmethod
    async def has_anyone_access(
        cls,
        resource_type: str,
        resource_id: str,
        permission: str = "read",
    ) -> bool:
        return await asyncio.to_thread(cls._has_anyone_access_sync, resource_type, resource_id, permission)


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


def _build_valve_fernet_instance() -> Optional[Any]:
    if _Fernet is None:
        return None
    key_str = os.environ.get("WEBUI_SECRET_KEY", "t0p-s3cr3t")
    if len(key_str) != 44:
        key_bytes = base64.urlsafe_b64encode(hashlib.sha256(key_str.encode("utf-8")).digest())
        return _Fernet(key_bytes)
    try:
        return _Fernet(key_str.encode("utf-8"))
    except ValueError:
        key_bytes = base64.urlsafe_b64encode(hashlib.sha256(key_str.encode("utf-8")).digest())
        return _Fernet(key_bytes)


def _is_valve_encryption_enabled() -> bool:
    return os.environ.get("ENABLE_VALVE_ENCRYPTION", "true").strip().lower() in ("1", "true", "yes", "on")


def encrypt_valves(valves: dict[str, Any]) -> Any:
    """Chiffre un dict de valves en jeton Fernet brut (sans préfixe enc:), si actif et disponible."""
    if not isinstance(valves, dict):
        return valves
    if not _is_valve_encryption_enabled():
        return valves
    fernet = _build_valve_fernet_instance()
    if fernet is None:
        return valves
    payload = json.dumps(valves, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return fernet.encrypt(payload).decode("utf-8")


def decrypt_valves(raw: Any) -> dict[str, Any]:
    """Déchiffre un jeton Fernet (brut ou JSONifié) ou désérialise un dict JSON clair."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return {}
    stripped = raw.strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, ValueError):
            return {}
    if stripped.startswith('"'):
        try:
            unwrapped = json.loads(stripped)
            if isinstance(unwrapped, (str, dict)):
                return decrypt_valves(unwrapped)
        except (json.JSONDecodeError, ValueError):
            return {}
        return {}
    fernet = _build_valve_fernet_instance()
    if fernet is None:
        return {}
    try:
        decrypted = fernet.decrypt(stripped.encode("utf-8")).decode("utf-8")
        parsed = json.loads(decrypted)
        return dict(parsed) if isinstance(parsed, dict) else {}
    except (_FernetInvalidToken, json.JSONDecodeError, ValueError):
        return {}


def _encode_valves_for_db(valves: Any) -> Optional[str]:
    if valves is None:
        return None
    if isinstance(valves, dict):
        enc = encrypt_valves(valves)
        return enc if isinstance(enc, str) else _json_dumps(enc)
    if isinstance(valves, str):
        return valves
    return _json_dumps(valves)


def _get_user_valves_sync(namespace: str, item_id: str, user_id: str) -> dict[str, Any]:
    if not namespace or not item_id or not user_id:
        return {}
    try:
        with open_webui_db(readonly=True) as conn:
            if not _table_exists(conn, "user"):
                return {}
            row = conn.execute('SELECT settings FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
            if row is None:
                return {}
            settings = _json_loads(row["settings"], {})
            if not isinstance(settings, dict):
                return {}
            ns_data = settings.get(namespace)
            if not isinstance(ns_data, dict):
                return {}
            valves_map = ns_data.get("valves")
            if not isinstance(valves_map, dict):
                return {}
            return decrypt_valves(valves_map.get(item_id))
    except FileNotFoundError:
        return {}


def _update_user_valves_sync(namespace: str, item_id: str, user_id: str, valves: dict[str, Any]) -> dict[str, Any]:
    clean_valves = dict(valves or {}) if isinstance(valves, dict) else {}
    if not namespace or not item_id or not user_id:
        return clean_valves
    now = int(time.time())
    with open_webui_db(readonly=False) as conn:
        if not _table_exists(conn, "user"):
            return clean_valves
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute('SELECT settings FROM "user" WHERE id = ? LIMIT 1', (user_id,)).fetchone()
            if row is None:
                conn.rollback()
                return clean_valves
            settings = _json_loads(row["settings"], {})
            if not isinstance(settings, dict):
                settings = {}
            ns_data = settings.get(namespace)
            if not isinstance(ns_data, dict):
                ns_data = {}
                settings[namespace] = ns_data
            valves_map = ns_data.get("valves")
            if not isinstance(valves_map, dict):
                valves_map = {}
                ns_data["valves"] = valves_map
            valves_map[item_id] = encrypt_valves(clean_valves)
            conn.execute(
                'UPDATE "user" SET settings = ?, updated_at = ? WHERE id = ?',
                (_json_dumps(settings), now, user_id),
            )
            conn.commit()
            return clean_valves
        except Exception:
            conn.rollback()
            raise


def _diff_snapshot_dicts(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    b = before if isinstance(before, dict) else {}
    a = after if isinstance(after, dict) else {}
    all_keys = sorted(set(b.keys()) | set(a.keys()))
    added: list[str] = []
    removed: list[str] = []
    changed: dict[str, dict[str, Any]] = {}
    unified_diffs: dict[str, str] = {}
    for k in all_keys:
        if k not in b:
            added.append(k)
        elif k not in a:
            removed.append(k)
        elif b[k] != a[k]:
            bv, av = b[k], a[k]
            changed[k] = {"before": bv, "after": av}
            if isinstance(bv, str) and isinstance(av, str):
                unified_diffs[k] = "".join(
                    difflib.unified_diff(
                        bv.splitlines(keepends=True),
                        av.splitlines(keepends=True),
                        fromfile=f"before/{k}",
                        tofile=f"after/{k}",
                    )
                )
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unified_diffs": unified_diffs,
    }


def _row_to_history_entry(row: sqlite3.Row, fk_col: str) -> HostRecord:
    keys = set(row.keys())
    data: dict[str, Any] = {
        "id": str(row["id"]),
        fk_col: row[fk_col] if fk_col in keys else None,
        "parent_id": row["parent_id"] if "parent_id" in keys else None,
        "snapshot": _json_loads(row["snapshot"], {}) if "snapshot" in keys else {},
        "user_id": row["user_id"] if "user_id" in keys else "",
        "commit_message": row["commit_message"] if "commit_message" in keys else None,
        "created_at": int(row["created_at"] or 0) if "created_at" in keys else 0,
    }
    return HostRecord(**data)


def _row_to_tool(conn: sqlite3.Connection, row: sqlite3.Row, defer_content: bool = False) -> HostRecord:
    keys = set(row.keys())
    tid = str(row["id"])
    raw_valves = row["valves"] if "valves" in keys else None
    valves = decrypt_valves(raw_valves) if raw_valves is not None else None
    return HostRecord(
        id=tid,
        version_id=row["version_id"] if "version_id" in keys else None,
        user_id=row["user_id"] if "user_id" in keys else "",
        name=row["name"] if "name" in keys else "",
        content="" if defer_content else (row["content"] if "content" in keys else ""),
        specs=_json_loads(row["specs"], []) if "specs" in keys else [],
        meta=_json_loads(row["meta"], {}) if "meta" in keys else {},
        valves=valves,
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
    def _get_tools_by_ids_sync(tool_ids: list[str]) -> dict[str, HostRecord]:
        clean_ids = list(dict.fromkeys(str(tid) for tid in (tool_ids or []) if tid))
        if not clean_ids:
            return {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool"):
                    return {}
                out: dict[str, HostRecord] = {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(f"SELECT * FROM tool WHERE id IN ({ph})", chunk).fetchall()
                    for r in rows:
                        rec = _row_to_tool(conn, r)
                        out[str(rec.id)] = rec
                return out
        except FileNotFoundError:
            return {}

    @classmethod
    async def get_tools_by_ids(cls, tool_ids: list[str]) -> dict[str, HostRecord]:
        return await asyncio.to_thread(cls._get_tools_by_ids_sync, tool_ids)

    @staticmethod
    def _get_tools_sync(
        user_id: Optional[str] = None,
        active_only: bool = False,
        permission: str = "read",
        defer_content: bool = False,
    ) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool"):
                    return []
                cols = _table_columns(conn, "tool")
                if defer_content:
                    proj = [c for c in cols if c != "content"]
                    sel_sql = ", ".join(f'"{c}"' for c in proj) if proj else "id"
                else:
                    sel_sql = "*"
                sql = f"SELECT {sel_sql} FROM tool"
                if active_only and "is_active" in cols:
                    sql += " WHERE is_active = 1"
                sql += " ORDER BY updated_at DESC" if "updated_at" in cols else ""
                rows = conn.execute(sql).fetchall()
                if not user_id:
                    return [_row_to_tool(conn, r, defer_content=defer_content) for r in rows]
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                out: list[HostRecord] = []
                for r in rows:
                    tid = str(r["id"])
                    if str(r["user_id"]) == user_id or HostAccessGrants._has_access_conn(
                        conn, user_id, "tool", tid, permission, gids
                    ):
                        out.append(_row_to_tool(conn, r, defer_content=defer_content))
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_tools(
        cls,
        user_id: Optional[str] = None,
        active_only: bool = False,
        permission: str = "read",
        defer_content: bool = False,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_tools_sync, user_id, active_only, permission, defer_content)

    @staticmethod
    def _is_tool_active_sync(tool_id: str) -> bool:
        if not tool_id:
            return False
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool"):
                    return False
                row = conn.execute("SELECT is_active FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
                return _to_bool(row["is_active"], True) if row is not None else False
        except FileNotFoundError:
            return False

    @classmethod
    async def is_tool_active(cls, tool_id: str) -> bool:
        return await asyncio.to_thread(cls._is_tool_active_sync, tool_id)

    @staticmethod
    def _toggle_tool_by_id_sync(tool_id: str) -> Optional[HostRecord]:
        if not tool_id:
            return None
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "tool")
            if not cols:
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                new_active = 0 if _to_bool(row["is_active"], True) else 1
                if "updated_at" in cols:
                    conn.execute(
                        "UPDATE tool SET is_active = ?, updated_at = ? WHERE id = ?",
                        (new_active, int(time.time()), tool_id),
                    )
                else:
                    conn.execute("UPDATE tool SET is_active = ? WHERE id = ?", (new_active, tool_id))
                updated = conn.execute("SELECT * FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
                conn.commit()
                return _row_to_tool(conn, updated) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def toggle_tool_by_id(cls, tool_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._toggle_tool_by_id_sync, tool_id)

    @classmethod
    async def get_tools_by_user_id(
        cls,
        user_id: str,
        permission: str = "write",
        defer_content: bool = False,
    ) -> list[HostRecord]:
        if not user_id:
            return []
        return await cls.get_tools(user_id=user_id, permission=permission, defer_content=defer_content)

    @staticmethod
    def _get_tool_valves_by_id_sync(tool_id: str) -> Optional[dict[str, Any]]:
        if not tool_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool"):
                    return None
                row = conn.execute("SELECT valves FROM tool WHERE id = ? LIMIT 1", (tool_id,)).fetchone()
                if row is None:
                    return None
                return decrypt_valves(row["valves"])
        except FileNotFoundError:
            return None

    @classmethod
    async def get_tool_valves_by_id(cls, tool_id: str) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._get_tool_valves_by_id_sync, tool_id)

    @staticmethod
    def _update_tool_valves_by_id_sync(tool_id: str, valves: dict[str, Any]) -> Optional[dict[str, Any]]:
        if not tool_id:
            return None
        clean_valves = dict(valves or {}) if isinstance(valves, dict) else {}
        encoded = _encode_valves_for_db(clean_valves)
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "tool")
            if not cols or "valves" not in cols:
                return None
            if "updated_at" in cols:
                cur = conn.execute(
                    "UPDATE tool SET valves = ?, updated_at = ? WHERE id = ?",
                    (encoded, int(time.time()), tool_id),
                )
            else:
                cur = conn.execute("UPDATE tool SET valves = ? WHERE id = ?", (encoded, tool_id))
            conn.commit()
            return clean_valves if cur.rowcount > 0 else None

    @classmethod
    async def update_tool_valves_by_id(cls, tool_id: str, valves: dict[str, Any]) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._update_tool_valves_by_id_sync, tool_id, valves)

    @classmethod
    async def get_user_valves_by_id_and_user_id(cls, tool_id: str, user_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(_get_user_valves_sync, "tools", tool_id, user_id)

    @classmethod
    async def update_user_valves_by_id_and_user_id(
        cls,
        tool_id: str,
        user_id: str,
        valves: dict[str, Any],
    ) -> dict[str, Any]:
        return await asyncio.to_thread(_update_user_valves_sync, "tools", tool_id, user_id, valves)

    @staticmethod
    def _get_history_by_tool_id_sync(tool_id: str, page: int = 1, page_size: int = 30) -> list[HostRecord]:
        if not tool_id:
            return []
        eff_size = max(1, int(page_size or 30))
        offset = (max(1, int(page or 1)) - 1) * eff_size
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool_history"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM tool_history WHERE tool_id = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                    (tool_id, eff_size, offset),
                ).fetchall()
                return [_row_to_history_entry(r, "tool_id") for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_history_by_tool_id(
        cls,
        tool_id: str,
        page: int = 1,
        page_size: int = 30,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_history_by_tool_id_sync, tool_id, page, page_size)

    @staticmethod
    def _get_history_entry_by_id_sync(tool_id: str, history_id: str) -> Optional[HostRecord]:
        if not tool_id or not history_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "tool_history"):
                    return None
                row = conn.execute(
                    "SELECT * FROM tool_history WHERE tool_id = ? AND id = ? LIMIT 1",
                    (tool_id, history_id),
                ).fetchone()
                return _row_to_history_entry(row, "tool_id") if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_history_entry_by_id(cls, tool_id: str, history_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_history_entry_by_id_sync, tool_id, history_id)

    @classmethod
    def diff_history_entries(cls, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        return _diff_snapshot_dicts(before, after)

    @staticmethod
    def _delete_history_entry_sync(tool_id: str, history_id: str) -> bool:
        if not tool_id or not history_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "tool_history"):
                return False
            cur = conn.execute(
                "DELETE FROM tool_history WHERE tool_id = ? AND id = ?",
                (tool_id, history_id),
            )
            conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    @classmethod
    async def delete_history_entry(cls, tool_id: str, history_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_history_entry_sync, tool_id, history_id)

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
                "valves": _encode_valves_for_db(valves) if valves else None,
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
            cur_valves = decrypt_valves(existing["valves"]) if "valves" in cols else {}
            if not isinstance(cur_valves, dict):
                cur_valves = {}
            updates: dict[str, Any] = {}
            for k, v in patch.items():
                if k == "id" or k not in cols:
                    continue
                if k == "valves":
                    updates[k] = _encode_valves_for_db(v)
                elif isinstance(v, (dict, list)):
                    updates[k] = _json_dumps(v)
                elif k == "is_active":
                    updates[k] = 1 if v else 0
                else:
                    updates[k] = v
            if module is not None and "valves" in cols and "valves" not in updates:
                merged_valves = _extract_valves_dict(module, cur_valves)
                if merged_valves:
                    updates["valves"] = _encode_valves_for_db(merged_valves)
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
        raw_valves = row["valves"] if "valves" in keys else None
        rec.valves = decrypt_valves(raw_valves) if raw_valves is not None else None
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
    def _get_function_by_id_sync(func_id: str, include_valves: bool = True) -> Optional[HostRecord]:
        if not func_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return None
                row = conn.execute("SELECT * FROM function WHERE id = ? LIMIT 1", (func_id,)).fetchone()
                return _row_to_function(row, include_valves=include_valves) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_function_by_id(cls, func_id: str, include_valves: bool = True) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_function_by_id_sync, func_id, include_valves)

    @staticmethod
    def _get_functions_by_ids_sync(func_ids: list[str], include_valves: bool = True) -> list[HostRecord]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (func_ids or []) if fid))
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return []
                by_id: dict[str, HostRecord] = {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(f"SELECT * FROM function WHERE id IN ({ph})", chunk).fetchall()
                    for r in rows:
                        rec = _row_to_function(r, include_valves=include_valves)
                        by_id[str(rec.id)] = rec
                return [by_id[fid] for fid in clean_ids if fid in by_id]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_functions_by_ids(cls, func_ids: list[str], include_valves: bool = True) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_functions_by_ids_sync, func_ids, include_valves)

    @staticmethod
    def _get_function_list_sync() -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return []
                cols = _table_columns(conn, "function")
                has_user = _table_exists(conn, "user")
                f_cols = [c for c in cols if c != "content"]
                sel_sql = ", ".join(f'f."{c}"' for c in f_cols) if f_cols else "f.id"
                if has_user:
                    rows = conn.execute(
                        f'SELECT {sel_sql}, u.id AS _u_id, u.name AS _u_name, '
                        f'u.email AS _u_email, u.role AS _u_role '
                        f'FROM function f LEFT JOIN "user" u ON u.id = f.user_id '
                        f'ORDER BY f.updated_at DESC'
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT {sel_sql} FROM function f ORDER BY f.updated_at DESC"
                    ).fetchall()
                out: list[HostRecord] = []
                for r in rows:
                    rec = _row_to_function(r, include_valves=False)
                    if has_user and r["_u_id"] is not None:
                        rec.user = {
                            "id": str(r["_u_id"]),
                            "name": r["_u_name"],
                            "email": r["_u_email"],
                            "role": r["_u_role"],
                        }
                    else:
                        rec.user = None
                    out.append(rec)
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_function_list(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_function_list_sync)

    @staticmethod
    def _get_functions_by_type_sync(func_type: str, active_only: bool = False) -> list[HostRecord]:
        if not func_type:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return []
                clauses = ["type = ?"]
                params: list[Any] = [str(func_type)]
                if active_only:
                    clauses.append("is_active = 1")
                rows = conn.execute(
                    f"SELECT * FROM function WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC",
                    params,
                ).fetchall()
                return [_row_to_function(r, include_valves=False) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_functions_by_type(cls, func_type: str, active_only: bool = False) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_functions_by_type_sync, func_type, active_only)

    @staticmethod
    def _get_global_functions_by_type_sync(func_type: str) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM function WHERE type = ? AND is_active = 1 AND is_global = 1 "
                    "ORDER BY updated_at DESC",
                    (str(func_type),),
                ).fetchall()
                return [_row_to_function(r, include_valves=False) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_global_filter_functions(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_global_functions_by_type_sync, "filter")

    @classmethod
    async def get_global_action_functions(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_global_functions_by_type_sync, "action")

    @staticmethod
    def _get_active_function_ids_by_type_sync(func_type: str) -> list[tuple[str, bool]]:
        if not func_type:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return []
                rows = conn.execute(
                    "SELECT id, is_global FROM function WHERE type = ? AND is_active = 1 ORDER BY id ASC",
                    (str(func_type),),
                ).fetchall()
                return [(str(r["id"]), _to_bool(r["is_global"], False)) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_active_function_ids_by_type(cls, func_type: str) -> list[tuple[str, bool]]:
        return await asyncio.to_thread(cls._get_active_function_ids_by_type_sync, func_type)

    @classmethod
    async def get_active_filter_ids(cls) -> list[tuple[str, bool]]:
        return await cls.get_active_function_ids_by_type("filter")

    @staticmethod
    def _get_function_valves_by_id_sync(func_id: str) -> Optional[dict[str, Any]]:
        if not func_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return None
                row = conn.execute("SELECT valves FROM function WHERE id = ? LIMIT 1", (func_id,)).fetchone()
                if row is None:
                    return None
                return decrypt_valves(row["valves"])
        except FileNotFoundError:
            return None

    @classmethod
    async def get_function_valves_by_id(cls, func_id: str) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._get_function_valves_by_id_sync, func_id)

    @staticmethod
    def _get_function_valves_by_ids_sync(func_ids: list[str]) -> dict[str, dict[str, Any]]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (func_ids or []) if fid))
        if not clean_ids:
            return {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "function"):
                    return {}
                out: dict[str, dict[str, Any]] = {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT id, valves FROM function WHERE id IN ({ph})",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        out[str(r["id"])] = decrypt_valves(r["valves"])
                return out
        except FileNotFoundError:
            return {}

    @classmethod
    async def get_function_valves_by_ids(cls, func_ids: list[str]) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(cls._get_function_valves_by_ids_sync, func_ids)

    @staticmethod
    def _update_function_valves_by_id_sync(func_id: str, valves: dict[str, Any]) -> Optional[dict[str, Any]]:
        if not func_id:
            return None
        clean_valves = dict(valves or {}) if isinstance(valves, dict) else {}
        encoded = _encode_valves_for_db(clean_valves)
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "function")
            if not cols or "valves" not in cols:
                return None
            if "updated_at" in cols:
                cur = conn.execute(
                    "UPDATE function SET valves = ?, updated_at = ? WHERE id = ?",
                    (encoded, int(time.time()), func_id),
                )
            else:
                cur = conn.execute("UPDATE function SET valves = ? WHERE id = ?", (encoded, func_id))
            conn.commit()
            return clean_valves if cur.rowcount > 0 else None

    @classmethod
    async def update_function_valves_by_id(cls, func_id: str, valves: dict[str, Any]) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._update_function_valves_by_id_sync, func_id, valves)

    @classmethod
    async def get_user_valves_by_id_and_user_id(cls, func_id: str, user_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(_get_user_valves_sync, "functions", func_id, user_id)

    @classmethod
    async def update_user_valves_by_id_and_user_id(
        cls,
        func_id: str,
        user_id: str,
        valves: dict[str, Any],
    ) -> dict[str, Any]:
        return await asyncio.to_thread(_update_user_valves_sync, "functions", func_id, user_id, valves)

    @staticmethod
    def _update_function_metadata_by_id_sync(func_id: str, metadata: dict[str, Any]) -> Optional[HostRecord]:
        if not func_id:
            return None
        patch_meta = dict(metadata or {}) if isinstance(metadata, dict) else {}
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "function")
            if not cols or "meta" not in cols:
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute("SELECT meta FROM function WHERE id = ? LIMIT 1", (func_id,)).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                cur_meta = _json_loads(existing["meta"], {})
                if not isinstance(cur_meta, dict):
                    cur_meta = {}
                cur_meta.update(patch_meta)
                if "updated_at" in cols:
                    conn.execute(
                        "UPDATE function SET meta = ?, updated_at = ? WHERE id = ?",
                        (_json_dumps(cur_meta), int(time.time()), func_id),
                    )
                else:
                    conn.execute(
                        "UPDATE function SET meta = ? WHERE id = ?",
                        (_json_dumps(cur_meta), func_id),
                    )
                row = conn.execute("SELECT * FROM function WHERE id = ? LIMIT 1", (func_id,)).fetchone()
                conn.commit()
                return _row_to_function(row, include_valves=False) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_function_metadata_by_id(cls, func_id: str, metadata: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_function_metadata_by_id_sync, func_id, metadata)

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
                "valves": _encode_valves_for_db(valves) if valves else None,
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
            cur_valves = decrypt_valves(existing["valves"]) if "valves" in cols else {}
            if not isinstance(cur_valves, dict):
                cur_valves = {}
            updates: dict[str, Any] = {}
            for k, v in patch.items():
                if k == "id" or k not in cols:
                    continue
                if k == "valves":
                    updates[k] = _encode_valves_for_db(v)
                elif isinstance(v, (dict, list)):
                    updates[k] = _json_dumps(v)
                elif k in ("is_active", "is_global"):
                    updates[k] = 1 if v else 0
                else:
                    updates[k] = v
            if module is not None and "valves" in cols and "valves" not in updates:
                merged_valves = _extract_valves_dict(module, cur_valves)
                if merged_valves:
                    updates["valves"] = _encode_valves_for_db(merged_valves)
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

    @staticmethod
    def _get_model_by_id_sync(model_id: str) -> Optional[HostRecord]:
        if not model_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "model"):
                    return None
                row = conn.execute("SELECT * FROM model WHERE id = ? LIMIT 1", (model_id,)).fetchone()
                return _row_to_model(conn, row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_model_by_id(cls, model_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_model_by_id_sync, model_id)

    @staticmethod
    def _get_models_by_ids_sync(model_ids: list[str]) -> list[HostRecord]:
        clean_ids = list(dict.fromkeys(str(mid) for mid in (model_ids or []) if mid))
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "model"):
                    return []
                by_id: dict[str, HostRecord] = {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(f"SELECT * FROM model WHERE id IN ({ph})", chunk).fetchall()
                    for r in rows:
                        rec = _row_to_model(conn, r)
                        by_id[str(rec.id)] = rec
                return [by_id[mid] for mid in clean_ids if mid in by_id]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_models_by_ids(cls, model_ids: list[str]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_models_by_ids_sync, model_ids)

    @staticmethod
    def _get_models_sync(user_id: Optional[str] = None, permission: str = "read") -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "model"):
                    return []
                rows = conn.execute("SELECT * FROM model ORDER BY id ASC").fetchall()
                if not user_id:
                    return [_row_to_model(conn, r) for r in rows]
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                out: list[HostRecord] = []
                for r in rows:
                    mid = str(r["id"])
                    if str(r["user_id"]) == user_id or HostAccessGrants._has_access_conn(
                        conn, user_id, "model", mid, permission, gids
                    ):
                        out.append(_row_to_model(conn, r))
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_models(cls, user_id: Optional[str] = None, permission: str = "read") -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_models_sync, user_id, permission)

    @classmethod
    async def get_all_models(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_models_sync, None, "read")

    @staticmethod
    def _get_base_models_sync() -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "model"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM model WHERE base_model_id IS NULL ORDER BY id ASC"
                ).fetchall()
                return [_row_to_model(conn, r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_base_models(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_base_models_sync)

    @staticmethod
    def _insert_new_model_sync(
        form_data: dict[str, Any],
        user_id: str,
        commit_message: Optional[str] = None,
    ) -> Optional[HostRecord]:
        raw = form_data.model_dump() if hasattr(form_data, "model_dump") else dict(form_data or {})
        mid = str(raw["id"])
        name = str(raw.get("name") or mid)
        base_mid = raw.get("base_model_id")
        params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
        is_active = 1 if raw.get("is_active", True) else 0
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "model")
            if not cols:
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                values: dict[str, Any] = {
                    "id": mid,
                    "user_id": user_id,
                    "base_model_id": base_mid,
                    "name": name,
                    "params": _json_dumps(params),
                    "meta": _json_dumps(meta),
                    "is_active": is_active,
                    "created_at": now,
                    "updated_at": now,
                }
                filtered = {k: v for k, v in values.items() if k in cols}
                col_sql = ", ".join(f'"{k}"' for k in filtered)
                ph = ", ".join("?" for _ in filtered)
                conn.execute(
                    f"INSERT INTO model ({col_sql}) VALUES ({ph})",
                    tuple(filtered.values()),
                )
                if raw.get("access_grants") is not None:
                    HostAccessGrants._replace_access_grants_conn(conn, "model", mid, raw.get("access_grants"))
                if "version_id" in cols and _table_exists(conn, "model_history"):
                    hid = _write_history_snapshot_conn(
                        conn,
                        "model_history",
                        "model_id",
                        mid,
                        None,
                        {
                            "name": name,
                            "base_model_id": base_mid,
                            "params": params,
                            "meta": meta,
                            "is_active": bool(is_active),
                        },
                        user_id,
                        commit_message if commit_message is not None else raw.get("commit_message"),
                        now,
                    )
                    if hid:
                        conn.execute("UPDATE model SET version_id = ? WHERE id = ?", (hid, mid))
                row = conn.execute("SELECT * FROM model WHERE id = ? LIMIT 1", (mid,)).fetchone()
                conn.commit()
                return _row_to_model(conn, row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def insert_new_model(
        cls,
        form_data: dict[str, Any],
        user_id: str,
        commit_message: Optional[str] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_model_sync, form_data, user_id, commit_message)

    @staticmethod
    def _update_model_by_id_sync(
        model_id: str,
        updated: dict[str, Any],
        user_id: Optional[str] = None,
        commit_message: Optional[str] = None,
    ) -> Optional[HostRecord]:
        if not model_id:
            return None
        patch = updated.model_dump() if hasattr(updated, "model_dump") else dict(updated or {})
        has_access_grants = "access_grants" in patch
        access_grants = patch.pop("access_grants", None)
        eff_commit_msg = commit_message if commit_message is not None else patch.pop("commit_message", None)
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "model")
            if not cols:
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute("SELECT * FROM model WHERE id = ? LIMIT 1", (model_id,)).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                updates: dict[str, Any] = {}
                for k, v in patch.items():
                    if k == "id" or k not in cols:
                        continue
                    if isinstance(v, (dict, list)):
                        updates[k] = _json_dumps(v)
                    elif k == "is_active":
                        updates[k] = 1 if bool(v) else 0
                    else:
                        updates[k] = v
                if "updated_at" in cols:
                    updates["updated_at"] = now
                if updates:
                    set_sql = ", ".join(f'"{k}" = ?' for k in updates)
                    conn.execute(f"UPDATE model SET {set_sql} WHERE id = ?", [*updates.values(), model_id])
                if has_access_grants:
                    HostAccessGrants._replace_access_grants_conn(conn, "model", model_id, access_grants)
                if "version_id" in cols and _table_exists(conn, "model_history"):
                    snap_name = patch.get("name", existing["name"] if "name" in cols else "")
                    snap_base = patch.get("base_model_id", existing["base_model_id"] if "base_model_id" in cols else None)
                    snap_params = patch.get("params", _json_loads(existing["params"], {}) if "params" in cols else {})
                    snap_meta = patch.get("meta", _json_loads(existing["meta"], {}) if "meta" in cols else {})
                    snap_active = (
                        bool(patch["is_active"])
                        if "is_active" in patch
                        else _to_bool(existing["is_active"], True)
                    )
                    parent_vid = existing["version_id"] if "version_id" in cols else None
                    hid = _write_history_snapshot_conn(
                        conn,
                        "model_history",
                        "model_id",
                        model_id,
                        parent_vid,
                        {
                            "name": snap_name,
                            "base_model_id": snap_base,
                            "params": snap_params,
                            "meta": snap_meta,
                            "is_active": snap_active,
                        },
                        user_id or (existing["user_id"] if "user_id" in cols else ""),
                        eff_commit_msg,
                        now,
                    )
                    if hid:
                        conn.execute("UPDATE model SET version_id = ? WHERE id = ?", (hid, model_id))
                row = conn.execute("SELECT * FROM model WHERE id = ? LIMIT 1", (model_id,)).fetchone()
                conn.commit()
                return _row_to_model(conn, row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_model_by_id(
        cls,
        model_id: str,
        updated: dict[str, Any],
        user_id: Optional[str] = None,
        commit_message: Optional[str] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_model_by_id_sync, model_id, updated, user_id, commit_message)

    @staticmethod
    def _toggle_model_by_id_sync(model_id: str) -> Optional[HostRecord]:
        if not model_id:
            return None
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "model")
            if not cols:
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute("SELECT * FROM model WHERE id = ? LIMIT 1", (model_id,)).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                new_active = 0 if _to_bool(existing["is_active"], True) else 1
                if "updated_at" in cols:
                    conn.execute(
                        "UPDATE model SET is_active = ?, updated_at = ? WHERE id = ?",
                        (new_active, int(time.time()), model_id),
                    )
                else:
                    conn.execute("UPDATE model SET is_active = ? WHERE id = ?", (new_active, model_id))
                row = conn.execute("SELECT * FROM model WHERE id = ? LIMIT 1", (model_id,)).fetchone()
                conn.commit()
                return _row_to_model(conn, row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def toggle_model_by_id(cls, model_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._toggle_model_by_id_sync, model_id)

    @staticmethod
    def _delete_model_by_id_sync(model_id: str) -> bool:
        if not model_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "model"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                if _table_exists(conn, "model_history"):
                    conn.execute("DELETE FROM model_history WHERE model_id = ?", (model_id,))
                if _table_exists(conn, "access_grant"):
                    conn.execute(
                        "DELETE FROM access_grant WHERE resource_type = 'model' AND resource_id = ?",
                        (model_id,),
                    )
                cur = conn.execute("DELETE FROM model WHERE id = ?", (model_id,))
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_model_by_id(cls, model_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_model_by_id_sync, model_id)

    @staticmethod
    def _get_history_by_model_id_sync(model_id: str, page: int = 1, page_size: int = 30) -> list[HostRecord]:
        if not model_id:
            return []
        eff_size = max(1, int(page_size or 30))
        offset = (max(1, int(page or 1)) - 1) * eff_size
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "model_history"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM model_history WHERE model_id = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                    (model_id, eff_size, offset),
                ).fetchall()
                return [_row_to_history_entry(r, "model_id") for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_history_by_model_id(
        cls,
        model_id: str,
        page: int = 1,
        page_size: int = 30,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_history_by_model_id_sync, model_id, page, page_size)

    @staticmethod
    def _get_history_entry_by_id_sync(model_id: str, history_id: str) -> Optional[HostRecord]:
        if not model_id or not history_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "model_history"):
                    return None
                row = conn.execute(
                    "SELECT * FROM model_history WHERE model_id = ? AND id = ? LIMIT 1",
                    (model_id, history_id),
                ).fetchone()
                return _row_to_history_entry(row, "model_id") if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_history_entry_by_id(cls, model_id: str, history_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_history_entry_by_id_sync, model_id, history_id)

    @classmethod
    def diff_history_entries(cls, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        return _diff_snapshot_dicts(before, after)

    @staticmethod
    def _delete_history_entry_sync(model_id: str, history_id: str) -> bool:
        if not model_id or not history_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "model_history"):
                return False
            cur = conn.execute(
                "DELETE FROM model_history WHERE model_id = ? AND id = ?",
                (model_id, history_id),
            )
            conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    @classmethod
    async def delete_history_entry(cls, model_id: str, history_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_history_entry_sync, model_id, history_id)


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

    @staticmethod
    def _normalize_folder_name(name: str) -> str:
        return re.sub(r"[\s_]+", " ", str(name or "")).strip().lower()

    @staticmethod
    def _collect_subtree_ids_conn(conn: sqlite3.Connection, root_id: str, user_id: str) -> list[str]:
        seen_ids: list[str] = []
        seen_set: set[str] = set()
        queue: list[str] = [root_id]
        while queue:
            current = queue.pop(0)
            if current in seen_set:
                continue
            seen_set.add(current)
            seen_ids.append(current)
            children = conn.execute(
                "SELECT id FROM folder WHERE parent_id = ? AND user_id = ?",
                (current, user_id),
            ).fetchall()
            for ch in children:
                cid = str(ch["id"])
                if cid not in seen_set:
                    queue.append(cid)
        return seen_ids

    @staticmethod
    def _get_folder_by_id_sync(folder_id: str) -> Optional[HostRecord]:
        if not folder_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return None
                row = conn.execute("SELECT * FROM folder WHERE id = ? LIMIT 1", (folder_id,)).fetchone()
                return _row_to_folder(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_folder_by_id(cls, folder_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_folder_by_id_sync, folder_id)

    @staticmethod
    def _get_folders_by_ids_sync(ids: list[str]) -> list[HostRecord]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (ids or []) if fid))
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return []
                out: list[HostRecord] = []
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(f"SELECT * FROM folder WHERE id IN ({ph})", chunk).fetchall()
                    out.extend(_row_to_folder(r) for r in rows)
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_folders_by_ids(cls, ids: list[str]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_folders_by_ids_sync, ids)

    @staticmethod
    def _get_shared_folder_ids_for_user_sync(user_id: str) -> dict[str, str]:
        if not user_id:
            return {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "access_grant"):
                    return {}
                rows = conn.execute(
                    "SELECT resource_id, permission FROM access_grant "
                    "WHERE resource_type = 'folder' AND principal_type = 'user' "
                    "AND principal_id IN (?, '*') AND permission IN ('read', 'write')",
                    (user_id,),
                ).fetchall()
                perms: dict[str, str] = {}
                for r in rows:
                    rid = str(r["resource_id"])
                    perm = str(r["permission"])
                    if perm == "write" or rid not in perms:
                        perms[rid] = perm
                return perms
        except FileNotFoundError:
            return {}

    @classmethod
    async def get_shared_folder_ids_for_user(cls, user_id: str) -> dict[str, str]:
        return await asyncio.to_thread(cls._get_shared_folder_ids_for_user_sync, user_id)

    @staticmethod
    def _get_folders_by_parent_id_and_user_id_sync(
        parent_id: Optional[str],
        user_id: str,
    ) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return []
                if parent_id is None:
                    rows = conn.execute(
                        "SELECT * FROM folder WHERE parent_id IS NULL AND user_id = ? ORDER BY name ASC",
                        (user_id,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM folder WHERE parent_id = ? AND user_id = ? ORDER BY name ASC",
                        (parent_id, user_id),
                    ).fetchall()
                return [_row_to_folder(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_folders_by_parent_id_and_user_id(
        cls,
        parent_id: Optional[str],
        user_id: str,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_folders_by_parent_id_and_user_id_sync, parent_id, user_id)

    @staticmethod
    def _get_children_folders_by_id_and_user_id_sync(
        folder_id: str,
        user_id: str,
    ) -> Optional[list[HostRecord]]:
        if not folder_id or not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return None
                root = conn.execute(
                    "SELECT id FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                if root is None:
                    return None
                subtree_ids = HostFolders._collect_subtree_ids_conn(conn, folder_id, user_id)
                child_ids = [fid for fid in subtree_ids if fid != folder_id]
                if not child_ids:
                    return []
                out: list[HostRecord] = []
                for start in range(0, len(child_ids), 500):
                    chunk = child_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(f"SELECT * FROM folder WHERE id IN ({ph})", chunk).fetchall()
                    out.extend(_row_to_folder(r) for r in rows)
                return out
        except FileNotFoundError:
            return None

    @classmethod
    async def get_children_folders_by_id_and_user_id(
        cls,
        folder_id: str,
        user_id: str,
    ) -> Optional[list[HostRecord]]:
        return await asyncio.to_thread(cls._get_children_folders_by_id_and_user_id_sync, folder_id, user_id)

    @staticmethod
    def _get_folder_ids_by_id_and_user_id_in_subtree_sync(folder_id: str, user_id: str) -> list[str]:
        if not folder_id or not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return []
                root = conn.execute(
                    "SELECT id FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                if root is None:
                    return []
                return HostFolders._collect_subtree_ids_conn(conn, folder_id, user_id)
        except FileNotFoundError:
            return []

    @classmethod
    async def get_folder_ids_by_id_and_user_id_in_subtree(cls, folder_id: str, user_id: str) -> list[str]:
        return await asyncio.to_thread(cls._get_folder_ids_by_id_and_user_id_in_subtree_sync, folder_id, user_id)

    @staticmethod
    def _get_folder_by_parent_id_and_user_id_and_name_sync(
        parent_id: Optional[str],
        user_id: str,
        name: str,
    ) -> Optional[HostRecord]:
        if not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return None
                if parent_id is None:
                    row = conn.execute(
                        "SELECT * FROM folder WHERE parent_id IS NULL AND user_id = ? "
                        "AND LOWER(name) = LOWER(?) LIMIT 1",
                        (user_id, str(name or "")),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT * FROM folder WHERE parent_id = ? AND user_id = ? "
                        "AND LOWER(name) = LOWER(?) LIMIT 1",
                        (parent_id, user_id, str(name or "")),
                    ).fetchone()
                return _row_to_folder(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_folder_by_parent_id_and_user_id_and_name(
        cls,
        parent_id: Optional[str],
        user_id: str,
        name: str,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._get_folder_by_parent_id_and_user_id_and_name_sync,
            parent_id,
            user_id,
            name,
        )

    @staticmethod
    def _has_sibling_duplicate_conn(
        conn: sqlite3.Connection,
        *,
        user_id: str,
        parent_id: Optional[str],
        name: str,
        exclude_id: str,
    ) -> bool:
        if parent_id is None:
            row = conn.execute(
                "SELECT 1 FROM folder WHERE parent_id IS NULL AND user_id = ? "
                "AND LOWER(name) = LOWER(?) AND id != ? LIMIT 1",
                (user_id, name, exclude_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM folder WHERE parent_id = ? AND user_id = ? "
                "AND LOWER(name) = LOWER(?) AND id != ? LIMIT 1",
                (parent_id, user_id, name, exclude_id),
            ).fetchone()
        return row is not None

    @staticmethod
    def _update_folder_parent_id_by_id_and_user_id_sync(
        folder_id: str,
        user_id: str,
        parent_id: Optional[str],
    ) -> Optional[HostRecord]:
        if not folder_id or not user_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "folder"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                if parent_id is not None:
                    if parent_id == folder_id:
                        raise ValueError("Folder cycle detected")
                    subtree_ids = HostFolders._collect_subtree_ids_conn(conn, folder_id, user_id)
                    if parent_id in subtree_ids:
                        raise ValueError("Folder cycle detected")
                if HostFolders._has_sibling_duplicate_conn(
                    conn,
                    user_id=user_id,
                    parent_id=parent_id,
                    name=str(existing["name"] or ""),
                    exclude_id=folder_id,
                ):
                    raise ValueError("Folder name already exists")
                conn.execute(
                    "UPDATE folder SET parent_id = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (parent_id, now, folder_id, user_id),
                )
                row = conn.execute(
                    "SELECT * FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                conn.commit()
                return _row_to_folder(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_folder_parent_id_by_id_and_user_id(
        cls,
        folder_id: str,
        user_id: str,
        parent_id: Optional[str],
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._update_folder_parent_id_by_id_and_user_id_sync,
            folder_id,
            user_id,
            parent_id,
        )

    @staticmethod
    def _update_folder_by_id_and_user_id_sync(
        folder_id: str,
        user_id: str,
        updated: dict[str, Any],
    ) -> Optional[HostRecord]:
        if not folder_id or not user_id:
            return None
        payload = updated.model_dump() if hasattr(updated, "model_dump") else dict(updated or {})
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "folder")
            if not cols:
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                target_name = str(payload["name"]) if "name" in payload and payload["name"] is not None else str(existing["name"] or "")
                target_parent = payload["parent_id"] if "parent_id" in payload else existing["parent_id"]
                if target_parent is not None and target_parent != existing["parent_id"]:
                    if target_parent == folder_id or target_parent in HostFolders._collect_subtree_ids_conn(conn, folder_id, user_id):
                        raise ValueError("Folder cycle detected")
                if ("name" in payload or "parent_id" in payload) and HostFolders._has_sibling_duplicate_conn(
                    conn,
                    user_id=user_id,
                    parent_id=target_parent,
                    name=target_name,
                    exclude_id=folder_id,
                ):
                    raise ValueError("Folder name already exists")
                updates: dict[str, Any] = {"updated_at": now}
                if "name" in payload and payload["name"] is not None:
                    updates["name"] = target_name
                if "parent_id" in payload:
                    updates["parent_id"] = target_parent
                if "items" in payload:
                    updates["items"] = _json_dumps(payload["items"]) if payload["items"] is not None else None
                if "is_expanded" in payload:
                    updates["is_expanded"] = 1 if bool(payload["is_expanded"]) else 0
                for json_col in ("data", "meta"):
                    if json_col in payload and json_col in cols:
                        incoming_v = payload[json_col]
                        if isinstance(incoming_v, dict):
                            base_v = _json_loads(existing[json_col], {})
                            if not isinstance(base_v, dict):
                                base_v = {}
                            base_v.update(incoming_v)
                            updates[json_col] = _json_dumps(base_v)
                        else:
                            updates[json_col] = _json_dumps(incoming_v) if incoming_v is not None else None
                filtered = {k: v for k, v in updates.items() if k in cols}
                set_sql = ", ".join(f'"{k}" = ?' for k in filtered)
                conn.execute(
                    f"UPDATE folder SET {set_sql} WHERE id = ? AND user_id = ?",
                    [*filtered.values(), folder_id, user_id],
                )
                row = conn.execute(
                    "SELECT * FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                conn.commit()
                return _row_to_folder(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_folder_by_id_and_user_id(
        cls,
        folder_id: str,
        user_id: str,
        updated: dict[str, Any],
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_folder_by_id_and_user_id_sync, folder_id, user_id, updated)

    @staticmethod
    def _update_folder_is_expanded_by_id_and_user_id_sync(
        folder_id: str,
        user_id: str,
        is_expanded: bool,
    ) -> Optional[HostRecord]:
        if not folder_id or not user_id:
            return None
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "folder"):
                return None
            cur = conn.execute(
                "UPDATE folder SET is_expanded = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (1 if bool(is_expanded) else 0, int(time.time()), folder_id, user_id),
            )
            conn.commit()
            if not cur.rowcount:
                return None
            row = conn.execute(
                "SELECT * FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                (folder_id, user_id),
            ).fetchone()
            return _row_to_folder(row) if row is not None else None

    @classmethod
    async def update_folder_is_expanded_by_id_and_user_id(
        cls,
        folder_id: str,
        user_id: str,
        is_expanded: bool,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._update_folder_is_expanded_by_id_and_user_id_sync,
            folder_id,
            user_id,
            is_expanded,
        )

    @staticmethod
    def _delete_folder_by_id_and_user_id_sync(folder_id: str, user_id: str) -> list[str]:
        if not folder_id or not user_id:
            return []
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "folder"):
                return []
            conn.execute("BEGIN IMMEDIATE")
            try:
                root = conn.execute(
                    "SELECT id FROM folder WHERE id = ? AND user_id = ? LIMIT 1",
                    (folder_id, user_id),
                ).fetchone()
                if root is None:
                    conn.rollback()
                    return []
                subtree_ids = HostFolders._collect_subtree_ids_conn(conn, folder_id, user_id)
                for start in range(0, len(subtree_ids), 500):
                    chunk = subtree_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    if _table_exists(conn, "chat"):
                        conn.execute(f"UPDATE chat SET folder_id = NULL WHERE folder_id IN ({ph})", chunk)
                    if _table_exists(conn, "automation"):
                        conn.execute(f"UPDATE automation SET folder_id = NULL WHERE folder_id IN ({ph})", chunk)
                    if _table_exists(conn, "access_grant"):
                        conn.execute(
                            f"DELETE FROM access_grant WHERE resource_type = 'folder' AND resource_id IN ({ph})",
                            chunk,
                        )
                    conn.execute(
                        f"DELETE FROM folder WHERE id IN ({ph}) AND user_id = ?",
                        [*chunk, user_id],
                    )
                conn.commit()
                return subtree_ids
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_folder_by_id_and_user_id(cls, folder_id: str, user_id: str) -> list[str]:
        return await asyncio.to_thread(cls._delete_folder_by_id_and_user_id_sync, folder_id, user_id)

    @staticmethod
    def _search_folders_by_names_sync(user_id: str, queries: list[str]) -> list[HostRecord]:
        norm_queries = {HostFolders._normalize_folder_name(q) for q in (queries or []) if str(q or "").strip()}
        if not user_id or not norm_queries:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM folder WHERE user_id = ? ORDER BY name ASC",
                    (user_id,),
                ).fetchall()
                return [
                    _row_to_folder(r)
                    for r in rows
                    if HostFolders._normalize_folder_name(r["name"] or "") in norm_queries
                ]
        except FileNotFoundError:
            return []

    @classmethod
    async def search_folders_by_names(cls, user_id: str, queries: list[str]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._search_folders_by_names_sync, user_id, queries)

    @staticmethod
    def _search_folders_by_name_contains_sync(user_id: str, query: str) -> list[HostRecord]:
        norm_q = HostFolders._normalize_folder_name(query)
        if not user_id or not norm_q:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "folder"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM folder WHERE user_id = ? ORDER BY name ASC",
                    (user_id,),
                ).fetchall()
                return [
                    _row_to_folder(r)
                    for r in rows
                    if norm_q in HostFolders._normalize_folder_name(r["name"] or "")
                ]
        except FileNotFoundError:
            return []

    @classmethod
    async def search_folders_by_name_contains(cls, user_id: str, query: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._search_folders_by_name_contains_sync, user_id, query)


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

    @staticmethod
    def _row_to_message_record(row: sqlite3.Row) -> HostRecord:
        d = _row_to_message_dict(row)
        keys = set(row.keys())
        return HostRecord(
            id=d.get("id"),
            chat_id=row["chat_id"] if "chat_id" in keys else None,
            user_id=row["user_id"] if "user_id" in keys else None,
            role=d.get("role"),
            parent_id=row["parent_id"] if "parent_id" in keys else d.get("parentId"),
            parentId=d.get("parentId"),
            content=d.get("content"),
            output=d.get("output"),
            model_id=row["model_id"] if "model_id" in keys else d.get("model"),
            files=d.get("files"),
            sources=d.get("sources"),
            embeds=d.get("embeds"),
            meta=d.get("meta"),
            done=d.get("done"),
            status_history=d.get("statusHistory"),
            error=d.get("error"),
            usage=d.get("usage"),
            context_summary=row["context_summary"] if "context_summary" in keys else d.get("contextSummary"),
            data=_json_loads(row["data"], None) if "data" in keys else None,
            created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
            updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
        )

    @staticmethod
    def _insert_message_sync(
        chat_id: str,
        message: dict[str, Any],
        user_id: Optional[str] = None,
    ) -> Optional[HostRecord]:
        if not chat_id or not isinstance(message, dict):
            return None
        now_sec = int(time.time())
        msg = dict(message)
        clean_mid = _strip_chat_prefix(str(msg.get("id") or uuid.uuid4()), chat_id)
        composite_id = f"{chat_id}-{clean_mid}"
        ts_sec = _to_seconds(msg.get("timestamp") or msg.get("created_at"), fallback=now_sec)
        upd_sec = _to_seconds(msg.get("updated_at"), fallback=ts_sec)
        sh = msg.get("status_history") if "status_history" in msg else msg.get("statusHistory")
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "chat_message")
            if not cols:
                return None
            values: dict[str, Any] = {
                "id": composite_id,
                "chat_id": chat_id,
                "user_id": user_id if user_id is not None else msg.get("user_id"),
                "role": str(msg.get("role") or "user"),
                "parent_id": msg.get("parent_id", msg.get("parentId")),
                "content": _json_dumps(msg.get("content", "")),
                "output": _json_dumps(msg["output"]) if msg.get("output") is not None else None,
                "model_id": msg.get("model_id", msg.get("model")),
                "files": _json_dumps(msg["files"]) if msg.get("files") is not None else None,
                "sources": _json_dumps(msg["sources"]) if msg.get("sources") is not None else None,
                "embeds": _json_dumps(msg["embeds"]) if msg.get("embeds") is not None else None,
                "meta": _json_dumps(msg["meta"]) if msg.get("meta") is not None else None,
                "done": 1 if msg.get("done", True) else 0,
                "status_history": _json_dumps(sh) if sh is not None else None,
                "error": _json_dumps(msg["error"]) if msg.get("error") is not None else None,
                "usage": _json_dumps(msg["usage"]) if msg.get("usage") is not None else None,
                "context_summary": msg.get("context_summary", msg.get("contextSummary")),
                "created_at": ts_sec,
                "updated_at": upd_sec,
            }
            if "data" in cols:
                blob = dict(msg)
                blob["id"] = clean_mid
                values["data"] = _json_dumps(blob)
            filtered = {k: v for k, v in values.items() if k in cols}
            col_sql = ", ".join(f'"{k}"' for k in filtered)
            ph = ", ".join("?" for _ in filtered)
            conn.execute(
                f"INSERT OR REPLACE INTO chat_message ({col_sql}) VALUES ({ph})",
                tuple(filtered.values()),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM chat_message WHERE chat_id = ? AND id = ? LIMIT 1",
                (chat_id, composite_id),
            ).fetchone()
            return HostChatMessages._row_to_message_record(row) if row is not None else None

    @classmethod
    async def insert_message(
        cls,
        chat_id: str,
        message: dict[str, Any],
        user_id: Optional[str] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_message_sync, chat_id, message, user_id)

    @staticmethod
    def _update_message_by_id_sync(
        chat_id: str,
        message_id: str,
        patch: dict[str, Any],
    ) -> Optional[HostRecord]:
        if not chat_id or not message_id or not isinstance(patch, dict):
            return None
        clean_mid = _strip_chat_prefix(str(message_id), chat_id)
        composite_id = f"{chat_id}-{clean_mid}"
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "chat_message")
            if not cols:
                return None
            existing = conn.execute(
                "SELECT * FROM chat_message WHERE chat_id = ? AND id IN (?, ?) LIMIT 1",
                (chat_id, composite_id, clean_mid),
            ).fetchone()
            if existing is None:
                return None
            row_id = str(existing["id"])
            updates: dict[str, Any] = {"updated_at": now_sec}
            key_map = (
                ("user_id", ("user_id",), "raw"),
                ("role", ("role",), "raw"),
                ("parent_id", ("parent_id", "parentId"), "raw"),
                ("model_id", ("model_id", "model"), "raw"),
                ("content", ("content",), "json"),
                ("output", ("output",), "json_opt"),
                ("files", ("files",), "json_opt"),
                ("sources", ("sources",), "json_opt"),
                ("embeds", ("embeds",), "json_opt"),
                ("meta", ("meta",), "json_opt"),
                ("done", ("done",), "bool"),
                ("status_history", ("status_history", "statusHistory"), "json_opt"),
                ("error", ("error",), "json_opt"),
                ("usage", ("usage",), "json_opt"),
                ("context_summary", ("context_summary", "contextSummary"), "raw"),
                ("created_at", ("created_at", "timestamp"), "ts"),
            )
            for col_name, src_keys, kind in key_map:
                if col_name not in cols:
                    continue
                hit = next((k for k in src_keys if k in patch), None)
                if hit is None:
                    continue
                val = patch[hit]
                if kind == "raw":
                    updates[col_name] = val
                elif kind == "json":
                    updates[col_name] = _json_dumps(val)
                elif kind == "json_opt":
                    updates[col_name] = _json_dumps(val) if val is not None else None
                elif kind == "bool":
                    updates[col_name] = 1 if bool(val) else 0
                elif kind == "ts":
                    updates[col_name] = _to_seconds(val, now_sec)
            if "data" in cols:
                cur_data = _json_loads(existing["data"], {})
                if not isinstance(cur_data, dict):
                    cur_data = {}
                cur_data.update(patch)
                cur_data["id"] = clean_mid
                updates["data"] = _json_dumps(cur_data)
            filtered = {k: v for k, v in updates.items() if k in cols}
            set_sql = ", ".join(f'"{k}" = ?' for k in filtered)
            conn.execute(
                f"UPDATE chat_message SET {set_sql} WHERE id = ?",
                [*filtered.values(), row_id],
            )
            conn.commit()
            row = conn.execute("SELECT * FROM chat_message WHERE id = ? LIMIT 1", (row_id,)).fetchone()
            return HostChatMessages._row_to_message_record(row) if row is not None else None

    @classmethod
    async def update_message_by_id(
        cls,
        chat_id: str,
        message_id: str,
        patch: dict[str, Any],
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_message_by_id_sync, chat_id, message_id, patch)

    @staticmethod
    def _get_messages_by_chat_id_sync(chat_id: str) -> list[HostRecord]:
        if not chat_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_message"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM chat_message WHERE chat_id = ? "
                    "ORDER BY COALESCE(created_at, 0) ASC, rowid ASC",
                    (chat_id,),
                ).fetchall()
                return [HostChatMessages._row_to_message_record(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_messages_by_chat_id(cls, chat_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_messages_by_chat_id_sync, chat_id)

    @staticmethod
    def _delete_messages_by_chat_id_sync(chat_id: str) -> int:
        if not chat_id:
            return 0
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat_message"):
                return 0
            cur = conn.execute("DELETE FROM chat_message WHERE chat_id = ?", (chat_id,))
            conn.commit()
            return int(cur.rowcount or 0)

    @classmethod
    async def delete_messages_by_chat_id(cls, chat_id: str) -> int:
        return await asyncio.to_thread(cls._delete_messages_by_chat_id_sync, chat_id)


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


def restore_lazy_message_fields(
    stored_msg: Optional[dict[str, Any]],
    incoming_msg: dict[str, Any],
) -> dict[str, Any]:
    """Restaure les champs omis/tronqués d'un message marqué _echoLazyDetails depuis la base."""
    if not isinstance(incoming_msg, dict):
        return {}
    out = copy.deepcopy(incoming_msg)
    is_lazy = bool(out.pop("_echoLazyDetails", False))
    if not is_lazy or not isinstance(stored_msg, dict):
        return out
    in_content = out.get("content")
    content_missing = (
        "content" not in out
        or in_content is None
        or (isinstance(in_content, str) and (not in_content.strip() or "<!-- echo-lazy -->" in in_content))
    )
    if content_missing and "content" in stored_msg:
        out["content"] = copy.deepcopy(stored_msg["content"])
    for field in ("output", "files", "sources", "embeds"):
        if (field not in out or out.get(field) is None) and stored_msg.get(field) is not None:
            out[field] = copy.deepcopy(stored_msg[field])
    sh_missing = (
        ("status_history" not in out or out.get("status_history") is None)
        and ("statusHistory" not in out or out.get("statusHistory") is None)
    )
    if sh_missing:
        if stored_msg.get("statusHistory") is not None:
            out["statusHistory"] = copy.deepcopy(stored_msg["statusHistory"])
        elif stored_msg.get("status_history") is not None:
            out["status_history"] = copy.deepcopy(stored_msg["status_history"])
    return out


def _assemble_chat_with_history(conn: sqlite3.Connection, row: sqlite3.Row) -> HostRecord:
    raw_chat = _extract_row_chat_dict(row)
    chat_id = str(row["id"])
    keys = set(row.keys())
    stored_current_id = row["current_message_id"] if "current_message_id" in keys else None

    embedded_history = raw_chat.get("history")
    legacy_msgs: dict[str, dict[str, Any]] = {}
    legacy_current_id: Optional[str] = None
    if isinstance(embedded_history, dict):
        if isinstance(embedded_history.get("messages"), dict):
            legacy_msgs = copy.deepcopy(embedded_history["messages"])
        legacy_current_id = embedded_history.get("currentId")

    table_msgs = _build_messages_map_from_conn(conn, chat_id)
    if table_msgs is None and not legacy_msgs:
        messages_map: dict[str, dict[str, Any]] = {}
        current_id: Optional[str] = None
    else:
        # Fusion lecture seule : chat_message prioritaire sur legacy JSON EBKP1 pré-migration 006
        messages_map = dict(legacy_msgs)
        if table_msgs:
            messages_map.update(table_msgs)
        current_id = stored_current_id if stored_current_id in messages_map else None
        if current_id is None and legacy_current_id in messages_map:
            current_id = legacy_current_id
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
    def get_chat_metadata_by_id_sync(cls, chat_id: str) -> Optional[HostRecord]:
        """Façade synchrone publique exposée aux modules Étage 2 (sans accès privé inter-module)."""
        return cls._get_chat_metadata_by_id_sync(chat_id)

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

    @staticmethod
    def _escape_like_term(term: str) -> str:
        return str(term).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _parse_workspace_query(query: str) -> tuple[dict[str, Any], list[str]]:
        filters: dict[str, Any] = {}
        terms: list[str] = []
        raw = str(query or "")
        pattern = re.compile(r'([a-zA-Z]+):(?:"([^"]*)"|(\S+))')
        cleaned = raw
        for match in pattern.finditer(raw):
            key = match.group(1).lower()
            val = match.group(2) if match.group(2) is not None else match.group(3)
            if key in ("tag", "folder", "pinned", "archived", "shared"):
                if key == "tag":
                    filters.setdefault("tags", []).append(val.strip().lower())
                elif key == "folder":
                    filters["folder"] = val.strip()
                elif key in ("pinned", "archived", "shared"):
                    filters[key] = val.strip().lower() in ("true", "1", "yes", "on")
                cleaned = cleaned.replace(match.group(0), " ", 1)
        terms = [t for t in cleaned.lower().split() if t][:12]
        return filters, terms

    @staticmethod
    def _extract_passage_snippet(text: str, terms: list[str], max_len: int = 180) -> str:
        compact = re.sub(r"\s+", " ", str(text or "")).strip()
        if not compact:
            return ""
        if not terms:
            return compact[:max_len] + ("..." if len(compact) > max_len else "")
        low = compact.lower()
        pos = -1
        for t in terms:
            idx = low.find(t)
            if idx != -1 and (pos == -1 or idx < pos):
                pos = idx
        if pos == -1:
            return compact[:max_len] + ("..." if len(compact) > max_len else "")
        start = max(0, pos - max_len // 3)
        end = min(len(compact), start + max_len)
        prefix = "..." if start > 0 else ""
        suffix = "..." if end < len(compact) else ""
        return f"{prefix}{compact[start:end].strip()}{suffix}"

    @staticmethod
    def _update_chat_by_id_sync(
        chat_id: str,
        chat: dict[str, Any],
        title: Optional[str] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> Optional[HostRecord]:
        if not chat_id or not isinstance(chat, dict):
            return None
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return None
            chat_cols = _table_columns(conn, "chat")
            msg_cols = _table_columns(conn, "chat_message")
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                user_id = str(row["user_id"] or "")
                stored_msgs = _build_messages_map_from_conn(conn, chat_id) or {}
                chat_copy = copy.deepcopy(chat)
                history = chat_copy.get("history")
                current_id: Optional[str] = None
                merged_msgs: dict[str, dict[str, Any]] = {}
                if isinstance(history, dict) and isinstance(history.get("messages"), dict):
                    current_id = history.get("currentId")
                    for mid, incoming in history["messages"].items():
                        if not isinstance(incoming, dict):
                            continue
                        clean_mid = _strip_chat_prefix(str(mid), chat_id)
                        restored = restore_lazy_message_fields(stored_msgs.get(clean_mid), incoming)
                        restored["id"] = clean_mid
                        merged_msgs[clean_mid] = restored
                    if msg_cols:
                        for clean_mid, m in merged_msgs.items():
                            HostChats._insert_message_row(conn, msg_cols, chat_id, user_id, clean_mid, m, now_sec)
                    chat_blob = _without_history(chat_copy)
                else:
                    chat_blob = _without_history(chat_copy)

                updates: dict[str, Any] = {
                    "chat": _json_dumps(chat_blob),
                    "updated_at": now_sec,
                }
                if title is not None:
                    updates["title"] = title
                elif isinstance(chat_copy.get("title"), str):
                    updates["title"] = chat_copy["title"]
                if meta is not None and "meta" in chat_cols:
                    cur_meta = _extract_row_chat_meta(row)
                    if isinstance(meta, dict):
                        cur_meta.update(meta)
                        updates["meta"] = _json_dumps(cur_meta)
                    else:
                        updates["meta"] = _json_dumps(meta)
                if "current_message_id" in chat_cols and current_id is not None:
                    updates["current_message_id"] = _strip_chat_prefix(str(current_id), chat_id)
                filtered = {k: v for k, v in updates.items() if k in chat_cols}
                set_sql = ", ".join(f'"{k}" = ?' for k in filtered)
                conn.execute(
                    f"UPDATE chat SET {set_sql} WHERE id = ?",
                    [*filtered.values(), chat_id],
                )
                updated_row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                rec = _assemble_chat_with_history(conn, updated_row) if updated_row is not None else None
                conn.commit()
                return rec
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_chat_by_id(
        cls,
        chat_id: str,
        chat: dict[str, Any],
        *,
        title: Optional[str] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_chat_by_id_sync, chat_id, chat, title, meta)

    @staticmethod
    def _set_chat_column_sync(chat_id: str, column: str, value: Any) -> Optional[HostRecord]:
        if not chat_id or column not in ("pinned", "archived", "folder_id"):
            return None
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return None
            if column not in _table_columns(conn, "chat"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    f'UPDATE chat SET "{column}" = ?, updated_at = ? WHERE id = ?',
                    (value, now_sec, chat_id),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    return None
                updated_row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                rec = _assemble_chat_with_history(conn, updated_row) if updated_row is not None else None
                conn.commit()
                return rec
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def set_chat_pinned_by_id(cls, chat_id: str, pinned: bool) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._set_chat_column_sync, chat_id, "pinned", 1 if pinned else 0)

    @classmethod
    async def set_chat_archived_by_id(cls, chat_id: str, archived: bool) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._set_chat_column_sync, chat_id, "archived", 1 if archived else 0)

    @classmethod
    async def update_chat_folder_id_by_id(cls, chat_id: str, folder_id: Optional[str]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._set_chat_column_sync, chat_id, "folder_id", folder_id or None)

    @staticmethod
    def _insert_chat_files_sync(
        chat_id: str,
        message_id: Optional[str],
        file_ids: list[str],
        user_id: str,
    ) -> list[HostRecord]:
        if not chat_id or not file_ids:
            return []
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat_file"):
                return []
            conn.execute("BEGIN IMMEDIATE")
            try:
                for fid in file_ids:
                    conn.execute(
                        "INSERT INTO chat_file "
                        "(id, user_id, chat_id, message_id, file_id, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(chat_id, file_id) DO NOTHING",
                        (str(uuid.uuid4()), user_id, chat_id, message_id, fid, now_sec, now_sec),
                    )
                ph = ", ".join("?" for _ in file_ids)
                rows = conn.execute(
                    f"SELECT * FROM chat_file WHERE chat_id = ? AND file_id IN ({ph}) ORDER BY created_at ASC",
                    [chat_id, *file_ids],
                ).fetchall()
                conn.commit()
                return [
                    HostRecord(
                        id=r["id"],
                        user_id=r["user_id"],
                        chat_id=r["chat_id"],
                        message_id=r["message_id"],
                        file_id=r["file_id"],
                        created_at=int(r["created_at"] or 0),
                        updated_at=int(r["updated_at"] or 0),
                    )
                    for r in rows
                ]
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def insert_chat_files(
        cls,
        chat_id: str,
        message_id: Optional[str],
        file_ids: list[str],
        user_id: str,
    ) -> list[HostRecord]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (file_ids or []) if fid))
        if not chat_id or not clean_ids:
            return []
        infos = await HostFiles.get_file_link_infos_by_ids(clean_ids)
        valid_ids = [fid for fid in clean_ids if fid in infos]
        if not valid_ids:
            return []
        records = await asyncio.to_thread(cls._insert_chat_files_sync, chat_id, message_id, valid_ids, user_id)
        for fid in valid_ids:
            info = infos[fid]
            info_meta = info.meta if isinstance(info.meta, dict) else {}
            mime_val = str(info_meta.get("content_type") or info_meta.get("mime") or "")
            await HostRuntime.link_existing_file_to_chat(
                user_id=user_id,
                chat_id=chat_id,
                file_id=info.id,
                file_path=info.path,
                orig_name=info.filename,
                mime=mime_val,
                message_id=message_id,
            )
        return records

    @staticmethod
    def _get_shared_chat_ids_by_file_id_sync(file_id: str, owner_id: str) -> list[str]:
        if not file_id or not owner_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_file") or not _table_exists(conn, "chat"):
                    return []
                has_shared_tbl = _table_exists(conn, "shared_chat")
                if has_shared_tbl:
                    rows = conn.execute(
                        "SELECT DISTINCT c.id FROM chat c "
                        "JOIN chat_file cf ON cf.chat_id = c.id "
                        "WHERE cf.file_id = ? AND c.user_id = ? "
                        "AND (c.share_id IS NOT NULL OR EXISTS ("
                        "SELECT 1 FROM shared_chat sc WHERE sc.chat_id = c.id AND sc.user_id = ?"
                        "))",
                        (file_id, owner_id, owner_id),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT DISTINCT c.id FROM chat c "
                        "JOIN chat_file cf ON cf.chat_id = c.id "
                        "WHERE cf.file_id = ? AND c.user_id = ? AND c.share_id IS NOT NULL",
                        (file_id, owner_id),
                    ).fetchall()
                return [str(r["id"]) for r in rows if r["id"]]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_shared_chat_ids_by_file_id(cls, file_id: str, owner_id: str) -> list[str]:
        return await asyncio.to_thread(cls._get_shared_chat_ids_by_file_id_sync, file_id, owner_id)

    @staticmethod
    def _get_internal_chat_ids_by_parent_id_sync(parent_chat_id: str, user_id: str) -> list[str]:
        if not parent_chat_id or not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                rows = conn.execute(
                    "SELECT id FROM chat "
                    "WHERE user_id = ? AND json_extract(meta, '$.internal') = 1 "
                    "AND json_extract(meta, '$.parent_chat_id') = ?",
                    (user_id, parent_chat_id),
                ).fetchall()
                return [str(r["id"]) for r in rows if r["id"]]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_internal_chat_ids_by_parent_id(cls, parent_chat_id: str, user_id: str) -> list[str]:
        return await asyncio.to_thread(cls._get_internal_chat_ids_by_parent_id_sync, parent_chat_id, user_id)

    @staticmethod
    def _search_workspace_sync(
        user_id: str,
        query: str = "",
        sharing: str = "all",
        scope: str = "",
        page: int = 1,
        page_size: int = 24,
    ) -> dict[str, Any]:
        eff_page = max(1, int(page or 1))
        eff_size = max(1, int(page_size or 24))
        eff_sharing = str(sharing or "all").strip().lower()
        eff_scope = str(scope or "").strip()
        try:
            with open_webui_db(readonly=True) as conn:
                scopes: list[dict[str, str]] = []
                accessible_folder_ids: set[str] = set()
                folder_names_by_id: dict[str, str] = {}
                if _table_exists(conn, "folder"):
                    has_grants = _table_exists(conn, "access_grant")
                    if has_grants:
                        f_rows = conn.execute(
                            "WITH RECURSIVE search_folders(id) AS ("
                            "    SELECT f.id FROM folder f "
                            "    WHERE f.user_id = ? "
                            "       OR EXISTS ("
                            "           SELECT 1 FROM access_grant g "
                            "           WHERE g.resource_type = 'folder' "
                            "             AND g.resource_id = f.id "
                            "             AND g.principal_type = 'user' "
                            "             AND g.principal_id IN (?, '*') "
                            "             AND g.permission IN ('read', 'write')"
                            "       ) "
                            "    UNION "
                            "    SELECT child.id FROM folder child "
                            "    JOIN search_folders sf ON child.parent_id = sf.id"
                            ") "
                            "SELECT f.id, f.name FROM folder f "
                            "JOIN search_folders sf ON sf.id = f.id "
                            "ORDER BY lower(f.name) ASC, f.id ASC",
                            (user_id, user_id),
                        ).fetchall()
                    else:
                        f_rows = conn.execute(
                            "WITH RECURSIVE search_folders(id) AS ("
                            "    SELECT f.id FROM folder f WHERE f.user_id = ? "
                            "    UNION "
                            "    SELECT child.id FROM folder child "
                            "    JOIN search_folders sf ON child.parent_id = sf.id"
                            ") "
                            "SELECT f.id, f.name FROM folder f "
                            "JOIN search_folders sf ON sf.id = f.id "
                            "ORDER BY lower(f.name) ASC, f.id ASC",
                            (user_id,),
                        ).fetchall()
                    for fr in f_rows:
                        fid = str(fr["id"])
                        fname = str(fr["name"] or "")
                        accessible_folder_ids.add(fid)
                        folder_names_by_id[fid] = fname
                        scopes.append({"id": f"folder:{fid}", "name": fname, "kind": "folder"})

                scope_folder_id: Optional[str] = None
                if eff_scope:
                    if not eff_scope.startswith("folder:"):
                        return {"items": [], "has_more": False, "scopes": scopes, "kinds": ["chat"]}
                    cand_fid = eff_scope[len("folder:") :]
                    if cand_fid not in accessible_folder_ids:
                        return {"items": [], "has_more": False, "scopes": scopes, "kinds": ["chat"]}
                    scope_folder_id = cand_fid

                filters, terms = HostChats._parse_workspace_query(query)
                q_norm = " ".join(terms).strip().lower()
                ranked_items: list[tuple[int, int, str, dict[str, Any]]] = []
                has_msg_tbl = _table_exists(conn, "chat_message")
                has_shared_tbl = _table_exists(conn, "shared_chat")

                # 1. Chats de l'utilisateur
                if eff_sharing in ("all", "mine") and _table_exists(conn, "chat"):
                    clauses = [
                        "user_id = ?",
                        "COALESCE(json_extract(meta, '$.internal'), 0) != 1",
                    ]
                    params: list[Any] = [user_id]
                    if scope_folder_id is not None:
                        clauses.append("folder_id = ?")
                        params.append(scope_folder_id)
                    if "folder" in filters:
                        f_target = str(filters["folder"]).strip().lower()
                        matching_fids = [
                            fid for fid, fn in folder_names_by_id.items()
                            if fid.lower() == f_target or fn.lower() == f_target
                        ]
                        if not matching_fids:
                            matching_fids = ["__none__"]
                        ph = ", ".join("?" for _ in matching_fids)
                        clauses.append(f"folder_id IN ({ph})")
                        params.extend(matching_fids)
                    if "pinned" in filters:
                        clauses.append("COALESCE(pinned, 0) = ?")
                        params.append(1 if filters["pinned"] else 0)
                    if "archived" in filters:
                        clauses.append("COALESCE(archived, 0) = ?")
                        params.append(1 if filters["archived"] else 0)
                    if "shared" in filters:
                        if filters["shared"]:
                            if has_shared_tbl:
                                clauses.append(
                                    "(share_id IS NOT NULL OR EXISTS ("
                                    "SELECT 1 FROM shared_chat sc WHERE sc.chat_id = chat.id AND sc.user_id = ?"
                                    "))"
                                )
                                params.append(user_id)
                            else:
                                clauses.append("share_id IS NOT NULL")
                        else:
                            if has_shared_tbl:
                                clauses.append(
                                    "(share_id IS NULL AND NOT EXISTS ("
                                    "SELECT 1 FROM shared_chat sc WHERE sc.chat_id = chat.id AND sc.user_id = ?"
                                    "))"
                                )
                                params.append(user_id)
                            else:
                                clauses.append("share_id IS NULL")

                    if terms:
                        term_clauses: list[str] = []
                        for t in terms:
                            esc = f"%{HostChats._escape_like_term(t)}%"
                            if has_msg_tbl:
                                term_clauses.append(
                                    "(LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\' "
                                    "OR LOWER(COALESCE(chat, '')) LIKE ? ESCAPE '\\' "
                                    "OR EXISTS ("
                                    "SELECT 1 FROM chat_message m "
                                    "WHERE m.chat_id = chat.id "
                                    "AND LOWER(COALESCE(m.content, '')) LIKE ? ESCAPE '\\'"
                                    "))"
                                )
                                params.extend([esc, esc, esc])
                            else:
                                term_clauses.append(
                                    "(LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\' "
                                    "OR LOWER(COALESCE(chat, '')) LIKE ? ESCAPE '\\')"
                                )
                                params.extend([esc, esc])
                        clauses.append(" AND ".join(term_clauses))

                    rows = conn.execute(
                        f"SELECT id, title, chat, meta, folder_id, pinned, archived, share_id, "
                        f"created_at, updated_at FROM chat WHERE {' AND '.join(clauses)} "
                        f"ORDER BY updated_at DESC",
                        params,
                    ).fetchall()
                    req_tags = filters.get("tags") or []
                    for r in rows:
                        meta_d = _json_loads(r["meta"], {})
                        if not isinstance(meta_d, dict):
                            meta_d = {}
                        if req_tags:
                            raw_tags = meta_d.get("tags") or []
                            tag_set = {
                                str(tg.get("name") if isinstance(tg, dict) else tg).strip().lower()
                                for tg in raw_tags
                                if tg
                            }
                            if not all(rt in tag_set for rt in req_tags):
                                continue
                        cid = str(r["id"])
                        title = str(r["title"] or "")
                        title_low = title.lower()
                        if q_norm and title_low == q_norm:
                            title_rank = 0
                        elif terms and all(t in title_low for t in terms):
                            title_rank = 1
                        else:
                            title_rank = 3
                        snippet = ""
                        match_mid: Optional[str] = None
                        if terms and has_msg_tbl:
                            m_esc = f"%{HostChats._escape_like_term(terms[0])}%"
                            m_row = conn.execute(
                                "SELECT id, content FROM chat_message "
                                "WHERE chat_id = ? AND LOWER(COALESCE(content, '')) LIKE ? ESCAPE '\\' "
                                "ORDER BY COALESCE(created_at, 0) ASC LIMIT 1",
                                (cid, m_esc),
                            ).fetchone()
                            if m_row is not None:
                                match_mid = _strip_chat_prefix(str(m_row["id"]), cid)
                                snippet = HostChats._extract_passage_snippet(
                                    _extract_message_text(m_row["content"]), terms
                                )
                        if not snippet and terms:
                            chat_d = _extract_row_chat_dict(r)
                            emb = (chat_d.get("history") or {}).get("messages") if isinstance(chat_d.get("history"), dict) else None
                            if isinstance(emb, dict):
                                for emid, emsg in emb.items():
                                    if not isinstance(emsg, dict):
                                        continue
                                    txt = _extract_message_text(emsg.get("content"))
                                    if txt and all(t in txt.lower() for t in terms):
                                        match_mid = _strip_chat_prefix(str(emid), cid)
                                        snippet = HostChats._extract_passage_snippet(txt, terms)
                                        break
                        upd = int(r["updated_at"] or 0)
                        url = f"/c/{cid}?message={match_mid}" if match_mid else f"/c/{cid}"
                        ranked_items.append(
                            (
                                title_rank,
                                -upd,
                                cid,
                                {
                                    "id": cid,
                                    "kind": "chat",
                                    "title": title,
                                    "snippet": snippet,
                                    "message_id": match_mid,
                                    "chat_passage": snippet if match_mid else "",
                                    "url": url,
                                    "folder_id": r["folder_id"],
                                    "pinned": _to_bool(r["pinned"], False),
                                    "archived": _to_bool(r["archived"], False),
                                    "shared": bool(r["share_id"]),
                                    "updated_at": upd,
                                },
                            )
                        )

                # 2. Chats partagés (shared_chat)
                owner_only_filter = (
                    scope_folder_id is not None
                    or any(k in filters for k in ("folder", "pinned", "archived", "tags"))
                )
                if eff_sharing in ("all", "shared") and has_shared_tbl and not owner_only_filter:
                    sc_cols = _table_columns(conn, "shared_chat")
                    sc_clauses = ["1 = 1"]
                    sc_params: list[Any] = []
                    if "share_mode" in sc_cols:
                        sc_clauses.append("sc.share_mode = 'continue'")
                    if _table_exists(conn, "access_grant"):
                        sc_clauses.append(
                            "EXISTS ("
                            "SELECT 1 FROM access_grant g "
                            "WHERE g.resource_type = 'shared_chat' "
                            "AND g.resource_id = sc.id "
                            "AND g.principal_type = 'user' "
                            "AND g.principal_id IN (?, '*') "
                            "AND g.permission = 'read'"
                            ")"
                        )
                        sc_params.append(user_id)
                    else:
                        sc_clauses.append("sc.user_id = ?")
                        sc_params.append(user_id)
                    if terms:
                        for t in terms:
                            esc = f"%{HostChats._escape_like_term(t)}%"
                            sc_clauses.append(
                                "(LOWER(COALESCE(sc.title, '')) LIKE ? ESCAPE '\\' "
                                "OR LOWER(COALESCE(sc.chat, '')) LIKE ? ESCAPE '\\')"
                            )
                            sc_params.extend([esc, esc])
                    sc_rows = conn.execute(
                        f"SELECT sc.id, sc.chat_id, sc.title, sc.chat, sc.updated_at "
                        f"FROM shared_chat sc WHERE {' AND '.join(sc_clauses)} "
                        f"ORDER BY sc.updated_at DESC",
                        sc_params,
                    ).fetchall()
                    for sr in sc_rows:
                        sid = str(sr["id"])
                        title = str(sr["title"] or "")
                        title_low = title.lower()
                        if q_norm and title_low == q_norm:
                            title_rank = 0
                        elif terms and all(t in title_low for t in terms):
                            title_rank = 1
                        else:
                            title_rank = 3
                        snippet = ""
                        if terms:
                            sc_d = _json_loads(sr["chat"], {})
                            if isinstance(sc_d, dict):
                                snippet = HostChats._extract_passage_snippet(str(sc_d), terms)
                        upd = int(sr["updated_at"] or 0)
                        ranked_items.append(
                            (
                                title_rank,
                                -upd,
                                sid,
                                {
                                    "id": sid,
                                    "chat_id": str(sr["chat_id"]),
                                    "kind": "chat",
                                    "title": title,
                                    "snippet": snippet,
                                    "message_id": None,
                                    "chat_passage": "",
                                    "url": f"/s/{sid}",
                                    "shared": True,
                                    "updated_at": upd,
                                },
                            )
                        )

                ranked_items.sort(key=lambda item: (item[0], item[1], item[2]))
                offset = (eff_page - 1) * eff_size
                window = [item[3] for item in ranked_items[offset : offset + eff_size + 1]]
                return {
                    "items": window[:eff_size],
                    "has_more": len(window) > eff_size,
                    "scopes": scopes,
                    "kinds": ["chat"],
                }
        except FileNotFoundError:
            return {"items": [], "has_more": False, "scopes": [], "kinds": ["chat"]}

    @classmethod
    async def search_workspace(
        cls,
        user_id: str,
        *,
        query: str = "",
        sharing: str = "all",
        scope: str = "",
        page: int = 1,
        page_size: int = 24,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(cls._search_workspace_sync, user_id, query, sharing, scope, page, page_size)

    @staticmethod
    def _get_chat_list_by_user_id_sync(
        user_id: str,
        include_archived: bool = False,
        filter_pinned: Optional[bool] = None,
        folder_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 60,
    ) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                clauses = [
                    "user_id = ?",
                    "COALESCE(json_extract(meta, '$.internal'), 0) != 1",
                ]
                params: list[Any] = [user_id]
                if not include_archived:
                    clauses.append("COALESCE(archived, 0) = 0")
                if filter_pinned is not None:
                    clauses.append("COALESCE(pinned, 0) = ?")
                    params.append(1 if filter_pinned else 0)
                if folder_id is not None:
                    clauses.append("folder_id = ?")
                    params.append(folder_id)
                rows = conn.execute(
                    f"SELECT * FROM chat WHERE {' AND '.join(clauses)} "
                    f"ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    [*params, max(1, int(limit or 60)), max(0, int(skip or 0))],
                ).fetchall()
                return [_row_to_chat_record(r, _without_history(_extract_row_chat_dict(r))) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_chat_list_by_user_id(
        cls,
        user_id: str,
        include_archived: bool = False,
        filter_pinned: Optional[bool] = None,
        folder_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 60,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(
            cls._get_chat_list_by_user_id_sync,
            user_id,
            include_archived,
            filter_pinned,
            folder_id,
            skip,
            limit,
        )

    @staticmethod
    def _get_pinned_chats_by_user_id_sync(user_id: str, skip: int = 0, limit: int = 60) -> list[HostRecord]:
        return HostChats._get_chat_list_by_user_id_sync(
            user_id=user_id,
            include_archived=False,
            filter_pinned=True,
            skip=skip,
            limit=limit,
        )

    @classmethod
    async def get_pinned_chats_by_user_id(cls, user_id: str, skip: int = 0, limit: int = 60) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_pinned_chats_by_user_id_sync, user_id, skip, limit)

    @staticmethod
    def _get_archived_chats_by_user_id_sync(user_id: str, skip: int = 0, limit: int = 60) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM chat WHERE user_id = ? AND COALESCE(archived, 0) = 1 "
                    "AND COALESCE(json_extract(meta, '$.internal'), 0) != 1 "
                    "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    (user_id, max(1, int(limit or 60)), max(0, int(skip or 0))),
                ).fetchall()
                return [_row_to_chat_record(r, _without_history(_extract_row_chat_dict(r))) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_archived_chats_by_user_id(cls, user_id: str, skip: int = 0, limit: int = 60) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_archived_chats_by_user_id_sync, user_id, skip, limit)

    @staticmethod
    def _insert_chat_turn_sync(
        chat_id: str,
        user_message: dict[str, Any],
        assistant_message: Optional[dict[str, Any]] = None,
        user_id: Optional[str] = None,
    ) -> Optional[HostRecord]:
        if not chat_id or not isinstance(user_message, dict):
            return None
        now_sec = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat") or not _table_exists(conn, "chat_message"):
                return None
            chat_cols = _table_columns(conn, "chat")
            msg_cols = _table_columns(conn, "chat_message")
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                eff_uid = str(user_id or row["user_id"] or "")
                u_msg = dict(user_message)
                u_mid = _strip_chat_prefix(str(u_msg.get("id") or uuid.uuid4()), chat_id)
                u_msg["id"] = u_mid
                u_msg.setdefault("role", "user")
                if "status_history" in u_msg and "statusHistory" not in u_msg:
                    u_msg["statusHistory"] = u_msg["status_history"]
                leaf_mid = u_mid
                if isinstance(assistant_message, dict):
                    a_msg = dict(assistant_message)
                    a_mid = _strip_chat_prefix(str(a_msg.get("id") or uuid.uuid4()), chat_id)
                    a_msg["id"] = a_mid
                    a_msg.setdefault("role", "assistant")
                    a_msg.setdefault("parentId", u_mid)
                    if "status_history" in a_msg and "statusHistory" not in a_msg:
                        a_msg["statusHistory"] = a_msg["status_history"]
                    children = list(u_msg.get("childrenIds") or [])
                    if a_mid not in children:
                        children.append(a_mid)
                    u_msg["childrenIds"] = children
                    HostChats._insert_message_row(conn, msg_cols, chat_id, eff_uid, u_mid, u_msg, now_sec)
                    HostChats._insert_message_row(conn, msg_cols, chat_id, eff_uid, a_mid, a_msg, now_sec)
                    leaf_mid = a_mid
                else:
                    HostChats._insert_message_row(conn, msg_cols, chat_id, eff_uid, u_mid, u_msg, now_sec)
                if "current_message_id" in chat_cols:
                    conn.execute(
                        "UPDATE chat SET current_message_id = ?, updated_at = ? WHERE id = ?",
                        (leaf_mid, now_sec, chat_id),
                    )
                else:
                    conn.execute("UPDATE chat SET updated_at = ? WHERE id = ?", (now_sec, chat_id))
                updated_row = conn.execute("SELECT * FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
                rec = _assemble_chat_with_history(conn, updated_row) if updated_row is not None else None
                conn.commit()
                return rec
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def insert_chat_turn(
        cls,
        chat_id: str,
        user_message: dict[str, Any],
        assistant_message: Optional[dict[str, Any]] = None,
        user_id: Optional[str] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(
            cls._insert_chat_turn_sync,
            chat_id,
            user_message,
            assistant_message,
            user_id,
        )

    @staticmethod
    def _delete_chats_by_user_id_sync(user_id: str) -> int:
        if not user_id:
            return 0
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return 0
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute("SELECT id FROM chat WHERE user_id = ?", (user_id,)).fetchall()
                chat_ids = [str(r["id"]) for r in rows]
                if not chat_ids:
                    conn.commit()
                    return 0
                for start in range(0, len(chat_ids), 500):
                    chunk = chat_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    if _table_exists(conn, "chat_message"):
                        conn.execute(f"DELETE FROM chat_message WHERE chat_id IN ({ph})", chunk)
                    if _table_exists(conn, "chat_file"):
                        conn.execute(f"DELETE FROM chat_file WHERE chat_id IN ({ph})", chunk)
                    if _table_exists(conn, "chat_view_state"):
                        conn.execute(f"DELETE FROM chat_view_state WHERE chat_id IN ({ph})", chunk)
                    if _table_exists(conn, "shared_chat"):
                        conn.execute(f"DELETE FROM shared_chat WHERE chat_id IN ({ph})", chunk)
                cur = conn.execute("DELETE FROM chat WHERE user_id = ?", (user_id,))
                conn.commit()
                return int(cur.rowcount or 0)
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_chats_by_user_id(cls, user_id: str) -> int:
        return await asyncio.to_thread(cls._delete_chats_by_user_id_sync, user_id)

    @staticmethod
    def _update_chat_timer_at_sync(chat_id: str, timer_at: Optional[int]) -> bool:
        if not chat_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return False
            cols = _table_columns(conn, "chat")
            if "timer_at" not in cols:
                return False
            cur = conn.execute(
                "UPDATE chat SET timer_at = ?, updated_at = ? WHERE id = ?",
                (int(timer_at) if timer_at is not None else None, int(time.time()), chat_id),
            )
            conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    @classmethod
    async def update_chat_timer_at(cls, chat_id: str, timer_at: Optional[int]) -> bool:
        return await asyncio.to_thread(cls._update_chat_timer_at_sync, chat_id, timer_at)

    @staticmethod
    def _update_chat_last_read_at_sync(
        chat_id: str,
        user_id: str,
        last_read_at: Optional[int] = None,
    ) -> bool:
        if not chat_id or not user_id:
            return False
        now_sec = int(time.time())
        ts = int(last_read_at) if last_read_at is not None else now_sec
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "chat"):
                return False
            cols = _table_columns(conn, "chat")
            if "last_read_at" not in cols:
                return False
            cur = conn.execute(
                "UPDATE chat SET last_read_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (ts, now_sec, chat_id, user_id),
            )
            conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    @classmethod
    async def update_chat_last_read_at(
        cls,
        chat_id: str,
        user_id: str,
        last_read_at: Optional[int] = None,
    ) -> bool:
        return await asyncio.to_thread(cls._update_chat_last_read_at_sync, chat_id, user_id, last_read_at)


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


def backup_webui_db(dest_path: str, db_path: Optional[str] = None) -> str:
    """Crée un snapshot cohérent à chaud de webui.db vers dest_path via sqlite3.Connection.backup."""
    import contextlib

    target_dir = os.path.dirname(os.path.abspath(dest_path))
    if target_dir:
        os.makedirs(target_dir, exist_ok=True)
    with open_webui_db(readonly=True, db_path=db_path) as src_conn:
        with contextlib.closing(sqlite3.connect(dest_path, timeout=30.0)) as dst_conn:
            src_conn.backup(dst_conn)
    return dest_path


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


def _to_plain_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return dict(obj)
    if hasattr(obj, "model_dump"):
        dumped = obj.model_dump()
        return dict(dumped) if isinstance(dumped, dict) else {}
    return dict(vars(obj)) if hasattr(obj, "__dict__") else {}


def _row_to_calendar(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=row["id"],
        user_id=row["user_id"],
        name=row["name"],
        color=row["color"] if "color" in keys else None,
        is_default=_to_bool(row["is_default"], False) if "is_default" in keys else False,
        data=_json_loads(row["data"], None) if "data" in keys else None,
        meta=_json_loads(row["meta"], None) if "meta" in keys else None,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


def _row_to_calendar_event_attendee(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=row["id"],
        event_id=row["event_id"],
        user_id=row["user_id"],
        status=row["status"] if "status" in keys else "pending",
        meta=_json_loads(row["meta"], None) if "meta" in keys else None,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


class HostCalendars:
    @staticmethod
    def _get_or_create_defaults_sync(user_id: str) -> list[HostRecord]:
        if not user_id:
            return []
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar"):
                return []
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT * FROM calendar WHERE user_id = ? ORDER BY is_default DESC, created_at ASC",
                    (user_id,),
                ).fetchall()
                if rows:
                    conn.commit()
                    return [_row_to_calendar(r) for r in rows]
                cal_id = str(uuid.uuid4())
                now_ns = int(time.time_ns())
                conn.execute(
                    "INSERT INTO calendar "
                    "(id, user_id, name, color, is_default, data, meta, created_at, updated_at) "
                    "VALUES (?, ?, 'Personal', '#3b82f6', 1, NULL, NULL, ?, ?)",
                    (cal_id, user_id, now_ns, now_ns),
                )
                row = conn.execute("SELECT * FROM calendar WHERE id = ? LIMIT 1", (cal_id,)).fetchone()
                conn.commit()
                return [_row_to_calendar(row)] if row is not None else []
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def get_or_create_defaults(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_or_create_defaults_sync, user_id)

    @staticmethod
    def _get_calendars_by_user_sync(user_id: str) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar"):
                    return []
                by_id: dict[str, HostRecord] = {}
                owned_rows = conn.execute(
                    "SELECT * FROM calendar WHERE user_id = ? ORDER BY is_default DESC, created_at ASC",
                    (user_id,),
                ).fetchall()
                for r in owned_rows:
                    rec = _row_to_calendar(r)
                    by_id[str(rec.id)] = rec

                if _table_exists(conn, "access_grant"):
                    group_ids: list[str] = []
                    if _table_exists(conn, "group_member"):
                        group_ids = [
                            str(gr["group_id"])
                            for gr in conn.execute(
                                "SELECT group_id FROM group_member WHERE user_id = ?",
                                (user_id,),
                            ).fetchall()
                        ]
                    clauses = [
                        "(principal_type = 'anyone' AND principal_id = '*')",
                        "(principal_type = 'user' AND principal_id = ?)",
                    ]
                    params: list[Any] = [user_id]
                    if group_ids:
                        ph = ", ".join("?" for _ in group_ids)
                        clauses.append(f"(principal_type = 'group' AND principal_id IN ({ph}))")
                        params.extend(group_ids)
                    shared_ids = [
                        str(gr["resource_id"])
                        for gr in conn.execute(
                            f"SELECT DISTINCT resource_id FROM access_grant "
                            f"WHERE resource_type = 'calendar' AND ({' OR '.join(clauses)})",
                            params,
                        ).fetchall()
                        if str(gr["resource_id"]) not in by_id
                    ]
                    for start in range(0, len(shared_ids), 500):
                        chunk = shared_ids[start : start + 500]
                        ph = ", ".join("?" for _ in chunk)
                        rows = conn.execute(
                            f"SELECT * FROM calendar WHERE id IN ({ph})",
                            chunk,
                        ).fetchall()
                        for r in rows:
                            rec = _row_to_calendar(r)
                            by_id[str(rec.id)] = rec

                return sorted(
                    by_id.values(),
                    key=lambda c: (-int(bool(c.is_default)), int(c.created_at or 0), str(c.name or "")),
                )
        except FileNotFoundError:
            return []

    @classmethod
    async def get_calendars_by_user(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_calendars_by_user_sync, user_id)

    @staticmethod
    def _get_calendar_by_id_sync(calendar_id: str) -> Optional[HostRecord]:
        if not calendar_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar"):
                    return None
                row = conn.execute(
                    "SELECT * FROM calendar WHERE id = ? LIMIT 1",
                    (calendar_id,),
                ).fetchone()
                return _row_to_calendar(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_calendar_by_id(cls, calendar_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_calendar_by_id_sync, calendar_id)

    @staticmethod
    def _insert_new_calendar_sync(user_id: str, form_data: dict[str, Any]) -> Optional[HostRecord]:
        if not user_id:
            return None
        payload = _to_plain_dict(form_data)
        cal_id = str(payload.get("id") or uuid.uuid4())
        name = str(payload.get("name") or "Calendar")
        color = payload.get("color")
        is_default = bool(payload.get("is_default", False))
        data = payload.get("data")
        meta = payload.get("meta")
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                if is_default:
                    conn.execute(
                        "UPDATE calendar SET is_default = 0, updated_at = ? WHERE user_id = ?",
                        (now_ns, user_id),
                    )
                conn.execute(
                    "INSERT INTO calendar "
                    "(id, user_id, name, color, is_default, data, meta, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        cal_id,
                        user_id,
                        name,
                        color,
                        1 if is_default else 0,
                        _json_dumps(data) if data is not None else None,
                        _json_dumps(meta) if meta is not None else None,
                        now_ns,
                        now_ns,
                    ),
                )
                row = conn.execute("SELECT * FROM calendar WHERE id = ? LIMIT 1", (cal_id,)).fetchone()
                conn.commit()
                return _row_to_calendar(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def insert_new_calendar(cls, user_id: str, form_data: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_calendar_sync, user_id, form_data)

    @staticmethod
    def _update_calendar_by_id_sync(calendar_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        if not calendar_id:
            return None
        payload = _to_plain_dict(updated)
        allowed = {"name", "color", "is_default", "data", "meta"}
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT user_id FROM calendar WHERE id = ? LIMIT 1",
                    (calendar_id,),
                ).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                updates: dict[str, Any] = {"updated_at": now_ns}
                for key, val in payload.items():
                    if key not in allowed:
                        continue
                    if key == "is_default":
                        flag = bool(val)
                        updates[key] = 1 if flag else 0
                        if flag:
                            conn.execute(
                                "UPDATE calendar SET is_default = 0, updated_at = ? "
                                "WHERE user_id = ? AND id != ?",
                                (now_ns, str(existing["user_id"]), calendar_id),
                            )
                    elif key in ("data", "meta"):
                        updates[key] = _json_dumps(val) if val is not None else None
                    else:
                        updates[key] = val
                set_sql = ", ".join(f'"{k}" = ?' for k in updates)
                conn.execute(
                    f"UPDATE calendar SET {set_sql} WHERE id = ?",
                    [*updates.values(), calendar_id],
                )
                row = conn.execute("SELECT * FROM calendar WHERE id = ? LIMIT 1", (calendar_id,)).fetchone()
                conn.commit()
                return _row_to_calendar(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_calendar_by_id(cls, calendar_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_calendar_by_id_sync, calendar_id, updated)

    @staticmethod
    def _set_default_calendar_sync(user_id: str, calendar_id: str) -> Optional[HostRecord]:
        if not user_id or not calendar_id:
            return None
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT id FROM calendar WHERE id = ? AND user_id = ? LIMIT 1",
                    (calendar_id, user_id),
                ).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                conn.execute(
                    "UPDATE calendar SET is_default = 0, updated_at = ? WHERE user_id = ? AND id != ?",
                    (now_ns, user_id, calendar_id),
                )
                conn.execute(
                    "UPDATE calendar SET is_default = 1, updated_at = ? WHERE id = ? AND user_id = ?",
                    (now_ns, calendar_id, user_id),
                )
                row = conn.execute("SELECT * FROM calendar WHERE id = ? LIMIT 1", (calendar_id,)).fetchone()
                conn.commit()
                return _row_to_calendar(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def set_default_calendar(cls, user_id: str, calendar_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._set_default_calendar_sync, user_id, calendar_id)

    @staticmethod
    def _delete_calendar_by_id_sync(calendar_id: str) -> bool:
        if not calendar_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT id FROM calendar WHERE id = ? LIMIT 1",
                    (calendar_id,),
                ).fetchone()
                if existing is None:
                    conn.rollback()
                    return False
                if _table_exists(conn, "calendar_event"):
                    if _table_exists(conn, "calendar_event_attendee"):
                        conn.execute(
                            "DELETE FROM calendar_event_attendee WHERE event_id IN "
                            "(SELECT id FROM calendar_event WHERE calendar_id = ?)",
                            (calendar_id,),
                        )
                    conn.execute("DELETE FROM calendar_event WHERE calendar_id = ?", (calendar_id,))
                if _table_exists(conn, "access_grant"):
                    conn.execute(
                        "DELETE FROM access_grant WHERE resource_type = 'calendar' AND resource_id = ?",
                        (calendar_id,),
                    )
                cur = conn.execute("DELETE FROM calendar WHERE id = ?", (calendar_id,))
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_calendar_by_id(cls, calendar_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_calendar_by_id_sync, calendar_id)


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

    @staticmethod
    def _insert_new_event_sync(user_id: str, form_data: dict[str, Any]) -> Optional[HostRecord]:
        if not user_id:
            return None
        payload = _to_plain_dict(form_data)
        event_id = str(payload.get("id") or uuid.uuid4())
        calendar_id = str(payload.get("calendar_id") or "")
        title = str(payload.get("title") or "")
        description = payload.get("description")
        start_at = int(payload.get("start_at") or 0)
        end_at = int(payload["end_at"]) if payload.get("end_at") is not None else None
        all_day = 1 if payload.get("all_day", False) else 0
        rrule = payload.get("rrule")
        color = payload.get("color")
        location = payload.get("location")
        data = payload.get("data")
        meta = payload.get("meta")
        is_cancelled = 1 if payload.get("is_cancelled", False) else 0
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event"):
                return None
            conn.execute(
                "INSERT INTO calendar_event "
                "(id, calendar_id, user_id, title, description, start_at, end_at, "
                "all_day, rrule, color, location, data, meta, is_cancelled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    calendar_id,
                    user_id,
                    title,
                    description,
                    start_at,
                    end_at,
                    all_day,
                    rrule,
                    color,
                    location,
                    _json_dumps(data) if data is not None else None,
                    _json_dumps(meta) if meta is not None else None,
                    is_cancelled,
                    now_ns,
                    now_ns,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM calendar_event WHERE id = ? LIMIT 1", (event_id,)).fetchone()
            return _row_to_calendar_event(conn, row) if row is not None else None

    @classmethod
    async def insert_new_event(cls, user_id: str, form_data: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_event_sync, user_id, form_data)

    @staticmethod
    def _get_events_by_range_sync(
        user_id: str,
        start: int,
        end: int,
        calendar_ids: Optional[list[str]] = None,
    ) -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event"):
                    return []
                clauses: list[str] = []
                params: list[Any] = []
                if calendar_ids is not None:
                    clean_ids = [str(cid) for cid in calendar_ids if cid]
                    if not clean_ids:
                        return []
                    ph = ", ".join("?" for _ in clean_ids)
                    clauses.append(f"calendar_id IN ({ph})")
                    params.extend(clean_ids)
                else:
                    clauses.append("user_id = ?")
                    params.append(user_id)
                start_i = int(start)
                end_i = int(end)
                clauses.append(
                    "((end_at IS NOT NULL AND start_at <= ? AND end_at >= ?) "
                    "OR (end_at IS NULL AND start_at >= ? AND start_at <= ?) "
                    "OR (rrule IS NOT NULL AND rrule != '' AND start_at <= ?))"
                )
                params.extend([end_i, start_i, start_i, end_i, end_i])
                rows = conn.execute(
                    f"SELECT * FROM calendar_event WHERE {' AND '.join(clauses)} ORDER BY start_at ASC",
                    params,
                ).fetchall()
                return [_row_to_calendar_event(conn, r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_events_by_range(
        cls,
        user_id: str,
        start: int,
        end: int,
        calendar_ids: Optional[list[str]] = None,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_events_by_range_sync, user_id, start, end, calendar_ids)

    @staticmethod
    def _search_events_sync(
        user_id: str,
        query: Optional[str] = None,
        skip: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event"):
                    return {"items": [], "total": 0}
                clauses = ["user_id = ?"]
                params: list[Any] = [user_id]
                if query and str(query).strip():
                    q_like = f"%{str(query).strip().lower()}%"
                    clauses.append(
                        "(LOWER(title) LIKE ? OR LOWER(COALESCE(description, '')) LIKE ? "
                        "OR LOWER(COALESCE(location, '')) LIKE ?)"
                    )
                    params.extend([q_like, q_like, q_like])
                where_sql = " AND ".join(clauses)
                total_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM calendar_event WHERE {where_sql}",
                    params,
                ).fetchone()
                total = int(total_row["cnt"]) if total_row is not None else 0
                rows = conn.execute(
                    f"SELECT * FROM calendar_event WHERE {where_sql} ORDER BY start_at DESC LIMIT ? OFFSET ?",
                    [*params, max(1, int(limit or 30)), max(0, int(skip or 0))],
                ).fetchall()
                return {"items": [_row_to_calendar_event(conn, r) for r in rows], "total": total}
        except FileNotFoundError:
            return {"items": [], "total": 0}

    @classmethod
    async def search_events(
        cls,
        user_id: str,
        query: Optional[str] = None,
        skip: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(cls._search_events_sync, user_id, query, skip, limit)

    @staticmethod
    def _update_event_by_id_sync(event_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        if not event_id:
            return None
        payload = _to_plain_dict(updated)
        allowed = {
            "calendar_id",
            "title",
            "description",
            "start_at",
            "end_at",
            "all_day",
            "rrule",
            "color",
            "location",
            "data",
            "meta",
            "is_cancelled",
        }
        updates: dict[str, Any] = {"updated_at": int(time.time_ns())}
        for key, val in payload.items():
            if key not in allowed:
                continue
            if key in ("all_day", "is_cancelled"):
                updates[key] = 1 if bool(val) else 0
            elif key in ("start_at", "end_at"):
                updates[key] = int(val) if val is not None else None
            elif key in ("data", "meta"):
                updates[key] = _json_dumps(val) if val is not None else None
            else:
                updates[key] = val
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event"):
                return None
            existing = conn.execute(
                "SELECT id FROM calendar_event WHERE id = ? LIMIT 1",
                (event_id,),
            ).fetchone()
            if existing is None:
                return None
            set_sql = ", ".join(f'"{k}" = ?' for k in updates)
            conn.execute(
                f"UPDATE calendar_event SET {set_sql} WHERE id = ?",
                [*updates.values(), event_id],
            )
            conn.commit()
            row = conn.execute("SELECT * FROM calendar_event WHERE id = ? LIMIT 1", (event_id,)).fetchone()
            return _row_to_calendar_event(conn, row) if row is not None else None

    @classmethod
    async def update_event_by_id(cls, event_id: str, updated: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_event_by_id_sync, event_id, updated)

    @staticmethod
    def _delete_event_by_id_sync(event_id: str) -> bool:
        if not event_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                if _table_exists(conn, "calendar_event_attendee"):
                    conn.execute("DELETE FROM calendar_event_attendee WHERE event_id = ?", (event_id,))
                cur = conn.execute("DELETE FROM calendar_event WHERE id = ?", (event_id,))
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_event_by_id(cls, event_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_event_by_id_sync, event_id)

    @staticmethod
    def _get_upcoming_events_sync(now_ns: int, lookahead_ns: int, grace_ns: int = 0) -> list[HostRecord]:
        now_i = int(now_ns)
        lookahead_i = int(lookahead_ns)
        grace_i = int(grace_ns)
        max_lookahead_ns = max(lookahead_i, 60 * 60 * _NS_PER_SECOND)
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event"):
                    return []
                has_user = _table_exists(conn, "user")
                if has_user:
                    rows = conn.execute(
                        'SELECT e.*, u.timezone AS _user_timezone '
                        'FROM calendar_event e '
                        'LEFT JOIN "user" u ON u.id = e.user_id '
                        'WHERE COALESCE(e.is_cancelled, 0) = 0 '
                        'AND e.start_at >= ? AND e.start_at <= ? '
                        'ORDER BY e.start_at ASC',
                        (now_i - grace_i, now_i + max_lookahead_ns),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT e.* FROM calendar_event e "
                        "WHERE COALESCE(e.is_cancelled, 0) = 0 "
                        "AND e.start_at >= ? AND e.start_at <= ? "
                        "ORDER BY e.start_at ASC",
                        (now_i - grace_i, now_i + max_lookahead_ns),
                    ).fetchall()
                results: list[HostRecord] = []
                for row in rows:
                    meta = _json_loads(row["meta"], None)
                    eff_lookahead = lookahead_i
                    if isinstance(meta, dict) and "alert_minutes" in meta:
                        alert_val = meta["alert_minutes"]
                        if isinstance(alert_val, (int, float)) and not isinstance(alert_val, bool):
                            if alert_val < 0:
                                continue
                            eff_lookahead = int(alert_val * 60 * _NS_PER_SECOND)
                    if int(row["start_at"]) <= now_i + eff_lookahead:
                        rec = _row_to_calendar_event(conn, row)
                        rec.user_timezone = row["_user_timezone"] if has_user else None
                        results.append(rec)
                return results
        except FileNotFoundError:
            return []

    @classmethod
    async def get_upcoming_events(
        cls,
        now_ns: int,
        lookahead_ns: int,
        grace_ns: int = 0,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_upcoming_events_sync, now_ns, lookahead_ns, grace_ns)


class HostCalendarEventAttendees:
    @staticmethod
    def _set_attendees_sync(event_id: str, attendees: list[dict[str, Any]]) -> list[HostRecord]:
        if not event_id:
            return []
        now_ns = int(time.time_ns())
        desired: dict[str, dict[str, Any]] = {}
        for item in attendees or []:
            d = _to_plain_dict(item)
            uid = str(d.get("user_id") or "").strip()
            if uid:
                desired[uid] = d
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event_attendee"):
                return []
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing_rows = conn.execute(
                    "SELECT * FROM calendar_event_attendee WHERE event_id = ?",
                    (event_id,),
                ).fetchall()
                existing_by_uid = {str(r["user_id"]): r for r in existing_rows}
                for uid in existing_by_uid:
                    if uid not in desired:
                        conn.execute(
                            "DELETE FROM calendar_event_attendee WHERE event_id = ? AND user_id = ?",
                            (event_id, uid),
                        )
                for uid, d in desired.items():
                    status = str(d.get("status") or "pending")
                    meta = d.get("meta")
                    if uid in existing_by_uid:
                        ex = existing_by_uid[uid]
                        next_status = d["status"] if "status" in d and d["status"] is not None else ex["status"]
                        next_meta = (
                            (_json_dumps(meta) if meta is not None else None)
                            if "meta" in d
                            else ex["meta"]
                        )
                        conn.execute(
                            "UPDATE calendar_event_attendee SET status = ?, meta = ?, updated_at = ? "
                            "WHERE event_id = ? AND user_id = ?",
                            (str(next_status), next_meta, now_ns, event_id, uid),
                        )
                    else:
                        att_id = str(d.get("id") or uuid.uuid4())
                        conn.execute(
                            "INSERT INTO calendar_event_attendee "
                            "(id, event_id, user_id, status, meta, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                att_id,
                                event_id,
                                uid,
                                status,
                                _json_dumps(meta) if meta is not None else None,
                                now_ns,
                                now_ns,
                            ),
                        )
                rows = conn.execute(
                    "SELECT * FROM calendar_event_attendee WHERE event_id = ? ORDER BY created_at ASC",
                    (event_id,),
                ).fetchall()
                conn.commit()
                return [_row_to_calendar_event_attendee(r) for r in rows]
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def set_attendees(cls, event_id: str, attendees: list[dict[str, Any]]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._set_attendees_sync, event_id, attendees)

    @staticmethod
    def _update_rsvp_sync(event_id: str, user_id: str, status: str) -> Optional[HostRecord]:
        if not event_id or not user_id:
            return None
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "calendar_event_attendee"):
                return None
            cur = conn.execute(
                "UPDATE calendar_event_attendee SET status = ?, updated_at = ? "
                "WHERE event_id = ? AND user_id = ?",
                (str(status), now_ns, event_id, user_id),
            )
            conn.commit()
            if not cur.rowcount:
                return None
            row = conn.execute(
                "SELECT * FROM calendar_event_attendee WHERE event_id = ? AND user_id = ? LIMIT 1",
                (event_id, user_id),
            ).fetchone()
            return _row_to_calendar_event_attendee(row) if row is not None else None

    @classmethod
    async def update_rsvp(cls, event_id: str, user_id: str, status: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_rsvp_sync, event_id, user_id, status)

    @staticmethod
    def _get_attendees_by_event_sync(event_id: str) -> list[HostRecord]:
        if not event_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event_attendee"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM calendar_event_attendee WHERE event_id = ? ORDER BY created_at ASC",
                    (event_id,),
                ).fetchall()
                return [_row_to_calendar_event_attendee(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_attendees_by_event(cls, event_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_attendees_by_event_sync, event_id)

    @staticmethod
    def _get_events_by_attendee_sync(user_id: str) -> list[str]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "calendar_event_attendee"):
                    return []
                rows = conn.execute(
                    "SELECT DISTINCT event_id FROM calendar_event_attendee WHERE user_id = ?",
                    (user_id,),
                ).fetchall()
                return [str(r["event_id"]) for r in rows if r["event_id"]]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_events_by_attendee(cls, user_id: str) -> list[str]:
        return await asyncio.to_thread(cls._get_events_by_attendee_sync, user_id)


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

    @staticmethod
    def _insert_sync(user_id: str, form: dict[str, Any], next_run_at: Optional[int]) -> HostRecord:
        payload = _to_plain_dict(form)
        auto_id = str(payload.get("id") or uuid.uuid4())
        folder_id = payload.get("folder_id")
        name = str(payload.get("name") or "")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        meta = payload.get("meta")
        is_active = 1 if payload.get("is_active", True) else 0
        last_run_at = int(payload["last_run_at"]) if payload.get("last_run_at") is not None else None
        eff_next_run = int(next_run_at) if next_run_at is not None else None
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            conn.execute(
                "INSERT INTO automation "
                "(id, user_id, folder_id, name, data, meta, is_active, last_run_at, next_run_at, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    auto_id,
                    user_id,
                    folder_id,
                    name,
                    _json_dumps(data),
                    _json_dumps(meta) if meta is not None else None,
                    is_active,
                    last_run_at,
                    eff_next_run,
                    now_ns,
                    now_ns,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM automation WHERE id = ? LIMIT 1", (auto_id,)).fetchone()
            return _row_to_automation(row)

    @classmethod
    async def insert(cls, user_id: str, form: dict[str, Any], next_run_at: int) -> HostRecord:
        return await asyncio.to_thread(cls._insert_sync, user_id, form, next_run_at)

    @staticmethod
    def _count_by_user_sync(user_id: str) -> int:
        if not user_id:
            return 0
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation"):
                    return 0
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM automation WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                return int(row["cnt"]) if row is not None else 0
        except FileNotFoundError:
            return 0

    @classmethod
    async def count_by_user(cls, user_id: str) -> int:
        return await asyncio.to_thread(cls._count_by_user_sync, user_id)

    @staticmethod
    def _get_active_by_user_sync(user_id: str) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM automation WHERE user_id = ? AND is_active = 1 ORDER BY created_at DESC",
                    (user_id,),
                ).fetchall()
                return [_row_to_automation(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_active_by_user(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_active_by_user_sync, user_id)

    @staticmethod
    def _update_by_id_sync(
        automation_id: str,
        updated: dict[str, Any],
        next_run_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        if not automation_id:
            return None
        payload = _to_plain_dict(updated)
        allowed = {"name", "folder_id", "data", "meta", "is_active", "last_run_at", "next_run_at"}
        updates: dict[str, Any] = {"updated_at": int(time.time_ns())}
        for key, val in payload.items():
            if key not in allowed:
                continue
            if key == "is_active":
                updates[key] = 1 if bool(val) else 0
            elif key == "data":
                updates[key] = _json_dumps(val if isinstance(val, dict) else {})
            elif key == "meta":
                updates[key] = _json_dumps(val) if val is not None else None
            elif key in ("last_run_at", "next_run_at"):
                updates[key] = int(val) if val is not None else None
            else:
                updates[key] = val
        if next_run_at is not None:
            updates["next_run_at"] = int(next_run_at)
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return None
            existing = conn.execute(
                "SELECT id FROM automation WHERE id = ? LIMIT 1",
                (automation_id,),
            ).fetchone()
            if existing is None:
                return None
            set_sql = ", ".join(f'"{k}" = ?' for k in updates)
            conn.execute(
                f"UPDATE automation SET {set_sql} WHERE id = ?",
                [*updates.values(), automation_id],
            )
            conn.commit()
            row = conn.execute("SELECT * FROM automation WHERE id = ? LIMIT 1", (automation_id,)).fetchone()
            return _row_to_automation(row) if row is not None else None

    @classmethod
    async def update_by_id(
        cls,
        automation_id: str,
        updated: dict[str, Any],
        next_run_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_by_id_sync, automation_id, updated, next_run_at)

    @staticmethod
    def _update_last_run_at_sync(automation_id: str, last_run_at: Optional[int] = None) -> Optional[HostRecord]:
        if not automation_id:
            return None
        now_ns = int(time.time_ns())
        ts = int(last_run_at) if last_run_at is not None else now_ns
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return None
            cur = conn.execute(
                "UPDATE automation SET last_run_at = ?, updated_at = ? WHERE id = ?",
                (ts, now_ns, automation_id),
            )
            conn.commit()
            if not cur.rowcount:
                return None
            row = conn.execute("SELECT * FROM automation WHERE id = ? LIMIT 1", (automation_id,)).fetchone()
            return _row_to_automation(row) if row is not None else None

    @classmethod
    async def update_last_run_at(
        cls,
        automation_id: str,
        last_run_at: Optional[int] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_last_run_at_sync, automation_id, last_run_at)

    @staticmethod
    def _clear_folder_ids_sync(user_id: str, folder_ids: list[str]) -> int:
        clean_ids = [str(fid) for fid in (folder_ids or []) if fid]
        if not user_id or not clean_ids:
            return 0
        now_ns = int(time.time_ns())
        total = 0
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return 0
            for start in range(0, len(clean_ids), 500):
                chunk = clean_ids[start : start + 500]
                ph = ", ".join("?" for _ in chunk)
                cur = conn.execute(
                    f"UPDATE automation SET folder_id = NULL, updated_at = ? "
                    f"WHERE user_id = ? AND folder_id IN ({ph})",
                    [now_ns, user_id, *chunk],
                )
                total += int(cur.rowcount or 0)
            conn.commit()
        return total

    @classmethod
    async def clear_folder_ids(cls, user_id: str, folder_ids: list[str]) -> int:
        return await asyncio.to_thread(cls._clear_folder_ids_sync, user_id, folder_ids)

    @staticmethod
    def _toggle_sync(automation_id: str, next_run_at: Optional[int] = None) -> Optional[HostRecord]:
        if not automation_id:
            return None
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM automation WHERE id = ? LIMIT 1",
                    (automation_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                new_active = not _to_bool(row["is_active"], True)
                eff_next_run = int(next_run_at) if next_run_at is not None else row["next_run_at"]
                conn.execute(
                    "UPDATE automation SET is_active = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
                    (1 if new_active else 0, eff_next_run, now_ns, automation_id),
                )
                updated = conn.execute(
                    "SELECT * FROM automation WHERE id = ? LIMIT 1",
                    (automation_id,),
                ).fetchone()
                conn.commit()
                return _row_to_automation(updated) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def toggle(cls, automation_id: str, next_run_at: Optional[int] = None) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._toggle_sync, automation_id, next_run_at)

    @staticmethod
    def _delete_sync(automation_id: str) -> bool:
        if not automation_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                if _table_exists(conn, "automation_run"):
                    conn.execute("DELETE FROM automation_run WHERE automation_id = ?", (automation_id,))
                cur = conn.execute("DELETE FROM automation WHERE id = ?", (automation_id,))
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete(cls, automation_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_sync, automation_id)

    # --- 5 méthodes scheduler nominatives ---

    @classmethod
    async def fail_stale_inflight_on_startup(cls) -> int:
        return await asyncio.to_thread(HostAutomationRuns._fail_stale_inflight_on_startup_sync)

    @staticmethod
    def _claim_due_sync(now_ns: int, limit: int = 10) -> list[HostRecord]:
        now_i = int(now_ns)
        lim_i = max(1, int(limit or 10))
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return []
            has_user = _table_exists(conn, "user")
            has_run_tbl = _table_exists(conn, "automation_run")
            conn.execute("BEGIN IMMEDIATE")
            try:
                if has_user:
                    rows = conn.execute(
                        'SELECT a.*, u.timezone AS _user_timezone '
                        'FROM automation a '
                        'LEFT JOIN "user" u ON u.id = a.user_id '
                        'WHERE a.is_active = 1 AND a.next_run_at IS NOT NULL AND a.next_run_at <= ? '
                        'ORDER BY a.next_run_at ASC LIMIT ?',
                        (now_i, lim_i),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT a.* FROM automation a "
                        "WHERE a.is_active = 1 AND a.next_run_at IS NOT NULL AND a.next_run_at <= ? "
                        "ORDER BY a.next_run_at ASC LIMIT ?",
                        (now_i, lim_i),
                    ).fetchall()
                claimed: list[HostRecord] = []
                for row in rows:
                    tz_name = row["_user_timezone"] if has_user else None
                    zi = _resolve_tz_opt(tz_name)
                    data = _json_loads(row["data"], {})
                    if not isinstance(data, dict):
                        data = {}
                    meta = _json_loads(row["meta"], None)
                    raw_max = data.get("max_count")
                    if raw_max is None and isinstance(meta, dict):
                        raw_max = meta.get("max_count")
                    max_count = _parse_positive_int(raw_max)
                    reached_max = False
                    if max_count is not None and has_run_tbl:
                        cnt_row = conn.execute(
                            "SELECT COUNT(*) AS cnt FROM automation_run WHERE automation_id = ?",
                            (row["id"],),
                        ).fetchone()
                        if cnt_row is not None and (int(cnt_row["cnt"]) + 1) >= max_count:
                            reached_max = True

                    next_run: Optional[int] = None
                    new_active = 1
                    if reached_max:
                        new_active = 0
                        next_run = None
                    else:
                        rrule_str = data.get("rrule")
                        if rrule_str:
                            try:
                                if zi is not None:
                                    ref_dt = datetime.datetime.fromtimestamp(
                                        now_i / _NS_PER_SECOND, tz=zi
                                    ).replace(tzinfo=None)
                                else:
                                    ref_dt = datetime.datetime.fromtimestamp(
                                        now_i / _NS_PER_SECOND, tz=datetime.timezone.utc
                                    ).replace(tzinfo=None)
                                rule = _parse_rrule_obj(str(rrule_str), ref_dt)
                                nxt = rule.after(ref_dt)
                                if nxt is not None:
                                    dt_aware = (
                                        nxt.replace(tzinfo=zi)
                                        if zi is not None
                                        else nxt.replace(tzinfo=datetime.timezone.utc)
                                    )
                                    next_run = int(dt_aware.timestamp() * _NS_PER_SECOND)
                            except Exception:
                                next_run = None
                        if next_run is None:
                            new_active = 0

                    conn.execute(
                        "UPDATE automation SET is_active = ?, last_run_at = ?, next_run_at = ?, updated_at = ? "
                        "WHERE id = ?",
                        (new_active, now_i, next_run, now_i, row["id"]),
                    )
                    rec = _row_to_automation(row)
                    rec.is_active = bool(new_active)
                    rec.last_run_at = now_i
                    rec.next_run_at = next_run
                    rec.updated_at = now_i
                    rec.user_timezone = tz_name
                    claimed.append(rec)
                conn.commit()
                return claimed
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def claim_due(cls, now_ns: int, limit: int = 10) -> list[HostRecord]:
        return await asyncio.to_thread(cls._claim_due_sync, now_ns, limit)

    @classmethod
    async def has_inflight_run(cls, automation_id: str) -> bool:
        return await asyncio.to_thread(HostAutomationRuns._has_inflight_run_sync, automation_id)

    @staticmethod
    def _set_target_chat_id_sync(automation_id: str, chat_id: str) -> bool:
        if not automation_id:
            return False
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT data FROM automation WHERE id = ? LIMIT 1",
                    (automation_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return False
                data = _json_loads(row["data"], {})
                if not isinstance(data, dict):
                    data = {}
                target = data.get("target") if isinstance(data.get("target"), dict) else {"type": "chat"}
                target["chat_id"] = chat_id
                data["target"] = target
                conn.execute(
                    "UPDATE automation SET data = ?, updated_at = ? WHERE id = ?",
                    (_json_dumps(data), now_ns, automation_id),
                )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def set_target_chat_id(cls, automation_id: str, chat_id: str) -> bool:
        return await asyncio.to_thread(cls._set_target_chat_id_sync, automation_id, chat_id)

    @staticmethod
    def _pause_by_id_sync(automation_id: str, reason: Optional[str] = None) -> bool:
        if not automation_id:
            return False
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT meta FROM automation WHERE id = ? LIMIT 1",
                    (automation_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return False
                if reason is not None:
                    meta = _json_loads(row["meta"], {})
                    if not isinstance(meta, dict):
                        meta = {}
                    meta["pause_reason"] = reason
                    meta_sql = _json_dumps(meta)
                else:
                    meta_sql = row["meta"]
                conn.execute(
                    "UPDATE automation SET is_active = 0, meta = ?, updated_at = ? WHERE id = ?",
                    (meta_sql, now_ns, automation_id),
                )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def pause_by_id(cls, automation_id: str, *, reason: Optional[str] = None) -> bool:
        return await asyncio.to_thread(cls._pause_by_id_sync, automation_id, reason)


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


def _row_to_automation_run(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    rec = HostRecord(
        id=row["id"],
        automation_id=row["automation_id"],
        chat_id=row["chat_id"] if "chat_id" in keys else None,
        status=row["status"] if "status" in keys else "",
        error=row["error"] if "error" in keys else None,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
    )
    if "updated_at" in keys:
        rec.updated_at = int(row["updated_at"] or 0) if row["updated_at"] is not None else None
    return rec


class HostAutomationRuns:
    @staticmethod
    def _insert_sync(
        automation_id: str,
        status: str,
        chat_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> HostRecord:
        run_id = str(uuid.uuid4())
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            cols = _table_columns(conn, "automation_run")
            if "updated_at" in cols:
                conn.execute(
                    "INSERT INTO automation_run "
                    "(id, automation_id, chat_id, status, error, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (run_id, automation_id, chat_id, str(status), error, now_ns, now_ns),
                )
            else:
                conn.execute(
                    "INSERT INTO automation_run "
                    "(id, automation_id, chat_id, status, error, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (run_id, automation_id, chat_id, str(status), error, now_ns),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM automation_run WHERE id = ? LIMIT 1", (run_id,)).fetchone()
            return _row_to_automation_run(row)

    @classmethod
    async def insert(
        cls,
        automation_id: str,
        status: str,
        chat_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> HostRecord:
        return await asyncio.to_thread(cls._insert_sync, automation_id, status, chat_id, error)

    @staticmethod
    def _has_inflight_run_sync(automation_id: str) -> bool:
        if not automation_id:
            return False
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return False
                row = conn.execute(
                    "SELECT 1 FROM automation_run "
                    "WHERE automation_id = ? AND status IN ('queued', 'running') LIMIT 1",
                    (automation_id,),
                ).fetchone()
                return row is not None
        except FileNotFoundError:
            return False

    @classmethod
    async def has_inflight_run(cls, automation_id: str) -> bool:
        return await asyncio.to_thread(cls._has_inflight_run_sync, automation_id)

    @staticmethod
    def _update_status_sync(
        run_id: str,
        status: str,
        chat_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> Optional[HostRecord]:
        if not run_id:
            return None
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation_run"):
                return None
            updates: dict[str, Any] = {"status": str(status)}
            if chat_id is not None:
                updates["chat_id"] = chat_id
            if error is not None:
                updates["error"] = error
            if "updated_at" in _table_columns(conn, "automation_run"):
                updates["updated_at"] = int(time.time_ns())
            set_sql = ", ".join(f'"{k}" = ?' for k in updates)
            cur = conn.execute(
                f"UPDATE automation_run SET {set_sql} WHERE id = ?",
                [*updates.values(), run_id],
            )
            conn.commit()
            if not cur.rowcount:
                return None
            row = conn.execute("SELECT * FROM automation_run WHERE id = ? LIMIT 1", (run_id,)).fetchone()
            return _row_to_automation_run(row) if row is not None else None

    @classmethod
    async def update_status(
        cls,
        run_id: str,
        status: str,
        *,
        chat_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_status_sync, run_id, status, chat_id, error)

    @staticmethod
    def _get_next_queued_for_chat_sync(chat_id: str) -> Optional[HostRecord]:
        if not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return None
                row = conn.execute(
                    "SELECT * FROM automation_run "
                    "WHERE chat_id = ? AND status = 'queued' "
                    "ORDER BY created_at ASC LIMIT 1",
                    (chat_id,),
                ).fetchone()
                return _row_to_automation_run(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_next_queued_for_chat(cls, chat_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_next_queued_for_chat_sync, chat_id)

    @staticmethod
    def _list_queued_chat_ids_sync(limit: int = 50) -> list[str]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return []
                rows = conn.execute(
                    "SELECT chat_id FROM automation_run "
                    "WHERE status = 'queued' AND chat_id IS NOT NULL "
                    "GROUP BY chat_id ORDER BY MIN(created_at) ASC LIMIT ?",
                    (max(1, int(limit or 50)),),
                ).fetchall()
                return [str(r["chat_id"]) for r in rows if r["chat_id"]]
        except FileNotFoundError:
            return []

    @classmethod
    async def list_queued_chat_ids(cls, limit: int = 50) -> list[str]:
        return await asyncio.to_thread(cls._list_queued_chat_ids_sync, limit)

    @staticmethod
    def _fail_stale_inflight_on_startup_sync() -> int:
        now_ns = int(time.time_ns())
        try:
            with open_webui_db(readonly=False) as conn:
                if not _table_exists(conn, "automation_run"):
                    return 0
                has_updated = "updated_at" in _table_columns(conn, "automation_run")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if has_updated:
                        cur = conn.execute(
                            "UPDATE automation_run "
                            "SET status = 'error', error = 'Interrupted by server restart', updated_at = ? "
                            "WHERE status = 'running'",
                            (now_ns,),
                        )
                    else:
                        cur = conn.execute(
                            "UPDATE automation_run "
                            "SET status = 'error', error = 'Interrupted by server restart' "
                            "WHERE status = 'running'"
                        )
                    conn.commit()
                    return int(cur.rowcount or 0)
                except Exception:
                    conn.rollback()
                    raise
        except FileNotFoundError:
            return 0

    @classmethod
    async def fail_stale_inflight_on_startup(cls) -> int:
        return await asyncio.to_thread(cls._fail_stale_inflight_on_startup_sync)

    @staticmethod
    def _fail_queued_for_chat_sync(chat_id: str, error: str = "Target chat was deleted.") -> list[str]:
        if not chat_id:
            return []
        now_ns = int(time.time_ns())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation_run"):
                return []
            has_updated = "updated_at" in _table_columns(conn, "automation_run")
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT id FROM automation_run WHERE chat_id = ? AND status = 'queued'",
                    (chat_id,),
                ).fetchall()
                run_ids = [str(r["id"]) for r in rows]
                if run_ids:
                    if has_updated:
                        conn.execute(
                            "UPDATE automation_run SET status = 'error', error = ?, updated_at = ? "
                            "WHERE chat_id = ? AND status = 'queued'",
                            (error, now_ns, chat_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE automation_run SET status = 'error', error = ? "
                            "WHERE chat_id = ? AND status = 'queued'",
                            (error, chat_id),
                        )
                conn.commit()
                return run_ids
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def fail_queued_for_chat(
        cls,
        chat_id: str,
        error: str = "Target chat was deleted.",
    ) -> list[str]:
        return await asyncio.to_thread(cls._fail_queued_for_chat_sync, chat_id, error)

    @staticmethod
    def _get_latest_sync(automation_id: str) -> Optional[HostRecord]:
        if not automation_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return None
                row = conn.execute(
                    "SELECT * FROM automation_run WHERE automation_id = ? ORDER BY created_at DESC LIMIT 1",
                    (automation_id,),
                ).fetchone()
                return _row_to_automation_run(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_latest(cls, automation_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_latest_sync, automation_id)

    @staticmethod
    def _get_latest_batch_sync(automation_ids: list[str]) -> dict[str, HostRecord]:
        clean_ids = [str(aid) for aid in (automation_ids or []) if aid]
        if not clean_ids:
            return {}
        latest: dict[str, HostRecord] = {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start : start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM automation_run "
                        f"WHERE automation_id IN ({ph}) ORDER BY created_at DESC",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        aid = str(r["automation_id"])
                        if aid not in latest:
                            latest[aid] = _row_to_automation_run(r)
        except FileNotFoundError:
            return {}
        return latest

    @classmethod
    async def get_latest_batch(cls, automation_ids: list[str]) -> dict[str, HostRecord]:
        return await asyncio.to_thread(cls._get_latest_batch_sync, automation_ids)

    @staticmethod
    def _get_by_automation_sync(automation_id: str, skip: int = 0, limit: int = 50) -> list[HostRecord]:
        if not automation_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM automation_run WHERE automation_id = ? "
                    "ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (automation_id, max(1, int(limit or 50)), max(0, int(skip or 0))),
                ).fetchall()
                return [_row_to_automation_run(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_by_automation(
        cls,
        automation_id: str,
        skip: int = 0,
        limit: int = 50,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_by_automation_sync, automation_id, skip, limit)

    @staticmethod
    def _delete_by_automation_sync(automation_id: str) -> int:
        if not automation_id:
            return 0
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "automation_run"):
                return 0
            cur = conn.execute("DELETE FROM automation_run WHERE automation_id = ?", (automation_id,))
            conn.commit()
            return int(cur.rowcount or 0)

    @classmethod
    async def delete_by_automation(cls, automation_id: str) -> int:
        return await asyncio.to_thread(cls._delete_by_automation_sync, automation_id)

    @staticmethod
    def _get_runs_by_user_range_sync(
        user_id: str,
        start_ns: int,
        end_ns: int,
        limit: int = 500,
    ) -> list[tuple[HostRecord, HostRecord]]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "automation_run") or not _table_exists(conn, "automation"):
                    return []
                has_updated = "updated_at" in _table_columns(conn, "automation_run")
                r_updated_sql = ", r.updated_at AS _r_updated_at" if has_updated else ""
                rows = conn.execute(
                    f"SELECT r.id AS _r_id, r.automation_id AS _r_automation_id, "
                    f"r.chat_id AS _r_chat_id, r.status AS _r_status, r.error AS _r_error, "
                    f"r.created_at AS _r_created_at{r_updated_sql}, "
                    f"a.id AS _a_id, a.user_id AS _a_user_id, a.folder_id AS _a_folder_id, "
                    f"a.name AS _a_name, a.data AS _a_data, a.meta AS _a_meta, "
                    f"a.is_active AS _a_is_active, a.last_run_at AS _a_last_run_at, "
                    f"a.next_run_at AS _a_next_run_at, a.created_at AS _a_created_at, "
                    f"a.updated_at AS _a_updated_at "
                    f"FROM automation_run r "
                    f"JOIN automation a ON a.id = r.automation_id "
                    f"WHERE a.user_id = ? AND r.created_at >= ? AND r.created_at <= ? "
                    f"ORDER BY r.created_at DESC LIMIT ?",
                    (user_id, int(start_ns), int(end_ns), max(1, int(limit or 500))),
                ).fetchall()
                pairs: list[tuple[HostRecord, HostRecord]] = []
                for row in rows:
                    run_rec = HostRecord(
                        id=row["_r_id"],
                        automation_id=row["_r_automation_id"],
                        chat_id=row["_r_chat_id"],
                        status=row["_r_status"],
                        error=row["_r_error"],
                        created_at=int(row["_r_created_at"] or 0),
                    )
                    if has_updated:
                        run_rec.updated_at = (
                            int(row["_r_updated_at"] or 0) if row["_r_updated_at"] is not None else None
                        )
                    auto_rec = HostRecord(
                        id=row["_a_id"],
                        user_id=row["_a_user_id"],
                        folder_id=row["_a_folder_id"],
                        name=row["_a_name"],
                        data=_json_loads(row["_a_data"], {}),
                        meta=_json_loads(row["_a_meta"], None),
                        is_active=_to_bool(row["_a_is_active"], True),
                        last_run_at=int(row["_a_last_run_at"]) if row["_a_last_run_at"] is not None else None,
                        next_run_at=int(row["_a_next_run_at"]) if row["_a_next_run_at"] is not None else None,
                        created_at=int(row["_a_created_at"] or 0),
                        updated_at=int(row["_a_updated_at"] or 0),
                    )
                    pairs.append((run_rec, auto_rec))
                return pairs
        except FileNotFoundError:
            return []

    @classmethod
    async def get_runs_by_user_range(
        cls,
        user_id: str,
        start_ns: int,
        end_ns: int,
        limit: int = 500,
    ) -> list[tuple[HostRecord, HostRecord]]:
        return await asyncio.to_thread(cls._get_runs_by_user_range_sync, user_id, start_ns, end_ns, limit)


# =============================================================================
# DAO 7 : HostApiKeys
# =============================================================================


class HostApiKeys:
    @staticmethod
    def _get_user_by_api_key_sync(api_key: str) -> Optional[HostRecord]:
        if not api_key:
            return None
        now = int(time.time())
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "api_key") or not _table_exists(conn, "user"):
                    return None
                row = conn.execute(
                    'SELECT u.* FROM "user" u JOIN api_key k ON u.id = k.user_id '
                    "WHERE k.key = ? AND (k.expires_at IS NULL OR k.expires_at > ?) LIMIT 1",
                    (api_key, now),
                ).fetchone()
                return _row_to_user(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_user_by_api_key(cls, api_key: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_user_by_api_key_sync, api_key)

    @staticmethod
    def _get_user_api_key_by_id_sync(user_id: str) -> Optional[str]:
        if not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "api_key"):
                    return None
                row = conn.execute(
                    "SELECT key FROM api_key WHERE user_id = ? LIMIT 1",
                    (user_id,),
                ).fetchone()
                return str(row["key"]) if row is not None and row["key"] else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_user_api_key_by_id(cls, user_id: str) -> Optional[str]:
        return await asyncio.to_thread(cls._get_user_api_key_by_id_sync, user_id)

    @staticmethod
    def _update_user_api_key_by_id_sync(user_id: str, api_key: str) -> bool:
        if not user_id or not api_key:
            return False
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "api_key"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM api_key WHERE user_id = ?", (user_id,))
                conn.execute(
                    "INSERT INTO api_key "
                    "(id, user_id, key, data, expires_at, last_used_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, NULL, NULL, NULL, ?, ?)",
                    (f"key_{user_id}", user_id, api_key, now, now),
                )
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                conn.rollback()
                return False
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_user_api_key_by_id(cls, user_id: str, api_key: str) -> bool:
        return await asyncio.to_thread(cls._update_user_api_key_by_id_sync, user_id, api_key)

    @staticmethod
    def _delete_user_api_key_by_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "api_key"):
                return False
            cur = conn.execute("DELETE FROM api_key WHERE user_id = ?", (user_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_user_api_key_by_id(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_user_api_key_by_id_sync, user_id)

    @staticmethod
    def _touch_api_key_last_used_sync(api_key: str) -> None:
        if not api_key:
            return
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "api_key"):
                return
            conn.execute(
                "UPDATE api_key SET last_used_at = ?, updated_at = ? WHERE key = ?",
                (now, now, api_key),
            )
            conn.commit()

    @classmethod
    async def touch_api_key_last_used(cls, api_key: str) -> None:
        await asyncio.to_thread(cls._touch_api_key_last_used_sync, api_key)


# =============================================================================
# DAO 8 : HostAuthSessions
# =============================================================================

_UNSET: Any = object()


def _row_to_auth_session(row: sqlite3.Row) -> HostRecord:
    data = _json_loads(row["data"], {})
    if not isinstance(data, dict):
        data = {}
    return HostRecord(
        id=str(row["id"]),
        user_id=row["user_id"],
        refresh_token_id=row["refresh_token_id"],
        data=data,
        created_at=int(row["created_at"] or 0),
        updated_at=int(row["updated_at"] or 0),
        expires_at=int(row["expires_at"] or 0),
    )


class HostAuthSessions:
    _UPDATABLE_COLUMNS = frozenset({"user_id", "refresh_token_id", "data", "expires_at", "updated_at"})

    @staticmethod
    def _get_sync(session_id: str) -> Optional[HostRecord]:
        if not session_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "auth_session"):
                    return None
                row = conn.execute(
                    "SELECT * FROM auth_session WHERE id = ? LIMIT 1",
                    (session_id,),
                ).fetchone()
                return _row_to_auth_session(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get(cls, session_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_sync, session_id)

    @staticmethod
    def _create_sync(
        user_id: Optional[str],
        expires_at: int,
        data: dict[str, Any],
        refresh_token_id: Optional[str] = None,
    ) -> HostRecord:
        now = int(time.time())
        sid = str(uuid.uuid4())
        payload = data if isinstance(data, dict) else {}
        with open_webui_db(readonly=False) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM auth_session WHERE expires_at <= ?", (now,))
                conn.execute(
                    "INSERT INTO auth_session "
                    "(id, user_id, refresh_token_id, data, created_at, updated_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (sid, user_id, refresh_token_id, _json_dumps(payload), now, now, int(expires_at)),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return HostRecord(
            id=sid,
            user_id=user_id,
            refresh_token_id=refresh_token_id,
            data=copy.deepcopy(payload),
            created_at=now,
            updated_at=now,
            expires_at=int(expires_at),
        )

    @classmethod
    async def create(
        cls,
        *,
        user_id: Optional[str],
        expires_at: int,
        data: dict[str, Any],
        refresh_token_id: Optional[str] = None,
    ) -> HostRecord:
        return await asyncio.to_thread(cls._create_sync, user_id, expires_at, data, refresh_token_id)

    @classmethod
    def _change_sync(
        cls,
        session_id: str,
        expected_refresh_token_id: Any,
        expected_user_id: Any,
        values: dict[str, Any],
    ) -> bool:
        if not session_id:
            return False
        updates: dict[str, Any] = {}
        for k, v in (values or {}).items():
            if k not in cls._UPDATABLE_COLUMNS:
                raise ValueError(f"Unsupported auth_session column: {k}")
            updates[k] = _json_dumps(v) if k == "data" and not isinstance(v, str) else v
        if "updated_at" not in updates:
            updates["updated_at"] = int(time.time())
        set_sql = ", ".join(f'"{k}" = ?' for k in updates)
        params: list[Any] = list(updates.values())
        where_clauses = ["id = ?"]
        params.append(session_id)
        if expected_refresh_token_id is not _UNSET:
            where_clauses.append("refresh_token_id IS ?")
            params.append(expected_refresh_token_id)
        if expected_user_id is not _UNSET:
            where_clauses.append("user_id IS ?")
            params.append(expected_user_id)
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth_session"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    f"UPDATE auth_session SET {set_sql} WHERE {' AND '.join(where_clauses)}",
                    params,
                )
                conn.commit()
                return cur.rowcount == 1
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def change(
        cls,
        session_id: str,
        *,
        expected_refresh_token_id: Any = _UNSET,
        expected_user_id: Any = _UNSET,
        **values: Any,
    ) -> bool:
        return await asyncio.to_thread(
            cls._change_sync,
            session_id,
            expected_refresh_token_id,
            expected_user_id,
            values,
        )

    @staticmethod
    def _revoke_sync(session_id: str, user_id: str) -> bool:
        if not session_id or not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "auth_session"):
                return False
            cur = conn.execute(
                "DELETE FROM auth_session WHERE id = ? AND user_id = ?",
                (session_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def revoke(cls, session_id: str, user_id: str) -> bool:
        return await asyncio.to_thread(cls._revoke_sync, session_id, user_id)

    @staticmethod
    def _list_sync(user_id: str) -> list[dict[str, Any]]:
        if not user_id:
            return []
        now = int(time.time())
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "auth_session"):
                    return []
                rows = conn.execute(
                    "SELECT id, data, created_at, updated_at, expires_at "
                    "FROM auth_session "
                    "WHERE user_id = ? AND refresh_token_id IS NOT NULL AND expires_at > ? "
                    "ORDER BY created_at DESC",
                    (user_id, now),
                ).fetchall()
                items: list[dict[str, Any]] = []
                for r in rows:
                    data = _json_loads(r["data"], {})
                    name = data.get("name") if isinstance(data, dict) else None
                    items.append(
                        {
                            "id": str(r["id"]),
                            "created_at": int(r["created_at"] or 0),
                            "updated_at": int(r["updated_at"] or 0),
                            "expires_at": int(r["expires_at"] or 0),
                            "name": name,
                        }
                    )
                return items
        except FileNotFoundError:
            return []

    @classmethod
    async def list(cls, user_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(cls._list_sync, user_id)


# =============================================================================
# DAO 9 : HostOAuthSessions
# =============================================================================


def _get_oauth_fernet() -> Any:
    if _Fernet is None:
        raise RuntimeError("cryptography.fernet is required for OAuth session encryption")
    raw_key = (
        os.environ.get("OAUTH_SESSION_TOKEN_ENCRYPTION_KEY")
        or os.environ.get("WEBUI_SECRET_KEY")
        or ""
    )
    if not raw_key:
        raise RuntimeError("OAUTH_SESSION_TOKEN_ENCRYPTION_KEY or WEBUI_SECRET_KEY must be configured")
    if len(raw_key) != 44:
        key_bytes = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
    else:
        key_bytes = raw_key.encode("utf-8")
    return _Fernet(key_bytes)


def _encrypt_oauth_token(token: dict[str, Any]) -> str:
    fernet = _get_oauth_fernet()
    raw = _json_dumps(token).encode("utf-8")
    return str(fernet.encrypt(raw).decode("utf-8"))


def _decrypt_oauth_token(raw: str) -> dict[str, Any]:
    fernet = _get_oauth_fernet()
    decrypted = fernet.decrypt(raw.encode("utf-8")).decode("utf-8")
    parsed = json.loads(decrypted)
    if not isinstance(parsed, dict):
        raise ValueError("Decrypted OAuth token payload must be a JSON object")
    return parsed


def _row_to_oauth_session(row: sqlite3.Row) -> HostRecord:
    return HostRecord(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        provider=str(row["provider"]),
        token=_decrypt_oauth_token(str(row["token"])),
        expires_at=int(row["expires_at"] or 0),
        created_at=int(row["created_at"] or 0),
        updated_at=int(row["updated_at"] or 0),
    )


class HostOAuthSessions:
    @staticmethod
    def _create_session_sync(user_id: str, provider: str, token: dict[str, Any]) -> Optional[HostRecord]:
        if not user_id or not provider or not isinstance(token, dict):
            return None
        now = int(time.time())
        expires_at = int(token.get("expires_at") or (now + 3600))
        sid = str(uuid.uuid4())
        encrypted = _encrypt_oauth_token(token)
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "oauth_session"):
                return None
            conn.execute(
                "INSERT INTO oauth_session "
                "(id, user_id, provider, token, expires_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, user_id, provider, encrypted, expires_at, now, now),
            )
            conn.commit()
        return HostRecord(
            id=sid,
            user_id=user_id,
            provider=provider,
            token=copy.deepcopy(token),
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )

    @classmethod
    async def create_session(cls, user_id: str, provider: str, token: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._create_session_sync, user_id, provider, token)

    @staticmethod
    def _get_session_by_id_sync(session_id: str) -> Optional[HostRecord]:
        if not session_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "oauth_session"):
                    return None
                row = conn.execute(
                    "SELECT * FROM oauth_session WHERE id = ? LIMIT 1",
                    (session_id,),
                ).fetchone()
                return _row_to_oauth_session(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_session_by_id(cls, session_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_session_by_id_sync, session_id)

    @staticmethod
    def _get_session_by_id_and_user_id_sync(session_id: str, user_id: str) -> Optional[HostRecord]:
        if not session_id or not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "oauth_session"):
                    return None
                row = conn.execute(
                    "SELECT * FROM oauth_session WHERE id = ? AND user_id = ? LIMIT 1",
                    (session_id, user_id),
                ).fetchone()
                return _row_to_oauth_session(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_session_by_id_and_user_id(cls, session_id: str, user_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_session_by_id_and_user_id_sync, session_id, user_id)

    @staticmethod
    def _get_session_by_provider_and_user_id_sync(provider: str, user_id: str) -> Optional[HostRecord]:
        if not provider or not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "oauth_session"):
                    return None
                row = conn.execute(
                    "SELECT * FROM oauth_session WHERE provider = ? AND user_id = ? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (provider, user_id),
                ).fetchone()
                return _row_to_oauth_session(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_session_by_provider_and_user_id(cls, provider: str, user_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_session_by_provider_and_user_id_sync, provider, user_id)

    @staticmethod
    def _get_sessions_by_user_id_sync(user_id: str) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=False) as conn:
                if not _table_exists(conn, "oauth_session"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM oauth_session WHERE user_id = ? ORDER BY created_at DESC",
                    (user_id,),
                ).fetchall()
                valid: list[HostRecord] = []
                corrupted_ids: list[str] = []
                for row in rows:
                    try:
                        valid.append(_row_to_oauth_session(row))
                    except (_FernetInvalidToken, ValueError, json.JSONDecodeError) as exc:
                        sid = str(row["id"])
                        corrupted_ids.append(sid)
                        log.warning("Purged corrupted oauth_session %s for user %s: %s", sid, user_id, exc)
                if corrupted_ids:
                    for sid in corrupted_ids:
                        conn.execute("DELETE FROM oauth_session WHERE id = ?", (sid,))
                    conn.commit()
                return valid
        except FileNotFoundError:
            return []

    @classmethod
    async def get_sessions_by_user_id(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_sessions_by_user_id_sync, user_id)

    @staticmethod
    def _update_session_by_id_sync(session_id: str, token: dict[str, Any]) -> Optional[HostRecord]:
        if not session_id or not isinstance(token, dict):
            return None
        now = int(time.time())
        expires_at = int(token.get("expires_at") or (now + 3600))
        encrypted = _encrypt_oauth_token(token)
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "oauth_session"):
                return None
            cur = conn.execute(
                "UPDATE oauth_session SET token = ?, expires_at = ?, updated_at = ? WHERE id = ?",
                (encrypted, expires_at, now, session_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return None
            conn.commit()
            row = conn.execute("SELECT * FROM oauth_session WHERE id = ? LIMIT 1", (session_id,)).fetchone()
            return _row_to_oauth_session(row) if row is not None else None

    @classmethod
    async def update_session_by_id(cls, session_id: str, token: dict[str, Any]) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_session_by_id_sync, session_id, token)

    @staticmethod
    def _delete_session_by_id_sync(session_id: str) -> bool:
        if not session_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "oauth_session"):
                return False
            cur = conn.execute("DELETE FROM oauth_session WHERE id = ?", (session_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_session_by_id(cls, session_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_session_by_id_sync, session_id)

    @staticmethod
    def _delete_sessions_by_user_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "oauth_session"):
                return False
            cur = conn.execute("DELETE FROM oauth_session WHERE user_id = ?", (user_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_sessions_by_user_id(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_sessions_by_user_id_sync, user_id)

    @staticmethod
    def _delete_sessions_by_user_id_and_provider_sync(user_id: str, provider: str) -> bool:
        if not user_id or not provider:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "oauth_session"):
                return False
            cur = conn.execute(
                "DELETE FROM oauth_session WHERE user_id = ? AND provider = ?",
                (user_id, provider),
            )
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_sessions_by_user_id_and_provider(cls, user_id: str, provider: str) -> bool:
        return await asyncio.to_thread(cls._delete_sessions_by_user_id_and_provider_sync, user_id, provider)

    @staticmethod
    def _delete_sessions_by_provider_sync(provider: str) -> bool:
        if not provider:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "oauth_session"):
                return False
            cur = conn.execute("DELETE FROM oauth_session WHERE provider = ?", (provider,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_sessions_by_provider(cls, provider: str) -> bool:
        return await asyncio.to_thread(cls._delete_sessions_by_provider_sync, provider)


# =============================================================================
# DAO 10 : HostFiles
# =============================================================================


def _sanitize_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if callable(value):
        return None
    if isinstance(value, HostRecord):
        return _sanitize_json_value(value.model_dump())
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if callable(v):
                continue
            sv = _sanitize_json_value(v)
            if sv is None and v is not None and not isinstance(v, float):
                continue
            cleaned[str(k)] = sv
        return cleaned
    if isinstance(value, (list, tuple)):
        out: list[Any] = []
        for item in value:
            if callable(item):
                continue
            si = _sanitize_json_value(item)
            if si is None and item is not None and not isinstance(item, float):
                continue
            out.append(si)
        return out
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return None


def _sanitize_metadata(meta: Any) -> dict[str, Any]:
    if isinstance(meta, HostRecord):
        meta = meta.model_dump()
    if not isinstance(meta, dict):
        return {}
    cleaned = _sanitize_json_value(meta)
    return cleaned if isinstance(cleaned, dict) else {}


def _sanitize_file_meta(meta: Any) -> dict[str, Any]:
    cleaned = _sanitize_metadata(meta)
    if "content_type" in cleaned:
        ct = cleaned["content_type"]
        if isinstance(ct, list):
            first_str = next((item for item in ct if isinstance(item, str) and item.strip()), None)
            cleaned["content_type"] = first_str
        elif ct is not None and not isinstance(ct, str):
            cleaned["content_type"] = None
    return cleaned


def _glob_to_like_pattern(glob: str) -> str:
    escaped = _escape_like_literal(glob)
    return escaped.replace("*", "%").replace("?", "_")


def _row_to_file(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    raw_data = _json_loads(row["data"], {}) if "data" in keys else None
    raw_meta = _sanitize_file_meta(_json_loads(row["meta"], {})) if "meta" in keys else {}
    return HostRecord(
        id=str(row["id"]),
        user_id=row["user_id"] if "user_id" in keys else None,
        hash=row["hash"] if "hash" in keys else None,
        filename=row["filename"] if "filename" in keys else None,
        path=row["path"] if "path" in keys else None,
        data=raw_data if isinstance(raw_data, dict) else ({} if "data" in keys else None),
        meta=raw_meta,
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


def _row_to_file_metadata(row: sqlite3.Row) -> HostRecord:
    keys = set(row.keys())
    return HostRecord(
        id=str(row["id"]),
        hash=row["hash"] if "hash" in keys else None,
        meta=_sanitize_file_meta(_json_loads(row["meta"], {})) if "meta" in keys else {},
        created_at=int(row["created_at"] or 0) if "created_at" in keys else 0,
        updated_at=int(row["updated_at"] or 0) if "updated_at" in keys else 0,
    )


class HostFiles:
    @staticmethod
    def _insert_new_file_sync(user_id: str, form_data: dict[str, Any] | HostRecord) -> Optional[HostRecord]:
        payload = form_data.model_dump() if isinstance(form_data, HostRecord) else dict(form_data or {})
        file_id = str(payload.get("id") or uuid.uuid4())
        now = int(time.time())
        clean_data = _sanitize_metadata(payload.get("data"))
        clean_meta = _sanitize_file_meta(payload.get("meta"))
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "file"):
                return None
            try:
                conn.execute(
                    "INSERT INTO file "
                    "(id, user_id, hash, filename, path, data, meta, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        file_id,
                        user_id,
                        payload.get("hash"),
                        payload.get("filename"),
                        payload.get("path"),
                        _json_dumps(clean_data),
                        _json_dumps(clean_meta),
                        now,
                        now,
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            row = conn.execute("SELECT * FROM file WHERE id = ? LIMIT 1", (file_id,)).fetchone()
            return _row_to_file(row) if row is not None else None

    @classmethod
    async def insert_new_file(cls, user_id: str, form_data: dict[str, Any] | HostRecord) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_file_sync, user_id, form_data)

    @staticmethod
    def _get_file_by_id_sync(file_id: str) -> Optional[HostRecord]:
        if not file_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return None
                row = conn.execute("SELECT * FROM file WHERE id = ? LIMIT 1", (file_id,)).fetchone()
                return _row_to_file(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_file_by_id(cls, file_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_file_by_id_sync, file_id)

    @staticmethod
    def _get_file_by_id_and_user_id_sync(file_id: str, user_id: str) -> Optional[HostRecord]:
        if not file_id or not user_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return None
                row = conn.execute(
                    "SELECT * FROM file WHERE id = ? AND user_id = ? LIMIT 1",
                    (file_id, user_id),
                ).fetchone()
                return _row_to_file(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_file_by_id_and_user_id(cls, file_id: str, user_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_file_by_id_and_user_id_sync, file_id, user_id)

    @staticmethod
    def _get_file_metadata_by_id_sync(file_id: str) -> Optional[HostRecord]:
        if not file_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return None
                row = conn.execute(
                    "SELECT id, hash, meta, created_at, updated_at FROM file WHERE id = ? LIMIT 1",
                    (file_id,),
                ).fetchone()
                return _row_to_file_metadata(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_file_metadata_by_id(cls, file_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_file_metadata_by_id_sync, file_id)

    @staticmethod
    def _get_files_sync() -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return []
                rows = conn.execute("SELECT * FROM file ORDER BY updated_at DESC, id DESC").fetchall()
                return [_row_to_file(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_files(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_files_sync)

    @staticmethod
    def _count_files_by_user_id_sync(user_id: Optional[str] = None) -> int:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return 0
                if user_id:
                    row = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM file WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()
                else:
                    row = conn.execute("SELECT COUNT(*) AS cnt FROM file").fetchone()
                return int(row["cnt"]) if row is not None else 0
        except FileNotFoundError:
            return 0

    @classmethod
    async def count_files_by_user_id(cls, user_id: Optional[str] = None) -> int:
        return await asyncio.to_thread(cls._count_files_by_user_id_sync, user_id)

    @staticmethod
    def _get_files_by_ids_sync(ids: list[str]) -> list[HostRecord]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (ids or []) if fid))
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return []
                out: list[HostRecord] = []
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(f"SELECT * FROM file WHERE id IN ({ph})", chunk).fetchall()
                    out.extend(_row_to_file(r) for r in rows)
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_files_by_ids(cls, ids: list[str]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_files_by_ids_sync, ids)

    @staticmethod
    def _get_owner_ids_by_file_ids_sync(file_ids: list[str]) -> dict[str, str]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (file_ids or []) if fid))
        if not clean_ids:
            return {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return {}
                out: dict[str, str] = {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT id, user_id FROM file WHERE id IN ({ph})",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        if r["user_id"] is not None:
                            out[str(r["id"])] = str(r["user_id"])
                return out
        except FileNotFoundError:
            return {}

    @classmethod
    async def get_owner_ids_by_file_ids(cls, file_ids: list[str]) -> dict[str, str]:
        return await asyncio.to_thread(cls._get_owner_ids_by_file_ids_sync, file_ids)

    @staticmethod
    def _get_file_link_infos_by_ids_sync(file_ids: list[str]) -> dict[str, HostRecord]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (file_ids or []) if fid))
        if not clean_ids:
            return {}
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return {}
                out: dict[str, HostRecord] = {}
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT id, user_id, path, filename, meta FROM file WHERE id IN ({ph})",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        fid = str(r["id"])
                        out[fid] = HostRecord(
                            id=fid,
                            user_id=r["user_id"],
                            path=r["path"],
                            filename=r["filename"],
                            meta=_sanitize_file_meta(_json_loads(r["meta"], {})),
                        )
                return out
        except FileNotFoundError:
            return {}

    @classmethod
    async def get_file_link_infos_by_ids(cls, file_ids: list[str]) -> dict[str, HostRecord]:
        return await asyncio.to_thread(cls._get_file_link_infos_by_ids_sync, file_ids)

    @staticmethod
    def _get_file_metadatas_by_ids_sync(ids: list[str]) -> list[HostRecord]:
        clean_ids = list(dict.fromkeys(str(fid) for fid in (ids or []) if fid))
        if not clean_ids:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return []
                out: list[HostRecord] = []
                for start in range(0, len(clean_ids), 500):
                    chunk = clean_ids[start:start + 500]
                    ph = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT id, hash, meta, created_at, updated_at FROM file WHERE id IN ({ph})",
                        chunk,
                    ).fetchall()
                    out.extend(_row_to_file_metadata(r) for r in rows)
                return out
        except FileNotFoundError:
            return []

    @classmethod
    async def get_file_metadatas_by_ids(cls, ids: list[str]) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_file_metadatas_by_ids_sync, ids)

    @staticmethod
    def _get_files_by_user_id_sync(user_id: str) -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM file WHERE user_id = ? ORDER BY updated_at DESC, id DESC",
                    (user_id,),
                ).fetchall()
                return [_row_to_file(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_files_by_user_id(cls, user_id: str) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_files_by_user_id_sync, user_id)

    @staticmethod
    def _get_file_list_sync(
        user_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
        content: bool = True,
    ) -> HostRecord:
        cols_sql = "*" if content else "id, user_id, hash, filename, meta, created_at, updated_at"
        where_sql = "WHERE user_id = ?" if user_id else ""
        params: list[Any] = [user_id] if user_id else []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return HostRecord(items=[], total=0)
                total_row = conn.execute(f"SELECT COUNT(*) AS cnt FROM file {where_sql}", params).fetchone()
                total = int(total_row["cnt"]) if total_row is not None else 0
                rows = conn.execute(
                    f"SELECT {cols_sql} FROM file {where_sql} "
                    "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
                    [*params, max(0, int(limit)), max(0, int(skip))],
                ).fetchall()
                return HostRecord(items=[_row_to_file(r) for r in rows], total=total)
        except FileNotFoundError:
            return HostRecord(items=[], total=0)

    @classmethod
    async def get_file_list(
        cls,
        user_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
        content: bool = True,
    ) -> HostRecord:
        return await asyncio.to_thread(cls._get_file_list_sync, user_id, skip, limit, content)

    @staticmethod
    def _search_files_sync(
        user_id: Optional[str] = None,
        filename: str = "*",
        skip: int = 0,
        limit: int = 100,
        content: bool = True,
    ) -> list[HostRecord]:
        cols_sql = "*" if content else "id, user_id, hash, filename, meta, created_at, updated_at"
        clauses: list[str] = []
        params: list[Any] = []
        if user_id:
            clauses.append("user_id = ?")
            params.append(user_id)
        pattern = _glob_to_like_pattern(str(filename or "*"))
        if pattern != "%":
            clauses.append("LOWER(filename) LIKE LOWER(?) ESCAPE '\\'")
            params.append(pattern)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "file"):
                    return []
                rows = conn.execute(
                    f"SELECT {cols_sql} FROM file {where_sql} "
                    "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    [*params, max(0, int(limit)), max(0, int(skip))],
                ).fetchall()
                return [_row_to_file(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def search_files(
        cls,
        user_id: Optional[str] = None,
        filename: str = "*",
        skip: int = 0,
        limit: int = 100,
        content: bool = True,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._search_files_sync, user_id, filename, skip, limit, content)

    @staticmethod
    def _update_file_by_id_sync(
        file_id: str,
        file_hash: Any = _UNSET,
        data: Optional[dict[str, Any]] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> Optional[HostRecord]:
        if not file_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "file"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM file WHERE id = ? LIMIT 1", (file_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                updates: dict[str, Any] = {"updated_at": now}
                if file_hash is not _UNSET:
                    updates["hash"] = file_hash
                if data is not None:
                    cur_data = _json_loads(row["data"], {})
                    if not isinstance(cur_data, dict):
                        cur_data = {}
                    merged_data = {**cur_data, **_sanitize_metadata(data)}
                    updates["data"] = _json_dumps(merged_data)
                if meta is not None:
                    cur_meta = _json_loads(row["meta"], {})
                    if not isinstance(cur_meta, dict):
                        cur_meta = {}
                    merged_meta = _sanitize_file_meta({**cur_meta, **meta})
                    updates["meta"] = _json_dumps(merged_meta)
                set_sql = ", ".join(f'"{k}" = ?' for k in updates)
                conn.execute(
                    f"UPDATE file SET {set_sql} WHERE id = ?",
                    [*updates.values(), file_id],
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM file WHERE id = ? LIMIT 1", (file_id,)).fetchone()
                return _row_to_file(updated) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_file_by_id(
        cls,
        file_id: str,
        *,
        hash: Any = _UNSET,
        data: Optional[dict[str, Any]] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_file_by_id_sync, file_id, hash, data, meta)

    @classmethod
    async def update_file_hash_by_id(cls, file_id: str, file_hash: Optional[str]) -> Optional[HostRecord]:
        return await cls.update_file_by_id(file_id, hash=file_hash)

    @classmethod
    async def update_file_data_by_id(cls, file_id: str, data: dict[str, Any]) -> Optional[HostRecord]:
        return await cls.update_file_by_id(file_id, data=data)

    @classmethod
    async def update_file_metadata_by_id(cls, file_id: str, meta: dict[str, Any]) -> Optional[HostRecord]:
        return await cls.update_file_by_id(file_id, meta=meta)

    @staticmethod
    def _update_file_name_by_id_sync(file_id: str, name: str) -> Optional[HostRecord]:
        if not file_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "file"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT meta FROM file WHERE id = ? LIMIT 1", (file_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                cur_meta = _json_loads(row["meta"], {})
                if not isinstance(cur_meta, dict):
                    cur_meta = {}
                cur_meta["name"] = name
                clean_meta = _sanitize_file_meta(cur_meta)
                conn.execute(
                    "UPDATE file SET filename = ?, meta = ?, updated_at = ? WHERE id = ?",
                    (name, _json_dumps(clean_meta), now, file_id),
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM file WHERE id = ? LIMIT 1", (file_id,)).fetchone()
                return _row_to_file(updated) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_file_name_by_id(cls, file_id: str, name: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_file_name_by_id_sync, file_id, name)

    @staticmethod
    def _delete_file_by_id_sync(file_id: str) -> bool:
        if not file_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "file"):
                return False
            cur = conn.execute("DELETE FROM file WHERE id = ?", (file_id,))
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def delete_file_by_id(cls, file_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_file_by_id_sync, file_id)

    @staticmethod
    def _delete_all_files_sync() -> bool:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "file"):
                return False
            conn.execute("DELETE FROM file")
            conn.commit()
            return True

    @classmethod
    async def delete_all_files(cls) -> bool:
        return await asyncio.to_thread(cls._delete_all_files_sync)


# =============================================================================
# DAO 11 : HostChatViews
# =============================================================================

_LEGACY_PRUNED_CHAT_VIEW_KINDS = frozenset({"comments", "echo-vault"})
_ALLOWED_CHAT_VIEW_KINDS = frozenset(
    {
        "chat",
        "files",
        "file",
        "terminal",
        "browser",
        "desktop",
        "side",
        "preview",
        "voice",
        "echo-cognition",
        "echo-codex",
        "echo-canvas",
        "echo-browser",
        "echo-desktop",
        "echo-sftp",
        "echo-side-chat",
    }
)


def _assert_no_object_cycles(obj: Any, active: Optional[set[int]] = None) -> None:
    if not isinstance(obj, (dict, list, tuple)):
        return
    if active is None:
        active = set()
    oid = id(obj)
    if oid in active:
        raise ValueError("Cycle detected in chat view state")
    active.add(oid)
    try:
        if isinstance(obj, dict):
            for v in obj.values():
                _assert_no_object_cycles(v, active)
        else:
            for item in obj:
                _assert_no_object_cycles(item, active)
    finally:
        active.remove(oid)


def _contract_layout_node(node: Any, valid_group_ids: set[str]) -> Optional[dict[str, Any]]:
    if not isinstance(node, dict):
        return None
    ntype = node.get("type")
    if ntype == "group":
        gid = node.get("groupId")
        if isinstance(gid, str) and gid in valid_group_ids:
            return node
        return None
    if ntype == "split":
        if "children" in node and isinstance(node["children"], list) and len(node["children"]) == 2:
            left = _contract_layout_node(node["children"][0], valid_group_ids)
            right = _contract_layout_node(node["children"][1], valid_group_ids)
            if left is None and right is None:
                return None
            if left is None:
                return right
            if right is None:
                return left
            node["children"] = [left, right]
            return node
        if "first" in node and "second" in node:
            left = _contract_layout_node(node["first"], valid_group_ids)
            right = _contract_layout_node(node["second"], valid_group_ids)
            if left is None and right is None:
                return None
            if left is None:
                return right
            if right is None:
                return left
            node["first"] = left
            node["second"] = right
            return node
    return node


def _prune_legacy_chat_view_state(state: dict[str, Any]) -> dict[str, Any]:
    _assert_no_object_cycles(state)
    cloned = copy.deepcopy(state)
    if not isinstance(cloned, dict):
        return cloned
    panels = cloned.get("panels")
    if not isinstance(panels, dict):
        return cloned
    tabs = panels.get("tabs")
    groups = panels.get("groups")
    history = panels.get("history")
    if not isinstance(tabs, list) or not isinstance(groups, list):
        return cloned

    removed_tab_ids: set[str] = set()
    kept_tabs: list[Any] = []
    for tab in tabs:
        if isinstance(tab, dict) and tab.get("kind") in _LEGACY_PRUNED_CHAT_VIEW_KINDS:
            tid = tab.get("id")
            if isinstance(tid, str):
                removed_tab_ids.add(tid)
            continue
        kept_tabs.append(tab)

    if not removed_tab_ids:
        return cloned

    panels["tabs"] = kept_tabs
    if isinstance(history, list):
        panels["history"] = [tid for tid in history if tid not in removed_tab_ids]
        history_list = panels["history"]
    else:
        history_list = []

    for grp in groups:
        if isinstance(grp, dict) and isinstance(grp.get("tabIds"), list):
            grp["tabIds"] = [tid for tid in grp["tabIds"] if tid not in removed_tab_ids]

    non_empty_groups = [
        g for g in groups if isinstance(g, dict) and isinstance(g.get("tabIds"), list) and len(g["tabIds"]) > 0
    ]
    if non_empty_groups:
        panels["groups"] = non_empty_groups
    elif groups:
        active_gid = panels.get("activeGroupId")
        kept = next((g for g in groups if isinstance(g, dict) and g.get("id") == active_gid), groups[0])
        panels["groups"] = [kept]

    valid_group_ids = {
        str(g["id"]) for g in panels["groups"] if isinstance(g, dict) and isinstance(g.get("id"), str)
    }
    if panels.get("activeGroupId") not in valid_group_ids and panels["groups"]:
        first_grp = panels["groups"][0]
        if isinstance(first_grp, dict) and isinstance(first_grp.get("id"), str):
            panels["activeGroupId"] = first_grp["id"]

    if isinstance(panels.get("layout"), dict):
        contracted = _contract_layout_node(panels["layout"], valid_group_ids)
        if contracted is not None:
            panels["layout"] = contracted

    for grp in panels["groups"]:
        if not isinstance(grp, dict):
            continue
        tab_ids = grp.get("tabIds") if isinstance(grp.get("tabIds"), list) else []
        tab_id_set = set(tab_ids)
        cur_active = grp.get("activeId")
        if cur_active in tab_id_set:
            continue
        fallback = next((tid for tid in reversed(history_list) if tid in tab_id_set), None)
        if fallback is None:
            fallback = tab_ids[0] if tab_ids else ""
        grp["activeId"] = fallback

    active_group = next(
        (g for g in panels["groups"] if isinstance(g, dict) and g.get("id") == panels.get("activeGroupId")),
        None,
    )
    if isinstance(active_group, dict):
        panels["activeId"] = active_group.get("activeId", "")
    return cloned


def validate_chat_view_state(state: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(state, dict):
        raise ValueError("Chat view state must be a dict")
    _assert_no_object_cycles(state)
    pruned = _prune_legacy_chat_view_state(state)

    sv = pruned.get("schemaVersion")
    if isinstance(sv, bool) or sv != 1:
        raise ValueError("schemaVersion must be 1")

    sel_term = pruned.get("selectedTerminalId")
    if sel_term is not None and not isinstance(sel_term, str):
        raise ValueError("selectedTerminalId must be a string or None")

    panels = pruned.get("panels")
    if not isinstance(panels, dict):
        raise ValueError("panels must be a dict")

    tabs = panels.get("tabs")
    groups = panels.get("groups")
    history = panels.get("history")
    active_group_id = panels.get("activeGroupId")
    panels_active_id = panels.get("activeId")
    layout = panels.get("layout")

    if not isinstance(tabs, list):
        raise ValueError("panels.tabs must be a list")
    if not isinstance(groups, list) or not groups:
        raise ValueError("panels.groups must be a non-empty list")
    if not isinstance(history, list):
        raise ValueError("panels.history must be a list")
    if not isinstance(active_group_id, str) or not active_group_id:
        raise ValueError("panels.activeGroupId must be a non-empty string")
    if not isinstance(panels_active_id, str):
        raise ValueError("panels.activeId must be a string")
    if not isinstance(layout, dict):
        raise ValueError("panels.layout must be a dict")

    tab_ids: set[str] = set()
    for tab in tabs:
        if not isinstance(tab, dict):
            raise ValueError("Each tab must be a dict")
        tid = tab.get("id")
        if not isinstance(tid, str) or not tid:
            raise ValueError("Tab id must be a non-empty string")
        if tid in tab_ids:
            raise ValueError(f"Duplicate tab id: {tid}")
        kind = tab.get("kind")
        if kind not in _ALLOWED_CHAT_VIEW_KINDS:
            raise ValueError(f"Unsupported chat view tab kind: {kind}")
        tab_ids.add(tid)

    group_map: dict[str, dict[str, Any]] = {}
    assigned_tabs: set[str] = set()
    for grp in groups:
        if not isinstance(grp, dict):
            raise ValueError("Each group must be a dict")
        gid = grp.get("id")
        if not isinstance(gid, str) or not gid:
            raise ValueError("Group id must be a non-empty string")
        if gid in group_map:
            raise ValueError(f"Duplicate group id: {gid}")
        g_tabs = grp.get("tabIds")
        if not isinstance(g_tabs, list):
            raise ValueError("group.tabIds must be a list")
        for tid in g_tabs:
            if not isinstance(tid, str) or tid not in tab_ids:
                raise ValueError(f"Unknown tab id in group {gid}: {tid}")
            if tid in assigned_tabs:
                raise ValueError(f"Tab {tid} assigned to multiple groups")
            assigned_tabs.add(tid)
        g_active = grp.get("activeId")
        if not isinstance(g_active, str):
            raise ValueError("group.activeId must be a string")
        if g_tabs and g_active not in g_tabs:
            raise ValueError(f"group.activeId {g_active} not in group {gid} tabIds")
        if not g_tabs and g_active != "":
            raise ValueError(f"Empty group {gid} must have empty activeId")
        group_map[gid] = grp

    if assigned_tabs != tab_ids:
        raise ValueError("All tabs must belong to exactly one group")
    if active_group_id not in group_map:
        raise ValueError(f"activeGroupId not found: {active_group_id}")
    if panels_active_id != group_map[active_group_id]["activeId"]:
        raise ValueError("panels.activeId must match active group's activeId")

    for h_id in history:
        if not isinstance(h_id, str) or h_id not in tab_ids:
            raise ValueError(f"Invalid tab id in history: {h_id}")

    seen_split_ids: set[str] = set()
    leaf_group_ids: set[str] = set()
    visited_nodes: set[int] = set()

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            raise ValueError("Layout node must be a dict")
        nid = id(node)
        if nid in visited_nodes:
            raise ValueError("Cycle detected in layout")
        visited_nodes.add(nid)
        ntype = node.get("type")
        if ntype == "group":
            gid = node.get("groupId")
            if not isinstance(gid, str) or not gid:
                raise ValueError("Layout group leaf must have non-empty groupId")
            if gid in leaf_group_ids:
                raise ValueError(f"Duplicate layout leaf groupId: {gid}")
            leaf_group_ids.add(gid)
            return
        if ntype == "split":
            sid = node.get("id")
            if not isinstance(sid, str) or not sid:
                raise ValueError("Layout split node must have non-empty id")
            if sid in seen_split_ids:
                raise ValueError(f"Duplicate split id: {sid}")
            seen_split_ids.add(sid)
            direction = node.get("direction")
            if direction not in {"horizontal", "vertical"}:
                raise ValueError(f"Invalid split direction: {direction}")
            ratio = node.get("ratio")
            if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not math.isfinite(ratio):
                raise ValueError("Split ratio must be a finite number")
            if not (0 < ratio < 1):
                raise ValueError("Split ratio must be strictly between 0 and 1")
            has_children = "children" in node
            has_pair = "first" in node or "second" in node
            if has_children and has_pair:
                raise ValueError("Split node cannot mix children and first/second")
            if has_children:
                children = node["children"]
                if not isinstance(children, list) or len(children) != 2:
                    raise ValueError("Split node children must be a list of length 2")
                _walk(children[0])
                _walk(children[1])
            elif "first" in node and "second" in node:
                _walk(node["first"])
                _walk(node["second"])
            else:
                raise ValueError("Split node must define exactly two children")
            return
        raise ValueError(f"Invalid layout node type: {ntype}")

    _walk(layout)
    if leaf_group_ids != set(group_map.keys()):
        raise ValueError("Layout leaf groupIds must match panels.groups exactly")
    return pruned


class HostChatViews:
    @staticmethod
    def _get_sync(user_id: str, chat_id: str) -> Optional[dict[str, Any]]:
        if not user_id or not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "chat_view_state"):
                    return None
                row = conn.execute(
                    "SELECT state FROM chat_view_state WHERE user_id = ? AND chat_id = ? LIMIT 1",
                    (user_id, chat_id),
                ).fetchone()
                if row is None:
                    return None
                parsed = _json_loads(row["state"], None)
                if not isinstance(parsed, dict):
                    return None
                return _prune_legacy_chat_view_state(parsed)
        except FileNotFoundError:
            return None

    @classmethod
    async def get(cls, user_id: str, chat_id: str) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._get_sync, user_id, chat_id)

    @staticmethod
    def _upsert_sync(user_id: str, chat_id: str, state: dict[str, Any]) -> dict[str, int]:
        validated = validate_chat_view_state(state)
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            conn.execute(
                "INSERT INTO chat_view_state (user_id, chat_id, state, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, chat_id) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at",
                (user_id, chat_id, _json_dumps(validated), now),
            )
            conn.commit()
        return {"updated_at": now}

    @classmethod
    async def upsert(cls, user_id: str, chat_id: str, state: dict[str, Any]) -> dict[str, int]:
        return await asyncio.to_thread(cls._upsert_sync, user_id, chat_id, state)


# =============================================================================
# DAO 12 : HostSharedChats
# =============================================================================

_SHARED_CHAT_SORT_FIELDS = frozenset({"title", "created_at", "updated_at"})
_ALLOWED_SHARE_MODES = frozenset({None, "continue"})


def _row_to_shared_chat(row: sqlite3.Row) -> HostRecord:
    chat_data = _json_loads(row["chat"], {})
    if not isinstance(chat_data, dict):
        chat_data = {}
    share_mode = chat_data.get("share_mode")
    if share_mode not in _ALLOWED_SHARE_MODES:
        share_mode = None
    return HostRecord(
        id=str(row["id"]),
        chat_id=str(row["chat_id"]),
        user_id=str(row["user_id"]),
        title=row["title"],
        chat=chat_data,
        share_mode=share_mode,
        created_at=int(row["created_at"] or 0),
        updated_at=int(row["updated_at"] or 0),
    )


class HostSharedChats:
    @staticmethod
    def _build_snapshot_conn(conn: sqlite3.Connection, chat_id: str, share_mode: Optional[str]) -> Optional[tuple[str, dict[str, Any]]]:
        row = conn.execute("SELECT title, chat FROM chat WHERE id = ? LIMIT 1", (chat_id,)).fetchone()
        if row is None:
            return None
        title = str(row["title"] or "")
        snapshot = _json_loads(row["chat"], {})
        if not isinstance(snapshot, dict):
            snapshot = {}
        if share_mode is None:
            snapshot.pop("share_mode", None)
        else:
            snapshot["share_mode"] = share_mode
        return title, snapshot

    @staticmethod
    def _create_sync(chat_id: str, user_id: str, share_mode: Optional[str] = None) -> Optional[HostRecord]:
        if share_mode not in _ALLOWED_SHARE_MODES:
            raise ValueError(f"Unsupported share_mode: {share_mode}")
        if not chat_id or not user_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "shared_chat") or not _table_exists(conn, "chat"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT id FROM shared_chat WHERE chat_id = ? LIMIT 1",
                    (chat_id,),
                ).fetchone()
                snap = HostSharedChats._build_snapshot_conn(conn, chat_id, share_mode)
                if snap is None:
                    conn.rollback()
                    return None
                title, snapshot = snap
                if existing is not None:
                    sid = str(existing["id"])
                    conn.execute(
                        "UPDATE shared_chat SET title = ?, chat = ?, updated_at = ? WHERE id = ?",
                        (title, _json_dumps(snapshot), now, sid),
                    )
                else:
                    sid = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO shared_chat (id, chat_id, user_id, title, chat, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (sid, chat_id, user_id, title, _json_dumps(snapshot), now, now),
                    )
                conn.execute(
                    "UPDATE chat SET share_id = ?, updated_at = ? WHERE id = ?",
                    (sid, now, chat_id),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM shared_chat WHERE id = ? LIMIT 1", (sid,)).fetchone()
                return _row_to_shared_chat(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def create(
        cls,
        chat_id: str,
        user_id: str,
        *,
        share_mode: Optional[str] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._create_sync, chat_id, user_id, share_mode)

    @staticmethod
    def _update_sync(
        share_id: str,
        share_mode: Optional[str] = None,
        preserve_mode: bool = True,
    ) -> Optional[HostRecord]:
        if not preserve_mode and share_mode not in _ALLOWED_SHARE_MODES:
            raise ValueError(f"Unsupported share_mode: {share_mode}")
        if not share_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "shared_chat") or not _table_exists(conn, "chat"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM shared_chat WHERE id = ? LIMIT 1",
                    (share_id,),
                ).fetchone()
                if existing is None:
                    conn.rollback()
                    return None
                effective_mode = share_mode
                if preserve_mode:
                    cur_chat = _json_loads(existing["chat"], {})
                    effective_mode = cur_chat.get("share_mode") if isinstance(cur_chat, dict) else None
                    if effective_mode not in _ALLOWED_SHARE_MODES:
                        effective_mode = None
                snap = HostSharedChats._build_snapshot_conn(conn, str(existing["chat_id"]), effective_mode)
                if snap is None:
                    conn.rollback()
                    return None
                title, snapshot = snap
                conn.execute(
                    "UPDATE shared_chat SET title = ?, chat = ?, updated_at = ? WHERE id = ?",
                    (title, _json_dumps(snapshot), now, share_id),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM shared_chat WHERE id = ? LIMIT 1", (share_id,)).fetchone()
                return _row_to_shared_chat(row) if row is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update(
        cls,
        share_id: str,
        *,
        share_mode: Optional[str] = None,
        preserve_mode: bool = True,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_sync, share_id, share_mode, preserve_mode)

    @classmethod
    async def set_share_mode(cls, share_id: str, share_mode: Optional[str]) -> Optional[HostRecord]:
        if share_mode not in _ALLOWED_SHARE_MODES:
            raise ValueError(f"Unsupported share_mode: {share_mode}")
        return await cls.update(share_id, share_mode=share_mode, preserve_mode=False)

    @staticmethod
    def _get_by_id_sync(share_id: str) -> Optional[HostRecord]:
        if not share_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "shared_chat"):
                    return None
                row = conn.execute("SELECT * FROM shared_chat WHERE id = ? LIMIT 1", (share_id,)).fetchone()
                return _row_to_shared_chat(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_by_id(cls, share_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_by_id_sync, share_id)

    @staticmethod
    def _get_by_chat_id_sync(chat_id: str) -> Optional[HostRecord]:
        if not chat_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "shared_chat"):
                    return None
                row = conn.execute(
                    "SELECT * FROM shared_chat WHERE chat_id = ? LIMIT 1",
                    (chat_id,),
                ).fetchone()
                return _row_to_shared_chat(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_by_chat_id(cls, chat_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_by_chat_id_sync, chat_id)

    @staticmethod
    def _get_by_user_id_sync(
        user_id: str,
        filter: Optional[dict[str, Any]] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[HostRecord]:
        if not user_id:
            return []
        flt = filter or {}
        order_by = str(flt.get("order_by") or "updated_at")
        direction = str(flt.get("direction") or "desc").lower()
        if order_by not in _SHARED_CHAT_SORT_FIELDS:
            raise ValueError(f"Unsupported shared_chat sort field: {order_by}")
        if direction not in {"asc", "desc"}:
            raise ValueError(f"Unsupported shared_chat sort direction: {direction}")
        clauses = ["user_id = ?"]
        params: list[Any] = [user_id]
        query = str(flt.get("query") or "").strip()
        if query:
            clauses.append("LOWER(title) LIKE LOWER(?) ESCAPE '\\'")
            params.append(f"%{_escape_like_literal(query)}%")
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "shared_chat"):
                    return []
                rows = conn.execute(
                    f"SELECT * FROM shared_chat WHERE {' AND '.join(clauses)} "
                    f'ORDER BY "{order_by}" {direction.upper()}, id DESC LIMIT ? OFFSET ?',
                    [*params, max(0, int(limit)), max(0, int(skip))],
                ).fetchall()
                return [_row_to_shared_chat(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_by_user_id(
        cls,
        user_id: str,
        filter: Optional[dict[str, Any]] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_by_user_id_sync, user_id, filter, skip, limit)

    @staticmethod
    def _delete_by_id_sync(share_id: str) -> bool:
        if not share_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "shared_chat"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute("DELETE FROM shared_chat WHERE id = ?", (share_id,))
                if _table_exists(conn, "chat"):
                    conn.execute("UPDATE chat SET share_id = NULL WHERE share_id = ?", (share_id,))
                conn.commit()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_by_id(cls, share_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_by_id_sync, share_id)

    @staticmethod
    def _delete_by_chat_id_sync(chat_id: str) -> bool:
        if not chat_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "shared_chat"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute("DELETE FROM shared_chat WHERE chat_id = ?", (chat_id,))
                if _table_exists(conn, "chat"):
                    conn.execute("UPDATE chat SET share_id = NULL WHERE id = ?", (chat_id,))
                conn.commit()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_by_chat_id(cls, chat_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_by_chat_id_sync, chat_id)

    @staticmethod
    def _delete_all_by_user_id_sync(user_id: str) -> bool:
        if not user_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "shared_chat"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute("SELECT id FROM shared_chat WHERE user_id = ?", (user_id,)).fetchall()
                share_ids = [str(r["id"]) for r in rows]
                cur = conn.execute("DELETE FROM shared_chat WHERE user_id = ?", (user_id,))
                if share_ids and _table_exists(conn, "chat"):
                    for start in range(0, len(share_ids), 500):
                        chunk = share_ids[start:start + 500]
                        ph = ", ".join("?" for _ in chunk)
                        conn.execute(f"UPDATE chat SET share_id = NULL WHERE share_id IN ({ph})", chunk)
                conn.commit()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_all_by_user_id(cls, user_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_all_by_user_id_sync, user_id)


# =============================================================================
# DAO 13 : HostPrompts (+ prompt_history)
# =============================================================================


def _row_to_prompt(row: sqlite3.Row, access_grants: Optional[list[HostRecord]] = None) -> HostRecord:
    data = _json_loads(row["data"], {})
    if not isinstance(data, dict):
        data = {}
    meta = _json_loads(row["meta"], {})
    if not isinstance(meta, dict):
        meta = {}
    tags = _json_loads(row["tags"], [])
    if not isinstance(tags, list):
        tags = []
    return HostRecord(
        id=str(row["id"]),
        command=row["command"],
        user_id=row["user_id"],
        name=row["name"],
        content=row["content"],
        data=data,
        meta=meta,
        tags=tags,
        is_active=_to_bool(row["is_active"], True),
        version_id=row["version_id"],
        access_grants=list(access_grants) if access_grants is not None else [],
        created_at=int(row["created_at"] or 0),
        updated_at=int(row["updated_at"] or 0),
    )


def _row_to_prompt_history(row: sqlite3.Row) -> HostRecord:
    snapshot = _json_loads(row["snapshot"], {})
    if not isinstance(snapshot, dict):
        snapshot = {}
    return HostRecord(
        id=str(row["id"]),
        prompt_id=str(row["prompt_id"]),
        parent_id=row["parent_id"],
        snapshot=snapshot,
        user_id=str(row["user_id"]),
        commit_message=row["commit_message"],
        created_at=int(row["created_at"] or 0),
    )


class HostPrompts:
    _SORT_FIELDS = frozenset({"name", "created_at", "updated_at"})
    _MAX_DIFF_LINES = 5000

    @staticmethod
    def _load_grants_conn(conn: sqlite3.Connection, prompt_ids: list[str]) -> dict[str, list[HostRecord]]:
        out: dict[str, list[HostRecord]] = {pid: [] for pid in prompt_ids}
        if not prompt_ids or not _table_exists(conn, "access_grant"):
            return out
        for start in range(0, len(prompt_ids), 500):
            chunk = prompt_ids[start:start + 500]
            ph = ", ".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT * FROM access_grant WHERE resource_type = 'prompt' AND resource_id IN ({ph}) "
                "ORDER BY created_at ASC, id ASC",
                chunk,
            ).fetchall()
            for r in rows:
                out.setdefault(str(r["resource_id"]), []).append(_row_to_access_grant(r))
        return out

    @staticmethod
    def _build_snapshot(
        name: Any,
        content: Any,
        data: dict[str, Any],
        meta: dict[str, Any],
        tags: list[str],
    ) -> dict[str, Any]:
        return {
            "name": name,
            "content": content,
            "data": copy.deepcopy(data),
            "meta": copy.deepcopy(meta),
            "tags": list(tags),
        }

    @staticmethod
    def _insert_new_prompt_sync(user_id: str, form_data: dict[str, Any] | HostRecord) -> Optional[HostRecord]:
        payload = form_data.model_dump() if isinstance(form_data, HostRecord) else dict(form_data or {})
        pid = str(payload.get("id") or uuid.uuid4())
        hid = str(uuid.uuid4())
        now = int(time.time())
        command = payload.get("command")
        name = payload.get("name") or ""
        content = payload.get("content") or ""
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        tags = payload.get("tags") if isinstance(payload.get("tags"), list) else []
        is_active = 1 if payload.get("is_active", True) else 0
        commit_message = payload.get("commit_message") or "Initial version"
        access_grants = payload.get("access_grants")
        snapshot = HostPrompts._build_snapshot(name, content, data, meta, tags)

        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt") or not _table_exists(conn, "prompt_history"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO prompt "
                    "(id, command, user_id, name, content, data, meta, tags, is_active, version_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                    (
                        pid,
                        command,
                        user_id,
                        name,
                        content,
                        _json_dumps(data),
                        _json_dumps(meta),
                        _json_dumps(tags),
                        is_active,
                        now,
                        now,
                    ),
                )
                grants = HostAccessGrants.replace_access_grants_conn(conn, "prompt", pid, access_grants)
                conn.execute(
                    "INSERT INTO prompt_history "
                    "(id, prompt_id, parent_id, snapshot, user_id, commit_message, created_at) "
                    "VALUES (?, ?, NULL, ?, ?, ?, ?)",
                    (hid, pid, _json_dumps(snapshot), user_id, commit_message, now),
                )
                conn.execute("UPDATE prompt SET version_id = ? WHERE id = ?", (hid, pid))
                conn.commit()
                row = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (pid,)).fetchone()
                return _row_to_prompt(row, grants) if row is not None else None
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def insert_new_prompt(cls, user_id: str, form_data: dict[str, Any] | HostRecord) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._insert_new_prompt_sync, user_id, form_data)

    @staticmethod
    def _get_prompt_by_id_sync(prompt_id: str) -> Optional[HostRecord]:
        if not prompt_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return None
                row = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                if row is None:
                    return None
                grants = HostPrompts._load_grants_conn(conn, [str(row["id"])]).get(str(row["id"]), [])
                return _row_to_prompt(row, grants)
        except FileNotFoundError:
            return None

    @classmethod
    async def get_prompt_by_id(cls, prompt_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_prompt_by_id_sync, prompt_id)

    @staticmethod
    def _get_prompt_by_command_sync(command: str) -> Optional[HostRecord]:
        if not command:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return None
                row = conn.execute("SELECT * FROM prompt WHERE command = ? LIMIT 1", (command,)).fetchone()
                if row is None:
                    return None
                grants = HostPrompts._load_grants_conn(conn, [str(row["id"])]).get(str(row["id"]), [])
                return _row_to_prompt(row, grants)
        except FileNotFoundError:
            return None

    @classmethod
    async def get_prompt_by_command(cls, command: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_prompt_by_command_sync, command)

    @staticmethod
    def _get_prompts_sync() -> list[HostRecord]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return []
                rows = conn.execute("SELECT * FROM prompt ORDER BY updated_at DESC, id DESC").fetchall()
                pids = [str(r["id"]) for r in rows]
                gmap = HostPrompts._load_grants_conn(conn, pids)
                return [_row_to_prompt(r, gmap.get(str(r["id"]), [])) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_prompts(cls) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_prompts_sync)

    @staticmethod
    def _get_prompts_by_user_id_sync(user_id: str, permission: str = "write") -> list[HostRecord]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return []
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                rows = conn.execute("SELECT * FROM prompt ORDER BY updated_at DESC, id DESC").fetchall()
                selected = [
                    r
                    for r in rows
                    if str(r["user_id"]) == user_id
                    or HostAccessGrants._has_access_conn(conn, user_id, "prompt", str(r["id"]), permission, gids)
                ]
                pids = [str(r["id"]) for r in selected]
                gmap = HostPrompts._load_grants_conn(conn, pids)
                return [_row_to_prompt(r, gmap.get(str(r["id"]), [])) for r in selected]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_prompts_by_user_id(cls, user_id: str, permission: str = "write") -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_prompts_by_user_id_sync, user_id, permission)

    @classmethod
    def _search_prompts_sync(
        cls,
        user_id: str,
        filter: Optional[dict[str, Any]] = None,
        skip: int = 0,
        limit: int = 30,
    ) -> HostRecord:
        flt = filter or {}
        order_by = str(flt.get("order_by") or "updated_at")
        direction = str(flt.get("direction") or "desc").lower()
        if order_by not in cls._SORT_FIELDS:
            raise ValueError(f"Unsupported prompt sort field: {order_by}")
        if direction not in {"asc", "desc"}:
            raise ValueError(f"Unsupported prompt sort direction: {direction}")

        clauses: list[str] = []
        params: list[Any] = []
        query = str(flt.get("query") or "").strip()
        if query:
            like_val = f"%{_escape_like_literal(query)}%"
            clauses.append(
                "(LOWER(name) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(command) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(content) LIKE LOWER(?) ESCAPE '\\')"
            )
            params.extend([like_val, like_val, like_val])

        tag = str(flt.get("tag") or "").strip()
        if tag:
            tag_like = _escape_like_literal(tag)
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(COALESCE(prompt.tags, '[]')) t "
                "WHERE lower(t.value) LIKE lower(?) ESCAPE '\\')"
            )
            params.append(tag_like)

        view_option = flt.get("view_option")
        if view_option == "created":
            clauses.append("user_id = ?")
            params.append(user_id)
        elif view_option == "shared":
            clauses.append("user_id != ?")
            params.append(user_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return HostRecord(items=[], total=0)
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                rows = conn.execute(
                    f"SELECT * FROM prompt {where_sql} ORDER BY \"{order_by}\" {direction.upper()}, id DESC",
                    params,
                ).fetchall()
                accessible = [
                    r
                    for r in rows
                    if str(r["user_id"]) == user_id
                    or HostAccessGrants._has_access_conn(conn, user_id, "prompt", str(r["id"]), "read", gids)
                ]
                total = len(accessible)
                start = max(0, int(skip))
                end = start + max(0, int(limit))
                page_rows = accessible[start:end]
                gmap = cls._load_grants_conn(conn, [str(r["id"]) for r in page_rows])
                items = [_row_to_prompt(r, gmap.get(str(r["id"]), [])) for r in page_rows]
                return HostRecord(items=items, total=total)
        except FileNotFoundError:
            return HostRecord(items=[], total=0)

    @classmethod
    async def search_prompts(
        cls,
        user_id: str,
        filter: Optional[dict[str, Any]] = None,
        skip: int = 0,
        limit: int = 30,
    ) -> HostRecord:
        return await asyncio.to_thread(cls._search_prompts_sync, user_id, filter, skip, limit)

    @staticmethod
    def _apply_prompt_update_conn(
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        payload: dict[str, Any],
        user_id: str,
        *,
        is_production: bool = True,
    ) -> HostRecord:
        pid = str(row["id"])
        now = int(time.time())
        cur_name = row["name"]
        cur_content = row["content"]
        cur_data = _json_loads(row["data"], {}) if row["data"] is not None else {}
        if not isinstance(cur_data, dict):
            cur_data = {}
        cur_meta = _json_loads(row["meta"], {}) if row["meta"] is not None else {}
        if not isinstance(cur_meta, dict):
            cur_meta = {}
        cur_tags = _json_loads(row["tags"], []) if row["tags"] is not None else []
        if not isinstance(cur_tags, list):
            cur_tags = []

        new_name = payload.get("name", cur_name)
        new_content = payload.get("content", cur_content)
        new_data = payload["data"] if isinstance(payload.get("data"), dict) else cur_data
        new_meta = payload["meta"] if isinstance(payload.get("meta"), dict) else cur_meta
        new_tags = payload["tags"] if isinstance(payload.get("tags"), list) else cur_tags
        commit_message = payload.get("commit_message")

        changed = (new_name != cur_name) or (new_content != cur_content)
        new_version_id = row["version_id"]
        if changed or not is_production:
            hid = str(uuid.uuid4())
            snapshot = HostPrompts._build_snapshot(new_name, new_content, new_data, new_meta, new_tags)
            conn.execute(
                "INSERT INTO prompt_history "
                "(id, prompt_id, parent_id, snapshot, user_id, commit_message, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (hid, pid, row["version_id"], _json_dumps(snapshot), user_id, commit_message, now),
            )
            if is_production:
                new_version_id = hid

        if is_production:
            updates: dict[str, Any] = {
                "name": new_name,
                "content": new_content,
                "data": _json_dumps(new_data),
                "meta": _json_dumps(new_meta),
                "tags": _json_dumps(new_tags),
                "version_id": new_version_id,
                "updated_at": now,
            }
            if "command" in payload and payload["command"] is not None:
                updates["command"] = payload["command"]
            if "is_active" in payload and payload["is_active"] is not None:
                updates["is_active"] = 1 if payload["is_active"] else 0
            set_sql = ", ".join(f'"{k}" = ?' for k in updates)
            conn.execute(
                f"UPDATE prompt SET {set_sql} WHERE id = ?",
                [*updates.values(), pid],
            )
        if "access_grants" in payload and payload["access_grants"] is not None:
            HostAccessGrants.replace_access_grants_conn(conn, "prompt", pid, payload["access_grants"])

        updated = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (pid,)).fetchone()
        grants = HostPrompts._load_grants_conn(conn, [pid]).get(pid, [])
        return _row_to_prompt(updated, grants)

    @staticmethod
    def _update_prompt_by_command_sync(
        command: str,
        form_data: dict[str, Any] | HostRecord,
        user_id: str,
    ) -> Optional[HostRecord]:
        if not command:
            return None
        payload = form_data.model_dump() if isinstance(form_data, HostRecord) else dict(form_data or {})
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt") or not _table_exists(conn, "prompt_history"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM prompt WHERE command = ? LIMIT 1", (command,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                res = HostPrompts._apply_prompt_update_conn(conn, row, payload, user_id, is_production=True)
                conn.commit()
                return res
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_prompt_by_command(
        cls,
        command: str,
        form_data: dict[str, Any] | HostRecord,
        user_id: str,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_prompt_by_command_sync, command, form_data, user_id)

    @staticmethod
    def _update_prompt_by_id_sync(
        prompt_id: str,
        form_data: dict[str, Any] | HostRecord,
        user_id: str,
    ) -> Optional[HostRecord]:
        if not prompt_id:
            return None
        payload = form_data.model_dump() if isinstance(form_data, HostRecord) else dict(form_data or {})
        is_production = bool(payload.get("is_production", True))
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt") or not _table_exists(conn, "prompt_history"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                res = HostPrompts._apply_prompt_update_conn(conn, row, payload, user_id, is_production=is_production)
                conn.commit()
                return res
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_prompt_by_id(
        cls,
        prompt_id: str,
        form_data: dict[str, Any] | HostRecord,
        user_id: str,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_prompt_by_id_sync, prompt_id, form_data, user_id)

    @staticmethod
    def _update_prompt_metadata_sync(
        prompt_id: str,
        name: str,
        command: str,
        tags: Optional[list[str]] = None,
    ) -> Optional[HostRecord]:
        if not prompt_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                if tags is not None:
                    conn.execute(
                        "UPDATE prompt SET name = ?, command = ?, tags = ?, updated_at = ? WHERE id = ?",
                        (name, command, _json_dumps(list(tags)), now, prompt_id),
                    )
                else:
                    conn.execute(
                        "UPDATE prompt SET name = ?, command = ?, updated_at = ? WHERE id = ?",
                        (name, command, now, prompt_id),
                    )
                conn.commit()
                updated = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                grants = HostPrompts._load_grants_conn(conn, [prompt_id]).get(prompt_id, [])
                return _row_to_prompt(updated, grants) if updated is not None else None
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_prompt_metadata(
        cls,
        prompt_id: str,
        name: str,
        command: str,
        tags: Optional[list[str]] = None,
    ) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_prompt_metadata_sync, prompt_id, name, command, tags)

    @staticmethod
    def _update_prompt_version_sync(prompt_id: str, version_id: str) -> Optional[HostRecord]:
        if not prompt_id or not version_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt") or not _table_exists(conn, "prompt_history"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Garde stricte anti-restauration inter-prompts.
                hist = conn.execute(
                    "SELECT * FROM prompt_history WHERE id = ? AND prompt_id = ? LIMIT 1",
                    (version_id, prompt_id),
                ).fetchone()
                if hist is None:
                    conn.rollback()
                    return None
                snap = _json_loads(hist["snapshot"], {})
                if not isinstance(snap, dict):
                    conn.rollback()
                    return None
                conn.execute(
                    "UPDATE prompt SET name = ?, content = ?, data = ?, meta = ?, tags = ?, "
                    "version_id = ?, updated_at = ? WHERE id = ?",
                    (
                        snap.get("name", ""),
                        snap.get("content", ""),
                        _json_dumps(snap.get("data") if isinstance(snap.get("data"), dict) else {}),
                        _json_dumps(snap.get("meta") if isinstance(snap.get("meta"), dict) else {}),
                        _json_dumps(snap.get("tags") if isinstance(snap.get("tags"), list) else []),
                        version_id,
                        now,
                        prompt_id,
                    ),
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                grants = HostPrompts._load_grants_conn(conn, [prompt_id]).get(prompt_id, [])
                return _row_to_prompt(updated, grants) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def update_prompt_version(cls, prompt_id: str, version_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._update_prompt_version_sync, prompt_id, version_id)

    @staticmethod
    def _toggle_prompt_active_sync(prompt_id: str) -> Optional[HostRecord]:
        if not prompt_id:
            return None
        now = int(time.time())
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT is_active FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                new_val = 0 if _to_bool(row["is_active"], True) else 1
                conn.execute(
                    "UPDATE prompt SET is_active = ?, updated_at = ? WHERE id = ?",
                    (new_val, now, prompt_id),
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                grants = HostPrompts._load_grants_conn(conn, [prompt_id]).get(prompt_id, [])
                return _row_to_prompt(updated, grants) if updated is not None else None
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def toggle_prompt_active(cls, prompt_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._toggle_prompt_active_sync, prompt_id)

    @staticmethod
    def _delete_prompt_conn(conn: sqlite3.Connection, prompt_id: str) -> bool:
        if _table_exists(conn, "prompt_history"):
            conn.execute("DELETE FROM prompt_history WHERE prompt_id = ?", (prompt_id,))
        if _table_exists(conn, "access_grant"):
            conn.execute(
                "DELETE FROM access_grant WHERE resource_type = 'prompt' AND resource_id = ?",
                (prompt_id,),
            )
        cur = conn.execute("DELETE FROM prompt WHERE id = ?", (prompt_id,))
        return cur.rowcount > 0

    @staticmethod
    def _delete_prompt_by_command_sync(command: str) -> bool:
        if not command:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT id FROM prompt WHERE command = ? LIMIT 1", (command,)).fetchone()
                if row is None:
                    conn.rollback()
                    return False
                deleted = HostPrompts._delete_prompt_conn(conn, str(row["id"]))
                conn.commit()
                return deleted
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_prompt_by_command(cls, command: str) -> bool:
        return await asyncio.to_thread(cls._delete_prompt_by_command_sync, command)

    @staticmethod
    def _delete_prompt_by_id_sync(prompt_id: str) -> bool:
        if not prompt_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                deleted = HostPrompts._delete_prompt_conn(conn, prompt_id)
                conn.commit()
                return deleted
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_prompt_by_id(cls, prompt_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_prompt_by_id_sync, prompt_id)

    @staticmethod
    def _get_tags_sync() -> list[str]:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return []
                rows = conn.execute(
                    "SELECT DISTINCT t.value AS tag "
                    "FROM prompt, json_each(COALESCE(prompt.tags, '[]')) t "
                    "WHERE t.value IS NOT NULL AND t.value != '' "
                    "ORDER BY tag ASC"
                ).fetchall()
                return [str(r["tag"]) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_tags(cls) -> list[str]:
        return await asyncio.to_thread(cls._get_tags_sync)

    @staticmethod
    def _get_tags_by_user_id_sync(user_id: str) -> list[str]:
        if not user_id:
            return []
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt"):
                    return []
                gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
                rows = conn.execute("SELECT id, user_id, tags FROM prompt").fetchall()
                tags_set: set[str] = set()
                for r in rows:
                    if (
                        str(r["user_id"]) == user_id
                        or HostAccessGrants._has_access_conn(conn, user_id, "prompt", str(r["id"]), "read", gids)
                    ):
                        raw_tags = _json_loads(r["tags"], [])
                        if isinstance(raw_tags, list):
                            for t in raw_tags:
                                if isinstance(t, str) and t:
                                    tags_set.add(t)
                return sorted(tags_set)
        except FileNotFoundError:
            return []

    @classmethod
    async def get_tags_by_user_id(cls, user_id: str) -> list[str]:
        return await asyncio.to_thread(cls._get_tags_by_user_id_sync, user_id)

    @staticmethod
    def _get_history_by_prompt_id_sync(prompt_id: str, page: int = 1, limit: int = 20) -> list[HostRecord]:
        if not prompt_id:
            return []
        eff_limit = max(0, int(limit))
        offset = (max(1, int(page)) - 1) * eff_limit
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt_history"):
                    return []
                rows = conn.execute(
                    "SELECT * FROM prompt_history WHERE prompt_id = ? "
                    "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    (prompt_id, eff_limit, offset),
                ).fetchall()
                return [_row_to_prompt_history(r) for r in rows]
        except FileNotFoundError:
            return []

    @classmethod
    async def get_history_by_prompt_id(cls, prompt_id: str, page: int = 1, limit: int = 20) -> list[HostRecord]:
        return await asyncio.to_thread(cls._get_history_by_prompt_id_sync, prompt_id, page, limit)

    @staticmethod
    def _get_history_entry_by_id_sync(history_id: str) -> Optional[HostRecord]:
        if not history_id:
            return None
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "prompt_history"):
                    return None
                row = conn.execute(
                    "SELECT * FROM prompt_history WHERE id = ? LIMIT 1",
                    (history_id,),
                ).fetchone()
                return _row_to_prompt_history(row) if row is not None else None
        except FileNotFoundError:
            return None

    @classmethod
    async def get_history_entry_by_id(cls, history_id: str) -> Optional[HostRecord]:
        return await asyncio.to_thread(cls._get_history_entry_by_id_sync, history_id)

    @staticmethod
    def _delete_history_entry_sync(prompt_id: str, history_id: str) -> bool:
        if not prompt_id or not history_id:
            return False
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "prompt") or not _table_exists(conn, "prompt_history"):
                return False
            conn.execute("BEGIN IMMEDIATE")
            try:
                p_row = conn.execute("SELECT version_id FROM prompt WHERE id = ? LIMIT 1", (prompt_id,)).fetchone()
                if p_row is None or str(p_row["version_id"]) == history_id:
                    conn.rollback()
                    return False
                # Garde stricte inter-prompts.
                h_row = conn.execute(
                    "SELECT parent_id FROM prompt_history WHERE id = ? AND prompt_id = ? LIMIT 1",
                    (history_id, prompt_id),
                ).fetchone()
                if h_row is None:
                    conn.rollback()
                    return False
                conn.execute(
                    "UPDATE prompt_history SET parent_id = ? WHERE prompt_id = ? AND parent_id = ?",
                    (h_row["parent_id"], prompt_id, history_id),
                )
                cur = conn.execute(
                    "DELETE FROM prompt_history WHERE id = ? AND prompt_id = ?",
                    (history_id, prompt_id),
                )
                conn.commit()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_history_entry(cls, prompt_id: str, history_id: str) -> bool:
        return await asyncio.to_thread(cls._delete_history_entry_sync, prompt_id, history_id)

    @classmethod
    def compute_diff(
        cls,
        snapshot_a: dict[str, Any] | HostRecord,
        snapshot_b: dict[str, Any] | HostRecord,
    ) -> dict[str, Any]:
        a = snapshot_a.model_dump() if isinstance(snapshot_a, HostRecord) else dict(snapshot_a or {})
        b = snapshot_b.model_dump() if isinstance(snapshot_b, HostRecord) else dict(snapshot_b or {})
        lines_a = str(a.get("content") or "").splitlines()
        lines_b = str(b.get("content") or "").splitlines()
        diff_lines = list(
            difflib.unified_diff(lines_a, lines_b, fromfile="a", tofile="b", lineterm="")
        )
        truncated = len(diff_lines) > cls._MAX_DIFF_LINES
        if truncated:
            diff_lines = diff_lines[: cls._MAX_DIFF_LINES]
        changed_fields: dict[str, dict[str, Any]] = {}
        for field in ("name", "tags", "data", "meta"):
            va = a.get(field)
            vb = b.get(field)
            if va != vb:
                changed_fields[field] = {"from": va, "to": vb}
        return {
            "diff": "\n".join(diff_lines),
            "truncated": truncated,
            "changed_fields": changed_fields,
        }


# =============================================================================
# DAO 14 : HostNotifications
# =============================================================================

_NOTIFICATION_EVENT_TYPES_V7 = frozenset(
    {
        "automation.run_failed",
        "calendar.alert",
        "system.announcement",
        "channel.mentioned",
        "channel.replied",
    }
)
_NOTIFICATION_READ_TOLERATED_TYPES = _NOTIFICATION_EVENT_TYPES_V7 | frozenset(
    {"comment.created", "comment.replied", "comment.mentioned"}
)
_MAX_NOTIFICATION_EVENT_KEY_LEN = 512
_MAX_NOTIFICATION_PREVIEW_LEN = 300
_MAX_INT64 = 2**63 - 1


def _parse_notification_cursor(cursor: str) -> tuple[int, str]:
    if not isinstance(cursor, str) or ":" not in cursor:
        raise ValueError("Invalid notification cursor format")
    ts_str, id_str = cursor.split(":", 1)
    if not ts_str or not id_str:
        raise ValueError("Invalid notification cursor format")
    try:
        ts = int(ts_str)
    except ValueError as exc:
        raise ValueError("Invalid notification cursor timestamp") from exc
    if ts < 0 or ts > _MAX_INT64:
        raise ValueError("Notification cursor timestamp out of range")
    try:
        nid = str(uuid.UUID(id_str))
    except ValueError as exc:
        raise ValueError("Invalid notification cursor id") from exc
    return ts, nid


class HostNotifications:
    @staticmethod
    def _visible_where_sql(
        conn: sqlite3.Connection,
        user_id: str,
        user_role: str,
    ) -> tuple[str, list[Any]]:
        gids = HostAccessGrants._resolve_user_group_ids_conn(conn, user_id)
        allowed_types = sorted(_NOTIFICATION_READ_TOLERATED_TYPES)
        types_ph = ", ".join("?" for _ in allowed_types)
        params: list[Any] = [user_id, *allowed_types]
        vis_parts: list[str] = ["(n.event_type = 'system.announcement' AND n.resource_type IS NULL)"]

        if _table_exists(conn, "automation"):
            vis_parts.append(
                "(n.resource_type = 'automation' AND EXISTS ("
                "SELECT 1 FROM automation a WHERE a.id = n.resource_id AND (a.user_id = ? OR ? = 'admin')"
                "))"
            )
            params.extend([user_id, user_role])

        if _table_exists(conn, "calendar"):
            has_acl = _table_exists(conn, "access_grant")
            if has_acl:
                grp_sql = ""
                grp_params: list[Any] = []
                if gids:
                    g_ph = ", ".join("?" for _ in gids)
                    grp_sql = f" OR (g.principal_type = 'group' AND g.principal_id IN ({g_ph}))"
                    grp_params.extend(sorted(gids))
                cal_acl = (
                    " OR EXISTS (SELECT 1 FROM access_grant g "
                    "WHERE g.resource_type = 'calendar' AND g.resource_id = c.id "
                    "AND g.permission IN ('read', 'write') AND ("
                    "(g.principal_type = 'user' AND g.principal_id IN ('*', ?)) "
                    "OR (g.principal_type = 'anyone' AND g.principal_id = '*' AND g.permission = 'read')"
                    f"{grp_sql}))"
                )
                cal_params: list[Any] = [user_id, user_role, user_id, *grp_params]
            else:
                cal_acl = ""
                cal_params = [user_id, user_role]
            ce_guard = ""
            if _table_exists(conn, "calendar_event"):
                ce_guard = (
                    " AND (n.object_type IS NOT 'calendar_event' OR EXISTS ("
                    "SELECT 1 FROM calendar_event ce WHERE ce.id = n.object_id "
                    "AND COALESCE(ce.is_cancelled, 0) = 0))"
                )
            vis_parts.append(
                f"(n.resource_type = 'calendar' AND EXISTS ("
                f"SELECT 1 FROM calendar c WHERE c.id = n.resource_id "
                f"AND (c.user_id = ? OR ? = 'admin'{cal_acl})){ce_guard})"
            )
            params.extend(cal_params)

        if _table_exists(conn, "chat"):
            has_acl = _table_exists(conn, "access_grant")
            if has_acl:
                grp_sql = ""
                grp_params = []
                if gids:
                    g_ph = ", ".join("?" for _ in gids)
                    grp_sql = f" OR (g.principal_type = 'group' AND g.principal_id IN ({g_ph}))"
                    grp_params.extend(sorted(gids))
                ch_acl = (
                    " OR EXISTS (SELECT 1 FROM access_grant g "
                    "WHERE g.resource_type = 'echo_channel' AND g.resource_id = ch.id "
                    "AND g.permission IN ('read', 'write') AND ("
                    "(g.principal_type = 'user' AND g.principal_id IN ('*', ?)) "
                    "OR (g.principal_type = 'anyone' AND g.principal_id = '*' AND g.permission = 'read')"
                    f"{grp_sql}))"
                )
                ch_params: list[Any] = [user_id, user_role, user_id, *grp_params]
            else:
                ch_acl = ""
                ch_params = [user_id, user_role]
            vis_parts.append(
                f"(n.resource_type = 'echo_channel' AND EXISTS ("
                f"SELECT 1 FROM chat ch WHERE ch.id = n.resource_id "
                f"AND (ch.user_id = ? OR ? = 'admin'{ch_acl})))"
            )
            params.extend(ch_params)

        # Tolérance lecture seule pour les archives V6 comment.* (EBKP1).
        if _table_exists(conn, "comment"):
            vis_parts.append(
                "(n.event_type IN ('comment.created', 'comment.replied', 'comment.mentioned') AND ("
                "n.object_type IS NOT 'comment' OR EXISTS ("
                "SELECT 1 FROM comment cm WHERE cm.id = n.object_id)))"
            )
        else:
            vis_parts.append("(n.event_type IN ('comment.created', 'comment.replied', 'comment.mentioned'))")

        sql = (
            f"n.user_id = ? AND n.event_type IN ({types_ph}) "
            f"AND ({' OR '.join(vis_parts)})"
        )
        return sql, params

    @staticmethod
    def _hydrate_notifications_conn(
        conn: sqlite3.Connection,
        rows: list[sqlite3.Row],
    ) -> list[dict[str, Any]]:
        if not rows:
            return []
        actor_ids = list({str(r["actor_id"]) for r in rows if r["actor_id"]})
        actors: dict[str, str] = {}
        if actor_ids and _table_exists(conn, "user"):
            for start in range(0, len(actor_ids), 500):
                chunk = actor_ids[start:start + 500]
                ph = ", ".join("?" for _ in chunk)
                u_rows = conn.execute(
                    f'SELECT id, name FROM "user" WHERE id IN ({ph})',
                    chunk,
                ).fetchall()
                for u in u_rows:
                    actors[str(u["id"])] = str(u["name"] or "")
        items: list[dict[str, Any]] = []
        for r in rows:
            data = _json_loads(r["data"], {})
            if not isinstance(data, dict):
                data = {}
            aid = str(r["actor_id"]) if r["actor_id"] else None
            actor_obj = {"id": aid, "name": actors.get(aid, "")} if aid else None
            raw_preview = data.get("preview")
            preview = (
                str(raw_preview)[:_MAX_NOTIFICATION_PREVIEW_LEN]
                if raw_preview is not None
                else None
            )
            items.append(
                {
                    "id": str(r["id"]),
                    "user_id": str(r["user_id"]),
                    "event_type": str(r["event_type"]),
                    "event_key": str(r["event_key"]),
                    "actor_type": str(r["actor_type"]),
                    "actor_id": aid,
                    "actor": actor_obj,
                    "resource_type": r["resource_type"],
                    "resource_id": r["resource_id"],
                    "object_type": r["object_type"],
                    "object_id": r["object_id"],
                    "title": data.get("title"),
                    "preview": preview,
                    "data": data,
                    "seen_at": str(r["seen_at"]) if r["seen_at"] is not None else None,
                    "read_at": str(r["read_at"]) if r["read_at"] is not None else None,
                    "created_at": str(r["created_at"]),
                    "updated_at": str(r["updated_at"]),
                }
            )
        return items

    @staticmethod
    def _insert_notifications_sync(
        recipients: dict[str, str],
        event_key: str,
        actor_id: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        object_type: Optional[str] = None,
        object_id: Optional[str] = None,
        data: Optional[dict[str, Any]] = None,
    ) -> set[str]:
        if not recipients:
            return set()
        if not _to_bool(HostConfig._get_sync("notifications.enable", True), default=True):
            return set()
        if not isinstance(event_key, str) or not (1 <= len(event_key) <= _MAX_NOTIFICATION_EVENT_KEY_LEN):
            raise ValueError(f"event_key length must be between 1 and {_MAX_NOTIFICATION_EVENT_KEY_LEN}")
        if (resource_type is None) != (resource_id is None):
            raise ValueError("resource_type and resource_id must be provided together")
        if (object_type is None) != (object_id is None):
            raise ValueError("object_type and object_id must be provided together")
        for ev_type in recipients.values():
            if ev_type not in _NOTIFICATION_EVENT_TYPES_V7:
                raise ValueError(f"Unsupported notification event_type: {ev_type}")

        payload_json = _json_dumps(data if isinstance(data, dict) else {})
        actor_type = "user" if actor_id else "system"
        now_ns = time.time_ns()
        inserted: set[str] = set()
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return set()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for uid, ev_type in recipients.items():
                    clean_uid = str(uid or "")
                    if not clean_uid:
                        continue
                    if ev_type.startswith("channel.") and actor_id and clean_uid == str(actor_id):
                        continue
                    row = conn.execute(
                        "INSERT INTO notification "
                        "(id, user_id, event_type, event_key, actor_type, actor_id, "
                        "resource_type, resource_id, object_type, object_id, data, "
                        "seen_at, read_at, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?) "
                        "ON CONFLICT(user_id, event_key) DO NOTHING RETURNING user_id",
                        (
                            str(uuid.uuid4()),
                            clean_uid,
                            ev_type,
                            event_key,
                            actor_type,
                            str(actor_id) if actor_id else None,
                            resource_type,
                            resource_id,
                            object_type,
                            object_id,
                            payload_json,
                            now_ns,
                            now_ns,
                        ),
                    ).fetchone()
                    if row is not None:
                        inserted.add(str(row["user_id"]))
                conn.commit()
                return inserted
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def insert_notifications(
        cls,
        *,
        recipients: dict[str, str],
        event_key: str,
        actor_id: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        object_type: Optional[str] = None,
        object_id: Optional[str] = None,
        data: Optional[dict[str, Any]] = None,
    ) -> set[str]:
        return await asyncio.to_thread(
            cls._insert_notifications_sync,
            recipients,
            event_key,
            actor_id,
            resource_type,
            resource_id,
            object_type,
            object_id,
            data,
        )

    @classmethod
    def _list_inbox_conn(
        cls,
        conn: sqlite3.Connection,
        user_id: str,
        user_role: str,
        cursor: Optional[str],
        limit: int,
    ) -> dict[str, Any]:
        eff_limit = max(1, min(100, int(limit)))
        vis_sql, params = cls._visible_where_sql(conn, user_id, user_role)
        where_sql = vis_sql
        if cursor is not None:
            cur_ts, cur_id = _parse_notification_cursor(cursor)
            where_sql = f"{vis_sql} AND (n.created_at < ? OR (n.created_at = ? AND n.id < ?))"
            params = [*params, cur_ts, cur_ts, cur_id]
        rows = conn.execute(
            f"SELECT n.* FROM notification n WHERE {where_sql} "
            "ORDER BY n.created_at DESC, n.id DESC LIMIT ?",
            [*params, eff_limit + 1],
        ).fetchall()
        has_more = len(rows) > eff_limit
        page_rows = rows[:eff_limit]
        items = cls._hydrate_notifications_conn(conn, page_rows)
        next_cursor = f"{items[-1]['created_at']}:{items[-1]['id']}" if has_more and items else None
        return {"items": items, "next_cursor": next_cursor}

    @classmethod
    def _list_inbox_sync(
        cls,
        user_id: str,
        user_role: str = "user",
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        if cursor is not None:
            _parse_notification_cursor(cursor)
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "notification"):
                    return {"items": [], "next_cursor": None}
                return cls._list_inbox_conn(conn, user_id, user_role, cursor, limit)
        except FileNotFoundError:
            return {"items": [], "next_cursor": None}

    @classmethod
    async def list_inbox(
        cls,
        user_id: str,
        *,
        user_role: str = "user",
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(cls._list_inbox_sync, user_id, user_role, cursor, limit)

    @classmethod
    def _count_unseen_conn(cls, conn: sqlite3.Connection, user_id: str, user_role: str) -> int:
        vis_sql, params = cls._visible_where_sql(conn, user_id, user_role)
        row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM notification n WHERE {vis_sql} AND n.seen_at IS NULL",
            params,
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @classmethod
    def _count_unseen_sync(cls, user_id: str, user_role: str = "user") -> int:
        try:
            with open_webui_db(readonly=True) as conn:
                if not _table_exists(conn, "notification"):
                    return 0
                return cls._count_unseen_conn(conn, user_id, user_role)
        except FileNotFoundError:
            return 0

    @classmethod
    async def count_unseen(cls, user_id: str, *, user_role: str = "user") -> int:
        return await asyncio.to_thread(cls._count_unseen_sync, user_id, user_role)

    @classmethod
    def _open_inbox_sync(
        cls,
        user_id: str,
        user_role: str = "user",
        limit: int = 20,
    ) -> dict[str, Any]:
        now = time.time_ns()
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return {
                    "items": [],
                    "next_cursor": None,
                    "acknowledged_count": 0,
                    "acknowledged_at": str(now),
                    "count": 0,
                }
            conn.execute("BEGIN IMMEDIATE")
            try:
                vis_sql, params = cls._visible_where_sql(conn, user_id, user_role)
                ack_rows = conn.execute(
                    "UPDATE notification SET seen_at = ?, updated_at = ? "
                    f"WHERE id IN (SELECT n.id FROM notification n WHERE {vis_sql} AND n.seen_at IS NULL) "
                    "RETURNING id",
                    [now, now, *params],
                ).fetchall()
                acknowledged_count = len(ack_rows)
                page = cls._list_inbox_conn(conn, user_id, user_role, None, limit)
                for item in page["items"]:
                    item["is_new"] = item["seen_at"] == str(now) or item["seen_at"] is None
                remaining_unseen = cls._count_unseen_conn(conn, user_id, user_role)
                conn.commit()
                return {
                    **page,
                    "acknowledged_count": acknowledged_count,
                    "acknowledged_at": str(now),
                    "count": remaining_unseen,
                }
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def open_inbox(
        cls,
        user_id: str,
        *,
        user_role: str = "user",
        limit: int = 20,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(cls._open_inbox_sync, user_id, user_role, limit)

    @classmethod
    def _mark_read_sync(
        cls,
        notification_id: str,
        user_id: str,
        user_role: str = "user",
    ) -> Optional[dict[str, Any]]:
        if not notification_id or not user_id:
            return None
        now = time.time_ns()
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                vis_sql, params = cls._visible_where_sql(conn, user_id, user_role)
                row = conn.execute(
                    "UPDATE notification SET "
                    "seen_at = COALESCE(seen_at, ?), "
                    "read_at = COALESCE(read_at, ?), "
                    "updated_at = ? "
                    f"WHERE id = ? AND id IN (SELECT n.id FROM notification n WHERE {vis_sql}) "
                    "RETURNING *",
                    [now, now, now, notification_id, *params],
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                item = cls._hydrate_notifications_conn(conn, [row])[0]
                conn.commit()
                return item
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def mark_read(
        cls,
        notification_id: str,
        user_id: str,
        *,
        user_role: str = "user",
    ) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._mark_read_sync, notification_id, user_id, user_role)

    @staticmethod
    def _update_notifications_read_at_by_resource_id_sync(
        user_id: str,
        resource_type: str,
        resource_id: str,
    ) -> bool:
        if not user_id or not resource_type or not resource_id:
            return False
        now = time.time_ns()
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return False
            cur = conn.execute(
                "UPDATE notification SET "
                "seen_at = COALESCE(seen_at, ?), "
                "read_at = COALESCE(read_at, ?), "
                "updated_at = ? "
                "WHERE user_id = ? AND resource_type = ? AND resource_id = ? AND read_at IS NULL",
                (now, now, now, user_id, resource_type, resource_id),
            )
            conn.commit()
            return cur.rowcount > 0

    @classmethod
    async def update_notifications_read_at_by_resource_id(
        cls,
        *,
        user_id: str,
        resource_type: str,
        resource_id: str,
    ) -> bool:
        return await asyncio.to_thread(
            cls._update_notifications_read_at_by_resource_id_sync,
            user_id,
            resource_type,
            resource_id,
        )

    @classmethod
    def _delete_notification_sync(
        cls,
        notification_id: str,
        user_id: str,
        user_role: str = "user",
    ) -> Optional[dict[str, Any]]:
        if not notification_id or not user_id:
            return None
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return None
            conn.execute("BEGIN IMMEDIATE")
            try:
                vis_sql, params = cls._visible_where_sql(conn, user_id, user_role)
                row = conn.execute(
                    f"DELETE FROM notification WHERE id = ? AND id IN (SELECT n.id FROM notification n WHERE {vis_sql}) "
                    "RETURNING id",
                    [notification_id, *params],
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                remaining = cls._count_unseen_conn(conn, user_id, user_role)
                conn.commit()
                return {"ok": True, "id": str(row["id"]), "count": remaining}
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def delete_notification(
        cls,
        notification_id: str,
        user_id: str,
        *,
        user_role: str = "user",
    ) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(cls._delete_notification_sync, notification_id, user_id, user_role)

    @classmethod
    def _clear_inbox_sync(cls, user_id: str, user_role: str = "user") -> dict[str, Any]:
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return {"ok": True, "deleted": 0, "count": 0}
            conn.execute("BEGIN IMMEDIATE")
            try:
                vis_sql, params = cls._visible_where_sql(conn, user_id, user_role)
                cur = conn.execute(
                    f"DELETE FROM notification WHERE id IN (SELECT n.id FROM notification n WHERE {vis_sql})",
                    params,
                )
                conn.commit()
                return {"ok": True, "deleted": cur.rowcount, "count": 0}
            except Exception:
                conn.rollback()
                raise

    @classmethod
    async def clear_inbox(cls, user_id: str, *, user_role: str = "user") -> dict[str, Any]:
        return await asyncio.to_thread(cls._clear_inbox_sync, user_id, user_role)

    @staticmethod
    def _delete_notifications_sync(
        resource_type: Optional[str] = None,
        resource_ids: Optional[list[str]] = None,
        object_type: Optional[str] = None,
        object_ids: Optional[list[str]] = None,
    ) -> set[str]:
        clauses: list[str] = []
        params: list[Any] = []
        if resource_type is not None:
            clauses.append("resource_type = ?")
            params.append(resource_type)
        if resource_ids is not None:
            clean_rids = [str(x) for x in resource_ids if x]
            if not clean_rids:
                return set()
            ph = ", ".join("?" for _ in clean_rids)
            clauses.append(f"resource_id IN ({ph})")
            params.extend(clean_rids)
        if object_type is not None:
            clauses.append("object_type = ?")
            params.append(object_type)
        if object_ids is not None:
            clean_oids = [str(x) for x in object_ids if x]
            if not clean_oids:
                return set()
            ph = ", ".join("?" for _ in clean_oids)
            clauses.append(f"object_id IN ({ph})")
            params.extend(clean_oids)
        if not clauses:
            return set()
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return set()
            rows = conn.execute(
                f"DELETE FROM notification WHERE {' AND '.join(clauses)} RETURNING user_id",
                params,
            ).fetchall()
            conn.commit()
            return {str(r["user_id"]) for r in rows if r["user_id"]}

    @classmethod
    async def delete_notifications(
        cls,
        *,
        resource_type: Optional[str] = None,
        resource_ids: Optional[list[str]] = None,
        object_type: Optional[str] = None,
        object_ids: Optional[list[str]] = None,
    ) -> set[str]:
        return await asyncio.to_thread(
            cls._delete_notifications_sync,
            resource_type,
            resource_ids,
            object_type,
            object_ids,
        )

    @staticmethod
    def _delete_user_notifications_sync(user_id: str) -> None:
        if not user_id:
            return
        with open_webui_db(readonly=False) as conn:
            if not _table_exists(conn, "notification"):
                return
            conn.execute("DELETE FROM notification WHERE user_id = ?", (user_id,))
            conn.commit()

    @classmethod
    async def delete_user_notifications(cls, user_id: str) -> None:
        await asyncio.to_thread(cls._delete_user_notifications_sync, user_id)
