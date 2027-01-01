# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Full ASGI Routes, Sovereign Mounts & Gate 2 Tests (Lot V7-10)
author: Wilfried BARNAVON
version: 7.0.0.4
description: Tests d'intégration réels echo_server (httpx.ASGITransport, WS TestClient, V6/EBKP1, AST).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.4: Lot V7-15 (fix(v7-smoke)) — Ajoute assertion GET /api/v1/calendars/events en ns dans test_03.
# 7.0.0.3: Lot V7-15 (fix(v7-contract)) — Renforce l'assertion avatar PNG réel (> 1000 octets) dans test_03.
# 7.0.0.2: Lot V7-14 (fix(v7-contract)) — Ajoute test_09_chat_windowed_payload et test_10_shared_chat_payload.
# 7.0.0.1: Lot V7-10 — Suite Porte #2 (403, chats/files/tools, 19 montages, WS v2, V6/EBKP1, AST).

from __future__ import annotations

import ast
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from _test_isolation import ModuleIsolationGuard
from starlette.testclient import TestClient

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
ECHO_SERVER_DIR = BACKEND_DIR / "echo_server"

_EXPECTED_ECHO_PREFIXES = (
    "/echo/v1/skills",
    "/api/v1/skills",
    "/echo/v1/meta-artifacts",
    "/echo/v1/wm",
    "/echo/v1/cognition",
    "/echo/v1/codex",
    "/echo/v1/vault",
    "/echo/v1/embeds",
    "/echo/v1/llm-auth",
    "/echo/v1/chats",
    "/echo/v1/terminals",
    "/echo/v1/channels",
    "/echo/v1/i18n",
    "/echo/v1/desktop",
    "/echo/v1/assets",
    "/echo/v1/admin/models",
    "/echo/v1/admin/telemetry",
    "/echo/v1/pricing",
    "/echo/v1/side-chat",
)

_EXPECTED_AUDIO_PATHS = (
    "/echo/v1/audio/transcriptions",
    "/echo/v1/audio/speech",
    "/echo/v1/audio/models",
    "/echo/v1/audio/tts/capabilities",
    "/echo/v1/audio/voices",
)

_SQLITE_EXEMPT_REL = frozenset({"echo/chat_windowing.py", "echo/routers/telemetry.py"})


def _collect_route_paths(routes: list[object], prefix: str = "") -> set[str]:
    """Collecte récursivement les chemins FastAPI (incl. _IncludedRouter FastAPI >= 0.170)."""
    collected: set[str] = set()
    for route in routes:
        orig_router = getattr(route, "original_router", None)
        inc_ctx = getattr(route, "include_context", None)
        if orig_router is not None and inc_ctx is not None:
            sub_prefix = prefix + str(getattr(inc_ctx, "prefix", "") or "")
            collected.update(_collect_route_paths(list(orig_router.routes), sub_prefix))
            continue
        sub_router = getattr(route, "router", None)
        if sub_router is not None and hasattr(sub_router, "routes"):
            sub_prefix = prefix + str(getattr(route, "prefix", "") or "")
            collected.update(_collect_route_paths(list(sub_router.routes), sub_prefix))
            continue
        sub_routes = getattr(route, "routes", None)
        if sub_routes is not None and not hasattr(route, "endpoint"):
            path = str(getattr(route, "path", "") or "")
            collected.update(_collect_route_paths(list(sub_routes), prefix + path))
            continue
        path = str(getattr(route, "path", "") or "")
        if path:
            collected.add(prefix + path if (prefix and not path.startswith(prefix)) else path)
    return collected


