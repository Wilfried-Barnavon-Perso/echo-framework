# -*- coding: utf-8 -*-
"""Tests unitaires de durcissement anti-HTTP 400 pour les sous-agents et le client Gemini."""

from __future__ import annotations

import asyncio
import copy
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_browser_lib  # noqa: E402
import echo_desktop_lib  # noqa: E402
import echo_subagent_hub  # noqa: E402
from echo_constants import (  # noqa: E402
    DESKTOP_PRUNE_KEEP_TAIL_MESSAGES,
    ECHO_SUBAGENT_PRUNE_KEEP_TAIL_MESSAGES,
    MODEL_ATHENA,
)
from echo_core import prune_inline_media_history, smart_truncate_history  # noqa: E402
from echo_http import FatalAPIError  # noqa: E402
from echo_subagent_hub import EchoAgentRunner, _append_or_merge_user_turn  # noqa: E402
from engines import EchoEngineRouter  # noqa: E402
from engines._gemini_shared import GeminiPromptBlockedError  # noqa: E402
from engines.gemini_aistudio import driver as aistudio_driver  # noqa: E402
from engines.gemini_aistudio.driver import GeminiAiStudioEngine  # noqa: E402
from engines.gemini_codeassist import driver as ca_driver  # noqa: E402
from engines.gemini_codeassist.driver import GeminiCodeAssistEngine  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeState:
    """État mémoire minimal compatible avec EchoAgentRunner.run_slice et _append_or_merge_user_turn."""

    def __init__(self) -> None:
        self.chat_id = "chat_prune"
        self.settings: dict = {}
        self.session_settings: dict = {}
        self.steps: list = []

    def get_setting(self, key: str, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key: str, value) -> None:
        self.settings[key] = value

    def get_session_setting(self, key: str, default=None):
        return self.session_settings.get(key, default)

    def save_session_setting(self, key: str, value) -> None:
        self.session_settings[key] = value

    def set_session_setting(self, key: str, value) -> None:
        self.session_settings[key] = value

    def delete_session_setting(self, key: str) -> None:
        self.session_settings.pop(key, None)

    def save_thread_step(
        self,
        sid: str,
        chat_id,
        role_id: str,
        step_index: int,
        role: str,
        parts: list,
        thought_sig=None,
    ) -> None:
        self.steps.append((sid, chat_id, role_id, step_index, role, copy.deepcopy(parts)))


class _FakeDispatcher:
    """Dispatcher minimal pour piloter un tour unique dans EchoAgentRunner.run_slice."""

    def get_tool_declarations(self) -> list:
        return []

    def get_thinking_override(self, is_slice_exhausted: bool, last_fn_name: str):
        return None

    async def on_before_slice(self) -> None:
        return None

    async def on_after_slice(self, final_status: str) -> None:
        return None

    async def on_cleanup(self) -> None:
        return None

    def get_telemetry_metadata(self) -> dict:
        return {}


class TestPruneInlineMediaHistory(unittest.TestCase):
    def test_ssot_constant_aliasing(self):
        self.assertEqual(ECHO_SUBAGENT_PRUNE_KEEP_TAIL_MESSAGES, 4)
        self.assertEqual(DESKTOP_PRUNE_KEEP_TAIL_MESSAGES, ECHO_SUBAGENT_PRUNE_KEEP_TAIL_MESSAGES)

    def test_keep_tail_and_empty_parts_placeholder_and_preservation(self):
        history = [
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": "img0"}}]},
            {
                "role": "user",
                "parts": [
                    {"text": "Conserve ce texte"},
                    {"inlineData": {"mimeType": "image/jpeg", "data": "img1"}},
                    {"functionResponse": {"name": "click", "response": {"ok": True}}},
                ],
            },
            {"role": "model", "parts": [{"text": "ok 2"}]},
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": "img3"}}]},
            {"role": "model", "parts": [{"text": "ok 4"}]},
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": "img5"}}]},
        ]

        pruned = prune_inline_media_history(history, keep_tail=4)
        self.assertEqual(pruned, 2)

        # Msg 0 : uniquement inlineData -> placeholder non vide
        self.assertEqual(
            history[0]["parts"],
            [{"text": "[Capture multimodale ancienne élaguée]"}],
        )
        # Msg 1 : texte et functionResponse préservés, inlineData retiré
        self.assertEqual(
            history[1]["parts"],
            [
                {"text": "Conserve ce texte"},
                {"functionResponse": {"name": "click", "response": {"ok": True}}},
            ],
        )
        # Msg 3 et 5 dans la fenêtre keep_tail=4 : inlineData préservés
        self.assertTrue(any("inlineData" in p for p in history[3]["parts"]))
        self.assertTrue(any("inlineData" in p for p in history[5]["parts"]))

    def test_skip_tail_prune_leaves_history_untouched(self):
        history = [
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": f"img{i}"}}]}
            for i in range(6)
        ]
        snapshot = copy.deepcopy(history)
        pruned = prune_inline_media_history(history, keep_tail=2, skip_tail_prune=True)
        self.assertEqual(pruned, 0)
        self.assertEqual(history, snapshot)


