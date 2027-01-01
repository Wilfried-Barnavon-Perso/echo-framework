# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Sovereign FastAPI/ASGI Application
author: Wilfried BARNAVON
version: 7.0.0.3
description: Point d'entrée ASGI souverain echo_server (lifespan, scheduler, HostRuntime, statiques, 18 routeurs /api/v1/* et 19 montages /echo/v1/*, Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.3: Lot V7-16 — Résolution /static/{asset_path} avec repli build/static, branding logo-echo et custom.css 200 (zéro 404/MIME JSON).
# 7.0.0.2: Lot V7-10 — Montage des 14 routeurs SD3.2b, echo_mount (18 routeurs /echo/v1/*, echo_audio, inférence, WS /ws/edge-embed), démarrage scheduler_worker_loop et alignement signature _emit_wm_event.
# 7.0.0.1: Lot V7-09 — Création de app.py (lifespan WAL, GET|HEAD /health, /api/version, /api/config, HostRuntime, routeurs auths/sessions/mfa/users).

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from echo_server.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()

from echo_host_store import (  # noqa: E402
    HostRuntime,
    HostUsers,
    ensure_webui_db_schema,
    resolve_upload_dir,
)
import echo_http  # noqa: E402
from echo_scheduler import (  # noqa: E402
    RecurrenceEvaluationTimeout,
    resolve_model_defaults,
    scheduler_worker_loop,
)
from echo_turn_engine import get_turn_registry, run_chat_completion_internal  # noqa: E402
from echo_window_manager import get_window_manager  # noqa: E402

from echo_server import env  # noqa: E402
from echo_server.auth import (  # noqa: E402
    create_token,
    decode_token,
    get_admin_user,
    get_optional_user,
    get_verified_user,
    is_valid_token,
)
from echo_server.config import build_public_config, initialize_runtime_config  # noqa: E402
from echo_server.constants import ERROR_MESSAGES  # noqa: E402
from echo_server.echo.storage import EchoStorageProvider  # noqa: E402
from echo_server.echo_mount import mount_echo_and_inference_routes  # noqa: E402
from echo_server.middlewares import CORSStaticFiles, SPAStaticFiles, install_middlewares  # noqa: E402
from echo_server.models_registry import get_all_models  # noqa: E402
from echo_server.routers import (  # noqa: E402
    audio_router,
    auths_router,
    automations_router,
    calendars_router,
    chats_router,
    configs_router,
    files_router,
    folders_router,
    functions_router,
    mfa_router,
    notifications_router,
    prompts_router,
    search_router,
    sessions_router,
    tasks_router,
    tools_router,
    users_router,
    utils_router,
)
from echo_server.telemetry_otel import setup_otel  # noqa: E402

log = logging.getLogger(__name__)

__all__ = [
    "create_app",
    "app",
    "lifespan",
    "initialize_runtime_config",
    "register_core_host_runtime",
]


async def _decode_and_validate_runtime_token(token: str) -> dict[str, Any] | None:
    decoded = decode_token(token)
    if not decoded:
        return None
    return decoded if await is_valid_token(token, decoded=decoded) else None


async def _emit_wm_event(event_type: str, data: Any, room: str | None = None, **kwargs: Any) -> None:
    wm = get_window_manager()
    owner_uid = str(kwargs.get("user_id") or "")
    payload = data if (event_type == "events" and isinstance(data, dict)) else {"type": event_type, "data": data}
    if room:
        chat_id = room[5:] if room.startswith("chat:") else room
        await wm.broadcast_to_chat(owner_uid, chat_id, payload)
    else:
        await wm.broadcast(owner_uid, payload)


async def _has_active_tasks_adapter(redis_or_chat_id: Any, chat_id: str | None = None) -> bool:
    return await get_turn_registry().has_active_tasks(redis_or_chat_id, chat_id)


async def _get_live_streams_adapter(redis_or_chat_id: Any, chat_id: str | None = None) -> list[dict[str, Any]]:
    return await get_turn_registry().get_live_streams_by_chat_id(redis_or_chat_id, chat_id)


