# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Routers Package (SD3.2a)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Export des routeurs REST souverains auths, sessions, mfa et users (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du package echo_server.routers.

from echo_server.routers.auths import router as auths_router
from echo_server.routers.mfa import router as mfa_router
from echo_server.routers.sessions import router as sessions_router
from echo_server.routers.users import router as users_router

__all__ = ["auths_router", "sessions_router", "mfa_router", "users_router"]
