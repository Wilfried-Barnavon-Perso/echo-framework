# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Migration 011 — Multi-Engine & Four DBs (Schema v4)
author: Wilfried BARNAVON
version: 6.51.3.2
description: Initialise echo.models_admin_config, migre les bases SQLite vers v4, renomme les rôles legacy et transfère les UserValves.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.51.3.2: Migration idempotente SQLite v4 (4 bases), credentials AEAD et bindings Pantheon.

import base64
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import time
from typing import Any, Dict, Optional, Tuple

import echo_db_schema
from echo_constants import ECHO_LOGICAL_MODELS
from echo_paths import sanitize_echo_id
from engines import list_engine_specs

MODELS_ADMIN_CONFIG_KEY = "echo.models_admin_config"
LEGACY_MODEL_RENAMES: Dict[str, str] = {
    "MODEL_DISTILLATION": "MODEL_DIONYSOS",
    "MODEL_IMAGE_GEN": "MODEL_HEPHAESTUS",
}


def _build_default_admin_config() -> Dict[str, Any]:
    """Construit la configuration echo.models_admin_config par défaut depuis les specs enregistrées."""
    specs = list_engine_specs()
    spec_map = {s.engine_id: s for s in specs}
    bindings: Dict[str, Dict[str, Any]] = {
        "CHAT_ENGINE": {
            "engine_id": "gemini-codeassist",
            "tech_model_id": "",
            "options": {},
        }
    }
    for role_key in ECHO_LOGICAL_MODELS.keys():
        eng_id = "microsoft-edgetts" if role_key == "MODEL_PEITHO" else "gemini-codeassist"
        spec = spec_map.get(eng_id)
        tech_model_id = spec.default_role_models.get(role_key, "") if spec is not None else ""
        bindings[role_key] = {
            "engine_id": eng_id,
            "tech_model_id": tech_model_id,
            "options": {},
        }
    return {
        "enabled_engines": sorted(spec_map.keys()),
        "default_chat_engine": "gemini-codeassist",
        "bindings": bindings,
        "model_catalog_overrides": {},
    }


def _rename_legacy_in_obj(obj: Any) -> Tuple[Any, int]:
    """Renomme récursivement les clés/valeurs exactes de modèles legacy dans un objet JSON."""
    if isinstance(obj, str):
        if obj in LEGACY_MODEL_RENAMES:
            return LEGACY_MODEL_RENAMES[obj], 1
        return obj, 0
    if isinstance(obj, list):
        total = 0
        out = []
        for item in obj:
            new_item, cnt = _rename_legacy_in_obj(item)
            out.append(new_item)
            total += cnt
        return out, total
    if isinstance(obj, dict):
        total = 0
        out_dict: Dict[str, Any] = {}
        for k, v in obj.items():
            new_k = k
            if isinstance(k, str) and k in LEGACY_MODEL_RENAMES:
                new_k = LEGACY_MODEL_RENAMES[k]
                total += 1
            new_v, cnt = _rename_legacy_in_obj(v)
            total += cnt
            if new_k not in out_dict:
                out_dict[new_k] = new_v
        return out_dict, total
    return obj, 0


