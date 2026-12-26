# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Terminals Router
author: Wilfried BARNAVON
version: 6.68.14.1
description: Routeur FastAPI souverain pour la gestion des sessions terminales PTY et cibles SSH (/echo/v1/terminals).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.14.1: Souveraineté GET/WS /api/terminals/{session_id} sur wint_*/term_*/ssht_* (double barrière user_id/chat_id, reject_code=4001, handshake reconstruit sans JWT, blocage mutation chat_id).
# 6.55.9.1: Émission d'audit immuable fail-safe sur ouverture terminal et mutations permissions.
# 6.44.2.1: Ajout de recursive: bool = False sur SftpDownloadRequest / SftpUploadRequest et propagation vers sftp_download_to_codex / sftp_upload_from_codex.
# 6.44.0.1: Ajout de POST /ssh-targets/{account_id}/probe et mapping HTTP 409/502/503 des capacités SSH/SFTP.
# 6.43.15.1: Ajout des routes REST /permissions/defaults, /{chat_id}/permissions (WS echo_remote_permissions) et /{chat_id}/sftp/* (actor=user).

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.echo.http_utils import (
    authenticate_echo_websocket_with_payload,
    get_echo_verified_user,
)
from open_webui.echo.runtime import ensure_echo_sys_path
from open_webui.internal.db import get_async_session
from open_webui.models.chats import Chats

ensure_echo_sys_path()
try:
    from echo_constants import (  # type: ignore
        ECHO_CLIENT_WORKER_WS_BASE_URL,
        ECHO_CODING_WORKER_WS_BASE_URL,
        TERMINAL_SESSION_PREFIX_LOCAL,
        TERMINAL_SESSION_PREFIX_SSH,
        TERMINAL_SESSION_PREFIX_WINDOWS,
    )
    from echo_desktop_hub import get_desktop_hub  # type: ignore
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
    from echo_paths import sanitize_echo_id  # type: ignore
    from echo_sftp import (  # type: ignore
        sftp_delete,
        sftp_download_to_codex,
        sftp_list,
        sftp_mkdir,
        sftp_rename,
        sftp_stat,
        sftp_upload_from_codex,
    )
    from echo_terminals import (  # type: ignore
        get_default_remote_permissions_sync,
        get_effective_remote_permissions_sync,
        list_user_ssh_vault_targets_sync,
        reset_chat_remote_permissions_sync,
        set_chat_remote_permissions_sync,
        set_default_remote_permissions_sync,
        worker_close_terminal,
        worker_get_terminal,
        worker_list_terminals,
        worker_open_terminal,
        worker_probe_ssh_host,
        worker_set_terminal_lock,
    )
    from echo_window_manager import get_window_manager  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import (  # type: ignore
        ECHO_CLIENT_WORKER_WS_BASE_URL,
        ECHO_CODING_WORKER_WS_BASE_URL,
        TERMINAL_SESSION_PREFIX_LOCAL,
        TERMINAL_SESSION_PREFIX_SSH,
        TERMINAL_SESSION_PREFIX_WINDOWS,
    )
    from echo_desktop_hub import get_desktop_hub  # type: ignore
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
    from echo_paths import sanitize_echo_id  # type: ignore
    from echo_sftp import (  # type: ignore
        sftp_delete,
        sftp_download_to_codex,
        sftp_list,
        sftp_mkdir,
        sftp_rename,
        sftp_stat,
        sftp_upload_from_codex,
    )
    from echo_terminals import (  # type: ignore
        get_default_remote_permissions_sync,
        get_effective_remote_permissions_sync,
        list_user_ssh_vault_targets_sync,
        reset_chat_remote_permissions_sync,
        set_chat_remote_permissions_sync,
        set_default_remote_permissions_sync,
        worker_close_terminal,
        worker_get_terminal,
        worker_list_terminals,
        worker_open_terminal,
        worker_probe_ssh_host,
        worker_set_terminal_lock,
    )
    from echo_window_manager import get_window_manager  # type: ignore

