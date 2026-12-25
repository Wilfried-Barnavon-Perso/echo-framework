# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Vertex AI OAuth Flow
author: Wilfried BARNAVON
version: 6.66.0.1
description: Orchestration PKCE/SSH multi-instances pour Google Vertex AI et gestion du cycle de vie AEAD.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.66.0.1: Création initiale du moteur Gemini Vertex AI (OAuth2 PKCE/SSH).

import asyncio
import base64
import hashlib
import logging
import os
import secrets
import time
from types import SimpleNamespace
from typing import Any, Optional
from urllib.parse import urlencode

from echo_constants import (
    ECHO_CALLBACK_PORT_RANGE_END, ECHO_CALLBACK_PORT_RANGE_START,
    ECHO_SSH_PORT_RANGE_END, ECHO_SSH_PORT_RANGE_START,
    ECHO_SSH_TUNNEL_TIMEOUT, ECHO_SSH_TUNNEL_USER,
    GOOGLE_AUTH_URL, GOOGLE_OAUTH_TOKEN_URL, build_httpx_timeout,
)
from echo_http import _get_global_client
from echo_pkce_server import EchoPKCECallbackServer
from echo_ssh_tunnel import EchoSSHTunnelServer

from ..base import mask_secret
from ..engine_db import EngineDbStore
from .auth import (
    AUTH_MODE_VERTEX_OAUTH2, KV_LOCATION, KV_PROJECT_ID, KV_USER_EMAIL,
    _safe_uid, _t, clear_vertex_kv_tokens, fetch_google_user_email,
    load_vertex_credentials_record, save_vertex_kv_runtime, validate_vertex_fields,
)
from .constants import VERTEX_DEFAULT_LOCATION, VERTEX_OAUTH_SCOPES, normalize_vertex_location

log = logging.getLogger(__name__)

_CONFIG_FIELD_KEYS = ("client_id", "client_secret", "project_id", "location")
_DURABLE_KEYS = (*_CONFIG_FIELD_KEYS, "refresh_token", "user_email", "auth_mode")

# Registre mémoire des flows PKCE/SSH actifs indexé par (safe_uid, engine_id)
_ACTIVE_PKCE_FLOWS: dict[tuple[str, str], dict[str, Any]] = {}
_FLOWS_LOCK = asyncio.Lock()


