# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests unitaires Lot 5 — Routeurs Backend, Config Admin, WM & Managers RGPD
author: Wilfried BARNAVON
version: 6.61.3.2
description: Validation déterministe des 7 axes du Lot 5 et de la gouvernance Panthéon v2 (Lot 3 Phase 2).
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"


from _test_stubs import fake_google_key as _fake_google_key  # noqa: E402


if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import (  # noqa: E402
    ADMIN_MODELS_CONFIG_KEY,
    EchoEngineRouter,
    get_engine_spec,
    invalidate_admin_models_config_cache,
    list_engine_specs,
    load_admin_models_config,
)
from engines.engine_db import EngineDbStore  # noqa: E402
from engines.specs import PricingSpec, UsageReport  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_isolated_module(mod_name: str, file_path: Path, stubs: dict[str, types.ModuleType]):
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return mod


def _make_owui_common_stubs(user_obj: Any = None) -> dict[str, types.ModuleType]:
    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    models_pkg = types.ModuleType("open_webui.models")
    utils_pkg = types.ModuleType("open_webui.utils")

    http_utils_mod = types.ModuleType("echo_server.echo.http_utils")
    http_utils_mod.get_echo_verified_user = lambda: user_obj
    http_utils_mod.resolve_api_lang = lambda *_a, **_kw: "fr"
    http_utils_mod.authenticate_echo_websocket = AsyncMock(return_value=None)
    http_utils_mod.resolve_authorized_chat_owner = AsyncMock(return_value=("u1", "u1", None))

    runtime_mod = types.ModuleType("echo_server.echo.runtime")
    runtime_mod.ensure_echo_sys_path = lambda: None

    identity_mod = types.ModuleType("echo_server.echo.identity_bridge")
    identity_mod.ensure_user_identity_db = lambda uid, *_a, **_kw: echo_db_schema.ensure_db(
        echo_paths.get_echo_identity_db_path(uid), echo_db_schema.DB_KIND_IDENTITY
    )

    chats_mod = types.ModuleType("open_webui.models.chats")
    chats_mod.Chats = MagicMock()
    chats_mod.is_channel_chat = lambda *_a, **_kw: False

    auth_mod = types.ModuleType("echo_server.auth")
    auth_mod.get_verified_user = lambda: user_obj

    routers_pkg = types.ModuleType("echo_server.echo.routers")
    routers_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo" / "routers")]

    stubs = {
        "open_webui": owui_pkg,
        "echo_server.echo": echo_pkg,
        "echo_server.echo.http_utils": http_utils_mod,
        "echo_server.echo.runtime": runtime_mod,
        "echo_server.echo.identity_bridge": identity_mod,
        "echo_server.echo.routers": routers_pkg,
        "open_webui.models": models_pkg,
        "open_webui.models.chats": chats_mod,
        "open_webui.utils": utils_pkg,
        "echo_server.auth": auth_mod,
    }
    helpers_mod = _load_isolated_module(
        "echo_server.echo.routers._engine_auth_helpers",
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "_engine_auth_helpers.py",
        stubs,
    )
    stubs["echo_server.echo.routers._engine_auth_helpers"] = helpers_mod
    return stubs


