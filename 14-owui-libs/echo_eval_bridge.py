# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Ephemeral OpenAI Eval Bridge
author: Wilfried BARNAVON
version: 6.68.20.1
description: Bridge OpenAI éphémère isolé (micro-listener 127.0.0.1:8035..8039 + tunnel SSH) pour évaluation externe.

VERROU DE SÉCURITÉ MICRO-LISTENER (127.0.0.1:8035..8039) :
- Le tunnel SSH `EchoSSHTunnelServer` n'autorise le port-forwarding TCP que vers
  `localhost:<internal_port>` (plage 8035..8039, jamais exposée par Docker).
- Le micro-listener ASGI dédié n'expose exclusivement que `/health`, `/v1/models` et
  `/v1/chat/completions`. Aucune route `:8080`, Open WebUI, ni Admin n'est joignable
  via ce tunnel SSH.
- Toute requête comportant des en-têtes proxy externes (`x-forwarded-for`, `x-real-ip`,
  `x-echo-sso-secret`) est immédiatement rejetée en HTTP 403.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.20.1: Découplage total de open_webui.models.users via echo_host_store.HostUsers dans _get_users_model().
# 6.63.3.1: Prise en charge des instances dérivées multi-instances dans le bridge d'évaluation.
# 6.62.6.1: Mutualisation de la purge Qdrant dans _teardown_temp_user sur echo_http.get_internal_http_client().
# 6.61.0.1: Bridge OpenAI Eval éphémère complet (dry_run, mode orchestrator, eval_tmp_* 49+1<=50, teardown, micro-listener 127.0.0.1:8035..8039, SSH).

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import importlib.util
import inspect
import json
import logging
import os
import secrets
import shutil
import socket
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional, Sequence

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from echo_constants import (
    COLLECTION_META_ARTIFACTS,
    COLLECTION_SESSION_RAG,
    ECHO_EVAL_BRIDGE_DEFAULT_TTL_SEC,
    ECHO_EVAL_BRIDGE_INTERNAL_PORT_END,
    ECHO_EVAL_BRIDGE_INTERNAL_PORT_START,
    ECHO_EVAL_BRIDGE_MAX_CONCURRENCY,
    ECHO_EVAL_BRIDGE_MAX_SESSIONS,
    ECHO_EVAL_BRIDGE_MAX_TTL_SEC,
    ECHO_EVAL_BRIDGE_MIN_TTL_SEC,
    ECHO_EVAL_BRIDGE_TOKEN_PREFIX,
    ECHO_EVAL_TEMP_USER_PREFIX,
    ECHO_SSH_PORT_RANGE_END,
    ECHO_SSH_PORT_RANGE_START,
)
from echo_core import (
    load_assembled_system_prompt,
    resolve_placeholders,
    sanitize_tool_output_text,
)
from echo_db_schema import open_db
from echo_evals import (
    EVAL_LOGICAL_MODELS,
    _cleanup_eval_chat_dir,
    _compute_cost_safe,
    extract_eval_response,
    list_eval_eligible_engines,
)
from echo_paths import ECHO_USERS_ROOT, sanitize_echo_id
from echo_ssh_tunnel import EchoSSHTunnelServer
from echo_state_manager import EchoStateManager
from echo_telemetry import (
    EVAL_CHAT_ID_PREFIX,
    ensure_telemetry_db,
    prune_expired_eval_bridge_tokens,
)
from engines import EchoEngineRouter
from engines.specs import LANE_BACKGROUND

logger = logging.getLogger("echo.eval_bridge")

_PROXY_FORBIDDEN_HEADERS = frozenset(
    {"x-forwarded-for", "x-real-ip", "x-echo-sso-secret"}
)
_BRIDGE_VALID_MODES = frozenset({"dry_run", "orchestrator"})
_MAX_REQUESTS_CAP = 10000
_ECHO_MAX_TOTAL_USERS = 50
Users: Any = None


def _get_users_model() -> Any:
    """Résout paresseusement `echo_host_store.HostUsers` (injectable en test)."""
    global Users
    if Users is not None:
        return Users
    from echo_host_store import HostUsers as _HostUsers  # type: ignore

    Users = _HostUsers
    return Users


def _load_orchestrator_pipe_cls() -> Any:
    """Charge `echo_orchestrator.Pipe` sans couplage fort au répertoire de travail."""
    try:
        from echo_orchestrator import Pipe  # type: ignore

        return Pipe
    except ImportError:
        candidates = [
            "/opt/ECHO/owui-pipes/echo_orchestrator.py",
            os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "10-owui-pipes",
                "echo_orchestrator.py",
            ),
        ]
        for path in candidates:
            if os.path.isfile(path):
                spec = importlib.util.spec_from_file_location("echo_orchestrator", path)
                if spec is not None and spec.loader is not None:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    return mod.Pipe
        raise ImportError("Unable to locate echo_orchestrator.py for Eval Bridge orchestrator mode")


class EvalBridgeValidationError(ValueError):
    """Paramètres de création de session Bridge invalides (HTTP 400)."""


class EvalBridgeConflictError(RuntimeError):
    """Plafond de sessions Bridge actives atteint ou conflit d'allocation (HTTP 409)."""


class EvalBridgeNotFoundError(KeyError):
    """Session Bridge introuvable (HTTP 404)."""


# --- 1. Helpers Crypto & Persistance telemetry.db::eval_bridge_tokens ---


def hash_eval_bridge_token(raw_token: str) -> str:
    """Calcule l'empreinte SHA-256 hexadécimale d'un jeton Bearer Bridge."""
    return hashlib.sha256(str(raw_token or "").encode("utf-8")).hexdigest()


def generate_eval_bridge_token() -> str:
    """Génère un jeton Bearer aléatoire préfixé `echo_eval_`."""
    return f"{ECHO_EVAL_BRIDGE_TOKEN_PREFIX}{secrets.token_hex(32)}"