async def _pending_interactions_adapter(chat_ids: list[str] | set[str]) -> set[str]:
    wm = get_window_manager()
    if hasattr(wm, "get_pending_interaction_chat_ids"):
        res = wm.get_pending_interaction_chat_ids(chat_ids)
        return await res if asyncio.iscoroutine(res) else set(res or ())
    return set()


def register_core_host_runtime(app: FastAPI) -> None:
    """Enregistre les callbacks DIP souverains dans echo_host_store.HostRuntime."""
    HostRuntime.register(
        app=app,
        static_dir=str(env.STATIC_DIR),
        upload_dir=str(resolve_upload_dir()),
        decode_and_validate_token=_decode_and_validate_runtime_token,
        create_token=create_token,
        emit_socket_event=_emit_wm_event,
        has_active_tasks=_has_active_tasks_adapter,
        get_response_streams_by_chat_id=_get_live_streams_adapter,
        get_pending_socket_interaction_chat_ids=_pending_interactions_adapter,
        get_all_models=get_all_models,
        resolve_model_defaults=resolve_model_defaults,
        link_existing_file_to_chat=EchoStorageProvider.link_existing_file_to_chat,
    )


def _prepare_tmp_uploads_dir() -> None:
    tmp_dir = env.DATA_DIR / ".tmp_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Cycle de vie ASGI souverain (SQLite WAL, config, HostRuntime, OTel, shutdown propre)."""
    app.state.startup_complete = False
    loop = asyncio.get_running_loop()
    app.state.main_loop = loop
    executor: ThreadPoolExecutor | None = None

    if env.THREAD_POOL_SIZE > 0:
        import anyio.to_thread

        anyio.to_thread.current_default_thread_limiter().total_tokens = env.THREAD_POOL_SIZE
        executor = ThreadPoolExecutor(max_workers=env.THREAD_POOL_SIZE, thread_name_prefix="echo-worker")
        loop.set_default_executor(executor)

    if env.WEBUI_AUTH and not os.getenv("WEBUI_SECRET_KEY", env.WEBUI_SECRET_KEY).strip():
        raise RuntimeError("WEBUI_SECRET_KEY is required when WEBUI_AUTH=true.")

    ensure_webui_db_schema()
    _prepare_tmp_uploads_dir()
    app.state.redis = None
    app.state.MODELS = {}
    app.state.CHAT_COMPLETION_HANDLER = run_chat_completion_internal

    await initialize_runtime_config(app)
    register_core_host_runtime(app)
    setup_otel(app)

    scheduler_task: asyncio.Task[Any] | None = None
    if os.getenv("ECHO_DISABLE_SCHEDULER", "").strip().lower() not in ("1", "true", "yes"):
        scheduler_task = asyncio.create_task(scheduler_worker_loop(app))
    app.state.scheduler_worker_loop = scheduler_task

    app.state.startup_complete = True
    try:
        yield
    finally:
        app.state.startup_complete = False
        if scheduler_task is not None and not scheduler_task.done():
            scheduler_task.cancel()
            try:
                await scheduler_task
            except (asyncio.CancelledError, Exception):
                pass
        close_fn = getattr(echo_http, "close_internal_http_clients", None)
        if callable(close_fn):
            try:
                res = close_fn()
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                log.debug("[ECHO-APP] Fermeture pool HTTP ignorée: %s", exc)
        if executor is not None:
            executor.shutdown(wait=False)