def _decode_user_settings(raw_settings: Any) -> Optional[Dict[str, Any]]:
    """Décode user.settings (JSON direct ou éventuellement chiffré Fernet via WEBUI_SECRET_KEY)."""
    if isinstance(raw_settings, dict):
        return raw_settings
    if not isinstance(raw_settings, str):
        return None
    text = raw_settings.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass

    secret_key = os.environ.get("WEBUI_SECRET_KEY", "").strip()
    if not secret_key:
        return None
    try:
        from cryptography.fernet import Fernet  # type: ignore

        key_bytes = base64.urlsafe_b64encode(hashlib.sha256(secret_key.encode("utf-8")).digest())
        decrypted = Fernet(key_bytes).decrypt(text.encode("utf-8")).decode("utf-8")
        parsed = json.loads(decrypted)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _process_webui_db(
    webui_db_path: str,
    *,
    dry_run: bool,
) -> Tuple[bool, int, Dict[str, Dict[str, Any]]]:
    """Initialise/normalise echo.models_admin_config et extrait les UserValves echo_orchestrator."""
    admin_initialized = False
    renamed = 0
    collected_valves: Dict[str, Dict[str, Any]] = {}

    if not os.path.isfile(webui_db_path) or os.path.getsize(webui_db_path) == 0:
        return admin_initialized, renamed, collected_valves

    uri_path = os.path.abspath(webui_db_path).replace("\\", "/")
    mode = "ro" if dry_run else "rw"
    with closing(sqlite3.connect(f"file:{uri_path}?mode={mode}", uri=True, timeout=10.0, isolation_level=None)) as conn:
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")

            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }

            if "config" in tables:
                cfg_cols = [c[1] for c in conn.execute('PRAGMA table_info("config")').fetchall()]
                if "key" in cfg_cols and "value" in cfg_cols:
                    has_updated_at = "updated_at" in cfg_cols
                    row = conn.execute(
                        "SELECT value FROM config WHERE key = ?",
                        (MODELS_ADMIN_CONFIG_KEY,),
                    ).fetchone()
                    if row is None:
                        admin_initialized = True
                        if not dry_run:
                            payload = json.dumps(_build_default_admin_config(), ensure_ascii=False)
                            if has_updated_at:
                                conn.execute(
                                    "INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                                    (MODELS_ADMIN_CONFIG_KEY, payload, int(time.time())),
                                )
                            else:
                                conn.execute(
                                    "INSERT INTO config (key, value) VALUES (?, ?)",
                                    (MODELS_ADMIN_CONFIG_KEY, payload),
                                )
                    else:
                        raw_val = row[0]
                        try:
                            cfg_obj = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
                        except Exception:
                            cfg_obj = None
                        if cfg_obj is not None:
                            new_cfg, cnt = _rename_legacy_in_obj(cfg_obj)
                            if cnt > 0:
                                renamed += cnt
                                if not dry_run:
                                    payload = json.dumps(new_cfg, ensure_ascii=False)
                                    if has_updated_at:
                                        conn.execute(
                                            "UPDATE config SET value = ?, updated_at = ? WHERE key = ?",
                                            (payload, int(time.time()), MODELS_ADMIN_CONFIG_KEY),
                                        )
                                    else:
                                        conn.execute(
                                            "UPDATE config SET value = ? WHERE key = ?",
                                            (payload, MODELS_ADMIN_CONFIG_KEY),
                                        )

            if "user" in tables:
                u_cols = {c[1] for c in conn.execute('PRAGMA table_info("user")').fetchall()}
                if "id" in u_cols and "settings" in u_cols:
                    for uid, raw_settings in conn.execute("SELECT id, settings FROM user").fetchall():
                        if not uid or raw_settings is None:
                            continue
                        settings = _decode_user_settings(raw_settings)
                        if not isinstance(settings, dict):
                            continue
                        funcs = settings.get("functions")
                        valves = funcs.get("valves") if isinstance(funcs, dict) else None
                        orch_valves = valves.get("echo_orchestrator") if isinstance(valves, dict) else None
                        if not isinstance(orch_valves, dict):
                            continue
                        extracted: Dict[str, Any] = {}
                        if "API_PRIORITY" in orch_valves and orch_valves["API_PRIORITY"] not in (None, ""):
                            extracted["API_PRIORITY"] = str(orch_valves["API_PRIORITY"]).strip()
                        if "ENABLE_PAID_CREDITS" in orch_valves and orch_valves["ENABLE_PAID_CREDITS"] is not None:
                            extracted["ENABLE_PAID_CREDITS"] = bool(orch_valves["ENABLE_PAID_CREDITS"])
                        if extracted:
                            collected_valves[str(uid)] = extracted

            if not dry_run:
                conn.execute("COMMIT")
        except Exception:
            if not dry_run:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            raise

    return admin_initialized, renamed, collected_valves


