# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests V7-07 — Moteur de tour unifié echo_turn_engine (SD2.2)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Suite de tests anti-régression couvrant F-D2-08..F-D2-18 et F-D2-25 (echo_turn_engine v7.0.0.1).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-07 (SD2.2) — Création de la suite anti-régression complète du moteur de tour unifié (12 IDs + gardes AST/FIFO/BLQ-13).

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import re
import sys
import tempfile
import types
from typing import Any
import unittest
from unittest import mock

from pydantic import BaseModel, Field

from _test_isolation import ModuleIsolationGuard, REPO_ROOT

LIBS_DIR = REPO_ROOT / "14-owui-libs"
TURN_ENGINE_PATH = LIBS_DIR / "echo_turn_engine.py"
TEST_PATH = REPO_ROOT / "ci" / "no_regress_tests" / "test_v7_turn_engine.py"
AUDIT_PATH = REPO_ROOT / "ci" / "audit_kiss_ssot.py"
PRINT_PDF_ACTION_PATH = REPO_ROOT / "13-owui-actions" / "print_pdf_action.py"
CLONED_EVENT_PATH = REPO_ROOT / "15-owui-events" / "echo_chat_cloned_event.py"

FORBIDDEN_V7_IMPORT_PREFIXES = (
    "open_webui",
    "langchain",
    "langchain_core",
    "sqlalchemy",
    "redis",
    "socketio",
    "python_socketio",
)
EXPECTED_MODULE_CONSTANTS = (
    "TURN_DELTA_FLUSH_INTERVAL_SEC",
    "TURN_DELTA_FLUSH_CHAR_THRESHOLD",
    "TURN_TASK_CANCEL_TIMEOUT_SEC",
    "TURN_MAX_TOOL_ITERATIONS",
    "TURN_MAX_TOOL_REPETITIONS",
    "TURN_EMBED_EXTERNALIZE_MIN_CHARS",
    "TURN_DEFAULT_FILTER_PRIORITY",
    "TURN_ORCHESTRATOR_MODEL_ID",
    "TURN_FAST_TRACK_TASKS",
    "TURN_TOOL_APPROVAL_MODES",
    "TURN_TOOL_RESOLVE_ACTIONS",
    "TURN_SSE_DONE_FRAME",
    "TURN_TEMP_CHAT_PREFIXES",
    "TURN_SYSTEM_EVENT_CHAT_CLONED",
    "TURN_LEGACY_SIO_META_MAP",
)
FIFO_MAX_ENTRIES = 5
V7_VERSION_RE = re.compile(r"^7\.0\.0\.\d+$")
HEADER_VERSION_RE = re.compile(r"^version:\s*([^\s]+)\s*$", re.MULTILINE)
HISTORY_ENTRY_RE = re.compile(r"^#\s*(\d+\.\d+\.\d+\.\d+):", re.MULTILINE)
SPDX_MARKER = "SPDX-License-Identifier: Apache-2.0"

SAMPLE_PNG_B64 = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

_ISOLATION_GUARD = ModuleIsolationGuard()
ete: Any = None
echo_host_store: Any = None
echo_paths: Any = None
echo_events: Any = None


def setUpModule() -> None:
    global ete, echo_host_store, echo_paths, echo_events
    _ISOLATION_GUARD.snapshot()
    if str(LIBS_DIR) not in sys.path:
        sys.path.insert(0, str(LIBS_DIR))
    import echo_events as ev_mod
    import echo_host_store as hs_mod
    import echo_paths as paths_mod
    import echo_turn_engine as te_mod

    echo_events = ev_mod
    echo_host_store = hs_mod
    echo_paths = paths_mod
    ete = te_mod


def tearDownModule() -> None:
    if ete is not None:
        ete.get_turn_registry().reset()
        ete.get_system_event_bus().reset()
        ete.register_post_turn_drain_hook(None)
    if echo_host_store is not None:
        echo_host_store.HostRuntime.reset()
    _ISOLATION_GUARD.restore()


