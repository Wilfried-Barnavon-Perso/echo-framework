# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests anti-régression Lot 2 — Moteur & Routeur FastAPI ECHO Side-Chat Éphémère."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_side_chat  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_telemetry  # noqa: E402
from echo_aec import EchoAEC  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class FakeEngine:
    """Moteur factice agnostique simulant continuité snake_case sans littéral interdit."""

    def __init__(self, engine_id: str = "gemini-codeassist") -> None:
        self.spec = SimpleNamespace(engine_id=engine_id)

    def extract_stream_turn_continuity(self, raw_stream_parts: list[dict]) -> dict:
        for part in raw_stream_parts or []:
            if isinstance(part, dict) and part.get("_fake_sig"):
                return {"thought_signature": part["_fake_sig"]}
        return {}

    def strip_turn_continuity(self, raw_stream_parts: list[dict]) -> tuple[list[dict], dict]:
        cleaned: list[dict] = []
        for part in raw_stream_parts or []:
            if not isinstance(part, dict):
                continue
            copy_p = {k: v for k, v in part.items() if k != "_fake_sig"}
            if copy_p:
                cleaned.append(copy_p)
        return cleaned, {}

    def hydrate_turn_continuity(self, clean_parts: list[dict], state: dict | None) -> list[dict]:
        out = [dict(p) if isinstance(p, dict) else p for p in (clean_parts or [])]
        sig = (state or {}).get("thought_signature") if isinstance(state, dict) else None
        if sig and out and isinstance(out[0], dict):
            out[0]["_hydrated_sig"] = sig
        return out


class FakeRouter:
    """Routeur factice enregistrant les appels stream/call sans réseau."""

    def __init__(self, engine: FakeEngine | None = None) -> None:
        self.engine = engine or FakeEngine()
        self.stream_scripts: list[list[dict]] = []
        self.call_responses: list[dict | str] = []
        self.binding_calls: list[dict] = []
        self.stream_calls: list[dict] = []
        self.call_invocations: list[dict] = []

    def resolve_binding(self, user_id: str, active_model: str, **kwargs):
        self.binding_calls.append({
            "user_id": user_id,
            "active_model": active_model,
            "kwargs": dict(kwargs),
        })
        return self.engine, SimpleNamespace(id=f"tech-{active_model}"), {}

    async def stream(self, user_id: str, active_model: str, payload: dict, **kwargs):
        self.stream_calls.append({
            "user_id": user_id,
            "active_model": active_model,
            "payload": payload,
            "kwargs": kwargs,
        })
        chunks = self.stream_scripts.pop(0) if self.stream_scripts else []
        for chunk in chunks:
            await asyncio.sleep(0)
            yield chunk

    async def call(self, user_id: str, active_model: str, payload: dict, **kwargs):
        self.call_invocations.append({
            "user_id": user_id,
            "active_model": active_model,
            "payload": payload,
            "kwargs": kwargs,
        })
        if self.call_responses:
            return self.call_responses.pop(0)
        return {"candidates": [{"content": {"parts": [{"text": "Synthèse factice."}]}}]}