def _rename_legacy_in_sqlite_db(
    db_path: str,
    kind: str,
    *,
    dry_run: bool,
) -> int:
    """Renomme les valeurs exactes de modèles legacy dans identity.db ou session.db."""
    uri_path = os.path.abspath(db_path).replace("\\", "/")
    mode = "ro" if dry_run else "rw"
    renamed = 0
    with closing(sqlite3.connect(f"file:{uri_path}?mode={mode}", uri=True, timeout=10.0, isolation_level=None)) as conn:
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")

            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }

            if "echo_settings" in tables:
                for old_name, new_name in LEGACY_MODEL_RENAMES.items():
                    if dry_run:
                        cnt = conn.execute(
                            "SELECT COUNT(*) FROM echo_settings WHERE value = ?",
                            (old_name,),
                        ).fetchone()[0]
                        renamed += int(cnt or 0)
                    else:
                        cur = conn.execute(
                            "UPDATE echo_settings SET value = ? WHERE value = ?",
                            (new_name, old_name),
                        )
                        renamed += max(0, cur.rowcount)

            if kind == echo_db_schema.DB_KIND_IDENTITY and "user_model_bindings" in tables:
                for old_name, new_name in LEGACY_MODEL_RENAMES.items():
                    if dry_run:
                        cnt = conn.execute(
                            "SELECT COUNT(*) FROM user_model_bindings WHERE role_key = ?",
                            (old_name,),
                        ).fetchone()[0]
                        renamed += int(cnt or 0)
                    else:
                        exists_old = conn.execute(
                            "SELECT 1 FROM user_model_bindings WHERE role_key = ?",
                            (old_name,),
                        ).fetchone() is not None
                        if exists_old:
                            conn.execute(
                                "UPDATE OR IGNORE user_model_bindings SET role_key = ? WHERE role_key = ?",
                                (new_name, old_name),
                            )
                            conn.execute(
                                "DELETE FROM user_model_bindings WHERE role_key = ?",
                                (old_name,),
                            )
                            renamed += 1

            if kind == echo_db_schema.DB_KIND_SESSION and "message_shadows" in tables:
                for old_name, new_name in LEGACY_MODEL_RENAMES.items():
                    if dry_run:
                        cnt = conn.execute(
                            "SELECT COUNT(*) FROM message_shadows WHERE model_id = ?",
                            (old_name,),
                        ).fetchone()[0]
                        renamed += int(cnt or 0)
                    else:
                        cur = conn.execute(
                            "UPDATE message_shadows SET model_id = ? WHERE model_id = ?",
                            (new_name, old_name),
                        )
                        renamed += max(0, cur.rowcount)

            if not dry_run:
                conn.execute("COMMIT")
        except Exception:
            if not dry_run:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            raise
    return renamed


def _apply_user_valves(
    users_root: str,
    collected_valves: Dict[str, Dict[str, Any]],
    *,
    dry_run: bool,
) -> int:
    """Fusionne API_PRIORITY / ENABLE_PAID_CREDITS dans user_model_bindings et engine_kv."""
    migrated = 0
    now_int = int(time.time())

    for raw_uid, vals in collected_valves.items():
        safe_uid = sanitize_echo_id(raw_uid)
        user_dir = os.path.join(users_root, safe_uid)
        id_db_path = os.path.join(user_dir, "identity.db")
        if not os.path.isfile(id_db_path):
            continue

        api_priority = vals.get("API_PRIORITY")
        enable_paid = vals.get("ENABLE_PAID_CREDITS")

        uri_path = os.path.abspath(id_db_path).replace("\\", "/")
        mode = "ro" if dry_run else "rw"
        did_update = False
        bound_engine_id = "gemini-codeassist"
        missing_bindings_table = False
        with closing(sqlite3.connect(f"file:{uri_path}?mode={mode}", uri=True, timeout=10.0, isolation_level=None)) as conn:
            try:
                conn.execute("PRAGMA busy_timeout = 10000")
                if not dry_run:
                    conn.execute("BEGIN IMMEDIATE")

                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "user_model_bindings" not in tables:
                    if not dry_run:
                        conn.execute("ROLLBACK")
                    missing_bindings_table = True
                else:
                    row = conn.execute(
                        "SELECT engine_id, options_json FROM user_model_bindings WHERE role_key = 'CHAT_ENGINE'"
                    ).fetchone()
                    if row is not None:
                        bound_engine_id = str(row[0] or "gemini-codeassist")
                        try:
                            opts = json.loads(row[1]) if row[1] else {}
                        except Exception:
                            opts = {}
                        if not isinstance(opts, dict):
                            opts = {}
                    else:
                        opts = {}

                    opts_changed = False
                    if api_priority and "service_tier" not in opts:
                        opts["service_tier"] = str(api_priority)
                        opts_changed = True
                    if enable_paid is not None and "enable_paid_credits" not in opts:
                        opts["enable_paid_credits"] = bool(enable_paid)
                        opts_changed = True

                    if opts_changed:
                        did_update = True
                        if not dry_run:
                            if row is None:
                                conn.execute(
                                    "INSERT INTO user_model_bindings "
                                    "(role_key, engine_id, tech_model_id, options_json, updated_at) "
                                    "VALUES ('CHAT_ENGINE', ?, '', ?, ?)",
                                    (bound_engine_id, json.dumps(opts, ensure_ascii=False), now_int),
                                )
                            else:
                                conn.execute(
                                    "UPDATE user_model_bindings SET options_json = ?, updated_at = ? "
                                    "WHERE role_key = 'CHAT_ENGINE'",
                                    (json.dumps(opts, ensure_ascii=False), now_int),
                                )

                    if not dry_run:
                        conn.execute("COMMIT")
            except Exception:
                if not dry_run:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                raise

        if missing_bindings_table:
            if dry_run and (api_priority or enable_paid is not None):
                migrated += 1
            continue

        if bound_engine_id == "gemini-codeassist" and enable_paid is not None:
            ca_db_path = os.path.join(user_dir, "engine-gemini-codeassist.db")
            kv_already_present = False
            if os.path.isfile(ca_db_path):
                ca_uri = os.path.abspath(ca_db_path).replace("\\", "/")
                with closing(sqlite3.connect(f"file:{ca_uri}?mode=ro", uri=True, timeout=5.0)) as ca_conn:
                    ca_tbls = {
                        r[0]
                        for r in ca_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    }
                    if "engine_kv" in ca_tbls:
                        kv_already_present = (
                            ca_conn.execute(
                                "SELECT 1 FROM engine_kv WHERE key = 'enable_paid_credits'"
                            ).fetchone()
                            is not None
                        )
            if not kv_already_present:
                if not dry_run:
                    echo_db_schema._write_engine_db_rows(
                        user_dir,
                        "gemini-codeassist",
                        echo_db_schema.DB_KIND_ENGINE_USER,
                        kv_rows={"enable_paid_credits": "true" if enable_paid else "false"},
                    )
                did_update = True

        if did_update:
            migrated += 1

    return migrated


