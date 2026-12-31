# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests V7-06 — Bus streaming WS echo_window_manager (SD2.3)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Suite de tests anti-régression pour le bus streaming WS /echo/v1/wm/ws (echo_window_manager v7.0.0.1).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-06 (SD2.3) — Suite de tests anti-régression pour le bus streaming WS /echo/v1/wm/ws (echo_window_manager v7.0.0.1).

from __future__ import annotations

import ast
import asyncio
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

from _test_isolation import ModuleIsolationGuard, REPO_ROOT

LIBS_DIR = REPO_ROOT / "14-owui-libs"
WM_PATH = LIBS_DIR / "echo_window_manager.py"
TEST_PATH = REPO_ROOT / "ci" / "no_regress_tests" / "test_v7_wm_streaming_bus.py"
AUDIT_PATH = REPO_ROOT / "ci" / "audit_kiss_ssot.py"

FORBIDDEN_V7_IMPORT_PREFIXES = (
    "open_webui",
    "langchain",
    "langchain_core",
    "sqlalchemy",
    "redis",
    "socketio",
    "sqlite3",
)
FIFO_MAX_ENTRIES = 5
V7_VERSION_RE = re.compile(r"^7\.0\.0\.\d+$")
HEADER_VERSION_RE = re.compile(r"^version:\s*([^\s]+)\s*$", re.MULTILINE)
HISTORY_ENTRY_RE = re.compile(r"^#\s*(\d+\.\d+\.\d+\.\d+):", re.MULTILINE)
SPDX_MARKER = "SPDX-License-Identifier: Apache-2.0"

EXPECTED_V7_EVENT_TYPES = frozenset({
    "echo_turn_delta",
    "echo_turn_status",
    "echo_turn_meta",
    "echo_chat_active",
    "echo_channel_message",
    "echo_channel_typing",
    "echo_chat_presence",
    "echo_notifications_changed",
    "echo_access_updated",
    "echo_calendar_alert",
})
EXPECTED_META_SUBTYPES = frozenset({
    "files",
    "embeds",
    "source",
    "citation",
    "code_execution",
    "voice",
    "follow_ups",
    "title",
    "tags",
    "outlet",
    "messages",
    "list",
    "reload",
    "error",
    "cancel",
})
EXPECTED_V7_RPC_ACTIONS = frozenset({
    "chat_join",
    "chat_leave",
    "chat_typing",
    "chat_read",
})
EXPECTED_MODULE_CONSTANTS = (
    "ECHO_WM_PROTOCOL_VERSION",
    "ECHO_WM_CLIENT_QUEUE_MAXSIZE",
    "ECHO_WM_PING_INTERVAL_SEC",
    "ECHO_WM_INTERACTION_DEFAULT_TIMEOUT_MS",
    "ECHO_WM_INTERACTION_MIN_TIMEOUT_MS",
    "ECHO_WM_INTERACTION_MAX_TIMEOUT_MS",
    "ECHO_WM_INTERACTION_REPLAY_MIN_MS",
    "ECHO_WM_TEMP_CHAT_TTL_SEC",
    "ECHO_WM_TEMP_CHAT_MAX_ENTRIES",
    "ECHO_WM_TEMP_CHAT_PREFIXES",
    "ECHO_WM_SAVED_CHAT_EXCLUDED_PREFIXES",
    "ECHO_WM_APP_TICKET_DEFAULT_TTL_SEC",
    "ECHO_WM_REVOKED_RUNS_MAX_ENTRIES",
    "ECHO_WM_SANDBOX_OWNERS_MAX_ENTRIES",
    "ECHO_WM_SANDBOX_OFFSETS_MAX_ENTRIES",
    "ECHO_WM_CHAT_OWNER_CACHE_MAX_ENTRIES",
    "ECHO_WM_TURN_SEQ_MAX_ENTRIES",
    "ECHO_WM_TURN_DELTA_KINDS",
    "ECHO_WM_TURN_STATUS_KINDS",
    "ECHO_WM_TURN_STATUS_KIND_ALIASES",
    "ECHO_WM_TURN_META_SUBTYPES",
    "ECHO_WM_V7_EVENT_TYPES",
    "ECHO_WM_PROTECTED_CONTROL_TYPES",
    "ECHO_WM_V7_RPC_ACTIONS",
)

_ISOLATION_GUARD = ModuleIsolationGuard()
ewm = None
echo_host_store = None


def setUpModule() -> None:
    global ewm, echo_host_store
    _ISOLATION_GUARD.snapshot()
    if str(LIBS_DIR) not in sys.path:
        sys.path.insert(0, str(LIBS_DIR))
    import echo_host_store as hs_mod
    import echo_window_manager as wm_mod

    echo_host_store = hs_mod
    ewm = wm_mod


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _drain(q: asyncio.Queue) -> list[dict]:
    items: list[dict] = []
    while not q.empty():
        items.append(q.get_nowait())
    return items