def purge_expired_tokens(
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> int:
    """Purge les jetons Bridge expirés de `telemetry.db`."""
    return prune_expired_eval_bridge_tokens(db_path=db_path, now_ts=now_ts)


def _row_to_session_dict(row: Any) -> dict[str, Any]:
    """Convertit une ligne SQLite `eval_bridge_tokens` en dict public (sans `token_hash`)."""
    try:
        engines = json.loads(str(row["allowed_engines_json"] or "[]"))
        if not isinstance(engines, list):
            engines = []
    except Exception:
        engines = []
    return {
        "token_id": str(row["token_id"]),
        "actor_id": str(row["actor_id"]),
        "mode": str(row["mode"]),
        "temp_user_id": str(row["temp_user_id"] or ""),
        "allowed_engines": [str(e) for e in engines],
        "ssh_port": int(row["ssh_port"]),
        "internal_port": int(row["internal_port"]),
        "max_requests": int(row["max_requests"]),
        "request_count": int(row["request_count"]),
        "created_at": float(row["created_at"]),
        "expires_at": float(row["expires_at"]),
        "last_used_at": float(row["last_used_at"]),
    }


def list_active_bridge_sessions(
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> list[dict[str, Any]]:
    """Liste les sessions Bridge actives après purge des expirées (sans jamais exposer `token_hash`)."""
    now = float(now_ts) if now_ts is not None else time.time()
    path = ensure_telemetry_db(db_path)
    purge_expired_tokens(db_path=path, now_ts=now)
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT token_id, actor_id, mode, temp_user_id, allowed_engines_json, "
            "ssh_port, internal_port, max_requests, request_count, "
            "created_at, expires_at, last_used_at "
            "FROM eval_bridge_tokens WHERE expires_at > ? ORDER BY created_at DESC",
            (now,),
        ).fetchall()
    return [_row_to_session_dict(r) for r in rows]


def get_bridge_session_by_id(
    token_id: str,
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Retourne une session Bridge active par `token_id` (ou `None` si absente/expirée)."""
    now = float(now_ts) if now_ts is not None else time.time()
    path = ensure_telemetry_db(db_path)
    purge_expired_tokens(db_path=path, now_ts=now)
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT token_id, actor_id, mode, temp_user_id, allowed_engines_json, "
            "ssh_port, internal_port, max_requests, request_count, "
            "created_at, expires_at, last_used_at "
            "FROM eval_bridge_tokens WHERE token_id = ? AND expires_at > ?",
            (str(token_id or ""), now),
        ).fetchone()
    return _row_to_session_dict(row) if row is not None else None


def verify_bridge_bearer_token(
    raw_token: str,
    *,
    expected_token_id: str,
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Vérifie un Bearer token en temps constant pour un `expected_token_id` donné."""
    token = str(raw_token or "").strip()
    if not token.startswith(ECHO_EVAL_BRIDGE_TOKEN_PREFIX):
        return None
    now = float(now_ts) if now_ts is not None else time.time()
    path = ensure_telemetry_db(db_path)
    purge_expired_tokens(db_path=path, now_ts=now)
    candidate_hash = hash_eval_bridge_token(token)
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT token_id, token_hash, actor_id, mode, temp_user_id, allowed_engines_json, "
            "ssh_port, internal_port, max_requests, request_count, "
            "created_at, expires_at, last_used_at "
            "FROM eval_bridge_tokens WHERE token_id = ? AND expires_at > ?",
            (str(expected_token_id or ""), now),
        ).fetchone()
    if row is None:
        return None
    if not hmac.compare_digest(str(row["token_hash"] or ""), candidate_hash):
        return None
    if str(row["token_id"]) != str(expected_token_id):
        return None
    return _row_to_session_dict(row)


def increment_bridge_request_count(
    token_id: str,
    *,
    db_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> tuple[bool, int]:
    """Incrémente atomiquement `request_count` si `< max_requests` et non expiré."""
    now = float(now_ts) if now_ts is not None else time.time()
    path = ensure_telemetry_db(db_path)
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "UPDATE eval_bridge_tokens "
            "SET request_count = request_count + 1, last_used_at = ? "
            "WHERE token_id = ? AND request_count < max_requests AND expires_at > ?",
            (now, str(token_id or ""), now),
        )
        updated = int(cur.rowcount or 0) == 1
        row = conn.execute(
            "SELECT request_count FROM eval_bridge_tokens WHERE token_id = ?",
            (str(token_id or ""),),
        ).fetchone()
        conn.commit()
    current_count = int(row["request_count"]) if row is not None else 0
    return updated, current_count


def delete_bridge_token_row(token_id: str, db_path: Optional[str] = None) -> bool:
    """Supprime immédiatement la ligne `eval_bridge_tokens` (révocation instantanée)."""
    path = ensure_telemetry_db(db_path)
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "DELETE FROM eval_bridge_tokens WHERE token_id = ?",
            (str(token_id or ""),),
        )
        deleted = int(cur.rowcount or 0) > 0
        conn.commit()
    return deleted


def _get_bridge_temp_user_id(token_id: str, db_path: Optional[str] = None) -> str:
    """Lit `temp_user_id` d'une session (y compris si elle vient d'expirer)."""
    path = ensure_telemetry_db(db_path)
    with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT temp_user_id FROM eval_bridge_tokens WHERE token_id = ?",
            (str(token_id or ""),),
        ).fetchone()
    return str(row["temp_user_id"] or "") if row is not None else ""


# --- 1b. Provisioning & Teardown Utilisateur Éphémère (49 + 1 <= 50) ---


