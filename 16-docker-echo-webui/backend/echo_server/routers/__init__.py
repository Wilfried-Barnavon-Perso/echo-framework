# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Routers Package (SD3.2a + SD3.2b)
author: Wilfried BARNAVON
version: 7.0.0.2
description: Export des 18 routeurs REST souverains /api/v1/* (Étage 3).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Lot V7-10 — Ajout des 14 routeurs REST SD3.2b.
# 7.0.0.1: Lot V7-09 — Création du package echo_server.routers.

from echo_server.routers.audio import router as audio_router
from echo_server.routers.auths import router as auths_router
from echo_server.routers.automations import router as automations_router
from echo_server.routers.calendars import router as calendars_router
from echo_server.routers.chats import router as chats_router
from echo_server.routers.configs import router as configs_router
from echo_server.routers.files import router as files_router
from echo_server.routers.folders import router as folders_router
from echo_server.routers.functions import router as functions_router
from echo_server.routers.mfa import router as mfa_router
from echo_server.routers.notifications import router as notifications_router
from echo_server.routers.prompts import router as prompts_router
from echo_server.routers.search import router as search_router
from echo_server.routers.sessions import router as sessions_router
from echo_server.routers.tasks import router as tasks_router
from echo_server.routers.tools import router as tools_router
from echo_server.routers.users import router as users_router
from echo_server.routers.utils import router as utils_router

__all__ = [
    "audio_router",
    "auths_router",
    "automations_router",
    "calendars_router",
    "chats_router",
    "configs_router",
    "files_router",
    "folders_router",
    "functions_router",
    "mfa_router",
    "notifications_router",
    "prompts_router",
    "search_router",
    "sessions_router",
    "tasks_router",
    "tools_router",
    "users_router",
    "utils_router",
]
