# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Echo Logger
author: Wilfried BARNAVON
version: 6.57.1.1
description: Système de journalisation et télémétrie.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.57.1.1: Normalisation import orjson explicite (suppression alias std_json/json).
# 6.54.1.1: Plafonnement debug_logs à 10 MiB avec marqueur debug_log_capped.
# 6.43.14.1: Suppression des doublons locaux d'imports orjson et datetime.
# 5.226.18.0: Alignement sur le versioning global ECHO.
import os
from datetime import datetime
from typing import Any, Dict
import orjson

DEFAULT_DEBUG_LOG_MAX_BYTES = 10 * 1024 * 1024


class DebugLogger:
    def __init__(self, data_dir: str, chat_id: str, max_bytes: int = DEFAULT_DEBUG_LOG_MAX_BYTES):
        self.log_dir = os.path.join(data_dir, "debug_logs")
        os.makedirs(self.log_dir, exist_ok=True)
        safe_id = "".join(x for x in str(chat_id) if x.isalnum() or x in "-_") if chat_id else "unknown_chat"
        self.log_path = os.path.join(self.log_dir, f"debug_{safe_id}.json")
        self.max_bytes = max(1, int(max_bytes))
        self._capped = False

    def log(self, event_type: str, payload: Any, metadata: Dict = None):
        if self._capped:
            return
        try:
            if os.path.exists(self.log_path) and os.path.getsize(self.log_path) >= self.max_bytes:
                capped_entry = {
                    "timestamp": datetime.now().isoformat(),
                    "type": "debug_log_capped",
                    "metadata": {"max_bytes": self.max_bytes},
                    "data": None,
                }
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(orjson.dumps(capped_entry).decode("utf-8") + "\n")
                self._capped = True
                return
            entry = {"timestamp": datetime.now().isoformat(), "type": event_type, "metadata": metadata or {}, "data": payload}
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(orjson.dumps(entry).decode("utf-8") + "\n")
        except Exception:
            pass