class TestV7WmHandshakeAndConstants(unittest.TestCase):
    """Contrôle du handshake wm_connected protocol_version 2 et des constantes SSOT."""

    def test_wm_connected_event_ssot(self) -> None:
        wm = ewm.EchoWindowManager()
        expected = {
            "type": "wm_connected",
            "client_id": "cid-1",
            "user_id": "u1",
            "protocol_version": 2,
        }
        self.assertEqual(ewm.build_wm_connected_event("cid-1", "u1"), expected)
        self.assertEqual(wm.build_connected_event("u1", "cid-1"), expected)

    def test_ssot_constants(self) -> None:
        self.assertEqual(ewm.ECHO_WM_PROTOCOL_VERSION, 2)
        self.assertEqual(ewm.ECHO_WM_CLIENT_QUEUE_MAXSIZE, 256)
        self.assertEqual(ewm.ECHO_WM_PING_INTERVAL_SEC, 20)
        self.assertEqual(ewm.ECHO_WM_INTERACTION_MIN_TIMEOUT_MS, 10_000)
        self.assertEqual(ewm.ECHO_WM_INTERACTION_MAX_TIMEOUT_MS, 600_000)
        self.assertEqual(ewm.ECHO_WM_INTERACTION_DEFAULT_TIMEOUT_MS, 300_000)
        self.assertEqual(ewm.ECHO_WM_INTERACTION_REPLAY_MIN_MS, 1_000)
        self.assertEqual(ewm.ECHO_WM_TEMP_CHAT_TTL_SEC, 86_400)
        self.assertEqual(len(ewm.ECHO_WM_V7_EVENT_TYPES), 10)
        self.assertEqual(ewm.ECHO_WM_V7_EVENT_TYPES, EXPECTED_V7_EVENT_TYPES)
        self.assertEqual(len(ewm.ECHO_WM_TURN_META_SUBTYPES), 15)
        self.assertEqual(ewm.ECHO_WM_TURN_META_SUBTYPES, EXPECTED_META_SUBTYPES)
        self.assertEqual(len(ewm.ECHO_WM_V7_RPC_ACTIONS), 4)
        self.assertEqual(ewm.ECHO_WM_V7_RPC_ACTIONS, EXPECTED_V7_RPC_ACTIONS)