def _register_core_routes(app: FastAPI) -> None:
    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health() -> dict[str, bool]:
        return {"status": True}

    @app.get("/ready")
    async def ready(request: Request) -> JSONResponse:
        if not getattr(request.app.state, "startup_complete", False):
            return JSONResponse({"detail": "Startup not complete"}, status_code=503)
        return JSONResponse({"status": True})

    @app.get("/health/db")
    async def health_db() -> JSONResponse:
        try:
            await HostUsers.has_users()
            return JSONResponse({"status": True})
        except Exception as exc:
            log.error("[ECHO-APP] Erreur sonde /health/db: %s", exc)
            return JSONResponse({"status": False, "detail": "Database not ready"}, status_code=500)

    @app.get("/api/version")
    async def get_version() -> dict[str, str]:
        ui_ver = env.UI_VERSION
        return {
            "version": ui_ver,
            "ui_version": ui_ver,
            "echo_version": env.ECHO_STACK_VERSION or ui_ver,
            "deployment_id": env.DEPLOYMENT_ID,
        }

    @app.get("/api/version/updates")
    async def get_version_updates(user: Any = Depends(get_verified_user)) -> dict[str, str]:
        return {"current": env.UI_VERSION, "latest": env.UI_VERSION}

    @app.get("/api/changelog")
    async def get_changelog() -> dict[str, Any]:
        return {env.UI_VERSION: {"date": "", "added": [], "fixed": [], "changed": []}}

    @app.get("/api/config")
    async def get_config(request: Request, user: Any = Depends(get_optional_user)) -> dict[str, Any]:
        return await build_public_config(request.app, user=user)

    @app.get("/api/usage")
    async def get_usage(request: Request, user: Any = Depends(get_verified_user)) -> dict[str, Any]:
        if not env.ENABLE_PUBLIC_ACTIVE_USERS_COUNT and getattr(user, "role", None) != "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
        model_ids = sorted(getattr(request.app.state, "MODELS", {}).keys())
        user_count = await HostUsers.get_active_user_count()
        return {"model_ids": model_ids, "user_count": user_count}

    @app.api_route("/manifest.json", methods=["GET", "HEAD"])
    async def manifest() -> dict[str, Any]:
        return {"name": env.WEBUI_NAME, "short_name": env.WEBUI_NAME, "display": "standalone", "start_url": "/"}

    @app.get("/opensearch.xml")
    async def opensearch() -> Response:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
            f"<ShortName>{env.WEBUI_NAME}</ShortName></OpenSearchDescription>"
        )
        return PlainTextResponse(content=xml, media_type="application/opensearchdescription+xml")

    @app.api_route("/favicon.png", methods=["GET", "HEAD"])
    async def favicon() -> Response:
        target = env.STATIC_DIR / "favicon.png"
        if target.is_file():
            return FileResponse(target, media_type="image/png")
        return Response(status_code=status.HTTP_404_NOT_FOUND)

    @app.api_route("/user.png", methods=["GET", "HEAD"])
    async def user_avatar() -> Response:
        target = env.STATIC_DIR / "user.png"
        if target.is_file():
            return FileResponse(target, media_type="image/png")
        return Response(status_code=status.HTTP_404_NOT_FOUND)

    @app.get("/cache/{path:path}")
    async def serve_cache(path: str, user: Any = Depends(get_verified_user)) -> FileResponse:
        root = env.CACHE_DIR.resolve()
        candidate = (root / path).resolve()
        if not str(candidate).startswith(str(root) + os.sep) or not candidate.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        mime = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        headers = {"X-Content-Type-Options": "nosniff"}
        if not mime.startswith(("image/", "audio/", "video/")):
            headers["Content-Disposition"] = f'attachment; filename="{candidate.name}"'
        return FileResponse(candidate, media_type=mime, headers=headers)

    @app.get("/api/tasks")
    async def list_tasks(user: Any = Depends(get_admin_user)) -> dict[str, Any]:
        reg = get_turn_registry()
        tasks = reg.list_active_tasks() if hasattr(reg, "list_active_tasks") else []
        return {"tasks": tasks}


_BRANDING_STATIC_FALLBACKS = frozenset({"splash.png", "favicon.png", "favicon.ico", "apple-touch-icon.png"})


