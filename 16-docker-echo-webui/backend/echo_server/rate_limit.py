# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 In-Memory Rate Limiter
author: Wilfried BARNAVON
version: 7.0.0.1
description: Limitation de débit par fenêtres glissantes en mémoire in-process (zéro Redis, Étage 2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création du limiteur mémoire glissant thread/async-safe.

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Callable

from fastapi import HTTPException, Request, status

from echo_server.constants import ERROR_MESSAGES, LIMITS

__all__ = ["InMemoryRateLimiter", "get_rate_limiter", "rate_limit_dependency"]


class InMemoryRateLimiter:
    """Limiteur de débit par fenêtre glissante en mémoire avec purge paresseuse."""

    def __init__(self, max_buckets: int = 20_000) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()
        self._max_buckets = max_buckets
        self._last_gc = time.monotonic()

    def _prune_expired(self, now: float, max_window: float) -> None:
        stale_keys = [
            key
            for key, hits in self._buckets.items()
            if not hits or (now - hits[-1]) > max_window
        ]
        for key in stale_keys:
            self._buckets.pop(key, None)
        if len(self._buckets) > self._max_buckets:
            overflow = len(self._buckets) - self._max_buckets
            for key in list(self._buckets.keys())[:overflow]:
                self._buckets.pop(key, None)
        self._last_gc = now

    async def allow(self, key: str, max_requests: int, window_sec: float) -> tuple[bool, int]:
        """Vérifie si une requête est autorisée. Retourne (autorisé, retry_after_sec)."""
        if max_requests <= 0 or window_sec <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - window_sec
        async with self._lock:
            if (now - self._last_gc) > max(window_sec, 60.0):
                self._prune_expired(now, max(window_sec, 300.0))
            hits = self._buckets.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= max_requests:
                retry_after = max(1, int(window_sec - (now - hits[0])) + 1)
                return False, retry_after
            hits.append(now)
            return True, 0

    async def reset(self) -> None:
        """Réinitialise tous les buckets (tests unitaires)."""
        async with self._lock:
            self._buckets.clear()


_LIMITER = InMemoryRateLimiter()


def get_rate_limiter() -> InMemoryRateLimiter:
    """Retourne le singleton InMemoryRateLimiter in-process."""
    return _LIMITER


def rate_limit_dependency(
    scope: str,
    max_requests: int = LIMITS.rate_limit_api_max,
    window_sec: int = LIMITS.rate_limit_window_sec,
) -> Callable[[Request], object]:
    """Construit une dépendance FastAPI de rate-limiting par IP client et portée."""

    async def _dependency(request: Request) -> None:
        client_host = request.client.host if request.client else "unknown"
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",", 1)[0].strip()
        ident = f"{scope}:{forwarded or client_host}"
        allowed, retry_after = await _LIMITER.allow(ident, max_requests, float(window_sec))
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=ERROR_MESSAGES.RATE_LIMITED,
                headers={"Retry-After": str(retry_after)},
            )

    return _dependency