class TestV7WmTenServerEvents(unittest.IsolatedAsyncioTestCase):
    """Couverture exhaustive des 10 trames S→C V7."""

    async def test_emit_turn_delta_kinds_seq_fields_and_invalid(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "c1")

        # 4 delta_kind valides + auto-incrément seq 1, 2, 3, 4
        await wm.emit_turn_delta("u1", "chat-1", "msg-1", delta_kind="text", content="hi")
        await wm.emit_turn_delta("u1", "chat-1", "msg-1", delta_kind="output", output=[{"type": "msg"}])
        await wm.emit_turn_delta(
            "u1",
            "chat-1",
            "msg-1",
            delta_kind="replace",
            content="full",
            choices=[{"index": 0}],
            usage={"total_tokens": 42},
            selected_model_id="MODEL_APOLLO",
            sources=[{"id": "s1"}],
        )
        await wm.emit_turn_delta(
            "u1",
            "chat-1",
            "msg-1",
            delta_kind="completion",
            done=True,
            finish_reason="stop",
            error={"code": "none"},
        )
        events = _drain(q)
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4])
        self.assertEqual([e["delta_kind"] for e in events], ["text", "output", "replace", "completion"])
        self.assertEqual(events[0]["content"], "hi")
        self.assertFalse(events[0]["done"])
        self.assertEqual(events[1]["output"], [{"type": "msg"}])
        self.assertEqual(events[2]["choices"], [{"index": 0}])
        self.assertEqual(events[2]["usage"], {"total_tokens": 42})
        self.assertEqual(events[2]["selected_model_id"], "MODEL_APOLLO")
        self.assertEqual(events[2]["sources"], [{"id": "s1"}])
        self.assertTrue(events[3]["done"])
        self.assertEqual(events[3]["finish_reason"], "stop")
        self.assertEqual(events[3]["error"], {"code": "none"})

        # reset_turn_seq remet le compteur à 1
        wm.reset_turn_seq("chat-1", "msg-1")
        await wm.emit_turn_delta("u1", "chat-1", "msg-1", delta_kind="text", content="after-reset")
        self.assertEqual(_drain(q)[0]["seq"], 1)

        with self.assertRaises(ValueError):
            await wm.emit_turn_delta("u1", "chat-1", "msg-1", delta_kind="invalid_kind")

    async def test_emit_turn_status_kinds_alias_and_invalid(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "c1")

        for kind in ("major", "running", "running_clear", "error", "clear_running"):
            await wm.emit_turn_status("u1", "chat-1", "msg-1", description=f"d-{kind}", done=True, hidden=False, kind=kind)

        events = _drain(q)
        self.assertEqual(
            [e["status"]["kind"] for e in events],
            ["major", "running", "running_clear", "error", "running_clear"],
        )
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4, 5])
        with self.assertRaises(ValueError):
            await wm.emit_turn_status("u1", "chat-1", "msg-1", kind="legacy_unknown")

    async def test_emit_turn_meta_15_subtypes_routing_and_invalid(self) -> None:
        wm = ewm.EchoWindowManager()
        q_owner = wm.subscribe("u-owner", "c-owner")
        q_member = wm.subscribe("u-member", "c-member")
        wm.set_channel_members("chat-chan", {"u-member"})

        for sub_type in sorted(EXPECTED_META_SUBTYPES):
            await wm.emit_turn_meta(
                "u-owner",
                "chat-chan",
                sub_type,
                {"sub": sub_type},
                message_id="msg-x" if sub_type != "list" else None,
            )
            owner_ev = _drain(q_owner)
            member_ev = _drain(q_member)
            self.assertEqual(len(owner_ev), 1)
            self.assertEqual(owner_ev[0]["type"], "echo_turn_meta")
            self.assertEqual(owner_ev[0]["sub_type"], sub_type)
            self.assertEqual(owner_ev[0]["data"], {"sub": sub_type})
            if sub_type == "list":
                self.assertNotIn("message_id", owner_ev[0])
                self.assertEqual(member_ev, [])
            else:
                self.assertEqual(owner_ev[0]["message_id"], "msg-x")
                self.assertEqual(len(member_ev), 1)

        for forbidden_sub in ("chat:title", "chat:list", "echo_chat_list"):
            with self.assertRaises(ValueError):
                await wm.emit_turn_meta("u-owner", "chat-chan", forbidden_sub, {})

    async def test_emit_chat_active(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "c1")
        await wm.emit_chat_active(
            "u1",
            "chat-1",
            active=True,
            pending_approval=True,
            message_id="m1",
            task_ids=["t1", "t2"],
            folder_id="f1",
        )
        await wm.emit_chat_active(
            "u1",
            "chat-1",
            active=False,
            pending_approval=False,
            folder_id=None,
            include_folder_id=True,
        )
        ev1, ev2 = _drain(q)
        self.assertEqual(
            ev1,
            {
                "type": "echo_chat_active",
                "chat_id": "chat-1",
                "active": True,
                "pending_approval": True,
                "message_id": "m1",
                "task_ids": ["t1", "t2"],
                "folder_id": "f1",
            },
        )
        self.assertIn("folder_id", ev2)
        self.assertIsNone(ev2["folder_id"])
        self.assertFalse(ev2["active"])

    async def test_emit_channel_message(self) -> None:
        wm = ewm.EchoWindowManager()
        q_owner = wm.subscribe("u-owner", "c1")
        q_member = wm.subscribe("u-member", "c2")
        q_other = wm.subscribe("u-other", "c3")
        wm.set_channel_members("chan-1", {"u-member"})

        await wm.emit_channel_message(
            "u-owner",
            "chan-1",
            "m-9",
            {"m-9": {"content": "hello"}},
            current_id="m-9",
            author_user_id="u-author",
        )
        expected = {
            "type": "echo_channel_message",
            "chat_id": "chan-1",
            "message_id": "m-9",
            "user_id": "u-author",
            "currentId": "m-9",
            "messages": {"m-9": {"content": "hello"}},
        }
        self.assertEqual(_drain(q_owner), [expected])
        self.assertEqual(_drain(q_member), [expected])
        self.assertEqual(_drain(q_other), [])

    async def test_emit_channel_typing_and_exclude_client(self) -> None:
        wm = ewm.EchoWindowManager()
        q_sender = wm.subscribe("u1", "tab-a")
        q_other_tab = wm.subscribe("u1", "tab-b")
        q_member = wm.subscribe("u2", "tab-c")
        wm.set_channel_members("chan-2", {"u2"})

        await wm.emit_channel_typing(
            "u1",
            "chan-2",
            "u1",
            True,
            user_name="Alice",
            exclude_client_id="tab-a",
        )
        expected = {
            "type": "echo_channel_typing",
            "chat_id": "chan-2",
            "user": {"id": "u1", "name": "Alice"},
            "typing": True,
        }
        self.assertEqual(_drain(q_sender), [])
        self.assertEqual(_drain(q_other_tab), [expected])
        self.assertEqual(_drain(q_member), [expected])

    async def test_emit_chat_presence_dedup_sorted_and_fanout(self) -> None:
        wm = ewm.EchoWindowManager()
        q_u1_a = wm.subscribe("u1", "t1")
        q_u1_b = wm.subscribe("u1", "t2")
        q_u2 = wm.subscribe("u2", "t3")
        q_u3 = wm.subscribe("u3", "t4")
        wm.set_channel_members("chat-p", {"u3"})

        await wm.handle_rpc("u2", {"action": "chat_join", "chat_id": "chat-p", "client_id": "t3", "user_name": "Bob"})
        await wm.handle_rpc("u1", {"action": "chat_join", "chat_id": "chat-p", "client_id": "t1", "user_name": "Alice"})
        await wm.handle_rpc("u1", {"action": "chat_join", "chat_id": "chat-p", "client_id": "t2", "user_name": "Alice"})
        _drain(q_u1_a)
        _drain(q_u1_b)
        _drain(q_u2)
        _drain(q_u3)

        await wm.emit_chat_presence("u1", "chat-p")
        expected_participants = [
            {"id": "u1", "name": "Alice"},
            {"id": "u2", "name": "Bob"},
        ]
        for q in (q_u1_a, q_u1_b, q_u2, q_u3):
            evs = _drain(q)
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["type"], "echo_chat_presence")
            self.assertEqual(evs[0]["participants"], expected_participants)

    async def test_emit_notifications_changed_private(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "c1")
        q2 = wm.subscribe("u2", "c2")
        await wm.emit_notifications_changed("u1")
        self.assertEqual(_drain(q1), [{"type": "echo_notifications_changed"}])
        self.assertEqual(_drain(q2), [])

    async def test_emit_access_updated_targeted_and_broadcast(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "c1")
        q2 = wm.subscribe("u2", "c2")

        await wm.emit_access_updated("u1")
        self.assertEqual(_drain(q1), [{"type": "echo_access_updated"}])
        self.assertEqual(_drain(q2), [])

        await wm.emit_access_updated("")
        self.assertEqual(_drain(q1), [{"type": "echo_access_updated"}])
        self.assertEqual(_drain(q2), [{"type": "echo_access_updated"}])

    async def test_emit_calendar_alert_all_fields(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "c1")
        q2 = wm.subscribe("u2", "c2")
        await wm.emit_calendar_alert(
            "u1",
            event_id="evt-1",
            title="Standup",
            description="Sync equipe",
            start_at=1700000000,
            minutes_until=15,
            calendar_id="cal-main",
            location="Salle 2",
        )
        self.assertEqual(
            _drain(q1),
            [
                {
                    "type": "echo_calendar_alert",
                    "event_id": "evt-1",
                    "title": "Standup",
                    "description": "Sync equipe",
                    "start_at": 1700000000,
                    "minutes_until": 15,
                    "calendar_id": "cal-main",
                    "location": "Salle 2",
                }
            ],
        )
        self.assertEqual(_drain(q2), [])


