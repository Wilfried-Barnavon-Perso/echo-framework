# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Engine Runtime
author: Wilfried BARNAVON
version: 6.61.3.1
description: Ordonnanceur à voies prioritaires et machine à états de résilience pilotés par specs.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.3.1: Paramètre cred_user_id dans EngineScheduler._get_primitive() et slot() pour sérialisation partagée _admin.
# 6.58.0.1: Support concurrency_override et clé de cache 5 éléments dans EngineScheduler.
# 6.52.8.1: Bascule miroir immédiate sur HTTP 429 avant backoff (comportement fast-failover Code Assist).
# 6.52.7.1: Anti-famine temporel (ECHO_SERIAL_PIPE_STARVATION_SEC) et purge des waiters annulés dans _PrioritySerialPipe.
# 6.51.3.1: Création de _PrioritySerialPipe, EngineScheduler et EngineResilienceRunner.

import asyncio
import random
import threading
import time
import weakref
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Optional, Union

from echo_constants import ECHO_SERIAL_PIPE_STARVATION_SEC
from echo_paths import sanitize_echo_id

from .specs import ConcurrencySpec, EngineSpec, LANE_SUBAGENT, ResilienceSpec, ServiceTierSpec


class _PrioritySerialPipe:
    """File série stricte (max_inflight=1) ordonnée par (lane, seq) sans tâche daemon."""

    def __init__(
        self,
        min_spacing_ms: int = 0,
        starvation_sec: float = ECHO_SERIAL_PIPE_STARVATION_SEC,
    ) -> None:
        self._min_spacing_sec = max(0, int(min_spacing_ms)) / 1000.0
        self._starvation_sec = max(0.0, float(starvation_sec))
        self._busy = False
        self._seq = 0
        self._waiters: list[tuple[int, int, float, asyncio.Future[None]]] = []
        self._next_allowed_at = 0.0

    async def acquire(self, lane: int = LANE_SUBAGENT) -> None:
        """Acquiert le slot exclusif selon la priorité demandée et respecte min_spacing_ms."""
        loop = asyncio.get_running_loop()
        if not self._busy:
            self._busy = True
        else:
            self._seq += 1
            fut: asyncio.Future[None] = loop.create_future()
            self._waiters.append((lane, self._seq, time.monotonic(), fut))
            try:
                await fut
            except BaseException:
                # Si release() a déjà transféré le jeton avant la propagation d'annulation, le rendre.
                if fut.done() and not fut.cancelled():
                    self.release()
                else:
                    self._waiters = [w for w in self._waiters if w[3] is not fut and not w[3].done()]
                raise

        remaining = self._next_allowed_at - time.monotonic()
        if remaining > 0.0:
            try:
                await asyncio.sleep(remaining)
            except BaseException:
                self.release()
                raise

    def release(self) -> None:
        """Libère le slot et réveille le prochain appelant actif le plus prioritaire."""
        if self._min_spacing_sec > 0.0:
            self._next_allowed_at = time.monotonic() + self._min_spacing_sec

        # Purger les entrées annulées/terminées avant d'évaluer l'anti-famine.
        self._waiters = [w for w in self._waiters if not w[3].done()]
        if self._waiters:
            cutoff = time.monotonic() - self._starvation_sec
            starved = [w for w in self._waiters if w[2] <= cutoff]
            chosen = (
                min(starved, key=lambda w: w[1])
                if starved
                else min(self._waiters, key=lambda w: (w[0], w[1]))
            )
            self._waiters.remove(chosen)
            chosen[3].set_result(None)
            return

        self._busy = False