class _FakeWindowManager:
    """Enregistreur léger mimant EchoWindowManager sans réseau ni SSE."""

    def __init__(self) -> None:
        self.meta_events: list[dict[str, Any]] = []
        self.status_events: list[dict[str, Any]] = []
        self.delta_events: list[dict[str, Any]] = []
        self.active_events: list[dict[str, Any]] = []
        self.toasts: list[dict[str, Any]] = []
        self.raw_events: list[dict[str, Any]] = []
        self.notifications_changed: list[str] = []
        self.interactions: list[dict[str, Any]] = []
        self.live_streams_provider: Any = None
        self.event_order: list[tuple[str, Any]] = []

    def has_user_subscribers(self, user_id: str) -> bool:
        return bool(user_id)

    def set_live_streams_provider(self, provider: Any) -> None:
        self.live_streams_provider = provider

    def get_pending_interaction_chat_ids(self, chat_ids: Any = None) -> set[str]:
        return set(chat_ids or []) & {"pending-chat"}

    async def emit_turn_meta(
        self,
        user_id: str,
        chat_id: str,
        sub_type: str,
        data: dict[str, Any] | None = None,
        *,
        message_id: str | None = None,
        scope: str | None = None,
        target_client_id: str = "",
    ) -> int:
        rec = {
            "user_id": user_id,
            "chat_id": chat_id,
            "sub_type": sub_type,
            "data": dict(data or {}),
            "message_id": message_id,
            "scope": scope,
            "target_client_id": target_client_id,
        }
        self.meta_events.append(rec)
        self.event_order.append(("meta", sub_type))
        return 1

    async def emit_turn_status(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        *,
        description: str = "",
        done: bool = False,
        hidden: bool = False,
        kind: str = "running",
        seq: int | None = None,
        target_client_id: str = "",
    ) -> int:
        rec = {
            "user_id": user_id,
            "chat_id": chat_id,
            "message_id": message_id,
            "description": description,
            "done": done,
            "hidden": hidden,
            "kind": kind,
            "seq": seq,
            "target_client_id": target_client_id,
        }
        self.status_events.append(rec)
        self.event_order.append(("status", kind))
        return 1

    async def emit_turn_delta(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        *,
        delta_kind: str = "text",
        content: str | None = None,
        choices: Any = None,
        output: Any = None,
        usage: Any = None,
        selected_model_id: str | None = None,
        sources: Any = None,
        done: bool = False,
        finish_reason: str | None = None,
        error: Any = None,
        seq: int | None = None,
        target_client_id: str = "",
    ) -> int:
        rec = {
            "user_id": user_id,
            "chat_id": chat_id,
            "message_id": message_id,
            "delta_kind": delta_kind,
            "content": content,
            "choices": choices,
            "output": output,
            "usage": usage,
            "selected_model_id": selected_model_id,
            "sources": sources,
            "done": done,
            "finish_reason": finish_reason,
            "error": error,
            "seq": seq,
            "target_client_id": target_client_id,
        }
        self.delta_events.append(rec)
        if error is not None or finish_reason == "failed":
            self.event_order.append(("delta_error", finish_reason))
        else:
            self.event_order.append(("delta", content))
        return 1

    async def emit_chat_active(
        self,
        user_id: str,
        chat_id: str,
        *,
        active: bool,
        pending_approval: bool = False,
        message_id: str | None = None,
        task_ids: list[str] | None = None,
        folder_id: str | None = None,
        include_folder_id: bool = False,
    ) -> int:
        rec = {
            "user_id": user_id,
            "chat_id": chat_id,
            "active": active,
            "pending_approval": pending_approval,
            "message_id": message_id,
            "task_ids": task_ids,
            "folder_id": folder_id,
            "include_folder_id": include_folder_id,
        }
        self.active_events.append(rec)
        self.event_order.append(("active", (active, pending_approval)))
        return 1

    async def send_toast(
        self,
        user_id: str,
        content: str,
        level: str = "info",
        title: str = "ECHO",
        chat_id: str = "",
    ) -> int:
        self.toasts.append(
            {"user_id": user_id, "content": content, "level": level, "title": title, "chat_id": chat_id}
        )
        return 1

    async def send_to_user(self, user_id: str, event: dict[str, Any]) -> int:
        self.raw_events.append({"user_id": user_id, "event": event})
        return 1

    async def emit_notifications_changed(self, user_id: str) -> int:
        self.notifications_changed.append(user_id)
        return 1

    async def request_user_interaction(
        self,
        user_id: str,
        event_type: str,
        data: dict[str, Any],
        *,
        chat_id: str = "",
        message_id: str = "",
    ) -> dict[str, Any]:
        self.interactions.append(
            {"user_id": user_id, "type": event_type, "data": data, "chat_id": chat_id, "message_id": message_id}
        )
        return {"ok": True}


class TestV7TurnEngineRegistryAndBridge(unittest.IsolatedAsyncioTestCase):
    """F-D2-08 : EchoTurnRegistry, adaptateurs 1/2 args et pont HostRuntime / sio_proxy."""

    def setUp(self) -> None:
        self.reg = ete.get_turn_registry()
        self.reg.reset()
        self.wm = _FakeWindowManager()
        echo_host_store.HostRuntime.reset()

    def tearDown(self) -> None:
        self.reg.reset()
        echo_host_store.HostRuntime.reset()

    async def test_registry_lifecycle_and_one_or_two_arg_adapters(self) -> None:
        gate = asyncio.Event()

        async def _worker() -> str:
            await gate.wait()
            return "done"

        tid, task = self.reg.create_turn_task("chat-1", _worker())
        self.assertIn(tid, self.reg.list_tasks())
        self.assertEqual(self.reg.list_task_ids_by_item_id("chat-1"), [tid])
        self.assertTrue(await self.reg.has_active_tasks("chat-1"))
        self.assertTrue(await self.reg.has_active_tasks(object(), "chat-1"))
        self.assertFalse(await self.reg.has_active_tasks(object(), "chat-other"))

        self.reg.append_live_delta(
            tid,
            "chat-1",
            "msg-1",
            "hello ",
            output_items=[{"type": "message", "content": "hello "}],
            status_event={"kind": "major", "description": "Init", "done": True},
        )
        # Les statuts transitoires `running` et `running_clear` ne sont jamais persistés
        self.reg.append_live_delta(
            tid,
            "chat-1",
            "msg-1",
            "world",
            status_event={"kind": "running", "description": "En cours", "done": False},
        )
        self.reg.append_live_delta(
            tid,
            "chat-1",
            "msg-1",
            "",
            status_event={"kind": "running_clear", "description": "", "done": True},
        )

        streams_1 = await self.reg.get_live_streams_by_chat_id("chat-1")
        streams_2 = await self.reg.get_live_streams_by_chat_id(None, "chat-1")
        self.assertEqual(streams_1, streams_2)
        self.assertEqual(len(streams_1), 1)
        stream = streams_1[0]
        for key in ("chat_id", "message_id", "content", "output", "status_history"):
            self.assertIn(key, stream)
        self.assertEqual(stream["content"], "hello world")
        self.assertEqual(len(stream["status_history"]), 1)
        self.assertEqual(stream["status_history"][0]["kind"], "major")

        stopped = await self.reg.stop_item_tasks(object(), "chat-1")
        self.assertEqual(stopped, 1)
        self.assertTrue(task.cancelled() or task.done())
        self.assertFalse(await self.reg.has_active_tasks("chat-1"))

        tid2, _task2 = self.reg.create_turn_task("chat-2", _worker())
        self.assertTrue(await self.reg.stop_task(tid2))
        self.assertEqual(await self.reg.stop_chat_tasks("chat-2"), 0)

    async def test_translate_legacy_socket_and_wire_host_runtime(self) -> None:
        fake_app = types.SimpleNamespace(state=types.SimpleNamespace())
        ete.wire_turn_engine_to_host_runtime(registry=self.reg, wm=self.wm, app=fake_app)
        self.assertEqual(self.wm.live_streams_provider, self.reg.get_live_streams_by_chat_id)

        self.reg.append_live_delta("t1", "c1", "m1", "live-text")
        self.assertTrue(await echo_host_store.HostRuntime.has_active_tasks(None, "c1"))
        streams = await echo_host_store.HostRuntime.get_response_streams_by_chat_id(None, "c1")
        self.assertEqual(streams[0]["content"], "live-text")

        pending = await echo_host_store.HostRuntime.get_pending_socket_interaction_chat_ids(
            ["pending-chat", "other-chat"]
        )
        self.assertEqual(pending, {"pending-chat"})

        await echo_host_store.HostRuntime.emit_socket_event(
            "chat-events",
            {"chat_id": "c1", "message_id": "m1", "data": {"type": "chat:list", "data": {"ok": True}}},
            room="user:u1",
        )
        await echo_host_store.HostRuntime.emit_socket_event(
            "chat-events",
            {
                "chat_id": "c1",
                "message_id": "m1",
                "data": {"type": "chat:message:error", "data": {"error": {"content": "boom"}}},
            },
            room="user:u1",
        )
        self.assertEqual(len(self.wm.meta_events), 2)
        self.assertEqual(self.wm.meta_events[0]["sub_type"], "list")
        self.assertEqual(self.wm.meta_events[0]["user_id"], "u1")
        self.assertEqual(self.wm.meta_events[1]["sub_type"], "error")
        self.assertEqual(self.wm.meta_events[1]["message_id"], "m1")


