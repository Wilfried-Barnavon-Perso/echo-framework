# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires et d'intégration Lot 3 : Contrats C1, C2, C3, Connecteurs Broker & Outils OWUI."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from unittest import mock

import httpx
from fastapi import FastAPI

from _test_isolation import ModuleIsolationGuard  # noqa: E402

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
BACKEND_DIR = REPO_ROOT / "16-docker-echo-webui" / "backend"
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
BROKER_DIR = REPO_ROOT / "23-docker-mcp-broker"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()
    if str(BROKER_DIR) not in sys.path:
        sys.path.insert(0, str(BROKER_DIR))


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


from _test_stubs import load_module_with_stubs as _load_module_with_stubs  # noqa: E402


@contextlib.contextmanager
def _isolated_vault_env(init_db: bool = True, user_id: str = "u_vault_test"):
    """Isole ECHO_USERS_ROOT et ECHO_VAULT_ENCRYPTION_KEY sur un répertoire temporaire."""
    import echo_crypto
    import echo_db_schema
    import echo_paths

    with tempfile.TemporaryDirectory() as tmpdir:
        old_root = echo_paths.ECHO_USERS_ROOT
        old_key = os.environ.get("ECHO_VAULT_ENCRYPTION_KEY")
        echo_paths.ECHO_USERS_ROOT = tmpdir
        os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = "test-vault-master-key-32-bytes-ok!"
        echo_crypto._SCOPED_KEY_CACHE.clear()
        try:
            if init_db:
                db_path = echo_paths.get_echo_identity_db_path(user_id)
                echo_db_schema.ensure_db(db_path, echo_db_schema.DB_KIND_IDENTITY)
            yield tmpdir
        finally:
            echo_paths.ECHO_USERS_ROOT = old_root
            if old_key is None:
                os.environ.pop("ECHO_VAULT_ENCRYPTION_KEY", None)
            else:
                os.environ["ECHO_VAULT_ENCRYPTION_KEY"] = old_key
            echo_crypto._SCOPED_KEY_CACHE.clear()


class _FakeMCP:
    """Capture les outils enregistrés par @mcp.tool() sans démarrer FastMCP."""

    def __init__(self) -> None:
        self.tools: dict[str, object] = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


def _load_vault_router_module():
    """Charge echo/routers/vault.py avec stubs légers pour auth, identity_bridge et runtime."""
    mod_name = "echo_test_vault_router"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    async def _default_user():
        return types.SimpleNamespace(id="u_vault_api", email="vault@echo.local", name="Vault User")

    es_pkg = types.ModuleType("echo_server")
    es_pkg.__path__ = []  # type: ignore[attr-defined]
    auth_stub = types.ModuleType("echo_server.auth")
    auth_stub.get_verified_user = _default_user

    echo_pkg = types.ModuleType("echo_server.echo")
    echo_pkg.__path__ = []  # type: ignore[attr-defined]
    bridge_stub = types.ModuleType("echo_server.echo.identity_bridge")
    bridge_stub.ensure_user_identity_db = lambda user_id, email="", name="": None

    runtime_stub = types.ModuleType("echo_server.echo.runtime")
    runtime_stub.ensure_echo_sys_path = lambda: None

    return _load_module_with_stubs(
        mod_name,
        BACKEND_DIR / "echo_server" / "echo" / "routers" / "vault.py",
        {
            "echo_server": es_pkg,
            "echo_server.auth": auth_stub,
            "echo_server.echo": echo_pkg,
            "echo_server.echo.identity_bridge": bridge_stub,
            "echo_server.echo.runtime": runtime_stub,
        },
        include_sqlalchemy_stubs=False,
    )


# =============================================================================
# 1. Contrat C1 : 23-docker-mcp-broker/server.py + absence cache_manager.py
# =============================================================================


