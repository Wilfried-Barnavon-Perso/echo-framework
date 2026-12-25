# -*- coding: utf-8 -*-
"""Tests anti-régression — Whitelist SSOT du modèle de priorité minimale & Garde-fou PCD."""

from __future__ import annotations

import asyncio
import copy
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TESTS_DIR = Path(__file__).resolve().parent
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from test_thinking_policy_and_composite_enum import (  # noqa: E402
    _IsolatedEchoEnv,
    _ensure_open_webui_stubs,
    _load_orchestrator_module,
)

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    _ensure_open_webui_stubs()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from echo_constants import (  # noqa: E402
    ECHO_COGNITIVE_TOOL_NAME,
    ECHO_LOWEST_TIER_ALLOWED_TOOLS,
    MODEL_APOLLO,
    MODEL_ATHENA,
    MODEL_PROMETHEUS,
    MODEL_ZEPHYR,
)
from echo_core import build_adapt_cognition_decl  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from echo_subagent_hub import build_subagent_cognitive_level_decl  # noqa: E402


def _make_tool_spec(name: str, description: str = "Outil de test") -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        },
    }


def _make_sse_event(parts: List[dict], finish_reason: str = "STOP") -> dict:
    return {
        "candidates": [{"content": {"parts": parts}, "finishReason": finish_reason}],
        "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 6, "totalTokenCount": 18},
    }


def _collect_tool_call_chunks(chunks: List[Any]) -> List[dict]:
    found: List[dict] = []
    for ch in chunks:
        if isinstance(ch, dict):
            choices = ch.get("choices") or []
            for choice in choices:
                delta = choice.get("delta") or {}
                if delta.get("tool_calls"):
                    found.extend(delta["tool_calls"])
    return found


def _extract_func_responses(payload: dict) -> List[dict]:
    res: List[dict] = []
    for msg in payload.get("contents") or []:
        for part in msg.get("parts") or []:
            if isinstance(part, dict) and "functionResponse" in part:
                res.append(part["functionResponse"])
    return res


def _extract_user_texts(msg: dict) -> str:
    return "\n".join(
        str(p.get("text", ""))
        for p in (msg.get("parts") or [])
        if isinstance(p, dict) and "text" in p
    )


