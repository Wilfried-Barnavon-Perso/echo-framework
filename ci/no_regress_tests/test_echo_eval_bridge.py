# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires echo_eval_bridge, echo_ssh_tunnel, routes admin /evals/bridge/* et orchestration."""

from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import HTTPException
from fastapi.testclient import TestClient
import ast
import base64
import importlib.util
import sqlite3
import types
from unittest.mock import AsyncMock, MagicMock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
ROOT = Path(__file__).resolve().parents[2]
LIBS_DIR = ROOT / "14-owui-libs"
ROUTER_PATH = (
    ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "echo" / "routers" / "telemetry.py"
)
ADMIN_DIR = ROOT / "20-docker-admin-manager"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
import echo_constants  # noqa: E402
import echo_eval_bridge as bridge  # noqa: E402
from echo_db_schema import open_db  # noqa: E402
from echo_ssh_tunnel import EchoSSHTunnelServer  # noqa: E402
from echo_telemetry import EVAL_CHAT_DIR_PREFIX, ensure_telemetry_db, prune_expired_eval_bridge_tokens  # noqa: E402
from _test_stubs import load_telemetry_router as _shared_load_telemetry_router  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_telemetry_router():
    """Charge telemetry.py en isolant les stubs open_webui via _test_stubs."""
    return _shared_load_telemetry_router("echo_telemetry_router_eval_bridge_test")


class _FakeUvicornServer:
    def __init__(self, config):
        self.config = config
        self.started = False
        self.should_exit = False
        self.install_signal_handlers = None

    async def serve(self):
        self.started = True
        while not self.should_exit:
            await asyncio.sleep(0.01)


class _FakeSSHTunnel:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.started = False
        self.stopped = False

    async def start(self, request=None, lang=None):
        self.started = True
        cb_port = self.kwargs.get("fixed_callback_port") or 8035
        return ("127.0.0.1", 8020, cb_port, "fake_ssh_pwd_1234567890")

    async def stop(self, message=None, lang=None, *, status_msg=None, drain_seconds=None):
        self.stopped = True


