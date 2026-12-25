# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests anti-régression moteur openai-compat
author: Wilfried BARNAVON
version: 6.61.3.2
description: Suite unitaire isolée couvrant auth, SSRF, cascade modèles, codec SSE, concurrence, contexte dynamique, PAYG usage_ledger et médias.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.3.2: Tests séparation 'none' / unsupported_efforts dans resolve_openai_reasoning_effort(), degrade_reasoning_meta() et engine.call().
# 6.59.5.1: Création des tests anti-régression du moteur openai-compat (SSRF/auth, codec SSE, PAYG, contexte dynamique, médias).

from __future__ import annotations

import base64
import dataclasses
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import orjson

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_pricing  # noqa: E402
from echo_http import FatalAPIError  # noqa: E402
from engines import EngineRoleUnavailableError  # noqa: E402
from engines.engine_db import EngineDbStore  # noqa: E402
from engines.specs import PricingSpec, UsageReport  # noqa: E402
from engines.openai_compat import ENGINE_SPEC, OpenAICompatEngine  # noqa: E402
from engines.openai_compat.auth import (  # noqa: E402
    build_openai_endpoint,
    get_cached_model_meta,
    probe_openai_models,
    validate_openai_base_url,
)
from engines.openai_compat.codec import (  # noqa: E402
    OpenAIStreamParser,
    degrade_reasoning_meta,
    echo_payload_to_openai_body,
    openai_response_to_echo,
    resolve_openai_reasoning_effort,
)
from engines.openai_compat.constants import (  # noqa: E402
    DEFAULT_CONTEXT_WINDOW,
    MAX_INFLIGHT_CAP,
    OPENAI_STANDARD_TTS_VOICES,
)

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeStreamResponse:
    def __init__(self, status_code: int, lines: list[str], err_text: str = "", raw_chunks: list[bytes] | None = None) -> None:
        self.status_code = status_code
        self._lines = lines
        self._err_text = err_text
        self._raw_chunks = list(raw_chunks or [])

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def aread(self) -> bytes:
        return self._err_text.encode("utf-8")

    async def aiter_lines(self):
        for line in self._lines:
            if line == "__RAISE_TIMEOUT__":
                raise httpx.ReadTimeout("stream stalled")
            yield line

    async def aiter_bytes(self):
        for chunk in self._raw_chunks:
            yield chunk


class _FakeHttpClient:
    def __init__(
        self,
        responses: list[httpx.Response] | None = None,
        stream_responses: list[_FakeStreamResponse] | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._stream_responses = list(stream_responses or [])
        self.calls: list[dict] = []

    async def __aenter__(self) -> _FakeHttpClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def get(self, url: str, headers=None, follow_redirects=False, timeout=None) -> httpx.Response:
        self.calls.append({"method": "GET", "url": url, "headers": dict(headers or {}), "follow_redirects": follow_redirects})
        return self._responses.pop(0)

    async def post(
        self, url: str, content=None, json=None, files=None, data=None, headers=None, follow_redirects=False, timeout=None
    ) -> httpx.Response:
        body = orjson.loads(content) if content else json
        self.calls.append(
            {
                "method": "POST",
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
                "files": files,
                "data": data,
                "follow_redirects": follow_redirects,
            }
        )
        return self._responses.pop(0)

    def stream(
        self, method: str, url: str, content=None, json=None, headers=None, follow_redirects=False, timeout=None
    ):
        body = orjson.loads(content) if content else json
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}), "body": body, "follow_redirects": follow_redirects}
        )
        return self._stream_responses.pop(0)

    async def aclose(self) -> None:
        return None


from _test_stubs import patch_ephemeral_vault_key as _patch_ephemeral_vault_key  # noqa: E402


