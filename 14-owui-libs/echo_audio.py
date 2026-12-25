# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO In-Process Audio Bridge
author: ECHO Framework
version: 6.68.0.1
description: Pont audio in-process (STT Gemini & TTS multi-moteurs normalisé).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.0.1: Support query params refresh/cache_ttl_sec et indicateur voices_from_fallback sur GET /echo/v1/audio/tts/capabilities.
# 6.67.6.1: Ajout GET /echo/v1/audio/tts/capabilities, priorité body > options > caps.default_* et StreamingResponse via synthesize_tts_stream().
# 6.59.4.2: Application prioritaire des options modèle voice et pitch résolues via EchoEngineRouter.resolve_binding() dans text_to_speech.
# 6.59.4.1: Propagation du media_type déclaré dans role_params du modèle TTS sur StreamingResponse (/speech).
# 6.52.5.1: Garde-fou EngineRoleUnavailableError (HTTP 503 /transcriptions et /speech, filtrage /models, [] sur /voices).

import os
import sys
from typing import Optional

from fastapi import APIRouter, Request, Response, UploadFile, File, Form, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse

from echo_constants import (
    ECHO_AUDIO_PREFIX,
    ECHO_AUDIO_DEFAULT_TTS_VOICE,
    ECHO_AUDIO_DEFAULT_TTS_SPEED,
    ECHO_AUDIO_DEFAULT_TTS_PITCH,
    ECHO_AUDIO_MAX_UPLOAD_SIZE,
    ECHO_USERS_ROOT,
    MODEL_HERMES,
    MODEL_PEITHO,
    sniff_audio_mime_type,
)
import echo_i18n
from echo_prompts import USR_AUDIO_TRANSCRIBE
from engines import EchoEngineRouter, EngineRoleUnavailableError

# Routeur dédié au pont audio ECHO
audio_router = APIRouter(prefix=f"{ECHO_AUDIO_PREFIX}/audio", tags=["echo_audio"])


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def _role_unavailable_response(exc: EngineRoleUnavailableError, user_id: str) -> JSONResponse:
    """Retourne un HTTP 503 explicite lorsqu'un rôle audio n'est pas configuré ou activé."""
    lang = echo_i18n.resolve_backend_lang(user_id=user_id)
    msg = echo_i18n.t("echo.be.engines.role_unavailable", lang, model=exc.logical_model_key, role=exc.role)
    return JSONResponse(
        status_code=503,
        content={"detail": msg, "error": {"message": msg, "type": "model_not_configured"}},
    )


def _is_loopback_request(request: Optional[Request]) -> bool:
    """Vérifie si la requête provient explicitement de l'hôte loopback local."""
    if request is None or request.client is None:
        return False
    host = (request.client.host or "").strip().lower()
    return host in _LOOPBACK_HOSTS


async def resolve_user_id(request: Optional[Request] = None) -> str:
    """Résout et authentifie l'identifiant utilisateur via JWT ou loopback interne OWUI."""
    if request is not None:
        token = ""
        auth_header = request.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip().strip('"')
        if not token:
            token = (request.cookies.get("token") or "").strip().strip('"')

        if token and not token.startswith("sk-"):
            try:
                from open_webui.utils.auth import decode_token, is_valid_token
                decoded = decode_token(token)
                redis_client = getattr(getattr(request.app, "state", None), "redis", None)
                if isinstance(decoded, dict) and decoded.get("id") and await is_valid_token(decoded, redis_client):
                    return str(decoded["id"])
            except ImportError:
                pass
            except Exception:
                pass

    if not _is_loopback_request(request):
        raise HTTPException(status_code=401, detail="Unauthorized")

    if request is not None:
        for header_name in ["x-openwebui-user-id", "x-webui-user", "x-user-id", "user-id"]:
            val = request.headers.get(header_name)
            if val and val.strip():
                return val.strip()

    try:
        if os.path.exists(ECHO_USERS_ROOT):
            candidates = [
                d for d in os.listdir(ECHO_USERS_ROOT)
                if os.path.isdir(os.path.join(ECHO_USERS_ROOT, d)) and not d.startswith(".")
            ]
            for candidate in candidates:
                if os.path.exists(os.path.join(ECHO_USERS_ROOT, candidate, "identity.db")):
                    return candidate
            if candidates:
                return candidates[0]
    except Exception:
        pass

    return "system"