class EngineScheduler:
    """Registre des primitives de concurrence par (boucle asyncio, utilisateur, moteur)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loops: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop,
            dict[tuple[str, str, str, int, int], Union[_PrioritySerialPipe, asyncio.Semaphore]],
        ] = weakref.WeakKeyDictionary()

    def _get_primitive(
        self,
        loop: asyncio.AbstractEventLoop,
        user_id: str,
        engine_spec: EngineSpec,
        concurrency_override: Optional[ConcurrencySpec] = None,
        *,
        cred_user_id: Optional[str] = None,
    ) -> Union[_PrioritySerialPipe, asyncio.Semaphore]:
        safe_cred_uid = sanitize_echo_id(cred_user_id or user_id)
        conc = concurrency_override or engine_spec.concurrency
        max_inflight = max(1, int(conc.max_inflight))
        min_spacing_ms = max(0, int(conc.min_spacing_ms))
        key = (safe_cred_uid, engine_spec.engine_id, conc.mode, max_inflight, min_spacing_ms)
        with self._lock:
            bucket = self._loops.get(loop)
            if bucket is None:
                bucket = {}
                self._loops[loop] = bucket
            prim = bucket.get(key)
            if prim is None:
                if conc.mode == "serial_pipe":
                    prim = _PrioritySerialPipe(min_spacing_ms=min_spacing_ms)
                else:
                    prim = asyncio.Semaphore(max_inflight)
                bucket[key] = prim
            return prim

    @asynccontextmanager
    async def slot(
        self,
        user_id: str,
        engine_spec: EngineSpec,
        lane: int = LANE_SUBAGENT,
        *,
        concurrency_override: Optional[ConcurrencySpec] = None,
        cred_user_id: Optional[str] = None,
    ) -> AsyncIterator[None]:
        """Réserve un emplacement d'exécution pour (cred_user_id ou user_id, engine_spec) selon lane."""
        loop = asyncio.get_running_loop()
        prim = self._get_primitive(
            loop,
            user_id,
            engine_spec,
            concurrency_override=concurrency_override,
            cred_user_id=cred_user_id,
        )
        if isinstance(prim, _PrioritySerialPipe):
            await prim.acquire(lane)
            try:
                yield
            finally:
                prim.release()
        else:
            async with prim:
                yield

    def reset(self) -> None:
        """Vide toutes les primitives enregistrées (tests unitaires)."""
        with self._lock:
            self._loops.clear()


_GLOBAL_SCHEDULER_LOCK = threading.Lock()
_GLOBAL_SCHEDULER: Optional[EngineScheduler] = None


def get_global_scheduler() -> EngineScheduler:
    """Retourne l'ordonnanceur global partagé entre les instances de moteurs."""
    global _GLOBAL_SCHEDULER
    if _GLOBAL_SCHEDULER is None:
        with _GLOBAL_SCHEDULER_LOCK:
            if _GLOBAL_SCHEDULER is None:
                _GLOBAL_SCHEDULER = EngineScheduler()
    return _GLOBAL_SCHEDULER


