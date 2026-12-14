# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Desktop Router
author: Wilfried BARNAVON
version: 6.42.4.1
description: Routeur FastAPI souverain pour ECHO Remote Desktop (/echo/v1/desktop).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.42.4.1: Validation Pydantic du 6e mode remote_console, endpoint PATCH /devices/{id}/clipboard et exposition clipboard_enabled dans _merge_device_view().
# 6.42.2.1: Propagation de agent_version depuis le handshake hello et exposition dans _merge_device_view().
# 6.41.12.1: Exposition du booléen session_locked dans _merge_device_view (branches en ligne et hors ligne).
# 6.41.2.1: Endpoint GET /agent/download (Bearer ecd_v1), métadonnées latest_agent_* dans ready et distinction remote_sync/state_sync.
# 6.41.0.1: Propagation chat_id sur PATCH /devices/{id}/mode et exposition bound_chat_id dans _merge_device_view.

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from open_webui.echo.http_utils import authenticate_echo_websocket, get_echo_verified_user
from open_webui.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    from echo_constants import (  # type: ignore
        DESKTOP_HANDSHAKE_TIMEOUT_SEC,
        DESKTOP_HEARTBEAT_SEC,
        DESKTOP_INSTALLER_FILENAME,
        DESKTOP_MODE_LOCAL_ONLY,
        DESKTOP_PAIRING_PREFIX,
        DESKTOP_PAIR_URI_SCHEME,
        DESKTOP_RELEASES_DIR,
        DESKTOP_RELEASES_FALLBACK_DIR,
        DESKTOP_TOKEN_PREFIX,
        DESKTOP_TOUCH_INTERVAL_SEC,
        normalize_desktop_mode,
        parse_desktop_prefixed_secret,
    )
    from echo_desktop_hub import (  # type: ignore
        DesktopAccessDeniedError,
        DesktopInvalidMonitorError,
        DesktopOfflineError,
        get_desktop_hub,
    )
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
    from echo_paths import sanitize_echo_id  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
    from echo_window_manager import get_window_manager  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_constants import (  # type: ignore
        DESKTOP_HANDSHAKE_TIMEOUT_SEC,
        DESKTOP_HEARTBEAT_SEC,
        DESKTOP_INSTALLER_FILENAME,
        DESKTOP_MODE_LOCAL_ONLY,
        DESKTOP_PAIRING_PREFIX,
        DESKTOP_PAIR_URI_SCHEME,
        DESKTOP_RELEASES_DIR,
        DESKTOP_RELEASES_FALLBACK_DIR,
        DESKTOP_TOKEN_PREFIX,
        DESKTOP_TOUCH_INTERVAL_SEC,
        normalize_desktop_mode,
        parse_desktop_prefixed_secret,
    )
    from echo_desktop_hub import (  # type: ignore
        DesktopAccessDeniedError,
        DesktopInvalidMonitorError,
        DesktopOfflineError,
        get_desktop_hub,
    )
    from echo_i18n import (  # type: ignore
        ECHO_LOCALE_COOKIE_NAME,
        get_default_locale,
        normalize_lang,
        resolve_request_lang,
        resolve_user_locale_tz,
        t,
    )
    from echo_paths import sanitize_echo_id  # type: ignore
    from echo_state_manager import EchoStateManager  # type: ignore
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

_CLIENT_INFO_CACHE: Optional[tuple] = None


class CreateDesktopDeviceRequest(BaseModel):
    name: str


class UpdateDesktopModeRequest(BaseModel):
    mode: Literal[
        "local_only",
        "remote_console",
        "user_view",
        "agent_view",
        "user_control",
        "agent_control",
    ]
    chat_id: Optional[str] = Field(default=None, max_length=128)


class UpdateDesktopClipboardRequest(BaseModel):
    enabled: bool


class SelectDesktopMonitorRequest(BaseModel):
    monitor_id: int


class CreateClientBundleRequest(BaseModel):
    name: str = "Mon PC"
    device_id: Optional[str] = None


