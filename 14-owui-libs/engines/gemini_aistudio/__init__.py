# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Gemini AI Studio Engine
author: Wilfried BARNAVON
version: 6.51.3.1
description: Point d'entrée du moteur autonome Gemini AI Studio (clés API v1beta).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.51.3.1: Création du package moteur gemini_aistudio.

from .constants import ENGINE_SPEC
from .driver import GeminiAiStudioEngine

ENGINE_CLASS = GeminiAiStudioEngine

__all__ = ["ENGINE_SPEC", "ENGINE_CLASS", "GeminiAiStudioEngine"]