class _SideChatTestMixin:
    def _setup_isolated_env(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.users_root = Path(self._tmpdir.name) / "users"
        self.users_root.mkdir(parents=True, exist_ok=True)
        self.telemetry_db = Path(self._tmpdir.name) / "telemetry.db"
        self._stack = contextlib.ExitStack()
        self._stack.enter_context(
            mock.patch.dict(os.environ, {"ECHO_USERS_ROOT": str(self.users_root)})
        )
        for mod in (
            echo_constants,
            echo_paths,
            echo_db_schema,
            echo_state_manager,
        ):
            if hasattr(mod, "ECHO_USERS_ROOT"):
                self._stack.enter_context(
                    mock.patch.object(mod, "ECHO_USERS_ROOT", str(self.users_root))
                )
        self._stack.enter_context(
            mock.patch.object(
                echo_state_manager.EchoStateManager, "_VERIFIED_IDENTITY_DBS", set()
            )
        )
        self._stack.enter_context(
            mock.patch.object(
                echo_state_manager.EchoStateManager,
                "_VERIFIED_SESSION_DBS",
                set(),
            )
        )
        self._stack.enter_context(
            mock.patch.object(
                echo_telemetry, "record_telemetry_event", return_value=True
            )
        )

    def _teardown_isolated_env(self) -> None:
        self._stack.close()
        self._tmpdir.cleanup()

    def _init_parent_session(
        self,
        user_id: str = "u_test",
        chat_id: str = "chat_test_1",
        *,
        model_policy: str = "AUTO:MODEL_ATHENA",
        last_model: str | None = None,
        engine_id: str | None = None,
    ) -> EchoStateManager:
        sm = EchoStateManager(user_id, chat_id=chat_id, db_root_dir=str(self.users_root))
        echo_db_schema.ensure_db(sm.db_path, echo_db_schema.DB_KIND_SESSION)
        sm.save_session_setting("model_policy", model_policy)
        if last_model:
            sm.save_session_setting("last_model_id", last_model)
        if engine_id:
            sm.set_session_engine_id(engine_id)
        return sm


class TestSideChatRuntime(_SideChatTestMixin, unittest.IsolatedAsyncioTestCase):
    """Couvre les groupes 1 à 7 du runtime `echo_side_chat.py`."""

    def setUp(self) -> None:
        self._setup_isolated_env()

    def tearDown(self) -> None:
        self._teardown_isolated_env()

    # 1. Validation & héritage cognitif
    def test_validate_id_and_create_inheritance(self) -> None:
        valid_id = echo_side_chat.generate_side_chat_id()
        self.assertEqual(echo_side_chat.validate_side_chat_id(valid_id), valid_id)
        for bad in ("", "../side_12345678", "side_123", "other_12345678", "side_ZZZZZZZZ"):
            with self.assertRaises(ValueError):
                echo_side_chat.validate_side_chat_id(bad)

        self._init_parent_session(
            chat_id="chat_auto",
            model_policy="AUTO:MODEL_ATHENA",
            last_model="MODEL_PROMETHEUS",
            engine_id="gemini-aistudio",
        )
        created_auto = echo_side_chat.create_side_chat(
            "u_test", "chat_auto", users_root=str(self.users_root)
        )
        self.assertEqual(created_auto["active_model"], "MODEL_PROMETHEUS")
        self.assertEqual(created_auto["engine_id"], "gemini-aistudio")
        self.assertTrue(created_auto["allow_cognition_adapt"])

        self._init_parent_session(
            chat_id="chat_manual",
            model_policy="MANUAL:MODEL_APOLLO",
            last_model="MODEL_ATHENA",
            engine_id="gemini-codeassist",
        )
        created_manual = echo_side_chat.create_side_chat(
            "u_test", "chat_manual", users_root=str(self.users_root)
        )
        self.assertEqual(created_manual["active_model"], "MODEL_APOLLO")
        self.assertEqual(created_manual["engine_id"], "gemini-codeassist")
        self.assertFalse(created_manual["allow_cognition_adapt"])

    # 2. Streaming nominal, auto-titre & réhydratation continuité tour 2
    async def test_stream_nominal_and_turn2_continuity(self) -> None:
        self._init_parent_session(chat_id="chat_stream")
        created = echo_side_chat.create_side_chat(
            "u_test", "chat_stream", users_root=str(self.users_root)
        )
        side_id = created["side_id"]

        router = FakeRouter()
        router.stream_scripts.append([
            {
                "candidates": [{"content": {"parts": [{"text": "Réflexion...", "thought": True}]}}],
            },
            {
                "candidates": [{"content": {"parts": [{"text": "Réponse 1.", "_fake_sig": "sig_fake_1"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
            },
        ])
        router.stream_scripts.append([
            {
                "candidates": [{"content": {"parts": [{"text": "Réponse 2."}]}}],
                "usageMetadata": {"promptTokenCount": 15, "candidatesTokenCount": 4},
            },
        ])

        events_t1 = []
        async for evt in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_stream",
            side_id,
            "Première question pour auto-titre",
            router=router,
            users_root=str(self.users_root),
        ):
            events_t1.append(evt)

        types_t1 = [e["type"] for e in events_t1]
        self.assertEqual(types_t1, ["meta", "thinking", "delta", "done"])
        self.assertIs(
            router.stream_calls[0]["kwargs"]["include_thoughts"],
            True,
        )
        self.assertNotIn("generationConfig", router.stream_calls[0]["payload"])
        self.assertEqual(events_t1[0]["title"], "Première question pour auto-titre"[:60])
        self.assertFalse(events_t1[-1]["cancelled"])

        sm = EchoStateManager("u_test", chat_id="chat_stream", db_root_dir=str(self.users_root))
        steps = sm.get_side_chat_steps(side_id)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[1]["thought_signature"], "sig_fake_1")

        events_t2 = []
        async for evt in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_stream",
            side_id,
            "Suite du fil",
            router=router,
            users_root=str(self.users_root),
        ):
            events_t2.append(evt)

        self.assertEqual([e["type"] for e in events_t2], ["meta", "delta", "done"])
        t2_contents = router.stream_calls[1]["payload"]["contents"]
        model_turn_parts = t2_contents[1]["parts"]
        self.assertEqual(model_turn_parts[0].get("_hydrated_sig"), "sig_fake_1")

    # 3. Double barrière whitelist stricte
    async def test_double_whitelist_barrier(self) -> None:
        self._init_parent_session(chat_id="chat_tools")
        created = echo_side_chat.create_side_chat(
            "u_test", "chat_tools", users_root=str(self.users_root)
        )
        side_id = created["side_id"]

        called = {"allowed": 0, "forbidden": 0}

        def read_ui_chat_transcript(chat_id: str = "") -> dict:
            called["allowed"] += 1
            return {"status": "ok", "transcript": f"ok:{chat_id}"}

        async def search_web(query: str = "") -> str:
            called["allowed"] += 1
            return f"result:{query}"

        def edit_codex(**kwargs) -> dict:
            called["forbidden"] += 1
            return {"status": "mutated"}

        def manage_sandbox(**kwargs) -> dict:
            called["forbidden"] += 1
            return {"status": "mutated"}

        def tool_advisor(**kwargs) -> dict:
            called["forbidden"] += 1
            return {"status": "mutated"}

        def manage_plan(**kwargs) -> dict:
            called["forbidden"] += 1
            return {"status": "mutated"}

        tools_dict = {
            "read_ui_chat_transcript": {
                "callable": read_ui_chat_transcript,
                "spec": {"description": "RO", "parameters": {"type": "object", "properties": {}}},
            },
            "search_web": {
                "callable": search_web,
                "spec": {"description": "Web", "parameters": {"type": "object", "properties": {}}},
            },
            "edit_codex": {
                "callable": edit_codex,
                "spec": {"description": "RW", "parameters": {"type": "object", "properties": {}}},
            },
            "manage_sandbox": {
                "callable": manage_sandbox,
                "spec": {"description": "RW", "parameters": {"type": "object", "properties": {}}},
            },
            "tool_advisor": {
                "callable": tool_advisor,
                "spec": {"description": "Sys", "parameters": {"type": "object", "properties": {}}},
            },
            "manage_plan": {
                "callable": manage_plan,
                "spec": {"description": "RW", "parameters": {"type": "object", "properties": {}}},
            },
        }

        router = FakeRouter()
        router.stream_scripts.append([
            {
                "candidates": [{
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "read_ui_chat_transcript", "args": {"chat_id": "chat_tools"}}},
                            {"functionCall": {"name": "edit_codex", "args": {}}},
                            {"functionCall": {"name": "tool_advisor", "args": {}}},
                        ]
                    }
                }]
            }
        ])
        router.stream_scripts.append([
            {"candidates": [{"content": {"parts": [{"text": "Synthèse outils."}]}}]}
        ])

        events = []
        async for evt in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_tools",
            side_id,
            "Inspecte la session",
            tools_dict=tools_dict,
            router=router,
            users_root=str(self.users_root),
        ):
            events.append(evt)

        decls = router.stream_calls[0]["payload"]["tools"][0]["functionDeclarations"]
        decl_names = {d["name"] for d in decls}
        self.assertIn("read_ui_chat_transcript", decl_names)
        self.assertIn("search_web", decl_names)
        for forbidden in ("edit_codex", "manage_sandbox", "tool_advisor", "manage_plan"):
            self.assertNotIn(forbidden, decl_names)

        self.assertEqual(called["allowed"], 1)
        self.assertEqual(called["forbidden"], 0)

        round2_contents = router.stream_calls[1]["payload"]["contents"]
        fr_parts = round2_contents[-1]["parts"]
        by_name = {p["functionResponse"]["name"]: p["functionResponse"]["response"] for p in fr_parts}
        self.assertEqual(by_name["read_ui_chat_transcript"]["status"], "ok")
        self.assertEqual(by_name["edit_codex"]["status"], "error")
        self.assertEqual(by_name["tool_advisor"]["status"], "error")
        self.assertEqual(events[-1]["type"], "done")

    # 4. adapt_cognition AUTO vs MANUAL
    async def test_adapt_cognition_auto_and_manual(self) -> None:
        self._init_parent_session(
            chat_id="chat_pcd_auto",
            model_policy="AUTO:MODEL_ATHENA",
            last_model="MODEL_ZEPHYR",
        )
        side_auto = echo_side_chat.create_side_chat(
            "u_test", "chat_pcd_auto", users_root=str(self.users_root)
        )["side_id"]

        router_auto = FakeRouter()
        router_auto.stream_scripts.append([
            {
                "candidates": [{
                    "content": {
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "adapt_cognition",
                                    "args": {"target_model": "MODEL_ATHENA", "transition_plan": "Escalade"},
                                }
                            },
                            {"functionCall": {"name": "search_web", "args": {"query": "test"}}},
                        ]
                    }
                }]
            }
        ])
        router_auto.stream_scripts.append([
            {"candidates": [{"content": {"parts": [{"text": "Réponse Athena."}]}}]}
        ])

        events_auto = []
        async for evt in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_pcd_auto",
            side_auto,
            "Analyse complexe",
            router=router_auto,
            users_root=str(self.users_root),
        ):
            events_auto.append(evt)

        decls_auto = {d["name"] for d in router_auto.stream_calls[0]["payload"]["tools"][0]["functionDeclarations"]}
        self.assertIn("adapt_cognition", decls_auto)
        switch_evts = [e for e in events_auto if e["type"] == "model_switch"]
        self.assertEqual(len(switch_evts), 1)
        self.assertEqual(switch_evts[0]["previous_model"], "MODEL_ZEPHYR")
        self.assertEqual(switch_evts[0]["model"], "MODEL_ATHENA")
        self.assertEqual(router_auto.stream_calls[1]["active_model"], "MODEL_ATHENA")

        fr_auto = router_auto.stream_calls[1]["payload"]["contents"][-1]["parts"]
        by_name_auto = {p["functionResponse"]["name"]: p["functionResponse"]["response"] for p in fr_auto}
        self.assertEqual(by_name_auto["adapt_cognition"]["status"], "ok")
        self.assertEqual(by_name_auto["search_web"]["error"], "cancelled_cognitive_escalation")

        sm_auto = EchoStateManager("u_test", chat_id="chat_pcd_auto", db_root_dir=str(self.users_root))
        self.assertEqual(sm_auto.get_side_chat_meta(side_auto)["active_model"], "MODEL_ATHENA")

        # Mode MANUAL
        self._init_parent_session(
            chat_id="chat_pcd_manual",
            model_policy="MANUAL:MODEL_APOLLO",
        )
        side_manual = echo_side_chat.create_side_chat(
            "u_test", "chat_pcd_manual", users_root=str(self.users_root)
        )["side_id"]
        router_manual = FakeRouter()
        router_manual.stream_scripts.append([
            {
                "candidates": [{
                    "content": {
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "adapt_cognition",
                                    "args": {"target_model": "MODEL_ATHENA"},
                                }
                            }
                        ]
                    }
                }]
            }
        ])
        router_manual.stream_scripts.append([
            {"candidates": [{"content": {"parts": [{"text": "Reste Apollo."}]}}]}
        ])

        async for _ in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_pcd_manual",
            side_manual,
            "Test manual",
            router=router_manual,
            users_root=str(self.users_root),
        ):
            pass

        self.assertNotIn("tools", router_manual.stream_calls[0]["payload"])
        fr_manual = router_manual.stream_calls[1]["payload"]["contents"][-1]["parts"]
        self.assertEqual(fr_manual[0]["functionResponse"]["response"]["error"], "cognition_adapt_disabled")

    async def test_adapt_cognition_excludes_active_and_normalizes(self) -> None:
        self._init_parent_session(
            chat_id="chat_pcd_norm",
            model_policy="AUTO:MODEL_ATHENA",
            last_model="MODEL_ZEPHYR",
        )
        side_id = echo_side_chat.create_side_chat(
            "u_test", "chat_pcd_norm", users_root=str(self.users_root)
        )["side_id"]

        router = FakeRouter()
        router.stream_scripts.append([
            {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "functionCall": {
                                "name": "adapt_cognition",
                                "args": {"target_model": "MODEL_ATHENA:high", "transition_plan": "Escalade"},
                            }
                        }]
                    }
                }]
            }
        ])
        router.stream_scripts.append([
            {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "functionCall": {
                                "name": "adapt_cognition",
                                "args": {"target_model": "MODEL_ATHENA", "transition_plan": "Redondant"},
                            }
                        }]
                    }
                }]
            }
        ])
        router.stream_scripts.append([
            {"candidates": [{"content": {"parts": [{"text": "OK Athena"}]}}]}
        ])

        events = []
        async for evt in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_pcd_norm",
            side_id,
            "Test normalisation",
            router=router,
            users_root=str(self.users_root),
        ):
            events.append(evt)

        decls_0 = {
            d["name"]: d
            for d in router.stream_calls[0]["payload"]["tools"][0]["functionDeclarations"]
        }
        enum_0 = decls_0["adapt_cognition"]["parameters"]["properties"]["target_model"]["enum"]
        self.assertNotIn("MODEL_ZEPHYR", enum_0)
        self.assertIn("MODEL_ATHENA", enum_0)

        decls_1 = {
            d["name"]: d
            for d in router.stream_calls[1]["payload"]["tools"][0]["functionDeclarations"]
        }
        enum_1 = decls_1["adapt_cognition"]["parameters"]["properties"]["target_model"]["enum"]
        self.assertNotIn("MODEL_ATHENA", enum_1)
        self.assertIn("MODEL_ZEPHYR", enum_1)

        switch_evts = [e for e in events if e["type"] == "model_switch"]
        self.assertEqual(len(switch_evts), 1)
        self.assertEqual(switch_evts[0]["previous_model"], "MODEL_ZEPHYR")
        self.assertEqual(switch_evts[0]["model"], "MODEL_ATHENA")

        fr_2 = router.stream_calls[2]["payload"]["contents"][-1]["parts"]
        self.assertEqual(fr_2[0]["functionResponse"]["response"]["status"], "error")
        self.assertEqual(fr_2[0]["functionResponse"]["response"]["error"], "already_at_target")

    # 5. Concurrence & annulation
    async def test_concurrency_busy_and_cancel(self) -> None:
        self._init_parent_session(chat_id="chat_busy")
        side_id = echo_side_chat.create_side_chat(
            "u_test", "chat_busy", users_root=str(self.users_root)
        )["side_id"]

        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingRouter(FakeRouter):
            async def stream(self, user_id: str, active_model: str, payload: dict, **kwargs):
                _ = user_id, active_model, payload, kwargs
                started.set()
                await release.wait()
                yield {"candidates": [{"content": {"parts": [{"text": "Done"}]}}]}

        gen1 = echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_busy",
            side_id,
            "Tour 1",
            router=BlockingRouter(),
            users_root=str(self.users_root),
        )
        first_evt = await anext(gen1)
        self.assertEqual(first_evt["type"], "meta")

        async def _consume_rest():
            out = []
            async for e in gen1:
                out.append(e)
            return out

        task1 = asyncio.create_task(_consume_rest())
        await started.wait()

        with self.assertRaises(echo_side_chat.SideChatBusyError):
            gen2 = echo_side_chat.stream_side_chat_turn(
                "u_test",
                "chat_busy",
                side_id,
                "Tour concurrent",
                router=FakeRouter(),
                users_root=str(self.users_root),
            )
            await anext(gen2)

        release.set()
        rest = await task1
        self.assertEqual(rest[-1]["type"], "done")

        # Annulation
        cancel_event = asyncio.Event()
        router_cancel = FakeRouter()
        router_cancel.stream_scripts.append([
            {"candidates": [{"content": {"parts": [{"text": "Début "}]}}]},
            {"candidates": [{"content": {"parts": [{"text": "suite"}]}}]},
        ])
        evts_cancel = []
        async for evt in echo_side_chat.stream_side_chat_turn(
            "u_test",
            "chat_busy",
            side_id,
            "Annule moi",
            cancel_event=cancel_event,
            router=router_cancel,
            users_root=str(self.users_root),
        ):
            evts_cancel.append(evt)
            if evt["type"] == "delta":
                cancel_event.set()
        self.assertTrue(evts_cancel[-1]["cancelled"])

    # 6. summarize_side_chat
    async def test_summarize_side_chat(self) -> None:
        sm = self._init_parent_session(chat_id="chat_sum")
        side_id = echo_side_chat.create_side_chat(
            "u_test", "chat_sum", users_root=str(self.users_root)
        )["side_id"]

        with self.assertRaises(ValueError):
            await echo_side_chat.summarize_side_chat(
                "u_test", "chat_sum", side_id, router=FakeRouter(), users_root=str(self.users_root)
            )

        sm.save_side_chat_step(side_id, 0, "user", [{"text": "Question A"}])
        sm.save_side_chat_step(side_id, 1, "model", [{"text": "Réponse A"}])
        sm.save_side_chat_step(side_id, 2, "user", [{"text": "Question B"}])
        sm.save_side_chat_step(side_id, 3, "model", [{"text": "Réponse B"}])

        router = FakeRouter()
        router.call_responses.append({
            "candidates": [{"content": {"parts": [{"text": "Résumé ciblé."}]}}]
        })
        summary = await echo_side_chat.summarize_side_chat(
            "u_test",
            "chat_sum",
            side_id,
            step_indices=[2, 3],
            router=router,
            users_root=str(self.users_root),
        )
        self.assertEqual(summary, "Résumé ciblé.")
        sent_prompt = router.call_invocations[0]["payload"]["contents"][0]["parts"][0]["text"]
        self.assertIn("Question B", sent_prompt)
        self.assertNotIn("Question A", sent_prompt)
        self.assertEqual(len(sm.get_side_chat_steps(side_id)), 4)

    # 7. merge_side_chat (MPSI + suppression atomique)
    def test_merge_side_chat_mpsi_and_delete(self) -> None:
        sm = self._init_parent_session(chat_id="chat_merge")
        side_id = echo_side_chat.create_side_chat(
            "u_test", "chat_merge", title="Audit rapide", users_root=str(self.users_root)
        )["side_id"]
        sm.save_side_chat_step(side_id, 0, "user", [{"text": "Point clé"}])

        with self.assertRaises(ValueError):
            echo_side_chat.merge_side_chat(
                "u_test", "chat_merge", side_id, "   ", users_root=str(self.users_root)
            )

        res = echo_side_chat.merge_side_chat(
            "u_test",
            "chat_merge",
            side_id,
            "Conclusion validée.",
            mode="summary",
            users_root=str(self.users_root),
        )
        self.assertEqual(res["status"], "merged")
        self.assertTrue(res["deleted"])
        self.assertEqual(
            echo_side_chat.list_side_chats("u_test", "chat_merge", users_root=str(self.users_root)),
            [],
        )
        aec_block, _ = EchoAEC.drain_pending_directives(sm)
        self.assertIn('<artifact id="AEC_evenement_systeme" source="utilisateur">', aec_block)
        self.assertIn("MPSI", aec_block)
        self.assertIn("Conclusion validée.", aec_block)

    # 7b. Garde user_id tuple, auto-migration session.db et resync parent
    async def test_tuple_guard_session_remigration_and_empty_resync(
        self,
    ) -> None:
        import sqlite3

        # 1. user_id tuple/list interdit
        with self.assertRaises(TypeError):
            EchoStateManager(
                user_id=("u_test", "u_test", object()),
                chat_id="chat_x",
                db_root_dir=str(self.users_root),
            )

        # 2. Auto-migration sur session.db v5 sans side_chat_threads
        sm_mig = self._init_parent_session(chat_id="chat_remig")
        with contextlib.closing(sqlite3.connect(sm_mig.db_path)) as conn:
            conn.execute("DROP TABLE IF EXISTS side_chat_threads")
            conn.commit()
        echo_state_manager.EchoStateManager._VERIFIED_SESSION_DBS.clear()

        created_mig = echo_side_chat.create_side_chat(
            "u_test", "chat_remig", users_root=str(self.users_root)
        )
        sm_mig.save_side_chat_step(
            created_mig["side_id"], 0, "user", [{"text": "Hello"}]
        )
        self.assertEqual(
            len(sm_mig.get_side_chat_steps(created_mig["side_id"])), 1
        )

        # 3. Resync active_model avec parent tant que le Side-Chat est vide
        sm_res = self._init_parent_session(
            chat_id="chat_resync",
            model_policy="AUTO:MODEL_ATHENA",
            last_model="MODEL_ZEPHYR",
        )
        created_res = echo_side_chat.create_side_chat(
            "u_test", "chat_resync", users_root=str(self.users_root)
        )
        self.assertEqual(created_res["active_model"], "MODEL_ZEPHYR")
        sm_res.save_session_setting("last_model_id", "MODEL_APOLLO")

        detail = echo_side_chat.get_side_chat_detail(
            "u_test",
            "chat_resync",
            created_res["side_id"],
            users_root=str(self.users_root),
        )
        self.assertEqual(detail["meta"]["active_model"], "MODEL_APOLLO")

        router = FakeRouter()
        router.stream_scripts.append([
            {"candidates": [{"content": {"parts": [{"text": "OK Apollo"}]}}]}
        ])
        evts = [
            e
            async for e in echo_side_chat.stream_side_chat_turn(
                "u_test",
                "chat_resync",
                created_res["side_id"],
                "Premier message",
                router=router,
                users_root=str(self.users_root),
            )
        ]
        self.assertEqual(evts[0]["active_model"], "MODEL_APOLLO")
        self.assertEqual(
            router.stream_calls[0]["active_model"], "MODEL_APOLLO"
        )

    # 7c. Non-régression : pas de sealed_engine_id_override forcé sur resolve_binding
    async def test_stream_does_not_force_sealed_engine_id_override(self) -> None:
        self._init_parent_session(
            chat_id="chat_no_override",
            model_policy="AUTO:MODEL_ATHENA",
            last_model="MODEL_PROMETHEUS",
            engine_id="ollama-client",
        )
        created = echo_side_chat.create_side_chat(
            "u_test", "chat_no_override", users_root=str(self.users_root)
        )
        # Rétrocompatibilité API : engine_id demeure exposé par create_side_chat
        self.assertEqual(created["engine_id"], "ollama-client")
        side_id = created["side_id"]

        resolved_engine = FakeEngine(engine_id="gemini-vertex")
        router = FakeRouter(engine=resolved_engine)
        router.stream_scripts.append([
            {
                "candidates": [{"content": {"parts": [{"text": "OK Vertex"}]}}],
                "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
            }
        ])

        with mock.patch.object(
            echo_side_chat, "record_telemetry_event", return_value=True
        ) as mock_telemetry:
            evts = [
                e
                async for e in echo_side_chat.stream_side_chat_turn(
                    "u_test",
                    "chat_no_override",
                    side_id,
                    "Vérifie le routage multi-moteurs",
                    router=router,
                    users_root=str(self.users_root),
                )
            ]

        self.assertGreaterEqual(len(router.binding_calls), 2)
        for call in router.binding_calls:
            self.assertNotIn("sealed_engine_id_override", call["kwargs"])
            self.assertEqual(call["kwargs"].get("chat_id"), "chat_no_override")
            self.assertEqual(call["kwargs"].get("users_root"), str(self.users_root))

        self.assertEqual([e["type"] for e in evts], ["meta", "delta", "done"])
        self.assertFalse(evts[-1]["cancelled"])
        self.assertEqual(evts[-1]["active_model"], "MODEL_PROMETHEUS")
        self.assertEqual(router.stream_calls[0]["active_model"], "MODEL_PROMETHEUS")
        mock_telemetry.assert_called_once()
        self.assertEqual(mock_telemetry.call_args.kwargs["engine_id"], "gemini-vertex")
        self.assertEqual(mock_telemetry.call_args.kwargs["model_id"], "tech-MODEL_PROMETHEUS")


