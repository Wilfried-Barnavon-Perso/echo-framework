# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 Core ASGI Server Integration Tests (Lot V7-09)
author: Wilfried BARNAVON
version: 7.0.0.1
description: Tests d'intégration réels sans mock (httpx.ASGITransport + SQLite WAL) du noyau echo_server.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création des 11 scénarios réels (sondes, statiques, LAN, SSO, JWT, quota, 8×403, PKCE, MFA, users, storage, AST).

from __future__ import annotations

import ast
import base64
import hashlib
import io
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pyotp
from _test_isolation import ModuleIsolationGuard

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
ECHO_SERVER_DIR = BACKEND_DIR / "echo_server"

_FORBIDDEN_IMPORTS = frozenset(
    {"open_webui", "sqlalchemy", "alembic", "redis", "starsessions", "aiosqlite"}
)
_SQLITE_EXEMPT_REL = frozenset({"echo/chat_windowing.py", "echo/routers/telemetry.py"})


def _pkce_pair() -> tuple[str, str]:
    verifier = "echo-v7-pkce-verifier-0123456789abcdef-0123456789abcdef"
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class TestV7EchoServerCore(unittest.IsolatedAsyncioTestCase):
    """Tests d'intégration sans mock du noyau ASGI echo_server sur SQLite WAL réel."""

    def setUp(self) -> None:
        self._guard = ModuleIsolationGuard()
        self._guard.snapshot()
        self._tmp = tempfile.TemporaryDirectory(prefix="echo_v7_09_")
        self.tmp_root = Path(self._tmp.name)
        self.data_dir = self.tmp_root / "data"
        self.users_dir = self.data_dir / "users"
        self.uploads_dir = self.data_dir / "uploads"
        self.tmp_uploads = self.data_dir / ".tmp_uploads"
        self.build_dir = self.tmp_root / "build"
        self.static_dir = self.tmp_root / "static"
        for d in (self.users_dir, self.uploads_dir, self.tmp_uploads, self.build_dir / "_app", self.static_dir):
            d.mkdir(parents=True, exist_ok=True)
        (self.build_dir / "index.html").write_text("<html><body>ECHO V7</body></html>", encoding="utf-8")
        (self.build_dir / "service-worker.js").write_text("// sw", encoding="utf-8")
        (self.build_dir / "_app" / "version.json").write_text('{"version":"7.0.0.1"}', encoding="utf-8")
        (self.static_dir / "user.png").write_bytes(b"\x89PNG\r\n\x1a\n")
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
                "WEBUI_SECRET_KEY": "echo-v7-09-test-secret-key-32-bytes!",
                "WEBUI_AUTH_TRUSTED_EMAIL_HEADER": "",
                "ECHO_SSO_SECRET": "",
                "ECHO_MAX_USERS": "0",
                "ENABLE_MFA": "false",
                "ENABLE_OTEL": "false",
                "ENABLE_COMPRESSION_MIDDLEWARE": "false",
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

    async def test_01_probes_version_config_and_spa_static(self) -> None:
        async with await self._boot_client() as client:
            r_get = await client.get("/health")
            r_head = await client.head("/health")
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(r_get.json(), {"status": True})
            self.assertEqual(r_head.status_code, 200)

            r_ready = await client.get("/ready")
            r_db = await client.get("/health/db")
            self.assertEqual(r_ready.status_code, 200)
            self.assertEqual(r_db.status_code, 200)

            r_ver = await client.get("/api/version")
            self.assertEqual(r_ver.status_code, 200)
            ver = r_ver.json()
            self.assertEqual(ver["version"], self.server_env.UI_VERSION)
            self.assertEqual(ver["ui_version"], self.server_env.UI_VERSION)

            r_cfg = await client.get("/api/config")
            self.assertEqual(r_cfg.status_code, 200)
            features = r_cfg.json()["features"]
            for flag in (
                "tether",
                "enable_comments",
                "enable_user_webhooks",
                "enable_image_generation",
                "enable_code_execution",
            ):
                self.assertFalse(features[flag], flag)

            r_sw = await client.get("/service-worker.js")
            self.assertEqual(r_sw.status_code, 200)
            self.assertIn("no-store", r_sw.headers.get("cache-control", ""))

            r_vjson = await client.get("/_app/version.json")
            self.assertEqual(r_vjson.status_code, 200)
            self.assertIn("no-store", r_vjson.headers.get("cache-control", ""))

            r_missing_js = await client.get("/_app/missing-chunk.js")
            self.assertEqual(r_missing_js.status_code, 404)

    async def test_02_lan_signup_signin_signout_and_empty_signout(self) -> None:
        async with await self._boot_client() as client:
            r_empty = await client.post("/api/v1/auths/signout")
            self.assertEqual(r_empty.status_code, 200)
            self.assertEqual(r_empty.json(), {"status": True})

            r_up = await client.post(
                "/api/v1/auths/signup",
                json={"name": "Admin", "email": "admin@echo.local", "password": "StrongPassword!123"},
            )
            self.assertEqual(r_up.status_code, 200, r_up.text)
            self.assertEqual(r_up.json()["role"], "admin")

            r_in = await client.post(
                "/api/v1/auths/signin",
                json={"email": "admin@echo.local", "password": "StrongPassword!123"},
            )
            self.assertEqual(r_in.status_code, 200, r_in.text)
            tok = r_in.json()["token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            r_me = await client.get("/api/v1/auths/", headers=hdr)
            self.assertEqual(r_me.status_code, 200)
            self.assertEqual(r_me.json()["email"], "admin@echo.local")

            r_out = await client.post("/api/v1/auths/signout", headers=hdr)
            self.assertEqual(r_out.status_code, 200)
            self.assertEqual(r_out.json(), {"status": True})

            r_after = await client.get("/api/v1/auths/", headers=hdr)
            self.assertEqual(r_after.status_code, 401)

    async def test_03_sso_forward_auth_hmac_secret(self) -> None:
        with patch.dict(
            os.environ,
            {"WEBUI_AUTH_TRUSTED_EMAIL_HEADER": "X-Webui-User", "ECHO_SSO_SECRET": "top-secret-hmac"},
        ):
            async with await self._boot_client() as client:
                r_bad = await client.post(
                    "/api/v1/auths/signin",
                    headers={"X-Webui-User": "alice@echo.local"},
                )
                self.assertEqual(r_bad.status_code, 401)

                r_wrong = await client.post(
                    "/api/v1/auths/signin",
                    headers={"X-Webui-User": "alice@echo.local", "X-Echo-Sso-Secret": "wrong"},
                )
                self.assertEqual(r_wrong.status_code, 401)

                r_ok = await client.post(
                    "/api/v1/auths/signin",
                    headers={
                        "X-Webui-User": "alice@echo.local",
                        "X-Webui-Name": "Alice",
                        "X-Webui-Gender": "F",
                        "X-Echo-Sso-Secret": "top-secret-hmac",
                    },
                )
                self.assertEqual(r_ok.status_code, 200, r_ok.text)
                self.assertEqual(r_ok.json()["gender"], "F")

    async def test_04_jwt_token_types_and_session_stamp(self) -> None:
        from echo_server.auth import create_token, is_valid_token

        await self._boot_client()
        user = await self.echo_host_store.HostAuths.insert_new_auth(
            email="jwt@echo.local",
            password=self.echo_host_store.hash_password("ValidPass!123"),
            name="JWT User",
            role="user",
        )
        auth_rec = await self.echo_host_store.HostAuths.get_auth_by_id(str(user.id))
        for typ in ("session", "automation", "subagent", "delegated_chat"):
            tok = create_token(
                {"id": str(user.id), "session_stamp": auth_rec.session_stamp},
                expires_delta=timedelta(minutes=5),
                token_type=typ,
            )
            self.assertTrue(await is_valid_token(tok), typ)

        bad_typ = create_token(
            {"id": str(user.id), "session_stamp": auth_rec.session_stamp},
            expires_delta=timedelta(minutes=5),
            token_type="unknown_type",
        )
        self.assertFalse(await is_valid_token(bad_typ))

        valid_tok = create_token(
            {"id": str(user.id), "session_stamp": auth_rec.session_stamp},
            expires_delta=timedelta(minutes=5),
            token_type="session",
        )
        await self.echo_host_store.HostAuths.revoke_sessions_by_user_id(str(user.id))
        self.assertFalse(await is_valid_token(valid_tok))

    async def test_05_echo_max_users_unlimited_and_cap_excludes_eval_tmp(self) -> None:
        async with await self._boot_client() as client:
            for idx in range(52):
                r = await client.post(
                    "/api/v1/auths/signup",
                    json={"name": f"U{idx}", "email": f"u{idx}@echo.local", "password": "StrongPassword!123"},
                )
                self.assertEqual(r.status_code, 200, f"idx={idx}: {r.text}")

        # Cap=2 sur une base fraîche : eval_tmp_* ne consomme pas le quota
        await self.echo_host_store.HostUsers.insert_new_user(
            id="eval_tmp_001", name="Eval", email="eval@echo.local", role="user"
        )
        with patch.dict(os.environ, {"ECHO_MAX_USERS": "2"}):
            from echo_server.auth import ensure_echo_user_cap

            with self.assertRaises(Exception):
                await ensure_echo_user_cap()

        # Nouvelle base isolée avec 1 compte réel + 2 eval_tmp_* -> quota 2 autorisé
        sub_db = str(self.data_dir / "cap_webui.db")
        with patch.dict(os.environ, {"ECHO_WEBUI_DB_PATH": sub_db, "ECHO_MAX_USERS": "2"}):
            self.echo_host_store.ensure_webui_db_schema(sub_db)
            await self.echo_host_store.HostUsers.insert_new_user(
                id="eval_tmp_a", name="Eval A", email="evala@echo.local", role="user"
            )
            await self.echo_host_store.HostUsers.insert_new_user(
                id="eval_tmp_b", name="Eval B", email="evalb@echo.local", role="user"
            )
            await self.echo_host_store.HostUsers.insert_new_user(
                id="real_1", name="Real 1", email="r1@echo.local", role="admin"
            )
            from echo_server.auth import ensure_echo_user_cap

            await ensure_echo_user_cap()
            await self.echo_host_store.HostUsers.insert_new_user(
                id="real_2", name="Real 2", email="r2@echo.local", role="user"
            )
            with self.assertRaises(Exception):
                await ensure_echo_user_cap()

    async def test_06_eight_auth_routes_locked_403(self) -> None:
        async with await self._boot_client() as client:
            r_up = await client.post(
                "/api/v1/auths/signup",
                json={"name": "Admin", "email": "lock@echo.local", "password": "StrongPassword!123"},
            )
            hdr = {"Authorization": f"Bearer {r_up.json()['token']}"}
            cases = [
                ("POST", "/api/v1/auths/update/password", {"password": "a", "new_password": "b"}),
                ("POST", "/api/v1/auths/ldap", {"user": "x", "password": "y"}),
                ("GET", "/api/v1/auths/admin/config/ldap/server", None),
                ("POST", "/api/v1/auths/admin/config/ldap/server", {}),
                ("GET", "/api/v1/auths/admin/config/ldap", None),
                ("POST", "/api/v1/auths/admin/config/ldap", {}),
                ("POST", "/api/v1/auths/api_key", None),
                ("DELETE", "/api/v1/auths/api_key", None),
            ]
            for method, path, body in cases:
                resp = await client.request(method, path, json=body, headers=hdr)
                self.assertEqual(resp.status_code, 403, f"{method} {path} -> {resp.status_code} {resp.text}")

    async def test_07_pkce_loopback_session_lifecycle(self) -> None:
        verifier, challenge = _pkce_pair()
        redirect_uri = "http://127.0.0.1:41234/callback"
        async with await self._boot_client() as client:
            r_up = await client.post(
                "/api/v1/auths/signup",
                json={"name": "PKCE", "email": "pkce@echo.local", "password": "StrongPassword!123"},
            )
            hdr = {"Authorization": f"Bearer {r_up.json()['token']}"}

            r_req = await client.post(
                "/api/v1/auths/sessions/requests",
                json={"name": "Desktop", "redirect_uri": redirect_uri, "code_challenge": challenge},
            )
            self.assertEqual(r_req.status_code, 200, r_req.text)
            sid = r_req.json()["id"]

            r_get = await client.get(f"/api/v1/auths/sessions/{sid}/request", headers=hdr)
            self.assertEqual(r_get.status_code, 200)

            r_auth = await client.post(f"/api/v1/auths/sessions/{sid}/authorize", headers=hdr)
            self.assertEqual(r_auth.status_code, 200, r_auth.text)
            code = r_auth.json()["code"]

            r_ex = await client.post(
                "/api/v1/auths/sessions/exchange",
                json={
                    "session_id": sid,
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                },
            )
            self.assertEqual(r_ex.status_code, 200, r_ex.text)
            refresh_tok = r_ex.json()["refresh_token"]

            r_ref = await client.post("/api/v1/auths/sessions/refresh", json={"refresh_token": refresh_tok})
            self.assertEqual(r_ref.status_code, 200, r_ref.text)
            new_access = r_ref.json()["access_token"]

            r_del = await client.delete(f"/api/v1/auths/sessions/{sid}", headers=hdr)
            self.assertEqual(r_del.status_code, 200)
            self.assertTrue(r_del.json())

            r_rev = await client.get("/api/v1/auths/", headers={"Authorization": f"Bearer {new_access}"})
            self.assertEqual(r_rev.status_code, 401)

    async def test_08_mfa_totp_enroll_verify_and_recover(self) -> None:
        async with await self._boot_client() as client:
            r_up = await client.post(
                "/api/v1/auths/signup",
                json={"name": "MFA", "email": "mfa@echo.local", "password": "StrongPassword!123"},
            )
            hdr = {"Authorization": f"Bearer {r_up.json()['token']}"}
            await self.echo_host_store.HostConfig.upsert({"auth.mfa.enable": True})

            r_start = await client.post("/api/v1/auths/mfa/enroll/start", headers=hdr)
            self.assertEqual(r_start.status_code, 200, r_start.text)
            secret = r_start.json()["secret"]
            totp_code = pyotp.TOTP(secret).now()

            r_confirm = await client.post(
                "/api/v1/auths/mfa/enroll/confirm",
                json={"code": totp_code},
                headers=hdr,
            )
            self.assertEqual(r_confirm.status_code, 200, r_confirm.text)
            recovery_codes = r_confirm.json()["recovery_codes"]
            self.assertEqual(len(recovery_codes), 10)

            r_ver = await client.post("/api/v1/auths/mfa/verify", json={"code": totp_code}, headers=hdr)
            self.assertEqual(r_ver.status_code, 200, r_ver.text)

            r_rec = await client.post(
                "/api/v1/auths/mfa/recover",
                json={"recovery_code": recovery_codes[0]},
                headers=hdr,
            )
            self.assertEqual(r_rec.status_code, 200, r_rec.text)
            self.assertEqual(r_rec.json()["recovery_codes_remaining"], 9)

    async def test_09_users_crud_guards_and_task_stop_on_delete(self) -> None:
        async with await self._boot_client() as client:
            r_admin = await client.post(
                "/api/v1/auths/signup",
                json={"name": "Owner", "email": "owner@echo.local", "password": "StrongPassword!123"},
            )
            admin_id = r_admin.json()["id"]
            hdr = {"Authorization": f"Bearer {r_admin.json()['token']}"}

            r_u2 = await client.post(
                "/api/v1/auths/add",
                json={"name": "Bob", "email": "bob@echo.local", "password": "StrongPassword!123", "role": "user"},
                headers=hdr,
            )
            self.assertEqual(r_u2.status_code, 200, r_u2.text)
            bob_id = r_u2.json()["id"]

            r_grp = await client.get("/api/v1/users/groups", headers=hdr)
            self.assertEqual(r_grp.status_code, 200)
            self.assertEqual(r_grp.json(), [])

            r_upd = await client.post(f"/api/v1/users/{bob_id}/update", json={"name": "Bobby"}, headers=hdr)
            self.assertEqual(r_upd.status_code, 200)
            self.assertEqual(r_upd.json()["name"], "Bobby")

            r_self = await client.delete(f"/api/v1/users/{admin_id}", headers=hdr)
            self.assertEqual(r_self.status_code, 403)

            created_chat = await self.echo_host_store.HostChats.insert_new_chat(
                bob_id, {"title": "Bob chat", "messages": []}
            )
            self.assertIsNotNone(created_chat)
            from echo_turn_engine import get_turn_registry

            reg = get_turn_registry()
            called_cids: list[str] = []

            async def _spy_stop(cid: str, *args: object, **kwargs: object) -> int:
                called_cids.append(str(cid))
                return 0

            with patch.object(reg, "stop_item_tasks", side_effect=_spy_stop):
                r_del = await client.delete(f"/api/v1/users/{bob_id}", headers=hdr)
            self.assertEqual(r_del.status_code, 200)
            self.assertTrue(r_del.json())
            self.assertIn(created_chat.id, called_cids)

    async def test_10_storage_staged_upload_link_and_finalize_deletion(self) -> None:
        await self._boot_client()
        payload = b"hello echo v7 vault storage"
        expected_sha = hashlib.sha256(payload).hexdigest()
        size, stored_path, digest = self.echo_storage.EchoStorageProvider.upload_file_streamed(
            io.BytesIO(payload),
            "file123_report.txt",
            {"OpenWebUI-User-Id": "u-storage", "OpenWebUI-File-Id": "file123", "Echo-Original-Name": "report.txt"},
            compute_hash=True,
        )
        self.assertEqual(size, len(payload))
        self.assertEqual(digest, expected_sha)
        self.assertTrue(os.path.isfile(stored_path))

        res = await self.echo_storage.EchoStorageProvider.finalize_file_deletion(
            "file123",
            stored_path,
            user_id="u-storage",
            filename="report.txt",
        )
        self.assertEqual(res["file_id"], "file123")
        self.assertFalse(os.path.exists(stored_path))

    def test_11_ast_zero_forbidden_imports_in_echo_server(self) -> None:
        violations: list[str] = []
        for pyf in sorted(ECHO_SERVER_DIR.rglob("*.py")):
            if "__pycache__" in pyf.parts:
                continue
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            rel = pyf.relative_to(REPO_ROOT).as_posix()
            rel_server = pyf.relative_to(ECHO_SERVER_DIR).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        if root in _FORBIDDEN_IMPORTS or (root == "sqlite3" and rel_server not in _SQLITE_EXEMPT_REL):
                            violations.append(f"{rel}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = (node.module or "").split(".")[0]
                    if mod in _FORBIDDEN_IMPORTS or (mod == "sqlite3" and rel_server not in _SQLITE_EXEMPT_REL):
                        violations.append(f"{rel}:{node.lineno}: from {node.module}")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