try:
    from open_webui.echo.http_utils import resolve_api_lang  # type: ignore
except ImportError:
    def resolve_api_lang(request: Any = None, user: Any = None) -> str:
        if request is not None:
            cookies = getattr(request, "cookies", None) or {}
            headers = getattr(request, "headers", None) or {}
            cookie_val = cookies.get(ECHO_LOCALE_COOKIE_NAME) if hasattr(cookies, "get") else None
            has_cookie = isinstance(cookie_val, str) and bool(cookie_val.strip())
            has_accept = hasattr(headers, "items") and any(
                isinstance(k, str) and k.lower() == "accept-language" and isinstance(v, str) and v.strip()
                for k, v in headers.items()
            )
            if has_cookie or has_accept:
                return resolve_request_lang(headers, cookies)
        uid = getattr(user, "id", None) if user is not None else None
        if uid is None and isinstance(user, dict):
            uid = user.get("id")
        if uid:
            bcp47, _ = resolve_user_locale_tz(str(uid), None)
            return normalize_lang(bcp47)
        return normalize_lang(get_default_locale())

log = logging.getLogger(__name__)

router = APIRouter()


class OpenTerminalRequest(BaseModel):
    mode: Literal["local", "ssh", "windows"] = "local"
    account_id: Optional[str] = None
    device_id: Optional[str] = None
    name: Optional[str] = None


class SetTerminalLockRequest(BaseModel):
    agent_locked: bool


class RemotePermissionsUpdateRequest(BaseModel):
    ssh_read: Optional[bool] = None
    ssh_exec: Optional[bool] = None
    sftp_ro: Optional[bool] = None
    sftp_rw: Optional[bool] = None


class SftpListRequest(BaseModel):
    account_id: str
    remote_path: str = "."


class SftpStatRequest(BaseModel):
    account_id: str
    remote_path: str


class SftpDownloadRequest(BaseModel):
    account_id: str
    remote_path: str
    workspace: Literal["main", "sandbox"] = "sandbox"
    local_path: str = ""
    overwrite: bool = False
    recursive: bool = False


class SftpUploadRequest(BaseModel):
    account_id: str
    workspace: Literal["main", "sandbox"] = "sandbox"
    local_path: str
    remote_path: str = ""
    overwrite: bool = False
    recursive: bool = False


class SftpMkdirRequest(BaseModel):
    account_id: str
    remote_path: str
    parents: bool = False


class SftpRenameRequest(BaseModel):
    account_id: str
    old_path: str
    new_path: str


class SftpDeleteRequest(BaseModel):
    account_id: str
    remote_path: str
    recursive: bool = False


async def _verify_chat_access(
    chat_id: str,
    user: Any,
    db: AsyncSession,
    write: bool = False,
    lang: Optional[str] = None,
) -> str:
    """Valide l'identifiant de conversation et vérifie les droits d'accès read/write de l'utilisateur."""
    clean_chat_id = (chat_id or "").strip()
    if not clean_chat_id or clean_chat_id.startswith("local:"):
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.terminals.invalid_chat_id", lang),
        )

    permission: Literal["read", "write"] = "write" if write else "read"
    has_access = await Chats.has_chat_access(
        clean_chat_id,
        user,
        db=db,
        permission=permission,
    )
    if not has_access:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.terminals.chat_not_found_or_denied", lang),
        )
    return clean_chat_id


