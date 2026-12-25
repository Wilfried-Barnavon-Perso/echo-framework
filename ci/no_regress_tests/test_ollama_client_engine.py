# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests anti-régression moteur ollama-client
author: Wilfried BARNAVON
version: 6.61.3.2
description: Suite unitaire isolée couvrant auth, SSRF, cascade modèles, codec, streaming, /api/show, concurrence et AEC_REMINDERS.
"""

from __future__ import annotations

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

from echo_http import FatalAPIError  # noqa: E402
from engines import EchoEngineRouter, EngineRoleUnavailableError  # noqa: E402
from engines.engine_db import EngineDbStore  # noqa: E402
from engines.ollama_client import ENGINE_SPEC, OllamaClientEngine  # noqa: E402
from engines.ollama_client.auth import (  # noqa: E402
    parse_show_metadata,
    save_model_meta,
    validate_ollama_base_url,
)
from engines.ollama_client.codec import (  # noqa: E402
    echo_payload_to_ollama_body,
    ollama_response_to_echo,
    parse_ollama_ndjson_line,
    resolve_ollama_think_value,
)
from engines.ollama_client.constants import DEFAULT_NUM_CTX, MAX_INFLIGHT_CAP  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


from engines.ollama_client.media import (  # noqa: E402
    ollama_generate_image,
    ollama_list_tts_voices,
    ollama_synthesize_tts,
    ollama_transcribe_stt,
)


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeStreamResponse:
    def __init__(self, status_code: int, lines: list[str], err_text: str = "") -> None:
        self.status_code = status_code
        self._lines = lines
        self._err_text = err_text

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def aread(self) -> bytes:
        return self._err_text.encode("utf-8")

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeHttpClient:
    def __init__(self, responses: list[httpx.Response], stream_responses: list[_FakeStreamResponse] | None = None) -> None:
        self._responses = list(responses)
        self._stream_responses = list(stream_responses or [])
        self.calls: list[dict] = []
        self.closed = False

    async def get(self, url: str, headers=None, follow_redirects=False, timeout=None) -> httpx.Response:
        self.calls.append({"method": "GET", "url": url, "headers": dict(headers or {}), "follow_redirects": follow_redirects})
        return self._responses.pop(0)

    async def post(self, url: str, content=None, headers=None, follow_redirects=False, timeout=None) -> httpx.Response:
        body = orjson.loads(content) if content else None
        self.calls.append(
            {"method": "POST", "url": url, "headers": dict(headers or {}), "body": body, "follow_redirects": follow_redirects}
        )
        return self._responses.pop(0)

    def stream(self, method: str, url: str, content=None, headers=None, follow_redirects=False, timeout=None):
        body = orjson.loads(content) if content else None
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}), "body": body, "follow_redirects": follow_redirects}
        )
        return self._stream_responses.pop(0)

    async def aclose(self) -> None:
        self.closed = True


from _test_stubs import patch_ephemeral_vault_key as _patch_ephemeral_vault_key  # noqa: E402


class TestOllamaAuthAndSSRF(unittest.IsolatedAsyncioTestCase):
    """Validation SSRF et persistance AEAD champ par champ sans appel réseau inutile."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)

    def test_validate_ollama_base_url_ssrf_guard(self) -> None:
        blocked = [
            "http://169.254.169.254",
            "http://127.0.0.1:11434",
            "http://localhost:11434",
            "http://0.0.0.0:11434",
            "http://echo-socket-proxy:2375",
            "http://10.20.70.31:11434",
            "http://10.20.40.10:11434",
            "file:///etc/passwd",
            "http://user:pass@example.com",
            "http://host\r\n:11434",
            "http://example.com?foo=bar",
        ]
        for url in blocked:
            ok, reason, norm = validate_ollama_base_url(url, resolve_dns=False)
            self.assertFalse(ok, f"URL aurait dû être bloquée : {url}")
            self.assertTrue(bool(reason))
            self.assertEqual(norm, "")

        ok_lan, _, norm_lan = validate_ollama_base_url("http://192.168.1.50:11434/", resolve_dns=False)
        self.assertTrue(ok_lan)
        self.assertEqual(norm_lan, "http://192.168.1.50:11434")

        ok_domain, _, norm_domain = validate_ollama_base_url("https://ollama.example.com", resolve_dns=False)
        self.assertTrue(ok_domain)
        self.assertEqual(norm_domain, "https://ollama.example.com")

    async def test_save_credentials_field_by_field_and_401(self) -> None:
        engine = OllamaClientEngine(ENGINE_SPEC)
        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_ollama_auth"

            # api_key seule sans base_url existante -> aucun appel réseau
            with mock.patch("engines.ollama_client.driver.probe_ollama_tags", new_callable=mock.AsyncMock) as m_probe:
                status = await engine.save_credentials(uid, {"api_key": "sk-secret-123456"}, users_root=tmp)
                m_probe.assert_not_awaited()
                self.assertFalse(status["configured"])
                self.assertTrue(status["api_key_configured"])
                self.assertNotEqual(status["api_key_masked"], "sk-secret-123456")

            # Effacement api_key puis base_url seule -> GET /api/tags sans Authorization
            await engine.save_credentials(uid, {"api_key": ""}, validate=False, users_root=tmp)
            fake_client_no_key = _FakeHttpClient(
                [httpx.Response(200, content=orjson.dumps({"models": [{"name": "qwen3:8b"}]}))]
            )
            with mock.patch("engines.ollama_client.auth._get_global_client", new=mock.AsyncMock(return_value=fake_client_no_key)):
                status = await engine.save_credentials(uid, {"base_url": "http://192.168.1.50:11434/"}, users_root=tmp)
            self.assertTrue(status["configured"])
            self.assertEqual(status["base_url_masked"], "http://192.168.1.50:11434")
            self.assertNotIn("Authorization", fake_client_no_key.calls[0]["headers"])
            self.assertFalse(fake_client_no_key.calls[0]["follow_redirects"])
            self.assertFalse(fake_client_no_key.closed)

            # base_url + api_key -> Authorization: Bearer ...
            fake_client_key = _FakeHttpClient(
                [httpx.Response(200, content=orjson.dumps({"models": [{"name": "qwen3:8b"}]}))]
            )
            with mock.patch("engines.ollama_client.auth._get_global_client", new=mock.AsyncMock(return_value=fake_client_key)):
                status = await engine.save_credentials(uid, {"api_key": "tok-abcdef987654"}, users_root=tmp)
            self.assertTrue(status["configured"])
            self.assertTrue(status["api_key_configured"])
            self.assertEqual(fake_client_key.calls[0]["headers"].get("Authorization"), "Bearer tok-abcdef987654")
            self.assertIn("••••", status["api_key_masked"])
            self.assertFalse(fake_client_key.closed)

            # Rejet 401 explicite sans clé API
            fake_401 = _FakeHttpClient([httpx.Response(401, text="unauthorized")])
            with mock.patch("engines.ollama_client.auth._get_global_client", new=mock.AsyncMock(return_value=fake_401)):
                ok, reason = await engine.validate_credentials({"base_url": "http://192.168.1.50:11434"})
            self.assertFalse(ok)
            self.assertIn("401", reason)
            self.assertIn("aucune clé API", reason)
            self.assertFalse(fake_401.closed)


