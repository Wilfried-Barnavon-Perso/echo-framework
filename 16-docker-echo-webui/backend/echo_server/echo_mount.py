# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Sovereign Routers, Inference & LAN WS Relay Mount
author: Wilfried BARNAVON
version: 7.0.0.2
description: Montage des 18 routeurs /echo/v1/* (19 préfixes), echo_audio, routes modèles/inférence/tâches et relais LAN /ws/edge-embed (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-16 — Garde HTTP 400 (model vide) et HTTP 503 (ECHO_TURN_PIPE absent) en JSON propre sur /api/chat/completions et /api/message.
# 7.0.0.1: Lot V7-10 — Création de echo_mount.py (19 montages souverains, echo_audio, inférence, tâches, WS /ws/edge-embed).

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlencode

from echo_audio import register_echo_audio_routes
from echo_host_store import HostModels
from echo_turn_engine import execute_chat_action, get_turn_registry, run_chat_completion_internal
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, RedirectResponse, Response

from echo_server import env
from echo_server.auth import get_admin_user, get_verified_user
from echo_server.constants import ERROR_MESSAGES, PROFILE_IMAGE_ALLOWED_MIME_TYPES
from echo_server.echo.routers import (
    assets as echo_assets_router,
    channels_echo as echo_channels_router,
    chat_actions as echo_chat_actions_router,
    codex as echo_codex_router,
    cognition as echo_cognition_router,
    desktop as echo_desktop_router,
    embeds as echo_embeds_router,
    i18n as echo_i18n_router,
    llm_auth as echo_llm_auth_router,
    meta_artifacts as echo_meta_artifacts_router,
    models_admin as echo_models_admin_router,
    pricing as echo_pricing_router,
    side_chat as echo_side_chat_router,
    skills as echo_skills_router,
    telemetry as echo_telemetry_router,
    terminals as echo_terminals_router,
    vault as echo_vault_router,
    wm as echo_wm_router,
)
from echo_server.models_registry import get_all_base_models, get_all_models, unload_model

log = logging.getLogger(__name__)

__all__ = ["ECHO_ROUTER_MOUNTS", "mount_echo_and_inference_routes"]

ECHO_ROUTER_MOUNTS: tuple[tuple[Any, str, list[str]], ...] = (
    (echo_skills_router.router, "/echo/v1/skills", ["echo-skills"]),
    (echo_skills_router.router, "/api/v1/skills", ["skills"]),
    (echo_meta_artifacts_router.router, "/echo/v1/meta-artifacts", ["echo-meta-artifacts"]),
    (echo_wm_router.router, "/echo/v1/wm", ["echo-wm"]),
    (echo_cognition_router.router, "/echo/v1/cognition", ["echo-cognition"]),
    (echo_codex_router.router, "/echo/v1/codex", ["echo-codex"]),
    (echo_vault_router.router, "/echo/v1/vault", ["echo-vault"]),
    (echo_embeds_router.router, "/echo/v1/embeds", ["echo-embeds"]),
    (echo_llm_auth_router.router, "/echo/v1/llm-auth", ["echo-llm-auth"]),
    (echo_chat_actions_router.router, "/echo/v1/chats", ["echo-chats"]),
    (echo_terminals_router.router, "/echo/v1/terminals", ["echo-terminals"]),
    (echo_channels_router.router, "/echo/v1/channels", ["echo-channels"]),
    (echo_i18n_router.router, "/echo/v1/i18n", ["echo-i18n"]),
    (echo_desktop_router.router, "/echo/v1/desktop", ["echo-desktop"]),
    (echo_assets_router.router, "/echo/v1/assets", ["echo-assets"]),
    (echo_models_admin_router.router, "/echo/v1/admin/models", ["echo-admin-models"]),
    (echo_telemetry_router.router, "/echo/v1/admin/telemetry", ["echo-admin-telemetry"]),
    (echo_pricing_router.router, "/echo/v1/pricing", ["echo-pricing"]),
    (echo_side_chat_router.router, "/echo/v1/side-chat", ["echo-side-chat"]),
)


def _mount_model_routes(app: FastAPI) -> None:
    @app.get("/api/models")
    @app.get("/api/v1/models")
    async def list_models(
        request: Request,
        refresh: bool = False,
        chat_id: str | None = None,
        user: Any = Depends(get_verified_user),
    ) -> dict[str, Any]:
        return {"data": await get_all_models(request, user=user, refresh=refresh)}

    @app.get("/api/models/base")
    async def list_base_models(request: Request, user: Any = Depends(get_admin_user)) -> dict[str, Any]:
        return {"data": await get_all_base_models(request, user=user)}

    @app.post("/api/models/unload")
    async def post_unload_model(
        request: Request,
        payload: dict[str, Any],
        user: Any = Depends(get_admin_user),
    ) -> dict[str, Any]:
        return await unload_model(request, str(payload.get("model") or payload.get("id") or ""))

    @app.get("/api/v1/models/model/profile/image")
    async def get_model_profile_image(id: str, user: Any = Depends(get_verified_user)) -> Response:
        rec = await HostModels.get_model_by_id(id)
        meta = getattr(rec, "meta", None) if rec is not None else None
        img = str((meta.get("profile_image_url") if isinstance(meta, dict) else getattr(meta, "profile_image_url", "")) or "")
        if img.startswith("data:"):
            mime = img[5:].split(";", 1)[0].split(",", 1)[0].strip().lower()
            if mime in PROFILE_IMAGE_ALLOWED_MIME_TYPES:
                return RedirectResponse(url=img)
        if img.startswith(("http://", "https://", "/api/v1/files/")):
            return RedirectResponse(url=img)
        fallback = env.STATIC_DIR / "favicon.png"
        if fallback.is_file():
            return FileResponse(fallback, media_type="image/png")
        return RedirectResponse(url="/static/favicon.png")


async def _dispatch_completion(request: Request, payload: dict[str, Any], user: Any) -> Any:
    if not str(payload.get("model") or "").strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No model configured.")
    handler = getattr(request.app.state, "CHAT_COMPLETION_HANDLER", run_chat_completion_internal)
    try:
        return await handler(request, payload, user=user)
    except RuntimeError as exc:
        if "ECHO_TURN_PIPE" in str(exc):
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        raise


def _mount_inference_and_task_routes(app: FastAPI) -> None:
    @app.post("/api/chat/completions")
    @app.post("/api/v1/chat/completions")
    async def post_chat_completions(
        request: Request,
        form_data: dict[str, Any],
        user: Any = Depends(get_verified_user),
    ) -> Any:
        return await _dispatch_completion(request, form_data, user)

    @app.post("/api/message/count_tokens")
    @app.post("/api/v1/messages/count_tokens")
    async def post_count_tokens(
        payload: dict[str, Any],
        user: Any = Depends(get_verified_user),
    ) -> dict[str, int]:
        text = str(payload.get("text") or payload.get("content") or "")
        return {"count": max(0, (len(text) + 3) // 4)}

    @app.post("/api/message")
    @app.post("/api/v1/messages")
    async def post_message(
        request: Request,
        payload: dict[str, Any],
        user: Any = Depends(get_verified_user),
    ) -> Any:
        return await _dispatch_completion(request, payload, user)

    @app.post("/api/chat/completed")
    async def post_chat_completed(
        payload: dict[str, Any],
        user: Any = Depends(get_verified_user),
    ) -> dict[str, Any]:
        return {"status": True, **payload}

    @app.post("/api/chat/actions/{action_id}")
    async def post_chat_action(
        action_id: str,
        request: Request,
        payload: dict[str, Any],
        user: Any = Depends(get_verified_user),
    ) -> Any:
        return await execute_chat_action(request, action_id, payload, user=user)

    @app.post("/api/tasks/stop/{task_id}")
    async def post_stop_task(task_id: str, user: Any = Depends(get_admin_user)) -> dict[str, bool]:
        reg = get_turn_registry()
        stopper = getattr(reg, "stop_task", None)
        stopped = await stopper(task_id) if callable(stopper) else False
        if not stopped:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)
        return {"status": True}

    @app.get("/api/tasks/chat/{chat_id:path}/")
    @app.get("/api/tasks/chat/{chat_id:path}")
    async def get_chat_tasks(chat_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
        reg = get_turn_registry()
        getter = getattr(reg, "get_chat_task_ids", None)
        task_ids = getter(chat_id) if callable(getter) else []
        return {"task_ids": list(task_ids or [])}

    @app.post("/api/tasks/chat/{chat_id:path}/resume")
    async def post_resume_chat_tasks(chat_id: str, user: Any = Depends(get_verified_user)) -> dict[str, bool]:
        return {"status": True}

    @app.post("/api/tasks/chat/{chat_id:path}/stop")
    async def post_stop_chat_tasks(chat_id: str, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
        count = await get_turn_registry().stop_item_tasks(chat_id)
        return {"status": True, "stopped": count}


def _mount_edge_embed_ws_relay(app: FastAPI) -> None:
    @app.websocket("/ws/edge-embed")
    async def ws_edge_embed_relay(websocket: WebSocket) -> None:
        await websocket.accept()
        query = urlencode(list(websocket.query_params.multi_items()))
        target_url = env.ECHO_EMBEDDING_WS_URL
        if query:
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}{query}"

        try:
            import aiohttp

            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(target_url, timeout=10.0) as upstream:
                    async def _c2u() -> None:
                        while True:
                            msg = await websocket.receive()
                            if msg["type"] == "websocket.disconnect":
                                await upstream.close()
                                break
                            if msg.get("text") is not None:
                                await upstream.send_str(msg["text"])
                            elif msg.get("bytes") is not None:
                                await upstream.send_bytes(msg["bytes"])

                    async def _u2c() -> None:
                        async for umsg in upstream:
                            if umsg.type == aiohttp.WSMsgType.TEXT:
                                await websocket.send_text(umsg.data)
                            elif umsg.type == aiohttp.WSMsgType.BINARY:
                                await websocket.send_bytes(umsg.data)
                            elif umsg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                                break

                    tasks = [asyncio.create_task(_c2u()), asyncio.create_task(_u2c())]
                    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in pending:
                        task.cancel()
        except WebSocketDisconnect:
            return
        except Exception as exc:
            log.debug("[ECHO-MOUNT] Relais LAN /ws/edge-embed indisponible (%s): %s", target_url, exc)
            try:
                await websocket.close(code=1011, reason="Embedding relay unavailable")
            except Exception:
                pass


def mount_echo_and_inference_routes(app: FastAPI) -> None:
    """Monte les 18 routeurs /echo/v1/* (19 préfixes), echo_audio, modèles/inférence/tâches et /ws/edge-embed."""
    for router_obj, prefix, tags in ECHO_ROUTER_MOUNTS:
        app.include_router(router_obj, prefix=prefix, tags=tags)
    register_echo_audio_routes(app)
    _mount_model_routes(app)
    _mount_inference_and_task_routes(app)
    _mount_edge_embed_ws_relay(app)