class TestOpenAICompatAuthAndSSRF(unittest.IsolatedAsyncioTestCase):
    """Validation SSRF, assemblage d'URL, persistance AEAD champ par champ et sonde /models."""

    def test_ssrf_blocks_dangerous_targets_and_allows_valid(self) -> None:
        blocked_urls = [
            "http://169.254.169.254/latest/meta-data",
            "http://localhost:8000/v1",
            "http://api.localhost/v1",
            "http://host.docker.internal:8000/v1",
            "http://echo-webui:8080/v1",
            "http://10.20.50.10:8000/v1",
            "file:///etc/passwd",
            "https://user:pass@api.openai.com/v1",
            "https://api.openai.com/v1\r\nX-Injected: 1",
            "https://api.openai.com/v1?foo=1",
        ]
        for url in blocked_urls:
            ok, reason, _ = validate_openai_base_url(url, resolve_dns=False)
            self.assertFalse(ok, f"URL devrait être bloquée : {url}")
            self.assertTrue(reason)

        for ok_url, expected in (
            ("https://api.openai.com/v1/", "https://api.openai.com/v1"),
            ("http://192.168.1.50:8000/v1", "http://192.168.1.50:8000/v1"),
        ):
            ok, _, norm = validate_openai_base_url(ok_url, resolve_dns=False)
            self.assertTrue(ok, f"URL devrait être autorisée : {ok_url}")
            self.assertEqual(norm, expected)

    def test_build_openai_endpoint(self) -> None:
        self.assertEqual(build_openai_endpoint("https://api.openai.com/v1/", "/models"), "https://api.openai.com/v1/models")
        self.assertEqual(build_openai_endpoint("http://192.168.1.50:8000", "chat/completions"), "http://192.168.1.50:8000/chat/completions")

    async def test_save_credentials_field_by_field_and_probe_models(self) -> None:
        _patch_ephemeral_vault_key(self)
        engine = OpenAICompatEngine()
        sample_tok = "tok-" + secrets.token_hex(8)

        with tempfile.TemporaryDirectory() as tmp:
            # 1. api_key seule -> aucun appel réseau.
            with mock.patch("engines.openai_compat.driver.probe_openai_models", new_callable=mock.AsyncMock) as probe_mock:
                status = await engine.save_credentials("u1", {"api_key": sample_tok}, validate=True, users_root=tmp)
                probe_mock.assert_not_awaited()
                self.assertFalse(status["configured"])
                self.assertTrue(status["api_key_configured"])

            # 2. base_url seule (on efface api_key) -> sonde sans Authorization.
            ok_resp = httpx.Response(200, content=orjson.dumps({"data": [{"id": "gpt-4.1"}]}))
            fake_no_auth = _FakeHttpClient([ok_resp])
            with mock.patch("engines.openai_compat.auth._get_global_client", new=mock.AsyncMock(return_value=fake_no_auth)):
                status = await engine.save_credentials(
                    "u1", {"base_url": "http://192.168.1.50:8000/v1", "api_key": ""}, validate=True, users_root=tmp
                )
            self.assertTrue(status["configured"])
            self.assertNotIn("Authorization", fake_no_auth.calls[0]["headers"])
            self.assertFalse(fake_no_auth.calls[0]["follow_redirects"])

            # 3. base_url + api_key -> sonde avec Bearer.
            fake_with_auth = _FakeHttpClient([httpx.Response(200, content=orjson.dumps([{"id": "local-a"}]))])
            with mock.patch("engines.openai_compat.auth._get_global_client", new=mock.AsyncMock(return_value=fake_with_auth)):
                status = await engine.save_credentials(
                    "u1", {"base_url": "http://192.168.1.50:8000/v1", "api_key": sample_tok}, validate=True, users_root=tmp
                )
            self.assertTrue(status["configured"])
            self.assertTrue(status["api_key_configured"])
            self.assertEqual(fake_with_auth.calls[0]["headers"]["Authorization"], f"Bearer {sample_tok}")

        # 4. Sonde /models directe : 200 OK et rejet 401.
        c_ok = _FakeHttpClient([httpx.Response(200, content=orjson.dumps({"data": [{"id": "m1"}, {"id": "m2"}]}))])
        ok, _, ids = await probe_openai_models("http://192.168.1.50:8000/v1", sample_tok, http_client=c_ok)
        self.assertTrue(ok)
        self.assertEqual(ids, ["m1", "m2"])

        c_401 = _FakeHttpClient([httpx.Response(401, content=b'{"error":"unauthorized"}')])
        ok401, reason401, ids401 = await probe_openai_models("http://192.168.1.50:8000/v1", sample_tok, http_client=c_401)
        self.assertFalse(ok401)
        self.assertIn("401", reason401)
        self.assertEqual(ids401, [])


