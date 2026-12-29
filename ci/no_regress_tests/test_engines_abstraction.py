# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests exhaustifs du Lot 1 — Abstraction des moteurs IA, continuité, résilience et routage."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_audio  # noqa: E402
import echo_constants  # noqa: E402
import echo_rag  # noqa: E402
from engines import (  # noqa: E402
    EchoEngineRouter,
    apply_admin_overrides_to_engine_dict,
    apply_admin_overrides_to_model_spec,
    discover_engines,
    get_engine,
    get_engine_spec,
    list_engine_specs,
    normalize_admin_models_config,
)
from engines._gemini_shared.codec import (  # noqa: E402
    build_gemini_generation_config,
    normalize_contents_for_gemini,
    normalize_gemini_usage,
)
from engines._gemini_shared.continuity import (  # noqa: E402
    GEMINI_FALLBACK_MAGIC_SIGNATURE,
    ensure_model_parts_continuity,
    extract_and_strip_assistant_shadow_signatures,
    extract_and_strip_parts_signatures,
    rehydrate_assistant_shadow_signatures,
    rehydrate_parts_signatures,
)
from engines.base import BaseEngine  # noqa: E402
from engines.engine_db import (  # noqa: E402
    EngineDbStore,
    get_session_engine_db_path,
)
from engines.gemini_aistudio.driver import GeminiAiStudioEngine  # noqa: E402
from engines.runtime import (  # noqa: E402
    EngineResilienceRunner,
    EngineScheduler,
    _PrioritySerialPipe,
)
from engines.specs import (  # noqa: E402
    ConcurrencySpec,
    ENGINE_OPTIONS_KEY_PREFIX,
    LANE_BACKGROUND,
    LANE_INTERACTIVE,
    LANE_SUBAGENT,
    OptionSpec,
    PricingSpec,
    RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS,
    ROLE_CHAT,
    ROLE_DISTILL,
    ROLE_TTS,
    ResilienceSpec,
    THINKING_LEVELS_ORDER,
    ThinkingSpec,
    UsageReport,
    make_context_window_option,
)

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class TestEngineDiscoveryAndSpecs(unittest.TestCase):
    """Découverte des 4 moteurs et sérialisation JSON de EngineSpec.to_public_dict()."""

    def test_discover_three_engines_and_json_serializable(self) -> None:
        discovered = discover_engines(force=True)
        expected_ids = {"gemini-codeassist", "gemini-aistudio", "gemini-vertex", "microsoft-edgetts", "ollama-client", "openai-compat"}
        self.assertEqual(set(discovered.keys()), expected_ids)

        listed_ids = {spec.engine_id for spec in list_engine_specs()}
        self.assertEqual(listed_ids, expected_ids)

        for engine_id in sorted(expected_ids):
            spec = get_engine_spec(engine_id)
            engine = get_engine(engine_id)
            self.assertIs(engine.spec, spec)
            public_dict = spec.to_public_dict()
            serialized = json.dumps(public_dict, ensure_ascii=False)
            roundtrip = json.loads(serialized)
            self.assertEqual(roundtrip["engine_id"], engine_id)
            self.assertEqual(roundtrip, public_dict)


class TestPrioritySerialPipe(unittest.IsolatedAsyncioTestCase):
    """Ordonnancement strict P0 > P1 > P2 FIFO et min_spacing_ms sur gemini-aistudio."""

    async def test_priority_order_single_inflight_and_min_spacing(self) -> None:
        spec = get_engine_spec("gemini-aistudio")
        self.assertEqual(spec.concurrency.mode, "serial_pipe")
        self.assertEqual(spec.concurrency.max_inflight, 1)
        self.assertGreaterEqual(spec.concurrency.min_spacing_ms, 200)

        scheduler = EngineScheduler()
        first_entered = asyncio.Event()
        first_release = asyncio.Event()

        inflight = 0
        max_observed_inflight = 0
        execution_order: list[str] = []
        intervals: list[tuple[float, float]] = []

        async def run_task(name: str, lane: int, hold: bool = False) -> None:
            nonlocal inflight, max_observed_inflight
            async with scheduler.slot("user-serial-1", spec, lane=lane):
                entered_at = time.monotonic()
                inflight += 1
                max_observed_inflight = max(max_observed_inflight, inflight)
                execution_order.append(name)
                if hold:
                    first_entered.set()
                    await first_release.wait()
                inflight -= 1
                exited_at = time.monotonic()
                intervals.append((entered_at, exited_at))

        first_task = asyncio.create_task(run_task("first", LANE_SUBAGENT, hold=True))
        await asyncio.wait_for(first_entered.wait(), timeout=2.0)

        queued_tasks = [
            asyncio.create_task(run_task("P2_a", LANE_BACKGROUND)),
            asyncio.create_task(run_task("P2_b", LANE_BACKGROUND)),
            asyncio.create_task(run_task("P0", LANE_INTERACTIVE)),
            asyncio.create_task(run_task("P1", LANE_SUBAGENT)),
        ]

        loop = asyncio.get_running_loop()
        pipe = scheduler._get_primitive(loop, "user-serial-1", spec)
        for _ in range(100):
            if len(pipe._waiters) == 4:
                break
            await asyncio.sleep(0)
        self.assertEqual(len(pipe._waiters), 4)

        first_release.set()
        await asyncio.wait_for(asyncio.gather(first_task, *queued_tasks), timeout=5.0)

        self.assertEqual(max_observed_inflight, 1)
        self.assertEqual(execution_order, ["first", "P0", "P1", "P2_a", "P2_b"])

        min_spacing_sec = spec.concurrency.min_spacing_ms / 1000.0
        for idx in range(1, len(intervals)):
            prev_exit = intervals[idx - 1][1]
            curr_enter = intervals[idx][0]
            # Tolérance de 25 ms pour la granularité du timer Windows
            self.assertGreaterEqual(curr_enter - prev_exit, min_spacing_sec - 0.025)

    async def test_starvation_aging_promotes_oldest_fifo_and_purges_cancelled(self) -> None:
        pipe = _PrioritySerialPipe(min_spacing_ms=0, starvation_sec=0.05)
        hold_entered = asyncio.Event()
        hold_release = asyncio.Event()
        execution_order: list[str] = []

        async def run_item(name: str, lane: int, hold: bool = False) -> None:
            await pipe.acquire(lane)
            try:
                execution_order.append(name)
                if hold:
                    hold_entered.set()
                    await hold_release.wait()
            finally:
                pipe.release()

        hold_task = asyncio.create_task(run_item("hold", LANE_INTERACTIVE, hold=True))
        await asyncio.wait_for(hold_entered.wait(), timeout=2.0)

        p2_a = asyncio.create_task(run_item("P2_a", LANE_BACKGROUND))
        p2_b = asyncio.create_task(run_item("P2_b", LANE_BACKGROUND))
        for _ in range(100):
            if len(pipe._waiters) == 2:
                break
            await asyncio.sleep(0)
        self.assertEqual(len(pipe._waiters), 2)

        await asyncio.sleep(0.08)

        p1_cancel = asyncio.create_task(run_item("P1_cancel", LANE_SUBAGENT))
        for _ in range(100):
            if len(pipe._waiters) == 3:
                break
            await asyncio.sleep(0)
        p1_cancel.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await p1_cancel

        p0_fresh = asyncio.create_task(run_item("P0_fresh", LANE_INTERACTIVE))
        for _ in range(100):
            if len(pipe._waiters) == 3:
                break
            await asyncio.sleep(0)

        hold_release.set()
        await asyncio.wait_for(asyncio.gather(hold_task, p2_a, p2_b, p0_fresh), timeout=5.0)

        self.assertEqual(execution_order, ["hold", "P2_a", "P2_b", "P0_fresh"])
        self.assertEqual(len(pipe._waiters), 0)

    async def test_aistudio_releases_slot_during_retry_sleep(self) -> None:
        engine = GeminiAiStudioEngine()
        first_429_returned = asyncio.Event()
        order: list[str] = []
        bg_attempts = 0

        class _FakeResponse:
            def __init__(self, status_code: int, payload: dict, headers: dict | None = None) -> None:
                self.status_code = status_code
                self._payload = payload
                self.headers = headers or {}
                self.text = json.dumps(payload)

            def json(self) -> dict:
                return self._payload

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        class _FakeHttpClient:
            async def post(self, url: str, content: bytes, headers: dict, timeout: object) -> _FakeResponse:
                nonlocal bg_attempts
                body = json.loads(content.decode("utf-8"))
                tag = body["contents"][0]["parts"][0]["text"]
                if tag == "bg":
                    bg_attempts += 1
                    if bg_attempts == 1:
                        first_429_returned.set()
                        return _FakeResponse(429, {"error": {"code": 429, "message": "rate"}}, {"Retry-After": "0.25"})
                    order.append("background")
                    return _FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": "bg-ok"}]}}]})
                order.append("interactive")
                return _FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": "fg-ok"}]}}]})

        fake_client = _FakeHttpClient()
        providers = [{"key": "AI" + "zaSy" + f"{'Fake':0<33}"[:33]}]
        with tempfile.TemporaryDirectory() as tmp:
            bg_task = asyncio.create_task(
                engine.call(
                    "MODEL_ZEPHYR",
                    {"contents": [{"role": "user", "parts": [{"text": "bg"}]}]},
                    "user-retry-release-1",
                    providers=providers,
                    lane=LANE_BACKGROUND,
                    http_client=fake_client,
                    users_root=tmp,
                )
            )
            await asyncio.wait_for(first_429_returned.wait(), timeout=2.0)
            await asyncio.sleep(0.02)
            fg_task = asyncio.create_task(
                engine.call(
                    "MODEL_ZEPHYR",
                    {"contents": [{"role": "user", "parts": [{"text": "fg"}]}]},
                    "user-retry-release-1",
                    providers=providers,
                    lane=LANE_INTERACTIVE,
                    http_client=fake_client,
                    users_root=tmp,
                )
            )
            await asyncio.wait_for(asyncio.gather(bg_task, fg_task), timeout=5.0)

        self.assertEqual(bg_attempts, 2)
        self.assertEqual(order, ["interactive", "background"])