class TestV7WmInteractionsAndPersistence(unittest.IsolatedAsyncioTestCase):
    """Couverture request:elicitation, clamp 10s..600s, replay filtré, décompte et concurrence."""

    async def test_elicitation_resumable_and_timeout_clamp_matrix(self) -> None:
        self.assertIn("request:elicitation", ewm._RESUMABLE_INTERACTION_TYPES)
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "c1")

        cases = [
            (500, 10_000),
            (1_000, 10_000),
            (0, 300_000),
            (-10, 300_000),
            (45_000, 45_000),
            (900_000, 600_000),
        ]
        for raw_ms, expected_ms in cases:
            task = asyncio.create_task(
                wm.request_user_interaction(
                    "u1",
                    "request:elicitation",
                    {"prompt": "valider"},
                    chat_id="chat-clamp",
                    message_id="m-1",
                    timeout_ms=raw_ms,
                )
            )
            req_event = None
            for _ in range(5):
                ev = await asyncio.wait_for(q.get(), timeout=1.0)
                if ev.get("type") == "echo_interaction_request":
                    req_event = ev
                    break
            self.assertIsNotNone(req_event)
            assert req_event is not None
            self.assertEqual(req_event["timeout_ms"], expected_ms)
            self.assertEqual(req_event["data"]["timeout_ms"], expected_ms)
            await wm.handle_rpc(
                "u1",
                {
                    "action": "interaction_response",
                    "interaction_id": req_event["interaction_id"],
                    "result": {"ok": True},
                },
            )
            res = await asyncio.wait_for(task, timeout=1.0)
            self.assertEqual(res, {"ok": True})
            _drain(q)

    async def test_elicitation_full_cycle_approval_and_replay(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "tab-1")

        task = asyncio.create_task(
            wm.request_user_interaction(
                "u1",
                "request:elicitation",
                {"question": "Proceed?"},
                chat_id="chat-elicit",
                message_id="msg-elicit",
                timeout_ms=60_000,
            )
        )
        await asyncio.sleep(0.01)
        self.assertIn("chat-elicit", wm.get_pending_interaction_chat_ids(["chat-elicit"]))
        evs_initial = _drain(q1)
        approval_on = [e for e in evs_initial if e["type"] == "echo_chat_pending_approval"]
        req_evs = [e for e in evs_initial if e["type"] == "echo_interaction_request"]
        self.assertTrue(any(e["pending_approval"] is True for e in approval_on))
        self.assertEqual(len(req_evs), 1)
        iid = req_evs[0]["interaction_id"]

        # Reconnexion sur un 2e onglet : replay résumable
        q2 = wm.subscribe("u1", "tab-2")
        replayed = wm.replay_pending_interactions_for_client("u1", "tab-2")
        self.assertEqual(replayed, 1)
        replay_ev = _drain(q2)[0]
        self.assertTrue(replay_ev["replayed"])
        self.assertEqual(replay_ev["interaction_id"], iid)
        self.assertGreaterEqual(replay_ev["timeout_ms"], 1_000)

        # Résolution
        rpc_res = await wm.handle_rpc(
            "u1",
            {
                "action": "interaction_response",
                "interaction_id": iid,
                "result": {"accepted": True},
            },
        )
        self.assertEqual(rpc_res["status"], "ok")
        self.assertEqual(await asyncio.wait_for(task, timeout=1.0), {"accepted": True})
        self.assertNotIn("chat-elicit", wm.get_pending_interaction_chat_ids(["chat-elicit"]))
        post_evs = _drain(q1)
        self.assertTrue(any(e["type"] == "echo_interaction_done" and e["interaction_id"] == iid for e in post_evs))
        self.assertTrue(any(e["type"] == "echo_chat_pending_approval" and e["pending_approval"] is False for e in post_evs))

    async def test_filtered_replay_on_chat_join_and_unfiltered_replay(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "tab-1")
        t_a = asyncio.create_task(
            wm.request_user_interaction("u1", "confirmation", {"c": "A"}, chat_id="chat-A", timeout_ms=30_000)
        )
        t_b = asyncio.create_task(
            wm.request_user_interaction("u1", "request:elicitation", {"c": "B"}, chat_id="chat-B", timeout_ms=30_000)
        )
        await asyncio.sleep(0.01)
        reqs = [e for e in _drain(q1) if e["type"] == "echo_interaction_request"]
        self.assertEqual(len(reqs), 2)

        q2 = wm.subscribe("u1", "tab-2")
        join_res = await wm.handle_rpc("u1", {"action": "chat_join", "chat_id": "chat-B", "client_id": "tab-2"})
        self.assertEqual(join_res["replayed_interactions"], 1)
        replayed_b = [e for e in _drain(q2) if e["type"] == "echo_interaction_request"]
        self.assertEqual([e["chat_id"] for e in replayed_b], ["chat-B"])

        # Sans chat_id : rejoue toutes les interactions de l'utilisateur
        q3 = wm.subscribe("u1", "tab-3")
        self.assertEqual(wm.replay_pending_interactions_for_client("u1", "tab-3"), 2)
        replayed_all = {e["chat_id"] for e in _drain(q3) if e["type"] == "echo_interaction_request"}
        self.assertEqual(replayed_all, {"chat-A", "chat-B"})

        for req in reqs:
            await wm.handle_rpc(
                "u1",
                {"action": "interaction_response", "interaction_id": req["interaction_id"], "result": "ok"},
            )
        await asyncio.gather(t_a, t_b)

    async def test_monotonic_remaining_ms_decrement_and_floor(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "tab-1")

        task = asyncio.create_task(
            wm.request_user_interaction(
                "u1",
                "request:elicitation",
                {"step": 1},
                chat_id="chat-mono",
                timeout_ms=20_000,
            )
        )
        req = None
        for _ in range(5):
            ev = await asyncio.wait_for(q1.get(), timeout=1.0)
            if ev.get("type") == "echo_interaction_request":
                req = ev
                break
        self.assertIsNotNone(req)
        assert req is not None
        iid = req["interaction_id"]
        _drain(q1)

        wm.replay_pending_interactions_for_client("u1", "tab-1")
        r1 = _drain(q1)[0]["timeout_ms"]

        entry = wm._pending_interactions[iid]
        entry.deadline_mono -= 5.0
        wm.replay_pending_interactions_for_client("u1", "tab-1")
        r2 = _drain(q1)[0]["timeout_ms"]

        entry.deadline_mono = time.monotonic() + 0.1
        wm.replay_pending_interactions_for_client("u1", "tab-1")
        r3 = _drain(q1)[0]["timeout_ms"]

        self.assertGreater(r1, r2)
        self.assertGreaterEqual(r2, 1_000)
        self.assertGreater(r2, r3)
        self.assertEqual(r3, 1_000)

        await wm.handle_rpc(
            "u1",
            {"action": "interaction_response", "interaction_id": iid, "result": True},
        )
        await asyncio.wait_for(task, timeout=1.0)

    async def test_concurrent_interactions_reverse_resolution_and_cross_user_denied(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "tab-1")
        t1 = asyncio.create_task(
            wm.request_user_interaction("u1", "confirmation", {"n": 1}, chat_id="chat-c", timeout_ms=30_000)
        )
        t2 = asyncio.create_task(
            wm.request_user_interaction("u1", "request:elicitation", {"n": 2}, chat_id="chat-c", timeout_ms=30_000)
        )
        await asyncio.sleep(0.01)
        reqs = [e for e in _drain(q) if e["type"] == "echo_interaction_request"]
        self.assertEqual(len(reqs), 2)
        iid1, iid2 = reqs[0]["interaction_id"], reqs[1]["interaction_id"]

        # Refus cross-user
        denied = await wm.handle_rpc(
            "u-intruder",
            {"action": "interaction_response", "interaction_id": iid1, "result": "hijack"},
        )
        self.assertEqual(denied["status"], "not_found")

        # Résolution ordre inverse
        await wm.handle_rpc(
            "u1",
            {"action": "interaction_response", "interaction_id": iid2, "result": "second"},
        )
        await wm.handle_rpc(
            "u1",
            {"action": "interaction_response", "interaction_id": iid1, "result": "first"},
        )
        res1, res2 = await asyncio.gather(t1, t2)
        self.assertEqual((res1, res2), ("first", "second"))

    async def test_interaction_timeout_cleanup_and_done_event(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "tab-1")
        with mock.patch.object(ewm, "ECHO_WM_INTERACTION_MIN_TIMEOUT_MS", 50):
            res = await wm.request_user_interaction(
                "u1",
                "request:elicitation",
                {"ask": "slow"},
                chat_id="chat-to",
                timeout_ms=50,
            )
        self.assertEqual(res, {"error": "Interaction timeout"})
        self.assertEqual(wm._pending_interactions, {})
        evs = _drain(q)
        self.assertTrue(any(e["type"] == "echo_interaction_done" for e in evs))