def run(dry_run: bool = True) -> dict[str, Any]:
    """Point d'entrée de la migration 011 (idempotent, fail-fast, compatible dry_run)."""
    data_dir = os.environ.get("ECHO_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/backend/data"
    webui_db_path = os.path.join(data_dir, "webui.db")
    users_root = os.path.join(data_dir, "users")

    admin_config_initialized, legacy_model_refs_renamed, collected_valves = _process_webui_db(
        webui_db_path, dry_run=bool(dry_run)
    )

    total_dbs = 0
    counts: Dict[str, int] = {
        "created": 0,
        "migrated": 0,
        "up_to_date": 0,
        "locked": 0,
        "error": 0,
    }
    roundtrip_verified_rows = 0
    user_valves_migrated = 0

    if os.path.isdir(users_root):
        rep = echo_db_schema.migrate_all(users_root=users_root, dry_run=bool(dry_run))
        counts = dict(rep.get("counts", counts))
        total_dbs = int(rep.get("total", 0))
        roundtrip_verified_rows = int(rep.get("roundtrip_verified_total", 0))

        if counts.get("error", 0) > 0 or counts.get("locked", 0) > 0:
            raise RuntimeError(
                f"Migration 011 interrompue : error={counts.get('error', 0)}, locked={counts.get('locked', 0)}"
            )

        for db_path, kind in echo_db_schema.iter_echo_databases(users_root):
            if kind in (echo_db_schema.DB_KIND_IDENTITY, echo_db_schema.DB_KIND_SESSION):
                legacy_model_refs_renamed += _rename_legacy_in_sqlite_db(
                    db_path, kind, dry_run=bool(dry_run)
                )

        if collected_valves:
            user_valves_migrated = _apply_user_valves(
                users_root, collected_valves, dry_run=bool(dry_run)
            )

    return {
        "dry_run": bool(dry_run),
        "schema_version": echo_db_schema.ECHO_DB_SCHEMA_VERSION,
        "admin_config_initialized": bool(admin_config_initialized),
        "user_valves_migrated": int(user_valves_migrated),
        "legacy_model_refs_renamed": int(legacy_model_refs_renamed),
        "total_dbs": int(total_dbs),
        "counts": counts,
        "roundtrip_verified_rows": int(roundtrip_verified_rows),
    }