class TestBrokerSchemasContractC1(unittest.TestCase):
    """Vérifie le Contrat C1 des schémas SERVICE_SCHEMAS et l'absence de cache_manager.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.broker_server = importlib.import_module("server")

    def test_cache_manager_physically_absent(self) -> None:
        cache_file = BROKER_DIR / "core" / "cache_manager.py"
        self.assertFalse(cache_file.exists(), f"Fichier obsolète présent : {cache_file}")

    def test_service_schemas_count_and_n8n(self) -> None:
        schemas = self.broker_server.SERVICE_SCHEMAS
        self.assertEqual(len(schemas), 8)
        self.assertNotIn("academic", schemas)
        self.assertIn("n8n_workflows", schemas)

    def test_open_data_optional_only_and_native_tools(self) -> None:
        schemas = self.broker_server.SERVICE_SCHEMAS
        for key in ("corporate", "jobs_omnisearch"):
            self.assertIs(schemas[key].get("optional_only"), True, f"{key} doit avoir optional_only=True")
            native_tools = schemas[key].get("native_tools")
            self.assertTrue(isinstance(native_tools, list) and len(native_tools) > 0, f"{key}.native_tools vide")

    def test_jobs_omnisearch_has_no_linkedin_cookie(self) -> None:
        jobs = self.broker_server.SERVICE_SCHEMAS["jobs_omnisearch"]
        field_ids = [f["id"] for f in jobs.get("fields", [])]
        self.assertNotIn("LINKEDIN_SESSION_COOKIE", field_ids)

    def test_description_first_field_on_structured_services(self) -> None:
        schemas = self.broker_server.SERVICE_SCHEMAS
        for key in ("remote_mcp", "stdio_mcp", "ssh", "n8n_workflows"):
            fields = schemas[key]["fields"]
            self.assertEqual(fields[0]["id"], "description", f"{key}.fields[0] doit être description")

    def test_ssh_schema_structure_and_instructions(self) -> None:
        schemas = self.broker_server.SERVICE_SCHEMAS
        self.assertEqual(len(schemas), 8)
        for svc, schema in schemas.items():
            self.assertNotIn(
                "user_required_instructions",
                schema,
                f"{svc} ne doit plus exposer user_required_instructions",
            )

        ssh = schemas["ssh"]
        field_ids = [f["id"] for f in ssh["fields"]]
        self.assertIn("private_key", field_ids)
        self.assertIn("certificate", field_ids)
        pk_idx = field_ids.index("private_key")
        self.assertEqual(field_ids[pk_idx + 1], "certificate")
        self.assertEqual(ssh["fields"][pk_idx]["type"], "textarea_secret")
        self.assertEqual(ssh["fields"][pk_idx + 1]["type"], "textarea")
        self.assertEqual(ssh.get("validation_rule"), "ssh_auth")
        self.assertNotIn("ssh_executor", json.dumps(ssh))

    def test_remote_and_stdio_field_types(self) -> None:
        schemas = self.broker_server.SERVICE_SCHEMAS
        remote_fields = {f["id"]: f for f in schemas["remote_mcp"]["fields"]}
        stdio_fields = {f["id"]: f for f in schemas["stdio_mcp"]["fields"]}
        self.assertEqual(remote_fields["transport"]["type"], "select")
        self.assertEqual(remote_fields["transport"]["default"], "sse")
        self.assertEqual(remote_fields["headers"]["type"], "kv_list")
        self.assertIs(remote_fields["headers"].get("secret"), True)
        self.assertEqual(stdio_fields["args"]["type"], "text")
        self.assertNotIn("json_kind", stdio_fields["args"])
        self.assertEqual(stdio_fields["env"]["type"], "kv_list")
        self.assertIs(stdio_fields["env"].get("secret"), True)

    def test_n8n_workflows_schema(self) -> None:
        n8n = self.broker_server.SERVICE_SCHEMAS["n8n_workflows"]
        self.assertEqual(n8n.get("account_pattern"), "^[A-Z0-9_]+$")
        n8n_fields = {f["id"]: f for f in n8n["fields"]}
        self.assertIs(n8n_fields["value"].get("secret"), True)
        ui_texts = [
            n8n.get("account_label", ""),
            n8n.get("account_placeholder", ""),
            n8n.get("account_help", ""),
            n8n.get("modal_hint", ""),
            json.dumps(n8n["fields"], ensure_ascii=False),
        ]
        for txt in ui_texts:
            self.assertNotIn("__ECHO_SECRET_", str(txt))


# =============================================================================
# 2. Contrat C2 : 14-owui-libs/echo_state_manager.py
# =============================================================================


class TestStateManagerVaultContractC2(unittest.TestCase):
    """Vérifie list_vault_entries_safe, merge_vault_credential_update et raise_on_error."""

    def test_list_vault_entries_safe_masks_all_secrets_and_projects_public_fields(self) -> None:
        from echo_state_manager import EchoStateManager

        uid = "u_safe_list"
        secret_values = [
            "ssh-pass-secret-123",
            "-----BEGIN OPENSSH PRIVATE KEY-----SECRET",
            '{"Authorization": "Bearer secret-hdr"}',
            '{"SECRET_TOKEN": "env-secret-999"}',
            "n8n-secret-val-xyz",
            "api-key-secret-456",
            "pappers-secret-789",
            "1//refresh-token-secret-000",
            "unknown-key-secret-value",
            "raw-non-json-secret-token",
        ]
        with _isolated_vault_env(init_db=True, user_id=uid):
            sm = EchoStateManager(user_id=uid)
            sm.save_vault_credential(
                "ssh",
                "prod-vps",
                json.dumps(
                    {
                        "description": "Serveur Prod",
                        "host": "10.0.0.5",
                        "port": "2222",
                        "user": "deploy",
                        "password": secret_values[0],
                        "private_key": secret_values[1],
                        "my_custom_secret": secret_values[8],
                    }
                ),
                raise_on_error=True,
            )
            sm.save_vault_credential(
                "remote_mcp",
                "mcp-ext",
                json.dumps(
                    {
                        "description": "MCP Externe",
                        "url": "https://mcp.example.com/sse",
                        "transport": "sse",
                        "headers": secret_values[2],
                    }
                ),
                raise_on_error=True,
            )
            sm.save_vault_credential(
                "stdio_mcp",
                "local-fetch",
                json.dumps(
                    {
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-fetch"],
                        "env": secret_values[3],
                    }
                ),
                raise_on_error=True,
            )
            sm.save_vault_credential(
                "n8n_workflows",
                "STRIPE_KEY",
                json.dumps({"description": "Cle Stripe", "value": secret_values[4]}),
                raise_on_error=True,
            )
            sm.save_vault_credential(
                "corporate",
                "default",
                json.dumps(
                    {
                        "api_key": secret_values[5],
                        "pappers_key": secret_values[6],
                        "GOOGLE_OAUTH_REFRESH_TOKEN": secret_values[7],
                    }
                ),
                raise_on_error=True,
            )
            sm.save_vault_credential("custom_svc", "raw-acc", secret_values[9], raise_on_error=True)

            entries = sm.list_vault_entries_safe()
            self.assertEqual(len(entries), 6)
            serialized = json.dumps(entries)
            for secret_val in secret_values:
                self.assertNotIn(secret_val, serialized)

            by_key = {(e["service"], e["account_id"]): e for e in entries}
            ssh_entry = by_key[("ssh", "prod-vps")]
            self.assertTrue(ssh_entry["is_structured"])
            self.assertEqual(
                ssh_entry["public_fields"],
                {"description": "Serveur Prod", "host": "10.0.0.5", "port": "2222", "user": "deploy"},
            )
            self.assertEqual(
                ssh_entry["configured_secret_fields"],
                ["my_custom_secret", "password", "private_key"],
            )

            stdio_entry = by_key[("stdio_mcp", "local-fetch")]
            self.assertEqual(stdio_entry["public_fields"]["command"], "npx")
            self.assertIn("@modelcontextprotocol/server-fetch", stdio_entry["public_fields"]["args"])
            self.assertEqual(stdio_entry["configured_secret_fields"], ["env"])
            self.assertEqual(stdio_entry["secret_kv_keys"], {"env": ["SECRET_TOKEN"]})

            remote_entry = by_key[("remote_mcp", "mcp-ext")]
            self.assertEqual(remote_entry["configured_secret_fields"], ["headers"])
            self.assertEqual(remote_entry["secret_kv_keys"], {"headers": ["Authorization"]})

            self.assertEqual(ssh_entry["secret_kv_keys"], {})

            raw_entry = by_key[("custom_svc", "raw-acc")]
            self.assertFalse(raw_entry["is_structured"])
            self.assertEqual(raw_entry["public_fields"], {})
            self.assertEqual(raw_entry["configured_secret_fields"], ["secret"])
            self.assertEqual(raw_entry["secret_kv_keys"], {})

    def test_merge_vault_credential_update_and_clear_fields(self) -> None:
        from echo_state_manager import EchoStateManager

        uid = "u_merge_test"
        with _isolated_vault_env(init_db=True, user_id=uid):
            sm = EchoStateManager(user_id=uid)
            sm.save_vault_credential(
                "google_workspace",
                "default",
                json.dumps(
                    {
                        "USER_GOOGLE_EMAIL": "old@echo.local",
                        "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret-keep",
                        "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh-old",
                        "EXTRA_SECRET": "to-clear",
                    }
                ),
                raise_on_error=True,
            )

            # 1. Renouvellement du seul refresh token + MAJ champ public -> client secret préservé
            sm.merge_vault_credential_update(
                "google_workspace",
                "default",
                json.dumps(
                    {
                        "USER_GOOGLE_EMAIL": "new@echo.local",
                        "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh-new",
                    }
                ),
            )
            merged = json.loads(sm.get_vault_credential("google_workspace", "default"))
            self.assertEqual(merged["USER_GOOGLE_EMAIL"], "new@echo.local")
            self.assertEqual(merged["GOOGLE_OAUTH_REFRESH_TOKEN"], "refresh-new")
            self.assertEqual(merged["GOOGLE_OAUTH_CLIENT_SECRET"], "client-secret-keep")
            self.assertEqual(merged["EXTRA_SECRET"], "to-clear")

            # 2. Effacement ciblé via clear_fields
            sm.merge_vault_credential_update(
                "google_workspace",
                "default",
                "{}",
                clear_fields=["EXTRA_SECRET"],
            )
            after_clear = json.loads(sm.get_vault_credential("google_workspace", "default"))
            self.assertNotIn("EXTRA_SECRET", after_clear)
            self.assertEqual(after_clear["GOOGLE_OAUTH_CLIENT_SECRET"], "client-secret-keep")

            # 3. KeyError sur compte inexistant
            with self.assertRaises(KeyError):
                sm.merge_vault_credential_update("google_workspace", "missing", "{}")

    def test_merge_vault_credential_update_kv_subkeys(self) -> None:
        from echo_state_manager import EchoStateManager

        uid = "u_merge_kv_test"
        with _isolated_vault_env(init_db=True, user_id=uid):
            sm = EchoStateManager(user_id=uid)
            sm.save_vault_credential(
                "remote_mcp",
                "srv-1",
                json.dumps(
                    {
                        "description": "MCP KV",
                        "url": "https://mcp.test/sse",
                        "headers": {
                            "Authorization": "Bearer secret-keep",
                            "X-Keep": "old-val",
                            "X-Drop": "drop-val",
                        },
                    }
                ),
                raise_on_error=True,
            )

            # Conservation (valeur vide), MAJ, ajout et suppression de sous-clés KV
            sm.merge_vault_credential_update(
                "remote_mcp",
                "srv-1",
                json.dumps(
                    {
                        "headers": {
                            "Authorization": "",
                            "X-Keep": "new-val",
                            "X-Add": "added-val",
                        }
                    }
                ),
            )
            merged = json.loads(sm.get_vault_credential("remote_mcp", "srv-1"))
            self.assertEqual(
                merged["headers"],
                {
                    "Authorization": "Bearer secret-keep",
                    "X-Keep": "new-val",
                    "X-Add": "added-val",
                },
            )

            # Suppression totale des sous-clés quand un dict vide est envoyé
            sm.merge_vault_credential_update("remote_mcp", "srv-1", json.dumps({"headers": {}}))
            cleared = json.loads(sm.get_vault_credential("remote_mcp", "srv-1"))
            self.assertNotIn("headers", cleared)

    def test_raise_on_error_when_identity_db_missing(self) -> None:
        import echo_state_manager
        from echo_db_schema import EchoDbMissingError
        from echo_state_manager import EchoStateManager

        uid = "u_missing_db"
        with _isolated_vault_env(init_db=False, user_id=uid):
            sm = EchoStateManager(user_id=uid)
            with mock.patch.object(echo_state_manager, "ensure_db", return_value=None):
                sm.save_vault_credential("ssh", "acc", '{"host":"1.2.3.4"}', raise_on_error=False)
                sm.delete_vault_credential("ssh", "acc", raise_on_error=False)
                with self.assertRaises(EchoDbMissingError):
                    sm.save_vault_credential("ssh", "acc", '{"host":"1.2.3.4"}', raise_on_error=True)
                with self.assertRaises(EchoDbMissingError):
                    sm.delete_vault_credential("ssh", "acc", raise_on_error=True)


# =============================================================================
# 3. Connecteurs Broker : m3_corporate, m4_academic, m5_proxy_mcp
# =============================================================================


class TestBrokerConnectors(unittest.IsolatedAsyncioTestCase):
    """Vérifie m3_corporate, m4_academic et m5_proxy_mcp avec mocks httpx / stdio."""

    async def test_m3_check_bodacc_announcements(self) -> None:
        from modules import m3_corporate

        fake_mcp = _FakeMCP()
        m3_corporate.register_corporate_tools(fake_mcp)
        check_bodacc = fake_mcp.tools["check_bodacc_announcements"]

        # SIREN invalide
        bad_res = json.loads(await check_bodacc("12345"))
        self.assertEqual(bad_res["status"], "error")

        # Cas found
        found_payload = {
            "total_count": 1,
            "results": [
                {
                    "id": "B1",
                    "dateparution": "2026-01-15",
                    "familleavis_lib": "Créations",
                    "typeavis_lib": "Immatriculation",
                    "commercant": "ACME SAS",
                    "ville": "Paris",
                    "tribunal": "TC Paris",
                    "jugement": None,
                    "url_complete": "https://bodacc.fr/1",
                }
            ],
        }
        empty_payload = {"total_count": 0, "results": []}

        class _FakeClient:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, headers=None):
                if self.mode == "network_err":
                    raise httpx.ConnectError("DNS down")
                req = httpx.Request("GET", url)
                body = found_payload if self.mode == "found" else empty_payload
                return httpx.Response(200, json=body, request=req)

        with mock.patch.object(m3_corporate.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient("found")):
            res_found = json.loads(await check_bodacc("552 100 554"))
        self.assertEqual(res_found["status"], "found")
        self.assertEqual(len(res_found["announcements"]), 1)

        with mock.patch.object(m3_corporate.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient("empty")):
            res_empty = json.loads(await check_bodacc("552100554"))
        self.assertEqual(res_empty["status"], "no_announcements")

        with mock.patch.object(m3_corporate.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient("network_err")):
            res_err = json.loads(await check_bodacc("552100554"))
        self.assertEqual(res_err["status"], "error")
        self.assertNotEqual(res_err["status"], "clean")

    async def test_m3_search_french_company_open_data_and_pappers_fallback(self) -> None:
        from core.security import credentials_var
        from modules import m3_corporate

        fake_mcp = _FakeMCP()
        m3_corporate.register_corporate_tools(fake_mcp)
        search_company = fake_mcp.tools["search_french_company"]

        captured_calls: list[tuple[str, dict]] = []

        class _FakeClient:
            def __init__(self, pappers_500: bool) -> None:
                self.pappers_500 = pappers_500

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, headers=None):
                captured_calls.append((url, dict(headers or {})))
                req = httpx.Request("GET", url)
                if "api.pappers.fr" in url and self.pappers_500:
                    return httpx.Response(500, json={"error": "upstream"}, request=req)
                if "api.pappers.fr" in url:
                    return httpx.Response(200, json={"resultats": [{"nom": "Pappers Co"}]}, request=req)
                return httpx.Response(200, json={"results": [{"nom_complet": "OpenData Co"}]}, request=req)

        # 1. Mode Open Data sans en-tête Authorization
        tok = credentials_var.set({})
        try:
            with mock.patch.object(m3_corporate.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient(False)):
                res = json.loads(await search_company("OpenData Co"))
            self.assertEqual(res[0]["nom_complet"], "OpenData Co")
            self.assertTrue(captured_calls[-1][0].startswith("https://recherche-entreprises.api.gouv.fr"))
            self.assertNotIn("Authorization", captured_calls[-1][1])
        finally:
            credentials_var.reset(tok)

        # 2. Priorité pappers_key avec repli Open Data si Pappers renvoie 500
        captured_calls.clear()
        tok = credentials_var.set({"pappers_key": "pappers-secret"})
        try:
            with mock.patch.object(m3_corporate.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient(True)):
                res = json.loads(await search_company("ACME"))
            self.assertEqual(res[0]["nom_complet"], "OpenData Co")
            self.assertIn("api.pappers.fr", captured_calls[0][0])
            self.assertEqual(captured_calls[0][1].get("api-key"), "pappers-secret")
            self.assertIn("recherche-entreprises.api.gouv.fr", captured_calls[1][0])
        finally:
            credentials_var.reset(tok)

    async def test_m4_search_academic_papers_fusion_and_429_fallback(self) -> None:
        from modules import m4_academic

        self.assertFalse(hasattr(m4_academic, "credentials_var"))

        fake_mcp = _FakeMCP()
        m4_academic.register_academic_tools(fake_mcp)
        search_papers = fake_mcp.tools["search_academic_papers"]
        get_macro = fake_mcp.tools["get_macro_indicators"]

        arxiv_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>http://arxiv.org/abs/2601.00001</id>
            <published>2026-01-10T00:00:00Z</published>
            <title>Shared Attention Paper</title>
            <summary>Abstract arXiv</summary>
            <author><name>Alice</name></author>
          </entry>
        </feed>"""

        s2_headers_seen: list[dict] = []
        wb_urls_seen: list[str] = []

        class _FakeClient:
            def __init__(self, s2_status: int) -> None:
                self.s2_status = s2_status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, headers=None):
                req = httpx.Request("GET", url)
                if "export.arxiv.org" in url:
                    return httpx.Response(200, text=arxiv_xml, request=req)
                if "api.worldbank.org" in url:
                    wb_urls_seen.append(url)
                    return httpx.Response(200, json=[{"page": 1}, [{"value": 3000}]], request=req)
                s2_headers_seen.append(dict(headers or {}))
                if self.s2_status == 429:
                    return httpx.Response(429, json={"error": "rate_limit"}, request=req)
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "title": "shared attention paper",
                                "authors": [{"name": "Alice"}],
                                "year": 2026,
                                "url": "https://s2.org/1",
                                "abstract": "Duplicate",
                            },
                            {
                                "title": "Unique S2 Paper",
                                "authors": [{"name": "Bob"}],
                                "year": 2025,
                                "url": "https://s2.org/2",
                                "abstract": "Unique abstract",
                            },
                        ]
                    },
                    request=req,
                )

        # 1. Fusion dédupliquée Open Data pur (aucune clé x-api-key envoyée)
        with mock.patch.object(m4_academic.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient(200)):
            merged = json.loads(await search_papers("attention"))
        self.assertEqual([p["title"] for p in merged], ["Shared Attention Paper", "Unique S2 Paper"])
        self.assertNotIn("x-api-key", s2_headers_seen[-1])

        # 2. Repli gracieux sur arXiv si Semantic Scholar renvoie 429
        with mock.patch.object(m4_academic.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient(429)):
            fallback_res = json.loads(await search_papers("attention"))
        self.assertEqual(len(fallback_res), 1)
        self.assertEqual(fallback_res[0]["source"], "arxiv")

        # 3. World Bank avec normalisation du code pays
        with mock.patch.object(m4_academic.httpx, "AsyncClient", side_effect=lambda **kw: _FakeClient(200)):
            wb_res = json.loads(await get_macro("fra"))
        self.assertEqual(wb_res[1][0]["value"], 3000)
        self.assertIn("/country/FRA/indicator/", wb_urls_seen[-1])

    async def test_m5_open_transport_validation_and_stdio_env_merge(self) -> None:
        from modules import m5_proxy_mcp

        importlib.import_module("server")

        async with AsyncExitStack() as stack:
            with self.assertRaises(ValueError):
                await m5_proxy_mcp._open_transport(
                    stack, "u1", "stdio_mcp", json.dumps({"command": "npx", "args": "[bad"})
                )
            with self.assertRaises(ValueError):
                await m5_proxy_mcp._open_transport(
                    stack, "u1", "stdio_mcp", json.dumps({"command": "npx", "args": '-y "unclosed'})
                )
            with self.assertRaises(ValueError):
                await m5_proxy_mcp._open_transport(
                    stack, "u1", "stdio_mcp", json.dumps({"command": "npx", "args": "[]", "env": '["not-obj"]'})
                )
            with self.assertRaises(ValueError):
                await m5_proxy_mcp._open_transport(
                    stack, "u1", "remote_mcp", json.dumps({"url": "https://x.test", "headers": "{bad"})
                )
            with self.assertRaises(ValueError):
                await m5_proxy_mcp._open_transport(
                    stack,
                    "u1",
                    "remote_mcp",
                    json.dumps({"url": "https://x.test", "transport": "websocket"}),
                )

        captured_params = []

        @contextlib.asynccontextmanager
        async def _fake_stdio_client(params):
            captured_params.append(params)
            yield (object(), object())

        async with AsyncExitStack() as stack:
            with mock.patch.object(m5_proxy_mcp, "stdio_client", side_effect=_fake_stdio_client):
                await m5_proxy_mcp._open_transport(
                    stack,
                    "u1",
                    "stdio_mcp",
                    json.dumps(
                        {
                            "command": "python",
                            "args": '["-m", "echo_srv"]',
                            "env": '{"MY_CUSTOM_ENV": "val-42"}',
                        }
                    ),
                )
                await m5_proxy_mcp._open_transport(
                    stack,
                    "u1",
                    "stdio_mcp",
                    json.dumps(
                        {
                            "command": "npx",
                            "args": "-y @modelcontextprotocol/server-github",
                        }
                    ),
                )

        self.assertEqual(len(captured_params), 2)
        self.assertEqual(captured_params[0].command, "python")
        self.assertEqual(captured_params[0].args, ["-m", "echo_srv"])
        self.assertEqual(captured_params[0].env.get("MY_CUSTOM_ENV"), "val-42")
        self.assertEqual(captured_params[1].command, "npx")
        self.assertEqual(captured_params[1].args, ["-y", "@modelcontextprotocol/server-github"])

    def test_m5_build_cache_key_isolates_by_account_id(self) -> None:
        from modules import m5_proxy_mcp

        creds = json.dumps({"url": "https://mcp.test/sse"})
        k_a, h_a = m5_proxy_mcp._build_cache_key("u1", "remote_mcp", creds, account_id="srv-a")
        k_b, h_b = m5_proxy_mcp._build_cache_key("u1", "remote_mcp", creds, account_id="srv-b")
        k_def, _ = m5_proxy_mcp._build_cache_key("u1", "remote_mcp", creds)
        self.assertEqual(h_a, h_b)
        self.assertNotEqual(k_a, k_b)
        self.assertIn("_srv-a_", k_a)
        self.assertIn("_srv-b_", k_b)
        self.assertIn("_default_", k_def)

    def test_m5_ssot_constants_from_echo_constants(self) -> None:
        import echo_constants
        from modules import m5_proxy_mcp

        try:
            self.assertEqual(
                echo_constants.MCP_EPHEMERAL_IDLE_TTL_SEC, 3600.0
            )
            self.assertEqual(m5_proxy_mcp.MCP_EPHEMERAL_IDLE_TTL_SEC, 3600.0)
            self.assertEqual(
                m5_proxy_mcp.MCP_SESSION_START_TIMEOUT,
                echo_constants.MCP_SESSION_START_TIMEOUT_SEC,
            )
            self.assertEqual(
                m5_proxy_mcp.MCP_SESSION_CLOSE_TIMEOUT,
                echo_constants.MCP_SESSION_CLOSE_TIMEOUT_SEC,
            )
            self.assertEqual(
                m5_proxy_mcp.MCP_TOOL_CALL_TIMEOUT,
                echo_constants.MCP_TOOL_CALL_TIMEOUT_SEC,
            )
        finally:
            m5_proxy_mcp._SESSIONS.clear()
            m5_proxy_mcp._SESSION_LOCKS.clear()

    async def test_m5_ephemeral_idle_ttl_auto_purges_and_respects_in_flight(
        self,
    ) -> None:
        from modules import m5_proxy_mcp

        importlib.import_module("server")
        state = {"entered": 0, "exited": 0}
        observed_in_flight: list[int] = []

        @contextlib.asynccontextmanager
        async def _fake_stdio_client(params):
            state["entered"] += 1
            try:
                yield (object(), object())
            finally:
                state["exited"] += 1

        class _FakeResult:
            def model_dump(self, **kwargs):
                return {
                    "content": [{"type": "text", "text": "ok"}],
                    "isError": False,
                }

        class _FakeSession:
            def __init__(self, read_stream, write_stream):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def initialize(self):
                return None

            async def call_tool(self, name, args):
                holders = list(m5_proxy_mcp._SESSIONS.values())
                if holders:
                    observed_in_flight.append(holders[0]._in_flight)
                await asyncio.sleep(0.10)
                return _FakeResult()

        creds = json.dumps({"command": "npx", "args": "[]"})
        payload = {
            "user_id": "u1",
            "chat_id": "c1",
            "service": "stdio_mcp",
            "account_id": "ephem1",
            "credentials": creds,
            "rpc_request": {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {"name": "ping", "arguments": {}},
            },
        }

        try:
            with (
                mock.patch.object(
                    m5_proxy_mcp, "MCP_EPHEMERAL_IDLE_TTL_SEC", 0.06
                ),
                mock.patch.object(
                    m5_proxy_mcp,
                    "stdio_client",
                    side_effect=_fake_stdio_client,
                ),
                mock.patch.object(
                    m5_proxy_mcp, "TolerantClientSession", _FakeSession
                ),
            ):
                res = await m5_proxy_mcp.proxy_mcp_request(payload)
                self.assertEqual(res["content"][0]["text"], "ok")
                self.assertTrue(observed_in_flight)
                self.assertGreater(observed_in_flight[0], 0)
                self.assertEqual(state["entered"], 1)
                self.assertEqual(state["exited"], 0)
                self.assertEqual(len(m5_proxy_mcp._SESSIONS), 1)

                await asyncio.sleep(0.12)
                self.assertEqual(state["exited"], 1)
                self.assertEqual(len(m5_proxy_mcp._SESSIONS), 0)
                self.assertEqual(len(m5_proxy_mcp._SESSION_LOCKS), 0)
        finally:
            for holder in list(m5_proxy_mcp._SESSIONS.values()):
                await holder.close()
            m5_proxy_mcp._SESSIONS.clear()
            m5_proxy_mcp._SESSION_LOCKS.clear()

    async def test_m5_remote_session_has_no_idle_ttl(self) -> None:
        from modules import m5_proxy_mcp

        importlib.import_module("server")

        @contextlib.asynccontextmanager
        async def _fake_sse_client(*args, **kwargs):
            yield (object(), object())

        class _FakeSession:
            def __init__(self, read_stream, write_stream):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def initialize(self):
                return None

        creds = json.dumps({"url": "https://mcp.test/sse"})
        cache_key = None
        try:
            with (
                mock.patch.object(
                    m5_proxy_mcp, "MCP_EPHEMERAL_IDLE_TTL_SEC", 0.03
                ),
                mock.patch.object(
                    m5_proxy_mcp, "sse_client", side_effect=_fake_sse_client
                ),
                mock.patch.object(
                    m5_proxy_mcp, "TolerantClientSession", _FakeSession
                ),
            ):
                holder, cache_key = await m5_proxy_mcp._acquire_session_holder(
                    "u1", "remote_mcp", creds
                )
                self.assertIsNone(holder.idle_ttl)
                await asyncio.sleep(0.08)
                self.assertIn(cache_key, m5_proxy_mcp._SESSIONS)
                await m5_proxy_mcp._evict_session(cache_key)
                self.assertNotIn(cache_key, m5_proxy_mcp._SESSIONS)
        finally:
            if cache_key and cache_key in m5_proxy_mcp._SESSIONS:
                await m5_proxy_mcp._evict_session(cache_key)
            for holder in list(m5_proxy_mcp._SESSIONS.values()):
                await holder.close()
            m5_proxy_mcp._SESSIONS.clear()
            m5_proxy_mcp._SESSION_LOCKS.clear()

    async def test_m5_evict_session_on_timeout(self) -> None:
        from modules import m5_proxy_mcp

        importlib.import_module("server")
        state = {"entered": 0, "exited": 0}

        @contextlib.asynccontextmanager
        async def _fake_stdio_client(params):
            state["entered"] += 1
            try:
                yield (object(), object())
            finally:
                state["exited"] += 1

        class _SlowSession:
            def __init__(self, read_stream, write_stream):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def initialize(self):
                return None

            async def call_tool(self, name, args):
                await asyncio.sleep(0.15)
                return None

        creds = json.dumps({"command": "npx", "args": "[]"})
        payload = {
            "user_id": "u1",
            "chat_id": "c1",
            "service": "stdio_mcp",
            "account_id": "ephem_to",
            "credentials": creds,
            "rpc_request": {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 2,
                "params": {"name": "slow", "arguments": {}},
            },
        }

        try:
            with (
                mock.patch.object(m5_proxy_mcp, "MCP_TOOL_CALL_TIMEOUT", 0.03),
                mock.patch.object(
                    m5_proxy_mcp,
                    "stdio_client",
                    side_effect=_fake_stdio_client,
                ),
                mock.patch.object(
                    m5_proxy_mcp, "TolerantClientSession", _SlowSession
                ),
            ):
                with self.assertRaises(TimeoutError) as ctx:
                    await m5_proxy_mcp.proxy_mcp_request(payload)
                self.assertIn(
                    "La session MCP est réinitialisée", str(ctx.exception)
                )
                self.assertEqual(state["entered"], 1)
                self.assertEqual(state["exited"], 1)
                self.assertEqual(len(m5_proxy_mcp._SESSIONS), 0)
                self.assertEqual(len(m5_proxy_mcp._SESSION_LOCKS), 0)
        finally:
            for holder in list(m5_proxy_mcp._SESSIONS.values()):
                await holder.close()
            m5_proxy_mcp._SESSIONS.clear()
            m5_proxy_mcp._SESSION_LOCKS.clear()