class TestV7WmRpcActions(unittest.IsolatedAsyncioTestCase):
    """Tests des 4 RPC C→S : chat_join, chat_leave, chat_typing, chat_read."""

    async def test_chat_join_and_leave_and_unsubscribe_keeps_pending(self) -> None:
        wm = ewm.EchoWindowManager()
        q1 = wm.subscribe("u1", "tab-1")
        q2 = wm.subscribe("u2", "tab-2")

        missing = await wm.handle_rpc("u1", {"action": "chat_join", "chat_id": ""})
        self.assertEqual(missing, {"status": "error", "error": "missing chat_id"})

        # Sync provider
        wm.set_live_streams_provider(lambda cid: [{"message_id": "m-sync", "chat_id": cid}])
        join1 = await wm.handle_rpc(
            "u1",
            {"action": "chat_join", "chat_id": "chat-r", "client_id": "tab-1", "user_name": "Alice"},
        )
        self.assertEqual(join1["status"], "ok")
        self.assertEqual(join1["live_streams"], [{"message_id": "m-sync", "chat_id": "chat-r"}])
        self.assertEqual(join1["participants"], [{"id": "u1", "name": "Alice"}])

        # Async provider
        async def _async_streams(cid: str):
            return [{"message_id": "m-async", "chat_id": cid}]

        wm.set_live_streams_provider(_async_streams)
        join2 = await wm.handle_rpc(
            "u2",
            {"action": "chat_join", "chat_id": "chat-r", "client_id": "tab-2", "user_name": "Bob"},
        )
        self.assertEqual(join2["live_streams"], [{"message_id": "m-async", "chat_id": "chat-r"}])
        self.assertEqual(join2["participants"], [{"id": "u1", "name": "Alice"}, {"id": "u2", "name": "Bob"}])

        # chat_leave retire tab-2 et diffuse la présence mise à jour
        _drain(q1)
        _drain(q2)
        leave2 = await wm.handle_rpc("u2", {"action": "chat_leave", "chat_id": "chat-r", "client_id": "tab-2"})
        self.assertEqual(leave2["participants"], [{"id": "u1", "name": "Alice"}])
        pres_evs = [e for e in _drain(q1) if e["type"] == "echo_chat_presence"]
        self.assertTrue(any(e["participants"] == [{"id": "u1", "name": "Alice"}] for e in pres_evs))

        # unsubscribe nettoie la présence sans purger _pending_interactions
        wm.subscribe("u2", "tab-2b")
        await wm.handle_rpc("u2", {"action": "chat_join", "chat_id": "chat-r", "client_id": "tab-2b", "user_name": "Bob"})
        pending_task = asyncio.create_task(
            wm.request_user_interaction("u2", "request:elicitation", {"k": "v"}, chat_id="chat-r", timeout_ms=30_000)
        )
        await asyncio.sleep(0.01)
        self.assertEqual(len(wm._pending_interactions), 1)
        _drain(q1)
        wm.unsubscribe("u2", "tab-2b")
        await asyncio.sleep(0.01)
        self.assertEqual(len(wm._pending_interactions), 1)
        self.assertEqual(wm.get_chat_participants("chat-r"), [{"id": "u1", "name": "Alice"}])
        pres_after_unsub = [e for e in _drain(q1) if e["type"] == "echo_chat_presence"]
        self.assertTrue(any(e["participants"] == [{"id": "u1", "name": "Alice"}] for e in pres_after_unsub))

        iid = next(iter(wm._pending_interactions.keys()))
        await wm.handle_rpc("u2", {"action": "interaction_response", "interaction_id": iid, "result": "done"})
        await asyncio.wait_for(pending_task, timeout=1.0)

    async def test_chat_typing_sync_and_async_notifier(self) -> None:
        wm = ewm.EchoWindowManager()
        q_a = wm.subscribe("u1", "tab-a")
        q_b = wm.subscribe("u1", "tab-b")
        calls: list[tuple[str, str, bool]] = []

        wm.set_typing_notifier(lambda cid, uid, t: calls.append((cid, uid, t)))
        res1 = await wm.handle_rpc(
            "u1",
            {"action": "chat_typing", "chat_id": "chat-t", "client_id": "tab-a", "typing": True, "user_name": "Alice"},
        )
        self.assertEqual(res1, {"status": "ok", "chat_id": "chat-t", "typing": True})
        self.assertEqual(calls, [("chat-t", "u1", True)])
        self.assertEqual(_drain(q_a), [])
        self.assertEqual(_drain(q_b)[0]["typing"], True)

        async def _async_notify(cid: str, uid: str, t: bool) -> None:
            calls.append((f"async:{cid}", uid, t))

        wm.set_typing_notifier(_async_notify)
        res2 = await wm.handle_rpc(
            "u1",
            {"action": "chat_typing", "chat_id": "chat-t", "client_id": "tab-a", "typing": False},
        )
        self.assertEqual(res2["typing"], False)
        self.assertEqual(calls[-1], ("async:chat-t", "u1", False))
        self.assertEqual(_drain(q_b)[0]["typing"], False)

    async def test_chat_read_persists_last_read_at_and_emits_list_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "webui.db")
            with mock.patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": db_path}, clear=False):
                echo_host_store.ensure_webui_db_schema(db_path)
                echo_host_store.HostUsers._insert_new_user_sync("u1", "Alice", "alice@echo.local")
                echo_host_store.HostChats._insert_new_chat_sync("chat-read-1", "u1", {"chat": {"title": "Read test"}})

                wm = ewm.EchoWindowManager()
                q1 = wm.subscribe("u1", "tab-1")
                q2 = wm.subscribe("u2", "tab-2")

                async def _folder_counts(uid: str) -> dict[str, int]:
                    return {"folder-1": 3} if uid == "u1" else {}

                wm.set_folder_unread_provider(_folder_counts)
                res = await wm.handle_rpc(
                    "u1",
                    {"action": "chat_read", "chat_id": "chat-read-1", "last_read_at": 1700001234},
                )
                self.assertEqual(res["status"], "ok")
                self.assertTrue(res["updated"])
                self.assertEqual(res["last_read_at"], 1700001234)
                self.assertEqual(res["folder_unread_counts"], {"folder-1": 3})

                stored = echo_host_store.HostChats._get_chat_by_id_sync("chat-read-1")
                self.assertIsNotNone(stored)
                self.assertEqual(getattr(stored, "last_read_at", None), 1700001234)

                evs = _drain(q1)
                self.assertEqual(len(evs), 1)
                self.assertEqual(evs[0]["type"], "echo_turn_meta")
                self.assertEqual(evs[0]["sub_type"], "list")
                self.assertEqual(evs[0]["data"]["folder_unread_counts"], {"folder-1": 3})
                self.assertEqual(_drain(q2), [])