class TestOllamaModelCascadeAndCodec(unittest.TestCase):
    """Résolution dynamique model_id et conversions bidirectionnelles ECHO <-> Ollama."""

    def test_build_dynamic_model_spec(self) -> None:
        engine = OllamaClientEngine(ENGINE_SPEC)
        self.assertEqual(engine.build_dynamic_model_spec("qwen3:8b", "chat").id, "qwen3:8b")
        self.assertEqual(engine.build_dynamic_model_spec("qwen3:4b", "distill").id, "qwen3:4b")
        with self.assertRaises(EngineRoleUnavailableError):
            engine.build_dynamic_model_spec("", "chat")
        with self.assertRaises(EngineRoleUnavailableError):
            engine.build_dynamic_model_spec("   ", "distill")

    def test_codec_roundtrip_and_ndjson(self) -> None:
        model_spec = ENGINE_SPEC.models["ollama-chat"]
        payload = {
            "systemInstruction": {"parts": [{"text": "Sys A"}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": "Hello"},
                        {"inlineData": {"mimeType": "image/png", "data": "QUJD"}},
                    ],
                },
                {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "skip"},
                        {"functionCall": {"name": "ping", "args": {"x": 1}}},
                    ],
                },
                {
                    "role": "user",
                    "parts": [
                        {"functionResponse": {"name": "ping", "response": {"ok": True}}},
                    ],
                },
            ],
            "tools": [{"functionDeclarations": [{"name": "ping", "description": "d", "parameters": {"type": "object"}}]}],
        }
        body, sent_think = echo_payload_to_ollama_body(
            "qwen3:8b",
            model_spec,
            payload,
            stream=False,
            is_json=True,
            model_meta={"capabilities": ["thinking"], "thinking_values": None},
        )
        self.assertEqual(body["messages"][0], {"role": "system", "content": "Sys A"})
        self.assertEqual(body["messages"][1]["images"], ["QUJD"])
        self.assertEqual(body["messages"][2]["tool_calls"][0]["function"], {"name": "ping", "arguments": {"x": 1}})
        self.assertEqual(body["messages"][3]["role"], "tool")
        self.assertEqual(body["messages"][3]["tool_name"], "ping")
        self.assertEqual(body["tools"][0]["function"]["name"], "ping")
        self.assertEqual(body["format"], "json")
        self.assertIs(sent_think, True)

        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        body_s, _ = echo_payload_to_ollama_body("qwen3:8b", model_spec, {"contents": []}, response_schema=schema)
        self.assertEqual(body_s["format"], schema)

        echo_res, usage = ollama_response_to_echo(
            {
                "message": {
                    "thinking": "chain",
                    "content": "answer",
                    "tool_calls": [{"function": {"name": "ping", "arguments": '{"x": 2}'}}],
                },
                "done_reason": "stop",
                "prompt_eval_count": 12,
                "eval_count": 7,
            }
        )
        parts = echo_res["candidates"][0]["content"]["parts"]
        self.assertEqual(parts[0], {"thought": True, "text": "chain"})
        self.assertEqual(parts[1], {"text": "answer"})
        self.assertEqual(parts[2]["functionCall"]["id"], "ollama_call_0_ping")
        self.assertEqual(parts[2]["functionCall"]["args"], {"x": 2})
        self.assertEqual(echo_res["candidates"][0]["finishReason"], "STOP")
        self.assertEqual(usage.uncached_input, 12)
        self.assertEqual(usage.output_text, 7)

        echo_len, _ = ollama_response_to_echo({"message": {"content": "cut"}, "done_reason": "length"})
        self.assertEqual(echo_len["candidates"][0]["finishReason"], "MAX_TOKENS")

        self.assertIsNone(parse_ollama_ndjson_line("   "))
        chunk_t, u_t = parse_ollama_ndjson_line('{"message": {"thinking": "h"}, "done": false}')
        self.assertEqual(chunk_t["candidates"][0]["content"]["parts"], [{"thought": True, "text": "h"}])
        self.assertIsNone(u_t)
        chunk_d, u_d = parse_ollama_ndjson_line(
            '{"message": {"content": "fin"}, "done": true, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 3}'
        )
        self.assertEqual(chunk_d["candidates"][0]["finishReason"], "STOP")
        self.assertEqual(u_d.total_tokens, 8)
        with self.assertRaises(RuntimeError):
            parse_ollama_ndjson_line('{"error": "boom"}')