# =============================================================================
# 4. Outils OWUI Lot 2 : echo_mcp_tool, identity_vault_tool, n8n_orchestrator_tool
# =============================================================================


class TestOwuiToolsLot2(unittest.IsolatedAsyncioTestCase):
    """Vérifie le filtrage native_tools, le masquage Vault et l'extraction/guidance n8n."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mcp_mod = _load_module_with_stubs(
            "echo_test_mcp_tool", TOOLS_DIR / "echo_mcp_tool.py", {}
        )
        cls.vault_tool_mod = _load_module_with_stubs(
            "echo_test_identity_vault_tool", TOOLS_DIR / "identity_vault_tool.py", {}
        )
        cls.n8n_mod = _load_module_with_stubs(
            "echo_test_n8n_tool", TOOLS_DIR / "n8n_orchestrator_tool.py", {}
        )

    async def test_echo_mcp_tool_filters_academic_and_blocks_disallowed_call(self) -> None:
        tool = self.mcp_mod.Tools()
        raw_catalog = {
            "tools": [
                {"name": "search_academic_papers", "description": "Papers"},
                {"name": "get_macro_indicators", "description": "WorldBank"},
                {"name": "search_jobs", "description": "Jobs"},
                {"name": "search_french_company", "description": "Corp"},
                {"name": "ping", "description": "Ping"},
            ]
        }
        academic_schema = {
            "category": "mcp_native",
            "native_tools": ["search_academic_papers", "get_macro_indicators"],
        }

        with (
            mock.patch.object(tool, "_fetch_credentials", return_value=("", None)),
            mock.patch.object(tool, "_get_service_schema", new=mock.AsyncMock(return_value=academic_schema)),
            mock.patch.object(
                tool,
                "_execute_broker_rpc",
                new=mock.AsyncMock(return_value=(raw_catalog, "success")),
            ) as mock_rpc,
        ):
            listed = await tool.list_mcp_functions(service="academic", __user__={"id": "u1"}, __metadata__={})
            listed_text = listed["text"] if isinstance(listed, dict) else str(listed)
            self.assertIn("search_academic_papers", listed_text)
            self.assertIn("get_macro_indicators", listed_text)
            self.assertNotIn("search_jobs", listed_text)
            self.assertNotIn("search_french_company", listed_text)
            self.assertNotIn("ping", listed_text)

            mock_rpc.reset_mock()
            blocked = await tool.call_mcp_function(
                service="academic",
                function_name="search_jobs",
                arguments={},
                __user__={"id": "u1"},
                __metadata__={},
            )
            self.assertEqual(blocked["status"]["status"], "error")
            mock_rpc.assert_not_called()

    async def test_echo_mcp_tool_academic_fallback_and_multi_account_guard(self) -> None:
        from echo_state_manager import EchoStateManager

        tool = self.mcp_mod.Tools()
        broker_mod = importlib.import_module("server")

        class _FakeResp:
            def json(self):
                return broker_mod.SERVICE_SCHEMAS

        class _FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, timeout=2.0):
                return _FakeResp()

        with mock.patch.object(self.mcp_mod, "get_internal_http_client", return_value=_FakeClient()):
            schema = await tool._get_service_schema("academic")
        self.assertEqual(schema["category"], "mcp_native")
        self.assertEqual(schema["native_tools"], ["search_academic_papers", "get_macro_indicators"])

        uid = "u_multi_acc"
        with _isolated_vault_env(init_db=True, user_id=uid):
            sm = EchoStateManager(user_id=uid)
            sm.save_vault_credential(
                "remote_mcp",
                "srv-prod",
                json.dumps({"description": "Serveur Prod", "url": "https://prod.mcp/sse"}),
                raise_on_error=True,
            )
            sm.save_vault_credential(
                "remote_mcp",
                "srv-staging",
                json.dumps({"url": "https://staging.mcp/sse"}),
                raise_on_error=True,
            )
            creds, err = tool._fetch_credentials(uid, "remote_mcp", None)
            self.assertEqual(creds, "")
            self.assertIsNotNone(err)
            self.assertEqual(err["status"], "error")
            self.assertEqual(err["available_accounts"], ["srv-prod", "srv-staging"])
            self.assertIn("srv-prod (Serveur Prod)", err["message"])
            self.assertIn("account_id", err["message"])

    async def test_identity_vault_tool_academic_catalog_and_list(self) -> None:
        tool = self.vault_tool_mod.Tools()
        broker_mod = importlib.import_module("server")

        class _FakeResp:
            status_code = 200

            def json(self):
                return broker_mod.SERVICE_SCHEMAS

        class _FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, timeout=2.0):
                return _FakeResp()

        uid = "u_acad_vault"
        with _isolated_vault_env(init_db=True, user_id=uid):
            with mock.patch.object(self.vault_tool_mod, "get_internal_http_client", return_value=_FakeClient()):
                catalog = await tool.list_identities_services(
                    category_filter="mcp_native", __user__={"id": uid}
                )
            self.assertIsInstance(catalog, dict)
            self.assertEqual(catalog["status"]["status"], "success")
            services_list = catalog["status"]["services_disponibles_via_mcp_broker"]
            parsed_catalog = json.loads(catalog["text"])
            self.assertEqual(
                parsed_catalog["services_disponibles_via_mcp_broker"],
                services_list,
            )
            academic_entries = [s for s in services_list if s.get("service") == "academic"]
            self.assertEqual(len(academic_entries), 1)
            self.assertIs(academic_entries[0].get("auth_required"), False)

            listed = await tool.list_identities("academic", __user__={"id": uid})
            listed_text = listed["text"] if isinstance(listed, dict) else str(listed)
            self.assertIn("Open Data", listed_text)
            self.assertIn("list_mcp_functions", listed_text)

    async def test_identity_vault_tool_masks_secrets_in_confirm_markdown(self) -> None:
        tool = self.vault_tool_mod.Tools()
        captured_confirm: list[tuple[str, str]] = []

        async def _fake_confirm(self_ev, title: str, message: str) -> bool:
            captured_confirm.append((title, message))
            return False

        with mock.patch.object(self.vault_tool_mod.EchoEvents, "confirm", new=_fake_confirm):
            res = await tool.manage_identity(
                action="add",
                service="remote_mcp",
                account_id="ext-1",
                credentials_json=json.dumps(
                    {
                        "description": "Serveur MCP Test",
                        "url": "https://mcp.example.com/sse",
                        "headers": '{"Authorization": "Bearer ULTRA-SECRET-TOKEN"}',
                    }
                ),
                __user__={"id": "u1"},
                __metadata__={},
            )
            res_stdio = await tool.manage_identity(
                action="add",
                service="stdio_mcp",
                account_id="gh-1",
                credentials_json=json.dumps(
                    {
                        "description": "GitHub MCP",
                        "command": "npx",
                        "args": "-y @modelcontextprotocol/server-github",
                        "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_ULTRA_SECRET_123"},
                    }
                ),
                __user__={"id": "u1"},
                __metadata__={},
            )

        res_text = res["text"] if isinstance(res, dict) else str(res)
        self.assertIn("annulée", res_text.lower())
        res_stdio_text = res_stdio["text"] if isinstance(res_stdio, dict) else str(res_stdio)
        self.assertIn("annulée", res_stdio_text.lower())
        self.assertEqual(len(captured_confirm), 2)

        md_msg = captured_confirm[0][1]
        self.assertIn("Serveur MCP Test", md_msg)
        self.assertIn("https://mcp.example.com/sse", md_msg)
        self.assertIn("`Authorization`: `[MASQUÉ]`", md_msg)
        self.assertNotIn("ULTRA-SECRET-TOKEN", md_msg)

        md_stdio = captured_confirm[1][1]
        self.assertIn("GitHub MCP", md_stdio)
        self.assertIn("`GITHUB_PERSONAL_ACCESS_TOKEN`: `[MASQUÉ]`", md_stdio)
        self.assertNotIn("ghp_ULTRA_SECRET_123", md_stdio)

    def test_n8n_extract_raw_secret_and_check_secrets_guidance(self) -> None:
        tool = self.n8n_mod.Tools()

        self.assertEqual(tool._extract_raw_n8n_secret(json.dumps({"value": "val-secret"})), "val-secret")
        self.assertEqual(tool._extract_raw_n8n_secret(json.dumps({"api_key": "api-secret"})), "api-secret")
        self.assertEqual(tool._extract_raw_n8n_secret("raw-token-abc"), "raw-token-abc")

        workflow = {
            "nodes": [
                {
                    "name": "HTTP Request",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "headerParametersUi": {
                            "parameter": [{"name": "Authorization", "value": "Bearer __ECHO_SECRET_MISSING_KEY__"}]
                        }
                    },
                }
            ]
        }
        with _isolated_vault_env(init_db=True, user_id="u_n8n_test"):
            err = tool._check_secrets(json.dumps(workflow), "u_n8n_test")
        self.assertIsNotNone(err)
        self.assertIn("Coffre & Identité", err)
        self.assertIn("interdiction stricte", err)
        self.assertNotIn("utiliser ask_user_input", err)


# =============================================================================
# 5. Contrat C3 : Routeur FastAPI 16-docker-echo-webui/.../routers/vault.py
# =============================================================================


class TestVaultRouterContractC3(unittest.IsolatedAsyncioTestCase):
    """Vérifie le Contrat C3 du routeur FastAPI /echo/v1/vault."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.vault_router = _load_vault_router_module()

    def test_status_route_removed(self) -> None:
        paths = [getattr(r, "path", "") for r in self.vault_router.router.routes]
        self.assertFalse(any(p.endswith("/status") for p in paths), f"Route /status encore présente : {paths}")

    async def test_vault_router_crud_create_conflict_safe_list_and_partial_update(self) -> None:
        app = FastAPI()
        app.include_router(self.vault_router.router, prefix="/echo/v1/vault")

        uid = "u_vault_router"
        with _isolated_vault_env(init_db=True, user_id=uid):
            self.vault_router.app_user = types.SimpleNamespace(id=uid, email="a@b.c", name="Tester")
            app.dependency_overrides[self.vault_router.get_verified_user] = lambda: self.vault_router.app_user

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1. Création initiale (mode="create") -> 200
                create_payload = {
                    "service": "ssh",
                    "account_id": "prod-1",
                    "secret": json.dumps(
                        {
                            "description": "Prod initial",
                            "host": "10.0.0.10",
                            "port": "22",
                            "user": "root",
                            "password": "super-secret-password",
                            "private_key": "-----BEGIN KEY-----SECRET",
                        }
                    ),
                    "mode": "create",
                }
                r1 = await client.put("/echo/v1/vault/secrets", json=create_payload)
                self.assertEqual(r1.status_code, 200)

                # 2. Doublon en mode="create" -> 409 Conflict
                r_dup = await client.put("/echo/v1/vault/secrets", json=create_payload)
                self.assertEqual(r_dup.status_code, 409)

                # 3. GET /secrets ne renvoie jamais les valeurs secrètes
                r_list = await client.get("/echo/v1/vault/secrets")
                self.assertEqual(r_list.status_code, 200)
                body_text = r_list.text
                self.assertNotIn("super-secret-password", body_text)
                self.assertNotIn("-----BEGIN KEY-----SECRET", body_text)
                items = r_list.json()["items"]
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["public_fields"]["description"], "Prod initial")
                self.assertEqual(items[0]["configured_secret_fields"], ["password", "private_key"])

                # 4. PUT mode="update" fusionne sans écraser les secrets omis (et permet clear_fields)
                r_upd = await client.put(
                    "/echo/v1/vault/secrets",
                    json={
                        "service": "ssh",
                        "account_id": "prod-1",
                        "secret": json.dumps({"description": "Prod MAJ"}),
                        "mode": "update",
                        "clear_fields": ["private_key"],
                    },
                )
                self.assertEqual(r_upd.status_code, 200)

                from echo_state_manager import EchoStateManager

                sm = EchoStateManager(user_id=uid)
                stored = json.loads(sm.get_vault_credential("ssh", "prod-1"))
                self.assertEqual(stored["description"], "Prod MAJ")
                self.assertEqual(stored["password"], "super-secret-password")
                self.assertNotIn("private_key", stored)

                # 5. PUT mode="update" sur compte inexistant -> 404
                r_404 = await client.put(
                    "/echo/v1/vault/secrets",
                    json={
                        "service": "ssh",
                        "account_id": "inexistant",
                        "secret": "{}",
                        "mode": "update",
                    },
                )
                self.assertEqual(r_404.status_code, 404)

    async def test_get_schemas_filters_user_required_instructions(self) -> None:
        broker_mod = importlib.import_module("server")
        for svc, real_schema in broker_mod.SERVICE_SCHEMAS.items():
            self.assertNotIn(
                "user_required_instructions",
                real_schema,
                f"{svc} réel ne doit pas contenir user_required_instructions",
            )

        sample_schemas = copy.deepcopy(broker_mod.SERVICE_SCHEMAS)
        sample_schemas["ssh"]["user_required_instructions"] = "dummy"

        class _FakeResp:
            status_code = 200

            def json(self):
                return sample_schemas

        class _FakeClient:
            async def get(self, url, timeout=3.0):
                return _FakeResp()

        def _fake_get_global_client():
            return _FakeClient()

        app = FastAPI()
        app.include_router(self.vault_router.router, prefix="/echo/v1/vault")
        app.dependency_overrides[self.vault_router.get_verified_user] = (
            lambda: types.SimpleNamespace(id="u_schema", email="a@b.c", name="Tester")
        )

        with mock.patch.object(
            self.vault_router, "get_internal_http_client", side_effect=_fake_get_global_client
        ):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/echo/v1/vault/schemas")

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["broker_available"])
        schemas = payload["schemas"]
        self.assertEqual(set(schemas.keys()), set(sample_schemas.keys()))
        for svc, schema in schemas.items():
            self.assertNotIn("user_required_instructions", schema, f"{svc} expose encore user_required_instructions")
            self.assertEqual(schema["name"], sample_schemas[svc]["name"])
            self.assertEqual(schema["category"], sample_schemas[svc]["category"])
            self.assertEqual(schema["fields"], sample_schemas[svc]["fields"])

    def test_build_broker_exception_response_auth_required_setup_guide(self) -> None:
        broker_mod = importlib.import_module("server")
        from modules.m5_providers import AuthRequiredError

        resp = broker_mod._build_broker_exception_response(
            AuthRequiredError("test"), "google_workspace"
        )
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(body.get("setup_guide"), "mcp_connectors_setup")
        self.assertNotIn("user_required_instructions", body)

    async def test_google_workspace_after_tool_call_distinguishes_scopes_vs_expired(self) -> None:
        from modules.m5_providers import AuthRequiredError, GoogleWorkspaceProvider

        provider = GoogleWorkspaceProvider()

        for marker in (
            "http://localhost:8001/oauth2callback",
            "Permission required for calendar",
            "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
        ):
            with self.subTest(scope_marker=marker):
                with self.assertRaises(AuthRequiredError) as ctx:
                    await provider.after_tool_call(
                        "u_gw",
                        "create_event",
                        {"content": [{"type": "text", "text": marker}], "isError": True},
                    )
                msg = str(ctx.exception)
                self.assertIn("scopes", msg.lower())
                self.assertIn("insuffisants", msg.lower())
                self.assertIn("mcp_connectors_setup", msg)
                self.assertNotIn("expirée", msg.lower())
                self.assertNotIn("expired", msg.lower())

        for marker in (
            "invalid_grant",
            "Token has been expired or revoked",
        ):
            with self.subTest(expired_marker=marker):
                with self.assertRaises(AuthRequiredError) as ctx:
                    await provider.after_tool_call(
                        "u_gw",
                        "list_messages",
                        {"content": [{"type": "text", "text": marker}], "isError": True},
                    )
                msg = str(ctx.exception)
                self.assertIn("expirée ou révoquée", msg.lower())
                self.assertIn("mcp_connectors_setup", msg)

    def test_resolve_guides_mcp_connectors_setup_oauth_vs_ssh(self) -> None:
        from echo_tool_guides import EchoToolGuidesManager

        EchoToolGuidesManager.load_all_guides(force_reload=True)
        res_oauth = EchoToolGuidesManager.resolve_guides(
            objective="OAuth Google Workspace scopes"
        )
        self.assertIn('domain_id="mcp_connectors_setup"', res_oauth)

        res_ssh = EchoToolGuidesManager.resolve_guides(
            objective="configurer un serveur ssh"
        )
        self.assertNotIn('domain_id="mcp_connectors_setup"', res_ssh)

    def test_frontend_vault_ui_excludes_user_required_instructions(self) -> None:
        echo_api = (
            REPO_ROOT / "16-docker-echo-webui" / "src" / "lib" / "apis" / "echo" / "index.ts"
        ).read_text(encoding="utf-8")
        vault_tab = (
            REPO_ROOT / "16-docker-echo-webui" / "src" / "lib" / "components" / "echo" / "EchoVaultTab.svelte"
        ).read_text(encoding="utf-8")
        self.assertNotIn("user_required_instructions", echo_api)
        self.assertNotIn("user_required_instructions", vault_tab)


