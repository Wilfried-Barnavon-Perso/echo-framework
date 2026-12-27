# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests fonctionnels totaux E2E : stdio_mcp, remote_mcp, mcp_native (/mcp) et chaîne N8N."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import json
import os
import socket
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
import uvicorn
from fastapi import FastAPI

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
BROKER_DIR = REPO_ROOT / "23-docker-mcp-broker"
N8N_WORKER_DIR = REPO_ROOT / "26-docker-n8n-worker"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    for _p in (str(BROKER_DIR), str(N8N_WORKER_DIR)):
        if _p not in sys.path:
            sys.path.insert(0, _p)


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


from _test_stubs import load_module_with_stubs as _load_module_with_stubs  # noqa: E402


def _load_vault_router_module(user_id: str = "u_e2e_user"):
    mod_name = "echo_e2e_vault_router"
    if mod_name in sys.modules:
        mod = sys.modules[mod_name]
        mod._e2e_user_id = user_id
        return mod

    async def _get_user():
        uid = getattr(sys.modules[mod_name], "_e2e_user_id", user_id)
        return types.SimpleNamespace(id=uid, email=f"{uid}@echo.local", name=f"User {uid}")

    owui_pkg = types.ModuleType("open_webui")
    utils_pkg = types.ModuleType("open_webui.utils")
    auth_stub = types.ModuleType("open_webui.utils.auth")
    auth_stub.get_verified_user = _get_user

    echo_pkg = types.ModuleType("open_webui.echo")
    bridge_stub = types.ModuleType("open_webui.echo.identity_bridge")
    bridge_stub.ensure_user_identity_db = lambda uid, email="", name="": None

    runtime_stub = types.ModuleType("open_webui.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    mod = _load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "open_webui" / "echo" / "routers" / "vault.py",
        {
            "open_webui": owui_pkg,
            "open_webui.utils": utils_pkg,
            "open_webui.utils.auth": auth_stub,
            "open_webui.echo": echo_pkg,
            "open_webui.echo.identity_bridge": bridge_stub,
            "open_webui.echo.runtime": runtime_stub,
        },
    )
    mod._e2e_user_id = user_id
    return mod


async def _start_uvicorn(app: Any, port: int) -> tuple[uvicorn.Server, asyncio.Task]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
    )
    uv_server = uvicorn.Server(config)
    uv_server.install_signal_handlers = lambda: None
    task = asyncio.create_task(uv_server.serve())
    for _ in range(200):
        if uv_server.started:
            return uv_server, task
        if task.done():
            exc = task.exception()
            raise RuntimeError(f"Uvicorn s'est arrêté prématurément: {exc!r}")
        await asyncio.sleep(0.025)
    uv_server.should_exit = True
    await asyncio.gather(task, return_exceptions=True)
    raise TimeoutError(f"Timeout démarrage Uvicorn sur le port {port}")