class TestOllamaRuntimeAndContext(unittest.IsolatedAsyncioTestCase):
    """Dégradation think sur 400, is_committed, /api/show, num_ctx et concurrence."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)

    def test_concurrency_override_and_show_meta(self) -> None:
        self.assertEqual(OllamaClientEngine._resolve_concurrency_override({}).mode, "serial_pipe")
        self.assertEqual(OllamaClientEngine._resolve_concurrency_override({"max_inflight": 0}).mode, "serial_pipe")
        self.assertEqual(OllamaClientEngine._resolve_concurrency_override({"max_inflight": 1}).mode, "serial_pipe")
        p3 = OllamaClientEngine._resolve_concurrency_override({"max_inflight": 3})
        self.assertEqual((p3.mode, p3.max_inflight), ("parallel", 3))
        p99 = OllamaClientEngine._resolve_concurrency_override({"max_inflight": 99})
        self.assertEqual((p99.mode, p99.max_inflight), ("parallel", MAX_INFLIGHT_CAP))

        meta = parse_show_metadata(
            {
                "model_info": {"qwen3.context_length": 131072, "other.context_length": 4096},
                "capabilities": ["Completion", "Thinking"],
                "thinking": {"values": ["low", "medium", "high"]},
            }
        )
        self.assertEqual(meta["context_length"], 131072)
        self.assertEqual(meta["capabilities"], ["completion", "thinking"])
        self.assertEqual(meta["thinking_values"], ["low", "medium", "high"])

    async def test_think_400_double_degradation_and_fatal_400(self) -> None:
        engine = OllamaClientEngine(ENGINE_SPEC)
        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_think_deg"
            await engine.save_credentials(uid, {"base_url": "http://192.168.1.50:11434"}, validate=False, users_root=tmp)
            db = EngineDbStore(ENGINE_SPEC, users_root=tmp)
            save_model_meta(
                db,
                uid,
                "gpt-oss:20b",
                {"context_length": 65536, "capabilities": ["thinking"], "thinking_values": ["low", "medium", "high"]},
            )
            opts = {"model_zephyr": "gpt-oss:20b"}

            # 1re dégradation : string -> bool
            client_1 = _FakeHttpClient(
                [
                    httpx.Response(400, text='invalid "think" value'),
                    httpx.Response(200, content=orjson.dumps({"message": {"content": "ok"}, "done": True})),
                ]
            )
            with mock.patch("engines.ollama_client.driver._get_global_client", new=mock.AsyncMock(return_value=client_1)):
                res = await engine.call("gpt-oss:20b", {"contents": []}, uid, options=opts, users_root=tmp)
            self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok")
            self.assertIsInstance(client_1.calls[0]["body"]["think"], str)
            self.assertIsInstance(client_1.calls[1]["body"]["think"], bool)
            self.assertNotIn("options", client_1.calls[0]["body"])  # num_ctx omis si context_window=0

            # 2e dégradation : bool -> omission
            client_2 = _FakeHttpClient(
                [
                    httpx.Response(400, text='model does not support think'),
                    httpx.Response(200, content=orjson.dumps({"message": {"content": "ok2"}, "done": True})),
                ]
            )
            with mock.patch("engines.ollama_client.driver._get_global_client", new=mock.AsyncMock(return_value=client_2)):
                res2 = await engine.call("gpt-oss:20b", {"contents": []}, uid, options=opts, users_root=tmp)
            self.assertEqual(res2["candidates"][0]["content"]["parts"][0]["text"], "ok2")
            self.assertIsInstance(client_2.calls[0]["body"]["think"], bool)
            self.assertNotIn("think", client_2.calls[1]["body"])

            # HTTP 400 non-think -> FatalAPIError immédiat
            client_fatal = _FakeHttpClient([httpx.Response(400, text="bad json schema")])
            with mock.patch("engines.ollama_client.driver._get_global_client", new=mock.AsyncMock(return_value=client_fatal)):
                with self.assertRaises(FatalAPIError):
                    await engine.call("gpt-oss:20b", {"contents": []}, uid, options=opts, users_root=tmp)
            self.assertEqual(len(client_fatal.calls), 1)

    async def test_stream_committed_no_retry_and_context_window_num_ctx(self) -> None:
        engine = OllamaClientEngine(ENGINE_SPEC)
        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_stream_ctx"
            await engine.save_credentials(uid, {"base_url": "http://192.168.1.50:11434"}, validate=False, users_root=tmp)
            db = EngineDbStore(ENGINE_SPEC, users_root=tmp)

            # Priorité context_window > engine_kv > DEFAULT_NUM_CTX (sans bridage sur fallback heuristique)
            dyn_spec = engine.build_dynamic_model_spec("qwen3:8b", "chat")
            self.assertEqual(
                engine.resolve_effective_model_spec(uid, dyn_spec, {}, users_root=tmp).max_input_tokens,
                DEFAULT_NUM_CTX,
            )
            self.assertEqual(
                engine.resolve_effective_model_spec(uid, dyn_spec, {"context_window": 65536}, users_root=tmp).max_input_tokens,
                65536,
            )
            save_model_meta(db, uid, "qwen3:8b", {"context_length": 65536, "capabilities": [], "thinking_values": None})
            self.assertEqual(
                engine.resolve_effective_model_spec(uid, dyn_spec, {}, users_root=tmp).max_input_tokens,
                65536,
            )
            opts_cap = {"context_window": 16384}
            self.assertEqual(
                engine.resolve_effective_model_spec(uid, dyn_spec, opts_cap, users_root=tmp).max_input_tokens,
                16384,
            )

            # stream() avec timeout après premier chunk émis -> ne retente pas
            class _TimeoutAfterChunkStream(_FakeStreamResponse):
                async def aiter_lines(self):
                    yield '{"message": {"content": "part1"}, "done": false}'
                    raise httpx.ReadTimeout("cut")

            stream_client = _FakeHttpClient(
                responses=[],
                stream_responses=[
                    _TimeoutAfterChunkStream(200, []),
                    _FakeStreamResponse(200, ['{"message": {"content": "retry"}, "done": true}']),
                ],
            )
            chunks = []
            with mock.patch("engines.ollama_client.driver._get_global_client", new=mock.AsyncMock(return_value=stream_client)):
                with self.assertRaises(RuntimeError):
                    async for ch in engine.stream("qwen3:8b", {"contents": []}, uid, options=opts_cap, users_root=tmp):
                        chunks.append(ch)
            self.assertEqual(len(chunks), 1)
            self.assertEqual(len(stream_client.calls), 1)
            self.assertEqual(stream_client.calls[0]["body"]["options"]["num_ctx"], 16384)

    async def test_discover_models_role_detailed_vs_summary(self) -> None:
        engine = OllamaClientEngine(ENGINE_SPEC)
        tags = ["qwen3:8b", "llama3:8b"]
        with (
            mock.patch("engines.ollama_client.driver.resolve_ollama_credentials", return_value=("http://192.168.1.50:11434", "")),
            mock.patch("engines.ollama_client.driver.probe_ollama_tags", new=mock.AsyncMock(return_value=(True, "", tags))),
        ):
            detailed = await engine.discover_models("u1", role="chat")
            summary = await engine.discover_models("u1", role=None)

        self.assertEqual([m["id"] for m in detailed], tags)
        for item in detailed:
            self.assertIn("chat", item["roles"])
            self.assertIsInstance(item["thinking"]["supported_levels"], list)
            self.assertTrue(item["thinking"]["supported_levels"])
            self.assertIn("max_input_tokens", item)
            self.assertIn("modalities", item)

        expected_roles = sorted(ENGINE_SPEC.roles)
        self.assertEqual(
            summary,
            [{"id": tag, "label": tag, "roles": expected_roles} for tag in tags],
        )


class TestAecRemindersDynamicScaling(unittest.IsolatedAsyncioTestCase):
    """Mise à l'échelle dynamique des seuils AEC_REMINDERS selon get_context_limits()."""

    async def test_efficiency_reminder_scales_with_effective_context(self) -> None:
        if str(PIPES_DIR) not in sys.path:
            sys.path.insert(0, str(PIPES_DIR))
        import echo_orchestrator

        class _FakeValves:
            DEBUG_MODE = False

        class _FakeUDM:
            def __init__(self) -> None:
                self.settings: dict[str, str] = {}
                self.state_manager = mock.MagicMock(user_id="u_aec")

            def get_last_context_stats(self) -> dict:
                return {"promptTokenCount": 3000}

            def get_session_setting(self, key: str):
                return self.settings.get(key)

            def save_session_setting(self, key: str, value: str) -> None:
                self.settings[key] = value

        async def _run_with_limit(limit: int) -> list[str]:
            recorded: list[str] = []
            orch = echo_orchestrator.Orchestrator(_FakeValves(), mock.MagicMock(), ".", "u_aec", "c_aec", "MODEL_ZEPHYR")
            orch.user_data_manager = _FakeUDM()
            body = {"messages": [{"role": "user", "content": "bonjour"}]}

            def _rec(**kw):
                recorded.append(kw["event_name"])
                return f"ev_{kw['event_name']}"

            with (
                mock.patch.object(EchoEngineRouter, "get_context_limits", return_value=(limit, None)),
                mock.patch.object(
                    echo_orchestrator.EchoCompactionEngine, "load_active_branch_messages", new=mock.AsyncMock(return_value=None)
                ),
                mock.patch("echo_aec.EchoAEC.purge_orphaned_events"),
                mock.patch("echo_aec.EchoAEC.record_event", side_effect=_rec),
                mock.patch("echo_aec.EchoAEC.render_system_events", return_value=""),
            ):
                try:
                    await orch.prepare_context(body, "c_aec", "MODEL_ZEPHYR", lang="fr")
                except Exception:
                    # Seule l'évaluation AEC_REMINDERS avant la suture complète est testée ici.
                    pass
            return recorded

        small_ctx_events = await _run_with_limit(32_768)
        large_ctx_events = await _run_with_limit(1_048_576)
        self.assertIn("efficiency", small_ctx_events)
        self.assertNotIn("efficiency", large_ctx_events)