def _supports_lang_kwarg(fn: Any) -> bool:
    """Vérifie si l'appelable accepte un paramètre nommé `lang`."""
    try:
        return "lang" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _raise_worker_http_error(res: dict[str, Any], default_msg: str) -> None:
    """Convertit une réponse d'erreur de echo_terminals/echo_sftp en HTTPException adaptée."""
    err_code = str(res.get("error_code") or "").strip()
    err_msg = str(res.get("error") or default_msg)
    if err_code in ("not_found", "sftp_not_found"):
        raise HTTPException(status_code=404, detail=err_msg)
    if err_code in ("sftp_permission_denied", "forbidden", "sftp_auth_failed"):
        raise HTTPException(status_code=403, detail=err_msg)
    if err_code in (
        "desktop_offline",
        "terminal_closed",
        "terminal_busy",
        "sftp_already_exists",
        "sftp_is_directory",
        "sftp_failure",
        "file_already_exists",
        "path_conflict",
        "ssh_shell_unsupported",
        "sftp_unsupported",
    ):
        raise HTTPException(status_code=409, detail=err_msg)
    if err_code == "file_too_large":
        raise HTTPException(status_code=413, detail=err_msg)
    if err_code in (
        "desktop_local_only",
        "desktop_session_locked",
        "terminal_locked",
        "remote_permission_denied",
    ):
        raise HTTPException(status_code=423, detail=err_msg)
    if err_code in ("terminal_quota_exceeded", "sftp_quota_exceeded"):
        raise HTTPException(status_code=429, detail=err_msg)
    if err_code in (
        "worker_unreachable",
        "sftp_connection_failed",
        "ssh_connection_failed",
        "sftp_io_error",
    ):
        raise HTTPException(status_code=502, detail=err_msg)
    if err_code == "asyncssh_unavailable":
        raise HTTPException(status_code=503, detail=err_msg)
    if err_code in ("invalid_arguments", "invalid_path", "invalid_workspace"):
        raise HTTPException(status_code=400, detail=err_msg)

    raw_http = res.get("http_status")
    if isinstance(raw_http, int) and not isinstance(raw_http, bool) and 400 <= raw_http < 600:
        raise HTTPException(status_code=raw_http, detail=err_msg)

    low = err_msg.lower()
    status_code = 502 if ("injoignable" in low or "unreachable" in low) else 400
    raise HTTPException(status_code=status_code, detail=err_msg)