class TestLot5BackendRoutersAndManagers(unittest.IsolatedAsyncioTestCase):
    """Couvre les 7 axes du Lot 5."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmpdir.name)
        self.data_dir = self.root / "data"
        self.users_root = self.data_dir / "users"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.users_root.mkdir(parents=True, exist_ok=True)
        self.webui_db = self.data_dir / "webui.db"
        with closing(sqlite3.connect(self.webui_db)) as conn:
            conn.execute("CREATE TABLE config (id INTEGER PRIMARY KEY, key TEXT UNIQUE, value TEXT, updated_at INTEGER)")
            conn.execute("CREATE TABLE IF NOT EXISTS user (id TEXT PRIMARY KEY, name TEXT, email TEXT)")
            conn.execute("INSERT OR REPLACE INTO user (id, name, email) VALUES (?, ?, ?)", ("u_adm_reset", "Alice", "alice@example.com"))
            conn.commit()
        self._prev_vault_key = os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
        os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"0" * 32).decode("ascii")
        self._env_patch = patch.dict(
            os.environ,
            {
                "DATA_DIR": str(self.data_dir),
                "ECHO_DATA_DIR": str(self.data_dir),
                "ECHO_USERS_ROOT": str(self.users_root),
            },
        )
        self._env_patch.start()
        self._path_patches = [
            patch.object(echo_paths, "ECHO_DATA_DIR", str(self.data_dir), create=True),
            patch.object(echo_paths, "ECHO_USERS_ROOT", str(self.users_root), create=True),
            patch("engines.engine_db.ECHO_USERS_ROOT", str(self.users_root)),
        ]
        for p in self._path_patches:
            p.start()
        invalidate_admin_models_config_cache()

    def tearDown(self) -> None:
        invalidate_admin_models_config_cache()
        if self._prev_vault_key is None:
            os.environ.pop("ECHO_VAULT_ENCRYPTION_KEY", None)
        else:
            os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = self._prev_vault_key
        for p in reversed(self._path_patches):
            p.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def test_1_admin_models_config_v013_cache_and_router_overrides(self) -> None:
        """1. load_admin_models_config sur schéma OWUI v0.13 + invalidation + EchoEngineRouter."""
        cfg_1 = {
            "enabled_engines": ["gemini-aistudio", "microsoft-edgetts"],
            "model_overrides": {
                "gemini-aistudio": {
                    "gemini-3.5-flash-lite": {"max_input_tokens": 123456},
                }
            },
            "default_bindings": {
                "CHAT_ENGINE": {"engine_id": "gemini-aistudio"},
                "MODEL_ZEPHYR": {"engine_id": "gemini-aistudio", "tech_model_id": "gemini-3.5-flash-lite"},
            },
        }
        with closing(sqlite3.connect(self.webui_db)) as conn:
            conn.execute(
                "INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?)",
                (ADMIN_MODELS_CONFIG_KEY, json.dumps(cfg_1), 100),
            )
            conn.commit()

        loaded_1 = load_admin_models_config()
        self.assertEqual(loaded_1["enabled_engines"], ["gemini-aistudio", "microsoft-edgetts"])

        # Mise à jour SQLite -> sans invalidation le cache TTL 5s conserve l'ancienne valeur
        cfg_2 = {
            "enabled_engines": ["gemini-codeassist"],
            "model_overrides": {},
            "default_bindings": {"CHAT_ENGINE": {"engine_id": "gemini-codeassist"}},
        }
        with closing(sqlite3.connect(self.webui_db)) as conn:
            conn.execute(
                "UPDATE config SET value = ?, updated_at = ? WHERE key = ?",
                (json.dumps(cfg_2), 200, ADMIN_MODELS_CONFIG_KEY),
            )
            conn.commit()
        self.assertEqual(load_admin_models_config()["enabled_engines"], ["gemini-aistudio", "microsoft-edgetts"])

        invalidate_admin_models_config_cache()
        self.assertEqual(load_admin_models_config()["enabled_engines"], ["gemini-codeassist"])

        # Rétablissement cfg_1 et résolution EchoEngineRouter
        with closing(sqlite3.connect(self.webui_db)) as conn:
            conn.execute(
                "UPDATE config SET value = ?, updated_at = ? WHERE key = ?",
                (json.dumps(cfg_1), 300, ADMIN_MODELS_CONFIG_KEY),
            )
            conn.commit()
        invalidate_admin_models_config_cache()

        eng, mspec, _ = EchoEngineRouter().resolve_binding(
            "u1", "MODEL_ZEPHYR", users_root=str(self.users_root)
        )
        self.assertEqual(eng.spec.engine_id, "gemini-aistudio")
        self.assertEqual(mspec.id, "gemini-3.5-flash-lite")
        self.assertEqual(mspec.max_input_tokens, 123456)

    async def test_2_models_admin_router_rbac_get_put_and_validations(self) -> None:
        """2. models_admin.py : 403 non-admin, GET moteurs découverts + 8 MODEL_*, PUT validé et rejets 400."""
        mod = _load_isolated_module(
            "test_lot5_models_admin",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "models_admin.py",
            _make_owui_common_stubs(),
        )
        non_admin = SimpleNamespace(id="u_std", role="user")
        admin = SimpleNamespace(id="u_adm", role="admin")

        with self.assertRaises(HTTPException) as ctx403:
            await mod.get_admin_models(request=None, user=non_admin)
        self.assertEqual(ctx403.exception.status_code, 403)

        res_get = await mod.get_admin_models(request=None, user=admin)
        expected_engine_ids = {s.engine_id for s in list_engine_specs()}
        self.assertEqual({e["engine_id"] for e in res_get["engines"]}, expected_engine_ids)
        self.assertGreaterEqual(len(res_get["engines"]), 4)
        self.assertEqual(len(res_get["logical_models"]), 8)

        # Rejets 400
        with self.assertRaises(HTTPException) as ctx_unk:
            await mod.put_admin_models(
                mod.AdminModelsConfigPayload(enabled_engines=["unknown-eng"]),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx_unk.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_nochat:
            await mod.put_admin_models(
                mod.AdminModelsConfigPayload(enabled_engines=["microsoft-edgetts"]),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx_nochat.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx_role:
            await mod.put_admin_models(
                mod.AdminModelsConfigPayload(
                    default_bindings={"MODEL_PEITHO": {"engine_id": "gemini-aistudio", "tech_model_id": "gemini-helium"}}
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx_role.exception.status_code, 400)

        # PUT valide persiste dans webui.db
        res_put = await mod.put_admin_models(
            mod.AdminModelsConfigPayload(
                enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                default_bindings={"CHAT_ENGINE": {"engine_id": "gemini-aistudio"}},
            ),
            request=None,
            user=admin,
        )
        self.assertEqual(res_put["status"], "ok")
        self.assertEqual(res_put["config"]["enabled_engines"], ["gemini-aistudio", "microsoft-edgetts"])

    async def test_3_llm_auth_router_c5_credentials_bindings_and_reset(self) -> None:
        """3. llm_auth.py : GET /status, PUT/DELETE credentials, rejet 400 edgetts, PUT /bindings, DELETE /reset."""
        mod = _load_isolated_module(
            "test_lot5_llm_auth",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "llm_auth.py",
            _make_owui_common_stubs(),
        )
        user = SimpleNamespace(id="u_auth_1", email="u@test.local", name="Tester")

        dummy_key = _fake_google_key("Dummy")
        with patch("engines.gemini_aistudio.driver.validate_api_key", AsyncMock(return_value=(True, ""))):
            put_res = await mod.put_engine_credentials(
                "gemini-aistudio",
                mod.EngineCredentialsPayload(api_key=dummy_key, slot="primary"),
                request=None,
                user=user,
            )
            self.assertEqual(put_res["status"], "ok")
            self.assertNotIn(dummy_key, json.dumps(put_res))

        with self.assertRaises(HTTPException) as ctx_tts:
            await mod.put_engine_credentials(
                "microsoft-edgetts",
                mod.EngineCredentialsPayload(credentials={"token": "x"}),
                request=None,
                user=user,
            )
        self.assertEqual(ctx_tts.exception.status_code, 400)

        status_res = await mod.get_llm_auth_status(refresh=False, request=None, user=user)
        self.assertIn("engines", status_res)
        self.assertEqual(status_res["governance_mode"], "per_user")
        self.assertIn("user_model_bindings", status_res)
        self.assertIn("api_keys", status_res)
        self.assertTrue(status_res["api_keys"]["primary_configured"])

        bind_res = await mod.put_user_bindings(
            mod.UserBindingsPayload(
                bindings={
                    "CHAT_ENGINE": {"engine_id": "gemini-aistudio"},
                    "MODEL_APOLLO": {"engine_id": "gemini-codeassist", "tech_model_id": "gemini-helium"},
                }
            ),
            request=None,
            user=user,
        )
        self.assertEqual(bind_res["user_model_bindings"]["MODEL_APOLLO"]["engine_id"], "gemini-aistudio")

        del_cred = await mod.delete_engine_credentials_route("gemini-aistudio", field_key=None, slot="primary", request=None, user=user)
        self.assertEqual(del_cred["status"], "deleted")

        # Crée une DB moteur utilisateur et vérifie purge complète par DELETE /reset
        EngineDbStore(get_engine_spec("gemini-aistudio"), users_root=str(self.users_root)).set_kv("u_auth_1", "k", "v")
        reset_res = await mod.reset_llm_auth(request=None, user=user)
        self.assertEqual(reset_res["status"], "reset")
        self.assertIsNone(EchoStateManager("u_auth_1", db_root_dir=str(self.users_root)).get_engine_credentials("gemini-aistudio"))

    async def test_4_window_manager_and_wm_router_polymorphic_gauge_and_email_mask(self) -> None:
        """4. echo_window_manager.get_chat_snapshot & wm.py : jauge polymorphe + masquage google_email."""
        import echo_window_manager
        from echo_ui import EchoUI

        uid = "u_wm_1"
        cid = "c_wm_1"
        echo_db_schema.ensure_db(echo_paths.get_echo_identity_db_path(uid), echo_db_schema.DB_KIND_IDENTITY)
        echo_db_schema.ensure_db(echo_paths.get_echo_db_path(uid, cid), echo_db_schema.DB_KIND_SESSION)

        sm = EchoStateManager(uid, cid, db_root_dir=str(self.users_root))
        sm.save_user_model_binding("CHAT_ENGINE", "gemini-aistudio")
        sm.save_user_model_binding("MODEL_APOLLO", "gemini-aistudio", "gemini-helium")
        EngineDbStore(get_engine_spec("gemini-aistudio"), users_root=str(self.users_root)).record_usage(
            uid,
            "gemini-helium",
            UsageReport(uncached_input=1000, cached_input=0, output_text=500, output_reasoning=0),
            PricingSpec(input_per_1m_usd=10.0, cached_per_1m_usd=0.0, output_per_1m_usd=5.0),
        )

        wm_inst = echo_window_manager.EchoWindowManager()
        snap_aistudio = wm_inst.get_chat_snapshot(uid, cid)
        self.assertEqual(snap_aistudio["context_stats"]["quota_type"], "USAGE_LEDGER")
        self.assertIsNone(snap_aistudio["context_stats"]["credits_val"])
        self.assertAlmostEqual(
            snap_aistudio["context_stats"]["quota_payload"]["totals"]["estimated_cost_usd"],
            0.0125,
            places=6,
        )

        # Bascule vers gemini-codeassist avec email pour vérifier masquage non-owner dans wm.py
        stubs = _make_owui_common_stubs(user_obj=SimpleNamespace(id="u_guest", role="user"))
        stubs["echo_server.echo.http_utils"].resolve_authorized_chat_owner = AsyncMock(
            return_value=(uid, uid, None)
        )
        storage_stub = types.ModuleType("echo_server.echo.storage")
        storage_stub.EchoStorageProvider = MagicMock()
        stubs["echo_server.echo.storage"] = storage_stub
        wm_mod = _load_isolated_module(
            "test_lot5_wm_router",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "wm.py",
            stubs,
        )

        with patch.object(
            EchoUI,
            "resolve_engine_gauge_snapshot",
            AsyncMock(return_value={"engine_id": "gemini-codeassist", "google_email": "owner@example.com"}),
        ), patch.object(wm_mod, "get_window_manager", return_value=wm_inst):
            resp = await wm_mod.wm_get_chat_snapshot(
                cid, refresh=True, request=None, user=SimpleNamespace(id="u_guest")
            )
            body = json.loads(resp.body)
            self.assertNotIn("google_email", body.get("context_stats", {}))

    async def test_5_codex_ai_edit_routes_via_dispatch_tool_cascade(self) -> None:
        """5. codex.py ai-edit route via engines.dispatch_tool_cascade."""
        stubs = _make_owui_common_stubs(user_obj=SimpleNamespace(id="u_codex", role="user"))
        stubs["echo_server.echo.http_utils"].resolve_authorized_chat_owner = AsyncMock(
            return_value=("u_codex", "u_codex", SimpleNamespace(id="c_codex_1", user_id="u_codex"))
        )
        storage_stub = types.ModuleType("echo_server.echo.storage")
        storage_stub.EchoStorageProvider = MagicMock()
        stubs["echo_server.echo.storage"] = storage_stub

        codex_mod = _load_isolated_module(
            "test_lot5_codex_router",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "codex.py",
            stubs,
        )
        payload = codex_mod.AiEditPayload(
            workspace="main",
            path="app.py",
            content="print('old')",
            instruction="Update print",
            model="MODEL_APOLLO",
        )
        fake_llm_resp = {"candidates": [{"content": {"parts": [{"text": "print('new')"}]}}]}
        with patch.object(
            codex_mod, "dispatch_tool_cascade", AsyncMock(return_value=(fake_llm_resp, "MODEL_APOLLO", None))
        ) as m_disp:
            resp = await codex_mod.ai_edit_codex_file(
                "c_codex_1", payload, request=None, user=SimpleNamespace(id="u_codex")
            )
            m_disp.assert_awaited_once()
            body = json.loads(resp.body)
            self.assertEqual(body["modified_content"], "print('new')")

    def test_6_admin_manager_auth_reset_user_purges_credentials_and_user_engine_dbs(self) -> None:
        """6. 20-docker-admin-manager::auth_reset_user purge engine_credentials + engine-*.db mais garde bindings."""
        uid = "u_adm_reset"
        id_db = echo_paths.get_echo_identity_db_path(uid)
        echo_db_schema.ensure_db(id_db, echo_db_schema.DB_KIND_IDENTITY)
        sm = EchoStateManager(uid, db_root_dir=str(self.users_root))
        sm.save_engine_credentials("gemini-codeassist", "oauth2_pkce", {"refresh_token": "rt_secret"})
        sm.save_user_model_binding("MODEL_APOLLO", "gemini-aistudio", "gemini-helium")
        EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=str(self.users_root)).set_kv(uid, "k", "v")
        EngineDbStore(get_engine_spec("gemini-aistudio"), users_root=str(self.users_root)).set_kv(uid, "k", "v")

        core_pkg = types.ModuleType("core")
        cfg_mod = types.ModuleType("core.config")
        cfg_mod.app = SimpleNamespace(route=lambda *_a, **_kw: (lambda fn: fn))
        cfg_mod.ECHO_USERS_ROOT = str(self.users_root)
        cfg_mod.HAS_ECHO_LIBS = True
        cfg_mod.MCP_CACHE_DIR = str(self.root / "mcp_cache")
        cfg_mod.WEBUI_DB_PATH = str(self.webui_db)
        cfg_mod.HAS_HTTPX = False
        cfg_mod.MAINTENANCE_STATE = {}
        cfg_mod.echo_t = lambda k, *a, **kw: k
        cfg_mod.get_portal_lang = lambda: "fr"
        cfg_mod.__getattr__ = lambda _name: MagicMock()

        sec_mod = types.ModuleType("core.security")
        sec_mod.change_system_password = MagicMock()
        sec_mod.generate_complex_temp_password = MagicMock(return_value="tmp")
        sec_mod.get_instance_secret = lambda *_a, **_kw: ""
        sec_mod.open_sqlite_db = lambda p, timeout=10.0, **_kw: closing(sqlite3.connect(p, timeout=timeout))

        settings_mod = types.ModuleType("core.settings_io")
        for fn_name in (
            "get_auth_settings", "get_rclone_remotes", "load_maint_config", "load_maint_history",
            "load_settings", "save_auth_settings", "save_maint_config", "save_maint_report", "save_settings",
        ):
            setattr(settings_mod, fn_name, MagicMock())

        utils_mod = types.ModuleType("core.utils")
        utils_mod._format_bytes = lambda b, **_kw: f"{b} B"
        utils_mod._get_tree_size = lambda _p: 0
        utils_mod.get_cpu_model_name = lambda: "CPU"
        utils_mod.get_dir_stats = lambda *_a, **_kw: (0, 0)
        utils_mod.get_echo_version = lambda: "6.51.3.1"
        utils_mod.human_size = lambda b: f"{b} B"

        svc_pkg = types.ModuleType("services")
        mc_mod = types.ModuleType("services.memory_consolidation")
        mc_mod.consolidate_memories_for_user = MagicMock()
        sp_mod = types.ModuleType("services.semantic_pruning")
        sp_mod.purge_user_artifacts = MagicMock()
        sp_mod.run_semantic_pruning = MagicMock()
        mb_mod = types.ModuleType("services.maintenance_backup")
        mb_mod.get_backup_list = MagicMock(return_value=[])
        mb_mod.perform_backup_task = MagicMock()
        mb_mod.update_system_schedules = MagicMock()

        tpl_pkg = types.ModuleType("templates")
        tpl_mod = types.ModuleType("templates.templates")
        tpl_mod.HTML_DASHBOARD = ""
        tpl_mod.HTML_LOGIN = ""

        passlib_pkg = types.ModuleType("passlib")
        passlib_hash_mod = types.ModuleType("passlib.hash")
        passlib_hash_mod.argon2 = MagicMock()

        flask_mod = types.ModuleType("flask")
        flask_mod.abort = MagicMock()
        flask_mod.flash = lambda *_a, **_kw: None
        flask_mod.jsonify = lambda *a, **kw: {}
        flask_mod.redirect = lambda u: u
        flask_mod.render_template_string = lambda *a, **kw: ""
        flask_mod.request = SimpleNamespace(form={}, args={})
        flask_mod.send_file = MagicMock()
        flask_mod.Response = MagicMock()
        flask_mod.stream_with_context = lambda gen: gen
        flask_mod.session = {"logged_in": True}
        flask_mod.url_for = lambda ep, **_kw: f"/{ep}"

        stubs = {
            "passlib": passlib_pkg,
            "passlib.hash": passlib_hash_mod,
            "flask": flask_mod,
            "werkzeug": types.ModuleType("werkzeug"),
            "werkzeug.utils": SimpleNamespace(secure_filename=lambda s: str(s)),
            "core": core_pkg,
            "core.config": cfg_mod,
            "core.security": sec_mod,
            "core.settings_io": settings_mod,
            "core.utils": utils_mod,
            "services": svc_pkg,
            "services.memory_consolidation": mc_mod,
            "services.semantic_pruning": sp_mod,
            "services.maintenance_backup": mb_mod,
            "templates": tpl_pkg,
            "templates.templates": tpl_mod,
        }
        routes_mod = _load_isolated_module(
            "test_lot5_admin_routes", REPO_ROOT / "20-docker-admin-manager" / "routes" / "routes.py", stubs
        )
        routes_mod.auth_reset_user(uid)

        self.assertIsNone(sm.get_engine_credentials("gemini-codeassist"))
        self.assertIn("MODEL_APOLLO", sm.get_user_model_bindings())
        self.assertFalse((self.users_root / uid / "engine-gemini-codeassist.db").exists())
        self.assertFalse((self.users_root / uid / "engine-gemini-aistudio.db").exists())

    def test_7_user_manager_export_redacts_credentials_and_excludes_engine_kv_and_continuity(self) -> None:
        """7. 27-docker-user-manager::export_service redacte engine_credentials et exclut engine-*.db/engine_kv."""
        uid = "u_rgpd_1"
        id_db = echo_paths.get_echo_identity_db_path(uid)
        sess_db = echo_paths.get_echo_db_path(uid, "c1")
        echo_db_schema.ensure_db(id_db, echo_db_schema.DB_KIND_IDENTITY)
        echo_db_schema.ensure_db(sess_db, echo_db_schema.DB_KIND_SESSION)

        sm = EchoStateManager(uid, "c1", db_root_dir=str(self.users_root))
        sm.save_engine_credentials("gemini-codeassist", "oauth2_pkce", {"refresh_token": "SUPER_SECRET_RT"})

        user_eng = EngineDbStore(get_engine_spec("gemini-codeassist"), users_root=str(self.users_root))
        user_eng.set_kv(uid, "oauth_refresh_token", "SUPER_SECRET_KV_TOKEN")
        user_eng.record_usage(
            uid,
            "gemini-helium",
            UsageReport(uncached_input=500, cached_input=100, output_text=250, output_reasoning=0),
            PricingSpec(input_per_1m_usd=10.0),
        )
        user_eng.save_turn_continuity(uid, "c1", "m1", {"thought_sig": "SECRET_THOUGHT_SIG"})

        core_pkg = types.ModuleType("core")
        cfg_mod = types.ModuleType("core.config")
        cfg_mod.COLLECTION_META_ARTIFACTS = "echo_meta_artifacts"
        cfg_mod.COLLECTION_SESSION_RAG = "echo_session_rag"
        cfg_mod.ECHO_SYNC_EXCLUDE_LIST = []
        cfg_mod.ECHO_USERS_ROOT = str(self.users_root)
        cfg_mod.HAS_HTTPX = False
        cfg_mod.QDRANT_URL = "http://localhost:6333"
        cfg_mod.WEBUI_DB_PATH = str(self.webui_db)
        cfg_mod.httpx = None
        cfg_mod.sanitize_echo_id = echo_paths.sanitize_echo_id
        cfg_mod.echo_t = lambda k, *a, **kw: k
        cfg_mod.get_portal_lang = lambda: "fr"
        utils_mod = types.ModuleType("core.utils")
        utils_mod._format_bytes = lambda b: f"{b} B"
        utils_mod._get_tree_size = lambda p: 100
        utils_mod.get_echo_version = lambda: "6.51.3.1"

        export_mod = _load_isolated_module(
            "test_lot5_export_service",
            REPO_ROOT / "27-docker-user-manager" / "services" / "export_service.py",
            {"core": core_pkg, "core.config": cfg_mod, "core.utils": utils_mod},
        )
        dst_dir = self.root / "export_out"
        export_mod._copy_user_domain_tree(str(self.users_root / uid), str(dst_dir))

        all_exported = [p.name for p in dst_dir.rglob("*") if p.is_file()]
        self.assertNotIn("identity.db", all_exported)
        self.assertFalse(any(n.startswith("engine-") and n.endswith(".db") for n in all_exported))

        id_public = json.loads((dst_dir / "identity_db_public.json").read_text(encoding="utf-8"))
        self.assertEqual(id_public["engine_credentials"], ["***REDACTED_FOR_SECURITY***"])

        usage_public_path = dst_dir / "engine-gemini-codeassist_usage_public.json"
        self.assertTrue(usage_public_path.is_file())
        usage_text = usage_public_path.read_text(encoding="utf-8")
        self.assertNotIn("SUPER_SECRET_KV_TOKEN", usage_text)
        self.assertIn("gemini-helium", usage_text)

        export_dump = " ".join(p.read_text(encoding="utf-8", errors="ignore") for p in dst_dir.rglob("*.json"))
        self.assertNotIn("SECRET_THOUGHT_SIG", export_dump)
        self.assertNotIn("SUPER_SECRET_RT", export_dump)


class TestLot3PantheonV2Routers(unittest.IsolatedAsyncioTestCase):
    """Couvre la gouvernance Panthéon v2 sur models_admin, llm_auth et chat_actions."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmpdir.name)
        self.data_dir = self.root / "data"
        self.users_root = self.data_dir / "users"
        self.system_root = self.data_dir / "system"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.users_root.mkdir(parents=True, exist_ok=True)
        self.system_root.mkdir(parents=True, exist_ok=True)
        self.webui_db = self.data_dir / "webui.db"
        with closing(sqlite3.connect(self.webui_db)) as conn:
            conn.execute(
                "CREATE TABLE config (id INTEGER PRIMARY KEY, key TEXT UNIQUE, value TEXT, updated_at INTEGER)"
            )
            conn.commit()
        self._prev_vault_key = os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
        os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"1" * 32).decode("ascii")
        self._env_patch = patch.dict(
            os.environ,
            {
                "DATA_DIR": str(self.data_dir),
                "ECHO_DATA_DIR": str(self.data_dir),
                "ECHO_USERS_ROOT": str(self.users_root),
            },
        )
        self._env_patch.start()
        self._path_patches = [
            patch.object(echo_paths, "ECHO_DATA_DIR", str(self.data_dir), create=True),
            patch.object(echo_paths, "ECHO_USERS_ROOT", str(self.users_root), create=True),
            patch.object(echo_paths, "ECHO_SYSTEM_ENGINES_ROOT", str(self.system_root), create=True),
            patch("engines.engine_db.ECHO_USERS_ROOT", str(self.users_root)),
        ]
        for p in self._path_patches:
            p.start()
        invalidate_admin_models_config_cache()

    def tearDown(self) -> None:
        invalidate_admin_models_config_cache()
        if self._prev_vault_key is None:
            os.environ.pop("ECHO_VAULT_ENCRYPTION_KEY", None)
        else:
            os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = self._prev_vault_key
        for p in reversed(self._path_patches):
            p.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def _load_auth_routers(self) -> tuple[types.ModuleType, types.ModuleType]:
        stubs = _make_owui_common_stubs()
        routers_pkg = types.ModuleType("echo_server.echo.routers")
        routers_pkg.__path__ = [str(BACKEND_DIR / "echo_server" / "echo" / "routers")]
        stubs["echo_server.echo.routers"] = routers_pkg
        helpers_mod = _load_isolated_module(
            "echo_server.echo.routers._engine_auth_helpers",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "_engine_auth_helpers.py",
            stubs,
        )
        stubs["echo_server.echo.routers._engine_auth_helpers"] = helpers_mod
        admin_mod = _load_isolated_module(
            "test_lot3_models_admin",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "models_admin.py",
            stubs,
        )
        llm_mod = _load_isolated_module(
            "test_lot3_llm_auth",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "llm_auth.py",
            stubs,
        )
        return admin_mod, llm_mod

    @staticmethod
    def _base_pantheon(engine_id: str = "gemini-aistudio", model_id: str = "gemini-helium") -> dict[str, dict[str, Any]]:
        return {
            "MODEL_ZEPHYR": {"mode": "per_user", "engine_id": engine_id, "model_id": model_id, "params": {}},
            "MODEL_APOLLO": {"mode": "per_user", "engine_id": engine_id, "model_id": model_id, "params": {}},
            "MODEL_PROMETHEUS": {"mode": "per_user", "engine_id": engine_id, "model_id": model_id, "params": {}},
            "MODEL_ATHENA": {"mode": "per_user", "engine_id": engine_id, "model_id": model_id, "params": {}},
            "MODEL_DIONYSOS": {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}},
            "MODEL_HERMES": {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}},
            "MODEL_PEITHO": {"mode": "per_user", "engine_id": "microsoft-edgetts", "model_id": "edge-tts", "params": {}},
            "MODEL_HEPHAESTUS": {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}},
        }

    async def test_1_admin_models_v2_get_put_and_validations(self) -> None:
        """1-2. GET/PUT v2, schéma, cache invalidation et validations HTTP 400."""
        admin_mod, _ = self._load_auth_routers()
        admin = SimpleNamespace(id="u_admin", role="admin")

        get_res = await admin_mod.get_admin_models(request=None, user=admin)
        self.assertIn("pkce_flow", get_res)
        self.assertEqual(get_res["config"]["version"], 2)
        self.assertEqual(get_res["config"]["governance_mode"], "per_user")
        self.assertIn("pantheon", get_res["config"])
        self.assertIn("engine_options", get_res["config"])
        self.assertEqual(len(get_res["logical_models"]), 8)

        for eng in get_res["engines"]:
            self.assertIn("model_selection_mode", eng)
            self.assertIn("options", eng)
            self.assertIn("auth", eng)
            self.assertIn("quota", eng)
            for opt in eng["options"]:
                self.assertIn("scope", opt)

        for lm in get_res["logical_models"]:
            self.assertIn("optional", lm)
            if lm["role"] == "chat":
                self.assertEqual(lm["recommended_min_context"], 32768)
            else:
                self.assertIsNone(lm["recommended_min_context"])

        # 400 : aucun moteur ROLE_CHAT actif
        with self.assertRaises(HTTPException) as ctx:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(
                    version=2,
                    enabled_engines=["microsoft-edgetts"],
                    pantheon=self._base_pantheon(),
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # 400 : governance_mode invalide
        with self.assertRaises(HTTPException) as ctx:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(
                    version=2,
                    governance_mode="hybrid",
                    enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                    pantheon=self._base_pantheon(),
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # 400 : slot forced déduit pointant vers un moteur désactivé
        pantheon_disabled = self._base_pantheon()
        pantheon_disabled["MODEL_ZEPHYR"] = {
            "mode": "forced",
            "engine_id": "gemini-codeassist",
            "model_id": "gemini-helium",
            "params": {},
        }
        with self.assertRaises(HTTPException) as ctx:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(
                    version=2,
                    enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                    pantheon=pantheon_disabled,
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # 400 : governance_mode=forced sur moteur auth_schema sans credentials _admin
        with self.assertRaises(HTTPException) as ctx:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(
                    version=2,
                    governance_mode="forced",
                    enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                    pantheon=self._base_pantheon(),
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # 400 : slot obligatoire avec engine_id == ""
        pantheon_missing_req = self._base_pantheon()
        pantheon_missing_req["MODEL_APOLLO"] = {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}}
        with self.assertRaises(HTTPException) as ctx:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(
                    version=2,
                    enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                    pantheon=pantheon_missing_req,
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # 200 : governance_mode=per_user aligne un slot marqué forced et n'exige jamais de credentials _admin
        mixed_pantheon = self._base_pantheon()
        mixed_pantheon["MODEL_ZEPHYR"] = {
            "mode": "forced",
            "engine_id": "gemini-aistudio",
            "model_id": "gemini-helium",
            "params": {},
        }
        mixed_pantheon["MODEL_HERMES"] = {"mode": "per_user", "engine_id": "", "model_id": "", "params": {}}
        put_res = await admin_mod.put_admin_models(
            admin_mod.AdminModelsConfigPayload(
                version=2,
                governance_mode="per_user",
                enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                engine_options={"gemini-aistudio": {"service_tier": "auto"}},
                pantheon=mixed_pantheon,
            ),
            request=None,
            user=admin,
        )
        self.assertTrue(put_res["ok"])
        self.assertEqual(put_res["config"]["version"], 2)
        self.assertEqual(put_res["config"]["governance_mode"], "per_user")
        self.assertTrue(all(s["mode"] == "per_user" for s in put_res["config"]["pantheon"].values()))
        reloaded = load_admin_models_config()
        self.assertEqual(reloaded["governance_mode"], "per_user")
        self.assertEqual(reloaded["enabled_engines"], ["gemini-aistudio", "microsoft-edgetts"])
        self.assertEqual(reloaded["engine_options"]["gemini-aistudio"]["service_tier"], "auto")

        # 400 : bascule governance_mode=forced sans pantheon valide les slots existants et exige credentials _admin
        with self.assertRaises(HTTPException) as ctx_switch:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(governance_mode="forced"),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx_switch.exception.status_code, 400)

    async def test_2_admin_central_credentials_and_model_discovery(self) -> None:
        """3. Credentials centraux isolés dans _admin + découverte modèles admin."""
        from engines import get_engine

        admin_mod, _ = self._load_auth_routers()
        admin = SimpleNamespace(id="u_admin", role="admin")
        fake_admin_key = "fake-test-admin-key-0001"

        cred_res = await admin_mod.put_admin_engine_credentials(
            "gemini-aistudio",
            admin_mod.EngineCredentialsPayload(
                api_key=fake_admin_key,
                slot="primary",
                validate_credentials=False,
            ),
            request=None,
            user=admin,
        )
        self.assertEqual(cred_res["status"], "ok")
        self.assertNotIn(fake_admin_key, json.dumps(cred_res))

        # Vérifie isolation stricte : présent dans _admin, absent chez u1
        admin_sm = EchoStateManager(echo_paths.ECHO_ADMIN_CRED_UID, db_root_dir=str(self.system_root))
        user_sm = EchoStateManager("u1", db_root_dir=str(self.users_root))
        self.assertIsNotNone(admin_sm.get_engine_credentials("gemini-aistudio"))
        self.assertIsNone(user_sm.get_engine_credentials("gemini-aistudio"))

        # Maintenant PUT en governance_mode=forced réussit et harmonise tous les slots
        put_forced = await admin_mod.put_admin_models(
            admin_mod.AdminModelsConfigPayload(
                version=2,
                governance_mode="forced",
                enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                pantheon=self._base_pantheon(),
            ),
            request=None,
            user=admin,
        )
        self.assertTrue(put_forced["ok"])
        self.assertEqual(put_forced["config"]["governance_mode"], "forced")
        self.assertTrue(all(s["mode"] == "forced" for s in put_forced["config"]["pantheon"].values()))

        # Découverte modèles déléguée avec (_admin, system_root)
        fake_models = [{"id": "m-admin-1", "label": "M Admin", "roles": ["chat"]}]
        eng = get_engine("gemini-aistudio")
        with patch.object(eng, "discover_models", AsyncMock(return_value=fake_models)) as m_disc:
            disc_res = await admin_mod.get_admin_engine_models(
                "gemini-aistudio", role="chat", request=None, user=admin
            )
            self.assertEqual(disc_res["models"], fake_models)
            m_disc.assert_awaited_once_with(
                echo_paths.ECHO_ADMIN_CRED_UID,
                role="chat",
                users_root=str(self.system_root),
            )

        # DELETE supprime dans _admin
        del_res = await admin_mod.delete_admin_engine_credentials(
            "gemini-aistudio", field_key=None, slot="primary", request=None, user=admin
        )
        self.assertEqual(del_res["status"], "deleted")
        self.assertIsNone(admin_sm.get_engine_credentials("gemini-aistudio"))

    async def test_3_llm_auth_status_bindings_and_model_discovery(self) -> None:
        """4-6. GET /status sans fuite admin, PUT /bindings 403/null/engine_options, GET /models 403/200."""
        from engines import get_engine

        admin_mod, llm_mod = self._load_auth_routers()
        admin = SimpleNamespace(id="u_admin", role="admin")
        user = SimpleNamespace(id="u_user_v2", email="u2@test.local", name="User V2")
        fake_admin_key = "fake-test-admin-secret-9999"

        await admin_mod.put_admin_engine_credentials(
            "gemini-aistudio",
            admin_mod.EngineCredentialsPayload(
                api_key=fake_admin_key,
                slot="primary",
                validate_credentials=False,
            ),
            request=None,
            user=admin,
        )
        pantheon = self._base_pantheon()
        pantheon["MODEL_ZEPHYR"]["params"] = {"service_tier": "auto"}
        await admin_mod.put_admin_models(
            admin_mod.AdminModelsConfigPayload(
                version=2,
                governance_mode="forced",
                enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                pantheon=pantheon,
            ),
            request=None,
            user=admin,
        )

        # GET /status en mode forced : governance_mode exposé, pantheon_admin sans secrets, tous les slots verrouillés
        status = await llm_mod.get_llm_auth_status(refresh=False, request=None, user=user)
        self.assertEqual(status["governance_mode"], "forced")
        self.assertEqual({e["engine_id"] for e in status["engines"]}, {"gemini-aistudio", "microsoft-edgetts"})
        self.assertNotIn("gemini-codeassist", {e["engine_id"] for e in status["engines"]})

        pa_dump = json.dumps(status["pantheon_admin"])
        self.assertNotIn(fake_admin_key, pa_dump)
        for forbidden in ("email", "project_id", "tenant_id", "credentials", "api_key"):
            self.assertNotIn(forbidden, pa_dump)
        self.assertTrue(all(slot["mode"] == "forced" for slot in status["pantheon_admin"].values()))

        eff_z = status["effective_bindings"]["MODEL_ZEPHYR"]
        self.assertEqual(eff_z["mode"], "forced")
        self.assertFalse(eff_z["requires_user_auth"])
        self.assertTrue(eff_z["configured"])
        self.assertIn("max_input_tokens", eff_z)
        for internal_k in ("_binding_mode", "_cred_user_id", "_cred_users_root"):
            self.assertNotIn(internal_k, eff_z["params"])
            self.assertNotIn(internal_k, eff_z["options"])

        eff_af = status["effective_bindings"]["MODEL_APOLLO"]
        self.assertEqual(eff_af["mode"], "forced")
        self.assertFalse(eff_af["requires_user_auth"])
        self.assertTrue(eff_af["configured"])

        # PUT /bindings en mode forced : 403 sur engine_options, pantheon_overrides et bindings (non-null ET null)
        for blocked_payload in (
            llm_mod.UserBindingsPayload(engine_options={"gemini-aistudio": {"service_tier": "priority"}}),
            llm_mod.UserBindingsPayload(
                pantheon_overrides={"MODEL_ZEPHYR": {"engine_id": "gemini-aistudio", "model_id": "gemini-helium"}}
            ),
            llm_mod.UserBindingsPayload(pantheon_overrides={"MODEL_ZEPHYR": None}),
            llm_mod.UserBindingsPayload(bindings={"CHAT_ENGINE": {"engine_id": "gemini-aistudio"}}),
            llm_mod.UserBindingsPayload(bindings={"MODEL_APOLLO": None}),
        ):
            with self.assertRaises(HTTPException) as ctx_forced:
                await llm_mod.put_user_bindings(blocked_payload, request=None, user=user)
            self.assertEqual(ctx_forced.exception.status_code, 403)

        # Bascule en mode per_user strict : les identifiants _admin ne sont JAMAIS utilisés
        await admin_mod.put_admin_models(
            admin_mod.AdminModelsConfigPayload(
                version=2,
                governance_mode="per_user",
                enabled_engines=["gemini-aistudio", "microsoft-edgetts"],
                pantheon=pantheon,
            ),
            request=None,
            user=admin,
        )
        status_pu = await llm_mod.get_llm_auth_status(refresh=False, request=None, user=user)
        self.assertEqual(status_pu["governance_mode"], "per_user")
        self.assertTrue(all(slot["mode"] == "per_user" for slot in status_pu["pantheon_admin"].values()))
        eff_a = status_pu["effective_bindings"]["MODEL_APOLLO"]
        self.assertEqual(eff_a["mode"], "per_user")
        self.assertTrue(eff_a["requires_user_auth"])
        self.assertFalse(eff_a["configured"])

        # PUT /bindings : 403 sur moteur désactivé
        with self.assertRaises(HTTPException) as ctx_disabled:
            await llm_mod.put_user_bindings(
                llm_mod.UserBindingsPayload(
                    pantheon_overrides={"MODEL_APOLLO": {"engine_id": "gemini-codeassist", "model_id": "gemini-helium"}}
                ),
                request=None,
                user=user,
            )
        self.assertEqual(ctx_disabled.exception.status_code, 403)

        # PUT /bindings : sauvegarde engine_options + override per_user, puis null supprime l'override
        save_res = await llm_mod.put_user_bindings(
            llm_mod.UserBindingsPayload(
                engine_options={"gemini-aistudio": {"service_tier": "priority"}},
                pantheon_overrides={"MODEL_APOLLO": {"engine_id": "gemini-aistudio", "model_id": "gemini-3.5-flash-lite"}},
            ),
            request=None,
            user=user,
        )
        self.assertEqual(save_res["user_engine_options"]["gemini-aistudio"]["service_tier"], "priority")
        self.assertIn("ENGINE_OPTIONS:gemini-aistudio", save_res["user_model_bindings"])
        self.assertEqual(save_res["user_bindings"]["MODEL_APOLLO"]["tech_model_id"], "gemini-3.5-flash-lite")

        clear_res = await llm_mod.put_user_bindings(
            llm_mod.UserBindingsPayload(pantheon_overrides={"MODEL_APOLLO": None}),
            request=None,
            user=user,
        )
        self.assertNotIn("MODEL_APOLLO", clear_res["user_bindings"])
        self.assertEqual(clear_res["effective_bindings"]["MODEL_APOLLO"]["engine_id"], "gemini-aistudio")
        self.assertEqual(clear_res["effective_bindings"]["MODEL_APOLLO"]["model_id"], "gemini-helium")

        # GET /engines/{engine_id}/models : 403 désactivé, 200 activé
        with self.assertRaises(HTTPException) as ctx_m403:
            await llm_mod.get_engine_models("gemini-codeassist", role="chat", request=None, user=user)
        self.assertEqual(ctx_m403.exception.status_code, 403)

        fake_user_models = [{"id": "m-user-1", "label": "M User", "roles": ["chat"]}]
        eng = get_engine("gemini-aistudio")
        with patch.object(eng, "discover_models", AsyncMock(return_value=fake_user_models)) as m_disc_u:
            m_res = await llm_mod.get_engine_models("gemini-aistudio", role="chat", request=None, user=user)
            self.assertEqual(m_res["models"], fake_user_models)
            m_disc_u.assert_awaited_once_with("u_user_v2", role="chat", users_root=None)

    async def test_4_chat_actions_compact_uses_dynamic_max_context(self) -> None:
        """7. chat_actions.post_compact_chat calcule current_pct sur resolve_max_context_tokens()."""
        stubs = _make_owui_common_stubs(user_obj=SimpleNamespace(id="u1", role="user"))
        stubs["echo_server.echo.http_utils"].resolve_authorized_chat_owner = AsyncMock(
            return_value=("u1", "u1", SimpleNamespace(id="c_dyn_1", meta={}))
        )
        cw_mod = types.ModuleType("echo_server.echo.chat_windowing")
        cw_mod.extract_older_window_slice = lambda *_a, **_kw: {}
        stubs["echo_server.echo.chat_windowing"] = cw_mod

        internal_pkg = types.ModuleType("open_webui.internal")
        db_mod = types.ModuleType("open_webui.internal.db")
        db_mod.get_async_session = lambda: None
        stubs["open_webui.internal"] = internal_pkg
        stubs["open_webui.internal.db"] = db_mod

        cm_mod = types.ModuleType("open_webui.models.chat_messages")
        cm_mod.ChatMessages = MagicMock()
        stubs["open_webui.models.chat_messages"] = cm_mod

        sqla_pkg = types.ModuleType("sqlalchemy")
        sqla_ext = types.ModuleType("sqlalchemy.ext")
        sqla_async = types.ModuleType("sqlalchemy.ext.asyncio")
        sqla_async.AsyncSession = object
        stubs["sqlalchemy"] = sqla_pkg
        stubs["sqlalchemy.ext"] = sqla_ext
        stubs["sqlalchemy.ext.asyncio"] = sqla_async

        ca_mod = _load_isolated_module(
            "test_lot3_chat_actions",
            BACKEND_DIR / "echo_server" / "echo" / "routers" / "chat_actions.py",
            stubs,
        )
        with patch.object(ca_mod, "wait_for_chat_clone", AsyncMock()), patch.object(
            ca_mod, "ensure_echo_session_environment", lambda *_a, **_kw: None
        ), patch.object(
            ca_mod.EchoCompactionEngine,
            "resolve_max_context_tokens",
            return_value=32768,
        ) as m_ctx, patch.object(
            ca_mod.EchoCompactionEngine,
            "prepare_compaction_context",
            AsyncMock(return_value={"eligible": False, "current_tokens": 16384}),
        ):
            res = await ca_mod.post_compact_chat(
                "c_dyn_1",
                request=None,
                user=SimpleNamespace(id="u1", role="user"),
            )
            m_ctx.assert_called_once_with("u1", "c_dyn_1")
            self.assertFalse(res["ok"])
            self.assertAlmostEqual(res["current_pct"], 50.0, places=1)

    def test_5_build_engine_status_list_sorted_alphabetically(self) -> None:
        """Tri alphabétique (label.lower(), engine_id) dans build_engine_status_list (filter_enabled True/False)."""
        stubs = _make_owui_common_stubs()
        helpers_mod = stubs["echo_server.echo.routers._engine_auth_helpers"]

        def _make_fake_spec(engine_id: str, label: str):
            return SimpleNamespace(
                engine_id=engine_id,
                label=label,
                auth_schema=None,
                to_public_dict=lambda eid=engine_id, lbl=label: {
                    "engine_id": eid,
                    "label": lbl,
                    "custom_options": [],
                    "models": {},
                    "roles": ["chat"],
                },
            )

        fake_specs = {
            "z_eng": _make_fake_spec("z_eng", "Zeta"),
            "a_upper": _make_fake_spec("a_upper", "Alpha"),
            "b_eng": _make_fake_spec("b_eng", "beta"),
            "a_lower": _make_fake_spec("a_lower", "alpha"),
        }
        fake_engine = SimpleNamespace(
            get_auth_status=lambda *_a, **_kw: {"configured": False, "auth_required": False}
        )

        with patch.object(helpers_mod, "discover_engines", return_value=fake_specs), patch.object(
            helpers_mod, "get_engine", return_value=fake_engine
        ), patch.object(
            helpers_mod, "apply_admin_overrides_to_engine_dict", side_effect=lambda d, _cfg: dict(d)
        ):
            # filter_enabled=True avec enabled_engines dans le désordre inverse
            res_enabled = helpers_mod.build_engine_status_list(
                "u1",
                str(self.users_root),
                {"enabled_engines": ["z_eng", "b_eng", "a_upper", "a_lower"]},
                filter_enabled=True,
            )
            self.assertEqual(
                [e["engine_id"] for e in res_enabled],
                ["a_lower", "a_upper", "b_eng", "z_eng"],
            )

            # filter_enabled=False trie tous les moteurs découverts
            res_all = helpers_mod.build_engine_status_list(
                "u1",
                str(self.users_root),
                {"enabled_engines": ["z_eng"]},
                filter_enabled=False,
            )
            self.assertEqual(
                [e["engine_id"] for e in res_all],
                ["a_lower", "a_upper", "b_eng", "z_eng"],
            )
            self.assertEqual([e["enabled"] for e in res_all], [False, False, False, True])

    async def test_6_aistudio_freeform_and_empty_forced_in_admin_router(self) -> None:
        """gemini-aistudio accepte ID libre et model_id vide en forced ; gemini-codeassist reste static."""
        admin_mod, _ = self._load_auth_routers()
        admin = SimpleNamespace(id="u_admin", role="admin")
        admin_sm = EchoStateManager(echo_paths.ECHO_ADMIN_CRED_UID, db_root_dir=str(self.system_root))
        admin_sm.save_engine_credentials("gemini-aistudio", "secret_slots", {"primary_api_key": "fake-test-admin-key-0006"})
        admin_sm.save_engine_credentials("gemini-codeassist", "oauth2_pkce", {"refresh_token": "fake-rt"})

        pantheon_free = self._base_pantheon(engine_id="gemini-aistudio", model_id="gemini-2.5-custom")
        pantheon_free["MODEL_ZEPHYR"]["model_id"] = ""
        res_ok = await admin_mod.put_admin_models(
            admin_mod.AdminModelsConfigPayload(
                version=2,
                governance_mode="forced",
                enabled_engines=["gemini-aistudio", "gemini-codeassist", "microsoft-edgetts"],
                pantheon=pantheon_free,
            ),
            request=None,
            user=admin,
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["config"]["pantheon"]["MODEL_APOLLO"]["model_id"], "gemini-2.5-custom")

        pantheon_ca_bad = self._base_pantheon(engine_id="gemini-codeassist", model_id="unknown-static-model")
        with self.assertRaises(HTTPException) as ctx:
            await admin_mod.put_admin_models(
                admin_mod.AdminModelsConfigPayload(
                    version=2,
                    governance_mode="forced",
                    enabled_engines=["gemini-aistudio", "gemini-codeassist", "microsoft-edgetts"],
                    pantheon=pantheon_ca_bad,
                ),
                request=None,
                user=admin,
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_7_aggregate_pkce_flow_picks_most_recent_finished_at(self) -> None:
        """aggregate_pkce_flow choisit le flux terminé le plus récent, ou actif prioritairement."""
        stubs = _make_owui_common_stubs()
        helpers_mod = stubs["echo_server.echo.routers._engine_auth_helpers"]

        ca_flow = {
            "engine_id": "gemini-codeassist",
            "active": False,
            "last_result": {"success": False, "message": "old", "finished_at": 100.0},
        }
        vx_flow = {
            "engine_id": "gemini-vertex",
            "active": False,
            "last_result": {"success": False, "message": "new", "finished_at": 200.0},
        }
        engines_list = [
            {"engine_id": "gemini-codeassist", "auth": {"pkce_flow": ca_flow}},
            {"engine_id": "gemini-vertex", "auth": {"pkce_flow": vx_flow}},
        ]
        res = helpers_mod.aggregate_pkce_flow(engines_list)
        self.assertEqual(res["engine_id"], "gemini-vertex")
        self.assertEqual(res["last_result"]["finished_at"], 200.0)

        active_flow = {"engine_id": "gemini-codeassist", "active": True, "last_result": None}
        engines_active = [
            {"engine_id": "gemini-vertex", "auth": {"pkce_flow": vx_flow}},
            {"engine_id": "gemini-codeassist", "auth": {"pkce_flow": active_flow}},
        ]
        self.assertEqual(helpers_mod.aggregate_pkce_flow(engines_active)["engine_id"], "gemini-codeassist")


if __name__ == "__main__":
    unittest.main()