class TestOptionalTraitsAndThinkingScale(unittest.TestCase):
    """Absence/présence des traits optionnels et résolution ThinkingSpec par (moteur, modèle)."""

    def test_resilience_without_service_tiers_never_escalates(self) -> None:
        resilience = ResilienceSpec(
            max_retries=2,
            base_delay_sec=0.1,
            mirror_urls=("https://a.example", "https://b.example"),
        )
        for req_tier in (None, "AUTO", "PRIORITY"):
            runner = EngineResilienceRunner(
                resilience=resilience,
                service_tiers=None,
                requested_tier=req_tier,
                cred_count=2,
            )
            self.assertIsNone(runner.current_wire_tier)
            self.assertIsNone(runner.current_tier_name)
            actions = [runner.decide_http_error(503)[0] for _ in range(10)]
            self.assertNotIn("escalate_tier", actions)

    def test_429_switches_mirror_before_backoff_and_preserves_aistudio(self) -> None:
        locked: list[tuple[int, int]] = []
        ca_res = ResilienceSpec(
            max_retries=2,
            base_delay_sec=1.0,
            mirror_urls=("https://primary.example", "https://backup.example"),
            endpoint_lock_min=5,
        )
        ca_runner = EngineResilienceRunner(
            resilience=ca_res,
            lock_url_cb=lambda idx, mins: locked.append((idx, mins)),
        )
        first_action, first_wait = ca_runner.decide_http_error(429, retry_after_sec=60.0)
        self.assertEqual((first_action, first_wait), ("switch_mirror", 0.0))
        self.assertEqual(ca_runner.url_idx, 1)
        self.assertEqual(locked, [(0, 5)])
        second_action, second_wait = ca_runner.decide_http_error(429, retry_after_sec=45.0)
        self.assertEqual(second_action, "retry_sleep")
        self.assertEqual(second_wait, 45.0)
        self.assertEqual(ca_runner.decide_http_error(429, retry_after_sec=45.0)[0], "retry_sleep")
        self.assertEqual(ca_runner.decide_http_error(429, retry_after_sec=45.0)[0], "abort")

        ai_res = ResilienceSpec(
            max_retries=1,
            base_delay_sec=0.5,
            rotate_cred_on_429=True,
        )
        ai_runner = EngineResilienceRunner(resilience=ai_res, cred_count=2)
        self.assertEqual(ai_runner.decide_http_error(429, retry_after_sec=2.0), ("retry_sleep", 2.0))
        self.assertEqual(ai_runner.decide_http_error(429, retry_after_sec=2.0), ("switch_cred", 0.0))
        self.assertEqual(ai_runner.cred_idx, 1)

    def test_custom_options_presence_and_absence(self) -> None:
        spec_ca = get_engine_spec("gemini-codeassist")
        spec_ai = get_engine_spec("gemini-aistudio")
        spec_ol = get_engine_spec("ollama-client")
        spec_oa = get_engine_spec("openai-compat")
        spec_tts = get_engine_spec("microsoft-edgetts")

        ca_keys = {opt.key for opt in spec_ca.custom_options}
        ai_keys = {opt.key for opt in spec_ai.custom_options}
        ol_opts = {opt.key: opt for opt in spec_ol.custom_options}
        oa_opts = {opt.key: opt for opt in spec_oa.custom_options}
        tts_opts = {opt.key: opt for opt in spec_tts.custom_options}
        self.assertIn("enable_paid_credits", ca_keys)
        self.assertIn("context_window", ca_keys)
        self.assertIn("context_window", ai_keys)
        self.assertIn("context_window", ol_opts)

        # Options TTS normalisées déplacées sur ModelSpec.tts (plus dans custom_options)
        for opts_map in (tts_opts, oa_opts, ol_opts):
            self.assertNotIn("voice", opts_map)
            self.assertNotIn("pitch", opts_map)
        self.assertEqual(set(tts_opts.keys()), set())

    def test_option_spec_roles_default_serialization_and_context_window(self) -> None:
        default_opt = OptionSpec(key="k_def", label_i18n="i.def", kind="str", default="")
        self.assertEqual(default_opt.roles, ())
        self.assertEqual(default_opt.to_public_dict()["roles"], [])

        scoped_opt = OptionSpec(
            key="k_tts",
            label_i18n="i.tts",
            kind="str",
            default="",
            scope="model",
            roles=(ROLE_TTS,),
        )
        self.assertEqual(scoped_opt.to_public_dict()["roles"], [ROLE_TTS])

        ctx_opt = make_context_window_option()
        self.assertEqual(ctx_opt.scope, "model")
        self.assertEqual(ctx_opt.roles, (ROLE_CHAT, ROLE_DISTILL))
        self.assertEqual(ctx_opt.to_public_dict()["roles"], [ROLE_CHAT, ROLE_DISTILL])

    def test_option_spec_extended_metadata_context_window_and_edgetts_choice_labels(self) -> None:
        custom_opt = OptionSpec(
            key="k_ext",
            label_i18n="i.ext",
            kind="int",
            default=16,
            choices=("a", "b"),
            min_value=1,
            max_value=64,
            step=2,
            description_i18n="i.desc",
            choice_labels=(("a", "Label A"), ("b", "Label B")),
            low_value_warning_i18n="i.warn",
            low_value_warning_roles=(ROLE_CHAT,),
            low_value_threshold=8,
        )
        pub = custom_opt.to_public_dict()
        self.assertEqual(pub["min"], 1)
        self.assertEqual(pub["max"], 64)
        self.assertEqual(pub["step"], 2)
        self.assertEqual(pub["description_i18n"], "i.desc")
        self.assertEqual(pub["choice_labels"], {"a": "Label A", "b": "Label B"})
        self.assertEqual(pub["low_value_warning_i18n"], "i.warn")
        self.assertEqual(pub["low_value_warning_roles"], [ROLE_CHAT])
        self.assertEqual(pub["low_value_threshold"], 8)

        minimal_pub = OptionSpec(key="k_min", label_i18n="i.min", kind="str", default="").to_public_dict()
        self.assertIsNone(minimal_pub["min"])
        self.assertIsNone(minimal_pub["max"])
        self.assertIsNone(minimal_pub["step"])
        self.assertIsNone(minimal_pub["description_i18n"])
        self.assertEqual(minimal_pub["choice_labels"], {})
        self.assertIsNone(minimal_pub["low_value_warning_i18n"])
        self.assertEqual(minimal_pub["low_value_warning_roles"], [])
        self.assertIsNone(minimal_pub["low_value_threshold"])

        ctx_opt = make_context_window_option()
        self.assertEqual(ctx_opt.min_value, 0)
        self.assertEqual(ctx_opt.step, 1024)
        self.assertEqual(ctx_opt.description_i18n, "echo.llm_auth.context_window_auto_hint")
        self.assertEqual(ctx_opt.low_value_warning_i18n, "echo.llm_auth.context_window_low_warning")
        self.assertEqual(ctx_opt.low_value_warning_roles, (ROLE_CHAT,))
        self.assertEqual(ctx_opt.low_value_threshold, RECOMMENDED_CHAT_MIN_CONTEXT_TOKENS)

        tts_spec = get_engine_spec("microsoft-edgetts")
        self.assertEqual(tts_spec.custom_options, ())
        edge_model = tts_spec.models["edge-tts"]
        self.assertIsNotNone(edge_model.tts)
        self.assertEqual(edge_model.tts.output_mime, "audio/mpeg")
        self.assertEqual(edge_model.tts.voice_mode, "enum")
        self.assertEqual(edge_model.tts.default_voice, "en-US-AvaMultilingualNeural")
        self.assertIsNotNone(edge_model.tts.speed)
        self.assertIsNotNone(edge_model.tts.pitch)
        self.assertEqual(edge_model.to_public_dict()["tts"]["output_mime"], "audio/mpeg")

    def test_nano_banana_3_never_emits_max_output_tokens(self) -> None:
        for engine_id in ("gemini-codeassist", "gemini-aistudio"):
            nb3 = get_engine_spec(engine_id).models["gemini-nano-banana-3"]
            self.assertIsNone(nb3.max_output_tokens)

            cfg_req = build_gemini_generation_config(nb3, requested_max_output=8192)
            self.assertNotIn("maxOutputTokens", cfg_req)
            self.assertNotIn("max_output_tokens", cfg_req)

            cfg_ovr = build_gemini_generation_config(
                nb3,
                requested_max_output=8192,
                extra_overrides={"maxOutputTokens": 4096, "max_output_tokens": 2048},
            )
            self.assertNotIn("maxOutputTokens", cfg_ovr)
            self.assertNotIn("max_output_tokens", cfg_ovr)

    def test_thinking_spec_resolution_per_engine_and_model(self) -> None:
        ai_helium = get_engine_spec("gemini-aistudio").models["gemini-helium"]
        self.assertEqual(ai_helium.thinking.resolve("minimal"), "minimal")

        ca_helium = get_engine_spec("gemini-codeassist").models["gemini-helium-high"]
        self.assertEqual(ca_helium.thinking.resolve("minimal"), "low")

        for engine_id in ("gemini-codeassist", "gemini-aistudio"):
            nb3 = get_engine_spec(engine_id).models["gemini-nano-banana-3"]
            resolved = nb3.thinking.resolve("low")
            self.assertIn(resolved, ("minimal", "medium", "high"))
            cfg = build_gemini_generation_config(nb3, requested_thinking="low")
            self.assertIn(cfg["thinkingConfig"]["thinkingLevel"], ("minimal", "medium", "high"))


class TestEngineDbStoreAndContinuity(unittest.TestCase):
    """Stockage EngineDbStore isolé, multi-signatures Nano Banana 3 et ombres multi-messages."""

    def test_stateless_engine_and_stateless_chats_create_no_db(self) -> None:
        tts_spec = get_engine_spec("microsoft-edgetts")
        self.assertFalse(tts_spec.uses_user_db)
        self.assertFalse(tts_spec.uses_session_db)

        ca_spec = get_engine_spec("gemini-codeassist")

        with tempfile.TemporaryDirectory() as tmp:
            tts_store = EngineDbStore(tts_spec, users_root=tmp)
            tts_store.set_kv("u1", "k", "v")
            self.assertIsNone(tts_store.get_kv("u1", "k"))
            tts_store.record_usage("u1", "edge-tts", UsageReport(uncached_input=10, output_text=20))
            tts_store.save_turn_continuity("u1", "chat-1", "msg-1", {"x": 1})
            tts_store.save_call_continuity("u1", "chat-1", "call-1", "msg-1", {"x": 1})
            tts_store.save_thread_continuity("u1", "chat-1", "sub-1", 0, {"x": 1})

            ca_store = EngineDbStore(ca_spec, users_root=tmp)
            for ignored_chat in ("stateless_bypass", "_new", "", None):
                self.assertIsNone(
                    get_session_engine_db_path("u1", ignored_chat, "gemini-codeassist", users_root=tmp)
                )
                ca_store.save_turn_continuity("u1", ignored_chat, "msg-1", {"part_sigs": {"0": "sig"}})
                ca_store.save_call_continuity("u1", ignored_chat, "c-1", "msg-1", {"sig": "sig"})
                ca_store.save_thread_continuity("u1", ignored_chat, "sub-1", 0, {"sig": "sig"})
                self.assertIsNone(ca_store.get_turn_continuity("u1", ignored_chat, "msg-1"))

            created_dbs = list(Path(tmp).rglob("*.db"))
            self.assertEqual(created_dbs, [])

    def test_sanitize_session_db_path_and_multi_signatures_roundtrip(self) -> None:
        ca_spec = get_engine_spec("gemini-codeassist")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = get_session_engine_db_path("u1", "local:abc-123", "gemini-codeassist", users_root=tmp)
            self.assertIsNotNone(db_path)
            expected_suffix = os.path.join("chats", "localabc-123", "engine-gemini-codeassist.db")
            self.assertTrue(db_path.endswith(expected_suffix), f"Chemin inattendu: {db_path}")

            store = EngineDbStore(ca_spec, users_root=tmp)
            original_parts = [
                {"text": "step 1", "thoughtSignature": "sig-primary-0"},
                {"inlineData": {"mimeType": "image/png", "data": "AAAA"}, "thoughtSignature": "sig-img-1"},
                {"functionCall": {"name": "gen_img", "args": {"p": "cat"}}, "thoughtSignature": "sig-fc-2"},
                {"text": "final", "thoughtSignature": "sig-tail-3"},
            ]
            snapshot = copy.deepcopy(original_parts)
            clean_parts, state = extract_and_strip_parts_signatures(original_parts)

            # L'entrée n'est pas mutée et 100% des signatures sont purgées
            self.assertEqual(original_parts, snapshot)
            for part in clean_parts:
                self.assertNotIn("thoughtSignature", part)
            self.assertEqual(state["primary_sig"], "sig-primary-0")
            self.assertEqual(len(state["part_sigs"]), 4)

            store.save_turn_continuity("u1", "local:abc-123", "msg-nb3", state)
            self.assertTrue(os.path.isfile(db_path))

            loaded_state = store.get_turn_continuity("u1", "local:abc-123", "msg-nb3")
            rehydrated = rehydrate_parts_signatures(clean_parts, loaded_state)
            self.assertEqual(rehydrated, original_parts)

            # Vérifie également call_continuity et thread_continuity sur ce même chemin assaini
            store.save_call_continuity("u1", "local:abc-123", "call-99", "msg-nb3", {"sig": "sig-fc-2"})
            self.assertEqual(
                store.get_call_continuity("u1", "local:abc-123", "call-99"),
                {"sig": "sig-fc-2"},
            )
            store.save_thread_continuity("u1", "local:abc-123", "sub-7", 0, state)
            self.assertEqual(
                store.get_thread_continuity_map("u1", "local:abc-123", "sub-7"),
                {0: state},
            )

    def test_assistant_shadow_multi_message_signatures_roundtrip(self) -> None:
        shadow_msgs = [
            {"role": "user", "parts": [{"text": "draw a tree"}]},
            {
                "role": "model",
                "parts": [
                    {"text": "thinking done", "thoughtSignature": "sig-m1-p0"},
                    {"inlineData": {"mimeType": "image/png", "data": "IMG1"}, "thoughtSignature": "sig-m1-p1"},
                ],
            },
            {"role": "user", "parts": [{"text": "make it night"}]},
            {
                "role": "assistant",
                "parts": [
                    {"text": "preface"},
                    {"functionCall": {"name": "edit", "args": {}}, "thoughtSignature": "sig-m3-p1"},
                    {"inlineData": {"mimeType": "image/png", "data": "IMG2"}, "thoughtSignature": "sig-m3-p2"},
                ],
            },
        ]
        snapshot = copy.deepcopy(shadow_msgs)
        clean_msgs, shadow_state = extract_and_strip_assistant_shadow_signatures(shadow_msgs)

        self.assertEqual(shadow_msgs, snapshot)
        for msg in clean_msgs:
            for part in msg["parts"]:
                self.assertNotIn("thoughtSignature", part)

        self.assertEqual(set(shadow_state["msg_sigs"].keys()), {"1", "3"})
        rehydrated = rehydrate_assistant_shadow_signatures(clean_msgs, shadow_state)
        self.assertEqual(rehydrated, shadow_msgs)