class TestV7TurnEngineOrchestration(unittest.IsolatedAsyncioTestCase):
    """F-D2-09 : Verrous, identifiants, run_chat_turn, drain hook, CancelledError."""

    def setUp(self) -> None:
        self.reg = ete.get_turn_registry()
        self.reg.reset()
        self.wm = _FakeWindowManager()
        ete.register_post_turn_drain_hook(None)

    def tearDown(self) -> None:
        self.reg.reset()
        ete.register_post_turn_drain_hook(None)

    async def test_chat_ids_and_lock_serialization(self) -> None:
        self.assertTrue(ete.is_temporary_chat_id("temporary:client1:abc"))
        self.assertTrue(ete.is_temporary_chat_id("local:xyz"))
        self.assertEqual(ete.get_temporary_chat_session_id("temporary:client1:abc"), "client1")
        self.assertFalse(ete.is_saved_chat_id("temporary:client1:abc"))
        self.assertTrue(ete.is_saved_chat_id("chat-uuid-123"))

        order: list[str] = []

        async def _critical(label: str, delay: float) -> None:
            async with ete.get_chat_turn_lock("shared-chat"):
                order.append(f"start:{label}")
                await asyncio.sleep(delay)
                order.append(f"end:{label}")

        await asyncio.gather(_critical("A", 0.03), _critical("B", 0.01))
        self.assertEqual(order, ["start:A", "end:A", "start:B", "end:B"])

    async def test_run_chat_turn_new_existing_drain_and_cancel(self) -> None:
        drained: list[str] = []
        persisted: list[tuple[str, str, dict[str, Any]]] = []
        new_chats: list[str] = []
        attached_files: list[list[str]] = []

        async def _drain(cid: str) -> None:
            drained.append(cid)

        ete.register_post_turn_drain_hook(_drain)

        class _OkPipe:
            async def pipe(self, body: dict[str, Any], __user__: dict[str, Any] | None = None):
                yield "Bonjour "
                yield "ECHO"

        hooks = {
            "insert_new_chat": lambda cid, uid, data: new_chats.append(cid),
            "insert_chat_files": lambda cid, mid, fids, uid: attached_files.append(list(fids)),
            "insert_chat_turn": lambda cid, mid, data: persisted.append((cid, mid, {"init": True})),
            "persist_message": lambda cid, mid, patch: persisted.append((cid, mid, patch)),
        }
        res_new = await ete.run_chat_turn(
            form_data={
                "chat_id": "chat-new-1",
                "id": "msg-1",
                "model": "echo_orchestrator",
                "messages": [{"role": "user", "content": "Hi"}],
                "files": [{"id": "file-1", "name": "doc.pdf"}],
            },
            user={"id": "u1", "name": "Alice"},
            pipe_instance=_OkPipe(),
            wm=self.wm,
            registry=self.reg,
            is_new_chat=True,
            persist_hooks=hooks,
        )
        self.assertTrue(res_new["done"])
        self.assertEqual(res_new["content"], "Bonjour ECHO")
        self.assertEqual(new_chats, ["chat-new-1"])
        self.assertEqual(attached_files, [["file-1"]])
        self.assertEqual(self.wm.meta_events[0]["sub_type"], "list")
        self.assertEqual(self.wm.active_events[0]["active"], True)
        self.assertEqual(self.wm.active_events[-1]["active"], False)
        self.assertIn("chat-new-1", drained)
        self.assertEqual(self.wm.status_events[-1]["kind"], "running_clear")

        self.wm.meta_events.clear()
        res_existing = await ete.run_chat_turn(
            form_data={
                "chat_id": "chat-old-1",
                "id": "msg-2",
                "model": "echo_orchestrator",
                "messages": [{"role": "user", "content": "Suite"}],
            },
            user={"id": "u1"},
            pipe_instance=_OkPipe(),
            wm=self.wm,
            registry=self.reg,
            is_new_chat=False,
            persist_hooks=hooks,
        )
        self.assertTrue(res_existing["done"])
        self.assertEqual(self.wm.meta_events[0]["sub_type"], "messages")
        self.assertIn("chat-old-1", drained)

        class _CancelPipe:
            async def pipe(self, body: dict[str, Any]):
                yield "part"
                raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            await ete.run_chat_turn(
                form_data={
                    "chat_id": "chat-cancel-1",
                    "id": "msg-c",
                    "model": "echo_orchestrator",
                    "messages": [{"role": "user", "content": "Cancel"}],
                },
                user={"id": "u1"},
                pipe_instance=_CancelPipe(),
                wm=self.wm,
                registry=self.reg,
                persist_hooks=hooks,
            )
        self.assertIn("chat-cancel-1", drained)
        self.assertTrue(any(p[0] == "chat-cancel-1" and p[2].get("done") for p in persisted))

        app = types.SimpleNamespace(state=types.SimpleNamespace())
        ete.register_turn_engine_on_app(app, models={"m1": {"id": "m1"}}, pipe_instance=_OkPipe())
        self.assertIs(app.state.CHAT_COMPLETION_HANDLER, ete.run_chat_completion_internal)
        self.assertIn("m1", app.state.MODELS)