class AgentExchangeRequest(BaseModel):
    pairing_code: str
    os_info: str = ""


def _resolve_installer_path() -> Optional[Path]:
    primary = Path(DESKTOP_RELEASES_DIR) / DESKTOP_INSTALLER_FILENAME
    if primary.is_file():
        return primary
    fallback = Path(DESKTOP_RELEASES_FALLBACK_DIR) / DESKTOP_INSTALLER_FILENAME
    if fallback.is_file():
        return fallback
    return None


def _compute_client_info() -> Dict[str, Any]:
    global _CLIENT_INFO_CACHE
    path = _resolve_installer_path()
    if path is None:
        return {
            "available": False,
            "version": None,
            "filename": DESKTOP_INSTALLER_FILENAME,
            "size_bytes": 0,
            "sha256": None,
            "updated_at": 0,
            "platform": "windows-x64",
        }

    st = path.stat()
    cache_key = (str(path), st.st_mtime_ns, st.st_size)
    if _CLIENT_INFO_CACHE is not None and _CLIENT_INFO_CACHE[0] == cache_key:
        return dict(_CLIENT_INFO_CACHE[1])

    digest_calc = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest_calc.update(chunk)
    sha256_hex = digest_calc.hexdigest()

    version: Optional[str] = None
    manifest_path = path.parent / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest_data, dict) and manifest_data.get("version"):
                version = str(manifest_data["version"])
        except Exception as exc:
            log.debug("desktop manifest.json unreadable: %s", exc)

    info = {
        "available": True,
        "version": version,
        "filename": DESKTOP_INSTALLER_FILENAME,
        "size_bytes": st.st_size,
        "sha256": sha256_hex,
        "updated_at": int(st.st_mtime),
        "platform": "windows-x64",
    }
    _CLIENT_INFO_CACHE = (cache_key, info)
    return dict(info)


def _build_server_urls(request: Request) -> tuple[str, str]:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip().lower()
    host = (
        request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    ).split(",")[0].strip()
    ws_scheme = "wss" if proto == "https" else "ws"
    http_scheme = "https" if proto == "https" else "http"
    return (
        f"{ws_scheme}://{host}/echo/v1/desktop/agent/connect",
        f"{http_scheme}://{host}/echo/v1/desktop/agent/exchange",
    )


def _build_pair_uri(exchange_url: str, pairing_code: str) -> str:
    return (
        f"{DESKTOP_PAIR_URI_SCHEME}://pair"
        f"?exchange_url={quote(exchange_url, safe='')}"
        f"&code={quote(pairing_code, safe='')}"
    )