def _pkce_generate() -> tuple[str, str]:
    """Génère un couple (code_verifier, code_challenge) conforme RFC 7636 S256."""
    verifier = base64.urlsafe_b64encode(os.urandom(64)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _build_vertex_auth_url(client_id: str, code_challenge: str, state: str, redirect_uri: str) -> str:
    params = {
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(VERTEX_OAUTH_SCOPES), "code_challenge": code_challenge,
        "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent", "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def _build_ssh_command(server_ip: str, ssh_port: int, cb_port: int) -> str:
    return (
        f"ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
        f"-L {cb_port}:localhost:{cb_port} {ECHO_SSH_TUNNEL_USER}@{server_ip} -p {ssh_port}"
    )


def _serialize_pkce_flow(entry: Optional[dict[str, Any]], engine_id: str) -> dict[str, Any]:
    if not entry:
        return {
            "active": False, "engine_id": engine_id, "ssh_command": "", "temp_password": "",
            "auth_url": "", "server_ip": "", "ssh_port": 0, "cb_port": 0,
            "expires_in_sec": 0, "ssh_tunnel_connected": False, "last_result": None,
        }
    is_active = bool(entry.get("active"))
    expires_in_sec, ssh_tunnel_connected = 0, False
    if is_active:
        elapsed = max(0.0, time.time() - float(entry.get("started_at") or 0.0))
        ttl = int(entry.get("ttl_sec") or ECHO_SSH_TUNNEL_TIMEOUT)
        expires_in_sec = max(0, int(ttl - elapsed))
        ssh_srv = entry.get("ssh_server")
        if ssh_srv is not None:
            ssh_tunnel_connected = bool(
                getattr(ssh_srv, "_active_connections", None) or getattr(ssh_srv, "_active_sessions", None)
            )
    return {
        "active": is_active, "engine_id": engine_id,
        "ssh_command": entry.get("ssh_command", "") if is_active else "",
        "temp_password": entry.get("temp_password", "") if is_active else "",
        "auth_url": entry.get("auth_url", "") if is_active else "",
        "server_ip": entry.get("server_ip", "") if is_active else "",
        "ssh_port": int(entry.get("ssh_port") or 0) if is_active else 0,
        "cb_port": int(entry.get("cb_port") or 0) if is_active else 0,
        "expires_in_sec": expires_in_sec, "ssh_tunnel_connected": ssh_tunnel_connected,
        "last_result": entry.get("last_result"),
    }


async def _stop_existing_flow(safe_uid: str, engine_id: str, stop_message: str) -> Optional[dict[str, Any]]:
    entry = _ACTIVE_PKCE_FLOWS.get((safe_uid, engine_id))
    if not entry:
        return None
    ssh_srv = entry.get("ssh_server")
    if ssh_srv is not None and getattr(ssh_srv, "is_active", False):
        try:
            await ssh_srv.stop(message=stop_message)
        except Exception as exc:
            log.debug(f"[ECHO-VERTEX-OAUTH] Arrêt SSH ({safe_uid}, {engine_id}): {exc}")
    task: Optional[asyncio.Task] = entry.get("task")
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    entry["active"] = False
    return entry


def build_vertex_auth_status(
    user_id: str, engine_id: str, db: EngineDbStore, *, users_root: Optional[str] = None,
) -> dict[str, Any]:
    """Construit l'état public d'authentification Vertex AI sans exposer les secrets."""
    root = users_root or getattr(db, "_users_root", None)
    safe_uid = _safe_uid(user_id)
    creds, enabled = load_vertex_credentials_record(user_id, engine_id, users_root=root)
    kv = db.get_kv_many(user_id, (KV_USER_EMAIL, KV_LOCATION))

    cid = str(creds.get("client_id") or "").strip()
    csec = str(creds.get("client_secret") or "").strip()
    pid = str(creds.get("project_id") or "").strip()
    loc = normalize_vertex_location(creds.get("location") or kv.get(KV_LOCATION))
    refresh_token = str(creds.get("refresh_token") or "").strip()
    user_email = str(creds.get("user_email") or kv.get(KV_USER_EMAIL) or "").strip()
    oauth_connected = enabled and bool(cid and csec and pid and refresh_token)

    return {
        "engine_id": engine_id, "configured": oauth_connected, "oauth_connected": oauth_connected,
        "auth_required": True, "auth_mode": "pkce_ssh",
        "user_email": user_email, "user_tier": loc, "project_id": pid,
        "pkce_flow": _serialize_pkce_flow(_ACTIVE_PKCE_FLOWS.get((safe_uid, engine_id)), engine_id),
        "fields": {
            "client_id": {"configured": bool(cid), "masked": cid},
            "client_secret": {"configured": bool(csec), "masked": mask_secret(csec) if csec else ""},
            "project_id": {"configured": bool(pid), "masked": pid},
            "location": {"configured": bool(loc), "masked": loc},
        },
    }


async def save_vertex_credentials(
    user_id: str, engine_id: str, db: EngineDbStore, credentials: dict[str, Any],
    *, validate: bool = True, enabled: bool = True,
    users_root: Optional[str] = None, lang: Optional[str] = None,
) -> dict[str, Any]:
    """Fusionne, valide et persiste les champs Vertex AI dans AEAD (invalide le token si OAuth client change)."""
    from echo_state_manager import EchoStateManager

    root = users_root or getattr(db, "_users_root", None)
    safe_uid = _safe_uid(user_id)
    creds = credentials if isinstance(credentials, dict) else {}
    if validate:
        # Validation partielle pour autoriser la sauvegarde progressive via SecretFieldsAuth
        ok, err_msg = validate_vertex_fields(creds, partial=True)
        if not ok:
            raise ValueError(err_msg)

    existing, _ = load_vertex_credentials_record(user_id, engine_id, users_root=root)
    merged: dict[str, Any] = {
        k: existing[k] for k in _DURABLE_KEYS if existing.get(k) is not None and str(existing[k]).strip() != ""
    }
    old_cid = str(existing.get("client_id") or "").strip()
    old_csec = str(existing.get("client_secret") or "").strip()

    for key in _CONFIG_FIELD_KEYS:
        if key not in creds or creds[key] is None:
            continue
        val = str(creds[key]).strip()
        if val:
            merged[key] = normalize_vertex_location(val) if key == "location" else val

    merged["location"] = normalize_vertex_location(merged.get("location") or VERTEX_DEFAULT_LOCATION)
    new_cid = str(merged.get("client_id") or "").strip()
    new_csec = str(merged.get("client_secret") or "").strip()
    oauth_client_changed = (
        ("client_id" in creds and str(creds.get("client_id") or "").strip() != "" and new_cid != old_cid)
        or ("client_secret" in creds and str(creds.get("client_secret") or "").strip() != "" and new_csec != old_csec)
    )
    if oauth_client_changed:
        merged.pop("refresh_token", None)
        merged.pop("user_email", None)
        clear_vertex_kv_tokens(db, user_id)
        async with _FLOWS_LOCK:
            await _stop_existing_flow(safe_uid, engine_id, _t("echo.be.llm_auth.replaced_by_new_attempt", lang, fallback="OAuth client updated"))

    merged.pop("access_token", None)
    merged.pop("token", None)
    merged["auth_mode"] = AUTH_MODE_VERTEX_OAUTH2
    save_vertex_kv_runtime(db, user_id, project_id=merged.get("project_id"), location=merged.get("location"))
    EchoStateManager(user_id=user_id, db_root_dir=root).save_engine_credentials(engine_id, "pkce_ssh", merged, enabled=enabled)
    return build_vertex_auth_status(user_id, engine_id, db, users_root=root)


async def delete_vertex_credentials(
    user_id: str, engine_id: str, db: EngineDbStore,
    *, field_key: Optional[str] = None, users_root: Optional[str] = None, lang: Optional[str] = None,
) -> dict[str, Any]:
    """Supprime un champ de configuration Vertex AI ou déconnecte la session OAuth2."""
    from echo_state_manager import EchoStateManager

    root = users_root or getattr(db, "_users_root", None)
    safe_uid = _safe_uid(user_id)
    sm = EchoStateManager(user_id=user_id, db_root_dir=root)
    existing, _ = load_vertex_credentials_record(user_id, engine_id, users_root=root)
    remaining = dict(existing)

    if field_key:
        fk = str(field_key).strip()
        remaining.pop(fk, None)
        if fk in ("client_id", "client_secret"):
            remaining.pop("refresh_token", None)
            remaining.pop("user_email", None)
            clear_vertex_kv_tokens(db, user_id)
            async with _FLOWS_LOCK:
                await _stop_existing_flow(safe_uid, engine_id, _t("echo.be.llm_auth.auth_reset", lang, fallback="Auth reset"))
        elif fk == "project_id":
            db.delete_kv(user_id, KV_PROJECT_ID)
        elif fk == "location":
            db.delete_kv(user_id, KV_LOCATION)
    else:
        async with _FLOWS_LOCK:
            await _stop_existing_flow(safe_uid, engine_id, _t("echo.be.llm_auth.auth_reset", lang, fallback="Auth reset"))
        clear_vertex_kv_tokens(db, user_id)
        remaining.pop("refresh_token", None)
        remaining.pop("user_email", None)

    has_durable = any(bool(str(remaining.get(k) or "").strip()) for k in (*_CONFIG_FIELD_KEYS, "refresh_token"))
    if not has_durable:
        sm.delete_engine_credentials(engine_id, purge_user_engine_db=False)
    else:
        remaining.pop("access_token", None)
        remaining.pop("token", None)
        sm.save_engine_credentials(engine_id, "pkce_ssh", remaining, enabled=True)
    return build_vertex_auth_status(user_id, engine_id, db, users_root=root)


async def _exchange_and_persist_pkce(
    user_id: str, engine_id: str, db: EngineDbStore,
    auth_code: str, code_verifier: str, redirect_uri: str,
    client_id: str, client_secret: str,
    *, users_root: Optional[str] = None, lang: Optional[str] = None,
) -> tuple[bool, str]:
    client = await _get_global_client()
    try:
        resp = await client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": client_id, "client_secret": client_secret, "code": auth_code,
                "code_verifier": code_verifier, "redirect_uri": redirect_uri, "grant_type": "authorization_code",
            },
            timeout=build_httpx_timeout(20.0),
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return False, _t("echo.lib.auth.pkce_exchange_error", lang, fallback=f"Token exchange error: {exc}", error=exc)

    access_token = str(data.get("access_token") or "").strip()
    new_refresh_token = str(data.get("refresh_token") or "").strip()
    if not access_token:
        return False, _t("echo.lib.auth.pkce_missing_tokens", lang, fallback="Missing access token", data=data)

    email = await fetch_google_user_email(access_token, client=client)

    # Relecture fraîche de l'AEAD pour fusionner sans écraser les 4 champs de config
    from echo_state_manager import EchoStateManager

    fresh, _ = load_vertex_credentials_record(user_id, engine_id, users_root=users_root)
    if (
        str(fresh.get("client_id") or "").strip() != client_id
        or str(fresh.get("client_secret") or "").strip() != client_secret
    ):
        return False, _t(
            "echo.be.llm_auth.oauth_cancelled", lang,
            fallback="OAuth client configuration changed during authentication.",
        )

    refresh_token = new_refresh_token or str(fresh.get("refresh_token") or "").strip()
    if not refresh_token:
        return False, _t("echo.lib.auth.pkce_missing_tokens", lang, fallback="Missing refresh token", data=data)

    project_id = str(fresh.get("project_id") or "").strip()
    location = normalize_vertex_location(fresh.get("location"))
    merged = {
        **fresh,
        "refresh_token": refresh_token,
        "user_email": email or str(fresh.get("user_email") or "").strip(),
        "location": location,
        "auth_mode": AUTH_MODE_VERTEX_OAUTH2,
    }
    merged.pop("access_token", None)
    merged.pop("token", None)

    # Sync engine_kv runtime avant commit AEAD identity.db
    await asyncio.to_thread(
        save_vertex_kv_runtime, db, user_id, access_token=access_token, last_refresh=time.time(),
        user_email=merged["user_email"], project_id=project_id, location=location,
    )
    await asyncio.to_thread(
        EchoStateManager(user_id=user_id, db_root_dir=users_root).save_engine_credentials, engine_id, "pkce_ssh", merged, True,
    )

    unknown_lbl = _t("echo.lib.auth.unknown_account", lang, fallback="unknown")
    msg = _t("echo.lib.auth.pkce_success", lang, fallback=f"Connected: {email or unknown_lbl}", email=email or unknown_lbl)
    if project_id:
        msg += _t("echo.lib.auth.project_suffix", lang, fallback=f" [{project_id}]", project=project_id)
    return True, msg


async def _run_pkce_await_task(
    safe_uid: str, user_id: str, engine_id: str, db: EngineDbStore, entry: dict[str, Any],
    *, users_root: Optional[str] = None, lang: Optional[str] = None,
) -> None:
    success = False
    message = _t("echo.be.llm_auth.oauth_failed", lang, fallback="Échec de l'authentification OAuth2.")
    final_ssh_msg = _t("echo.lib.auth.ssh_oauth_ok", lang, fallback="OAuth2 completed")
    ssh_server: Optional[EchoSSHTunnelServer] = entry.get("ssh_server")
    cb_server = EchoPKCECallbackServer()
    flow_key = (safe_uid, engine_id)
    try:
        code_verifier = str(entry.get("code_verifier") or "")
        expected_state = str(entry.get("state") or "")
        redirect_uri = str(entry.get("redirect_uri") or "")
        cb_port = int(entry.get("cb_port") or 0)
        client_id, client_secret = str(entry.get("client_id") or ""), str(entry.get("client_secret") or "")
        if not (code_verifier and expected_state and cb_port and client_id and client_secret):
            message = _t("echo.lib.auth.pkce_session_expired", lang, fallback="PKCE session expired")
            final_ssh_msg = _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=message, error=message)
            return

        code_queue = await cb_server.start(callback_port=cb_port, expected_state=expected_state)
        auth_code, error_msg = None, None
        try:
            result = await asyncio.wait_for(code_queue.get(), timeout=ECHO_SSH_TUNNEL_TIMEOUT)
            if result.startswith("ERROR:"):
                error_msg = result[6:]
                final_ssh_msg = _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=f"OAuth2 error: {error_msg}", error=error_msg)
            else:
                auth_code = result
        except asyncio.TimeoutError:
            error_msg = _t("echo.lib.auth.pkce_timeout", lang, fallback="PKCE timeout", timeout=ECHO_SSH_TUNNEL_TIMEOUT)
            final_ssh_msg = _t("echo.lib.auth.ssh_oauth_timeout", lang, fallback="OAuth2 timeout")
        finally:
            await cb_server.stop()

        if error_msg or not auth_code:
            missing_lbl = _t("echo.lib.auth.missing_code", lang, fallback="missing code")
            message = _t("echo.lib.auth.auth_error_retry", lang, fallback=f"Auth error: {error_msg or missing_lbl}", error=error_msg or missing_lbl)
            return

        success, message = await _exchange_and_persist_pkce(
            user_id, engine_id, db, auth_code, code_verifier, redirect_uri,
            client_id, client_secret, users_root=users_root, lang=lang,
        )
        final_ssh_msg = (
            _t("echo.lib.auth.ssh_oauth_ok", lang, fallback="OAuth2 completed")
            if success else _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=message, error=message)
        )
    except asyncio.CancelledError:
        success = False
        message = _t("echo.be.llm_auth.oauth_cancelled", lang, fallback="Authentification OAuth2 annulée.")
        final_ssh_msg = message
        raise
    except Exception as exc:
        log.error(f"[ECHO-VERTEX-OAUTH] Erreur tâche PKCE ({safe_uid}, {engine_id}): {exc}", exc_info=True)
        success = False
        message = _t("echo.be.llm_auth.oauth_error", lang, fallback=f"Erreur OAuth2 : {exc}", error=str(exc))
        final_ssh_msg = _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=message, error=message)
    finally:
        await cb_server.stop()
        if ssh_server is not None and getattr(ssh_server, "is_active", False):
            try:
                await ssh_server.stop(message=final_ssh_msg, lang=lang)
            except Exception as exc:
                log.debug(f"[ECHO-VERTEX-OAUTH] Arrêt SSH ({safe_uid}, {engine_id}): {exc}")
        for secret_key in ("code_verifier", "state", "client_secret"):
            entry.pop(secret_key, None)
        async with _FLOWS_LOCK:
            if _ACTIVE_PKCE_FLOWS.get(flow_key) is entry:
                entry["active"] = False
                entry["last_result"] = {"success": bool(success), "message": str(message), "finished_at": time.time()}