class TestSideChatFastApiRouter(_SideChatTestMixin, unittest.TestCase):
    """Couvre le groupe 8 : montage `main.py` et endpoints FastAPI `/echo/v1/side-chat`."""

    def setUp(self) -> None:
        self._setup_isolated_env()

    def tearDown(self) -> None:
        self._teardown_isolated_env()

    def test_main_py_mounts_side_chat_router(self) -> None:
        main_src = (
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "main.py"
        ).read_text(encoding="utf-8")
        self.assertIn("side_chat as echo_side_chat_router", main_src)
        self.assertIn(
            "app.include_router(echo_side_chat_router.router, prefix='/echo/v1/side-chat', tags=['echo-side-chat'])",
            main_src,
        )

    def test_fastapi_router_endpoints_and_errors(self) -> None:
        from fastapi import FastAPI
        from fastapi.responses import StreamingResponse
        from fastapi.testclient import TestClient

        self._init_parent_session(
            chat_id="chat_api", last_model="MODEL_APOLLO"
        )

        fake_ow = types.ModuleType("open_webui")
        fake_echo = types.ModuleType("open_webui.echo")
        fake_http_utils = types.ModuleType("open_webui.echo.http_utils")
        fake_runtime = types.ModuleType("open_webui.echo.runtime")

        fake_user = SimpleNamespace(id="u_test", email="u@test.local", name="Test", role="user")

        async def _fake_verified_user():
            return fake_user

        class _FakeSqlRow:
            pass

        async def _fake_owner(*args, **kwargs):
            _ = args, kwargs
            return ("u_test", "u_test", _FakeSqlRow())

        fake_http_utils.get_echo_verified_user = _fake_verified_user
        fake_http_utils.resolve_api_lang = lambda req, user: "fr"
        fake_http_utils.resolve_authorized_chat_owner = _fake_owner
        fake_http_utils.create_echo_sse_response = (
            lambda gen: StreamingResponse(gen, media_type="text/event-stream")
        )
        fake_runtime.ensure_echo_sys_path = lambda: None

        router_path = (
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "side_chat.py"
        )
        spec = importlib.util.spec_from_file_location("open_webui.echo.routers.side_chat", router_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)

        patched_mods = {
            "open_webui": fake_ow,
            "open_webui.echo": fake_echo,
            "open_webui.echo.http_utils": fake_http_utils,
            "open_webui.echo.runtime": fake_runtime,
        }
        _missing = object()
        saved_mods = {k: sys.modules.get(k, _missing) for k in patched_mods}
        sys.modules.update(patched_mods)
        try:
            spec.loader.exec_module(mod)

            app = FastAPI()
            app.include_router(mod.router, prefix="/echo/v1/side-chat")
            client = TestClient(app)

            # GET list vide
            r_list = client.get("/echo/v1/side-chat/chat_api")
            self.assertEqual(r_list.status_code, 200)
            self.assertEqual(r_list.json()["items"], [])

            # POST create
            r_create = client.post("/echo/v1/side-chat/chat_api", json={"title": "API Test"})
            self.assertEqual(r_create.status_code, 200)
            self.assertEqual(r_create.json()["active_model"], "MODEL_APOLLO")
            side_id = r_create.json()["side_id"]

            # GET detail + 400 / 404
            self.assertEqual(client.get(f"/echo/v1/side-chat/chat_api/{side_id}").status_code, 200)
            self.assertEqual(client.get("/echo/v1/side-chat/chat_api/bad_id").status_code, 400)
            self.assertEqual(client.get("/echo/v1/side-chat/chat_api/side_deadbeef00").status_code, 404)

            # POST stream SSE (400 vide, 409 busy, 200 nominal)
            self.assertEqual(
                client.post(f"/echo/v1/side-chat/chat_api/{side_id}/stream", json={"message": "  "}).status_code,
                400,
            )

            class _LockedStub:
                def locked(self) -> bool:
                    return True

            with mock.patch.object(mod, "get_side_chat_lock", return_value=_LockedStub()):
                self.assertEqual(
                    client.post(f"/echo/v1/side-chat/chat_api/{side_id}/stream", json={"message": "hi"}).status_code,
                    409,
                )

            async def _fake_stream(*args, **kwargs):
                _ = args, kwargs
                yield {"type": "meta", "side_id": side_id}
                yield {"type": "delta", "delta": "Bonjour"}
                yield {"type": "done", "cancelled": False}

            with mock.patch.object(mod, "stream_side_chat_turn", side_effect=_fake_stream):
                r_sse = client.post(
                    f"/echo/v1/side-chat/chat_api/{side_id}/stream",
                    json={"message": "Salut"},
                )
                self.assertEqual(r_sse.status_code, 200)
                lines = [ln for ln in r_sse.text.splitlines() if ln.startswith("data: ")]
                self.assertEqual(len(lines), 3)
                self.assertEqual(json.loads(lines[1][6:])["delta"], "Bonjour")

            # POST summarize
            with mock.patch.object(mod, "summarize_side_chat", new=mock.AsyncMock(return_value="Résumé OK")):
                r_sum = client.post(f"/echo/v1/side-chat/chat_api/{side_id}/summarize", json={})
                self.assertEqual(r_sum.status_code, 200)
                self.assertEqual(r_sum.json()["summary"], "Résumé OK")

            # POST merge -> supprime le side-chat
            r_merge = client.post(
                f"/echo/v1/side-chat/chat_api/{side_id}/merge",
                json={"content": "Fusion API", "mode": "verbatim"},
            )
            self.assertEqual(r_merge.status_code, 200)
            self.assertEqual(r_merge.json()["status"], "merged")

            # Créer puis DELETE
            side_del = client.post("/echo/v1/side-chat/chat_api", json={"title": "Del"}).json()["side_id"]
            r_del = client.delete(f"/echo/v1/side-chat/chat_api/{side_del}")
            self.assertEqual(r_del.status_code, 200)
            self.assertTrue(r_del.json()["deleted"])
            self.assertEqual(client.delete(f"/echo/v1/side-chat/chat_api/{side_del}").status_code, 404)
        finally:
            for mod_key, orig_mod in saved_mods.items():
                if orig_mod is _missing:
                    sys.modules.pop(mod_key, None)
                else:
                    sys.modules[mod_key] = orig_mod