class TestOpenAICompatCascadeAndCodec(unittest.TestCase):
    """Résolution dynamique model_id, roundtrip codec et parsing SSE incrémental."""

    def test_build_dynamic_model_spec_strict_roles(self) -> None:
        engine = OpenAICompatEngine()
        for role, tag in (("chat", "gpt-4.1"), ("distill", "gpt-4.1-nano"), ("stt", "whisper-1"), ("tts", "gpt-4o-mini-tts"), ("image_gen", "gpt-image-1")):
            with self.assertRaises(EngineRoleUnavailableError):
                engine.build_dynamic_model_spec("", role)
            self.assertEqual(engine.build_dynamic_model_spec(tag, role).id, tag)

    def test_echo_payload_to_openai_body_roundtrip(self) -> None:
        img_b64 = base64.b64encode(b"imgdata").decode("ascii")
        payload = {
            "systemInstruction": {"parts": [{"text": "System prompt"}, {"thought": True, "text": "skip"}]},
            "contents": [
                {"role": "user", "parts": [{"text": "Describe"}, {"inlineData": {"mimeType": "image/jpeg", "data": img_b64}}]},
                {"role": "model", "parts": [{"thought": True, "text": "hidden"}, {"functionCall": {"name": "get_weather", "args": {"city": "Paris"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"name": "get_weather", "response": {"temp": 21}}}]},
            ],
            "tools": [{"functionDeclarations": [{"name": "get_weather", "description": "Weather", "parameters": {"type": "object"}}]}],
            "generationConfig": {"temperature": 0.2, "topP": 0.9, "maxOutputTokens": 512},
        }
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        body, effort = echo_payload_to_openai_body(
            "gpt-4.1",
            payload,
            ENGINE_SPEC.models["openai-chat"],
            requested_thinking="xhigh",
            response_schema=schema,
            stream=True,
        )
        self.assertEqual(effort, "high")
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertTrue(body["stream"])
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertEqual(
            body["response_format"],
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "echo_response",
                    "schema": {**schema, "additionalProperties": False},
                },
            },
        )
        self.assertEqual(body["messages"][0], {"role": "system", "content": "System prompt"})
        self.assertEqual(body["messages"][1]["content"][1]["image_url"]["url"], f"data:image/jpeg;base64,{img_b64}")
        call_id = body["messages"][2]["tool_calls"][0]["id"]
        self.assertEqual(body["messages"][2]["content"], None)
        self.assertEqual(body["messages"][3]["role"], "tool")
        self.assertEqual(body["messages"][3]["tool_call_id"], call_id)
        self.assertEqual(body["tools"][0]["function"]["name"], "get_weather")
        self.assertEqual(body["max_tokens"], 512)

        body_json, _ = echo_payload_to_openai_body(
            "gpt-4.1", {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
            ENGINE_SPEC.models["openai-chat"], is_json=True,
        )
        self.assertEqual(body_json["response_format"], {"type": "json_object"})

    def test_openai_response_to_echo_and_usage(self) -> None:
        raw = {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "reasoning_content": "plan",
                        "content": "hello",
                        "tool_calls": [{"id": "c1", "function": {"name": "ping", "arguments": '{"n":1}'}}],
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 25},
                "completion_tokens": 60,
                "completion_tokens_details": {"reasoning_tokens": 20},
            },
        }
        echo_resp, usage = openai_response_to_echo(raw)
        self.assertIsNotNone(usage)
        assert usage is not None
        self.assertEqual(usage.uncached_input, 75)
        self.assertEqual(usage.cached_input, 25)
        self.assertEqual(usage.output_text, 40)
        self.assertEqual(usage.output_reasoning, 20)
        parts = echo_resp["candidates"][0]["content"]["parts"]
        self.assertEqual(parts[0], {"thought": True, "text": "plan"})
        self.assertEqual(parts[1], {"text": "hello"})
        self.assertEqual(parts[2], {"functionCall": {"id": "c1", "name": "ping", "args": {"n": 1}}})
        self.assertEqual(echo_resp["candidates"][0]["finishReason"], "STOP")

    def test_stream_parser_multi_delta_tool_calls_and_final_usage(self) -> None:
        parser = OpenAIStreamParser()
        self.assertIsNone(parser.feed_line(": keep-alive"))
        r1 = parser.feed_line('data: {"choices":[{"delta":{"reasoning_content":"r1"}}]}')
        self.assertEqual(r1[0]["candidates"][0]["content"]["parts"], [{"thought": True, "text": "r1"}])
        r2 = parser.feed_line('data: {"choices":[{"delta":{"reasoning":"r2"}}]}')
        self.assertEqual(r2[0]["candidates"][0]["content"]["parts"], [{"thought": True, "text": "r2"}])
        self.assertIsNone(parser.feed_line('data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"tc1","function":{"name":"sum","arguments":"{\\"a\\":"}}]}}]}'))
        self.assertIsNone(parser.feed_line('data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"2}"}}]}}]}'))
        r_fin = parser.feed_line('data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}')
        self.assertEqual(
            r_fin[0]["candidates"][0]["content"]["parts"],
            [{"functionCall": {"id": "tc1", "name": "sum", "args": {"a": 2}}}],
        )
        r_usage = parser.feed_line(
            'data: {"choices":[],"usage":{"prompt_tokens":50,"completion_tokens":10}}'
        )
        self.assertIsNotNone(r_usage[1])
        self.assertIn("usageMetadata", r_usage[0])
        self.assertNotIn("candidates", r_usage[0])
        self.assertIsNone(parser.feed_line("data: [DONE]"))


