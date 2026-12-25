# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Pricing & Multi-Currency FX Anti-Regression Tests
author: Wilfried BARNAVON
version: 6.56.1.1
description: Tests unitaires et d'intégration de echo_pricing, fx_rates_daily et des routeurs pricing/telemetry.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.56.1.1: Création de la suite anti-régression tarifs models.dev, FX multi-devises et coûts PAYG.

import contextlib
import importlib
import importlib.util
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
LIBS_DIR = ROOT / "14-owui-libs"
ROUTERS_DIR = ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers"
PRICING_ROUTER_PATH = ROUTERS_DIR / "pricing.py"
TELEMETRY_ROUTER_PATH = ROUTERS_DIR / "telemetry.py"

ECB_SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
                 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <Cube>
    <Cube time="2026-12-18">
      <Cube currency="USD" rate="1.2500"/>
      <Cube currency="GBP" rate="0.8500"/>
      <Cube currency="JPY" rate="187.50"/>
      <Cube currency="CNY" rate="9.0000"/>
    </Cube>
  </Cube>
</gesmes:Envelope>
"""


def _import_echo_lib(name: str):
    """Importe une bibliothèque 14-owui-libs sans mutation durable de sys.path."""
    orig_path = list(sys.path)
    try:
        if str(LIBS_DIR) not in sys.path:
            sys.path.insert(0, str(LIBS_DIR))
        return importlib.import_module(name)
    finally:
        sys.path[:] = orig_path


def _load_router(module_name: str, router_path: Path):
    """Charge un routeur FastAPI ECHO en isolant strictement les stubs open_webui."""
    pkg_owui = types.ModuleType("open_webui")
    pkg_echo = types.ModuleType("open_webui.echo")
    mod_http = types.ModuleType("open_webui.echo.http_utils")
    mod_runtime = types.ModuleType("open_webui.echo.runtime")

    mod_http.get_echo_verified_user = lambda: None
    mod_http.resolve_api_lang = lambda request=None, user=None: "fr"

    def _ensure_echo_sys_path() -> None:
        libs_str = str(LIBS_DIR)
        if LIBS_DIR.is_dir() and libs_str not in sys.path:
            sys.path.insert(0, libs_str)

    mod_runtime.ensure_echo_sys_path = _ensure_echo_sys_path

    stubs = {
        "open_webui": pkg_owui,
        "open_webui.echo": pkg_echo,
        "open_webui.echo.http_utils": mod_http,
        "open_webui.echo.runtime": mod_runtime,
    }
    orig_path = list(sys.path)
    try:
        with patch.dict(sys.modules, stubs):
            spec = importlib.util.spec_from_file_location(module_name, str(router_path))
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Impossible de charger {router_path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module, mod_http.get_echo_verified_user
    finally:
        sys.path[:] = orig_path


def _init_webui_kv_db(db_path: str) -> None:
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()


class _FakeHttpResponse:
    def __init__(self, *, json_data=None, text: str = "", status_code: int = 200, exc: Exception = None):
        self._json = json_data
        self.text = text
        self.status_code = status_code
        self._exc = exc

    def raise_for_status(self) -> None:
        if self._exc is not None:
            raise self._exc
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json


class _FakeAsyncClient:
    def __init__(self, responses: dict):
        self._responses = responses
        self.calls: list[str] = []
        self.call_kwargs: list[dict] = []
        self.closed = False

    async def get(self, url: str, **kwargs):
        self.calls.append(url)
        self.call_kwargs.append(dict(kwargs))
        item = self._responses.get(url)
        if isinstance(item, Exception):
            raise item
        if item is None:
            raise RuntimeError(f"Unexpected URL: {url}")
        return item

    async def aclose(self) -> None:
        self.closed = True


class TestPricingParsers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pricing = _import_echo_lib("echo_pricing")

    def test_parse_models_dev_payload_priority_suffix_and_invalid(self) -> None:
        payload = {
            "other-provider": {
                "models": {
                    "fallback-model": {
                        "cost": {"input": 3.0, "cache_read": 0.3, "output": 12.0},
                    },
                    "gemini-4-carbon": {
                        "cost": {"input": 99.0, "cache_read": 9.0, "output": 99.0},
                    },
                }
            },
            "google": {
                "models": {
                    "gemini-4-carbon": {
                        "cost": {"input": 2.5, "cache_read": 0.25, "output": 15.0},
                    },
                    "missing-cost": {"name": "No cost"},
                    "negative-cost": {"cost": {"input": -1.0, "output": 2.0}},
                    "nan-cost": {"cost": {"input": float("nan"), "output": 2.0}},
                    "inf-cost": {"cost": {"input": 1.0, "output": float("inf")}},
                }
            },
        }
        parsed = self.pricing.parse_models_dev_payload(
            payload,
            [
                "gemini-4-carbon-high",
                "fallback-model",
                "missing-cost",
                "negative-cost",
                "nan-cost",
                "inf-cost",
            ],
            as_of="2026-12-20",
        )
        self.assertIn("gemini-4-carbon-high", parsed)
        self.assertEqual(parsed["gemini-4-carbon-high"]["input_per_1m_usd"], 2.5)
        self.assertEqual(parsed["gemini-4-carbon-high"]["cached_per_1m_usd"], 0.25)
        self.assertEqual(parsed["gemini-4-carbon-high"]["output_per_1m_usd"], 15.0)
        self.assertEqual(parsed["gemini-4-carbon-high"]["as_of"], "2026-12-20")
        self.assertEqual(parsed["gemini-4-carbon-high"]["source_id"], "google/gemini-4-carbon")

        self.assertIn("fallback-model", parsed)
        self.assertEqual(parsed["fallback-model"]["source_id"], "other-provider/fallback-model")

        for bad in ("missing-cost", "negative-cost", "nan-cost", "inf-cost"):
            self.assertNotIn(bad, parsed)

    def test_parse_frankfurter_and_ecb_xml(self) -> None:
        day, rates = self.pricing.parse_frankfurter_payload({
            "date": "2026-12-19",
            "rates": {
                "EUR": 0.92,
                "GBP": 0.79,
                "JPY": 154.5,
                "CNY": 7.25,
                "CHF": 0.88,
                "BAD": -1.0,
            },
        })
        self.assertEqual(day, "2026-12-19")
        self.assertEqual(rates, {"USD": 1.0, "EUR": 0.92, "GBP": 0.79, "JPY": 154.5, "CNY": 7.25})

        ecb_day, ecb_rates = self.pricing.parse_ecb_daily_xml(ECB_SAMPLE_XML)
        self.assertEqual(ecb_day, "2026-12-18")
        self.assertEqual(ecb_rates["USD"], 1.0)
        self.assertAlmostEqual(ecb_rates["EUR"], round(1.0 / 1.25, 6), places=6)
        self.assertAlmostEqual(ecb_rates["GBP"], round(0.85 / 1.25, 6), places=6)
        self.assertAlmostEqual(ecb_rates["JPY"], round(187.5 / 1.25, 6), places=6)
        self.assertAlmostEqual(ecb_rates["CNY"], round(9.0 / 1.25, 6), places=6)

        bad_day, bad_rates = self.pricing.parse_ecb_daily_xml("<broken xml")
        self.assertEqual((bad_day, bad_rates), ("", {}))

        no_usd_xml = (
            '<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">'
            '<Cube time="2026-12-18"><Cube currency="GBP" rate="0.85"/></Cube></Cube>'
        )
        no_usd_day, no_usd_rates = self.pricing.parse_ecb_daily_xml(no_usd_xml)
        self.assertEqual(no_usd_day, "2026-12-18")
        self.assertEqual(no_usd_rates, {})


class TestFxRatesDailyAndPayg(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pricing = _import_echo_lib("echo_pricing")
        cls.telemetry = _import_echo_lib("echo_telemetry")

    def test_fx_rates_daily_weekend_and_oldest_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "telemetry.db")
            n1 = self.telemetry.upsert_fx_rates_daily(
                "2026-12-11", {"EUR": 0.90, "BAD": -2.0, "NAN": float("nan")}, source="frankfurter", db_path=db_path
            )
            n2 = self.telemetry.upsert_fx_rates_daily(
                "2026-12-14", {"EUR": 0.95}, source="ecb", db_path=db_path
            )
            self.assertEqual(n1, 1)
            self.assertEqual(n2, 1)
            self.assertEqual(
                self.telemetry.upsert_fx_rates_daily("not-a-date", {"EUR": 0.91}, db_path=db_path),
                0,
            )

            series = self.telemetry.load_fx_rates_daily_series("EUR", db_path=db_path)
            self.assertEqual(series, [("2026-12-11", 0.90), ("2026-12-14", 0.95)])
            self.assertEqual(self.telemetry.load_fx_rates_daily_series("USD", db_path=db_path), [])

            # Week-end (samedi 12 et dimanche 13) -> taux du vendredi 11 (<= day)
            self.assertEqual(self.telemetry.resolve_fx_rate_from_series("2026-12-12", "EUR", series), 0.90)
            self.assertEqual(self.telemetry.get_fx_rate_for_day("2026-12-13", "EUR", db_path=db_path), 0.90)
            # Jour antérieur à la 1re sync -> plus ancien taux connu
            self.assertEqual(self.telemetry.resolve_fx_rate_from_series("2026-12-01", "EUR", series), 0.90)
            self.assertEqual(self.telemetry.get_fx_rate_for_day("2026-12-01", "EUR", db_path=db_path), 0.90)
            # Jour >= 2026-12-14 -> taux le plus récent <= day
            self.assertEqual(self.telemetry.get_fx_rate_for_day("2026-12-16", "EUR", db_path=db_path), 0.95)
            # USD -> toujours 1.0
            self.assertEqual(self.telemetry.resolve_fx_rate_from_series("2026-12-12", "USD", series), 1.0)
            self.assertEqual(self.telemetry.get_fx_rate_for_day("2026-12-12", "USD", db_path=db_path), 1.0)

    def test_compute_payg_cost_usd_and_role_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            webui_db = os.path.join(tmp, "webui.db")
            _init_webui_kv_db(webui_db)
            self.pricing.save_pricing_config(
                {
                    "models_dev_cache": {
                        "gemini-helium": {
                            "input_per_1m_usd": 2.0,
                            "cached_per_1m_usd": 0.5,
                            "output_per_1m_usd": 10.0,
                            "as_of": "2026-12-20",
                            "source_id": "google/gemini-helium",
                        }
                    }
                },
                webui_db_path=webui_db,
            )
            with patch.dict(os.environ, {"DATA_DIR": tmp}, clear=False):
                self.pricing.invalidate_pricing_config_cache()
                self.assertTrue(self.pricing.is_payg_engine("gemini-aistudio"))
                self.assertFalse(self.pricing.is_payg_engine("gemini-codeassist"))

                # uncached=600*2 + cached=400*0.5 + (output=200 + reasoning=100)*10 = 4400 / 1e6
                cost = self.pricing.compute_payg_cost_usd(
                    "gemini-aistudio",
                    "gemini-helium",
                    input_tokens=1000,
                    cached_tokens=400,
                    output_tokens=200,
                    reasoning_tokens=100,
                )
                self.assertAlmostEqual(cost, 0.0044, places=8)

                # cached_tokens > input_tokens -> uncached clamped à 0
                clamped = self.pricing.compute_payg_cost_usd(
                    "gemini-aistudio",
                    "gemini-helium",
                    input_tokens=200,
                    cached_tokens=500,
                    output_tokens=0,
                    reasoning_tokens=0,
                )
                self.assertAlmostEqual(clamped, 0.00025, places=8)

                # Résolution rôle logique MODEL_APOLLO -> gemini-helium
                role_cost = self.pricing.compute_payg_cost_usd(
                    "gemini-aistudio",
                    "MODEL_APOLLO",
                    input_tokens=1000,
                    cached_tokens=400,
                    output_tokens=200,
                    reasoning_tokens=100,
                )
                self.assertAlmostEqual(role_cost, 0.0044, places=8)

                # Non-PAYG -> 0.0 / None
                self.assertIsNone(self.pricing.resolve_model_pricing("gemini-codeassist", "gemini-helium"))
                self.assertEqual(
                    self.pricing.compute_payg_cost_usd(
                        "gemini-codeassist",
                        "gemini-helium",
                        input_tokens=1000,
                        cached_tokens=0,
                        output_tokens=1000,
                    ),
                    0.0,
                )

                # Modèle absent du cache -> 0.0 / None
                self.assertIsNone(self.pricing.resolve_model_pricing("gemini-aistudio", "unknown-model"))
                self.assertEqual(
                    self.pricing.compute_payg_cost_usd(
                        "gemini-aistudio",
                        "unknown-model",
                        input_tokens=1000,
                        cached_tokens=0,
                        output_tokens=1000,
                    ),
                    0.0,
                )


class TestSyncPricingAndFx(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pricing = _import_echo_lib("echo_pricing")
        cls.telemetry = _import_echo_lib("echo_telemetry")

    async def test_sync_nominal_ecb_fallback_offline_and_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tel_db = os.path.join(tmp, "telemetry.db")
            webui_db = os.path.join(tmp, "webui.db")
            _init_webui_kv_db(webui_db)

            models_payload = {
                "google": {
                    "models": {
                        "gemini-4-carbon": {
                            "cost": {"input": 2.5, "cache_read": 0.25, "output": 15.0}
                        }
                    }
                }
            }
            frank_payload = {
                "date": "2026-12-20",
                "rates": {"EUR": 0.92, "GBP": 0.79, "JPY": 155.0, "CNY": 7.2},
            }
            client_ok = _FakeAsyncClient({
                self.pricing.MODELS_DEV_API_URL: _FakeHttpResponse(json_data=models_payload),
                self.pricing.FRANKFURTER_API_URL: _FakeHttpResponse(json_data=frank_payload),
            })

            res = await self.pricing.sync_pricing_and_fx(
                force=True, db_path=tel_db, webui_db_path=webui_db, client=client_ok
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["skipped"])
            self.assertGreaterEqual(res["models_synced"], 1)
            self.assertEqual(res["fx_synced"], 5)
            saved = self.pricing.load_pricing_config(force_refresh=True, webui_db_path=webui_db)
            self.assertEqual(saved["fx_source"], "frankfurter")
            self.assertEqual(saved["fx_as_of"], "2026-12-20")
            self.assertEqual(saved["fx_rates"]["EUR"], 0.92)
            self.assertIn("gemini-4-carbon", saved["models_dev_cache"])
            self.assertEqual(
                self.telemetry.get_fx_rate_for_day("2026-12-20", "EUR", db_path=tel_db),
                0.92,
            )

            # TTL frais avec force=False -> skip sans appel HTTP
            idle_client = _FakeAsyncClient({})
            res_skip = await self.pricing.sync_pricing_and_fx(
                force=False, db_path=tel_db, webui_db_path=webui_db, client=idle_client
            )
            self.assertTrue(res_skip["skipped"])
            self.assertEqual(idle_client.calls, [])

            # Fallback ECB quand Frankfurter échoue
            client_ecb = _FakeAsyncClient({
                self.pricing.MODELS_DEV_API_URL: _FakeHttpResponse(json_data=models_payload),
                self.pricing.FRANKFURTER_API_URL: RuntimeError("frankfurter down"),
                self.pricing.ECB_DAILY_XML_URL: _FakeHttpResponse(text=ECB_SAMPLE_XML),
            })
            res_ecb = await self.pricing.sync_pricing_and_fx(
                force=True, db_path=tel_db, webui_db_path=webui_db, client=client_ecb
            )
            self.assertTrue(res_ecb["ok"])
            saved_ecb = self.pricing.load_pricing_config(force_refresh=True, webui_db_path=webui_db)
            self.assertEqual(saved_ecb["fx_source"], "ecb")
            self.assertEqual(saved_ecb["fx_as_of"], "2026-12-18")
            self.assertAlmostEqual(saved_ecb["fx_rates"]["EUR"], 0.8, places=6)

            # Hors-ligne -> ne lève pas et préserve le dernier snapshot
            client_off = _FakeAsyncClient({
                self.pricing.MODELS_DEV_API_URL: RuntimeError("offline"),
                self.pricing.FRANKFURTER_API_URL: RuntimeError("offline"),
                self.pricing.ECB_DAILY_XML_URL: RuntimeError("offline"),
            })
            res_off = await self.pricing.sync_pricing_and_fx(
                force=True, db_path=tel_db, webui_db_path=webui_db, client=client_off
            )
            self.assertFalse(res_off["ok"])
            saved_off = self.pricing.load_pricing_config(force_refresh=True, webui_db_path=webui_db)
            self.assertEqual(saved_off["fx_rates"]["EUR"], 0.8)
            self.assertIn("gemini-4-carbon", saved_off["models_dev_cache"])
            self.assertTrue(saved_off["last_error"])

            # auto_sync_enabled=False -> skip quand force=False
            saved_off["auto_sync_enabled"] = False
            saved_off["last_models_sync_at"] = 0.0
            saved_off["last_fx_sync_at"] = 0.0
            self.pricing.save_pricing_config(saved_off, webui_db_path=webui_db)
            res_disabled = await self.pricing.sync_pricing_and_fx(
                force=False, db_path=tel_db, webui_db_path=webui_db, client=idle_client
            )
            self.assertTrue(res_disabled["skipped"])
            self.assertEqual(idle_client.calls, [])

    async def test_sync_uses_global_http_pool_without_closing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tel_db = os.path.join(tmp, "telemetry.db")
            webui_db = os.path.join(tmp, "webui.db")
            _init_webui_kv_db(webui_db)

            models_payload = {
                "google": {
                    "models": {
                        "gemini-4-carbon": {
                            "cost": {"input": 2.5, "cache_read": 0.25, "output": 15.0}
                        }
                    }
                }
            }
            frank_payload = {
                "date": "2026-12-20",
                "rates": {"EUR": 0.92, "GBP": 0.79, "JPY": 155.0, "CNY": 7.2},
            }
            fake = _FakeAsyncClient({
                self.pricing.MODELS_DEV_API_URL: _FakeHttpResponse(json_data=models_payload),
                self.pricing.FRANKFURTER_API_URL: _FakeHttpResponse(json_data=frank_payload),
            })

            with patch("echo_pricing._get_global_client", new=AsyncMock(return_value=fake)):
                res = await self.pricing.sync_pricing_and_fx(
                    force=True, db_path=tel_db, webui_db_path=webui_db, client=None
                )

            self.assertTrue(res["ok"])
            self.assertFalse(fake.closed)
            self.assertEqual(len(fake.calls), 2)
            for kw in fake.call_kwargs:
                self.assertIs(kw.get("follow_redirects"), True)
                self.assertEqual(kw.get("timeout"), 15.0)


class TestPricingAndTelemetryRouters(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pricing = _import_echo_lib("echo_pricing")
        cls.telemetry = _import_echo_lib("echo_telemetry")
        cls.pricing_router_mod, cls.pricing_user_dep = _load_router(
            "echo_pricing_router_under_test", PRICING_ROUTER_PATH
        )
        cls.telemetry_router_mod, cls.telemetry_user_dep = _load_router(
            "echo_telemetry_router_pricing_test", TELEMETRY_ROUTER_PATH
        )

    def _build_client(self, user_obj):
        app = FastAPI()
        app.include_router(self.pricing_router_mod.router, prefix="/echo/v1/pricing")
        app.include_router(self.telemetry_router_mod.router, prefix="/echo/v1/admin/telemetry")
        # Accès via la classe pour éviter le binding de méthode qui casserait dependency_overrides.
        app.dependency_overrides[type(self).pricing_user_dep] = lambda: user_obj
        app.dependency_overrides[type(self).telemetry_user_dep] = lambda: user_obj
        return TestClient(app)

    def test_rates_and_admin_pricing_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            webui_db = os.path.join(tmp, "webui.db")
            _init_webui_kv_db(webui_db)
            self.pricing.save_pricing_config(
                {
                    "default_currency": "USD",
                    "fx_rates": {"USD": 1.0, "EUR": 0.91},
                    "fx_as_of": "2026-12-20",
                    "fx_source": "frankfurter",
                },
                webui_db_path=webui_db,
            )
            with patch.dict(os.environ, {"DATA_DIR": tmp}, clear=False):
                self.pricing.invalidate_pricing_config_cache()
                non_admin = self._build_client(SimpleNamespace(id="u1", role="user"))
                r_rates = non_admin.get("/echo/v1/pricing/rates")
                self.assertEqual(r_rates.status_code, 200)
                self.assertEqual(r_rates.json()["fx_rates"]["EUR"], 0.91)
                self.assertIn("JPY", r_rates.json()["supported_currencies"])

                r_forbidden = non_admin.put(
                    "/echo/v1/admin/telemetry/pricing",
                    json={"default_currency": "EUR"},
                )
                self.assertEqual(r_forbidden.status_code, 403)

                admin = self._build_client(SimpleNamespace(id="admin1", role="admin"))
                r_get = admin.get("/echo/v1/admin/telemetry/pricing")
                self.assertEqual(r_get.status_code, 200)
                self.assertEqual(r_get.json()["default_currency"], "USD")

                r_bad = admin.put(
                    "/echo/v1/admin/telemetry/pricing",
                    json={"default_currency": "BTC"},
                )
                self.assertEqual(r_bad.status_code, 400)

                r_put = admin.put(
                    "/echo/v1/admin/telemetry/pricing",
                    json={"default_currency": "EUR", "auto_sync_enabled": False, "ttl_hours": 12},
                )
                self.assertEqual(r_put.status_code, 200)
                body = r_put.json()
                self.assertEqual(body["default_currency"], "EUR")
                self.assertFalse(body["auto_sync_enabled"])
                self.assertEqual(body["ttl_hours"], 12)
                reloaded = self.pricing.load_pricing_config(force_refresh=True, webui_db_path=webui_db)
                self.assertEqual(reloaded["default_currency"], "EUR")

                sync_mock = AsyncMock(return_value={
                    "ok": True,
                    "skipped": False,
                    "models_synced": 3,
                    "fx_synced": 5,
                    "errors": [],
                    "config": reloaded,
                })
                with patch.object(self.telemetry_router_mod, "sync_pricing_and_fx", sync_mock):
                    r_sync = admin.post("/echo/v1/admin/telemetry/pricing/sync")
                self.assertEqual(r_sync.status_code, 200)
                self.assertTrue(r_sync.json()["ok"])
                sync_mock.assert_awaited_once_with(force=True)

    def test_summary_historical_fx_conversion_and_usd_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tel_db = os.path.join(tmp, "telemetry.db")
            webui_db = os.path.join(tmp, "webui.db")
            _init_webui_kv_db(webui_db)
            now_utc = datetime.now(timezone.utc)
            dt_day1 = (now_utc - timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0)
            dt_day2 = (now_utc - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
            day1 = dt_day1.strftime("%Y-%m-%d")
            day2 = dt_day2.strftime("%Y-%m-%d")

            self.telemetry.upsert_fx_rates_daily(day1, {"EUR": 0.80}, source="frankfurter", db_path=tel_db)
            self.telemetry.upsert_fx_rates_daily(day2, {"EUR": 1.00}, source="frankfurter", db_path=tel_db)
            self.telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini-aistudio",
                model_id="gemini-helium",
                input_tokens=100,
                output_tokens=50,
                cost_usd=10.0,
                ts=dt_day1.timestamp(),
                db_path=tel_db,
            )
            self.telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini-codeassist",
                model_id="gemini-4-carbon",
                input_tokens=200,
                output_tokens=50,
                cost_usd=5.0,
                ts=dt_day2.timestamp(),
                db_path=tel_db,
            )

            self.pricing.save_pricing_config(
                {"default_currency": "USD", "fx_rates": {"USD": 1.0}},
                webui_db_path=webui_db,
            )
            admin = self._build_client(SimpleNamespace(id="admin1", role="admin"))
            with (
                patch.dict(os.environ, {"DATA_DIR": tmp}, clear=False),
                patch.object(self.telemetry_router_mod, "get_telemetry_db_path", return_value=tel_db),
                patch.object(
                    self.telemetry_router_mod,
                    "load_fx_rates_daily_series",
                    side_effect=lambda cur: self.telemetry.load_fx_rates_daily_series(cur, db_path=tel_db),
                ),
            ):
                self.pricing.invalidate_pricing_config_cache()
                resp = admin.get("/echo/v1/admin/telemetry/summary?days=14&currency=EUR")
                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                self.assertEqual(data["currency"], "EUR")
                self.assertAlmostEqual(data["totals"]["cost_usd"], 15.0, places=6)
                # Pondération jour par jour : 10*0.80 + 5*1.00 = 13.0 (≠ 15*1.00)
                self.assertAlmostEqual(data["totals"]["cost_converted"], 13.0, places=6)
                by_eng = {e["engine_id"]: e for e in data["by_engine"]}
                self.assertTrue(by_eng["gemini-aistudio"]["is_payg"])
                self.assertAlmostEqual(by_eng["gemini-aistudio"]["cost_converted"], 8.0, places=6)
                self.assertFalse(by_eng["gemini-codeassist"]["is_payg"])
                self.assertAlmostEqual(by_eng["gemini-codeassist"]["cost_converted"], 5.0, places=6)

            # Repli sur USD si aucun taux FX en base ni en cache
            empty_tel_db = os.path.join(tmp, "empty_telemetry.db")
            self.telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="gemini-aistudio",
                model_id="gemini-helium",
                cost_usd=2.0,
                ts=dt_day2.timestamp(),
                db_path=empty_tel_db,
            )
            with (
                patch.dict(os.environ, {"DATA_DIR": tmp}, clear=False),
                patch.object(self.telemetry_router_mod, "get_telemetry_db_path", return_value=empty_tel_db),
                patch.object(
                    self.telemetry_router_mod,
                    "load_fx_rates_daily_series",
                    side_effect=lambda cur: self.telemetry.load_fx_rates_daily_series(cur, db_path=empty_tel_db),
                ),
            ):
                self.pricing.invalidate_pricing_config_cache()
                resp_fb = admin.get("/echo/v1/admin/telemetry/summary?days=14&currency=EUR")
                self.assertEqual(resp_fb.status_code, 200)
                fb_data = resp_fb.json()
                self.assertEqual(fb_data["currency"], "USD")
                self.assertAlmostEqual(fb_data["totals"]["cost_converted"], 2.0, places=6)


if __name__ == "__main__":
    unittest.main()