class TestV7WmQueueEvictionAndTemporaryChats(unittest.IsolatedAsyncioTestCase):
    """Couverture éviction FIFO sélective (maxsize=256) et isolation chats temporaires."""

    async def test_queue_eviction_preserves_control_frames_over_text_deltas(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "tab-1")
        protected_count = 100
        delta_count = ewm.ECHO_WM_CLIENT_QUEUE_MAXSIZE - protected_count

        for i in range(protected_count):
            kind = ("echo_turn_meta", "echo_interaction_request", "echo_chat_active")[i % 3]
            q.put_nowait({"type": kind, "marker": f"ctrl-{i}"})
        for i in range(delta_count):
            q.put_nowait({"type": "echo_turn_delta", "delta_kind": "text", "done": False, "content": f"d-{i}"})
        self.assertTrue(q.full())

        # Ajouter 5 trames de contrôle : doit évincer les 5 plus anciens deltas texte (d-0..d-4)
        for i in range(5):
            delivered = await wm.send_to_client("u1", "tab-1", {"type": "echo_turn_meta", "marker": f"new-ctrl-{i}"})
            self.assertEqual(delivered, 1)

        items = _drain(q)
        self.assertEqual(len(items), ewm.ECHO_WM_CLIENT_QUEUE_MAXSIZE)
        markers = [e["marker"] for e in items if "marker" in e]
        self.assertEqual(len(markers), protected_count + 5)
        self.assertIn("ctrl-0", markers)
        self.assertIn("new-ctrl-4", markers)
        delta_contents = [e["content"] for e in items if e.get("type") == "echo_turn_delta"]
        self.assertNotIn("d-0", delta_contents)
        self.assertNotIn("d-4", delta_contents)
        self.assertIn("d-5", delta_contents)

    async def test_queue_full_with_protected_frames_drops_incoming_text_delta(self) -> None:
        wm = ewm.EchoWindowManager()
        q = wm.subscribe("u1", "tab-1")
        for i in range(ewm.ECHO_WM_CLIENT_QUEUE_MAXSIZE):
            q.put_nowait({"type": "echo_chat_active", "marker": f"p-{i}", "active": True})
        self.assertTrue(q.full())

        delivered = await wm.emit_turn_delta("u1", "chat-1", "m-1", delta_kind="text", content="drop-me")
        self.assertEqual(delivered, 0)
        items = _drain(q)
        self.assertEqual(len(items), ewm.ECHO_WM_CLIENT_QUEUE_MAXSIZE)
        self.assertEqual(items[0]["marker"], "p-0")
        self.assertTrue(all(e["type"] == "echo_chat_active" for e in items))

    async def test_temporary_chat_lifecycle_ttl_and_strict_tab_isolation(self) -> None:
        wm = ewm.EchoWindowManager()
        q_a = wm.subscribe("u1", "tab-a")
        q_b = wm.subscribe("u1", "tab-b")

        rec = wm.register_temporary_chat("u1", "tab-a", data={"draft": True}, ttl_sec=10)
        temp_id = rec["chat_id"]
        self.assertTrue(temp_id.startswith("temporary:tab-a:"))
        self.assertIsNotNone(wm.get_temporary_chat(temp_id, user_id="u1", client_id="tab-a"))
        self.assertIsNone(wm.get_temporary_chat(temp_id, user_id="u1", client_id="tab-b"))
        self.assertIsNone(wm.get_temporary_chat(temp_id, user_id="u2", client_id="tab-a"))

        # Isolation stricte de emit_turn_delta et broadcast_to_chat
        await wm.emit_turn_delta("u1", temp_id, "m-1", delta_kind="text", content="secret")
        await wm.broadcast_to_chat("u1", temp_id, {"type": "echo_chat_active", "chat_id": temp_id, "active": True})
        self.assertEqual(len(_drain(q_a)), 2)
        self.assertEqual(_drain(q_b), [])

        # Rejet chat_join depuis un autre onglet
        denied = await wm.handle_rpc("u1", {"action": "chat_join", "chat_id": temp_id, "client_id": "tab-b"})
        self.assertEqual(denied["status"], "forbidden")

        # Expiration TTL via horloge réelle et échéance reculée
        wm._temporary_chats[temp_id]["expires_at_mono"] = time.monotonic() - 1.0
        self.assertIsNone(wm.get_temporary_chat(temp_id, user_id="u1", client_id="tab-a"))

        # Vérification explicite de _prune_expired_temporary_chats avec now_mono
        rec_prune = wm.register_temporary_chat("u1", "tab-a", data={"draft": False}, ttl_sec=10)
        prune_id = rec_prune["chat_id"]
        self.assertEqual(wm._prune_expired_temporary_chats(now_mono=rec_prune["expires_at_mono"] + 1.0), 1)
        self.assertIsNone(wm.get_temporary_chat(prune_id, user_id="u1", client_id="tab-a"))

        # Local chat enregistré puis supprimé
        local_rec = wm.register_temporary_chat("u1", "tab-a", chat_id="local:xyz", ttl_sec=60)
        self.assertEqual(local_rec["chat_id"], "local:xyz")
        await wm.broadcast_to_chat("u1", "local:xyz", {"type": "echo_toast", "content": "private"})
        self.assertEqual(len(_drain(q_a)), 1)
        self.assertEqual(_drain(q_b), [])
        self.assertTrue(wm.delete_temporary_chat("local:xyz"))
        self.assertFalse(wm.delete_temporary_chat("local:xyz"))


