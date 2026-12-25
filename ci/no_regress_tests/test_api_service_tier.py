# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires pour la priorité API (serviceTier CA & AI Studio) et Pipe.UserValves.API_PRIORITY."""

from __future__ import annotations

import importlib.util
import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import orjson

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
PIPES_DIR = REPO_ROOT / "10-owui-pipes"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_gemini_client  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
from engines import EchoEngineRouter  # noqa: E402
from engines.gemini_aistudio import auth as ai_auth  # noqa: E402
from echo_constants import (  # noqa: E402
    AGY_BASE_URLS,
    API_SERVICE_TIER_SETTING_KEY,
    AUTH_METHOD_KEY_PRIMARY,
    AUTH_METHOD_OAUTH2,
    MODEL_APOLLO,
    MODEL_IMAGE_GEN,
    get_api_service_tier_cascade,
    resolve_api_service_tier,
)
from echo_gemini_client import EchoGeminiClient  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


from _test_stubs import (  # noqa: E402
    ensure_open_webui_stubs as _shared_ensure_open_webui_stubs,
    fake_google_key as _fake_google_key,
)


def _ensure_open_webui_stubs() -> None:
    """Fournit des stubs minimaux pour open_webui.* hors conteneur Docker."""
    if "open_webui" in sys.modules:
        return
    _shared_ensure_open_webui_stubs(include_channels=True)


def _load_orchestrator_module():
    mod_name = "echo_test_orchestrator_service_tier"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(PIPES_DIR / "echo_orchestrator.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    _ensure_open_webui_stubs()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _IsolatedIdentityMixin:
    """Isole ECHO_USERS_ROOT et initialise identity.db dans un répertoire temporaire."""

    def _enter_isolated_identity(self, user_id: str = "user_tier_test") -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        users_root = str(Path(self._tmp_dir.name) / "users")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "ECHO_VAULT_ENCRYPTION_KEY": "test-vault-key-api-service-tier",
                "ECHO_AUTH_ENCRYPTION_KEY": "test-auth-key-api-service-tier",
            },
        )
        self._env_patch.start()
        self._attr_patches = [
            mock.patch.object(mod, "ECHO_USERS_ROOT", users_root)
            for mod in (echo_constants, echo_paths, echo_state_manager, echo_db_schema)
        ]
        for p in self._attr_patches:
            p.start()

        self.user_id = user_id
        db_path = echo_paths.get_echo_identity_db_path(self.user_id)
        echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_IDENTITY)

    def _exit_isolated_identity(self) -> None:
        for p in reversed(getattr(self, "_attr_patches", [])):
            p.stop()
        if hasattr(self, "_env_patch"):
            self._env_patch.stop()
        if hasattr(self, "_tmp_dir"):
            self._tmp_dir.cleanup()


class TestResolveApiServiceTier(unittest.TestCase):
    """Vérifie le mapping SSOT resolve_api_service_tier pour CA et AI Studio."""

    def test_standard_empty_none_unknown_return_none(self) -> None:
        for raw in (None, "", "STANDARD", "UNKNOWN", "flex", "priority"):
            with self.subTest(raw=raw):
                self.assertIsNone(resolve_api_service_tier(raw, is_agy=True))
                self.assertIsNone(resolve_api_service_tier(raw, is_agy=False))

    def test_flex_mapping(self) -> None:
        self.assertEqual(resolve_api_service_tier("FLEX", is_agy=True), "SERVICE_TIER_FLEX")
        self.assertEqual(resolve_api_service_tier("FLEX", is_agy=False), "flex")

    def test_auto_mapping(self) -> None:
        self.assertEqual(resolve_api_service_tier("AUTO", is_agy=True), "SERVICE_TIER_FLEX")
        self.assertEqual(resolve_api_service_tier("AUTO", is_agy=False), "flex")

    def test_priority_mapping(self) -> None:
        self.assertEqual(resolve_api_service_tier("PRIORITY", is_agy=True), "SERVICE_TIER_PRIORITY")
        self.assertEqual(resolve_api_service_tier("PRIORITY", is_agy=False), "priority")

    def test_get_api_service_tier_cascade(self) -> None:
        for raw in ("AUTO", None, "", "UNKNOWN"):
            with self.subTest(raw=raw):
                self.assertEqual(get_api_service_tier_cascade(raw), ("FLEX", "STANDARD", "PRIORITY"))
        self.assertEqual(get_api_service_tier_cascade("FLEX"), ("FLEX",))
        self.assertEqual(get_api_service_tier_cascade("STANDARD"), ("STANDARD",))
        self.assertEqual(get_api_service_tier_cascade("PRIORITY"), ("PRIORITY",))