class TestUsageAndLedger(unittest.TestCase):
    """Normalisation UsageReport et incrément atomique de usage_ledger."""

    def test_normalize_gemini_usage_and_record_usage_ledger(self) -> None:
        report = normalize_gemini_usage(
            {
                "promptTokenCount": 1000,
                "cachedContentTokenCount": 600,
                "candidatesTokenCount": 200,
                "thoughtsTokenCount": 50,
            }
        )
        self.assertEqual(report.uncached_input, 400)
        self.assertEqual(report.cached_input, 600)
        self.assertEqual(report.total_input, 1000)
        self.assertEqual(report.output_text, 200)
        self.assertEqual(report.output_reasoning, 50)
        self.assertEqual(report.total_tokens, 1250)

        ai_spec = get_engine_spec("gemini-aistudio")
        pricing = PricingSpec(input_per_1m_usd=2.50, cached_per_1m_usd=0.25, output_per_1m_usd=15.00)
        expected_single_cost = (400 * 2.50 + 600 * 0.25 + 250 * 15.00) / 1_000_000.0

        with tempfile.TemporaryDirectory() as tmp:
            store = EngineDbStore(ai_spec, users_root=tmp)
            store.record_usage("u-ledger", "gemini-4-carbon", report, pricing=pricing)
            store.record_usage("u-ledger", "gemini-4-carbon", report, pricing=pricing)

            summary = store.get_usage_summary("u-ledger")
            self.assertIn("gemini-4-carbon", summary)
            row = summary["gemini-4-carbon"]
            self.assertEqual(row["input_tokens"], 800)
            self.assertEqual(row["cached_tokens"], 1200)
            self.assertEqual(row["output_tokens"], 500)
            self.assertEqual(row["requests_count"], 2)
            self.assertGreater(row["estimated_cost_usd"], 0.0)
            self.assertAlmostEqual(row["estimated_cost_usd"], expected_single_cost * 2, places=12)


class TestEchoRagDelegation(unittest.IsolatedAsyncioTestCase):
    """Délégation d'embeddings et partage de cache Qdrant avec echo_rag."""

    async def test_rag_shared_state_delegation_and_empty_input(self) -> None:
        self.assertEqual(await echo_rag.generate_embedding("", "query", {"id": "u1"}, {}), [])
        self.assertEqual(await echo_rag.generate_embedding("   \n\t ", "document", {"id": "u1"}, {}), [])


class TestPantheonAndEngineRouter(unittest.TestCase):
    """Panthéon des 8 modèles logiques, ECHO_MODEL_THINKING_ENUM et EchoEngineRouter."""

    def test_pantheon_constants_and_thinking_enum(self) -> None:
        pantheon = (
            echo_constants.MODEL_ZEPHYR,
            echo_constants.MODEL_APOLLO,
            echo_constants.MODEL_PROMETHEUS,
            echo_constants.MODEL_ATHENA,
            echo_constants.MODEL_DIONYSOS,
            echo_constants.MODEL_HERMES,
            echo_constants.MODEL_PEITHO,
            echo_constants.MODEL_HEPHAESTUS,
        )
        self.assertEqual(len(pantheon), 8)
        for key in pantheon:
            self.assertEqual(echo_constants.get_model_identity(key), key)

        self.assertEqual(len(echo_constants.ECHO_MODEL_THINKING_ENUM), 15)

    def test_router_aliases_and_failsafe_unknown_model(self) -> None:
        router = EchoEngineRouter()

        eng_distill, model_distill, _ = router.resolve_binding("u1", echo_constants.MODEL_DISTILLATION)
        self.assertEqual(eng_distill.spec.engine_id, "gemini-codeassist")
        self.assertEqual(model_distill.id, "gemini-3.5-flash-lite")

        eng_img, model_img, _ = router.resolve_binding("u1", echo_constants.MODEL_IMAGE_GEN)
        self.assertEqual(eng_img.spec.engine_id, "gemini-codeassist")
        self.assertEqual(model_img.id, "gemini-nano-banana-3")

        override = {
            "CHAT_ENGINE": {"engine_id": "gemini-codeassist"},
            echo_constants.MODEL_ATHENA: {
                "engine_id": "gemini-codeassist",
                "model_id": "unknown-model-id-999",
                "options": {"custom_flag": True},
            },
            echo_constants.MODEL_IMAGE_GEN: {
                "engine_id": "gemini-codeassist",
                "model_id": "missing-image-model",
            },
        }
        eng_athena, model_athena, opts_athena = router.resolve_binding(
            "u1",
            echo_constants.MODEL_ATHENA,
            bindings_override=override,
        )
        self.assertEqual(eng_athena.spec.engine_id, "gemini-codeassist")
        self.assertEqual(model_athena.id, "gemini-4-carbon-high")
        self.assertTrue(opts_athena.get("custom_flag"))
        self.assertEqual(opts_athena.get("_binding_mode"), "per_user")
        self.assertEqual(opts_athena.get("_cred_user_id"), "u1")
        self.assertIsNone(opts_athena.get("_cred_users_root"))

        eng_img_fb, model_img_fb, _ = router.resolve_binding(
            "u1",
            echo_constants.MODEL_IMAGE_GEN,
            bindings_override=override,
        )
        self.assertEqual(eng_img_fb.spec.engine_id, "gemini-codeassist")
        self.assertEqual(model_img_fb.id, "gemini-nano-banana-3")

        # En dynamic_freeform (gemini-aistudio), un ID libre est accepté tel quel (is_template=False)
        eng_free, model_free, _ = router.resolve_binding(
            "u1",
            echo_constants.MODEL_ATHENA,
            bindings_override={
                echo_constants.MODEL_ATHENA: {
                    "engine_id": "gemini-aistudio",
                    "model_id": "gemini-custom-freeform",
                },
            },
        )
        self.assertEqual(eng_free.spec.engine_id, "gemini-aistudio")
        self.assertEqual(model_free.id, "gemini-custom-freeform")
        self.assertFalse(model_free.is_template)


