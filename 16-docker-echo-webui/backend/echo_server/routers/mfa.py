# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Local MFA Router (/api/v1/auths/mfa)
author: Wilfried BARNAVON
version: 7.0.0.1
description: 8 routes REST minces MFA TOTP et codes de récupération pour le mode LAN (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du routeur mfa.py (délégation auth_service).

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from echo_server.auth import get_current_user, get_user_for_mfa_verification
from echo_server.auth_service import (
    mfa_challenge,
    mfa_enroll_confirm,
    mfa_enroll_start,
    mfa_get_status,
    mfa_recover,
    mfa_regenerate_recovery_codes,
    mfa_replace,
    mfa_verify,
)

router = APIRouter()


class MfaCodeForm(BaseModel):
    code: str


class MfaRecoverForm(BaseModel):
    recovery_code: str


@router.get("/status")
async def get_mfa_status(user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await mfa_get_status(user)


@router.post("/challenge")
async def post_mfa_challenge(user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await mfa_challenge(user)


@router.post("/enroll/start")
async def post_mfa_enroll_start(user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await mfa_enroll_start(user)


@router.post("/enroll/confirm")
async def post_mfa_enroll_confirm(form_data: MfaCodeForm, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await mfa_enroll_confirm(user, form_data.code)


@router.post("/verify")
async def post_mfa_verify(
    form_data: MfaCodeForm,
    response: Response,
    user: Any = Depends(get_user_for_mfa_verification),
) -> dict[str, Any]:
    return await mfa_verify(response, user, form_data.code)


@router.post("/replace")
async def post_mfa_replace(form_data: MfaCodeForm, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await mfa_replace(user, form_data.code)


@router.post("/recovery/codes")
async def post_mfa_recovery_codes(form_data: MfaCodeForm, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return await mfa_regenerate_recovery_codes(user, form_data.code)


@router.post("/recover")
async def post_mfa_recover(
    form_data: MfaRecoverForm,
    response: Response,
    user: Any = Depends(get_user_for_mfa_verification),
) -> dict[str, Any]:
    return await mfa_recover(response, user, form_data.recovery_code)
