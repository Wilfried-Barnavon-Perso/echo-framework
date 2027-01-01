# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: Tests anti-régression Routeurs FastAPI Multi-Instances Moteurs
author: Wilfried BARNAVON
version: 6.63.3.1
description: Validation isolée CRUD admin/user, verrou de concurrence, garde 409 forced, isolation 403/per_user, reset et télémétrie.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.63.3.1: Création de la suite anti-régression Lot 2 (models_admin, llm_auth, _engine_auth_helpers, telemetry).

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from fastapi import HTTPException

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from _test_stubs import (  # noqa: E402
    load_telemetry_router as _shared_load_telemetry_router,
    patch_ephemeral_vault_key as _patch_ephemeral_vault_key,
)

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
ROUTERS_DIR = BACKEND_DIR / "echo_server" / "echo" / "routers"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

import echo_db_schema  # noqa: E402
import echo_paths  # noqa: E402
import echo_telemetry  # noqa: E402
from echo_paths import ECHO_ADMIN_CRED_UID, resolve_admin_engines_root  # noqa: E402
from echo_state_manager import EchoStateManager  # noqa: E402
from engines import (  # noqa: E402
    discover_engines,
    get_engine,
    invalidate_admin_models_config_cache,
)
from engines.engine_db import get_user_engine_db_path  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


def _load_isolated_module(mod_name: str, file_path: Path, stubs: dict[str, types.ModuleType]):
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return mod


def _make_router_stubs() -> dict[str, types.ModuleType]:
    owui_pkg = types.ModuleType("open_webui")
    echo_pkg = types.ModuleType("echo_server.echo")
    models_pkg = types.ModuleType("open_webui.models")
    utils_pkg = types.ModuleType("open_webui.utils")

    http_utils_mod = types.ModuleType("echo_server.echo.http_utils")
    http_utils_mod.get_echo_verified_user = lambda: None
    http_utils_mod.resolve_api_lang = lambda *_a, **_kw: "fr"
    http_utils_mod.authenticate_echo_websocket = mock.AsyncMock(return_value=None)
    http_utils_mod.resolve_authorized_chat_owner = mock.AsyncMock(return_value=("u1", "u1", None))

    runtime_mod = types.ModuleType("echo_server.echo.runtime")
    runtime_mod.ensure_echo_sys_path = lambda: None

    identity_mod = types.ModuleType("echo_server.echo.identity_bridge")
    identity_mod.ensure_user_identity_db = lambda uid, *_a, **_kw: echo_db_schema.ensure_db(
        echo_paths.get_echo_identity_db_path(uid),
        echo_db_schema.DB_KIND_IDENTITY,
    )

    chats_mod = types.ModuleType("open_webui.models.chats")
    chats_mod.Chats = mock.MagicMock()
    chats_mod.is_channel_chat = lambda *_a, **_kw: False

    auth_mod = types.ModuleType("echo_server.auth")
    auth_mod.get_verified_user = lambda: None

    routers_pkg = types.ModuleType("echo_server.echo.routers")
    routers_pkg.__path__ = [str(ROUTERS_DIR)]

    stubs: dict[str, types.ModuleType] = {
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
        ROUTERS_DIR / "_engine_auth_helpers.py",
        stubs,
    )
    stubs["echo_server.echo.routers._engine_auth_helpers"] = helpers_mod
    return stubs


def _load_routers() -> tuple[Any, Any, Any, Any]:
    stubs = _make_router_stubs()
    helpers_mod = stubs["echo_server.echo.routers._engine_auth_helpers"]
    models_admin_mod = _load_isolated_module(
        "echo_models_admin_multi_inst_test",
        ROUTERS_DIR / "models_admin.py",
        stubs,
    )
    llm_auth_mod = _load_isolated_module(
        "echo_llm_auth_multi_inst_test",
        ROUTERS_DIR / "llm_auth.py",
        stubs,
    )
    telemetry_mod = _shared_load_telemetry_router(
        "echo_telemetry_multi_inst_test",
        restore_sys_path=True,
    )
    return helpers_mod, models_admin_mod, llm_auth_mod, telemetry_mod