class TestV7TurnEngineFiltersAndSuture(unittest.IsolatedAsyncioTestCase):
    """F-D2-10 & F-D2-11 : Pipeline 8 filtres 0..100, toggle, file_handler, suture bit-perfect."""

    async def test_eight_filter_pipeline_order_toggle_and_file_handler(self) -> None:
        log: list[str] = []

        def _make_filter(fid: str, *, has_inlet: bool = True, has_outlet: bool = True, file_handler: bool = False):
            cls_attrs: dict[str, Any] = {"file_handler": file_handler}
            if has_inlet:
                async def _inlet(self, body: dict[str, Any], __user__: dict[str, Any] | None = None) -> dict[str, Any]:
                    log.append(f"in:{fid}")
                    return body
                cls_attrs["inlet"] = _inlet
            if has_outlet:
                async def _outlet(self, body: dict[str, Any]) -> dict[str, Any]:
                    log.append(f"out:{fid}")
                    return body
                cls_attrs["outlet"] = _outlet
            return type(f"Filter_{fid}", (), cls_attrs)()

        entries = [
            ete.FilterEntry("conversation_rag_filter", _make_filter("rag", has_inlet=False), priority=100),
            ete.FilterEntry("new_context_filter", _make_filter("ctx", file_handler=True), priority=70, file_handler=True),
            ete.FilterEntry("build_environment_domain", _make_filter("env", has_outlet=False), priority=0),
            ete.FilterEntry("codex_links_filter", _make_filter("codex"), priority=80),
            ete.FilterEntry("context_compaction_filter", _make_filter("compact"), priority=60, toggle=True),
            ete.FilterEntry("window_manager_filter", _make_filter("wm"), priority=20),
            ete.FilterEntry("user_native_context_filter", _make_filter("native"), priority=50, toggle=True),
            ete.FilterEntry("context_gauge_filter", _make_filter("gauge"), priority=40),
        ]

        form_data = {
            "messages": [{"role": "user", "content": "Hello"}],
            "files": [{"id": "f1"}],
            "metadata": {"files": [{"id": "f1"}], "skill_ids": ["s1"]},
            "skill_ids": ["s1"],
        }
        updated, flags = await ete.process_filter_functions(
            None,
            entries,
            "inlet",
            form_data,
            {"__user__": {"id": "u1"}},
            enabled_filter_ids=set(),
        )
        self.assertEqual(log, ["in:env", "in:wm", "in:gauge", "in:ctx", "in:codex"])
        self.assertTrue(flags["file_handler_used"])
        self.assertNotIn("files", updated)
        self.assertNotIn("files", updated["metadata"])

        log.clear()
        await ete.process_filter_functions(
            None,
            entries,
            "inlet",
            {"messages": []},
            {"__user__": {"id": "u1"}},
            enabled_filter_ids={"user_native_context_filter", "context_compaction_filter"},
        )
        self.assertEqual(log, ["in:env", "in:wm", "in:gauge", "in:native", "in:compact", "in:ctx", "in:codex"])

        log.clear()
        await ete.process_filter_functions(
            None,
            entries,
            "outlet",
            {"messages": []},
            {"__user__": {"id": "u1"}},
            enabled_filter_ids={"user_native_context_filter", "context_compaction_filter"},
        )
        self.assertEqual(log, ["out:wm", "out:gauge", "out:native", "out:compact", "out:ctx", "out:codex", "out:rag"])

        merged_tools = ete.merge_model_tools_and_purge_skills(
            {"meta": {"toolIds": ["t2", "t1", "t3"]}},
            ["t1"],
            updated,
        )
        self.assertEqual(merged_tools, ["t1", "t2", "t3"])
        self.assertNotIn("skill_ids", updated)
        self.assertNotIn("skill_ids", updated["metadata"])

    async def test_suture_bit_perfect_and_orchestrator_image_hook(self) -> None:
        base_msgs = [
            {"role": "user", "content": "Voir image", "_echo_user_msg_parent_id": "parent-0"}
        ]
        files = [{"id": "uploaded-1", "content_type": "image/png", "url": SAMPLE_PNG_B64}]

        orch_msgs = ete.normalize_messages_for_model(
            base_msgs,
            model_id="echo_orchestrator",
            current_user_files=files,
        )
        self.assertIsInstance(orch_msgs[0]["content"], str)
        self.assertEqual(orch_msgs[0]["_echo_user_msg_parent_id"], "parent-0")

        other_msgs = ete.normalize_messages_for_model(
            base_msgs,
            model_id="gpt-4o",
            current_user_files=files,
        )
        self.assertIsInstance(other_msgs[0]["content"], list)
        self.assertEqual(other_msgs[0]["content"][1]["type"], "image_url")

        output_items = [
            {
                "type": "function_call",
                "call_id": "call_1",
                "name": "search",
                "arguments": json.dumps({"q": "echo"}),
            },
            {
                "type": "function_call_output",
                "call_id": "call_1",
                "output": "ok",
            },
        ]
        projected = ete.process_messages_with_output(
            [
                *base_msgs,
                {"role": "tool", "tool_call_id": "orphan_999", "content": "drop-me"},
            ],
            output_items,
            assistant_message_id="asst-42",
            assistant_ts=1700000000,
        )
        roles = [m["role"] for m in projected]
        self.assertEqual(roles, ["user", "assistant", "tool"])
        asst_msg = projected[1]
        self.assertEqual(asst_msg["content"], "")
        self.assertIsNotNone(asst_msg["content"])
        self.assertEqual(asst_msg["_echo_turn_asst_id"], "asst-42")
        self.assertEqual(asst_msg["_echo_turn_asst_ts"], 1700000000)


