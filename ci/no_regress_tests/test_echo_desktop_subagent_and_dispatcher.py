# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires et E2E Lot 4 : Sous-agent Desktop, Dispatcher, Tool & Cognition."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_constants  # noqa: E402
import echo_db_schema  # noqa: E402
import echo_desktop_hub  # noqa: E402
import echo_desktop_lib  # noqa: E402
import echo_i18n  # noqa: E402
import echo_paths  # noqa: E402
import echo_prompts  # noqa: E402
import echo_state_manager  # noqa: E402
import echo_subagent_hub  # noqa: E402
from echo_tool_guides import EchoToolGuidesManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from _test_stubs import load_module_with_stubs as _shared_load_module_with_stubs  # noqa: E402


def _load_module_with_stubs(
    mod_name: str,
    file_path: Path,
    stubs: Dict[str, types.ModuleType],
):
    """Charge un module Python depuis file_path en restaurant sys.modules après chargement."""
    return _shared_load_module_with_stubs(
        mod_name, file_path, stubs, include_sqlalchemy_stubs=False
    )


def _load_desktop_engine_tool_module():
    """Charge 12-owui-tools/desktop_engine_tool.py de façon isolée."""
    mod_name = "echo_test_lot4_desktop_engine_tool"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(
        mod_name, str(TOOLS_DIR / "desktop_engine_tool.py")
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_cognition_router_module():
    """Charge echo/routers/cognition.py avec des stubs minimaux hors conteneur Docker."""
    mod_name = "echo_test_lot4_cognition_router"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_default", role="user")

    async def _default_ws_auth(_websocket):
        return (types.SimpleNamespace(id="u_default", role="user"), "cid_default")

    async def _default_chat_owner(*_args, **_kwargs):
        return "u_default"

    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    models_pkg = types.ModuleType("open_webui.models")
    chats_stub = types.ModuleType("open_webui.models.chats")
    chats_stub.Chats = object

    http_utils_stub = types.ModuleType("echo_server.echo.http_utils")
    http_utils_stub.get_echo_verified_user = _default_user
    http_utils_stub.authenticate_echo_websocket = _default_ws_auth
    http_utils_stub.resolve_api_lang = lambda *_a, **_kw: "fr"
    http_utils_stub.resolve_authorized_chat_owner = _default_chat_owner

    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    stubs: Dict[str, types.ModuleType] = {
        "open_webui": owui_pkg,
        "echo_server.echo": echo_pkg,
        "echo_server.echo.http_utils": http_utils_stub,
        "echo_server.echo.runtime": runtime_stub,
        "open_webui.models": models_pkg,
        "open_webui.models.chats": chats_stub,
    }
    if importlib.util.find_spec("aiohttp") is None:
        stubs["aiohttp"] = types.ModuleType("aiohttp")

    return _load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "cognition.py",
        stubs,
    )


def _load_desktop_router_module():
    """Charge echo/routers/desktop.py avec stubs légers pour auth et runtime."""
    mod_name = "echo_test_lot4_desktop_router"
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


class _PassiveFakeWebSocket:
    """WebSocket passif enregistrant les frames sans répondre."""

    def __init__(self) -> None:
        self.sent_texts: List[str] = []
        self.sent_bytes: List[bytes] = []
        self.closed_calls: List[tuple[int, str]] = []

    async def send_text(self, data: str) -> None:
        self.sent_texts.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_calls.append((code, reason))


class _AutoRpcWebSocket(_PassiveFakeWebSocket):
    """WebSocket simulé qui répond automatiquement aux rpc_req via EchoDesktopHub."""

    def __init__(
        self,
        hub: echo_desktop_hub.EchoDesktopHub,
        user_id: str,
        device_id: str,
        responder,
    ) -> None:
        super().__init__()
        self._hub = hub
        self._user_id = user_id
        self._device_id = device_id
        self._responder = responder
        self.rpc_requests: List[tuple[str, Dict[str, Any]]] = []

    async def send_text(self, data: str) -> None:
        await super().send_text(data)
        msg = json.loads(data)
        if msg.get("type") == "rpc_req":
            action = str(msg.get("action") or "")
            params = dict(msg.get("params") or {})
            self.rpc_requests.append((action, params))
            session = self._hub.get_session(self._user_id, self._device_id)
            if session is not None:
                res_payload = self._responder(action, params, session)
                res_msg = {"type": "rpc_res", "req_id": msg["req_id"], **res_payload}

                async def _send_reply() -> None:
                    clip_bytes = res_msg.pop("video_bytes", None)
                    if isinstance(clip_bytes, (bytes, bytearray)) and clip_bytes:
                        frame = (
                            bytes([echo_constants.DESKTOP_WS_CHAN_CLIP])
                            + str(msg["req_id"]).encode("ascii")[:32]
                            + (0).to_bytes(4, "big")
                            + bytes(clip_bytes)
                        )
                        await self._hub.handle_agent_binary(session, frame)
                    await self._hub.handle_agent_message(session, res_msg)

                asyncio.get_running_loop().create_task(_send_reply())


