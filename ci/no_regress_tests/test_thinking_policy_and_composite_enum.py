# -*- coding: utf-8 -*-
"""Tests unitaires et d'intégration du Lot 1 — Politique Thinking & Enum Composite MODEL:thinking_level."""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import inspect
import json
from contextlib import closing
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Union, get_args, get_origin, get_type_hints
from unittest import mock

from pydantic import TypeAdapter, ValidationError

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
PIPES_DIR = REPO_ROOT / "10-owui-pipes"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


from _test_stubs import ensure_open_webui_stubs as _shared_ensure_open_webui_stubs  # noqa: E402


def _ensure_open_webui_stubs() -> None:
    """Fournit des stubs minimaux pour open_webui.* hors conteneur Docker."""
    if "open_webui" in sys.modules:
        return
    _shared_ensure_open_webui_stubs(include_channels=True)


def _load_tool_module(mod_name: str, filename: str):
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(TOOLS_DIR / filename))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_orchestrator_module():
    mod_name = "echo_test_orchestrator_thinking"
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


import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_session_clone  # noqa: E402
import echo_state_manager  # noqa: E402
from echo_constants import (  # noqa: E402
    ECHO_MODELS_REGISTRY,
    ECHO_MODEL_THINKING_ENUM,
    ECHO_MODEL_THINKING_LITERAL,
    ECHO_MODEL_THINKING_SET,
    ECHO_THINKING_POLICIES,
    ECHO_THINKING_POLICY_DEFAULT,
    ECHO_THINKING_POLICY_LITERAL,
    MODEL_APOLLO,
    MODEL_ATHENA,
    MODEL_DISTILLATION,
    MODEL_IMAGE_GEN,
    MODEL_PROMETHEUS,
    MODEL_ZEPHYR,
    get_model_identity,
    parse_model_thinking_spec,
)
from echo_core import clamp_model, convert_owui_tools  # noqa: E402
from engines import EchoEngineRouter, dispatch_tool_cascade, get_engine_spec  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from echo_subagent_hub import (  # noqa: E402
    EchoAgentRunner,
    EchoSubagentController,
    StandardToolDispatcher,
    get_subagent_meta,
    save_subagent_meta,
)
from echo_tool_guides import EchoToolGuidesManager  # noqa: E402


class _IsolatedEchoEnv:
    """Isole ECHO_USERS_ROOT dans un répertoire temporaire."""

    def __init__(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = self._tmpdir.name
        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.root),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", self.root),
        ]

    def __enter__(self) -> str:
        for p in self._patches:
            p.start()
        return self.root

    def __exit__(self, exc_type, exc, tb) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmpdir.cleanup()


class TestThinkingRegistryAndResolution(unittest.TestCase):
    """Contrats 1 à 5 : Registre SSOT, Enum composite, Résolution thinking, Tools et Clamp."""

    def test_01_models_registry_defaults_and_supported_levels(self) -> None:
        for model_key in (MODEL_ATHENA, MODEL_PROMETHEUS, MODEL_APOLLO, MODEL_ZEPHYR, MODEL_DISTILLATION):
            self.assertNotIn("generationConfig", ECHO_MODELS_REGISTRY[model_key])

        self.assertEqual(
            ECHO_MODELS_REGISTRY[MODEL_ATHENA]["supported_thinking_levels"],
            ("low", "medium", "high"),
        )
        for model_key in (MODEL_PROMETHEUS, MODEL_APOLLO):
            self.assertEqual(
                ECHO_MODELS_REGISTRY[model_key]["supported_thinking_levels"],
                ("low", "medium", "high", "xhigh"),
            )
        self.assertEqual(
            ECHO_MODELS_REGISTRY[MODEL_ZEPHYR]["supported_thinking_levels"],
            ("minimal", "low", "medium", "high"),
        )
        self.assertNotIn("supported_thinking_levels", ECHO_MODELS_REGISTRY[MODEL_DISTILLATION])
        self.assertNotIn("supported_thinking_levels", ECHO_MODELS_REGISTRY[MODEL_IMAGE_GEN])
        self.assertNotIn("generationConfig", ECHO_MODELS_REGISTRY[MODEL_IMAGE_GEN])

    def test_02_composite_enum_set_and_literal(self) -> None:
        expected_enum = (
            "MODEL_ZEPHYR:minimal",
            "MODEL_ZEPHYR:low",
            "MODEL_ZEPHYR:medium",
            "MODEL_ZEPHYR:high",
            "MODEL_APOLLO:low",
            "MODEL_APOLLO:medium",
            "MODEL_APOLLO:high",
            "MODEL_APOLLO:xhigh",
            "MODEL_PROMETHEUS:low",
            "MODEL_PROMETHEUS:medium",
            "MODEL_PROMETHEUS:high",
            "MODEL_PROMETHEUS:xhigh",
            "MODEL_ATHENA:low",
            "MODEL_ATHENA:medium",
            "MODEL_ATHENA:high",
        )
        self.assertEqual(len(ECHO_MODEL_THINKING_ENUM), 15)
        self.assertEqual(ECHO_MODEL_THINKING_ENUM, expected_enum)
        self.assertEqual(ECHO_MODEL_THINKING_SET, frozenset(expected_enum))
        self.assertEqual(get_args(ECHO_MODEL_THINKING_LITERAL), expected_enum)
        self.assertNotIn("MODEL_ATHENA:xhigh", ECHO_MODEL_THINKING_SET)
        self.assertNotIn("MODEL_APOLLO:minimal", ECHO_MODEL_THINKING_SET)
        self.assertNotIn("MODEL_ZEPHYR:xhigh", ECHO_MODEL_THINKING_SET)
        self.assertNotIn("MODEL_PROMETHEUS:minimal", ECHO_MODEL_THINKING_SET)
        self.assertNotIn("MODEL_ATHENA:minimal", ECHO_MODEL_THINKING_SET)

    def test_03_parse_model_thinking_spec_and_get_model_identity(self) -> None:
        self.assertEqual(parse_model_thinking_spec("MODEL_APOLLO:high"), ("MODEL_APOLLO", "high"))
        self.assertEqual(parse_model_thinking_spec(" MODEL_APOLLO : HIGH "), ("MODEL_APOLLO", "high"))
        self.assertEqual(parse_model_thinking_spec("MODEL_APOLLO"), ("MODEL_APOLLO", None))
        self.assertEqual(parse_model_thinking_spec(""), (None, None))
        self.assertEqual(parse_model_thinking_spec("   "), (None, None))
        self.assertEqual(parse_model_thinking_spec(None), (None, None))

        self.assertEqual(get_model_identity("MODEL_APOLLO:high"), MODEL_APOLLO)
        self.assertEqual(get_model_identity("MODEL_APOLLO"), MODEL_APOLLO)
        self.assertEqual(get_model_identity("gemini-4-carbon"), MODEL_ATHENA)
        self.assertEqual(get_model_identity("gemini-4-carbon-high"), MODEL_ATHENA)
        self.assertEqual(get_model_identity(""), "UNKNOWN")
        self.assertEqual(get_model_identity(None), "UNKNOWN")

    def test_04_thinking_spec_choose_effective_level_and_boost_matrix(self) -> None:
        ca_spec = get_engine_spec("gemini-codeassist")
        ai_spec = get_engine_spec("gemini-aistudio")

        def _t_spec(model_key: str):
            mid = ca_spec.default_role_models[model_key]
            return ca_spec.models[mid].thinking

        expected_matrix = {
            MODEL_ZEPHYR: {"AUTO": "high", "DEFAULT": "high", "CUT": "medium", "BOOST": "high", "MAX": "high"},
            MODEL_APOLLO: {"AUTO": "high", "DEFAULT": "high", "CUT": "medium", "BOOST": "xhigh", "MAX": "xhigh"},
            MODEL_PROMETHEUS: {"AUTO": "medium", "DEFAULT": "medium", "CUT": "low", "BOOST": "high", "MAX": "xhigh"},
            MODEL_ATHENA: {"AUTO": "medium", "DEFAULT": "medium", "CUT": "low", "BOOST": "high", "MAX": "high"},
        }
        self.assertEqual(ECHO_THINKING_POLICIES, ("AUTO", "DEFAULT", "CUT", "BOOST", "MAX"))
        self.assertEqual(ECHO_THINKING_POLICY_DEFAULT, "AUTO")
        self.assertEqual(get_args(ECHO_THINKING_POLICY_LITERAL), ("AUTO", "DEFAULT", "CUT", "BOOST", "MAX"))

        for model_key, pol_map in expected_matrix.items():
            t_spec = _t_spec(model_key)
            for policy, expected_lvl in pol_map.items():
                resolved = t_spec.choose_effective_level(policy=policy)
                self.assertEqual(resolved, expected_lvl, f"choose_effective_level({model_key}, {policy})")

        # Priorité is_fallback_cascade=True : plancher "high" sous CUT/DEFAULT, préservation "xhigh" sous MAX (APOLLO/PROMETHEUS)
        self.assertEqual(
            _t_spec(MODEL_APOLLO).choose_effective_level(policy="CUT", is_fallback_cascade=True),
            "high",
        )
        self.assertEqual(
            _t_spec(MODEL_APOLLO).choose_effective_level(policy="DEFAULT", is_fallback_cascade=True),
            "high",
        )
        self.assertEqual(
            _t_spec(MODEL_ZEPHYR).choose_effective_level(policy="CUT", is_fallback_cascade=True),
            "high",
        )
        self.assertEqual(
            _t_spec(MODEL_APOLLO).choose_effective_level(policy="MAX", is_fallback_cascade=True),
            "xhigh",
        )
        # MODEL_ATHENA ne supporte pas xhigh : clamp vers le niveau supporté le plus proche ("high")
        self.assertEqual(
            _t_spec(MODEL_ATHENA).choose_effective_level(requested_level="xhigh"),
            "high",
        )
        self.assertEqual(
            _t_spec(MODEL_ATHENA).choose_effective_level(requested_level="xhigh", is_fallback_cascade=True),
            "high",
        )
        self.assertEqual(
            _t_spec(MODEL_PROMETHEUS).choose_effective_level(policy="MAX", is_fallback_cascade=True),
            "xhigh",
        )

        # Politique AUTO avec boost=False vs True (+1 cran sans plafond high)
        expected_auto_boost = {
            MODEL_ZEPHYR: ("high", "high"),
            MODEL_APOLLO: ("high", "xhigh"),
            MODEL_PROMETHEUS: ("medium", "high"),
            MODEL_ATHENA: ("medium", "high"),
        }
        for model_key, (lvl_off, lvl_on) in expected_auto_boost.items():
            t_spec = _t_spec(model_key)
            self.assertEqual(t_spec.choose_effective_level(policy="AUTO", boost=False), lvl_off)
            self.assertEqual(t_spec.choose_effective_level(policy="AUTO", boost=True), lvl_on)

        # can_auto_boost sur ThinkingSpec
        self.assertFalse(_t_spec(MODEL_ZEPHYR).can_auto_boost())
        self.assertTrue(_t_spec(MODEL_APOLLO).can_auto_boost())
        self.assertTrue(_t_spec(MODEL_PROMETHEUS).can_auto_boost())
        self.assertTrue(_t_spec(MODEL_ATHENA).can_auto_boost())
        self.assertTrue(ai_spec.models["gemini-nano-banana-3"].thinking.can_auto_boost())

        # Clamp vers le niveau supporté le plus proche si requested_level incompatible
        self.assertEqual(_t_spec(MODEL_ZEPHYR).choose_effective_level(requested_level="xhigh"), "high")
        self.assertEqual(_t_spec(MODEL_APOLLO).choose_effective_level(requested_level="minimal"), "low")
        self.assertEqual(
            _t_spec(MODEL_APOLLO).choose_effective_level(requested_level="minimal", policy="CUT"),
            "low",
        )

        # gemini-nano-banana-3 : thinking par défaut à medium
        self.assertEqual(ai_spec.models["gemini-nano-banana-3"].thinking.choose_effective_level(), "medium")

    def test_05_convert_owui_tools_and_clamp_model(self) -> None:
        tools_spec = [
            {
                "type": "function",
                "function": {
                    "name": "sample_delegate",
                    "description": "Test",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model": {"type": "string", "enum": list(ECHO_MODEL_THINKING_ENUM)},
                            "critic_model": {"type": "string", "enum": list(ECHO_MODEL_THINKING_ENUM)},
                            "synthesis_model": {"type": "string", "enum": list(ECHO_MODEL_THINKING_ENUM)},
                            "pure_model": {
                                "type": "string",
                                "enum": [MODEL_ZEPHYR, MODEL_APOLLO, MODEL_PROMETHEUS, MODEL_ATHENA],
                            },
                            "format_type": {"type": "string", "enum": ["json", "text"]},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "sample_pure_critic",
                    "description": "Test pure enum",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "critic_model": {
                                "type": "string",
                                "enum": [MODEL_ZEPHYR, MODEL_APOLLO, MODEL_PROMETHEUS, MODEL_ATHENA],
                            },
                        },
                    },
                },
            },
        ]

        # MANUAL:MODEL_ZEPHYR -> 4 valeurs composites
        res_manual = convert_owui_tools(tools_spec, "MANUAL:MODEL_ZEPHYR")
        props_manual = res_manual[0]["functionDeclarations"][0]["parameters"]["properties"]
        self.assertEqual(len(props_manual["model"]["enum"]), 4)
        self.assertTrue(all(x.startswith("MODEL_ZEPHYR:") for x in props_manual["model"]["enum"]))
        self.assertEqual(len(props_manual["critic_model"]["enum"]), 4)
        self.assertEqual(props_manual["pure_model"]["enum"], [MODEL_ZEPHYR])
        self.assertEqual(props_manual["format_type"]["enum"], ["json", "text"])

        # AUTO:MODEL_APOLLO -> 8 valeurs composites
        res_apollo = convert_owui_tools(tools_spec, "AUTO:MODEL_APOLLO")
        props_apollo = res_apollo[0]["functionDeclarations"][0]["parameters"]["properties"]
        self.assertEqual(len(props_apollo["model"]["enum"]), 8)
        self.assertTrue(
            all(x.split(":", 1)[0] in (MODEL_ZEPHYR, MODEL_APOLLO) for x in props_apollo["model"]["enum"])
        )
        self.assertEqual(props_apollo["pure_model"]["enum"], [MODEL_ZEPHYR, MODEL_APOLLO])

        # AUTO:MODEL_ATHENA -> 15 valeurs pour model, 12 (hors MODEL_ATHENA:*) pour critic_model & synthesis_model
        res_athena = convert_owui_tools(tools_spec, "AUTO:MODEL_ATHENA")
        props_athena = res_athena[0]["functionDeclarations"][0]["parameters"]["properties"]
        self.assertEqual(len(props_athena["model"]["enum"]), 15)
        self.assertEqual(len(props_athena["critic_model"]["enum"]), 12)
        self.assertEqual(len(props_athena["synthesis_model"]["enum"]), 12)
        self.assertFalse(any(x.startswith("MODEL_ATHENA:") for x in props_athena["critic_model"]["enum"]))
        self.assertFalse(any(x.startswith("MODEL_ATHENA:") for x in props_athena["synthesis_model"]["enum"]))
        props_athena_pure = res_athena[0]["functionDeclarations"][1]["parameters"]["properties"]
        self.assertEqual(props_athena["pure_model"]["enum"], [MODEL_ZEPHYR, MODEL_APOLLO, MODEL_PROMETHEUS, MODEL_ATHENA])
        self.assertEqual(props_athena_pure["critic_model"]["enum"], [MODEL_ZEPHYR, MODEL_APOLLO, MODEL_PROMETHEUS])
        self.assertEqual(props_athena["format_type"]["enum"], ["json", "text"])

        # clamp_model sur spec composite retourne la clé pure
        self.assertEqual(
            clamp_model("MODEL_PROMETHEUS:medium", {"_echo_model_policy": "AUTO:MODEL_APOLLO"}),
            MODEL_APOLLO,
        )
        self.assertEqual(
            clamp_model("MODEL_PROMETHEUS:medium", {"_echo_model_policy": "AUTO:MODEL_ATHENA"}),
            MODEL_PROMETHEUS,
        )
        self.assertEqual(
            clamp_model("MODEL_PROMETHEUS:medium", {"_echo_model_policy": "MANUAL:MODEL_ZEPHYR"}),
            MODEL_ZEPHYR,
        )