class TestAdminRoleModelsAndEngineCentricRouting(unittest.TestCase):
    """Schéma admin engine_role_models, effective_role_models et routage engine-centric."""

    def test_normalize_admin_models_config_engine_role_models_and_migration(self) -> None:
        raw_strict = {
            "enabled_engines": ["gemini-aistudio", "gemini-codeassist", "microsoft-edgetts"],
            "engine_role_models": {
                "gemini-aistudio": {
                    "MODEL_ZEPHYR": "gemini-3.5-flash-lite",
                    "MODEL_APOLLO": "gemini-helium",
                    "MODEL_ATHENA": "gemini-nano-banana-3",  # rôle incompatible -> rejeté
                    "MODEL_PEITHO": "gemini-helium",  # moteur sans ROLE_TTS -> rejeté
                    "MODEL_DIONYSOS": "unknown-model",  # modèle inconnu -> rejeté
                },
                "unknown-engine": {"MODEL_ZEPHYR": "gemini-3.5-flash-lite"},
            },
        }
        norm = normalize_admin_models_config(raw_strict)
        self.assertEqual(
            norm["engine_role_models"],
            {"gemini-aistudio": {"MODEL_ZEPHYR": "gemini-3.5-flash-lite", "MODEL_APOLLO": "gemini-helium"}},
        )
        self.assertEqual(norm["default_bindings"], {})

        # Migration transparente depuis default_bindings quand engine_role_models est absent
        legacy_raw = {
            "enabled_engines": ["gemini-aistudio", "microsoft-edgetts"],
            "default_bindings": {
                "CHAT_ENGINE": {"engine_id": "gemini-aistudio"},
                "MODEL_APOLLO": {"engine_id": "gemini-aistudio", "tech_model_id": "gemini-4-neon"},
                "MODEL_PEITHO": {"engine_id": "gemini-aistudio", "tech_model_id": "gemini-helium"},  # invalide -> ignoré
            },
        }
        migrated = normalize_admin_models_config(legacy_raw)
        self.assertEqual(migrated["engine_role_models"], {"gemini-aistudio": {"MODEL_APOLLO": "gemini-4-neon"}})
        self.assertEqual(migrated["default_bindings"], {})

    def test_apply_admin_overrides_to_engine_dict_effective_role_models(self) -> None:
        base_dict = get_engine_spec("gemini-aistudio").to_public_dict()
        snapshot = copy.deepcopy(base_dict)

        admin_cfg = {
            "enabled_engines": ["gemini-aistudio"],
            "model_overrides": {
                "gemini-aistudio": {
                    "gemini-3.5-flash-lite": {"enabled": False},  # désactive le défaut de ZEPHYR et DIONYSOS
                }
            },
            "engine_role_models": {
                "gemini-aistudio": {
                    "MODEL_APOLLO": "gemini-4-neon",  # surcharge admin prioritaire
                }
            },
        }
        enriched = apply_admin_overrides_to_engine_dict(base_dict, admin_cfg)
        self.assertEqual(base_dict, snapshot)  # aucune mutation
        eff = enriched["effective_role_models"]
        self.assertEqual(eff["MODEL_APOLLO"], "gemini-4-neon")
        self.assertEqual(eff["MODEL_ATHENA"], "gemini-4-carbon")  # défaut moteur conservé
        self.assertNotEqual(eff["MODEL_ZEPHYR"], "gemini-3.5-flash-lite")  # fallback car désactivé
        self.assertIn("chat", enriched["models"][eff["MODEL_ZEPHYR"]]["roles"])

    def test_apply_admin_overrides_default_thinking_level(self) -> None:
        engine_spec = get_engine_spec("gemini-aistudio")
        model_spec = engine_spec.models["gemini-helium"]
        assert model_spec.thinking is not None
        orig_default = model_spec.thinking.default_level
        supported = model_spec.thinking.to_public_dict()["supported_levels"]
        valid_override = next(lvl for lvl in supported if lvl != orig_default)
        invalid_override = "nonexistent-level"

        cfg_valid = {
            "enabled_engines": ["gemini-aistudio"],
            "model_overrides": {"gemini-aistudio": {"gemini-helium": {"default_thinking_level": valid_override}}},
        }
        cfg_invalid = {
            "enabled_engines": ["gemini-aistudio"],
            "model_overrides": {"gemini-aistudio": {"gemini-helium": {"default_thinking_level": invalid_override}}},
        }

        updated_spec = apply_admin_overrides_to_model_spec(model_spec, "gemini-aistudio", cfg_valid)
        self.assertIsNotNone(updated_spec.thinking)
        self.assertEqual(updated_spec.thinking.default_level, valid_override)
        self.assertEqual(model_spec.thinking.default_level, orig_default)

        ignored_spec = apply_admin_overrides_to_model_spec(model_spec, "gemini-aistudio", cfg_invalid)
        self.assertEqual(ignored_spec.thinking.default_level, orig_default)

        base_dict = engine_spec.to_public_dict()
        enriched_valid = apply_admin_overrides_to_engine_dict(base_dict, cfg_valid)
        self.assertEqual(enriched_valid["models"]["gemini-helium"]["thinking"]["default_level"], valid_override)
        self.assertEqual(base_dict["models"]["gemini-helium"]["thinking"]["default_level"], orig_default)

        enriched_invalid = apply_admin_overrides_to_engine_dict(base_dict, cfg_invalid)
        self.assertEqual(enriched_invalid["models"]["gemini-helium"]["thinking"]["default_level"], orig_default)

    def test_router_engine_centric_inheritance_sealed_and_admin_role_models(self) -> None:
        router = EchoEngineRouter()
        admin_cfg = {
            "enabled_engines": ["gemini-aistudio", "gemini-codeassist", "microsoft-edgetts"],
            "model_overrides": {},
            "engine_role_models": {
                "gemini-aistudio": {"MODEL_APOLLO": "gemini-4-neon"},
                "gemini-codeassist": {"MODEL_DIONYSOS": "gemini-helium-high"},
            },
        }

        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_lot1_router"
            user_bindings = {
                "CHAT_ENGINE": {"engine_id": "gemini-aistudio"},
                "MODEL_APOLLO": {"engine_id": "gemini-aistudio", "tech_model_id": "gemini-4-carbon"},
                "MODEL_DIONYSOS": {"engine_id": "gemini-codeassist", "tech_model_id": "gemini-4-carbon-high"},
                "MODEL_HERMES": {"engine_id": "gemini-codeassist"},
                "MODEL_HEPHAESTUS": {"engine_id": "gemini-codeassist"},
            }
            # 1. En Panthéon v2 per_user, le choix utilisateur tech_model_id est respecté (Option 2)
            eng_apollo, mod_apollo, _ = router.resolve_binding(
                uid, "MODEL_APOLLO", bindings_override=user_bindings, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertEqual(eng_apollo.spec.engine_id, "gemini-aistudio")
            self.assertEqual(mod_apollo.id, "gemini-4-carbon")

            # 2. Chaque slot Panthéon résout son propre moteur sans verrou CHAT_ENGINE
            eng_dionysos, mod_dionysos, _ = router.resolve_binding(
                uid, "MODEL_DIONYSOS", bindings_override=user_bindings, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertEqual(eng_dionysos.spec.engine_id, "gemini-codeassist")
            self.assertEqual(mod_dionysos.id, "gemini-4-carbon-high")

            for key in ("MODEL_HERMES", "MODEL_HEPHAESTUS"):
                eng, _, _ = router.resolve_binding(
                    uid, key, bindings_override=user_bindings, admin_config_override=admin_cfg, users_root=tmp
                )
                self.assertEqual(eng.spec.engine_id, "gemini-codeassist")

            # 3. Défaut admin MODEL_PEITHO sur microsoft-edgetts
            eng_tts, mod_tts, _ = router.resolve_binding(
                uid, "MODEL_PEITHO", bindings_override=user_bindings, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertEqual(eng_tts.spec.engine_id, "microsoft-edgetts")
            self.assertEqual(mod_tts.id, "edge-tts")

            # 4. Compatibilité benchmarks : sealed_engine_id_override explicite
            eng_d_ov, mod_d_ov, _ = router.resolve_binding(
                uid, "MODEL_DIONYSOS", bindings_override=user_bindings, admin_config_override=admin_cfg,
                users_root=tmp, sealed_engine_id_override="gemini-codeassist",
            )
            self.assertEqual(eng_d_ov.spec.engine_id, "gemini-codeassist")
            self.assertEqual(mod_d_ov.id, "gemini-4-carbon-high")

            eng_img, _, _ = router.resolve_binding(
                uid, "MODEL_HEPHAESTUS", bindings_override=user_bindings, admin_config_override=admin_cfg,
                users_root=tmp, sealed_engine_id_override="gemini-codeassist",
            )
            self.assertEqual(eng_img.spec.engine_id, "gemini-codeassist")


class TestContextWindowAndPerEngineOptions(unittest.IsolatedAsyncioTestCase):
    """Tests SSOT context_window, concurrency_override et options ENGINE_OPTIONS:<engine_id>."""

    def test_base_resolve_effective_model_spec_clamping(self) -> None:
        engine = get_engine("gemini-aistudio")
        base_spec = engine.spec.models["gemini-helium"]
        self.assertEqual(base_spec.max_input_tokens, 1_048_576)

        for raw in (0, None, True, False, "invalide", -500):
            eff = engine.resolve_effective_model_spec("u1", base_spec, {"context_window": raw})
            self.assertEqual(eff.max_input_tokens, base_spec.max_input_tokens)

        self.assertEqual(
            engine.resolve_effective_model_spec("u1", base_spec, {"context_window": 4096}).max_input_tokens,
            8192,
        )
        self.assertEqual(
            engine.resolve_effective_model_spec("u1", base_spec, {"context_window": 65536}).max_input_tokens,
            65536,
        )
        self.assertEqual(
            engine.resolve_effective_model_spec("u1", base_spec, {"context_window": 2_000_000}).max_input_tokens,
            base_spec.max_input_tokens,
        )

    async def test_scheduler_concurrency_override_distinct_primitives(self) -> None:
        scheduler = EngineScheduler()
        spec = get_engine_spec("ollama-client")
        serial = ConcurrencySpec(mode="serial_pipe", max_inflight=1, min_spacing_ms=0)
        parallel = ConcurrencySpec(mode="parallel", max_inflight=3, min_spacing_ms=0)
        loop = asyncio.get_running_loop()

        prim_default = scheduler._get_primitive(loop, "u1", spec)
        prim_serial = scheduler._get_primitive(loop, "u1", spec, concurrency_override=serial)
        prim_parallel = scheduler._get_primitive(loop, "u1", spec, concurrency_override=parallel)
        self.assertIs(prim_default, prim_serial)
        self.assertIsNot(prim_serial, prim_parallel)
        self.assertIsInstance(prim_serial, _PrioritySerialPipe)
        self.assertIsInstance(prim_parallel, asyncio.Semaphore)

        async with scheduler.slot("u1", spec, concurrency_override=parallel):
            pass

    def test_router_per_engine_options_priority_and_sealed_isolation(self) -> None:
        router = EchoEngineRouter()
        admin_cfg = normalize_admin_models_config(
            {"enabled_engines": ["gemini-codeassist", "gemini-aistudio", "ollama-client", "microsoft-edgetts"]}
        )
        with tempfile.TemporaryDirectory() as tmp:
            uid = "u_opts_isolation"

            # 1. Priorité ENGINE_OPTIONS:<eid> sur CHAT_ENGINE.options
            b_prio = {
                "CHAT_ENGINE": {"engine_id": "gemini-codeassist", "options": {"enable_paid_credits": False, "context_window": 16384}},
                f"{ENGINE_OPTIONS_KEY_PREFIX}gemini-codeassist": {"engine_id": "gemini-codeassist", "options": {"enable_paid_credits": True, "context_window": 65536}},
            }
            eng, mod, opts = router.resolve_binding(
                uid, "MODEL_APOLLO", bindings_override=b_prio, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertEqual(eng.spec.engine_id, "gemini-codeassist")
            self.assertTrue(opts.get("enable_paid_credits"))
            self.assertEqual(opts.get("context_window"), 65536)
            self.assertEqual(mod.max_input_tokens, 65536)

            # 2. Rétrocompatibilité CHAT_ENGINE.options si ENGINE_OPTIONS:<eid> absent et engine_id identique
            b_legacy = {
                "CHAT_ENGINE": {"engine_id": "gemini-codeassist", "options": {"enable_paid_credits": True}},
            }
            _, _, opts_legacy = router.resolve_binding(
                uid, "MODEL_APOLLO", bindings_override=b_legacy, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertTrue(opts_legacy.get("enable_paid_credits"))

            # 3. Isolation d'un slot ollama-client vs CHAT_ENGINE=gemini-codeassist (Panthéon v2)
            b_isolated = {
                "CHAT_ENGINE": {"engine_id": "gemini-codeassist", "options": {"enable_paid_credits": True, "context_window": 131072}},
                "MODEL_ZEPHYR": {"engine_id": "ollama-client", "tech_model_id": "qwen3:8b", "options": {"context_window": 16384}},
                f"{ENGINE_OPTIONS_KEY_PREFIX}gemini-codeassist": {"engine_id": "gemini-codeassist", "options": {"enable_paid_credits": True}},
                f"{ENGINE_OPTIONS_KEY_PREFIX}ollama-client": {"engine_id": "ollama-client", "options": {"keep_alive": "10m"}},
            }
            eng_ol, mod_ol, opts_ol = router.resolve_binding(
                uid, "MODEL_ZEPHYR", bindings_override=b_isolated, admin_config_override=admin_cfg, users_root=tmp
            )
            self.assertEqual(eng_ol.spec.engine_id, "ollama-client")
            self.assertEqual(mod_ol.id, "qwen3:8b")
            self.assertEqual(opts_ol.get("keep_alive"), "10m")
            self.assertNotIn("enable_paid_credits", opts_ol)
            self.assertEqual(mod_ol.max_input_tokens, 16384)


class TestGemini4ThoughtSignatureBoundary(unittest.TestCase):
    """Tests de frontière sur la sentinelle thoughtSignature Gemini 4 et l'agnosticité BaseEngine."""

    def test_ollama_fc_single_and_parallel_gets_fallback_on_first_only_immutable(self) -> None:
        self.assertEqual(GEMINI_FALLBACK_MAGIC_SIGNATURE, "skip_thought_signature_validator")
        for role in ("model", "assistant"):
            raw_contents = [
                {"role": "user", "parts": [{"text": "Lance deux outils"}]},
                {
                    "role": role,
                    "parts": [
                        {"functionCall": {"name": "tool_a", "args": {"x": 1}}},
                        {"functionCall": {"name": "tool_b", "args": {"y": 2}}},
                    ],
                },
            ]
            snapshot = copy.deepcopy(raw_contents)
            out = normalize_contents_for_gemini(raw_contents)
            self.assertEqual(raw_contents, snapshot)
            fc_parts = out[1]["parts"]
            self.assertEqual(fc_parts[0].get("thoughtSignature"), GEMINI_FALLBACK_MAGIC_SIGNATURE)
            self.assertNotIn("thoughtSignature", fc_parts[1])

    def test_real_signature_preserved_on_first_fc(self) -> None:
        parts = [
            {"functionCall": {"name": "tool_a", "args": {}}, "thoughtSignature": "real-sig-1"},
            {"functionCall": {"name": "tool_b", "args": {}}},
        ]
        ensured = ensure_model_parts_continuity(parts)
        self.assertIs(ensured, parts)
        self.assertEqual(ensured[0].get("thoughtSignature"), "real-sig-1")
        self.assertNotIn("thoughtSignature", ensured[1])

        raw_contents = [{"role": "model", "parts": copy.deepcopy(parts)}]
        norm = normalize_contents_for_gemini(raw_contents)
        self.assertEqual(norm[0]["parts"][0].get("thoughtSignature"), "real-sig-1")
        self.assertNotIn("thoughtSignature", norm[0]["parts"][1])

    def test_text_only_without_sig_unchanged_and_thought_filtered(self) -> None:
        raw_contents = [
            {
                "role": "model",
                "parts": [
                    {"text": "internal", "thought": True},
                    {"text": "Réponse finale"},
                ],
            }
        ]
        out = normalize_contents_for_gemini(raw_contents)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["parts"], [{"text": "Réponse finale"}])
        self.assertNotIn("thoughtSignature", out[0]["parts"][0])

    def test_mixed_multiturn_history_gemini_and_ollama(self) -> None:
        raw_contents = [
            {"role": "user", "parts": [{"text": "Tour 1"}]},
            {"role": "model", "parts": [{"functionCall": {"name": "g_tool", "args": {}}, "thoughtSignature": "gem-sig-1"}]},
            {"role": "user", "parts": [{"functionResponse": {"name": "g_tool", "response": {"ok": True}}}]},
            {
                "role": "model",
                "parts": [
                    {"functionCall": {"name": "ol_tool_1", "args": {}}},
                    {"functionCall": {"name": "ol_tool_2", "args": {}}},
                ],
            },
            {"role": "user", "parts": [{"functionResponse": {"name": "ol_tool_1", "response": {"ok": True}}}]},
            {"role": "model", "parts": [{"text": "Synthèse Ollama"}]},
            {"role": "user", "parts": [{"text": "Merci"}]},
        ]
        out = normalize_contents_for_gemini(raw_contents)
        self.assertEqual(out[1]["parts"][0].get("thoughtSignature"), "gem-sig-1")
        self.assertEqual(out[3]["parts"][0].get("thoughtSignature"), GEMINI_FALLBACK_MAGIC_SIGNATURE)
        self.assertNotIn("thoughtSignature", out[3]["parts"][1])
        self.assertNotIn("thoughtSignature", out[5]["parts"][0])

    def test_rehydrate_primary_sig_without_fc_targets_last_dict_part(self) -> None:
        out = rehydrate_parts_signatures([{"text": "a"}, {"text": "b"}], {"primary_sig": "sig-last"})
        self.assertNotIn("thoughtSignature", out[0])
        self.assertEqual(out[-1].get("thoughtSignature"), "sig-last")

    def test_base_engine_hydrate_turn_continuity_has_no_fallback_param(self) -> None:
        self.assertNotIn("use_fallback_on_fc", inspect.signature(BaseEngine.hydrate_turn_continuity).parameters)
        self.assertNotIn("use_fallback_on_fc", inspect.signature(BaseEngine.hydrate_thread_step_continuity).parameters)


class TestEchoAudioTtsOptionsPriority(unittest.IsolatedAsyncioTestCase):
    """Priorité body > options legacy > caps.default_* et endpoint /tts/capabilities."""

    async def test_tts_body_priority_and_stream_media_type(self) -> None:
        from engines.tts_specs import TtsAudioStream, TtsCapabilitiesSpec, TtsRangeSpec

        class _FakeRequest:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            async def json(self) -> dict:
                return self._payload

        async def _consume(resp) -> bytes:
            chunks: list[bytes] = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
            return b"".join(chunks)

        captured_calls: list[dict] = []
        caps = TtsCapabilitiesSpec(
            output_mime="audio/wav",
            supports_voice=True,
            voice_mode="enum",
            default_voice="cap-voice",
            speed=TtsRangeSpec(0.5, 2.0, 0.05, 1.1, "x"),
            pitch=TtsRangeSpec(-50, 50, 1, -3, "Hz"),
        )

        def _make_fake_router(resolved_options: dict):
            class _FakeEngine:
                spec = SimpleNamespace(engine_id="fake-tts", label="Fake TTS")

                def get_tts_capabilities(self, model_spec):
                    return model_spec.tts

            class _FakeRouter:
                def resolve_binding(self, user_id: str, logical_model_key: str):
                    self.resolved = (user_id, logical_model_key)
                    return _FakeEngine(), SimpleNamespace(id="fake-model", tts=caps, role_params={}), resolved_options

                async def synthesize_tts_stream(self, user_id: str, text: str, **kwargs):
                    captured_calls.append({"user_id": user_id, "text": text, **kwargs})

                    async def _gen():
                        yield b"audio-bytes"

                    return TtsAudioStream(chunks=_gen(), media_type="audio/wav", voice=str(kwargs.get("voice") or ""))

                async def list_tts_voices(self, user_id: str, logical_model_key: str = "MODEL_PEITHO", **kwargs):
                    _ = (user_id, logical_model_key, kwargs)
                    return [{"id": "cap-voice", "name": "Cap", "locale": "fr-FR", "gender": "female", "multilingual": False}]

            return _FakeRouter

        body = {"input": "Bonjour", "voice": "body-voice", "pitch": "-2Hz", "speed": 1.25}
        with mock.patch.object(echo_audio, "resolve_user_id", mock.AsyncMock(return_value="u-tts-1")):
            # 1. body prime sur options legacy et caps.default_*
            with mock.patch.object(
                echo_audio,
                "EchoEngineRouter",
                _make_fake_router({"voice": "opt-voice", "pitch": "+5Hz", "speed": 1.5}),
            ):
                resp = await echo_audio.text_to_speech(_FakeRequest(body))
                self.assertEqual(await _consume(resp), b"audio-bytes")
                self.assertEqual(resp.media_type, "audio/wav")
            self.assertEqual(captured_calls[-1]["voice"], "body-voice")
            self.assertEqual(captured_calls[-1]["pitch"], "-2Hz")
            self.assertEqual(captured_calls[-1]["speed"], 1.25)

            # 2. options legacy priment si body omet voice/pitch/speed
            with mock.patch.object(
                echo_audio,
                "EchoEngineRouter",
                _make_fake_router({"voice": "opt-voice", "pitch": "+5Hz", "speed": 1.5}),
            ):
                resp_opt = await echo_audio.text_to_speech(_FakeRequest({"input": "Bonjour"}))
                self.assertEqual(await _consume(resp_opt), b"audio-bytes")
            self.assertEqual(captured_calls[-1]["voice"], "opt-voice")
            self.assertEqual(captured_calls[-1]["pitch"], "+5Hz")
            self.assertEqual(captured_calls[-1]["speed"], 1.5)

            # 3. Repli sur caps.default_* si body et options sont vides
            with mock.patch.object(echo_audio, "EchoEngineRouter", _make_fake_router({})):
                resp_cap = await echo_audio.text_to_speech(_FakeRequest({"input": "Bonjour"}))
                self.assertEqual(await _consume(resp_cap), b"audio-bytes")
                caps_resp = await echo_audio.get_tts_capabilities(_FakeRequest({}))
            self.assertEqual(captured_calls[-1]["voice"], "cap-voice")
            self.assertEqual(captured_calls[-1]["pitch"], "-3Hz")
            self.assertEqual(captured_calls[-1]["speed"], 1.1)
            caps_json = json.loads(caps_resp.body.decode("utf-8"))
            self.assertTrue(caps_json["available"])
            self.assertEqual(caps_json["engine_id"], "fake-tts")
            self.assertEqual(caps_json["capabilities"]["output_mime"], "audio/wav")
            self.assertEqual(caps_json["voices"][0]["gender"], "female")

            # 4. Unavailable -> HTTP 200 avec available=False
            from engines.specs import EngineRoleUnavailableError

            class _UnavailableRouter:
                def resolve_binding(self, user_id: str, logical_model_key: str):
                    raise EngineRoleUnavailableError("MODEL_PEITHO", "tts", "")

            with mock.patch.object(echo_audio, "EchoEngineRouter", _UnavailableRouter):
                unavail_resp = await echo_audio.get_tts_capabilities(_FakeRequest({}))
            self.assertEqual(unavail_resp.status_code, 200)
            unavail_json = json.loads(unavail_resp.body.decode("utf-8"))
            self.assertFalse(unavail_json["available"])
            self.assertIsNone(unavail_json["capabilities"])
            self.assertEqual(unavail_json["voices"], [])


class TestTtsNormalizedAbstraction(unittest.IsolatedAsyncioTestCase):
    """Tests unitaires pour l'abstraction TTS normalisée et Edge TTS dynamique."""

    def test_sort_tts_voices_multilingual_echo_locales_and_female_first(self) -> None:
        from engines.tts_specs import TtsVoiceSpec, clamp_tts_speed, normalize_tts_pitch_hz, sort_tts_voices

        raw = [
            {"id": "zh-CN-YunxiNeural", "name": "Yunxi", "locale": "zh-CN", "gender": "Male", "multilingual": False},
            {"id": "zh-CN-XiaoxiaoNeural", "name": "Xiaoxiao", "locale": "zh-CN", "gender": "Female", "multilingual": False},
            {"id": "fr-FR-YvesNeural", "name": "Yves", "locale": "fr-FR", "gender": "Male"},
            {"id": "fr-FR-YvetteNeural", "name": "Yvette", "locale": "fr-FR", "gender": "Female"},
            {"id": "en-US-AndrewMultilingualNeural", "name": "Andrew", "locale": "en-US", "gender": "Male"},
            TtsVoiceSpec("en-US-AvaMultilingualNeural", "Ava", "en-US", "female", True),
            {"id": "en-US-AvaMultilingualNeural", "name": "DupAva", "locale": "en-US", "gender": "Female", "multilingual": True},
            {"id": "de-DE-ChristophNeural", "name": "Christoph", "locale": "de-DE", "gender": "Male"},
            {"id": "de-DE-TanjaNeural", "name": "Tanja", "locale": "de-DE", "gender": "Female"},
        ]
        sorted_voices = sort_tts_voices(raw)
        ids = [v["id"] for v in sorted_voices]
        self.assertEqual(
            ids,
            [
                "en-US-AvaMultilingualNeural",
                "en-US-AndrewMultilingualNeural",
                "fr-FR-YvetteNeural",
                "fr-FR-YvesNeural",
                "de-DE-TanjaNeural",
                "de-DE-ChristophNeural",
                "zh-CN-XiaoxiaoNeural",
                "zh-CN-YunxiNeural",
            ],
        )
        self.assertEqual(normalize_tts_pitch_hz(-2), "-2Hz")
        self.assertEqual(normalize_tts_pitch_hz(0), "+0Hz")
        self.assertEqual(normalize_tts_pitch_hz("+120hz"), "+50Hz")
        self.assertEqual(normalize_tts_pitch_hz("invalide", default_hz=-2), "-2Hz")
        self.assertEqual(clamp_tts_speed("99", get_engine_spec("microsoft-edgetts").models["edge-tts"].tts.speed), 2.0)

    def test_all_tts_engines_declare_tts_capabilities_without_voice_custom_option(self) -> None:
        for engine_id, model_id, expected_mime, expected_mode in (
            ("microsoft-edgetts", "edge-tts", "audio/mpeg", "enum"),
            ("openai-compat", "openai-tts", "audio/wav", "enum"),
            ("ollama-client", "ollama-tts", "audio/wav", "freeform"),
        ):
            spec = get_engine_spec(engine_id)
            opt_keys = {o.key for o in spec.custom_options}
            self.assertNotIn("voice", opt_keys, f"voice ne doit plus être dans custom_options de {engine_id}")
            self.assertNotIn("pitch", opt_keys, f"pitch ne doit plus être dans custom_options de {engine_id}")
            tts_caps = spec.models[model_id].tts
            self.assertIsNotNone(tts_caps, f"{engine_id}/{model_id} doit déclarer ModelSpec.tts")
            self.assertEqual(tts_caps.output_mime, expected_mime)
            self.assertEqual(tts_caps.voice_mode, expected_mode)

    async def test_edgetts_cache_ttl_fallback_legacy_migration_and_pitch_retry(self) -> None:
        from engines.microsoft_edgetts.driver import MicrosoftEdgeTtsEngine, resolve_edge_voice

        self.assertEqual(resolve_edge_voice("fr-FR-VivienneMultilingualNeural"), "en-US-AvaMultilingualNeural")
        self.assertEqual(resolve_edge_voice("fr-FR-DeniseNeural"), "en-US-AvaMultilingualNeural")
        self.assertEqual(resolve_edge_voice("fr-FR-RemyMultilingualNeural"), "en-US-AndrewMultilingualNeural")
        self.assertEqual(resolve_edge_voice("fr-FR-HenriNeural"), "en-US-AndrewMultilingualNeural")
        self.assertEqual(resolve_edge_voice(""), "en-US-AvaMultilingualNeural")

        eng = MicrosoftEdgeTtsEngine()
        fake_edge_ok = mock.MagicMock()
        fake_edge_ok.list_voices = mock.AsyncMock(
            return_value=[
                {"ShortName": "fr-FR-YvesNeural", "Locale": "fr-FR", "Gender": "Male", "Status": "GA"},
                {"ShortName": "en-US-AvaMultilingualNeural", "Locale": "en-US", "Gender": "Female", "Status": "GA"},
                {"ShortName": "fr-FR-YvetteNeural", "Locale": "fr-FR", "Gender": "Female", "Status": "GA"},
            ]
        )
        with mock.patch("engines.microsoft_edgetts.driver.edge_tts", fake_edge_ok):
            v1 = await eng.list_tts_voices()
            v2 = await eng.list_tts_voices()
        self.assertEqual(fake_edge_ok.list_voices.await_count, 1)
        self.assertEqual([v["id"] for v in v1], ["en-US-AvaMultilingualNeural", "fr-FR-YvetteNeural", "fr-FR-YvesNeural"])
        self.assertEqual(v1, v2)

        # Erreur réseau sans empoisonner le cache
        eng_err = MicrosoftEdgeTtsEngine()
        fake_edge_err = mock.MagicMock()
        fake_edge_err.list_voices = mock.AsyncMock(side_effect=RuntimeError("network down"))
        with mock.patch("engines.microsoft_edgetts.driver.edge_tts", fake_edge_err):
            fb = await eng_err.list_tts_voices()
            fb2 = await eng_err.list_tts_voices()
        self.assertEqual(fake_edge_err.list_voices.await_count, 2)
        self.assertEqual(fb[0]["id"], "en-US-AvaMultilingualNeural")
        self.assertEqual(len(fb), len(fb2))

        # Retry pitch=+0Hz sur exception avant premier octet émis + migration voix legacy
        calls: list[dict] = []

        class _FakeComm:
            def __init__(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> None:
                calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch})
                self._pitch = pitch

            async def stream(self):
                if self._pitch != "+0Hz":
                    raise RuntimeError("NoAudioReceived")
                yield {"type": "audio", "data": b"OKMP3"}

        fake_synth = mock.MagicMock()
        fake_synth.Communicate = _FakeComm
        with mock.patch("engines.microsoft_edgetts.driver.edge_tts", fake_synth):
            audio = b"".join([c async for c in eng.synthesize_tts("Salut", voice="fr-FR-VivienneMultilingualNeural", speed=1.2, pitch="-4")])
        self.assertEqual(audio, b"OKMP3")
        self.assertEqual(calls[0], {"text": "Salut", "voice": "en-US-AvaMultilingualNeural", "rate": "+20%", "pitch": "-4Hz"})
        self.assertEqual(calls[1], {"text": "Salut", "voice": "en-US-AvaMultilingualNeural", "rate": "+20%", "pitch": "+0Hz"})

    async def test_voice_refresh_ttl_manual_cooldown_and_capabilities_query(self) -> None:
        from engines.microsoft_edgetts.driver import MicrosoftEdgeTtsEngine

        # Déclarations refresh / cache TTL sur les 3 moteurs
        edge_caps = get_engine_spec("microsoft-edgetts").models["edge-tts"].tts
        ollama_caps = get_engine_spec("ollama-client").models["ollama-tts"].tts
        openai_caps = get_engine_spec("openai-compat").models["openai-tts"].tts
        self.assertTrue(edge_caps.supports_voice_refresh)
        self.assertEqual(edge_caps.voice_cache_ttl_default_sec, 21600)
        self.assertEqual(edge_caps.voice_cache_ttl_choices_sec, (3600, 21600, 43200, 86400, 604800, 0))
        self.assertTrue(ollama_caps.supports_voice_refresh)
        self.assertIsNone(ollama_caps.voice_cache_ttl_default_sec)
        self.assertEqual(ollama_caps.voice_cache_ttl_choices_sec, ())
        self.assertFalse(openai_caps.supports_voice_refresh)
        self.assertEqual(openai_caps.voice_cache_ttl_choices_sec, ())

        # Mode manuel uniquement (cache_ttl_sec=0) + cooldown anti-rafale + fallback flag
        eng = MicrosoftEdgeTtsEngine()
        fake_edge = mock.MagicMock()
        fake_edge.list_voices = mock.AsyncMock(
            return_value=[{"ShortName": "en-US-AvaMultilingualNeural", "Locale": "en-US", "Gender": "Female", "Status": "GA"}]
        )
        with mock.patch("engines.microsoft_edgetts.driver.edge_tts", fake_edge):
            await eng.list_tts_voices(cache_ttl_sec=0)
            eng._voices_cache_ts -= 999999.0  # simule cache très ancien
            await eng.list_tts_voices(cache_ttl_sec=0)
            self.assertEqual(fake_edge.list_voices.await_count, 1)
            self.assertFalse(eng.last_voices_from_fallback)

            # refresh=True contourne le cache TTL
            await eng.list_tts_voices(refresh=True, cache_ttl_sec=0)
            self.assertEqual(fake_edge.list_voices.await_count, 2)
            # 2e refresh immédiat absorbé par le cooldown 5s
            await eng.list_tts_voices(refresh=True, cache_ttl_sec=0)
            self.assertEqual(fake_edge.list_voices.await_count, 2)

            # Refresh après expiration du cooldown sur erreur réseau -> conserve cache et marque fallback
            eng._last_refresh_ts -= 10.0
            fake_edge.list_voices = mock.AsyncMock(side_effect=RuntimeError("offline"))
            res_fb = await eng.list_tts_voices(refresh=True)
            self.assertTrue(eng.last_voices_from_fallback)
            self.assertEqual(res_fb[0]["id"], "en-US-AvaMultilingualNeural")

        # Query params refresh / cache_ttl_sec sur /echo/v1/audio/tts/capabilities
        seen: list[dict] = []

        class _FakeReq:
            query_params = {"refresh": "true", "cache_ttl_sec": "3600"}

        class _FakeEngine:
            spec = SimpleNamespace(engine_id="fake-tts", label="Fake TTS")
            last_voices_from_fallback = True

            def get_tts_capabilities(self, model_spec):
                return model_spec.tts

        class _FakeRouter:
            def resolve_binding(self, user_id: str, logical_model_key: str):
                return _FakeEngine(), SimpleNamespace(id="fake-model", tts=edge_caps, role_params={}), {}

            async def list_tts_voices(self, user_id: str, **kwargs):
                seen.append(kwargs)
                return []

        with mock.patch.object(echo_audio, "resolve_user_id", mock.AsyncMock(return_value="u1")), \
             mock.patch.object(echo_audio, "EchoEngineRouter", _FakeRouter):
            resp = await echo_audio.get_tts_capabilities(_FakeReq())
        payload = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(payload["voices_from_fallback"])
        self.assertEqual(seen[-1]["refresh"], True)
        self.assertEqual(seen[-1]["cache_ttl_sec"], 3600)


class TestRegisterEngineAndThinkingLevel(unittest.TestCase):
    """Tests Phase 1 : invalidation cache register_engine et propagation options['thinking_level']."""

    def test_register_engine_same_class_new_spec_invalidates_instance(self) -> None:
        import dataclasses
        import engines as eng_mod

        eid = "test-re-spec-inv"
        base_spec = get_engine_spec("gemini-codeassist")
        spec_v1 = dataclasses.replace(base_spec, engine_id=eid, label="Spec V1")
        spec_v2 = dataclasses.replace(base_spec, engine_id=eid, label="Spec V2")

        class _DummyEngine(BaseEngine):
            pass

        try:
            eng_mod.register_engine(spec_v1, _DummyEngine)
            inst1 = get_engine(eid)
            self.assertEqual(inst1.spec.label, "Spec V1")
            eng_mod.register_engine(spec_v2, _DummyEngine)
            self.assertNotIn(eid, eng_mod._ENGINE_INSTANCES)
            inst2 = get_engine(eid)
            self.assertIsNot(inst1, inst2)
            self.assertEqual(inst2.spec.label, "Spec V2")
        finally:
            eng_mod._ENGINE_SPECS.pop(eid, None)
            eng_mod._ENGINE_CLASSES.pop(eid, None)
            eng_mod._ENGINE_INSTANCES.pop(eid, None)

    def test_resolve_effective_model_spec_applies_thinking_level_without_context_window(self) -> None:
        engine = get_engine("gemini-aistudio")
        model_spec = engine.spec.models["gemini-helium"]
        self.assertIsNotNone(model_spec.thinking)
        eff = engine.resolve_effective_model_spec("u1", model_spec, {"thinking_level": "low"})
        self.assertEqual(eff.thinking.default_level, "low")
        self.assertEqual(eff.max_input_tokens, model_spec.max_input_tokens)
        # Niveau inconnu ignoré
        eff_bad = engine.resolve_effective_model_spec("u1", model_spec, {"thinking_level": "ultra_invalid"})
        self.assertEqual(eff_bad.thinking.default_level, model_spec.thinking.default_level)

    def test_prepare_dispatch_promotes_thinking_level_without_overwriting_explicit(self) -> None:
        router = EchoEngineRouter()
        fake_engine = mock.MagicMock()
        fake_engine.spec = get_engine_spec("gemini-codeassist")
        fake_engine.has_active_credentials.return_value = True
        fake_model = fake_engine.spec.models["gemini-helium-high"]

        with mock.patch.object(
            router,
            "resolve_binding",
            return_value=(fake_engine, fake_model, {"thinking_level": "high"}),
        ):
            _, _, _, kw_promoted = router._prepare_dispatch("u1", "MODEL_APOLLO", {})
            self.assertEqual(kw_promoted["requested_thinking"], "high")

            _, _, _, kw_explicit = router._prepare_dispatch(
                "u1", "MODEL_APOLLO", {"requested_thinking": "low"}
            )
            self.assertEqual(kw_explicit["requested_thinking"], "low")


class TestMaxOutputTokensOptionAndRouting(unittest.TestCase):
    """Tests Lot 1 : option max_output_tokens, résolution statique/dynamique, dispatch et codec Gemini."""

    def test_make_max_output_tokens_option_on_four_engines(self) -> None:
        from engines.specs import ROLE_CHAT, ROLE_DISTILL

        for eid in ("gemini-codeassist", "gemini-aistudio", "ollama-client", "openai-compat"):
            spec = get_engine_spec(eid)
            opt = next((o for o in spec.custom_options if o.key == "max_output_tokens"), None)
            self.assertIsNotNone(opt, f"max_output_tokens missing on {eid}")
            assert opt is not None
            self.assertEqual(opt.kind, "int")
            self.assertEqual(opt.default, 0)
            self.assertEqual(opt.scope, "model")
            self.assertEqual(opt.roles, (ROLE_CHAT, ROLE_DISTILL))
            self.assertEqual(opt.min_value, 0)
            self.assertEqual(opt.step, 256)
            self.assertEqual(opt.low_value_threshold, 4096)
            self.assertEqual(opt.low_value_warning_roles, (ROLE_CHAT,))

    def test_gemini_static_max_output_resolution_and_prepare_dispatch(self) -> None:
        engine = get_engine("gemini-codeassist")
        chat_spec = engine.spec.models["gemini-helium-high"]

        self.assertEqual(engine.resolve_effective_model_spec("u1", chat_spec, {"max_output_tokens": 0}).max_output_tokens, 65536)
        self.assertEqual(engine.resolve_effective_model_spec("u1", chat_spec, {"max_output_tokens": 100}).max_output_tokens, 256)
        self.assertEqual(engine.resolve_effective_model_spec("u1", chat_spec, {"max_output_tokens": 99999}).max_output_tokens, 65536)

        router = EchoEngineRouter()
        fake_engine = mock.MagicMock()
        fake_engine.spec = engine.spec
        fake_engine.has_active_credentials.return_value = True

        with mock.patch.object(
            router, "resolve_binding",
            return_value=(fake_engine, chat_spec, {"max_output_tokens": 0}),
        ):
            _, _, _, kw_auto = router._prepare_dispatch("u1", "MODEL_APOLLO", {})
            self.assertEqual(kw_auto["requested_max_output"], 65536)

        eff_4096 = engine.resolve_effective_model_spec("u1", chat_spec, {"max_output_tokens": 4096})
        with mock.patch.object(
            router, "resolve_binding",
            return_value=(fake_engine, eff_4096, {"max_output_tokens": 4096}),
        ):
            _, _, _, kw_clamped = router._prepare_dispatch("u1", "MODEL_APOLLO", {"requested_max_output": 8192})
            self.assertEqual(kw_clamped["requested_max_output"], 4096)

        img_spec = engine.spec.models["gemini-nano-banana-3"]
        eff_img = engine.resolve_effective_model_spec("u1", img_spec, {"max_output_tokens": 4096})
        self.assertIsNone(eff_img.max_output_tokens)
        cfg_img = build_gemini_generation_config(eff_img, requested_max_output=4096)
        self.assertNotIn("maxOutputTokens", cfg_img)

    def test_admin_config_and_split_options_exclude_max_output_tokens_from_engine(self) -> None:
        from engines.instances import _split_options_by_scope

        spec = get_engine_spec("gemini-codeassist")
        eng_opts, mod_opts = _split_options_by_scope(
            spec, {"enable_paid_credits": True, "max_output_tokens": 4096, "context_window": 32768},
        )
        self.assertEqual(eng_opts, {"enable_paid_credits": True})
        self.assertEqual(mod_opts["max_output_tokens"], 4096)

        norm = normalize_admin_models_config({
            "engine_options": {
                "gemini-codeassist": {"enable_paid_credits": True, "max_output_tokens": 4096},
            },
        })
        self.assertEqual(norm["engine_options"]["gemini-codeassist"], {"enable_paid_credits": True})

    def test_dispatch_distillation_default_and_gemini_generation_config_min(self) -> None:
        from engines.helpers import dispatch_distillation

        self.assertIsNone(inspect.signature(dispatch_distillation).parameters["max_tokens"].default)

        chat_spec = get_engine_spec("gemini-aistudio").models["gemini-helium"]
        cfg = build_gemini_generation_config(
            chat_spec,
            extra_overrides={"maxOutputTokens": 8192},
            requested_max_output=4096,
        )
        self.assertEqual(cfg["maxOutputTokens"], 4096)
        cfg_ov = build_gemini_generation_config(
            chat_spec,
            extra_overrides={"maxOutputTokens": 2048},
            requested_max_output=4096,
        )
        self.assertEqual(cfg_ov["maxOutputTokens"], 2048)


class TestAiStudioFreeformDiscoveryAndTemplates(unittest.IsolatedAsyncioTestCase):
    """Tests ModelSpec.is_template, build_dynamic_model_spec, probe_aistudio_models et cache TTL."""

    def test_is_template_flags_and_public_dict(self) -> None:
        from engines.specs import ModelSpec

        ms_default = ModelSpec(id="m1", label="M1", roles=frozenset({ROLE_CHAT}))
        self.assertFalse(ms_default.is_template)
        self.assertFalse(ms_default.to_public_dict()["is_template"])

        for eid in ("ollama-client", "openai-compat"):
            spec = get_engine_spec(eid)
            self.assertTrue(all(m.is_template for m in spec.models.values()), eid)

        ais_spec = get_engine_spec("gemini-aistudio")
        self.assertEqual(ais_spec.model_selection_mode, "dynamic_freeform")
        self.assertTrue(ais_spec.models["gemini-aistudio-chat"].is_template)
        self.assertTrue(ais_spec.models["gemini-aistudio-image_gen"].is_template)
        known_ids = ("gemini-4-carbon", "gemini-4-neon", "gemini-helium", "gemini-3.5-flash-lite", "gemini-nano-banana-3")
        for kid in known_ids:
            self.assertFalse(ais_spec.models[kid].is_template, kid)

    def test_build_dynamic_model_spec_known_vs_template_clone(self) -> None:
        ais = get_engine("gemini-aistudio")
        known = ais.build_dynamic_model_spec("gemini-4-carbon", ROLE_CHAT)
        self.assertIs(known, ais.spec.models["gemini-4-carbon"])
        self.assertFalse(known.is_template)

        free = ais.build_dynamic_model_spec("gemini-2.5-custom", ROLE_CHAT)
        self.assertEqual(free.id, "gemini-2.5-custom")
        self.assertFalse(free.is_template)
        self.assertEqual(free.thinking.default_level, "")

    async def test_probe_aistudio_models_pagination_filtering_and_cache(self) -> None:
        from engines.gemini_aistudio.discovery import (
            _DISCOVERY_CACHE,
            clear_discovery_cache,
            discover_aistudio_models,
            get_cached_aistudio_model_meta,
            probe_aistudio_models,
        )

        clear_discovery_cache()
        self.addCleanup(clear_discovery_cache)

        class _Resp:
            def __init__(self, status_code: int, payload: dict) -> None:
                self.status_code = status_code
                self._payload = payload

            def json(self) -> dict:
                return self._payload

        seen_urls: list[str] = []

        class _FakeClient:
            async def get(self, url: str, headers=None, timeout=None):
                seen_urls.append(url)
                if "pageToken=tok2" in url:
                    return _Resp(200, {
                        "models": [
                            {"name": "models/gemini-custom-image", "displayName": "Img", "supportedGenerationMethods": ["generateContent"], "inputTokenLimit": 32768},
                            {"name": "models/nano-banana-exp", "displayName": "NB", "supportedGenerationMethods": ["generateContent"]},
                            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["generateContent"]},
                            {"name": "models/aqa", "supportedGenerationMethods": ["generateContent"]},
                        ],
                    })
                return _Resp(200, {
                    "models": [
                        {"name": "models/gemini-2.5-custom", "displayName": "Custom 2.5", "supportedGenerationMethods": ["generateContent"], "inputTokenLimit": 500000, "outputTokenLimit": 16000, "thinking": True},
                        {"name": "models/gemini-transcribe-1", "displayName": "Transcribe", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/imagen-no-gc", "supportedGenerationMethods": ["predict"]},
                    ],
                    "nextPageToken": "tok2",
                })

        ok, err, entries = await probe_aistudio_models("fake-key-p", client=_FakeClient())
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual(len(seen_urls), 2)
        by_id = {e["id"]: e for e in entries}
        self.assertEqual(set(by_id.keys()), {"gemini-2.5-custom", "gemini-transcribe-1", "gemini-custom-image", "nano-banana-exp"})
        self.assertEqual(by_id["gemini-2.5-custom"]["max_input_tokens"], 500000)
        self.assertEqual(by_id["gemini-2.5-custom"]["max_output_tokens"], 16000)
        self.assertIs(by_id["gemini-2.5-custom"]["thinking_supported"], True)
        self.assertIs(by_id["gemini-transcribe-1"]["thinking_supported"], False)
        self.assertIn("image_gen", by_id["gemini-custom-image"]["roles"])
        self.assertIn("image_gen", by_id["nano-banana-exp"]["roles"])

        ais = get_engine("gemini-aistudio")
        with (
            tempfile.TemporaryDirectory() as tmp_disc,
            mock.patch("engines.gemini_aistudio.discovery.resolve_aistudio_keys", return_value=["fake-key-p"]),
            mock.patch("engines.gemini_aistudio.discovery.probe_aistudio_models", new=mock.AsyncMock(return_value=(True, "", entries))),
        ):
            discovered = await discover_aistudio_models(ais.spec, "u_cache", users_root=tmp_disc)
        self.assertEqual(len(discovered), 4)
        disc_by_id = {d["id"]: d for d in discovered}
        self.assertIsNone(disc_by_id["gemini-transcribe-1"]["thinking"])
        self.assertIsNotNone(disc_by_id["gemini-2.5-custom"]["thinking"])
        self.assertIsNotNone(get_cached_aistudio_model_meta("u_cache", "gemini-2.5-custom"))

        # Authoritative=True depuis cache (clampé à 500000), False sur heuristique (non clampé)
        cached_spec = ais.build_dynamic_model_spec("gemini-2.5-custom", ROLE_CHAT)
        self.assertEqual(ais.resolve_effective_model_spec("u_cache", cached_spec, {"context_window": 900000}).max_input_tokens, 500000)

        with mock.patch("echo_pricing.load_pricing_config", return_value={"models_dev_cache": {}}):
            heur_spec = ais.build_dynamic_model_spec("gemini-never-seen", ROLE_CHAT)
            self.assertEqual(ais.resolve_effective_model_spec("u_cache", heur_spec, {"context_window": 2_000_000}).max_input_tokens, 2_000_000)

        with mock.patch("echo_pricing.load_pricing_config", return_value={"models_dev_cache": {"gemini-priced": {"input_per_1m_usd": 1.0, "cached_per_1m_usd": 0.0, "output_per_1m_usd": 2.0, "context_window": 200000, "max_output_tokens": 8192}}}):
            priced_spec = ais.build_dynamic_model_spec("gemini-priced", ROLE_CHAT)
            eff_priced = ais.resolve_effective_model_spec("u_cache", priced_spec, {"context_window": 999999, "max_output_tokens": 99999})
            self.assertEqual(eff_priced.max_input_tokens, 200000)
            self.assertEqual(eff_priced.max_output_tokens, 8192)

        # Expiration TTL
        for k in list(_DISCOVERY_CACHE.keys()):
            _, vals = _DISCOVERY_CACHE[k]
            _DISCOVERY_CACHE[k] = (time.monotonic() - 600.0, vals)
        self.assertIsNone(get_cached_aistudio_model_meta("u_cache", "gemini-2.5-custom"))

    def test_aistudio_discovery_cache_ttl_purge_and_max_entries_eviction(self) -> None:
        from engines.gemini_aistudio import discovery as a_disc

        a_disc.clear_discovery_cache()
        self.addCleanup(a_disc.clear_discovery_cache)
        now = 2000.0
        with mock.patch.object(a_disc, "_DISCOVERY_CACHE_MAX_ENTRIES", 3):
            with a_disc._DISCOVERY_LOCK:
                a_disc._DISCOVERY_CACHE[("u_exp", "k0")] = ((now - 20.0) - a_disc._DISCOVERY_CACHE_TTL_SEC - 1.0, [{"id": "exp"}])
                a_disc._store_discovery_cache(("u1", "k1"), now - 20.0, [{"id": "m1"}])
                self.assertNotIn(("u_exp", "k0"), a_disc._DISCOVERY_CACHE)
                a_disc._store_discovery_cache(("u2", "k2"), now - 10.0, [{"id": "m2"}])
                a_disc._store_discovery_cache(("u3", "k3"), now - 5.0, [{"id": "m3"}])
                a_disc._store_discovery_cache(("u4", "k4"), now, [{"id": "m4"}])
                self.assertEqual(len(a_disc._DISCOVERY_CACHE), 3)
                self.assertNotIn(("u1", "k1"), a_disc._DISCOVERY_CACHE)
                self.assertIn(("u2", "k2"), a_disc._DISCOVERY_CACHE)
                self.assertIn(("u3", "k3"), a_disc._DISCOVERY_CACHE)
                self.assertIn(("u4", "k4"), a_disc._DISCOVERY_CACHE)
                a_disc._store_discovery_cache(("u2", "k2"), now + 1.0, [{"id": "m2-new"}])
                self.assertEqual(len(a_disc._DISCOVERY_CACHE), 3)
                self.assertEqual(a_disc._DISCOVERY_CACHE[("u2", "k2")][1], [{"id": "m2-new"}])


class TestThinkingSpecNoneContract(unittest.TestCase):
    """Vérifie l'ordre canonique avec 'none', le clamp actif et l'absence de réactivation de 'none'."""

    def test_thinking_spec_none_ordering_clamp_and_floor(self) -> None:
        self.assertEqual(THINKING_LEVELS_ORDER[0], "none")
        levels = ["none", "low", "medium", "high"]
        spec = ThinkingSpec(mode="levels", mapping={k: k for k in levels}, default_level="")
        self.assertEqual(spec._clamp_to_supported("minimal", levels), "low")
        self.assertEqual(spec._choose_level(policy="AUTO", boost=False), "low")
        self.assertEqual(spec._choose_level(requested_level="low", policy="CUT"), "low")

        none_spec = ThinkingSpec(mode="levels", mapping={k: k for k in levels}, default_level="none")
        for pol, boost, fb in (
            ("AUTO", True, False),
            ("CUT", False, False),
            ("BOOST", False, False),
            ("MAX", False, False),
            ("AUTO", False, True),
        ):
            self.assertEqual(none_spec._choose_level(policy=pol, boost=boost, is_fallback_cascade=fb), "none")
        self.assertFalse(none_spec.can_auto_boost())

    def test_thinking_spec_choose_effective_level_and_auto_boost(self) -> None:
        levels = ["minimal", "low", "medium", "high", "xhigh"]
        auto_spec = ThinkingSpec(mode="levels", mapping={k: k for k in levels}, default_level="")
        self.assertIsNone(auto_spec.choose_effective_level())
        self.assertIsNone(auto_spec.choose_effective_level(policy="AUTO", boost=False))
        self.assertEqual(auto_spec.choose_effective_level(policy="AUTO", boost=True), "high")
        self.assertEqual(auto_spec.choose_effective_level(policy="CUT"), "low")
        self.assertEqual(auto_spec.choose_effective_level(policy="MAX"), "xhigh")
        self.assertEqual(auto_spec.choose_effective_level(is_fallback_cascade=True), "high")
        self.assertTrue(auto_spec.can_auto_boost())

        high_cap_spec = ThinkingSpec(
            mode="levels",
            mapping={"low": "low", "medium": "medium", "high": "high"},
            default_level="high",
        )
        self.assertFalse(high_cap_spec.can_auto_boost())

        none_spec = ThinkingSpec(
            mode="levels",
            mapping={"none": "none", "low": "low", "medium": "medium", "high": "high"},
            default_level="none",
        )
        for pol, boost, fb in (
            ("AUTO", False, False), ("AUTO", True, False), ("CUT", False, False),
            ("BOOST", False, False), ("MAX", False, False), ("AUTO", False, True),
        ):
            self.assertEqual(none_spec.choose_effective_level(policy=pol, boost=boost, is_fallback_cascade=fb), "none")
        self.assertFalse(none_spec.can_auto_boost())

        ai_template = get_engine_spec("gemini-aistudio").models["gemini-aistudio-chat"]
        cfg = build_gemini_generation_config(
            ai_template,
            include_thoughts=True,
            extra_overrides={"thinkingConfig": {"thinkingLevel": "low"}},
        )
        self.assertEqual(cfg.get("thinkingConfig"), {"includeThoughts": True})


class TestEnginesLot1FactorizationAndThinkingFacade(unittest.TestCase):
    """Tests Lot 1 : can_boost_thinking, clamp thinking_level, resolve_effective_thinking_label et fix disp_id."""

    def test_router_can_boost_thinking(self) -> None:
        from engines.specs import EngineSpec, ModelSpec, ROLE_CHAT

        router = EchoEngineRouter()
        dummy_spec = EngineSpec(
            engine_id="dummy-boost", label="Dummy", short_name="Dummy",
            roles=frozenset({ROLE_CHAT}), models={}, default_role_models={},
        )
        dummy_eng = SimpleNamespace(spec=dummy_spec)

        def _make_model(levels: list[str], default_lvl: str) -> ModelSpec:
            return ModelSpec(
                id="m1",
                label="M1",
                roles=frozenset({ROLE_CHAT}),
                thinking=ThinkingSpec(mode="levels", mapping={k: k for k in levels}, default_level=default_lvl),
            )

        cases = (
            (_make_model(["low", "medium", "high"], "medium"), True),
            (_make_model(["low", "medium", "high"], "high"), False),
            (_make_model(["minimal", "low", "medium", "high", "xhigh"], "xhigh"), False),
            (_make_model(["none", "low", "medium", "high"], "none"), False),
            (ModelSpec(id="m_no_t", label="NoT", roles=frozenset({ROLE_CHAT}), thinking=None), False),
        )
        for m_spec, expected in cases:
            with mock.patch.object(router, "resolve_binding", return_value=(dummy_eng, m_spec, {})):
                self.assertEqual(router.can_boost_thinking("u1", "MODEL_APOLLO"), expected)

    def test_base_resolve_effective_model_spec_clamps_removed_thinking_level(self) -> None:
        from engines.base import BaseEngine
        from engines.specs import EngineSpec, ModelSpec, ROLE_CHAT

        eng = BaseEngine(EngineSpec(
            engine_id="dummy-clamp", label="Dummy", short_name="Dummy",
            roles=frozenset({ROLE_CHAT}), models={}, default_role_models={},
        ))
        sup = ["low", "high"]
        restricted = ThinkingSpec(mode="levels", mapping={k: k for k in sup}, default_level="low")
        m_spec = ModelSpec(id="m1", label="M1", roles=frozenset({ROLE_CHAT}), thinking=restricted)

        eff_min = eng.resolve_effective_model_spec("u1", m_spec, {"thinking_level": "minimal"})
        self.assertEqual(eff_min.thinking.default_level, restricted._clamp_to_supported("minimal", sup))

        eff_med = eng.resolve_effective_model_spec("u1", m_spec, {"thinking_level": "medium"})
        self.assertEqual(eff_med.thinking.default_level, restricted._clamp_to_supported("medium", sup))

    def test_resolve_effective_thinking_label(self) -> None:
        from engines import resolve_effective_thinking_label
        from engines.specs import EngineSpec, ModelSpec, ROLE_CHAT

        router = EchoEngineRouter()
        dummy_spec = EngineSpec(
            engine_id="dummy-lbl", label="Dummy", short_name="Dummy",
            roles=frozenset({ROLE_CHAT}), models={}, default_role_models={},
        )
        dummy_eng = SimpleNamespace(spec=dummy_spec)
        auto_model = ModelSpec(
            id="m1",
            label="M1",
            roles=frozenset({ROLE_CHAT}),
            thinking=ThinkingSpec(
                mode="levels",
                mapping={k: k for k in ("minimal", "low", "medium", "high", "xhigh")},
                default_level="",
            ),
        )
        no_think_model = ModelSpec(id="m2", label="M2", roles=frozenset({ROLE_CHAT}), thinking=None)

        with mock.patch.object(router, "resolve_binding", return_value=(dummy_eng, auto_model, {})):
            self.assertEqual(resolve_effective_thinking_label(router, "u1", "MODEL_APOLLO"), "auto")
            self.assertEqual(
                resolve_effective_thinking_label(router, "u1", "MODEL_APOLLO", thinking_level_override="low"),
                "low",
            )
            self.assertEqual(
                resolve_effective_thinking_label(router, "u1", "MODEL_APOLLO", thinking_policy="AUTO", boost=True),
                "high",
            )
            self.assertEqual(
                resolve_effective_thinking_label(router, "u1", "MODEL_APOLLO", is_fallback=True),
                "high",
            )

        with mock.patch.object(router, "resolve_binding", return_value=(dummy_eng, no_think_model, {})):
            self.assertEqual(resolve_effective_thinking_label(router, "u1", "MODEL_APOLLO"), "")

    def test_format_model_status_display_codeassist_pantheon_override(self) -> None:
        from engines import format_model_status_display

        router = EchoEngineRouter()
        ca_eng = get_engine("gemini-codeassist")
        carbon_spec = ca_eng.spec.models["gemini-4-carbon-high"]
        with mock.patch.object(router, "resolve_binding", return_value=(ca_eng, carbon_spec, {})):
            display = format_model_status_display(router, "u1", "MODEL_ZEPHYR")
        self.assertIn("gemini-4-carbon", display)
        self.assertNotIn("gemini-3.5-flash-lite", display)


if __name__ == "__main__":
    unittest.main()