class TestEchoAuthProvidersUserId(unittest.TestCase, _IsolatedIdentityMixin):
    """Vérifie la résolution AEAD AI Studio (engine_credentials) et EchoEngineRouter.has_active_credentials."""

    def setUp(self) -> None:
        self._enter_isolated_identity("user_auth_uid_test")

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    def test_api_key_providers_include_user_id(self) -> None:
        primary_key = _fake_google_key("Primary")
        secondary_key = _fake_google_key("Secondary")
        sm = EchoStateManager(user_id=self.user_id)
        sm.save_engine_credentials(
            "gemini-aistudio",
            "secret_slots",
            {"primary_api_key": primary_key, "secondary_api_key": secondary_key},
            enabled=True,
        )

        key_map = ai_auth.load_aistudio_key_map(self.user_id, users_root=echo_paths.ECHO_USERS_ROOT)
        self.assertEqual(key_map["primary_api_key"], primary_key)
        self.assertEqual(key_map["secondary_api_key"], secondary_key)

        resolved = ai_auth.resolve_aistudio_keys(self.user_id, users_root=echo_paths.ECHO_USERS_ROOT)
        self.assertEqual(resolved, [primary_key, secondary_key])

        router = EchoEngineRouter()
        self.assertTrue(router.has_active_credentials(self.user_id, "gemini-aistudio", users_root=echo_paths.ECHO_USERS_ROOT))
        self.assertFalse(router.has_active_credentials(self.user_id, "gemini-codeassist", users_root=echo_paths.ECHO_USERS_ROOT))