@router.get("/ssh-targets")
async def get_ssh_targets(
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    """Liste les cibles SSH configurées dans l'Identity Vault sans exposer aucun secret."""
    _ = request
    items = await asyncio.to_thread(list_user_ssh_vault_targets_sync, user.id)
    return {"items": items, "count": len(items)}


@router.post("/ssh-targets/{account_id}/probe")
async def post_probe_ssh_target(
    account_id: str,
    chat_id: Optional[str] = None,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Sonde les capacités SSH (shell interactif) et SFTP d'une cible Vault SSH."""
    lang = resolve_api_lang(request, user)
    clean_cid = (
        sanitize_echo_id(chat_id)
        if (chat_id and str(chat_id).strip())
        else ""
    )
    if clean_cid:
        await _verify_chat_access(clean_cid, user, db, write=False, lang=lang)
    res = await worker_probe_ssh_host(
        user.id, account_id, chat_id=clean_cid, lang=lang
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur de sondage de la cible SSH.")
    return {
        "account_id": res.get("account_id") or account_id,
        "target": res.get("target") or "",
        "capabilities": res.get("capabilities") or {},
    }


@router.get("/api/terminals/{session_id}")
async def get_windows_terminal_info(
    session_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    """Probe HTTP souveraine pour les sessions PTY Windows (wint_*), locales (term_*) et SSH (ssht_*)."""
    _ = request
    clean_sid = (session_id or "").strip()
    raw_uid = str(getattr(user, "id", None) or (user.get("id") if isinstance(user, dict) else "") or "")
    safe_uid = sanitize_echo_id(raw_uid)

    if clean_sid.startswith(TERMINAL_SESSION_PREFIX_WINDOWS):
        term = get_desktop_hub().get_terminal(clean_sid)
        if term is None or term.user_id not in (safe_uid, raw_uid):
            raise HTTPException(status_code=404, detail="Terminal session not found")
        term_cid = str(getattr(term, "chat_id", "") or "").strip()
        if term_cid and not await Chats.has_chat_access(term_cid, user, permission="read"):
            raise HTTPException(status_code=404, detail="Terminal session not found")
        return term.to_dict()

    if clean_sid.startswith((TERMINAL_SESSION_PREFIX_LOCAL, TERMINAL_SESSION_PREFIX_SSH)):
        sess, err = await worker_get_terminal(clean_sid, user_id=safe_uid)
        if err == "worker_unreachable":
            raise HTTPException(status_code=502, detail="Terminal worker unreachable")
        if not sess:
            raise HTTPException(status_code=404, detail="Terminal session not found")
        sess_uid = str(sess.get("user_id") or "")
        if sess_uid not in (safe_uid, raw_uid):
            raise HTTPException(status_code=404, detail="Terminal session not found")
        sess_cid = str(sess.get("chat_id") or "").strip()
        if sess_cid and not await Chats.has_chat_access(sess_cid, user, permission="read"):
            raise HTTPException(status_code=404, detail="Terminal session not found")
        return sess

    raise HTTPException(status_code=404, detail="Terminal session not found")


@router.websocket("/api/terminals/{session_id}")
async def ws_windows_terminal_endpoint(websocket: WebSocket, session_id: str) -> None:
    """Pont WebSocket souverain XTerminal.svelte <-> Hub Windows (wint_*) ou Workers PTY (term_*, ssht_*)."""
    async def _close_ws(code: int) -> None:
        try:
            await websocket.close(code=code)
        except Exception:
            pass

    clean_sid = (session_id or "").strip()
    auth_res = await authenticate_echo_websocket_with_payload(websocket, reject_code=4001)
    if auth_res is None:
        return
    user, _, auth_data = auth_res

    if getattr(user, "role", "user") not in ("user", "admin"):
        await _close_ws(4001)
        return

    raw_uid = str(getattr(user, "id", "") or "")
    safe_uid = sanitize_echo_id(raw_uid)

    if clean_sid.startswith(TERMINAL_SESSION_PREFIX_WINDOWS):
        hub = get_desktop_hub()
        term = hub.get_terminal(clean_sid)
        if term is None:
            await _close_ws(4004)
            return
        if term.user_id not in (safe_uid, raw_uid):
            await _close_ws(4003)
            return
        if term.chat_id and not await Chats.has_chat_access(term.chat_id, user, permission="write"):
            await _close_ws(4003)
            return

        sub_id = uuid.uuid4().hex
        hub.subscribe_terminal_ws(clean_sid, sub_id, websocket)
        try:
            await websocket.send_text(json.dumps({"type": "chat", "chat_id": term.chat_id}))

            buffered = bytes(term.buffer)
            curr_cursor = term.cursor
            is_trunc = term.truncated

            try:
                client_cursor = int(auth_data.get("cursor") or 0) if auth_data.get("resume") else 0
            except (TypeError, ValueError):
                client_cursor = 0

            if client_cursor > 0 and curr_cursor >= client_cursor:
                delta = curr_cursor - client_cursor
                truncated_for_client = delta > len(buffered)
                to_send = buffered[-delta:] if delta > 0 else b""
            else:
                truncated_for_client = is_trunc
                to_send = buffered

            if to_send:
                await websocket.send_text(
                    json.dumps({"type": "output", "end": curr_cursor, "truncated": truncated_for_client})
                )
                await websocket.send_bytes(to_send)

            if not term.alive:
                await _close_ws(1000)
                return

            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes"):
                    await hub.send_terminal_user_bytes(clean_sid, msg["bytes"])
                elif msg.get("text"):
                    try:
                        payload = json.loads(msg["text"])
                    except Exception:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    p_type = payload.get("type")
                    if p_type == "resize":
                        try:
                            cols = int(payload.get("cols", 120))
                            rows = int(payload.get("rows", 32))
                        except (TypeError, ValueError):
                            continue
                        await hub.resize_terminal(clean_sid, cols, rows)
                    elif p_type == "ping":
                        await websocket.send_text(json.dumps({"type": "pong"}))
                    elif p_type == "chat":
                        await websocket.send_text(json.dumps({"type": "chat", "chat_id": term.chat_id}))
                    elif p_type == "activity":
                        term.last_activity_at = time.time()
                    elif p_type in ("ack", "auth"):
                        pass
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception as exc:
            log.debug("Windows terminal WS ended (%s): %s", clean_sid, exc)
        finally:
            hub.unsubscribe_terminal_ws(clean_sid, sub_id)
        return

    if clean_sid.startswith((TERMINAL_SESSION_PREFIX_LOCAL, TERMINAL_SESSION_PREFIX_SSH)):
        sess, err = await worker_get_terminal(clean_sid, user_id=safe_uid)
        if err == "worker_unreachable":
            await _close_ws(1011)
            return
        if not sess:
            await _close_ws(4004)
            return

        sess_uid = str(sess.get("user_id") or "")
        sess_cid = str(sess.get("chat_id") or "").strip()
        if sess_uid not in (safe_uid, raw_uid):
            await _close_ws(4003)
            return
        if sess_cid and not await Chats.has_chat_access(sess_cid, user, permission="write"):
            await _close_ws(4003)
            return

        ws_base = (
            ECHO_CODING_WORKER_WS_BASE_URL
            if clean_sid.startswith(TERMINAL_SESSION_PREFIX_LOCAL)
            else ECHO_CLIENT_WORKER_WS_BASE_URL
        )
        ws_url = f"{ws_base.rstrip('/')}/api/terminals/{quote(clean_sid, safe='')}"
        raw_cursor = auth_data.get("cursor")
        safe_cursor = (
            int(raw_cursor)
            if isinstance(raw_cursor, (int, float)) and not isinstance(raw_cursor, bool)
            else 0
        )
        # Reconstruire init_data côté serveur : ne jamais relayer le JWT ni un chat_id non vérifié
        safe_init = {
            "type": "auth",
            "chat_id": sess_cid,
            "resume": bool(auth_data.get("resume", False)),
            "cursor": max(0, safe_cursor),
        }

        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=None)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as http_session:
                async with http_session.ws_connect(ws_url, heartbeat=30.0) as upstream:
                    await upstream.send_str(json.dumps(safe_init))

                    async def _pump_client_to_upstream() -> None:
                        nonlocal sess_cid
                        while True:
                            msg = await websocket.receive()
                            if msg.get("type") == "websocket.disconnect":
                                break
                            if msg.get("bytes") is not None:
                                await upstream.send_bytes(msg["bytes"])
                            elif msg.get("text") is not None:
                                text = msg["text"]
                                try:
                                    payload = json.loads(text)
                                except (json.JSONDecodeError, TypeError):
                                    payload = None
                                if isinstance(payload, dict) and payload.get("type") == "chat":
                                    if sess_cid:
                                        if payload.get("chat_id") != sess_cid:
                                            await websocket.send_text(
                                                json.dumps({"type": "chat", "chat_id": sess_cid})
                                            )
                                            continue
                                    elif new_cid := str(payload.get("chat_id") or "").strip():
                                        if not await Chats.has_chat_access(new_cid, user, permission="write"):
                                            await websocket.send_text(
                                                json.dumps({"type": "chat", "chat_id": ""})
                                            )
                                            continue
                                        sess_cid = new_cid
                                await upstream.send_str(text)

                    async def _pump_upstream_to_client() -> None:
                        async for msg in upstream:
                            if msg.type == aiohttp.WSMsgType.BINARY:
                                await websocket.send_bytes(msg.data)
                            elif msg.type == aiohttp.WSMsgType.TEXT:
                                await websocket.send_text(msg.data)
                            elif msg.type in (
                                aiohttp.WSMsgType.CLOSE,
                                aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.ERROR,
                            ):
                                break

                    task_client = asyncio.create_task(_pump_client_to_upstream())
                    task_upstream = asyncio.create_task(_pump_upstream_to_client())
                    try:
                        _, pending = await asyncio.wait(
                            [task_client, task_upstream],
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for t_pending in pending:
                            t_pending.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                    finally:
                        for t_all in (task_client, task_upstream):
                            if not t_all.done():
                                t_all.cancel()
                        await asyncio.gather(task_client, task_upstream, return_exceptions=True)

                    if task_upstream.done() or upstream.closed or upstream.close_code is not None:
                        code = (
                            1011
                            if upstream.close_code in (None, 1005, 1006, 1015)
                            else upstream.close_code
                        )
                        await _close_ws(code)
        except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
            pass
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            log.debug("Worker terminal WS relay error (%s): %s", clean_sid, exc)
            await _close_ws(1011)
        except Exception as exc:
            log.debug("Worker terminal WS ended (%s): %s", clean_sid, exc)
            await _close_ws(1011)
        return

    await _close_ws(4004)


@router.get("/permissions/defaults")
async def get_default_remote_permissions(
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    """Lit les droits SSH/SFTP par défaut de l'utilisateur."""
    _ = request
    perms = await asyncio.to_thread(get_default_remote_permissions_sync, user.id)
    return {"permissions": perms}


@router.put("/permissions/defaults")
async def put_default_remote_permissions(
    payload: RemotePermissionsUpdateRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
) -> dict[str, Any]:
    """Met à jour les droits SSH/SFTP par défaut de l'utilisateur."""
    _ = request
    patch = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not patch:
        raise HTTPException(
            status_code=400,
            detail="Au moins un champ de permission (ssh_read, ssh_exec, sftp_ro, sftp_rw) est requis.",
        )
    updated = await asyncio.to_thread(set_default_remote_permissions_sync, user.id, patch)
    await asyncio.to_thread(
        _emit_terminal_audit,
        "terminal.permissions.defaults",
        str(user.id),
        "remote_permissions.defaults",
        "update",
    )
    return {"permissions": updated}


def _emit_terminal_audit(
    event_type: str,
    actor_id: str,
    resource: str,
    action: str,
    chat_id: str = "",
    meta: dict | None = None,
) -> None:
    """Émet une trace d'audit fail-safe pour les opérations de terminal et permissions."""
    try:
        ensure_echo_sys_path()
        import echo_audit  # type: ignore

        echo_audit.record_audit_event(
            event_type=event_type,
            service="echo-webui",
            actor_id=actor_id,
            chat_id=chat_id,
            resource=resource,
            action=action,
            outcome="ok",
            meta=meta,
        )
    except Exception:
        pass


@router.get("/{chat_id}")
async def get_chat_terminals(
    chat_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Liste les sessions terminales actives pour la conversation donnée."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=False, lang=lang)
    list_kwargs: dict[str, Any] = {}
    if _supports_lang_kwarg(worker_list_terminals):
        list_kwargs["lang"] = lang
    res = await worker_list_terminals(user.id, clean_chat_id, **list_kwargs)
    if res.get("status") == "error":
        _raise_worker_http_error(res, t("echo.be.terminals.list_error", lang))
    items = res.get("items") or []
    return {"items": items, "count": len(items)}


@router.post("/{chat_id}/open")
async def post_open_terminal(
    chat_id: str,
    payload: OpenTerminalRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Ouvre une session terminale locale ou SSH et diffuse son état via Window Manager."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    eff_account_id = (
        (payload.device_id or payload.account_id or "").strip()
        if payload.mode == "windows"
        else (payload.account_id or "")
    )
    open_kwargs: dict[str, Any] = {
        "mode": payload.mode,
        "account_id": eff_account_id,
        "name": payload.name or "",
    }
    if _supports_lang_kwarg(worker_open_terminal):
        open_kwargs["lang"] = lang
    res = await worker_open_terminal(
        user.id,
        clean_chat_id,
        **open_kwargs,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, t("echo.be.terminals.open_error", lang))

    session = res.get("session") or {}
    await get_window_manager().broadcast_terminal_state(
        user.id,
        clean_chat_id,
        session,
        "opened",
    )
    await asyncio.to_thread(
        _emit_terminal_audit,
        "terminal.session.open",
        str(user.id),
        str(session.get("session_id") or clean_chat_id),
        "open",
        clean_chat_id,
        {"target": str(session.get("target") or getattr(payload, "target", "") or "local")},
    )
    return session


@router.get("/{chat_id}/permissions")
async def get_chat_remote_permissions(
    chat_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Retourne la matrice de droits SSH/SFTP effective pour ce chat."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=False, lang=lang)
    state = await asyncio.to_thread(get_effective_remote_permissions_sync, user.id, clean_chat_id)
    return {"chat_id": clean_chat_id, **state}


@router.patch("/{chat_id}/permissions")
async def patch_chat_remote_permissions(
    chat_id: str,
    payload: RemotePermissionsUpdateRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Met à jour la surcharge de droits SSH/SFTP pour ce chat et la diffuse via WM."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    patch = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not patch:
        raise HTTPException(
            status_code=400,
            detail="Au moins un champ de permission (ssh_read, ssh_exec, sftp_ro, sftp_rw) est requis.",
        )
    state = await asyncio.to_thread(
        set_chat_remote_permissions_sync,
        user.id,
        clean_chat_id,
        patch,
    )
    await get_window_manager().broadcast_remote_permissions(user.id, clean_chat_id, state)
    try:
        list_kwargs: dict[str, Any] = {"mode": "ssh"}
        if _supports_lang_kwarg(worker_list_terminals):
            list_kwargs["lang"] = lang
        await worker_list_terminals(user.id, clean_chat_id, **list_kwargs)
    except Exception:
        pass
    await asyncio.to_thread(
        _emit_terminal_audit,
        "terminal.permissions.update",
        str(user.id),
        clean_chat_id,
        "update",
        clean_chat_id,
    )
    return {"chat_id": clean_chat_id, **state}


@router.delete("/{chat_id}/permissions")
async def delete_chat_remote_permissions(
    chat_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Réinitialise la surcharge de droits SSH/SFTP du chat aux défauts utilisateur."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    state = await asyncio.to_thread(reset_chat_remote_permissions_sync, user.id, clean_chat_id)
    await get_window_manager().broadcast_remote_permissions(user.id, clean_chat_id, state)
    try:
        list_kwargs: dict[str, Any] = {"mode": "ssh"}
        if _supports_lang_kwarg(worker_list_terminals):
            list_kwargs["lang"] = lang
        await worker_list_terminals(user.id, clean_chat_id, **list_kwargs)
    except Exception:
        pass
    await asyncio.to_thread(
        _emit_terminal_audit,
        "terminal.permissions.reset",
        str(user.id),
        clean_chat_id,
        "delete",
        clean_chat_id,
    )
    return {"chat_id": clean_chat_id, **state}


@router.patch("/{chat_id}/{session_id}/lock")
async def patch_terminal_lock(
    chat_id: str,
    session_id: str,
    payload: SetTerminalLockRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Seul point d'entrée autorisé pour modifier le verrou agent_locked d'un terminal."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await worker_set_terminal_lock(
        user.id,
        clean_chat_id,
        session_id,
        payload.agent_locked,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, t("echo.be.terminals.lock_error", lang))

    session = res.get("session") or {}
    wm = get_window_manager()
    await wm.broadcast_terminal_state(
        user.id,
        clean_chat_id,
        session,
        "lock_changed",
    )
    if session_id.strip().startswith("ssht_"):
        eff_state = await asyncio.to_thread(
            get_effective_remote_permissions_sync,
            user.id,
            clean_chat_id,
        )
        await wm.broadcast_remote_permissions(user.id, clean_chat_id, eff_state)
    return session


@router.delete("/{chat_id}/{session_id}")
async def delete_terminal_session(
    chat_id: str,
    session_id: str,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Ferme une session terminale à la demande de l'utilisateur et diffuse la clôture."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await worker_close_terminal(
        user.id,
        clean_chat_id,
        session_id,
        actor="user",
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, t("echo.be.terminals.close_error", lang))

    await get_window_manager().broadcast_terminal_state(
        user.id,
        clean_chat_id,
        {"id": session_id},
        "closed",
    )
    return {"status": "terminated", "id": session_id}


@router.post("/{chat_id}/sftp/list")
async def post_sftp_list(
    chat_id: str,
    payload: SftpListRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Liste un répertoire distant SFTP pour le compte SSH du chat."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=False, lang=lang)
    res = await sftp_list(
        user.id,
        clean_chat_id,
        payload.account_id,
        remote_path=payload.remote_path,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors du listing SFTP.")
    return res


@router.post("/{chat_id}/sftp/stat")
async def post_sftp_stat(
    chat_id: str,
    payload: SftpStatRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Retourne les métadonnées SFTP d'un chemin distant."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=False, lang=lang)
    res = await sftp_stat(
        user.id,
        clean_chat_id,
        payload.account_id,
        remote_path=payload.remote_path,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors du stat SFTP.")
    return res


@router.post("/{chat_id}/sftp/download")
async def post_sftp_download(
    chat_id: str,
    payload: SftpDownloadRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Télécharge un fichier distant SFTP vers Codex (main ou sandbox)."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await sftp_download_to_codex(
        user.id,
        clean_chat_id,
        payload.account_id,
        remote_path=payload.remote_path,
        workspace=payload.workspace,
        local_path=payload.local_path,
        overwrite=payload.overwrite,
        recursive=payload.recursive,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors du téléchargement SFTP.")
    return res


@router.post("/{chat_id}/sftp/upload")
async def post_sftp_upload(
    chat_id: str,
    payload: SftpUploadRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Téléverse un fichier Codex (main ou sandbox) vers une cible SFTP."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await sftp_upload_from_codex(
        user.id,
        clean_chat_id,
        payload.account_id,
        workspace=payload.workspace,
        local_path=payload.local_path,
        remote_path=payload.remote_path,
        overwrite=payload.overwrite,
        recursive=payload.recursive,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors du téléversement SFTP.")
    return res


@router.post("/{chat_id}/sftp/mkdir")
async def post_sftp_mkdir(
    chat_id: str,
    payload: SftpMkdirRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Crée un répertoire distant SFTP."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await sftp_mkdir(
        user.id,
        clean_chat_id,
        payload.account_id,
        remote_path=payload.remote_path,
        parents=payload.parents,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors de la création du répertoire SFTP.")
    return res


@router.post("/{chat_id}/sftp/rename")
async def post_sftp_rename(
    chat_id: str,
    payload: SftpRenameRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Renomme ou déplace une ressource distante SFTP."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await sftp_rename(
        user.id,
        clean_chat_id,
        payload.account_id,
        old_path=payload.old_path,
        new_path=payload.new_path,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors du renommage SFTP.")
    return res


@router.post("/{chat_id}/sftp/delete")
async def post_sftp_delete(
    chat_id: str,
    payload: SftpDeleteRequest,
    request: Request = None,
    user=Depends(get_echo_verified_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Supprime un fichier ou répertoire distant SFTP."""
    lang = resolve_api_lang(request, user)
    clean_chat_id = await _verify_chat_access(chat_id, user, db=db, write=True, lang=lang)
    res = await sftp_delete(
        user.id,
        clean_chat_id,
        payload.account_id,
        remote_path=payload.remote_path,
        recursive=payload.recursive,
        actor="user",
        lang=lang,
    )
    if res.get("status") == "error":
        _raise_worker_http_error(res, "Erreur lors de la suppression SFTP.")
    return res
