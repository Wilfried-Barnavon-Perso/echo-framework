# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo State Manager
author: Wilfried BARNAVON
version: 6.50.4.1
description: Gestionnaire d'état SQLite et RAG.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.50.4.1: Conservation des thoughtSignature secondaires distinctes dans content_json lors de save_thread_step (ex: parts image multiples Nano Banana 3).
# 6.44.1.1: Ajout de 'shell' dans SAFE_PUBLIC_VAULT_FIELD_IDS pour exposition non-secrète du profil shell SSH.
# 6.43.14.1: Remontée top-level des imports echo_crypto, datetime et AGY_BASE_URLS.
# 6.40.1.1: Ajout de delete_session_setting (@_session_scope()) WAL-safe dans EchoStateManager.
# 6.39.6.1: Normalisation default_mode via normalize_desktop_mode (private -> local_only).
import contextlib
import functools
import hashlib
import hmac
import os
import secrets
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import orjson as json
import orjson as std_json

from echo_constants import (
    AGY_BASE_URLS,
    DESKTOP_DEVICE_ID_PREFIX,
    DESKTOP_MODE_LOCAL_ONLY,
    DESKTOP_PAIRING_PREFIX,
    DESKTOP_PAIRING_TTL_SEC,
    DESKTOP_TOKEN_IDLE_TTL_SEC,
    DESKTOP_TOKEN_PREFIX,
    ECHO_TURN_CONTEXT,
    ECHO_UPLOADS_TRANSIT_DIR,
    ECHO_USERS_ROOT,
    FILE_INGESTION_STATUS,
    get_codex_workspace_resource_type,
    normalize_desktop_mode,
    parse_desktop_prefixed_secret,
)
from echo_db_schema import (
    DB_KIND_IDENTITY,
    DB_KIND_SESSION,
    EchoDbMissingError,
    ensure_db,
    open_db,
)
from echo_paths import (
    format_codex_storage_path,
    get_echo_identity_db_path,
    get_echo_session_path,
    resolve_upload_file_path,
    sanitize_echo_id,
)
from echo_crypto import decrypt_vault_payload, encrypt_vault_payload

SAFE_PUBLIC_VAULT_FIELD_IDS = frozenset(
    {
        "description",
        "host",
        "port",
        "user",
        "certificate",
        "shell",
        "url",
        "transport",
        "command",
        "args",
        "USER_GOOGLE_EMAIL",
        "GOOGLE_OAUTH_CLIENT_ID",
        "MICROSOFT_MCP_CLIENT_ID",
        "MICROSOFT_MCP_TENANT_ID",
        "FRANCE_TRAVAIL_CLIENT_ID",
    }
)

KV_SECRET_FIELD_IDS = frozenset({"env", "headers"})