def _merge_device_view(row: Dict[str, Any], live: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = dict(row)
    if live:
        merged.update({
            "online": bool(live.get("online", True)),
            "mode": normalize_desktop_mode(live.get("mode", row.get("default_mode", DESKTOP_MODE_LOCAL_ONLY))),
            "monitor_id": int(live.get("monitor_id", 0)),
            "monitors": list(live.get("monitors") or []),
            "encoders": list(live.get("encoders") or []),
            "active_encoder": str(live.get("active_encoder") or ""),
            "audio_active": bool(live.get("audio_active", False)),
            "session_locked": bool(live.get("session_locked", False)),
            "clipboard_enabled": bool(live.get("clipboard_enabled", False)),
            "agent_version": str(live.get("agent_version") or ""),
            "bound_chat_id": live.get("bound_chat_id"),
            "video_viewers": int(live.get("video_viewers", 0)),
            "audio_listeners": int(live.get("audio_listeners", 0)),
            "connected_at": live.get("connected_at"),
            "last_heartbeat_at": live.get("last_heartbeat_at"),
        })
    else:
        merged.update({
            "online": False,
            "mode": normalize_desktop_mode(row.get("default_mode", DESKTOP_MODE_LOCAL_ONLY)),
            "monitor_id": 0,
            "monitors": [],
            "encoders": [],
            "active_encoder": "",
            "audio_active": False,
            "session_locked": False,
            "clipboard_enabled": False,
            "agent_version": "",
            "bound_chat_id": None,
            "video_viewers": 0,
            "audio_listeners": 0,
        })
    return merged


async def _broadcast_wm(user_id: str, device_data: Dict[str, Any], action: str) -> None:
    try:
        await get_window_manager().broadcast_desktop_state(user_id, device_data, action=action)
    except Exception as exc:
        log.debug("desktop WM broadcast ignored (%s): %s", action, exc)


@router.get("/devices")
async def list_desktop_devices(request: Request, user=Depends(get_echo_verified_user)):
    safe_uid = sanitize_echo_id(user.id)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    rows = sm.list_desktop_devices()
    live_map = get_desktop_hub().list_user_live_states(safe_uid)
    devices = [_merge_device_view(row, live_map.get(row["device_id"])) for row in rows]
    return {"devices": devices}


@router.post("/devices")
async def create_desktop_device(
    payload: CreateDesktopDeviceRequest,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    try:
        res = sm.create_desktop_device_pairing(payload.name)
    except ValueError:
        raise HTTPException(status_code=400, detail=t("echo.be.desktop.invalid_name", lang))

    ws_url, exchange_url = _build_server_urls(request)
    pair_uri = _build_pair_uri(exchange_url, res["pairing_code"])
    dev = sm.get_desktop_device(res["device_id"])
    if dev:
        await _broadcast_wm(safe_uid, _merge_device_view(dev, None), "paired_pending")
    return {**res, "ws_url": ws_url, "exchange_url": exchange_url, "pair_uri": pair_uri}


@router.post("/devices/{device_id}/re-pair")
async def re_pair_desktop_device(
    device_id: str,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.get_desktop_device(device_id)
    if not dev or int(dev.get("revoked_at") or 0) != 0:
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.device_not_found", lang))

    try:
        res = sm.create_desktop_device_pairing(dev["name"], device_id=device_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.device_not_found", lang))

    ws_url, exchange_url = _build_server_urls(request)
    pair_uri = _build_pair_uri(exchange_url, res["pairing_code"])
    return {**res, "ws_url": ws_url, "exchange_url": exchange_url, "pair_uri": pair_uri}


@router.delete("/devices/{device_id}")
async def delete_desktop_device(
    device_id: str,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    if not sm.revoke_desktop_device(device_id):
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.device_not_found", lang))

    await get_desktop_hub().disconnect_device(safe_uid, device_id)
    dev = sm.get_desktop_device(device_id) or {"device_id": device_id, "revoked_at": 1}
    await _broadcast_wm(safe_uid, _merge_device_view(dev, None), "revoked")
    return {"status": "ok", "device_id": device_id}


@router.patch("/devices/{device_id}/mode")
async def update_desktop_mode(
    device_id: str,
    payload: UpdateDesktopModeRequest,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.get_desktop_device(device_id)
    if not dev or int(dev.get("revoked_at") or 0) != 0:
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.device_not_found", lang))

    try:
        live = await get_desktop_hub().set_mode(
            safe_uid,
            device_id,
            payload.mode,
            chat_id=payload.chat_id,
        )
    except DesktopOfflineError:
        raise HTTPException(status_code=409, detail=t("echo.be.desktop.device_offline", lang))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=t("echo.be.desktop.invalid_mode", lang, mode=payload.mode),
        )

    merged = _merge_device_view(dev, live)
    await _broadcast_wm(safe_uid, merged, "mode_changed")
    return {"device": merged}


@router.patch("/devices/{device_id}/clipboard")
async def update_desktop_clipboard(
    device_id: str,
    payload: UpdateDesktopClipboardRequest,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.get_desktop_device(device_id)
    if not dev or int(dev.get("revoked_at") or 0) != 0:
        raise HTTPException(
            status_code=404,
            detail=t("echo.be.desktop.device_not_found", lang),
        )

    try:
        live = await get_desktop_hub().set_clipboard_enabled(
            safe_uid,
            device_id,
            payload.enabled,
        )
    except DesktopOfflineError:
        raise HTTPException(
            status_code=409,
            detail=t("echo.be.desktop.device_offline", lang),
        )
    except DesktopAccessDeniedError:
        raise HTTPException(
            status_code=423,
            detail=t("echo.be.desktop.private_mode", lang),
        )

    merged = _merge_device_view(dev, live)
    await _broadcast_wm(safe_uid, merged, "clipboard_changed")
    return {"device": merged}


@router.patch("/devices/{device_id}/monitor")
async def select_desktop_monitor(
    device_id: str,
    payload: SelectDesktopMonitorRequest,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.get_desktop_device(device_id)
    if not dev or int(dev.get("revoked_at") or 0) != 0:
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.device_not_found", lang))

    try:
        live = await get_desktop_hub().select_monitor(safe_uid, device_id, payload.monitor_id)
    except DesktopOfflineError:
        raise HTTPException(status_code=409, detail=t("echo.be.desktop.device_offline", lang))
    except DesktopInvalidMonitorError:
        raise HTTPException(status_code=400, detail=t("echo.be.desktop.invalid_monitor", lang))

    merged = _merge_device_view(dev, live)
    await _broadcast_wm(safe_uid, merged, "monitor_changed")
    return {"device": merged}


@router.get("/client/info")
async def get_desktop_client_info(user=Depends(get_echo_verified_user)):
    return _compute_client_info()


@router.get("/client/download")
async def download_desktop_client(request: Request, user=Depends(get_echo_verified_user)):
    lang = resolve_api_lang(request, user)
    installer_path = _resolve_installer_path()
    if installer_path is None:
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.installer_unavailable", lang))

    info = _compute_client_info()
    return FileResponse(
        str(installer_path),
        media_type="application/octet-stream",
        filename=DESKTOP_INSTALLER_FILENAME,
        headers={"X-Checksum-SHA256": info.get("sha256") or ""},
    )


@router.post("/client/bundle")
async def create_desktop_client_bundle(
    payload: CreateClientBundleRequest,
    request: Request,
    user=Depends(get_echo_verified_user),
):
    safe_uid = sanitize_echo_id(user.id)
    lang = resolve_api_lang(request, user)
    installer_path = _resolve_installer_path()
    if installer_path is None:
        raise HTTPException(status_code=404, detail=t("echo.be.desktop.installer_unavailable", lang))

    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    if payload.device_id:
        existing = sm.get_desktop_device(payload.device_id)
        if not existing or int(existing.get("revoked_at") or 0) != 0:
            raise HTTPException(status_code=404, detail=t("echo.be.desktop.device_not_found", lang))

    try:
        res = sm.create_desktop_device_pairing(payload.name, device_id=payload.device_id)
    except ValueError:
        raise HTTPException(status_code=400, detail=t("echo.be.desktop.invalid_name", lang))

    ws_url, exchange_url = _build_server_urls(request)
    pairing_payload = {
        "version": 1,
        "ws_url": ws_url,
        "exchange_url": exchange_url,
        "pairing_code": res["pairing_code"],
        "device_id": res["device_id"],
        "device_name": res["name"],
        "expires_at": res["expires_at"],
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zip_obj:
        zip_obj.write(
            str(installer_path),
            arcname=DESKTOP_INSTALLER_FILENAME,
            compress_type=zipfile.ZIP_STORED,
        )
        zip_obj.writestr(
            "echo-pairing.json",
            json.dumps(pairing_payload, indent=2),
            compress_type=zipfile.ZIP_DEFLATED,
        )

    dev = sm.get_desktop_device(res["device_id"])
    if dev:
        await _broadcast_wm(safe_uid, _merge_device_view(dev, None), "paired_pending")

    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="EchoDesktopAgent-Bundle.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/agent/exchange")
async def exchange_desktop_agent_pairing(payload: AgentExchangeRequest, request: Request):
    lang = resolve_api_lang(request, None)
    parsed = parse_desktop_prefixed_secret(payload.pairing_code, DESKTOP_PAIRING_PREFIX)
    if not parsed:
        raise HTTPException(status_code=401, detail=t("echo.be.desktop.invalid_pairing_code", lang))

    safe_uid = parsed[0]
    exchanged = EchoStateManager(user_id=safe_uid, chat_id=None).exchange_desktop_pairing_code(
        payload.pairing_code,
        payload.os_info,
    )
    if not exchanged:
        raise HTTPException(status_code=401, detail=t("echo.be.desktop.invalid_pairing_code", lang))

    ws_url, _ = _build_server_urls(request)
    return {**exchanged, "ws_url": ws_url}


@router.get("/agent/download")
async def download_desktop_agent_update(request: Request):
    auth_header = (request.headers.get("authorization") or "").strip()
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing agent bearer token")
    token = auth_header[7:].strip()
    parsed = parse_desktop_prefixed_secret(token, DESKTOP_TOKEN_PREFIX)
    if not parsed:
        raise HTTPException(status_code=401, detail="Invalid agent token")
    safe_uid = parsed[0]
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.verify_desktop_device_token(token)
    if not dev:
        raise HTTPException(status_code=401, detail="Invalid or revoked agent token")

    installer_path = _resolve_installer_path()
    if installer_path is None:
        raise HTTPException(status_code=404, detail="Installer unavailable")

    info = _compute_client_info()
    return FileResponse(
        str(installer_path),
        media_type="application/octet-stream",
        filename=DESKTOP_INSTALLER_FILENAME,
        headers={
            "X-Checksum-SHA256": info.get("sha256") or "",
            "X-Agent-Version": str(info.get("version") or ""),
        },
    )


@router.websocket("/agent/connect")
async def ws_desktop_agent_connect(websocket: WebSocket):
    await websocket.accept()
    try:
        raw_hello = await asyncio.wait_for(
            websocket.receive_text(),
            timeout=DESKTOP_HANDSHAKE_TIMEOUT_SEC,
        )
        hello = json.loads(raw_hello)
    except Exception:
        try:
            await websocket.close(code=4001)
        except Exception:
            pass
        return

    if not isinstance(hello, dict) or hello.get("type") != "hello":
        try:
            await websocket.close(code=4001)
        except Exception:
            pass
        return

    token = str(hello.get("token") or "")
    parsed = parse_desktop_prefixed_secret(token, DESKTOP_TOKEN_PREFIX)
    if not parsed:
        try:
            await websocket.close(code=4001)
        except Exception:
            pass
        return

    safe_uid = parsed[0]
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.verify_desktop_device_token(token)
    if not dev:
        try:
            await websocket.close(code=4001)
        except Exception:
            pass
        return

    device_id = dev["device_id"]
    os_info = str(hello.get("os") or "")[:128]
    sm.touch_desktop_device(device_id, os_info=os_info)

    hub = get_desktop_hub()
    session = await hub.register_agent(
        safe_uid,
        device_id,
        dev["name"],
        os_info or dev.get("os_info", ""),
        websocket,
        monitors=hello.get("monitors"),
        encoders=hello.get("encoders"),
        agent_version=str(hello.get("agent_version") or "")[:32],
    )

    client_info = _compute_client_info()
    await hub.send_agent_json(
        session,
        {
            "type": "ready",
            "device_id": device_id,
            "mode": session.mode,
            "monitor_id": session.monitor_id,
            "heartbeat_sec": DESKTOP_HEARTBEAT_SEC,
            "latest_agent_version": str(client_info.get("version") or "") if client_info.get("available") else "",
            "latest_agent_sha256": str(client_info.get("sha256") or "") if client_info.get("available") else "",
        },
    )
    await _broadcast_wm(safe_uid, _merge_device_view(dev, session.to_live_dict()), "connected")

    last_touch_mono = time.monotonic()

    async def _heartbeat_loop() -> None:
        nonlocal last_touch_mono
        while True:
            await asyncio.sleep(DESKTOP_HEARTBEAT_SEC)
            await hub.send_agent_json(session, {"type": "ping", "ts": int(time.time())})
            now_mono = time.monotonic()
            if (now_mono - last_touch_mono) >= DESKTOP_TOUCH_INTERVAL_SEC:
                try:
                    sm.touch_desktop_device(device_id)
                    last_touch_mono = now_mono
                except Exception:
                    pass

    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        while True:
            frame = await websocket.receive()
            if frame.get("type") == "websocket.disconnect":
                break
            if frame.get("bytes") is not None:
                await hub.handle_agent_binary(session, frame["bytes"])
            elif frame.get("text") is not None:
                try:
                    msg = json.loads(frame["text"])
                except Exception:
                    continue
                if isinstance(msg, dict):
                    sync_live = await hub.handle_agent_message(session, msg)
                    if sync_live is not None:
                        ws_action = "remote_sync" if msg.get("source") == "remote" else "state_sync"
                        await _broadcast_wm(safe_uid, _merge_device_view(dev, sync_live), ws_action)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("desktop agent ws loop ended (%s): %s", device_id, exc)
    finally:
        hb_task.cancel()
        try:
            await hb_task
        except (asyncio.CancelledError, Exception):
            pass
        offline_live = await hub.unregister_agent(safe_uid, device_id, ws=websocket)
        try:
            sm.touch_desktop_device(device_id)
        except Exception:
            pass
        if offline_live is not None:
            await _broadcast_wm(safe_uid, _merge_device_view(dev, offline_live), "disconnected")


@router.websocket("/{device_id}/stream")
async def ws_desktop_video_stream(websocket: WebSocket, device_id: str):
    auth_res = await authenticate_echo_websocket(websocket)
    if auth_res is None:
        return
    user, raw_cid = auth_res
    safe_uid = sanitize_echo_id(user.id)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.get_desktop_device(device_id)
    if not dev or int(dev.get("revoked_at") or 0) != 0:
        await websocket.close(code=4004)
        return

    sub_id = raw_cid or uuid.uuid4().hex
    hub = get_desktop_hub()
    try:
        await hub.subscribe_video(safe_uid, device_id, sub_id, websocket)
    except DesktopAccessDeniedError as err:
        await websocket.close(code=4023, reason=err.error_code)
        return
    except DesktopOfflineError:
        await websocket.close(code=4009)
        return

    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
            except Exception:
                continue
            if isinstance(msg, dict):
                await hub.forward_ui_input(safe_uid, device_id, msg)
    except (WebSocketDisconnect, DesktopOfflineError):
        pass
    except Exception as exc:
        log.debug("desktop stream ws ended (%s): %s", device_id, exc)
    finally:
        await hub.unsubscribe_video(safe_uid, device_id, sub_id)


@router.websocket("/{device_id}/audio")
async def ws_desktop_audio_stream(websocket: WebSocket, device_id: str):
    auth_res = await authenticate_echo_websocket(websocket)
    if auth_res is None:
        return
    user, raw_cid = auth_res
    safe_uid = sanitize_echo_id(user.id)
    sm = EchoStateManager(user_id=safe_uid, chat_id=None)
    dev = sm.get_desktop_device(device_id)
    if not dev or int(dev.get("revoked_at") or 0) != 0:
        await websocket.close(code=4004)
        return

    sub_id = raw_cid or uuid.uuid4().hex
    hub = get_desktop_hub()
    try:
        await hub.subscribe_audio(safe_uid, device_id, sub_id, websocket)
    except DesktopAccessDeniedError as err:
        await websocket.close(code=4023, reason=err.error_code)
        return
    except DesktopOfflineError:
        await websocket.close(code=4009)
        return

    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("desktop audio ws ended (%s): %s", device_id, exc)
    finally:
        await hub.unsubscribe_audio(safe_uid, device_id, sub_id)