async def _teardown_temp_user(
    tmp_uid: str,
    *,
    users_root: Optional[str] = None,
    qdrant_url: Optional[str] = None,
) -> None:
    """Détruit intégralement et en fail-safe un compte éphémère `eval_tmp_*`."""
    uid = str(tmp_uid or "").strip()
    if (
        not uid.startswith(ECHO_EVAL_TEMP_USER_PREFIX)
        or "/" in uid
        or "\\" in uid
        or ".." in uid
    ):
        raise ValueError(f"Refusing teardown for non-ephemeral user_id: {uid!r}")

    # 1) Arrêt / nettoyage fail-safe des éventuels sous-agents / terminaux
    try:
        from echo_subagent_hub import cleanup_expired_purged_subagents_sync  # type: ignore

        cleanup_expired_purged_subagents_sync(user_id=uid, max_age_sec=0)
    except Exception:
        pass

    # 2) Purge Qdrant filtrée par user_id (fail-safe, timeout 10s)
    eff_qdrant = (
        str(qdrant_url or os.environ.get("QDRANT_URL", "http://echo-qdrant:6333")).rstrip("/")
    )
    if eff_qdrant:
        try:
            from echo_http import get_internal_http_client

            q_filter = {"filter": {"must": [{"key": "user_id", "match": {"value": uid}}]}}
            client = get_internal_http_client()
            for col in (COLLECTION_META_ARTIFACTS, COLLECTION_SESSION_RAG):
                try:
                    await client.post(
                        f"{eff_qdrant}/collections/{col}/points/delete",
                        json=q_filter,
                        timeout=10.0,
                    )
                except Exception as exc:
                    logger.warning(
                        "[EVAL BRIDGE] Purge Qdrant (%s) échouée pour %s: %s",
                        col,
                        uid,
                        exc,
                    )
        except Exception as exc:
            logger.warning("[EVAL BRIDGE] Client Qdrant indisponible pour %s: %s", uid, exc)

    # 3) Suppression disque users/{safe_tmp_uid}/ avec garde commonpath & anti-symlink
    try:
        eff_root = users_root or ECHO_USERS_ROOT
        safe_uid = sanitize_echo_id(uid)
        if eff_root and safe_uid.startswith(ECHO_EVAL_TEMP_USER_PREFIX):
            real_root = os.path.realpath(eff_root)
            target_dir = os.path.join(real_root, safe_uid)
            if (
                os.path.lexists(target_dir)
                and not os.path.islink(target_dir)
                and os.path.isdir(target_dir)
            ):
                real_target = os.path.realpath(target_dir)
                if os.path.commonpath([real_root, real_target]) == real_root and real_target != real_root:
                    shutil.rmtree(real_target, ignore_errors=True)
    except Exception as exc:
        logger.warning("[EVAL BRIDGE] Suppression disque échouée pour %s: %s", uid, exc)

    # 4) Suppression utilisateur dans webui.db (fail-safe si déjà absent)
    try:
        users_model = _get_users_model()
        await users_model.delete_user_by_id(uid)
    except Exception as exc:
        logger.warning("[EVAL BRIDGE] Suppression webui.db échouée pour %s: %s", uid, exc)


async def _provision_temp_user(
    token_id: str,
    actor_id: str,
    allowed_engines: Sequence[str],
    *,
    users_root: Optional[str] = None,
    qdrant_url: Optional[str] = None,
) -> str:
    """Crée un compte `eval_tmp_<token_id>` et rechiffre uniquement les moteurs autorisés."""
    tmp_uid = f"{ECHO_EVAL_TEMP_USER_PREFIX}{token_id}"
    email = f"eval-tmp-{token_id}@eval.local"
    name = f"ECHO Eval ({str(token_id)[:8]})"

    try:
        users_model = _get_users_model()
        await users_model.insert_new_user(
            id=tmp_uid,
            name=name,
            email=email,
            role="user",
        )

        src_sm = EchoStateManager(user_id=actor_id, chat_id=None, db_root_dir=users_root)
        dst_sm = EchoStateManager(user_id=tmp_uid, chat_id=None, db_root_dir=users_root)
        for eid in allowed_engines:
            entry = src_sm.get_engine_credentials(eid)
            if entry is not None:
                dst_sm.save_engine_credentials(
                    eid,
                    str(entry.get("auth_mode") or ""),
                    entry.get("credentials") or {},
                    enabled=True,
                )
        allowed_set = set(allowed_engines)
        src_instances = src_sm.get_user_engine_instances()
        filtered_instances = {eid: meta for eid, meta in src_instances.items() if eid in allowed_set}
        if filtered_instances:
            from engines.instances import ENGINE_INSTANCES_SETTINGS_KEY

            with dst_sm._write_tx(identity=True) as conn:
                dst_sm._write_setting_dict(conn, ENGINE_INSTANCES_SETTINGS_KEY, filtered_instances)
        from engines.specs import ENGINE_OPTIONS_KEY_PREFIX

        src_bindings = src_sm.get_user_model_bindings()
        opt_bulk: dict[str, dict[str, Any]] = {}
        for eid in allowed_engines:
            rk = f"{ENGINE_OPTIONS_KEY_PREFIX}{eid}"
            entry = src_bindings.get(rk)
            if isinstance(entry, dict):
                opt_bulk[rk] = {
                    "engine_id": str(entry.get("engine_id") or eid),
                    "tech_model_id": str(entry.get("tech_model_id") or ""),
                    "options": dict(entry.get("options") or {}) if isinstance(entry.get("options"), dict) else {},
                }
        if opt_bulk:
            dst_sm.save_user_model_bindings_bulk(opt_bulk)
        return tmp_uid
    except Exception:
        try:
            await _teardown_temp_user(tmp_uid, users_root=users_root, qdrant_url=qdrant_url)
        except Exception:
            pass
        raise


# --- 2. Conversion OpenAI <-> ECHO ---


def parse_bridge_model_id(model_str: str) -> tuple[str, str, Optional[str]]:
    """Parse `<engine_id>:<logical_model>[:<tech_model_id>]` et valide le modèle logique."""
    raw = str(model_str or "").strip()
    parts = raw.split(":", 2)
    if len(parts) < 2:
        raise EvalBridgeValidationError(
            f"Invalid bridge model format '{raw}': expected <engine_id>:<logical_model>[:<tech_model_id>]"
        )
    engine_id = parts[0].strip()
    logical_model = parts[1].strip()
    tech_model_id = parts[2].strip() if len(parts) == 3 and parts[2].strip() else None

    if not engine_id:
        raise EvalBridgeValidationError("Bridge model engine_id cannot be empty")
    if logical_model not in EVAL_LOGICAL_MODELS and logical_model != "AUTO":
        raise EvalBridgeValidationError(
            f"Unsupported logical_model '{logical_model}' in bridge model '{raw}'"
        )
    return engine_id, logical_model, tech_model_id