class TestDesktopAndBrowserPruners(unittest.TestCase):
    def test_prune_desktop_heavy_context_delegates(self):
        history = [
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": f"d{i}"}}]}
            for i in range(6)
        ]
        echo_desktop_lib.prune_desktop_heavy_context(history, keep_tail=3)
        for i in range(3):
            self.assertEqual(history[i]["parts"], [{"text": "[Capture multimodale ancienne élaguée]"}])
        for i in range(3, 6):
            self.assertTrue(any("inlineData" in p for p in history[i]["parts"]))

    def test_prune_browser_heavy_context_delegates_and_truncates_dom(self):
        history = [
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/png", "data": "b0"}}]},
            {
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": "browser_view",
                            "response": {"dom_map": "X" * 200},
                        }
                    },
                    {"text": "Voici les éléments interactifs actuels : " + ("Y" * 200)},
                ],
            },
            {"role": "model", "parts": [{"text": "m2"}]},
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/png", "data": "b3"}}]},
            {"role": "model", "parts": [{"text": "m4"}]},
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/png", "data": "b5"}}]},
        ]

        echo_browser_lib.prune_browser_heavy_context(history, threshold=50, is_zooming=False)
        # Msg 0 : garde-fou parts non vides
        self.assertEqual(history[0]["parts"], [{"text": "[Capture multimodale ancienne élaguée]"}])
        # Msg 1 : DOM/A11y et texte éléments interactifs tronqués
        fr_dom = history[1]["parts"][0]["functionResponse"]["response"]["dom_map"]
        self.assertIn("[TRUNCATED_TO_PREVENT_BLOAT]", fr_dom)
        self.assertIn("[TRUNCATED_TO_PREVENT_BLOAT]", history[1]["parts"][1]["text"])
        # Msg 3 & 5 dans keep_tail=4 : inlineData préservé
        self.assertTrue(any("inlineData" in p for p in history[3]["parts"]))
        self.assertTrue(any("inlineData" in p for p in history[5]["parts"]))

        # Avec is_zooming=True : inlineData ancien préservé
        history_zoom = [
            {"role": "user", "parts": [{"inlineData": {"mimeType": "image/png", "data": f"z{i}"}}]}
            for i in range(6)
        ]
        echo_browser_lib.prune_browser_heavy_context(history_zoom, threshold=50, is_zooming=True)
        for msg in history_zoom:
            self.assertTrue(any("inlineData" in p for p in msg["parts"]))