class TestLowestTierToolGuard(unittest.TestCase):
    """Contrats 1 à 8 de la whitelist SSOT et du garde-fou PCD sur le palier minimal."""

    @classmethod
    def setUpClass(cls) -> None:
        _ensure_open_webui_stubs()
        cls.orch_mod = _load_orchestrator_module()

    @staticmethod
    def _default_tools() -> List[dict]:
        return [
            _make_tool_spec("search_web"),
            _make_tool_spec("search_meta_artifacts"),
            _make_tool_spec("tool_advisor"),
            _make_tool_spec("edit_codex"),
        ]

    async def _run_pipe_turn(
        self,
        *,
        user_id: str,
        chat_id: str,
        msg_id: str,
        asst_id: str,
        uv: Any,
        script_fn: Any,
        tools: Optional[List[dict]] = None,
        initial_model: Optional[str] = None,
        statuses: Optional[List[str]] = None,
    ) -> tuple[List[dict], List[Any]]:
        if initial_model:
            EchoStateManager(user_id, chat_id).save_session_setting("last_model_id", initial_model)
        pipe = self.orch_mod.Pipe()
        payloads: List[dict] = []
        chunks: List[Any] = []

        async def _emitter(ev: dict) -> None:
            if statuses is not None and isinstance(ev, dict) and ev.get("type") == "status":
                desc = (ev.get("data") or {}).get("description")
                if desc:
                    statuses.append(desc)

        async def _fake_stream(
            target_model,
            payload,
            user_id,
            events=None,
            process_callback=None,
            chat_id=None,
            enable_paid_credits=False,
            **_kwargs,
        ):
            payloads.append(copy.deepcopy(payload))
            idx = len(payloads) - 1
            result = script_fn(idx, target_model, payload)
            if isinstance(result, BaseException):
                raise result
            yield _make_sse_event(result)

        body: Dict[str, Any] = {
            "messages": [{"id": msg_id, "role": "user", "content": "Requête test"}],
            "metadata": {
                "chat_id": chat_id,
                "_echo_user_msg_id": msg_id,
                "_echo_user_msg_updated_at": 1000,
            },
        }
        if tools is not None:
            body["tools"] = tools

        with (
            mock.patch.object(
                self.orch_mod.EchoEngineRouter,
                "has_active_credentials",
                return_value=True,
            ),
            mock.patch.object(self.orch_mod.EchoGeminiClient, "stream", new=_fake_stream),
            mock.patch.object(
                self.orch_mod.EchoCompactionEngine,
                "load_active_branch_messages",
                new=mock.AsyncMock(return_value=None),
            ),
        ):
            async for ch in pipe.pipe(
                body=body,
                __user__={"id": user_id, "valves": uv},
                __metadata__=dict(body["metadata"]),
                __event_emitter__=_emitter,
                __chat_id__=chat_id,
                __message_id__=asst_id,
            ):
                chunks.append(ch)
        return payloads, chunks

    def test_01_whitelist_exact_members(self) -> None:
        expected = frozenset({
            "search_sessions_context",
            "search_meta_artifacts",
            "search_web",
            "search_instant_answer",
            "tool_advisor",
            "adapt_cognition",
        })
        self.assertIsInstance(ECHO_LOWEST_TIER_ALLOWED_TOOLS, frozenset)
        self.assertEqual(ECHO_LOWEST_TIER_ALLOWED_TOOLS, expected)
        self.assertEqual(len(ECHO_LOWEST_TIER_ALLOWED_TOOLS), 6)

    def test_02_build_adapt_cognition_decl_parity(self) -> None:
        # Vide sans boost -> None
        self.assertIsNone(build_adapt_cognition_decl([], can_boost_current=False, can_boost_target=False))
        self.assertIsNone(build_adapt_cognition_decl([], can_boost_current=True, include_thinking=False))

        # Menu + boost courant
        d_cur = build_adapt_cognition_decl(
            [MODEL_APOLLO, MODEL_PROMETHEUS],
            can_boost_current=True,
            can_boost_target=True,
            include_thinking=True,
        )
        self.assertIsNotNone(d_cur)
        self.assertEqual(d_cur["name"], ECHO_COGNITIVE_TOOL_NAME)
        self.assertEqual(d_cur["parameters"]["required"], ["transition_plan"])
        self.assertEqual(d_cur["parameters"]["properties"]["thinking"]["enum"], ["default", "boost"])
        self.assertEqual(
            d_cur["parameters"]["properties"]["target_model"]["enum"],
            [MODEL_APOLLO, MODEL_PROMETHEUS],
        )

        # Menu + boost cible uniquement (ex: MODEL_ZEPHYR)
        d_tgt = build_adapt_cognition_decl(
            [MODEL_APOLLO],
            can_boost_current=False,
            can_boost_target=True,
            include_thinking=True,
        )
        self.assertIsNotNone(d_tgt)
        self.assertEqual(d_tgt["parameters"]["required"], ["target_model", "transition_plan"])
        self.assertEqual(d_tgt["parameters"]["properties"]["thinking"]["enum"], ["default", "boost"])

        # Boost seul sans menu
        d_only = build_adapt_cognition_decl(
            [],
            can_boost_current=True,
            can_boost_target=False,
            include_thinking=True,
        )
        self.assertIsNotNone(d_only)
        self.assertNotIn("target_model", d_only["parameters"]["properties"])
        self.assertEqual(d_only["parameters"]["properties"]["thinking"]["enum"], ["boost"])
        self.assertEqual(d_only["parameters"]["required"], ["thinking", "transition_plan"])

        # Menu sans thinking (Sous-agent) : parité stricte avec build_subagent_cognitive_level_decl
        d_no_think = build_adapt_cognition_decl(
            [MODEL_APOLLO, MODEL_PROMETHEUS],
            include_thinking=False,
        )
        self.assertIsNotNone(d_no_think)
        self.assertNotIn("thinking", d_no_think["parameters"]["properties"])
        self.assertEqual(d_no_think["parameters"]["required"], ["target_model", "transition_plan"])
        sub_decl = build_subagent_cognitive_level_decl(
            MODEL_ZEPHYR,
            {"_echo_model_policy": "AUTO:MODEL_PROMETHEUS"},
        )
        self.assertEqual(sub_decl, d_no_think)

    def test_03_whitelisted_tools_pass_directly_on_zephyr(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            uv = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")

            for idx, tool_name in enumerate(("search_web", "search_meta_artifacts")):
                payloads, chunks = asyncio.run(self._run_pipe_turn(
                    user_id="u_wl_ok",
                    chat_id=f"c_wl_ok_{idx}",
                    msg_id=f"u_{idx}",
                    asst_id=f"a_{idx}",
                    uv=uv,
                    tools=self._default_tools(),
                    initial_model=MODEL_ZEPHYR,
                    script_fn=lambda _i, _m, _p, tn=tool_name: [
                        {"functionCall": {"name": tn, "args": {"query": "echo"}}}
                    ],
                ))
                self.assertEqual(len(payloads), 1)
                tc_chunks = _collect_tool_call_chunks(chunks)
                self.assertEqual(len(tc_chunks), 1)
                self.assertEqual(tc_chunks[0]["function"]["name"], tool_name)

    def test_04_strike_1_blocks_then_model_escalates_within_max_cascade(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            uv = pipe.UserValves(
                COGNITIVE_MODE="AUTO",
                COGNITIVE_MODEL=MODEL_ATHENA,
                THINKING_POLICY="AUTO",
                MAX_CASCADE_ATTEMPTS=3,
            )
            models_seen: List[str] = []

            def _script(idx: int, model: str, _payload: dict) -> List[dict]:
                models_seen.append(model)
                if idx == 0:
                    return [{"functionCall": {"name": "edit_codex", "args": {"query": "patch"}}}]
                if idx == 1:
                    return [{
                        "functionCall": {
                            "name": ECHO_COGNITIVE_TOOL_NAME,
                            "args": {"target_model": MODEL_APOLLO, "transition_plan": "Escalade code"},
                        }
                    }]
                return [{"functionCall": {"name": "edit_codex", "args": {"query": "patch"}}}]

            payloads, chunks = asyncio.run(self._run_pipe_turn(
                user_id="u_strike1",
                chat_id="c_strike1",
                msg_id="u1",
                asst_id="a1",
                uv=uv,
                tools=self._default_tools(),
                initial_model=MODEL_ZEPHYR,
                script_fn=_script,
            ))
            self.assertEqual(models_seen, [MODEL_ZEPHYR, MODEL_ZEPHYR, MODEL_APOLLO])
            self.assertEqual(len(payloads), 3)

            # L'itération 2 reçoit cognitive_escalation_required + AEC_directive
            fr_iter2 = _extract_func_responses(payloads[1])
            self.assertEqual(len(fr_iter2), 1)
            self.assertEqual(fr_iter2[0]["name"], "edit_codex")
            self.assertEqual(fr_iter2[0]["response"]["error_code"], "cognitive_escalation_required")
            self.assertIn('<artifact id="AEC_directive"', _extract_user_texts(payloads[1]["contents"][-1]))

            # Seul l'appel edit_codex d'Apollo est émis vers OWUI
            tc_chunks = _collect_tool_call_chunks(chunks)
            self.assertEqual(len(tc_chunks), 1)
            self.assertEqual(tc_chunks[0]["function"]["name"], "edit_codex")

    def test_05_strike_2_triggers_synthetic_escalation_to_apollo(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            uv = pipe.UserValves(
                COGNITIVE_MODE="AUTO",
                COGNITIVE_MODEL=MODEL_ATHENA,
                THINKING_POLICY="AUTO",
                MAX_CASCADE_ATTEMPTS=3,
            )
            models_seen: List[str] = []

            def _script(idx: int, model: str, _payload: dict) -> List[dict]:
                models_seen.append(model)
                if idx in (0, 1):
                    return [{"functionCall": {"name": "edit_codex", "args": {"query": f"try-{idx}"}}}]
                return [{"text": "Exécuté sur Apollo"}]

            payloads, chunks = asyncio.run(self._run_pipe_turn(
                user_id="u_strike2",
                chat_id="c_strike2",
                msg_id="u1",
                asst_id="a1",
                uv=uv,
                tools=self._default_tools(),
                initial_model=MODEL_ZEPHYR,
                script_fn=_script,
            ))
            self.assertEqual(models_seen, [MODEL_ZEPHYR, MODEL_ZEPHYR, MODEL_APOLLO])
            self.assertEqual(len(payloads), 3)
            self.assertEqual(EchoStateManager("u_strike2", "c_strike2").get_session_setting("last_model_id"), MODEL_APOLLO)

            # L'itération 3 reçoit cognitive_transition_priority + AEC_directive d'escalade automatique
            last_user = payloads[2]["contents"][-1]
            fr_codes = [
                p["functionResponse"]["response"].get("error_code")
                for p in last_user.get("parts") or []
                if isinstance(p, dict) and "functionResponse" in p
            ]
            self.assertIn("cognitive_transition_priority", fr_codes)
            aec_text = _extract_user_texts(last_user)
            self.assertIn('<artifact id="AEC_directive"', aec_text)
            self.assertIn("Escalade cognitive automatique", aec_text)
            self.assertEqual(_collect_tool_call_chunks(chunks), [])

    def test_06_mixed_parallel_batch_held_and_paired_by_id(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            uv = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")

            def _script(idx: int, _model: str, _payload: dict) -> List[dict]:
                if idx == 0:
                    return [
                        {"functionCall": {"name": "tool_advisor", "args": {"query": "q1"}}},
                        {"functionCall": {"name": "edit_codex", "args": {"query": "q2"}}},
                    ]
                return [{"text": "Reprise"}]

            payloads, chunks = asyncio.run(self._run_pipe_turn(
                user_id="u_mixed",
                chat_id="c_mixed",
                msg_id="u1",
                asst_id="a1",
                uv=uv,
                tools=self._default_tools(),
                initial_model=MODEL_ZEPHYR,
                script_fn=_script,
            ))
            self.assertEqual(len(payloads), 2)
            self.assertEqual(_collect_tool_call_chunks(chunks), [])

            model_msg = payloads[1]["contents"][-2]
            user_msg = payloads[1]["contents"][-1]
            fc_ids = [
                (p["functionCall"]["name"], p["functionCall"]["id"])
                for p in model_msg["parts"]
                if "functionCall" in p
            ]
            fr_ids = [
                (p["functionResponse"]["name"], p["functionResponse"]["id"])
                for p in user_msg["parts"]
                if "functionResponse" in p
            ]
            self.assertEqual(len(fc_ids), 2)
            self.assertEqual(fc_ids, fr_ids)

    def test_07_guard_disabled_in_four_cases(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()

            # 1) MANUAL:MODEL_ZEPHYR
            uv_manual = pipe.UserValves(COGNITIVE_MODE="MANUAL", COGNITIVE_MODEL=MODEL_ZEPHYR, THINKING_POLICY="AUTO")
            p1, c1 = asyncio.run(self._run_pipe_turn(
                user_id="u_dis", chat_id="c_dis_1", msg_id="u1", asst_id="a1",
                uv=uv_manual, tools=self._default_tools(), initial_model=MODEL_ZEPHYR,
                script_fn=lambda _i, _m, _p: [{"functionCall": {"name": "edit_codex", "args": {}}}],
            ))
            self.assertEqual(len(p1), 1)
            self.assertEqual(_collect_tool_call_chunks(c1)[0]["function"]["name"], "edit_codex")

            # 2) Plafond AUTO:MODEL_ZEPHYR
            uv_cap = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ZEPHYR, THINKING_POLICY="AUTO")
            p2, c2 = asyncio.run(self._run_pipe_turn(
                user_id="u_dis", chat_id="c_dis_2", msg_id="u1", asst_id="a1",
                uv=uv_cap, tools=self._default_tools(), initial_model=MODEL_ZEPHYR,
                script_fn=lambda _i, _m, _p: [{"functionCall": {"name": "edit_codex", "args": {}}}],
            ))
            self.assertEqual(len(p2), 1)
            self.assertEqual(_collect_tool_call_chunks(c2)[0]["function"]["name"], "edit_codex")

            # 3) body["tools"] absent
            uv_auto = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")
            p3, c3 = asyncio.run(self._run_pipe_turn(
                user_id="u_dis", chat_id="c_dis_3", msg_id="u1", asst_id="a1",
                uv=uv_auto, tools=None, initial_model=MODEL_ZEPHYR,
                script_fn=lambda _i, _m, _p: [{"functionCall": {"name": "edit_codex", "args": {}}}],
            ))
            self.assertEqual(len(p3), 1)
            self.assertEqual(_collect_tool_call_chunks(c3)[0]["function"]["name"], "edit_codex")

            # 4) is_fallback_cascade=True (après 503 sur MODEL_APOLLO -> repli vers MODEL_ZEPHYR)
            def _fallback_script(idx: int, model: str, _p: dict):
                if idx == 0 and model == MODEL_APOLLO:
                    return RuntimeError("HTTP 503 Service Unavailable")
                return [{"functionCall": {"name": "edit_codex", "args": {}}}]

            p4, c4 = asyncio.run(self._run_pipe_turn(
                user_id="u_dis", chat_id="c_dis_4", msg_id="u1", asst_id="a1",
                uv=uv_auto, tools=self._default_tools(), initial_model=MODEL_APOLLO,
                script_fn=_fallback_script,
            ))
            self.assertEqual(len(p4), 2)
            self.assertEqual(_collect_tool_call_chunks(c4)[0]["function"]["name"], "edit_codex")

    def test_08_suture_helpers_recognize_internal_cognitive_steps(self) -> None:
        is_fr = self.orch_mod._is_internal_cognitive_func_response
        is_step = self.orch_mod._is_internal_cognitive_shadow_step

        fr_esc = {"name": "edit_codex", "response": {"error_code": "cognitive_escalation_required"}}
        fr_trans = {"name": "edit_codex", "response": {"error_code": "cognitive_transition_priority"}}
        fr_real = {"name": "edit_codex", "response": {"status": "success", "result": "ok"}}
        fr_ncl = {"name": ECHO_COGNITIVE_TOOL_NAME, "response": {"status": "success"}}

        self.assertTrue(is_fr(fr_esc))
        self.assertTrue(is_fr(fr_trans))
        self.assertTrue(is_fr(fr_ncl))
        self.assertFalse(is_fr(fr_real))

        shadow = [
            {"role": "model", "parts": [{"functionCall": {"name": "edit_codex", "args": {}}}]},
            {
                "role": "user",
                "parts": [
                    {"functionResponse": fr_esc},
                    {"text": '<artifact id="AEC_directive" source="Système">\nEscalade\n</artifact>'},
                ],
            },
            {"role": "model", "parts": [{"functionCall": {"name": "edit_codex", "args": {}}}]},
            {
                "role": "user",
                "parts": [
                    {"functionResponse": fr_trans},
                    {"text": '<artifact id="AEC_directive" source="Système">\nAuto\n</artifact>'},
                ],
            },
            {"role": "model", "parts": [{"functionCall": {"name": "edit_codex", "args": {}}}]},
            {"role": "user", "parts": [{"functionResponse": fr_real}]},
        ]

        # Les 4 premiers messages (Strike 1 + Strike 2) sont reconnus comme internes
        self.assertTrue(is_step(shadow, 0))
        self.assertTrue(is_step(shadow, 1))
        self.assertTrue(is_step(shadow, 2))
        self.assertTrue(is_step(shadow, 3))
        # Les 2 derniers (vrai appel d'outil) ne le sont pas
        self.assertFalse(is_step(shadow, 4))
        self.assertFalse(is_step(shadow, 5))

        # Vérifie que sh_has_tool_resp n'est pas faussé par Strike 1/2 seul
        internal_only = shadow[:4]
        sh_has_tool_resp = any(
            any(
                isinstance(p, dict) and "functionResponse" in p and not is_fr(p["functionResponse"])
                for p in m.get("parts", [])
            )
            for m in internal_only
        )
        self.assertFalse(sh_has_tool_resp)


if __name__ == "__main__":
    unittest.main()