class TestV7EchoServerRoutes(unittest.IsolatedAsyncioTestCase):
    """Tests d'intégration sans mock de la surface REST/WS complète echo_server (Porte #2)."""

    def setUp(self) -> None:
        self._guard = ModuleIsolationGuard()
        self._guard.snapshot()
        self._tmp = tempfile.TemporaryDirectory(prefix="echo_v7_10_")
        self.tmp_root = Path(self._tmp.name)
        self.data_dir = self.tmp_root / "data"
        self.users_dir = self.data_dir / "users"
        self.uploads_dir = self.data_dir / "uploads"
        self.tmp_uploads = self.data_dir / ".tmp_uploads"
        self.static_dir = self.tmp_root / "static"
        self.build_dir = self.tmp_root / "build"
        for d in (self.users_dir, self.uploads_dir, self.tmp_uploads, self.static_dir, self.build_dir):
            d.mkdir(parents=True, exist_ok=True)
        (self.static_dir / "favicon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.static_dir / "user.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.build_dir / "index.html").write_text("<html><body>ECHO V7</body></html>", encoding="utf-8")
        self.db_path = str(self.data_dir / "webui.db")

        self._env_patch = patch.dict(
            os.environ,
            {
                "ENV": "dev",
                "DATA_DIR": str(self.data_dir),
                "ECHO_DATA_DIR": str(self.data_dir),
                "ECHO_WEBUI_DB_PATH": self.db_path,
                "ECHO_USERS_ROOT": str(self.users_dir),
                "TMPDIR": str(self.tmp_uploads),
                "ECHO_PLUGIN_ROOT": str(self.tmp_root / "plugins"),
                "WEBUI_AUTH": "true",
                "WEBUI_SECRET_KEY": "echo-v7-10-test-secret-key-32-bytes!",
                "WEBUI_AUTH_TRUSTED_EMAIL_HEADER": "",
                "ECHO_SSO_SECRET": "",
                "ECHO_MAX_USERS": "0",
                "ENABLE_MFA": "false",
                "ENABLE_OTEL": "false",
                "ENABLE_ADMIN_EXPORT": "true",
                "ENABLE_COMPRESSION_MIDDLEWARE": "false",
                "ECHO_DISABLE_SCHEDULER": "true",
                "ECHO_EMBEDDING_WS_URL": "ws://127.0.0.1:1/ws/edge-embed",
            },
            clear=False,
        )
        self._env_patch.start()

        for mod_name in list(sys.modules):
            if mod_name == "echo_server" or mod_name.startswith("echo_server."):
                sys.modules.pop(mod_name, None)

        for p_str in (str(BACKEND_DIR), str(LIBS_DIR)):
            if p_str not in sys.path:
                sys.path.insert(0, p_str)

        import echo_constants
        import echo_host_store
        import echo_paths
        from echo_server import env as server_env
        from echo_server.app import create_app, register_core_host_runtime
        from echo_server.auth import clear_revoked_jti_cache
        from echo_server.config import initialize_runtime_config
        from echo_server.echo import storage as echo_storage

        self._orig_paths = (
            echo_constants.ECHO_USERS_ROOT,
            echo_paths.ECHO_USERS_ROOT,
            echo_storage.UPLOAD_DIR,
            server_env.DATA_DIR,
            server_env.STATIC_DIR,
            server_env.FRONTEND_BUILD_DIR,
        )
        echo_constants.ECHO_USERS_ROOT = str(self.users_dir)
        echo_paths.ECHO_USERS_ROOT = str(self.users_dir)
        echo_storage.UPLOAD_DIR = str(self.uploads_dir)
        server_env.DATA_DIR = self.data_dir
        server_env.STATIC_DIR = self.static_dir
        server_env.FRONTEND_BUILD_DIR = self.build_dir

        self.echo_constants = echo_constants
        self.echo_paths = echo_paths
        self.echo_host_store = echo_host_store
        self.echo_storage = echo_storage
        self.server_env = server_env
        clear_revoked_jti_cache()

        echo_host_store.ensure_webui_db_schema(self.db_path)
        self.app = create_app(static_dir=self.static_dir, frontend_dir=self.build_dir)
        self._init_runtime_cfg = initialize_runtime_config
        self._register_host_runtime = register_core_host_runtime

    def tearDown(self) -> None:
        (
            self.echo_constants.ECHO_USERS_ROOT,
            self.echo_paths.ECHO_USERS_ROOT,
            self.echo_storage.UPLOAD_DIR,
            self.server_env.DATA_DIR,
            self.server_env.STATIC_DIR,
            self.server_env.FRONTEND_BUILD_DIR,
        ) = self._orig_paths
        self.echo_host_store.reset_host_runtime()
        self._env_patch.stop()
        self._guard.restore()
        self._tmp.cleanup()

    async def _boot_client(self) -> httpx.AsyncClient:
        await self._init_runtime_cfg(self.app)
        self._register_host_runtime(self.app)
        self.app.state.startup_complete = True
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        )

    async def _signup(self, client: httpx.AsyncClient, email: str, name: str = "User") -> tuple[str, dict[str, str]]:
        resp = await client.post(
            "/api/v1/auths/signup",
            json={"name": name, "email": email, "password": "StrongPassword!123"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        return data["id"], {"Authorization": f"Bearer {data['token']}"}

    async def test_01_functions_twelve_403_locks_and_ten_active_routes(self) -> None:
        async with await self._boot_client() as client:
            admin_id, hdr = await self._signup(client, "admin@echo.local", "Admin")
            await self.echo_host_store.HostFunctions.insert_new_function(
                admin_id,
                "filter",
                {"id": "fn_test", "name": "Fn Test", "type": "filter", "content": "", "meta": {"description": "d"}},
            )
            locked_cases = [
                ("POST", "/api/v1/functions/load/url", {"url": "https://example.com/a.py"}),
                ("POST", "/api/v1/functions/sync", {"functions": []}),
                ("POST", "/api/v1/functions/create", {"id": "x", "name": "x", "content": "", "meta": {}}),
                ("POST", "/api/v1/functions/id/fn_test/toggle", None),
                ("POST", "/api/v1/functions/id/fn_test/toggle/global", None),
                ("POST", "/api/v1/functions/id/fn_test/update", {"name": "y"}),
                ("DELETE", "/api/v1/functions/id/fn_test/delete", None),
                ("GET", "/api/v1/functions/id/fn_test/history", None),
                ("GET", "/api/v1/functions/id/fn_test/history/diff", None),
                ("GET", "/api/v1/functions/id/fn_test/history/h1", None),
                ("DELETE", "/api/v1/functions/id/fn_test/history/h1", None),
                ("POST", "/api/v1/functions/id/fn_test/update/version", {"version_id": "h1"}),
            ]
            for method, path, body in locked_cases:
                r = await client.request(method, path, json=body, headers=hdr)
                self.assertEqual(r.status_code, 403, f"{method} {path} -> {r.status_code} {r.text}")

            for path in (
                "/api/v1/functions/",
                "/api/v1/functions/list",
                "/api/v1/functions/export",
                "/api/v1/functions/id/fn_test",
                "/api/v1/functions/id/fn_test/valves",
                "/api/v1/functions/id/fn_test/valves/spec",
                "/api/v1/functions/id/fn_test/valves/user",
                "/api/v1/functions/id/fn_test/valves/user/spec",
            ):
                r = await client.get(path, headers=hdr)
                self.assertEqual(r.status_code, 200, f"GET {path} -> {r.status_code} {r.text}")

    async def test_02_chats_params_view_1mib_unarchive_and_folders_403(self) -> None:
        async with await self._boot_client() as client:
            admin_id, admin_hdr = await self._signup(client, "owner@echo.local", "Owner")
            user_id, user_hdr = await self._signup(client, "member@echo.local", "Member")

            r_new = await client.post(
                "/api/v1/chats/new",
                json={"chat": {"title": "Test Chat", "messages": []}},
                headers=admin_hdr,
            )
            self.assertEqual(r_new.status_code, 200, r_new.text)
            cid = r_new.json()["id"]

            r_params = await client.patch(
                f"/api/v1/chats/{cid}/params",
                json={"tool_approval_mode": "ask", "evil_key": "ignored"},
                headers=admin_hdr,
            )
            self.assertEqual(r_params.status_code, 200, r_params.text)
            r_get = await client.get(f"/api/v1/chats/{cid}", headers=admin_hdr)
            chat_obj = r_get.json().get("chat") or {}
            params = chat_obj.get("params") or {}
            self.assertEqual(params.get("tool_approval_mode"), "ask")
            self.assertNotIn("evil_key", params)

            valid_view = {
                "schemaVersion": 1,
                "selectedTerminalId": None,
                "panels": {
                    "tabs": [],
                    "groups": [{"id": "g1", "tabIds": [], "activeId": ""}],
                    "history": [],
                    "activeGroupId": "g1",
                    "activeId": "",
                    "layout": {"type": "group", "groupId": "g1"},
                },
            }
            r_view_ok = await client.post(
                f"/api/v1/chats/{cid}/view",
                json=valid_view,
                headers=admin_hdr,
            )
            self.assertEqual(r_view_ok.status_code, 200, r_view_ok.text)
            huge_state = {**valid_view, "pad": "x" * (1024 * 1024 + 128)}
            r_view_big = await client.post(f"/api/v1/chats/{cid}/view", json=huge_state, headers=admin_hdr)
            self.assertEqual(r_view_big.status_code, 413, r_view_big.text)

            r_unarch = await client.post("/api/v1/chats/unarchive/all", headers=admin_hdr)
            self.assertEqual(r_unarch.status_code, 200, r_unarch.text)

            r_clone = await client.post(f"/api/v1/chats/{cid}/clone", json={"title": "Cloned"}, headers=admin_hdr)
            self.assertEqual(r_clone.status_code, 200, r_clone.text)

            r_fold = await client.post("/api/v1/folders/", json={"name": "OwnerFolder"}, headers=admin_hdr)
            self.assertEqual(r_fold.status_code, 200, r_fold.text)
            fid = r_fold.json()["id"]
            r_deny = await client.post(
                f"/api/v1/folders/{fid}/access/update",
                json={"access_grants": [], "share_mode": "read"},
                headers=user_hdr,
            )
            self.assertEqual(r_deny.status_code, 403, r_deny.text)

            # Cleanup chat & folder
            self.assertEqual((await client.delete(f"/api/v1/chats/{cid}", headers=admin_hdr)).status_code, 200)
            self.assertEqual((await client.delete(f"/api/v1/folders/{fid}", headers=admin_hdr)).status_code, 200)
            self.assertTrue(admin_id != user_id)

    async def test_03_workspace_routers_search_tasks_notifications_and_db_backup(self) -> None:
        async with await self._boot_client() as client:
            admin_id, hdr = await self._signup(client, "ops@echo.local", "Ops")

            r_up = await client.post(
                "/api/v1/files/",
                files={"file": ("note.txt", b"hello v7 file", "text/plain")},
                headers=hdr,
            )
            self.assertEqual(r_up.status_code, 200, r_up.text)
            file_id = r_up.json()["id"]
            self.assertEqual((await client.get(f"/api/v1/files/{file_id}", headers=hdr)).status_code, 200)

            r_tool_bad = await client.post(
                "/api/v1/tools/create",
                json={
                    "id": "bad_tool",
                    "name": "Bad",
                    "content": "class Tools:\n    pass\n",
                    "meta": {"profile_image_url": "/api/v1/files/nonexistent/content"},
                },
                headers=hdr,
            )
            self.assertIn(r_tool_bad.status_code, (400, 403, 404), r_tool_bad.text)

            r_notif = await client.get("/api/v1/notifications/inbox", headers=hdr)
            self.assertEqual(r_notif.status_code, 200, r_notif.text)
            r_cnt = await client.get("/api/v1/notifications/inbox/count", headers=hdr)
            self.assertEqual(r_cnt.status_code, 200, r_cnt.text)

            r_search = await client.get("/api/v1/search?q=hello", headers=hdr)
            self.assertEqual(r_search.status_code, 200, r_search.text)

            r_tcfg = await client.get("/api/v1/tasks/config", headers=hdr)
            self.assertEqual(r_tcfg.status_code, 200, r_tcfg.text)

            r_mimg = await client.get("/api/v1/models/model/profile/image?id=unknown", headers=hdr)
            self.assertIn(r_mimg.status_code, (200, 302, 307), r_mimg.status_code)

            r_uset = await client.get("/api/v1/users/user/settings", headers=hdr)
            self.assertEqual(r_uset.status_code, 200, r_uset.text)
            self.assertIsInstance(r_uset.json(), dict)

            r_uimg = await client.get(f"/api/v1/users/{admin_id}/profile/image")
            self.assertEqual(r_uimg.status_code, 200, r_uimg.text)
            self.assertEqual(r_uimg.headers.get("content-type"), "image/png")
            self.assertTrue(r_uimg.content.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertGreater(len(r_uimg.content), 1000)

            r_cal = await client.post(
                "/api/v1/calendars/create",
                json={"name": "Test Cal", "color": "#4f46e5"},
                headers=hdr,
            )
            self.assertEqual(r_cal.status_code, 200, r_cal.text)
            r_evts = await client.get(
                "/api/v1/calendars/events?start=1700000000000000000&end=1800000000000000000",
                headers=hdr,
            )
            self.assertEqual(r_evts.status_code, 200, r_evts.text)
            self.assertIsInstance(r_evts.json(), list)

            r_db = await client.get("/api/v1/utils/db/download", headers=hdr)
            self.assertEqual(r_db.status_code, 200, r_db.text)
            self.assertTrue(r_db.content.startswith(b"SQLite format 3\x00"))
            self.assertTrue(admin_id)

    async def test_04_sovereign_mounts_echo_audio_and_smoke_http(self) -> None:
        route_paths = _collect_route_paths(list(self.app.routes))
        for prefix in _EXPECTED_ECHO_PREFIXES:
            matched = any(p == prefix or p.startswith(prefix + "/") for p in route_paths)
            self.assertTrue(matched, f"Missing mount prefix: {prefix}")
        for apath in _EXPECTED_AUDIO_PATHS:
            self.assertIn(apath, route_paths, f"Missing echo_audio route: {apath}")
        self.assertIn("/ws/edge-embed", route_paths)

        async with await self._boot_client() as client:
            r_i18n = await client.get("/echo/v1/i18n/fr")
            self.assertEqual(r_i18n.status_code, 200, r_i18n.text)
            r_price = await client.get("/echo/v1/pricing")
            self.assertIn(r_price.status_code, (200, 401), r_price.text)
            r_wm_cmd = await client.get("/echo/v1/wm/commands")
            self.assertIn(r_wm_cmd.status_code, (200, 401), r_wm_cmd.text)

    def test_05_websocket_wm_v2_and_lan_edge_embed_relay(self) -> None:
        with TestClient(self.app) as tc:
            r_up = tc.post(
                "/api/v1/auths/signup",
                json={"name": "WSUser", "email": "ws@echo.local", "password": "StrongPassword!123"},
            )
            self.assertEqual(r_up.status_code, 200, r_up.text)
            token = r_up.json()["token"]

            with tc.websocket_connect("/echo/v1/wm/ws") as ws:
                ws.send_json({"type": "auth", "token": token, "client_id": "cid-v7-10"})
                connected = ws.receive_json()
                self.assertEqual(connected.get("type"), "wm_connected")
                self.assertEqual(connected.get("protocol_version"), 2)

            with tc.websocket_connect("/ws/edge-embed?client_id=test") as ws:
                msg = ws.receive()
                self.assertEqual(msg["type"], "websocket.close")

    async def test_06_v6_ebkp1_legacy_fixture_non_destructive(self) -> None:
        legacy_db = self.data_dir / "legacy_v6.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.execute('CREATE TABLE "group" (id TEXT PRIMARY KEY, name TEXT)')
        conn.execute('INSERT INTO "group" (id, name) VALUES (\'g1\', \'LegacyGroup\')')
        conn.execute("CREATE TABLE comment (id TEXT PRIMARY KEY, body TEXT)")
        conn.execute("CREATE TABLE knowledge_file (id TEXT PRIMARY KEY, path TEXT)")
        conn.commit()
        conn.close()

        self.echo_host_store.ensure_webui_db_schema(str(legacy_db))
        conn = sqlite3.connect(str(legacy_db))
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        row = conn.execute('SELECT name FROM "group" WHERE id=\'g1\'').fetchone()
        conn.close()
        for legacy_tbl in ("group", "comment", "knowledge_file"):
            self.assertIn(legacy_tbl, tables)
        self.assertEqual(row[0], "LegacyGroup")

        with patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": str(legacy_db)}):
            admin_id, _ = await self.echo_host_store.HostUsers.has_users(), None
            legacy_chat = {
                "title": "Pre-006 Chat",
                "history": {"messages": {"m1": {"id": "m1", "role": "user", "content": "Legacy msg"}}},
            }
            created = await self.echo_host_store.HostChats.insert_new_chat("u-legacy", {"title": "Pre-006 Chat"})
            self.assertIsNotNone(created)
            await self.echo_host_store.HostChats.update_chat_by_id(created.id, legacy_chat)
            fetched = await self.echo_host_store.HostChats.get_chat_by_id(created.id)
            self.assertIsNotNone(fetched)
            raw_hist = fetched.chat if isinstance(fetched.chat, dict) else json.loads(str(fetched.chat))
            self.assertIn("m1", raw_hist.get("history", {}).get("messages", {}))
            self.assertFalse(admin_id)

    def test_07_ast_zero_open_webui_and_scoped_sqlite3(self) -> None:
        owui_violations: list[str] = []
        sqlite_violations: list[str] = []
        for pyf in sorted(ECHO_SERVER_DIR.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            rel = pyf.relative_to(ECHO_SERVER_DIR).as_posix()
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for mod in names:
                    root = mod.split(".")[0]
                    if root == "open_webui":
                        owui_violations.append(f"{rel}:{node.lineno}:{mod}")
                    if root == "sqlite3" and rel not in _SQLITE_EXEMPT_REL:
                        sqlite_violations.append(f"{rel}:{node.lineno}:{mod}")
        self.assertEqual(owui_violations, [])
        self.assertEqual(sqlite_violations, [])

    async def test_08_chat_pinned_archived_folder_sql_persistence(self) -> None:
        async with await self._boot_client() as client:
            _, hdr = await self._signup(client, "sqlflags@echo.local", "SqlFlags")
            r_chat = await client.post(
                "/api/v1/chats/new",
                json={"chat": {"title": "SQL Flag Chat", "history": {"messages": {}}}},
                headers=hdr,
            )
            self.assertEqual(r_chat.status_code, 200, r_chat.text)
            cid = r_chat.json()["id"]

            # Pin / Unpin SQL persistence
            self.assertEqual((await client.post(f"/api/v1/chats/{cid}/pin", headers=hdr)).status_code, 200)
            self.assertTrue((await client.get(f"/api/v1/chats/{cid}/pinned", headers=hdr)).json())
            pinned_ids = [c["id"] for c in (await client.get("/api/v1/chats/pinned", headers=hdr)).json()]
            self.assertIn(cid, pinned_ids)
            default_ids = [c["id"] for c in (await client.get("/api/v1/chats/", headers=hdr)).json()]
            self.assertNotIn(cid, default_ids)
            self.assertEqual((await client.post(f"/api/v1/chats/{cid}/pin", headers=hdr)).status_code, 200)
            self.assertFalse((await client.get(f"/api/v1/chats/{cid}/pinned", headers=hdr)).json())
            pinned_ids_after = [c["id"] for c in (await client.get("/api/v1/chats/pinned", headers=hdr)).json()]
            self.assertNotIn(cid, pinned_ids_after)

            # Archive / Unarchive all SQL persistence
            self.assertEqual((await client.post(f"/api/v1/chats/{cid}/archive", headers=hdr)).status_code, 200)
            archived_ids = [c["id"] for c in (await client.get("/api/v1/chats/archived", headers=hdr)).json()]
            self.assertIn(cid, archived_ids)
            self.assertEqual((await client.get("/api/v1/chats/archived/count", headers=hdr)).json(), 1)
            default_ids_arch = [c["id"] for c in (await client.get("/api/v1/chats/", headers=hdr)).json()]
            self.assertNotIn(cid, default_ids_arch)
            self.assertEqual((await client.post("/api/v1/chats/unarchive/all", headers=hdr)).status_code, 200)
            self.assertEqual((await client.get("/api/v1/chats/archived/count", headers=hdr)).json(), 0)

            # Folder attach / detach SQL persistence
            r_folder = await client.post("/api/v1/folders/", json={"name": "SQLFolder"}, headers=hdr)
            self.assertEqual(r_folder.status_code, 200, r_folder.text)
            fid = r_folder.json()["id"]
            r_move = await client.post(f"/api/v1/chats/{cid}/folder", json={"folder_id": fid}, headers=hdr)
            self.assertEqual(r_move.status_code, 200, r_move.text)
            folder_chat_ids = [c["id"] for c in (await client.get(f"/api/v1/chats/folder/{fid}", headers=hdr)).json()]
            self.assertIn(cid, folder_chat_ids)
            self.assertEqual(
                (await client.post(f"/api/v1/chats/{cid}/folder", json={"folder_id": None}, headers=hdr)).status_code,
                200,
            )
            folder_chat_ids_after = [
                c["id"] for c in (await client.get(f"/api/v1/chats/folder/{fid}", headers=hdr)).json()
            ]
            self.assertNotIn(cid, folder_chat_ids_after)

    async def test_09_chat_windowed_payload(self) -> None:
        async with await self._boot_client() as client:
            _, hdr = await self._signup(client, "windowed@echo.local", "Windowed")
            messages: dict[str, dict[str, object]] = {}
            prev_id: str | None = None
            for i in range(1, 96):
                mid = f"m-{i:03d}"
                next_id = f"m-{i + 1:03d}" if i < 95 else None
                messages[mid] = {
                    "id": mid,
                    "parentId": prev_id,
                    "childrenIds": [next_id] if next_id else [],
                    "role": "user" if i % 2 == 1 else "assistant",
                    "content": f"Message {i}",
                    "done": True,
                    "timestamp": 1700000000 + i,
                }
                prev_id = mid

            r_new = await client.post(
                "/api/v1/chats/new",
                json={
                    "chat": {
                        "title": "Long Windowed Chat",
                        "history": {"currentId": "m-095", "messages": messages},
                    }
                },
                headers=hdr,
            )
            self.assertEqual(r_new.status_code, 200, r_new.text)
            cid = r_new.json()["id"]

            r_win = await client.get(f"/api/v1/chats/{cid}?windowed=true", headers=hdr)
            self.assertEqual(r_win.status_code, 200, r_win.text)
            payload = r_win.json()
            meta = payload.get("window_meta") or {}
            self.assertTrue(meta.get("windowed"))
            self.assertTrue(meta.get("has_older"))
            loaded = ((payload.get("chat") or {}).get("history") or {}).get("messages") or {}
            self.assertEqual(len(loaded), 80)
            self.assertIn("tree_index", payload)
            oldest = meta.get("oldest_loaded_id")
            self.assertTrue(oldest)

            r_slice = await client.get(f"/echo/v1/chats/{cid}/window?before_id={oldest}", headers=hdr)
            self.assertEqual(r_slice.status_code, 200, r_slice.text)
            slice_msgs = r_slice.json().get("messages") or {}
            self.assertEqual(len(slice_msgs), 15)

            r_details = await client.post(
                f"/echo/v1/chats/{cid}/messages/details",
                json={"message_ids": ["m-001", "m-095"]},
                headers=hdr,
            )
            self.assertEqual(r_details.status_code, 200, r_details.text)
            self.assertIn("messages", r_details.json())

    async def test_10_shared_chat_payload(self) -> None:
        async with await self._boot_client() as client:
            _, hdr = await self._signup(client, "sharer@echo.local", "Sharer")
            r_new = await client.post(
                "/api/v1/chats/new",
                json={
                    "chat": {
                        "title": "Shared Chat",
                        "history": {
                            "currentId": "sm-1",
                            "messages": {
                                "sm-1": {
                                    "id": "sm-1",
                                    "parentId": None,
                                    "childrenIds": [],
                                    "role": "user",
                                    "content": "Bonjour partage",
                                    "done": True,
                                }
                            },
                        },
                    }
                },
                headers=hdr,
            )
            self.assertEqual(r_new.status_code, 200, r_new.text)
            cid = r_new.json()["id"]

            r_share = await client.post(
                f"/api/v1/chats/{cid}/share",
                json={"share_mode": "continue"},
                headers=hdr,
            )
            self.assertEqual(r_share.status_code, 200, r_share.text)
            share_id = r_share.json()["id"]

            r_get = await client.get(f"/api/v1/chats/share/{share_id}", headers=hdr)
            self.assertEqual(r_get.status_code, 200, r_get.text)
            shared_payload = r_get.json()
            chat_inner = shared_payload.get("chat") or {}
            self.assertEqual(chat_inner.get("share_mode"), "continue")
            self.assertIn("sm-1", (chat_inner.get("history") or {}).get("messages") or {})


if __name__ == "__main__":
    unittest.main()