# =============================================================================
# 6. Staging éphémère de fichiers MCP (stage_files, proxy_mcp, Google, Tool)
# =============================================================================


class TestMcpFileStaging(unittest.IsolatedAsyncioTestCase):
    """Vérifie le staging streaming, la résolution des modes, la purge 3 couches et les gardes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mcp_mod = _load_module_with_stubs(
            "echo_test_mcp_tool", TOOLS_DIR / "echo_mcp_tool.py", {}
        )

    def setUp(self) -> None:
        self._stage_tmpdir = tempfile.TemporaryDirectory()
        self._old_stage_dir = os.environ.get("ECHO_MCP_STAGE_DIR")
        os.environ["ECHO_MCP_STAGE_DIR"] = self._stage_tmpdir.name

    def tearDown(self) -> None:
        if self._old_stage_dir is None:
            os.environ.pop("ECHO_MCP_STAGE_DIR", None)
        else:
            os.environ["ECHO_MCP_STAGE_DIR"] = self._old_stage_dir
        self._stage_tmpdir.cleanup()

    @staticmethod
    async def _bytes_iter(data: bytes, chunk_size: int = 32768):
        for i in range(0, len(data), chunk_size):
            yield data[i:i + chunk_size]

    async def test_stage_file_stream_and_resolve_modes(self) -> None:
        from core import stage_files

        uid = "u_stage_modes"

        # 1. Mode path dans une structure imbriquée avec nom assaini
        raw_pdf = b"%PDF-1.4\ncontenu-binaire-test\n"
        staged_path = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(raw_pdf, chunk_size=7),
            filename="../../nested/mon rapport (v1)?.pdf",
            total_size=len(raw_pdf),
        )
        t_path = staged_path["ticket"]
        self.assertEqual(staged_path["status"], "ok")
        self.assertEqual(staged_path["filename"], "mon rapport _v1__.pdf")
        self.assertEqual(staged_path["size"], len(raw_pdf))

        resolved_nested, consumed_path = stage_files.resolve_stage_tickets_in_args(
            uid, {"attachments": [{"path": f"echo-stage://path:{t_path}"}]}
        )
        resolved_file = resolved_nested["attachments"][0]["path"]
        self.assertEqual(consumed_path, [t_path])
        self.assertTrue(os.path.isfile(resolved_file))
        self.assertEqual(os.path.basename(resolved_file), "mon rapport _v1__.pdf")
        self.assertTrue(resolved_file.startswith(os.path.realpath(self._stage_tmpdir.name)))
        with open(resolved_file, "rb") as fh:
            self.assertEqual(fh.read(), raw_pdf)

        # 2. Mode b64 multi-blocs (> 200 Ko, chunking multiple de 3 octets)
        raw_multi = bytes((i * 37) % 256 for i in range(215_003))
        staged_b64 = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(raw_multi, chunk_size=65536),
            filename="archive.bin",
            total_size=len(raw_multi),
        )
        t_b64 = staged_b64["ticket"]
        resolved_b64, consumed_b64 = stage_files.resolve_stage_tickets_in_args(
            uid, {"payload": f"echo-stage://b64:{t_b64}"}
        )
        self.assertEqual(consumed_b64, [t_b64])
        self.assertEqual(base64.b64decode(resolved_b64["payload"], validate=True), raw_multi)

        # 3. Mode text sur UTF-8 valide et échec ValueError sur binaire invalide
        utf8_text = "Bonjour ECHO — données UTF-8 🚀\nLigne 2"
        raw_utf8 = utf8_text.encode("utf-8")
        staged_txt = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(raw_utf8),
            filename="notes.txt",
            total_size=len(raw_utf8),
        )
        t_txt = staged_txt["ticket"]
        resolved_txt, consumed_txt = stage_files.resolve_stage_tickets_in_args(
            uid, {"body": f"echo-stage://text:{t_txt}"}
        )
        self.assertEqual(consumed_txt, [t_txt])
        self.assertEqual(resolved_txt["body"], utf8_text)

        raw_bad_utf8 = b"\xff\xfe\x00"
        staged_bad = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(raw_bad_utf8),
            filename="bad.bin",
            total_size=len(raw_bad_utf8),
        )
        with self.assertRaises(ValueError):
            stage_files.resolve_stage_tickets_in_args(
                uid, {"body": f"echo-stage://text:{staged_bad['ticket']}"}
            )

        # 4. Refus path quand allow_local_path=False
        with self.assertRaises(ValueError):
            stage_files.resolve_stage_tickets_in_args(
                uid, {"path": f"echo-stage://path:{t_path}"}, allow_local_path=False
            )

        # 5. Refus dépassement MCP_INLINE_MAX_FILE_BYTES (b64 et text)
        with mock.patch.object(stage_files, "MCP_INLINE_MAX_FILE_BYTES", 10):
            with self.assertRaises(ValueError):
                stage_files.resolve_stage_tickets_in_args(
                    uid, {"data": f"echo-stage://b64:{t_path}"}
                )
            with self.assertRaises(ValueError):
                stage_files.resolve_stage_tickets_in_args(
                    uid, {"data": f"echo-stage://text:{t_txt}"}
                )

        # 6. Refus path-traversal (../) et mauvais user_id
        for bad_ref in (
            "echo-stage://path:../../etc/passwd",
            f"echo-stage://path:../{t_path}",
        ):
            with self.assertRaises(ValueError):
                stage_files.resolve_stage_tickets_in_args(uid, {"p": bad_ref})

        with self.assertRaises(ValueError):
            stage_files.resolve_stage_tickets_in_args(
                "other_user", {"p": f"echo-stage://path:{t_path}"}
            )
        with self.assertRaises(ValueError):
            stage_files.resolve_stage_tickets_in_args(
                "..", {"p": f"echo-stage://path:{t_path}"}
            )

    async def test_stage_three_layer_purge(self) -> None:
        from core import stage_files
        from modules import m5_proxy_mcp

        importlib.import_module("server")
        uid = "u_purge_3l"
        creds = json.dumps({"command": "npx", "args": "[]"})

        class _FakeResult:
            def model_dump(self, **kwargs):
                return {"content": [{"type": "text", "text": "ok"}], "isError": False}

        class _FakeSession:
            def __init__(self, should_fail: bool) -> None:
                self._should_fail = should_fail
                self.seen_args = None

            async def call_tool(self, name, args):
                self.seen_args = args
                if self._should_fail:
                    raise RuntimeError("boom during call_tool")
                return _FakeResult()

        class _FakeHolder:
            def __init__(self, should_fail: bool) -> None:
                self.session = _FakeSession(should_fail)

            def begin_call(self) -> None:
                pass

            def end_call(self) -> None:
                pass

        # Couche 1 (succès) : ticket purgé dans finally
        staged_ok = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(b"payload-ok"),
            filename="ok.txt",
            total_size=10,
        )
        t_ok = staged_ok["ticket"]
        t_ok_dir = os.path.join(stage_files.get_user_stage_root(uid, create=False), t_ok)
        self.assertTrue(os.path.isdir(t_ok_dir))

        holder_ok = _FakeHolder(should_fail=False)
        payload_ok = {
            "user_id": uid,
            "chat_id": "c_purge",
            "service": "stdio_mcp",
            "account_id": "a1",
            "credentials": creds,
            "stage_tickets": [t_ok],
            "rpc_request": {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {"name": "read_doc", "arguments": {"path": f"echo-stage://path:{t_ok}"}},
            },
        }
        with (
            mock.patch.object(
                m5_proxy_mcp,
                "_acquire_session_holder",
                new=mock.AsyncMock(return_value=(holder_ok, "ck_ok")),
            ),
            mock.patch.object(m5_proxy_mcp, "_evict_session", new=mock.AsyncMock()),
        ):
            res = await m5_proxy_mcp.proxy_mcp_request(payload_ok)
        self.assertEqual(res["content"][0]["text"], "ok")
        self.assertTrue(holder_ok.session.seen_args["path"].endswith("ok.txt"))
        self.assertFalse(os.path.exists(t_ok_dir))

        # Couche 1 (exception) : ticket également purgé dans finally
        staged_err = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(b"payload-err"),
            filename="err.txt",
            total_size=11,
        )
        t_err = staged_err["ticket"]
        t_err_dir = os.path.join(stage_files.get_user_stage_root(uid, create=False), t_err)
        self.assertTrue(os.path.isdir(t_err_dir))

        holder_err = _FakeHolder(should_fail=True)
        payload_err = {
            "user_id": uid,
            "chat_id": "c_purge",
            "service": "stdio_mcp",
            "account_id": "a1",
            "credentials": creds,
            "stage_tickets": [t_err],
            "rpc_request": {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 2,
                "params": {"name": "read_doc", "arguments": {"path": f"echo-stage://path:{t_err}"}},
            },
        }
        with (
            mock.patch.object(
                m5_proxy_mcp,
                "_acquire_session_holder",
                new=mock.AsyncMock(return_value=(holder_err, "ck_err")),
            ),
            mock.patch.object(m5_proxy_mcp, "_evict_session", new=mock.AsyncMock()) as mock_evict,
        ):
            with self.assertRaises(RuntimeError):
                await m5_proxy_mcp.proxy_mcp_request(payload_err)
        mock_evict.assert_awaited_once()
        self.assertFalse(os.path.exists(t_err_dir))

        # Couche 2 : sweep_expired_stage_dirs purge mtime expiré et garde le ticket frais
        staged_old = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(b"old"),
            filename="old.txt",
            total_size=3,
        )
        staged_fresh = await stage_files.stage_file_stream(
            user_id=uid,
            byte_stream=self._bytes_iter(b"fresh"),
            filename="fresh.txt",
            total_size=5,
        )
        old_dir = os.path.join(stage_files.get_user_stage_root(uid, create=False), staged_old["ticket"])
        fresh_dir = os.path.join(stage_files.get_user_stage_root(uid, create=False), staged_fresh["ticket"])

        now = time.time()
        os.utime(old_dir, (now - 700, now - 700))
        os.utime(fresh_dir, (now - 10, now - 10))

        purged_count = stage_files.sweep_expired_stage_dirs(now=now)
        self.assertEqual(purged_count, 1)
        self.assertFalse(os.path.exists(old_dir))
        self.assertTrue(os.path.isdir(fresh_dir))

        # Couche 3 : reset_stage_root vide intégralement le dossier staging
        stage_files.reset_stage_root()
        self.assertTrue(os.path.isdir(self._stage_tmpdir.name))
        self.assertEqual(os.listdir(self._stage_tmpdir.name), [])

    async def test_google_workspace_prepare_env_sets_allowed_file_dirs(self) -> None:
        from core import stage_files
        from modules.m5_providers import GoogleWorkspaceProvider

        provider = GoogleWorkspaceProvider()
        uid = "u_gw_stage"
        env: dict[str, str] = {}
        creds = {
            "USER_GOOGLE_EMAIL": "alice@example.com",
            "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh-token",
            "GOOGLE_OAUTH_CLIENT_ID": "client-id",
            "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
        }

        async with AsyncExitStack() as stack:
            with mock.patch.object(
                provider,
                "_refresh_google_access_token",
                new=mock.AsyncMock(
                    return_value={
                        "token": "access-token",
                        "expiry": "2099-01-01T00:00:00Z",
                        "scopes": ["https://www.googleapis.com/auth/drive"],
                    }
                ),
            ):
                await provider.prepare_env(stack, uid, creds, env, cache_key="gw_test_key")

            expected_stage_root = stage_files.get_user_stage_root(uid, create=False)
            self.assertEqual(env["ALLOWED_FILE_DIRS"], expected_stage_root)
            self.assertTrue(os.path.isdir(env["ALLOWED_FILE_DIRS"]))
            self.assertNotEqual(env["ALLOWED_FILE_DIRS"], env["WORKSPACE_ATTACHMENT_DIR"])

    async def test_echo_mcp_tool_prepare_staged_arguments_guards(self) -> None:
        tool = self.mcp_mod.Tools()

        # 1. Fast-path sans préfixe echo-file*:// : aucun appel HTTP ni résolution fichier
        with (
            mock.patch.object(self.mcp_mod, "resolve_user_exportable_file_path") as mock_resolve,
            mock.patch.object(self.mcp_mod, "get_internal_http_client") as mock_get_client,
        ):
            args, tickets, err = await tool._prepare_staged_arguments(
                "u1",
                "c1",
                {"query": "hello", "nested": [{"k": "v"}]},
                "mcp_remote",
            )
        self.assertIsNone(err)
        self.assertEqual(tickets, [])
        self.assertEqual(args, {"query": "hello", "nested": [{"k": "v"}]})
        mock_resolve.assert_not_called()
        mock_get_client.assert_not_called()

        # 2. Rejet echo-file:// sur category="mcp_remote"
        mock_client = mock.AsyncMock()
        with (
            mock.patch.object(self.mcp_mod, "resolve_user_exportable_file_path") as mock_resolve,
            mock.patch.object(self.mcp_mod, "get_internal_http_client", return_value=mock_client),
        ):
            _, tickets_remote, err_remote = await tool._prepare_staged_arguments(
                "u1", "c1", {"file": "echo-file://report.pdf"}, "mcp_remote"
            )
        self.assertEqual(tickets_remote, [])
        self.assertIsNotNone(err_remote)
        self.assertEqual(err_remote["error_code"], "file_staging_unsupported_for_remote")
        mock_resolve.assert_not_called()
        mock_client.post.assert_not_called()

        # 3. Rejet echo-file:// sur category="mcp_native"
        with (
            mock.patch.object(self.mcp_mod, "resolve_user_exportable_file_path") as mock_resolve,
            mock.patch.object(self.mcp_mod, "get_internal_http_client") as mock_get_client,
        ):
            _, tickets_native, err_native = await tool._prepare_staged_arguments(
                "u1", "c1", {"file": "echo-file://report.pdf"}, "mcp_native"
            )
        self.assertEqual(tickets_native, [])
        self.assertIsNotNone(err_native)
        self.assertEqual(err_native["error_code"], "file_staging_unsupported")
        mock_resolve.assert_not_called()
        mock_get_client.assert_not_called()

        # 4. Rejet fichier > MCP_INLINE_MAX_FILE_BYTES en mode echo-file-b64:// sans transfert HTTP
        dummy_file = os.path.join(self._stage_tmpdir.name, "oversized.bin")
        with open(dummy_file, "wb") as fh:
            fh.write(b"x" * 32)

        mock_client_b64 = mock.AsyncMock()
        with (
            mock.patch.object(self.mcp_mod, "resolve_user_exportable_file_path", return_value=dummy_file),
            mock.patch.object(
                os.path,
                "getsize",
                return_value=self.mcp_mod.MCP_INLINE_MAX_FILE_BYTES + 1,
            ),
            mock.patch.object(self.mcp_mod, "get_internal_http_client", return_value=mock_client_b64),
        ):
            _, tickets_b64, err_b64 = await tool._prepare_staged_arguments(
                "u1", "c1", {"content_b64": "echo-file-b64://oversized.bin"}, "mcp_remote"
            )
        self.assertEqual(tickets_b64, [])
        self.assertIsNotNone(err_b64)
        self.assertEqual(err_b64["error_code"], "file_too_large_inline")
        mock_client_b64.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