class TestCascadeAndSubagentThinking(unittest.IsolatedAsyncioTestCase):
    """Contrats 6 et 7 : call_cascade et cycle de vie thinking dans EchoSubagentController."""

    async def test_06_call_cascade_clamping_does_not_leak_nominal_thinking(self) -> None:
        ok_resp = {"candidates": [{"content": {"role": "model", "parts": [{"text": "OK"}]}}]}
        with _IsolatedEchoEnv():
            # 1. Clamping MODEL_PROMETHEUS (nominal medium) -> MODEL_ZEPHYR (nominal high) : pas de fuite "medium"
            captured: List[Dict[str, Any]] = []

            async def _fake_call(user_id, target_model, payload, **kwargs):
                captured.append(
                    {
                        "target_model": target_model,
                        "requested_thinking": kwargs.get("requested_thinking"),
                    }
                )
                return ok_resp

            with mock.patch.object(EchoEngineRouter, "call", side_effect=_fake_call):
                payload_nominal = {
                    "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
                }
                _, used, reason = await dispatch_tool_cascade(
                    target_model_key=MODEL_PROMETHEUS,
                    payload=payload_nominal,
                    user_id="u_cascade",
                    metadata={"_echo_model_policy": "AUTO:MODEL_ZEPHYR"},
                )
                self.assertEqual(used, MODEL_ZEPHYR)
                self.assertIn("policy", reason or "")
                self.assertIsNone(captured[-1]["requested_thinking"])

                # 2. Préservation de override_thinking explicite ("low") malgré le clamping
                payload_plain = {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]}
                await dispatch_tool_cascade(
                    target_model_key=MODEL_PROMETHEUS,
                    payload=payload_plain,
                    user_id="u_cascade",
                    metadata={"_echo_model_policy": "AUTO:MODEL_ZEPHYR"},
                    override_thinking="low",
                )
                self.assertEqual(captured[-1]["target_model"], MODEL_ZEPHYR)
                self.assertEqual(captured[-1]["requested_thinking"], "low")

                # 3. Override explicite via kwarg override_thinking sans generationConfig legacy
                payload_custom = {
                    "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
                }
                await dispatch_tool_cascade(
                    target_model_key=MODEL_PROMETHEUS,
                    payload=payload_custom,
                    user_id="u_cascade",
                    metadata={"_echo_model_policy": "AUTO:MODEL_ZEPHYR"},
                    override_thinking="low",
                )
                self.assertEqual(captured[-1]["target_model"], MODEL_ZEPHYR)
                self.assertEqual(captured[-1]["requested_thinking"], "low")

    async def test_07_subagent_thinking_lifecycle_deliver_run_resume_and_reset(self) -> None:
        with _IsolatedEchoEnv():
            user_id = "u_sub_think"
            chat_id = "c_sub_think"
            sid = "sub_alpha"
            state = EchoStateManager(user_id=user_id, chat_id=chat_id)
            meta_arg = {"_echo_model_policy": "AUTO:MODEL_ATHENA"}
            user_arg = {"id": user_id}

            cascade_calls: List[Dict[str, Any]] = []

            async def _fake_call_cascade(_user_id, target_model_key, _payload, **kwargs):
                cascade_calls.append(
                    {
                        "target_model_key": target_model_key,
                        "override_thinking": kwargs.get("requested_thinking"),
                    }
                )
                return (
                    {"candidates": [{"content": {"role": "model", "parts": [{"text": "Réponse OK"}]}}]},
                    target_model_key,
                    "gemini-codeassist",
                )

            with mock.patch.object(EchoEngineRouter, "call_cascade", side_effect=_fake_call_cascade):
                # 1. Création / run_or_resume avec MODEL_APOLLO:low
                res1 = await EchoSubagentController.run_or_resume(
                    sub_sid=sid,
                    task="Analyse rapide",
                    user_id=user_id,
                    chat_id=chat_id,
                    target_model_key="MODEL_APOLLO:low",
                    allowed_tools=[],
                    __user__=user_arg,
                    __metadata__=meta_arg,
                )
                self.assertEqual(res1["status"]["status"], "success")
                meta1 = get_subagent_meta(state, sid)
                self.assertEqual(meta1["model_key"], MODEL_APOLLO)
                self.assertEqual(meta1["thinking_level"], "low")
                self.assertEqual(cascade_calls[-1], {"target_model_key": MODEL_APOLLO, "override_thinking": "low"})

                # 2. Mise à jour via deliver_to_subagent (steer) -> MODEL_APOLLO:high
                wake_box: List[Dict[str, Any]] = []
                d_res = EchoSubagentController.deliver_to_subagent(
                    state=state,
                    user_id=user_id,
                    chat_id=chat_id,
                    target_sid=sid,
                    content="Passe en high",
                    target_model_key="MODEL_APOLLO:high",
                    wake_box=wake_box,
                    __metadata__=meta_arg,
                )
                self.assertEqual(d_res["thinking_level"], "high")
                self.assertEqual(wake_box[0]["target_sid"], sid)
                meta2 = get_subagent_meta(state, sid)
                self.assertEqual(meta2["model_key"], MODEL_APOLLO)
                self.assertEqual(meta2["thinking_level"], "high")

                # 2b. Handoff via deliver_to_subagent propage target_thinking_level dans handoff_box
                handoff_box: List[Dict[str, Any]] = []
                h_res = EchoSubagentController.deliver_to_subagent(
                    state=state,
                    user_id=user_id,
                    chat_id=chat_id,
                    target_sid=sid,
                    content="Relais",
                    target_model_key="MODEL_APOLLO:high",
                    mode="handoff",
                    handoff_box=handoff_box,
                    __metadata__=meta_arg,
                )
                self.assertEqual(h_res["status"], "handoff_scheduled")
                self.assertEqual(handoff_box[0]["target_thinking_level"], "high")

                # 3. Resume sans surcharge -> conserve "high"
                await EchoSubagentController.run_or_resume(
                    sub_sid=sid,
                    task="Continue sans changer le modèle",
                    user_id=user_id,
                    chat_id=chat_id,
                    target_model_key=None,
                    __user__=user_arg,
                    __metadata__=meta_arg,
                )
                meta3 = get_subagent_meta(state, sid)
                self.assertEqual(meta3["thinking_level"], "high")
                self.assertEqual(cascade_calls[-1], {"target_model_key": MODEL_APOLLO, "override_thinking": "high"})

                # 4. Changement de modèle nu via deliver_to_subagent -> réinitialisation à None
                d_reset = EchoSubagentController.deliver_to_subagent(
                    state=state,
                    user_id=user_id,
                    chat_id=chat_id,
                    target_sid=sid,
                    content="Bascule vers Prometheus",
                    target_model_key=MODEL_PROMETHEUS,
                    __metadata__=meta_arg,
                )
                self.assertIsNone(d_reset["thinking_level"])
                self.assertIsNone(get_subagent_meta(state, sid)["thinking_level"])

                # 5. Changement de modèle nu via run_or_resume (après restauration de "high" pour tester le chemin run_or_resume)
                save_subagent_meta(
                    state,
                    sid,
                    {**get_subagent_meta(state, sid), "model_key": MODEL_APOLLO, "thinking_level": "high"},
                )
                await EchoSubagentController.run_or_resume(
                    sub_sid=sid,
                    task="Passe sur Prometheus nu",
                    user_id=user_id,
                    chat_id=chat_id,
                    target_model_key=MODEL_PROMETHEUS,
                    __user__=user_arg,
                    __metadata__=meta_arg,
                )
                meta5 = get_subagent_meta(state, sid)
                self.assertEqual(meta5["model_key"], MODEL_PROMETHEUS)
                self.assertIsNone(meta5["thinking_level"])
                self.assertEqual(cascade_calls[-1], {"target_model_key": MODEL_PROMETHEUS, "override_thinking": None})

                # 6. Vérification directe EchoAgentRunner.run_slice avec thinking_level="low" sur un sid dédié
                sid_direct = "sub_direct_slice"
                dispatcher = StandardToolDispatcher(
                    sid=sid_direct,
                    chat_id=chat_id,
                    user_id=user_id,
                    state=state,
                    sub_tools={},
                    body_tools_specs=[],
                    events=None,
                    current_model_key=MODEL_APOLLO,
                    allowed_tools=[],
                    __user__=user_arg,
                    __metadata__=meta_arg,
                )
                slice_res = await EchoAgentRunner.run_slice(
                    sid=sid_direct,
                    chat_id=chat_id,
                    user_id=user_id,
                    role_id="delegate",
                    history=[{"role": "user", "parts": [{"text": "Direct slice"}]}],
                    state=state,
                    dispatcher=dispatcher,
                    final_system="Système test",
                    current_model_key=MODEL_APOLLO,
                    thinking_level="low",
                    slice_max_turns=2,
                    __metadata__=meta_arg,
                )
                self.assertEqual(slice_res["status"]["status"], "success")
                self.assertEqual(cascade_calls[-1], {"target_model_key": MODEL_APOLLO, "override_thinking": "low"})