class _DesktopTestEnv:
    """Contexte temporaire isolé pour identity.db et EchoDesktopHub."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.users_root = os.path.join(self._tmp.name, "users")
        os.makedirs(self.users_root, exist_ok=True)
        self._patches = [
            mock.patch.object(echo_constants, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", self.users_root),
            mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", self.users_root),
        ]

    def __enter__(self) -> "_DesktopTestEnv":
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        echo_desktop_hub.reset_desktop_hub()
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        for p in reversed(self._patches):
            p.stop()
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self._tmp.cleanup()

    @staticmethod
    def pair_device(user_id: str, name: str, os_info: str = "Windows 11 Pro") -> str:
        sm = echo_state_manager.EchoStateManager(user_id=user_id, chat_id=None)
        pairing = sm.create_desktop_device_pairing(name)
        exchanged = sm.exchange_desktop_pairing_code(
            pairing["pairing_code"], os_info=os_info
        )
        assert exchanged is not None
        return str(exchanged["device_id"])


class TestDesktopLot4RegistryAndPrompts(unittest.TestCase):
    """Test 1 — Registres SSOT, blacklists, prompt SYS_DESKTOP_AGENT et guide remote_desktop."""

    def test_constants_and_prompts_registry(self) -> None:
        self.assertIn("desktop_agent", echo_constants.ECHO_SUBAGENT_ENGINES_REGISTRY)
        spec = echo_constants.ECHO_SUBAGENT_ENGINES_REGISTRY["desktop_agent"]
        self.assertEqual(spec["thread_type"], "desktop")
        self.assertEqual(spec["icon"], "🖥️")
        self.assertEqual(spec["color"], "cyan")
        self.assertTrue(spec["has_tool_loop"])
        self.assertTrue(spec["is_addressable"])
        self.assertEqual(spec["default_model"], "MODEL_APOLLO")
        self.assertEqual(spec["sid_prefix"], "thread_desktop")

        self.assertIn("open_desktop_ui", echo_constants.DELEGATE_AGENT_BLACKLIST)
        self.assertIn("delegate_desktop_agent", echo_constants.DELEGATE_AGENT_BLACKLIST)
        self.assertIn(
            "delegate_desktop_agent",
            echo_constants.DELEGATE_HIERARCHICAL_SPECIALIST_TOOLS,
        )
        self.assertIn(
            "delegate_desktop_agent",
            echo_constants.ECHO_COGNITIVE_DISTILLATION_TOOLS,
        )

        formatted = echo_prompts.SYS_DESKTOP_AGENT.format(
            task_objective="Vérifier l'état du tableau de bord.",
            device_name="Workstation-01",
            device_mode="agent_view",
            monitors_summary="#0 Primary (1920x1080) [principal] [actif]",
        )
        self.assertIn("Le Modèle", formatted)
        self.assertIn("Workstation-01", formatted)
        self.assertIn("agent_view", formatted)
        self.assertIn("Vérifier l'état du tableau de bord.", formatted)
        self.assertIn("0..1000", formatted)
        self.assertIn("local_only", formatted)
        self.assertIn("user_view", formatted)
        self.assertIn("user_control", formatted)
        self.assertIn("agent_control", formatted)
        self.assertIn("desktop_observe", formatted)
        # Conformité PAS : aucun pronom personnel direct ("Tu" / "Vous") dans le prompt formaté
        self.assertIsNone(
            re.search(r"\b(Tu|Vous)\b", formatted, re.I),
            "Pronom personnel Tu/Vous interdit détecté dans SYS_DESKTOP_AGENT",
        )

        guides = EchoToolGuidesManager.load_all_guides(force_reload=True)
        self.assertIn("remote_desktop", guides)
        self.assertEqual(
            guides["remote_desktop"]["tools"],
            ["list_desktop_devices", "open_desktop_ui", "observe_desktop", "delegate_desktop_agent"],
        )


class TestDesktopLot4LibAndDispatcher(unittest.IsolatedAsyncioTestCase):
    """Tests 2 à 6 — Résolution PC, garde-fous modes, contrat RPC/multimodal et élagage."""

    async def test_list_and_resolve_desktop_devices_no_secret_leak(self) -> None:
        uid = "u_lot4_resolve"
        with _DesktopTestEnv() as env:
            dev_alpha = env.pair_device(uid, "PC-Alpha")
            dev_beta = env.pair_device(uid, "PC-Beta")
            dev_revoked = env.pair_device(uid, "PC-Revoked")
            sm = echo_state_manager.EchoStateManager(user_id=uid, chat_id=None)
            self.assertTrue(sm.revoke_desktop_device(dev_revoked))

            hub = echo_desktop_hub.get_desktop_hub()
            ws_a = _PassiveFakeWebSocket()
            ws_b = _PassiveFakeWebSocket()
            await hub.register_agent(
                uid,
                dev_alpha,
                "PC-Alpha",
                "Win11",
                ws_a,
                monitors=[{"id": 0, "name": "Main", "width": 1920, "height": 1080, "primary": True}],
            )
            await hub.register_agent(
                uid,
                dev_beta,
                "PC-Beta",
                "Win11",
                ws_b,
                monitors=[{"id": 0, "name": "Main", "width": 1920, "height": 1080, "primary": True}],
            )
            await hub.set_mode(uid, dev_alpha, "agent_view")
            await hub.set_mode(uid, dev_beta, "agent_control")

            listed = echo_desktop_lib.list_user_desktops(uid)
            self.assertEqual(len(listed), 2)
            for item in listed:
                self.assertIn("ai_can_observe", item)
                self.assertIn("ai_can_control", item)
                for key in item.keys():
                    self.assertNotIn("hash", key.lower())
                    self.assertNotIn("secret", key.lower())
                self.assertNotIn("token", item)
                self.assertNotIn("pairing_code", item)

            # Introuvable
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id="desk_unknown"
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "device_not_found")

            # Révoqué (par ID et par nom)
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=dev_revoked
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "desktop_revoked")
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id="PC-Revoked"
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "desktop_revoked")

            # Ambigu (>= 2 PC observables IA en ligne sans device_id)
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=None, require_online=True, require_ai_observe=True
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "desktop_ambiguous")

            # Déconnexion PC-Beta -> test hors ligne ciblé
            await hub.unregister_agent(uid, dev_beta, ws=ws_b)
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=dev_beta, require_online=True
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "desktop_offline")

            # Mode local_only sur le seul PC restant en ligne
            await hub.set_mode(uid, dev_alpha, "local_only")
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=None, require_online=True, require_ai_observe=True
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "desktop_local_only")

            # Mode user_view sur le seul PC restant en ligne -> bloqué pour l'IA
            await hub.set_mode(uid, dev_alpha, "user_view")
            dev, code, _msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=None, require_online=True, require_ai_observe=True
            )
            self.assertIsNone(dev)
            self.assertEqual(code, "desktop_user_view")

            # Mode user_control -> observable par l'IA sans contrôle IA
            await hub.set_mode(uid, dev_alpha, "user_control")
            dev, code, msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=None, require_online=True, require_ai_observe=True
            )
            self.assertIsNone(code)
            self.assertIsNone(msg)
            assert dev is not None
            self.assertTrue(dev["ai_can_observe"])
            self.assertFalse(dev["ai_can_control"])

            # Mode agent_view sur le seul PC en ligne -> résolution nominale unique
            await hub.set_mode(uid, dev_alpha, "agent_view")
            dev, code, msg = echo_desktop_lib.resolve_target_desktop(
                uid, device_id=None, require_online=True, require_ai_observe=True
            )
            self.assertIsNone(code)
            self.assertIsNone(msg)
            assert dev is not None
            self.assertEqual(dev["device_id"], dev_alpha)

    async def test_dispatcher_refuses_local_only_and_user_view_before_llm(self) -> None:
        uid = "u_lot4_private"
        with _DesktopTestEnv() as env:
            dev_id = env.pair_device(uid, "PC-Private")
            hub = echo_desktop_hub.get_desktop_hub()
            ws = _PassiveFakeWebSocket()
            await hub.register_agent(uid, dev_id, "PC-Private", "Win11", ws)

            dispatcher = echo_desktop_lib.DesktopToolDispatcher(
                sid="thread_desktop_priv",
                device_id=dev_id,
                chat_id="chat_priv",
                user_id=uid,
            )
            ready = await dispatcher.ensure_engine_ready(open_tab=False)
            self.assertFalse(ready["ok"])
            self.assertEqual(ready["error_code"], "desktop_local_only")
            self.assertEqual(ws.sent_texts, [])

            await hub.set_mode(uid, dev_id, "user_view")
            ws.sent_texts.clear()
            ready_uv = await dispatcher.ensure_engine_ready(open_tab=False)
            self.assertFalse(ready_uv["ok"])
            self.assertEqual(ready_uv["error_code"], "desktop_user_view")
            self.assertEqual(ws.sent_texts, [])

    async def test_dispatcher_observe_mode_filters_tools_and_blocks_mutating(self) -> None:
        uid = "u_lot4_observe"
        with _DesktopTestEnv() as env:
            dev_id = env.pair_device(uid, "PC-Observe")
            hub = echo_desktop_hub.get_desktop_hub()
            ws = _PassiveFakeWebSocket()
            await hub.register_agent(uid, dev_id, "PC-Observe", "Win11", ws)
            await hub.set_mode(uid, dev_id, "agent_view")

            dispatcher = echo_desktop_lib.DesktopToolDispatcher(
                sid="thread_desktop_obs",
                device_id=dev_id,
                chat_id="chat_obs",
                user_id=uid,
            )
            decls = dispatcher.get_tool_declarations()
            self.assertEqual(
                [d["name"] for d in decls],
                [
                    "desktop_screenshot",
                    "desktop_list_monitors",
                    "desktop_select_monitor",
                    "desktop_observe",
                ],
            )
            self.assertNotIn("desktop_capture_audio", [d["name"] for d in decls])

            # En user_control : mêmes 4 outils d'observation uniquement
            await hub.set_mode(uid, dev_id, "user_control")
            self.assertEqual(
                [d["name"] for d in dispatcher.get_tool_declarations()],
                [
                    "desktop_screenshot",
                    "desktop_list_monitors",
                    "desktop_select_monitor",
                    "desktop_observe",
                ],
            )
            await hub.set_mode(uid, dev_id, "agent_view")

            ws.sent_texts.clear()
            parts, used_calls, err_streak, forced_next, last_fn = (
                await dispatcher.execute_tool_calls(
                    tool_calls=[
                        {"name": "desktop_click", "args": {"x": 120, "y": 340}, "id": "fc_1"}
                    ],
                    remaining_slice_calls=8,
                    current_model_key="MODEL_APOLLO",
                    history=[],
                )
            )
            self.assertEqual(used_calls, 1)
            self.assertEqual(err_streak, 1)
            self.assertIsNone(forced_next)
            self.assertEqual(last_fn, "desktop_click")
            self.assertEqual(len(parts), 1)
            fr = parts[0]["functionResponse"]
            self.assertEqual(fr["name"], "desktop_click")
            self.assertEqual(fr["response"]["status"], "error")
            self.assertEqual(fr["response"]["error_code"], "desktop_observe_only")
            # Aucun rpc_req ne doit avoir franchi EchoDesktopHub
            rpc_frames = [
                json.loads(raw)
                for raw in ws.sent_texts
                if json.loads(raw).get("type") == "rpc_req"
            ]
            self.assertEqual(rpc_frames, [])

    async def test_observe_desktop_clip_stateless_and_coupled_dispatcher(self) -> None:
        uid = "u_lot4_control"
        with _DesktopTestEnv() as env:
            dev_id = env.pair_device(uid, "PC-Control")
            hub = echo_desktop_hub.get_desktop_hub()

            def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
                if action == "screenshot":
                    return {
                        "ok": True,
                        "mime_type": "image/jpeg",
                        "image_base64": "SU1BR0VfQjY0",
                        "width": 1920,
                        "height": 1080,
                    }
                if action == "observe_clip":
                    return {
                        "ok": True,
                        "video_bytes": b"FMP4_STANDALONE_BYTES",
                        "duration_sec": 3.0,
                        "fps": 1.0,
                        "audio_included": True,
                        "size_bytes": 21,
                    }
                if action == "record_start":
                    return {"ok": True}
                if action == "record_stop":
                    return {
                        "ok": True,
                        "video_bytes": b"FMP4_COUPLED_BYTES",
                        "duration_sec": 2.5,
                        "fps": 2.0,
                        "audio_included": True,
                        "size_bytes": 19,
                    }
                return {"ok": True, "action": action}

            ws = _AutoRpcWebSocket(hub, uid, dev_id, _responder)
            await hub.register_agent(
                uid,
                dev_id,
                "PC-Control",
                "Win11",
                ws,
                monitors=[{"id": 0, "name": "Display1", "width": 1920, "height": 1080, "primary": True}],
            )
            await hub.set_mode(uid, dev_id, "agent_control")

            dispatcher = echo_desktop_lib.DesktopToolDispatcher(
                sid="thread_desktop_ctrl",
                device_id=dev_id,
                chat_id="chat_ctrl",
                user_id=uid,
            )
            self.assertEqual(len(dispatcher.get_tool_declarations()), 11)  # 4 observe + 7 control hors clipboard (clipboard_enabled=False par défaut)

            gemini_calls: List[dict] = []

            async def _fake_gemini_call(user_id_arg, target_model, payload, **kwargs):
                gemini_calls.append({"user_id": user_id_arg, "target_model": target_model, "payload": payload, **kwargs})
                return {
                    "candidates": [
                        {"content": {"parts": [{"text": "[00:01.0] Bouton cliqué et confirmation sonore entendue."}]}}
                    ]
                }

            from engines import EchoEngineRouter  # noqa: E402

            with mock.patch.object(EchoEngineRouter, "call", side_effect=_fake_gemini_call):
                # A. observe_desktop_clip stateless direct
                direct_obs = await echo_desktop_lib.observe_desktop_clip(
                    user_id=uid,
                    device_id=dev_id,
                    query="Que se passe-t-il ?",
                    duration_sec=3.0,
                    fps=1.5,
                    include_audio=True,
                )
                self.assertTrue(direct_obs["ok"])
                self.assertIn("[00:01.0]", direct_obs["analysis"])
                self.assertEqual(len(gemini_calls), 1)
                v_part = gemini_calls[0]["payload"]["contents"][0]["parts"][0]
                self.assertEqual(v_part["inlineData"]["mimeType"], "video/mp4")
                self.assertEqual(v_part["videoMetadata"], {"fps": 1.5})

                # B. desktop_observe seul dans execute_tool_calls -> observe_clip + zéro video/mp4 dans parts/history
                ws.rpc_requests.clear()
                gemini_calls.clear()
                history_solo: List[dict] = []
                parts_solo, used_solo, err_solo, _, last_solo = await dispatcher.execute_tool_calls(
                    tool_calls=[
                        {
                            "name": "desktop_observe",
                            "args": {"query": "Observer la lecture vidéo.", "duration_sec": 3.0},
                            "id": "obs_solo",
                        }
                    ],
                    remaining_slice_calls=8,
                    current_model_key="MODEL_APOLLO",
                    history=history_solo,
                )
                self.assertEqual(used_solo, 1)
                self.assertEqual(err_solo, 0)
                self.assertEqual(last_solo, "desktop_observe")
                self.assertEqual([act for act, _ in ws.rpc_requests], ["observe_clip"])
                self.assertEqual(len(parts_solo), 1)
                self.assertIn("functionResponse", parts_solo[0])
                self.assertEqual(parts_solo[0]["functionResponse"]["response"]["status"], "success")
                self.assertIn("[00:01.0]", parts_solo[0]["functionResponse"]["response"]["analysis"])
                self.assertFalse(any("inlineData" in p for p in parts_solo))

                # C. Couplage action mutante + desktop_observe :
                # C1. Sans return_screenshot=True -> record_start -> click -> record_stop (sans screenshot auto)
                ws.rpc_requests.clear()
                gemini_calls.clear()
                with mock.patch.object(hub, "set_mode", wraps=hub.set_mode) as spy_set_mode:
                    calls = [
                        {
                            "name": "desktop_click",
                            "args": {"x": 100, "y": 200},
                            "id": "c1",
                        },
                        {
                            "name": "desktop_observe",
                            "args": {
                                "query": "Vérifier l'ouverture de la boîte de dialogue.",
                                "duration_sec": 2.0,
                                "fps": 2.0,
                            },
                            "id": "c2",
                        },
                    ]
                    history: List[dict] = []
                    parts, used_calls, err_streak, _forced, last_fn = (
                        await dispatcher.execute_tool_calls(
                            tool_calls=calls,
                            remaining_slice_calls=8,
                            current_model_key="MODEL_APOLLO",
                            history=history,
                        )
                    )
                    self.assertEqual(used_calls, 2)
                    self.assertEqual(err_streak, 0)
                    self.assertEqual(last_fn, "desktop_observe")
                    self.assertIsNone(dispatcher.abort_reason)
                    self.assertEqual(
                        [act for act, _ in ws.rpc_requests],
                        ["record_start", "click", "record_stop"],
                    )
                    self.assertEqual(ws.rpc_requests[2][1]["tail_wait_sec"], 2.0)

                    fr_parts = [p["functionResponse"] for p in parts if "functionResponse" in p]
                    inline_parts = [p["inlineData"] for p in parts if "inlineData" in p]
                    self.assertEqual([fr["name"] for fr in fr_parts], ["desktop_click", "desktop_observe"])
                    self.assertEqual(fr_parts[1]["response"]["status"], "success")
                    self.assertIn("[00:01.0]", fr_parts[1]["response"]["analysis"])
                    self.assertEqual(inline_parts, [])

                    # C2. Avec return_screenshot=True -> record_start -> click -> record_stop -> screenshot
                    ws.rpc_requests.clear()
                    calls_opt_in = [
                        {
                            "name": "desktop_click",
                            "args": {"x": 100, "y": 200, "return_screenshot": True},
                            "id": "c1_shot",
                        },
                        {
                            "name": "desktop_observe",
                            "args": {
                                "query": "Vérifier l'ouverture de la boîte de dialogue.",
                                "duration_sec": 2.0,
                                "fps": 2.0,
                            },
                            "id": "c2_shot",
                        },
                    ]
                    parts_opt_in, used_opt_in, err_opt_in, _forced_opt_in, last_fn_opt_in = (
                        await dispatcher.execute_tool_calls(
                            tool_calls=calls_opt_in,
                            remaining_slice_calls=8,
                            current_model_key="MODEL_APOLLO",
                            history=history,
                        )
                    )
                    self.assertEqual(used_opt_in, 2)
                    self.assertEqual(err_opt_in, 0)
                    self.assertEqual(last_fn_opt_in, "desktop_observe")
                    self.assertIsNone(dispatcher.abort_reason)
                    self.assertEqual(
                        [act for act, _ in ws.rpc_requests],
                        ["record_start", "click", "record_stop", "screenshot"],
                    )
                    self.assertNotIn("return_screenshot", ws.rpc_requests[1][1])
                    inline_parts_opt_in = [
                        p["inlineData"] for p in parts_opt_in if "inlineData" in p
                    ]
                    self.assertEqual([ip["mimeType"] for ip in inline_parts_opt_in], ["image/jpeg"])

                    # Simulation d'un basculement soudain vers local_only en cours d'exécution
                    ws.rpc_requests.clear()

                    def _switch_to_local_only_responder(
                        action: str, _params: Dict[str, Any], session: Any
                    ) -> Dict[str, Any]:
                        session.mode = "local_only"
                        return {"ok": True, "action": action}

                    ws._responder = _switch_to_local_only_responder
                    parts_abort, used_abort, err_abort, _, _ = (
                        await dispatcher.execute_tool_calls(
                            tool_calls=[
                                {"name": "desktop_click", "args": {"x": 50, "y": 50}, "id": "a1"},
                                {"name": "desktop_type_text", "args": {"text": "abc"}, "id": "a2"},
                                {"name": "desktop_press_key", "args": {"combo": "enter"}, "id": "a3"},
                            ],
                            remaining_slice_calls=8,
                            current_model_key="MODEL_APOLLO",
                            history=history,
                        )
                    )
                    self.assertEqual(used_abort, 3)
                    self.assertEqual(err_abort, 1)
                    self.assertEqual(dispatcher.abort_reason, "desktop_local_only")
                    self.assertEqual(dispatcher.last_abort_reason, "desktop_local_only")
                    self.assertEqual([act for act, _ in ws.rpc_requests], ["click"])
                    fr_abort = [p["functionResponse"] for p in parts_abort if "functionResponse" in p]
                    self.assertEqual(fr_abort[0]["response"]["status"], "injected")
                    self.assertEqual(fr_abort[1]["response"]["error_code"], "desktop_local_only")
                    self.assertEqual(fr_abort[2]["response"]["status"], "aborted")
                    self.assertEqual(fr_abort[2]["response"]["error_code"], "desktop_local_only")
                    spy_set_mode.assert_not_called()

    async def test_prune_desktop_heavy_context(self) -> None:
        history: List[dict] = [
            {
                "role": "user",
                "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": "OLD0"}}],
            },
            {
                "role": "user",
                "parts": [
                    {"text": "Description conservée"},
                    {"inlineData": {"mimeType": "image/jpeg", "data": "OLD1"}},
                ],
            },
            {
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": "desktop_screenshot",
                            "response": {"status": "success"},
                        }
                    },
                    {"inlineData": {"mimeType": "audio/wav", "data": "OLD2"}},
                ],
            },
            {
                "role": "model",
                "parts": [
                    {"text": "Tail 3"},
                    {"inlineData": {"mimeType": "image/jpeg", "data": "KEEP3"}},
                ],
            },
            {
                "role": "user",
                "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": "KEEP4"}}],
            },
            {
                "role": "model",
                "parts": [{"text": "Tail 5"}],
            },
            {
                "role": "user",
                "parts": [
                    {"text": "Tail 6"},
                    {"inlineData": {"mimeType": "audio/wav", "data": "KEEP6"}},
                ],
            },
        ]

        echo_desktop_lib.prune_desktop_heavy_context(history)

        # Les 3 anciens messages (i < len - 4) n'ont plus d'inlineData ni de parts=[]
        for idx in (0, 1, 2):
            self.assertGreater(len(history[idx]["parts"]), 0)
            self.assertFalse(
                any("inlineData" in p for p in history[idx]["parts"]),
                f"inlineData résiduel à l'index {idx}",
            )
        self.assertEqual(
            history[0]["parts"], [{"text": "[Capture multimodale ancienne élaguée]"}]
        )
        self.assertEqual(history[1]["parts"], [{"text": "Description conservée"}])
        self.assertEqual(
            history[2]["parts"],
            [
                {
                    "functionResponse": {
                        "name": "desktop_screenshot",
                        "response": {"status": "success"},
                    }
                }
            ],
        )

        # Les 4 derniers messages conservent intacts leurs inlineData
        self.assertTrue(any("inlineData" in p for p in history[3]["parts"]))
        self.assertEqual(history[4]["parts"][0]["inlineData"]["data"], "KEEP4")
        self.assertEqual(history[6]["parts"][1]["inlineData"]["data"], "KEEP6")

    async def test_bound_chat_id_resolution_observe_and_dispatcher_abort(self) -> None:
        uid = "u_lot4_bound"
        with _DesktopTestEnv() as env:
            dev_id = env.pair_device(uid, "PC-Bound")
            hub = echo_desktop_hub.get_desktop_hub()

            def _responder(action: str, _params: Dict[str, Any], _session: Any) -> Dict[str, Any]:
                if action == "screenshot":
                    return {"ok": True, "mime_type": "image/jpeg", "image_base64": "QUJD"}
                return {"ok": True, "action": action}

            ws = _AutoRpcWebSocket(hub, uid, dev_id, _responder)
            await hub.register_agent(uid, dev_id, "PC-Bound", "Win11", ws)
            await hub.set_mode(uid, dev_id, "agent_control", chat_id="chat_A")

            # resolve_target_desktop échoue pour chat_B
            dev_b, code_b, _msg_b = echo_desktop_lib.resolve_target_desktop(
                uid,
                device_id=dev_id,
                require_online=True,
                require_ai_observe=True,
                chat_id="chat_B",
            )
            self.assertIsNone(dev_b)
            self.assertEqual(code_b, "desktop_bound_to_other_chat")

            # observe_desktop_clip échoue pour chat_B sans envoyer d'appel Gemini
            obs_b = await echo_desktop_lib.observe_desktop_clip(
                user_id=uid,
                device_id=dev_id,
                query="Vérifier l'écran",
                chat_id="chat_B",
                hub=hub,
            )
            self.assertFalse(obs_b["ok"])
            self.assertEqual(obs_b["error_code"], "desktop_bound_to_other_chat")

            # Dispatcher lié à chat_A transféré en cours d'exécution vers chat_B -> abort_reason = desktop_bound_to_other_chat
            dispatcher = echo_desktop_lib.DesktopToolDispatcher(
                sid="thread_desktop_bound",
                device_id=dev_id,
                chat_id="chat_A",
                user_id=uid,
            )
            ready = await dispatcher.ensure_engine_ready(open_tab=False)
            self.assertTrue(ready["ok"])

            await hub.set_mode(uid, dev_id, "agent_control", chat_id="chat_B")
            parts, used_calls, err_streak, _, _ = await dispatcher.execute_tool_calls(
                tool_calls=[{"name": "desktop_click", "args": {"x": 10, "y": 20}, "id": "fc_b"}],
                remaining_slice_calls=8,
                current_model_key="MODEL_APOLLO",
                history=[],
            )
            self.assertEqual(used_calls, 1)
            self.assertEqual(err_streak, 1)
            self.assertEqual(dispatcher.abort_reason, "desktop_bound_to_other_chat")
            self.assertEqual(
                parts[0]["functionResponse"]["response"]["error_code"],
                "desktop_bound_to_other_chat",
            )


class TestDesktopLot4ToolAndCognition(unittest.IsolatedAsyncioTestCase):
    """Tests 7 et 8 — Outil desktop_engine_tool et observabilité routers/cognition.py."""

    async def test_desktop_engine_tool_list_and_open_ui_isolation(self) -> None:
        tool_mod = _load_desktop_engine_tool_module()
        tools = tool_mod.Tools()
        uid = "u_lot4_tool"

        with _DesktopTestEnv() as env:
            dev_id = env.pair_device(uid, "Bureau-Principal")
            hub = echo_desktop_hub.get_desktop_hub()
            ws = _PassiveFakeWebSocket()
            await hub.register_agent(
                uid,
                dev_id,
                "Bureau-Principal",
                "Win11",
                ws,
                monitors=[{"id": 0, "name": "Dell", "width": 2560, "height": 1440, "primary": True}],
            )
            await hub.set_mode(uid, dev_id, "agent_view", chat_id="chat_ui_1")

            # 1. list_desktop_devices (nettoyé + projection bound_to_this_chat / bound_to_other_chat)
            list_res = await tools.list_desktop_devices(
                __user__={"id": uid},
                __metadata__={"chat_id": "chat_ui_1"},
            )
            self.assertEqual(list_res["status"]["status"], "success")
            self.assertEqual(list_res["status"]["count"], 1)
            dev_item = list_res["status"]["devices"][0]
            self.assertEqual(dev_item["device_id"], dev_id)
            self.assertTrue(dev_item["ai_can_observe"])
            self.assertFalse(dev_item["ai_can_control"])
            self.assertTrue(dev_item["bound_to_this_chat"])
            self.assertFalse(dev_item["bound_to_other_chat"])
            self.assertIn("Bureau-Principal", list_res["text"])
            self.assertIn("ai_can_observe", list_res["text"])
            self.assertNotIn("token_hash", json.dumps(list_res))

            # Vérification depuis une autre conversation chat_B : bound_to_other_chat=True et zéro fuite encodeur/audio/JPEG
            list_res_b = await tools.list_desktop_devices(
                __user__={"id": uid},
                __metadata__={"chat_id": "chat_B"},
            )
            dev_item_b = list_res_b["status"]["devices"][0]
            self.assertFalse(dev_item_b["bound_to_this_chat"])
            self.assertTrue(dev_item_b["bound_to_other_chat"])
            self.assertIn("Lié à une autre conversation", list_res_b["text"])
            for forbidden_tok in ("encodeur_ui", "active_encoder", "encoders", "audio_active", "JPEG"):
                self.assertNotIn(forbidden_tok, list_res_b["text"])
                self.assertNotIn(forbidden_tok, dev_item_b)

            # 1b. observe_desktop direct (refusé en local_only/user_view, OK en agent_view)
            await hub.set_mode(uid, dev_id, "user_view")
            obs_denied = await tools.observe_desktop(
                query="Lire l'écran",
                device_id=dev_id,
                __user__={"id": uid},
                __metadata__={"chat_id": "chat_ui_1"},
            )
            self.assertEqual(obs_denied["status"]["status"], "error")
            self.assertTrue(obs_denied["text"].startswith("❌"))

            await hub.set_mode(uid, dev_id, "agent_view")
            with mock.patch.object(
                tool_mod,
                "observe_desktop_clip",
                new=mock.AsyncMock(
                    return_value={
                        "ok": True,
                        "analysis": "[00:01] Terminal ouvert.",
                        "duration_sec": 5.0,
                        "fps": 1.0,
                        "audio_included": True,
                        "size_bytes": 123,
                        "truncated_by_size": False,
                    }
                ),
            ) as mock_obs_direct:
                obs_ok = await tools.observe_desktop(
                    query="Lire l'écran",
                    device_id=dev_id,
                    __user__={"id": uid},
                    __metadata__={"chat_id": "chat_ui_1"},
                )
            mock_obs_direct.assert_awaited_once()
            self.assertEqual(obs_ok["status"]["status"], "success")
            self.assertIn("[00:01] Terminal ouvert.", obs_ok["text"])

            # 2. open_desktop_ui -> send_to_user uniquement (JAMAIS broadcast_to_chat)
            fake_wm = mock.MagicMock()
            fake_wm.send_to_user = mock.AsyncMock(return_value=1)
            fake_wm.broadcast_to_chat = mock.AsyncMock(return_value=1)

            with mock.patch.object(
                echo_desktop_lib, "get_window_manager", return_value=fake_wm
            ):
                open_res = await tools.open_desktop_ui(
                    device_id=dev_id,
                    __user__={"id": uid},
                    __metadata__={"chat_id": "chat_ui_1"},
                )
            self.assertEqual(open_res["status"]["status"], "success")
            self.assertEqual(open_res["status"]["device_id"], dev_id)
            fake_wm.send_to_user.assert_awaited_once()
            sent_uid, sent_evt = fake_wm.send_to_user.await_args.args
            self.assertEqual(sent_uid, uid)
            self.assertEqual(sent_evt["type"], "echo_open_tab")
            self.assertEqual(sent_evt["kind"], "echo-desktop")
            self.assertEqual(sent_evt["payload"]["deviceId"], dev_id)
            fake_wm.broadcast_to_chat.assert_not_called()

            # 3. open_desktop_ui bloqué en contexte headless / subagent
            fake_wm.send_to_user.reset_mock()
            tok = echo_constants.ECHO_SUBAGENT_CONTEXT.set(
                {"is_subagent": True, "sub_sid": "dlg_headless"}
            )
            try:
                with mock.patch.object(
                    echo_desktop_lib, "get_window_manager", return_value=fake_wm
                ):
                    blocked_res = await tools.open_desktop_ui(
                        device_id=dev_id,
                        __user__={"id": uid},
                        __metadata__={"chat_id": "chat_ui_1"},
                    )
            finally:
                echo_constants.ECHO_SUBAGENT_CONTEXT.reset(tok)
            self.assertEqual(blocked_res["status"]["status"], "error")
            self.assertEqual(blocked_res["status"]["error_code"], "headless_blocked")
            fake_wm.send_to_user.assert_not_called()

            # 4. delegate_desktop_agent -> engine="desktop_agent", DesktopToolDispatcher, thread_desktop_
            mock_run = mock.AsyncMock(
                return_value={"text": "OK", "status": {"status": "success"}}
            )
            with mock.patch.object(
                tool_mod.EchoSubagentController, "run_or_resume", mock_run
            ):
                del_res = await tools.delegate_desktop_agent(
                    task_objective="Lire le titre de la fenêtre.",
                    device_id=dev_id,
                    __user__={"id": uid},
                    __metadata__={"chat_id": "chat_ui_1"},
                )
            self.assertEqual(del_res["status"]["status"], "success")
            mock_run.assert_awaited_once()
            call_kw = mock_run.await_args.kwargs
            # Validation stricte de la vraie signature de EchoSubagentController.run_or_resume (Fix Capture 2)
            bound = inspect.signature(
                echo_subagent_hub.EchoSubagentController.run_or_resume
            ).bind(**call_kw)
            self.assertEqual(bound.arguments["user_id"], uid)
            self.assertEqual(bound.arguments["chat_id"], "chat_ui_1")
            self.assertTrue(bool(bound.arguments.get("lang")))
            self.assertEqual(call_kw["engine"], "desktop_agent")
            self.assertTrue(str(call_kw["sub_sid"]).startswith("thread_desktop_"))
            self.assertEqual(call_kw["role_name"], "Bureau distant")
            self.assertIsInstance(
                call_kw["custom_dispatcher"], echo_desktop_lib.DesktopToolDispatcher
            )

        # 5. Garde AST : aucun appel ou référence à set_mode dans echo_desktop_lib.py ni desktop_engine_tool.py
        for target_path in (
            LIBS_DIR / "echo_desktop_lib.py",
            TOOLS_DIR / "desktop_engine_tool.py",
        ):
            tree = ast.parse(target_path.read_text(encoding="utf-8"))
            set_mode_nodes = [
                node
                for node in ast.walk(tree)
                if (isinstance(node, ast.Attribute) and node.attr == "set_mode")
                or (isinstance(node, ast.Name) and node.id == "set_mode")
            ]
            self.assertEqual(
                set_mode_nodes,
                [],
                f"Référence interdite à set_mode détectée dans {target_path.name}",
            )

    def test_cognition_router_classifies_desktop_agent(self) -> None:
        cognition = _load_cognition_router_module()

        self.assertEqual(
            cognition._infer_engine_key("thread_desktop_abc123", "desktop_agent", {}),
            "desktop_agent",
        )
        self.assertEqual(
            cognition._infer_engine_key("thread_desktop_abc123", "", {}),
            "desktop_agent",
        )

        classified = cognition._classify_thread(
            "thread_desktop_abc123",
            "desktop_agent",
            {"status": "running", "model_key": "MODEL_APOLLO"},
            lang="fr",
        )
        self.assertEqual(classified["engine"], "desktop_agent")
        self.assertEqual(classified["thread_type"], "desktop")
        self.assertEqual(classified["icon"], "🖥️")
        self.assertEqual(classified["color"], "cyan")
        self.assertTrue(classified["is_running"])

        raw_content = [
            {
                "text": (
                    "<contexte_poste>\n- Poste cible : PC-01\n</contexte_poste>\n"
                    "<objective>Inspecter les logs Windows</objective>\n"
                    "<rules>Règles internes</rules>"
                )
            }
        ]
        sanitized = cognition._sanitize_cognition_content(
            raw_content,
            role="user",
            role_id="desktop_agent",
            step_index=0,
            lang="fr",
        )
        expected_txt = echo_i18n.t(
            "echo.be.cognition.desktop_system_directive",
            "fr",
            objective="Inspecter les logs Windows",
        )
        self.assertEqual(len(sanitized), 1)
        self.assertEqual(sanitized[0]["text"], expected_txt)
        self.assertIn("Inspecter les logs Windows", sanitized[0]["text"])
        self.assertNotIn("<rules>", sanitized[0]["text"])


class TestDesktopLot4HubAndRouter(unittest.IsolatedAsyncioTestCase):
    """Tests Lot 4 Phase 1 : ordre set_mode local_only, GET /agent/download et ready/remote_sync WS."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.router_mod = _load_desktop_router_module()

    def setUp(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self.router_mod._CLIENT_INFO_CACHE = None

    def tearDown(self) -> None:
        echo_desktop_hub.reset_desktop_hub()
        echo_state_manager.EchoStateManager._VERIFIED_IDENTITY_DBS.clear()
        self.router_mod._CLIENT_INFO_CACHE = None

    async def test_set_mode_local_only_sends_set_mode_before_stream_and_audio_stop(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        agent_ws = _PassiveFakeWebSocket()
        video_ws = _PassiveFakeWebSocket()
        audio_ws = _PassiveFakeWebSocket()

        await hub.register_agent("u_ord", "desk_ord", "PC Ordre", "Win11", agent_ws)
        await hub.set_mode("u_ord", "desk_ord", "user_control", chat_id="chat_ord")
        await hub.subscribe_video("u_ord", "desk_ord", "sub_v1", video_ws)
        await hub.subscribe_audio("u_ord", "desk_ord", "sub_a1", audio_ws)
        agent_ws.sent_texts.clear()

        live = await hub.set_mode("u_ord", "desk_ord", "local_only")
        self.assertEqual(live["mode"], "local_only")
        self.assertEqual(video_ws.closed_calls, [(4023, "desktop_local_only")])
        self.assertEqual(audio_ws.closed_calls, [(4023, "desktop_local_only")])

        sent_types = [json.loads(raw)["type"] for raw in agent_ws.sent_texts]
        self.assertEqual(sent_types, ["set_mode", "stream_stop", "audio_stop"])
        self.assertEqual(json.loads(agent_ws.sent_texts[0])["mode"], "local_only")

    def test_agent_download_and_ws_ready_and_remote_sync_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            users_root = os.path.join(tmp_dir, "users")
            releases_dir = os.path.join(tmp_dir, "releases")
            fallback_dir = os.path.join(tmp_dir, "fallback")
            os.makedirs(users_root, exist_ok=True)
            os.makedirs(releases_dir, exist_ok=True)
            os.makedirs(fallback_dir, exist_ok=True)

            user_obj = types.SimpleNamespace(id="user_dl", role="user")
            wm_mock = mock.MagicMock()
            wm_mock.broadcast_desktop_state = mock.AsyncMock()

            app = FastAPI()
            app.include_router(self.router_mod.router, prefix="/echo/v1/desktop")
            app.dependency_overrides[self.router_mod.get_echo_verified_user] = lambda: user_obj

            with (
                mock.patch.object(echo_constants, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_paths, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_state_manager, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_db_schema, "ECHO_USERS_ROOT", users_root),
                mock.patch.object(echo_constants, "DESKTOP_RELEASES_DIR", releases_dir),
                mock.patch.object(echo_constants, "DESKTOP_RELEASES_FALLBACK_DIR", fallback_dir),
                mock.patch.object(self.router_mod, "DESKTOP_RELEASES_DIR", releases_dir),
                mock.patch.object(self.router_mod, "DESKTOP_RELEASES_FALLBACK_DIR", fallback_dir),
                mock.patch.object(self.router_mod, "get_window_manager", return_value=wm_mock),
            ):
                sm = echo_state_manager.EchoStateManager(user_id="user_dl", chat_id=None)
                pairing = sm.create_desktop_device_pairing("PC Update")
                exchanged = sm.exchange_desktop_pairing_code(pairing["pairing_code"], "Windows 11")
                assert exchanged is not None
                token = exchanged["token"]
                device_id = exchanged["device_id"]

                with TestClient(app) as client:
                    # 1. Erreurs d'authentification 401
                    self.assertEqual(client.get("/echo/v1/desktop/agent/download").status_code, 401)
                    self.assertEqual(
                        client.get(
                            "/echo/v1/desktop/agent/download",
                            headers={"Authorization": "Bearer invalid_token"},
                        ).status_code,
                        401,
                    )

                    # 2. 404 si aucun binaire n'est présent
                    resp_missing = client.get(
                        "/echo/v1/desktop/agent/download",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(resp_missing.status_code, 404)

                    # 3. WS ready sans binaire -> champs latest_agent_* vides
                    with client.websocket_connect("/echo/v1/desktop/agent/connect") as ws_no_bin:
                        ws_no_bin.send_text(json.dumps({"type": "hello", "token": token, "os": "Win11"}))
                        ready_empty = json.loads(ws_no_bin.receive_text())
                        self.assertEqual(ready_empty["type"], "ready")
                        self.assertEqual(ready_empty["latest_agent_version"], "")
                        self.assertEqual(ready_empty["latest_agent_sha256"], "")

                    # 4. Ajout du binaire + manifest.json -> 200 + headers + ready enrichi + remote_sync/state_sync
                    fake_exe = b"MZ\x90\x00ECHO_INSTALLER_PAYLOAD_" + (b"\x11\x22\x33\x44" * 64)
                    expected_sha = hashlib.sha256(fake_exe).hexdigest()
                    (Path(releases_dir) / echo_constants.DESKTOP_INSTALLER_FILENAME).write_bytes(fake_exe)
                    (Path(releases_dir) / "manifest.json").write_text(
                        json.dumps({"version": "6.41.2"}),
                        encoding="utf-8",
                    )
                    self.router_mod._CLIENT_INFO_CACHE = None

                    resp_ok = client.get(
                        "/echo/v1/desktop/agent/download",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(resp_ok.status_code, 200)
                    self.assertEqual(resp_ok.content, fake_exe)
                    self.assertEqual(resp_ok.headers.get("X-Checksum-SHA256"), expected_sha)
                    self.assertEqual(resp_ok.headers.get("X-Agent-Version"), "6.41.2")

                    wm_mock.broadcast_desktop_state.reset_mock()
                    with client.websocket_connect("/echo/v1/desktop/agent/connect") as agent_ws:
                        agent_ws.send_text(json.dumps({"type": "hello", "token": token, "os": "Win11"}))
                        ready_full = json.loads(agent_ws.receive_text())
                        self.assertEqual(ready_full["type"], "ready")
                        self.assertEqual(ready_full["latest_agent_version"], "6.41.2")
                        self.assertEqual(ready_full["latest_agent_sha256"], expected_sha)

                        # state_sync classique -> action="state_sync"
                        agent_ws.send_text(json.dumps({"type": "state_sync", "mode": "user_view"}))
                        # state_sync avec source="remote" -> action="remote_sync"
                        agent_ws.send_text(
                            json.dumps({"type": "state_sync", "mode": "local_only", "source": "remote"})
                        )
                        # Attente active que les 3 broadcasts (connected + state_sync + remote_sync) soient traités
                        deadline = time.monotonic() + 2.0
                        while time.monotonic() < deadline and len(wm_mock.broadcast_desktop_state.await_args_list) < 3:
                            time.sleep(0.02)

                    actions = [
                        c.kwargs.get("action") for c in wm_mock.broadcast_desktop_state.await_args_list
                    ]
                    self.assertIn("state_sync", actions)
                    self.assertIn("remote_sync", actions)

                    # 5. Token révoqué -> 401 sur /agent/download
                    sm.revoke_desktop_device(device_id)
                    resp_revoked = client.get(
                        "/echo/v1/desktop/agent/download",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(resp_revoked.status_code, 401)

    async def test_send_rpc_flattens_nested_go_result(self) -> None:
        hub = echo_desktop_hub.EchoDesktopHub()
        session_holder: Dict[str, Any] = {}

        class _FakeGoAgentWS:
            async def send_text(self, payload: str) -> None:
                msg = json.loads(payload)
                if msg.get("type") == "rpc_req":
                    asyncio.create_task(
                        hub.handle_agent_message(
                            session_holder["session"],
                            {
                                "type": "rpc_res",
                                "req_id": msg["req_id"],
                                "ok": True,
                                "result": {
                                    "image_base64": "QUJD",
                                    "mime_type": "image/jpeg",
                                    "width": 10,
                                },
                            },
                        )
                    )

            async def close(self, code: int = 1000, reason: str = "") -> None:
                return None

        session_holder["session"] = await hub.register_agent(
            user_id="u_flat",
            device_id="desk_flat",
            name="PC Go Flat",
            os_info="Windows 11",
            ws=_FakeGoAgentWS(),
        )
        await hub.set_mode("u_flat", "desk_flat", "agent_view")

        res = await hub.send_rpc("u_flat", "desk_flat", "screenshot", {})
        self.assertTrue(res["ok"])
        self.assertEqual(res.get("image_base64"), "QUJD")
        self.assertEqual(res.get("mime_type"), "image/jpeg")
        self.assertEqual(res.get("width"), 10)
        self.assertNotIn("result", res)


if __name__ == "__main__":
    unittest.main()
