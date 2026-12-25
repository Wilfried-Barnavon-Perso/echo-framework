# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests de non-régression : déblocage Valves admin & désactivation FunctionHistory ECHO."""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest import mock

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, Field

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"


def _build_optional_dependency_stubs() -> dict[str, types.ModuleType]:
    """Fournit des stubs légers pour les paquets absents du venv local (ex: sqlalchemy, aiohttp)."""
    stubs: dict[str, types.ModuleType] = {}

    if importlib.util.find_spec("sqlalchemy") is None:
        sa_mod = types.ModuleType("sqlalchemy")
        sa_mod.JSON = object
        sa_mod.BigInteger = object
        sa_mod.Boolean = object
        sa_mod.String = object
        sa_mod.Text = object
        sa_mod.Column = lambda *args, **kwargs: None
        sa_mod.Index = lambda *args, **kwargs: None
        sa_mod.delete = lambda *args, **kwargs: None
        sa_mod.select = lambda *args, **kwargs: None
        sa_mod.update = lambda *args, **kwargs: None

        sa_ext = types.ModuleType("sqlalchemy.ext")
        sa_asyncio = types.ModuleType("sqlalchemy.ext.asyncio")
        sa_asyncio.AsyncSession = type("AsyncSession", (), {})

        stubs["sqlalchemy"] = sa_mod
        stubs["sqlalchemy.ext"] = sa_ext
        stubs["sqlalchemy.ext.asyncio"] = sa_asyncio

    if importlib.util.find_spec("aiohttp") is None:
        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.ClientTimeout = lambda *args, **kwargs: None
        aiohttp_mod.ClientSession = type("ClientSession", (), {})
        stubs["aiohttp"] = aiohttp_mod

    return stubs