@audio_router.post("/transcriptions")
async def transcribe_audio(
    request: Request,
    file: UploadFile = File(...),
    model: Optional[str] = Form(None),
    language: Optional[str] = Form(None),
) -> JSONResponse:
    """Endpoint STT compatible OpenAI relayé via EchoEngineRouter (MODEL_HERMES)."""
    _ = model
    audio_bytes = await file.read()
    if not audio_bytes or len(audio_bytes) < 100:
        return JSONResponse(content={"text": ""})

    if len(audio_bytes) > ECHO_AUDIO_MAX_UPLOAD_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"Fichier audio trop volumineux ({len(audio_bytes)} octets > max {ECHO_AUDIO_MAX_UPLOAD_SIZE})."
        )

    mime_type = sniff_audio_mime_type(audio_bytes)
    user_id = await resolve_user_id(request)
    lang_hint = (language or "").strip()
    stt_prompt = (
        f"{USR_AUDIO_TRANSCRIBE}\nLangue attendue de l'audio (code ISO) : {lang_hint}."
        if lang_hint else USR_AUDIO_TRANSCRIBE
    )

    try:
        transcribed_text = await EchoEngineRouter().transcribe_stt(
            user_id,
            audio_bytes,
            mime_type,
            stt_prompt,
            logical_model_key=MODEL_HERMES,
            timeout=60.0,
        )
        return JSONResponse(content={"text": transcribed_text})
    except EngineRoleUnavailableError as e:
        return _role_unavailable_response(e, user_id)
    except Exception as e:
        print(f"[ECHO Audio] Erreur transcription STT : {e}")
        # Tolérance de panne : renvoie une chaîne vide plutôt qu'un crash de l'interface vocale
        return JSONResponse(content={"text": ""})