def _make_fake_request(host: str = "localhost:8080") -> Any:
    return SimpleNamespace(headers={"host": host, "accept-language": "fr"})


def _build_full_pantheon(engine_id: str, model_id: str, *, mode: str = "per_user") -> dict[str, dict[str, Any]]:
    return {
        "MODEL_ZEPHYR": {"mode": mode, "engine_id": engine_id, "model_id": model_id, "params": {}},
        "MODEL_APOLLO": {"mode": mode, "engine_id": engine_id, "model_id": model_id, "params": {}},
        "MODEL_PROMETHEUS": {"mode": mode, "engine_id": engine_id, "model_id": model_id, "params": {}},
        "MODEL_ATHENA": {"mode": mode, "engine_id": engine_id, "model_id": model_id, "params": {}},
        "MODEL_DIONYSOS": {"mode": mode, "engine_id": "", "model_id": "", "params": {}},
        "MODEL_HERMES": {"mode": mode, "engine_id": "", "model_id": "", "params": {}},
        "MODEL_PEITHO": {"mode": mode, "engine_id": "", "model_id": "", "params": {}},
        "MODEL_HEPHAESTUS": {"mode": mode, "engine_id": "", "model_id": "", "params": {}},
    }


def _find_engine(engines_list: list[dict[str, Any]], engine_id: str) -> dict[str, Any]:
    for item in engines_list:
        if item.get("engine_id") == engine_id:
            return item
    raise AssertionError(f"Moteur introuvable dans la réponse: {engine_id}")