class TestV7TurnEnginePipeToolsAndApproval(unittest.IsolatedAsyncioTestCase):
    """F-D2-12, F-D2-13, F-D2-14 : Pipe.pipe, Semaphore(5), BLQ-13, Approval Gate."""

    def setUp(self) -> None:
        self.reg = ete.get_turn_registry()
        self.reg.reset()
        self.wm = _FakeWindowManager()

    def tearDown(self) -> None:
        self.reg.reset()

    async def test_pipe_valves_fast_track_and_function_models(self) -> None:
        captured: dict[str, Any] = {}

        class _Pipe:
            class Valves(BaseModel):
                api_mode: str = Field(default="default")

            class UserValves(BaseModel):
                lang: str = Field(default="fr")

            def __init__(self) -> None:
                self.valves = self.Valves()

            def pipes(self) -> list[dict[str, str]]:
                return [{"id": "alpha", "name": "Alpha"}, {"id": "beta", "name": "Beta"}]

            async def pipe(
                self,
                body: dict[str, Any],
                __user__: dict[str, Any],
                __metadata__: dict[str, Any],
                __tools__: Any = None,
                __event_emitter__: Any = None,
                __event_call__: Any = None,
            ):
                captured["valves"] = self.valves.api_mode
                captured["user_valves"] = __user__["valves"].lang
                captured["task"] = __metadata__.get("task")
                captured["tools"] = __tools__
                captured["emitter"] = __event_emitter__
                captured["caller"] = __event_call__
                yield f"ok:{__metadata__.get('task') or 'turn'}"

        pipe = _Pipe()
        models = ete.get_function_models(
            [
                {"id": "multi", "name": "Multi", "instance": pipe},
                {"id": "solo", "name": "Solo", "instance": object()},
            ]
        )
        self.assertEqual([m["id"] for m in models], ["multi.alpha", "multi.beta", "solo"])

        chunks = [
            c
            async for c in ete.invoke_function_pipe(
                pipe,
                {"messages": []},
                user={"id": "u1"},
                metadata={"task": "turn"},
                tools={"t1": {}},
                event_emitter=lambda _e: None,
                event_call=lambda _e: None,
                valves={"api_mode": "turbo"},
                user_valves={"lang": "en"},
            )
        ]
        self.assertEqual(chunks, ["ok:turn"])
        self.assertEqual(captured["valves"], "turbo")
        self.assertEqual(captured["user_valves"], "en")
        self.assertEqual(captured["tools"], {"t1": {}})
        self.assertIsNotNone(captured["emitter"])
        self.assertIsNotNone(captured["caller"])

        title = await ete.run_fast_track_task(pipe, "title_generation", "Titre ?")
        self.assertEqual(title, "ok:title_generation")
        self.assertEqual(captured["task"], "title_generation")

    async def test_tools_semaphore_5_blq13_repetition_and_clear_running(self) -> None:
        in_flight = 0
        max_in_flight = 0
        emitted_kinds: list[str] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            if payload.get("type") == "status":
                emitted_kinds.append(str(payload["data"].get("kind")))

        events = echo_events.EchoEvents(emitter=_emitter)

        async def _slow_tool(idx: int) -> str:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.02)
            in_flight -= 1
            return f"r{idx}"

        tool_calls = [
            {"id": f"c{i}", "name": "slow", "arguments": json.dumps({"idx": i})}
            for i in range(10)
        ]
        prepared = ete.prepare_tool_call(tool_calls[0])
        self.assertEqual(prepared["status"], "completed")

        batch = await ete.execute_tool_calls_batch(
            tool_calls,
            {"slow": {"callable": _slow_tool}},
            events=events,
            max_parallel=ete.ECHO_MAX_PARALLEL_TOOLS_PER_TURN,
        )
        self.assertFalse(batch["paused"])
        self.assertEqual(len(batch["results"]), 10)
        self.assertLessEqual(max_in_flight, 5)
        self.assertGreater(max_in_flight, 1)
        self.assertEqual(emitted_kinds[-1], "running_clear")

        # Anti-répétition après 2 échecs identiques
        async def _boom() -> str:
            raise RuntimeError("fail")

        hist: dict[str, int] = {}
        call = [{"id": "e1", "name": "boom", "arguments": "{}"}]
        r1 = await ete.execute_tool_calls_batch(call, {"boom": {"callable": _boom}}, events=events, failure_history=hist)
        self.assertFalse(r1["results"][0]["ok"])
        r2 = await ete.execute_tool_calls_batch(call, {"boom": {"callable": _boom}}, events=events, failure_history=hist)
        self.assertFalse(r2["results"][0]["ok"])
        self.assertIsNotNone(ete.tool_repetition_error("boom", {}, hist))
        r3 = await ete.execute_tool_calls_batch(call, {"boom": {"callable": _boom}}, events=events, failure_history=hist)
        self.assertIn("bloqué", r3["results"][0]["result"].lower())
        self.assertEqual(emitted_kinds[-1], "running_clear")

    async def test_blq13_stream_error_flushes_deltas_before_failed_and_breaks_tools(self) -> None:
        tool_called = False
        persisted: list[dict[str, Any]] = []

        async def _never_called() -> str:
            nonlocal tool_called
            tool_called = True
            return "bad"

        class _ErrPipe:
            async def pipe(self, body: dict[str, Any]):
                yield {"choices": [{"delta": {"content": "Début partiel"}}]}
                yield {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {"id": "tc1", "name": "danger", "arguments": "{}"}
                                ]
                            },
                            "finish_reason": "error",
                        }
                    ],
                    "error": {"message": "upstream 500"},
                }

        res = await ete.run_chat_turn(
            form_data={
                "chat_id": "chat-err-1",
                "id": "msg-err-1",
                "model": "echo_orchestrator",
                "messages": [{"role": "user", "content": "Go"}],
            },
            user={"id": "u1"},
            pipe_instance=_ErrPipe(),
            tools_map={"danger": {"callable": _never_called}},
            wm=self.wm,
            registry=self.reg,
            persist_hooks={"persist_message": lambda cid, mid, patch: persisted.append(patch)},
        )
        self.assertFalse(tool_called)
        self.assertEqual(res["finish_reason"], "failed")
        self.assertIn("upstream 500", res["error"])
        self.assertTrue(any(p.get("error", {}).get("content") == "upstream 500" for p in persisted))
        # Vérifie formellement l'ordre : flush du texte partiel AVANT delta_error(failed)
        idx_flush = next(i for i, e in enumerate(self.wm.event_order) if e == ("delta", "Début partiel"))
        idx_err = next(i for i, e in enumerate(self.wm.event_order) if e == ("delta_error", "failed"))
        self.assertLess(idx_flush, idx_err)

    async def test_approval_gate_modes_pause_resolve_and_resume(self) -> None:
        self.assertEqual(ete.resolve_tool_approval_mode(metadata={"tool_approval_mode": "ask"}), "ask")
        self.assertFalse(
            ete.requires_tool_approval("write_file", {"a": 1}, approval_mode="ask", is_saved_chat=False)
        )
        fp = ete.tool_permission_fingerprint("write_file", {"a": 1})
        self.assertFalse(
            ete.requires_tool_approval(
                "write_file",
                {"a": 1},
                approval_mode="ask",
                approved_fingerprints={fp},
                is_saved_chat=True,
            )
        )
        self.assertTrue(
            ete.requires_tool_approval("write_file", {"a": 1}, approval_mode="auto", is_saved_chat=True)
        )
        self.assertFalse(
            ete.requires_tool_approval("read_file", {"a": 1}, approval_mode="auto", is_saved_chat=True)
        )

        emitted_kinds: list[str] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            if payload.get("type") == "status":
                emitted_kinds.append(str(payload["data"].get("kind")))

        events = echo_events.EchoEvents(emitter=_emitter)
        batch = await ete.execute_tool_calls_batch(
            [{"id": "ap1", "name": "write_file", "arguments": {"path": "x.txt"}}],
            {"write_file": {"callable": lambda path: f"wrote:{path}"}},
            events=events,
            approval_mode="ask",
            is_saved_chat=True,
            user_id="u1",
            chat_id="chat-ap-1",
            message_id="msg-ap-1",
            wm=self.wm,
        )
        self.assertTrue(batch["paused"])
        self.assertEqual(self.wm.active_events[-1]["pending_approval"], True)
        self.assertEqual(len(ete.pending_tool_calls(batch["output_items"])), 1)

        # Reject
        rej = ete.resolve_tool_call_output(
            batch["output_items"],
            ete.ResolveToolCallForm(tool_call_id="ap1", action="reject", reason="Non merci"),
        )
        self.assertEqual(rej["status"], "rejected")
        self.assertFalse(rej["should_execute"])

        # Answer
        ans = ete.resolve_tool_call_output(
            batch["output_items"],
            ete.ResolveToolCallForm(tool_call_id="ap1", action="answer", answer="42"),
        )
        self.assertEqual(ans["status"], "answered")
        self.assertFalse(ans["should_execute"])

        # Approve + Resume
        app_res = ete.resolve_tool_call_output(
            batch["output_items"],
            ete.ResolveToolCallForm(tool_call_id="ap1", action="approve", remember=True),
        )
        self.assertTrue(app_res["should_execute"])
        resume_payload = ete.build_tool_approval_resume_payload("chat-ap-1", "msg-ap-1", app_res)
        resumed = await ete.resume_tool_calls(
            resume_payload,
            {"write_file": {"callable": lambda path: f"wrote:{path}"}},
            events=events,
        )
        self.assertEqual(resumed["results"][0]["result"], "wrote:x.txt")
        self.assertEqual(emitted_kinds[-1], "running_clear")