class TestPrepareRequestContextServiceTier(unittest.IsolatedAsyncioTestCase, _IsolatedIdentityMixin):
    """Vérifie l'injection de serviceTier dans _prepare_request_context (CA & AI Studio)."""

    def setUp(self) -> None:
        self._enter_isolated_identity("user_ctx_tier_test")
        self._ca_provider = {
            "type": AUTH_METHOD_OAUTH2,
            "refresh_token": "1//dummy-refresh",
            "user_id": self.user_id,
            "project_id": "proj-dummy-123",
        }
        self._ai_provider = {
            "type": AUTH_METHOD_KEY_PRIMARY,
            "key": _fake_google_key("Dummy"),
            "user_id": self.user_id,
        }
        self._base_payload = {
            "contents": [{"role": "user", "parts": [{"text": "Bonjour"}]}],
        }

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    async def test_absent_defaults_to_flex_and_standard_omits_service_tier(self) -> None:
        with mock.patch.object(
            EchoGeminiClient,
            "_get_auth_headers",
            new=mock.AsyncMock(return_value={"Authorization": "Bearer test"}),
        ):
            # Absent en base -> repli sur API_SERVICE_TIER_DEFAULT ("AUTO" -> palier initial FLEX)
            ca_ctx = await EchoGeminiClient._prepare_request_context(
                self._ca_provider, MODEL_APOLLO, self._base_payload, base_url="https://ca.example/v1internal"
            )
            ai_ctx = await EchoGeminiClient._prepare_request_context(
                self._ai_provider, MODEL_APOLLO, self._base_payload
            )
            self.assertEqual(ca_ctx["payload"]["request"].get("serviceTier"), "SERVICE_TIER_FLEX")
            self.assertEqual(ai_ctx["payload"].get("serviceTier"), "flex")

            # Explicitement STANDARD -> omission de serviceTier
            EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "STANDARD")
            ca_std = await EchoGeminiClient._prepare_request_context(
                self._ca_provider, MODEL_APOLLO, self._base_payload, base_url="https://ca.example/v1internal"
            )
            ai_std = await EchoGeminiClient._prepare_request_context(
                self._ai_provider, MODEL_APOLLO, self._base_payload
            )
            self.assertNotIn("serviceTier", ca_std["payload"]["request"])
            self.assertNotIn("serviceTier", ai_std["payload"])

    async def test_flex_injects_service_tier_including_image_gen(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "FLEX")
        with mock.patch.object(
            EchoGeminiClient,
            "_get_auth_headers",
            new=mock.AsyncMock(return_value={"Authorization": "Bearer test"}),
        ):
            ca_ctx = await EchoGeminiClient._prepare_request_context(
                self._ca_provider, MODEL_APOLLO, self._base_payload, base_url="https://ca.example/v1internal"
            )
            ca_img = await EchoGeminiClient._prepare_request_context(
                self._ca_provider, MODEL_IMAGE_GEN, self._base_payload, base_url="https://ca.example/v1internal"
            )
            ai_ctx = await EchoGeminiClient._prepare_request_context(
                self._ai_provider, MODEL_APOLLO, self._base_payload
            )
            self.assertEqual(ca_ctx["payload"]["request"].get("serviceTier"), "SERVICE_TIER_FLEX")
            self.assertEqual(ca_img["payload"]["request"].get("serviceTier"), "SERVICE_TIER_FLEX")
            self.assertEqual(ai_ctx["payload"].get("serviceTier"), "flex")

    async def test_priority_injects_service_tier(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "PRIORITY")
        with mock.patch.object(
            EchoGeminiClient,
            "_get_auth_headers",
            new=mock.AsyncMock(return_value={"Authorization": "Bearer test"}),
        ):
            ca_ctx = await EchoGeminiClient._prepare_request_context(
                self._ca_provider, MODEL_APOLLO, self._base_payload, base_url="https://ca.example/v1internal"
            )
            ai_ctx = await EchoGeminiClient._prepare_request_context(
                self._ai_provider, MODEL_APOLLO, self._base_payload
            )
            self.assertEqual(ca_ctx["payload"]["request"].get("serviceTier"), "SERVICE_TIER_PRIORITY")
            self.assertEqual(ai_ctx["payload"].get("serviceTier"), "priority")

    async def test_service_tier_override_precedence(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "PRIORITY")
        with mock.patch.object(
            EchoGeminiClient,
            "_get_auth_headers",
            new=mock.AsyncMock(return_value={"Authorization": "Bearer test"}),
        ):
            ca_flex = await EchoGeminiClient._prepare_request_context(
                self._ca_provider,
                MODEL_APOLLO,
                self._base_payload,
                base_url="https://ca.example/v1internal",
                service_tier_override="FLEX",
            )
            ai_flex = await EchoGeminiClient._prepare_request_context(
                self._ai_provider,
                MODEL_APOLLO,
                self._base_payload,
                service_tier_override="FLEX",
            )
            self.assertEqual(ca_flex["payload"]["request"].get("serviceTier"), "SERVICE_TIER_FLEX")
            self.assertEqual(ai_flex["payload"].get("serviceTier"), "flex")

            ca_std = await EchoGeminiClient._prepare_request_context(
                self._ca_provider,
                MODEL_APOLLO,
                self._base_payload,
                base_url="https://ca.example/v1internal",
                service_tier_override="STANDARD",
            )
            ai_std = await EchoGeminiClient._prepare_request_context(
                self._ai_provider,
                MODEL_APOLLO,
                self._base_payload,
                service_tier_override="STANDARD",
            )
            self.assertNotIn("serviceTier", ca_std["payload"]["request"])
            self.assertNotIn("serviceTier", ai_std["payload"])

        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "FLEX")
        with mock.patch.object(
            EchoGeminiClient,
            "_get_auth_headers",
            new=mock.AsyncMock(return_value={"Authorization": "Bearer test"}),
        ):
            ca_prio = await EchoGeminiClient._prepare_request_context(
                self._ca_provider,
                MODEL_APOLLO,
                self._base_payload,
                base_url="https://ca.example/v1internal",
                service_tier_override="PRIORITY",
            )
            ai_prio = await EchoGeminiClient._prepare_request_context(
                self._ai_provider,
                MODEL_APOLLO,
                self._base_payload,
                service_tier_override="PRIORITY",
            )
            self.assertEqual(ca_prio["payload"]["request"].get("serviceTier"), "SERVICE_TIER_PRIORITY")
            self.assertEqual(ai_prio["payload"].get("serviceTier"), "priority")


