# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires pour la priorité API (serviceTier moteurs Gemini), résilience 503/transport et Pipe.UserValves."""

from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager
import dataclasses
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
from _test_stubs import (  # noqa: E402
    ensure_open_webui_stubs as _shared_ensure_open_webui_stubs,
    fake_google_key as _fake_google_key,
)

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402
from echo_constants import (  # noqa: E402
    AGY_BASE_URLS,
    AUTH_METHOD_KEY_PRIMARY,
    AUTH_METHOD_OAUTH2,
    MODEL_APOLLO,
    MODEL_HEPHAESTUS,
)
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import EchoEngineRouter  # noqa: E402
from engines._gemini_shared import GeminiNonRetryableAPIError  # noqa: E402
from engines.engine_db import EngineDbStore  # noqa: E402
from engines.gemini_aistudio import auth as ai_auth, driver as ai_driver  # noqa: E402
from engines.gemini_aistudio.constants import ENGINE_SPEC as AISTUDIO_SPEC  # noqa: E402
from engines.gemini_aistudio.driver import GeminiAiStudioEngine  # noqa: E402
from engines.gemini_codeassist import driver as ca_driver  # noqa: E402
from engines.gemini_codeassist.constants import ENGINE_SPEC as CA_SPEC  # noqa: E402
from engines.gemini_codeassist.driver import GeminiCodeAssistEngine  # noqa: E402
from engines.gemini_vertex.constants import ENGINE_SPEC as VERTEX_SPEC  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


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
        self._users_root = str(Path(self._tmp_dir.name) / "users")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "ECHO_VAULT_ENCRYPTION_KEY": "test-vault-key-api-service-tier",
                "ECHO_AUTH_ENCRYPTION_KEY": "test-auth-key-api-service-tier",
            },
        )
        self._env_patch.start()
        self._attr_patches = [
            mock.patch.object(mod, "ECHO_USERS_ROOT", self._users_root)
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
    """Vérifie les spécifications déclaratives service_tiers de CA, AI Studio et Vertex."""

    def test_engine_specs_declare_expected_tiers_and_cascade(self) -> None:
        for spec in (CA_SPEC, AISTUDIO_SPEC, VERTEX_SPEC):
            with self.subTest(engine_id=spec.engine_id):
                st = spec.service_tiers
                self.assertIsNotNone(st)
                self.assertEqual(st.tiers, ("FLEX", "STANDARD", "PRIORITY"))
                self.assertEqual(st.default_tier, "AUTO")
                self.assertEqual(st.auto_cascade, ("FLEX", "STANDARD", "PRIORITY"))
                self.assertEqual(st.escalate_codes, frozenset({503, 504}))

    def test_engine_specs_wire_maps(self) -> None:
        self.assertEqual(
            CA_SPEC.service_tiers.wire_map,
            {"FLEX": "SERVICE_TIER_FLEX", "STANDARD": None, "PRIORITY": "SERVICE_TIER_PRIORITY"},
        )
        self.assertEqual(
            AISTUDIO_SPEC.service_tiers.wire_map,
            {"FLEX": "flex", "STANDARD": None, "PRIORITY": "priority"},
        )
        self.assertEqual(
            VERTEX_SPEC.service_tiers.wire_map,
            {"FLEX": "flex", "STANDARD": None, "PRIORITY": "priority"},
        )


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


class TestPrepareRequestContextServiceTier(unittest.TestCase, _IsolatedIdentityMixin):
    """Vérifie l'injection de serviceTier dans _build_envelope, _build_request_body et _prepare_dispatch."""

    def setUp(self) -> None:
        self._enter_isolated_identity("user_ctx_tier_test")
        self._ca_eng = GeminiCodeAssistEngine()
        self._ai_eng = GeminiAiStudioEngine()
        self._base_payload = {
            "contents": [{"role": "user", "parts": [{"text": "Bonjour"}]}],
        }

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    def test_standard_none_omits_and_flex_priority_inject_service_tier(self) -> None:
        ca_spec = self._ca_eng._resolve_model_spec(MODEL_APOLLO)
        ai_spec = self._ai_eng._resolve_model_spec(MODEL_APOLLO)

        # STANDARD (wire_tier=None) -> omission de serviceTier
        ca_std = self._ca_eng._build_envelope(ca_spec, self._base_payload, chat_id="c1", wire_tier=None, enable_paid_credits=False)
        ai_std = self._ai_eng._build_request_body(ai_spec, self._base_payload, wire_tier=None)
        self.assertNotIn("serviceTier", ca_std["request"])
        self.assertNotIn("serviceTier", ai_std)

        # FLEX
        ca_flex = self._ca_eng._build_envelope(ca_spec, self._base_payload, chat_id="c1", wire_tier="SERVICE_TIER_FLEX", enable_paid_credits=False)
        ai_flex = self._ai_eng._build_request_body(ai_spec, self._base_payload, wire_tier="flex")
        self.assertEqual(ca_flex["request"]["serviceTier"], "SERVICE_TIER_FLEX")
        self.assertEqual(ai_flex["serviceTier"], "flex")

        # PRIORITY
        ca_prio = self._ca_eng._build_envelope(ca_spec, self._base_payload, chat_id="c1", wire_tier="SERVICE_TIER_PRIORITY", enable_paid_credits=False)
        ai_prio = self._ai_eng._build_request_body(ai_spec, self._base_payload, wire_tier="priority")
        self.assertEqual(ca_prio["request"]["serviceTier"], "SERVICE_TIER_PRIORITY")
        self.assertEqual(ai_prio["serviceTier"], "priority")

    def test_flex_injects_service_tier_on_model_hephaestus(self) -> None:
        ca_img_spec = self._ca_eng._resolve_model_spec(MODEL_HEPHAESTUS)
        ai_img_spec = self._ai_eng._resolve_model_spec(MODEL_HEPHAESTUS)

        ca_img = self._ca_eng._build_envelope(ca_img_spec, self._base_payload, chat_id="c1", wire_tier="SERVICE_TIER_FLEX", enable_paid_credits=False)
        ai_img = self._ai_eng._build_request_body(ai_img_spec, self._base_payload, wire_tier="flex")
        self.assertEqual(ca_img["request"]["serviceTier"], "SERVICE_TIER_FLEX")
        self.assertEqual(ai_img["serviceTier"], "flex")

    def test_prepare_dispatch_service_tier_fallback_and_override_precedence(self) -> None:
        router = EchoEngineRouter()
        fake_model_spec = self._ca_eng._resolve_model_spec(MODEL_APOLLO)
        with (
            mock.patch.object(
                router,
                "resolve_binding",
                return_value=(self._ca_eng, fake_model_spec, {"service_tier": "PRIORITY"}),
            ),
            mock.patch.object(self._ca_eng, "has_active_credentials", return_value=True),
        ):
            _, _, _, kw_default = router._prepare_dispatch(self.user_id, MODEL_APOLLO, {})
            self.assertEqual(kw_default["service_tier"], "PRIORITY")

            _, _, _, kw_flex = router._prepare_dispatch(self.user_id, MODEL_APOLLO, {"service_tier": "FLEX"})
            self.assertEqual(kw_flex["service_tier"], "FLEX")

            _, _, _, kw_std = router._prepare_dispatch(self.user_id, MODEL_APOLLO, {"service_tier": "STANDARD"})
            self.assertEqual(kw_std["service_tier"], "STANDARD")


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


@asynccontextmanager
async def _noop_slot(*args, **kwargs):
    yield


class TestApiServiceTierAutoCascade503(unittest.IsolatedAsyncioTestCase, _IsolatedIdentityMixin):
    """Vérifie l'escalade serviceTier AUTO sur 503/transport/timeout, le Zéro-RAM et le Bug P3."""

    def setUp(self) -> None:
        self._enter_isolated_identity("user_auto_cascade_test")
        self._ca_provider = {
            "type": AUTH_METHOD_OAUTH2,
            "token": "tok-dummy",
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
        self._ca_headers = {"Authorization": "Bearer test", "User-Agent": echo_constants.ECHO_AGY_USER_AGENT}

    def tearDown(self) -> None:
        self._exit_isolated_identity()

    def _make_ca_engine(self, *, max_retries: int | None = None) -> GeminiCodeAssistEngine:
        spec = CA_SPEC
        if max_retries is not None:
            spec = dataclasses.replace(CA_SPEC, resilience=dataclasses.replace(CA_SPEC.resilience, max_retries=max_retries))
        eng = GeminiCodeAssistEngine(spec=spec)
        eng.scheduler.slot = _noop_slot
        return eng

    def _make_ai_engine(self, *, max_retries: int | None = None) -> GeminiAiStudioEngine:
        spec = AISTUDIO_SPEC
        if max_retries is not None:
            spec = dataclasses.replace(AISTUDIO_SPEC, resilience=dataclasses.replace(AISTUDIO_SPEC.resilience, max_retries=max_retries))
        eng = GeminiAiStudioEngine(spec=spec)
        eng.scheduler.slot = _noop_slot
        return eng

    async def test_call_auto_escalates_503_flex_to_standard_to_priority_without_sleep_or_agy_lock(self) -> None:
        eng = self._make_ca_engine()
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

        async def _fake_post(url, content=None, headers=None, timeout=None):
            req = orjson.loads(content)["request"]
            captured_tiers.append(req.get("serviceTier"))
            has_tier_keys.append("serviceTier" in req)
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EngineDbStore, "lock_endpoint_url", autospec=True, side_effect=EngineDbStore.lock_endpoint_url) as lock_spy,
        ):
            res = await eng.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                providers=[self._ca_provider],
                service_tier="AUTO",
                users_root=self._users_root,
            )

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None, "SERVICE_TIER_PRIORITY"])
        self.assertEqual(has_tier_keys, [True, False, True])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok")

    async def test_stream_auto_escalates_503_flex_to_standard_to_priority_ai_studio(self) -> None:
        eng = self._make_ai_engine()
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
            mock.patch.object(ai_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            chunks = [
                c
                async for c in eng.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    providers=[self._ai_provider],
                    service_tier="AUTO",
                    users_root=self._users_root,
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["flex", None, "priority"])
        self.assertEqual(has_tier_keys, [True, False, True])
        self.assertEqual(chunks, [{"candidates": [{"content": {"parts": [{"text": "stream-ok"}]}}]}])

    async def test_call_auto_exhausts_tiers_then_switches_agy_mirror_restarting_at_flex(self) -> None:
        eng = self._make_ca_engine(max_retries=0)
        responses = [
            _MockHttpxResponse(503, text="prod-flex-503"),
            _MockHttpxResponse(503, text="prod-std-503"),
            _MockHttpxResponse(503, text="prod-prio-503"),
            _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "daily-flex-ok"}]}}]}},
            ),
        ]
        calls: list[tuple[str, str | None]] = []

        async def _fake_post(url, content=None, headers=None, timeout=None):
            tier = orjson.loads(content)["request"].get("serviceTier")
            calls.append((url, tier))
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EngineDbStore, "lock_endpoint_url", autospec=True, side_effect=EngineDbStore.lock_endpoint_url) as lock_spy,
        ):
            res = await eng.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                providers=[self._ca_provider],
                service_tier="AUTO",
                users_root=self._users_root,
            )

        sleep_mock.assert_not_called()
        self.assertEqual(lock_spy.call_count, 1)
        self.assertEqual(lock_spy.call_args.args[2], 0)
        self.assertEqual(len(calls), 4)
        self.assertTrue(calls[0][0].startswith(AGY_BASE_URLS[0]))
        self.assertEqual(calls[0][1], "SERVICE_TIER_FLEX")
        self.assertTrue(calls[1][0].startswith(AGY_BASE_URLS[0]))
        self.assertIsNone(calls[1][1])
        self.assertTrue(calls[2][0].startswith(AGY_BASE_URLS[0]))
        self.assertEqual(calls[2][1], "SERVICE_TIER_PRIORITY")
        self.assertTrue(calls[3][0].startswith(AGY_BASE_URLS[1]))
        self.assertEqual(calls[3][1], "SERVICE_TIER_FLEX")
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "daily-flex-ok")

    async def test_call_fixed_flex_no_tier_escalation_on_503(self) -> None:
        eng = self._make_ai_engine(max_retries=1)
        responses = [
            _MockHttpxResponse(503, text="flex-503"),
            _MockHttpxResponse(
                200,
                json_data={"candidates": [{"content": {"parts": [{"text": "flex-retry-ok"}]}}]},
            ),
        ]
        captured_tiers: list[str | None] = []

        async def _fake_post(url, content=None, headers=None, timeout=None):
            captured_tiers.append(orjson.loads(content).get("serviceTier"))
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(ai_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            res = await eng.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                providers=[self._ai_provider],
                service_tier="FLEX",
                users_root=self._users_root,
            )

        self.assertEqual(captured_tiers, ["flex", "flex"])
        sleep_mock.assert_called_once()
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "flex-retry-ok")

    async def test_stream_sse_503_after_thought_escalates_auto_and_resets_processor(self) -> None:
        eng = self._make_ca_engine()
        sse_thought_1 = (
            b"data: "
            + orjson.dumps({"response": {"candidates": [{"content": {"parts": [{"thought": True, "text": "analyse..."}]}}]}})
            + b"\n\n"
        )
        sse_503 = (
            b"data: "
            + orjson.dumps({"error": {"code": 503, "message": "high demand"}})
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
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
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

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EngineDbStore, "lock_endpoint_url", autospec=True, side_effect=EngineDbStore.lock_endpoint_url) as lock_spy,
        ):
            emitted = [
                c
                async for c in proc.consume(
                    eng.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        providers=[self._ca_provider],
                        service_tier="AUTO",
                        users_root=self._users_root,
                        on_retry=_on_retry,
                        is_committed=lambda: bool(proc.accumulated_text),
                    )
                )
            ]

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(on_retry_calls, 1)
        self.assertEqual(proc.accumulated_text, "réponse finale")
        text_outputs = [c for c in emitted if isinstance(c, str)]
        self.assertFalse(any("503" in t for t in text_outputs))

    async def test_stream_sse_503_after_committed_text_does_not_retry(self) -> None:
        eng = self._make_ca_engine()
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
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        orch_mod = _load_orchestrator_module()
        proc = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-sse-committed", lang="fr")

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            with self.assertRaises(GeminiNonRetryableAPIError):
                async for _ in proc.consume(
                    eng.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        providers=[self._ca_provider],
                        service_tier="AUTO",
                        users_root=self._users_root,
                        is_committed=lambda: bool(proc.accumulated_text),
                    )
                ):
                    pass

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX"])
        self.assertEqual(proc.accumulated_text, "début")

    async def test_stream_sse_503_exhausted_raises_without_backoff_loop(self) -> None:
        ai_eng = self._make_ai_engine(max_retries=0)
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
            captured_tiers.append(orjson.loads(content).get("serviceTier"))
            return _MockStreamCtx(ai_responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(ai_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            with self.assertRaises(GeminiNonRetryableAPIError):
                async for _ in ai_eng.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    providers=[self._ai_provider],
                    service_tier="AUTO",
                    users_root=self._users_root,
                ):
                    pass

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["flex", None, "priority"])

    async def test_call_http_200_json_error_503_and_504_grpc_status_escalates_auto(self) -> None:
        eng = self._make_ca_engine()
        responses = [
            _MockHttpxResponse(200, json_data={"error": {"code": 503, "message": "overload"}}),
            _MockHttpxResponse(200, json_data={"error": {"status": "DEADLINE_EXCEEDED", "message": "timeout"}}),
            _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "ok-after-json-err"}]}}]}},
            ),
        ]
        captured_tiers: list[str | None] = []

        async def _fake_post(url, content=None, headers=None, timeout=None):
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
            return responses.pop(0)

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            res = await eng.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                providers=[self._ca_provider],
                service_tier="AUTO",
                users_root=self._users_root,
            )

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None, "SERVICE_TIER_PRIORITY"])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok-after-json-err")

    async def test_call_timeout_on_flex_escalates_tier_before_agy_lock(self) -> None:
        eng = self._make_ca_engine()
        captured_tiers: list[str | None] = []

        async def _fake_post(url, content=None, headers=None, timeout=None):
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
            if len(captured_tiers) == 1:
                raise httpx.ReadTimeout("timeout")
            return _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "ok-after-timeout"}]}}]}},
            )

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EngineDbStore, "lock_endpoint_url", autospec=True, side_effect=EngineDbStore.lock_endpoint_url) as lock_spy,
        ):
            res = await eng.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                providers=[self._ca_provider],
                service_tier="AUTO",
                users_root=self._users_root,
            )

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok-after-timeout")

    async def test_call_connect_error_on_flex_escalates_tier_before_agy_lock(self) -> None:
        """Contrat C2 : httpx.ConnectError (sous-classe TransportError) escalade avant lock AGY."""
        eng = self._make_ca_engine()
        captured_tiers: list[str | None] = []

        async def _fake_post(url, content=None, headers=None, timeout=None):
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
            if len(captured_tiers) == 1:
                raise httpx.ConnectError("connection refused")
            return _MockHttpxResponse(
                200,
                json_data={"response": {"candidates": [{"content": {"parts": [{"text": "ok-after-connect-err"}]}}]}},
            )

        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(side_effect=_fake_post)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
            mock.patch.object(EngineDbStore, "lock_endpoint_url", autospec=True, side_effect=EngineDbStore.lock_endpoint_url) as lock_spy,
        ):
            res = await eng.call(
                MODEL_APOLLO,
                self._base_payload,
                self.user_id,
                providers=[self._ca_provider],
                service_tier="AUTO",
                users_root=self._users_root,
            )

        sleep_mock.assert_not_called()
        lock_spy.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok-after-connect-err")

    async def test_call_http_403_single_provider_no_backoff_retries(self) -> None:
        eng = self._make_ai_engine(max_retries=2)
        fake_client = mock.Mock()
        fake_client.post = mock.AsyncMock(return_value=_MockHttpxResponse(403, text="forbidden"))

        with (
            mock.patch.object(ai_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            with self.assertRaises(httpx.HTTPStatusError):
                await eng.call(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    providers=[self._ai_provider],
                    service_tier="AUTO",
                    users_root=self._users_root,
                )

        self.assertEqual(fake_client.post.call_count, 1)
        sleep_mock.assert_not_called()

    async def test_stream_zero_ram_file_marker_uses_streaming_content_and_escalates_503(self) -> None:
        eng = self._make_ai_engine()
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
                captured_tiers.append(orjson.loads(raw_bytes).get("serviceTier"))
                return self._resp

            async def __aexit__(self, exc_type, exc, tb) -> bool:
                return False

        def _fake_stream(method, url, content=None, headers=None, timeout=None):
            is_async_gen_flags.append(inspect.isasyncgen(content))
            return _ZeroRamStreamCtx(content, responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(ai_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            chunks = [
                c
                async for c in eng.stream(
                    MODEL_APOLLO,
                    payload,
                    self.user_id,
                    providers=[self._ai_provider],
                    service_tier="AUTO",
                    users_root=self._users_root,
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(is_async_gen_flags, [True, True])
        self.assertEqual(captured_tiers, ["flex", None])
        self.assertEqual(chunks, [{"candidates": [{"content": {"parts": [{"text": "zero-ram-ok"}]}}]}])

    async def test_stream_sse_503_after_thought_and_buffered_function_call_escalates_auto_without_tool_leak(self) -> None:
        eng = self._make_ca_engine()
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
            + orjson.dumps({"error": {"code": 503, "message": "high demand"}})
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
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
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
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            emitted = [
                c
                async for c in proc.consume(
                    eng.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        providers=[self._ca_provider],
                        service_tier="AUTO",
                        users_root=self._users_root,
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

    async def test_stream_post_commit_sse_503_and_read_timeout_no_retry_no_pipe_cascade_bug_p3(self) -> None:
        """Bug P3 : SSE 503 et ReadTimeout post-engagement -> 0 retry driver, garde Pipe anti-cascade et purge calls."""
        eng = self._make_ca_engine()
        orch_mod = _load_orchestrator_module()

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

        # Sous-cas A : SSE 503 post-engagement
        proc_503 = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-p3-sse-503", lang="fr")
        calls_503: list[str | None] = []

        def _fake_stream_503(method, url, content=None, headers=None, timeout=None):
            calls_503.append(orjson.loads(content)["request"].get("serviceTier"))
            return _MockStreamCtx(_MockHttpxResponse(200, chunks=[sse_text, sse_fc, sse_503]))

        fake_client_503 = mock.Mock()
        fake_client_503.stream = mock.Mock(side_effect=_fake_stream_503)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client_503)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            with self.assertRaises(GeminiNonRetryableAPIError):
                async for _ in proc_503.consume(
                    eng.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        providers=[self._ca_provider],
                        service_tier="AUTO",
                        users_root=self._users_root,
                        is_committed=lambda: bool(proc_503.accumulated_text),
                    )
                ):
                    pass
        sleep_mock.assert_not_called()
        self.assertEqual(calls_503, ["SERVICE_TIER_FLEX"])
        self.assertEqual(proc_503.accumulated_text, "début")

        # Sous-cas B : httpx.ReadTimeout post-engagement
        class _ReadTimeoutResp(_MockHttpxResponse):
            async def aiter_bytes(self):
                yield sse_text
                yield sse_fc
                raise httpx.ReadTimeout("stream read timeout")

        proc_to = orch_mod.StreamProcessor(mock.Mock(), chat_id="chat-p3-read-timeout", lang="fr")
        calls_to: list[str | None] = []

        def _fake_stream_to(method, url, content=None, headers=None, timeout=None):
            calls_to.append(orjson.loads(content)["request"].get("serviceTier"))
            return _MockStreamCtx(_ReadTimeoutResp(200))

        fake_client_to = mock.Mock()
        fake_client_to.stream = mock.Mock(side_effect=_fake_stream_to)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client_to)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock_to,
        ):
            with self.assertRaises(httpx.ReadTimeout):
                async for _ in proc_to.consume(
                    eng.stream(
                        MODEL_APOLLO,
                        self._base_payload,
                        self.user_id,
                        providers=[self._ca_provider],
                        service_tier="AUTO",
                        users_root=self._users_root,
                        is_committed=lambda: bool(proc_to.accumulated_text),
                    )
                ):
                    pass
        sleep_mock_to.assert_not_called()
        self.assertEqual(calls_to, ["SERVICE_TIER_FLEX"])
        self.assertEqual(proc_to.accumulated_text, "début")

        # Sous-cas C : garde anti-cascade et purge systématique de proc.accumulated_calls dans Pipe.pipe
        orch_src = (PIPES_DIR / "echo_orchestrator.py").read_text(encoding="utf-8")
        tree = ast.parse(orch_src)
        target_handler = None
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.name == "e":
                seg = ast.get_source_segment(orch_src, node) or ""
                if "echo.pipe.fatal_api_400" in seg and "echo.pipe.api_critical_error" in seg:
                    target_handler = node
                    break
        self.assertIsNotNone(target_handler)

        handler_src = ast.get_source_segment(orch_src, target_handler) or ""
        self.assertIn("if is_auto and not proc.accumulated_text and cascade_attempt < max_cascade_attempts:", handler_src)

        break_count = 0
        for block in ast.walk(target_handler):
            for field_name in ("body", "orelse"):
                stmts = getattr(block, field_name, None)
                if isinstance(stmts, list):
                    for idx, stmt in enumerate(stmts):
                        if isinstance(stmt, ast.Break):
                            break_count += 1
                            self.assertGreater(idx, 0)
                            prev_src = ast.get_source_segment(orch_src, stmts[idx - 1]) or ""
                            self.assertEqual(prev_src.strip(), "proc.accumulated_calls.clear()")
        self.assertEqual(break_count, 4)

    async def test_stream_sse_503_after_filtered_ephemeral_text_still_escalates(self) -> None:
        eng = self._make_ca_engine()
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
            captured_tiers.append(orjson.loads(content)["request"].get("serviceTier"))
            return _MockStreamCtx(responses.pop(0))

        fake_client = mock.Mock()
        fake_client.stream = mock.Mock(side_effect=_fake_stream)

        with (
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value=self._ca_headers)),
            mock.patch.object(asyncio, "sleep", new=mock.AsyncMock()) as sleep_mock,
        ):
            chunks = [
                c
                async for c in eng.stream(
                    MODEL_APOLLO,
                    self._base_payload,
                    self.user_id,
                    providers=[self._ca_provider],
                    service_tier="AUTO",
                    users_root=self._users_root,
                )
            ]

        sleep_mock.assert_not_called()
        self.assertEqual(captured_tiers, ["SERVICE_TIER_FLEX", None])
        self.assertEqual(chunks[-1]["candidates"][0]["content"]["parts"][0]["text"], "ok")


if __name__ == "__main__":
    unittest.main()