class TestV7TurnEnginePostProcessTemplatesActionsBusSSE(unittest.IsolatedAsyncioTestCase):
    """F-D2-15, F-D2-16, F-D2-17, F-D2-18, F-D2-25."""

    def setUp(self) -> None:
        self.wm = _FakeWindowManager()
        ete.get_system_event_bus().reset()

    def tearDown(self) -> None:
        ete.get_system_event_bus().reset()

    async def test_base64_ssrf_and_embed_externalization(self) -> None:
        saved: list[str] = []

        def _save_cb(data: bytes, filename: str, mime: str) -> str:
            saved.append(f"{mime}:{len(data)}")
            return f"/files/{filename}"

        img_url = ete.get_image_url_from_base64(SAMPLE_PNG_B64, save_callback=_save_cb)
        self.assertTrue(img_url and img_url.startswith("/files/image_"))
        md = ete.convert_markdown_base64_images(f"Voir ![px]({SAMPLE_PNG_B64})", save_callback=_save_cb)
        self.assertIn("(/files/image_", md)
        self.assertNotIn("data:image/png;base64,", md)

        self.assertFalse(ete.validate_remote_file_url("http://127.0.0.1/secret", allow_local=False))
        self.assertFalse(
            ete.validate_remote_file_url("http://169.254.169.254/latest/meta-data/", allow_local=False)
        )

        huge_html = "<html><body>" + ("x" * 5000) + "</body></html>"
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(echo_paths, "get_echo_embeds_dir", return_value=tmpdir):
                processed = ete.process_tool_result(
                    {
                        "content": f"ok ![px]({SAMPLE_PNG_B64})",
                        "files": [
                            {"url": "http://127.0.0.1/private.bin"},
                            {"url": SAMPLE_PNG_B64, "name": "ok.png"},
                        ],
                        "embeds": [huge_html],
                    },
                    user_id="u1",
                    chat_id="c1",
                    save_callback=_save_cb,
                )
        self.assertEqual(len(processed["files"]), 1)
        self.assertTrue(processed["files"][0]["url"].startswith("/files/"))
        self.assertEqual(len(processed["embeds"]), 1)
        self.assertTrue(processed["embeds"][0].startswith("echo-embed://"))

    async def test_seven_task_templates_anti_injection_and_background_tasks(self) -> None:
        user = {"id": "u1", "name": "SECRET_ALICE"}
        poison = "user_payload={{USER_NAME}}"
        msgs = [{"role": "user", "content": poison}]
        tpl = "SYS={{USER_NAME}} | MSG={{MESSAGES}} | PRM={{PROMPT}} | TYP={{TYPE}}"

        rendered_list = [
            await ete.title_generation_template(tpl, msgs, user=user),
            await ete.tags_generation_template(tpl, msgs, user=user),
            await ete.follow_up_generation_template(tpl, msgs, user=user),
            await ete.image_prompt_generation_template(tpl, msgs, user=user),
            await ete.emoji_generation_template(tpl, poison, user=user),
            await ete.autocomplete_generation_template(tpl, poison, msgs, "sentence", user=user),
            await ete.query_generation_template(tpl, msgs, user=user),
        ]
        for idx, rendered in enumerate(rendered_list):
            with self.subTest(generator_index=idx):
                self.assertIn("SYS=SECRET_ALICE", rendered)
                self.assertIn("user_payload={{USER_NAME}}", rendered)
                self.assertNotIn("user_payload=SECRET_ALICE", rendered)

        class _TaskPipe:
            async def pipe(self, body: dict[str, Any], __metadata__: dict[str, Any]):
                t = __metadata__.get("task")
                if t == "follow_up_generation":
                    yield '["Question 1", "Question 2"]'
                elif t == "title_generation":
                    yield '"Titre ECHO"'
                elif t == "tags_generation":
                    yield '["echo", "v7"]'

        bg_res = await ete.background_tasks_handler(
            pipe_instance=_TaskPipe(),
            user=user,
            chat_id="saved-chat-1",
            message_id="m1",
            messages=msgs,
            features={"follow_up_generation": True, "title_generation": True, "tags_generation": True},
            wm=self.wm,
        )
        self.assertEqual(bg_res["follow_ups"], ["Question 1", "Question 2"])
        self.assertEqual(bg_res["title"], "Titre ECHO")
        self.assertEqual(bg_res["tags"], ["echo", "v7"])
        self.assertEqual([m["sub_type"] for m in self.wm.meta_events], ["follow_ups", "title", "tags"])

    async def test_execute_chat_action_print_pdf_contract(self) -> None:
        spec = importlib.util.spec_from_file_location("test_print_pdf_action", str(PRINT_PDF_ACTION_PATH))
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        action_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(action_mod)
        action_inst = action_mod.Action()

        calls: list[dict[str, Any]] = []
        emitted: list[dict[str, Any]] = []

        async def _emitter(ev: dict[str, Any]) -> None:
            emitted.append(ev)

        async def _caller(ev: dict[str, Any]) -> dict[str, Any]:
            calls.append(ev)
            return {"success": True}

        await ete.execute_chat_action(
            "print_pdf_action",
            {"id": "msg-99", "chat_id": "chat-99"},
            {"id": "u1"},
            action_instance=action_inst,
            metadata={"chat_id": "chat-99", "message_id": "msg-99"},
            event_emitter=_emitter,
            event_call=_caller,
        )
        self.assertTrue(calls)
        self.assertEqual(calls[0]["type"], "echo:print_message")
        self.assertEqual(calls[0]["data"]["selector"], "#message-msg-99")
        status_kinds = [e["data"].get("kind") for e in emitted if e.get("type") == "status"]
        self.assertIn("running", status_kinds)
        self.assertNotIn("error", status_kinds)
        self.assertEqual(status_kinds[-1], "running_clear")

    async def test_system_event_bus_and_no_webhook_sink(self) -> None:
        self.assertTrue(CLONED_EVENT_PATH.exists())
        self.assertFalse(hasattr(ete, "WebhookEventSink"))
        bus = ete.get_system_event_bus()
        seen: list[tuple[str, dict[str, Any]]] = []

        class _CloneEvent:
            async def event(self, event: dict[str, Any], __event_name__: str | None = None, __request__: Any = None):
                seen.append((str(__event_name__), event))

        bus.register_event_module(_CloneEvent(), event_names={ete.TURN_SYSTEM_EVENT_CHAT_CLONED})
        bus.register_notification_sink(ete.NotificationEventSink(wm=self.wm))

        payload = {"actor": {"id": "u1"}, "subject": {"id": "new-c"}, "data": {"original_chat_id": "old-c"}}
        with mock.patch.object(echo_host_store.HostNotifications, "insert_notifications", new=mock.AsyncMock(return_value=set())):
            await bus.publish(ete.TURN_SYSTEM_EVENT_CHAT_CLONED, payload)

        self.assertEqual(seen, [("chat.cloned", payload)])
        self.assertEqual(self.wm.notifications_changed, ["u1"])

    async def test_openai_sse_json_and_fanout(self) -> None:
        class _StreamPipe:
            async def pipe(self, body: dict[str, Any]):
                yield f"Echo:{body.get('model')}:"
                yield "OK"

        app = types.SimpleNamespace(state=types.SimpleNamespace(ECHO_TURN_PIPE=_StreamPipe()))
        req = types.SimpleNamespace(app=app)

        # stream=True -> SSE OpenAI + data: [DONE]
        sse_gen = await ete.run_chat_completion_internal(
            req,
            {"model": "echo_orchestrator", "stream": True, "messages": [{"role": "user", "content": "Hi"}]},
            user={"id": "u1"},
        )
        frames = [frame async for frame in sse_gen]
        self.assertTrue(all(f.startswith("data: ") and f.endswith("\n\n") for f in frames))
        self.assertEqual(frames[-1], ete.TURN_SSE_DONE_FRAME)
        final_chunk = json.loads(frames[-2][len("data: ") :].strip())
        self.assertEqual(final_chunk["choices"][0]["finish_reason"], "stop")

        # stream=False -> chat.completion compatible EchoEvalBridge
        resp = await ete.run_chat_completion_internal(
            req,
            {"model": "echo_orchestrator", "stream": False, "messages": [{"role": "user", "content": "Hi"}]},
            user={"id": "u1"},
        )
        self.assertEqual(resp["object"], "chat.completion")
        self.assertEqual(resp["choices"][0]["message"]["content"], "Echo:echo_orchestrator:OK")
        self.assertIn("echo_meta", resp)

        # Fan-out multi-modèles
        fanout = await ete.run_chat_completion_internal(
            req,
            {"models": ["m1", "m2"], "stream": False, "messages": [{"role": "user", "content": "Hi"}]},
            user={"id": "u1"},
        )
        self.assertEqual(len(fanout["responses"]), 2)
        self.assertEqual(fanout["responses"][0]["model"], "m1")
        self.assertEqual(fanout["responses"][1]["model"], "m2")