class TestOrchestratorUserValvesApiPriority(unittest.TestCase):
    """Vérifie la dépréciation SSOT de API_PRIORITY / ENABLE_PAID_CREDITS dans Pipe.UserValves."""

    def test_user_valves_api_priority_validation(self) -> None:
        orch = _load_orchestrator_module()
        UserValves = orch.Pipe.UserValves

        props = UserValves.model_json_schema()["properties"]
        self.assertNotIn("API_PRIORITY", props)
        self.assertNotIn("ENABLE_PAID_CREDITS", props)

        default_valves = UserValves()
        self.assertIsNone(default_valves._legacy_api_priority)
        self.assertIsNone(default_valves._legacy_paid_credits)

        legacy_valves = UserValves(API_PRIORITY="FLEX", ENABLE_PAID_CREDITS=True)
        self.assertEqual(legacy_valves._legacy_api_priority, "FLEX")
        self.assertIs(legacy_valves._legacy_paid_credits, True)

        validated_valves = UserValves.model_validate({"API_PRIORITY": "PRIORITY", "ENABLE_PAID_CREDITS": False})
        self.assertEqual(validated_valves._legacy_api_priority, "PRIORITY")
        self.assertIs(validated_valves._legacy_paid_credits, False)


class _MockHttpxResponse:
    """Réponse HTTPX simulée pour tests sans I/O réseau."""

    def __init__(self, status_code: int, json_data=None, text: str = "", chunks=None) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._json_data = json_data
        self.text = text
        self._chunks = chunks or []

    def json(self):
        return self._json_data

    async def aread(self) -> bytes:
        return self.text.encode("utf-8")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("POST", "https://example.test")
            resp = httpx.Response(self.status_code, request=req, text=self.text)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _MockStreamCtx:
    """Contexte asynchrone simulé pour httpx.AsyncClient.stream()."""

    def __init__(self, resp: _MockHttpxResponse) -> None:
        self._resp = resp

    async def __aenter__(self) -> _MockHttpxResponse:
        return self._resp

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