def _extract_text_content(content: Any) -> str:
    """Extrait le texte d'un champ `content` OpenAI (chaîne ou liste de blocs)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                txt = item.get("text")
                if isinstance(txt, str):
                    chunks.append(txt)
            elif isinstance(item, str):
                chunks.append(item)
        return "\n".join(chunks)
    if content is None:
        return ""
    return str(content)


def build_bridge_payload(
    messages: Sequence[dict[str, Any]],
    *,
    engine_id: str,
    logical_model: str,
    tools: Optional[Sequence[dict[str, Any]]] = None,
    system_prompt: Optional[str] = None,
    temperature: Optional[float] = None,
) -> dict[str, Any]:
    """Construit un payload Gemini/ECHO complet depuis des messages/outils OpenAI."""
    raw_sys = load_assembled_system_prompt() if system_prompt is None else str(system_prompt)
    resolved_sys = resolve_placeholders(
        raw_sys,
        model_id=logical_model,
        model_origin=engine_id,
    )

    extra_system_blocks: list[str] = []
    contents: list[dict[str, Any]] = []
    tool_call_names: dict[str, str] = {}

    for msg in messages or ():
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").strip().lower()
        text_val = _extract_text_content(msg.get("content"))

        if role == "system":
            if text_val.strip():
                extra_system_blocks.append(text_val.strip())
            continue

        if role == "user":
            wrapped = f"<REQUETE_UTILISATEUR>\n{text_val}\n</REQUETE_UTILISATEUR>"
            contents.append({"role": "user", "parts": [{"text": wrapped}]})
            continue

        if role == "assistant":
            parts: list[dict[str, Any]] = []
            if text_val:
                parts.append({"text": text_val})
            raw_calls = msg.get("tool_calls")
            if isinstance(raw_calls, list):
                for tc in raw_calls:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    fn_name = str(fn.get("name") or tc.get("name") or "").strip()
                    if not fn_name:
                        continue
                    tc_id = str(tc.get("id") or "").strip()
                    if tc_id:
                        tool_call_names[tc_id] = fn_name
                    raw_args = fn.get("arguments", {})
                    if isinstance(raw_args, str):
                        try:
                            parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                        except Exception:
                            parsed_args = {"raw": raw_args}
                    elif isinstance(raw_args, dict):
                        parsed_args = dict(raw_args)
                    else:
                        parsed_args = {}
                    if not isinstance(parsed_args, dict):
                        parsed_args = {"value": parsed_args}
                    parts.append({"functionCall": {"name": fn_name, "args": parsed_args}})
            if parts:
                contents.append({"role": "model", "parts": parts})
            continue

        if role == "tool":
            tc_id = str(msg.get("tool_call_id") or "").strip()
            fn_name = str(msg.get("name") or tool_call_names.get(tc_id) or "tool").strip()
            sanitized = sanitize_tool_output_text(text_val, escape_protocol_tags=False)
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": fn_name,
                                "response": {"content": sanitized},
                            }
                        }
                    ],
                }
            )

    if extra_system_blocks:
        joined = "\n\n".join(extra_system_blocks)
        resolved_sys = (
            f"{resolved_sys}\n\n"
            f"<COMPLEMENT_EVALUATION>\n{joined}\n</COMPLEMENT_EVALUATION>"
        )

    payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": resolved_sys}]},
        "contents": contents,
    }

    func_decls: list[dict[str, Any]] = []
    for tool_def in tools or ():
        if not isinstance(tool_def, dict):
            continue
        if tool_def.get("type") == "function" and isinstance(tool_def.get("function"), dict):
            fn = tool_def["function"]
        else:
            fn = tool_def
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        decl: dict[str, Any] = {
            "name": name,
            "description": str(fn.get("description") or ""),
        }
        if isinstance(fn.get("parameters"), dict):
            decl["parameters"] = dict(fn["parameters"])
        func_decls.append(decl)

    if func_decls:
        payload["tools"] = [{"functionDeclarations": func_decls}]
        payload["tool_config"] = {"functionCallingConfig": {"mode": "AUTO"}}

    if temperature is not None:
        payload["generationConfig"] = {"temperature": float(temperature)}

    return payload


def format_openai_chat_completion(
    completion_id: str,
    model_str: str,
    text: str,
    function_calls: Sequence[dict[str, Any]],
    usage: dict[str, int],
    *,
    echo_meta: dict[str, Any],
    created_ts: Optional[int] = None,
) -> dict[str, Any]:
    """Formate une réponse ECHO/Gemini en objet OpenAI `chat.completion`."""
    calls_list = list(function_calls or ())
    formatted_calls: list[dict[str, Any]] = []
    for fc in calls_list:
        args_obj = fc.get("args") if isinstance(fc.get("args"), dict) else {}
        formatted_calls.append(
            {
                "id": f"call_{secrets.token_hex(8)}",
                "type": "function",
                "function": {
                    "name": str(fc.get("name") or ""),
                    "arguments": json.dumps(args_obj, ensure_ascii=False),
                },
            }
        )

    message_obj: dict[str, Any] = {
        "role": "assistant",
        "content": text if (text or not formatted_calls) else None,
    }
    if formatted_calls:
        message_obj["tool_calls"] = formatted_calls

    inp_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    return {
        "id": str(completion_id),
        "object": "chat.completion",
        "created": int(created_ts if created_ts is not None else time.time()),
        "model": str(model_str),
        "choices": [
            {
                "index": 0,
                "message": message_obj,
                "finish_reason": "tool_calls" if formatted_calls else "stop",
            }
        ],
        "usage": {
            "prompt_tokens": inp_tok,
            "completion_tokens": out_tok,
            "total_tokens": inp_tok + out_tok,
        },
        "echo_meta": dict(echo_meta),
    }


# --- 3. Garde Anti-Proxy & Micro-Listener ASGI ---


def _has_external_proxy_headers(headers: Any) -> bool:
    """Retourne True si la requête transporte des en-têtes proxy/SSO externes."""
    if headers is None:
        return False
    for key in headers.keys():
        if str(key).strip().lower() in _PROXY_FORBIDDEN_HEADERS:
            return True
    return False


def _extract_bearer_token(request: Request) -> str:
    auth = str(request.headers.get("authorization") or "").strip()
    if not auth.lower().startswith("bearer "):
        return ""
    return auth[7:].strip()


def _filter_callable_kwargs(fn: Callable[..., Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    sig = inspect.signature(fn)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in sig.parameters}


def create_eval_bridge_app(manager: "EvalBridgeManager", token_id: str) -> FastAPI:
    """Crée l'application ASGI isolée du micro-listener Bridge (`127.0.0.1:8035..8039`)."""
    app = FastAPI(
        title="ECHO Eval Bridge Micro-Listener",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def _reject_proxy_headers_middleware(request: Request, call_next: Any):
        if _has_external_proxy_headers(request.headers):
            return JSONResponse(
                status_code=403,
                content={"detail": "External proxy headers forbidden on eval bridge"},
            )
        return await call_next(request)

    def _authenticate(request: Request) -> dict[str, Any]:
        raw_token = _extract_bearer_token(request)
        session_row = verify_bridge_bearer_token(
            raw_token,
            expected_token_id=token_id,
            db_path=manager.db_path,
        )
        if session_row is None:
            raise HTTPException(status_code=401, detail="Invalid or expired eval bridge token")
        return session_row

    @app.get("/health")
    async def bridge_health():
        return {"status": "ok", "bridge": True}

    @app.get("/v1/models")
    async def bridge_list_models(request: Request):
        session_row = _authenticate(request)
        allowed = list(session_row.get("allowed_engines") or [])
        models_data: list[dict[str, Any]] = []
        created_ts = int(session_row.get("created_at") or time.time())
        for eid in allowed:
            for lm in EVAL_LOGICAL_MODELS:
                models_data.append(
                    {
                        "id": f"{eid}:{lm}",
                        "object": "model",
                        "created": created_ts,
                        "owned_by": "echo",
                    }
                )
        return {"object": "list", "data": models_data}

    @app.post("/v1/chat/completions")
    async def bridge_chat_completions(request: Request):
        session_row = _authenticate(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON request body")

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")

        model_str = str(body.get("model") or "").strip()
        try:
            eid, lm, tech_model_id = parse_bridge_model_id(model_str)
        except EvalBridgeValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        allowed_engines = set(session_row.get("allowed_engines") or [])
        if eid not in allowed_engines:
            raise HTTPException(
                status_code=403,
                detail=f"Engine '{eid}' is not allowed for this eval bridge session",
            )

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise HTTPException(status_code=400, detail="'messages' must be a non-empty list")

        allowed_call, _ = increment_bridge_request_count(token_id, db_path=manager.db_path)
        if not allowed_call:
            raise HTTPException(
                status_code=429,
                detail="Eval bridge session request quota exceeded or expired",
            )

        tools = body.get("tools")
        temperature = body.get("temperature")
        if temperature is not None and (
            isinstance(temperature, bool) or not isinstance(temperature, (int, float))
        ):
            raise HTTPException(status_code=400, detail="'temperature' must be a number")

        async with manager.semaphore:
            if session_row.get("mode") == "orchestrator":
                return await manager._execute_orchestrator_completion(
                    session_row=session_row,
                    body=body,
                    engine_id=eid,
                    logical_model=lm,
                    tech_model_id=tech_model_id,
                )

            actor_id = str(session_row["actor_id"])
            chat_id = f"{EVAL_CHAT_ID_PREFIX}ext_{secrets.token_hex(8)}"
            eff_lm = lm if lm != "AUTO" else "MODEL_APOLLO"
            payload = build_bridge_payload(
                messages,
                engine_id=eid,
                logical_model=eff_lm,
                tools=tools if isinstance(tools, list) else None,
                temperature=float(temperature) if temperature is not None else None,
            )

            t0 = time.monotonic()
            resolved_tech = tech_model_id or ""
            try:
                if manager.dry_run_caller is not None:
                    raw_resp = await manager.dry_run_caller(
                        eid,
                        eff_lm,
                        tech_model_id,
                        payload,
                        actor_id,
                        chat_id,
                    )
                else:
                    router = EchoEngineRouter()
                    probe_cid = f"{EVAL_CHAT_ID_PREFIX}probe_{secrets.token_hex(6)}"
                    try:
                        engine_obj, resolved_spec, resolved_opts = router.resolve_binding(
                            actor_id,
                            eff_lm,
                            chat_id=probe_cid,
                            bindings_override={"CHAT_ENGINE": {"engine_id": eid}},
                            sealed_engine_id_override=eid,
                            users_root=manager.users_root,
                        )
                        resolved_tech = tech_model_id or str(resolved_spec.id or "")
                    finally:
                        _cleanup_eval_chat_dir(
                            actor_id, probe_cid, users_root=manager.users_root
                        )

                    call_kwargs = _filter_callable_kwargs(
                        engine_obj.call,
                        {
                            "chat_id": chat_id,
                            "lane": LANE_BACKGROUND,
                            "options": resolved_opts if isinstance(resolved_opts, dict) else {},
                            "users_root": manager.users_root,
                        },
                    )
                    raw_resp = await engine_obj.call(
                        resolved_tech,
                        payload,
                        actor_id,
                        **call_kwargs,
                    )
            finally:
                _cleanup_eval_chat_dir(actor_id, chat_id, users_root=manager.users_root)

            dur_ms = int((time.monotonic() - t0) * 1000)
            text, fcalls, usage = extract_eval_response(raw_resp)
            cost_usd = _compute_cost_safe(eid, resolved_tech or eff_lm, usage)
            return format_openai_chat_completion(
                f"chatcmpl-{secrets.token_hex(12)}",
                model_str,
                text,
                fcalls,
                usage,
                echo_meta={
                    "mode": "dry_run",
                    "engine_id": eid,
                    "logical_model": eff_lm,
                    "tech_model_id": resolved_tech,
                    "cost_usd": round(cost_usd, 6),
                    "duration_ms": dur_ms,
                    "cached_tokens": int(usage.get("cached_tokens") or 0),
                    "reasoning_tokens": int(usage.get("reasoning_tokens") or 0),
                },
            )

    return app


# --- 4. Gestionnaire Runtime EvalBridgeManager ---


@dataclass
class _BridgeRuntime:
    token_id: str
    internal_port: int
    ssh_port: int
    server: Any
    server_task: asyncio.Task
    tunnel: EchoSSHTunnelServer
    mode: str
    temp_user_id: str = ""


def _find_free_internal_port(excluded_ports: set[int]) -> int:
    """Alloue un port loopback libre dans `8035..8039` hors ports déjà utilisés."""
    for port in range(
        ECHO_EVAL_BRIDGE_INTERNAL_PORT_START,
        ECHO_EVAL_BRIDGE_INTERNAL_PORT_END + 1,
    ):
        if port in excluded_ports:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise EvalBridgeConflictError(
        f"No free internal bridge port in {ECHO_EVAL_BRIDGE_INTERNAL_PORT_START}-"
        f"{ECHO_EVAL_BRIDGE_INTERNAL_PORT_END}"
    )


class EvalBridgeManager:
    """Orchestre le cycle de vie des sessions Bridge OpenAI éphémères."""

    def __init__(
        self,
        *,
        db_path: Optional[str] = None,
        users_root: Optional[str] = None,
        dry_run_caller: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None,
        orchestrator_runner: Optional[Callable[..., Awaitable[Any]]] = None,
        user_count_provider: Optional[Callable[[], Awaitable[int]]] = None,
        qdrant_url: Optional[str] = None,
    ) -> None:
        self.db_path = db_path
        self.users_root = users_root
        self.dry_run_caller = dry_run_caller
        self.orchestrator_runner = orchestrator_runner
        self.user_count_provider = user_count_provider
        self.qdrant_url = qdrant_url
        self._runtimes: dict[str, _BridgeRuntime] = {}
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._lock: Optional[asyncio.Lock] = None

    @property
    def semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(ECHO_EVAL_BRIDGE_MAX_CONCURRENCY)
        return self._semaphore

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def list_sessions(self) -> dict[str, Any]:
        sessions = list_active_bridge_sessions(db_path=self.db_path)
        return {
            "sessions": sessions,
            "max_sessions": ECHO_EVAL_BRIDGE_MAX_SESSIONS,
            "active_orchestrator": any(s.get("mode") == "orchestrator" for s in sessions),
        }

    async def _get_total_users_count(self) -> int:
        if self.user_count_provider is not None:
            return int(await self.user_count_provider())
        users_model = _get_users_model()
        return int(await users_model.get_num_users() or 0)

    async def _execute_orchestrator_completion(
        self,
        *,
        session_row: dict[str, Any],
        body: dict[str, Any],
        engine_id: str,
        logical_model: str,
        tech_model_id: Optional[str],
    ) -> dict[str, Any]:
        tmp_uid = str(session_row.get("temp_user_id") or "").strip()
        if not tmp_uid.startswith(ECHO_EVAL_TEMP_USER_PREFIX):
            raise HTTPException(
                status_code=500,
                detail="Orchestrator session missing valid ephemeral user",
            )

        token_id = str(session_row.get("token_id") or "")
        chat_id = f"{EVAL_CHAT_ID_PREFIX}ext_{secrets.token_hex(8)}"
        model_str = str(body.get("model") or f"{engine_id}:{logical_model}")
        messages = body.get("messages") or []
        tools = body.get("tools")
        pipe_body: dict[str, Any] = {
            "model": model_str,
            "messages": messages,
            "stream": False,
        }
        if isinstance(tools, list):
            pipe_body["tools"] = tools

        metadata: dict[str, Any] = {
            "chat_id": chat_id,
            "eval_bridge": True,
            "eval_engine_id": engine_id,
        }
        if tech_model_id:
            metadata["eval_tech_model_id"] = tech_model_id

        t0 = time.monotonic()
        usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0}
        extra_meta: dict[str, Any] = {}
        try:
            if self.orchestrator_runner is not None:
                runner_res = await self.orchestrator_runner(
                    tmp_uid=tmp_uid,
                    chat_id=chat_id,
                    body=pipe_body,
                    engine_id=engine_id,
                    logical_model=logical_model,
                    tech_model_id=tech_model_id,
                    metadata=metadata,
                )
                if isinstance(runner_res, dict):
                    text = str(runner_res.get("text") or "")
                    if isinstance(runner_res.get("usage"), dict):
                        usage.update(runner_res["usage"])
                    if isinstance(runner_res.get("echo_meta"), dict):
                        extra_meta.update(runner_res["echo_meta"])
                else:
                    text = str(runner_res or "")
            else:
                pipe_cls = _load_orchestrator_pipe_cls()
                pipe_instance = pipe_cls()
                cog_mode = "AUTO" if logical_model == "AUTO" else "MANUAL"
                cog_model = "MODEL_ATHENA" if logical_model == "AUTO" else logical_model
                valves = pipe_instance.UserValves(
                    COGNITIVE_MODE=cog_mode,
                    COGNITIVE_MODEL=cog_model,
                )
                user_obj = {
                    "id": tmp_uid,
                    "email": f"eval-tmp-{token_id}@eval.local",
                    "name": f"ECHO Eval ({token_id[:8]})",
                    "role": "user",
                    "valves": valves,
                }
                chunks: list[str] = []
                async for chunk in pipe_instance.pipe(
                    pipe_body,
                    __user__=user_obj,
                    __metadata__=metadata,
                    __chat_id__=chat_id,
                    __tools__=tools,
                ):
                    if isinstance(chunk, str):
                        chunks.append(chunk)
                text = "".join(chunks)
        finally:
            _cleanup_eval_chat_dir(tmp_uid, chat_id, users_root=self.users_root)

        dur_ms = int((time.monotonic() - t0) * 1000)
        echo_meta = {
            "mode": "orchestrator",
            "engine_id": engine_id,
            "logical_model": logical_model,
            "tech_model_id": tech_model_id or "",
            "temp_user_id": tmp_uid,
            "duration_ms": dur_ms,
        }
        echo_meta.update(extra_meta)
        return format_openai_chat_completion(
            f"chatcmpl-{secrets.token_hex(12)}",
            model_str,
            text,
            [],
            usage,
            echo_meta=echo_meta,
        )

    async def create_session(
        self,
        *,
        actor_id: str,
        ttl_seconds: int = ECHO_EVAL_BRIDGE_DEFAULT_TTL_SEC,
        mode: str = "dry_run",
        allowed_engines: Sequence[str],
        max_requests: int = 500,
        request: Any = None,
    ) -> dict[str, Any]:
        eff_actor = str(actor_id or "").strip()
        if not eff_actor:
            raise EvalBridgeValidationError("actor_id is required")

        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
            raise EvalBridgeValidationError("ttl_seconds must be an integer")
        if ttl_seconds < ECHO_EVAL_BRIDGE_MIN_TTL_SEC or ttl_seconds > ECHO_EVAL_BRIDGE_MAX_TTL_SEC:
            raise EvalBridgeValidationError(
                f"ttl_seconds must be between {ECHO_EVAL_BRIDGE_MIN_TTL_SEC} "
                f"and {ECHO_EVAL_BRIDGE_MAX_TTL_SEC}"
            )

        if isinstance(max_requests, bool) or not isinstance(max_requests, int):
            raise EvalBridgeValidationError("max_requests must be an integer")
        if max_requests < 1 or max_requests > _MAX_REQUESTS_CAP:
            raise EvalBridgeValidationError(
                f"max_requests must be between 1 and {_MAX_REQUESTS_CAP}"
            )

        eff_mode = str(mode or "dry_run").strip().lower()
        if eff_mode not in _BRIDGE_VALID_MODES:
            raise EvalBridgeValidationError(f"Unsupported mode: {eff_mode}")

        raw_engines = [str(e or "").strip() for e in (allowed_engines or ()) if str(e or "").strip()]
        dedup_engines: list[str] = []
        for eid in raw_engines:
            if eid not in dedup_engines:
                dedup_engines.append(eid)
        if not dedup_engines:
            raise EvalBridgeValidationError("allowed_engines must contain at least one engine")

        eligible = {
            str(e.get("engine_id") or "")
            for e in list_eval_eligible_engines(user_id=eff_actor, users_root=self.users_root)
        }
        invalid_engines = [eid for eid in dedup_engines if eid not in eligible]
        if invalid_engines:
            raise EvalBridgeValidationError(
                f"Engines not eligible for eval bridge: {', '.join(invalid_engines)}"
            )

        async with self._get_lock():
            now = time.time()
            active = list_active_bridge_sessions(db_path=self.db_path, now_ts=now)
            if len(active) >= ECHO_EVAL_BRIDGE_MAX_SESSIONS:
                raise EvalBridgeConflictError(
                    f"Maximum active eval bridge sessions ({ECHO_EVAL_BRIDGE_MAX_SESSIONS}) reached"
                )

            if eff_mode == "orchestrator":
                if any(s.get("mode") == "orchestrator" for s in active) or any(
                    rt.mode == "orchestrator" for rt in self._runtimes.values()
                ):
                    raise EvalBridgeConflictError(
                        "An orchestrator eval bridge session is already active (max 1)"
                    )
                total_users = await self._get_total_users_count()
                if total_users >= _ECHO_MAX_TOTAL_USERS:
                    raise EvalBridgeConflictError(
                        f"Maximum total users ({_ECHO_MAX_TOTAL_USERS}) reached; "
                        "cannot provision ephemeral eval user"
                    )

            excluded_ports = {rt.internal_port for rt in self._runtimes.values()}
            excluded_ports.update(
                int(s["internal_port"]) for s in active if int(s.get("internal_port") or 0) > 0
            )
            internal_port = _find_free_internal_port(excluded_ports)

            token_id = f"eb_{secrets.token_hex(8)}"
            raw_token = generate_eval_bridge_token()
            token_hash = hash_eval_bridge_token(raw_token)
            expires_at = now + float(ttl_seconds)
            temp_user_id = ""
            if eff_mode == "orchestrator":
                temp_user_id = await _provision_temp_user(
                    token_id,
                    eff_actor,
                    dedup_engines,
                    users_root=self.users_root,
                    qdrant_url=self.qdrant_url,
                )

            path = ensure_telemetry_db(self.db_path)
            try:
                with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
                    conn.execute(
                        "INSERT INTO eval_bridge_tokens ("
                        "token_id, token_hash, actor_id, mode, temp_user_id, "
                        "allowed_engines_json, ssh_port, internal_port, max_requests, "
                        "request_count, created_at, expires_at, last_used_at"
                        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            token_id,
                            token_hash,
                            eff_actor,
                            eff_mode,
                            temp_user_id,
                            json.dumps(dedup_engines, ensure_ascii=False),
                            0,
                            internal_port,
                            max_requests,
                            0,
                            now,
                            expires_at,
                            0.0,
                        ),
                    )
                    conn.commit()
            except Exception:
                if temp_user_id:
                    await _teardown_temp_user(
                        temp_user_id,
                        users_root=self.users_root,
                        qdrant_url=self.qdrant_url,
                    )
                raise

            server: Any = None
            server_task: Optional[asyncio.Task] = None
            tunnel: Optional[EchoSSHTunnelServer] = None

            async def _on_expire() -> None:
                await self.revoke_session(token_id, reason="expired")

            try:
                import uvicorn  # type: ignore

                app = create_eval_bridge_app(self, token_id)
                config = uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=internal_port,
                    log_level="warning",
                    access_log=False,
                )
                server = uvicorn.Server(config)
                server.install_signal_handlers = lambda: None
                server_task = asyncio.create_task(server.serve())

                deadline = time.monotonic() + 5.0
                while not getattr(server, "started", False):
                    if server_task.done():
                        exc = server_task.exception()
                        raise RuntimeError(f"Eval bridge uvicorn exited prematurely: {exc}")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Eval bridge uvicorn startup timeout")
                    await asyncio.sleep(0.05)

                tunnel = EchoSSHTunnelServer(
                    ssh_range_start=ECHO_SSH_PORT_RANGE_START,
                    ssh_range_end=ECHO_SSH_PORT_RANGE_END,
                    callback_range_start=internal_port,
                    callback_range_end=internal_port,
                    tunnel_user="echo-eval",
                    timeout=ttl_seconds,
                    password_bytes=24,
                    allow_interactive_shell=False,
                    on_timeout=_on_expire,
                    fixed_callback_port=internal_port,
                )
                ssh_host, ssh_port, _, ssh_password = await tunnel.start(request=request)

                with contextlib.closing(open_db(path, create=False, require_version=False)) as conn:
                    conn.execute(
                        "UPDATE eval_bridge_tokens SET ssh_port = ? WHERE token_id = ?",
                        (int(ssh_port), token_id),
                    )
                    conn.commit()

                self._runtimes[token_id] = _BridgeRuntime(
                    token_id=token_id,
                    internal_port=internal_port,
                    ssh_port=int(ssh_port),
                    server=server,
                    server_task=server_task,
                    tunnel=tunnel,
                    mode=eff_mode,
                    temp_user_id=temp_user_id,
                )
            except Exception:
                if tunnel is not None:
                    try:
                        await tunnel.stop(drain_seconds=0.0)
                    except Exception:
                        pass
                if server is not None:
                    try:
                        server.should_exit = True
                    except Exception:
                        pass
                if server_task is not None and not server_task.done():
                    server_task.cancel()
                    try:
                        await server_task
                    except BaseException:
                        pass
                delete_bridge_token_row(token_id, db_path=self.db_path)
                if temp_user_id:
                    try:
                        await _teardown_temp_user(
                            temp_user_id,
                            users_root=self.users_root,
                            qdrant_url=self.qdrant_url,
                        )
                    except Exception:
                        pass
                raise

            return {
                "token_id": token_id,
                "api_key": raw_token,
                "ssh_host": ssh_host,
                "ssh_port": int(ssh_port),
                "ssh_user": "echo-eval",
                "ssh_password": ssh_password,
                "internal_port": int(internal_port),
                "local_base_url": f"http://127.0.0.1:{internal_port}/v1",
                "ssh_command": (
                    f"ssh -N -L {internal_port}:127.0.0.1:{internal_port} "
                    f"-p {ssh_port} echo-eval@{ssh_host}"
                ),
                "mode": eff_mode,
                "temp_user_id": temp_user_id,
                "allowed_engines": dedup_engines,
                "max_requests": max_requests,
                "created_at": now,
                "expires_at": expires_at,
            }

    async def revoke_session(self, token_id: str, *, reason: str = "revoked") -> bool:
        """Révoque une session Bridge de manière idempotente (DB d'abord, puis drain ASGI & SSH)."""
        db_temp_uid = _get_bridge_temp_user_id(token_id, db_path=self.db_path)
        deleted = delete_bridge_token_row(token_id, db_path=self.db_path)
        rt = self._runtimes.pop(token_id, None)
        had_runtime = rt is not None
        temp_user_id = (rt.temp_user_id if rt is not None else "") or db_temp_uid

        if rt is not None:
            try:
                rt.server.should_exit = True
                if not rt.server_task.done():
                    try:
                        await asyncio.wait_for(rt.server_task, timeout=5.0)
                    except asyncio.TimeoutError:
                        rt.server_task.cancel()
                        try:
                            await rt.server_task
                        except BaseException:
                            pass
            except Exception as exc:
                logger.warning("[EVAL BRIDGE] Erreur arrêt micro-listener %s (%s): %s", token_id, reason, exc)

            try:
                await rt.tunnel.stop(
                    status_msg=f"Eval bridge session {reason}",
                    drain_seconds=0.5,
                )
            except Exception as exc:
                logger.warning("[EVAL BRIDGE] Erreur arrêt tunnel SSH %s (%s): %s", token_id, reason, exc)

        if temp_user_id and temp_user_id.startswith(ECHO_EVAL_TEMP_USER_PREFIX):
            try:
                await _teardown_temp_user(
                    temp_user_id,
                    users_root=self.users_root,
                    qdrant_url=self.qdrant_url,
                )
            except Exception as exc:
                logger.warning(
                    "[EVAL BRIDGE] Erreur teardown utilisateur temporaire %s (%s): %s",
                    temp_user_id,
                    reason,
                    exc,
                )

        return deleted or had_runtime

    async def shutdown_all(self) -> None:
        """Révoque proprement toutes les sessions Bridge actives (shutdown OWUI)."""
        token_ids = list(self._runtimes.keys())
        if not token_ids:
            return
        await asyncio.gather(
            *(self.revoke_session(tid, reason="shutdown") for tid in token_ids),
            return_exceptions=True,
        )


_MANAGER_INSTANCE: Optional[EvalBridgeManager] = None


def get_eval_bridge_manager() -> EvalBridgeManager:
    global _MANAGER_INSTANCE
    if _MANAGER_INSTANCE is None:
        _MANAGER_INSTANCE = EvalBridgeManager()
    return _MANAGER_INSTANCE


def list_eval_bridge_sessions(db_path: Optional[str] = None) -> dict[str, Any]:
    if db_path is not None:
        return EvalBridgeManager(db_path=db_path).list_sessions()
    return get_eval_bridge_manager().list_sessions()


async def create_eval_bridge_session(**kwargs: Any) -> dict[str, Any]:
    return await get_eval_bridge_manager().create_session(**kwargs)


async def revoke_eval_bridge_session(token_id: str, *, reason: str = "revoked") -> bool:
    ok = await get_eval_bridge_manager().revoke_session(token_id, reason=reason)
    if not ok:
        raise EvalBridgeNotFoundError(f"Eval bridge session not found: {token_id}")
    return True


async def shutdown_eval_bridge_sessions() -> None:
    if _MANAGER_INSTANCE is not None:
        await _MANAGER_INSTANCE.shutdown_all()