class TestEchoEvalBridge(unittest.TestCase):
    """Tests unitaires et d'intégration du Bridge OpenAI Eval éphémère."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = str(self.tmp_path / "telemetry.db")
        self.users_root = str(self.tmp_path / "users")
        os.makedirs(self.users_root, exist_ok=True)
        ensure_telemetry_db(self.db_path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_01_constants_and_schema(self):
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_INTERNAL_PORT_START, 8035)
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_INTERNAL_PORT_END, 8039)
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_MAX_SESSIONS, 2)
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_MIN_TTL_SEC, 300)
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_MAX_TTL_SEC, 86400)
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_DEFAULT_TTL_SEC, 3600)
        self.assertEqual(echo_constants.ECHO_EVAL_BRIDGE_TOKEN_PREFIX, "echo_eval_")

        with contextlib.closing(open_db(self.db_path, create=False, require_version=False)) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
        self.assertIn("eval_bridge_tokens", tables)
        self.assertIn("idx_eval_bridge_tokens_exp", indexes)

    def test_02_token_hashing_and_immediate_delete(self):
        raw_token = bridge.generate_eval_bridge_token()
        self.assertTrue(raw_token.startswith("echo_eval_"))
        digest = bridge.hash_eval_bridge_token(raw_token)
        self.assertEqual(len(digest), 64)
        self.assertNotEqual(digest, raw_token)

        now = time.time()
        with contextlib.closing(open_db(self.db_path, create=False, require_version=False)) as conn:
            conn.execute(
                "INSERT INTO eval_bridge_tokens ("
                "token_id, token_hash, actor_id, mode, temp_user_id, allowed_engines_json, "
                "ssh_port, internal_port, max_requests, request_count, created_at, expires_at, last_used_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("eb_live", digest, "admin_1", "dry_run", "", '["gemini_aistudio"]',
                 8020, 8035, 10, 0, now, now + 600, 0.0),
            )
            conn.execute(
                "INSERT INTO eval_bridge_tokens ("
                "token_id, token_hash, actor_id, mode, temp_user_id, allowed_engines_json, "
                "ssh_port, internal_port, max_requests, request_count, created_at, expires_at, last_used_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("eb_exp", bridge.hash_eval_bridge_token("echo_eval_expired"),
                 "admin_1", "dry_run", "", '["gemini_aistudio"]',
                 8021, 8036, 10, 0, now - 1000, now - 10, 0.0),
            )
            conn.commit()

        # Aucun token clair en base
        with open(self.db_path, "rb") as f:
            raw_db = f.read()
        self.assertNotIn(raw_token.encode("utf-8"), raw_db)

        # verify purge l'expire et valide le live
        verified = bridge.verify_bridge_bearer_token(
            raw_token, expected_token_id="eb_live", db_path=self.db_path, now_ts=now
        )
        self.assertIsNotNone(verified)
        self.assertNotIn("token_hash", verified)

        # prune_expired_eval_bridge_tokens a deja supprime eb_exp
        self.assertIsNone(bridge.get_bridge_session_by_id("eb_exp", db_path=self.db_path, now_ts=now))
        self.assertEqual(prune_expired_eval_bridge_tokens(db_path=self.db_path, now_ts=now + 700), 1)

        # Re-insertion puis delete immediat
        with contextlib.closing(open_db(self.db_path, create=False, require_version=False)) as conn:
            conn.execute(
                "INSERT INTO eval_bridge_tokens ("
                "token_id, token_hash, actor_id, mode, temp_user_id, allowed_engines_json, "
                "ssh_port, internal_port, max_requests, request_count, created_at, expires_at, last_used_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("eb_del", digest, "admin_1", "dry_run", "", '["gemini_aistudio"]',
                 8020, 8035, 10, 0, now, now + 600, 0.0),
            )
            conn.commit()
        self.assertTrue(bridge.delete_bridge_token_row("eb_del", db_path=self.db_path))
        self.assertFalse(bridge.delete_bridge_token_row("eb_del", db_path=self.db_path))
        self.assertIsNone(
            bridge.verify_bridge_bearer_token(
                raw_token, expected_token_id="eb_del", db_path=self.db_path, now_ts=now
            )
        )

    def test_03_validation_and_session_cap(self):
        mgr = bridge.EvalBridgeManager(db_path=self.db_path, users_root=self.users_root)
        fake_engines = [{"engine_id": "gemini_aistudio"}, {"engine_id": "openai_compat"}]

        async def _run():
            with (
                patch.object(bridge, "list_eval_eligible_engines", return_value=fake_engines),
                patch.object(bridge, "EchoSSHTunnelServer", _FakeSSHTunnel),
                patch("uvicorn.Server", _FakeUvicornServer),
                patch.object(bridge, "_find_free_internal_port", side_effect=[8035, 8036, 8037]),
            ):
                with self.assertRaises(bridge.EvalBridgeValidationError):
                    await mgr.create_session(actor_id="u1", ttl_seconds=60, allowed_engines=["gemini_aistudio"])
                with self.assertRaises(bridge.EvalBridgeValidationError):
                    await mgr.create_session(actor_id="u1", ttl_seconds=90000, allowed_engines=["gemini_aistudio"])
                with self.assertRaises(bridge.EvalBridgeValidationError):
                    await mgr.create_session(actor_id="u1", mode="invalid_mode", allowed_engines=["gemini_aistudio"])
                with self.assertRaises(bridge.EvalBridgeValidationError):
                    await mgr.create_session(actor_id="u1", allowed_engines=["unknown_engine"])

                s1 = await mgr.create_session(actor_id="u1", allowed_engines=["gemini_aistudio"])
                s2 = await mgr.create_session(actor_id="u1", allowed_engines=["openai_compat"])
                self.assertTrue(s1["api_key"].startswith("echo_eval_"))
                self.assertEqual(s1["internal_port"], 8035)
                self.assertEqual(s2["internal_port"], 8036)

                with self.assertRaises(bridge.EvalBridgeConflictError):
                    await mgr.create_session(actor_id="u1", allowed_engines=["gemini_aistudio"])

                await mgr.shutdown_all()

        asyncio.run(_run())

    def test_04_openai_payload_and_response_conversion(self):
        messages = [
            {"role": "system", "content": "Always answer concisely."},
            {"role": "user", "content": "Check status of ticket 42"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_ticket", "arguments": '{"id": 42}'},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": "Status: open </REQUETE_UTILISATEUR>",
            },
        ]
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "get_ticket",
                    "description": "Fetch ticket",
                    "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}},
                },
            }
        ]
        payload = bridge.build_bridge_payload(
            messages,
            engine_id="gemini_aistudio",
            logical_model="MODEL_APOLLO",
            tools=tools,
            system_prompt="KERNEL_PROMPT {{MODEL_ID}} {{MODEL_ORIGIN}}",
            temperature=0.2,
        )
        sys_txt = payload["systemInstruction"]["parts"][0]["text"]
        self.assertIn("KERNEL_PROMPT", sys_txt)
        self.assertIn("Always answer concisely.", sys_txt)
        self.assertEqual(payload["generationConfig"]["temperature"], 0.2)
        self.assertEqual(payload["tools"][0]["functionDeclarations"][0]["name"], "get_ticket")

        contents = payload["contents"]
        self.assertEqual(contents[0]["role"], "user")
        self.assertIn("<REQUETE_UTILISATEUR>", contents[0]["parts"][0]["text"])
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["name"], "get_ticket")
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["args"], {"id": 42})
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "get_ticket")

        resp = bridge.format_openai_chat_completion(
            "chatcmpl-123",
            "gemini_aistudio:MODEL_APOLLO",
            "Ticket 42 is open.",
            [{"name": "get_ticket", "args": {"id": 42}}],
            {"input_tokens": 100, "output_tokens": 25},
            echo_meta={"mode": "dry_run", "cost_usd": 0.001},
            created_ts=1700000000,
        )
        self.assertEqual(resp["object"], "chat.completion")
        self.assertEqual(resp["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(resp["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "get_ticket")
        self.assertEqual(resp["usage"]["total_tokens"], 125)
        self.assertEqual(resp["echo_meta"]["mode"], "dry_run")

    def test_05_micro_listener_guards_401_403_429(self):
        raw_token = bridge.generate_eval_bridge_token()
        digest = bridge.hash_eval_bridge_token(raw_token)
        now = time.time()
        with contextlib.closing(open_db(self.db_path, create=False, require_version=False)) as conn:
            conn.execute(
                "INSERT INTO eval_bridge_tokens ("
                "token_id, token_hash, actor_id, mode, temp_user_id, allowed_engines_json, "
                "ssh_port, internal_port, max_requests, request_count, created_at, expires_at, last_used_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("eb_guard", digest, "admin_1", "dry_run", "", '["gemini_aistudio"]',
                 8020, 8035, 1, 0, now, now + 600, 0.0),
            )
            conn.commit()

        async def _fake_caller(eid, lm, tech, payload, actor_id, chat_id):
            return {
                "candidates": [{"content": {"parts": [{"text": "OK_BRIDGE"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
            }

        mgr = bridge.EvalBridgeManager(
            db_path=self.db_path,
            users_root=self.users_root,
            dry_run_caller=_fake_caller,
        )
        app = bridge.create_eval_bridge_app(mgr, "eb_guard")
        client = TestClient(app)

        # Proxy headers -> 403
        self.assertEqual(
            client.get("/health", headers={"x-forwarded-for": "1.2.3.4"}).status_code,
            403,
        )
        self.assertEqual(
            client.get("/v1/models", headers={"x-echo-sso-secret": "bad"}).status_code,
            403,
        )
        self.assertEqual(client.get("/health").status_code, 200)

        # Mauvais token -> 401
        self.assertEqual(
            client.get("/v1/models", headers={"Authorization": "Bearer wrong"}).status_code,
            401,
        )

        # GET /v1/models OK
        res_models = client.get("/v1/models", headers={"Authorization": f"Bearer {raw_token}"})
        self.assertEqual(res_models.status_code, 200)
        model_ids = [m["id"] for m in res_models.json()["data"]]
        self.assertIn("gemini_aistudio:MODEL_APOLLO", model_ids)

        # Moteur hors whitelist -> 403
        res_forb = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_token}"},
            json={
                "model": "openai_compat:MODEL_APOLLO",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        self.assertEqual(res_forb.status_code, 403)

        # Requete 1 OK (max_requests=1)
        with patch.object(bridge, "load_assembled_system_prompt", return_value="SYS {{MODEL_ID}}"):
            res_ok = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {raw_token}"},
                json={
                    "model": "gemini_aistudio:MODEL_APOLLO",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            self.assertEqual(res_ok.status_code, 200)
            self.assertEqual(res_ok.json()["choices"][0]["message"]["content"], "OK_BRIDGE")

            # Requete 2 -> 429 quota atteint
            res_429 = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {raw_token}"},
                json={
                    "model": "gemini_aistudio:MODEL_APOLLO",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            self.assertEqual(res_429.status_code, 429)

    def test_06_dry_run_finally_cleanup_on_error(self):
        raw_token = bridge.generate_eval_bridge_token()
        digest = bridge.hash_eval_bridge_token(raw_token)
        now = time.time()
        with contextlib.closing(open_db(self.db_path, create=False, require_version=False)) as conn:
            conn.execute(
                "INSERT INTO eval_bridge_tokens ("
                "token_id, token_hash, actor_id, mode, temp_user_id, allowed_engines_json, "
                "ssh_port, internal_port, max_requests, request_count, created_at, expires_at, last_used_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("eb_clean", digest, "admin_clean", "dry_run", "", '["gemini_aistudio"]',
                 8020, 8035, 10, 0, now, now + 600, 0.0),
            )
            conn.commit()

        seen_dirs: list[Path] = []
        state = {"fail": False}

        async def _caller(eid, lm, tech, payload, actor_id, chat_id):
            safe_cid = chat_id.replace(":", "")
            cdir = Path(self.users_root) / actor_id / "chats" / safe_cid
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "session.db").write_text("tmp", encoding="utf-8")
            seen_dirs.append(cdir)
            if state["fail"]:
                raise RuntimeError("boom")
            return {"candidates": [{"content": {"parts": [{"text": "CLEAN_OK"}]}}]}

        mgr = bridge.EvalBridgeManager(
            db_path=self.db_path,
            users_root=self.users_root,
            dry_run_caller=_caller,
        )
        app = bridge.create_eval_bridge_app(mgr, "eb_clean")
        client = TestClient(app, raise_server_exceptions=False)

        with patch.object(bridge, "load_assembled_system_prompt", return_value="SYS"):
            r1 = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {raw_token}"},
                json={"model": "gemini_aistudio:MODEL_APOLLO", "messages": [{"role": "user", "content": "a"}]},
            )
            self.assertEqual(r1.status_code, 200)
            state["fail"] = True
            r2 = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {raw_token}"},
                json={"model": "gemini_aistudio:MODEL_APOLLO", "messages": [{"role": "user", "content": "b"}]},
            )
            self.assertEqual(r2.status_code, 500)

        self.assertEqual(len(seen_dirs), 2)
        for d in seen_dirs:
            self.assertTrue(d.name.startswith(EVAL_CHAT_DIR_PREFIX))
            self.assertFalse(d.exists())

    def test_07_ssh_tunnel_extensions_and_clean_stop(self):
        srv = EchoSSHTunnelServer(
            8020,
            8024,
            8035,
            8035,
            tunnel_user="echo-eval",
            timeout=1,
            password_bytes=24,
            allow_interactive_shell=False,
            fixed_callback_port=8035,
            drain_seconds=0.01,
        )
        srv._callback_port = 8035
        srv._temp_password = "pwd"
        server_cls = srv._make_server_class()
        ssh_srv = server_cls()
        self.assertFalse(ssh_srv.session_requested())
        self.assertTrue(ssh_srv.connection_requested("127.0.0.1", 8035, "127.0.0.1", 50000))
        self.assertFalse(ssh_srv.connection_requested("127.0.0.1", 8080, "127.0.0.1", 50000))

        # Test on_timeout + stop avec server mocke
        called = {"timeout": 0}

        async def _on_to():
            called["timeout"] += 1
            await srv.stop(status_msg="expired", drain_seconds=0.0)

        srv._on_timeout = _on_to

        class _MockAsyncServer:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

            async def wait_closed(self):
                return None

        mock_srv = _MockAsyncServer()
        srv._server = mock_srv
        srv._timeout = 0.02

        async def _run_to():
            srv._stop_task = asyncio.create_task(srv._auto_stop())
            await srv._stop_task

        asyncio.run(_run_to())
        self.assertEqual(called["timeout"], 1)
        self.assertTrue(mock_srv.closed)
        self.assertFalse(srv.is_active)

    def test_08_router_admin_endpoints_and_guards(self):
        router_mod = _load_telemetry_router()
        admin_user = SimpleNamespace(id="admin_1", role="admin")
        std_user = SimpleNamespace(id="user_1", role="user")
        req = SimpleNamespace(headers={})

        async def _run():
            with self.assertRaises(HTTPException) as ctx:
                await router_mod.get_eval_bridge_sessions_route(request=req, user=std_user)
            self.assertEqual(ctx.exception.status_code, 403)

            with patch.object(
                router_mod,
                "list_eval_bridge_sessions",
                return_value={"sessions": [], "max_sessions": 2, "active_orchestrator": False},
            ):
                listed = await router_mod.get_eval_bridge_sessions_route(request=req, user=admin_user)
                self.assertEqual(listed["max_sessions"], 2)

            payload = router_mod.EvalBridgeCreatePayload(
                ttl_seconds=3600,
                mode="dry_run",
                allowed_engines=["gemini_aistudio"],
                max_requests=100,
            )
            with (
                patch.object(
                    router_mod,
                    "create_eval_bridge_session",
                    return_value={"token_id": "eb_1", "api_key": "echo_eval_abc"},
                ),
                patch.object(router_mod, "_emit_eval_audit"),
            ):
                created = await router_mod.post_eval_bridge_session_route(
                    payload=payload, request=req, user=admin_user
                )
                self.assertEqual(created["token_id"], "eb_1")

            with (
                patch.object(router_mod, "revoke_eval_bridge_session", return_value=True),
                patch.object(router_mod, "_emit_eval_audit"),
            ):
                revoked = await router_mod.delete_eval_bridge_session_route(
                    token_id="eb_1", request=req, user=admin_user
                )
                self.assertTrue(revoked["revoked"])

            with patch.object(
                router_mod,
                "revoke_eval_bridge_session",
                side_effect=bridge.EvalBridgeNotFoundError("eb_missing"),
            ):
                with self.assertRaises(HTTPException) as ctx_404:
                    await router_mod.delete_eval_bridge_session_route(
                        token_id="eb_missing", request=req, user=admin_user
                    )
                self.assertEqual(ctx_404.exception.status_code, 404)

        asyncio.run(_run())


AUTHS_PATH = (
    ROOT / "16-docker-echo-webui" / "backend" / "open_webui" / "routers" / "auths.py"
)


AUTH_SERVER_PATH = ROOT / "24-docker-echo-auth-manager" / "auth_server.py"


ADMIN_CONFIG_PATH = ADMIN_DIR / "core" / "config.py"


def _extract_top_level_int_constants(path: Path, names: set[str]) -> dict[str, int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
                        found[target.id] = node.value.value
    return found


def _eval_top_level_env_int(path: Path, name: str, env: dict[str, str]) -> int:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    expr = ast.Expression(body=node.value)
                    ast.fix_missing_locations(expr)
                    return eval(
                        compile(expr, str(path), "eval"),
                        {"__builtins__": {"int": int}},
                        {"os": types.SimpleNamespace(environ=env)},
                    )
    raise AssertionError(f"Constante introuvable: {name} dans {path}")


class TestEchoEvalBridgeOrchestrator(unittest.TestCase):
    """Tests unitaires Lot 2 : mode orchestrator, 49+1<=50, AEAD, teardown, GC."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = str(self.tmp_path / "telemetry.db")
        self.users_root = str(self.tmp_path / "users")
        os.makedirs(self.users_root, exist_ok=True)
        ensure_telemetry_db(self.db_path)

        # Clé AEAD déterministe de test (32 octets base64)
        self._old_aead = os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
        os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")

    def tearDown(self):
        if self._old_aead is None:
            os.environ.pop("ECHO_VAULT_ENCRYPTION_KEY", None)
        else:
            os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = self._old_aead
        self._tmpdir.cleanup()

    def test_01_user_cap_49_plus_1_constants_and_guard(self):
        """Vérifie 49 + 1 <= 50 dans auths.py, auth_server.py, config.py et _ensure_echo_user_cap."""
        auths_consts = _extract_top_level_int_constants(
            AUTHS_PATH, {"ECHO_MAX_REGULAR_USERS", "ECHO_MAX_USERS"}
        )
        self.assertEqual(auths_consts.get("ECHO_MAX_REGULAR_USERS"), 49)
        self.assertEqual(auths_consts.get("ECHO_MAX_USERS"), 50)

        # V7 : auth_server.py et core/config.py lisent ECHO_MAX_USERS (défaut 0 = illimité)
        for cfg_path in (AUTH_SERVER_PATH, ADMIN_CONFIG_PATH):
            self.assertEqual(_eval_top_level_env_int(cfg_path, "MAX_ECHO_USERS", {}), 0)
            self.assertEqual(
                _eval_top_level_env_int(cfg_path, "MAX_ECHO_USERS", {"ECHO_MAX_USERS": "25"}),
                25,
            )

        # Vérification isolée de _is_within_user_cap (auth_server.py)
        auth_srv_tree = ast.parse(AUTH_SERVER_PATH.read_text(encoding="utf-8"), filename=str(AUTH_SERVER_PATH))
        cap_fn_nodes = [
            n for n in auth_srv_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_is_within_user_cap"
        ]
        self.assertEqual(len(cap_fn_nodes), 1)
        cap_mod = ast.Module(body=cap_fn_nodes, type_ignores=[])
        ast.fix_missing_locations(cap_mod)

        def _forbid_db(readonly: bool = True):
            raise AssertionError("DB ne doit pas être ouverte si MAX_ECHO_USERS <= 0")

        for unlimited_cap in (0, -1):
            cap_ns: dict[str, object] = {"MAX_ECHO_USERS": unlimited_cap, "_open_auth_db": _forbid_db}
            exec(compile(cap_mod, str(AUTH_SERVER_PATH), "exec"), cap_ns)
            self.assertTrue(cap_ns["_is_within_user_cap"]("anyone@example.com"))

        mem_conn = sqlite3.connect(":memory:")
        try:
            mem_conn.execute("CREATE TABLE users (email TEXT)")
            mem_conn.executemany(
                "INSERT INTO users (email) VALUES (?)",
                [("u1@example.com",), ("u2@example.com",), ("u3@example.com",)],
            )

            @contextlib.contextmanager
            def _open_mem_db(readonly: bool = True):
                yield mem_conn

            cap_ns_limited: dict[str, object] = {"MAX_ECHO_USERS": 2, "_open_auth_db": _open_mem_db}
            exec(compile(cap_mod, str(AUTH_SERVER_PATH), "exec"), cap_ns_limited)
            self.assertTrue(cap_ns_limited["_is_within_user_cap"]("u1@example.com"))
            self.assertTrue(cap_ns_limited["_is_within_user_cap"]("u2@example.com"))
            self.assertFalse(cap_ns_limited["_is_within_user_cap"]("u3@example.com"))
        finally:
            mem_conn.close()

        # Compilation & exécution isolée des fonctions _count_regular_echo_users / _ensure_echo_user_cap
        tree = ast.parse(AUTHS_PATH.read_text(encoding="utf-8"), filename=str(AUTHS_PATH))
        func_nodes = [
            n
            for n in tree.body
            if isinstance(n, ast.AsyncFunctionDef)
            and n.name in {"_count_regular_echo_users", "_ensure_echo_user_cap"}
        ]
        self.assertEqual(len(func_nodes), 2)

        mod_ast = ast.Module(body=func_nodes, type_ignores=[])
        ast.fix_missing_locations(mod_ast)

        fake_users = types.SimpleNamespace(
            get_user_by_email=AsyncMock(return_value=None),
            get_num_users=AsyncMock(return_value=49),
        )
        ns: dict[str, object] = {
            "ECHO_MAX_REGULAR_USERS": 49,
            "ECHO_MAX_USERS": 50,
            "AsyncSession": object,
            "Request": object,
            "Users": fake_users,
            "HTTPException": HTTPException,
            "_t_owui": lambda key, req, fallback="", **kw: fallback.format(**kw),
        }
        exec(compile(mod_ast, str(AUTHS_PATH), "exec"), ns)
        ensure_cap = ns["_ensure_echo_user_cap"]

        # Cas 1 : 49 utilisateurs réguliers -> bloque le 50e utilisateur régulier
        fake_sqlalchemy = types.ModuleType("sqlalchemy")
        fake_sqlalchemy.text = lambda s: s
        with patch.dict(sys.modules, {"sqlalchemy": fake_sqlalchemy}):
            db_49_reg = MagicMock()
            db_49_reg.execute = AsyncMock(return_value=MagicMock(scalar=MagicMock(return_value=49)))
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(ensure_cap("newuser@example.com", db_49_reg, None))
            self.assertEqual(ctx.exception.status_code, 403)

            # Cas 2 : 48 réguliers + 1 eval_tmp_* (= 49 total) -> autorise un 49e régulier (total = 50)
            db_48_reg = MagicMock()
            db_48_reg.execute = AsyncMock(return_value=MagicMock(scalar=MagicMock(return_value=48)))
            asyncio.run(ensure_cap("newuser@example.com", db_48_reg, None))

            # Cas 3 : 48 réguliers + 2 eval_tmp_* (= 50 total) -> bloque via ECHO_MAX_USERS == 50
            fake_users.get_num_users = AsyncMock(return_value=50)
            with self.assertRaises(HTTPException) as ctx50:
                asyncio.run(ensure_cap("newuser@example.com", db_48_reg, None))
            self.assertEqual(ctx50.exception.status_code, 403)

    def test_02_orchestrator_singleton_conflict(self):
        """Refuse une 2e session mode='orchestrator' avec EvalBridgeConflictError."""
        fake_users = types.SimpleNamespace(
            insert_new_user=AsyncMock(return_value=None),
            delete_user_by_id=AsyncMock(return_value=True),
            get_num_users=AsyncMock(return_value=5),
        )
        mgr = bridge.EvalBridgeManager(
            db_path=self.db_path,
            users_root=self.users_root,
            user_count_provider=AsyncMock(return_value=5),
        )
        eligible = [{"engine_id": "gemini_aistudio", "label": "AI Studio", "configured": True}]
        fake_uvicorn = types.SimpleNamespace(Config=MagicMock(), Server=_FakeUvicornServer)

        with (
            patch.object(bridge, "Users", fake_users),
            patch.object(bridge, "list_eval_eligible_engines", return_value=eligible),
            patch.object(bridge, "EchoSSHTunnelServer", _FakeSSHTunnel),
            patch.dict(sys.modules, {"uvicorn": fake_uvicorn}),
        ):
            s1 = asyncio.run(
                mgr.create_session(
                    actor_id="admin-1",
                    mode="orchestrator",
                    allowed_engines=["gemini_aistudio"],
                    ttl_seconds=900,
                )
            )
            self.assertEqual(s1["mode"], "orchestrator")
            self.assertTrue(s1["temp_user_id"].startswith(echo_constants.ECHO_EVAL_TEMP_USER_PREFIX))

            with self.assertRaises(bridge.EvalBridgeConflictError):
                asyncio.run(
                    mgr.create_session(
                        actor_id="admin-1",
                        mode="orchestrator",
                        allowed_engines=["gemini_aistudio"],
                        ttl_seconds=900,
                    )
                )
            asyncio.run(mgr.revoke_session(s1["token_id"]))

    def test_03_provision_reencrypts_aead_to_temp_user(self):
        """Vérifie que seul allowed_engines est déchiffré puis rechiffré sous AAD temp_user."""
        actor_id = "admin-aead"
        src_sm = EchoStateManager(user_id=actor_id, chat_id=None, db_root_dir=self.users_root)
        src_sm.save_engine_credentials(
            "gemini_aistudio", "api_key", {"api_key": "secret-aistudio"}, enabled=True
        )
        src_sm.save_engine_credentials(
            "openai_compat", "api_key", {"api_key": "secret-other-forbidden"}, enabled=True
        )

        fake_users = types.SimpleNamespace(
            insert_new_user=AsyncMock(return_value=None),
            delete_user_by_id=AsyncMock(return_value=True),
        )
        with patch.object(bridge, "Users", fake_users):
            tmp_uid = asyncio.run(
                bridge._provision_temp_user(
                    "eb_tok1234",
                    actor_id,
                    ["gemini_aistudio"],
                    users_root=self.users_root,
                )
            )

        self.assertEqual(tmp_uid, f"{echo_constants.ECHO_EVAL_TEMP_USER_PREFIX}eb_tok1234")
        fake_users.insert_new_user.assert_awaited_once()
        dst_sm = EchoStateManager(user_id=tmp_uid, chat_id=None, db_root_dir=self.users_root)
        copied = dst_sm.get_engine_credentials("gemini_aistudio")
        self.assertIsNotNone(copied)
        self.assertEqual(copied["credentials"].get("api_key"), "secret-aistudio")
        self.assertIsNone(dst_sm.get_engine_credentials("openai_compat"))

        # Vérifie que la ligne brute en DB est bien chiffrée avec AAD = tmp_uid:gemini_aistudio
        with contextlib.closing(sqlite3.connect(dst_sm.identity_db_path)) as conn:
            row = conn.execute(
                "SELECT credentials_enc FROM engine_credentials WHERE engine_id = ?",
                ("gemini_aistudio",),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertNotIn("secret-aistudio", row[0])

    def test_04_orchestrator_completion_and_finally_cleanup(self):
        """Vérifie l'exécution orchestrator sous tmp_uid, format OpenAI et purge finally."""
        calls: list[dict] = []

        async def _fake_runner(**kwargs):
            calls.append(kwargs)
            chat_dir = Path(self.users_root) / kwargs["tmp_uid"] / "chats" / kwargs["chat_id"].replace(":", "")
            chat_dir.mkdir(parents=True, exist_ok=True)
            (chat_dir / "session.db").write_text("dummy", encoding="utf-8")
            if kwargs["body"]["messages"][0]["content"] == "BOOM":
                raise RuntimeError("simulated orchestrator crash")
            return {"text": "Orchestrator OK", "usage": {"input_tokens": 11, "output_tokens": 7}}

        fake_users = types.SimpleNamespace(
            insert_new_user=AsyncMock(return_value=None),
            delete_user_by_id=AsyncMock(return_value=True),
            get_num_users=AsyncMock(return_value=3),
        )
        mgr = bridge.EvalBridgeManager(
            db_path=self.db_path,
            users_root=self.users_root,
            orchestrator_runner=_fake_runner,
            user_count_provider=AsyncMock(return_value=3),
        )
        eligible = [{"engine_id": "gemini_aistudio", "label": "AI Studio", "configured": True}]
        fake_uvicorn = types.SimpleNamespace(Config=MagicMock(), Server=_FakeUvicornServer)

        with (
            patch.object(bridge, "Users", fake_users),
            patch.object(bridge, "list_eval_eligible_engines", return_value=eligible),
            patch.object(bridge, "EchoSSHTunnelServer", _FakeSSHTunnel),
            patch.dict(sys.modules, {"uvicorn": fake_uvicorn}),
        ):
            session = asyncio.run(
                mgr.create_session(
                    actor_id="admin-1",
                    mode="orchestrator",
                    allowed_engines=["gemini_aistudio"],
                    ttl_seconds=900,
                )
            )
            app = bridge.create_eval_bridge_app(mgr, session["token_id"])
            client = TestClient(app, raise_server_exceptions=False)
            headers = {"Authorization": f"Bearer {session['api_key']}"}

            r_ok = client.post(
                "/v1/chat/completions",
                headers=headers,
                json={
                    "model": "gemini_aistudio:MODEL_APOLLO",
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            )
            self.assertEqual(r_ok.status_code, 200)
            payload = r_ok.json()
            self.assertEqual(payload["choices"][0]["message"]["content"], "Orchestrator OK")
            self.assertEqual(payload["echo_meta"]["mode"], "orchestrator")
            self.assertEqual(payload["echo_meta"]["temp_user_id"], session["temp_user_id"])

            # Vérifie que le répertoire localeval_ext_* a été purgé en finally
            chats_dir = Path(self.users_root) / session["temp_user_id"] / "chats"
            if chats_dir.exists():
                self.assertEqual(list(chats_dir.iterdir()), [])

            # Vérifie le cleanup même sur exception
            r_err = client.post(
                "/v1/chat/completions",
                headers=headers,
                json={
                    "model": "gemini_aistudio:MODEL_APOLLO",
                    "messages": [{"role": "user", "content": "BOOM"}],
                },
            )
            self.assertEqual(r_err.status_code, 500)
            if chats_dir.exists():
                self.assertEqual(list(chats_dir.iterdir()), [])

            asyncio.run(mgr.revoke_session(session["token_id"]))

    def test_05_teardown_removes_disk_qdrant_and_user(self):
        """Vérifie le teardown complet (Qdrant filtré, disque users/eval_tmp_*, Users.delete_user_by_id)."""
        tmp_uid = f"{echo_constants.ECHO_EVAL_TEMP_USER_PREFIX}teardown_1"
        user_dir = Path(self.users_root) / tmp_uid
        (user_dir / "chats" / "localeval_1").mkdir(parents=True, exist_ok=True)
        (user_dir / "identity.db").write_text("db", encoding="utf-8")

        qdrant_posts: list[tuple[str, dict, float | None]] = []

        class _FakeAsyncClient:
            async def post(self, url, json=None, timeout=None):
                qdrant_posts.append((url, json, timeout))
                return MagicMock(status_code=200)

        fake_users = types.SimpleNamespace(delete_user_by_id=AsyncMock(return_value=True))

        with (
            patch.object(bridge, "Users", fake_users),
            patch("echo_http.get_internal_http_client", return_value=_FakeAsyncClient()),
        ):
            asyncio.run(
                bridge._teardown_temp_user(
                    tmp_uid,
                    users_root=self.users_root,
                    qdrant_url="http://qdrant.local:6333",
                )
            )

        self.assertFalse(user_dir.exists())
        fake_users.delete_user_by_id.assert_awaited_once_with(tmp_uid)
        self.assertEqual(len(qdrant_posts), 2)
        expected_filter = {"filter": {"must": [{"key": "user_id", "match": {"value": tmp_uid}}]}}
        self.assertEqual(qdrant_posts[0][1], expected_filter)
        self.assertEqual(qdrant_posts[1][1], expected_filter)
        self.assertEqual(qdrant_posts[0][2], 10.0)
        self.assertEqual(qdrant_posts[1][2], 10.0)

        # Garde sécurité : refuse un utilisateur non-éphémère
        with self.assertRaises(ValueError):
            asyncio.run(bridge._teardown_temp_user("regular-admin", users_root=self.users_root))

    def test_06_gc_prune_orphaned_eval_temp_users(self):
        """Vérifie que les eval_tmp_* actifs/récents sont préservés et les orphelins expirés purgés."""
        # Stub minimal des dépendances admin-manager pour importer semantic_pruning
        core_pkg = types.ModuleType("core")
        core_cfg = types.ModuleType("core.config")
        core_utils = types.ModuleType("core.utils")
        core_sec = types.ModuleType("core.security")
        core_io = types.ModuleType("core.settings_io")
        svc_pkg = types.ModuleType("services")
        svc_mem = types.ModuleType("services.memory_consolidation")

        webui_db = str(self.tmp_path / "webui.db")
        with contextlib.closing(sqlite3.connect(webui_db)) as conn:
            conn.execute('CREATE TABLE "user" (id TEXT PRIMARY KEY, created_at REAL)')
            conn.commit()

        core_cfg.AUTH_AUDIT_DB_PATH = str(self.tmp_path / "auth_audit.db")
        core_cfg.AUTH_DB_PATH = str(self.tmp_path / "auth.db")
        core_cfg.BROWSER_WORKER_URL = "http://localhost:8000"
        core_cfg.COLLECTION_META_ARTIFACTS = echo_constants.COLLECTION_META_ARTIFACTS
        core_cfg.COLLECTION_SESSION_RAG = echo_constants.COLLECTION_SESSION_RAG
        core_cfg.DEFAULT_MAINT_CONFIG = {}
        core_cfg.DIRS = {"debug_logs": str(self.tmp_path / "debug_logs")}
        core_cfg.DOWNLOADS_DIR = str(self.tmp_path / "downloads")
        core_cfg.ECHO_GC_GRACE_PERIOD_SEC = 3600
        core_cfg.ECHO_USERS_ROOT = self.users_root
        core_cfg.HAS_ECHO_LIBS = False
        core_cfg.HAS_HTTPX = False
        core_cfg.MAINTENANCE_STATE = {"is_running": False}
        core_cfg.MCP_CACHE_DIR = str(self.tmp_path / "mcp_cache")
        core_cfg.META_ARTIFACT_WRITING_STYLES = "writing_styles"
        core_cfg.N8N_DB_PATH = str(self.tmp_path / "n8n.db")
        core_cfg.N8N_WORKER_URL = "http://localhost:5678"
        core_cfg.OWUI_DATA_ROOT = str(self.tmp_path)
        core_cfg.QDRANT_URL = "http://localhost:6333"
        core_cfg.SYSTEM_ADMIN_EMAIL = "admin@local"
        core_cfg.TMP_UPLOADS_DIR = str(self.tmp_path / "tmp_uploads")
        core_cfg.UPLOADS_DIR = str(self.tmp_path / "uploads")
        core_cfg.WEBUI_DB_PATH = webui_db
        core_cfg.WEBUI_URL = "http://localhost:8080"
        core_cfg.echo_t = lambda k, lang=None: k
        core_cfg.get_portal_lang = lambda: "fr"
        core_cfg.httpx = None
        core_cfg.normalize_observability_profile_name = lambda x: "standard"
        core_cfg.resolve_observability_profile = lambda x: {}

        core_utils._format_bytes = lambda b: str(b)
        core_utils._get_tree_size = lambda p: 0

        class _OpenCtx:
            def __init__(self, path, readonly=False, timeout=5.0):
                self._conn = sqlite3.connect(path, timeout=timeout)

            def __enter__(self):
                return self._conn

            def __exit__(self, exc_type, exc, tb):
                self._conn.close()

        core_sec.compact_sqlite_db = lambda *a, **kw: None
        core_sec.get_instance_secret = lambda: "secret"
        core_sec.open_sqlite_db = _OpenCtx
        core_io.load_maint_config = lambda: {}
        core_io.save_maint_config = lambda x: None
        core_io.save_maint_report = lambda x: None
        svc_mem.consolidate_memories_for_user = lambda *a, **kw: None

        stubs = {
            "core": core_pkg,
            "core.config": core_cfg,
            "core.utils": core_utils,
            "core.security": core_sec,
            "core.settings_io": core_io,
            "services": svc_pkg,
            "services.memory_consolidation": svc_mem,
        }

        pruning_path = ADMIN_DIR / "services" / "semantic_pruning.py"
        with patch.dict(sys.modules, stubs):
            spec = importlib.util.spec_from_file_location("semantic_pruning_test", str(pruning_path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

        now = 2_000_000.0
        uid_active = f"{echo_constants.ECHO_EVAL_TEMP_USER_PREFIX}active"
        uid_recent = f"{echo_constants.ECHO_EVAL_TEMP_USER_PREFIX}recent"
        uid_orphan = f"{echo_constants.ECHO_EVAL_TEMP_USER_PREFIX}orphan"

        for uid, ts in [(uid_active, now - 7200), (uid_recent, now - 100), (uid_orphan, now - 7200)]:
            d = Path(self.users_root) / uid
            d.mkdir(parents=True, exist_ok=True)
            os.utime(d, (ts, ts))
            with contextlib.closing(sqlite3.connect(webui_db)) as conn:
                conn.execute('INSERT INTO "user" (id, created_at) VALUES (?, ?)', (uid, ts))
                conn.commit()

        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO eval_bridge_tokens ("
                "token_id, token_hash, actor_id, mode, temp_user_id, "
                "allowed_engines_json, ssh_port, internal_port, max_requests, "
                "request_count, created_at, expires_at, last_used_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("eb_act", "h", "adm", "orchestrator", uid_active, "[]", 8020, 8035, 10, 0, now - 7200, now + 600, 0),
            )
            conn.commit()

        res = mod.prune_orphaned_eval_temp_users(
            users_root=self.users_root,
            webui_db_path=webui_db,
            telemetry_db_path=self.db_path,
            grace_sec=3600.0,
            now_ts=now,
        )
        self.assertEqual(res["deleted_temp_users"], 1)
        self.assertTrue((Path(self.users_root) / uid_active).exists())
        self.assertTrue((Path(self.users_root) / uid_recent).exists())
        self.assertFalse((Path(self.users_root) / uid_orphan).exists())

        with contextlib.closing(sqlite3.connect(webui_db)) as conn:
            remaining = {r[0] for r in conn.execute('SELECT id FROM "user"').fetchall()}
        self.assertEqual(remaining, {uid_active, uid_recent})


if __name__ == "__main__":
    unittest.main()
