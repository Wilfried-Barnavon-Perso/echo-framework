# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Audio Router (/api/v1/audio)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 6 routes REST audio (STT fast-path <= 14 MiB + ffmpeg sans pydub, TTS, models, voices) et WS /realtime (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur audio.py (délégation in-process echo_audio sans pydub).

from __future__ import annotations

import json
import os
import shutil
import tempfile
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse

from echo_server.auth import get_admin_user, get_verified_user, get_verified_user_by_token
from echo_server.config import get_runtime_config, update_runtime_config
from echo_server.echo.runtime import ensure_echo_sys_path
from echo_server.workspace_service import AUDIO_FAST_PATH_MAX_BYTES, split_audio_with_ffmpeg

router = APIRouter()


def _unlink_quiet(path: str) -> None:
    try:
        if path and os.path.isfile(path):
            os.unlink(path)
    except OSError:
        pass


@router.get("/config")
async def get_audio_config(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
    _ = user
    return {
        "tts": await get_runtime_config("audio.tts", {}),
        "stt": await get_runtime_config("audio.stt", {}),
        "realtime": {"enabled": bool(await get_runtime_config("audio.realtime.enabled", False))},
    }


@router.post("/config/update")
async def update_audio_config(
    request: Request,
    form_data: dict[str, Any],
    user: Any = Depends(get_admin_user),
) -> dict[str, Any]:
    _ = user
    updates: dict[str, Any] = {}
    if "tts" in form_data:
        updates["audio.tts"] = form_data["tts"]
    if "stt" in form_data:
        updates["audio.stt"] = form_data["stt"]
    if isinstance(form_data.get("realtime"), dict) and "enabled" in form_data["realtime"]:
        updates["audio.realtime.enabled"] = bool(form_data["realtime"]["enabled"])
    if updates:
        await update_runtime_config(updates, app=request.app)
    return await get_audio_config(user)


@router.post("/speech")
async def speech(request: Request, user: Any = Depends(get_verified_user)) -> Response:
    _ = user
    ensure_echo_sys_path()
    from echo_audio import text_to_speech

    return await text_to_speech(request)


async def _transcribe_chunked(
    request: Request,
    data: bytes,
    filename: str,
    model: str | None,
    language: str | None,
) -> JSONResponse:
    from echo_audio import transcribe_audio

    suffix = os.path.splitext(filename or "audio.mp3")[1] or ".mp3"
    fd, tmp_src = tempfile.mkstemp(prefix="echo_stt_", suffix=suffix)
    os.close(fd)
    chunk_paths: list[str] = []
    try:
        with open(tmp_src, "wb") as out:
            out.write(data)
        chunk_paths = await split_audio_with_ffmpeg(tmp_src, chunk_sec=300)
        parts: list[str] = []
        for cp in chunk_paths:
            with open(cp, "rb") as fh:
                chunk_upload = UploadFile(filename=os.path.basename(cp), file=fh)
                res = await transcribe_audio(request, file=chunk_upload, model=model, language=language)
            payload = json.loads(bytes(res.body).decode("utf-8")) if getattr(res, "body", None) else {}
            txt = str(payload.get("text") or "").strip()
            if txt:
                parts.append(txt)
        return JSONResponse(content={"text": " ".join(parts)})
    finally:
        _unlink_quiet(tmp_src)
        for cp in chunk_paths:
            if cp != tmp_src:
                shutil.rmtree(os.path.dirname(cp), ignore_errors=True)


@router.post("/transcriptions")
async def transcriptions(
    request: Request,
    file: UploadFile = File(...),
    model: str | None = Form(None),
    language: str | None = Form(None),
    user: Any = Depends(get_verified_user),
) -> JSONResponse:
    _ = user
    ensure_echo_sys_path()
    from echo_audio import transcribe_audio

    data = await file.read()
    if len(data) <= AUDIO_FAST_PATH_MAX_BYTES:
        await file.seek(0)
        return await transcribe_audio(request, file=file, model=model, language=language)
    return await _transcribe_chunked(request, data, file.filename or "audio.mp3", model, language)


@router.get("/models")
async def get_models(request: Request, user: Any = Depends(get_verified_user)) -> JSONResponse:
    _ = user
    ensure_echo_sys_path()
    from echo_audio import list_audio_models

    return await list_audio_models(request)


@router.get("/voices")
async def get_voices(request: Request, user: Any = Depends(get_verified_user)) -> JSONResponse:
    _ = user
    ensure_echo_sys_path()
    from echo_audio import list_audio_voices

    return await list_audio_voices(request)


@router.websocket("/realtime")
async def audio_realtime_ws(websocket: WebSocket) -> None:
    token = websocket.cookies.get("token") or websocket.query_params.get("token") or ""
    try:
        await get_verified_user_by_token(token)
    except Exception:
        await websocket.close(code=1008)
        return
    if not bool(await get_runtime_config("audio.realtime.enabled", False)):
        await websocket.close(code=1003)
        return
    await websocket.accept()
    try:
        while True:
            await websocket.receive()
    except WebSocketDisconnect:
        return