def _load_module_from_file(mod_name: str, file_path: Path):
    """Charge dynamiquement un module Python depuis son chemin disque."""
    spec = importlib.util.spec_from_file_location(mod_name, file_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def _install_open_webui_stubs(models_functions_mod=None):
    """Installe les stubs open_webui minimaux requis par models/functions.py et routers/functions.py."""
    for name, mod in _build_optional_dependency_stubs().items():
        sys.modules[name] = mod

    owui_pkg = types.ModuleType("open_webui")
    sys.modules["open_webui"] = owui_pkg

    config_stub = types.ModuleType("open_webui.config")
    config_stub.CACHE_DIR = Path("/tmp")
    sys.modules["open_webui.config"] = config_stub

    constants_stub = types.ModuleType("open_webui.constants")

    class _ErrorMessages:
        NOT_FOUND = "Not found"
        ACCESS_PROHIBITED = "Access prohibited"

        @staticmethod
        def DEFAULT(err=None, msg=""):
            return f"{msg}: {err}" if err else msg

    constants_stub.ERROR_MESSAGES = _ErrorMessages
    sys.modules["open_webui.constants"] = constants_stub

    env_stub = types.ModuleType("open_webui.env")
    env_stub.AIOHTTP_CLIENT_SESSION_SSL = True
    env_stub.AIOHTTP_CLIENT_TIMEOUT = 10
    env_stub.ENABLE_FUNCTIONS = True
    sys.modules["open_webui.env"] = env_stub

    events_stub = types.ModuleType("open_webui.events")
    events_stub.EVENTS = types.SimpleNamespace(
        FUNCTION_VALVES_UPDATED="function:valves:updated",
        FUNCTION_CREATED="function:created",
        FUNCTION_UPDATED="function:updated",
        FUNCTION_DELETED="function:deleted",
    )
    events_stub.build_event = lambda *args, **kwargs: {}
    events_stub.dispatch_event_functions = mock.AsyncMock()
    events_stub.publish_event = mock.AsyncMock()
    events_stub.schedule_webhook_dispatch = lambda *args, **kwargs: None
    sys.modules["open_webui.events"] = events_stub

    internal_pkg = types.ModuleType("open_webui.internal")
    sys.modules["open_webui.internal"] = internal_pkg

    db_stub = types.ModuleType("open_webui.internal.db")
    db_stub.Base = type("Base", (), {})
    db_stub.JSONField = object

    async def _default_db():
        yield mock.MagicMock()

    class _AsyncDbCtx:
        def __init__(self, db=None):
            self.db = db

        async def __aenter__(self):
            return self.db

        async def __aexit__(self, exc_type, exc, tb):
            return False

    db_stub.get_async_session = _default_db
    db_stub.get_async_db_context = lambda db=None: _AsyncDbCtx(db)
    sys.modules["open_webui.internal.db"] = db_stub

    models_pkg = types.ModuleType("open_webui.models")
    sys.modules["open_webui.models"] = models_pkg

    fh_stub = types.ModuleType("open_webui.models.function_history")

    class _FunctionHistory:
        pass

    class _FunctionHistories:
        new_entry = mock.MagicMock()
        get_history_by_id = mock.AsyncMock(return_value=None)
        get_history_by_function_id = mock.AsyncMock(return_value=[])
        delete_history_entry = mock.AsyncMock(return_value=True)

    fh_stub.FunctionHistories = _FunctionHistories
    fh_stub.FunctionHistory = _FunctionHistory
    fh_stub.function_snapshot = lambda resource: {
        "name": getattr(resource, "name", None) if not isinstance(resource, dict) else resource.get("name"),
        "content": getattr(resource, "content", None) if not isinstance(resource, dict) else resource.get("content"),
    }
    fh_stub.function_diff = lambda before, after: {}
    sys.modules["open_webui.models.function_history"] = fh_stub

    users_stub = types.ModuleType("open_webui.models.users")

    class _UserResponse(BaseModel):
        id: str = ""

    class _UserSettings(BaseModel):
        pass

    users_stub.User = type("User", (), {})
    users_stub.UserResponse = _UserResponse
    users_stub.Users = type("Users", (), {})
    users_stub.UserSettings = _UserSettings
    sys.modules["open_webui.models.users"] = users_stub

    utils_pkg = types.ModuleType("open_webui.utils")
    sys.modules["open_webui.utils"] = utils_pkg

    valves_stub = types.ModuleType("open_webui.utils.valves")
    valves_stub.decrypt_valves = lambda v: v
    valves_stub.encrypt_valves = lambda v: v
    valves_stub.validate_valves = lambda module, valves: valves
    sys.modules["open_webui.utils.valves"] = valves_stub

    auth_stub = types.ModuleType("open_webui.utils.auth")

    async def _default_admin():
        return types.SimpleNamespace(id="admin-1", role="admin")

    async def _default_verified():
        return types.SimpleNamespace(id="user-1", role="user")

    auth_stub.get_admin_user = _default_admin
    auth_stub.get_verified_user = _default_verified
    sys.modules["open_webui.utils.auth"] = auth_stub

    plugin_stub = types.ModuleType("open_webui.utils.plugin")
    plugin_stub.get_function_contents_cache = mock.AsyncMock(return_value={})
    plugin_stub.get_function_module_from_cache = mock.AsyncMock()
    plugin_stub.get_functions_cache = mock.AsyncMock(return_value={})
    plugin_stub.load_function_module_by_id = mock.AsyncMock()
    plugin_stub.replace_imports = lambda content: content
    plugin_stub.resolve_valves_schema_options = lambda schema, *args, **kwargs: schema
    plugin_stub.set_function_module_in_cache = mock.AsyncMock()
    sys.modules["open_webui.utils.plugin"] = plugin_stub

    echo_pkg = types.ModuleType("open_webui.echo")
    sys.modules["open_webui.echo"] = echo_pkg

    echo_http_stub = types.ModuleType("open_webui.echo.http_utils")

    def _load_echo_i18n_stub():
        if "echo_i18n" in sys.modules:
            return sys.modules["echo_i18n"]
        return _load_module_from_file("echo_i18n", REPO_ROOT / "14-owui-libs" / "echo_i18n.py")

    echo_http_stub._load_echo_i18n = _load_echo_i18n_stub
    echo_http_stub.resolve_api_lang = lambda request=None: "fr"
    sys.modules["open_webui.echo.http_utils"] = echo_http_stub

    if models_functions_mod is not None:
        sys.modules["open_webui.models.functions"] = models_functions_mod

    return {
        "events": events_stub,
        "db": db_stub,
        "auth": auth_stub,
        "plugin": plugin_stub,
        "function_history": fh_stub,
    }


class TestFunctionsRouterValvesAndHistory(unittest.IsolatedAsyncioTestCase):
    """Vérifie le routeur /api/v1/functions : Valves éditables, mutations et historique bloqués."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._guard = ModuleIsolationGuard()
        cls._guard.snapshot()
        cls.stubs = _install_open_webui_stubs()
        cls.models_mod = _load_module_from_file(
            "open_webui.models.functions",
            BACKEND_DIR / "open_webui" / "models" / "functions.py",
        )
        cls.router_mod = _load_module_from_file(
            "open_webui.routers.functions",
            BACKEND_DIR / "open_webui" / "routers" / "functions.py",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._guard.restore()

    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(self.router_mod.router, prefix="/api/v1/functions")
        self.admin_user = types.SimpleNamespace(id="admin-1", role="admin")
        self.fake_db = mock.MagicMock()

        async def _override_admin():
            return self.admin_user

        async def _override_db():
            yield self.fake_db

        self.app.dependency_overrides[self.router_mod.get_admin_user] = _override_admin
        self.app.dependency_overrides[self.router_mod.get_async_session] = _override_db

    async def test_update_function_valves_by_id_allowed_for_admin(self) -> None:
        class _DummyValves(BaseModel):
            api_url: str = "http://default.local"
            timeout: int = 30

        fake_module = types.SimpleNamespace(Valves=_DummyValves)
        fake_function = types.SimpleNamespace(id="echo_pipe", name="Echo Pipe", valves={})

        get_fn_mock = mock.AsyncMock(return_value=fake_function)
        update_valves_mock = mock.AsyncMock(return_value={"api_url": "http://echo.local", "timeout": 60})
        get_cache_mock = mock.AsyncMock(return_value=(fake_module, "pipe", {}))
        publish_event_mock = mock.AsyncMock()

        with (
            mock.patch.object(self.router_mod.Functions, "get_function_by_id", get_fn_mock),
            mock.patch.object(self.router_mod.Functions, "update_function_valves_by_id", update_valves_mock),
            mock.patch.object(self.router_mod, "get_function_module_from_cache", get_cache_mock),
            mock.patch.object(self.router_mod, "publish_event", publish_event_mock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://test",
            ) as client:
                resp = await client.post(
                    "/api/v1/functions/id/echo_pipe/valves/update",
                    json={"api_url": "http://echo.local", "timeout": 60, "ignored_none": None},
                )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"api_url": "http://echo.local", "timeout": 60})
        update_valves_mock.assert_awaited_once_with(
            "echo_pipe",
            {"api_url": "http://echo.local", "timeout": 60},
            db=self.fake_db,
        )
        publish_event_mock.assert_awaited_once()
        _, call_kwargs = publish_event_mock.call_args
        self.assertEqual(
            publish_event_mock.call_args.args[1],
            self.router_mod.EVENTS.FUNCTION_VALVES_UPDATED,
        )
        self.assertEqual(call_kwargs["actor"], self.admin_user)
        self.assertEqual(call_kwargs["subject_id"], "echo_pipe")

    async def test_structural_mutations_still_blocked_403(self) -> None:
        form_payload = {
            "id": "echo_pipe",
            "name": "Echo Pipe",
            "content": "class Pipe: pass",
            "meta": {"description": "test"},
        }
        blocked_requests = [
            ("POST", "/api/v1/functions/load/url", {"json": {"url": "https://example.com/fn.py"}}),
            ("POST", "/api/v1/functions/sync", {"json": {"functions": []}}),
            ("POST", "/api/v1/functions/create", {"json": form_payload}),
            ("POST", "/api/v1/functions/id/echo_pipe/toggle", {}),
            ("POST", "/api/v1/functions/id/echo_pipe/toggle/global", {}),
            ("POST", "/api/v1/functions/id/echo_pipe/update", {"json": form_payload}),
            ("DELETE", "/api/v1/functions/id/echo_pipe/delete", {}),
        ]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            for method, path, kwargs in blocked_requests:
                resp = await client.request(method, path, **kwargs)
                self.assertEqual(resp.status_code, 403, f"Attendu 403 sur {method} {path}, reçu {resp.status_code}")
                self.assertEqual(resp.json()["detail"], "Fonctions ECHO gérées en lecture seule.")

    async def test_function_history_endpoints_disabled_403(self) -> None:
        history_requests = [
            ("GET", "/api/v1/functions/id/echo_pipe/history", {}),
            ("GET", "/api/v1/functions/id/echo_pipe/history/diff?from_id=v1&to_id=v2", {}),
            ("GET", "/api/v1/functions/id/echo_pipe/history/v1", {}),
            ("DELETE", "/api/v1/functions/id/echo_pipe/history/v1", {}),
            ("POST", "/api/v1/functions/id/echo_pipe/update/version", {"json": {"version_id": "v1"}}),
        ]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        ) as client:
            for method, path, kwargs in history_requests:
                resp = await client.request(method, path, **kwargs)
                self.assertEqual(resp.status_code, 403, f"Attendu 403 sur {method} {path}, reçu {resp.status_code}")
                self.assertEqual(
                    resp.json()["detail"],
                    "Historique des versions de fonctions désactivé dans ECHO.",
                )


class TestFunctionsModelWriteFunction(unittest.IsolatedAsyncioTestCase):
    """Vérifie que _write_function ne crée pas d'historique et préserve les valves existantes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._guard = ModuleIsolationGuard()
        cls._guard.snapshot()
        cls.stubs = _install_open_webui_stubs()
        cls.models_mod = _load_module_from_file(
            "open_webui.models.functions",
            BACKEND_DIR / "open_webui" / "models" / "functions.py",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._guard.restore()

    async def test_write_function_sync_skips_history_and_preserves_valves(self) -> None:
        stored_valves = {"timeout": 42, "api_key": "secret-token"}
        resource = types.SimpleNamespace(
            id="echo_pipe",
            version_id=None,
            user_id="admin-1",
            name="Echo Pipe",
            type="pipe",
            content="old_content",
            meta={"description": "old"},
            valves=dict(stored_valves),
            is_active=True,
            is_global=True,
            updated_at=100,
            created_at=100,
        )
        session = mock.MagicMock()
        table = self.models_mod.FunctionsTable()

        with mock.patch.object(
            self.models_mod.FunctionHistories,
            "new_entry",
            mock.MagicMock(),
        ) as new_entry_mock:
            await table._write_function(
                session,
                resource,
                {
                    "name": "Echo Pipe",
                    "content": "new_content_from_disk",
                    "meta": {"description": "updated"},
                    "commit_message": "bootstrap sync",
                },
                user_id="admin-1",
            )

        new_entry_mock.assert_not_called()
        session.add.assert_not_called()
        self.assertIsNone(resource.version_id)
        self.assertEqual(resource.content, "new_content_from_disk")
        self.assertEqual(resource.valves, stored_valves)
        self.assertFalse(hasattr(resource, "commit_message"))


class TestEchoFunctionsValvesPolicy(unittest.TestCase):
    """Vérifie la politique Valves des 11 fonctions ECHO sur disque et _has_visible_valves."""

    ECHO_FUNCTION_PATHS = (
        "10-owui-pipes/echo_orchestrator.py",
        "11-owui-filters/build_environment_domain.py",
        "11-owui-filters/codex_links_filter.py",
        "11-owui-filters/context_compaction_filter.py",
        "11-owui-filters/context_gauge_filter.py",
        "11-owui-filters/conversation_rag_filter.py",
        "11-owui-filters/new_context_filter.py",
        "11-owui-filters/user_native_context_filter.py",
        "11-owui-filters/window_manager_filter.py",
        "13-owui-actions/print_pdf_action.py",
        "15-owui-events/echo_chat_cloned_event.py",
    )

    PRIORITY_FILES = (
        "11-owui-filters/build_environment_domain.py",
        "11-owui-filters/codex_links_filter.py",
        "11-owui-filters/context_compaction_filter.py",
        "11-owui-filters/context_gauge_filter.py",
        "11-owui-filters/conversation_rag_filter.py",
        "11-owui-filters/new_context_filter.py",
        "11-owui-filters/user_native_context_filter.py",
        "11-owui-filters/window_manager_filter.py",
        "13-owui-actions/print_pdf_action.py",
    )

    JSON_SCHEMA_EXTRA_PRIORITY_FILES = (
        "11-owui-filters/codex_links_filter.py",
        "11-owui-filters/context_compaction_filter.py",
        "11-owui-filters/context_gauge_filter.py",
        "11-owui-filters/conversation_rag_filter.py",
        "11-owui-filters/user_native_context_filter.py",
        "11-owui-filters/window_manager_filter.py",
        "13-owui-actions/print_pdf_action.py",
    )

    REMOVED_VALVE_PATTERNS = (
        r"(?<!ECHO_)MAX_CONTEXT_SIZE",
        r"\bENABLE_CODEX_LINKS\b",
        r"\bshow_context_metrics\b",
        r"\bENABLE_CONVERSATION_RAG\b",
        r"\benable_window_manager\b",
        r"\bENABLE_CHAT_CLONING_SYNC\b",
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.has_visible_valves = staticmethod(cls._load_bootstrap_has_visible_valves())
        cls.default_max_office_mb = cls._load_constant_int(
            REPO_ROOT / "14-owui-libs" / "echo_constants.py",
            "DEFAULT_MAX_OFFICE_CONVERT_SIZE_MB",
        )

    @staticmethod
    def _load_bootstrap_has_visible_valves():
        bootstrap_path = BACKEND_DIR / "open_webui" / "echo" / "bootstrap.py"
        tree = ast.parse(bootstrap_path.read_text(encoding="utf-8"), filename=str(bootstrap_path))
        fn_node = next(
            (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_has_visible_valves"),
            None,
        )
        assert fn_node is not None, "_has_visible_valves introuvable dans bootstrap.py"
        mod_ast = ast.Module(body=[fn_node], type_ignores=[])
        ast.fix_missing_locations(mod_ast)
        ns: dict[str, Any] = {"Any": Any}
        exec(compile(mod_ast, str(bootstrap_path), "exec"), ns)
        return ns["_has_visible_valves"]

    @staticmethod
    def _load_constant_int(file_path: Path, name: str) -> int:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name:
                        return int(ast.literal_eval(node.value))
        raise AssertionError(f"Constante {name} introuvable dans {file_path}")

    def _find_valves_node(self, file_path: Path) -> ast.ClassDef | None:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        return next(
            (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "Valves"),
            None,
        )

    def _extract_valves_class(self, rel_path: str):
        file_path = REPO_ROOT / rel_path
        valves_node = self._find_valves_node(file_path)
        if valves_node is None:
            return None
        mod_ast = ast.Module(body=[valves_node], type_ignores=[])
        ast.fix_missing_locations(mod_ast)
        ns: dict[str, Any] = {
            "BaseModel": BaseModel,
            "Field": Field,
            "Optional": Optional,
            "Dict": Dict,
            "Any": Any,
            "DEFAULT_MAX_OFFICE_CONVERT_SIZE_MB": self.default_max_office_mb,
        }
        exec(compile(mod_ast, str(file_path), "exec"), ns)
        return ns["Valves"]

    def test_removed_valves_absent_from_source(self) -> None:
        for rel_path in self.ECHO_FUNCTION_PATHS:
            file_path = REPO_ROOT / rel_path
            self.assertTrue(file_path.is_file(), f"Fichier manquant : {file_path}")
            raw_content = file_path.read_text(encoding="utf-8")
            code_only = "\n".join(
                line for line in raw_content.splitlines() if not line.lstrip().startswith("#")
            )
            for pattern in self.REMOVED_VALVE_PATTERNS:
                matches = re.findall(pattern, code_only)
                self.assertEqual(
                    matches,
                    [],
                    f"Valve supprimée détectée dans {rel_path} (pattern {pattern}) : {matches}",
                )

    def test_echo_chat_cloned_event_has_no_valves_class(self) -> None:
        rel_path = "15-owui-events/echo_chat_cloned_event.py"
        valves_node = self._find_valves_node(REPO_ROOT / rel_path)
        self.assertIsNone(valves_node, f"{rel_path} ne doit plus définir de class Valves")
        self.assertFalse(self.has_visible_valves(types.SimpleNamespace()))

    def test_priority_fields_are_hidden_in_json_schema(self) -> None:
        for rel_path in self.PRIORITY_FILES:
            valves_cls = self._extract_valves_class(rel_path)
            self.assertIsNotNone(valves_cls, f"Valves manquante dans {rel_path}")
            schema = valves_cls.model_json_schema()
            props = schema.get("properties", {})
            self.assertIn("priority", props, f"Champ priority manquant dans {rel_path}")
            self.assertIs(
                props["priority"].get("hidden"),
                True,
                f"priority.hidden != True dans le schéma JSON de {rel_path} : {props['priority']}",
            )

        for rel_path in self.JSON_SCHEMA_EXTRA_PRIORITY_FILES:
            valves_node = self._find_valves_node(REPO_ROOT / rel_path)
            assert valves_node is not None
            priority_assign = next(
                (
                    stmt
                    for stmt in valves_node.body
                    if isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                    and stmt.target.id == "priority"
                ),
                None,
            )
            self.assertIsNotNone(priority_assign, f"Annotation priority introuvable dans {rel_path}")
            assert isinstance(priority_assign, ast.AnnAssign)
            self.assertIsInstance(priority_assign.value, ast.Call)
            kw_names = {kw.arg for kw in priority_assign.value.keywords if kw.arg is not None}
            self.assertIn("json_schema_extra", kw_names, f"json_schema_extra attendu sur {rel_path}")
            self.assertNotIn("hidden", kw_names, f"hidden=True hors json_schema_extra interdit sur {rel_path}")

    def test_has_visible_valves_policy_across_all_11_functions(self) -> None:
        expected_visible = {
            "10-owui-pipes/echo_orchestrator.py": {"DEBUG_MODE"},
            "11-owui-filters/new_context_filter.py": {
                "ENABLE_SMART_CONTEXT",
                "SMART_CONTEXT_CHUNK_LIMIT",
                "ENABLE_OFFICE_CONVERSION",
                "MAX_OFFICE_FILE_SIZE_MB",
            },
        }

        for rel_path in self.ECHO_FUNCTION_PATHS:
            valves_cls = self._extract_valves_class(rel_path)
            instance = types.SimpleNamespace(Valves=valves_cls) if valves_cls is not None else types.SimpleNamespace()
            has_visible = self.has_visible_valves(instance)
            if rel_path in expected_visible:
                self.assertTrue(has_visible, f"_has_visible_valves devrait retourner True pour {rel_path}")
                assert valves_cls is not None
                props = valves_cls.model_json_schema().get("properties", {})
                visible_keys = {
                    key
                    for key, prop in props.items()
                    if not (isinstance(prop, dict) and prop.get("hidden") is True)
                }
                self.assertEqual(visible_keys, expected_visible[rel_path], f"Champs visibles inattendus pour {rel_path}")
            else:
                self.assertFalse(has_visible, f"_has_visible_valves devrait retourner False pour {rel_path}")
                if valves_cls is not None:
                    props = valves_cls.model_json_schema().get("properties", {})
                    visible_keys = {
                        key
                        for key, prop in props.items()
                        if not (isinstance(prop, dict) and prop.get("hidden") is True)
                    }
                    self.assertEqual(visible_keys, set(), f"Des champs visibles subsistent dans {rel_path}: {visible_keys}")


if __name__ == "__main__":
    unittest.main()
