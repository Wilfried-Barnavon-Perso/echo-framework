# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini Code Assist Engine
author: Wilfried BARNAVON
version: 6.51.3.1
description: Point d'entrée du moteur autonome Gemini Code Assist (OAuth2 v1internal).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.51.3.1: Création du package moteur gemini_codeassist.

from .constants import ENGINE_SPEC
from .driver import GeminiCodeAssistEngine

ENGINE_CLASS = GeminiCodeAssistEngine

__all__ = ["ENGINE_SPEC", "ENGINE_CLASS", "GeminiCodeAssistEngine"]
