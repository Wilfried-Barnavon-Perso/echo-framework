# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO OpenAI Compatible Engine Package
author: Wilfried BARNAVON
version: 6.59.5.1
description: Point d'entrée auto-découvert par EchoEngineRouter pour le moteur distant compatible OpenAI.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.59.5.1: Création du point d'entrée auto-découvert ENGINE_SPEC/ENGINE_CLASS pour openai-compat.

from .constants import ENGINE_ID, ENGINE_SPEC
from .driver import OpenAICompatEngine

ENGINE_CLASS = OpenAICompatEngine

__all__ = ["ENGINE_ID", "ENGINE_SPEC", "ENGINE_CLASS", "OpenAICompatEngine"]
