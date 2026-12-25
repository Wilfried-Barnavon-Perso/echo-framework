# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Multi-Engine Schema & Channel Guards Tests
author: Wilfried BARNAVON
version: 6.65.3.3
description: Tests anti-régression Lots 1 & 2 (format_response_schema, dispatch_distillation, repli forced, redact_snapshot_for_viewer, budget canal, sentinelles KISS, digest 4096 tokens, turn_status).
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from pydantic import BaseModel

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
PIPES_DIR = REPO_ROOT / "10-owui-pipes"
for _p in (str(LIBS_DIR), str(PIPES_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_isolation import ModuleIsolationGuard  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()

_PRIVATE_OWNER_GAUGE_KEYS = (
    "user_email",
    "google_email",
    "project_id",
    "tenant_id",
    "user_tier",
    "quota_payload",
    "quota_type",
    "plan_name",
    "credits_val",
    "quota_fraction",
    "quota_reset",
    "quota_model",
)


class _NestedItem(BaseModel):
    label: str
    enabled: bool = True


class _SamplePayload(BaseModel):
    title: str
    item: _NestedItem
    note: Optional[str] = None


def _contains_key_recursive(node: Any, forbidden: set[str]) -> bool:
    if isinstance(node, dict):
        if any(k in forbidden for k in node):
            return True
        return any(_contains_key_recursive(v, forbidden) for v in node.values())
    if isinstance(node, list):
        return any(_contains_key_recursive(item, forbidden) for item in node)
    return False


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class TestMultiEngineSchemaAndChannelGuards(unittest.TestCase):
    """Couvre le formatage polymorphique des schémas, le repli forced, la confidentialité UI et le budget canal."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.users_root = str(Path(self._tmp.name) / "users")
        Path(self.users_root).mkdir(parents=True, exist_ok=True)
        import engines
        import engines.engine_db as edb

        engines._ENGINE_INSTANCES.clear()
        engines._ADMIN_CFG_CACHE.clear()
        edb._VERIFIED_ENGINE_DBS.clear()

    def tearDown(self) -> None:
        import engines
        import engines.engine_db as edb

        engines._ENGINE_INSTANCES.clear()
        engines._ADMIN_CFG_CACHE.clear()
        edb._VERIFIED_ENGINE_DBS.clear()
        self._tmp.cleanup()

    def test_unwrap_and_format_response_schema_all_llm_engines(self) -> None:
        from engines import get_engine
        from engines.base import unwrap_response_schema
        from engines.ollama_client.codec import echo_payload_to_ollama_body
        from engines.openai_compat.codec import echo_payload_to_openai_body
        from engines.specs import ModelSpec, ROLE_CHAT

        forbidden = {"$defs", "$ref", "definitions"}
        unwrapped = unwrap_response_schema(_SamplePayload)
        self.assertIsInstance(unwrapped, dict)
        self.assertFalse(_contains_key_recursive(unwrapped, forbidden))
        self.assertEqual(unwrapped["type"], "object")
        self.assertEqual(unwrapped["properties"]["item"]["type"], "object")
        self.assertEqual(unwrapped["properties"]["item"]["properties"]["label"]["type"], "string")
        self.assertEqual(unwrapped["properties"]["item"]["properties"]["enabled"]["type"], "boolean")

        # Gemini (Code Assist & AI Studio) : types OpenAPI 3.0 en majuscules, zéro $defs/$ref
        for eid in ("gemini-codeassist", "gemini-aistudio"):
            gem_schema = get_engine(eid).format_response_schema(_SamplePayload)
            self.assertIsInstance(gem_schema, dict, eid)
            self.assertFalse(_contains_key_recursive(gem_schema, forbidden), eid)
            self.assertEqual(gem_schema["type"], "OBJECT", eid)
            self.assertEqual(gem_schema["properties"]["item"]["type"], "OBJECT", eid)
            self.assertEqual(gem_schema["properties"]["item"]["properties"]["label"]["type"], "STRING", eid)
            self.assertEqual(gem_schema["properties"]["item"]["properties"]["enabled"]["type"], "BOOLEAN", eid)

        # Ollama : types minuscules, zéro $defs/$ref, body["format"] dict
        ollama_schema = get_engine("ollama-client").format_response_schema(_SamplePayload)
        self.assertIsInstance(ollama_schema, dict)
        self.assertFalse(_contains_key_recursive(ollama_schema, forbidden))
        self.assertEqual(ollama_schema["type"], "object")
        self.assertEqual(ollama_schema["properties"]["item"]["type"], "object")
        self.assertEqual(ollama_schema["properties"]["item"]["properties"]["label"]["type"], "string")
        ollama_spec = ModelSpec(id="llama3.2", label="llama3.2", roles=frozenset({ROLE_CHAT}))
        echo_payload = {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]}
        ollama_body, _ = echo_payload_to_ollama_body(
            "llama3.2", ollama_spec, echo_payload, response_schema=_SamplePayload
        )
        self.assertIsInstance(ollama_body.get("format"), dict)
        self.assertFalse(_contains_key_recursive(ollama_body["format"], forbidden))
        self.assertEqual(ollama_body["format"]["type"], "object")

        # OpenAI compatible : types minuscules, additionalProperties: False sur racine et sous-objet, sans strict: True
        oai_schema = get_engine("openai-compat").format_response_schema(_SamplePayload)
        self.assertIsInstance(oai_schema, dict)
        self.assertFalse(_contains_key_recursive(oai_schema, forbidden))
        self.assertEqual(oai_schema["type"], "object")
        self.assertIs(oai_schema.get("additionalProperties"), False)
        self.assertIs(oai_schema["properties"]["item"].get("additionalProperties"), False)
        self.assertNotEqual(oai_schema.get("strict"), True)
        oai_spec = ModelSpec(id="gpt-4o-mini", label="gpt-4o-mini", roles=frozenset({ROLE_CHAT}))
        oai_body, _ = echo_payload_to_openai_body(
            "gpt-4o-mini", echo_payload, oai_spec, response_schema=_SamplePayload
        )
        rf = oai_body.get("response_format") or {}
        self.assertEqual(rf.get("type"), "json_schema")
        js = rf.get("json_schema") or {}
        self.assertNotEqual(js.get("strict"), True)
        self.assertIsInstance(js.get("schema"), dict)
        self.assertFalse(_contains_key_recursive(js["schema"], forbidden))
        self.assertIs(js["schema"].get("additionalProperties"), False)
        self.assertIs(js["schema"]["properties"]["item"].get("additionalProperties"), False)

    def test_dispatch_distillation_non_gemini_formats_schema_and_validates(self) -> None:
        import engines
        from engines.helpers import dispatch_distillation
        from engines.openai_compat.driver import OpenAICompatEngine

        captured: dict[str, Any] = {}
        expected_obj = {"title": "Synthese", "item": {"label": "alpha", "enabled": False}, "note": "ok"}

        async def _fake_call(self_eng, target_model, payload, user_id, **kwargs):
            captured["target_model"] = target_model
            captured["response_schema"] = kwargs.get("response_schema")
            return {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": json.dumps(expected_obj)}],
                        }
                    }
                ]
            }

        forced_cfg = {
            "governance_mode": "forced",
            "enabled_engines": ["openai-compat"],
            "pantheon": {
                "MODEL_DIONYSOS": {"engine_id": "openai-compat", "model_id": "gpt-4o-mini"},
                "MODEL_ZEPHYR": {"engine_id": "openai-compat", "model_id": "gpt-4o-mini"},
            },
        }

        with (
            mock.patch.object(engines, "load_admin_models_config", return_value=forced_cfg),
            mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=True),
            mock.patch.object(OpenAICompatEngine, "has_active_credentials", return_value=True),
            mock.patch.object(OpenAICompatEngine, "call", new=_fake_call),
        ):
            res = asyncio.run(
                dispatch_distillation(
                    "Distille ceci.",
                    __user__={"id": "u_distill"},
                    __metadata__={"chat_id": "c_distill"},
                    response_schema=_SamplePayload,
                )
            )

        self.assertEqual(captured.get("target_model"), "gpt-4o-mini")
        sent_schema = captured.get("response_schema")
        self.assertIsInstance(sent_schema, dict)
        self.assertFalse(isinstance(sent_schema, type))
        self.assertFalse(_contains_key_recursive(sent_schema, {"$defs", "$ref", "definitions"}))
        self.assertEqual(sent_schema.get("type"), "object")
        self.assertIs(sent_schema.get("additionalProperties"), False)
        self.assertIs(sent_schema["properties"]["item"].get("additionalProperties"), False)
        self.assertEqual(res, expected_obj)

    def test_forced_mode_dionysos_falls_back_to_zephyr(self) -> None:
        from engines import EchoEngineRouter, get_engine
        from engines.specs import ROLE_CHAT

        ca_spec = get_engine("gemini-codeassist").spec
        zephyr_mid = ca_spec.default_role_models.get("MODEL_ZEPHYR") or next(
            m.id for m in ca_spec.models.values() if not m.is_template and ROLE_CHAT in m.roles
        )
        admin_cfg = {
            "governance_mode": "forced",
            "enabled_engines": ["gemini-codeassist"],
            "pantheon": {
                "MODEL_DIONYSOS": {"engine_id": "", "model_id": ""},
                "MODEL_ZEPHYR": {"engine_id": "gemini-codeassist", "model_id": zephyr_mid},
            },
        }
        router = EchoEngineRouter()
        eng_d, model_d, _ = router.resolve_binding(
            "u_forced_fb",
            "MODEL_DIONYSOS",
            admin_config_override=admin_cfg,
            users_root=self.users_root,
        )
        eng_z, model_z, _ = router.resolve_binding(
            "u_forced_fb",
            "MODEL_ZEPHYR",
            admin_config_override=admin_cfg,
            users_root=self.users_root,
        )
        self.assertEqual(eng_d.spec.engine_id, "gemini-codeassist")
        self.assertEqual(eng_d.spec.engine_id, eng_z.spec.engine_id)
        self.assertEqual(model_d.id, zephyr_mid)
        self.assertEqual(model_d.id, model_z.id)

    def test_redact_snapshot_for_viewer(self) -> None:
        from echo_ui import EchoUI

        private_block = {k: f"secret_{k}" for k in _PRIVATE_OWNER_GAUGE_KEYS}
        base_snapshot = {
            **private_block,
            "used_tokens": 1234,
            "max_tokens": 16384,
            "delta": 42,
            "engine_label": "Gemini",
            "context_stats": {
                **private_block,
                "used_tokens": 1234,
                "max_tokens": 16384,
                "delta": 42,
                "engine_label": "Gemini",
            },
        }

        viewer_snap = EchoUI.redact_snapshot_for_viewer(copy.deepcopy(base_snapshot), is_owner=False)
        for key in _PRIVATE_OWNER_GAUGE_KEYS:
            self.assertNotIn(key, viewer_snap)
            self.assertNotIn(key, viewer_snap["context_stats"])
        for tech_key, tech_val in (("used_tokens", 1234), ("max_tokens", 16384), ("delta", 42), ("engine_label", "Gemini")):
            self.assertEqual(viewer_snap[tech_key], tech_val)
            self.assertEqual(viewer_snap["context_stats"][tech_key], tech_val)

        owner_snap = EchoUI.redact_snapshot_for_viewer(copy.deepcopy(base_snapshot), is_owner=True)
        for key in _PRIVATE_OWNER_GAUGE_KEYS:
            self.assertEqual(owner_snap[key], f"secret_{key}")
            self.assertEqual(owner_snap["context_stats"][key], f"secret_{key}")
        self.assertEqual(owner_snap["used_tokens"], 1234)
        self.assertEqual(owner_snap["engine_label"], "Gemini")

    def test_enforce_context_budget_channel_pruning_and_terminal_refusal(self) -> None:
        from echo_channels import ECHO_CHANNEL_CONTEXT
        from echo_core import compute_context_thresholds, estimate_token_size
        from echo_orchestrator import _enforce_context_budget
        from engines.specs import ContextWindowExceededError

        max_tokens = 16384
        overhead_tokens = 4000
        refusal_limit = compute_context_thresholds(max_tokens, overhead_tokens)["refusal_limit"]

        chunk = "alpha beta gamma delta " * 320  # ~1800-2200 tokens estimés selon estimate_token_size
        history: list[dict[str, Any]] = [
            {"role": "system", "parts": [{"text": "Système."}]},
        ]
        for idx in range(6):
            history.append({"role": "user", "parts": [{"text": f"Tour U{idx}: {chunk}"}]})
            history.append({"role": "model", "parts": [{"text": f"Tour M{idx}: {chunk}"}]})
        last_msg = {"role": "user", "parts": [{"text": "Question finale courte."}]}
        history.append(last_msg)

        initial_total = overhead_tokens + estimate_token_size(history)
        self.assertGreaterEqual(initial_total, refusal_limit)

        # 1. Hors canal : refus immédiat sans troncature
        non_chan_contents = copy.deepcopy(history)
        orig_len = len(non_chan_contents)
        with self.assertRaises(ContextWindowExceededError):
            asyncio.run(
                _enforce_context_budget(
                    non_chan_contents,
                    overhead_tokens=overhead_tokens,
                    max_tokens=max_tokens,
                    logical_key="MODEL_ZEPHYR",
                    model_id="test-model",
                )
            )
        self.assertEqual(len(non_chan_contents), orig_len)

        # 2. En canal : élagage des anciens tours, passe sous refusal_limit, dernier tour préservé
        chan_contents = copy.deepcopy(history)
        token = ECHO_CHANNEL_CONTEXT.set({"channel_id": "chan_test_1"})
        try:
            total_after = asyncio.run(
                _enforce_context_budget(
                    chan_contents,
                    overhead_tokens=overhead_tokens,
                    max_tokens=max_tokens,
                    logical_key="MODEL_ZEPHYR",
                    model_id="test-model",
                )
            )
        finally:
            ECHO_CHANNEL_CONTEXT.reset(token)
        self.assertLess(total_after, refusal_limit)
        self.assertLess(len(chan_contents), orig_len)
        self.assertEqual(chan_contents[-1]["parts"][0]["text"], "Question finale courte.")

        # 3. En canal, si le dernier message seul dépasse refusal_limit : refus terminal
        oversized_contents = [
            {"role": "system", "parts": [{"text": "Système."}]},
            {"role": "user", "parts": [{"text": "x" * (max_tokens * 5)}]},
        ]
        self.assertGreaterEqual(overhead_tokens + estimate_token_size(oversized_contents), refusal_limit)
        token = ECHO_CHANNEL_CONTEXT.set({"channel_id": "chan_test_2"})
        try:
            with self.assertRaises(ContextWindowExceededError):
                asyncio.run(
                    _enforce_context_budget(
                        oversized_contents,
                        overhead_tokens=overhead_tokens,
                        max_tokens=max_tokens,
                        logical_key="MODEL_ZEPHYR",
                        model_id="test-model",
                    )
                )
        finally:
            ECHO_CHANNEL_CONTEXT.reset(token)

    def test_channel_sentinel_schemas_kiss_minimal(self) -> None:
        from echo_protocol import ChannelPartnerWhisperOutput, ChannelSentinelOutput

        sentinel = ChannelSentinelOutput.model_validate_json('{"speak": true}')
        self.assertIs(sentinel.speak, True)
        self.assertEqual(sentinel.reason, "")

        whisper = ChannelPartnerWhisperOutput.model_validate_json(
            '{"should_whisper": true, "rationale": "ok"}'
        )
        self.assertIs(whisper.should_whisper, True)
        self.assertEqual(whisper.rationale, "ok")
        self.assertEqual(whisper.proposed_public_message, "")

    def test_load_channel_public_digest_caps_at_4096_tokens_recent_first(self) -> None:
        import echo_channels
        import echo_constants
        import echo_paths
        import echo_state_manager

        master_uid = "u_master_digest"
        cid = "chan_digest_cap"
        isolated_db = Path(self.users_root) / master_uid / "chats" / cid / "session.db"
        max_chars = int(echo_constants.ECHO_CHANNEL_DIGEST_MAX_TOKENS * echo_constants.CHARS_PER_TOKEN)

        with (
            mock.patch.object(echo_paths, "get_echo_session_db_path", return_value=str(isolated_db)),
            mock.patch.object(
                echo_state_manager,
                "get_echo_session_path",
                side_effect=lambda uid, chat_id, ext="db": str(isolated_db),
            ),
        ):
            for idx in range(1, 21):
                body = f"MSG#{idx} " + ("a" * 2490)
                echo_channels.seal_silent_channel_message(
                    master_uid=master_uid,
                    channel_id=cid,
                    message_id=f"m_{idx}",
                    text=body,
                    speaker_name="Alice",
                    updated_at=1000 + idx,
                )

            digest = echo_channels.load_channel_public_digest_for_partner(master_uid, cid)

        self.assertTrue(digest)
        self.assertLessEqual(len(digest), max_chars)
        self.assertIn("MSG#20", digest)
        self.assertTrue(digest.rstrip().endswith("a"))
        for old_idx in range(1, 11):
            self.assertNotIn(f"MSG#{old_idx} ", digest)

        # Ordre chronologique croissant des messages retenus
        positions = [digest.index(f"MSG#{i} ") for i in range(16, 21) if f"MSG#{i} " in digest]
        self.assertGreaterEqual(len(positions), 2)
        self.assertEqual(positions, sorted(positions))
        self.assertGreater(digest.index("MSG#20 "), positions[0])

        # Vérification invalidation explicite du cache session
        echo_channels._cache_set((master_uid, cid), (1, 0, 0), {"role": "echo_0", "channel_id": cid})
        echo_channels._cache_set((master_uid, "other_chan"), (1, 0, 0), {"role": "echo_0", "channel_id": "other_chan"})
        echo_channels.invalidate_channel_session_cache(cid)
        self.assertIsNone(echo_channels._cache_get((master_uid, cid)))
        self.assertIsNotNone(echo_channels._cache_get((master_uid, "other_chan")))

    def test_echo0_sentinel_end_to_end_via_openai_and_ollama_engines(self) -> None:
        import orjson
        import engines
        from echo_prompts import SYS_CHANNEL_SENTINEL_ECHO0
        from echo_protocol import ChannelSentinelOutput
        from engines.helpers import dispatch_distillation
        from engines.ollama_client.driver import OllamaClientEngine
        from engines.openai_compat.driver import OpenAICompatEngine
        from engines.specs import LANE_INTERACTIVE

        class _FakeResp:
            def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
                self.status_code = status_code
                self.content = orjson.dumps(payload)
                self.text = self.content.decode("utf-8")

        def _make_fake_client(captured: dict[str, Any], resp_payload: dict[str, Any]):
            class _FakeClient:
                async def post(self, url: str, *, content: bytes, **kwargs: Any) -> _FakeResp:
                    captured["url"] = url
                    captured["body"] = orjson.loads(content)
                    return _FakeResp(200, resp_payload)

            async def _get_client() -> _FakeClient:
                return _FakeClient()

            return _get_client

        # 1. OpenAI compatible (codec réel sur le fil via _get_global_client)
        oai_captured: dict[str, Any] = {}
        oai_cfg = {
            "governance_mode": "forced",
            "enabled_engines": ["openai-compat"],
            "pantheon": {
                "MODEL_DIONYSOS": {"engine_id": "openai-compat", "model_id": "gpt-4o-mini"},
                "MODEL_ZEPHYR": {"engine_id": "openai-compat", "model_id": "gpt-4o-mini"},
            },
        }
        oai_resp = {
            "choices": [
                {"message": {"role": "assistant", "content": '{"speak": true}'}, "finish_reason": "stop"}
            ]
        }
        with (
            mock.patch.object(engines, "load_admin_models_config", return_value=oai_cfg),
            mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=True),
            mock.patch.object(OpenAICompatEngine, "has_active_credentials", return_value=True),
            mock.patch(
                "engines.openai_compat.driver.resolve_openai_credentials",
                return_value=("https://api.example.test/v1", "sk-test"),
            ),
            mock.patch(
                "engines.openai_compat.driver.async_validate_openai_base_url",
                new=mock.AsyncMock(return_value=(True, "", "https://api.example.test/v1")),
            ),
            mock.patch(
                "engines.openai_compat.driver._get_global_client",
                new=_make_fake_client(oai_captured, oai_resp),
            ),
        ):
            res_oai = asyncio.run(
                dispatch_distillation(
                    prompt="Dernier message test.",
                    __user__={"id": "u_senti_oai"},
                    __metadata__={"chat_id": "c_senti_oai"},
                    is_json=True,
                    max_tokens=2048,
                    system_instruction=SYS_CHANNEL_SENTINEL_ECHO0,
                    response_schema=ChannelSentinelOutput,
                    override_thinking="minimal",
                    lane=LANE_INTERACTIVE,
                )
            )
        self.assertIsInstance(res_oai, dict)
        self.assertIs(res_oai.get("speak"), True)
        oai_body = oai_captured["body"]
        oai_sys_msgs = [m["content"] for m in oai_body.get("messages", []) if m.get("role") == "system"]
        self.assertTrue(any("<MPSI" in str(c) and "</MPSI>" in str(c) for c in oai_sys_msgs))
        oai_rf = oai_body.get("response_format") or {}
        self.assertEqual(oai_rf.get("type"), "json_schema")
        oai_schema = (oai_rf.get("json_schema") or {}).get("schema") or {}
        self.assertIs(oai_schema.get("additionalProperties"), False)

        # 2. Ollama client (codec réel sur le fil via _get_global_client)
        oll_captured: dict[str, Any] = {}
        oll_cfg = {
            "governance_mode": "forced",
            "enabled_engines": ["ollama-client"],
            "pantheon": {
                "MODEL_DIONYSOS": {"engine_id": "ollama-client", "model_id": "llama3.2"},
                "MODEL_ZEPHYR": {"engine_id": "ollama-client", "model_id": "llama3.2"},
            },
        }
        oll_resp = {
            "message": {"role": "assistant", "content": '{"speak": true}'},
            "done": True,
        }
        with (
            mock.patch.object(engines, "load_admin_models_config", return_value=oll_cfg),
            mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=True),
            mock.patch.object(OllamaClientEngine, "has_active_credentials", return_value=True),
            mock.patch(
                "engines.ollama_client.driver.resolve_ollama_credentials",
                return_value=("http://127.0.0.1:11434", ""),
            ),
            mock.patch(
                "engines.ollama_client.driver.async_validate_ollama_base_url",
                new=mock.AsyncMock(return_value=(True, "", "http://127.0.0.1:11434")),
            ),
            mock.patch(
                "engines.ollama_client.driver.get_cached_model_meta",
                return_value={"context_length": 16384},
            ),
            mock.patch(
                "engines.ollama_client.driver._get_global_client",
                new=_make_fake_client(oll_captured, oll_resp),
            ),
        ):
            res_oll = asyncio.run(
                dispatch_distillation(
                    prompt="Dernier message test.",
                    __user__={"id": "u_senti_oll"},
                    __metadata__={"chat_id": "c_senti_oll"},
                    is_json=True,
                    max_tokens=2048,
                    system_instruction=SYS_CHANNEL_SENTINEL_ECHO0,
                    response_schema=ChannelSentinelOutput,
                    override_thinking="minimal",
                    lane=LANE_INTERACTIVE,
                )
            )
        self.assertIsInstance(res_oll, dict)
        self.assertIs(res_oll.get("speak"), True)
        oll_body = oll_captured["body"]
        oll_sys_msgs = [m["content"] for m in oll_body.get("messages", []) if m.get("role") == "system"]
        self.assertTrue(any("<MPSI" in str(c) and "</MPSI>" in str(c) for c in oll_sys_msgs))
        self.assertIsInstance(oll_body.get("format"), dict)
        self.assertEqual(oll_body["format"].get("type"), "object")

    def test_partner_turn_detects_non_french_error_via_turn_status(self) -> None:
        import types
        import echo_channels
        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        import test_echo_channels_lifecycle as lot3

        class _Harness(lot3.TestEchoChannelsLot3EndToEnd):
            def runTest(self) -> None:
                return None

        harness = _Harness()
        harness.setUp()
        try:
            async def _run() -> dict[str, Any]:
                svc = harness.mods.service
                created = await svc.create_channel(master_user=harness.wil, title="Canal Erreur", invite_user_ids=None)
                cid = created["channel_id"]
                await svc.invite_members(harness.wil, cid, [harness.marie.id])
                await svc.respond_to_invite(harness.marie, cid, accept=True)
                chat = await harness.mods.Chats.get_chat_by_id(cid)
                member_entry = chat.meta["channel"]["members"][harness.marie.id]

                saved_payload: dict[str, Any] = {}

                async def _fake_handler(req: Any, form_data: dict[str, Any], user: Any) -> None:
                    ctx = echo_channels.ECHO_CHANNEL_CONTEXT.get()
                    ctx["turn_status"] = "error"
                    saved_payload["msg"] = {
                        "id": form_data["id"],
                        "role": "assistant",
                        "content": "Context exceeded for llama3 (20000 / 16384 tokens)",
                    }

                fake_app = types.SimpleNamespace(
                    state=types.SimpleNamespace(CHAT_COMPLETION_HANDLER=_fake_handler)
                )

                async def _fake_get_msg(partner_cid: str, msg_id: str) -> dict[str, Any]:
                    return saved_payload["msg"]

                with mock.patch.object(
                    harness.mods.Chats, "get_message_by_id_and_message_id", side_effect=_fake_get_msg
                ):
                    return await svc._run_partner_orchestrator_turn(
                        fake_app,
                        chat,
                        harness.marie,
                        member_entry,
                        action="whisper",
                        prompt_text="Check context.",
                        hidden_prompt=True,
                        display_label="Veille",
                        lang="en",
                    )

            turn = asyncio.run(_run())
            self.assertIs(turn["has_error"], True)
        finally:
            harness.doCleanups()

    def test_per_user_distill_falls_back_to_zephyr_when_dionysos_lacks_credentials(self) -> None:
        import orjson
        import echo_constants
        import echo_paths
        import echo_state_manager
        import engines
        from echo_prompts import SYS_CHANNEL_SENTINEL_ECHO0
        from echo_protocol import ChannelSentinelOutput
        from echo_state_manager import EchoStateManager
        from engines.gemini_codeassist.driver import GeminiCodeAssistEngine
        from engines.helpers import dispatch_distillation
        from engines.openai_compat.driver import OpenAICompatEngine
        from engines.specs import LANE_INTERACTIVE

        uid = "u_per_user_fallback"
        with (
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
        ):
            EchoStateManager(user_id=uid, db_root_dir=self.users_root).save_user_model_binding(
                "MODEL_ZEPHYR", "openai-compat", "gpt-4o-mini"
            )

            admin_cfg = {
                "governance_mode": "per_user",
                "enabled_engines": ["gemini-codeassist", "openai-compat"],
                "pantheon": {
                    "MODEL_DIONYSOS": {"engine_id": "gemini-codeassist", "model_id": "gemini-3.5-flash-lite"},
                    "MODEL_ZEPHYR": {"engine_id": "gemini-codeassist", "model_id": "gemini-3.5-flash-lite"},
                },
            }
            captured: dict[str, Any] = {}

            class _FakeResp:
                def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
                    self.status_code = status_code
                    self.content = orjson.dumps(payload)
                    self.text = self.content.decode("utf-8")

            class _FakeClient:
                async def post(self, url: str, *, content: bytes, **kwargs: Any) -> _FakeResp:
                    captured["url"] = url
                    captured["body"] = orjson.loads(content)
                    return _FakeResp(
                        200,
                        {
                            "choices": [
                                {
                                    "message": {
                                        "role": "assistant",
                                        "content": '{"speak": true, "reason": "zephyr_fallback"}',
                                    },
                                    "finish_reason": "stop",
                                }
                            ]
                        },
                    )

            async def _get_client() -> _FakeClient:
                return _FakeClient()

            with (
                mock.patch.object(engines, "load_admin_models_config", return_value=admin_cfg),
                mock.patch.object(engines, "is_admin_pantheon_explicit", return_value=True),
                mock.patch.object(GeminiCodeAssistEngine, "has_active_credentials", return_value=False),
                mock.patch.object(OpenAICompatEngine, "has_active_credentials", return_value=True),
                mock.patch(
                    "engines.openai_compat.driver.resolve_openai_credentials",
                    return_value=("https://api.example.test/v1", "sk-test"),
                ),
                mock.patch(
                    "engines.openai_compat.driver.async_validate_openai_base_url",
                    new=mock.AsyncMock(return_value=(True, "", "https://api.example.test/v1")),
                ),
                mock.patch("engines.openai_compat.driver._get_global_client", new=_get_client),
            ):
                res = asyncio.run(
                    dispatch_distillation(
                        prompt="Message test fallback.",
                        __user__={"id": uid},
                        __metadata__={"chat_id": "c_per_user_fb"},
                        is_json=True,
                        max_tokens=2048,
                        system_instruction=SYS_CHANNEL_SENTINEL_ECHO0,
                        response_schema=ChannelSentinelOutput,
                        override_thinking="minimal",
                        lane=LANE_INTERACTIVE,
                    )
                )

        self.assertEqual(res, {"speak": True, "reason": "zephyr_fallback"})
        self.assertEqual(captured["body"]["model"], "gpt-4o-mini")

    def test_dispatch_distillation_strips_markdown_json_fences(self) -> None:
        from echo_protocol import ChannelSentinelOutput
        from engines import EchoEngineRouter
        from engines.helpers import dispatch_distillation

        fenced_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": '```json\n{"speak": true, "reason": "ok"}\n```'}
                        ]
                    }
                }
            ]
        }
        with mock.patch.object(
            EchoEngineRouter, "call", new=mock.AsyncMock(return_value=fenced_payload)
        ):
            res = asyncio.run(
                dispatch_distillation(
                    prompt="Message test fence.",
                    __user__={"id": "u_fence"},
                    __metadata__={"chat_id": "c_fence"},
                    is_json=True,
                    response_schema=ChannelSentinelOutput,
                )
            )
        self.assertEqual(res, {"speak": True, "reason": "ok"})


if __name__ == "__main__":
    unittest.main()