async def _stop_uvicorn(uv_server: uvicorn.Server, task: asyncio.Task) -> None:
    uv_server.should_exit = True
    try:
        await asyncio.wait_for(task, timeout=10.0)
    except Exception:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class TestE2EMcpAndN8nFunctional(unittest.IsolatedAsyncioTestCase):
    """Tests fonctionnels totaux E2E sur vrais serveurs Uvicorn, FastMCP, Vault et n8n_api."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.broker_mod = importlib.import_module("server")
        cls.m5_mod = importlib.import_module("modules.m5_proxy_mcp")
        cls.m4_mod = importlib.import_module("modules.m4_academic")
        cls.m3_mod = importlib.import_module("modules.m3_corporate")
        cls.mcp_tool_mod = _load_module_with_stubs(
            "echo_e2e_mcp_tool", TOOLS_DIR / "echo_mcp_tool.py", {}
        )
        cls.vault_tool_mod = _load_module_with_stubs(
            "echo_e2e_identity_vault_tool", TOOLS_DIR / "identity_vault_tool.py", {}
        )
        cls.n8n_tool_mod = _load_module_with_stubs(
            "echo_e2e_n8n_tool", TOOLS_DIR / "n8n_orchestrator_tool.py", {}
        )
        cls.n8n_api_mod = importlib.import_module("n8n_api")

    async def asyncSetUp(self) -> None:
        import echo_crypto
        import echo_db_schema
        import echo_paths
        import echo_state_manager

        self._echo_paths = echo_paths
        self._echo_crypto = echo_crypto
        self._echo_db_schema = echo_db_schema
        self._echo_state_manager = echo_state_manager

        self._tmpdir_obj = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmpdir_obj.name
        self._old_users_root = echo_paths.ECHO_USERS_ROOT
        self._old_vault_key = os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
        self._old_broker_url = os.environ.get("ECHO_MCP_BROKER_URL")

        echo_paths.ECHO_USERS_ROOT = self.tmpdir
        os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = "test-vault-master-key-32-bytes-ok!"
        echo_crypto._SCOPED_KEY_CACHE.clear()

        self._uv_servers: list[tuple[uvicorn.Server, asyncio.Task]] = []
        self._subprocesses_to_kill: list[Any] = []
        self._extra_cleanups: list[Any] = []
        self._win_drive_root = Path(Path.cwd().anchor) if os.name == "nt" else None
        self._d_home_existed = (
            (self._win_drive_root / "home").exists() if self._win_drive_root else True
        )
        self._d_tmp_before = (
            set(p.name for p in (self._win_drive_root / "tmp").iterdir())
            if (self._win_drive_root and (self._win_drive_root / "tmp").exists())
            else None
        )

    async def asyncTearDown(self) -> None:
        import echo_http

        for holder in list(self.m5_mod._SESSIONS.values()):
            try:
                await asyncio.wait_for(holder.close(), timeout=5.0)
            except Exception:
                pass
        self.m5_mod._SESSIONS.clear()
        self.m5_mod._SESSION_LOCKS.clear()

        for uv_server, task in reversed(self._uv_servers):
            await _stop_uvicorn(uv_server, task)
        self._uv_servers.clear()

        for proc in self._subprocesses_to_kill:
            if getattr(proc, "returncode", None) is None:
                try:
                    proc.kill()
                except Exception:
                    pass

        for cb in reversed(self._extra_cleanups):
            try:
                res = cb()
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

        if echo_http._SHARED_ASYNC_CLIENT is not None:
            try:
                await echo_http._SHARED_ASYNC_CLIENT.aclose()
            except Exception:
                pass
            echo_http._SHARED_ASYNC_CLIENT = None

        for _loop_client in list(echo_http._INTERNAL_HTTP_CLIENTS.values()):
            try:
                await _loop_client.aclose()
            except Exception:
                pass
        echo_http._INTERNAL_HTTP_CLIENTS.clear()

        self._echo_paths.ECHO_USERS_ROOT = self._old_users_root
        if self._old_vault_key is None:
            os.environ.pop("ECHO_VAULT_ENCRYPTION_KEY", None)
        else:
            os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = self._old_vault_key
        if self._old_broker_url is None:
            os.environ.pop("ECHO_MCP_BROKER_URL", None)
        else:
            os.environ["ECHO_MCP_BROKER_URL"] = self._old_broker_url
        self._echo_crypto._SCOPED_KEY_CACHE.clear()

        self._tmpdir_obj.cleanup()
        if self._win_drive_root is not None:
            win_home = self._win_drive_root / "home"
            win_tmp = self._win_drive_root / "tmp"
            if not self._d_home_existed:
                self.assertFalse(win_home.exists(), f"Fuite interdite: {win_home} créé !")
            if self._d_tmp_before is None:
                self.assertFalse(win_tmp.exists(), f"Fuite interdite: {win_tmp} créé !")
            else:
                d_tmp_after = set(p.name for p in win_tmp.iterdir())
                self.assertEqual(
                    d_tmp_after - self._d_tmp_before,
                    set(),
                    f"Fuite interdite: fichier/dossier créé dans {win_tmp} !",
                )

    def _init_user_dbs(self, user_id: str, chat_id: str = "chat_e2e") -> None:
        id_db = self._echo_paths.get_echo_identity_db_path(user_id)
        sess_db = self._echo_paths.get_echo_session_db_path(user_id, chat_id)
        self._echo_db_schema.ensure_db(id_db, self._echo_db_schema.DB_KIND_IDENTITY)
        self._echo_db_schema.ensure_db(sess_db, self._echo_db_schema.DB_KIND_SESSION)

    def _build_vault_asgi_client(self, user_id: str) -> httpx.AsyncClient:
        vault_router_mod = _load_vault_router_module(user_id=user_id)
        app = FastAPI()
        app.include_router(vault_router_mod.router, prefix="/echo/v1/vault")
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://echo-webui.local",
        )

    async def _start_real_broker(self) -> str:
        # Rechargement nécessaire entre tests IsolatedAsyncioTestCase (boucles asyncio distinctes
        # et StreamableHTTPSessionManager à usage unique par instance Starlette).
        self.broker_mod = importlib.reload(self.broker_mod)
        port = _find_free_port()
        uv_server, task = await _start_uvicorn(self.broker_mod.app, port)
        self._uv_servers.append((uv_server, task))
        broker_url = f"http://127.0.0.1:{port}"
        os.environ["ECHO_MCP_BROKER_URL"] = broker_url
        return broker_url

    def _make_mcp_tool(self, broker_url: str):
        tool = self.mcp_tool_mod.Tools()
        tool.schemas_url = f"{broker_url}/schemas"
        tool.mcp_native_url = f"{broker_url}/mcp"
        tool.proxy_url = f"{broker_url}/proxy_mcp"
        tool.upload_drive_url = f"{broker_url}/upload_drive"
        return tool

    def _patch_broker_url_redirect(self, broker_url: str):
        """Redirige http://echo-mcp-broker:8000 vers le vrai Uvicorn local sans mocker httpx."""
        orig_async_client_cls = httpx.AsyncClient

        class _RedirectingAsyncClient(orig_async_client_cls):
            async def get(self, url, *args, **kwargs):
                if isinstance(url, str) and url.startswith("http://echo-mcp-broker:8000"):
                    url = broker_url + url[len("http://echo-mcp-broker:8000"):]
                return await super().get(url, *args, **kwargs)

            async def post(self, url, *args, **kwargs):
                if isinstance(url, str) and url.startswith("http://echo-mcp-broker:8000"):
                    url = broker_url + url[len("http://echo-mcp-broker:8000"):]
                return await super().post(url, *args, **kwargs)

        redirect_client = _RedirectingAsyncClient()
        self._extra_cleanups.append(redirect_client.aclose)

        @contextlib.contextmanager
        def _ctx():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(httpx, "AsyncClient", _RedirectingAsyncClient))
                stack.enter_context(
                    mock.patch.object(self.mcp_tool_mod, "get_internal_http_client", return_value=redirect_client)
                )
                stack.enter_context(
                    mock.patch.object(self.vault_tool_mod, "get_internal_http_client", return_value=redirect_client)
                )
                yield

        return _ctx()

    @staticmethod
    def _extract_tool_text(res: Any) -> str:
        if isinstance(res, dict) and "text" in res:
            return str(res["text"])
        return str(res)

    @classmethod
    def _decode_mcp_json(cls, res: Any) -> Any:
        val: Any = cls._extract_tool_text(res)
        for _ in range(2):
            if isinstance(val, str):
                val = json.loads(val)
        return val

    # =========================================================================
    # Scénario E2E 1 — Chaîne Totale stdio_mcp
    # =========================================================================

    async def test_e2e_1_stdio_mcp_full_chain(self) -> None:
        uid = "u_e2e_stdio"
        cid = "chat_stdio_1"
        self._init_user_dbs(uid, cid)
        broker_url = await self._start_real_broker()
        mcp_tool = self._make_mcp_tool(broker_url)
        vault_tool = self.vault_tool_mod.Tools()

        srv1_path = Path(self.tmpdir) / "srv_github_local.py"
        srv1_path.write_text(
            "\n".join(
                [
                    "import argparse",
                    "import json",
                    "import os",
                    "try:",
                    "    from mcp.server import MCPServer as FastMCP",
                    "except ImportError:",
                    "    from mcp.server.fastmcp import FastMCP",
                    "",
                    "parser = argparse.ArgumentParser()",
                    'parser.add_argument("--org", default="")',
                    "cli_args, _ = parser.parse_known_args()",
                    'mcp = FastMCP("github_local")',
                    "",
                    "@mcp.tool()",
                    "async def inspect_runtime(repo: str) -> str:",
                    "    return json.dumps({",
                    '        "server": "github_local",',
                    '        "org": cli_args.org,',
                    '        "repo": repo,',
                    '        "GITHUB_TOKEN": os.environ.get("GITHUB_TOKEN"),',
                    '        "EXTRA_KEY": os.environ.get("EXTRA_KEY"),',
                    '        "ROTATED_KEY": os.environ.get("ROTATED_KEY"),',
                    '        "pid": os.getpid(),',
                    "    })",
                    "",
                    'if __name__ == "__main__":',
                    '    mcp.run(transport="stdio")',
                ]
            ),
            encoding="utf-8",
        )

        srv2_path = Path(self.tmpdir) / "srv_analytics_db.py"
        srv2_path.write_text(
            "\n".join(
                [
                    "import json",
                    "import os",
                    "try:",
                    "    from mcp.server import MCPServer as FastMCP",
                    "except ImportError:",
                    "    from mcp.server.fastmcp import FastMCP",
                    "",
                    'mcp = FastMCP("analytics_db")',
                    "",
                    "@mcp.tool()",
                    "async def run_query(sql: str) -> str:",
                    "    return json.dumps({",
                    '        "server": "analytics_db",',
                    '        "sql": sql,',
                    '        "DB_DSN": os.environ.get("DB_DSN"),',
                    '        "GITHUB_TOKEN": os.environ.get("GITHUB_TOKEN"),',
                    '        "pid": os.getpid(),',
                    "    })",
                    "",
                    'if __name__ == "__main__":',
                    '    mcp.run(transport="stdio")',
                ]
            ),
            encoding="utf-8",
        )

        async with self._build_vault_asgi_client(uid) as vault_client:
            # 1. GET /echo/v1/vault/schemas via vrai Broker
            r_schemas = await vault_client.get("/echo/v1/vault/schemas")
            self.assertEqual(r_schemas.status_code, 200)
            schemas_payload = r_schemas.json()
            self.assertTrue(schemas_payload["broker_available"])
            schemas = schemas_payload["schemas"]
            self.assertEqual(len(schemas), 8)
            self.assertNotIn("academic", schemas)
            stdio_fields = {f["id"]: f for f in schemas["stdio_mcp"]["fields"]}
            remote_fields = {f["id"]: f for f in schemas["remote_mcp"]["fields"]}
            self.assertEqual(stdio_fields["env"]["type"], "kv_list")
            self.assertEqual(remote_fields["headers"]["type"], "kv_list")
            self.assertTrue(schemas["stdio_mcp"].get("modal_hint"))
            self.assertTrue(schemas["remote_mcp"].get("modal_hint"))
            self.assertTrue(schemas["n8n_workflows"].get("modal_hint"))

            # 2. Création github_local avec args Forme 2 + env
            r_create = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "stdio_mcp",
                    "account_id": "github_local",
                    "mode": "create",
                    "secret": json.dumps(
                        {
                            "description": "GitHub Local",
                            "command": sys.executable,
                            "args": f'-u "{srv1_path.as_posix()}" --org "Echo Corp"',
                            "env": {
                                "GITHUB_TOKEN": "ghp_initial_secret_123",
                                "EXTRA_KEY": "to_be_deleted",
                            },
                        }
                    ),
                },
            )
            self.assertEqual(r_create.status_code, 200)

            # 3. GET /echo/v1/vault/secrets -> secret_kv_keys sans fuite
            r_list = await vault_client.get("/echo/v1/vault/secrets")
            self.assertEqual(r_list.status_code, 200)
            raw_list_str = r_list.text
            self.assertNotIn("ghp_initial_secret_123", raw_list_str)
            self.assertNotIn("to_be_deleted", raw_list_str)
            items = r_list.json()["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(
                items[0]["secret_kv_keys"],
                {"env": ["EXTRA_KEY", "GITHUB_TOKEN"]},
            )

            # 4. Vérification correctif 1.A : account_id explicite inexistant bloqué
            err_missing = await mcp_tool.list_mcp_functions(
                service="stdio_mcp",
                account_id="postgres_missing",
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertIsInstance(err_missing, dict)
            self.assertEqual(err_missing["status"]["status"], "error")
            self.assertEqual(
                err_missing["status"]["available_accounts"], ["github_local"]
            )

            # 5. account_id=None sur serveur unique -> réussit et liste inspect_runtime
            listed_single = await mcp_tool.list_mcp_functions(
                service="stdio_mcp",
                account_id=None,
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertIn("inspect_runtime", self._extract_tool_text(listed_single))

            # 6. PUT mode="update" simulant Modifier
            r_upd = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "stdio_mcp",
                    "account_id": "github_local",
                    "mode": "update",
                    "secret": json.dumps(
                        {
                            "env": {
                                "GITHUB_TOKEN": "",
                                "ROTATED_KEY": "rot_999",
                            }
                        }
                    ),
                },
            )
            self.assertEqual(r_upd.status_code, 200)

            # 7. Appel réel inspect_runtime via sous-processus FastMCP
            res_call_raw = await mcp_tool.call_mcp_function(
                service="stdio_mcp",
                function_name="inspect_runtime",
                arguments={"repo": "core"},
                account_id="github_local",
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            res_call = self._decode_mcp_json(res_call_raw)
            self.assertEqual(res_call["org"], "Echo Corp")
            self.assertEqual(res_call["repo"], "core")
            self.assertEqual(res_call["GITHUB_TOKEN"], "ghp_initial_secret_123")
            self.assertEqual(res_call["ROTATED_KEY"], "rot_999")
            self.assertIsNone(res_call["EXTRA_KEY"])

            # 8. Ajout 2e serveur analytics_db + isolation parallèle
            r_create2 = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "stdio_mcp",
                    "account_id": "analytics_db",
                    "mode": "create",
                    "secret": json.dumps(
                        {
                            "description": "Analytics DB",
                            "command": sys.executable,
                            "args": json.dumps(["-u", srv2_path.as_posix()]),
                            "env": {"DB_DSN": "postgresql://ro:pw@db.local/analytics"},
                        }
                    ),
                },
            )
            self.assertEqual(r_create2.status_code, 200)

            vault_listed = self._extract_tool_text(
                await vault_tool.list_identities("stdio_mcp", __user__={"id": uid})
            )
            self.assertIn("github_local", vault_listed)
            self.assertIn("analytics_db", vault_listed)
            self.assertNotIn("ghp_initial_secret_123", vault_listed)
            self.assertNotIn("postgresql://", vault_listed)

            blocked_multi = await mcp_tool.list_mcp_functions(
                service="stdio_mcp",
                account_id=None,
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertIsInstance(blocked_multi, dict)
            self.assertEqual(blocked_multi["status"]["status"], "error")
            self.assertEqual(
                sorted(blocked_multi["status"]["available_accounts"]),
                ["analytics_db", "github_local"],
            )

            out_gh, out_db = await asyncio.gather(
                mcp_tool.call_mcp_function(
                    service="stdio_mcp",
                    function_name="inspect_runtime",
                    arguments={"repo": "echo-core"},
                    account_id="github_local",
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                ),
                mcp_tool.call_mcp_function(
                    service="stdio_mcp",
                    function_name="run_query",
                    arguments={"sql": "SELECT 42"},
                    account_id="analytics_db",
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                ),
            )
            gh_json = self._decode_mcp_json(out_gh)
            db_json = self._decode_mcp_json(out_db)
            self.assertEqual(gh_json["server"], "github_local")
            self.assertEqual(gh_json["GITHUB_TOKEN"], "ghp_initial_secret_123")
            self.assertEqual(db_json["server"], "analytics_db")
            self.assertEqual(db_json["sql"], "SELECT 42")
            self.assertEqual(db_json["DB_DSN"], "postgresql://ro:pw@db.local/analytics")
            self.assertIsNone(db_json["GITHUB_TOKEN"])
            self.assertNotEqual(gh_json["pid"], db_json["pid"])
            gh_keys = [k for k in self.m5_mod._SESSIONS if k.startswith(f"{uid}_stdio_mcp_github_local_")]
            db_keys = [k for k in self.m5_mod._SESSIONS if k.startswith(f"{uid}_stdio_mcp_analytics_db_")]
            self.assertEqual(len(gh_keys), 1)
            self.assertEqual(len(db_keys), 1)
            self.assertNotEqual(gh_keys[0], db_keys[0])

    # =========================================================================
    # Scénario E2E 2 — Chaîne Totale remote_mcp (Streamable HTTP ASGI)
    # =========================================================================

    async def test_e2e_2_remote_mcp_streamable_http(self) -> None:
        try:
            from mcp.server import MCPServer
        except ImportError:
            from mcp.server.fastmcp import FastMCP as MCPServer

        uid = "u_e2e_remote"
        cid = "chat_remote_1"
        self._init_user_dbs(uid, cid)
        broker_url = await self._start_real_broker()
        mcp_tool = self._make_mcp_tool(broker_url)

        captured_headers: list[dict[str, str]] = []
        http_kwargs = {"stateless_http": True, "json_response": True}
        try:
            remote_mcp = MCPServer("RemoteCRM", **http_kwargs)
        except TypeError:
            remote_mcp = MCPServer("RemoteCRM")

        @remote_mcp.tool()
        async def get_customer(customer_id: str) -> str:
            return json.dumps({"customer_id": customer_id, "tier": "enterprise"})

        try:
            inner_app = remote_mcp.streamable_http_app(**http_kwargs)
        except TypeError:
            inner_app = remote_mcp.streamable_http_app()

        class _AuthAndHeaderCaptureASGI:
            def __init__(self, app: Any) -> None:
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    hdrs = {
                        k.decode("latin1").lower(): v.decode("latin1")
                        for k, v in scope.get("headers", [])
                    }
                    captured_headers.append(hdrs)
                    if hdrs.get("authorization") != "Bearer remote_secret_token_xyz":
                        body = b'{"error":"unauthorized"}'
                        await send(
                            {
                                "type": "http.response.start",
                                "status": 401,
                                "headers": [
                                    (b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode("ascii")),
                                ],
                            }
                        )
                        await send({"type": "http.response.body", "body": body})
                        return
                await self.app(scope, receive, send)

        remote_port = _find_free_port()

        # Wrapper Starlette/ASGI conservant le lifespan du FastMCP streamable_http_app
        async def _remote_asgi(scope, receive, send):
            if scope["type"] == "lifespan":
                await inner_app(scope, receive, send)
            else:
                await _AuthAndHeaderCaptureASGI(inner_app)(scope, receive, send)

        uv_remote, remote_task = await _start_uvicorn(_remote_asgi, remote_port)
        self._uv_servers.append((uv_remote, remote_task))
        remote_url = f"http://127.0.0.1:{remote_port}/mcp"

        async with self._build_vault_asgi_client(uid) as vault_client:
            r_create = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "remote_mcp",
                    "account_id": "crm_cloud",
                    "mode": "create",
                    "secret": json.dumps(
                        {
                            "description": "CRM Cloud",
                            "url": remote_url,
                            "transport": "streamable_http",
                            "headers": {
                                "Authorization": "Bearer remote_secret_token_xyz",
                                "X-Tenant-Id": "acme-42",
                            },
                        }
                    ),
                },
            )
            self.assertEqual(r_create.status_code, 200)

            r_upd = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "remote_mcp",
                    "account_id": "crm_cloud",
                    "mode": "update",
                    "secret": json.dumps(
                        {
                            "headers": {
                                "Authorization": "",
                                "X-Tenant-Id": "acme-99",
                            }
                        }
                    ),
                },
            )
            self.assertEqual(r_upd.status_code, 200)

            listed = await mcp_tool.list_mcp_functions(
                service="remote_mcp",
                account_id="crm_cloud",
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertIn("get_customer", self._extract_tool_text(listed))

            res_raw = await mcp_tool.call_mcp_function(
                service="remote_mcp",
                function_name="get_customer",
                arguments={"customer_id": "C-777"},
                account_id="crm_cloud",
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            res_json = self._decode_mcp_json(res_raw)
            self.assertEqual(res_json, {"customer_id": "C-777", "tier": "enterprise"})

            self.assertGreaterEqual(len(captured_headers), 2)
            for hdrs in captured_headers:
                self.assertEqual(hdrs.get("authorization"), "Bearer remote_secret_token_xyz")
                self.assertEqual(hdrs.get("x-tenant-id"), "acme-99")
                self.assertRegex(hdrs.get("user-agent", ""), r"^echo-mcp-broker/\d+\.\d+\s+linux/amd64$")

    # =========================================================================
    # Scénario E2E 3 — Chaîne Totale mcp_native (academic + corporate sur /mcp)
    # =========================================================================

    async def test_e2e_3_mcp_native_academic_and_corporate(self) -> None:
        uid = "u_e2e_native"
        cid = "chat_native_1"
        self._init_user_dbs(uid, cid)
        broker_url = await self._start_real_broker()
        mcp_tool = self._make_mcp_tool(broker_url)
        vault_tool = self.vault_tool_mod.Tools()

        with self._patch_broker_url_redirect(broker_url):
            catalog = await vault_tool.list_identities_services(
                category_filter="mcp_native",
                __user__={"id": uid},
            )
        self.assertIsInstance(catalog, dict)
        self.assertEqual(catalog["status"]["status"], "success")
        services = catalog["status"]["services_disponibles_via_mcp_broker"]
        parsed_catalog = json.loads(catalog["text"])
        self.assertEqual(
            parsed_catalog["services_disponibles_via_mcp_broker"],
            services,
        )
        by_svc = {s["service"]: s for s in services}
        self.assertIn("academic", by_svc)
        self.assertIs(by_svc["academic"].get("auth_required"), False)
        self.assertIn("corporate", by_svc)
        self.assertIn("jobs_omnisearch", by_svc)

        acad_list_msg = self._extract_tool_text(
            await vault_tool.list_identities("academic", __user__={"id": uid})
        )
        self.assertIn("Open Data", acad_list_msg)
        self.assertIn("list_mcp_functions", acad_list_msg)

        listed_acad = await mcp_tool.list_mcp_functions(
            service="academic",
            __user__={"id": uid},
            __metadata__={"chat_id": cid},
        )
        listed_acad_text = self._extract_tool_text(listed_acad)
        self.assertIn("search_academic_papers", listed_acad_text)
        self.assertIn("get_macro_indicators", listed_acad_text)
        self.assertNotIn("search_jobs", listed_acad_text)
        self.assertNotIn("search_french_company", listed_acad_text)
        self.assertNotIn("ping", listed_acad_text)

        arxiv_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            "<entry>"
            "<id>http://arxiv.org/abs/2601.12345</id>"
            "<published>2026-02-01T00:00:00Z</published>"
            "<title>Attention Is All You Need E2E</title>"
            "<summary>Transformers E2E test</summary>"
            "<author><name>Researcher</name></author>"
            "</entry>"
            "</feed>"
        )

        orig_async_client_cls = httpx.AsyncClient

        class _ExternalMcpNativeMockClient(orig_async_client_cls):
            async def get(self, url, params=None, headers=None, **kwargs):
                url_str = str(url)
                req = httpx.Request("GET", url_str)
                if "export.arxiv.org" in url_str:
                    return httpx.Response(200, text=arxiv_xml, request=req)
                if "semanticscholar.org" in url_str:
                    return httpx.Response(200, json={"data": []}, request=req)
                if "bodacc-datadila.opendatasoft.com" in url_str:
                    return httpx.Response(
                        200,
                        json={
                            "total_count": 1,
                            "results": [
                                {
                                    "id": "BODACC-E2E-1",
                                    "dateparution": "2026-03-01",
                                    "familleavis_lib": "Modifications",
                                    "typeavis_lib": "Dépôt des comptes",
                                    "commercant": "ACME FRANCE",
                                    "ville": "Paris",
                                    "tribunal": "TC Paris",
                                    "jugement": None,
                                    "url_complete": "https://bodacc.fr/e2e/1",
                                }
                            ],
                        },
                        request=req,
                    )
                return await super().get(url, params=params, headers=headers, **kwargs)

        with mock.patch.object(httpx, "AsyncClient", _ExternalMcpNativeMockClient):
            acad_call_raw = await mcp_tool.call_mcp_function(
                service="academic",
                function_name="search_academic_papers",
                arguments={"query": "transformers"},
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            corp_call_raw = await mcp_tool.call_mcp_function(
                service="corporate",
                function_name="check_bodacc_announcements",
                arguments={"siren": "552100554"},
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )

        acad_call = self._decode_mcp_json(acad_call_raw)
        self.assertIsInstance(acad_call, list)
        self.assertEqual(acad_call[0]["title"], "Attention Is All You Need E2E")

        corp_call = self._decode_mcp_json(corp_call_raw)
        self.assertEqual(corp_call["status"], "found")
        self.assertEqual(corp_call["siren"], "552100554")
        self.assertEqual(corp_call["announcements"][0]["id"], "BODACC-E2E-1")

        # Anti-régression Host: echo-mcp-broker:8000 (pas de 421 Invalid Host header)
        async with httpx.AsyncClient(timeout=10.0) as host_client:
            host_resp = await host_client.post(
                f"{broker_url}/mcp",
                json={"jsonrpc": "2.0", "method": "tools/list", "id": 99},
                headers={
                    "Host": "echo-mcp-broker:8000",
                    "Accept": "application/json, text/event-stream",
                    "x-openwebui-user-id": uid,
                    "x-openwebui-chat-id": cid,
                },
            )
        self.assertEqual(host_resp.status_code, 200)
        self.assertIn("search_academic_papers", host_resp.text)

        # Propagation pappers_key optionnelle : identity_vault -> x-echo-credentials -> m3_corporate
        async with self._build_vault_asgi_client(uid) as vault_client:
            r_corp_secret = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "corporate",
                    "account_id": "default",
                    "mode": "create",
                    "secret": json.dumps({"pappers_key": "pappers_e2e_secret_777"}),
                },
            )
            self.assertEqual(r_corp_secret.status_code, 200)

        pappers_captured: list[tuple[str, dict[str, str]]] = []

        class _FakePappersClient(orig_async_client_cls):
            async def get(self, url, params=None, headers=None, **kwargs):
                url_str = str(url)
                if "api.pappers.fr" in url_str:
                    pappers_captured.append((url_str, dict(headers or {})))
                    req = httpx.Request("GET", url_str)
                    return httpx.Response(
                        200,
                        json={"resultats": [{"nom_entreprise": "ECHO SAS", "siren": "552100554"}]},
                        request=req,
                    )
                return await super().get(url, params=params, headers=headers, **kwargs)

        with mock.patch.object(httpx, "AsyncClient", _FakePappersClient):
            pappers_raw = await mcp_tool.call_mcp_function(
                service="corporate",
                function_name="search_french_company",
                arguments={"query": "ECHO SAS"},
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
        pappers_res = self._decode_mcp_json(pappers_raw)
        self.assertIsInstance(pappers_res, list)
        self.assertEqual(pappers_res[0]["nom_entreprise"], "ECHO SAS")
        self.assertEqual(len(pappers_captured), 1)
        self.assertIn("api.pappers.fr", pappers_captured[0][0])
        self.assertEqual(pappers_captured[0][1].get("api-key"), "pappers_e2e_secret_777")

    # =========================================================================
    # Scénario E2E 4 — Chaîne Totale N8N
    # =========================================================================

    async def test_e2e_4_n8n_full_chain(self) -> None:
        uid = "u_e2e_n8n"
        cid = "chat_n8n_1"
        self._init_user_dbs(uid, cid)

        n8n_files_root = Path(self.tmpdir) / "n8n_files"
        n8n_tmp_root = Path(self.tmpdir) / "n8n_tmp"
        n8n_files_root.mkdir(parents=True, exist_ok=True)
        n8n_tmp_root.mkdir(parents=True, exist_ok=True)

        real_path_cls = Path

        tmpdir_posix = str(self.tmpdir).replace("\\", "/").rstrip("/")

        def _safe_n8n_path(raw: Any, *parts: Any) -> Path:
            s = str(raw).replace("\\", "/")
            if s == "/home/node/.n8n-files" or s.startswith("/home/node/.n8n-files/"):
                rel = s[len("/home/node/.n8n-files"):].lstrip("/")
                base = n8n_files_root / rel if rel else n8n_files_root
                return base.joinpath(*parts) if parts else base
            if s == tmpdir_posix or s.startswith(f"{tmpdir_posix}/"):
                return real_path_cls(raw, *parts)
            if s == "/tmp" or s.startswith("/tmp/"):
                rel = s[len("/tmp"):].lstrip("/")
                base = n8n_tmp_root / rel if rel else n8n_tmp_root
                return base.joinpath(*parts) if parts else base
            return real_path_cls(raw, *parts)

        vault_tool = self.vault_tool_mod.Tools()
        n8n_tool = self.n8n_tool_mod.Tools()

        complex_secret = 'sk_live_"quote"\\slash$ok'

        async with self._build_vault_asgi_client(uid) as vault_client:
            r_create = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "n8n_workflows",
                    "account_id": "STRIPE_LIVE",
                    "mode": "create",
                    "secret": json.dumps(
                        {
                            "description": "Clé Stripe Live",
                            "value": complex_secret,
                        }
                    ),
                },
            )
            self.assertEqual(r_create.status_code, 200)

            r_upd = await vault_client.put(
                "/echo/v1/vault/secrets",
                json={
                    "service": "n8n_workflows",
                    "account_id": "STRIPE_LIVE",
                    "mode": "update",
                    "secret": json.dumps({"description": "Clé Stripe Live Maj"}),
                },
            )
            self.assertEqual(r_upd.status_code, 200)

        listed_n8n = self._extract_tool_text(
            await vault_tool.list_identities("n8n_workflows", __user__={"id": uid})
        )
        self.assertIn("STRIPE_LIVE", listed_n8n)
        self.assertIn("Clé Stripe Live Maj", listed_n8n)
        self.assertNotIn(complex_secret, listed_n8n)

        # Vérification des 4 rejets de manage_n8n_workflow(action="prepare")
        bad_hardcoded = json.dumps(
            {
                "name": "BadHardcoded",
                "nodes": [
                    {
                        "name": "HTTP Request",
                        "type": "n8n-nodes-base.httpRequest",
                        "parameters": {
                            "headerParametersUi": {
                                "parameter": [{"name": "Authorization", "value": "Bearer hard123"}]
                            }
                        },
                    }
                ],
                "connections": {},
            }
        )
        bad_native_creds = json.dumps(
            {
                "name": "BadNativeCreds",
                "nodes": [
                    {
                        "name": "Stripe",
                        "type": "n8n-nodes-base.stripe",
                        "credentials": {"stripeApi": {"id": "1", "name": "Stripe"}},
                        "parameters": {},
                    }
                ],
                "connections": {},
            }
        )
        bad_path = json.dumps(
            {
                "name": "BadPath",
                "nodes": [
                    {
                        "name": "Write",
                        "type": "n8n-nodes-base.writeBinaryFile",
                        "parameters": {"fileName": "/tmp/out.json"},
                    }
                ],
                "connections": {},
            }
        )
        bad_missing_macro = json.dumps(
            {
                "name": "BadMissingMacro",
                "nodes": [
                    {
                        "name": "HTTP Request",
                        "type": "n8n-nodes-base.httpRequest",
                        "parameters": {
                            "headerParametersUi": {
                                "parameter": [
                                    {
                                        "name": "Authorization",
                                        "value": "Bearer __ECHO_SECRET_MISSING_TOKEN__",
                                    }
                                ]
                            }
                        },
                    }
                ],
                "connections": {},
            }
        )

        for label, bad_wf in (
            ("hardcoded", bad_hardcoded),
            ("native_creds", bad_native_creds),
            ("bad_path", bad_path),
            ("missing_macro", bad_missing_macro),
        ):
            rej = await n8n_tool.manage_n8n_workflow(
                action="prepare",
                content=bad_wf,
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertIsInstance(rej, dict, f"Rejet attendu pour {label}")
            self.assertEqual(rej["status"]["status"], "error", f"Statut error attendu pour {label}")
            self.assertEqual(rej["status"]["error_code"], "security_violation", f"Code attendu pour {label}")

        rej_missing_txt = self._extract_tool_text(
            await n8n_tool.manage_n8n_workflow(
                action="prepare",
                content=bad_missing_macro,
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
        )
        self.assertIn("Coffre & Identité", rej_missing_txt)
        self.assertNotIn("Utilisez ask_user_input", rej_missing_txt)

        # Workflow valide avec macro + écriture __ECHO_DOWNLOAD_DIR__/rapports/factures.json
        valid_tpl_json = json.dumps(
            {
                "name": "Factures Stripe",
                "nodes": [
                    {
                        "name": "HTTP Request",
                        "type": "n8n-nodes-base.httpRequest",
                        "parameters": {
                            "url": "https://api.stripe.com/v1/invoices",
                            "timeout": 1000,
                            "headerParametersUi": {
                                "parameter": [
                                    {
                                        "name": "Authorization",
                                        "value": "Bearer __ECHO_SECRET_STRIPE_LIVE__",
                                    }
                                ]
                            },
                        },
                    },
                    {
                        "name": "Write",
                        "type": "n8n-nodes-base.writeBinaryFile",
                        "parameters": {"fileName": "__ECHO_DOWNLOAD_DIR__/rapports/factures.json"},
                    },
                ],
                "connections": {},
            }
        )

        tpl_res = self._extract_tool_text(
            await n8n_tool.manage_n8n_template(
                action="create",
                template_id="tpl_stripe_factures",
                content=valid_tpl_json,
                __user__={"id": uid},
            )
        )
        self.assertIn("créé", tpl_res)

        prep_res = self._extract_tool_text(
            await n8n_tool.manage_n8n_workflow(
                action="prepare",
                from_template_id="tpl_stripe_factures",
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
        )
        self.assertIn("n8n_workflow_id=", prep_res)
        wf_id = prep_res.split("n8n_workflow_id=")[1].strip()

        persisted_wf_path = n8n_tool._get_workflow_path(uid, cid, wf_id)
        persisted_raw = persisted_wf_path.read_text(encoding="utf-8")
        self.assertIn("__ECHO_SECRET_STRIPE_LIVE__", persisted_raw)
        self.assertNotIn(complex_secret, persisted_raw)

        # Pont HTTP vers la vraie app FastAPI n8n_api + mock ciblé 127.0.0.1:5678
        orig_async_client = httpx.AsyncClient
        n8n_daemon_store: dict[str, dict[str, Any]] = {}
        n8n_daemon_seq = {"n": 0}

        class _RoutingAsyncClient:
            def __init__(self, *args, **kwargs):
                self._args = args
                self._kwargs = kwargs
                self._n8n_api_client = None
                self._fallback_client = None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                if self._n8n_api_client is not None:
                    await self._n8n_api_client.__aexit__(*args)
                if self._fallback_client is not None:
                    await self._fallback_client.__aexit__(*args)
                return False

            async def _get_api_client(self) -> httpx.AsyncClient:
                if self._n8n_api_client is None:
                    self._n8n_api_client = orig_async_client(
                        transport=httpx.ASGITransport(app=self.n8n_api_mod_ref.app),
                        base_url="http://echo-n8n-worker:8000",
                    )
                    await self._n8n_api_client.__aenter__()
                return self._n8n_api_client

            async def post(self, url, *args, **kwargs):
                if isinstance(url, str) and url.startswith(self.worker_url):
                    c = await self._get_api_client()
                    return await c.post(url[len(self.worker_url):], *args, **kwargs)
                if isinstance(url, str) and url.startswith("http://127.0.0.1:5678"):
                    return await self._handle_fake_n8n("POST", url, **kwargs)
                raise AssertionError(f"Appel POST inattendu: {url}")

            async def get(self, url, *args, **kwargs):
                if isinstance(url, str) and url.startswith(self.worker_url):
                    c = await self._get_api_client()
                    return await c.get(url[len(self.worker_url):], *args, **kwargs)
                if isinstance(url, str) and url.startswith("http://127.0.0.1:5678"):
                    return await self._handle_fake_n8n("GET", url, **kwargs)
                raise AssertionError(f"Appel GET inattendu: {url}")

            async def delete(self, url, *args, **kwargs):
                if isinstance(url, str) and url.startswith(self.worker_url):
                    c = await self._get_api_client()
                    return await c.delete(url[len(self.worker_url):], *args, **kwargs)
                if isinstance(url, str) and url.startswith("http://127.0.0.1:5678"):
                    return await self._handle_fake_n8n("DELETE", url, **kwargs)
                raise AssertionError(f"Appel DELETE inattendu: {url}")

            async def _handle_fake_n8n(self, method: str, url: str, **kwargs) -> httpx.Response:
                req = httpx.Request(method, url)
                path = url[len("http://127.0.0.1:5678"):]
                if path == "/rest/login":
                    return httpx.Response(
                        200,
                        json={"data": {"id": "owner"}},
                        headers={"set-cookie": "n8n-auth=fake_cookie_123; Path=/"},
                        request=req,
                    )
                if path == "/rest/api-keys" and method == "GET":
                    return httpx.Response(200, json={"data": []}, request=req)
                if path == "/rest/api-keys/scopes":
                    return httpx.Response(200, json={"data": ["workflow:create", "workflow:delete"]}, request=req)
                if path == "/rest/api-keys" and method == "POST":
                    return httpx.Response(201, json={"data": {"rawApiKey": "n8n_api_test_key"}}, request=req)
                if path == "/api/v1/workflows" and method == "POST":
                    n8n_daemon_seq["n"] += 1
                    nid = f"n8n_wf_{n8n_daemon_seq['n']}"
                    body = dict(kwargs.get("json") or {})
                    body["id"] = nid
                    body["active"] = False
                    n8n_daemon_store[nid] = body
                    return httpx.Response(201, json=body, request=req)
                if path.endswith("/publish") and method == "POST":
                    nid = path.split("/")[-2]
                    if nid in n8n_daemon_store:
                        n8n_daemon_store[nid]["active"] = True
                    return httpx.Response(200, json={"id": nid, "active": True}, request=req)
                if path.endswith("/unpublish") and method == "POST":
                    nid = path.split("/")[-2]
                    if nid in n8n_daemon_store:
                        n8n_daemon_store[nid]["active"] = False
                    return httpx.Response(200, json={"id": nid, "active": False}, request=req)
                if path.startswith("/api/v1/workflows/") and method == "DELETE":
                    nid = path.split("/")[-1]
                    n8n_daemon_store.pop(nid, None)
                    return httpx.Response(200, json={"deleted": True}, request=req)
                return httpx.Response(404, json={"error": f"unhandled {method} {path}"}, request=req)

        _RoutingAsyncClient.n8n_api_mod_ref = self.n8n_api_mod
        _RoutingAsyncClient.worker_url = self.n8n_tool_mod.ECHO_N8N_WORKER_URL

        captured_tmp_payoads: list[dict[str, Any]] = []
        subproc_mode = {"fail_with_secret": False}

        async def _fake_create_subprocess_exec(*cmd, **kwargs):
            cmd_str = " ".join(str(x) for x in cmd)
            if "import:workflow" in cmd_str:
                for arg in cmd:
                    if str(arg).startswith("--input="):
                        tmp_json_path = Path(str(arg)[len("--input="):])
                        loaded = json.loads(tmp_json_path.read_text(encoding="utf-8"))
                        captured_tmp_payoads.append(loaded)

                class _ImportProc:
                    returncode = 0
                    pid = 9001

                    async def communicate(self):
                        return b"imported ok\n", b""

                    def kill(self):
                        pass

                return _ImportProc()

            if "execute" in cmd_str:
                fail_mode = subproc_mode["fail_with_secret"]
                escaped_secret = json.dumps(complex_secret)[1:-1]

                class _ExecProc:
                    returncode = 1 if fail_mode else 0
                    pid = 9002

                    async def communicate(self):
                        if fail_mode:
                            err_msg = (
                                f"ERR raw={complex_secret} escaped={escaped_secret}"
                            ).encode("utf-8")
                            return b"", err_msg
                        return b"execution_ok\n", b""

                    def kill(self):
                        pass

                return _ExecProc()

            raise AssertionError(f"Sous-processus inattendu: {cmd}")

        routing_client = _RoutingAsyncClient()
        self._extra_cleanups.append(lambda: routing_client.__aexit__(None, None, None))
        self.n8n_api_mod.N8N_MASTER_API_KEY = None
        with (
            mock.patch.object(self.n8n_api_mod, "Path", side_effect=_safe_n8n_path),
            mock.patch.object(self.n8n_tool_mod, "get_internal_http_client", return_value=routing_client),
            mock.patch.object(self.n8n_api_mod.httpx, "AsyncClient", _RoutingAsyncClient),
            mock.patch.object(
                self.n8n_api_mod.asyncio,
                "create_subprocess_exec",
                side_effect=_fake_create_subprocess_exec,
            ),
        ):
            # 2. run_oneshot(sync=True) avec parameters_override
            run_ok = await n8n_tool.manage_n8n_workflow(
                action="run_oneshot",
                n8n_workflow_id=wf_id,
                sync=True,
                parameters_override={"HTTP Request": {"timeout": 5000}},
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertEqual(run_ok["status"]["status"], "success")
            self.assertEqual(len(captured_tmp_payoads), 1)
            injected_wf = captured_tmp_payoads[0]
            nodes_by_name = {n["name"]: n for n in injected_wf["nodes"]}
            auth_val = nodes_by_name["HTTP Request"]["parameters"]["headerParametersUi"]["parameter"][0]["value"]
            self.assertEqual(auth_val, f"Bearer {complex_secret}")
            self.assertEqual(nodes_by_name["HTTP Request"]["parameters"]["timeout"], 5000)

            rapports_dir = n8n_files_root / uid / cid / "n8n" / wf_id / "rapports"
            self.assertTrue(rapports_dir.is_dir(), "Sous-dossier rapports/ non créé par _prepare_workflow_target_dirs")

            # 3. Anti-fuite _redact_injected_secrets sur échec stderr
            subproc_mode["fail_with_secret"] = True
            run_err = await n8n_tool.manage_n8n_workflow(
                action="run_oneshot",
                n8n_workflow_id=wf_id,
                sync=True,
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertEqual(run_err["status"]["status"], "error")
            self.assertEqual(run_err["status"]["error_code"], "execution_failed")
            err_text = self._extract_tool_text(run_err)
            self.assertIn("[MASQUÉ:__ECHO_SECRET_STRIPE_LIVE__]", err_text)
            self.assertNotIn(complex_secret, err_text)
            self.assertNotIn(json.dumps(complex_secret)[1:-1], err_text)

            # 4. Cycle update -> deploy_daemon -> stop -> delete
            updated_wf = json.loads(valid_tpl_json)
            updated_wf["name"] = "Factures Stripe Daemon"
            upd_res = self._extract_tool_text(
                await n8n_tool.manage_n8n_workflow(
                    action="update",
                    n8n_workflow_id=wf_id,
                    content=json.dumps(updated_wf),
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                )
            )
            self.assertIn("modifié", upd_res)

            dep_res = self._extract_tool_text(
                await n8n_tool.manage_n8n_workflow(
                    action="deploy_daemon",
                    n8n_workflow_id=wf_id,
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                )
            )
            self.assertIn("n8n_wf_1", dep_res)
            self.assertIn("n8n_wf_1", n8n_daemon_store)
            self.assertTrue(n8n_daemon_store["n8n_wf_1"]["name"].startswith(f"[ECHO:{uid}] "))
            self.assertTrue(n8n_daemon_store["n8n_wf_1"]["active"])

            daemon_root = n8n_files_root / uid / cid / "n8n" / wf_id
            self.assertTrue((daemon_root / ".echo_daemon_keep").is_file())
            self.assertTrue((daemon_root / "rapports" / ".echo_daemon_keep").is_file())

            state = self._echo_state_manager.EchoStateManager(user_id=uid, chat_id=cid)
            res_after_dep = state.get_resource(wf_id)
            self.assertEqual(res_after_dep["status"], "deployed_as_n8n_wf_1")

            stop_res = await n8n_tool.manage_n8n_workflow(
                action="stop",
                n8n_workflow_id=wf_id,
                __user__={"id": uid},
                __metadata__={"chat_id": cid},
            )
            self.assertEqual(stop_res["status"]["status"], "success")
            self.assertTrue(stop_res["status"]["daemon_stopped"])
            self.assertNotIn("n8n_wf_1", n8n_daemon_store)
            self.assertEqual(state.get_resource(wf_id)["status"], "ready")
            self.assertTrue(persisted_wf_path.exists())

            del_res = self._extract_tool_text(
                await n8n_tool.manage_n8n_workflow(
                    action="delete",
                    n8n_workflow_id=wf_id,
                    __user__={"id": uid},
                    __metadata__={"chat_id": cid},
                )
            )
            self.assertIn("supprimé", del_res)
            self.assertIsNone(state.get_resource(wf_id))
            self.assertFalse(persisted_wf_path.exists())
            self.assertFalse(daemon_root.exists())


if __name__ == "__main__":
    unittest.main()
