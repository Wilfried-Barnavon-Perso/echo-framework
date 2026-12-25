# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Microsoft Edge TTS Package
author: Wilfried BARNAVON
version: 6.51.3.1
description: Point d'entrée déclaratif du moteur Microsoft Edge TTS pour l'auto-découverte.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.51.3.1: Exposition de ENGINE_SPEC et ENGINE_CLASS pour le registre engines.

from .constants import EDGE_TTS_VOICES, ENGINE_ID, ENGINE_SPEC
from .driver import MicrosoftEdgeTtsEngine, speed_to_rate

ENGINE_CLASS = MicrosoftEdgeTtsEngine

__all__ = [
    "EDGE_TTS_VOICES",
    "ENGINE_CLASS",
    "ENGINE_ID",
    "ENGINE_SPEC",
    "MicrosoftEdgeTtsEngine",
    "speed_to_rate",
]