def _session_scope(default_return: Any = None):
    """Garde-fou d'étanchéité interdisant l'accès aux tables de session sans chat_id."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, *args, **kwargs):
            if not self.chat_id:
                print(f"[EchoStateManager] {func.__name__} ignoré : portée session requise (chat_id absent).")
                return default_return() if callable(default_return) else default_return
            return func(self, *args, **kwargs)
        return wrapper
    return decorator


class BranchShadowsList(list):
    """Liste ordonnée d'ombres conversationnelles supportant l'accès rétrocompatible par clés (dict)."""
    def keys(self):
        return [r.get("message_id") for r in self if isinstance(r, dict) and r.get("message_id")]

    def __eq__(self, other):
        if isinstance(other, dict) and len(other) == 0 and len(self) == 0:
            return True
        return super().__eq__(other)

    def __getitem__(self, item):
        res = super().__getitem__(item)
        if isinstance(item, slice):
            return BranchShadowsList(res)
        return res


class EchoStateManager:
    _VERIFIED_IDENTITY_DBS: Set[str] = set()

    def __init__(self, user_id: str = "system", chat_id: Optional[str] = None, db_root_dir: Optional[str] = None):
        if user_id and "/" in str(user_id):
            self.user_id = "system"
        else:
            self.user_id = user_id
        self.chat_id = chat_id
        self.safe_uid = sanitize_echo_id(self.user_id)

        if db_root_dir is None or db_root_dir == ECHO_USERS_ROOT:
            self.identity_db_path = get_echo_identity_db_path(self.user_id)
            self.session_dir = os.path.dirname(get_echo_session_path(self.user_id, self.chat_id, "db")) if chat_id else os.path.dirname(self.identity_db_path)
            self.db_path = get_echo_session_path(self.user_id, self.chat_id, "db") if chat_id else self.identity_db_path
            self.user_dir = os.path.dirname(self.identity_db_path)
        else:
            self.user_dir = os.path.join(db_root_dir, self.safe_uid)
            self.identity_db_path = os.path.join(self.user_dir, "identity.db")
            self.session_dir = os.path.join(self.user_dir, "chats", sanitize_echo_id(chat_id)) if chat_id else self.user_dir
            self.db_path = os.path.join(self.session_dir, "session.db") if chat_id else self.identity_db_path

    @contextlib.contextmanager
    def _get_connection(self, readonly: bool = False):
        """Ouvre une connexion sur la base courante (session.db si chat_id, sinon identity.db)."""
        if not readonly and not os.path.exists(self.db_path):
            kind = DB_KIND_SESSION if self.chat_id else DB_KIND_IDENTITY
            ensure_db(self.db_path, kind)
        conn = open_db(self.db_path, readonly=readonly)
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def _get_identity_connection(self, readonly: bool = False):
        """Ouvre une connexion pointant exclusivement vers identity.db."""
        if not readonly and (not os.path.exists(self.identity_db_path) or self.identity_db_path not in self._VERIFIED_IDENTITY_DBS):
            ensure_db(self.identity_db_path, DB_KIND_IDENTITY)
            self._VERIFIED_IDENTITY_DBS.add(self.identity_db_path)
        conn = open_db(self.identity_db_path, readonly=readonly)
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def _write_tx(self, identity: bool = False):
        """Ouvre une transaction d'écriture immédiate (BEGIN IMMEDIATE) pour prévenir les deadlocks de promotion WAL."""
        conn_cm = self._get_identity_connection() if identity else self._get_connection()
        with conn_cm as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _read_setting_dict(conn: sqlite3.Connection, key: str) -> dict:
        row = conn.execute("SELECT value FROM echo_settings WHERE key = ?", (key,)).fetchone()
        if row and row[0]:
            try:
                parsed = std_json.loads(row[0])
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return {}

    # =========================================================================
    # SUTURE & SHADOWS (SESSION.DB)
    # =========================================================================

    @_session_scope()
    def save_message_shadow(
        self,
        message_id: str,
        chat_id: str,
        role: str,
        parts: List[dict],
        updated_at: Optional[int] = None,
        model_id: Optional[str] = None,
        parent_id: Optional[str] = None,
    ):
        """Persiste une ombre de message dans message_shadows (chat_id conservé pour compatibilité, ignoré en SQL)."""
        if not message_id:
            return
        ts = updated_at if updated_at is not None else int(time.time())
        norm_parent_id = str(parent_id) if parent_id else None
        try:
            with self._write_tx() as conn:
                conn.execute("""
                    INSERT INTO message_shadows (message_id, parent_id, role, full_parts_json, model_id, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(message_id) DO UPDATE SET
                        parent_id = COALESCE(excluded.parent_id, message_shadows.parent_id),
                        role = excluded.role,
                        full_parts_json = excluded.full_parts_json,
                        model_id = COALESCE(excluded.model_id, message_shadows.model_id),
                        updated_at = excluded.updated_at
                """, (message_id, norm_parent_id, role, json.dumps(parts).decode('utf-8'), model_id, ts))
                if model_id:
                    self.save_session_setting('last_model_id', model_id, conn=conn)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[ECHO_DEBUG_FATAL] Erreur écriture save_message_shadow: {e}")

    @_session_scope()
    def get_message_shadow(self, message_id: str, updated_at: Optional[int] = None) -> Optional[List[dict]]:
        if not message_id:
            return None
        try:
            with self._get_connection(readonly=True) as conn:
                if updated_at is not None:
                    row = conn.execute(
                        "SELECT full_parts_json FROM message_shadows WHERE message_id = ? AND updated_at = ?",
                        (message_id, int(updated_at)),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT full_parts_json FROM message_shadows WHERE message_id = ? ORDER BY updated_at DESC LIMIT 1",
                        (message_id,),
                    ).fetchone()
                if row and row[0]:
                    return std_json.loads(row[0])
        except EchoDbMissingError:
            return None
        except Exception as e:
            print(f"[ECHO_DEBUG_FATAL] Erreur lecture get_message_shadow: {e}")
        return None

    @_session_scope()
    def get_shadow(self, message_id: str, updated_at: Optional[int] = None) -> Optional[List[dict]]:
        """Alias pour la lecture d'une ombre de message avec updated_at facultatif."""
        return self.get_message_shadow(message_id, updated_at=updated_at)

    @_session_scope()
    def save_shadow(
        self,
        message_id: str,
        parts: List[dict],
        role: str = "user",
        updated_at: Optional[int] = None,
        model_id: Optional[str] = None,
        parent_id: Optional[str] = None,
    ):
        """Alias pour persister une ombre de message."""
        return self.save_message_shadow(
            message_id=message_id,
            chat_id=self.chat_id or "",
            role=role,
            parts=parts,
            updated_at=updated_at,
            model_id=model_id,
            parent_id=parent_id,
        )

    @_session_scope(0)
    def sync_shadow_parent_ids(self, parent_map: Dict[str, Optional[str]]) -> int:
        """Synchronise différentiellement les parent_id de message_shadows avec l'arbre actif."""
        if not parent_map:
            return 0
        norm_map: Dict[str, Optional[str]] = {
            str(k): (str(v) if v else None)
            for k, v in parent_map.items()
            if k
        }
        if not norm_map:
            return 0
        try:
            with self._get_connection(readonly=True) as conn:
                keys_list = list(norm_map.keys())
                to_update: List[Tuple[Optional[str], str]] = []
                for i in range(0, len(keys_list), 500):
                    chunk = keys_list[i:i + 500]
                    placeholders = ", ".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT message_id, parent_id FROM message_shadows WHERE message_id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    for mid, cur_pid in rows:
                        s_mid = str(mid)
                        cur_norm = str(cur_pid) if cur_pid else None
                        target_pid = norm_map.get(s_mid)
                        if cur_norm != target_pid:
                            to_update.append((target_pid, s_mid))
            if to_update:
                with self._write_tx() as conn:
                    conn.executemany(
                        "UPDATE message_shadows SET parent_id = ? WHERE message_id = ?",
                        to_update,
                    )
                return len(to_update)
        except EchoDbMissingError:
            return 0
        except Exception as e:
            print(f"[EchoStateManager] sync_shadow_parent_ids error: {e}")
        return 0

    @_session_scope(list)
    def get_shadow_branch_lineage(self, leaf_message_id: str) -> List[Dict[str, Any]]:
        """Remonte la lignée causale (leaf -> parent_id -> ... -> root) dans message_shadows.

        Inclut une garde anti-cycle stricte (visited) et retourne la liste ordonnée chronologiquement
        (de la racine vers leaf_message_id).
        """
        if not leaf_message_id:
            return []
        lineage: List[Dict[str, Any]] = []
        visited: set = set()
        curr_id: Optional[str] = str(leaf_message_id)
        try:
            with self._get_connection(readonly=True) as conn:
                while curr_id and curr_id not in visited:
                    visited.add(curr_id)
                    row = conn.execute(
                        "SELECT message_id, parent_id, role, full_parts_json, model_id, updated_at "
                        "FROM message_shadows WHERE message_id = ?",
                        (curr_id,),
                    ).fetchone()
                    if not row:
                        break
                    mid, pid, role, raw_parts, model_id, updated_at = row
                    try:
                        parts = std_json.loads(raw_parts) if raw_parts else []
                    except Exception:
                        parts = []
                    norm_pid = str(pid) if pid else None
                    lineage.append({
                        "message_id": str(mid),
                        "parent_id": norm_pid,
                        "role": role,
                        "parts": parts,
                        "full_parts_json": raw_parts,
                        "model_id": model_id,
                        "updated_at": int(updated_at or 0),
                    })
                    curr_id = norm_pid
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] get_shadow_branch_lineage error: {e}")
            return []

        lineage.reverse()
        return lineage

    @_session_scope()
    def save_call_bridge(self, call_id: str, signature: str, function_name: str, args: dict = None, message_id: Optional[str] = None):
        try:
            with self._write_tx() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO call_bridge (call_id, signature, function_name, args_json, message_id, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                    (call_id, signature, function_name, json.dumps(args).decode('utf-8') if args is not None else None, message_id, int(time.time())),
                )
            if self.chat_id:
                try:
                    from echo_subagent_hub import bump_cognition_seq
                    bump_cognition_seq(self.chat_id)
                except Exception:
                    pass
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] save_call_bridge error: {e}")

    @_session_scope()
    def get_call_bridge(self, call_id: str) -> Optional[dict]:
        try:
            with self._get_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT signature, function_name, args_json FROM call_bridge WHERE call_id = ?",
                    (call_id,),
                ).fetchone()
                if row:
                    return {"signature": row[0], "name": row[1], "args": std_json.loads(row[2]) if row[2] else {}}
        except EchoDbMissingError:
            return None
        except Exception as e:
            print(f"[EchoStateManager] get_call_bridge error: {e}")
        return None

    @_session_scope()
    def get_signature_by_id(self, message_id: str) -> Optional[str]:
        if not message_id:
            return None
        try:
            with self._get_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT full_parts_json FROM message_shadows WHERE message_id = ?",
                    (message_id,),
                ).fetchone()
                if not row or not row[0]:
                    return None
                data = std_json.loads(row[0])
                last_sig: Optional[str] = None
                if isinstance(data, list):
                    if data and isinstance(data[0], dict) and "role" in data[0]:
                        for msg in data:
                            if isinstance(msg, dict):
                                for p in msg.get("parts", []):
                                    if isinstance(p, dict) and p.get("thoughtSignature"):
                                        last_sig = p["thoughtSignature"]
                    else:
                        for p in data:
                            if isinstance(p, dict) and p.get("thoughtSignature"):
                                last_sig = p["thoughtSignature"]
                return last_sig
        except EchoDbMissingError:
            return None
        except Exception as e:
            print(f"[EchoStateManager] get_signature_by_id error: {e}")
        return None

    @_session_scope()
    def get_last_active_model(self) -> Optional[str]:
        return self.get_session_setting('last_model_id')

    # =========================================================================
    # IDENTITY VAULT (CRUD CHIFFRÉ AES-256-GCM ISOLÉ SUR IDENTITY.DB)
    # =========================================================================

    def _decrypt_vault_row(self, service: str, account_id: str, raw_creds: str) -> str:
        """Déchiffre en lecture seule pure une entrée du Vault (retourne '' si l'entrée est corrompue)."""
        try:
            return decrypt_vault_payload(raw_creds, self.user_id, service, account_id)
        except Exception:
            return ""

    def save_vault_credential(
        self,
        service: str,
        account_id: str,
        credentials: str,
        raise_on_error: bool = False,
    ) -> None:
        """Chiffre en AES-256-GCM (AAD=user_id:service:account_id) et persiste une identité dans identity_vault."""
        enc_creds = encrypt_vault_payload(credentials, self.user_id, service, account_id)
        try:
            with self._write_tx(identity=True) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO identity_vault (user_id, service, account_id, credentials) "
                    "VALUES (?, ?, ?, ?)",
                    (self.user_id, service, account_id, enc_creds),
                )
        except EchoDbMissingError:
            if raise_on_error:
                raise
        except Exception as e:
            print(f"[EchoStateManager] save_vault_credential error: {e}")
            if raise_on_error:
                raise

    def get_vault_credential(
        self,
        service: str,
        account_id: Optional[str] = None,
        allow_single_fallback: bool = False,
    ) -> str:
        """Récupère et déchiffre une identité depuis identity_vault."""
        try:
            with self._get_identity_connection(readonly=True) as conn:
                row = None
                if account_id:
                    row = conn.execute(
                        "SELECT account_id, credentials FROM identity_vault WHERE user_id = ? AND service = ? AND account_id = ? LIMIT 1",
                        (self.user_id, service, account_id),
                    ).fetchone()
                    if not row and allow_single_fallback:
                        rows = conn.execute(
                            "SELECT account_id, credentials FROM identity_vault WHERE user_id = ? AND service = ? LIMIT 2",
                            (self.user_id, service),
                        ).fetchall()
                        if len(rows) == 1:
                            row = rows[0]
                else:
                    row = conn.execute(
                        "SELECT account_id, credentials FROM identity_vault WHERE user_id = ? AND service = ? LIMIT 1",
                        (self.user_id, service),
                    ).fetchone()
                if not row or not row[1]:
                    return ""
                return self._decrypt_vault_row(service, row[0], row[1])
        except EchoDbMissingError:
            return ""
        except Exception as e:
            print(f"[EchoStateManager] get_vault_credential error: {e}")
            return ""

    def list_vault_credentials(self, service: str) -> List[tuple]:
        """Retourne [(account_id, decrypted_credentials), ...] pour un service donné."""
        results = []
        try:
            with self._get_identity_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT account_id, credentials FROM identity_vault WHERE user_id = ? AND service = ?",
                    (self.user_id, service),
                ).fetchall()
                for acc_id, raw_creds in rows:
                    results.append((acc_id, self._decrypt_vault_row(service, acc_id, raw_creds or "")))
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] list_vault_credentials error: {e}")
        return results

    def list_vault_services(self) -> List[str]:
        """Liste les services disposant d'au moins une identité configurée."""
        try:
            with self._get_identity_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT DISTINCT service FROM identity_vault WHERE user_id = ?",
                    (self.user_id,),
                ).fetchall()
                return [r[0] for r in rows] if rows else []
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] list_vault_services error: {e}")
            return []

    def list_vault_accounts(self) -> List[dict]:
        """Liste les couples {service, account_id} sans lire ni déchiffrer la colonne credentials."""
        try:
            with self._get_identity_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT service, account_id FROM identity_vault WHERE user_id = ?",
                    (self.user_id,),
                ).fetchall()
                return [{"service": r[0], "account_id": r[1]} for r in rows]
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] list_vault_accounts error: {e}")
            return []

    def has_vault_credential(self, service: str, account_id: str) -> bool:
        """Vérifie en O(1) l'existence d'un secret non vide dans identity_vault."""
        try:
            with self._get_identity_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT 1 FROM identity_vault WHERE user_id = ? AND service = ? AND account_id = ? AND credentials IS NOT NULL AND credentials != ''",
                    (self.user_id, service, account_id),
                ).fetchone()
                return row is not None
        except EchoDbMissingError:
            return False
        except Exception as e:
            print(f"[EchoStateManager] has_vault_credential error: {e}")
            return False

    def delete_vault_credential(
        self,
        service: str,
        account_id: str,
        raise_on_error: bool = False,
    ) -> None:
        """Supprime une identité de identity_vault."""
        try:
            with self._write_tx(identity=True) as conn:
                conn.execute(
                    "DELETE FROM identity_vault WHERE user_id = ? AND service = ? AND account_id = ?",
                    (self.user_id, service, account_id),
                )
        except EchoDbMissingError:
            if raise_on_error:
                raise
        except Exception as e:
            print(f"[EchoStateManager] delete_vault_credential error: {e}")
            if raise_on_error:
                raise

    @staticmethod
    def _coerce_kv_dict(raw_val: Any) -> Optional[Dict[str, str]]:
        """Normalise un dict ou une chaîne JSON dict en dictionnaire {clé: valeur}."""
        d = None
        if isinstance(raw_val, dict):
            d = raw_val
        elif isinstance(raw_val, str) and raw_val.strip():
            try:
                parsed = json.loads(raw_val)
                if isinstance(parsed, dict):
                    d = parsed
            except Exception:
                d = None
        if not isinstance(d, dict):
            return None
        return {str(k).strip(): str(v) for k, v in d.items() if str(k).strip() and v is not None}

    def list_vault_entries_safe(self) -> List[Dict[str, Any]]:
        """Liste les entrées du Vault avec projection sûre des champs publics (sans aucun secret)."""
        entries: List[Dict[str, Any]] = []
        try:
            with self._get_identity_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT service, account_id, credentials FROM identity_vault "
                    "WHERE user_id = ? ORDER BY service ASC, account_id ASC",
                    (self.user_id,),
                ).fetchall()
                for service, account_id, raw_creds in rows:
                    plain = self._decrypt_vault_row(service, account_id, raw_creds or "")
                    parsed = None
                    if plain:
                        try:
                            parsed = json.loads(plain)
                        except Exception:
                            parsed = None

                    secret_kv_keys: Dict[str, List[str]] = {}
                    if isinstance(parsed, dict):
                        is_structured = True
                        public_fields: Dict[str, Any] = {}
                        configured_secret_fields: List[str] = []
                        for k, v in parsed.items():
                            if v is None or str(v).strip() == "":
                                continue
                            if k in KV_SECRET_FIELD_IDS:
                                kv_d = self._coerce_kv_dict(v)
                                non_empty = sorted(
                                    sk for sk, sv in (kv_d or {}).items() if str(sv).strip() != ""
                                )
                                if non_empty:
                                    secret_kv_keys[str(k)] = non_empty
                                    configured_secret_fields.append(str(k))
                            elif k in SAFE_PUBLIC_VAULT_FIELD_IDS:
                                public_fields[str(k)] = (
                                    json.dumps(v).decode("utf-8") if isinstance(v, (list, dict)) else str(v)
                                )
                            else:
                                configured_secret_fields.append(str(k))
                    else:
                        is_structured = False
                        public_fields = {}
                        configured_secret_fields = ["secret"] if plain.strip() else []

                    entries.append(
                        {
                            "service": service,
                            "account_id": account_id,
                            "has_secret": True,
                            "is_structured": is_structured,
                            "public_fields": public_fields,
                            "configured_secret_fields": sorted(configured_secret_fields),
                            "secret_kv_keys": secret_kv_keys,
                        }
                    )
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] list_vault_entries_safe error: {e}")
            return []
        return entries

    def merge_vault_credential_update(
        self,
        service: str,
        account_id: str,
        incoming_secret: str,
        clear_fields: Optional[List[str]] = None,
    ) -> str:
        """Fusionne une mise à jour partielle sur une entrée existante du Vault sans perdre les secrets inchangés."""
        with self._write_tx(identity=True) as conn:
            row = conn.execute(
                "SELECT credentials FROM identity_vault WHERE user_id = ? AND service = ? AND account_id = ? LIMIT 1",
                (self.user_id, service, account_id),
            ).fetchone()
            if not row:
                raise KeyError(f"Entrée introuvable dans le coffre : {service}/{account_id}")

            existing_plain = self._decrypt_vault_row(service, account_id, row[0] or "")

            existing_dict = None
            if existing_plain and existing_plain.strip():
                try:
                    parsed_ex = json.loads(existing_plain)
                    if isinstance(parsed_ex, dict):
                        existing_dict = parsed_ex
                except Exception:
                    existing_dict = None

            incoming_dict = None
            if not (incoming_secret or "").strip():
                incoming_dict = {}
            else:
                try:
                    parsed_in = json.loads(incoming_secret)
                    if isinstance(parsed_in, dict):
                        incoming_dict = parsed_in
                except Exception:
                    incoming_dict = None

            if isinstance(existing_dict, dict) and isinstance(incoming_dict, dict):
                merged = dict(existing_dict)
                clear_set = set(clear_fields or [])
                for cf in clear_set:
                    merged.pop(cf, None)
                for k, v in incoming_dict.items():
                    if k in KV_SECRET_FIELD_IDS and k not in clear_set:
                        ex_kv = self._coerce_kv_dict(existing_dict.get(k)) or {}
                        in_kv = self._coerce_kv_dict(v)
                        if in_kv is not None:
                            new_kv: Dict[str, str] = {}
                            for sub_k, sub_v in in_kv.items():
                                if str(sub_v).strip() != "":
                                    new_kv[sub_k] = str(sub_v)
                                elif sub_k in ex_kv:
                                    new_kv[sub_k] = ex_kv[sub_k]
                            if new_kv:
                                merged[k] = new_kv
                            else:
                                merged.pop(k, None)
                            continue
                    if v is not None and str(v).strip() != "":
                        merged[k] = v
                final_plain = json.dumps(merged).decode("utf-8")
            else:
                if clear_fields and not (incoming_secret or "").strip():
                    final_plain = existing_plain
                else:
                    final_plain = incoming_secret if (incoming_secret or "").strip() else existing_plain

            enc_creds = encrypt_vault_payload(final_plain, self.user_id, service, account_id)
            conn.execute(
                "INSERT OR REPLACE INTO identity_vault (user_id, service, account_id, credentials) VALUES (?, ?, ?, ?)",
                (self.user_id, service, account_id, enc_creds),
            )
            return final_plain

    # =========================================================================
    # RÉGLAGES UTILISATEUR & SESSION (ECHO_SETTINGS)
    # =========================================================================

    def save_setting(self, key: str, value: str):
        """Persiste une préférence utilisateur dans echo_settings (identity.db)."""
        try:
            with self._write_tx(identity=True) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, int(time.time())),
                )
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] save_setting error: {e}")

    def set_setting(self, key: str, value: str):
        """Définit un réglage dans la portée courante (session.db si chat_id, sinon identity.db)."""
        if self.chat_id:
            return self.save_session_setting(key, value)
        return self.save_setting(key, value)

    def get_setting(self, key: str) -> Optional[str]:
        """Récupère un réglage depuis la portée courante (session.db si chat_id, sinon identity.db)."""
        if self.chat_id:
            val = self.get_session_setting(key)
            if val is not None:
                return val
        try:
            with self._get_identity_connection(readonly=True) as conn:
                row = conn.execute("SELECT value FROM echo_settings WHERE key = ?", (key,)).fetchone()
                return row[0] if row else None
        except EchoDbMissingError:
            return None
        except Exception as e:
            print(f"[EchoStateManager] get_setting error: {e}")
            return None

    @_session_scope()
    def save_session_setting(self, key: str, value: str, conn: Optional[sqlite3.Connection] = None):
        """Persiste une variable KV dans echo_settings de la session active (session.db)."""
        try:
            if conn:
                conn.execute(
                    "INSERT OR REPLACE INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, int(time.time())),
                )
            else:
                with self._write_tx() as c:
                    c.execute(
                        "INSERT OR REPLACE INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (key, value, int(time.time())),
                    )
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] save_session_setting error: {e}")

    @_session_scope()
    def get_session_setting(self, key: str) -> Optional[str]:
        """Récupère une variable KV depuis echo_settings de la session active (session.db)."""
        try:
            with self._get_connection(readonly=True) as conn:
                row = conn.execute("SELECT value FROM echo_settings WHERE key = ?", (key,)).fetchone()
                return row[0] if row else None
        except EchoDbMissingError:
            return None
        except Exception as e:
            print(f"[EchoStateManager] get_session_setting error: {e}")
            return None

    @_session_scope()
    def delete_session_setting(self, key: str, conn: Optional[sqlite3.Connection] = None) -> bool:
        """Supprime une variable KV dans echo_settings de la session active (session.db)."""
        try:
            if conn is not None:
                cur = conn.execute("DELETE FROM echo_settings WHERE key = ?", (key,))
                return cur.rowcount > 0
            with self._write_tx() as tx_conn:
                cur = tx_conn.execute("DELETE FROM echo_settings WHERE key = ?", (key,))
                return cur.rowcount > 0
        except EchoDbMissingError:
            return False
        except Exception as e:
            print(f"[EchoStateManager] delete_session_setting error: {e}")
            return False

    def get_agy_endpoint(self) -> tuple[int, str]:
        """Analyse les verrous temporels de chaque URL. Retourne (index, url_saine)."""
        now = datetime.now(timezone.utc).isoformat()
        for idx, url in enumerate(AGY_BASE_URLS):
            reset_time = self.get_setting(f"agy_locked_url_{idx}")
            if not reset_time or now > reset_time:
                return idx, url

        fallback_idx = len(AGY_BASE_URLS) - 1
        return fallback_idx, AGY_BASE_URLS[fallback_idx]

    def lock_agy_endpoint(self, idx: int, reset_time_utc: str):
        """Verrouille une URL jusqu'à son reset_time."""
        self.save_setting(f"agy_locked_url_{idx}", reset_time_utc)

    def unlock_agy_endpoint(self, idx: int):
        """Déverrouille proactivement une URL sur un succès HTTP (Auto-Heal)."""
        self.save_setting(f"agy_locked_url_{idx}", "")

    @_session_scope()
    def init_session_context_baseline(self, quota_5h_fraction: Optional[float] = None, quota_weekly_fraction: Optional[float] = None):
        """Initialise la référence initiale de la session au tour 1 si aucun historique n'existe."""
        try:
            with self._write_tx() as conn:
                if not self._read_setting_dict(conn, 'previous_context_stats') and not self._read_setting_dict(conn, 'context_stats'):
                    baseline = {
                        "totalTokenCount": 0,
                        "promptTokenCount": 0,
                        "candidatesTokenCount": 0,
                        "cachedContentTokenCount": 0,
                        "quota_5h_fraction": quota_5h_fraction,
                        "quota_weekly_fraction": quota_weekly_fraction,
                        "is_first_turn": True,
                    }
                    self.save_session_setting('previous_context_stats', std_json.dumps(baseline).decode('utf-8'), conn=conn)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] init_session_context_baseline error: {e}")

    @_session_scope()
    def archive_previous_context_stats(self):
        """Archive l'état final du tour précédent au tout début d'un nouveau tour utilisateur."""
        try:
            with self._write_tx() as conn:
                old_dict = self._read_setting_dict(conn, 'context_stats')
                if old_dict and old_dict.get("totalTokenCount", 0) > 0:
                    self.save_session_setting('previous_context_stats', std_json.dumps(old_dict).decode('utf-8'), conn=conn)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] archive_previous_context_stats error: {e}")

    @_session_scope()
    def save_context_stats(self, stats: dict):
        """Met à jour context_stats par fusion sans écraser previous_context_stats en cours de tour."""
        try:
            with self._write_tx() as conn:
                merged = self._read_setting_dict(conn, 'context_stats')
                merged.update(stats)
                self.save_session_setting('context_stats', std_json.dumps(merged).decode('utf-8'), conn=conn)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] save_context_stats error: {e}")

    @_session_scope(dict)
    def get_last_context_stats(self) -> dict:
        data = self.get_session_setting('context_stats')
        if data:
            try:
                return std_json.loads(data)
            except Exception:
                pass
        return {}

    @_session_scope(dict)
    def get_previous_context_stats(self) -> dict:
        data = self.get_session_setting('previous_context_stats')
        if data:
            try:
                return std_json.loads(data)
            except Exception:
                pass
        return {}

    def move_to_vault(self, file_id: str, filename: str) -> bool:
        if not self.chat_id:
            return False
        old_path = resolve_upload_file_path(self.user_id, file_id, chat_id=self.chat_id)
        if not old_path:
            return False
        new_path = os.path.join(get_echo_session_path(self.user_id, self.chat_id, "files"), os.path.basename(old_path))
        try:
            if not os.path.exists(new_path):
                if ECHO_UPLOADS_TRANSIT_DIR in old_path:
                    shutil.move(old_path, new_path)
                else:
                    shutil.copy2(old_path, new_path)
            return True
        except Exception as e:
            print(f"[EchoStateManager] move_to_vault error: {e}")
            return False

    @_session_scope()
    def save_thread_step(self, sub_sid: str, chat_id: Optional[str], role_id: str, step_index: int, role: str, content: List[dict], signature: Optional[str] = None):
        """Persiste une étape de thread cognitif (chat_id conservé pour compatibilité, ignoré en SQL)."""
        try:
            clean_content = []
            extracted_sig = signature
            for part in (content or []):
                if isinstance(part, dict) and "thoughtSignature" in part:
                    part_sig = part.get("thoughtSignature")
                    if not extracted_sig and part_sig:
                        extracted_sig = part_sig
                    if not part_sig or part_sig == extracted_sig:
                        # Signature principale : dédupliquée hors content_json (colonne thought_signature)
                        clean_content.append({k: v for k, v in part.items() if k != "thoughtSignature"})
                    else:
                        # Signatures secondaires distinctes (ex: parts image multiples Nano Banana 3) conservées
                        clean_content.append(part)
                else:
                    clean_content.append(part)
            with self._write_tx() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO cognitive_threads (sub_sid, step_index, role_id, role, content_json, thought_signature, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (sub_sid, step_index, role_id, role, json.dumps(clean_content).decode('utf-8'), extracted_sig, int(time.time())),
                )
            if self.chat_id:
                try:
                    from echo_subagent_hub import bump_cognition_seq
                    bump_cognition_seq(self.chat_id)
                except Exception:
                    pass
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] save_thread_step error: {e}")

    @_session_scope(list)
    def get_thread_history(self, sub_sid: str) -> List[dict]:
        history = []
        try:
            with self._get_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT role, content_json, thought_signature FROM cognitive_threads WHERE sub_sid = ? ORDER BY step_index ASC",
                    (sub_sid,),
                ).fetchall()
                for row in rows:
                    parts = json.loads(row[1])
                    item = {"role": row[0], "parts": parts}
                    if row[2]:
                        if parts and isinstance(parts, list):
                            fc_part = next((p for p in parts if isinstance(p, dict) and "functionCall" in p), None)
                            if fc_part is not None:
                                fc_part["thoughtSignature"] = row[2]
                            elif isinstance(parts[0], dict):
                                parts[0]["thoughtSignature"] = row[2]
                    history.append(item)
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] get_thread_history error: {e}")
        return history

    @_session_scope(list)
    def get_thread_steps_enriched(self, sub_sid: str) -> List[dict]:
        """Retourne les steps enrichis d'un thread (role, role_id, parts, timestamp)."""
        steps = []
        try:
            with self._get_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT step_index, role, role_id, content_json, updated_at "
                    "FROM cognitive_threads WHERE sub_sid = ? ORDER BY step_index ASC",
                    (sub_sid,),
                ).fetchall()
                for row in rows:
                    parts = json.loads(row[3])
                    steps.append({
                        "index": row[0],
                        "role": row[1],
                        "role_id": row[2],
                        "parts": parts,
                        "timestamp": row[4],
                    })
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] get_thread_steps_enriched error: {e}")
        return steps

    @_session_scope(list)
    def list_threads(self, chat_id: Optional[str] = None) -> List[dict]:
        threads = []
        try:
            with self._get_connection(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT sub_sid, role_id, MAX(step_index) as steps, MAX(updated_at) as last_active FROM cognitive_threads GROUP BY sub_sid ORDER BY last_active DESC"
                ).fetchall()
                for row in rows:
                    threads.append({
                        "sub_sid": row[0],
                        "role_id": row[1],
                        "last_step": row[2],
                        "updated_at": row[3],
                    })
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] list_threads error: {e}")
        return threads

    @_session_scope()
    def delete_thread(self, sub_sid: str):
        try:
            with self._write_tx() as conn:
                conn.execute("DELETE FROM cognitive_threads WHERE sub_sid = ?", (sub_sid,))
            if self.chat_id:
                from echo_subagent_hub import bump_cognition_seq
                bump_cognition_seq(self.chat_id)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] delete_thread error: {e}")

    @_session_scope()
    def delete_thread_step(self, sub_sid: str, step_index: int):
        """Annule (rollback) une étape précise d'un thread cognitif (ex: tour user rejeté sans réponse model)."""
        try:
            with self._write_tx() as conn:
                conn.execute(
                    "DELETE FROM cognitive_threads WHERE sub_sid = ? AND step_index = ?",
                    (sub_sid, step_index),
                )
            if self.chat_id:
                from echo_subagent_hub import bump_cognition_seq
                bump_cognition_seq(self.chat_id)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] delete_thread_step error: {e}")

    # ==========================================================================
    # REGISTRE UNIFIÉ — ECHO_RESOURCES
    # ==========================================================================

    def save_resource(
        self,
        id: str,
        name: str = None,
        resource_type: str = None,
        status: str = None,
        mime: str = None,
        summary: str = None,
        storage_path: str = None,
        git_tracked: bool = False,
        message_id: str = None,
        plan_goal: str = None,
        author_model: str = None,
        language: str = None,
        lines: int = None,
        last_commit: str = None,
        commit_msg: str = None,
        item_type: str = "file",
        content: str = None,
        metadata: Any = None,
        **kwargs,
    ):
        """Crée ou met à jour une ressource dans le registre unifié echo_resources (schéma v1).

        Lot 2 : injecte automatiquement la provenance message_id depuis ECHO_TURN_CONTEXT si absent.
        """
        # Détection adaptative d'un appel positionnel (id, type_or_name, name_or_summary, metadata, content)
        if isinstance(status, dict):
            metadata = status
            content = mime
            mime = None
            if name == "codex_urn_directive":
                name = "codex_urn_directive"
                resource_type = "aec_directive"
                status = "active"
            elif name in ("aec_event", "aec_directive", "codex_artifact", "n8n_template", "codex", "plan", "media", "binary"):
                actual_type = name
                name = resource_type or name
                resource_type = actual_type
                status = "active" if resource_type in ("aec_event", "aec_directive") else "ready"
            else:
                status = "active" if resource_type in ("aec_event", "aec_directive") else "ready"

        if not status:
            status = "active" if resource_type in ("aec_event", "aec_directive") else "ready"
        if message_id is None and self.chat_id and resource_type not in ("aec_event", "aec_directive"):
            turn_ctx = ECHO_TURN_CONTEXT.get() or {}
            if turn_ctx.get("chat_id") == self.chat_id:
                message_id = turn_ctx.get("assistant_message_id") or turn_ctx.get("user_message_id") or turn_ctx.get("message_id")

        # Préservation rétrocompatible des champs additionnels dans metadata JSON
        meta_dict = {}
        if metadata:
            try:
                meta_dict = json.loads(metadata) if isinstance(metadata, str) else dict(metadata)
            except Exception:
                meta_dict = {"raw_metadata": str(metadata)}
        if message_id and "message_id" not in meta_dict:
            meta_dict["message_id"] = message_id
        for extra_key, extra_val in (
            ("plan_goal", plan_goal),
            ("author_model", author_model),
            ("language", language),
            ("lines", lines),
            ("last_commit", last_commit),
            ("commit_msg", commit_msg),
        ):
            if extra_val is not None and extra_key not in meta_dict:
                meta_dict[extra_key] = extra_val
        meta_str = json.dumps(meta_dict).decode("utf-8")

        ts = time.time()
        try:
            with self._write_tx() as conn:
                conn.execute(
                    "INSERT INTO echo_resources "
                    "(id, name, resource_type, item_type, status, mime, summary, content, metadata, "
                    "storage_path, git_tracked, message_id, plan_goal, author_model, language, lines, last_commit, commit_msg, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    "name=excluded.name, resource_type=excluded.resource_type, item_type=excluded.item_type, "
                    "status=excluded.status, mime=excluded.mime, summary=excluded.summary, "
                    "content=COALESCE(excluded.content, echo_resources.content), "
                    "metadata=COALESCE(excluded.metadata, echo_resources.metadata), "
                    "storage_path=excluded.storage_path, git_tracked=excluded.git_tracked, "
                    "message_id=COALESCE(excluded.message_id, echo_resources.message_id), "
                    "plan_goal=COALESCE(excluded.plan_goal, echo_resources.plan_goal), "
                    "author_model=COALESCE(excluded.author_model, echo_resources.author_model), "
                    "language=COALESCE(excluded.language, echo_resources.language), "
                    "lines=COALESCE(excluded.lines, echo_resources.lines), "
                    "last_commit=COALESCE(excluded.last_commit, echo_resources.last_commit), "
                    "commit_msg=COALESCE(excluded.commit_msg, echo_resources.commit_msg), "
                    "updated_at=excluded.updated_at",
                    (
                        id, name, resource_type, item_type, status, mime, summary, content, meta_str, storage_path,
                        1 if git_tracked else 0, message_id, plan_goal, author_model, language, lines, last_commit, commit_msg, ts, ts,
                    ),
                )
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] save_resource error: {e}")

    def update_resource_status(self, id: str, status: str):
        """Met à jour le statut d'une ressource (préserve les autres champs)."""
        try:
            with self._write_tx() as conn:
                conn.execute(
                    "UPDATE echo_resources SET status = ?, updated_at = ? WHERE id = ?",
                    (status, time.time(), id),
                )
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] update_resource_status error: {e}")

    def update_resource_fields(self, id: str, **fields):
        """Met à jour un ou plusieurs champs d'une ressource."""
        allowed = {
            "name", "status", "mime", "summary", "content", "metadata",
            "storage_path", "git_tracked", "message_id", "item_type",
            "plan_goal", "author_model", "language", "lines", "last_commit", "commit_msg",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        updates["updated_at"] = time.time()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [id]
        try:
            with self._write_tx() as conn:
                conn.execute(f"UPDATE echo_resources SET {set_clause} WHERE id = ?", values)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] update_resource_fields error: {e}")

    def delete_resource(self, id: str):
        """Supprime une ressource par ID."""
        try:
            with self._write_tx() as conn:
                conn.execute("DELETE FROM echo_resources WHERE id = ?", (id,))
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] delete_resource error: {e}")

    def get_resource(self, id: str) -> Optional[dict]:
        """Retourne une ressource par ID, ou None si inexistante."""
        try:
            with self._get_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT id, name, resource_type, item_type, status, mime, summary, content, metadata, "
                    "storage_path, git_tracked, message_id, plan_goal, author_model, language, lines, last_commit, commit_msg, created_at, updated_at "
                    "FROM echo_resources WHERE id = ?", (id,),
                ).fetchone()
                if row:
                    return self._row_to_resource(row)
        except EchoDbMissingError:
            return None
        except Exception as e:
            print(f"[EchoStateManager] get_resource error: {e}")
        return None

    def get_resources(
        self,
        resource_type: str = None,
        status: str = None,
        search: str = None,
        created_after: float = None,
        message_ids: List[str] = None,
        workspace: str = None,
    ) -> List[dict]:
        """Liste les ressources avec filtres combinés (AND)."""
        conditions = []
        params = []
        if resource_type:
            conditions.append("resource_type = ?")
            params.append(resource_type)
        if status:
            conditions.append("status = ?")
            params.append(status)
        if search:
            conditions.append("(name LIKE ? OR storage_path LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        if created_after is not None:
            conditions.append("created_at > ?")
            params.append(created_after)
        if message_ids:
            placeholders = ','.join('?' for _ in message_ids)
            conditions.append(f"message_id IN ({placeholders})")
            params.extend(message_ids)
        if workspace:
            clean_ws = str(workspace).strip().strip("/\\")
            if clean_ws:
                conditions.append("storage_path LIKE ?")
                params.append(f"codex/{clean_ws}/%")

        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        resources = []
        try:
            with self._get_connection(readonly=True) as conn:
                rows = conn.execute(
                    f"SELECT id, name, resource_type, item_type, status, mime, summary, content, metadata, "
                    f"storage_path, git_tracked, message_id, plan_goal, author_model, language, lines, last_commit, commit_msg, created_at, updated_at "
                    f"FROM echo_resources{where} ORDER BY updated_at DESC", params,
                ).fetchall()
                for row in rows:
                    resources.append(self._row_to_resource(row))
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] get_resources error: {e}")
        return resources

    def clear_resources_by_type(self, resource_type: str):
        """Supprime toutes les ressources d'un type donné."""
        try:
            with self._write_tx() as conn:
                conn.execute("DELETE FROM echo_resources WHERE resource_type = ?", (resource_type,))
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] clear_resources_by_type error: {e}")

    def _detach_or_delete_codex_rows(
        self,
        conn: sqlite3.Connection,
        clean_ws: str,
        rows: list,
    ) -> None:
        """Détache vers le Vault les uploads et supprime les lignes Codex."""
        ws_prefix = f"codex/{clean_ws}/"
        chat_files_dir = (
            get_echo_session_path(self.user_id, self.chat_id, "files")
            if self.chat_id
            else None
        )
        has_chat_files_dir = bool(chat_files_dir and os.path.isdir(chat_files_dir))
        for r_id, r_spath in rows:
            spath_str = str(r_spath or "")
            if not spath_str.startswith(ws_prefix):
                continue
            rel_from_sp = spath_str[len(ws_prefix):]
            if r_id != rel_from_sp and has_chat_files_dir:
                vault_fp = None
                try:
                    with os.scandir(chat_files_dir) as it:
                        for entry in it:
                            if (
                                entry.name.startswith(f"{r_id}_")
                                and (entry.is_symlink() or entry.is_file())
                                and os.path.exists(entry.path)
                            ):
                                vault_fp = entry.path
                                break
                except OSError:
                    vault_fp = None
                if vault_fp:
                    conn.execute(
                        "UPDATE echo_resources SET storage_path = ?, "
                        "git_tracked = 0, updated_at = ? WHERE id = ?",
                        (vault_fp, time.time(), r_id),
                    )
                    continue
            conn.execute("DELETE FROM echo_resources WHERE id = ?", (r_id,))

    def delete_codex_resource(self, workspace: str, rel_path: str):
        """Supprime une ressource Codex par workspace et chemin relatif."""
        clean_ws = str(workspace or "").strip().strip("/\\")
        clean_rel = (
            str(rel_path or "").strip().lstrip("/\\").replace("\\", "/")
        )
        storage_path = f"codex/{clean_ws}/{clean_rel}"
        try:
            with self._write_tx() as conn:
                rows = conn.execute(
                    "SELECT id, storage_path FROM echo_resources "
                    "WHERE storage_path = ? "
                    "OR (id = ? AND storage_path LIKE ?)",
                    (storage_path, clean_rel, f"codex/{clean_ws}/%"),
                ).fetchall()
                self._detach_or_delete_codex_rows(conn, clean_ws, rows)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] delete_codex_resource error: {e}")

    def delete_codex_prefix_resources(self, workspace: str, dir_rel_path: str):
        """Supprime ou détache toutes les ressources Codex sous un dossier."""
        clean_ws = str(workspace or "").strip().strip("/\\")
        clean_dir = (
            str(dir_rel_path or "").strip().strip("/\\").replace("\\", "/")
        )
        if not clean_ws or not clean_dir:
            return
        dir_prefix = f"codex/{clean_ws}/{clean_dir}/"
        try:
            with self._write_tx() as conn:
                rows = conn.execute(
                    "SELECT id, storage_path FROM echo_resources "
                    "WHERE storage_path LIKE ?",
                    (f"{dir_prefix}%",),
                ).fetchall()
                filtered = [
                    r for r in rows if str(r[1] or "").startswith(dir_prefix)
                ]
                self._detach_or_delete_codex_rows(conn, clean_ws, filtered)
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(
                f"[EchoStateManager] delete_codex_prefix_resources error: {e}"
            )

    @staticmethod
    def _count_text_file_lines(
        repo_base_dir: Optional[str],
        clean_rel: str,
    ) -> Optional[int]:
        """Compte prudemment les lignes d'un fichier texte non symlink."""
        if not repo_base_dir or not clean_rel:
            return None
        fp = os.path.join(repo_base_dir, *clean_rel.split("/"))
        if os.path.islink(fp) or not os.path.isfile(fp):
            return None
        try:
            real_repo = os.path.realpath(repo_base_dir)
            real_fp = os.path.realpath(fp)
            if os.path.commonpath([real_repo, real_fp]) != real_repo:
                return None
            with open(fp, "rb") as f:
                sample = f.read(8192)
                if b"\x00" in sample:
                    return None
                raw = sample + f.read()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("latin-1")
            return len(text.splitlines())
        except Exception:
            return None

    def relocate_codex_resources(
        self,
        workspace: str,
        moved_pairs: List[Tuple[str, str]],
        commit_hash: str,
        commit_msg: str,
        detect_lang_fn: Any = None,
        overwrite: bool = False,
        repo_base_dir: Optional[str] = None,
    ) -> int:
        """Relocalise en base les ressources Codex déplacées ou renommées."""
        if not moved_pairs:
            return 0
        clean_ws = str(workspace or "").strip().strip("/\\")
        if not clean_ws:
            return 0
        short_commit = (commit_hash or "")[:12]
        ts = time.time()
        turn_msg_id = None
        if self.chat_id:
            turn_ctx = ECHO_TURN_CONTEXT.get() or {}
            if turn_ctx.get("chat_id") == self.chat_id:
                turn_msg_id = (
                    turn_ctx.get("assistant_message_id")
                    or turn_ctx.get("user_message_id")
                    or turn_ctx.get("message_id")
                )

        norm_pairs: List[Tuple[str, str]] = []
        for old_p, new_p in moved_pairs:
            clean_old = (
                str(old_p or "").strip().strip("/\\").replace("\\", "/")
            )
            clean_new = (
                str(new_p or "").strip().strip("/\\").replace("\\", "/")
            )
            if clean_old and clean_new:
                norm_pairs.append((clean_old, clean_new))
        if not norm_pairs:
            return 0

        ws_res_type = get_codex_workspace_resource_type(clean_ws) or "codex"
        try:
            with self._write_tx() as conn:
                if overwrite:
                    old_set = {o for o, _ in norm_pairs}
                    for _, clean_new in norm_pairs:
                        if clean_new in old_set:
                            continue
                        new_sp = format_codex_storage_path(clean_new, clean_ws)
                        target_rows = conn.execute(
                            "SELECT id, storage_path FROM echo_resources "
                            "WHERE storage_path = ? "
                            "OR (id = ? AND storage_path LIKE ?)",
                            (new_sp, clean_new, f"codex/{clean_ws}/%"),
                        ).fetchall()
                        self._detach_or_delete_codex_rows(
                            conn, clean_ws, target_rows
                        )

                pending_updates = []
                pending_inserts = []
                for idx, (clean_old, clean_new) in enumerate(norm_pairs):
                    old_sp = format_codex_storage_path(clean_old, clean_ws)
                    new_sp = format_codex_storage_path(clean_new, clean_ws)
                    new_lang = (
                        detect_lang_fn(clean_new)
                        if callable(detect_lang_fn)
                        else None
                    )
                    row = conn.execute(
                        "SELECT id, metadata, storage_path "
                        "FROM echo_resources "
                        "WHERE storage_path = ? "
                        "OR (id = ? AND storage_path LIKE ?) LIMIT 1",
                        (old_sp, clean_old, f"codex/{clean_ws}/%"),
                    ).fetchone()
                    if row:
                        raw_meta = row[1]
                        meta_dict = {}
                        if raw_meta:
                            try:
                                if isinstance(raw_meta, (str, bytes)):
                                    meta_dict = json.loads(raw_meta)
                                elif isinstance(raw_meta, dict):
                                    meta_dict = dict(raw_meta)
                            except Exception:
                                meta_dict = {}
                        if not isinstance(meta_dict, dict):
                            meta_dict = {}
                        meta_dict["last_commit"] = short_commit
                        meta_dict["commit_msg"] = commit_msg
                        if new_lang:
                            meta_dict["language"] = new_lang
                        meta_str = json.dumps(meta_dict).decode("utf-8")
                        if row[0] == clean_old:
                            tmp_id = f"__echo_reloc_{idx}_{int(ts * 1000)}__"
                            conn.execute(
                                "UPDATE echo_resources SET id = ? "
                                "WHERE id = ?",
                                (tmp_id, clean_old),
                            )
                            pending_updates.append((
                                clean_new,
                                clean_new,
                                new_sp,
                                new_lang,
                                short_commit,
                                commit_msg,
                                meta_str,
                                ts,
                                tmp_id,
                            ))
                        else:
                            pending_updates.append((
                                row[0],
                                clean_new,
                                new_sp,
                                new_lang,
                                short_commit,
                                commit_msg,
                                meta_str,
                                ts,
                                row[0],
                            ))
                    else:
                        up_row = conn.execute(
                            "SELECT mime, message_id FROM echo_resources "
                            "WHERE (name = ? OR name = ?) "
                            "AND resource_type = 'codex' "
                            "ORDER BY updated_at DESC LIMIT 1",
                            (clean_old, os.path.basename(clean_old)),
                        ).fetchone()
                        inh_mime = up_row[0] if up_row else None
                        inh_msg_id = (
                            (up_row[1] if up_row and up_row[1] else None)
                            or turn_msg_id
                        )
                        line_cnt = self._count_text_file_lines(
                            repo_base_dir, clean_new
                        )
                        meta_dict = {
                            "last_commit": short_commit,
                            "commit_msg": commit_msg,
                        }
                        if new_lang:
                            meta_dict["language"] = new_lang
                        if inh_msg_id:
                            meta_dict["message_id"] = inh_msg_id
                        pending_inserts.append((
                            clean_new,
                            clean_new,
                            ws_res_type,
                            "file",
                            FILE_INGESTION_STATUS["PUT_IN_CONTEXT"],
                            inh_mime,
                            json.dumps(meta_dict).decode("utf-8"),
                            new_sp,
                            1,
                            inh_msg_id,
                            new_lang,
                            line_cnt,
                            short_commit,
                            commit_msg,
                            ts,
                            ts,
                        ))

                for upd in pending_updates:
                    conn.execute(
                        "UPDATE echo_resources SET id = ?, name = ?, "
                        "storage_path = ?, language = COALESCE(?, language), "
                        "last_commit = ?, commit_msg = ?, metadata = ?, "
                        "updated_at = ? WHERE id = ?",
                        upd,
                    )
                for ins in pending_inserts:
                    conn.execute(
                        "INSERT OR REPLACE INTO echo_resources "
                        "(id, name, resource_type, item_type, status, mime, "
                        "metadata, storage_path, git_tracked, message_id, "
                        "language, lines, last_commit, commit_msg, "
                        "created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?)",
                        ins,
                    )
                return len(pending_updates) + len(pending_inserts)
        except EchoDbMissingError:
            return 0
        except Exception as e:
            print(f"[EchoStateManager] relocate_codex_resources error: {e}")
            return 0

    def clear_codex_workspace_resources(self, workspace: str):
        """Purge toutes les ressources associées à un workspace Codex spécifique."""
        clean_ws = str(workspace or "").strip().strip("/\\")
        if not clean_ws:
            return
        try:
            with self._write_tx() as conn:
                conn.execute("DELETE FROM echo_resources WHERE storage_path LIKE ?", (f"codex/{clean_ws}/%",))
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] clear_codex_workspace_resources error: {e}")

    def get_next_codex_name(self, name: str) -> str:
        """Retourne un nom unique pour le Codex avec suffixe incrémental en cas de collision."""
        try:
            with self._get_connection(readonly=True) as conn:
                existing = conn.execute(
                    "SELECT id FROM echo_resources WHERE id = ? AND resource_type = 'codex'", (name,),
                ).fetchone()
                if not existing:
                    return name

                base, ext = os.path.splitext(name)
                idx = 1
                while True:
                    candidate = f"{base}_{idx}{ext}"
                    exists = conn.execute(
                        "SELECT id FROM echo_resources WHERE id = ? AND resource_type = 'codex'", (candidate,),
                    ).fetchone()
                    if not exists:
                        return candidate
                    idx += 1
        except EchoDbMissingError:
            return name
        except Exception as e:
            print(f"[EchoStateManager] get_next_codex_name error: {e}")
        return name

    @staticmethod
    def _row_to_resource(row) -> dict:
        """Convertit un tuple SQLite en dict ressource conforme au schéma v1."""
        meta = row[8]
        if isinstance(meta, str):
            try:
                meta = json.loads(meta) if meta else {}
            except Exception:
                meta = {}
        elif not isinstance(meta, dict):
            meta = {}
        msg_id = row[11]
        if msg_id and "message_id" not in meta:
            meta["message_id"] = msg_id

        plan_goal = row[12] if row[12] is not None else meta.get("plan_goal")
        author_model = row[13] if row[13] is not None else meta.get("author_model")
        language = row[14] if row[14] is not None else meta.get("language")
        lines = row[15] if row[15] is not None else meta.get("lines")
        last_commit = row[16] if row[16] is not None else meta.get("last_commit")
        commit_msg = row[17] if row[17] is not None else meta.get("commit_msg")

        for k, v in (
            ("plan_goal", plan_goal),
            ("author_model", author_model),
            ("language", language),
            ("lines", lines),
            ("last_commit", last_commit),
            ("commit_msg", commit_msg),
        ):
            if v is not None and k not in meta:
                meta[k] = v

        return {
            "id": row[0],
            "name": row[1],
            "resource_type": row[2],
            "type": row[2],
            "item_type": row[3],
            "status": row[4],
            "mime": row[5],
            "summary": row[6],
            "content": row[7],
            "metadata": meta,
            "storage_path": row[9],
            "git_tracked": bool(row[10]),
            "message_id": msg_id,
            "plan_goal": plan_goal,
            "author_model": author_model,
            "language": language,
            "lines": lines,
            "last_commit": last_commit,
            "commit_msg": commit_msg,
            "created_at": row[18],
            "updated_at": row[19],
            "timestamp": row[19],
        }

    # =========================================================================
    # LOT 3 : BRANCHE ACTIVE & LOT 1 : RAG_INDEX_STATE & AEC / CODEX UTILS
    # =========================================================================

    @_session_scope(BranchShadowsList)
    def get_active_branch_shadows(
        self,
        chat_id_or_ids: Any = None,
        limit: int = 20,
        active_message_ids: Optional[List[str]] = None,
        leaf_message_id: Optional[str] = None,
    ) -> Any:
        """Récupère les ombres des messages appartenant à la branche active ordonnée."""
        if isinstance(chat_id_or_ids, (list, tuple, set)):
            effective_ids = list(chat_id_or_ids)
        elif active_message_ids is not None:
            effective_ids = list(active_message_ids)
        else:
            effective_ids = []

        if not effective_ids and leaf_message_id:
            lineage = self.get_shadow_branch_lineage(leaf_message_id)
            ordered = BranchShadowsList(lineage)
            return BranchShadowsList(ordered[-limit:]) if limit > 0 else ordered

        if not effective_ids:
            return BranchShadowsList()
        try:
            with self._get_connection(readonly=True) as conn:
                placeholders = ", ".join("?" for _ in effective_ids)
                rows = conn.execute(
                    f"SELECT message_id, parent_id, role, full_parts_json, model_id, updated_at "
                    f"FROM message_shadows WHERE message_id IN ({placeholders})",
                    effective_ids,
                ).fetchall()
                shadow_by_id = {r[0]: (r[1], r[2], r[3], r[4], r[5]) for r in rows}

                ordered = BranchShadowsList()
                for mid in effective_ids:
                    if mid in shadow_by_id:
                        r_pid, r_role, r_json, r_model, r_ts = shadow_by_id[mid]
                        try:
                            parts = json.loads(r_json)
                        except Exception:
                            parts = []
                        ordered.append({
                            "message_id": mid,
                            "parent_id": str(r_pid) if r_pid else None,
                            "role": r_role,
                            "parts": parts,
                            "model_id": r_model,
                            "updated_at": int(r_ts or 0),
                        })

                return BranchShadowsList(ordered[-limit:]) if limit > 0 else ordered
        except EchoDbMissingError:
            return BranchShadowsList()
        except Exception as e:
            print(f"[EchoStateManager] get_active_branch_shadows error: {e}")
            return BranchShadowsList()

    @_session_scope(False)
    def is_message_embedded(self, message_id: str) -> bool:
        """Vérifie dans rag_index_state si le message a déjà été vectorisé dans Qdrant."""
        if not message_id:
            return False
        try:
            with self._get_connection(readonly=True) as conn:
                row = conn.execute("SELECT 1 FROM rag_index_state WHERE message_id = ?", (message_id,)).fetchone()
                return row is not None
        except EchoDbMissingError:
            return False
        except Exception as e:
            print(f"[EchoStateManager] is_message_embedded error: {e}")
            return False

    @_session_scope()
    def mark_message_embedded(self, message_id: str):
        """Enregistre le message dans rag_index_state sans créer de fausses lignes Shadows."""
        if not message_id:
            return
        try:
            with self._write_tx() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO rag_index_state (message_id, embedded_at) VALUES (?, ?)",
                    (message_id, int(time.time())),
                )
        except EchoDbMissingError:
            pass
        except Exception as e:
            print(f"[EchoStateManager] mark_message_embedded error: {e}")

    @_session_scope(False)
    def has_pending_directive(self, name: str) -> bool:
        """Vérifie l'existence d'une directive AEC active non encore consommée."""
        try:
            with self._get_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT 1 FROM echo_resources WHERE (resource_type = 'aec_directive' OR resource_type = ?) AND (name = ? OR resource_type = ?) AND status = 'active' LIMIT 1",
                    (name, name, name),
                ).fetchone()
                return row is not None
        except EchoDbMissingError:
            return False
        except Exception as e:
            print(f"[EchoStateManager] has_pending_directive error: {e}")
            return False

    @_session_scope(list)
    def drain_resources_by_types(self, resource_types: Tuple[str, ...] = ("aec_directive", "aec_event")) -> List[Dict[str, Any]]:
        """Extrait et purge atomiquement les ressources des types spécifiés."""
        if not resource_types:
            return []
        try:
            with self._write_tx() as conn:
                placeholders = ", ".join("?" for _ in resource_types)
                rows = conn.execute(
                    f"SELECT id, name, resource_type, status, summary, content, created_at FROM echo_resources WHERE resource_type IN ({placeholders}) ORDER BY created_at ASC",
                    resource_types,
                ).fetchall()
                if not rows:
                    return []
                ids = [r[0] for r in rows]
                id_placeholders = ", ".join("?" for _ in ids)
                conn.execute(f"DELETE FROM echo_resources WHERE id IN ({id_placeholders})", ids)
                return [
                    {
                        "id": r[0],
                        "name": r[1],
                        "resource_type": r[2],
                        "status": r[3],
                        "summary": r[4],
                        "content": r[5],
                        "created_at": r[6],
                    }
                    for r in rows
                ]
        except EchoDbMissingError:
            return []
        except Exception as e:
            print(f"[EchoStateManager] drain_resources_by_types error: {e}")
            return []

    @_session_scope(0)
    def delete_resources_by_types_after(self, resource_types: Tuple[str, ...], t_pivot: float) -> int:
        """Supprime les ressources des types spécifiés créées strictement après t_pivot."""
        if not resource_types:
            return 0
        try:
            with self._write_tx() as conn:
                placeholders = ", ".join("?" for _ in resource_types)
                params = list(resource_types) + [t_pivot]
                cur = conn.execute(f"DELETE FROM echo_resources WHERE resource_type IN ({placeholders}) AND created_at > ?", params)
                return cur.rowcount
        except EchoDbMissingError:
            return 0
        except Exception as e:
            print(f"[EchoStateManager] delete_resources_by_types_after error: {e}")
            return 0

    @staticmethod
    def _sha256_hex(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _row_to_desktop_device(
        row: tuple,
        idle_ttl_sec: int = DESKTOP_TOKEN_IDLE_TTL_SEC,
    ) -> Dict[str, Any]:
        """Projette une ligne SQLite desktop_devices sans jamais exposer les hashes de secrets."""
        paired = bool(row[8]) if len(row) > 8 else False
        created_at = int(row[5] or 0)
        last_seen_at = int(row[6] or 0)
        revoked_at = int(row[7] or 0)
        ref_ts = last_seen_at or created_at
        token_expired = bool(
            paired
            and revoked_at == 0
            and idle_ttl_sec > 0
            and ref_ts > 0
            and (int(time.time()) - ref_ts) > int(idle_ttl_sec)
        )
        return {
            "device_id": row[0],
            "user_id": row[1],
            "name": row[2],
            "os_info": row[3] or "",
            "default_mode": normalize_desktop_mode(row[4]),
            "created_at": created_at,
            "last_seen_at": last_seen_at,
            "revoked_at": revoked_at,
            "paired": paired,
            "token_expired": token_expired,
        }

    def create_desktop_device_pairing(
        self,
        name: str,
        device_id: Optional[str] = None,
        ttl_sec: int = DESKTOP_PAIRING_TTL_SEC,
    ) -> Dict[str, Any]:
        """Crée ou régénère un code d'appairage jetable (usage unique, TTL borné) dans identity.db."""
        clean_name = (name or "").strip()[:64]
        if not device_id and not clean_name:
            raise ValueError("Nom d'appareil invalide")
        safe_uid = self.safe_uid
        now = int(time.time())
        expires_at = now + int(ttl_sec)
        default_mode = DESKTOP_MODE_LOCAL_ONLY

        with self._write_tx(identity=True) as conn:
            if device_id:
                row = conn.execute(
                    "SELECT name, default_mode, revoked_at FROM desktop_devices WHERE device_id = ? AND user_id = ?",
                    (device_id, safe_uid),
                ).fetchone()
                if not row or int(row[2] or 0) != 0:
                    raise ValueError("Appareil introuvable ou revoque")
                effective_name = clean_name or row[0]
                if not effective_name:
                    raise ValueError("Nom d'appareil invalide")
                default_mode = normalize_desktop_mode(row[1])
                pairing_code = f"{DESKTOP_PAIRING_PREFIX}.{safe_uid}.{device_id}.{secrets.token_urlsafe(24)}"
                pairing_hash = self._sha256_hex(pairing_code)
                conn.execute(
                    "UPDATE desktop_devices SET pairing_code_hash = ?, pairing_expires_at = ?, name = ? "
                    "WHERE device_id = ? AND user_id = ?",
                    (pairing_hash, expires_at, effective_name, device_id, safe_uid),
                )
            else:
                effective_name = clean_name
                device_id = f"{DESKTOP_DEVICE_ID_PREFIX}{secrets.token_hex(6)}"
                pairing_code = f"{DESKTOP_PAIRING_PREFIX}.{safe_uid}.{device_id}.{secrets.token_urlsafe(24)}"
                pairing_hash = self._sha256_hex(pairing_code)
                conn.execute(
                    "INSERT INTO desktop_devices "
                    "(device_id, user_id, name, os_info, token_hash, pairing_code_hash, "
                    "pairing_expires_at, default_mode, created_at, last_seen_at, revoked_at) "
                    "VALUES (?, ?, ?, '', '', ?, ?, ?, ?, 0, 0)",
                    (device_id, safe_uid, effective_name, pairing_hash, expires_at, default_mode, now),
                )

        return {
            "device_id": device_id,
            "user_id": safe_uid,
            "name": effective_name,
            "pairing_code": pairing_code,
            "expires_at": expires_at,
            "default_mode": default_mode,
        }

    def exchange_desktop_pairing_code(self, pairing_code: str, os_info: str = "") -> Optional[Dict[str, Any]]:
        """Échange atomiquement un code d'appairage jetable contre un jeton device persistant."""
        safe_uid = self.safe_uid
        parsed = parse_desktop_prefixed_secret(pairing_code, DESKTOP_PAIRING_PREFIX)
        if not parsed or parsed[0] != safe_uid:
            return None
        device_id = parsed[1]
        now = int(time.time())
        cand_hash = self._sha256_hex(pairing_code.strip())
        clean_os = (os_info or "").strip()[:128]

        with self._write_tx(identity=True) as conn:
            row = conn.execute(
                "SELECT name, pairing_code_hash, pairing_expires_at, default_mode, revoked_at "
                "FROM desktop_devices WHERE device_id = ? AND user_id = ?",
                (device_id, safe_uid),
            ).fetchone()
            if not row:
                return None
            name, pairing_code_hash, pairing_expires_at, default_mode, revoked_at = row
            if (
                int(revoked_at or 0) != 0
                or not pairing_code_hash
                or int(pairing_expires_at or 0) < now
                or not hmac.compare_digest(cand_hash, pairing_code_hash)
            ):
                return None
            token = f"{DESKTOP_TOKEN_PREFIX}.{safe_uid}.{device_id}.{secrets.token_urlsafe(32)}"
            token_hash = self._sha256_hex(token)
            conn.execute(
                "UPDATE desktop_devices "
                "SET token_hash = ?, pairing_code_hash = '', pairing_expires_at = 0, "
                "os_info = CASE WHEN ? != '' THEN ? ELSE os_info END, last_seen_at = ? "
                "WHERE device_id = ? AND user_id = ?",
                (token_hash, clean_os, clean_os, now, device_id, safe_uid),
            )

        return {
            "device_id": device_id,
            "user_id": safe_uid,
            "name": name,
            "token": token,
            "default_mode": normalize_desktop_mode(default_mode),
        }

    def verify_desktop_device_token(
        self,
        token: str,
        idle_ttl_sec: int = DESKTOP_TOKEN_IDLE_TTL_SEC,
    ) -> Optional[Dict[str, Any]]:
        """Vérifie un jeton device persistant en temps constant et retourne le descripteur public sûr."""
        safe_uid = self.safe_uid
        parsed = parse_desktop_prefixed_secret(token, DESKTOP_TOKEN_PREFIX)
        if not parsed or parsed[0] != safe_uid:
            return None
        device_id = parsed[1]
        cand_hash = self._sha256_hex(token.strip())
        try:
            with self._get_identity_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT device_id, user_id, name, os_info, default_mode, created_at, "
                    "last_seen_at, revoked_at, token_hash "
                    "FROM desktop_devices WHERE device_id = ? AND user_id = ?",
                    (device_id, safe_uid),
                ).fetchone()
        except (EchoDbMissingError, sqlite3.OperationalError):
            return None
        if not row:
            return None
        revoked_at = int(row[7] or 0)
        token_hash = row[8] or ""
        if revoked_at != 0 or not token_hash or not hmac.compare_digest(cand_hash, token_hash):
            return None
        created_at = int(row[5] or 0)
        last_seen_at = int(row[6] or 0)
        ref_ts = last_seen_at or created_at
        if idle_ttl_sec > 0 and ref_ts > 0 and (int(time.time()) - ref_ts) > int(idle_ttl_sec):
            return None
        return self._row_to_desktop_device(row, idle_ttl_sec=idle_ttl_sec)

    def list_desktop_devices(self, include_revoked: bool = False) -> List[Dict[str, Any]]:
        """Liste les appareils Desktop de l'utilisateur courant dans identity.db."""
        safe_uid = self.safe_uid
        where_clause = "user_id = ?" if include_revoked else "user_id = ? AND revoked_at = 0"
        try:
            with self._get_identity_connection(readonly=True) as conn:
                rows = conn.execute(
                    f"SELECT device_id, user_id, name, os_info, default_mode, created_at, "
                    f"last_seen_at, revoked_at, token_hash "
                    f"FROM desktop_devices WHERE {where_clause} ORDER BY created_at DESC",
                    (safe_uid,),
                ).fetchall()
            return [self._row_to_desktop_device(r) for r in rows]
        except (EchoDbMissingError, sqlite3.OperationalError):
            return []

    def get_desktop_device(self, device_id: str) -> Optional[Dict[str, Any]]:
        """Retourne le descripteur public sûr d'un appareil Desktop de l'utilisateur."""
        if not device_id:
            return None
        safe_uid = self.safe_uid
        try:
            with self._get_identity_connection(readonly=True) as conn:
                row = conn.execute(
                    "SELECT device_id, user_id, name, os_info, default_mode, created_at, "
                    "last_seen_at, revoked_at, token_hash "
                    "FROM desktop_devices WHERE device_id = ? AND user_id = ?",
                    (device_id, safe_uid),
                ).fetchone()
            return self._row_to_desktop_device(row) if row else None
        except (EchoDbMissingError, sqlite3.OperationalError):
            return None

    def touch_desktop_device(self, device_id: str, os_info: Optional[str] = None) -> bool:
        """Met à jour last_seen_at (et os_info si fourni) d'un appareil non révoqué."""
        if not device_id:
            return False
        safe_uid = self.safe_uid
        now = int(time.time())
        clean_os = (os_info or "").strip()[:128]
        with self._write_tx(identity=True) as conn:
            cur = conn.execute(
                "UPDATE desktop_devices "
                "SET last_seen_at = ?, os_info = CASE WHEN ? != '' THEN ? ELSE os_info END "
                "WHERE device_id = ? AND user_id = ? AND revoked_at = 0",
                (now, clean_os, clean_os, device_id, safe_uid),
            )
            return cur.rowcount > 0

    def revoke_desktop_device(self, device_id: str) -> bool:
        """Révoque un appareil Desktop et invalide immédiatement son jeton et code d'appairage."""
        if not device_id:
            return False
        safe_uid = self.safe_uid
        now = int(time.time())
        with self._write_tx(identity=True) as conn:
            cur = conn.execute(
                "UPDATE desktop_devices "
                "SET revoked_at = ?, token_hash = '', pairing_code_hash = '', pairing_expires_at = 0 "
                "WHERE device_id = ? AND user_id = ? AND revoked_at = 0",
                (now, device_id, safe_uid),
            )
            return cur.rowcount > 0