class TestOllamaRuntimeSsrfAndEngineId(unittest.IsolatedAsyncioTestCase):
    """Tests Phase 2 : revalidation SSRF runtime async et paramétrage engine_id."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)

    async def test_async_validate_ollama_base_url(self) -> None:
        from engines.ollama_client.auth import async_validate_ollama_base_url

        ok_bad, reason, _ = await async_validate_ollama_base_url("http://127.0.0.1:11434", resolve_dns=False)
        self.assertFalse(ok_bad)
        self.assertTrue(reason)
        ok_good, _, norm = await async_validate_ollama_base_url("http://192.168.1.50:11434/", resolve_dns=False)
        self.assertTrue(ok_good)
        self.assertEqual(norm, "http://192.168.1.50:11434")

    def test_resolve_ollama_credentials_custom_engine_id(self) -> None:
        from engines.ollama_client.auth import resolve_ollama_credentials

        fake_sm = mock.MagicMock()
        fake_sm.get_engine_credentials.return_value = {
            "enabled": True,
            "credentials": {"base_url": "http://192.168.1.77:11434/", "api_key": "k-custom"},
        }
        with mock.patch("echo_state_manager.EchoStateManager", return_value=fake_sm):
            url, key = resolve_ollama_credentials("u1", engine_id="custom-id")
        fake_sm.get_engine_credentials.assert_called_once_with("custom-id")
        self.assertEqual((url, key), ("http://192.168.1.77:11434", "k-custom"))

    async def test_runtime_ssrf_blocks_db_url_in_call_stream_and_discover(self) -> None:
        engine = OllamaClientEngine(ENGINE_SPEC)
        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_ssrf_db"
            await engine.save_credentials(uid, {"base_url": "http://169.254.169.254"}, validate=False, users_root=tmp)
            self.assertEqual(await engine.discover_models(uid, users_root=tmp), [])
            with self.assertRaises(ValueError):
                await engine.call("qwen3:8b", {"contents": []}, uid, users_root=tmp)
            with self.assertRaises(ValueError):
                async for _ in engine.stream("qwen3:8b", {"contents": []}, uid, users_root=tmp):
                    pass


class _FakeMediaStreamResponse:
    def __init__(self, status_code: int, chunks: list[bytes], err_text: str = "") -> None:
        self.status_code = status_code
        self._chunks = chunks
        self._err_text = err_text

    async def __aenter__(self) -> _FakeMediaStreamResponse:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def aread(self) -> bytes:
        return self._err_text.encode("utf-8")

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeAsyncClient:
    def __init__(self, post_resp: httpx.Response | None = None, stream_resp: _FakeMediaStreamResponse | None = None) -> None:
        self._post_resp = post_resp
        self._stream_resp = stream_resp
        self.calls: list[dict] = []

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def post(
        self, url: str, json=None, files=None, data=None, headers=None, follow_redirects=None, timeout=None
    ) -> httpx.Response:
        self.calls.append(
            {
                "method": "POST",
                "url": url,
                "json": json,
                "files": files,
                "data": data,
                "headers": dict(headers or {}),
                "follow_redirects": follow_redirects,
                "timeout": timeout,
            }
        )
        assert self._post_resp is not None
        return self._post_resp

    def stream(self, method: str, url: str, json=None, headers=None, follow_redirects=None, timeout=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "json": json,
                "headers": dict(headers or {}),
                "follow_redirects": follow_redirects,
                "timeout": timeout,
            }
        )
        assert self._stream_resp is not None
        return self._stream_resp


class TestOllamaOptionalRoleRouting(unittest.TestCase):
    """Vérifie le routage Panthéon v2 des rôles optionnels et build_dynamic_model_spec."""

    def _admin_cfg(self) -> dict:
        return {
            "version": 2,
            "enabled_engines": ["ollama-client", "gemini-codeassist", "microsoft-edgetts"],
            "engine_options": {},
            "pantheon": {
                "MODEL_ZEPHYR": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-3.5-flash-lite", "params": {}},
                "MODEL_APOLLO": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-helium-high", "params": {}},
                "MODEL_PROMETHEUS": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-4-neon-medium", "params": {}},
                "MODEL_ATHENA": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-4-carbon-high", "params": {}},
                "MODEL_DIONYSOS": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-3.5-flash-lite", "params": {}},
                "MODEL_HERMES": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-3.5-flash-lite", "params": {}},
                "MODEL_PEITHO": {"mode": "per_user", "engine_id": "microsoft-edgetts", "model_id": "edge-tts", "params": {}},
                "MODEL_HEPHAESTUS": {"mode": "per_user", "engine_id": "gemini-codeassist", "model_id": "gemini-nano-banana-3", "params": {}},
            },
        }

    def test_unconfigured_ollama_chat_engine_delegates_optional_roles(self) -> None:
        router = EchoEngineRouter()
        bindings = {
            "CHAT_ENGINE": {"engine_id": "ollama-client", "options": {"model_zephyr": "qwen3:8b"}},
            "ENGINE_OPTIONS:ollama-client": {"engine_id": "ollama-client", "options": {"model_zephyr": "qwen3:8b"}},
        }
        eng_tts, _, _ = router.resolve_binding("u1", "MODEL_PEITHO", bindings_override=bindings, admin_config_override=self._admin_cfg())
        eng_stt, _, _ = router.resolve_binding("u1", "MODEL_HERMES", bindings_override=bindings, admin_config_override=self._admin_cfg())
        eng_img, _, _ = router.resolve_binding("u1", "MODEL_HEPHAESTUS", bindings_override=bindings, admin_config_override=self._admin_cfg())
        self.assertEqual(eng_tts.spec.engine_id, "microsoft-edgetts")
        self.assertEqual(eng_stt.spec.engine_id, "gemini-codeassist")
        self.assertEqual(eng_img.spec.engine_id, "gemini-codeassist")

    def test_configured_ollama_optional_roles_resolve_ollama_specs(self) -> None:
        router = EchoEngineRouter()
        bindings = {
            "MODEL_ZEPHYR": {"engine_id": "ollama-client", "tech_model_id": "qwen3:8b", "options": {}},
            "MODEL_HERMES": {"engine_id": "ollama-client", "tech_model_id": "gemma3n:e4b", "options": {}},
            "MODEL_PEITHO": {"engine_id": "ollama-client", "tech_model_id": "phonon", "options": {}},
            "MODEL_HEPHAESTUS": {"engine_id": "ollama-client", "tech_model_id": "x/flux2-klein", "options": {}},
        }
        eng_stt, spec_stt, _ = router.resolve_binding("u1", "MODEL_HERMES", bindings_override=bindings, admin_config_override=self._admin_cfg())
        eng_tts, spec_tts, _ = router.resolve_binding("u1", "MODEL_PEITHO", bindings_override=bindings, admin_config_override=self._admin_cfg())
        eng_img, spec_img, _ = router.resolve_binding("u1", "MODEL_HEPHAESTUS", bindings_override=bindings, admin_config_override=self._admin_cfg())
        self.assertEqual((eng_stt.spec.engine_id, spec_stt.id), ("ollama-client", "gemma3n:e4b"))
        self.assertEqual((eng_tts.spec.engine_id, spec_tts.id), ("ollama-client", "phonon"))
        self.assertEqual(spec_tts.role_params.get("media_type"), "audio/wav")
        self.assertEqual((eng_img.spec.engine_id, spec_img.id), ("ollama-client", "x/flux2-klein"))

    def test_gemini_chat_engine_never_picks_unconfigured_ollama_as_complement(self) -> None:
        router = EchoEngineRouter()
        admin_cfg = {"enabled_engines": ["ollama-client", "gemini-codeassist"], "default_chat_engine": "gemini-codeassist"}
        bindings = {"CHAT_ENGINE": {"engine_id": "gemini-codeassist", "options": {}}}
        for key in ("MODEL_HERMES", "MODEL_HEPHAESTUS"):
            eng, _, _ = router.resolve_binding("u1", key, bindings_override=bindings, admin_config_override=admin_cfg)
            self.assertNotEqual(eng.spec.engine_id, "ollama-client")
        with self.assertRaises(EngineRoleUnavailableError):
            router.resolve_binding("u1", "MODEL_PEITHO", bindings_override=bindings, admin_config_override=admin_cfg)

    def test_build_dynamic_model_spec_optional_roles_strict_no_fallback(self) -> None:
        eng = OllamaClientEngine()
        for role in ("stt", "tts", "image_gen"):
            with self.assertRaises(EngineRoleUnavailableError):
                eng.build_dynamic_model_spec("", role)
        self.assertEqual(eng.build_dynamic_model_spec("gemma3n:e4b", "stt").id, "gemma3n:e4b")
        self.assertEqual(eng.build_dynamic_model_spec("phonon", "tts").id, "phonon")
        self.assertEqual(eng.build_dynamic_model_spec("x/flux2-klein", "image_gen").id, "x/flux2-klein")


class TestOllamaMediaHelpers(unittest.IsolatedAsyncioTestCase):
    """Teste les 4 helpers média Ollama avec mocks httpx et validation SSRF mockée."""

    async def test_ollama_generate_image_canonical_response(self) -> None:
        fake = _FakeAsyncClient(post_resp=httpx.Response(200, json={"image": "QUJDRA=="}))
        payload = {
            "contents": [{"role": "user", "parts": [{"text": "Un chat bleu"}, {"inlineData": {"data": "UkVG"}}]}],
            "generationConfig": {"imageConfig": {"aspectRatio": "16:9", "imageSize": "1K"}},
        }
        with (
            mock.patch("engines.ollama_client.media.async_validate_ollama_base_url", new=mock.AsyncMock(return_value=(True, "", "http://192.168.1.50:11434"))),
            mock.patch("engines.ollama_client.media._get_global_client", new=mock.AsyncMock(return_value=fake)),
        ):
            res = await ollama_generate_image("http://192.168.1.50:11434", "tok", "x/flux2-klein", payload)
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["inlineData"], {"mimeType": "image/png", "data": "QUJDRA=="})
        sent = fake.calls[0]
        self.assertEqual(sent["url"], "http://192.168.1.50:11434/api/generate")
        self.assertEqual(sent["json"]["images"], ["UkVG"])
        self.assertEqual((sent["json"]["width"], sent["json"]["height"]), (1024, 576))
        self.assertEqual(sent["headers"]["Authorization"], "Bearer tok")
        self.assertIs(fake.calls[0]["follow_redirects"], False)
        self.assertIsNotNone(fake.calls[0]["timeout"])

    async def test_ollama_transcribe_stt(self) -> None:
        fake = _FakeAsyncClient(post_resp=httpx.Response(200, json={"text": "Bonjour ECHO"}))
        with (
            mock.patch("engines.ollama_client.media.async_validate_ollama_base_url", new=mock.AsyncMock(return_value=(True, "", "http://192.168.1.50:11434"))),
            mock.patch("engines.ollama_client.media._get_global_client", new=mock.AsyncMock(return_value=fake)),
        ):
            text = await ollama_transcribe_stt("http://192.168.1.50:11434", "", "gemma3n:e4b", b"0" * 200, "audio/webm", "Transcris")
        self.assertEqual(text, "Bonjour ECHO")
        self.assertEqual(fake.calls[0]["url"], "http://192.168.1.50:11434/v1/audio/transcriptions")
        self.assertEqual(fake.calls[0]["files"]["file"][0], "audio.webm")
        self.assertIs(fake.calls[0]["follow_redirects"], False)
        self.assertIsNotNone(fake.calls[0]["timeout"])

    async def test_ollama_synthesize_tts_streams_wav_and_filters_neural_voice(self) -> None:
        fake = _FakeAsyncClient(stream_resp=_FakeMediaStreamResponse(200, [b"RIFF", b"", b"WAVE"]))
        with (
            mock.patch("engines.ollama_client.media.async_validate_ollama_base_url", new=mock.AsyncMock(return_value=(True, "", "http://192.168.1.50:11434"))),
            mock.patch("engines.ollama_client.media._get_global_client", new=mock.AsyncMock(return_value=fake)),
        ):
            out = b"".join([c async for c in ollama_synthesize_tts("http://192.168.1.50:11434", "", "phonon", "Salut", voice="fr-FR-VivienneMultilingualNeural", speed=1.2)])
        self.assertEqual(out, b"RIFFWAVE")
        body = fake.calls[0]["json"]
        self.assertEqual(body["response_format"], "wav")
        self.assertNotIn("voice", body)
        self.assertIs(fake.calls[0]["follow_redirects"], False)
        self.assertIsNotNone(fake.calls[0]["timeout"])

    async def test_ollama_list_tts_voices(self) -> None:
        fake = _FakeAsyncClient(post_resp=httpx.Response(200, json={"voices": ["nova", "nova"], "model_info": {"tts.speakers": ["aria", {"id": "echo"}]}}))
        with (
            mock.patch("engines.ollama_client.media.async_validate_ollama_base_url", new=mock.AsyncMock(return_value=(True, "", "http://192.168.1.50:11434"))),
            mock.patch("engines.ollama_client.media._get_global_client", new=mock.AsyncMock(return_value=fake)),
        ):
            voices = await ollama_list_tts_voices("http://192.168.1.50:11434", "", "phonon")
        self.assertEqual(voices, [{"id": "nova", "name": "nova"}, {"id": "aria", "name": "aria"}, {"id": "echo", "name": "echo"}])
        self.assertIs(fake.calls[0]["follow_redirects"], False)
        self.assertIsNotNone(fake.calls[0]["timeout"])
        from engines.ollama_client.constants import ENGINE_SPEC as OLLAMA_SPEC
        self.assertIsNotNone(OLLAMA_SPEC.models["ollama-tts"].tts)
        self.assertEqual(OLLAMA_SPEC.models["ollama-tts"].tts.output_mime, "audio/wav")
        self.assertEqual(OLLAMA_SPEC.models["ollama-tts"].tts.voice_mode, "freeform")


class TestOllamaMaxOutputTokens(unittest.TestCase):
    """Tests Lot 1 : max_output_tokens Ollama (num_predict opt-in et plafond cached_ctx)."""

    def test_ui_zero_does_not_emit_num_predict(self) -> None:
        from echo_constants import get_generation_config

        engine = OllamaClientEngine()
        spec = engine.build_dynamic_model_spec("qwen3:8b", "chat")
        payload = {
            "contents": [{"role": "user", "parts": [{"text": "hello"}]}],
            "generationConfig": get_generation_config("MODEL_APOLLO"),
        }
        body, _ = echo_payload_to_ollama_body("qwen3:8b", spec, payload)
        self.assertNotIn("num_predict", body.get("options", {}))

    def test_echo_payload_to_ollama_body_requested_max_output_min(self) -> None:
        engine = OllamaClientEngine()
        spec = engine.build_dynamic_model_spec("qwen3:8b", "chat")
        body_req, _ = echo_payload_to_ollama_body(
            "qwen3:8b", spec, {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
            requested_max_output=4096,
        )
        self.assertEqual(body_req["options"]["num_predict"], 4096)

        body_min, _ = echo_payload_to_ollama_body(
            "qwen3:8b", spec,
            {"contents": [{"role": "user", "parts": [{"text": "hi"}]}], "generationConfig": {"maxOutputTokens": 8192}},
            requested_max_output=4096,
        )
        self.assertEqual(body_min["options"]["num_predict"], 4096)

    def test_resolve_effective_model_spec_caps_by_cached_ctx(self) -> None:
        _patch_ephemeral_vault_key(self)
        engine = OllamaClientEngine()
        base_spec = engine.build_dynamic_model_spec("qwen3:8b", "chat")
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineDbStore(ENGINE_SPEC, users_root=tmp)
            save_model_meta(store, "u1", "qwen3:8b", {"context_length": 16384})

            eff_4096 = engine.resolve_effective_model_spec("u1", base_spec, {"max_output_tokens": 4096}, users_root=tmp)
            self.assertEqual(eff_4096.max_output_tokens, 4096)

            eff_cap = engine.resolve_effective_model_spec("u1", base_spec, {"max_output_tokens": 99999}, users_root=tmp)
            self.assertEqual(eff_cap.max_output_tokens, 16384)

    def test_resolve_ollama_think_value_none_and_active_levels(self) -> None:
        self.assertEqual(resolve_ollama_think_value("none", {"thinking_values": [False, True]}), (True, False))
        self.assertEqual(resolve_ollama_think_value("minimal", {"thinking_values": [False, True]}), (True, True))
        self.assertEqual(resolve_ollama_think_value("low", {"thinking_values": [False, True]}), (True, True))

        self.assertEqual(resolve_ollama_think_value("none", {"thinking_values": [True]}), (False, None))

        str_with_none = {"thinking_values": ["none", "low", "medium", "high"]}
        self.assertEqual(resolve_ollama_think_value("none", str_with_none), (True, "none"))
        self.assertEqual(resolve_ollama_think_value("minimal", str_with_none), (True, "low"))
        self.assertEqual(resolve_ollama_think_value("low", str_with_none), (True, "low"))

        str_no_none = {"thinking_values": ["low", "medium", "high"]}
        self.assertEqual(resolve_ollama_think_value("none", str_no_none), (False, None))
        self.assertEqual(resolve_ollama_think_value("minimal", str_no_none), (True, "low"))

        self.assertEqual(resolve_ollama_think_value("minimal", {"thinking_values": ["none", "high"]}), (True, "high"))

        self.assertEqual(resolve_ollama_think_value("none", {"capabilities": ["thinking"]}), (True, False))
        self.assertEqual(resolve_ollama_think_value("minimal", {"capabilities": ["thinking"]}), (True, True))


if __name__ == "__main__":
    unittest.main()
