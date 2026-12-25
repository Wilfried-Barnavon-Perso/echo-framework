# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Vertex AI Engine
author: Wilfried BARNAVON
version: 6.66.0.1
description: Point d'entrée du moteur autonome Google Vertex AI (OAuth2 PKCE/SSH v1).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.66.0.1: Création initiale du moteur Gemini Vertex AI (OAuth2 PKCE/SSH).

from .constants import ENGINE_SPEC
from .driver import GeminiVertexEngine

ENGINE_CLASS = GeminiVertexEngine

__all__ = ["ENGINE_SPEC", "ENGINE_CLASS", "GeminiVertexEngine"]