async def start_vertex_oauth_flow(
    user_id: str, engine_id: str, db: EngineDbStore,
    *, public_host: str = "", users_root: Optional[str] = None,
    lang: Optional[str] = None, request: Any = None,
) -> dict[str, Any]:
    """Démarre le tunnel SSH éphémère et la boucle d'attente PKCE pour une instance Vertex AI."""
    root = users_root or getattr(db, "_users_root", None)
    creds, _ = load_vertex_credentials_record(user_id, engine_id, users_root=root)
    client_id = str(creds.get("client_id") or "").strip()
    client_secret = str(creds.get("client_secret") or "").strip()
    project_id = str(creds.get("project_id") or "").strip()
    if not (client_id and client_secret and project_id):
        raise ValueError(_t(
            "echo.engines.gemini_vertex.missing_required_fields", lang,
            fallback="Les champs client_id, client_secret et project_id doivent être renseignés avant la connexion OAuth2.",
        ))
    ok, err_msg = validate_vertex_fields(creds, partial=False)
    if not ok:
        raise ValueError(err_msg)

    safe_uid = _safe_uid(user_id)
    flow_key = (safe_uid, engine_id)
    req_obj = request if request is not None else (SimpleNamespace(headers={"host": public_host}) if public_host else None)
    async with _FLOWS_LOCK:
        await _stop_existing_flow(safe_uid, engine_id, _t("echo.be.llm_auth.replaced_by_new_attempt", lang, fallback="Replaced by new attempt"))
        ssh_server = EchoSSHTunnelServer(
            ssh_range_start=ECHO_SSH_PORT_RANGE_START, ssh_range_end=ECHO_SSH_PORT_RANGE_END,
            callback_range_start=ECHO_CALLBACK_PORT_RANGE_START, callback_range_end=ECHO_CALLBACK_PORT_RANGE_END,
            tunnel_user=ECHO_SSH_TUNNEL_USER, timeout=ECHO_SSH_TUNNEL_TIMEOUT,
        )
        server_ip, ssh_port, cb_port, temp_pwd = await ssh_server.start(request=req_obj, lang=lang)
        redirect_uri = f"http://localhost:{cb_port}/callback"
        code_verifier, code_challenge = _pkce_generate()
        state = secrets.token_urlsafe(16)
        entry: dict[str, Any] = {
            "engine_id": engine_id, "client_id": client_id, "client_secret": client_secret,
            "ssh_server": ssh_server, "code_verifier": code_verifier, "state": state,
            "redirect_uri": redirect_uri, "task": None,
            "auth_url": _build_vertex_auth_url(client_id, code_challenge, state, redirect_uri),
            "ssh_command": _build_ssh_command(server_ip, ssh_port, cb_port),
            "server_ip": server_ip, "ssh_port": ssh_port, "cb_port": cb_port, "temp_password": temp_pwd,
            "started_at": time.time(), "ttl_sec": ECHO_SSH_TUNNEL_TIMEOUT, "active": True, "last_result": None,
        }
        entry["task"] = asyncio.create_task(_run_pkce_await_task(safe_uid, user_id, engine_id, db, entry, users_root=root, lang=lang))
        _ACTIVE_PKCE_FLOWS[flow_key] = entry
        return {"status": "started", "pkce_flow": _serialize_pkce_flow(entry, engine_id)}


async def cancel_vertex_oauth_flow(user_id: str, engine_id: str, *, lang: Optional[str] = None) -> dict[str, Any]:
    """Annule tout flux PKCE Vertex AI actif pour (user_id, engine_id)."""
    safe_uid = _safe_uid(user_id)
    async with _FLOWS_LOCK:
        entry = await _stop_existing_flow(safe_uid, engine_id, _t("echo.be.llm_auth.cancelled_by_user", lang, fallback="Cancelled by user"))
        if entry is not None:
            entry["last_result"] = {
                "success": False,
                "message": _t("echo.be.llm_auth.oauth_cancelled_by_user", lang, fallback="OAuth2 cancelled by user"),
                "finished_at": time.time(),
            }
    return {"status": "cancelled", "engine_id": engine_id}


__all__ = [
    "_ACTIVE_PKCE_FLOWS", "_FLOWS_LOCK", "_serialize_pkce_flow", "_stop_existing_flow",
    "build_vertex_auth_status", "cancel_vertex_oauth_flow",
    "delete_vertex_credentials", "save_vertex_credentials", "start_vertex_oauth_flow",
]