class TestEngineMultiInstancesRouters(unittest.IsolatedAsyncioTestCase):
    """Couvre les 5 groupes de tests du Lot 2 (routeurs FastAPI multi-instances)."""

    def setUp(self) -> None:
        _patch_ephemeral_vault_key(self)
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmpdir.name)
        self.data_dir = self.root / "data"
        self.users_root = self.data_dir / "users"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.users_root.mkdir(parents=True, exist_ok=True)
        self.webui_db = self.data_dir / "webui.db"
        with closing(sqlite3.connect(self.webui_db)) as conn:
            conn.execute(
                "CREATE TABLE config (id INTEGER PRIMARY KEY, key TEXT UNIQUE, value TEXT, updated_at INTEGER)"
            )
            conn.execute("CREATE TABLE IF NOT EXISTS user (id TEXT PRIMARY KEY, name TEXT, email TEXT)")
            conn.commit()

        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "DATA_DIR": str(self.data_dir),
                "ECHO_DATA_DIR": str(self.data_dir),
                "ECHO_USERS_ROOT": str(self.users_root),
            },
        )
        self._env_patch.start()
        self._path_patches = [
            mock.patch.object(echo_paths, "ECHO_DATA_DIR", str(self.data_dir), create=True),
            mock.patch.object(echo_paths, "ECHO_USERS_ROOT", str(self.users_root), create=True),
            mock.patch.object(echo_paths, "ECHO_SYSTEM_ENGINES_ROOT", str(self.data_dir / "system"), create=True),
            mock.patch("engines.engine_db.ECHO_USERS_ROOT", str(self.users_root)),
        ]
        for p in self._path_patches:
            p.start()
        invalidate_admin_models_config_cache()
        self.helpers_mod, self.models_admin, self.llm_auth, self.telemetry_mod = _load_routers()
        self.admin_user = SimpleNamespace(id="admin-1", role="admin", email="admin@example.com", name="Admin")
        self.user_a = SimpleNamespace(id="user-a", role="user", email="a@example.com", name="User A")
        self.user_b = SimpleNamespace(id="user-b", role="user", email="b@example.com", name="User B")
        self.req = _make_fake_request()

    def tearDown(self) -> None:
        invalidate_admin_models_config_cache()
        for p in reversed(self._path_patches):
            p.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    async def test_01_admin_crud_and_status_metadata(self) -> None:
        """1. Admin CRUD complet, métadonnées build_engine_status_list, 400 et 404."""
        ma = self.models_admin
        hlp = self.helpers_mod

        resp = await ma.get_admin_models(request=self.req, user=self.admin_user)
        base_openai = _find_engine(resp["engines"], "openai-compat")
        for key in (
            "base_engine_id",
            "instance_index",
            "is_instance",
            "max_instances",
            "active_instances_count",
            "can_add_instance",
            "display_name",
            "label",
        ):
            self.assertIn(key, base_openai)
        self.assertEqual(base_openai["base_engine_id"], "openai-compat")
        self.assertEqual(base_openai["instance_index"], 1)
        self.assertFalse(base_openai["is_instance"])
        self.assertEqual(base_openai["max_instances"], 10)
        self.assertEqual(base_openai["active_instances_count"], 1)
        self.assertTrue(base_openai["can_add_instance"])

        c2 = await ma.create_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceCreatePayload(display_name="Alpha API"),
            request=self.req,
            user=self.admin_user,
        )
        self.assertEqual(c2["engine_id"], "openai-compat-2")
        self.assertEqual(c2["instance"]["display_name"], "Alpha API")
        self.assertTrue(c2["engine"]["is_instance"])

        c3 = await ma.create_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceCreatePayload(display_name="Beta API"),
            request=self.req,
            user=self.admin_user,
        )
        self.assertEqual(c3["engine_id"], "openai-compat-3")

        # Suppression de #2 puis réallocation du plus petit trou (#2).
        d2 = await ma.delete_admin_engine_instance("openai-compat-2", request=self.req, user=self.admin_user)
        self.assertEqual(d2, {"status": "deleted", "engine_id": "openai-compat-2"})
        c2_re = await ma.create_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceCreatePayload(display_name="Gamma API"),
            request=self.req,
            user=self.admin_user,
        )
        self.assertEqual(c2_re["engine_id"], "openai-compat-2")

        # Renommage #1 puis reset avec chaîne vide, et renommage #2.
        r1 = await ma.rename_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceRenamePayload(display_name="Primary API"),
            request=self.req,
            user=self.admin_user,
        )
        self.assertEqual(r1["display_name"], "Primary API")
        r1_reset = await ma.rename_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceRenamePayload(display_name=""),
            request=self.req,
            user=self.admin_user,
        )
        self.assertEqual(r1_reset["display_name"], "")
        self.assertEqual(r1_reset["label"], discover_engines()["openai-compat"].label)

        r2 = await ma.rename_admin_engine_instance(
            "openai-compat-2",
            hlp.EngineInstanceRenamePayload(display_name="Renamed Two"),
            request=self.req,
            user=self.admin_user,
        )
        self.assertEqual(r2["label"], "Renamed Two")

        # HTTP 400 : doublon insensible à la casse, caractères contrôle/bidi, > 48 chars.
        with self.assertRaises(HTTPException) as ctx:
            await ma.create_admin_engine_instance(
                "openai-compat",
                hlp.EngineInstanceCreatePayload(display_name="renamed two"),
                request=self.req,
                user=self.admin_user,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        for bad_name in ("bad\x07name", "bad\u202ename", "X" * 49):
            with self.assertRaises(HTTPException) as ctx:
                await ma.create_admin_engine_instance(
                    "openai-compat",
                    hlp.EngineInstanceCreatePayload(display_name=bad_name),
                    request=self.req,
                    user=self.admin_user,
                )
            self.assertEqual(ctx.exception.status_code, 400)

        # HTTP 400 : moteur non multi-instances.
        with self.assertRaises(HTTPException) as ctx:
            await ma.create_admin_engine_instance(
                "gemini-aistudio",
                hlp.EngineInstanceCreatePayload(display_name="Extra Gemini"),
                request=self.req,
                user=self.admin_user,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # HTTP 400 : cannot_delete_base_engine (#1).
        with self.assertRaises(HTTPException) as ctx:
            await ma.delete_admin_engine_instance("openai-compat", request=self.req, user=self.admin_user)
        self.assertEqual(ctx.exception.status_code, 400)

        # HTTP 404 : credentials / rename / delete sur instance inactive (#7).
        with self.assertRaises(HTTPException) as ctx:
            await ma.put_admin_engine_credentials(
                "openai-compat-7",
                hlp.EngineCredentialsPayload(
                    credentials={"base_url": "http://127.0.0.1:9999/v1"},
                    validate_credentials=False,
                ),
                request=self.req,
                user=self.admin_user,
            )
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            await ma.rename_admin_engine_instance(
                "openai-compat-7",
                hlp.EngineInstanceRenamePayload(display_name="Ghost"),
                request=self.req,
                user=self.admin_user,
            )
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            await ma.delete_admin_engine_instance("openai-compat-7", request=self.req, user=self.admin_user)
        self.assertEqual(ctx.exception.status_code, 404)

        # Création jusqu'à #10 (actuellement #2 et #3 existent), puis HTTP 400 max_instances_reached.
        for idx in range(4, 11):
            created = await ma.create_admin_engine_instance(
                "openai-compat",
                hlp.EngineInstanceCreatePayload(display_name=f"Inst {idx}"),
                request=self.req,
                user=self.admin_user,
            )
            self.assertEqual(created["engine_id"], f"openai-compat-{idx}")

        with self.assertRaises(HTTPException) as ctx:
            await ma.create_admin_engine_instance(
                "openai-compat",
                hlp.EngineInstanceCreatePayload(display_name="Overflow"),
                request=self.req,
                user=self.admin_user,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        full_status = await ma.get_admin_models(request=self.req, user=self.admin_user)
        base_full = _find_engine(full_status["engines"], "openai-compat")
        self.assertEqual(base_full["active_instances_count"], 10)
        self.assertFalse(base_full["can_add_instance"])

    async def test_02_admin_concurrent_instance_creation_lock(self) -> None:
        """2. Concurrence Admin séquencée par _ADMIN_CONFIG_WRITE_LOCK sans collision."""
        ma = self.models_admin
        hlp = self.helpers_mod
        orig_read = ma._read_admin_config_from_store
        orig_write = ma._write_admin_config_to_store

        async def _slow_read():
            cfg = await orig_read()
            await asyncio.sleep(0.01)
            return cfg

        async def _slow_write(normalized):
            await asyncio.sleep(0.01)
            await orig_write(normalized)

        with (
            mock.patch.object(ma, "_read_admin_config_from_store", side_effect=_slow_read),
            mock.patch.object(ma, "_write_admin_config_to_store", side_effect=_slow_write),
        ):
            res_a, res_b = await asyncio.gather(
                ma.create_admin_engine_instance(
                    "openai-compat",
                    hlp.EngineInstanceCreatePayload(display_name="Concurrent A"),
                    request=self.req,
                    user=self.admin_user,
                ),
                ma.create_admin_engine_instance(
                    "openai-compat",
                    hlp.EngineInstanceCreatePayload(display_name="Concurrent B"),
                    request=self.req,
                    user=self.admin_user,
                ),
            )

        self.assertEqual({res_a["engine_id"], res_b["engine_id"]}, {"openai-compat-2", "openai-compat-3"})
        status = await ma.get_admin_models(request=self.req, user=self.admin_user)
        instances = status["config"]["engine_instances"]
        self.assertIn("openai-compat-2", instances)
        self.assertIn("openai-compat-3", instances)

    async def test_03_admin_forced_governance_409_and_cleanup(self) -> None:
        """3. Mode forced admin, préservation engine_instances, garde 409 et purge complète."""
        ma = self.models_admin
        hlp = self.helpers_mod

        await ma.create_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceCreatePayload(display_name="Forced Endpoint"),
            request=self.req,
            user=self.admin_user,
        )
        await ma.put_admin_engine_credentials(
            "openai-compat-2",
            hlp.EngineCredentialsPayload(
                credentials={"base_url": "http://127.0.0.1:8002/v1", "api_key": "sk-test-admin"},
                validate_credentials=False,
            ),
            request=self.req,
            user=self.admin_user,
        )
        # PUT /admin/models sans payload.engine_instances -> préserve openai-compat-2.
        pantheon = _build_full_pantheon("openai-compat-2", "gpt-4o-mini", mode="forced")
        saved = await ma.put_admin_models(
            ma.AdminModelsConfigPayload(
                governance_mode="forced",
                enabled_engines=["openai-compat"],
                engine_options={"openai-compat-2": {"max_inflight": 4}},
                pantheon=pantheon,
            ),
            request=self.req,
            user=self.admin_user,
        )
        self.assertIn("openai-compat-2", saved["config"]["engine_instances"])
        self.assertEqual(saved["config"]["engine_options"]["openai-compat-2"], {"max_inflight": 4})

        # Garde HTTP 409 tant que le Panthéon forcé référence openai-compat-2.
        with self.assertRaises(HTTPException) as ctx:
            await ma.delete_admin_engine_instance("openai-compat-2", request=self.req, user=self.admin_user)
        self.assertEqual(ctx.exception.status_code, 409)

        # Création d'une base SQLite moteur _admin pour vérifier sa purge à la suppression.
        admin_root = resolve_admin_engines_root()
        db_path = Path(get_user_engine_db_path(ECHO_ADMIN_CRED_UID, "openai-compat-2", users_root=admin_root))
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.write_bytes(b"sqlite-placeholder")

        # Désassignation par passage en mode per_user.
        await ma.put_admin_models(
            ma.AdminModelsConfigPayload(
                governance_mode="per_user",
                enabled_engines=["openai-compat"],
                pantheon=_build_full_pantheon("openai-compat", "gpt-4o-mini", mode="per_user"),
            ),
            request=self.req,
            user=self.admin_user,
        )
        deleted = await ma.delete_admin_engine_instance("openai-compat-2", request=self.req, user=self.admin_user)
        self.assertEqual(deleted, {"status": "deleted", "engine_id": "openai-compat-2"})
        self.assertFalse(db_path.exists())
        self.assertFalse(get_engine("openai-compat-2").has_active_credentials(ECHO_ADMIN_CRED_UID, users_root=admin_root))

        after = await ma.get_admin_models(request=self.req, user=self.admin_user)
        self.assertNotIn("openai-compat-2", after["config"]["engine_instances"])
        self.assertNotIn("openai-compat-2", after["config"]["engine_options"])

    async def test_04_user_crud_per_user_guards_isolation_and_reset(self) -> None:
        """4. CRUD utilisateur (per_user), gardes 403 forced/disabled, isolation et reset."""
        ma = self.models_admin
        la = self.llm_auth
        hlp = self.helpers_mod

        # Prépare un nom admin sur #1 et un mode forced pour vérifier les gardes 403.
        await ma.rename_admin_engine_instance(
            "openai-compat",
            hlp.EngineInstanceRenamePayload(display_name="Admin Secret Label"),
            request=self.req,
            user=self.admin_user,
        )
        await ma.put_admin_engine_credentials(
            "openai-compat",
            hlp.EngineCredentialsPayload(
                credentials={"base_url": "http://127.0.0.1:8001/v1", "api_key": "sk-adm"},
                validate_credentials=False,
            ),
            request=self.req,
            user=self.admin_user,
        )
        await ma.put_admin_models(
            ma.AdminModelsConfigPayload(
                governance_mode="forced",
                enabled_engines=["openai-compat"],
                pantheon=_build_full_pantheon("openai-compat", "gpt-4o-mini", mode="forced"),
            ),
            request=self.req,
            user=self.admin_user,
        )

        # En mode forced, POST/PATCH/DELETE utilisateur -> HTTP 403.
        with self.assertRaises(HTTPException) as ctx:
            await la.create_user_engine_instance_route(
                "openai-compat",
                hlp.EngineInstanceCreatePayload(display_name="Denied"),
                request=self.req,
                user=self.user_a,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            await la.rename_user_engine_instance_route(
                "openai-compat",
                hlp.EngineInstanceRenamePayload(display_name="Denied"),
                request=self.req,
                user=self.user_a,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            await la.delete_user_engine_instance_route("openai-compat-2", request=self.req, user=self.user_a)
        self.assertEqual(ctx.exception.status_code, 403)

        # Passage en per_user avec ollama-client désactivé (seul openai-compat actif).
        await ma.put_admin_models(
            ma.AdminModelsConfigPayload(
                governance_mode="per_user",
                enabled_engines=["openai-compat"],
                pantheon=_build_full_pantheon("openai-compat", "gpt-4o-mini", mode="per_user"),
            ),
            request=self.req,
            user=self.admin_user,
        )

        # Moteur désactivé par admin -> HTTP 403.
        with self.assertRaises(HTTPException) as ctx:
            await la.create_user_engine_instance_route(
                "ollama-client",
                hlp.EngineInstanceCreatePayload(display_name="Disabled"),
                request=self.req,
                user=self.user_a,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        # Isolation stricte : le display_name admin sur #1 ne fuite pas côté utilisateur.
        status_a0 = await la.get_llm_auth_status(request=self.req, user=self.user_a)
        oa_a0 = _find_engine(status_a0["engines"], "openai-compat")
        self.assertEqual(oa_a0["display_name"], "")
        self.assertNotEqual(oa_a0["label"], "Admin Secret Label")

        # CRUD complet pour user-a + credentials + bindings (engine_options + pantheon_overrides).
        created = await la.create_user_engine_instance_route(
            "openai-compat",
            hlp.EngineInstanceCreatePayload(display_name="User A Second"),
            request=self.req,
            user=self.user_a,
        )
        self.assertEqual(created["engine_id"], "openai-compat-2")
        await la.rename_user_engine_instance_route(
            "openai-compat",
            hlp.EngineInstanceRenamePayload(display_name="User A Primary"),
            request=self.req,
            user=self.user_a,
        )
        await la.rename_user_engine_instance_route(
            "openai-compat-2",
            hlp.EngineInstanceRenamePayload(display_name="User A Two"),
            request=self.req,
            user=self.user_a,
        )
        await la.put_engine_credentials(
            "openai-compat-2",
            hlp.EngineCredentialsPayload(
                credentials={"base_url": "http://127.0.0.1:8012/v1", "api_key": "sk-user-a-2"},
                validate_credentials=False,
            ),
            request=self.req,
            user=self.user_a,
        )
        bound = await la.put_user_bindings(
            la.UserBindingsPayload(
                engine_options={"openai-compat-2": {"max_inflight": 2}},
                pantheon_overrides={
                    "MODEL_APOLLO": {"engine_id": "openai-compat-2", "model_id": "gpt-4o-mini", "params": {}}
                },
            ),
            request=self.req,
            user=self.user_a,
        )
        self.assertEqual(bound["user_bindings"]["MODEL_APOLLO"]["engine_id"], "openai-compat-2")
        self.assertEqual(bound["user_engine_options"]["openai-compat-2"]["max_inflight"], 2)

        # Les instances de user-a sont invisibles à user-b.
        status_b = await la.get_llm_auth_status(request=self.req, user=self.user_b)
        self.assertNotIn("openai-compat-2", [e["engine_id"] for e in status_b["engines"]])
        self.assertEqual(_find_engine(status_b["engines"], "openai-compat")["display_name"], "")

        # Suppression unitaire d'une instance #3.
        await la.create_user_engine_instance_route(
            "openai-compat",
            hlp.EngineInstanceCreatePayload(display_name="User A Temp"),
            request=self.req,
            user=self.user_a,
        )
        del_resp = await la.delete_user_engine_instance_route(
            "openai-compat-3",
            request=self.req,
            user=self.user_a,
        )
        self.assertEqual(del_resp, {"status": "deleted", "engine_id": "openai-compat-3"})

        # Création d'une base moteur locale pour #2 avant reset global.
        user_db_path = Path(get_user_engine_db_path(self.user_a.id, "openai-compat-2", users_root=str(self.users_root)))
        user_db_path.parent.mkdir(parents=True, exist_ok=True)
        user_db_path.write_bytes(b"sqlite-placeholder")

        reset_resp = await la.reset_llm_auth(request=self.req, user=self.user_a)
        self.assertEqual(reset_resp["status"], "reset")
        self.assertEqual(reset_resp["deleted"], 1)
        self.assertFalse(user_db_path.exists())
        self.assertFalse(get_engine("openai-compat-2").has_active_credentials(self.user_a.id))

        sm_a = EchoStateManager(user_id=self.user_a.id)
        self.assertEqual(sm_a.get_user_engine_instances(), {})
        bindings_after = sm_a.get_user_model_bindings()
        self.assertNotIn("ENGINE_OPTIONS:openai-compat-2", bindings_after)
        self.assertNotEqual((bindings_after.get("MODEL_APOLLO") or {}).get("engine_id"), "openai-compat-2")
        status_after = await la.get_llm_auth_status(request=self.req, user=self.user_a)
        self.assertEqual(_find_engine(status_after["engines"], "openai-compat")["display_name"], "")
        self.assertNotIn("openai-compat-2", [e["engine_id"] for e in status_after["engines"]])

    def test_05_telemetry_derived_instances_and_limit_100(self) -> None:
        """5. Télémétrie : ollama-client-2 reste non-PAYG, openai-compat-2 est PAYG, 35 buckets conservés."""
        tel_path = str(self.data_dir / "telemetry.db")
        now = time.time()
        self.assertTrue(
            echo_telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="ollama-client-2",
                model_id="qwen3:8b",
                input_tokens=100,
                output_tokens=50,
                cost_usd=0.25,
                duration_ms=120,
                status="ok",
                ts=now,
                db_path=tel_path,
            )
        )
        self.assertTrue(
            echo_telemetry.record_telemetry_event(
                kind="llm_turn",
                engine_id="openai-compat-2",
                model_id="gpt-4o-mini",
                input_tokens=100,
                output_tokens=50,
                cost_usd=0.05,
                duration_ms=200,
                status="ok",
                ts=now,
                db_path=tel_path,
            )
        )
        for i in range(33):
            self.assertTrue(
                echo_telemetry.record_telemetry_event(
                    kind="llm_turn",
                    engine_id="openai-compat-3",
                    model_id=f"model-{i:02d}",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=0.001,
                    duration_ms=20,
                    status="ok",
                    ts=now,
                    db_path=tel_path,
                )
            )

        with mock.patch.object(self.telemetry_mod, "get_telemetry_db_path", return_value=tel_path):
            summary = asyncio.run(
                self.telemetry_mod.get_telemetry_summary(
                    request=self.req,
                    days=14,
                    user=self.admin_user,
                )
            )

        by_engine = summary["by_engine"]
        self.assertEqual(len(by_engine), 35)
        buckets = {(row["engine_id"], row["model_id"]): row for row in by_engine}
        self.assertFalse(buckets[("ollama-client-2", "qwen3:8b")]["is_payg"])
        self.assertTrue(buckets[("openai-compat-2", "gpt-4o-mini")]["is_payg"])
        with contextlib.suppress(OSError):
            os.remove(tel_path)