class TestV7WmHostStoreCompatibilityAndV6Regression(unittest.IsolatedAsyncioTestCase):
    """Compatibilité host store sans sqlite3 et non-régression V6."""

    async def test_email_and_chat_owner_resolution_via_patched_owui_db_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "webui.db")
            env_patch = {k: v for k, v in os.environ.items() if k != "ECHO_WEBUI_DB_PATH"}
            try:
                with mock.patch.dict(os.environ, env_patch, clear=True), mock.patch.object(ewm, "_OWUI_DB_PATH", db_path):
                    ewm._EMAIL_TO_UID_CACHE.clear()
                    echo_host_store.ensure_webui_db_schema(db_path)
                    echo_host_store.HostUsers._insert_new_user_sync("uid-alice", "Alice", "alice@domain.test")
                    echo_host_store.HostChats._insert_new_chat_sync("chat-owner-1", "uid-alice", {"chat": {"title": "Own"}})

                    self.assertEqual(ewm._resolve_user_id_by_email("ALICE@domain.test"), "uid-alice")
                    self.assertEqual(ewm._find_existing_chat_owner("chat-owner-1"), "uid-alice")
            finally:
                ewm._EMAIL_TO_UID_CACHE.clear()

    async def test_hmac_tickets_and_v6_handle_rpc_compat(self) -> None:
        wm = ewm.EchoWindowManager()
        ticket = wm.issue_app_capability_ticket("u1", "chat-1", "run-1", window_id="win-1")
        claims = wm.verify_app_capability_ticket(ticket)
        self.assertIsNotNone(claims)
        assert claims is not None
        self.assertEqual(claims["run_id"], "run-1")
        self.assertEqual(claims["window_id"], "win-1")

        wm.revoke_app_run_tickets("run-1")
        self.assertIsNone(wm.verify_app_capability_ticket(ticket))

        res_new = await wm.handle_rpc("u1", {"action": "get_active_model", "chat_id": "_new"})
        self.assertEqual(res_new, {"status": "ok", "chat_id": "_new", "model_key": None})
        res_local = await wm.handle_rpc("u1", {"action": "get_active_model", "chat_id": "local:abc"})
        self.assertEqual(res_local, {"status": "ok", "chat_id": "local:abc", "model_key": None})
        res_ignored = await wm.handle_rpc("u1", {"action": "rpc_result", "chat_id": "chat-1"})
        self.assertEqual(res_ignored, {"status": "ignored"})


