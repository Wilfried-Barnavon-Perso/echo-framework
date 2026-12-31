# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Native FastAPI Routers Package
author: Wilfried BARNAVON
version: 7.0.0.1
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.14.2.1: Exposition du routeur souverain embeds (/echo/v1/embeds).
# 6.3.0.1: Intégration des routeurs wm, cognition, codex et vault dans le package souverain ECHO.
# 6.2.0.1: Initialisation du sous-package FastAPI des routeurs souverains ECHO.

from echo_server.echo.routers import (
    codex,
    cognition,
    embeds,
    meta_artifacts,
    skills,
    vault,
    wm,
)

__all__ = [
    "codex",
    "cognition",
    "embeds",
    "meta_artifacts",
    "skills",
    "vault",
    "wm",
]