class TestOrchestratorThinkingPolicyAndUiDisplay(unittest.TestCase):
    """Contrat 8 : UserValves.THINKING_POLICY et _get_ui_display sans ca_model_id."""

    def setUp(self) -> None:
        self.orch_mod = _load_orchestrator_module()

    def test_08_user_valves_thinking_policy_defaults_and_choices(self) -> None:
        uv_cls = self.orch_mod.Pipe.UserValves
        default_uv = uv_cls()
        self.assertEqual(default_uv.THINKING_POLICY, "AUTO")
        self.assertEqual(
            get_args(uv_cls.model_fields["THINKING_POLICY"].annotation),
            ("AUTO", "DEFAULT", "CUT", "BOOST", "MAX"),
        )

        for pol in ("AUTO", "DEFAULT", "CUT", "BOOST", "MAX"):
            self.assertEqual(uv_cls(THINKING_POLICY=pol).THINKING_POLICY, pol)

        with self.assertRaises(ValidationError):
            uv_cls(THINKING_POLICY="ULTRA")

    def test_09_pipe_ui_display_shows_ai_studio_and_effective_thinking_without_ca_id(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_orch_ui"
            chat_id = "c_orch_ui"
            statuses: List[str] = []

            async def _fake_stream(_self, user_id, target_model, payload, **_kwargs):
                yield {
                    "candidates": [{"content": {"parts": [{"text": "OK UI"}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
                }

            async def _capture_emitter(ev: dict) -> None:
                if isinstance(ev, dict) and ev.get("type") == "status":
                    desc = (ev.get("data") or {}).get("description")
                    if desc:
                        statuses.append(desc)

            async def _run_with_policy(pol: str, api_priority: str = "FLEX") -> List[str]:
                statuses.clear()
                body = {
                    "messages": [{"id": "u_m1", "role": "user", "content": "Test"}],
                    "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u_m1", "_echo_user_msg_updated_at": 1000},
                }
                uv = pipe.UserValves(
                    COGNITIVE_MODE="MANUAL",
                    COGNITIVE_MODEL=MODEL_ATHENA,
                    THINKING_POLICY=pol,
                    API_PRIORITY=api_priority,
                )
                out = []
                async for chunk in pipe.pipe(
                    body=body,
                    __user__={"id": user_id, "valves": uv},
                    __metadata__=dict(body["metadata"]),
                    __event_emitter__=_capture_emitter,
                    __chat_id__=chat_id,
                    __message_id__="a_m1",
                ):
                    out.append(chunk)
                return list(statuses)

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                s_auto = asyncio.run(_run_with_policy("AUTO"))
                s_default = asyncio.run(_run_with_policy("DEFAULT"))
                s_max = asyncio.run(_run_with_policy("MAX"))
                s_standard = asyncio.run(_run_with_policy("DEFAULT", "STANDARD"))
                s_priority = asyncio.run(_run_with_policy("BOOST", "PRIORITY"))

            self.assertTrue(
                any("Athena · Code Assist - gemini-4-carbon - medium - flex" in s for s in s_auto),
                f"Statut AUTO attendu absent dans {s_auto}",
            )
            self.assertTrue(
                any("Athena · Code Assist - gemini-4-carbon - medium - flex" in s for s in s_default),
                f"Statut attendu absent dans {s_default}",
            )
            self.assertFalse(
                any("gemini-4-carbon-high" in s for s in s_default),
                f"ca_model_id ne doit pas apparaître dans {s_default}",
            )
            self.assertTrue(
                any("Athena · Code Assist - gemini-4-carbon - high - flex" in s for s in s_max),
                f"Statut MAX attendu absent dans {s_max}",
            )
            self.assertFalse(
                any("gemini-4-carbon-high" in s for s in s_max),
                f"ca_model_id ne doit pas apparaître dans {s_max}",
            )
            self.assertTrue(
                any("Athena · Code Assist - gemini-4-carbon - medium - standard" in s for s in s_standard),
                f"Statut STANDARD attendu absent dans {s_standard}",
            )
            self.assertTrue(
                any("Athena · Code Assist - gemini-4-carbon - high - priority" in s for s in s_priority),
                f"Statut PRIORITY attendu absent dans {s_priority}",
            )


def _clean_owui_schema_props(schema: dict) -> None:
    """Reproduit clean_properties d'Open WebUI (aplatissement anyOf nullable -> enum)."""
    if not isinstance(schema, dict):
        return
    if "anyOf" in schema:
        non_null = [t for t in schema["anyOf"] if t.get("type") != "null"]
        if len(non_null) == 1:
            schema.update(non_null[0])
            del schema["anyOf"]
        else:
            schema["anyOf"] = non_null
    if "properties" in schema:
        for prop_schema in schema["properties"].values():
            _clean_owui_schema_props(prop_schema)
    if "items" in schema:
        _clean_owui_schema_props(schema["items"])


def _build_owui_tool_spec_from_method(method: Any) -> dict:
    """Génère une spec OpenAI-Pydantic d'outil via inspect.signature + TypeAdapter + normalisation OWUI."""
    sig = inspect.signature(method)
    hints = get_type_hints(method)
    properties: Dict[str, Any] = {}
    required: List[str] = []
    for pname, param in sig.parameters.items():
        if pname in ("self", "__user__", "__chat_id__", "__metadata__", "__event_emitter__", "__event_call__"):
            continue
        ann = hints.get(pname, Any)
        prop_schema = copy.deepcopy(TypeAdapter(ann).json_schema())
        _clean_owui_schema_props(prop_schema)
        properties[pname] = prop_schema
        if param.default is inspect.Parameter.empty:
            required.append(pname)
    return {
        "type": "function",
        "function": {
            "name": method.__name__,
            "description": inspect.getdoc(method) or "",
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


class TestLot2ToolsSchemasAndGuides(unittest.TestCase):
    """Validation Lot 2 : Signatures/Schémas JSON des 5 outils, filtrage convert_owui_tools et guides."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.agent_engine_mod = _load_tool_module("tool_thinking_agent_engine", "agent_engine_tool.py")
        cls.agent_orch_mod = _load_tool_module("tool_thinking_agent_orch", "agent_orchestration_tool.py")
        cls.web_search_mod = _load_tool_module("tool_thinking_web_search", "sovereign_web_search.py")

    def test_10_tools_signatures_type_adapters_defaults_and_docstrings(self) -> None:
        ae_tools = self.agent_engine_mod.Tools
        ao_tools = self.agent_orch_mod.Tools
        sws_tools = self.web_search_mod.Tools

        pure_models = ("MODEL_ZEPHYR", "MODEL_APOLLO", "MODEL_PROMETHEUS", "MODEL_ATHENA")

        # 1. delegate_to_agent
        fn_delegate = ae_tools.delegate_to_agent
        sig_delegate = inspect.signature(fn_delegate)
        hints_delegate = get_type_hints(fn_delegate)
        self.assertIsNone(sig_delegate.parameters["target_model_key"].default)
        self.assertIs(get_origin(hints_delegate["target_model_key"]), Union)
        self.assertIn(type(None), get_args(hints_delegate["target_model_key"]))
        schema_del = TypeAdapter(hints_delegate["target_model_key"]).json_schema()
        self.assertEqual(schema_del["anyOf"][0]["enum"], list(ECHO_MODEL_THINKING_ENUM))
        self.assertIn("tool_advisor", inspect.getdoc(fn_delegate) or "")

        # 2. control_subagents
        fn_ctrl = ae_tools.control_subagents
        sig_ctrl = inspect.signature(fn_ctrl)
        hints_ctrl = get_type_hints(fn_ctrl)
        self.assertIsNone(sig_ctrl.parameters["target_model_key"].default)
        self.assertIs(get_origin(hints_ctrl["target_model_key"]), Union)
        self.assertIn(type(None), get_args(hints_ctrl["target_model_key"]))
        schema_ctrl = TypeAdapter(hints_ctrl["target_model_key"]).json_schema()
        self.assertEqual(schema_ctrl["anyOf"][0]["enum"], list(ECHO_MODEL_THINKING_ENUM))
        self.assertTrue((inspect.getdoc(fn_ctrl) or "").strip())

        # 3. consult_council
        fn_council = ao_tools.consult_council
        sig_council = inspect.signature(fn_council)
        hints_council = get_type_hints(fn_council)
        self.assertEqual(sig_council.parameters["target_model"].default, "MODEL_PROMETHEUS:medium")
        self.assertEqual(sig_council.parameters["synthesis_model"].default, "MODEL_PROMETHEUS")
        self.assertEqual(
            TypeAdapter(hints_council["target_model"]).json_schema()["enum"],
            list(ECHO_MODEL_THINKING_ENUM),
        )
        self.assertEqual(
            TypeAdapter(hints_council["synthesis_model"]).json_schema()["enum"],
            list(pure_models),
        )
        self.assertTrue((inspect.getdoc(fn_council) or "").strip())

        # 4. consult_phalanx
        fn_phalanx = ao_tools.consult_phalanx
        sig_phalanx = inspect.signature(fn_phalanx)
        hints_phalanx = get_type_hints(fn_phalanx)
        self.assertEqual(sig_phalanx.parameters["strategist_model"].default, "MODEL_PROMETHEUS:medium")
        self.assertEqual(sig_phalanx.parameters["worker_model"].default, "MODEL_APOLLO:medium")
        self.assertEqual(
            TypeAdapter(hints_phalanx["strategist_model"]).json_schema()["enum"],
            list(ECHO_MODEL_THINKING_ENUM),
        )
        self.assertEqual(
            TypeAdapter(hints_phalanx["worker_model"]).json_schema()["enum"],
            list(ECHO_MODEL_THINKING_ENUM),
        )
        self.assertTrue((inspect.getdoc(fn_phalanx) or "").strip())

        # 5. delegate_deep_research
        fn_deep = sws_tools.delegate_deep_research
        sig_deep = inspect.signature(fn_deep)
        hints_deep = get_type_hints(fn_deep)
        self.assertEqual(sig_deep.parameters["target_model_key"].default, "MODEL_PROMETHEUS:medium")
        self.assertEqual(
            TypeAdapter(hints_deep["target_model_key"]).json_schema()["enum"],
            list(ECHO_MODEL_THINKING_ENUM),
        )
        self.assertTrue((inspect.getdoc(fn_deep) or "").strip())

    def test_11_convert_owui_tools_filters_real_5_tool_schemas(self) -> None:
        methods = [
            self.agent_engine_mod.Tools.delegate_to_agent,
            self.agent_engine_mod.Tools.control_subagents,
            self.agent_orch_mod.Tools.consult_council,
            self.agent_orch_mod.Tools.consult_phalanx,
            self.web_search_mod.Tools.delegate_deep_research,
        ]
        raw_specs = [_build_owui_tool_spec_from_method(m) for m in methods]

        expected_zephyr = [c for c in ECHO_MODEL_THINKING_ENUM if c.startswith("MODEL_ZEPHYR:")]
        expected_apollo = [
            c for c in ECHO_MODEL_THINKING_ENUM if c.split(":", 1)[0] in (MODEL_ZEPHYR, MODEL_APOLLO)
        ]

        # Politique MANUAL:MODEL_ZEPHYR
        res_manual = convert_owui_tools(raw_specs, model_policy="MANUAL:MODEL_ZEPHYR")
        decls_manual = {d["name"]: d["parameters"]["properties"] for d in res_manual[0]["functionDeclarations"]}
        self.assertEqual(decls_manual["delegate_to_agent"]["target_model_key"]["enum"], expected_zephyr)
        self.assertEqual(decls_manual["control_subagents"]["target_model_key"]["enum"], expected_zephyr)
        self.assertEqual(decls_manual["consult_council"]["target_model"]["enum"], expected_zephyr)
        self.assertEqual(decls_manual["consult_council"]["synthesis_model"]["enum"], [MODEL_ZEPHYR])
        self.assertEqual(decls_manual["consult_phalanx"]["strategist_model"]["enum"], expected_zephyr)
        self.assertEqual(decls_manual["consult_phalanx"]["worker_model"]["enum"], expected_zephyr)
        self.assertEqual(decls_manual["delegate_deep_research"]["target_model_key"]["enum"], expected_zephyr)

        # Politique AUTO:MODEL_APOLLO
        res_auto = convert_owui_tools(raw_specs, model_policy="AUTO:MODEL_APOLLO")
        decls_auto = {d["name"]: d["parameters"]["properties"] for d in res_auto[0]["functionDeclarations"]}
        self.assertEqual(decls_auto["delegate_to_agent"]["target_model_key"]["enum"], expected_apollo)
        self.assertEqual(decls_auto["control_subagents"]["target_model_key"]["enum"], expected_apollo)
        self.assertEqual(decls_auto["consult_council"]["target_model"]["enum"], expected_apollo)
        self.assertEqual(decls_auto["consult_council"]["synthesis_model"]["enum"], [MODEL_ZEPHYR, MODEL_APOLLO])
        self.assertEqual(decls_auto["consult_phalanx"]["strategist_model"]["enum"], expected_apollo)
        self.assertEqual(decls_auto["consult_phalanx"]["worker_model"]["enum"], expected_apollo)
        self.assertEqual(decls_auto["delegate_deep_research"]["target_model_key"]["enum"], expected_apollo)

    def test_12_tool_guides_manager_loads_lot2_guides(self) -> None:
        guides = EchoToolGuidesManager.load_all_guides(force_reload=True)
        min_guide_versions = {
            "agent_orchestration": "6.38.1.1",
            "echo_ui_guide": "6.38.0.1",
            "web_search_and_browsing": "6.37.0.1",
        }
        for domain_id, min_ver in min_guide_versions.items():
            self.assertIn(domain_id, guides, f"Guide {domain_id} manquant")
            self.assertRegex(guides[domain_id]["version"], r"^\d+\.\d+\.\d+\.\d+$")
            self.assertGreaterEqual(
                tuple(int(x) for x in guides[domain_id]["version"].split(".")),
                tuple(int(x) for x in min_ver.split(".")),
            )

        g_orch = guides["agent_orchestration"]
        self.assertIn("MODEL_*:level", g_orch["body"])
        self.assertIn("thinking_policy", g_orch["keywords"])
        self.assertIn("15 combinaisons", g_orch["body"])
        self.assertIn("Boost Thinking", g_orch["body"])
        self.assertIn("AUTO", g_orch["body"])
        self.assertNotIn("MODEL_ATHENA:xhigh", g_orch["body"])

        g_ui = guides["echo_ui_guide"]
        self.assertIn("Politique de réflexion", g_ui["body"])
        self.assertIn("AUTO", g_ui["body"])
        self.assertIn("DEFAULT", g_ui["body"])
        self.assertIn("MAX", g_ui["body"])
        self.assertIn("Boost ponctuel", g_ui["body"])

        g_web = guides["web_search_and_browsing"]
        self.assertIn("MODEL_*:level", g_web["body"])
        self.assertIn("MODEL_PROMETHEUS:medium", g_web["body"])


class TestOrchestratorThinkingBoostAndSessionClone(unittest.TestCase):
    """Contrats 13 à 16 : Schéma dynamique adapt_cognition, Boost éphémère & Purge Clone."""

    def setUp(self) -> None:
        self.orch_mod = _load_orchestrator_module()

    @staticmethod
    def _make_sse_event(parts: List[dict]) -> dict:
        return {
            "candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 6, "totalTokenCount": 18},
        }

    @staticmethod
    def _find_ncl_tool(payload: dict) -> Optional[dict]:
        for group in payload.get("tools") or []:
            decls = group.get("functionDeclarations") or group.get("function_declarations") or []
            for d in decls:
                if d.get("name") == "adapt_cognition":
                    return d
        return None

    def test_13_ncl_schema_dynamic_thinking_exposure(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            captured_payloads: List[dict] = []

            async def _fake_stream(_self, user_id, target_model, payload, **_kwargs):
                captured_payloads.append(copy.deepcopy(payload))
                yield self._make_sse_event([{"text": "OK"}])

            async def _noop_emitter(_ev: dict) -> None:
                return None

            async def _run_case(
                chat_id: str,
                cog_mode: str,
                think_pol: str,
                initial_model: Optional[str],
            ) -> Optional[dict]:
                user_id = "u_ncl_schema"
                if initial_model:
                    sm = EchoStateManager(user_id, chat_id)
                    sm.save_session_setting("last_model_id", initial_model)
                captured_payloads.clear()
                body = {
                    "messages": [{"id": "u1", "role": "user", "content": "Test schema"}],
                    "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u1", "_echo_user_msg_updated_at": 1000},
                }
                uv = pipe.UserValves(
                    COGNITIVE_MODE=cog_mode,
                    COGNITIVE_MODEL=MODEL_ATHENA,
                    THINKING_POLICY=think_pol,
                )
                async for _ in pipe.pipe(
                    body=body,
                    __user__={"id": user_id, "valves": uv},
                    __metadata__=dict(body["metadata"]),
                    __event_emitter__=_noop_emitter,
                    __chat_id__=chat_id,
                    __message_id__="a1",
                ):
                    pass
                return self._find_ncl_tool(captured_payloads[0])

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                # 1) AUTO + AUTO sur MODEL_APOLLO
                ncl_1 = asyncio.run(_run_case("c_schema_1", "AUTO", "AUTO", MODEL_APOLLO))
                self.assertIsNotNone(ncl_1)
                props_1 = ncl_1["parameters"]["properties"]
                req_1 = ncl_1["parameters"]["required"]
                self.assertEqual(props_1["thinking"]["enum"], ["default", "boost"])
                self.assertNotIn("target_model", req_1)
                self.assertIn("transition_plan", req_1)
                self.assertNotIn("raison", props_1)

                # 2) AUTO + AUTO sur MODEL_ZEPHYR (1er message sans last_model_id)
                ncl_2 = asyncio.run(_run_case("c_schema_2", "AUTO", "AUTO", None))
                self.assertIsNotNone(ncl_2)
                props_2 = ncl_2["parameters"]["properties"]
                req_2 = ncl_2["parameters"]["required"]
                self.assertEqual(props_2["thinking"]["enum"], ["default", "boost"])
                self.assertEqual(req_2, ["target_model", "transition_plan"])
                self.assertNotIn("raison", props_2)

                # 3) AUTO + DEFAULT sur MODEL_APOLLO
                ncl_3 = asyncio.run(_run_case("c_schema_3", "AUTO", "DEFAULT", MODEL_APOLLO))
                self.assertIsNotNone(ncl_3)
                self.assertNotIn("thinking", ncl_3["parameters"]["properties"])

                # 4) MANUAL + AUTO sur MODEL_APOLLO
                ncl_4 = asyncio.run(_run_case("c_schema_4", "MANUAL", "AUTO", MODEL_APOLLO))
                self.assertIsNotNone(ncl_4)
                props_4 = ncl_4["parameters"]["properties"]
                req_4 = ncl_4["parameters"]["required"]
                self.assertNotIn("target_model", props_4)
                self.assertEqual(props_4["thinking"]["enum"], ["boost"])
                self.assertEqual(req_4, ["thinking", "transition_plan"])
                self.assertNotIn("raison", props_4)

                # 5) MANUAL + AUTO sur MODEL_ZEPHYR -> absent
                uv_zephyr = pipe.UserValves(
                    COGNITIVE_MODE="MANUAL",
                    COGNITIVE_MODEL=MODEL_ZEPHYR,
                    THINKING_POLICY="AUTO",
                )
                captured_payloads.clear()
                body_5 = {
                    "messages": [{"id": "u5", "role": "user", "content": "Test schema 5"}],
                    "metadata": {"chat_id": "c_schema_5", "_echo_user_msg_id": "u5", "_echo_user_msg_updated_at": 1000},
                }

                async def _run_5() -> None:
                    async for _ in pipe.pipe(
                        body=body_5,
                        __user__={"id": "u_ncl_schema", "valves": uv_zephyr},
                        __metadata__=dict(body_5["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__="c_schema_5",
                        __message_id__="a5",
                    ):
                        pass

                asyncio.run(_run_5())
                self.assertIsNone(self._find_ncl_tool(captured_payloads[0]))

    def test_14_intra_model_boost_and_turn_lock_lifecycle(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_boost_life"
            chat_id = "c_boost_life"
            sm = EchoStateManager(user_id, chat_id)
            sm.save_session_setting("last_model_id", MODEL_APOLLO)

            captured_payloads: List[dict] = []
            captured_kwargs: List[dict] = []
            statuses: List[str] = []
            scripted_parts: List[List[dict]] = [
                # Tour 1, appel 1 : boost intra-modèle sans target_model
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"thinking": "boost", "transition_plan": "Analyse dense"},
                        },
                        "thoughtSignature": "sig-boost-1",
                    }
                ],
                # Tour 1, appel 2 : appel d'outil externe
                [
                    {
                        "functionCall": {
                            "name": "dummy_tool",
                            "args": {"q": "check"},
                        },
                        "thoughtSignature": "sig-tool-1",
                    }
                ],
                # Tour 1, sous-tour d'outil (is_tool_continuation=True) : réponse finale
                [{"text": "Réponse Tour 1"}],
                # Tour 2 (nouveau message utilisateur) : retour nominal
                [{"text": "Réponse Tour 2"}],
            ]

            async def _fake_stream(_self, user_id, target_model, payload, **_kwargs):
                captured_payloads.append(copy.deepcopy(payload))
                captured_kwargs.append(dict(_kwargs))
                parts = scripted_parts.pop(0)
                yield self._make_sse_event(parts)

            async def _capture_emitter(ev: dict) -> None:
                if isinstance(ev, dict) and ev.get("type") == "status":
                    desc = (ev.get("data") or {}).get("description")
                    if desc:
                        statuses.append(desc)

            uv = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")

            async def _run_lifecycle():
                # Tour 1 (appel 1 -> boost -> appel 2 dummy_tool)
                body_1 = {
                    "messages": [{"id": "u1", "role": "user", "content": "Analyse difficile"}],
                    "tools": [{"type": "function", "function": {"name": "dummy_tool", "description": "Dummy", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}],
                    "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u1", "_echo_user_msg_updated_at": 1000},
                }
                emitted_tc_id = None
                async for chunk in pipe.pipe(
                    body=body_1,
                    __user__={"id": user_id, "valves": uv},
                    __metadata__=dict(body_1["metadata"]),
                    __event_emitter__=_capture_emitter,
                    __chat_id__=chat_id,
                    __message_id__="a1",
                ):
                    if isinstance(chunk, dict):
                        choices = chunk.get("choices") or []
                        if choices:
                            tcs = (choices[0].get("delta") or {}).get("tool_calls") or []
                            if tcs and tcs[0].get("id"):
                                emitted_tc_id = tcs[0]["id"]

                # Tour 1 sous-tour d'outil (is_tool_continuation=True)
                body_1_tool = {
                    "messages": [
                        {"id": "u1", "role": "user", "content": "Analyse difficile"},
                        {
                            "id": "a1",
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": emitted_tc_id,
                                    "type": "function",
                                    "function": {"name": "dummy_tool", "arguments": '{"q": "check"}'},
                                }
                            ],
                        },
                        {"role": "tool", "tool_call_id": emitted_tc_id, "name": "dummy_tool", "content": '{"ok": true}'},
                    ],
                    "tools": body_1["tools"],
                    "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u1", "_echo_user_msg_updated_at": 1000},
                }
                async for _ in pipe.pipe(
                    body=body_1_tool,
                    __user__={"id": user_id, "valves": uv},
                    __metadata__=dict(body_1_tool["metadata"]),
                    __event_emitter__=_capture_emitter,
                    __chat_id__=chat_id,
                    __message_id__="a1",
                ):
                    pass

                # Tour 2 (nouveau message utilisateur)
                body_2 = {
                    "messages": [
                        {"id": "u1", "role": "user", "content": "Analyse difficile"},
                        {"id": "a1", "role": "assistant", "content": "Réponse Tour 1"},
                        {"id": "u2", "role": "user", "content": "Question simple"},
                    ],
                    "tools": body_1["tools"],
                    "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u2", "_echo_user_msg_updated_at": 2000},
                }
                async for _ in pipe.pipe(
                    body=body_2,
                    __user__={"id": user_id, "valves": uv},
                    __metadata__=dict(body_2["metadata"]),
                    __event_emitter__=_capture_emitter,
                    __chat_id__=chat_id,
                    __message_id__="a2",
                ):
                    pass

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
                mock.patch.object(
                    self.orch_mod.Orchestrator,
                    "_mutate_context_identity",
                    autospec=True,
                    side_effect=self.orch_mod.Orchestrator._mutate_context_identity,
                ) as mutate_spy,
            ):
                asyncio.run(_run_lifecycle())

            self.assertEqual(len(captured_payloads), 4)
            for _pl, _kw in zip(captured_payloads, captured_kwargs):
                self.assertNotIn("generationConfig", _pl)
                self.assertIs(_kw.get("include_thoughts"), True)
                self.assertEqual(_kw.get("thinking_policy"), "AUTO")
                self.assertIs(_kw.get("is_fallback"), False)
            # Tour 1 appel 1 : nominal (turn_boost=False)
            self.assertIs(captured_kwargs[0].get("turn_boost"), False)
            # Tour 1 appel 2 : boosté (turn_boost=True), schéma tools strictement immuable (cache préservé)
            self.assertIs(captured_kwargs[1].get("turn_boost"), True)
            self.assertEqual(captured_payloads[1]["tools"], captured_payloads[0]["tools"])
            fr_success = [
                p["functionResponse"]["response"]
                for p in captured_payloads[1]["contents"][-1]["parts"]
                if "functionResponse" in p
            ]
            self.assertTrue(
                any(
                    r.get("status") == "success"
                    and r.get("thinking") == "boost"
                    and r.get("plan") == "Analyse dense"
                    and "Boost Thinking activé" in r.get("result", "")
                    for r in fr_success
                ),
                f"Réponse canonique de succès attendue absente dans {fr_success}",
            )
            self.assertTrue(
                any(
                    "🚀 Instant Boost Thinking" in s
                    and "Apollo · Code Assist - gemini-helium - xhigh - auto" in s
                    for s in statuses
                ),
                f"Statut Boost attendu absent dans {statuses}",
            )
            mutate_spy.assert_not_called()
            # Tour 1 sous-tour d'outil : persistance du boost (turn_boost=True) et schéma tools immuable
            self.assertIs(captured_kwargs[2].get("turn_boost"), True)
            self.assertEqual(captured_payloads[2]["tools"], captured_payloads[0]["tools"])
            # Tour 2 : retour automatique au nominal (turn_boost=False) et schéma tools identique
            self.assertIs(captured_kwargs[3].get("turn_boost"), False)
            self.assertEqual(captured_payloads[3]["tools"], captured_payloads[0]["tools"])
            ncl_turn2 = self._find_ncl_tool(captured_payloads[3])
            self.assertIsNotNone(ncl_turn2)
            self.assertIn("thinking", ncl_turn2["parameters"]["properties"])

    def test_15_model_escalation_resets_boost_and_guards(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_boost_guards"

            async def _noop_emitter(_ev: dict) -> None:
                return None

            # Cas A : Boost sur MODEL_APOLLO puis escalade vers MODEL_PROMETHEUS (sans thinking) -> reset boost à 0
            chat_a = "c_guard_a"
            EchoStateManager(user_id, chat_a).save_session_setting("last_model_id", MODEL_APOLLO)
            payloads_a: List[dict] = []
            kwargs_a: List[dict] = []
            parts_a: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"thinking": "boost", "transition_plan": "Boost 1"},
                        },
                        "thoughtSignature": "sig-a1",
                    }
                ],
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"target_model": MODEL_PROMETHEUS, "transition_plan": "Escalade Prométhée"},
                        },
                        "thoughtSignature": "sig-a2",
                    }
                ],
                [{"text": "Terminé sur Prométhée"}],
            ]

            async def _stream_a(_self, user_id, target_model, payload, **_kwargs):
                payloads_a.append(copy.deepcopy(payload))
                kwargs_a.append(dict(_kwargs))
                yield self._make_sse_event(parts_a.pop(0))

            uv_auto = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")
            body_a = {
                "messages": [{"id": "ua", "role": "user", "content": "Escalade après boost"}],
                "metadata": {"chat_id": chat_a, "_echo_user_msg_id": "ua", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_stream_a),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run_a() -> None:
                    async for _ in pipe.pipe(
                        body=body_a,
                        __user__={"id": user_id, "valves": uv_auto},
                        __metadata__=dict(body_a["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_a,
                        __message_id__="aa",
                    ):
                        pass

                asyncio.run(_run_a())

            self.assertEqual(len(payloads_a), 3)
            self.assertNotIn("generationConfig", payloads_a[1])
            self.assertNotIn("generationConfig", payloads_a[2])
            self.assertIs(kwargs_a[1].get("turn_boost"), True)
            self.assertIs(kwargs_a[2].get("turn_boost"), False)
            self.assertIs(kwargs_a[1].get("include_thoughts"), True)
            self.assertIs(kwargs_a[2].get("include_thoughts"), True)
            self.assertEqual(EchoStateManager(user_id, chat_a).get_session_setting("turn_thinking_boost"), "0")

            # Cas B : Refus d'un double boost redondant
            chat_b = "c_guard_b"
            EchoStateManager(user_id, chat_b).save_session_setting("last_model_id", MODEL_APOLLO)
            payloads_b: List[dict] = []
            parts_b: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"thinking": "boost", "transition_plan": "Boost 1"},
                        },
                        "thoughtSignature": "sig-b1",
                    }
                ],
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"thinking": "boost", "transition_plan": "Double boost"},
                        },
                        "thoughtSignature": "sig-b2",
                    }
                ],
                [{"text": "Reprise après refus double boost"}],
            ]

            async def _stream_b(_self, user_id, target_model, payload, **_kwargs):
                payloads_b.append(copy.deepcopy(payload))
                yield self._make_sse_event(parts_b.pop(0))

            body_b = {
                "messages": [{"id": "ub", "role": "user", "content": "Double boost"}],
                "metadata": {"chat_id": chat_b, "_echo_user_msg_id": "ub", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_stream_b),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run_b() -> None:
                    async for _ in pipe.pipe(
                        body=body_b,
                        __user__={"id": user_id, "valves": uv_auto},
                        __metadata__=dict(body_b["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_b,
                        __message_id__="ab",
                    ):
                        pass

                asyncio.run(_run_b())

            self.assertEqual(len(payloads_b), 3)
            last_user_parts_b = payloads_b[2]["contents"][-1]["parts"]
            fr_b = [p["functionResponse"]["response"] for p in last_user_parts_b if "functionResponse" in p]
            self.assertTrue(
                any(
                    r.get("status") == "error"
                    and r.get("error_code") == "already_at_target"
                    and r.get("warning") == "Déjà au niveau demandé"
                    and r.get("result")
                    for r in fr_b
                )
            )

            # Cas C : Refus de thinking="boost" lorsque THINKING_POLICY="DEFAULT"
            chat_c = "c_guard_c"
            EchoStateManager(user_id, chat_c).save_session_setting("last_model_id", MODEL_APOLLO)
            payloads_c: List[dict] = []
            parts_c: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"target_model": MODEL_PROMETHEUS, "thinking": "boost", "transition_plan": "Boost interdit"},
                        },
                        "thoughtSignature": "sig-c1",
                    }
                ],
                [{"text": "Reprise après refus politique DEFAULT"}],
            ]

            async def _stream_c(_self, user_id, target_model, payload, **_kwargs):
                payloads_c.append(copy.deepcopy(payload))
                yield self._make_sse_event(parts_c.pop(0))

            uv_default = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="DEFAULT")
            body_c = {
                "messages": [{"id": "uc", "role": "user", "content": "Boost sous DEFAULT"}],
                "metadata": {"chat_id": chat_c, "_echo_user_msg_id": "uc", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_stream_c),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run_c() -> None:
                    async for _ in pipe.pipe(
                        body=body_c,
                        __user__={"id": user_id, "valves": uv_default},
                        __metadata__=dict(body_c["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_c,
                        __message_id__="ac",
                    ):
                        pass

                asyncio.run(_run_c())

            self.assertEqual(len(payloads_c), 2)
            last_user_parts_c = payloads_c[1]["contents"][-1]["parts"]
            fr_c = [p["functionResponse"]["response"] for p in last_user_parts_c if "functionResponse" in p]
            self.assertTrue(
                any(
                    r.get("status") == "error"
                    and r.get("error_code") == "boost_unavailable"
                    and "Boost Thinking indisponible" in r.get("result", "")
                    for r in fr_c
                )
            )

            # Cas D : Refus d'une redescente manuelle intra-modèle (thinking="default" sans target_model après boost)
            chat_d = "c_guard_d"
            EchoStateManager(user_id, chat_d).save_session_setting("last_model_id", MODEL_APOLLO)
            payloads_d: List[dict] = []
            kwargs_d: List[dict] = []
            parts_d: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"thinking": "boost", "transition_plan": "Boost initial"},
                        },
                        "thoughtSignature": "sig-d1",
                    }
                ],
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"thinking": "default", "transition_plan": "Tentative redescente"},
                        },
                        "thoughtSignature": "sig-d2",
                    }
                ],
                [{"text": "Maintenu en boost"}],
            ]

            async def _stream_d(_self, user_id, target_model, payload, **_kwargs):
                payloads_d.append(copy.deepcopy(payload))
                kwargs_d.append(dict(_kwargs))
                yield self._make_sse_event(parts_d.pop(0))

            body_d = {
                "messages": [{"id": "ud", "role": "user", "content": "Redescente interdite"}],
                "metadata": {"chat_id": chat_d, "_echo_user_msg_id": "ud", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_stream_d),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run_d() -> None:
                    async for _ in pipe.pipe(
                        body=body_d,
                        __user__={"id": user_id, "valves": uv_auto},
                        __metadata__=dict(body_d["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_d,
                        __message_id__="ad",
                    ):
                        pass

                asyncio.run(_run_d())

            self.assertEqual(len(payloads_d), 3)
            last_user_parts_d = payloads_d[2]["contents"][-1]["parts"]
            fr_d = [p["functionResponse"]["response"] for p in last_user_parts_d if "functionResponse" in p]
            self.assertTrue(
                any(
                    r.get("status") == "error"
                    and r.get("error_code") == "manual_downscale_forbidden"
                    and "automatique au tour Utilisateur suivant" in r.get("result", "")
                    for r in fr_d
                )
            )
            self.assertNotIn("generationConfig", payloads_d[2])
            self.assertIs(kwargs_d[2].get("turn_boost"), True)
            self.assertIs(kwargs_d[2].get("include_thoughts"), True)

    def test_15b_model_escalation_with_boost_combo(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_boost_combo"
            chat_id = "c_boost_combo"
            EchoStateManager(user_id, chat_id).save_session_setting("last_model_id", MODEL_APOLLO)
            payloads: List[dict] = []
            kwargs_combo: List[dict] = []
            parts_seq: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {
                                "target_model": MODEL_PROMETHEUS,
                                "thinking": "boost",
                                "transition_plan": "Escalade directe avec boost",
                            },
                        },
                        "thoughtSignature": "sig-combo-1",
                    }
                ],
                [{"text": "Réponse Prométhée boosté"}],
            ]

            async def _fake_stream(_self, user_id, target_model, payload, **_kwargs):
                payloads.append(copy.deepcopy(payload))
                kwargs_combo.append(dict(_kwargs))
                yield self._make_sse_event(parts_seq.pop(0))

            async def _noop_emitter(_ev: dict) -> None:
                return None

            uv_auto = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")
            body = {
                "messages": [{"id": "u_combo", "role": "user", "content": "Escalade + boost"}],
                "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u_combo", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(
                    self.orch_mod.EchoEngineRouter,
                    "has_active_credentials",
                    return_value=True,
                ),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run_combo() -> None:
                    async for _ in pipe.pipe(
                        body=body,
                        __user__={"id": user_id, "valves": uv_auto},
                        __metadata__=dict(body["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_id,
                        __message_id__="a_combo",
                    ):
                        pass

                asyncio.run(_run_combo())

            self.assertEqual(len(payloads), 2)
            self.assertNotIn("generationConfig", payloads[0])
            self.assertNotIn("generationConfig", payloads[1])
            self.assertIs(kwargs_combo[0].get("turn_boost"), False)
            self.assertIs(kwargs_combo[1].get("turn_boost"), True)
            self.assertIs(kwargs_combo[0].get("include_thoughts"), True)
            self.assertIs(kwargs_combo[1].get("include_thoughts"), True)
            self.assertEqual(EchoStateManager(user_id, chat_id).get_session_setting("turn_thinking_boost"), "1")

    def test_15c_zephyr_boost_guards_and_escalate_with_boost(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_zephyr_boost"
            uv_auto = pipe.UserValves(COGNITIVE_MODE="AUTO", COGNITIVE_MODEL=MODEL_ATHENA, THINKING_POLICY="AUTO")

            async def _noop_emitter(_ev: dict) -> None:
                return None

            async def _run_script(
                chat_id: str,
                msg_id: str,
                script: List[List[dict]],
                initial_model: Optional[str] = None,
                kwargs_out: Optional[List[dict]] = None,
            ) -> List[dict]:
                if initial_model:
                    EchoStateManager(user_id, chat_id).save_session_setting("last_model_id", initial_model)
                payloads: List[dict] = []
                parts_seq = list(script)

                async def _fake_stream(_self, user_id, target_model, payload, **_kwargs):
                    payloads.append(copy.deepcopy(payload))
                    if kwargs_out is not None:
                        kwargs_out.append(dict(_kwargs))
                    yield self._make_sse_event(parts_seq.pop(0))

                body = {
                    "messages": [{"id": msg_id, "role": "user", "content": "Test Zephyr boost"}],
                    "metadata": {"chat_id": chat_id, "_echo_user_msg_id": msg_id, "_echo_user_msg_updated_at": 1000},
                }
                with (
                    mock.patch.object(
                        self.orch_mod.EchoEngineRouter,
                        "has_active_credentials",
                        return_value=True,
                    ),
                    mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                    mock.patch.object(
                        self.orch_mod.EchoCompactionEngine,
                        "load_active_branch_messages",
                        new=mock.AsyncMock(return_value=None),
                    ),
                ):
                    async for _ in pipe.pipe(
                        body=body,
                        __user__={"id": user_id, "valves": uv_auto},
                        __metadata__=dict(body["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_id,
                        __message_id__=f"a_{msg_id}",
                    ):
                        pass
                return payloads

            # Cas 1 : MODEL_ZEPHYR demande boost sans target_model -> erreur boost_at_max
            chat_1 = "c_zeph_1"
            payloads_1 = asyncio.run(_run_script(
                chat_1,
                "u_z1",
                [
                    [
                        {
                            "functionCall": {
                                "name": "adapt_cognition",
                                "args": {"thinking": "boost", "transition_plan": "Tentative boost Zephyr"},
                            },
                            "thoughtSignature": "sig-z1",
                        }
                    ],
                    [{"text": "OK Zephyr"}],
                ],
                initial_model=None,
            ))
            self.assertEqual(len(payloads_1), 2)
            fr_1 = [p["functionResponse"]["response"] for p in payloads_1[1]["contents"][-1]["parts"] if "functionResponse" in p]
            self.assertTrue(
                any(
                    r.get("status") == "error"
                    and r.get("error_code") == "boost_at_max"
                    and "effort de réflexion maximal" in r.get("result", "")
                    for r in fr_1
                ),
                f"Erreur boost_at_max attendue absente dans {fr_1}",
            )

            # Cas 2 : MODEL_ZEPHYR escalade vers MODEL_PROMETHEUS avec thinking="boost" -> turn_boost=True + turn_thinking_boost="1"
            chat_2 = "c_zeph_2"
            kwargs_2: List[dict] = []
            payloads_2 = asyncio.run(_run_script(
                chat_2,
                "u_z2",
                [
                    [
                        {
                            "functionCall": {
                                "name": "adapt_cognition",
                                "args": {
                                    "target_model": MODEL_PROMETHEUS,
                                    "thinking": "boost",
                                    "transition_plan": "Saut direct Prométhée boosté",
                                },
                            },
                            "thoughtSignature": "sig-z2",
                        }
                    ],
                    [{"text": "OK Prométhée"}],
                ],
                initial_model=MODEL_ZEPHYR,
                kwargs_out=kwargs_2,
            ))
            self.assertEqual(len(payloads_2), 2)
            self.assertNotIn("generationConfig", payloads_2[1])
            self.assertIs(kwargs_2[1].get("turn_boost"), True)
            self.assertIs(kwargs_2[1].get("include_thoughts"), True)
            self.assertEqual(EchoStateManager(user_id, chat_2).get_session_setting("turn_thinking_boost"), "1")

            # Cas 3 : MODEL_APOLLO redescend vers MODEL_ZEPHYR avec thinking="boost" -> turn_boost=False + turn_thinking_boost="0" + message sans effet
            chat_3 = "c_zeph_3"
            kwargs_3: List[dict] = []
            payloads_3 = asyncio.run(_run_script(
                chat_3,
                "u_z3",
                [
                    [
                        {
                            "functionCall": {
                                "name": "adapt_cognition",
                                "args": {
                                    "target_model": MODEL_ZEPHYR,
                                    "thinking": "boost",
                                    "transition_plan": "Redescente Zephyr",
                                },
                            },
                            "thoughtSignature": "sig-z3",
                        }
                    ],
                    [{"text": "OK Zephyr final"}],
                ],
                initial_model=MODEL_APOLLO,
                kwargs_out=kwargs_3,
            ))
            self.assertEqual(len(payloads_3), 2)
            self.assertNotIn("generationConfig", payloads_3[1])
            self.assertIs(kwargs_3[1].get("turn_boost"), False)
            self.assertIs(kwargs_3[1].get("include_thoughts"), True)
            self.assertEqual(EchoStateManager(user_id, chat_3).get_session_setting("turn_thinking_boost"), "0")
            fr_3 = [p["functionResponse"]["response"] for p in payloads_3[1]["contents"][-1]["parts"] if "functionResponse" in p]
            self.assertTrue(
                any("effort déjà maximal ; boost sans effet" in r.get("result", "") for r in fr_3),
                f"Message 'effort déjà maximal ; boost sans effet' absent dans {fr_3}",
            )

    def test_16_session_clone_purges_turn_thinking_boost(self) -> None:
        with _IsolatedEchoEnv():
            # 1) purge_conversational_state direct
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                db_path = tf.name
            try:
                echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_SESSION)
                with closing(sqlite3.connect(db_path)) as conn:
                    cur = conn.cursor()
                    cur.executemany(
                        "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                        [
                            ("turn_origin_model", MODEL_APOLLO, 1000),
                            ("turn_thinking_boost", "1", 1000),
                            ("custom_pref", "keep_me", 1000),
                        ],
                    )
                    conn.commit()
                    echo_session_clone.purge_conversational_state(cur)
                    conn.commit()
                    cur.execute("SELECT key, value FROM echo_settings")
                    rows = dict(cur.fetchall())
                self.assertNotIn("turn_origin_model", rows)
                self.assertNotIn("turn_thinking_boost", rows)
                self.assertEqual(rows.get("custom_pref"), "keep_me")
            finally:
                Path(db_path).unlink(missing_ok=True)

            # 2) Fork partiel via sync_cloned_session
            user_id = "u_clone_boost"
            orig_cid = "c_orig_boost"
            new_cid = "c_fork_boost"
            orig_db = echo_paths.get_echo_session_path(user_id, orig_cid, "db")
            echo_db_schema.ensure_db(orig_db, echo_db_schema.DB_KIND_SESSION)
            with closing(sqlite3.connect(orig_db)) as conn:
                cur = conn.cursor()
                cur.executemany(
                    "INSERT INTO message_shadows (message_id, role, full_parts_json, updated_at) VALUES (?, ?, ?, ?)",
                    [
                        ("m1", "user", "[]", 1000),
                        ("m2", "assistant", "[]", 2000),
                    ],
                )
                cur.executemany(
                    "INSERT INTO echo_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    [
                        ("turn_origin_model", MODEL_APOLLO, 2000),
                        ("turn_thinking_boost", "1", 2000),
                        ("custom_pref", "keep_fork", 1000),
                    ],
                )
                conn.commit()

            cutoff_ts, is_partial = echo_session_clone.sync_cloned_session(
                user_id, orig_cid, new_cid, forked_msg_id="m1"
            )
            self.assertTrue(is_partial)
            self.assertEqual(cutoff_ts, 1000)

            new_db = echo_paths.get_echo_session_path(user_id, new_cid, "db")
            with closing(sqlite3.connect(new_db)) as conn:
                cur = conn.cursor()
                cur.execute("SELECT key, value FROM echo_settings")
                fork_rows = dict(cur.fetchall())
            self.assertNotIn("turn_origin_model", fork_rows)
            self.assertNotIn("turn_thinking_boost", fork_rows)
            self.assertEqual(fork_rows.get("custom_pref"), "keep_fork")

    def test_17_zephyr_boostable_multimotor_succeeds(self) -> None:
        from engines.specs import ModelSpec, ThinkingSpec

        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_zephyr_boostable"
            chat_id = "c_zephyr_boostable"
            uv_auto = pipe.UserValves(
                COGNITIVE_MODE="AUTO",
                COGNITIVE_MODEL=MODEL_ATHENA,
                THINKING_POLICY="AUTO",
            )
            zephyr_boostable = ModelSpec(
                id="gemini-test-zephyr",
                label="Zephyr Boostable",
                roles=frozenset({"chat"}),
                thinking=ThinkingSpec(
                    mode="effort",
                    mapping={"low": "low", "medium": "medium", "high": "high"},
                    default_level="medium",
                ),
            )
            orig_resolve = self.orch_mod.EchoEngineRouter.resolve_binding

            def _patched_resolve(router_self, uid, model_key, **kwargs):
                eng, m_sp, sealed = orig_resolve(router_self, uid, model_key, **kwargs)
                if model_key == MODEL_ZEPHYR:
                    return eng, zephyr_boostable, sealed
                return eng, m_sp, sealed

            payloads: List[dict] = []
            parts_seq: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {
                                "thinking": "boost",
                                "transition_plan": "Boost Zephyr",
                            },
                        },
                        "thoughtSignature": "sig-zb-1",
                    }
                ],
                [{"text": "OK Zephyr boosté"}],
            ]

            async def _fake_stream(_self, uid, target_model, payload, **_kwargs):
                payloads.append(copy.deepcopy(payload))
                yield self._make_sse_event(parts_seq.pop(0))

            async def _noop_emitter(_ev: dict) -> None:
                return None

            body = {
                "messages": [{"id": "u_zb", "role": "user", "content": "Test Zephyr boostable"}],
                "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u_zb", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(self.orch_mod.EchoEngineRouter, "resolve_binding", new=_patched_resolve),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run() -> None:
                    async for _ in pipe.pipe(
                        body=body,
                        __user__={"id": user_id, "valves": uv_auto},
                        __metadata__=dict(body["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_id,
                        __message_id__="a_zb",
                    ):
                        pass

                asyncio.run(_run())

            self.assertEqual(len(payloads), 2)
            ncl_0 = self._find_ncl_tool(payloads[0])
            self.assertIsNotNone(ncl_0)
            self.assertIn("thinking", ncl_0["parameters"]["properties"])
            self.assertIn("boost", ncl_0["parameters"]["properties"]["thinking"]["enum"])
            fr_1 = [
                p["functionResponse"]["response"]
                for p in payloads[1]["contents"][-1]["parts"]
                if "functionResponse" in p
            ]
            self.assertTrue(
                any(
                    r.get("status") == "success" and r.get("thinking") == "boost"
                    for r in fr_1
                ),
                f"Succès boost attendu absent dans {fr_1}",
            )
            self.assertFalse(any(r.get("error_code") == "boost_at_max" for r in fr_1))
            self.assertEqual(EchoStateManager(user_id, chat_id).get_session_setting("turn_thinking_boost"), "1")

    def test_18_non_reasoner_model_no_thinking_exposure_and_boost_rejected(self) -> None:
        from engines.specs import ModelSpec

        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_non_reasoner"
            chat_id = "c_non_reasoner"
            uv_manual = pipe.UserValves(
                COGNITIVE_MODE="MANUAL",
                COGNITIVE_MODEL=MODEL_APOLLO,
                THINKING_POLICY="AUTO",
            )
            apollo_non_reasoner = ModelSpec(
                id="non-reasoner-apollo",
                label="Apollo Non-Reasoner",
                roles=frozenset({"chat"}),
                thinking=None,
            )
            orig_resolve = self.orch_mod.EchoEngineRouter.resolve_binding

            def _patched_resolve(router_self, uid, model_key, **kwargs):
                eng, m_sp, sealed = orig_resolve(router_self, uid, model_key, **kwargs)
                if model_key == MODEL_APOLLO:
                    return eng, apollo_non_reasoner, sealed
                return eng, m_sp, sealed

            payloads: List[dict] = []
            parts_seq: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {
                                "thinking": "boost",
                                "transition_plan": "Appel forgé boost",
                            },
                        },
                        "thoughtSignature": "sig-nr-1",
                    }
                ],
                [{"text": "OK sans boost"}],
            ]

            async def _fake_stream(_self, uid, target_model, payload, **_kwargs):
                payloads.append(copy.deepcopy(payload))
                yield self._make_sse_event(parts_seq.pop(0))

            async def _noop_emitter(_ev: dict) -> None:
                return None

            body = {
                "messages": [{"id": "u_nr", "role": "user", "content": "Test non-raisonneur"}],
                "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u_nr", "_echo_user_msg_updated_at": 1000},
            }

            with (
                mock.patch.object(self.orch_mod.EchoEngineRouter, "resolve_binding", new=_patched_resolve),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run() -> None:
                    async for _ in pipe.pipe(
                        body=body,
                        __user__={"id": user_id, "valves": uv_manual},
                        __metadata__=dict(body["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_id,
                        __message_id__="a_nr",
                    ):
                        pass

                asyncio.run(_run())

            self.assertEqual(len(payloads), 2)
            self.assertIsNone(self._find_ncl_tool(payloads[0]))
            fr_1 = [
                p["functionResponse"]["response"]
                for p in payloads[1]["contents"][-1]["parts"]
                if "functionResponse" in p
            ]
            self.assertTrue(
                any(
                    r.get("status") == "error" and r.get("error_code") == "boost_at_max"
                    for r in fr_1
                ),
                f"Erreur boost_at_max attendue absente dans {fr_1}",
            )

    def test_19_max_cascade_attempts_breaker_cache_and_shadow_safe(self) -> None:
        with _IsolatedEchoEnv():
            pipe = self.orch_mod.Pipe()
            user_id = "u_cascade_limit"
            chat_id = "c_cascade_limit"
            uv_limit = pipe.UserValves(
                COGNITIVE_MODE="AUTO",
                COGNITIVE_MODEL=MODEL_ATHENA,
                THINKING_POLICY="AUTO",
                MAX_CASCADE_ATTEMPTS=3,
            )
            payloads: List[dict] = []
            parts_seq: List[List[dict]] = [
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"target_model": MODEL_APOLLO, "transition_plan": "Étape 1"},
                        },
                        "thoughtSignature": "sig-lim-1",
                    }
                ],
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"target_model": MODEL_PROMETHEUS, "transition_plan": "Étape 2"},
                        },
                        "thoughtSignature": "sig-lim-2",
                    }
                ],
                [
                    {
                        "functionCall": {
                            "name": "adapt_cognition",
                            "args": {"target_model": MODEL_ATHENA, "transition_plan": "Étape 3"},
                        },
                        "thoughtSignature": "sig-lim-3",
                    }
                ],
            ]

            async def _fake_stream(_self, uid, target_model, payload, **_kwargs):
                payloads.append(copy.deepcopy(payload))
                yield self._make_sse_event(parts_seq.pop(0))

            async def _noop_emitter(_ev: dict) -> None:
                return None

            body = {
                "messages": [{"id": "u_lim", "role": "user", "content": "Test plafond cascade"}],
                "metadata": {"chat_id": chat_id, "_echo_user_msg_id": "u_lim", "_echo_user_msg_updated_at": 1000},
            }
            yielded_chunks: List[str] = []

            with (
                mock.patch.object(self.orch_mod.EchoEngineRouter, "has_active_credentials", return_value=True),
                mock.patch.object(self.orch_mod.EchoEngineRouter, "stream", new=_fake_stream),
                mock.patch.object(
                    self.orch_mod.EchoCompactionEngine,
                    "load_active_branch_messages",
                    new=mock.AsyncMock(return_value=None),
                ),
            ):
                async def _run() -> None:
                    async for chunk in pipe.pipe(
                        body=body,
                        __user__={"id": user_id, "valves": uv_limit},
                        __metadata__=dict(body["metadata"]),
                        __event_emitter__=_noop_emitter,
                        __chat_id__=chat_id,
                        __message_id__="a_lim",
                    ):
                        if isinstance(chunk, str):
                            yielded_chunks.append(chunk)

                asyncio.run(_run())

            self.assertEqual(len(payloads), 3)
            self.assertIsNotNone(self._find_ncl_tool(payloads[-1]))
            joined = "".join(yielded_chunks).strip()
            self.assertTrue(len(joined) > 0)

            db_path = echo_paths.get_echo_session_path(user_id, chat_id, "db")
            with closing(sqlite3.connect(db_path)) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT role, full_parts_json FROM message_shadows WHERE message_id = ?",
                    ("a_lim",),
                )
                row = cur.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "assistant")
            shadow_msgs = json.loads(row[1])
            self.assertTrue(shadow_msgs)
            self.assertEqual(shadow_msgs[-1]["role"], "model")


if __name__ == "__main__":
    unittest.main()