class EngineResilienceRunner:
    """Machine à états de reprise sur erreur pilotée exclusivement par ResilienceSpec et ServiceTierSpec."""

    def __init__(
        self,
        resilience: ResilienceSpec,
        service_tiers: Optional[ServiceTierSpec] = None,
        requested_tier: Optional[str] = None,
        cred_count: int = 1,
        current_url_idx: int = 0,
        lock_url_cb: Optional[Callable[[int, int], None]] = None,
        pick_url_cb: Optional[Callable[[set[int]], int]] = None,
    ) -> None:
        self._resilience = resilience
        self._service_tiers = service_tiers
        self._cred_count = max(1, int(cred_count))
        self._cred_idx = 0
        self._url_idx = int(current_url_idx)
        self._tried_urls: set[int] = {self._url_idx}
        self._lock_url_cb = lock_url_cb
        self._pick_url_cb = pick_url_cb
        self._attempt = 0
        self._delay = max(0.0, float(resilience.base_delay_sec))
        self._tier_cascade = self._resolve_tier_cascade(service_tiers, requested_tier)
        self._tier_idx = 0

    @staticmethod
    def _resolve_tier_cascade(
        service_tiers: Optional[ServiceTierSpec],
        requested_tier: Optional[str],
    ) -> tuple[str, ...]:
        if service_tiers is None:
            return ()
        req = (requested_tier or "").strip()
        if not req or req.upper() == "AUTO":
            return tuple(service_tiers.auto_cascade)
        req_upper = req.upper()
        for tier in service_tiers.tiers:
            if tier.upper() == req_upper:
                return (tier,)
        if service_tiers.default_tier.upper() == "AUTO" and service_tiers.auto_cascade:
            return (service_tiers.auto_cascade[0],)
        return (service_tiers.default_tier,)

    @property
    def current_tier_name(self) -> Optional[str]:
        if not self._tier_cascade or self._tier_idx >= len(self._tier_cascade):
            return None
        return self._tier_cascade[self._tier_idx]

    @property
    def current_wire_tier(self) -> Optional[str]:
        name = self.current_tier_name
        if self._service_tiers is None or name is None:
            return None
        return self._service_tiers.wire_map.get(name)

    @property
    def cred_idx(self) -> int:
        return self._cred_idx

    @property
    def url_idx(self) -> int:
        return self._url_idx

    @property
    def attempt(self) -> int:
        return self._attempt

    def try_escalate_tier(self) -> bool:
        """Passe au palier de service suivant dans la cascade si disponible."""
        if self._tier_idx + 1 < len(self._tier_cascade):
            self._tier_idx += 1
            return True
        return False

    def try_switch_mirror(self) -> bool:
        """Verrouille le miroir courant et bascule vers une URL non encore tentée."""
        mirror_count = len(self._resilience.mirror_urls)
        if mirror_count <= 1:
            return False
        remaining = [i for i in range(mirror_count) if i not in self._tried_urls]
        if not remaining:
            return False

        if self._lock_url_cb is not None:
            self._lock_url_cb(self._url_idx, self._resilience.endpoint_lock_min)

        next_idx = remaining[0]
        if self._pick_url_cb is not None:
            candidate = self._pick_url_cb(set(self._tried_urls))
            if 0 <= candidate < mirror_count and candidate not in self._tried_urls:
                next_idx = candidate

        self._url_idx = next_idx
        self._tried_urls.add(next_idx)
        self._attempt = 0
        self._tier_idx = 0
        self._delay = max(0.0, float(self._resilience.base_delay_sec))
        return True

    def try_switch_cred(self) -> bool:
        """Bascule vers l'identifiant suivant et réinitialise le compteur de tentatives."""
        if self._cred_idx + 1 >= self._cred_count:
            return False
        self._cred_idx += 1
        self._attempt = 0
        self._tier_idx = 0
        self._delay = max(0.0, float(self._resilience.base_delay_sec))
        return True

    def compute_retry_delay(self, retry_after_sec: Optional[float] = None) -> float:
        """Calcule le délai d'attente (Retry-After ou backoff exponentiel avec jitter)."""
        max_wait = max(0.0, float(self._resilience.max_wait_sec))
        if retry_after_sec is not None and retry_after_sec > 0.0:
            return min(float(retry_after_sec), max_wait)
        jitter = random.uniform(self._resilience.jitter_min, self._resilience.jitter_max)
        wait = min(self._delay * jitter, max_wait)
        self._delay = min(self._delay * self._resilience.multiplier, max_wait)
        return max(0.0, wait)

    def decide_http_error(
        self,
        status_code: int,
        *,
        retry_after_sec: Optional[float] = None,
        is_committed: bool = False,
    ) -> tuple[str, float]:
        """Détermine l'action de reprise sur erreur HTTP."""
        if is_committed:
            return ("abort", 0.0)

        if status_code in self._resilience.switch_cred_codes:
            return ("switch_cred", 0.0) if self.try_switch_cred() else ("abort", 0.0)

        if self._service_tiers is not None and status_code in self._service_tiers.escalate_codes:
            if self.try_escalate_tier():
                return ("escalate_tier", 0.0)
            if self.try_switch_mirror():
                return ("switch_mirror", 0.0)
            if self._attempt < self._resilience.max_retries:
                self._attempt += 1
                return ("retry_sleep", self.compute_retry_delay(retry_after_sec))
            if self.try_switch_cred():
                return ("switch_cred", 0.0)
            return ("abort", 0.0)

        if status_code == 429:
            # Bascule immédiate sur un miroir sain avant d'engager le backoff (ex: Retry-After 60s).
            if self.try_switch_mirror():
                return ("switch_mirror", 0.0)
            if self._attempt < self._resilience.max_retries:
                self._attempt += 1
                return ("retry_sleep", self.compute_retry_delay(retry_after_sec))
            if self._resilience.rotate_cred_on_429 and self.try_switch_cred():
                return ("switch_cred", 0.0)
            return ("abort", 0.0)

        if status_code in self._resilience.retryable_codes:
            if self._attempt < self._resilience.max_retries:
                self._attempt += 1
                return ("retry_sleep", self.compute_retry_delay(retry_after_sec))
            if self.try_switch_mirror():
                return ("switch_mirror", 0.0)
            if self.try_switch_cred():
                return ("switch_cred", 0.0)
            return ("abort", 0.0)

        return ("abort", 0.0)

    def decide_timeout(self, *, is_committed: bool = False) -> tuple[str, float]:
        """Détermine l'action de reprise sur timeout réseau."""
        if is_committed:
            return ("abort", 0.0)
        if self.try_escalate_tier():
            return ("escalate_tier", 0.0)
        if self.try_switch_mirror():
            return ("switch_mirror", 0.0)
        if self._attempt < self._resilience.max_retries:
            self._attempt += 1
            return ("retry_sleep", self.compute_retry_delay())
        return ("abort", 0.0)