class TestV7TurnEngineStaticGuards(unittest.TestCase):
    """Gardes statiques AST (zéro imports interdits, Pass #10, constantes) et FIFO anti-fragile."""

    def test_ast_zero_forbidden_imports_pass10_and_constants(self) -> None:
        src = TURN_ENGINE_PATH.read_text(encoding="utf-8")
        self.assertIn(SPDX_MARKER, src)
        tree = ast.parse(src, filename=str(TURN_ENGINE_PATH))

        forbidden_found: list[str] = []
        event_status_calls: list[int] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == p or alias.name.startswith(f"{p}.") for p in FORBIDDEN_V7_IMPORT_PREFIXES):
                        forbidden_found.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if any(node.module == p or node.module.startswith(f"{p}.") for p in FORBIDDEN_V7_IMPORT_PREFIXES):
                    forbidden_found.append(node.module)
            elif isinstance(node, ast.Call):
                fn_name = ""
                if isinstance(node.func, ast.Name):
                    fn_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    fn_name = node.func.attr
                    if fn_name == "status":
                        recv = node.func.value
                        recv_name = recv.id if isinstance(recv, ast.Name) else (recv.attr if isinstance(recv, ast.Attribute) else "")
                        if "event" in recv_name.lower():
                            event_status_calls.append(getattr(node, "lineno", 0))
                if fn_name in ("__import__", "import_module") and node.args:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        mod = first.value
                        if any(mod == p or mod.startswith(f"{p}.") for p in FORBIDDEN_V7_IMPORT_PREFIXES):
                            forbidden_found.append(f"{fn_name}({mod})")

        self.assertEqual(forbidden_found, [], f"Imports interdits détectés: {forbidden_found}")
        self.assertEqual(event_status_calls, [], f"Appels .status() interdits Pass #10: {event_status_calls}")

        top_level_names: set[str] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        top_level_names.add(target.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                top_level_names.add(stmt.target.id)

        missing = [name for name in EXPECTED_MODULE_CONSTANTS if name not in top_level_names]
        self.assertEqual(missing, [], f"Constantes manquantes: {missing}")

    def test_fifo_headers_and_spdx_antifragile(self) -> None:
        for path in (TURN_ENGINE_PATH, TEST_PATH, AUDIT_PATH):
            with self.subTest(file=path.name):
                raw = path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"BOM interdit dans {path}")
                self.assertNotIn(b"\r", raw, f"CRLF interdit dans {path}")
                text = raw.decode("utf-8")
                self.assertIn(SPDX_MARKER, text)

                ver_match = HEADER_VERSION_RE.search(text)
                self.assertIsNotNone(ver_match, f"version manquante dans {path}")
                assert ver_match is not None
                actual_version = ver_match.group(1)
                self.assertRegex(actual_version, V7_VERSION_RE)

                hist_marker = "# Historique des versions :"
                self.assertIn(hist_marker, text)
                after = text.split(hist_marker, 1)[1]
                hist_block: list[str] = []
                for line in after.splitlines()[1:]:
                    if not line.startswith("#"):
                        break
                    m = HISTORY_ENTRY_RE.match(line)
                    if m:
                        hist_block.append(m.group(1))
                self.assertGreaterEqual(len(hist_block), 1)
                self.assertLessEqual(len(hist_block), FIFO_MAX_ENTRIES)
                self.assertEqual(hist_block[0], actual_version)


if __name__ == "__main__":
    unittest.main()