@audio_router.post("/speech")
async def text_to_speech(request: Request) -> Response:
    """Endpoint TTS compatible OpenAI relayé via EchoEngineRouter (MODEL_PEITHO)."""
    user_id = await resolve_user_id(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON invalide.")

    text = str(body.get("input", "")).strip()
    if not text:
        return Response(content=b"", media_type="audio/mpeg")

    try:
        router = EchoEngineRouter()
        engine, tts_model_spec, tts_options = router.resolve_binding(user_id, MODEL_PEITHO)
        caps = engine.get_tts_capabilities(tts_model_spec)
        body_voice = str(body.get("voice") or "").strip()
        opt_voice = str((tts_options or {}).get("voice") or "").strip()
        cap_voice = caps.default_voice if caps is not None else ""
        voice = body_voice or opt_voice or cap_voice or ECHO_AUDIO_DEFAULT_TTS_VOICE

        speed_raw = body.get("speed") if body.get("speed") is not None else (tts_options or {}).get("speed")
        if speed_raw is not None and str(speed_raw).strip() != "":
            speed = float(speed_raw)
        elif caps is not None and caps.speed is not None:
            speed = float(caps.speed.default)
        else:
            speed = ECHO_AUDIO_DEFAULT_TTS_SPEED

        pitch_raw = (
            body.get("pitch")
            if body.get("pitch") is not None and str(body.get("pitch")).strip() != ""
            else (tts_options or {}).get("pitch")
        )
        if pitch_raw is not None and str(pitch_raw).strip() != "":
            pitch = str(pitch_raw).strip()
        elif caps is not None and caps.pitch is not None:
            pitch = f"{int(caps.pitch.default):+d}{caps.pitch.unit}"
        else:
            pitch = ECHO_AUDIO_DEFAULT_TTS_PITCH

        tts_stream = await router.synthesize_tts_stream(
            user_id,
            text,
            logical_model_key=MODEL_PEITHO,
            voice=voice,
            speed=speed,
            pitch=pitch,
        )
        return StreamingResponse(tts_stream.chunks, media_type=tts_stream.media_type)
    except EngineRoleUnavailableError as e:
        return _role_unavailable_response(e, user_id)
    except Exception as e:
        print(f"[ECHO Audio] Erreur synthèse TTS : {e}")
        raise HTTPException(status_code=502, detail=f"Erreur synthèse TTS : {e}")


@audio_router.get("/models")
async def list_audio_models(request: Request) -> JSONResponse:
    """Liste les modèles STT et TTS disponibles via EchoEngineRouter."""
    try:
        user_id = await resolve_user_id(request)
    except HTTPException:
        user_id = ""
    router = EchoEngineRouter()
    models = []
    for logical_key, model_type in ((MODEL_PEITHO, "tts"), (MODEL_HERMES, "stt")):
        try:
            eng, spec, _ = router.resolve_binding(user_id, logical_key)
        except EngineRoleUnavailableError:
            continue
        models.append(
            {
                "id": spec.id,
                "name": spec.label,
                "logical_model": logical_key,
                "engine_id": eng.spec.engine_id,
                "type": model_type,
            }
        )
    return JSONResponse(content={"models": models})


@audio_router.get("/tts/capabilities")
async def get_tts_capabilities(request: Request) -> JSONResponse:
    """Retourne les capacités déclaratives et les voix disponibles du moteur TTS actif."""
    user_id = await resolve_user_id(request)
    query = getattr(request, "query_params", None) or {}
    raw_refresh = str(query.get("refresh", "")).strip().lower()
    refresh_flag = raw_refresh in ("1", "true", "yes", "on")
    raw_ttl = query.get("cache_ttl_sec")
    ttl_val: Optional[int] = None
    if raw_ttl is not None and not isinstance(raw_ttl, bool) and str(raw_ttl).strip() != "":
        try:
            ttl_val = int(str(raw_ttl).strip())
        except (TypeError, ValueError):
            ttl_val = None

    router = EchoEngineRouter()
    try:
        engine, model_spec, options = router.resolve_binding(user_id, MODEL_PEITHO)
    except EngineRoleUnavailableError:
        return JSONResponse(
            content={
                "available": False,
                "engine_id": "",
                "engine_label": "",
                "model_id": "",
                "capabilities": None,
                "voices": [],
                "voices_from_fallback": False,
            }
        )
    caps = engine.get_tts_capabilities(model_spec)
    try:
        voices = await router.list_tts_voices(
            user_id,
            logical_model_key=MODEL_PEITHO,
            refresh=refresh_flag,
            cache_ttl_sec=ttl_val,
        )
    except Exception:
        voices = []
    return JSONResponse(
        content={
            "available": True,
            "engine_id": engine.spec.engine_id,
            "engine_label": str((options or {}).get("_engine_display_name") or engine.spec.label),
            "model_id": model_spec.id,
            "capabilities": caps.to_public_dict() if caps is not None else None,
            "voices": voices,
            "voices_from_fallback": bool(getattr(engine, "last_voices_from_fallback", False)),
        }
    )


@audio_router.get("/voices")
async def list_audio_voices(request: Request) -> JSONResponse:
    """Liste les voix TTS disponibles via EchoEngineRouter."""
    try:
        user_id = await resolve_user_id(request)
    except HTTPException:
        user_id = ""
    try:
        voices = await EchoEngineRouter().list_tts_voices(user_id, logical_model_key=MODEL_PEITHO)
    except EngineRoleUnavailableError:
        return JSONResponse(content={"voices": []})
    return JSONResponse(content={"voices": voices})


def register_echo_audio_routes() -> None:
    """Injecte de manière idempotente les routes audio in-process en tête du routeur Open WebUI."""
    try:
        if "open_webui.main" not in sys.modules:
            try:
                import open_webui.main as owui_main
            except ImportError:
                return
        else:
            import open_webui.main as owui_main

        app = getattr(owui_main, "app", None)
        if not app or not hasattr(app, "router"):
            return

        # 1. Purge idempotente des anciennes routes /echo/v1/audio
        filtered_routes = [
            r for r in app.router.routes
            if not getattr(r, "path", "").startswith(f"{ECHO_AUDIO_PREFIX}/audio")
        ]
        app.router.routes = filtered_routes

        # 2. Insertion chirurgicale en position 0 pour devancer le catch-all SPAStaticFiles
        for route in reversed(audio_router.routes):
            app.router.routes.insert(0, route)

        print("[ECHO Audio] Pont In-Process audio (STT Gemini & TTS Edge) enregistré avec succès.")
    except Exception as e:
        print(f"[ECHO Audio] Avertissement: Impossible d'enregistrer les routes audio in-process : {e}")
