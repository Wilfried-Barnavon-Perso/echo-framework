# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Public Vendor Assets Router
author: Wilfried BARNAVON
version: 7.0.0.1
description: Routeur FastAPI public pour la livraison locale des assets CDN (/echo/v1/assets).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.48.1.2: Support GET/HEAD, en-tête CORS Access-Control-Allow-Origin: *, et blocage strict HTTP 404 sans egress CDN en mode local_only.
# 6.48.1.1: Création du routeur public GET /echo/v1/assets/{asset_path:path} (cache local, rattrapage lazy, repli 302 CDN).

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse

from echo_server.echo.runtime import ensure_echo_sys_path

log = logging.getLogger(__name__)

router = APIRouter()


@router.api_route("/{asset_path:path}", methods=["GET", "HEAD"])
async def get_vendor_asset(asset_path: str):
    ensure_echo_sys_path()
    import echo_assets  # type: ignore

    spec = echo_assets.resolve_allowed_relpath(asset_path)
    if spec is None:
        raise HTTPException(status_code=404, detail="Asset not found")

    mode = echo_assets.get_assets_mode()
    local_path = echo_assets.get_local_file_path(spec.relpath)
    if local_path is None and mode != "local_only":
        local_path = await asyncio.to_thread(echo_assets.ensure_asset_file, spec.relpath)

    if local_path is not None:
        return FileResponse(
            path=str(local_path),
            media_type=echo_assets.guess_media_type(spec.relpath),
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "X-Content-Type-Options": "nosniff",
                "Access-Control-Allow-Origin": "*",
            },
        )

    if mode == "local_only":
        log.warning(
            "[ECHO-ASSETS] Asset local absent en mode local_only: '%s'",
            spec.relpath,
        )
        raise HTTPException(
            status_code=404,
            detail="Asset not available locally",
            headers={"Cache-Control": "no-store"},
        )

    log.warning(
        "[ECHO-ASSETS] Fallback 302 CDN pour '%s' -> %s",
        spec.relpath,
        spec.cdn_url,
    )
    return RedirectResponse(
        url=spec.cdn_url,
        status_code=302,
        headers={"Cache-Control": "no-store"},
    )
