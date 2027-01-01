# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests anti-régression Gouvernance Panthéon Unifiée v2
author: Wilfried BARNAVON
version: 6.69.15.2
description: Suite unitaire isolée couvrant forced vs per_user strict, _admin, scheduler partagé, double écriture usage_ledger, context_window, discover_models, migration v1->v2 et cascades.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.69.15.2: Tests Lot 2 (héritage filtré admin_slot.params, absence double boost / Auto dans format_model_status_display, strip generationConfig dispatch_tool_cascade).
# 6.69.15.1: Ajout test_aistudio_http_400_granular_level_prune_and_v1_auto_heal (élagage niveau v2 et auto-heal v1).
# 6.69.7.1: Migration mocks EchoGeminiClient vers EchoEngineRouter.

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx
import orjson

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from fastapi import HTTPException  # noqa: E402
from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import patch_ephemeral_vault_key as _patch_ephemeral_vault_key  # noqa: E402

from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import (  # noqa: E402
    EchoEngineRouter,
    EngineRoleUnavailableError,
    dispatch_tool_cascade,
    get_engine,
    get_engine_spec,
    normalize_admin_models_config,
)
from engines.engine_db import EngineDbStore  # noqa: E402
from engines.gemini_aistudio import ENGINE_SPEC as AISTUDIO_SPEC, GeminiAiStudioEngine  # noqa: E402
from engines.ollama_client import ENGINE_SPEC as OLLAMA_SPEC, OllamaClientEngine  # noqa: E402
from engines.openai_compat import ENGINE_SPEC as OPENAI_SPEC, OpenAICompatEngine  # noqa: E402
from engines.runtime import EngineScheduler  # noqa: E402
from engines.specs import ContextWindowExceededError, PricingSpec, UsageReport  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeHttpClient:
    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def post(self, url: str, content=None, headers=None, follow_redirects=False, timeout=None) -> httpx.Response:
        self.calls.append({"method": "POST", "url": url, "headers": dict(headers or {})})
        return self._responses.pop(0)


def _base_v2_config(*, governance_mode: str | None = "per_user", **slot_overrides: dict) -> dict:
    pantheon = {
        "MODEL_ZEPHYR": {"mode": "per_user", "engine_id": "ollama-client", "model_id": "qwen3:8b", "params": {"context_window": 0}},
        "MODEL_APOLLO": {"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-helium", "params": {}},
        "MODEL_PROMETHEUS": {"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-4-neon", "params": {}},
        "MODEL_ATHENA": {"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-4-carbon", "params": {}},
        "MODEL_DIONYSOS": {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}},
        "MODEL_HERMES": {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}},
        "MODEL_PEITHO": {"mode": "per_user", "engine_id": "microsoft-edgetts", "model_id": "edge-tts", "params": {}},
        "MODEL_HEPHAESTUS": {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}},
    }
    pantheon.update(slot_overrides)
    cfg: dict = {
        "version": 2,
        "enabled_engines": ["ollama-client", "gemini-aistudio", "gemini-codeassist", "openai-compat", "microsoft-edgetts"],
        "engine_options": {
            "ollama-client": {"keep_alive": "15m"},
            "gemini-codeassist": {"enable_paid_credits": True},
        },
        "pantheon": pantheon,
    }
    if governance_mode is not None:
        cfg["governance_mode"] = governance_mode
    return cfg