class TestOpenAICompatRuntimePaygAndContext(unittest.IsolatedAsyncioTestCase):
    """Concurrence, fenêtre dynamique models.dev, dégradation reasoning, résilience stream et PAYG."""

    def test_concurrency_override_bounds(self) -> None:
        engine = OpenAICompatEngine()
        self.assertEqual(engine._resolve_concurrency_override({"max_inflight": 1}).mode, "serial_pipe")
        p4 = engine._resolve_concurrency_override({"max_inflight": 4})
        self.assertEqual((p4.mode, p4.max_inflight), ("parallel", 4))
        p99 = engine._resolve_concurrency_override({"max_inflight": 99})
        self.assertEqual((p99.mode, p99.max_inflight), ("parallel", MAX_INFLIGHT_CAP))

    def test_models_dev_parse_and_dynamic_context_window(self) -> None:
        payload = {
            "openai": {
                "models": {
                    "gpt-4.1": {"cost": {"input": 2.0, "output": 8.0, "cache_read": 0.5}, "limit": {"context": 1_047_576}},
                    "gpt-4o": {"cost": {"input": 2.5, "output": 10.0, "cache_read": 1.25}, "limit": {"context": 128_000}},
                }
            }
        }
        parsed = echo_pricing.parse_models_dev_payload(payload, [], as_of="2026-12-22", include_all_priced=True)
        self.assertEqual(parsed["gpt-4.1"]["context_window"], 1_047_576)
        self.assertEqual(parsed["openai/gpt-4.1"]["context_window"], 1_047_576)
        fake_cfg = {"models_dev_cache": parsed}

        engine = OpenAICompatEngine()
        gpt_spec = engine.build_dynamic_model_spec("gpt-4.1", "chat")
        local_spec = engine.build_dynamic_model_spec("mon-llm-local", "chat")
        with mock.patch("echo_pricing.load_pricing_config", return_value=fake_cfg):
            self.assertEqual(echo_pricing.resolve_model_context_window("gpt-4.1"), 1_047_576)
            self.assertEqual(echo_pricing.resolve_model_context_window("openai/gpt-4.1"), 1_047_576)
            eff_auto = engine.resolve_effective_model_spec("u1", gpt_spec, {"context_window": 0})
            self.assertEqual(eff_auto.max_input_tokens, 1_047_576)
            eff_unknown = engine.resolve_effective_model_spec("u1", local_spec, {})
            self.assertEqual(eff_unknown.max_input_tokens, DEFAULT_CONTEXT_WINDOW)
            eff_explicit = engine.resolve_effective_model_spec("u1", local_spec, {"context_window": 512_000})
            self.assertEqual(eff_explicit.max_input_tokens, 512_000)
            capped_spec = dataclasses.replace(gpt_spec, max_input_tokens=200_000)
            eff_admin = engine.resolve_effective_model_spec(
                "u1", capped_spec, {"context_window": 512_000}, detected_is_authoritative=True
            )
            self.assertEqual(eff_admin.max_input_tokens, 512_000)
            eff_clamped = engine.resolve_effective_model_spec(
                "u1", capped_spec, {"context_window": 2_000_000}, detected_is_authoritative=True
            )
            self.assertEqual(eff_clamped.max_input_tokens, 1_047_576)

    async def test_reasoning_degradation_fatal_400_and_stream_no_retry_after_commit(self) -> None:
        _patch_ephemeral_vault_key(self)
        engine = OpenAICompatEngine()
        with tempfile.TemporaryDirectory() as tmp:
            fake_client = _FakeHttpClient(
                responses=[
                    httpx.Response(400, content=b'{"error":"reasoning_effort unsupported"}'),
                    httpx.Response(200, content=orjson.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})),
                    httpx.Response(400, content=b'{"error":"invalid messages"}'),
                ],
                stream_responses=[
                    _FakeStreamResponse(200, ['data: {"choices":[{"delta":{"content":"part1"}}]}', "__RAISE_TIMEOUT__"])
                ],
            )
            with (
                mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("http://192.168.1.50:8000/v1", "")),
                mock.patch("engines.openai_compat.driver._get_global_client", new_callable=mock.AsyncMock, return_value=fake_client),
            ):
                res = await engine.call(
                    "custom-model",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u1",
                    requested_thinking="high",
                    users_root=tmp,
                )
                self.assertEqual(res["candidates"][0]["content"]["parts"], [{"text": "ok"}])
                self.assertIn("reasoning_effort", fake_client.calls[0]["body"])
                self.assertNotIn("reasoning_effort", fake_client.calls[1]["body"])
                meta = get_cached_model_meta(EngineDbStore(ENGINE_SPEC, users_root=tmp), "u1", "custom-model", allow_stale=True)
                self.assertIs(meta["reasoning_supported"], False)

                with self.assertRaises(FatalAPIError):
                    await engine.call(
                        "custom-model",
                        {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                        "u1",
                        users_root=tmp,
                    )

                chunks = []
                with self.assertRaises(RuntimeError):
                    async for ch in engine.stream(
                        "custom-model",
                        {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                        "u1",
                        users_root=tmp,
                    ):
                        chunks.append(ch)
                self.assertEqual(len(chunks), 1)
                self.assertEqual(sum(1 for c in fake_client.calls if c["method"] == "POST" and len(fake_client._stream_responses) == 0 and c["body"].get("stream")), 1)

    async def test_payg_usage_ledger_priced_and_unknown_models(self) -> None:
        _patch_ephemeral_vault_key(self)
        engine = OpenAICompatEngine()
        fake_cfg = {
            "models_dev_cache": {
                "gpt-4o": {"input_per_1m_usd": 2.5, "cached_per_1m_usd": 1.25, "output_per_1m_usd": 10.0, "as_of": "2026-12-22", "source_id": "openai/gpt-4o"},
                "openai/gpt-4o": {"input_per_1m_usd": 2.5, "cached_per_1m_usd": 1.25, "output_per_1m_usd": 10.0, "as_of": "2026-12-22", "source_id": "openai/gpt-4o"},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            fake_client = _FakeHttpClient(
                responses=[
                    httpx.Response(200, content=orjson.dumps({"choices": [{"message": {"content": "a"}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 500}})),
                    httpx.Response(200, content=orjson.dumps({"choices": [{"message": {"content": "b"}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 500}})),
                    httpx.Response(200, content=orjson.dumps({"choices": [{"message": {"content": "c"}}], "usage": {"prompt_tokens": 200, "completion_tokens": 100}})),
                ]
            )
            with (
                mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("https://api.openai.com/v1", "")),
                mock.patch("engines.openai_compat.driver._get_global_client", new_callable=mock.AsyncMock, return_value=fake_client),
                mock.patch("echo_pricing.load_pricing_config", return_value=fake_cfg),
            ):
                await engine.call("gpt-4o", {"contents": [{"role": "user", "parts": [{"text": "1"}]}]}, "u1", users_root=tmp)
                await engine.call("openai/gpt-4o", {"contents": [{"role": "user", "parts": [{"text": "2"}]}]}, "u1", users_root=tmp)
                await engine.call("mon-llm-local", {"contents": [{"role": "user", "parts": [{"text": "3"}]}]}, "u1", users_root=tmp)

            snap = await engine.get_quota_snapshot("u1", users_root=tmp)
            self.assertEqual(snap["mode"], "usage_ledger")
            self.assertGreater(snap["by_model"]["gpt-4o"]["estimated_cost_usd"], 0.0)
            self.assertGreater(snap["by_model"]["openai/gpt-4o"]["estimated_cost_usd"], 0.0)
            self.assertEqual(snap["by_model"]["mon-llm-local"]["estimated_cost_usd"], 0.0)
            self.assertEqual(snap["by_model"]["mon-llm-local"]["requests_count"], 1)
            self.assertEqual(snap["totals"]["requests_count"], 3)
            self.assertEqual(snap["totals"]["input_tokens"], 2200)
            self.assertEqual(snap["totals"]["output_tokens"], 1100)

    async def test_discover_models_role_detailed_vs_summary(self) -> None:
        engine = OpenAICompatEngine()
        model_ids = ["gpt-4.1", "o4-mini"]
        with (
            mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("https://api.openai.com/v1", "")),
            mock.patch("engines.openai_compat.driver.probe_openai_models", new=mock.AsyncMock(return_value=(True, "", model_ids))),
        ):
            detailed = await engine.discover_models("u1", role="chat")
            summary = await engine.discover_models("u1", role=None)

        self.assertEqual([m["id"] for m in detailed], model_ids)
        for item in detailed:
            self.assertIn("chat", item["roles"])
            self.assertIsInstance(item["thinking"]["supported_levels"], list)
            self.assertTrue(item["thinking"]["supported_levels"])
            self.assertIn("max_input_tokens", item)
            self.assertIn("modalities", item)

        expected_roles = sorted(ENGINE_SPEC.roles)
        self.assertEqual(
            summary,
            [{"id": mid, "label": mid, "roles": expected_roles} for mid in model_ids],
        )

    def test_get_cached_quota_snapshot_usage_ledger(self) -> None:
        engine = OpenAICompatEngine()
        pricing = PricingSpec(input_per_1m_usd=2.0, cached_per_1m_usd=0.5, output_per_1m_usd=10.0)
        usage = UsageReport(uncached_input=100, cached_input=25, output_text=40, output_reasoning=10)
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineDbStore(ENGINE_SPEC, users_root=tmp)
            store.record_usage("u_ledger_cache", "gpt-4.1", usage, pricing=pricing)
            snap = engine.get_cached_quota_snapshot("u_ledger_cache", users_root=tmp)

        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap["mode"], "usage_ledger")
        self.assertEqual(snap["totals"]["input_tokens"], 100)
        self.assertEqual(snap["totals"]["cached_tokens"], 25)
        self.assertEqual(snap["totals"]["output_tokens"], 50)
        self.assertEqual(snap["totals"]["requests_count"], 1)
        self.assertGreater(snap["totals"]["estimated_cost_usd"], 0.0)
        self.assertIn("gpt-4.1", snap["by_model"])


class TestOpenAICompatMedia(unittest.IsolatedAsyncioTestCase):
    """Adaptateurs média STT, TTS, voix standard et génération/édition d'image."""

    async def test_stt_tts_and_voices(self) -> None:
        engine = OpenAICompatEngine()
        voices = await engine.list_tts_voices()
        self.assertEqual([v["id"] for v in voices], list(OPENAI_STANDARD_TTS_VOICES))
        self.assertEqual(voices[0]["gender"], "female")
        self.assertTrue(all({"id", "name", "locale", "gender", "multilingual"} <= set(v.keys()) for v in voices))
        self.assertIsNotNone(engine.spec.models["openai-tts"].tts)
        self.assertEqual(engine.spec.models["openai-tts"].tts.output_mime, "audio/wav")

        stt_client = _FakeHttpClient([httpx.Response(200, headers={"content-type": "application/json"}, content=b'{"text":"bonjour"}')])
        tts_client = _FakeHttpClient(stream_responses=[_FakeStreamResponse(200, [], raw_chunks=[b"RIFF", b"WAVE"])])
        with (
            mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("http://192.168.1.50:8000/v1", "")),
            mock.patch("engines.openai_compat.media._get_global_client", new=mock.AsyncMock(side_effect=[stt_client, tts_client])),
        ):
            txt = await engine.transcribe_stt(b"audio", "audio/wav", "hint", "u1", target_model="whisper-1")
            self.assertEqual(txt, "bonjour")
            self.assertTrue(stt_client.calls[0]["url"].endswith("/audio/transcriptions"))
            self.assertFalse(stt_client.calls[0]["follow_redirects"])

            out = b"".join([ch async for ch in engine.synthesize_tts("hello", user_id="u1", voice="fr-FR-DeniseNeural", model_id="gpt-4o-mini-tts")])
            self.assertEqual(out, b"RIFFWAVE")
            self.assertEqual(tts_client.calls[0]["body"]["voice"], "alloy")
            self.assertFalse(tts_client.calls[0]["follow_redirects"])

    async def test_image_generation_retry_and_edits(self) -> None:
        engine = OpenAICompatEngine()
        img_b64 = base64.b64encode(b"pngbytes").decode("ascii")
        gen_client = _FakeHttpClient(
            [
                httpx.Response(400, content=b'{"error":"unknown parameter: response_format"}'),
                httpx.Response(200, content=orjson.dumps({"data": [{"b64_json": img_b64}]})),
            ]
        )
        edit_client = _FakeHttpClient([httpx.Response(200, content=orjson.dumps({"data": [{"b64_json": img_b64}]}))])
        with (
            mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("http://192.168.1.50:8000/v1", "")),
            mock.patch("engines.openai_compat.media._get_global_client", new=mock.AsyncMock(side_effect=[gen_client, edit_client])),
        ):
            res_gen = await engine.call(
                "gpt-image-1",
                {"contents": [{"role": "user", "parts": [{"text": "draw a cat"}]}]},
                "u1",
                role="image_gen",
            )
            self.assertEqual(res_gen["candidates"][0]["content"]["parts"][0]["inlineData"]["data"], img_b64)
            self.assertEqual(gen_client.calls[0]["body"]["response_format"], "b64_json")
            self.assertNotIn("response_format", gen_client.calls[1]["body"])
            self.assertFalse(gen_client.calls[0]["follow_redirects"])
            self.assertFalse(gen_client.calls[1]["follow_redirects"])

            res_edit = await engine.call(
                "gpt-image-1",
                {"contents": [{"role": "user", "parts": [{"text": "make it blue"}, {"inlineData": {"mimeType": "image/png", "data": img_b64}}]}]},
                "u1",
                role="image_gen",
            )
            self.assertEqual(res_edit["candidates"][0]["content"]["parts"][0]["inlineData"]["data"], img_b64)
            self.assertTrue(edit_client.calls[0]["url"].endswith("/images/edits"))
            self.assertIn("image", edit_client.calls[0]["files"])
            self.assertFalse(edit_client.calls[0]["follow_redirects"])


class TestOpenAICompatRuntimeSsrfAndEngineId(unittest.IsolatedAsyncioTestCase):
    """Tests Phase 2 : revalidation SSRF runtime async et paramétrage engine_id."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)

    async def test_async_validate_openai_base_url(self) -> None:
        from engines.openai_compat.auth import async_validate_openai_base_url

        ok_bad, reason, _ = await async_validate_openai_base_url("http://127.0.0.1:8000/v1", resolve_dns=False)
        self.assertFalse(ok_bad)
        self.assertTrue(reason)
        ok_good, _, norm = await async_validate_openai_base_url("http://192.168.1.50:8000/v1/", resolve_dns=False)
        self.assertTrue(ok_good)
        self.assertEqual(norm, "http://192.168.1.50:8000/v1")

    def test_resolve_openai_credentials_custom_engine_id(self) -> None:
        from engines.openai_compat.auth import resolve_openai_credentials

        fake_sm = mock.MagicMock()
        fake_sm.get_engine_credentials.return_value = {
            "enabled": True,
            "credentials": {"base_url": "http://192.168.1.88:8000/v1/", "api_key": "k-oa"},
        }
        with mock.patch("echo_state_manager.EchoStateManager", return_value=fake_sm):
            url, key = resolve_openai_credentials("u1", engine_id="custom-id")
        fake_sm.get_engine_credentials.assert_called_once_with("custom-id")
        self.assertEqual((url, key), ("http://192.168.1.88:8000/v1", "k-oa"))

    async def test_runtime_ssrf_blocks_db_url_in_call_stream_and_discover(self) -> None:
        engine = OpenAICompatEngine(ENGINE_SPEC)
        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_oa_ssrf_db"
            await engine.save_credentials(uid, {"base_url": "http://169.254.169.254/v1"}, validate=False, users_root=tmp)
            self.assertEqual(await engine.discover_models(uid, users_root=tmp), [])
            with self.assertRaises(ValueError):
                await engine.call("gpt-4o", {"contents": []}, uid, users_root=tmp)
            with self.assertRaises(ValueError):
                async for _ in engine.stream("gpt-4o", {"contents": []}, uid, users_root=tmp):
                    pass


class TestOpenAICompatMaxOutputTokensAndTruncation(unittest.TestCase):
    """Tests Lot 1 : max_output_tokens OpenAI-compat, models.dev limit.output et garde tool_call tronqué."""

    def test_parse_models_dev_payload_extracts_limit_output(self) -> None:
        raw = {
            "openai": {
                "models": {
                    "gpt-4.1": {
                        "cost": {"input": 2.0, "output": 8.0},
                        "limit": {"context": 1000000, "output": 32768},
                    },
                },
            },
        }
        targeted = echo_pricing.parse_models_dev_payload(raw, ["gpt-4.1"], as_of="2026-12-25")
        self.assertEqual(targeted["gpt-4.1"]["max_output_tokens"], 32768)

        all_priced = echo_pricing.parse_models_dev_payload(raw, [], include_all_priced=True, as_of="2026-12-25")
        self.assertEqual(all_priced["gpt-4.1"]["max_output_tokens"], 32768)
        self.assertEqual(all_priced["openai/gpt-4.1"]["max_output_tokens"], 32768)

    def test_ui_zero_does_not_emit_max_tokens_even_with_models_dev_cache(self) -> None:
        from echo_constants import get_generation_config

        engine = OpenAICompatEngine()
        fake_cfg = {
            "models_dev_cache": {
                "gpt-4.1": {
                    "input_per_1m_usd": 2.0,
                    "cached_per_1m_usd": 0.5,
                    "output_per_1m_usd": 8.0,
                    "context_window": 128000,
                    "max_output_tokens": 32768,
                    "as_of": "2026-12-25",
                    "source_id": "openai/gpt-4.1",
                },
            },
        }
        with mock.patch("echo_pricing.load_pricing_config", return_value=fake_cfg):
            dyn_spec = engine.build_dynamic_model_spec("gpt-4.1", "chat")
            self.assertEqual(dyn_spec.max_output_tokens, 32768)

            eff_zero = engine.resolve_effective_model_spec("u1", engine.build_dynamic_model_spec("gpt-4.1", "chat"), {"max_output_tokens": 0})
            self.assertEqual(eff_zero.max_output_tokens, 32768)

            eff_user = engine.resolve_effective_model_spec("u1", engine.build_dynamic_model_spec("gpt-4.1", "chat"), {"max_output_tokens": 65536})
            self.assertEqual(eff_user.max_output_tokens, 65536)

        payload = {
            "contents": [{"role": "user", "parts": [{"text": "hello"}]}],
            "generationConfig": get_generation_config("MODEL_APOLLO"),
        }
        body_auto, _ = echo_payload_to_openai_body("gpt-4.1", payload, eff_zero)
        self.assertNotIn("max_tokens", body_auto)

    def test_echo_payload_to_openai_body_min_max_output(self) -> None:
        engine = OpenAICompatEngine()
        spec = engine.build_dynamic_model_spec("gpt-4.1", "chat")
        payload = {
            "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
            "generationConfig": {"maxOutputTokens": 8192},
        }
        body, _ = echo_payload_to_openai_body("gpt-4.1", payload, spec, requested_max_output=4096)
        self.assertEqual(body["max_tokens"], 4096)

    def test_truncated_tool_call_on_length_drops_corrupt_call_and_flags_candidate(self) -> None:
        raw_resp = {
            "choices": [{
                "finish_reason": "length",
                "message": {
                    "content": "partial",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "write_file", "arguments": '{"path": "/tmp/a'},
                    }],
                },
            }],
        }
        echo_resp, _ = openai_response_to_echo(raw_resp)
        cand = echo_resp["candidates"][0]
        self.assertEqual(cand["finishReason"], "MAX_TOKENS")
        self.assertTrue(cand["toolCallTruncated"])
        self.assertFalse(any("functionCall" in p for p in cand["content"]["parts"]))

        parser = OpenAIStreamParser()
        delta_payload = orjson.dumps({
            "choices": [{
                "index": 0,
                "delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "write_file", "arguments": '{"path": "/tmp'}}]},
            }],
        }).decode("utf-8")
        self.assertIsNone(parser.feed_line(f"data: {delta_payload}"))
        chunk, _ = parser.feed_line('data: {"choices":[{"index":0,"delta":{},"finish_reason":"length"}]}')
        s_cand = chunk["candidates"][0]
        self.assertEqual(s_cand["finishReason"], "MAX_TOKENS")
        self.assertTrue(s_cand["toolCallTruncated"])
        self.assertEqual(s_cand["content"]["parts"], [])


class TestOpenAIReasoningNoneIsolation(unittest.IsolatedAsyncioTestCase):
    """Vérifie l'isolation de unsupported_efforts=['none'] sans désactiver reasoning_supported."""

    def test_resolve_and_degrade_reasoning_meta(self) -> None:
        self.assertEqual(resolve_openai_reasoning_effort("none", {}), "none")
        self.assertEqual(resolve_openai_reasoning_effort("minimal", {}), "low")
        self.assertEqual(resolve_openai_reasoning_effort("low", {}), "low")
        self.assertEqual(resolve_openai_reasoning_effort("xhigh", {}), "high")

        meta_none, changed_none = degrade_reasoning_meta({}, "none")
        self.assertTrue(changed_none)
        self.assertEqual(meta_none, {"unsupported_efforts": ["none"]})
        self.assertNotIn("reasoning_supported", meta_none)
        self.assertIsNone(resolve_openai_reasoning_effort("none", meta_none))
        self.assertEqual(resolve_openai_reasoning_effort("high", meta_none), "high")

        meta_high, changed_high = degrade_reasoning_meta({}, "high")
        self.assertTrue(changed_high)
        self.assertEqual(meta_high, {"reasoning_supported": False})
        self.assertIsNone(resolve_openai_reasoning_effort("high", meta_high))
        self.assertIsNone(resolve_openai_reasoning_effort("none", meta_high))

    async def test_call_http_400_on_none_keeps_high_enabled(self) -> None:
        _patch_ephemeral_vault_key(self)
        engine = OpenAICompatEngine()
        err_none = httpx.Response(400, content=orjson.dumps({"error": {"message": "reasoning_effort 'none' is not supported"}}))
        ok_1 = httpx.Response(200, content=orjson.dumps({"choices": [{"finish_reason": "stop", "message": {"content": "ok-none"}}]}))
        ok_2 = httpx.Response(200, content=orjson.dumps({"choices": [{"finish_reason": "stop", "message": {"content": "ok-high"}}]}))
        fake = _FakeHttpClient([err_none, ok_1, ok_2])

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch("engines.openai_compat.driver.resolve_openai_credentials", return_value=("http://192.168.1.50:8000/v1", "")),
                mock.patch("engines.openai_compat.driver._get_global_client", new=mock.AsyncMock(return_value=fake)),
            ):
                res_none = await engine.call(
                    "gpt-4.1", {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_re", requested_thinking="none", users_root=tmp,
                )
                res_high = await engine.call(
                    "gpt-4.1", {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                    "u_re", requested_thinking="high", users_root=tmp,
                )
            self.assertEqual(res_none["candidates"][0]["content"]["parts"][0]["text"], "ok-none")
            self.assertEqual(res_high["candidates"][0]["content"]["parts"][0]["text"], "ok-high")
            self.assertEqual(len(fake.calls), 3)
            self.assertEqual(fake.calls[0]["body"]["reasoning_effort"], "none")
            self.assertNotIn("reasoning_effort", fake.calls[1]["body"])
            self.assertEqual(fake.calls[2]["body"]["reasoning_effort"], "high")
            saved_meta = get_cached_model_meta(EngineDbStore(ENGINE_SPEC, users_root=tmp), "u_re", "gpt-4.1", allow_stale=True)
            self.assertIsNotNone(saved_meta)
            assert saved_meta is not None
            self.assertIn("none", saved_meta.get("unsupported_efforts", []))
            self.assertNotIn("reasoning_supported", saved_meta)