class TestV7WmStaticGuards(unittest.TestCase):
    """Gardes AST strictes (zéro imports interdits, constantes top-level) et FIFO anti-fragile."""

    def test_wm_ast_zero_forbidden_imports_and_constants_present(self) -> None:
        src = WM_PATH.read_text(encoding="utf-8")
        self.assertIn(SPDX_MARKER, src)
        tree = ast.parse(src, filename=str(WM_PATH))

        forbidden_found: list[str] = []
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
                if fn_name in ("__import__", "import_module") and node.args:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        mod = first.value
                        if any(mod == p or mod.startswith(f"{p}.") for p in FORBIDDEN_V7_IMPORT_PREFIXES):
                            forbidden_found.append(f"{fn_name}({mod})")
        self.assertEqual(forbidden_found, [], f"Imports interdits détectés: {forbidden_found}")

        top_level_names: set[str] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        top_level_names.add(target.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                top_level_names.add(stmt.target.id)

        missing = [name for name in EXPECTED_MODULE_CONSTANTS if name not in top_level_names]
        self.assertEqual(missing, [], f"Constantes manquantes en tree.body: {missing}")

    def test_fifo_headers_and_spdx_antifragile(self) -> None:
        for path in (WM_PATH, TEST_PATH, AUDIT_PATH):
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
