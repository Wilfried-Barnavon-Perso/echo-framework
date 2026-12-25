# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Code Assist OAuth Flow
author: Wilfried BARNAVON
version: 6.67.1.1
description: Orchestration PKCE/SSH Code Assist autonome (état en mémoire) et persistance AEAD unifiée.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.67.1.1: Propagation diag_out (reason_message, action_url https://, action_label) vers entry['last_result'].
# 6.52.11.2: Retrait intégral d'echo_auth/AuthService, flux PKCE/SSH en mémoire, échange/provisioning/quota directs.
# 6.52.11.1: Migration du flux PKCE/SSH depuis llm_auth.py et unification SSOT engine_credentials.

import asyncio
import base64
import hashlib
import logging
import os
import secrets
import time
from types import SimpleNamespace
from typing import Any, Optional, Tuple
from urllib.parse import urlencode

from echo_constants import (
    ANTIGRAVITY_DESKTOP_CLIENT_ID,
    ANTIGRAVITY_DESKTOP_CLIENT_SECRET,
    ECHO_CALLBACK_PORT_RANGE_END,
    ECHO_CALLBACK_PORT_RANGE_START,
    ECHO_OAUTH_SCOPES,
    ECHO_SSH_PORT_RANGE_END,
    ECHO_SSH_PORT_RANGE_START,
    ECHO_SSH_TUNNEL_TIMEOUT,
    ECHO_SSH_TUNNEL_USER,
    GOOGLE_AUTH_URL,
    GOOGLE_OAUTH_TOKEN_URL,
    build_httpx_timeout,
)
from echo_http import _get_global_client
from echo_paths import sanitize_echo_id
from echo_pkce_server import EchoPKCECallbackServer
from echo_ssh_tunnel import EchoSSHTunnelServer

from ..engine_db import EngineDbStore
from .auth import (
    KV_ACCESS_TOKEN,
    KV_LAST_REFRESH,
    fetch_google_user_info,
    load_oauth_credentials,
    provision_google_account,
    save_oauth_tokens,
    save_project_metadata,
)

log = logging.getLogger(__name__)

# Registre mémoire des flows PKCE/SSH actifs indexé par safe_uid
_ACTIVE_PKCE_FLOWS: dict[str, dict[str, Any]] = {}
_FLOWS_LOCK = asyncio.Lock()

_KV_G1_CREDITS = "g1_credits"


def _t(key: str, lang: Optional[str] = None, fallback: str = "", **kwargs: Any) -> str:
    try:
        from echo_i18n import t

        val = t(key, lang, **kwargs)
        return val if val and val != key else (fallback or key)
    except Exception:
        return fallback or key


def _safe_uid(user_id: str) -> str:
    try:
        return sanitize_echo_id(user_id)
    except Exception:
        return str(user_id or "")


def _pkce_generate() -> Tuple[str, str]:
    """Génère un couple (code_verifier, code_challenge) conforme RFC 7636 S256."""
    verifier = base64.urlsafe_b64encode(os.urandom(64)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _build_google_auth_url(code_challenge: str, state: str, redirect_uri: str) -> str:
    """Construit l'URL d'autorisation Google OAuth2 avec PKCE (RFC 7636 + RFC 8252)."""
    params = {
        "client_id": ANTIGRAVITY_DESKTOP_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(ECHO_OAUTH_SCOPES),
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def _build_ssh_command(server_ip: str, ssh_port: int, cb_port: int) -> str:
    return (
        f"ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
        f"-L {cb_port}:localhost:{cb_port} {ECHO_SSH_TUNNEL_USER}@{server_ip} -p {ssh_port}"
    )


def _serialize_pkce_flow(entry: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not entry:
        return {
            "active": False, "engine_id": "gemini-codeassist", "ssh_command": "", "temp_password": "",
            "auth_url": "", "server_ip": "", "ssh_port": 0, "cb_port": 0,
            "expires_in_sec": 0, "ssh_tunnel_connected": False, "last_result": None,
        }
    is_active = bool(entry.get("active"))
    expires_in_sec = 0
    ssh_tunnel_connected = False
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
        "active": is_active,
        "engine_id": entry.get("engine_id") or "gemini-codeassist",
        "ssh_command": entry.get("ssh_command", "") if is_active else "",
        "temp_password": entry.get("temp_password", "") if is_active else "",
        "auth_url": entry.get("auth_url", "") if is_active else "",
        "server_ip": entry.get("server_ip", "") if is_active else "",
        "ssh_port": int(entry.get("ssh_port") or 0) if is_active else 0,
        "cb_port": int(entry.get("cb_port") or 0) if is_active else 0,
        "expires_in_sec": expires_in_sec,
        "ssh_tunnel_connected": ssh_tunnel_connected,
        "last_result": entry.get("last_result"),
    }


async def _stop_existing_flow(safe_uid: str, stop_message: str, engine_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    entry = _ACTIVE_PKCE_FLOWS.get(safe_uid)
    if not entry or (engine_id and entry.get("engine_id", "gemini-codeassist") != engine_id):
        return None
    ssh_srv = entry.get("ssh_server")
    if ssh_srv is not None and getattr(ssh_srv, "is_active", False):
        try:
            await ssh_srv.stop(message=stop_message)
        except Exception as exc:
            log.debug(f"[ECHO-CA-OAUTH] Arrêt SSH ({safe_uid}): {exc}")
    task: Optional[asyncio.Task] = entry.get("task")
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    entry["active"] = False
    return entry


def build_codeassist_auth_status(
    db: EngineDbStore,
    user_id: str,
    users_root: Optional[str] = None,
) -> dict[str, Any]:
    """Construit l'état public d'authentification Code Assist depuis AEAD + engine_kv."""
    safe_uid = _safe_uid(user_id)
    rec_creds: dict[str, Any] = {}
    rec_enabled = True
    try:
        from echo_state_manager import EchoStateManager

        rec = EchoStateManager(user_id=user_id, db_root_dir=users_root).get_engine_credentials("gemini-codeassist")
        if rec:
            rec_enabled = bool(rec.get("enabled", True))
            if rec_enabled and isinstance(rec.get("credentials"), dict):
                rec_creds = rec["credentials"]
    except Exception:
        pass

    kv_creds = load_oauth_credentials(db, user_id)
    connected = bool(
        (rec_enabled and rec_creds.get("refresh_token"))
        or kv_creds.get("refresh_token")
        or kv_creds.get("token")
    )
    entry = _ACTIVE_PKCE_FLOWS.get(safe_uid)
    pkce_flow = _serialize_pkce_flow(entry if (entry and entry.get("engine_id", "gemini-codeassist") == "gemini-codeassist") else None)
    return {
        "configured": connected,
        "oauth_connected": connected,
        "auth_required": True,
        "auth_mode": "pkce_ssh",
        "user_email": str(rec_creds.get("user_email") or kv_creds.get("user_email") or ""),
        "user_tier": str(rec_creds.get("user_tier") or kv_creds.get("user_tier") or ""),
        "project_id": str(rec_creds.get("project_id") or kv_creds.get("project_id") or ""),
        "pkce_flow": pkce_flow,
        "fields": {},
    }


def save_codeassist_credentials_sync(
    db: EngineDbStore,
    user_id: str,
    credentials: dict[str, Any],
    *,
    enabled: bool = True,
    users_root: Optional[str] = None,
) -> dict[str, Any]:
    """Persiste les secrets durables en AEAD et l'état runtime non-secret/access_token dans engine_kv."""
    from echo_state_manager import EchoStateManager

    creds = credentials if isinstance(credentials, dict) else {}
    sm = EchoStateManager(user_id=user_id, db_root_dir=users_root)
    existing_rec = sm.get_engine_credentials("gemini-codeassist")
    durable_payload = dict(existing_rec["credentials"]) if (existing_rec and isinstance(existing_rec.get("credentials"), dict)) else {}

    for key in ("refresh_token", "project_id", "user_email", "user_tier", "auth_mode"):
        val = creds.get(key)
        if val is not None and str(val).strip() != "":
            durable_payload[key] = str(val).strip()
    durable_payload.pop("access_token", None)
    durable_payload.pop("token", None)

    access_token = str(creds.get("access_token") or creds.get("token") or "").strip()
    if access_token:
        save_oauth_tokens(db, user_id, access_token, last_refresh=creds.get("last_refresh"))

    project_id = str(creds.get("project_id") or "").strip()
    user_email = str(creds.get("user_email") or "").strip() or None
    user_tier = str(creds.get("user_tier") or "").strip() or None
    auth_mode = str(creds.get("auth_mode") or "").strip() or None
    if project_id:
        save_project_metadata(db, user_id, project_id, user_email=user_email, user_tier=user_tier, auth_mode=auth_mode)
    else:
        meta_kv = {k: v for k, v in (("user_email", user_email), ("user_tier", user_tier), ("auth_mode", auth_mode)) if v is not None}
        if meta_kv:
            db.set_kv_many(user_id, meta_kv)

    g1_credits = creds.get("g1_credits")
    if g1_credits is not None and str(g1_credits).strip() != "":
        db.set_kv(user_id, _KV_G1_CREDITS, str(g1_credits).strip())

    # Sync engine_kv (access_token/métadonnées, sans refresh_token) avant commit AEAD identity.db
    sm.save_engine_credentials("gemini-codeassist", "pkce_ssh", durable_payload, enabled=enabled)
    return build_codeassist_auth_status(db, user_id, users_root=users_root)


async def _exchange_and_persist_pkce(
    db: EngineDbStore,
    user_id: str,
    auth_code: str,
    code_verifier: str,
    redirect_uri: str,
    *,
    users_root: Optional[str] = None,
    lang: Optional[str] = None,
    result_meta: Optional[dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """Échange le code OAuth2, provisionne le compte Code Assist, persiste en AEAD+KV et rafraîchit le quota."""
    client = await _get_global_client()
    try:
        resp = await client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": ANTIGRAVITY_DESKTOP_CLIENT_ID,
                "client_secret": ANTIGRAVITY_DESKTOP_CLIENT_SECRET,
                "code": auth_code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=build_httpx_timeout(20.0),
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return False, _t("echo.lib.auth.pkce_exchange_error", lang, fallback=f"Token exchange error: {exc}", error=exc)

    access_token = str(data.get("access_token") or "").strip()
    refresh_token = str(data.get("refresh_token") or "").strip()
    if not access_token:
        return False, _t("echo.lib.auth.pkce_missing_tokens", lang, fallback="Missing access token", data=data)

    email = await fetch_google_user_info(access_token, client=client)
    diag_out: dict[str, Any] = {}
    project_id, tier_id, g1_credits = await provision_google_account(
        db, access_token, user_id=user_id, client=client, diag_out=diag_out
    )
    if not project_id:
        base_msg = _t("echo.lib.auth.pkce_no_project_id", lang, fallback="No Code Assist project ID returned")
        if reason := str(diag_out.get("reason_message") or "").strip():
            base_msg = f"{base_msg} ({reason})"
        if result_meta is not None:
            act_url = str(diag_out.get("action_url") or "").strip()
            if act_url.startswith("https://"):
                result_meta["action_url"] = act_url
                if act_lbl := str(diag_out.get("action_label") or "").strip():
                    result_meta["action_label"] = act_lbl
        return False, base_msg

    payload: dict[str, Any] = {
        "refresh_token": refresh_token,
        "access_token": access_token,
        "project_id": project_id,
        "user_email": email or "",
        "user_tier": tier_id or "",
        "auth_mode": "pkce_ssh",
        "last_refresh": time.time(),
    }
    if g1_credits is not None:
        payload["g1_credits"] = int(g1_credits) if float(g1_credits).is_integer() else g1_credits
    await asyncio.to_thread(save_codeassist_credentials_sync, db, user_id, payload, enabled=True, users_root=users_root)

    try:
        from .quota import fetch_quota_snapshot

        await fetch_quota_snapshot(db, user_id, force_refresh=True)
    except Exception as exc:
        log.debug(f"[ECHO-CA-OAUTH] Quota initial ignoré ({user_id}): {exc}")

    unknown_lbl = _t("echo.lib.auth.unknown_account", lang, fallback="unknown")
    msg = _t("echo.lib.auth.pkce_success", lang, fallback=f"Connected: {email or unknown_lbl}", email=email or unknown_lbl)
    if tier_id:
        msg += _t("echo.lib.auth.tier_suffix", lang, fallback=f" ({tier_id})", tier=tier_id)
    msg += _t("echo.lib.auth.project_suffix", lang, fallback=f" [{project_id}]", project=project_id)
    return True, msg


async def _run_pkce_await_task(
    safe_uid: str,
    user_id: str,
    db: EngineDbStore,
    entry: dict[str, Any],
    *,
    users_root: Optional[str] = None,
    lang: Optional[str] = None,
) -> None:
    success = False
    result_meta: dict[str, Any] = {}
    message = _t("echo.be.llm_auth.oauth_failed", lang, fallback="Échec de l'authentification OAuth2.")
    final_ssh_msg = _t("echo.lib.auth.ssh_oauth_ok", lang, fallback="OAuth2 completed")
    ssh_server: Optional[EchoSSHTunnelServer] = entry.get("ssh_server")
    cb_server = EchoPKCECallbackServer()
    try:
        code_verifier = str(entry.get("code_verifier") or "")
        expected_state = str(entry.get("state") or "")
        redirect_uri = str(entry.get("redirect_uri") or "")
        cb_port = int(entry.get("cb_port") or 0)
        if not code_verifier or not expected_state or not cb_port:
            message = _t("echo.lib.auth.pkce_session_expired", lang, fallback="PKCE session expired")
            final_ssh_msg = _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=message, error=message)
            return

        code_queue = await cb_server.start(callback_port=cb_port, expected_state=expected_state)
        auth_code: Optional[str] = None
        error_msg: Optional[str] = None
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
            db, user_id, auth_code, code_verifier, redirect_uri, users_root=users_root, lang=lang, result_meta=result_meta
        )
        final_ssh_msg = (
            _t("echo.lib.auth.ssh_oauth_ok", lang, fallback="OAuth2 completed")
            if success
            else _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=message, error=message)
        )
    except asyncio.CancelledError:
        success = False
        message = _t("echo.be.llm_auth.oauth_cancelled", lang, fallback="Authentification OAuth2 annulée.")
        final_ssh_msg = message
        raise
    except Exception as exc:
        log.error(f"[ECHO-CA-OAUTH] Erreur tâche PKCE ({safe_uid}): {exc}", exc_info=True)
        success = False
        message = _t("echo.be.llm_auth.oauth_error", lang, fallback=f"Erreur OAuth2 : {exc}", error=str(exc))
        final_ssh_msg = _t("echo.lib.auth.ssh_oauth_nok", lang, fallback=message, error=message)
    finally:
        await cb_server.stop()
        if ssh_server is not None and getattr(ssh_server, "is_active", False):
            try:
                await ssh_server.stop(message=final_ssh_msg, lang=lang)
            except Exception as exc:
                log.debug(f"[ECHO-CA-OAUTH] Arrêt SSH ({safe_uid}): {exc}")
        entry.pop("code_verifier", None)
        entry.pop("state", None)
        async with _FLOWS_LOCK:
            if _ACTIVE_PKCE_FLOWS.get(safe_uid) is entry:
                entry["active"] = False
                last_res: dict[str, Any] = {"success": bool(success), "message": str(message), "finished_at": time.time()}
                if act_url := str(result_meta.get("action_url") or "").strip():
                    last_res["action_url"] = act_url
                    if act_lbl := str(result_meta.get("action_label") or "").strip():
                        last_res["action_label"] = act_lbl
                entry["last_result"] = last_res


async def start_codeassist_oauth_flow(
    db: EngineDbStore,
    user_id: str,
    *,
    public_host: str = "",
    users_root: Optional[str] = None,
    lang: Optional[str] = None,
    request: Any = None,
) -> dict[str, Any]:
    """Démarre le tunnel SSH éphémère et la boucle d'attente PKCE Code Assist."""
    safe_uid = _safe_uid(user_id)
    req_obj = request if request is not None else (SimpleNamespace(headers={"host": public_host}) if public_host else None)
    async with _FLOWS_LOCK:
        await _stop_existing_flow(safe_uid, _t("echo.be.llm_auth.replaced_by_new_attempt", lang, fallback="Replaced by new attempt"))
        ssh_server = EchoSSHTunnelServer(
            ssh_range_start=ECHO_SSH_PORT_RANGE_START,
            ssh_range_end=ECHO_SSH_PORT_RANGE_END,
            callback_range_start=ECHO_CALLBACK_PORT_RANGE_START,
            callback_range_end=ECHO_CALLBACK_PORT_RANGE_END,
            tunnel_user=ECHO_SSH_TUNNEL_USER,
            timeout=ECHO_SSH_TUNNEL_TIMEOUT,
        )
        server_ip, ssh_port, cb_port, temp_pwd = await ssh_server.start(request=req_obj, lang=lang)
        redirect_uri = f"http://localhost:{cb_port}/callback"
        code_verifier, code_challenge = _pkce_generate()
        state = secrets.token_urlsafe(16)
        auth_url = _build_google_auth_url(code_challenge, state, redirect_uri)
        entry: dict[str, Any] = {
            "engine_id": "gemini-codeassist",
            "ssh_server": ssh_server,
            "code_verifier": code_verifier,
            "state": state,
            "redirect_uri": redirect_uri,
            "task": None,
            "auth_url": auth_url,
            "ssh_command": _build_ssh_command(server_ip, ssh_port, cb_port),
            "server_ip": server_ip,
            "ssh_port": ssh_port,
            "cb_port": cb_port,
            "temp_password": temp_pwd,
            "started_at": time.time(),
            "ttl_sec": ECHO_SSH_TUNNEL_TIMEOUT,
            "active": True,
            "last_result": None,
        }
        entry["task"] = asyncio.create_task(
            _run_pkce_await_task(safe_uid, user_id, db, entry, users_root=users_root, lang=lang)
        )
        _ACTIVE_PKCE_FLOWS[safe_uid] = entry
        return {"status": "started", "pkce_flow": _serialize_pkce_flow(entry)}


async def cancel_codeassist_oauth_flow(user_id: str, *, lang: Optional[str] = None) -> dict[str, Any]:
    """Annule tout flux PKCE Code Assist actif pour l'utilisateur."""
    safe_uid = _safe_uid(user_id)
    async with _FLOWS_LOCK:
        entry = await _stop_existing_flow(
            safe_uid, _t("echo.be.llm_auth.cancelled_by_user", lang, fallback="Cancelled by user"), engine_id="gemini-codeassist"
        )
        if entry is not None:
            entry["last_result"] = {
                "success": False,
                "message": _t("echo.be.llm_auth.oauth_cancelled_by_user", lang, fallback="OAuth2 cancelled by user"),
                "finished_at": time.time(),
            }
    return {"status": "cancelled", "engine_id": "gemini-codeassist"}


async def delete_codeassist_credentials(
    db: EngineDbStore,
    user_id: str,
    users_root: Optional[str] = None,
    *,
    lang: Optional[str] = None,
) -> dict[str, Any]:
    """Annule tout flux PKCE et purge AEAD + engine-*.db utilisateur."""
    from echo_state_manager import EchoStateManager

    safe_uid = _safe_uid(user_id)
    async with _FLOWS_LOCK:
        await _stop_existing_flow(
            safe_uid, _t("echo.be.llm_auth.auth_reset", lang, fallback="Auth reset"), engine_id="gemini-codeassist"
        )
    EchoStateManager(user_id=user_id, db_root_dir=users_root).delete_engine_credentials(
        "gemini-codeassist", purge_user_engine_db=True
    )
    return build_codeassist_auth_status(db, user_id, users_root=users_root)


__all__ = [
    "_ACTIVE_PKCE_FLOWS", "_FLOWS_LOCK", "_build_ssh_command", "_serialize_pkce_flow", "_stop_existing_flow",
    "build_codeassist_auth_status", "save_codeassist_credentials_sync", "start_codeassist_oauth_flow",
    "cancel_codeassist_oauth_flow", "delete_codeassist_credentials", "KV_ACCESS_TOKEN", "KV_LAST_REFRESH",
]
