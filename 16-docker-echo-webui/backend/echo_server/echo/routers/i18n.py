# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Public I18n Catalog Router
author: Wilfried BARNAVON
version: 7.0.0.1
description: Routeur FastAPI public pour les catalogues i18n (/echo/v1/i18n).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.64.1.1: Durcissement Cache-Control (no-store, no-cache, must-revalidate, max-age=0) anti-cache navigateur/proxy.
# 6.37.0.1: Création du routeur public GET /echo/v1/i18n/{lang} (echo_i18n).

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from echo_server.echo.runtime import ensure_echo_sys_path

router = APIRouter()


@router.get("/{lang}")
def get_i18n_catalog(lang: str) -> JSONResponse:
    lang = (lang or "").strip()[:32]
    ensure_echo_sys_path()
    import echo_i18n  # type: ignore

    catalog = echo_i18n.get_catalog(lang)
    return JSONResponse(
        content=catalog,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )
