# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires et d'intégration Lot 1 (B2) : ECHO Remote Desktop Backend."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
LIBS_DIR = REPO_ROOT / "14-owui-libs"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_constants  # noqa: E402
import echo_core  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_desktop_hub  # noqa: E402
import echo_paths  # noqa: E402
import echo_state_manager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from _test_stubs import load_chat_views_module as _shared_load_chat_views_module, load_module_with_stubs as _load_module_with_stubs  # noqa: E402


def _load_chat_views_module():
    return _shared_load_chat_views_module("echo_test_desktop_chat_views")


def _load_desktop_router_module():
    """Charge echo/routers/desktop.py avec stubs légers pour auth et runtime."""
    mod_name = "echo_test_desktop_router"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_default", role="user")

    async def _default_ws_auth(_websocket):
        return (types.SimpleNamespace(id="u_default", role="user"), "cid_default")

    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")

    http_utils_stub = types.ModuleType("echo_server.echo.http_utils")
    http_utils_stub.get_echo_verified_user = _default_user
    http_utils_stub.authenticate_echo_websocket = _default_ws_auth

    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    return _load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "desktop.py",
        {
            "open_webui": owui_pkg,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.http_utils": http_utils_stub,
            "echo_server.echo.runtime": runtime_stub,
        },
    )


class _FakeWebSocket:
    """WebSocket asynchrone minimal pour tester EchoDesktopHub sans serveur HTTP."""

    def __init__(self) -> None:
        self.sent_texts: list[str] = []
        self.sent_bytes: list[bytes] = []
        self.closed_calls: list[tuple[int, str]] = []

    async def send_text(self, data: str) -> None:
        self.sent_texts.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_calls.append((code, reason))

    def json_messages(self) -> list[dict]:
        return [json.loads(raw) for raw in self.sent_texts]


class TestDesktopIdentitySchema(unittest.TestCase):
    """Test 1 — Schéma identity.db : création neuve et migration idempotente v3 -> desktop_devices."""

    def test_fresh_creation_and_v3_idempotent_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            fresh_db = os.path.join(tmp_dir, "fresh", "identity.db")
            res_new = echo_db_schema.ensure_db(fresh_db, echo_db_schema.DB_KIND_IDENTITY)
            self.assertEqual(res_new["status"], "created")

            with contextlib.closing(sqlite3.connect(fresh_db)) as conn:
                ver = conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(ver, echo_db_schema.ECHO_DB_SCHEMA_VERSION)
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                self.assertIn("desktop_devices", tables)
                indexes = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
                }
                self.assertIn("idx_desktop_devices_user", indexes)
                self.assertIn("idx_desktop_devices_revoked", indexes)

            # Base v3 préexistante créée sans la table desktop_devices
            legacy_db = os.path.join(tmp_dir, "legacy", "identity.db")
            os.makedirs(os.path.dirname(legacy_db), exist_ok=True)
            with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
                for tbl_name, spec in echo_db_schema.IDENTITY_TABLES.items():
                    if tbl_name == "desktop_devices":
                        continue
                    conn.execute(spec.create_sql())
                    for idx_sql in spec.index_sql():
                        conn.execute(idx_sql)
                conn.execute(
                    "INSERT INTO user_model_bindings (role_key, engine_id, tech_model_id, options_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("CHAT_ENGINE", "gemini-codeassist", "", "{}", 12345),
                )
                conn.execute("PRAGMA user_version = 3")
                conn.commit()

                before_tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                self.assertNotIn("desktop_devices", before_tables)

            res_mig = echo_db_schema.ensure_db(legacy_db, echo_db_schema.DB_KIND_IDENTITY)
            self.assertEqual(res_mig["status"], "migrated")

            with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
                ver_after = conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(ver_after, echo_db_schema.ECHO_DB_SCHEMA_VERSION)
                after_tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                self.assertIn("desktop_devices", after_tables)
                indexes_after = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
                }
                self.assertIn("idx_desktop_devices_user", indexes_after)
                self.assertIn("idx_desktop_devices_revoked", indexes_after)
                preserved = conn.execute(
                    "SELECT engine_id FROM user_model_bindings WHERE role_key = 'CHAT_ENGINE'"
                ).fetchone()
                self.assertEqual(preserved, ("gemini-codeassist",))

            # Vérification d'idempotence au second passage
            res_second = echo_db_schema.ensure_db(legacy_db, echo_db_schema.DB_KIND_IDENTITY)
            self.assertEqual(res_second["status"], "up_to_date")


class TestDesktopCryptoLifecycle(unittest.TestCase):
    """Test 2 — Cycle cryptographique EchoStateManager (pairing, échange, TTL, vérification, révocation)."""

    def setUp(self) -> None:
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()

    def tearDown(self) -> None:
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()

    def test_pairing_exchange_verify_revoke_and_no_hash_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            with (
                mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
            ):
                sm = echo_state_manager.EchoStateManager(user_id="user_crypto_1", chat_id=None)

                # 1. Création d'un code d'appairage
                pairing = sm.create_desktop_device_pairing("Workstation Win11")
                device_id = pairing["device_id"]
                pairing_code = pairing["pairing_code"]
                self.assertTrue(device_id.startswith("desk_"))
                self.assertTrue(pairing_code.startswith("ecp_v1."))
                self.assertEqual(pairing["default_mode"], "local_only")

                # 2. Premier échange valide
                exchanged = sm.exchange_desktop_pairing_code(pairing_code, os_info="Windows 11 Pro")
                self.assertIsNotNone(exchanged)
                assert exchanged is not None
                token = exchanged["token"]
                self.assertTrue(token.startswith("ecd_v1."))
                self.assertEqual(exchanged["device_id"], device_id)

                # 3. Réutilisation du même code rejetée (usage unique)
                replay = sm.exchange_desktop_pairing_code(pairing_code, os_info="Windows 11 Pro")
                self.assertIsNone(replay)

                # 4. Code expiré rejeté (ttl_sec=-1)
                expired_pairing = sm.create_desktop_device_pairing("Expired Box", ttl_sec=-1)
                self.assertIsNone(
                    sm.exchange_desktop_pairing_code(expired_pairing["pairing_code"], os_info="Win11")
                )

                # 5. Vérification du token persistant
                verified = sm.verify_desktop_device_token(token)
                self.assertIsNotNone(verified)
                assert verified is not None
                self.assertEqual(verified["device_id"], device_id)
                self.assertTrue(verified["paired"])
                self.assertNotIn("token_hash", verified)
                self.assertNotIn("pairing_code_hash", verified)

                # 6. Aucun hash exposé dans list_desktop_devices / get_desktop_device
                listed = sm.list_desktop_devices()
                self.assertGreaterEqual(len(listed), 1)
                for item in listed:
                    self.assertNotIn("token_hash", item)
                    self.assertNotIn("pairing_code_hash", item)

                fetched = sm.get_desktop_device(device_id)
                self.assertIsNotNone(fetched)
                assert fetched is not None
                self.assertEqual(fetched["os_info"], "Windows 11 Pro")
                self.assertNotIn("token_hash", fetched)
                self.assertNotIn("pairing_code_hash", fetched)

                # 7. Révocation invalide immédiatement le token
                self.assertTrue(sm.revoke_desktop_device(device_id))
                self.assertIsNone(sm.verify_desktop_device_token(token))
                revoked_view = sm.get_desktop_device(device_id)
                self.assertIsNotNone(revoked_view)
                assert revoked_view is not None
                self.assertGreater(revoked_view["revoked_at"], 0)
                self.assertNotIn("token_hash", revoked_view)
                self.assertNotIn("pairing_code_hash", revoked_view)

    def test_token_idle_expiration_and_repair_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            with (
                mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
            ):
                sm = echo_state_manager.EchoStateManager(user_id="user_crypto_idle", chat_id=None)

                # 1. Création et échange d'un appareil -> jeton valide et non expiré
                pairing = sm.create_desktop_device_pairing("Idle Test Box")
                device_id = pairing["device_id"]
                exchanged = sm.exchange_desktop_pairing_code(pairing["pairing_code"], os_info="Windows 11")
                self.assertIsNotNone(exchanged)
                assert exchanged is not None
                token = exchanged["token"]

                verified = sm.verify_desktop_device_token(token)
                self.assertIsNotNone(verified)
                assert verified is not None
                self.assertIs(verified["token_expired"], False)

                # 2. Vieillissement artificiel de last_seen_at au-delà de DESKTOP_TOKEN_IDLE_TTL_SEC
                stale_ts = int(time.time()) - (echo_constants.DESKTOP_TOKEN_IDLE_TTL_SEC + 3600)
                db_path = echo_paths.get_echo_identity_db_path("user_crypto_idle")
                with contextlib.closing(sqlite3.connect(db_path)) as conn:
                    conn.execute(
                        "UPDATE desktop_devices SET last_seen_at = ? WHERE device_id = ?",
                        (stale_ts, device_id),
                    )
                    conn.commit()

                # 3. Vérification du rejet par inactivité et maintien si idle_ttl_sec=0
                self.assertIsNone(sm.verify_desktop_device_token(token))
                stale_view = sm.get_desktop_device(device_id)
                self.assertIsNotNone(stale_view)
                assert stale_view is not None
                self.assertIs(stale_view["token_expired"], True)

                unbounded = sm.verify_desktop_device_token(token, idle_ttl_sec=0)
                self.assertIsNotNone(unbounded)

                # 4. Ré-appairage + échange restaure un jeton actif non expiré
                re_pairing = sm.create_desktop_device_pairing("Idle Test Box", device_id=device_id)
                re_exchanged = sm.exchange_desktop_pairing_code(re_pairing["pairing_code"], os_info="Windows 11")
                self.assertIsNotNone(re_exchanged)
                assert re_exchanged is not None
                new_token = re_exchanged["token"]

                re_verified = sm.verify_desktop_device_token(new_token)
                self.assertIsNotNone(re_verified)
                assert re_verified is not None
                self.assertIs(re_verified["token_expired"], False)

    def test_legacy_mode_migration_and_normalize_desktop_mode(self) -> None:
        self.assertEqual(echo_constants.normalize_desktop_mode("private"), "local_only")
        self.assertEqual(echo_constants.normalize_desktop_mode("observe"), "agent_view")
        self.assertEqual(echo_constants.normalize_desktop_mode("control"), "agent_control")
        self.assertEqual(echo_constants.normalize_desktop_mode("USER_VIEW"), "user_view")
        self.assertEqual(echo_constants.normalize_desktop_mode("user_control"), "user_control")
        self.assertEqual(echo_constants.normalize_desktop_mode("invalid_mode"), "local_only")
        self.assertEqual(echo_constants.normalize_desktop_mode(None), "local_only")

        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            os.makedirs(users_root, exist_ok=True)
            with (
                mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
            ):
                sm = echo_state_manager.EchoStateManager(user_id="user_mig_mode", chat_id=None)
                p1 = sm.create_desktop_device_pairing("Box Legacy Private")
                ex1 = sm.exchange_desktop_pairing_code(p1["pairing_code"], os_info="Win11")
                assert ex1 is not None
                dev1 = ex1["device_id"]

                db_path = echo_paths.get_echo_identity_db_path("user_mig_mode")
                with contextlib.closing(sqlite3.connect(db_path)) as conn:
                    conn.execute(
                        "UPDATE desktop_devices SET default_mode = 'private' WHERE device_id = ?",
                        (dev1,),
                    )
                    conn.commit()

                fetched = sm.get_desktop_device(dev1)
                assert fetched is not None
                self.assertEqual(fetched["default_mode"], "local_only")

                with contextlib.closing(sqlite3.connect(db_path)) as conn:
                    conn.execute(
                        "UPDATE desktop_devices SET default_mode = 'observe' WHERE device_id = ?",
                        (dev1,),
                    )
                    conn.commit()
                self.assertEqual(sm.list_desktop_devices()[0]["default_mode"], "agent_view")
                verified = sm.verify_desktop_device_token(ex1["token"])
                assert verified is not None
                self.assertEqual(verified["default_mode"], "agent_view")

                with contextlib.closing(sqlite3.connect(db_path)) as conn:
                    conn.execute(
                        "UPDATE desktop_devices SET default_mode = 'control' WHERE device_id = ?",
                        (dev1,),
                    )
                    conn.commit()
                re_p = sm.create_desktop_device_pairing("Box Legacy Private", device_id=dev1)
                self.assertEqual(re_p["default_mode"], "agent_control")
                ex2 = sm.exchange_desktop_pairing_code(re_p["pairing_code"])
                assert ex2 is not None
                self.assertEqual(ex2["default_mode"], "agent_control")


class TestEchoDesktopHubWSS(unittest.IsolatedAsyncioTestCase):
    """Tests 3 & 4 — Hub WSS EchoDesktopHub (multiplexage, 5 modes, canal binaire 0x03, RPC)."""

    async def test_hub_multiplexing_subscribers_ui_input_and_kill_switch(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        agent_ws = _FakeWebSocket()
        v1_ws = _FakeWebSocket()
        v2_ws = _FakeWebSocket()
        a1_ws = _FakeWebSocket()
        a2_ws = _FakeWebSocket()

        session = await hub.register_agent(
            user_id="u_hub",
            device_id="desk_hub1",
            name="PC Salon",
            os_info="Windows 11",
            ws=agent_ws,
            monitors=[{"id": 1, "primary": True}],
            encoders=["h264"],
        )
        # register_agent force mode="local_only"
        self.assertEqual(session.mode, "local_only")
        self.assertEqual(session.monitor_id, 1)

        # En local_only : subscribe_video / subscribe_audio refusés (423 desktop_local_only)
        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_v:
            await hub.subscribe_video("u_hub", "desk_hub1", "v1", v1_ws)
        self.assertEqual(ctx_v.exception.status_code, 423)
        self.assertEqual(ctx_v.exception.error_code, "desktop_local_only")

        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_a:
            await hub.subscribe_audio("u_hub", "desk_hub1", "a1", a1_ws)
        self.assertEqual(ctx_a.exception.status_code, 423)
        self.assertEqual(ctx_a.exception.error_code, "desktop_local_only")

        # En local_only : forward_ui_input (même frameAck) refusé et trames 0x01/0x02 ignorées
        self.assertFalse(await hub.forward_ui_input("u_hub", "desk_hub1", {"type": "frameAck"}))
        await hub.handle_agent_binary(session, b"\x01DROPPED_IN_LOCAL")

        # Passage en user_view -> abonnements autorisés, frameAck autorisé, HID bloqué
        await hub.set_mode("u_hub", "desk_hub1", "user_view")
        await hub.subscribe_video("u_hub", "desk_hub1", "v1", v1_ws)
        await hub.subscribe_video("u_hub", "desk_hub1", "v2", v2_ws)
        await hub.subscribe_audio("u_hub", "desk_hub1", "a1", a1_ws)
        await hub.subscribe_audio("u_hub", "desk_hub1", "a2", a2_ws)

        # Démultiplexage binaire 0x01 (vidéo) et 0x02 (audio) avec retrait du 1er octet
        await hub.handle_agent_binary(session, b"\x01H264_NAL_PACKET")
        await hub.handle_agent_binary(session, b"\x02OPUS_WEBM_CHUNK")

        self.assertEqual(v1_ws.sent_bytes, [b"H264_NAL_PACKET"])
        self.assertEqual(v2_ws.sent_bytes, [b"H264_NAL_PACKET"])
        self.assertEqual(a1_ws.sent_bytes, [b"OPUS_WEBM_CHUNK"])
        self.assertEqual(a2_ws.sent_bytes, [b"OPUS_WEBM_CHUNK"])

        self.assertTrue(await hub.forward_ui_input("u_hub", "desk_hub1", {"type": "frameAck"}))
        self.assertFalse(
            await hub.forward_ui_input("u_hub", "desk_hub1", {"type": "mouse", "x": 10, "y": 20})
        )
        for non_ctrl_mode in ("agent_view", "agent_control"):
            await hub.set_mode("u_hub", "desk_hub1", non_ctrl_mode)
            self.assertFalse(
                await hub.forward_ui_input("u_hub", "desk_hub1", {"type": "key", "key": "a"})
            )
            self.assertTrue(
                await hub.forward_ui_input("u_hub", "desk_hub1", {"type": "frameAck"})
            )

        # En user_control : HID autorisé
        await hub.set_mode("u_hub", "desk_hub1", "user_control")
        self.assertTrue(
            await hub.forward_ui_input("u_hub", "desk_hub1", {"type": "mouse", "x": 10, "y": 20})
        )

        # Passage en local_only ferme les abonnés (code 4023) et purge pending_clip_buffers
        session.pending_clip_buffers["dummy_req"] = {
            "buf": bytearray(b"abc"),
            "next_seq": 1,
            "overflow": False,
            "seq_error": False,
        }
        await hub.set_mode("u_hub", "desk_hub1", "local_only")
        self.assertEqual(session.video_subscribers, {})
        self.assertEqual(session.audio_subscribers, {})
        self.assertFalse(session.audio_active)
        self.assertEqual(session.pending_clip_buffers, {})
        self.assertEqual(v1_ws.closed_calls, [(4023, "desktop_local_only")])
        self.assertEqual(a1_ws.closed_calls, [(4023, "desktop_local_only")])

        # Désabonnements classiques en user_view
        await hub.set_mode("u_hub", "desk_hub1", "user_view")
        v3_ws = _FakeWebSocket()
        v4_ws = _FakeWebSocket()
        await hub.subscribe_video("u_hub", "desk_hub1", "v3", v3_ws)
        await hub.subscribe_video("u_hub", "desk_hub1", "v4", v4_ws)
        await hub.unsubscribe_video("u_hub", "desk_hub1", "v3")
        self.assertEqual(len(session.video_subscribers), 1)
        await hub.unsubscribe_video("u_hub", "desk_hub1", "v4")
        self.assertEqual(agent_ws.json_messages()[-1]["type"], "stream_stop")

        # Kill-switch agent via state_sync (legacy "private" -> "local_only")
        await hub.set_mode("u_hub", "desk_hub1", "agent_control")
        self.assertEqual(session.mode, "agent_control")
        sync_live = await hub.handle_agent_message(
            session,
            {"type": "state_sync", "mode": "private"},
        )
        self.assertIsNotNone(sync_live)
        assert sync_live is not None
        self.assertEqual(session.mode, "local_only")
        self.assertEqual(sync_live["mode"], "local_only")

    async def test_rpc_five_mode_matrix_and_clamping(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        recorded_rpcs: list[dict] = []

        class _AutoReplyingAgentWS(_FakeWebSocket):
            async def send_text(self, data: str) -> None:
                await super().send_text(data)
                msg = json.loads(data)
                if msg.get("type") == "rpc_req":
                    recorded_rpcs.append(msg)
                    asyncio.get_running_loop().call_soon(
                        lambda m=msg: asyncio.create_task(
                            hub.handle_agent_message(
                                session,
                                {
                                    "type": "rpc_res",
                                    "req_id": m["req_id"],
                                    "ok": True,
                                    "action": m["action"],
                                    "params": m["params"],
                                },
                            )
                        )
                    )

        agent_ws = _AutoReplyingAgentWS()
        session = await hub.register_agent(
            user_id="u_rpc",
            device_id="desk_rpc1",
            name="PC RPC",
            os_info="Windows 11",
            ws=agent_ws,
        )

        # 1. Mode local_only : tout RPC (observe ou mutating) lève 423 desktop_local_only
        for action in ("screenshot", "observe_clip", "click"):
            with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx:
                await hub.send_rpc("u_rpc", "desk_rpc1", action, {})
            self.assertEqual(ctx.exception.status_code, 423)
            self.assertEqual(ctx.exception.error_code, "desktop_local_only")

        # 2. Mode user_view : tout RPC IA refusé avec desktop_user_view
        await hub.set_mode("u_rpc", "desk_rpc1", "user_view")
        for action in ("screenshot", "observe_clip", "click"):
            with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_uv:
                await hub.send_rpc("u_rpc", "desk_rpc1", action, {})
            self.assertEqual(ctx_uv.exception.status_code, 423)
            self.assertEqual(ctx_uv.exception.error_code, "desktop_user_view")

        # 3. Mode agent_view : observation autorisée + clamp fps/duration, click refusé
        await hub.set_mode("u_rpc", "desk_rpc1", "agent_view")
        res_shot = await hub.send_rpc("u_rpc", "desk_rpc1", "screenshot", {"quality": 80})
        self.assertTrue(res_shot["ok"])
        self.assertEqual(res_shot["action"], "screenshot")

        # capture_audio supprimé -> ValueError
        with self.assertRaises(ValueError):
            await hub.send_rpc("u_rpc", "desk_rpc1", "capture_audio", {"duration_sec": 5})

        res_clip = await hub.send_rpc(
            "u_rpc",
            "desk_rpc1",
            "observe_clip",
            {"duration_sec": 999, "fps": 1.234},
        )
        self.assertTrue(res_clip["ok"])
        self.assertEqual(res_clip["params"]["duration_sec"], 120.0)
        self.assertEqual(res_clip["params"]["fps"], 1.23)

        res_clip_min = await hub.send_rpc(
            "u_rpc",
            "desk_rpc1",
            "observe_clip",
            {"duration_sec": 0.1, "fps": 0.001},
        )
        self.assertEqual(res_clip_min["params"]["duration_sec"], 0.5)
        self.assertEqual(res_clip_min["params"]["fps"], 0.01)

        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_obs:
            await hub.send_rpc("u_rpc", "desk_rpc1", "click", {"x": 10, "y": 20})
        self.assertEqual(ctx_obs.exception.status_code, 423)
        self.assertEqual(ctx_obs.exception.error_code, "desktop_observe_only")

        # 4. Mode user_control : observation autorisée, click refusé
        await hub.set_mode("u_rpc", "desk_rpc1", "user_control")
        res_shot_uc = await hub.send_rpc("u_rpc", "desk_rpc1", "screenshot", {})
        self.assertTrue(res_shot_uc["ok"])
        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_uc:
            await hub.send_rpc("u_rpc", "desk_rpc1", "click", {"x": 10, "y": 20})
        self.assertEqual(ctx_uc.exception.error_code, "desktop_observe_only")

        # 5. Mode agent_control : click autorisé + clamp tail_wait_sec & timeout dynamique
        await hub.set_mode("u_rpc", "desk_rpc1", "agent_control")
        res_click = await hub.send_rpc("u_rpc", "desk_rpc1", "click", {"x": 120, "y": 240})
        self.assertTrue(res_click["ok"])
        self.assertEqual(res_click["action"], "click")
        self.assertEqual(res_click["params"], {"x": 120, "y": 240})

        with mock.patch.object(asyncio, "wait_for", wraps=asyncio.wait_for) as spy_wait:
            res_stop = await hub.send_rpc(
                "u_rpc",
                "desk_rpc1",
                "record_stop",
                {"tail_wait_sec": 60.0, "fps": 60.0},
                timeout_sec=10.0,
            )
        self.assertTrue(res_stop["ok"])
        self.assertEqual(res_stop["params"]["tail_wait_sec"], 60.0)
        self.assertEqual(res_stop["params"]["fps"], 24.0)
        self.assertGreaterEqual(spy_wait.call_args.kwargs["timeout"], 85.0)

    async def test_clip_channel_0x03_chunking_errors_and_timeout_cleanup(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()

        def _make_clip_frame(req_id: str, seq: int, chunk: bytes) -> bytes:
            return (
                bytes([echo_constants.DESKTOP_WS_CHAN_CLIP])
                + req_id.encode("ascii")
                + int(seq).to_bytes(4, "big")
                + chunk
            )

        # 1. Assemblage multi-chunks exact -> video_bytes et nettoyage buffer
        class _ChunkedAgentWS(_FakeWebSocket):
            def __init__(self, mode_case: str) -> None:
                super().__init__()
                self.mode_case = mode_case

            async def send_text(self, data: str) -> None:
                await super().send_text(data)
                msg = json.loads(data)
                if msg.get("type") != "rpc_req":
                    return
                req_id = msg["req_id"]

                async def _deliver() -> None:
                    if self.mode_case == "ok":
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 0, b"FTYP_"))
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 1, b"MOOV_MDAT"))
                    elif self.mode_case == "seq_err":
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 0, b"A"))
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 2, b"B"))
                    elif self.mode_case == "overflow":
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 0, b"X" * 40))
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 1, b"Y" * 40))
                    elif self.mode_case == "timeout":
                        await hub.handle_agent_binary(session, _make_clip_frame(req_id, 0, b"PARTIAL"))
                        return
                    await hub.handle_agent_message(
                        session,
                        {"type": "rpc_res", "req_id": req_id, "ok": True, "duration_sec": 2.0},
                    )

                asyncio.get_running_loop().create_task(_deliver())

        ws_ok = _ChunkedAgentWS("ok")
        session = await hub.register_agent("u_c3", "desk_c3", "PC C3", "Win11", ws_ok)
        await hub.set_mode("u_c3", "desk_c3", "agent_view")

        res_ok = await hub.send_rpc("u_c3", "desk_c3", "observe_clip", {"duration_sec": 2.0})
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["video_bytes"], b"FTYP_MOOV_MDAT")
        self.assertEqual(session.pending_clip_buffers, {})

        # 2. Erreur de séquence -> clip_sequence_error + nettoyage
        ws_seq = _ChunkedAgentWS("seq_err")
        session = await hub.register_agent("u_c3", "desk_c3", "PC C3", "Win11", ws_seq)
        await hub.set_mode("u_c3", "desk_c3", "agent_view")
        res_seq = await hub.send_rpc("u_c3", "desk_c3", "observe_clip", {"duration_sec": 2.0})
        self.assertFalse(res_seq["ok"])
        self.assertEqual(res_seq["error_code"], "clip_sequence_error")
        self.assertEqual(session.pending_clip_buffers, {})

        # 3. Overflow > DESKTOP_CLIP_MAX_BYTES -> clip_too_large + nettoyage
        ws_ov = _ChunkedAgentWS("overflow")
        session = await hub.register_agent("u_c3", "desk_c3", "PC C3", "Win11", ws_ov)
        await hub.set_mode("u_c3", "desk_c3", "agent_view")
        with mock.patch.object(echo_desktop_hub, "DESKTOP_CLIP_MAX_BYTES", 64):
            res_ov = await hub.send_rpc("u_c3", "desk_c3", "observe_clip", {"duration_sec": 2.0})
        self.assertFalse(res_ov["ok"])
        self.assertEqual(res_ov["error_code"], "clip_too_large")
        self.assertEqual(session.pending_clip_buffers, {})

        # 4. Timeout RPC -> libération garantie de pending_clip_buffers
        ws_to = _ChunkedAgentWS("timeout")
        session = await hub.register_agent("u_c3", "desk_c3", "PC C3", "Win11", ws_to)
        await hub.set_mode("u_c3", "desk_c3", "agent_view")
        with self.assertRaises(asyncio.TimeoutError):
            await hub.send_rpc(
                "u_c3",
                "desk_c3",
                "observe_clip",
                {"duration_sec": 1.0},
                timeout_sec=0.05,
            )
        # Sur wait_for timeout direct sans dur_for_timeout (patch wait_for ou direct),
        # vérifions aussi avec timeout court forcé sur asyncio.wait_for :
        self.assertEqual(session.pending_clip_buffers, {})

    async def test_clip_timeout_cleans_buffer_fast(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        ws = _FakeWebSocket()
        session = await hub.register_agent("u_to", "desk_to", "PC TO", "Win11", ws)
        await hub.set_mode("u_to", "desk_to", "agent_view")

        orig_wait_for = asyncio.wait_for

        async def _fast_wait_for(aw, timeout=None):
            return await orig_wait_for(aw, timeout=0.02)

        with mock.patch.object(asyncio, "wait_for", side_effect=_fast_wait_for):
            with self.assertRaises(asyncio.TimeoutError):
                await hub.send_rpc("u_to", "desk_to", "observe_clip", {"duration_sec": 2.0})
        self.assertEqual(session.pending_clip_buffers, {})
        self.assertEqual(session.pending_rpcs, {})

    async def test_exclusive_bound_chat_id_lifecycle(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()

        class _OkAgentWS(_FakeWebSocket):
            async def send_text(self, data: str) -> None:
                await super().send_text(data)
                msg = json.loads(data)
                if msg.get("type") == "rpc_req":
                    asyncio.get_running_loop().call_soon(
                        lambda m=msg: asyncio.create_task(
                            hub.handle_agent_message(
                                session,
                                {
                                    "type": "rpc_res",
                                    "req_id": m["req_id"],
                                    "ok": True,
                                    "action": m["action"],
                                },
                            )
                        )
                    )

        agent_ws = _OkAgentWS()
        session = await hub.register_agent("u_bind", "desk_bind", "PC Bind", "Win11", agent_ws)
        self.assertIsNone(session.bound_chat_id)

        # 1. set_mode(..., chat_id="chat_A") sur agent_control / agent_view lie bound_chat_id == "chat_A"
        live_ctrl = await hub.set_mode("u_bind", "desk_bind", "agent_control", chat_id="chat_A")
        self.assertEqual(session.bound_chat_id, "chat_A")
        self.assertEqual(live_ctrl["bound_chat_id"], "chat_A")

        # 2. send_rpc avec chat_B échoue avec desktop_bound_to_other_chat (423)
        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_b:
            await hub.send_rpc("u_bind", "desk_bind", "screenshot", {}, chat_id="chat_B")
        self.assertEqual(ctx_b.exception.status_code, 423)
        self.assertEqual(ctx_b.exception.error_code, "desktop_bound_to_other_chat")

        # 3. send_rpc avec chat_A réussit
        res_a = await hub.send_rpc("u_bind", "desk_bind", "screenshot", {}, chat_id="chat_A")
        self.assertTrue(res_a["ok"])

        # 4. Passage en local_only libère bound_chat_id
        live_local = await hub.set_mode("u_bind", "desk_bind", "local_only")
        self.assertIsNone(session.bound_chat_id)
        self.assertIsNone(live_local["bound_chat_id"])

        # 5. Transfert vers chat_A via agent_view puis libération via user_view et state_sync
        await hub.set_mode("u_bind", "desk_bind", "agent_view", chat_id="chat_A")
        self.assertEqual(session.bound_chat_id, "chat_A")
        await hub.set_mode("u_bind", "desk_bind", "user_view")
        self.assertIsNone(session.bound_chat_id)

        # 6. Appareil en agent_view sans bail acquiert le bail au premier send_rpc
        await hub.set_mode("u_bind", "desk_bind", "agent_view")
        self.assertIsNone(session.bound_chat_id)
        await hub.send_rpc("u_bind", "desk_bind", "screenshot", {}, chat_id="chat_A")
        self.assertEqual(session.bound_chat_id, "chat_A")

        # 7. state_sync en local_only ou user_view libère bound_chat_id
        sync_uv = await hub.handle_agent_message(session, {"type": "state_sync", "mode": "user_view"})
        assert sync_uv is not None
        self.assertIsNone(session.bound_chat_id)
        self.assertIsNone(sync_uv["bound_chat_id"])

        await hub.set_mode("u_bind", "desk_bind", "agent_view", chat_id="chat_A")
        sync_lo = await hub.handle_agent_message(session, {"type": "state_sync", "mode": "local_only"})
        assert sync_lo is not None
        self.assertIsNone(session.bound_chat_id)
        self.assertIsNone(sync_lo["bound_chat_id"])

        # 8. Transfert explicite via set_mode(..., chat_id="chat_B") donne le bail à chat_B
        await hub.set_mode("u_bind", "desk_bind", "agent_view", chat_id="chat_A")
        live_b = await hub.set_mode("u_bind", "desk_bind", "agent_control", chat_id="chat_B")
        self.assertEqual(session.bound_chat_id, "chat_B")
        self.assertEqual(live_b["bound_chat_id"], "chat_B")
        with self.assertRaises(echo_desktop_hub.DesktopAccessDeniedError) as ctx_a2:
            await hub.send_rpc("u_bind", "desk_bind", "screenshot", {}, chat_id="chat_A")
        self.assertEqual(ctx_a2.exception.error_code, "desktop_bound_to_other_chat")

    async def test_handle_agent_binary_slow_subscriber_timeout_non_blocking(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        agent_ws = _FakeWebSocket()

        class _DelayedWebSocket(_FakeWebSocket):
            def __init__(self, delay_sec: float) -> None:
                super().__init__()
                self._delay_sec = delay_sec

            async def send_bytes(self, data: bytes) -> None:
                await asyncio.sleep(self._delay_sec)
                await super().send_bytes(data)

        slow_ok_ws = _DelayedWebSocket(0.3)
        fast_ws = _FakeWebSocket()

        session = await hub.register_agent("u_lag", "desk_lag", "PC Lag", "Win11", agent_ws)
        await hub.set_mode("u_lag", "desk_lag", "user_view")
        await hub.subscribe_video("u_lag", "desk_lag", "sub_slow_ok", slow_ok_ws)
        await hub.subscribe_video("u_lag", "desk_lag", "sub_fast", fast_ws)

        await hub.handle_agent_binary(session, b"\x01VIDEO_FRAME_1")

        self.assertEqual(slow_ok_ws.sent_bytes, [b"VIDEO_FRAME_1"])
        self.assertEqual(fast_ws.sent_bytes, [b"VIDEO_FRAME_1"])
        self.assertIn("sub_slow_ok", session.video_subscribers)
        self.assertIn("sub_fast", session.video_subscribers)

        blocked_ws = _DelayedWebSocket(0.5)
        await hub.subscribe_video("u_lag", "desk_lag", "sub_blocked", blocked_ws)

        with mock.patch.object(echo_desktop_hub, "DESKTOP_VIDEO_SEND_TIMEOUT_SEC", 0.15):
            t0 = time.monotonic()
            await hub.handle_agent_binary(session, b"\x01VIDEO_FRAME_2")
            elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 0.4)
        self.assertEqual(blocked_ws.sent_bytes, [])
        self.assertNotIn("sub_blocked", session.video_subscribers)
        self.assertIn((1011, "slow_viewer"), blocked_ws.closed_calls)
        self.assertIn(b"VIDEO_FRAME_2", fast_ws.sent_bytes)
        self.assertIn("sub_fast", session.video_subscribers)


class TestDesktopFastAPIRouter(unittest.TestCase):
    """Test 5 — Routeur FastAPI /echo/v1/desktop (REST, ZIP bundle, WSS relay, isolation A/B, révocation)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.router_mod = _load_desktop_router_module()

    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self.router_mod._CLIENT_INFO_CACHE = None

        self.user_a = types.SimpleNamespace(id="user_a", role="user")
        self.user_b = types.SimpleNamespace(id="user_b", role="user")
        self.current_user = self.user_a
        self.current_ws_user = self.user_a

        self.wm_mock = mock.MagicMock()
        self.wm_mock.broadcast_desktop_state = mock.AsyncMock()

        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/echo/v1/desktop")
        self.app.dependency_overrides[self.router_mod.get_echo_verified_user] = lambda: self.current_user

    def tearDown(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self.router_mod._CLIENT_INFO_CACHE = None

    def test_full_router_bundle_ws_relay_isolation_and_revocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            releases_dir = os.path.join(tmp_dir, "releases")
            fallback_dir = os.path.join(tmp_dir, "fallback")
            os.makedirs(users_root, exist_ok=True)
            os.makedirs(releases_dir, exist_ok=True)
            os.makedirs(fallback_dir, exist_ok=True)

            fake_exe_bytes = b"MZ\x90\x00ECHO_FAKE_SETUP_BINARY_" + (b"\xAB\xCD\xEF\x01" * 128)
            exe_path = os.path.join(releases_dir, echo_constants.DESKTOP_INSTALLER_FILENAME)
            with open(exe_path, "wb") as fh:
                fh.write(fake_exe_bytes)

            async def _fake_ws_auth(ws):
                await ws.accept()
                return (self.current_ws_user, "ui_conn_1")

            with (
                mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_constants, "DESKTOP_RELEASES_DIR", releases_dir),
                mock.patch.object(echo_constants, "DESKTOP_RELEASES_FALLBACK_DIR", fallback_dir),
                mock.patch.object(self.router_mod, "DESKTOP_RELEASES_DIR", releases_dir),
                mock.patch.object(self.router_mod, "DESKTOP_RELEASES_FALLBACK_DIR", fallback_dir),
                mock.patch.object(self.router_mod, "authenticate_echo_websocket", side_effect=_fake_ws_auth),
                mock.patch.object(self.router_mod, "get_window_manager", return_value=self.wm_mock),
            ):
                with TestClient(self.app) as client:
                    # 1. POST /devices -> pairing_code + ws_url + pair_uri
                    resp_dev = client.post("/echo/v1/desktop/devices", json={"name": "PC Bureau"})
                    self.assertEqual(resp_dev.status_code, 200)
                    dev_payload = resp_dev.json()
                    self.assertTrue(dev_payload["pairing_code"].startswith("ecp_v1."))
                    self.assertTrue(dev_payload["ws_url"].endswith("/echo/v1/desktop/agent/connect"))
                    self.assertTrue(dev_payload["pair_uri"].startswith("echo-desktop://pair?"))

                    # 2. POST /client/bundle -> ZIP avec .exe bit-pour-bit + echo-pairing.json
                    resp_bundle = client.post(
                        "/echo/v1/desktop/client/bundle",
                        json={"name": "PC Bundle"},
                    )
                    self.assertEqual(resp_bundle.status_code, 200)
                    self.assertEqual(resp_bundle.headers.get("content-type"), "application/zip")

                    with zipfile.ZipFile(io.BytesIO(resp_bundle.content), "r") as zf:
                        names = set(zf.namelist())
                        self.assertIn(echo_constants.DESKTOP_INSTALLER_FILENAME, names)
                        self.assertIn("echo-pairing.json", names)
                        extracted_exe = zf.read(echo_constants.DESKTOP_INSTALLER_FILENAME)
                        self.assertEqual(extracted_exe, fake_exe_bytes)
                        pairing_json = json.loads(zf.read("echo-pairing.json").decode("utf-8"))

                    bundle_device_id = pairing_json["device_id"]
                    bundle_code = pairing_json["pairing_code"]
                    self.assertTrue(bundle_device_id.startswith("desk_"))
                    self.assertTrue(bundle_code.startswith("ecp_v1."))

                    # 3. POST /agent/exchange -> token ecd_v1
                    resp_ex = client.post(
                        "/echo/v1/desktop/agent/exchange",
                        json={"pairing_code": bundle_code, "os_info": "Windows 11 24H2"},
                    )
                    self.assertEqual(resp_ex.status_code, 200)
                    ex_data = resp_ex.json()
                    token = ex_data["token"]
                    self.assertTrue(token.startswith("ecd_v1."))
                    self.assertEqual(ex_data["device_id"], bundle_device_id)

                    # 4. Relais WS /agent/connect <-> WS /{device_id}/stream
                    with client.websocket_connect("/echo/v1/desktop/agent/connect") as agent_ws:
                        agent_ws.send_text(
                            json.dumps(
                                {
                                    "type": "hello",
                                    "token": token,
                                    "os": "Windows 11 24H2",
                                    "agent_version": "6.42.2.1",
                                    "monitors": [{"id": 0, "primary": True}],
                                    "encoders": ["h264"],
                                }
                            )
                        )
                        ready_msg = json.loads(agent_ws.receive_text())
                        self.assertEqual(ready_msg["type"], "ready")
                        self.assertEqual(ready_msg["mode"], "local_only")

                        # En mode local_only : /stream WS refusé (4023 desktop_local_only)
                        with self.assertRaises(WebSocketDisconnect) as local_ws_err:
                            with client.websocket_connect(
                                f"/echo/v1/desktop/{bundle_device_id}/stream"
                            ) as denied_ws:
                                denied_ws.receive_text()
                        self.assertEqual(local_ws_err.exception.code, 4023)

                        # Bascule vers user_view -> /stream WS autorisé
                        resp_uv = client.patch(
                            f"/echo/v1/desktop/devices/{bundle_device_id}/mode",
                            json={"mode": "user_view"},
                        )
                        self.assertEqual(resp_uv.status_code, 200)
                        self.assertEqual(resp_uv.json()["device"]["mode"], "user_view")
                        self.assertEqual(resp_uv.json()["device"]["agent_version"], "6.42.2.1")
                        set_mode_msg = json.loads(agent_ws.receive_text())
                        self.assertEqual(set_mode_msg["type"], "set_mode")
                        self.assertEqual(set_mode_msg["mode"], "user_view")

                        with client.websocket_connect(
                            f"/echo/v1/desktop/{bundle_device_id}/stream"
                        ) as ui_ws:
                            start_msg = json.loads(agent_ws.receive_text())
                            self.assertEqual(start_msg["type"], "stream_start")

                            raw_frame = b"FAKE_H264_IDR_FRAME_PAYLOAD"
                            agent_ws.send_bytes(b"\x01" + raw_frame)
                            received_ui = ui_ws.receive_bytes()
                            self.assertEqual(received_ui, raw_frame)

                            ack_payload = {"type": "frameAck", "window": 3, "keyframe": False}
                            ui_ws.send_text(json.dumps(ack_payload))
                            received_agent = json.loads(agent_ws.receive_text())
                            self.assertEqual(received_agent, ack_payload)

                        # Déconnexion UI -> stream_stop envoyé à l'agent
                        stop_msg = json.loads(agent_ws.receive_text())
                        self.assertEqual(stop_msg["type"], "stream_stop")

                        # Rejet Pydantic des anciens modes sur PATCH /mode
                        resp_legacy = client.patch(
                            f"/echo/v1/desktop/devices/{bundle_device_id}/mode",
                            json={"mode": "observe"},
                        )
                        self.assertEqual(resp_legacy.status_code, 422)

                        # 5. Isolation stricte User A vs User B (REST 404 + WS 4004)
                        self.current_user = self.user_b
                        self.current_ws_user = self.user_b

                        resp_list_b = client.get("/echo/v1/desktop/devices")
                        self.assertEqual(resp_list_b.status_code, 200)
                        self.assertEqual(resp_list_b.json()["devices"], [])

                        resp_mode_b = client.patch(
                            f"/echo/v1/desktop/devices/{bundle_device_id}/mode",
                            json={"mode": "agent_view"},
                        )
                        self.assertEqual(resp_mode_b.status_code, 404)

                        resp_del_b = client.delete(f"/echo/v1/desktop/devices/{bundle_device_id}")
                        self.assertEqual(resp_del_b.status_code, 404)

                        with self.assertRaises(WebSocketDisconnect) as ws_err:
                            with client.websocket_connect(
                                f"/echo/v1/desktop/{bundle_device_id}/stream"
                            ) as forbidden_ws:
                                forbidden_ws.receive_text()
                        self.assertEqual(ws_err.exception.code, 4004)

                        # 6. DELETE /devices/{device_id} par User A révoque et ferme immédiatement l'agent WS
                        self.current_user = self.user_a
                        self.current_ws_user = self.user_a
                        resp_del_a = client.delete(f"/echo/v1/desktop/devices/{bundle_device_id}")
                        self.assertEqual(resp_del_a.status_code, 200)
                        self.assertEqual(resp_del_a.json()["status"], "ok")

                        with self.assertRaises(WebSocketDisconnect) as agent_close_err:
                            agent_ws.receive_text()
                        self.assertEqual(agent_close_err.exception.code, 4003)


class TestPanelTabDesktopValidation(unittest.TestCase):
    """Test 6 — Validation Pydantic PanelTab (echo-desktop + desktopDeviceId + extra='forbid')."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.chat_views = _load_chat_views_module()

    def test_panel_tab_accepts_echo_desktop_and_forbids_unknown_field(self) -> None:
        tab = self.chat_views.PanelTab(
            id="tab-desk-1",
            kind="echo-desktop",
            label="Bureau Windows",
            desktopDeviceId="desk_123",
        )
        self.assertEqual(tab.kind, "echo-desktop")
        self.assertEqual(tab.desktopDeviceId, "desk_123")

        with self.assertRaises(ValidationError):
            self.chat_views.PanelTab(
                id="tab-desk-2",
                kind="echo-desktop",
                label="Invalide",
                desktopDeviceId="desk_123",
                unexpectedExtra="forbid_me",
            )


class TestEchoCoreGeminiPartsVideoMetadata(unittest.TestCase):
    """Test 7 — Préservation de videoMetadata et mediaResolution dans echo_core.ensure_gemini_parts."""

    def test_ensure_gemini_parts_preserves_video_metadata_and_media_resolution(self) -> None:
        raw_parts = [
            {
                "inlineData": {"mimeType": "video/mp4", "data": "QUJD"},
                "videoMetadata": {"fps": 0.05},
                "mediaResolution": {"level": "MEDIA_RESOLUTION_MEDIUM"},
                "thoughtSignature": "sig_1",
            },
            {
                "inline_data": {"mime_type": "video/mp4", "data": "REVF"},
                "videoMetadata": {"fps": 2.0},
                "mediaResolution": {"level": "MEDIA_RESOLUTION_HIGH"},
            },
            {
                "text": "Analyse",
                "videoMetadata": {"fps": 1.0},
            },
        ]
        normalized = echo_core.ensure_gemini_parts(raw_parts)
        self.assertEqual(len(normalized), 3)
        self.assertEqual(normalized[0]["inlineData"], {"mimeType": "video/mp4", "data": "QUJD"})
        self.assertEqual(normalized[0]["videoMetadata"], {"fps": 0.05})
        self.assertEqual(normalized[0]["mediaResolution"], {"level": "MEDIA_RESOLUTION_MEDIUM"})
        self.assertEqual(normalized[0]["thoughtSignature"], "sig_1")

        self.assertEqual(normalized[1]["inlineData"], {"mimeType": "video/mp4", "data": "REVF"})
        self.assertEqual(normalized[1]["videoMetadata"], {"fps": 2.0})
        self.assertEqual(normalized[1]["mediaResolution"], {"level": "MEDIA_RESOLUTION_HIGH"})

        self.assertEqual(normalized[2], {"text": "Analyse"})


if __name__ == "__main__":
    unittest.main()