class TestPantheonGovernanceV2(unittest.IsolatedAsyncioTestCase):
    """Tests unitaires de la gouvernance Panthéon v2, _admin et isolation per_user."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)

    def test_option_scopes(self) -> None:
        for eid in ("ollama-client", "openai-compat", "gemini-codeassist", "gemini-aistudio"):
            opts = {o.key: o.scope for o in get_engine_spec(eid).custom_options}
            self.assertEqual(opts.get("context_window"), "model", f"{eid}.context_window")
        self.assertEqual({o.key: o.scope for o in OLLAMA_SPEC.custom_options}["max_inflight"], "engine")
        self.assertEqual({o.key: o.scope for o in OLLAMA_SPEC.custom_options}["keep_alive"], "engine")
        self.assertEqual({o.key: o.scope for o in OPENAI_SPEC.custom_options}["max_inflight"], "engine")
        ca_opts = {o.key: o.scope for o in get_engine_spec("gemini-codeassist").custom_options}
        self.assertEqual(ca_opts["enable_paid_credits"], "engine")

    def test_mixed_chat_engines_per_user_and_forced_isolation(self) -> None:
        router = EchoEngineRouter()
        with tempfile.TemporaryDirectory() as tmp:
            admin_root = resolve_admin_engines_root(tmp)
            # Seul _admin dispose de credentials Ollama & AI Studio
            EchoStateManager(user_id=ECHO_ADMIN_CRED_UID, db_root_dir=admin_root).save_engine_credentials(
                "ollama-client", "endpoint_bearer", {"base_url": "http://192.168.1.50:11434"}
            )
            EchoStateManager(user_id=ECHO_ADMIN_CRED_UID, db_root_dir=admin_root).save_engine_credentials(
                "gemini-aistudio", "secret_slots", {"primary_api_key": "fake-test-key-admin-0001"}
            )

            # Option 2 : deux paliers chat sur des moteurs différents sans verrou CHAT_ENGINE
            cfg_per_user = _base_v2_config()
            eng_z, mod_z, opts_z = router.resolve_binding("u1", "MODEL_ZEPHYR", admin_config_override=cfg_per_user, users_root=tmp)
            eng_a, mod_a, opts_a = router.resolve_binding("u1", "MODEL_ATHENA", admin_config_override=cfg_per_user, users_root=tmp)
            self.assertEqual((eng_z.spec.engine_id, mod_z.id), ("ollama-client", "qwen3:8b"))
            self.assertEqual((eng_a.spec.engine_id, mod_a.id), ("gemini-aistudio", "gemini-4-carbon"))
            # Choix 1 strict : per_user ne pointe JAMAIS vers _admin
            self.assertEqual((opts_z["_binding_mode"], opts_z["_cred_user_id"], opts_z["_cred_users_root"]), ("per_user", "u1", tmp))
            self.assertEqual((opts_a["_binding_mode"], opts_a["_cred_user_id"], opts_a["_cred_users_root"]), ("per_user", "u1", tmp))

            with mock.patch("engines.load_admin_models_config", return_value=cfg_per_user):
                self.assertFalse(router.has_active_credentials("u1", logical_model_key="MODEL_ZEPHYR", users_root=tmp))
                self.assertFalse(router.has_active_credentials("u1", logical_model_key="MODEL_ATHENA", users_root=tmp))

            # Forced global : utilise _admin + resolve_admin_engines_root(users_root) sur TOUS les slots
            cfg_forced = _base_v2_config(
                governance_mode="forced",
                MODEL_ZEPHYR={"mode": "per_user", "engine_id": "ollama-client", "model_id": "qwen3:14b", "params": {"context_window": 32768}},
            )
            eng_f, mod_f, opts_f = router.resolve_binding("u1", "MODEL_ZEPHYR", admin_config_override=cfg_forced, users_root=tmp)
            eng_fa, mod_fa, opts_fa = router.resolve_binding("u1", "MODEL_APOLLO", admin_config_override=cfg_forced, users_root=tmp)
            self.assertEqual((eng_f.spec.engine_id, mod_f.id), ("ollama-client", "qwen3:14b"))
            self.assertEqual((eng_fa.spec.engine_id, mod_fa.id), ("gemini-aistudio", "gemini-helium"))
            self.assertEqual(opts_f["_binding_mode"], "forced")
            self.assertEqual(opts_f["_cred_user_id"], ECHO_ADMIN_CRED_UID)
            self.assertEqual(opts_f["_cred_users_root"], admin_root)
            self.assertEqual(opts_f["keep_alive"], "15m")
            self.assertEqual(opts_fa["_binding_mode"], "forced")
            self.assertEqual(opts_fa["_cred_user_id"], ECHO_ADMIN_CRED_UID)
            self.assertEqual(opts_fa["_cred_users_root"], admin_root)
            with mock.patch("engines.load_admin_models_config", return_value=cfg_forced):
                self.assertTrue(router.has_active_credentials("u1", logical_model_key="MODEL_ZEPHYR", users_root=tmp))
                self.assertTrue(router.has_active_credentials("u1", logical_model_key="MODEL_APOLLO", users_root=tmp))

    def test_forced_mode_ignores_legacy_chat_engine_in_bindings_override(self) -> None:
        router = EchoEngineRouter()
        cfg_forced = _base_v2_config(
            governance_mode="forced",
            MODEL_ZEPHYR={"mode": "forced", "engine_id": "gemini-aistudio", "model_id": "gemini-3.8-flash", "params": {}},
        )
        legacy_user_bindings = {
            "CHAT_ENGINE": {"engine_id": "gemini-codeassist", "tech_model_id": "", "options": {}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            # Un bindings_override utilisateur avec CHAT_ENGINE legacy ne doit PAS contourner forced
            eng_f, mod_f, opts_f = router.resolve_binding(
                "u1",
                "MODEL_ZEPHYR",
                bindings_override=legacy_user_bindings,
                admin_config_override=cfg_forced,
                users_root=tmp,
            )
            self.assertEqual((eng_f.spec.engine_id, mod_f.id), ("gemini-aistudio", "gemini-3.8-flash"))
            self.assertEqual(opts_f["_binding_mode"], "forced")
            self.assertEqual(opts_f["_cred_user_id"], ECHO_ADMIN_CRED_UID)

            # Un sealed_engine_id_override explicite (evals) continue de prévaloir
            eng_ov, _, opts_ov = router.resolve_binding(
                "u1",
                "MODEL_ZEPHYR",
                bindings_override=legacy_user_bindings,
                admin_config_override=cfg_forced,
                users_root=tmp,
                sealed_engine_id_override="gemini-codeassist",
            )
            self.assertEqual(eng_ov.spec.engine_id, "gemini-codeassist")
            self.assertEqual(opts_ov["_binding_mode"], "forced")
            self.assertEqual(opts_ov["_cred_user_id"], "u1")

    def test_legacy_slot_forced_migrates_to_global_governance_mode(self) -> None:
        # Config sans governance_mode avec un seul slot forced -> migration globale vers forced
        legacy_mixed = _base_v2_config(
            governance_mode=None,
            MODEL_ZEPHYR={"mode": "forced", "engine_id": "ollama-client", "model_id": "qwen3:8b", "params": {}},
        )
        normalized_forced = normalize_admin_models_config(legacy_mixed)
        self.assertEqual(normalized_forced["governance_mode"], "forced")
        self.assertTrue(all(slot["mode"] == "forced" for slot in normalized_forced["pantheon"].values()))

        # Config sans governance_mode ni slot forced -> per_user global
        legacy_user = _base_v2_config(governance_mode=None)
        normalized_user = normalize_admin_models_config(legacy_user)
        self.assertEqual(normalized_user["governance_mode"], "per_user")
        self.assertTrue(all(slot["mode"] == "per_user" for slot in normalized_user["pantheon"].values()))

        # Config brute non-dict -> per_user global
        normalized_none = normalize_admin_models_config(None)
        self.assertEqual(normalized_none["governance_mode"], "per_user")
        self.assertTrue(all(slot["mode"] == "per_user" for slot in normalized_none["pantheon"].values()))

        # governance_mode explicite prime sur d'éventuels modes slot divergents
        explicit_per_user = _base_v2_config(
            governance_mode="per_user",
            MODEL_ZEPHYR={"mode": "forced", "engine_id": "ollama-client", "model_id": "qwen3:8b", "params": {}},
        )
        normalized_override = normalize_admin_models_config(explicit_per_user)
        self.assertEqual(normalized_override["governance_mode"], "per_user")
        self.assertTrue(all(slot["mode"] == "per_user" for slot in normalized_override["pantheon"].values()))

        router = EchoEngineRouter()
        with tempfile.TemporaryDirectory() as tmp:
            admin_root = resolve_admin_engines_root(tmp)
            EchoStateManager(user_id=ECHO_ADMIN_CRED_UID, db_root_dir=admin_root).save_engine_credentials(
                "ollama-client", "endpoint_bearer", {"base_url": "http://192.168.1.50:11434"}
            )
            _, _, opts = router.resolve_binding("u1", "MODEL_ZEPHYR", admin_config_override=explicit_per_user, users_root=tmp)
            self.assertEqual((opts["_binding_mode"], opts["_cred_user_id"], opts["_cred_users_root"]), ("per_user", "u1", tmp))
            with mock.patch("engines.load_admin_models_config", return_value=explicit_per_user):
                self.assertFalse(router.has_active_credentials("u1", logical_model_key="MODEL_ZEPHYR", users_root=tmp))

    async def test_scheduler_shared_for_admin_distinct_for_per_user(self) -> None:
        scheduler = EngineScheduler()
        loop = asyncio.get_running_loop()
        p_admin_1 = scheduler._get_primitive(loop, "u1", OLLAMA_SPEC, cred_user_id=ECHO_ADMIN_CRED_UID)
        p_admin_2 = scheduler._get_primitive(loop, "u2", OLLAMA_SPEC, cred_user_id=ECHO_ADMIN_CRED_UID)
        p_u1 = scheduler._get_primitive(loop, "u1", OLLAMA_SPEC)
        p_u2 = scheduler._get_primitive(loop, "u2", OLLAMA_SPEC)
        self.assertIs(p_admin_1, p_admin_2)
        self.assertIsNot(p_u1, p_u2)
        self.assertIsNot(p_u1, p_admin_1)

    async def test_double_write_usage_ledger_in_forced_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            admin_root = resolve_admin_engines_root(tmp)
            fake_cfg = {
                "models_dev_cache": {
                    "gpt-4o": {"input_per_1m_usd": 2.5, "cached_per_1m_usd": 0.0, "output_per_1m_usd": 10.0, "as_of": "2026-12-22", "source_id": "openai/gpt-4o"},
                }
            }
            # 1. OpenAI Compatible
            oai = OpenAICompatEngine()
            oai_client = _FakeHttpClient(
                [httpx.Response(200, content=orjson.dumps({"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}))]
            )
            with (
                mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("https://api.openai.com/v1", "")),
                mock.patch("engines.openai_compat.driver._get_global_client", new=mock.AsyncMock(return_value=oai_client)),
                mock.patch("echo_pricing.load_pricing_config", return_value=fake_cfg),
            ):
                await oai.call(
                    "gpt-4o", {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}, "u_real",
                    users_root=tmp, cred_user_id=ECHO_ADMIN_CRED_UID, cred_users_root=admin_root,
                )
            u_sum = EngineDbStore(OPENAI_SPEC, users_root=tmp).get_usage_summary("u_real")
            a_sum = EngineDbStore(OPENAI_SPEC, users_root=admin_root).get_usage_summary(ECHO_ADMIN_CRED_UID)
            self.assertEqual(u_sum["gpt-4o"]["requests_count"], 1)
            self.assertEqual(a_sum["gpt-4o"]["requests_count"], 1)

            # 2. Gemini AI Studio
            ais = GeminiAiStudioEngine()
            ais_client = _FakeHttpClient(
                [httpx.Response(200, content=orjson.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]}}], "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 20}}))]
            )
            with (
                mock.patch("engines.gemini_aistudio.driver.resolve_aistudio_keys", return_value=["fake-test-key-user-0002"]),
                mock.patch("engines.gemini_aistudio.driver._get_global_client", new=mock.AsyncMock(return_value=ais_client)),
                mock.patch("echo_pricing.load_pricing_config", return_value=fake_cfg),
            ):
                await ais.call(
                    "gemini-4-carbon", {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}, "u_real",
                    users_root=tmp, cred_user_id=ECHO_ADMIN_CRED_UID, cred_users_root=admin_root,
                )
            u_ais = EngineDbStore(AISTUDIO_SPEC, users_root=tmp).get_usage_summary("u_real")
            a_ais = EngineDbStore(AISTUDIO_SPEC, users_root=admin_root).get_usage_summary(ECHO_ADMIN_CRED_UID)
            self.assertEqual(u_ais["gemini-4-carbon"]["requests_count"], 1)
            self.assertEqual(a_ais["gemini-4-carbon"]["requests_count"], 1)

    def test_context_window_unclipped_on_heuristic_clamped_on_static(self) -> None:
        oai = OpenAICompatEngine()
        ol = OllamaClientEngine()
        ais = GeminiAiStudioEngine()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("echo_pricing.load_pricing_config", return_value={"models_dev_cache": {}}):
                oai_spec = oai.build_dynamic_model_spec("unknown-llm", "chat")
                self.assertEqual(oai.resolve_effective_model_spec("u1", oai_spec, {"context_window": 262144}, users_root=tmp).max_input_tokens, 262144)
                self.assertEqual(oai.resolve_effective_model_spec("u1", oai_spec, {"context_window": 0}, users_root=tmp).max_input_tokens, 128000)

            ol_spec = ol.build_dynamic_model_spec("uncached:7b", "chat")
            self.assertEqual(ol.resolve_effective_model_spec("u1", ol_spec, {"context_window": 65536}, users_root=tmp).max_input_tokens, 65536)

            ais_spec = ais.build_dynamic_model_spec("gemini-4-carbon", "chat")
            self.assertEqual(ais.resolve_effective_model_spec("u1", ais_spec, {"context_window": 9_000_000}, users_root=tmp).max_input_tokens, 1_048_576)

    async def test_discover_models_static_and_dynamic(self) -> None:
        from engines.gemini_aistudio.discovery import clear_discovery_cache

        ca_models = await get_engine("gemini-codeassist").discover_models("u1")
        self.assertTrue(any(m["id"] == "gemini-4-carbon-high" for m in ca_models))

        ais = GeminiAiStudioEngine()
        ol = OllamaClientEngine()
        oai = OpenAICompatEngine()
        with tempfile.TemporaryDirectory() as tmp:
            clear_discovery_cache()
            self.addCleanup(clear_discovery_cache)
            self.assertEqual(await ais.discover_models("u_no_cred", users_root=tmp), [])
            self.assertEqual(await ol.discover_models("u_no_cred", users_root=tmp), [])
            self.assertEqual(await oai.discover_models("u_no_cred", users_root=tmp), [])

            fake_entries = [
                {
                    "id": "gemini-2.5-custom",
                    "label": "Gemini 2.5 Custom",
                    "roles": frozenset({"chat", "distill", "stt"}),
                    "max_input_tokens": 524288,
                    "max_output_tokens": 16384,
                },
                {
                    "id": "gemini-custom-image",
                    "label": "Gemini Custom Image",
                    "roles": frozenset({"image_gen"}),
                    "max_input_tokens": 65536,
                    "max_output_tokens": None,
                },
            ]
            with (
                mock.patch("engines.gemini_aistudio.discovery.resolve_aistudio_keys", return_value=["fake-key-disc-1"]),
                mock.patch("engines.gemini_aistudio.discovery.probe_aistudio_models", new=mock.AsyncMock(return_value=(True, "", fake_entries))),
            ):
                ais_chat = await ais.discover_models("u1", role="chat", users_root=tmp)
                ais_img = await ais.discover_models("u1", role="image_gen", users_root=tmp)
            self.assertEqual([m["id"] for m in ais_chat], ["gemini-2.5-custom"])
            self.assertEqual(ais_chat[0]["max_input_tokens"], 524288)
            self.assertEqual(ais_chat[0]["max_output_tokens"], 16384)
            self.assertEqual([m["id"] for m in ais_img], ["gemini-custom-image"])
            self.assertIsNone(ais_img[0]["max_output_tokens"])

            with (
                mock.patch("engines.ollama_client.driver.resolve_ollama_credentials", return_value=("http://192.168.1.50:11434", "")),
                mock.patch("engines.ollama_client.driver.probe_ollama_tags", new=mock.AsyncMock(return_value=(True, "", ["qwen3:8b", "llama3:8b"]))),
            ):
                ol_models = await ol.discover_models("u1", users_root=tmp)
            self.assertEqual([m["id"] for m in ol_models], ["qwen3:8b", "llama3:8b"])

            with (
                mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("https://api.openai.com/v1", "")),
                mock.patch("engines.openai_compat.driver.probe_openai_models", new=mock.AsyncMock(return_value=(True, "", ["gpt-4.1", "o4-mini"]))),
            ):
                oai_models = await oai.discover_models("u1", users_root=tmp)
            self.assertEqual([m["id"] for m in oai_models], ["gpt-4.1", "o4-mini"])

    def test_v1_to_v2_and_legacy_user_bindings_migration(self) -> None:
        v1_admin = {
            "enabled_engines": ["gemini-aistudio", "microsoft-edgetts"],
            "default_chat_engine": "gemini-aistudio",
            "default_bindings": {
                "MODEL_APOLLO": {"engine_id": "gemini-aistudio", "tech_model_id": "gemini-4-neon"},
            },
        }
        v2 = normalize_admin_models_config(v1_admin)
        self.assertEqual(v2["version"], 2)
        self.assertEqual(v2["pantheon"]["MODEL_APOLLO"]["engine_id"], "gemini-aistudio")
        self.assertEqual(v2["pantheon"]["MODEL_APOLLO"]["model_id"], "gemini-4-neon")
        self.assertEqual(v2["pantheon"]["MODEL_APOLLO"]["mode"], "per_user")

        router = EchoEngineRouter()
        legacy_user = {
            "CHAT_ENGINE": {"engine_id": "ollama-client", "options": {"model_zephyr": "qwen3:8b", "keep_alive": "20m", "context_window": 32768}},
        }
        eng, mod, opts = router.resolve_binding("u_leg", "MODEL_ZEPHYR", bindings_override=legacy_user, admin_config_override=_base_v2_config())
        self.assertEqual((eng.spec.engine_id, mod.id, mod.max_input_tokens), ("ollama-client", "qwen3:8b", 32768))
        self.assertEqual(opts.get("keep_alive"), "20m")

    async def test_cascade_skips_missing_creds_and_propagates_context_overflow(self) -> None:
        router = EchoEngineRouter()
        cwe = ContextWindowExceededError("MODEL_ZEPHYR", "small-m", 50000, 32768, 30000)

        with (
            mock.patch.object(router, "_prepare_dispatch", side_effect=[EngineRoleUnavailableError("MODEL_APOLLO", "chat"), (get_engine("gemini-aistudio"), AISTUDIO_SPEC.models["gemini-3.5-flash-lite"], {}, {"cred_user_id": "u1"})]),
            mock.patch.object(GeminiAiStudioEngine, "call", new=mock.AsyncMock(return_value={"ok": True})),
        ):
            res, used_key, _ = await router.call_cascade("u1", "MODEL_APOLLO", {"contents": []})
            self.assertEqual(res, {"ok": True})
            self.assertEqual(used_key, "MODEL_ZEPHYR")

        with mock.patch.object(router, "_prepare_dispatch", side_effect=cwe):
            with self.assertRaises(ContextWindowExceededError):
                await router.call_cascade("u1", "MODEL_ZEPHYR", {"contents": []})

        with (
            mock.patch.object(EchoEngineRouter, "call", new=mock.AsyncMock(side_effect=[EngineRoleUnavailableError("MODEL_APOLLO", "chat"), cwe])),
            mock.patch("echo_core.clamp_model", return_value="MODEL_APOLLO"),
        ):
            with self.assertRaises(ContextWindowExceededError):
                await dispatch_tool_cascade(target_model_key="MODEL_APOLLO", payload={"contents": []}, user_id="u1")


class TestPantheonRouterHelpers(unittest.TestCase):
    """Tests ciblés de build_logical_models_meta() et _build_admin_models_response()."""

    @staticmethod
    def _load_router_modules() -> tuple[types.ModuleType, types.ModuleType]:
        owui_pkg = types.ModuleType("open_webui")
        echo_pkg = types.ModuleType("echo_server.echo")
        routers_pkg = types.ModuleType("echo_server.echo.routers")
        routers_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo" / "routers")]

        http_utils_mod = types.ModuleType("echo_server.echo.http_utils")
        http_utils_mod.get_echo_verified_user = lambda: None
        http_utils_mod.resolve_api_lang = lambda *_a, **_kw: "fr"

        runtime_mod = types.ModuleType("echo_server.echo.runtime")
        runtime_mod.ensure_echo_sys_path = lambda: None

        identity_mod = types.ModuleType("echo_server.echo.identity_bridge")
        identity_mod.ensure_user_identity_db = lambda *_a, **_kw: None

        stubs = {
            "open_webui": owui_pkg,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.routers": routers_pkg,
            "echo_server.echo.http_utils": http_utils_mod,
            "echo_server.echo.runtime": runtime_mod,
            "echo_server.echo.identity_bridge": identity_mod,
        }
        routers_dir = BACKEND_DIR / "echo_server" / "echo" / "routers"
        helpers_spec = importlib.util.spec_from_file_location(
            "echo_server.echo.routers._engine_auth_helpers",
            str(routers_dir / "_engine_auth_helpers.py"),
        )
        assert helpers_spec and helpers_spec.loader
        helpers_mod = importlib.util.module_from_spec(helpers_spec)
        admin_spec = importlib.util.spec_from_file_location(
            "test_pantheon_models_admin",
            str(routers_dir / "models_admin.py"),
        )
        assert admin_spec and admin_spec.loader
        admin_mod = importlib.util.module_from_spec(admin_spec)
        with mock.patch.dict(sys.modules, stubs):
            sys.modules["echo_server.echo.routers._engine_auth_helpers"] = helpers_mod
            helpers_spec.loader.exec_module(helpers_mod)
            sys.modules["test_pantheon_models_admin"] = admin_mod
            admin_spec.loader.exec_module(admin_mod)
        return helpers_mod, admin_mod

    def test_build_logical_models_meta_labels_icons_and_roles(self) -> None:
        helpers_mod, _ = self._load_router_modules()
        meta = helpers_mod.build_logical_models_meta()
        self.assertEqual(len(meta), 8)
        by_key = {entry["key"]: entry for entry in meta}
        for key, entry in by_key.items():
            self.assertIsInstance(entry.get("label"), str)
            self.assertTrue(entry["label"], f"label vide pour {key}")
            self.assertIsInstance(entry.get("label_i18n"), str)
            self.assertTrue(entry["label_i18n"], f"label_i18n vide pour {key}")
            self.assertIsInstance(entry.get("icon"), str)
            self.assertTrue(entry["icon"], f"icon vide pour {key}")
        self.assertEqual(by_key["MODEL_DIONYSOS"]["role"], "distill")
        self.assertEqual(by_key["MODEL_HEPHAESTUS"]["role"], "image_gen")

    def test_build_admin_models_response_populates_usage_ledger_quota(self) -> None:
        _, admin_mod = self._load_router_modules()
        admin_cfg = _base_v2_config()
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineDbStore(OPENAI_SPEC, users_root=tmp)
            store.record_usage(
                ECHO_ADMIN_CRED_UID,
                "gpt-4.1",
                UsageReport(uncached_input=200, output_text=50),
                pricing=PricingSpec(input_per_1m_usd=2.0, output_per_1m_usd=8.0),
            )
            with mock.patch.object(admin_mod, "resolve_admin_engines_root", return_value=tmp):
                resp = admin_mod._build_admin_models_response(admin_cfg)

        by_eid = {ed["engine_id"]: ed for ed in resp["engines"]}
        openai_quota = by_eid["openai-compat"]["quota"]
        self.assertIsNotNone(openai_quota)
        self.assertEqual(openai_quota["mode"], "usage_ledger")
        self.assertEqual(openai_quota["totals"]["requests_count"], 1)
        self.assertEqual(openai_quota["totals"]["input_tokens"], 200)
        self.assertEqual(openai_quota["totals"]["output_tokens"], 50)
        self.assertEqual(openai_quota["by_model"]["gpt-4.1"]["requests_count"], 1)
        self.assertIsNone(by_eid["microsoft-edgetts"]["quota"])

    @staticmethod
    def _load_llm_auth_router() -> types.ModuleType:
        owui_pkg = types.ModuleType("open_webui")
        echo_pkg = types.ModuleType("echo_server.echo")
        routers_pkg = types.ModuleType("echo_server.echo.routers")
        routers_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo" / "routers")]

        http_utils_mod = types.ModuleType("echo_server.echo.http_utils")
        http_utils_mod.get_echo_verified_user = lambda: None
        http_utils_mod.resolve_api_lang = lambda *_a, **_kw: "fr"

        runtime_mod = types.ModuleType("echo_server.echo.runtime")
        runtime_mod.ensure_echo_sys_path = lambda: None

        identity_mod = types.ModuleType("echo_server.echo.identity_bridge")
        identity_mod.ensure_user_identity_db = lambda *_a, **_kw: None

        stubs = {
            "open_webui": owui_pkg,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.routers": routers_pkg,
            "echo_server.echo.http_utils": http_utils_mod,
            "echo_server.echo.runtime": runtime_mod,
            "echo_server.echo.identity_bridge": identity_mod,
        }
        routers_dir = BACKEND_DIR / "echo_server" / "echo" / "routers"
        helpers_spec = importlib.util.spec_from_file_location(
            "echo_server.echo.routers._engine_auth_helpers",
            str(routers_dir / "_engine_auth_helpers.py"),
        )
        assert helpers_spec and helpers_spec.loader
        helpers_mod = importlib.util.module_from_spec(helpers_spec)
        llm_auth_spec = importlib.util.spec_from_file_location(
            "test_pantheon_llm_auth",
            str(routers_dir / "llm_auth.py"),
        )
        assert llm_auth_spec and llm_auth_spec.loader
        llm_auth_mod = importlib.util.module_from_spec(llm_auth_spec)
        with mock.patch.dict(sys.modules, stubs):
            sys.modules["echo_server.echo.routers._engine_auth_helpers"] = helpers_mod
            helpers_spec.loader.exec_module(helpers_mod)
            sys.modules["test_pantheon_llm_auth"] = llm_auth_mod
            llm_auth_spec.loader.exec_module(llm_auth_mod)
        return llm_auth_mod

    def test_llm_auth_thinking_level_validation_and_persistence(self) -> None:
        llm_auth_mod = self._load_llm_auth_router()
        admin_cfg = _base_v2_config()
        fake_user = types.SimpleNamespace(id="u_thinking", email="u@test.local", name="Tester")

        with tempfile.TemporaryDirectory() as tmp:
            def _make_sm(user_id: str, chat_id=None):
                return EchoStateManager(user_id=user_id, chat_id=chat_id, db_root_dir=tmp)

            with (
                mock.patch.object(llm_auth_mod, "EchoStateManager", side_effect=_make_sm),
                mock.patch.object(llm_auth_mod, "load_admin_models_config", return_value=admin_cfg),
                mock.patch.object(llm_auth_mod, "is_admin_pantheon_explicit", return_value=True),
                mock.patch.object(
                    llm_auth_mod,
                    "build_engine_status_list",
                    return_value=[],
                ),
            ):
                # 1. Niveau thinking_level valide persisté et retourné par GET /status
                payload_ok = llm_auth_mod.UserBindingsPayload(
                    pantheon_overrides={
                        "MODEL_ZEPHYR": {
                            "engine_id": "gemini-aistudio",
                            "model_id": "gemini-4-carbon",
                            "params": {"thinking_level": "high"},
                        }
                    }
                )
                put_res = asyncio.run(llm_auth_mod.put_user_bindings(payload_ok, request=None, user=fake_user))
                self.assertEqual(
                    put_res["user_bindings"]["MODEL_ZEPHYR"]["options"].get("thinking_level"),
                    "high",
                )
                status_res = asyncio.run(
                    llm_auth_mod.get_llm_auth_status(refresh=False, chat_id=None, request=None, user=fake_user)
                )
                self.assertEqual(
                    status_res["user_bindings"]["MODEL_ZEPHYR"]["options"].get("thinking_level"),
                    "high",
                )

                # 2. Chaîne vide retire la clé thinking_level
                payload_clear = llm_auth_mod.UserBindingsPayload(
                    pantheon_overrides={
                        "MODEL_ZEPHYR": {
                            "engine_id": "gemini-aistudio",
                            "model_id": "gemini-4-carbon",
                            "params": {"thinking_level": "   "},
                        }
                    }
                )
                clear_res = asyncio.run(
                    llm_auth_mod.put_user_bindings(payload_clear, request=None, user=fake_user)
                )
                self.assertNotIn(
                    "thinking_level",
                    clear_res["user_bindings"]["MODEL_ZEPHYR"]["options"],
                )
                status_after_clear = asyncio.run(
                    llm_auth_mod.get_llm_auth_status(refresh=False, chat_id=None, request=None, user=fake_user)
                )
                self.assertNotIn(
                    "thinking_level",
                    status_after_clear["user_bindings"]["MODEL_ZEPHYR"]["options"],
                )

                # 3. Niveau invalide sur modèle statique -> HTTP 400 (xhigh absent de gemini-4-carbon)
                payload_bad = llm_auth_mod.UserBindingsPayload(
                    pantheon_overrides={
                        "MODEL_ZEPHYR": {
                            "engine_id": "gemini-aistudio",
                            "model_id": "gemini-4-carbon",
                            "params": {"thinking_level": "xhigh"},
                        }
                    }
                )
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(llm_auth_mod.put_user_bindings(payload_bad, request=None, user=fake_user))
                self.assertEqual(ctx.exception.status_code, 400)

    def test_models_admin_thinking_level_validation_and_normalization(self) -> None:
        _, admin_mod = self._load_router_modules()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(admin_mod, "resolve_admin_engines_root", return_value=tmp):
                # 1. Niveau valide conservé sur gemini-4-carbon-high
                cfg_ok = _base_v2_config(
                    MODEL_ATHENA={
                        "mode": "per_user",
                        "engine_id": "gemini-codeassist",
                        "model_id": "gemini-4-carbon-high",
                        "params": {"thinking_level": "high"},
                    }
                )
                norm_ok = admin_mod._validate_and_normalize_payload(
                    admin_mod.AdminModelsConfigPayload(**cfg_ok),
                    "fr",
                )
                self.assertEqual(
                    norm_ok["pantheon"]["MODEL_ATHENA"]["params"].get("thinking_level"),
                    "high",
                )

                # 2. Chaîne vide / espaces supprimée
                cfg_clear = _base_v2_config(
                    MODEL_ATHENA={
                        "mode": "per_user",
                        "engine_id": "gemini-codeassist",
                        "model_id": "gemini-4-carbon-high",
                        "params": {"thinking_level": "   "},
                    }
                )
                norm_clear = admin_mod._validate_and_normalize_payload(
                    admin_mod.AdminModelsConfigPayload(**cfg_clear),
                    "fr",
                )
                self.assertNotIn(
                    "thinking_level",
                    norm_clear["pantheon"]["MODEL_ATHENA"]["params"],
                )

                # 3. Niveau invalide -> HTTP 400
                cfg_bad = _base_v2_config(
                    MODEL_ATHENA={
                        "mode": "per_user",
                        "engine_id": "gemini-codeassist",
                        "model_id": "gemini-4-carbon-high",
                        "params": {"thinking_level": "xhigh"},
                    }
                )
                with self.assertRaises(HTTPException) as ctx:
                    admin_mod._validate_and_normalize_payload(
                        admin_mod.AdminModelsConfigPayload(**cfg_bad),
                        "fr",
                    )
                self.assertEqual(ctx.exception.status_code, 400)


class TestLot2MaxOutputRouterAndAutoContinueGuard(unittest.IsolatedAsyncioTestCase):
    """Tests Lot 2 : max_output_tokens dans llm_auth, filtrage engine_options et garde Auto-Continue."""

    @staticmethod
    def _ensure_owui_stubs() -> None:
        if "open_webui" in sys.modules and hasattr(sys.modules.get("open_webui.tools.builtin"), "TaskItem"):
            return

        def _noop(*_a, **_kw):
            return None

        class _TaskItem:
            pass

        class _FolderForm:
            pass

        class _DummyChats:
            @staticmethod
            async def get_chat_by_id_and_user_id(*_a, **_kw):
                return None

            @staticmethod
            async def get_chat_list_by_user_id_and_tag_name(*_a, **_kw):
                return []

        mod_root = types.ModuleType("open_webui")
        mod_root.__path__ = []
        mod_tools = types.ModuleType("open_webui.tools")
        mod_builtin = types.ModuleType("open_webui.tools.builtin")
        for fn_name in (
            "search_calendar_events",
            "create_calendar_event",
            "update_calendar_event",
            "delete_calendar_event",
            "create_automation",
            "update_automation",
            "toggle_automation",
            "delete_automation",
            "create_tasks",
            "update_task",
            "_get_user_tz",
            "_ns_to_dt",
        ):
            setattr(mod_builtin, fn_name, _noop)
        mod_builtin.TaskItem = _TaskItem

        mod_models = types.ModuleType("open_webui.models")
        mod_models.__path__ = []
        mod_folders = types.ModuleType("open_webui.models.folders")
        mod_folders.Folders = object
        mod_folders.FolderForm = _FolderForm
        mod_chats = types.ModuleType("open_webui.models.chats")
        mod_chats.Chats = _DummyChats
        mod_chats.is_internal_chat = lambda *_a, **_kw: False
        mod_tags = types.ModuleType("open_webui.models.tags")
        mod_tags.Tags = object
        mod_auto = types.ModuleType("open_webui.models.automations")
        mod_auto.Automations = object
        mod_cal = types.ModuleType("open_webui.models.calendar")
        mod_cal.CalendarEvents = object
        mod_utils = types.ModuleType("open_webui.utils")
        mod_utils.__path__ = []
        mod_channels = types.ModuleType("open_webui.utils.channels")
        mod_channels.extract_mentions = lambda _c: []
        mod_channels.replace_mentions = lambda c: c
        mod_chat_id = types.ModuleType("open_webui.utils.chat_id")
        mod_chat_id.is_saved_chat_id = lambda *_a, **_kw: True

        for name, mod in (
            ("open_webui", mod_root),
            ("open_webui.tools", mod_tools),
            ("open_webui.tools.builtin", mod_builtin),
            ("open_webui.models", mod_models),
            ("open_webui.models.folders", mod_folders),
            ("open_webui.models.chats", mod_chats),
            ("open_webui.models.tags", mod_tags),
            ("open_webui.models.automations", mod_auto),
            ("open_webui.models.calendar", mod_cal),
            ("open_webui.utils", mod_utils),
            ("open_webui.utils.channels", mod_channels),
            ("open_webui.utils.chat_id", mod_chat_id),
        ):
            sys.modules[name] = mod

    @classmethod
    def _load_orchestrator(cls):
        cls._ensure_owui_stubs()
        mod_name = "echo_test_orchestrator_lot2"
        if mod_name in sys.modules:
            return sys.modules[mod_name]
        spec = importlib.util.spec_from_file_location(
            mod_name,
            str(REPO_ROOT / "10-owui-pipes" / "echo_orchestrator.py"),
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    def test_effective_bindings_exposes_max_output_tokens_default_and_override(self) -> None:
        _patch_ephemeral_vault_key(self)
        llm_auth_mod = TestPantheonRouterHelpers._load_llm_auth_router()
        admin_cfg = _base_v2_config(
            MODEL_APOLLO={
                "mode": "per_user",
                "engine_id": "gemini-aistudio",
                "model_id": "gemini-4-carbon",
                "params": {},
            }
        )
        fake_user = types.SimpleNamespace(id="u_mot_bind", email="u@test.local", name="Tester")

        with tempfile.TemporaryDirectory() as tmp:
            def _make_sm(user_id: str, chat_id=None):
                return EchoStateManager(user_id=user_id, chat_id=chat_id, db_root_dir=tmp)

            with (
                mock.patch.object(llm_auth_mod, "EchoStateManager", side_effect=_make_sm),
                mock.patch.object(llm_auth_mod, "load_admin_models_config", return_value=admin_cfg),
                mock.patch.object(llm_auth_mod, "is_admin_pantheon_explicit", return_value=True),
                mock.patch.object(llm_auth_mod, "build_engine_status_list", return_value=[]),
            ):
                eff_default = llm_auth_mod._compute_effective_bindings("u_mot_bind", None, {}, admin_cfg)
                self.assertEqual(eff_default["MODEL_APOLLO"]["max_output_tokens"], 65536)

                payload = llm_auth_mod.UserBindingsPayload(
                    pantheon_overrides={
                        "MODEL_APOLLO": {
                            "engine_id": "gemini-aistudio",
                            "model_id": "gemini-4-carbon",
                            "params": {"max_output_tokens": 4096},
                        }
                    }
                )
                put_res = asyncio.run(llm_auth_mod.put_user_bindings(payload, request=None, user=fake_user))
                self.assertEqual(put_res["effective_bindings"]["MODEL_APOLLO"]["max_output_tokens"], 4096)
                self.assertEqual(put_res["user_bindings"]["MODEL_APOLLO"]["options"]["max_output_tokens"], 4096)

    def test_allowed_option_keys_engine_scope_only_preserves_service_tier(self) -> None:
        llm_auth_mod = TestPantheonRouterHelpers._load_llm_auth_router()

        ca_spec = get_engine_spec("gemini-codeassist")
        ca_allowed = llm_auth_mod._allowed_option_keys(ca_spec, engine_scope_only=True)
        self.assertNotIn("context_window", ca_allowed)
        self.assertNotIn("max_output_tokens", ca_allowed)
        self.assertIn("enable_paid_credits", ca_allowed)
        self.assertIn("service_tier", ca_allowed)

        ais_allowed = llm_auth_mod._allowed_option_keys(AISTUDIO_SPEC, engine_scope_only=True)
        self.assertNotIn("context_window", ais_allowed)
        self.assertNotIn("max_output_tokens", ais_allowed)
        self.assertIn("service_tier", ais_allowed)

        ol_allowed = llm_auth_mod._allowed_option_keys(OLLAMA_SPEC, engine_scope_only=True)
        self.assertNotIn("context_window", ol_allowed)
        self.assertNotIn("max_output_tokens", ol_allowed)
        self.assertIn("max_inflight", ol_allowed)
        self.assertIn("keep_alive", ol_allowed)

    async def test_stream_processor_detects_tool_call_truncated(self) -> None:
        orch_mod = self._load_orchestrator()
        proc = orch_mod.StreamProcessor(mock.Mock(), chat_id="c_trunc", lang="fr")

        async def _events():
            yield {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": "Début"}]},
                        "finishReason": "MAX_TOKENS",
                        "toolCallTruncated": True,
                    }
                ]
            }

        out = [c async for c in proc.consume(_events())]
        self.assertTrue(proc.tool_call_truncated)
        self.assertEqual(proc.last_finish_reason, "MAX_TOKENS")
        self.assertIn("Début", out)

    async def test_pipe_auto_continue_guard_and_max_output_exhausted_warning(self) -> None:
        import echo_constants
        import echo_db_schema
        import echo_i18n
        import echo_paths
        import echo_state_manager

        orch_mod = self._load_orchestrator()

        async def _run_scenario(*, slot_max_output: int, stream_script):
            with tempfile.TemporaryDirectory() as tmp:
                admin_cfg = _base_v2_config(
                    MODEL_APOLLO={
                        "mode": "per_user",
                        "engine_id": "gemini-aistudio",
                        "model_id": "gemini-4-carbon",
                        "params": {"max_output_tokens": slot_max_output},
                    }
                )
                toasts: list[tuple[str, str]] = []
                stream_calls = 0

                async def _emitter(ev: dict) -> None:
                    if isinstance(ev, dict) and ev.get("type") == "notification":
                        data = ev.get("data") or {}
                        toasts.append((str(data.get("content") or ""), str(data.get("type") or "")))

                async def _fake_stream(*_a, **_kw):
                    nonlocal stream_calls
                    idx = stream_calls
                    stream_calls += 1
                    for ev in stream_script(idx):
                        yield ev

                pipe = orch_mod.Pipe()
                uv = pipe.UserValves(COGNITIVE_MODE="MANUAL", COGNITIVE_MODEL="MODEL_APOLLO")
                body = {
                    "messages": [{"id": "u_m1", "role": "user", "content": "Test"}],
                    "metadata": {"chat_id": "c_lot2", "_echo_user_msg_id": "u_m1", "_echo_user_msg_updated_at": 1000},
                }

                with (
                    mock.patch.object(echo_constants, "ECHO_USERS_ROOT", tmp),
                    mock.patch.object(echo_paths, "ECHO_USERS_ROOT", tmp),
                    mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", tmp),
                    mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", tmp),
                    mock.patch.object(orch_mod, "load_admin_models_config", return_value=admin_cfg),
                    mock.patch.object(orch_mod, "is_admin_pantheon_explicit", return_value=True),
                    mock.patch.object(orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
                    mock.patch.object(orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                    mock.patch.object(orch_mod.EchoCompactionEngine, "load_active_branch_messages", new=mock.AsyncMock(return_value=None)),
                ):
                    chunks = [
                        ch
                        async for ch in pipe.pipe(
                            body=body,
                            __user__={"id": "u_lot2", "valves": uv},
                            __metadata__=dict(body["metadata"]),
                            __event_emitter__=_emitter,
                            __chat_id__="c_lot2",
                            __message_id__="a_m1",
                        )
                    ]
                return stream_calls, toasts, chunks

        # (a) max_output_tokens = 0 (Auto) + MAX_TOKENS sur texte -> relance Auto-Continue (2 appels)
        calls_a, _, _ = await _run_scenario(
            slot_max_output=0,
            stream_script=lambda idx: [
                {
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "Partie 1" if idx == 0 else "Partie 2"}]},
                            "finishReason": "MAX_TOKENS" if idx == 0 else "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
                }
            ],
        )
        self.assertEqual(calls_a, 2)

        # (b) max_output_tokens = 2048 (> 0) + MAX_TOKENS sur texte -> Auto-Continue désactivé (1 appel)
        calls_b, _, _ = await _run_scenario(
            slot_max_output=2048,
            stream_script=lambda _idx: [
                {
                    "candidates": [{"content": {"parts": [{"text": "Partiel"}]}, "finishReason": "MAX_TOKENS"}],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
                }
            ],
        )
        self.assertEqual(calls_b, 1)

        # (c) MAX_TOKENS avec uniquement thought (model_parts vide) -> toast warning + yield explicite
        calls_c, toasts_c, chunks_c = await _run_scenario(
            slot_max_output=0,
            stream_script=lambda _idx: [
                {
                    "candidates": [{"content": {"parts": [{"thought": True, "text": "Réflexion..."}]}, "finishReason": "MAX_TOKENS"}],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
                }
            ],
        )
        self.assertEqual(calls_c, 1)
        expected_toast = echo_i18n.t("echo.pipe.max_output_exhausted_toast", "en")
        expected_yield = echo_i18n.t("echo.pipe.max_output_exhausted_yield", "en")
        self.assertTrue(any(msg == expected_toast and kind == "warning" for msg, kind in toasts_c), toasts_c)
        self.assertTrue(any(isinstance(c, str) and expected_yield in c for c in chunks_c), chunks_c)


class TestGeminiAiStudioFreeformCascade(unittest.IsolatedAsyncioTestCase):
    """Tests cascade moteur < admin < user, thinking libre/strict, HTTP 400 sans retry et image_gen libre."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)

    def test_per_user_cascade_engine_admin_user_on_aistudio(self) -> None:
        router = EchoEngineRouter()
        with tempfile.TemporaryDirectory() as tmp:
            # 1. user model_id vide -> hérite admin.model_id
            cfg_adm = _base_v2_config(
                MODEL_APOLLO={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-4-neon", "params": {}},
            )
            _, mod_inh, _ = router.resolve_binding(
                "u1", "MODEL_APOLLO",
                bindings_override={"MODEL_APOLLO": {"engine_id": "gemini-aistudio", "model_id": ""}},
                admin_config_override=cfg_adm, users_root=tmp,
            )
            self.assertEqual(mod_inh.id, "gemini-4-neon")

            # 2. user + admin model_id vides -> hérite défaut moteur DEFAULT_ROLE_MODELS
            cfg_empty = _base_v2_config(
                MODEL_APOLLO={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "", "params": {}},
            )
            _, mod_def, _ = router.resolve_binding(
                "u1", "MODEL_APOLLO",
                bindings_override={"MODEL_APOLLO": {"engine_id": "gemini-aistudio", "model_id": ""}},
                admin_config_override=cfg_empty, users_root=tmp,
            )
            self.assertEqual(mod_def.id, AISTUDIO_SPEC.default_role_models["MODEL_APOLLO"])

            # 3. user avec options (thinking_level) mais model_id="" sur MÊME moteur -> hérite admin.model_id
            _, mod_opts, opts = router.resolve_binding(
                "u1", "MODEL_APOLLO",
                bindings_override={"MODEL_APOLLO": {"engine_id": "gemini-aistudio", "model_id": "", "options": {"thinking_level": "high"}}},
                admin_config_override=cfg_adm, users_root=tmp,
            )
            self.assertEqual(mod_opts.id, "gemini-4-neon")
            self.assertEqual(opts.get("thinking_level"), "high")

            # 4. user sur moteur DIFFÉRENT de admin avec model_id="" -> défaut moteur choisi, jamais admin.model_id
            cfg_other = _base_v2_config(
                MODEL_APOLLO={"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-4-carbon-high", "params": {}},
            )
            eng_diff, mod_diff, _ = router.resolve_binding(
                "u1", "MODEL_APOLLO",
                bindings_override={"MODEL_APOLLO": {"engine_id": "gemini-aistudio", "model_id": ""}},
                admin_config_override=cfg_other, users_root=tmp,
            )
            self.assertEqual(eng_diff.spec.engine_id, "gemini-aistudio")
            self.assertEqual(mod_diff.id, AISTUDIO_SPEC.default_role_models["MODEL_APOLLO"])

    def test_forced_cascade_admin_empty_allowed_for_aistudio_rejected_for_no_default(self) -> None:
        import echo_i18n

        _, admin_mod = TestPantheonRouterHelpers._load_router_modules()
        with tempfile.TemporaryDirectory() as tmp:
            admin_root = resolve_admin_engines_root(tmp)
            EchoStateManager(user_id=ECHO_ADMIN_CRED_UID, db_root_dir=admin_root).save_engine_credentials(
                "gemini-aistudio", "secret_slots", {"primary_api_key": "fake-test-key-admin-9001"}
            )
            EchoStateManager(user_id=ECHO_ADMIN_CRED_UID, db_root_dir=admin_root).save_engine_credentials(
                "openai-compat", "endpoint_bearer", {"base_url": "https://api.openai.com/v1"}
            )
            EchoStateManager(user_id=ECHO_ADMIN_CRED_UID, db_root_dir=admin_root).save_engine_credentials(
                "ollama-client", "endpoint_bearer", {"base_url": "http://192.168.1.50:11434"}
            )
            with mock.patch.object(admin_mod, "resolve_admin_engines_root", return_value=admin_root):
                # AI Studio en forced avec model_id vide -> accepté car default_role_models renseigné
                cfg_ais_empty = _base_v2_config(
                    governance_mode="forced",
                    MODEL_ZEPHYR={"mode": "forced", "engine_id": "gemini-aistudio", "model_id": "", "params": {}},
                    MODEL_APOLLO={"mode": "forced", "engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {}},
                )
                norm = admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_ais_empty), "fr")
                router = EchoEngineRouter()
                _, mod_z, _ = router.resolve_binding("u1", "MODEL_ZEPHYR", admin_config_override=norm, users_root=tmp)
                _, mod_a, _ = router.resolve_binding("u1", "MODEL_APOLLO", admin_config_override=norm, users_root=tmp)
                self.assertEqual(mod_z.id, AISTUDIO_SPEC.default_role_models["MODEL_ZEPHYR"])
                self.assertEqual(mod_a.id, "gemini-2.5-custom")

                # openai-compat / ollama-client en forced avec model_id vide -> 400 forced_model_required
                for dyn_eid in ("openai-compat", "ollama-client"):
                    cfg_bad = _base_v2_config(
                        governance_mode="forced",
                        MODEL_ZEPHYR={"mode": "forced", "engine_id": dyn_eid, "model_id": "", "params": {}},
                    )
                    with self.assertRaises(HTTPException) as ctx:
                        admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_bad), "fr")
                    self.assertEqual(ctx.exception.status_code, 400)
                    expected_msg = echo_i18n.t("echo.be.models_admin.forced_model_required", "fr", role_key="MODEL_ZEPHYR", engine=dyn_eid)
                    self.assertEqual(ctx.exception.detail, expected_msg)

    def test_thinking_validation_known_vs_freeform_and_codec_omission(self) -> None:
        from engines._gemini_shared.codec import build_gemini_generation_config

        _, admin_mod = TestPantheonRouterHelpers._load_router_modules()
        llm_auth_mod = TestPantheonRouterHelpers._load_llm_auth_router()
        fake_user = types.SimpleNamespace(id="u_think_ff", email="u@test.local", name="Tester")

        with tempfile.TemporaryDirectory() as tmp:
            admin_cfg = _base_v2_config(
                MODEL_ATHENA={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-4-carbon", "params": {}},
            )
            with mock.patch.object(admin_mod, "resolve_admin_engines_root", return_value=tmp):
                # Admin: xhigh rejeté sur modèle connu gemini-4-carbon (explicite ou hérité via model_id="")
                for mid in ("gemini-4-carbon", ""):
                    cfg_bad = _base_v2_config(
                        MODEL_ATHENA={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": mid, "params": {"thinking_level": "xhigh"}},
                    )
                    with self.assertRaises(HTTPException) as ctx:
                        admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_bad), "fr")
                    self.assertEqual(ctx.exception.status_code, 400)

                # Admin: 5 niveaux standards acceptés sur modèle libre, "ultra" rejeté
                for lvl in ("minimal", "low", "medium", "high", "xhigh"):
                    cfg_ff = _base_v2_config(
                        MODEL_ATHENA={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {"thinking_level": lvl}},
                    )
                    norm_ff = admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_ff), "fr")
                    self.assertEqual(norm_ff["pantheon"]["MODEL_ATHENA"]["params"]["thinking_level"], lvl)
                cfg_ultra = _base_v2_config(
                    MODEL_ATHENA={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {"thinking_level": "ultra"}},
                )
                with self.assertRaises(HTTPException) as ctx_u:
                    admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_ultra), "fr")
                self.assertEqual(ctx_u.exception.status_code, 400)

            def _make_sm(user_id: str, chat_id=None):
                return EchoStateManager(user_id=user_id, chat_id=chat_id, db_root_dir=tmp)

            with (
                mock.patch.object(llm_auth_mod, "EchoStateManager", side_effect=_make_sm),
                mock.patch.object(llm_auth_mod, "load_admin_models_config", return_value=admin_cfg),
                mock.patch.object(llm_auth_mod, "is_admin_pantheon_explicit", return_value=True),
                mock.patch.object(llm_auth_mod, "build_engine_status_list", return_value=[]),
            ):
                # User: model_id="" hérite gemini-4-carbon -> xhigh rejeté en 400
                payload_inh_bad = llm_auth_mod.UserBindingsPayload(
                    pantheon_overrides={"MODEL_ATHENA": {"engine_id": "gemini-aistudio", "model_id": "", "params": {"thinking_level": "xhigh"}}}
                )
                with self.assertRaises(HTTPException) as ctx_ub:
                    asyncio.run(llm_auth_mod.put_user_bindings(payload_inh_bad, request=None, user=fake_user))
                self.assertEqual(ctx_ub.exception.status_code, 400)

                # User: modèle libre accepte les 5 niveaux, rejette "ultra"
                for lvl in ("minimal", "low", "medium", "high", "xhigh"):
                    res = asyncio.run(llm_auth_mod.put_user_bindings(
                        llm_auth_mod.UserBindingsPayload(
                            pantheon_overrides={"MODEL_ATHENA": {"engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {"thinking_level": lvl}}}
                        ), request=None, user=fake_user,
                    ))
                    self.assertEqual(res["user_bindings"]["MODEL_ATHENA"]["options"]["thinking_level"], lvl)
                with self.assertRaises(HTTPException) as ctx_uu:
                    asyncio.run(llm_auth_mod.put_user_bindings(
                        llm_auth_mod.UserBindingsPayload(
                            pantheon_overrides={"MODEL_ATHENA": {"engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {"thinking_level": "ultra"}}}
                        ), request=None, user=fake_user,
                    ))
                self.assertEqual(ctx_uu.exception.status_code, 400)

        # Codec: default_level="" omet thinkingConfig sans demande, transmet thinkingLevel si forcé
        free_spec = GeminiAiStudioEngine().build_dynamic_model_spec("gemini-2.5-custom", "chat")
        self.assertNotIn("thinkingConfig", build_gemini_generation_config(free_spec))
        self.assertEqual(
            build_gemini_generation_config(free_spec, requested_thinking="low")["thinkingConfig"],
            {"thinkingLevel": "low"},
        )

    async def test_http_400_on_freeform_model_raises_immediately_without_retry(self) -> None:
        from echo_http import FatalAPIError

        ais = GeminiAiStudioEngine()
        client = _FakeHttpClient([httpx.Response(400, content=orjson.dumps({"error": {"code": 400, "message": "Invalid argument"}}))])
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch("engines.gemini_aistudio.driver.resolve_aistudio_keys", return_value=["fake-key-1", "fake-key-2"]),
                mock.patch("engines.gemini_aistudio.driver._get_global_client", new=mock.AsyncMock(return_value=client)),
            ):
                with self.assertRaises(FatalAPIError):
                    await ais.call(
                        "gemini-2.5-custom",
                        {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                        "u_400",
                        users_root=tmp,
                    )
        self.assertEqual(len(client.calls), 1)

    def test_freeform_image_gen_omits_max_output_tokens(self) -> None:
        from engines._gemini_shared.codec import build_gemini_generation_config

        ais = GeminiAiStudioEngine()
        img_spec = ais.build_dynamic_model_spec("gemini-custom-image", "image_gen")
        self.assertIsNone(img_spec.max_output_tokens)
        eff = ais.resolve_effective_model_spec("u1", img_spec, {"max_output_tokens": 4096})
        self.assertIsNone(eff.max_output_tokens)
        cfg = build_gemini_generation_config(eff, requested_max_output=4096)
        self.assertNotIn("maxOutputTokens", cfg)

    def test_thinking_none_validation_and_minimal_migration_on_freeform(self) -> None:
        _, admin_mod = TestPantheonRouterHelpers._load_router_modules()
        llm_auth_mod = TestPantheonRouterHelpers._load_llm_auth_router()
        fake_user = types.SimpleNamespace(id="u_think_none", email="u@test.local", name="Tester")

        with tempfile.TemporaryDirectory() as tmp:
            admin_cfg = _base_v2_config(
                MODEL_ATHENA={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {}},
            )
            with mock.patch.object(admin_mod, "resolve_admin_engines_root", return_value=tmp):
                # "none" rejeté en HTTP 400 sur gemini-aistudio libre
                cfg_ais_none = _base_v2_config(
                    MODEL_ATHENA={"mode": "per_user", "engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {"thinking_level": "none"}},
                )
                with self.assertRaises(HTTPException) as ctx_an:
                    admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_ais_none), "fr")
                self.assertEqual(ctx_an.exception.status_code, 400)

                # "none" accepté et ancien "minimal" migré vers "none" sur ollama-client / openai-compat libres
                for eid, mid in (("ollama-client", "qwen3:8b"), ("openai-compat", "gpt-4.1")):
                    for sent in ("none", "minimal"):
                        cfg_ok = _base_v2_config(
                            MODEL_ATHENA={"mode": "per_user", "engine_id": eid, "model_id": mid, "params": {"thinking_level": sent}},
                        )
                        norm_ok = admin_mod._validate_and_normalize_payload(admin_mod.AdminModelsConfigPayload(**cfg_ok), "fr")
                        self.assertEqual(norm_ok["pantheon"]["MODEL_ATHENA"]["params"]["thinking_level"], "none")

            def _make_sm(user_id: str, chat_id=None):
                return EchoStateManager(user_id=user_id, chat_id=chat_id, db_root_dir=tmp)

            with (
                mock.patch.object(llm_auth_mod, "EchoStateManager", side_effect=_make_sm),
                mock.patch.object(llm_auth_mod, "load_admin_models_config", return_value=admin_cfg),
                mock.patch.object(llm_auth_mod, "is_admin_pantheon_explicit", return_value=True),
                mock.patch.object(llm_auth_mod, "build_engine_status_list", return_value=[]),
            ):
                with self.assertRaises(HTTPException) as ctx_un:
                    asyncio.run(llm_auth_mod.put_user_bindings(
                        llm_auth_mod.UserBindingsPayload(
                            pantheon_overrides={"MODEL_ATHENA": {"engine_id": "gemini-aistudio", "model_id": "gemini-2.5-custom", "params": {"thinking_level": "none"}}}
                        ), request=None, user=fake_user,
                    ))
                self.assertEqual(ctx_un.exception.status_code, 400)

                for eid, mid in (("ollama-client", "qwen3:8b"), ("openai-compat", "gpt-4.1")):
                    for sent in ("none", "minimal"):
                        res = asyncio.run(llm_auth_mod.put_user_bindings(
                            llm_auth_mod.UserBindingsPayload(
                                pantheon_overrides={"MODEL_ATHENA": {"engine_id": eid, "model_id": mid, "params": {"thinking_level": sent}}}
                            ), request=None, user=fake_user,
                        ))
                        self.assertEqual(res["user_bindings"]["MODEL_ATHENA"]["options"]["thinking_level"], "none")

    async def test_aistudio_http_400_thinking_auto_degrades_persists_and_hides_discovery(self) -> None:
        from engines._gemini_shared import load_gemini_model_thinking_supported
        from engines.gemini_aistudio.discovery import clear_discovery_cache, discover_aistudio_models

        class _BodySpyClient:
            def __init__(self, responses: list[httpx.Response]) -> None:
                self._responses = list(responses)
                self.calls: list[dict] = []

            async def post(self, url: str, content=None, headers=None, follow_redirects=False, timeout=None) -> httpx.Response:
                self.calls.append({"url": url, "body": orjson.loads(content) if content else {}})
                return self._responses.pop(0)

            def build_request(self, method: str, url: str, headers=None, content=None, timeout=None) -> dict:
                return {"method": method, "url": url, "headers": dict(headers or {}), "content": content}

            async def send(self, req: dict) -> httpx.Response:
                raw = req.get("content")
                if raw is None:
                    data = b""
                elif isinstance(raw, (bytes, bytearray)):
                    data = bytes(raw)
                elif hasattr(raw, "__aiter__"):
                    buf = bytearray()
                    async for chunk in raw:
                        buf.extend(chunk)
                    data = bytes(buf)
                else:
                    buf = bytearray()
                    for chunk in raw:
                        buf.extend(chunk)
                    data = bytes(buf)
                self.calls.append({"url": req["url"], "body": orjson.loads(data) if data else {}})
                return self._responses.pop(0)

        ais = GeminiAiStudioEngine()
        err_400 = httpx.Response(400, content=orjson.dumps({
            "error": {"code": 400, "message": "Thinking level is not supported for this model.", "status": "INVALID_ARGUMENT"},
        }))
        ok_1 = httpx.Response(200, content=orjson.dumps({"candidates": [{"content": {"parts": [{"text": "ok-1"}]}}]}))
        ok_2 = httpx.Response(200, content=orjson.dumps({"candidates": [{"content": {"parts": [{"text": "ok-2"}]}}]}))
        ok_stt_1 = httpx.Response(200, content=orjson.dumps({"candidates": [{"content": {"parts": [{"text": "stt-ok"}]}}]}))
        clear_discovery_cache()
        self.addCleanup(clear_discovery_cache)

        with tempfile.TemporaryDirectory() as tmp:
            spy = _BodySpyClient([err_400, ok_1, ok_2, err_400, ok_stt_1])
            with (
                mock.patch("engines.gemini_aistudio.driver.resolve_aistudio_keys", return_value=["fake-key-deg"]),
                mock.patch("engines.gemini_aistudio.driver._get_global_client", new=mock.AsyncMock(return_value=spy)),
            ):
                # 1er call(): 1re requête avec thinkingConfig, 2e sans
                r1 = await ais.call(
                    "gemini-transcribe-1",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_deg", requested_thinking="low", users_root=tmp,
                )
                self.assertEqual(r1["candidates"][0]["content"]["parts"][0]["text"], "ok-1")
                self.assertIn("thinkingConfig", spy.calls[0]["body"]["generationConfig"])
                self.assertNotIn("thinkingConfig", spy.calls[1]["body"]["generationConfig"])
                db = EngineDbStore(ais.spec, users_root=tmp)
                self.assertIs(load_gemini_model_thinking_supported(db, "u_deg", "gemini-transcribe-1"), False)

                # 2e call(): 1 seule requête envoyée directement sans thinkingConfig
                r2 = await ais.call(
                    "gemini-transcribe-1",
                    {"contents": [{"role": "user", "parts": [{"text": "hi again"}]}]},
                    "u_deg", requested_thinking="low", users_root=tmp,
                )
                self.assertEqual(r2["candidates"][0]["content"]["parts"][0]["text"], "ok-2")
                self.assertEqual(len(spy.calls), 3)
                self.assertNotIn("thinkingConfig", spy.calls[2]["body"]["generationConfig"])

                # transcribe_stt() sur modèle neuf auto-dégrade aussi et persiste False
                txt = await ais.transcribe_stt(
                    b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav", "Transcris", "u_deg",
                    target_model="gemini-transcribe-2", users_root=tmp,
                )
                self.assertEqual(txt, "stt-ok")
                self.assertEqual(len(spy.calls), 5)
                self.assertIn("thinkingConfig", spy.calls[3]["body"]["generationConfig"])
                self.assertNotIn("thinkingConfig", spy.calls[4]["body"]["generationConfig"])
                self.assertIs(load_gemini_model_thinking_supported(db, "u_deg", "gemini-transcribe-2"), False)

            # discover_aistudio_models() masque thinking même si probe retourne thinking_supported=True
            probed = [{"id": "gemini-transcribe-1", "label": "Transcribe", "roles": frozenset({"chat", "stt"}), "thinking_supported": True}]
            with (
                mock.patch("engines.gemini_aistudio.discovery.resolve_aistudio_keys", return_value=["fake-key-deg"]),
                mock.patch("engines.gemini_aistudio.discovery.probe_aistudio_models", new=mock.AsyncMock(return_value=(True, "", probed))),
            ):
                discovered = await discover_aistudio_models(ais.spec, "u_deg", users_root=tmp)
            self.assertEqual(len(discovered), 1)
            self.assertIsNone(discovered[0]["thinking"])

    async def test_aistudio_http_400_granular_level_prune_and_v1_auto_heal(self) -> None:
        from engines._gemini_shared import (
            THINKING_META_VERSION,
            load_gemini_model_thinking_supported,
            load_gemini_unsupported_thinking_levels,
        )
        from engines.gemini_aistudio import discovery as a_disc

        class _BodySpyClient:
            def __init__(self, responses: list[httpx.Response]) -> None:
                self._responses = list(responses)
                self.calls: list[dict] = []

            async def post(self, url: str, content=None, headers=None, follow_redirects=False, timeout=None) -> httpx.Response:
                self.calls.append({"url": url, "body": orjson.loads(content) if content else {}})
                return self._responses.pop(0)

            def build_request(self, method: str, url: str, headers=None, content=None, timeout=None) -> dict:
                return {"method": method, "url": url, "headers": dict(headers or {}), "content": content}

            async def send(self, req: dict) -> httpx.Response:
                raw = req.get("content")
                data = raw if isinstance(raw, (bytes, bytearray)) else b""
                self.calls.append({"url": req["url"], "body": orjson.loads(data) if data else {}})
                return self._responses.pop(0)

        ais = GeminiAiStudioEngine()
        a_disc.clear_discovery_cache()
        self.addCleanup(a_disc.clear_discovery_cache)

        err_xhigh = httpx.Response(400, content=orjson.dumps({
            "error": {"code": 400, "message": "Thinking level xhigh is not supported for this model.", "status": "INVALID_ARGUMENT"},
        }))
        err_high = httpx.Response(400, content=orjson.dumps({
            "error": {"code": 400, "message": "Thinking level high is not supported.", "status": "INVALID_ARGUMENT"},
        }))
        ok_1 = httpx.Response(200, content=orjson.dumps({"candidates": [{"content": {"parts": [{"text": "ok-1"}]}}]}))
        ok_2 = httpx.Response(200, content=orjson.dumps({"candidates": [{"content": {"parts": [{"text": "ok-2"}]}}]}))

        with tempfile.TemporaryDirectory() as tmp:
            db = EngineDbStore(ais.spec, users_root=tmp)
            # 1. Entrée v1 legacy (sans thinking_meta_v) ignorée -> auto-heal
            db.set_kv("u_prune", "model_meta:gemini-3.8-flash", orjson.dumps({"thinking_supported": False}).decode("utf-8"))
            self.assertIsNone(load_gemini_model_thinking_supported(db, "u_prune", "gemini-3.8-flash"))

            # 2. HTTP 400 rejetant xhigh -> élague xhigh, retry en high, conserve thinking_supported
            with a_disc._DISCOVERY_LOCK:
                a_disc._store_discovery_cache(
                    ("u_prune", "k1"),
                    a_disc.time.monotonic(),
                    [{"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash", "roles": frozenset({"chat", "distill", "stt"}), "thinking_supported": True}],
                )
            spy_1 = _BodySpyClient([err_xhigh, ok_1])
            with (
                mock.patch("engines.gemini_aistudio.driver.resolve_aistudio_keys", return_value=["fake-key-prune"]),
                mock.patch("engines.gemini_aistudio.driver._get_global_client", new=mock.AsyncMock(return_value=spy_1)),
            ):
                r1 = await ais.call(
                    "gemini-3.8-flash",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_prune", requested_thinking="xhigh", users_root=tmp,
                )
            self.assertEqual(r1["candidates"][0]["content"]["parts"][0]["text"], "ok-1")
            self.assertEqual(spy_1.calls[0]["body"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "xhigh")
            self.assertEqual(spy_1.calls[1]["body"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "high")
            self.assertEqual(load_gemini_unsupported_thinking_levels(db, "u_prune", "gemini-3.8-flash"), frozenset({"xhigh"}))
            self.assertIsNone(load_gemini_model_thinking_supported(db, "u_prune", "gemini-3.8-flash"))

            probed = [{"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash", "roles": frozenset({"chat", "distill", "stt"}), "thinking_supported": True}]
            with (
                mock.patch("engines.gemini_aistudio.discovery.resolve_aistudio_keys", return_value=["fake-key-prune"]),
                mock.patch("engines.gemini_aistudio.discovery.probe_aistudio_models", new=mock.AsyncMock(return_value=(True, "", probed))),
            ):
                discovered = await a_disc.discover_aistudio_models(ais.spec, "u_prune", users_root=tmp)
            self.assertEqual(len(discovered), 1)
            self.assertIsNotNone(discovered[0]["thinking"])
            self.assertNotIn("xhigh", discovered[0]["thinking"]["supported_levels"])

            # 3. Second rejet en cascade (step 0 -> step 1 -> step 2) -> persiste thinking_supported=False (v2)
            spy_2 = _BodySpyClient([err_xhigh, err_high, ok_2])
            with (
                mock.patch("engines.gemini_aistudio.driver.resolve_aistudio_keys", return_value=["fake-key-prune"]),
                mock.patch("engines.gemini_aistudio.driver._get_global_client", new=mock.AsyncMock(return_value=spy_2)),
            ):
                r2 = await ais.call(
                    "gemini-3.8-flash-2",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_prune", requested_thinking="xhigh", users_root=tmp,
                )
            self.assertEqual(r2["candidates"][0]["content"]["parts"][0]["text"], "ok-2")
            self.assertEqual(spy_2.calls[0]["body"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "xhigh")
            self.assertEqual(spy_2.calls[1]["body"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "high")
            self.assertNotIn("thinkingConfig", spy_2.calls[2]["body"]["generationConfig"])
            self.assertIs(load_gemini_model_thinking_supported(db, "u_prune", "gemini-3.8-flash-2"), False)
            raw_meta = orjson.loads(db.get_kv("u_prune", "model_meta:gemini-3.8-flash-2"))
            self.assertEqual(raw_meta.get("thinking_meta_v"), THINKING_META_VERSION)

    async def test_lot2_inherited_admin_params_no_double_boost_and_cascade_strip(self) -> None:
        from engines._gemini_shared import build_gemini_generation_config
        from engines.helpers import format_model_status_display

        router = EchoEngineRouter()
        admin_cfg = _base_v2_config(
            governance_mode="per_user",
            MODEL_APOLLO={
                "mode": "per_user",
                "engine_id": "gemini-aistudio",
                "model_id": "gemini-4-carbon",
                "params": {
                    "thinking_level": "low",
                    "context_window": 65536,
                    "max_output_tokens": 4096,
                    "service_tier": "PRIORITY",
                },
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            # 1a. Utilisateur per_user avec model_id différent -> scope="model" retirés, service_tier conservé
            user_diff = {
                "MODEL_APOLLO": {
                    "engine_id": "gemini-aistudio",
                    "model_id": "gemini-helium",
                    "options": {},
                }
            }
            _, spec_diff, opts_diff = router.resolve_binding(
                "u_inh", "MODEL_APOLLO", bindings_override=user_diff, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertNotIn("thinking_level", opts_diff)
            self.assertNotIn("context_window", opts_diff)
            self.assertNotIn("max_output_tokens", opts_diff)
            self.assertEqual(opts_diff.get("service_tier"), "PRIORITY")
            self.assertEqual(spec_diff.thinking.default_level, "high")

            # 1b. Même model_id -> héritage complet préservé
            user_same = {
                "MODEL_APOLLO": {
                    "engine_id": "gemini-aistudio",
                    "model_id": "gemini-4-carbon",
                    "options": {},
                }
            }
            _, spec_same, opts_same = router.resolve_binding(
                "u_inh", "MODEL_APOLLO", bindings_override=user_same, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertEqual(opts_same.get("thinking_level"), "low")
            self.assertEqual(opts_same.get("context_window"), 65536)
            self.assertEqual(opts_same.get("max_output_tokens"), 4096)
            self.assertEqual(opts_same.get("service_tier"), "PRIORITY")
            self.assertEqual(spec_same.thinking.default_level, "low")

            # 2. Absence de double boost (payload thinkingConfig ignoré) + Auto -> "auto" au repos / "high" sous boost
            free_bindings = {
                "MODEL_APOLLO": {
                    "engine_id": "gemini-aistudio",
                    "model_id": "gemini-custom-auto",
                    "options": {},
                }
            }
            disp_rest = format_model_status_display(
                router, "u_inh", "MODEL_APOLLO", bindings_override=free_bindings, admin_config_override=admin_cfg
            )
            disp_boost = format_model_status_display(
                router, "u_inh", "MODEL_APOLLO", bindings_override=free_bindings, admin_config_override=admin_cfg,
                thinking_policy="AUTO", boost=True,
            )
            self.assertIn(" - auto - ", disp_rest)
            self.assertIn(" - high - ", disp_boost)

            carbon_spec = get_engine_spec("gemini-aistudio").models["gemini-4-carbon"]
            cfg_no_double = build_gemini_generation_config(
                carbon_spec,
                thinking_policy="BOOST",
                extra_overrides={"thinkingConfig": {"thinkingLevel": "low"}},
            )
            self.assertEqual(cfg_no_double["thinkingConfig"]["thinkingLevel"], "high")

        # 3. dispatch_tool_cascade strip generationConfig du payload transmis tout en gardant override_thinking
        captured: list[dict] = []

        async def _spy_call(_self, _uid, model_key, payload, **kw):
            captured.append({"model_key": model_key, "payload": payload, **kw})
            return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

        with (
            mock.patch("echo_core.clamp_model", return_value="MODEL_APOLLO"),
            mock.patch.object(EchoEngineRouter, "call", new=_spy_call),
        ):
            await dispatch_tool_cascade(
                target_model_key="MODEL_APOLLO",
                payload={
                    "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                    "generationConfig": {"thinkingConfig": {"thinkingLevel": "low"}, "maxOutputTokens": 1024},
                },
                user_id="u_inh",
                override_thinking="medium",
            )
        self.assertEqual(len(captured), 1)
        self.assertNotIn("generationConfig", captured[0]["payload"])
        self.assertEqual(captured[0]["requested_thinking"], "medium")
        self.assertEqual(captured[0]["gen_config_override"], {"maxOutputTokens": 1024})


if __name__ == "__main__":
    unittest.main()