class TestApiServiceTierAutoCascade503(unittest.IsolatedAsyncioTestCase, _IsolatedIdentityMixin):
    """Vérifie l'escalade serviceTier en mode AUTO sur HTTP 503 dans call() et stream()."""

    def setUp(self) -> None:
        self._enter_isolated_identity("user_auto_cascade_test")
        self._ca_provider = {
            "type": AUTH_METHOD_OAUTH2,
            "refresh_token": "1//dummy-refresh",
            "user_id": self.user_id,
            "project_id": "proj-dummy-123",
        }
        self._ai_provider = {
            "type": AUTH_METHOD_KEY_PRIMARY,
            "key": _fake_google_key("Dummy"),
            "user_id": self.user_id,
        }
        self._base_payload = {
            "contents": [{"role": "user", "parts": [{"text": "Bonjour"}]}],
        }

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    async def test_call_auto_escalates_503_flex_to_standard_to_priority_without_sleep_or_agy_lock(self) -> None:
        state_mgr = EchoStateManager(user_id=self.user_id)
        state_mgr.save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        responses = [
            _MockHttpxResponse(503, text="overloaded-1"),
            _MockHttpxResponse(503, text="overloaded-2"),
            _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}},
            ),
        ]
        captured_tiers: list[str | None] = []
        has_tier_keys: list[bool] = []

        async def _fake_post(url, json=None, headers=None, timeout=None):
            req = json["request"]
            captured_tiers.append(req.get("serviceTier"))
            has_tier_keys.append("serviceTier" in req)
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EchoStateManager, "lock_agy_endpoint", wraps=state_mgr.lock_agy_endpoint) as lock_spy,
        ):
            res = await EchoGeminiClient.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                auth_providers=[self._ca_provider],
            )

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None, "SERVICE_TIER_PRIORITY"])
        self.assertEqual(has_tier_keys, [True, False, True])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok")
        self.assertIn(state_mgr.get_setting("agy_locked_url_0"), (None, ""))
        self.assertEqual(state_mgr.get_setting(API_SERVICE_TIER_SETTING_KEY), "AUTO")

    async def test_stream_auto_escalates_503_flex_to_standard_to_priority_ai_studio(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_chunk = b'data: {"candidates": [{"content": {"parts": [{"text": "stream-ok"}]}}]}\n\n'
        responses = [
            _MockHttpxResponse(503, text="overloaded-1"),
            _MockHttpxResponse(503, text="overloaded-2"),
            _MockHttpxResponse(200, chunks=[sse_chunk]),
        ]
        captured_tiers: list[str | None] = []
        has_tier_keys: list[bool] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body.get("serviceTier"))
            has_tier_keys.append("serviceTier" in body)
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"x-goog-api-key": "test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            chunks = [
                c
                async for c in EchoGeminiClient.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    auth_providers=[self._ai_provider],
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["flex", None, "priority"])
        self.assertEqual(has_tier_keys, [True, False, True])
        self.assertEqual(chunks, [{"candidates": [{"content": {"parts": [{"text": "stream-ok"}]}}]}])

    async def test_call_auto_exhausts_tiers_then_failover_agy_keeps_priority_then_switches_provider_to_flex(self) -> None:
        state_mgr = EchoStateManager(user_id=self.user_id)
        state_mgr.save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        responses = [
            _MockHttpxResponse(503, text="prod-flex-503"),
            _MockHttpxResponse(503, text="prod-std-503"),
            _MockHttpxResponse(503, text="prod-prio-503"),
            _MockHttpxResponse(503, text="daily-prio-503"),
            _MockHttpxResponse(
                200,
                json_data={"candidates": [{"content": {"parts": [{"text": "ai-studio-ok"}]}}]},
            ),
        ]
        calls: list[tuple[str, str | None]] = []

        async def _fake_post(url, json=None, headers=None, timeout=None):
            tier = json["request"].get("serviceTier") if "request" in json else json.get("serviceTier")
            calls.append((url, tier))
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            res = await EchoGeminiClient.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                auth_providers=[self._ca_provider, self._ai_provider],
                threshold=0,
                max_retries=0,
            )

        sleep_mock.assert_not_called()
        self.assertEqual(len(calls), 5)
        self.assertTrue(calls[0][0].startswith(AGY_BASE_URLS[0]))
        self.assertEqual(calls[0][1], "SERVICE_TIER_FLEX")
        self.assertTrue(calls[1][0].startswith(AGY_BASE_URLS[0]))
        self.assertIsNone(calls[1][1])
        self.assertTrue(calls[2][0].startswith(AGY_BASE_URLS[0]))
        self.assertEqual(calls[2][1], "SERVICE_TIER_PRIORITY")
        self.assertTrue(calls[3][0].startswith(AGY_BASE_URLS[1]))
        self.assertEqual(calls[3][1], "SERVICE_TIER_PRIORITY")
        self.assertEqual(calls[4][1], "flex")
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ai-studio-ok")
        self.assertIsNotNone(state_mgr.get_setting("agy_locked_url_0"))

    async def test_call_fixed_flex_no_tier_escalation_on_503(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "FLEX")

        responses = [
            _MockHttpxResponse(503, text="flex-503"),
            _MockHttpxResponse(
                200,
                json_data={"candidates": [{"content": {"parts": [{"text": "flex-retry-ok"}]}}]},
            ),
        ]
        captured_tiers: list[str | None] = []

        async def _fake_post(url, json=None, headers=None, timeout=None):
            captured_tiers.append(json.get("serviceTier"))
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"x-goog-api-key": "test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            res = await EchoGeminiClient.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                auth_providers=[self._ai_provider],
                threshold=1,
                max_retries=1,
            )

        self.assertEqual(captured_tiers, ["flex", "flex"])
        sleep_mock.assert_called_once()
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "flex-retry-ok")

    async def test_stream_sse_503_after_thought_escalates_auto_and_resets_processor(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_thought_1 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"thought": True, "text": "analyse..."}]}}]}})
            + b"\n\n"
        )
        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "This model is currently experiencing high demand..."}})
            + b"\n\n"
        )
        sse_thought_2 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"thought": True, "text": "suite..."}]}}]}})
            + b"\n\n"
        )
        sse_text_2 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"text": "réponse finale"}]}}]}})
            + b"\n\n"
        )

        responses = [
            _MockHttpxResponse(200, chunks=[sse_thought_1, sse_503]),
            _MockHttpxResponse(200, chunks=[sse_thought_2, sse_text_2]),
        ]
        captured_tiers: list[str | None] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        orch_mod = _load_orchestrator_module()
        proc = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-sse-503-retry", lang="fr")
        on_retry_calls = 0

        def _on_retry() -> None:
            nonlocal on_retry_calls
            on_retry_calls += 1
            proc.reset()

        orig_unlock = EchoStateManager.unlock_agy_endpoint
        orig_lock = EchoStateManager.lock_agy_endpoint

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EchoStateManager, "unlock_agy_endpoint", autospec=True, side_effect=orig_unlock) as unlock_spy,
            mock.patch.object(EchoStateManager, "lock_agy_endpoint", autospec=True, side_effect=orig_lock) as lock_spy,
        ):
            emitted = [
                c
                async for c in proc.consume(
                    EchoGeminiClient.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        auth_providers=[self._ca_provider],
                        on_retry=_on_retry,
                    )
                )
            ]

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(on_retry_calls, 1)
        self.assertEqual(unlock_spy.call_count, 2)
        self.assertEqual(proc.accumulated_text, "réponse finale")
        text_outputs = [c for c in emitted if isinstance(c, str)]
        self.assertFalse(any("Erreur API d'inférence" in t for t in text_outputs))

    async def test_stream_sse_503_after_committed_text_does_not_retry(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_text = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"text": "début"}]}}]}})
            + b"\n\n"
        )
        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "high demand"}})
            + b"\n\n"
        )
        responses = [_MockHttpxResponse(200, chunks=[sse_text, sse_503])]
        captured_tiers: list[str | None] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        orch_mod = _load_orchestrator_module()
        proc = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-sse-committed", lang="fr")

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            emitted = [
                c
                async for c in proc.consume(
                    EchoGeminiClient.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        auth_providers=[self._ca_provider],
                    )
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(len(captured_tiers), 1)
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX"])
        text_outputs = [c for c in emitted if isinstance(c, str)]
        self.assertIn("début", text_outputs)
        self.assertTrue(any("503" in t for t in text_outputs))

    async def test_stream_sse_503_exhausted_raises_without_backoff_loop(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "overload"}})
            + b"\n\n"
        )
        ai_responses = [
            _MockHttpxResponse(200, chunks=[sse_503]),
            _MockHttpxResponse(200, chunks=[sse_503]),
            _MockHttpxResponse(200, chunks=[sse_503]),
        ]
        captured_tiers: list[str | None] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body.get("serviceTier"))
            return _MockStreamCtx(ai_responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"x-goog-api-key": "test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            with self.assertRaises(echo_gemini_client._NonRetryableAPIError):
                async for _ in EchoGeminiClient.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    auth_providers=[self._ai_provider],
                    threshold=0,
                    max_retries=0,
                ):
                    pass

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["flex", None, "priority"])

        # Sous-cas CA : une trame SSE 503 immédiate sans thought ne doit pas déverrouiller l'endpoint AGY
        ca_responses = [
            _MockHttpxResponse(200, chunks=[sse_503]),
            _MockHttpxResponse(200, chunks=[sse_503]),
            _MockHttpxResponse(200, chunks=[sse_503]),
            _MockHttpxResponse(200, chunks=[sse_503]),
        ]

        def _fake_ca_stream(method, url, content=None, headers=None, timeout=None):
            return _MockStreamCtx(ca_responses.pop(0))

        fake_ca_client = mock.Mock()
        fake_ca_client.stream = mock.Mock(side_effect=_fake_ca_stream)
        orig_unlock = EchoStateManager.unlock_agy_endpoint

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_ca_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()),
            mock.patch.object(EchoStateManager, "unlock_agy_endpoint", autospec=True, side_effect=orig_unlock) as unlock_spy,
        ):
            with self.assertRaises(echo_gemini_client._NonRetryableAPIError):
                async for _ in EchoGeminiClient.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    auth_providers=[self._ca_provider],
                    threshold=0,
                    max_retries=0,
                ):
                    pass

        unlock_spy.assert_not_called()

    async def test_call_http_200_json_error_503_and_504_grpc_status_escalates_auto(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        responses = [
            _MockHttpxResponse(200, json_data={"error": {"code": 503, "message": "overload"}}),
            _MockHttpxResponse(200, json_data={"error": {"status": "DEADLINE_EXCEEDED", "message": "timeout"}}),
            _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "ok-after-json-err"}]}}]}},
            ),
        ]
        captured_tiers: list[str | None] = []

        async def _fake_post(url, json=None, headers=None, timeout=None):
            captured_tiers.append(json["request"].get("serviceTier"))
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            res = await EchoGeminiClient.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                auth_providers=[self._ca_provider],
            )

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None, "SERVICE_TIER_PRIORITY"])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok-after-json-err")

    async def test_call_timeout_on_flex_escalates_tier_before_agy_lock(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        captured_tiers: list[str | None] = []

        async def _fake_post(url, json=None, headers=None, timeout=None):
            captured_tiers.append(json["request"].get("serviceTier"))
            if len(captured_tiers) == 1:
                raise httpx.ReadTimeout("timeout")
            return _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "ok-after-timeout"}]}}]}},
            )

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)
        orig_lock = EchoStateManager.lock_agy_endpoint

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EchoStateManager, "lock_agy_endpoint", autospec=True, side_effect=orig_lock) as lock_spy,
        ):
            res = await EchoGeminiClient.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                auth_providers=[self._ca_provider],
            )

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok-after-timeout")

    async def test_call_http_403_single_provider_no_backoff_retries(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(return_value=_MockHttpxResponse(403, text="forbidden"))

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"x-goog-api-key": "test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            with self.assertRaises(httpx.HTTPStatusError):
                await EchoGeminiClient.call(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    auth_providers=[self._ai_provider],
                    threshold=2,
                    max_retries=2,
                )

        self.assertEqual(fake_client.post.call_count, 1)
        sleep_mock.assert_not_called()

    async def test_stream_zero_ram_file_marker_uses_streaming_content_and_escalates_503(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sample_file = Path(self._tmp_dir.name) / "zero_ram_sample.bin"
        sample_file.write_bytes(b"hello-zero-ram")

        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": "Analyse ce fichier"},
                        {"inline_data": {"mime_type": "application/octet-stream", "data": f"___ECHO_STREAM_FILE___{sample_file}___"}},
                    ],
                }
            ]
        }

        sse_503 = b"data: " + orjson.dumps({"error": {"code": 503, "message": "overload"}}) + b"\n\n"
        sse_ok = b"data: " + orjson.dumps({"candidates": [{"content": {"parts": [{"text": "zero-ram-ok"}]}}]}) + b"\n\n"
        responses = [
            _MockHttpxResponse(200, chunks=[sse_503]),
            _MockHttpxResponse(200, chunks=[sse_ok]),
        ]
        captured_tiers: list[str | None] = []
        is_async_gen_flags: list[bool] = []

        class _ZeroRamStreamCtx:
            def __init__(self, body_gen, resp) -> None:
                self._body_gen = body_gen
                self._resp = resp

            async def __aenter__(self) -> _MockHttpxResponse:
                raw_bytes = b"".join([chunk async for chunk in self._body_gen])
                parsed = orjson.loads(raw_bytes)
                captured_tiers.append(parsed.get("serviceTier"))
                return self._resp

            async def __aexit__(self, exc_type, exc, tb) -> bool:
                return False

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            is_async_gen_flags.append(inspect.isasyncgen(content))
            return _ZeroRamStreamCtx(content, responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"x-goog-api-key": "test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            chunks = [
                c
                async for c in EchoGeminiClient.stream(
                    MODEL_APOLLO,
                    payload,
                    self.user_id,
                    auth_providers=[self._ai_provider],
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(is_async_gen_flags, [True, True])
        self.assertEqual(captured_tiers, ["flex", None])
        self.assertEqual(chunks, [{"candidates": [{"content": {"parts": [{"text": "zero-ram-ok"}]}}]}])

    async def test_stream_sse_503_after_thought_and_buffered_function_call_escalates_auto_without_tool_leak(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_thought_1 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"thought": True, "text": "analyse..."}]}}]}})
            + b"\n\n"
        )
        sse_fc_1 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"functionCall": {"name": "control_subagents", "args": {"action": "status"}}}]}}]}})
            + b"\n\n"
        )
        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "This model is currently experiencing high demand..."}})
            + b"\n\n"
        )
        sse_thought_2 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"thought": True, "text": "suite..."}]}}]}})
            + b"\n\n"
        )
        sse_fc_2 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"functionCall": {"name": "delegate_to_agent", "args": {"task": "verify"}}}]}}]}})
            + b"\n\n"
        )

        responses = [
            _MockHttpxResponse(200, chunks=[sse_thought_1, sse_fc_1, sse_503]),
            _MockHttpxResponse(200, chunks=[sse_thought_2, sse_fc_2]),
        ]
        captured_tiers: list[str | None] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        orch_mod = _load_orchestrator_module()
        proc = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-sse-503-fc-retry", lang="fr")
        on_retry_calls = 0

        def _on_retry() -> None:
            nonlocal on_retry_calls
            on_retry_calls += 1
            proc.reset()

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            emitted = [
                c
                async for c in proc.consume(
                    EchoGeminiClient.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        auth_providers=[self._ca_provider],
                        on_retry=_on_retry,
                        is_committed=lambda: bool(proc.accumulated_text),
                    )
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(on_retry_calls, 1)
        tool_chunks = [
            c
            for c in emitted
            if isinstance(c, dict) and c.get("choices", [{}])[0].get("delta", {}).get("tool_calls")
        ]
        self.assertEqual(len(tool_chunks), 1)
        self.assertEqual(tool_chunks[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"], "delegate_to_agent")
        self.assertEqual([c["name"] for c in proc.accumulated_calls], ["delegate_to_agent"])
        text_outputs = [c for c in emitted if isinstance(c, str)]
        self.assertFalse(any("503" in t for t in text_outputs))

    async def test_stream_sse_503_after_committed_text_and_buffered_tool_clears_phantom_calls(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_text = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"text": "début"}]}}]}})
            + b"\n\n"
        )
        sse_fc = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"functionCall": {"name": "manage_terminal", "args": {"cmd": "ls"}}}]}}]}})
            + b"\n\n"
        )
        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "high demand"}})
            + b"\n\n"
        )

        responses = [_MockHttpxResponse(200, chunks=[sse_text, sse_fc, sse_503])]
        captured_tiers: list[str | None] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        orch_mod = _load_orchestrator_module()
        proc = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-sse-committed-fc", lang="fr")

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            emitted = [
                c
                async for c in proc.consume(
                    EchoGeminiClient.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        auth_providers=[self._ca_provider],
                        is_committed=lambda: bool(proc.accumulated_text),
                    )
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(len(captured_tiers), 1)
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX"])
        text_outputs = [c for c in emitted if isinstance(c, str)]
        self.assertIn("début", text_outputs)
        self.assertTrue(any("503" in t for t in text_outputs))
        self.assertEqual(proc.accumulated_calls, [])
        self.assertEqual(proc._pending_tool_deltas, [])

    async def test_stream_sse_503_after_filtered_ephemeral_text_still_escalates(self) -> None:
        EchoStateManager(user_id=self.user_id).save_setting(API_SERVICE_TIER_SETTING_KEY, "AUTO")

        sse_ephemeral = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"text": "<EPHEMERAL_MESSAGE>notice"}]}}]}})
            + b"\n\n"
        )
        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "high demand"}})
            + b"\n\n"
        )
        sse_ok = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}})
            + b"\n\n"
        )

        responses = [
            _MockHttpxResponse(200, chunks=[sse_ephemeral, sse_503]),
            _MockHttpxResponse(200, chunks=[sse_ok]),
        ]
        captured_tiers: list[str | None] = []

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            body = orjson.loads(content)
            captured_tiers.append(body["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(echo_gemini_client, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(EchoGeminiClient, "_get_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer test"})),
            mock.patch.object(echo_gemini_client.asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            chunks = [
                c
                async for c in EchoGeminiClient.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    auth_providers=[self._ca_provider],
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(chunks[-1]["response"]["candidates"][0]["content"]["parts"][0]["text"], "ok")


if __name__ == "__main__":
    unittest.main()
