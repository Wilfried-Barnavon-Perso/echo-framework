# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Pure ASGI Middlewares & SPA Static Serving
author: Wilfried BARNAVON
version: 7.0.0.2
description: Chaîne middlewares Pure ASGI (zéro BaseHTTPMiddleware, zéro Redis/StarSessions) et SPAStaticFiles (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Remplacement du secret de session statique echo-dev-session par secrets.token_urlsafe(32).
# 7.0.0.1: Lot V7-09 — Création middlewares.py et SPAStaticFiles (Cache-Control no-store SW/version.json).

from __future__ import annotations

import logging
import mimetypes
import os
import secrets
import time
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from echo_server import env
from echo_server.constants import AUTH, SECURITY_HEADERS, STATIC_MIME_TYPES

log = logging.getLogger(__name__)

_PROBE_PATHS = frozenset({"/health", "/ready", "/health/db"})
_NO_STORE_SUFFIXES = ("service-worker.js", "version.json")
_EXCLUDED_AUDIT_PREFIXES = ("/api/v1/auths", "/oauth/")

for _ext, _mime in STATIC_MIME_TYPES.items():
    mimetypes.add_type(_mime, _ext)

__all__ = [
    "set_security_headers",
    "AuditLoggingMiddleware",
    "AppHTTPMiddleware",
    "CORSStaticFiles",
    "SPAStaticFiles",
    "install_middlewares",
]


def set_security_headers() -> list[tuple[bytes, bytes]]:
    """Retourne les en-têtes de sécurité HTTP normalisés au format ASGI brut."""
    return [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in SECURITY_HEADERS.items()]


_SECURITY_HEADERS_RAW = set_security_headers()


class AppHTTPMiddleware:
    """Middleware Pure ASGI : extraction token, court-circuit sondes, X-Process-Time et security headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/watch":
            resp = RedirectResponse(url="/", status_code=302)
            await resp(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        if path in _PROBE_PATHS:
            start = time.perf_counter()

            async def _probe_send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    hdrs = list(message.get("headers") or [])
                    elapsed_ms = f"{(time.perf_counter() - start) * 1000.0:.2f}"
                    hdrs.append((b"x-process-time", elapsed_ms.encode("latin-1")))
                    hdrs.extend(_SECURITY_HEADERS_RAW)
                    message["headers"] = hdrs
                await send(message)

            await self.app(scope, receive, _probe_send)
            return

        raw_headers = {k.lower(): v for k, v in (scope.get("headers") or ())}
        auth_val = raw_headers.get(b"authorization", b"").decode("latin-1", "ignore")
        if auth_val.lower().startswith("bearer "):
            state["token"] = auth_val[7:].strip()
        else:
            api_hdr_key = env.CUSTOM_API_KEY_HEADER.encode("latin-1")
            api_val = raw_headers.get(api_hdr_key, b"").decode("latin-1", "ignore").strip()
            if api_val:
                state["token"] = api_val
            else:
                cookie_hdr = raw_headers.get(b"cookie", b"").decode("latin-1", "ignore")
                token_prefix = f"{AUTH.cookie_name}="
                for part in cookie_hdr.split(";"):
                    item = part.strip()
                    if item.startswith(token_prefix):
                        state["token"] = item[len(token_prefix):].strip()
                        break

        start = time.perf_counter()

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                hdrs = list(message.get("headers") or [])
                elapsed_ms = f"{(time.perf_counter() - start) * 1000.0:.2f}"
                hdrs.append((b"x-process-time", elapsed_ms.encode("latin-1")))
                existing_keys = {k.lower() for k, _ in hdrs}
                for hk, hv in _SECURITY_HEADERS_RAW:
                    if hk not in existing_keys:
                        hdrs.append((hk, hv))
                message["headers"] = hdrs
            await send(message)

        await self.app(scope, receive, _send_with_headers)


class AuditLoggingMiddleware:
    """Journalisation d'audit fichier Pure ASGI (désactivée par défaut si AUDIT_LOG_LEVEL=NONE)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in _PROBE_PATHS or path.startswith(_EXCLUDED_AUDIT_PREFIXES):
            await self.app(scope, receive, send)
            return
        status_code = 0

        async def _capture_send(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 0))
            await send(message)

        try:
            await self.app(scope, receive, _capture_send)
        finally:
            log.info("[AUDIT] %s %s -> %s", scope.get("method", ""), path, status_code)


class CORSStaticFiles(StaticFiles):
    """StaticFiles ajoutant les en-têtes CORS et COEP requis pour Pyodide/WASM."""

    async def get_response(self, path: str, scope: Scope) -> Any:
        response = await super().get_response(path, scope)
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
        return response


class SPAStaticFiles(StaticFiles):
    """StaticFiles SPA avec 404 strict sur .js absent et Cache-Control: no-store sur SW/version.json."""

    @staticmethod
    def _apply_cache_headers(path: str, response: Any) -> Any:
        low = path.lower().replace("\\", "/")
        if any(low.endswith(suffix) for suffix in _NO_STORE_SUFFIXES):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        elif low.endswith(".html") or low in ("", "/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    async def get_response(self, path: str, scope: Scope) -> Any:
        try:
            response = await super().get_response(path, scope)
            return self._apply_cache_headers(path, response)
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                low = path.lower()
                if low.endswith((".js", ".mjs", ".css", ".map", ".wasm")):
                    raise
                response = await super().get_response("index.html", scope)
                return self._apply_cache_headers("index.html", response)
            raise


def install_middlewares(app: FastAPI) -> None:
    """Empile les middlewares Pure ASGI dans l'ordre exact normatif D3 §2.1.4."""
    if env.AUDIT_LOG_LEVEL != "NONE":
        app.add_middleware(AuditLoggingMiddleware)

    if env.ENABLE_COMPRESSION_MIDDLEWARE:
        try:
            from starlette_compress import CompressMiddleware  # type: ignore

            app.add_middleware(CompressMiddleware)
        except ImportError:
            from starlette.middleware.gzip import GZipMiddleware

            app.add_middleware(GZipMiddleware, minimum_size=1024)

    app.add_middleware(AppHTTPMiddleware)

    origins = env.CORS_ALLOW_ORIGIN
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=(origins != ["*"]),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    session_secret = (
        os.getenv("WEBUI_SECRET_KEY", env.WEBUI_SECRET_KEY).strip()
        or secrets.token_urlsafe(32)
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret,
        session_cookie=AUTH.session_cookie_name,
        same_site=env.WEBUI_SESSION_COOKIE_SAME_SITE,
        https_only=env.WEBUI_SESSION_COOKIE_SECURE,
    )