class TestSmartTruncateHistory(unittest.TestCase):
    def test_no_model_at_head_after_popping_user(self):
        history = [
            {"role": "user", "parts": [{"text": "u0"}]},
            {"role": "model", "parts": [{"text": "m0"}]},
            {"role": "user", "parts": [{"text": "u1"}]},
            {"role": "model", "parts": [{"text": "m1"}]},
        ]
        removed = smart_truncate_history(history, start_index=0)
        self.assertGreater(removed, 0)
        self.assertEqual([m["role"] for m in history], ["user", "model"])
        self.assertEqual(history[0]["parts"][0]["text"], "u1")

    def test_no_model_at_head_when_model_has_function_call_chain(self):
        history = [
            {"role": "user", "parts": [{"text": "u0"}]},
            {"role": "model", "parts": [{"functionCall": {"name": "read", "args": {}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": "read", "response": {"ok": True}}}]},
            {"role": "model", "parts": [{"text": "m_final"}]},
            {"role": "user", "parts": [{"text": "u1"}]},
        ]
        removed = smart_truncate_history(history, start_index=0)
        self.assertGreater(removed, 0)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["role"], "user")
        self.assertEqual(history[0]["parts"][0]["text"], "u1")

    def test_no_consecutive_user_turns_when_popping_middle_model_with_tail(self):
        history = [
            {"role": "user", "parts": [{"text": "u0"}]},
            {"role": "model", "parts": [{"text": "m0"}]},
            {"role": "user", "parts": [{"text": "u1"}]},
            {"role": "model", "parts": [{"text": "m1"}]},
        ]
        removed = smart_truncate_history(history, start_index=1)
        self.assertGreater(removed, 0)
        self.assertEqual([m["role"] for m in history], ["user", "model"])
        self.assertEqual(history[0]["parts"][0]["text"], "u0")
        self.assertEqual(history[1]["parts"][0]["text"], "m1")

    def test_no_consecutive_user_turns_merges_when_last_turn(self):
        history = [
            {"role": "user", "parts": [{"text": "u0"}]},
            {"role": "model", "parts": [{"text": "m0"}]},
            {"role": "user", "parts": [{"text": "u1"}]},
        ]
        removed = smart_truncate_history(history, start_index=1)
        self.assertGreater(removed, 0)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["role"], "user")
        self.assertEqual([p["text"] for p in history[0]["parts"]], ["u0", "u1"])

    def test_function_call_response_atomicity(self):
        history = [
            {"role": "user", "parts": [{"text": "u0"}]},
            {"role": "model", "parts": [{"functionCall": {"name": "t1", "args": {}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": "t1", "response": {"ok": 1}}}]},
            {"role": "model", "parts": [{"text": "done"}]},
        ]
        removed = smart_truncate_history(history, start_index=1)
        self.assertGreater(removed, 0)
        self.assertEqual([m["role"] for m in history], ["user", "model"])
        self.assertEqual(history[1]["parts"][0]["text"], "done")


class TestAppendOrMergeUserTurn(unittest.TestCase):
    def test_merge_into_existing_user_turn_returns_false(self):
        state = _FakeState()
        history = [{"role": "user", "parts": [{"text": "first"}]}]
        added_new = _append_or_merge_user_turn(
            history, state, "sid_1", "chat_1", "generalist", [{"text": "second"}]
        )
        self.assertFalse(added_new)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["parts"], [{"text": "first"}, {"text": "second"}])
        self.assertEqual(len(state.steps), 1)
        self.assertEqual(state.steps[0][3], 0)
        self.assertEqual(state.steps[0][4], "user")
        self.assertEqual(state.steps[0][5], [{"text": "first"}, {"text": "second"}])

    def test_append_after_model_or_empty_returns_true(self):
        state = _FakeState()
        history = []
        added_first = _append_or_merge_user_turn(
            history, state, "sid_1", "chat_1", "generalist", [{"text": "u0"}]
        )
        self.assertTrue(added_first)
        self.assertEqual(len(history), 1)

        history.append({"role": "model", "parts": [{"text": "m0"}]})
        added_second = _append_or_merge_user_turn(
            history, state, "sid_1", "chat_1", "generalist", [{"text": "u1"}]
        )
        self.assertTrue(added_second)
        self.assertEqual(len(history), 3)
        self.assertEqual(history[2], {"role": "user", "parts": [{"text": "u1"}]})
        self.assertEqual(state.steps[-1][3], 2)


class TestRunSlicePreLLMPruning(unittest.TestCase):
    def test_run_slice_prunes_old_inline_data_before_first_call_cascade(self):
        state = _FakeState()
        dispatcher = _FakeDispatcher()
        history = []
        for i in range(10):
            if i % 2 == 0:
                history.append(
                    {"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": f"img_{i}"}}]}
                )
            else:
                history.append(
                    {
                        "role": "model",
                        "parts": [
                            {"text": f"obs_{i}"},
                            {"inlineData": {"mimeType": "image/jpeg", "data": f"img_{i}"}},
                        ],
                    }
                )

        captured_contents = []

        async def _fake_call_cascade(user_id, start_model_key, payload, **kwargs):
            captured_contents.append(copy.deepcopy(payload["contents"]))
            return (
                {"candidates": [{"content": {"parts": [{"text": "Synthèse finale."}]}}]},
                MODEL_ATHENA,
                "gemini-codeassist",
            )

        with mock.patch.object(EchoEngineRouter, "call_cascade", side_effect=_fake_call_cascade):
            res = asyncio.run(
                EchoAgentRunner.run_slice(
                    sid="sid_prune",
                    chat_id="chat_prune",
                    user_id="user_1",
                    role_id="generalist",
                    history=history,
                    state=state,
                    dispatcher=dispatcher,
                    final_system="Système test.",
                    current_model_key=MODEL_ATHENA,
                    slice_max_turns=2,
                    lang="fr",
                )
            )

        self.assertEqual(res["status"]["status"], "success")
        self.assertEqual(len(captured_contents), 1)
        first_payload_contents = captured_contents[0]
        self.assertEqual(len(first_payload_contents), 10)
        # Les 6 premiers messages (indices 0..5) doivent avoir leurs inlineData élagués
        for idx in range(6):
            self.assertFalse(
                any("inlineData" in p for p in first_payload_contents[idx]["parts"]),
                f"inlineData devrait être élagué à l'index {idx}",
            )
            self.assertTrue(len(first_payload_contents[idx]["parts"]) >= 1)
        # Les 4 derniers messages (indices 6..9) doivent conserver leurs inlineData
        for idx in range(6, 10):
            self.assertTrue(
                any("inlineData" in p for p in first_payload_contents[idx]["parts"]),
                f"inlineData devrait être conservé à l'index {idx}",
            )


class TestCallCascadeFatalAPIError(unittest.TestCase):
    def test_call_cascade_aborts_immediately_on_fatal_api_error(self):
        fake_engine = types.SimpleNamespace(
            spec=types.SimpleNamespace(engine_id="gemini-codeassist"),
            call=mock.AsyncMock(side_effect=FatalAPIError("Erreur 400 (Bad Request) - Test")),
        )

        def _fake_prepare(user_id, cand_key, call_kw):
            return fake_engine, types.SimpleNamespace(id=cand_key), None, {}

        with mock.patch.object(EchoEngineRouter, "_prepare_dispatch", side_effect=_fake_prepare):
            with self.assertRaises(FatalAPIError):
                asyncio.run(
                    EchoEngineRouter().call_cascade(
                        "user_1",
                        MODEL_ATHENA,
                        {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
                        lang="fr",
                    )
                )
            self.assertEqual(fake_engine.call.await_count, 1)

    def test_call_cascade_cascades_on_prompt_blocked_error(self):
        calls = []

        async def _fake_call(model_id, payload, user_id, **kwargs):
            calls.append(model_id)
            if len(calls) == 1:
                raise GeminiPromptBlockedError("SAFETY", "Prompt bloqué", "raw safety")
            return {"candidates": [{"content": {"parts": [{"text": "fallback ok"}]}}]}

        fake_engine = types.SimpleNamespace(
            spec=types.SimpleNamespace(engine_id="gemini-codeassist"),
            call=mock.AsyncMock(side_effect=_fake_call),
        )

        def _fake_prepare(user_id, cand_key, call_kw):
            return fake_engine, types.SimpleNamespace(id=cand_key), None, {}

        with mock.patch.object(EchoEngineRouter, "_prepare_dispatch", side_effect=_fake_prepare):
            res, model_used, eng_id = asyncio.run(
                EchoEngineRouter().call_cascade(
                    "user_1",
                    MODEL_ATHENA,
                    {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
                    lang="fr",
                )
            )
        self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "fallback ok")
        self.assertNotEqual(model_used, MODEL_ATHENA)
        self.assertEqual(eng_id, "gemini-codeassist")
        self.assertEqual(len(calls), 2)

    def test_dispatch_subagent_cascade_propagates_gemini_prompt_blocked_error(self):
        fake_engine = types.SimpleNamespace(
            spec=types.SimpleNamespace(engine_id="gemini-codeassist"),
            call=mock.AsyncMock(
                side_effect=GeminiPromptBlockedError("SAFETY", "Prompt bloqué", "raw safety")
            ),
        )

        def _fake_prepare(user_id, cand_key, call_kw):
            return fake_engine, types.SimpleNamespace(id=cand_key), None, {}

        with mock.patch.object(EchoEngineRouter, "_prepare_dispatch", side_effect=_fake_prepare):
            with self.assertRaises(GeminiPromptBlockedError) as ctx:
                asyncio.run(
                    echo_subagent_hub._dispatch_subagent_cascade(
                        "user_1",
                        "chat_1",
                        MODEL_ATHENA,
                        {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
                        lang="fr",
                    )
                )
        self.assertEqual(ctx.exception.block_reason, "SAFETY")
        self.assertEqual(ctx.exception.summary, "Prompt bloqué")
        self.assertEqual(ctx.exception.raw_message, "raw safety")
        self.assertGreaterEqual(fake_engine.call.await_count, 2)

    def test_drivers_raise_fatal_api_error_on_http_400(self):
        fake_call_resp = mock.MagicMock()
        fake_call_resp.status_code = 400
        fake_call_resp.headers = {}
        fake_call_resp.text = '{"error":"invalid_argument_call"}'

        fake_stream_resp = mock.MagicMock()
        fake_stream_resp.status_code = 400
        fake_stream_resp.headers = {}
        fake_stream_resp.aread = mock.AsyncMock(return_value=b'{"error":"invalid_argument_stream"}')

        class _FakeStreamCtx:
            async def __aenter__(self):
                return fake_stream_resp

            async def __aexit__(self, exc_type, exc, tb):
                return False

        fake_client = mock.MagicMock()

        # GeminiCodeAssistEngine call() & stream()
        ca_eng = GeminiCodeAssistEngine()
        ca_db = mock.MagicMock()
        ca_db.pick_unlocked_endpoint_url.return_value = 0
        with (
            mock.patch.object(ca_eng, "_resolve_db", return_value=ca_db),
            mock.patch.object(ca_eng, "_resolve_paid_credits", return_value=False),
            mock.patch.object(ca_driver, "resolve_oauth_providers", return_value=[{"token": "tok"}]),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer tok"})),
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "_send_json_or_zero_ram", new=mock.AsyncMock(return_value=fake_call_resp)),
        ):
            with self.assertRaisesRegex(FatalAPIError, "invalid_argument_call"):
                asyncio.run(ca_eng.call(MODEL_ATHENA, {"contents": []}, "user_1", lang="fr"))

        async def _consume_ca_stream():
            async for _ in ca_eng.stream(MODEL_ATHENA, {"contents": []}, "user_1", lang="fr"):
                pass

        with (
            mock.patch.object(ca_eng, "_resolve_db", return_value=ca_db),
            mock.patch.object(ca_eng, "_resolve_paid_credits", return_value=False),
            mock.patch.object(ca_driver, "resolve_oauth_providers", return_value=[{"token": "tok"}]),
            mock.patch.object(ca_driver, "build_next_auth_headers", new=mock.AsyncMock(return_value={"Authorization": "Bearer tok"})),
            mock.patch.object(ca_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(ca_driver, "_open_stream_ctx", return_value=_FakeStreamCtx()),
        ):
            with self.assertRaisesRegex(FatalAPIError, "invalid_argument_stream"):
                asyncio.run(_consume_ca_stream())

        # GeminiAiStudioEngine call() & stream()
        ai_eng = GeminiAiStudioEngine()
        ai_db = mock.MagicMock()
        with (
            mock.patch.object(ai_eng, "_resolve_db", return_value=ai_db),
            mock.patch.object(aistudio_driver, "resolve_aistudio_keys", return_value=["AIzaFakeKey"]),
            mock.patch.object(aistudio_driver, "get_cached_aistudio_model_meta", return_value=None),
            mock.patch.object(aistudio_driver, "maybe_strip_gemini_thinking", side_effect=lambda spec, **kw: spec),
            mock.patch.object(aistudio_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(aistudio_driver, "_send_json_or_zero_ram", new=mock.AsyncMock(return_value=fake_call_resp)),
        ):
            with self.assertRaisesRegex(FatalAPIError, "invalid_argument_call"):
                asyncio.run(ai_eng.call(MODEL_ATHENA, {"contents": []}, "user_1", lang="fr"))

        async def _consume_ai_stream():
            async for _ in ai_eng.stream(MODEL_ATHENA, {"contents": []}, "user_1", lang="fr"):
                pass

        with (
            mock.patch.object(ai_eng, "_resolve_db", return_value=ai_db),
            mock.patch.object(aistudio_driver, "resolve_aistudio_keys", return_value=["AIzaFakeKey"]),
            mock.patch.object(aistudio_driver, "get_cached_aistudio_model_meta", return_value=None),
            mock.patch.object(aistudio_driver, "maybe_strip_gemini_thinking", side_effect=lambda spec, **kw: spec),
            mock.patch.object(aistudio_driver, "_get_global_client", new=mock.AsyncMock(return_value=fake_client)),
            mock.patch.object(aistudio_driver, "_open_stream_ctx", return_value=_FakeStreamCtx()),
        ):
            with self.assertRaisesRegex(FatalAPIError, "invalid_argument_stream"):
                asyncio.run(_consume_ai_stream())


if __name__ == "__main__":
    unittest.main()
