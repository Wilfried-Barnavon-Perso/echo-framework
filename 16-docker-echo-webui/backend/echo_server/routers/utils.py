# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Utils Router (/api/v1/utils)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Route active admin GET /db/download via backup_webui_db et suppression temporaire en BackgroundTask (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Création du routeur utils.py (1 route active GET /db/download).

from __future__ import annotations

import asyncio
import os
import tempfile
from typing import Any

from echo_host_store import backup_webui_db
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from echo_server.auth import get_admin_user

router = APIRouter()


def _unlink_quiet(path: str) -> None:
    try:
        if path and os.path.isfile(path):
            os.unlink(path)
    except OSError:
        pass


@router.get("/db/download")
async def download_db(user: Any = Depends(get_admin_user)) -> FileResponse:
    _ = user
    fd, tmp_path = tempfile.mkstemp(prefix="echo_webui_backup_", suffix=".db")
    os.close(fd)
    try:
        await asyncio.to_thread(backup_webui_db, tmp_path)
    except Exception as exc:
        _unlink_quiet(tmp_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Database backup failed: {exc}",
        ) from exc
    return FileResponse(
        tmp_path,
        media_type="application/octet-stream",
        filename="webui.db",
        background=BackgroundTask(_unlink_quiet, tmp_path),
    )
