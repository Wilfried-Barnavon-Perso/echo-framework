# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires du pool HTTP/1.1 interne mutualisé par event loop (echo_http.get_internal_http_client)."""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


import echo_http  # noqa: E402


class TestInternalHttpClient(unittest.TestCase):
    """Vérifie le cycle de vie et l'isolation par boucle asyncio de get_internal_http_client."""

    def tearDown(self) -> None:
        async def _close_all() -> None:
            for client in list(echo_http._INTERNAL_HTTP_CLIENTS.values()):
                try:
                    await client.aclose()
                except Exception:
                    pass
            echo_http._INTERNAL_HTTP_CLIENTS.clear()

        asyncio.run(_close_all())

    def test_same_instance_on_same_event_loop(self) -> None:
        async def _run() -> None:
            c1 = echo_http.get_internal_http_client()
            c2 = echo_http.get_internal_http_client()
            self.assertIs(c1, c2)
            self.assertFalse(c1.is_closed)

        asyncio.run(_run())

    def test_distinct_instances_across_sequential_event_loops(self) -> None:
        async def _acquire_and_probe() -> tuple[object, bool]:
            client = echo_http.get_internal_http_client()
            closed = client.is_closed
            await client.aclose()
            return client, closed

        async def _acquire_only() -> tuple[object, bool]:
            client = echo_http.get_internal_http_client()
            return client, client.is_closed

        c1, closed1 = asyncio.run(_acquire_only())
        c2, closed2 = asyncio.run(_acquire_only())
        self.assertFalse(closed1)
        self.assertFalse(closed2)
        self.assertIsNot(c1, c2)

        # Fermeture explicite des clients des deux boucles puis réacquisition propre
        # Conserve les références vivantes pour éviter la réutilisation d'adresse CPython après GC.
        c3, closed3 = asyncio.run(_acquire_and_probe())
        c4, closed4 = asyncio.run(_acquire_and_probe())
        self.assertFalse(closed3)
        self.assertFalse(closed4)
        self.assertIsNot(c3, c4)

    def test_http11_configuration_and_independence_from_global_h2_client(self) -> None:
        async def _run() -> None:
            internal_client = echo_http.get_internal_http_client()
            pool = getattr(getattr(internal_client, "_transport", None), "_pool", None)
            self.assertIsNotNone(pool)
            self.assertFalse(getattr(pool, "_http2", False))
            self.assertTrue(getattr(pool, "_http1", True))
            self.assertEqual(getattr(pool, "_keepalive_expiry", None), 30.0)
            self.assertIsNot(internal_client, echo_http._SHARED_ASYNC_CLIENT)

        asyncio.run(_run())

    def test_recreates_client_after_aclose(self) -> None:
        async def _run() -> None:
            first = echo_http.get_internal_http_client()
            self.assertFalse(first.is_closed)
            await first.aclose()
            self.assertTrue(first.is_closed)

            second = echo_http.get_internal_http_client()
            self.assertIsNot(first, second)
            self.assertFalse(second.is_closed)

        asyncio.run(_run())

    def test_global_client_event_loop_isolation_and_no_redirects(self) -> None:
        async def _check_same_loop_and_recreate() -> tuple[object, bool]:
            c1 = await echo_http._get_global_client()
            c2 = await echo_http._get_global_client()
            self.assertIs(c1, c2)
            self.assertFalse(c1.is_closed)
            self.assertIs(c1.follow_redirects, False)
            self.assertIs(echo_http._SHARED_ASYNC_CLIENT, c1)
            self.assertIsNot(echo_http._SHARED_ASYNC_CLIENT, echo_http.get_internal_http_client())

            await c1.aclose()
            self.assertTrue(c1.is_closed)

            c3 = await echo_http._get_global_client()
            self.assertIsNot(c1, c3)
            self.assertFalse(c3.is_closed)
            self.assertIs(c3.follow_redirects, False)
            self.assertIs(echo_http._SHARED_ASYNC_CLIENT, c3)
            self.assertIsNot(echo_http._SHARED_ASYNC_CLIENT, echo_http.get_internal_http_client())
            return c3, c3.is_closed

        async def _acquire_only() -> tuple[object, bool]:
            client = await echo_http._get_global_client()
            self.assertIs(client.follow_redirects, False)
            return client, client.is_closed

        # Conserve les références vivantes pour éviter la réutilisation d'adresse CPython après GC.
        l1_client, l1_closed = asyncio.run(_acquire_only())
        l2_client, l2_closed = asyncio.run(_acquire_only())
        self.assertFalse(l1_closed)
        self.assertFalse(l2_closed)
        self.assertIsNot(l1_client, l2_client)

        l3_client, l3_closed = asyncio.run(_check_same_loop_and_recreate())
        self.assertFalse(l3_closed)
        self.assertIsNot(l2_client, l3_client)


if __name__ == "__main__":
    unittest.main()
