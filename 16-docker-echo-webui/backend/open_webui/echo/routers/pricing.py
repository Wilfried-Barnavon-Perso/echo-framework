# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Pricing Rates Router
author: Wilfried BARNAVON
version: 6.56.1.1
description: Routeur FastAPI exposant les devises supportées et taux de change courants (/echo/v1/pricing).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.56.1.1: Création du routeur utilisateur /echo/v1/pricing/rates.

import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends

from open_webui.echo.http_utils import get_echo_verified_user
from open_webui.echo.runtime import ensure_echo_sys_path

ensure_echo_sys_path()
try:
    from echo_pricing import SUPPORTED_CURRENCIES, load_pricing_config  # type: ignore
except ImportError:
    local_libs = Path(__file__).resolve().parents[5] / "14-owui-libs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    from echo_pricing import SUPPORTED_CURRENCIES, load_pricing_config  # type: ignore

router = APIRouter()


@router.get("/rates")
async def get_pricing_rates(
    user: Any = Depends(get_echo_verified_user),
) -> dict[str, Any]:
    _ = user
    cfg = load_pricing_config()
    return {
        "supported_currencies": list(SUPPORTED_CURRENCIES),
        "default_currency": cfg["default_currency"],
        "fx_rates": cfg["fx_rates"],
        "fx_as_of": cfg["fx_as_of"],
        "fx_source": cfg["fx_source"],
    }