def _resolve_static_asset(asset_path: str, eff_static: Path, eff_frontend: Path) -> Path | None:
    rel = asset_path.strip().lstrip("/\\")
    if not rel:
        return None
    for base in (eff_static, eff_frontend / "static"):
        try:
            base_resolved = base.resolve()
            candidate = (base_resolved / rel).resolve()
            if candidate.is_relative_to(base_resolved) and candidate.is_file():
                return candidate
        except OSError:
            continue
    if rel in _BRANDING_STATIC_FALLBACKS:
        repo_logo = Path(__file__).resolve().parents[3] / "_assets" / "images" / "logo-echo.png"
        for fallback in (eff_static / "favicon.png", repo_logo):
            if fallback.is_file():
                return fallback
    return None


def _mount_static_dirs(app: FastAPI, *, static_dir: Path | None = None, frontend_dir: Path | None = None) -> None:
    eff_static = static_dir or env.STATIC_DIR
    eff_frontend = frontend_dir or env.FRONTEND_BUILD_DIR

    @app.get("/static/{asset_path:path}")
    async def serve_static_asset(asset_path: str) -> Response:
        found = _resolve_static_asset(asset_path, eff_static, eff_frontend)
        if found is not None:
            mime = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
            return FileResponse(found, media_type=mime)
        if asset_path.strip().lstrip("/") == "custom.css":
            return Response(content="", media_type="text/css")
        return Response(status_code=status.HTTP_404_NOT_FOUND)

    pyodide_dir = eff_static / "pyodide"
    if pyodide_dir.is_dir():
        app.mount("/pyodide", CORSStaticFiles(directory=str(pyodide_dir)), name="pyodide")
    if eff_frontend.is_dir():
        app.mount("/", SPAStaticFiles(directory=str(eff_frontend), html=True), name="spa")


def create_app(*, static_dir: Path | None = None, frontend_dir: Path | None = None) -> FastAPI:
    """Fabrique l'instance FastAPI/ASGI souveraine ECHO V7."""
    application = FastAPI(
        title="ECHO-UI",
        docs_url="/docs" if env.ENV == "dev" else None,
        openapi_url="/openapi.json" if env.ENV == "dev" else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.startup_complete = False
    application.state.redis = None
    application.state.MODELS = {}
    application.state.CHAT_COMPLETION_HANDLER = run_chat_completion_internal

    @application.exception_handler(RecurrenceEvaluationTimeout)
    async def _handle_recurrence_timeout(request: Request, exc: RecurrenceEvaluationTimeout) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status.HTTP_400_BAD_REQUEST)

    install_middlewares(application)
    _register_core_routes(application)
    application.include_router(auths_router, prefix="/api/v1/auths", tags=["auths"])
    application.include_router(sessions_router, prefix="/api/v1/auths/sessions", tags=["sessions"])
    application.include_router(mfa_router, prefix="/api/v1/auths/mfa", tags=["mfa"])
    application.include_router(users_router, prefix="/api/v1/users", tags=["users"])
    application.include_router(chats_router, prefix="/api/v1/chats", tags=["chats"])
    application.include_router(files_router, prefix="/api/v1/files", tags=["files"])
    application.include_router(folders_router, prefix="/api/v1/folders", tags=["folders"])
    application.include_router(prompts_router, prefix="/api/v1/prompts", tags=["prompts"])
    application.include_router(tools_router, prefix="/api/v1/tools", tags=["tools"])
    application.include_router(functions_router, prefix="/api/v1/functions", tags=["functions"])
    application.include_router(configs_router, prefix="/api/v1/configs", tags=["configs"])
    application.include_router(automations_router, prefix="/api/v1/automations", tags=["automations"])
    application.include_router(calendars_router, prefix="/api/v1/calendars", tags=["calendars"])
    application.include_router(notifications_router, prefix="/api/v1/notifications", tags=["notifications"])
    application.include_router(search_router, prefix="/api/v1/search", tags=["search"])
    application.include_router(tasks_router, prefix="/api/v1/tasks", tags=["tasks"])
    application.include_router(audio_router, prefix="/api/v1/audio", tags=["audio"])
    application.include_router(utils_router, prefix="/api/v1/utils", tags=["utils"])
    mount_echo_and_inference_routes(application)
    _mount_static_dirs(application, static_dir=static_dir, frontend_dir=frontend_dir)
    return application


app = create_app()
